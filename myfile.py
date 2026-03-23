import json
import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

import pytz
from app.config.database import get_db
from app.core.security import get_current_user
from app.schemas.patient_registration_schemas import (
    CompleteRegistrationRequest,
    CreatePatientRequest,
    ValidateRegistrationRequest,
)
from app.services.audit_service import EMMA_ACTOR, create_audit_log
from app.services.email_utils import get_appointment_html
from app.services.helper import add_audit, confirm_appointment_internal
from app.services.normalize_date_time import normalize_date, normalize_time
from app.services.notify_utils import notify_patient
from app.services.otp_service import create_otp_new, verify_otp
from app.services.patient_collection import (
    get_patient_collection,
    get_patient_collection_new,
)
from app.services.payment_service import create_payment_session
from app.services.registration_service import (
    generate_registration_token,
    mark_token_used,
    validate_registration_token,
)
from app.services.sms_utils import get_appointment_sms
from dotenv import load_dotenv
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from retell import Retell

load_dotenv()

retell = Retell(api_key=os.getenv("RETELL_API_KEY"))

STRICT_VERIFY = os.getenv("RETELL_STRICT_VERIFY", "true").lower() == "true"

router = APIRouter(
    prefix="/api/appointment",
    tags=["appointments"],
    responses={404: {"description": "Not found"}},
)

MIN_BOOKING_BUFFER_HOURS = 2

UTC = pytz.utc


class StartRequest(BaseModel):
    tenant_id: str
    patient_id: Optional[str] = None
    national_id: Optional[str] = None
    dob: Optional[str] = None
    last_name: Optional[str] = None
    mobile: Optional[str] = None


class VerifyOtpRequest(BaseModel):
    patient_id: str
    otp: str


class BookRequest(BaseModel):
    patient_id: str
    slot_id: str


class PaymentRequest(BaseModel):
    appointment_id: str
    patient_id: str
    payment: str


class VerifyPaymentRequest(BaseModel):
    appointment_id: str


class RescheduleRequest(BaseModel):
    patient_id: str
    new_date: Optional[str] = None
    specialty: Optional[str] = None
    old_date: str
    appointment_id: Optional[str] = None
    preferred_time: Optional[str] = None
    new_slot_id: Optional[str] = None


class RescheduleBySlotIdRequest(BaseModel):
    patient_id: str
    specialty: str
    old_date: str
    new_slot_id: str


class WaitlistRequest(BaseModel):
    patient_id: str
    specialty: str
    doctor_id: Optional[str] = None


class WaitlistOfferRequest(BaseModel):
    waitlist_id: str


class ReminderResponseRequest(BaseModel):
    appointment_id: str
    response: str


class SlotsRequest(BaseModel):
    specialty: str
    patient_id: str
    date: Optional[str] = None
    preferred_time: Optional[str] = None


async def offer_slot_fifo(slot_id: str, doctor_id: str, db):
    slot = await db.slots_new_auto.find_one({"slot_id": slot_id})
    if not slot:
        return None

    next_patient = await db.waitlist.find_one(
        {"specialty": slot["specialty"], "status": "waiting"}, sort=[("created_at", 1)]
    )

    if not next_patient:
        return None

    offer_expires_at = datetime.now(timezone.utc) + timedelta(hours=24)

    await db.waitlist.update_one(
        {"_id": next_patient["_id"]},
        {
            "$set": {
                "status": "offered",
                "offered_slot_id": slot_id,
                "offer_expires_at": offer_expires_at,
                "updated_at": datetime.now(timezone.utc),
            }
        },
    )

    print(f"Offered slot {slot_id} to patient {next_patient['patient_id']}")

    return {
        "message": "Slot offered to patient",
        "waitlist_id": str(next_patient["_id"]),
        "patient_id": next_patient["patient_id"],
        "slot_id": slot_id,
        "expires_at": offer_expires_at,
    }


async def start(request: Request, body: StartRequest, db=Depends(get_db)):

    post_data = await request.json()

    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    tenant_id = post_data.get("tenant_id")
    patient_id = post_data.get("patient_id")

    patient_collection = get_patient_collection(tenant_id)
    national_id = post_data.get("national_id")
    post_data.get("dob")
    post_data.get("last_name", "").lower()
    post_data.get("mobile")

    if not tenant_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="tenant_id is required"
        )
    patient_collection = get_patient_collection(tenant_id)

    if patient_id:
        patient = patient_collection.find_one(
            {"_id": patient_id, "tenant_id": tenant_id}
        )

        if not patient:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Patient not found"
            )

    elif national_id:
        print("national", national_id)
        patient = patient_collection.find_one(
            {"national_id": national_id, "tenant_id": tenant_id}
        )

        if not patient:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Patient not found"
            )

    create_otp_new(patient)

    return {"message": "OTP sent successfully", "patient_id": patient["_id"]}


async def verify_otp_service(
    request: Request, body: VerifyOtpRequest, db=Depends(get_db)
):
    post_data = await request.json()
    print(post_data)
    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    patient_id = post_data.get("patient_id")
    otp = post_data.get("otp")

    if not all([patient_id, otp]):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="patient_id and otp are required",
        )

    temp_patient = await db.patient_enc.find_one({"_id": patient_id})
    if not temp_patient:
        return {"error": "patient not found"}

    tenant_id = temp_patient["tenant_id"]
    if not tenant_id:
        return {"error": "patient tenant_id not found"}

    patient_collection = get_patient_collection(tenant_id)
    patient = patient_collection.find_one({"_id": patient_id})
    if not patient:
        return {"error": "patient not found"}
    if verify_otp(patient_id, otp):
        return {
            "message": "OTP verified successfully",
            "patient": patient,
            "patient_id": patient.get("_id"),
            "cchi_eligible": patient.get("CCHI_eligible"),
        }
    else:
        return {"message": "Please enter the correct otp."}


async def create_patient(
    request: Request,
    body: CreatePatientRequest,
    authorization: str = Header(default=None),
):

    post_data = await request.json()
    signature = request.headers.get("X-Retell-Signature")

    if signature:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=signature,
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

        flow_type = "agent"

    else:

        get_current_user(authorization)

        flow_type = "admin"

    patient_collection = get_patient_collection(body.tenant_id)
    existing = patient_collection.find_one(
        {"dob": body.dob, "mobile": body.mobile, "tenant_id": body.tenant_id}
    )

    if existing:
        return {"patient_id": existing["_id"], "message": "Patient already exists"}

    patient_id = f"P{random.randint(1000, 9999)}"
    now = datetime.now(timezone.utc)

    patient_data = {
        "_id": patient_id,
        "first_name": body.first_name.strip().title(),
        "last_name": body.last_name.strip().title(),
        "dob": body.dob,
        "mobile": body.mobile,
        "region": body.region,
        "tenant_id": body.tenant_id,
        "created_at": now,
        "updated_at": now,
    }

    if flow_type == "admin":
        patient_data.update(
            {
                "email": body.email.lower() if body.email else "",
                "national_id": body.national_id.lower() if body.national_id else "",
                "insurance": body.insurance,
                "address": body.address.dict() if body.address else {},
                "profile_completed": True,
                "created_via": "admin",
            }
        )

        patient_collection.insert_one(patient_data)
        return {"patient_id": patient_id, "message": "Patient created successfully"}

    patient_data.update({"profile_completed": False, "created_via": "agent"})

    patient_collection.insert_one(patient_data)

    token = await generate_registration_token(patient_id)

    registration_link = (
        f"https://emma-healthcare.quiky.io/register" f"?pid={patient_id}&token={token}"
    )

    from app.services.sms_utils import send_sms

    send_sms(body.mobile, f"Complete your registration: {registration_link}")

    return {"patient_id": patient_id, "registration_link_sent": True}


async def validate_registration(body: ValidateRegistrationRequest):

    valid = await validate_registration_token(body.patient_id, body.token)

    if not valid:
        return {"valid": False, "message": "Token expired or invalid"}

    temp_patient = await db.patient_enc.find_one({"_id": body.patient_id})
    if not temp_patient:
        return {"valid": False, "message": "Patient not found"}

    tenant_id = temp_patient.get("tenant_id")
    if not tenant_id:
        return {"valid": False, "message": "Patient tenant_id not found"}

    patient_collection = get_patient_collection(tenant_id)
    patient = patient_collection.find_one({"_id": body.patient_id})

    if not patient:
        return {"valid": False, "message": "Patient not found"}

    return {
        "valid": True,
        "patient": {
            "first_name": patient.get("first_name"),
            "last_name": patient.get("last_name"),
            "mobile": patient.get("mobile"),
            "dob": patient.get("dob"),
        },
    }


async def complete_registration(body: CompleteRegistrationRequest):

    valid = await validate_registration_token(body.patient_id, body.token)

    if not valid:
        raise HTTPException(status_code=400, detail="Invalid or expired token")

    patient = patient_collection.find_one({"_id": body.patient_id})

    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    update_data = {
        "first_name": body.first_name.strip().title(),
        "last_name": body.last_name.strip().title(),
        "email": body.email.lower(),
        "insurance": body.insurance,
        "address": body.address.dict(),
        "profile_completed": True,
        "updated_at": datetime.now(timezone.utc),
        "region": "Asia/Riyadh",
    }

    if body.national_id:
        update_data["national_id"] = body.national_id.lower()

    patient_collection.update_one({"_id": body.patient_id}, {"$set": update_data})

    await mark_token_used(body.patient_id, body.token)

    return {"message": "Registration completed successfully"}


async def get_available_slots_user_timezone(
    request: Request, body: SlotsRequest, db=Depends(get_db)
):
    post_data = await request.json()

    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    return await _get_available_slots_user_timezone_core(post_data, db)


def _get_effective_lower_bound(
    user_tz: pytz.BaseTzInfo, input_date: str | None, preferred_time_str: str | None
) -> datetime | None:
    now_user = datetime.now(user_tz)
    earliest_allowed = now_user + timedelta(hours=MIN_BOOKING_BUFFER_HOURS)

    if input_date:
        day, month, year = input_date.split("-")
        day_start = user_tz.localize(datetime(int(year), int(month), int(day), 0, 0, 0))

        if day_start.date() < now_user.date():
            return None

        if preferred_time_str:
            try:
                preferred_dt = user_tz.localize(
                    datetime.strptime(
                        f"{day}-{month}-{year} {preferred_time_str}",
                        "%d-%m-%Y %I:%M %p",
                    )
                )
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid preferred_time: '{preferred_time_str}'. Expected format: '02:30 PM'",
                )
            return (
                max(preferred_dt, earliest_allowed).astimezone(UTC).replace(tzinfo=None)
            )

        if day_start.date() == now_user.date():
            return earliest_allowed.astimezone(UTC).replace(tzinfo=None)

        return day_start.astimezone(UTC).replace(tzinfo=None)

    return earliest_allowed.astimezone(UTC).replace(tzinfo=None)


async def _get_available_slots_user_timezone_core(post_data: dict, db):

    specialty = post_data.get("specialty", "").strip().upper()
    patient_id = post_data.get("patient_id", "").strip()
    raw_date = post_data.get("date")
    raw_preferred_time = post_data.get("preferred_time")

    if not patient_id:
        raise HTTPException(status_code=400, detail="patient_id is required")
    if not specialty:
        raise HTTPException(status_code=400, detail="specialty is required")

    input_date = None
    if raw_date:
        try:
            input_date = normalize_date(raw_date)
            datetime.strptime(input_date, "%d-%m-%Y")
        except (ValueError, IndexError):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid date: '{raw_date}'. Expected DD-MM e.g. '19-02'",
            )

    preferred_time_str = (
        normalize_time(raw_preferred_time) if raw_preferred_time else None
    )

    if preferred_time_str and not input_date:
        input_date = normalize_date(datetime.now().strftime("%d-%m"))

    patient = await get_patient_collection_new(patient_id)
    if not patient:
        raise HTTPException(status_code=404, detail=f"Patient '{patient_id}' not found")

    user_timezone_str = patient.get("region")
    if not user_timezone_str:
        raise HTTPException(
            status_code=400, detail="Patient has no timezone region set"
        )

    try:
        user_tz = pytz.timezone(user_timezone_str)
    except pytz.UnknownTimeZoneError:
        raise HTTPException(
            status_code=400, detail=f"Unknown timezone: '{user_timezone_str}'"
        )

    tenant_id = patient["tenant_id"]

    lower_bound_utc = _get_effective_lower_bound(
        user_tz, input_date, preferred_time_str
    )

    if lower_bound_utc is None:
        return {
            "slots": [],
            "message": f"'{raw_date}' is in the past. Please provide a future date.",
        }

    query = {
        "available": True,
        "specialty": specialty,
        "tenant_id": tenant_id,
        "start_time": {"$gte": lower_bound_utc},
    }

    cursor = db.slots_new_auto.find(query).sort("start_time", 1).limit(6)

    requested_date = None
    if input_date:
        d, m, y = input_date.split("-")
        requested_date = datetime(int(y), int(m), int(d)).date()

    slots = []
    first_slot_date = None

    async for slot in cursor:
        utc_time = UTC.localize(slot["start_time"])
        user_time = utc_time.astimezone(user_tz)

        if first_slot_date is None:
            first_slot_date = user_time.date()

        slots.append(
            {
                "slot_id": slot["slot_id"],
                "doctor_id": slot["doctor_id"],
                "specialty": slot["specialty"],
                "utc_time": utc_time.strftime("%d-%m-%Y %I:%M %p"),
                "user_timezone_time": user_time.strftime("%d-%m-%Y %I:%M %p"),
                "user_timezone": user_timezone_str,
            }
        )

    message = None
    if not slots:
        message = "No available slots found."
    elif requested_date and first_slot_date and first_slot_date != requested_date:
        message = f"No slots available on {requested_date.strftime('%d-%m-%Y')}. Showing next available from {first_slot_date.strftime('%d-%m-%Y')}."

    return {"slots": slots, "message": message}


async def _book_appointment_core(post_data: dict, db):
    UTC = pytz.utc

    patient_id = post_data.get("patient_id", "").strip()
    slot_id = post_data.get("slot_id", "").strip()

    if not patient_id:
        raise HTTPException(status_code=400, detail="patient_id is required")
    if not slot_id:
        raise HTTPException(status_code=400, detail="slot_id is required")

    patient = await get_patient_collection_new(patient_id)
    if not patient:
        raise HTTPException(status_code=404, detail=f"Patient '{patient_id}' not found")

    user_timezone_str = patient.get("region")
    if not user_timezone_str:
        raise HTTPException(
            status_code=400, detail="Patient has no timezone region set"
        )

    user_tz = pytz.timezone(user_timezone_str)
    patient["tenant_id"]

    slot = await db.slots_new_auto.find_one_and_update(
        {"slot_id": slot_id, "available": True},
        {"$set": {"available": False}},
        return_document=True,
    )
    if not slot:
        raise HTTPException(status_code=400, detail="Slot is no longer available")

    utc_time = UTC.localize(slot["start_time"])
    user_time = utc_time.astimezone(user_tz)

    appointment_id = f"APT{uuid.uuid4().hex[:10].upper()}"
    appointment = {
        "appointment_id": appointment_id,
        "patient_id": post_data["patient_id"],
        "slot_id": slot["slot_id"],
        "doctor_id": slot["doctor_id"],
        "specialty": slot["specialty"],
        "date": utc_time.strftime("%d-%m-%Y"),
        "time": utc_time.strftime("%I:%M %p"),
        "tenant_id": patient["tenant_id"],
        "utc_slot_time": slot["start_time"],
        "patient_timezone": user_timezone_str,
        "created_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
        "calls_made": 0,
        "payment_status": "pending",
        "status": "registered",
    }
    try:
        await db.appointments.insert_one(appointment)
    except Exception as e:

        await db.slots_new_auto.update_one(
            {"slot_id": slot_id}, {"$set": {"available": True}}
        )
        if "duplicate key" in str(e).lower() or "E11000" in str(e):
            return {
                "message": "You already have an appointment for this specialty on this date. Do you want to reschedule?",
                "details": {
                    "patient_id": patient_id,
                    "specialty": appointment["specialty"],
                    "old_date": user_time.strftime("%d-%m-%Y"),
                    "old_time": user_time.strftime("%I:%M %p"),
                    "new_slot_id": slot_id,
                },
            }
        raise HTTPException(
            status_code=500, detail="Failed to book appointment. Please try again."
        )

    name_obj = patient.get("name", {})
    customer_name = (
        (" ".join(name_obj.get("given", [])) + " " + name_obj.get("family", "")).strip()
        if isinstance(name_obj, dict)
        else str(name_obj)
    )
    if not customer_name:
        customer_name = "Patient"

    html_body = get_appointment_html(
        customer_name=customer_name,
        status_title="Appointment Registered",
        appointment_id=appointment_id,
        date=user_time.strftime("%d-%m-%Y"),
        time=user_time.strftime("%I:%M %p"),
        extra_text="Your appointment has been registered. Please complete the payment to confirm your booking.",
    )
    sms_body = get_appointment_sms(
        customer_name=customer_name,
        status_title="Appointment Registered",
        appointment_id=appointment_id,
        date=user_time.strftime("%d-%m-%Y"),
        time=user_time.strftime("%I:%M %p"),
        doctor_id=slot["doctor_id"],
        extra_text="Your appointment has been registered. Please complete the payment to confirm your booking.",
    )
    notify_patient(
        patient=patient,
        subject="Emma Healthcare - Appointment Registration",
        email_body=html_body,
        sms_body=sms_body,
    )

    return {
        "appointment_id": appointment_id,
        "message": "Appointment registered successfully",
    }


async def book_appointment(request: Request, body: BookRequest, db=Depends(get_db)):
    post_data = await request.json()

    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    return await _book_appointment_core(post_data, db)


async def reschedule_by_slot_id(
    request: Request, body: RescheduleBySlotIdRequest, db=Depends(get_db)
):
    post_data = await request.json()

    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    return await _reschedule_appointment_core(post_data, db)


async def appointment_payment(
    request: Request, body: PaymentRequest, db=Depends(get_db)
):
    post_data = await request.json()

    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    appointment_id = post_data.get("appointment_id")
    patient_id = post_data.get("patient_id")

    if not all([appointment_id, patient_id, "payment" in post_data]):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Missing required fields"
        )

    temp_patient = await db.patient_enc.find_one({"_id": patient_id})
    if not temp_patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    tenant_id = temp_patient.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="Patient tenant_id not found")

    patient_collection = get_patient_collection(tenant_id)
    patient = patient_collection.find_one({"_id": patient_id})
    if not patient:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Patient not found"
        )

    consultation_fee = 500
    if post_data["payment"] == "now":

        payment_result = create_payment_session(
            subject_type="appointment",
            subject_id=appointment_id,
            amount=consultation_fee,
            patient=patient,
        )

        await db.appointments.update_one(
            {"appointment_id": appointment_id},
            {
                "$set": {
                    "payment_id": payment_result.get("payment_id"),
                    "payment_link": payment_result.get("payment_link"),
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )

        return {
            "appointment_id": appointment_id,
            "status": "pending_payment",
            "message": "Please complete the payment to confirm your appointment",
            "payment_link": payment_result.get("payment_link"),
            "payment_id": payment_result.get("payment_id"),
        }
    else:

        name_obj = patient.get("name", {})
        if isinstance(name_obj, dict):
            customer_name = (
                " ".join(name_obj.get("given", [])) + " " + name_obj.get("family", "")
            )
            customer_name = customer_name.strip()
        else:
            customer_name = str(name_obj)
        if not customer_name:
            customer_name = "Patient"

        appointment = await db.appointments.find_one({"appointment_id": appointment_id})

        html_body = get_appointment_html(
            customer_name=customer_name,
            status_title="Booking Processed",
            appointment_id=appointment_id,
            date=appointment.get("date", "N/A"),
            time=appointment.get("time", "N/A"),
            doctor_id=appointment.get("doctor_id", "N/A"),
            extra_text="Your appointment has been reserved. The booking will be formally confirmed once the payment is completed.",
        )
        sms_body = get_appointment_sms(
            customer_name=customer_name,
            status_title="Booking Processed",
            appointment_id=appointment_id,
            date=appointment.get("date", "N/A"),
            time=appointment.get("time", "N/A"),
            doctor_id=appointment.get("doctor_id", "N/A"),
            extra_text="Your appointment has been reserved. Please complete payment to confirm.",
        )
        notify_patient(
            patient=patient,
            subject="Appointment Booking Confirmation",
            email_body=html_body,
            sms_body=sms_body,
        )
        create_audit_log(
            tenant_id=appointment["tenant_id"],
            hospital_name=None,
            actor=EMMA_ACTOR,
            action="BOOK",
            entity="APPOINTMENT",
            entity_id=appointment_id,
            status="PENDING_PAYMENT",
            metadata={"appointment_id": appointment_id, "patient_id": patient_id},
        )
        return {
            "appointment_id": appointment_id,
            "status": "pending_payment",
            "message": "appointment booked successfully, payment pending",
        }


async def verify_appointment_payment(
    request: Request, body: VerifyPaymentRequest, db=Depends(get_db)
):
    post_data = await request.json()

    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    print(post_data)
    """
    Verify payment for an appointment and confirm the booking
    """
    return await confirm_appointment_internal(db, post_data["appointment_id"])


async def _reschedule_appointment_core(post_data: dict, db):
    print(f"DEBUG INPUT: {post_data}")

    app_id = post_data.get("appointment_id")

    if app_id and str(app_id).lower() != "none":
        print(f"Searching by ID: {app_id}")
        appointment = await db.appointments.find_one({"appointment_id": app_id})

    else:

        p_id = post_data.get("patient_id")
        date_str = normalize_date(post_data.get("old_date"))
        SAUDI_TZ = pytz.timezone("Asia/Riyadh")
        saudi_day_start = SAUDI_TZ.localize(datetime.strptime(date_str, "%d-%m-%Y"))
        specialty = post_data.get("specialty").upper()
        print(f"Searching by Details: Patient={p_id}, Date={saudi_day_start}")

        appointment = await db.appointments.find_one(
            {"patient_id": p_id, "date": date_str, "specialty": specialty}
        )

    print(appointment)
    if not appointment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Appointment not found. Please check the date and time.",
        )

    patient_id = appointment["patient_id"]
    print("patient_id", patient_id)

    temp_patient = await db.patient_enc.find_one({"_id": patient_id})
    if not temp_patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    tenant_id = temp_patient.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="Patient tenant_id not found")

    patient_collection = get_patient_collection(tenant_id)
    patient = patient_collection.find_one({"_id": patient_id})

    if post_data.get("new_slot_id"):
        slot_data = await db.slots_new_auto.find_one(
            {"slot_id": post_data.get("new_slot_id")}
        )
        print("slot_data", slot_data)
    else:
        request_payload = {
            "specialty": post_data.get("specialty").upper(),
            "patient_id": patient_id,
            "date": post_data.get("new_date"),
        }
        preferred_time_str = post_data.get("preferred_time")
        if preferred_time_str:
            request_payload["preferred_time"] = preferred_time_str
        print(request_payload)
        available_slots = await _get_available_slots_user_timezone_core(
            request_payload, db
        )
        print("available slots", available_slots, end="\n")
        if not available_slots:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No available slots for the requested date and time.",
            )

        slot_data = available_slots[0]
        print("slot_data", slot_data)

    if not slot_data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No available slots for the requested date and time.",
        )

    slot_id = slot_data.get("slot_id")
    print("slot_id", slot_id)
    db_slot = await db.slots_new_auto.find_one({"slot_id": slot_id})

    if not db_slot:
        raise HTTPException(status_code=404, detail="Slot not found in DB")

    slot_id = db_slot["slot_id"]

    print(f" Found slot: {slot_id}")
    print(db_slot)

    SAUDI_TZ = pytz.timezone("Asia/Riyadh")
    UTC = pytz.utc
    utc_time_naive = db_slot["start_time"]
    utc_time = UTC.localize(utc_time_naive)
    utc_time.astimezone(SAUDI_TZ)
    User_time_zone = patient["region"]
    user_tz = pytz.timezone(User_time_zone)
    user_time = utc_time.astimezone(user_tz)

    await db.slots_new_auto.update_one(
        {"slot_id": appointment["slot_id"]}, {"$set": {"available": True}}
    )
    await db.appointments.update_one(
        {"appointment_id": appointment["appointment_id"]},
        {
            "$set": {
                "slot_id": slot_id,
                "date": utc_time.strftime("%d-%m-%Y"),
                "time": utc_time.strftime("%I:%M %p"),
            }
        },
    )
    await db.slots_new_auto.update_one(
        {"slot_id": slot_id}, {"$set": {"available": False}}
    )

    name_obj = patient.get("name", {})
    if isinstance(name_obj, dict):
        customer_name = (
            " ".join(name_obj.get("given", [])) + " " + name_obj.get("family", "")
        )
        customer_name = customer_name.strip()
    else:
        customer_name = str(name_obj)
    if not customer_name:
        customer_name = "Patient"

    html_body = get_appointment_html(
        customer_name=customer_name,
        status_title="Appointment Rescheduled",
        appointment_id=appointment["appointment_id"],
        date=user_time.strftime("%d-%m-%Y"),
        time=user_time.strftime("%I:%M %p"),
        doctor_id=db_slot["doctor_id"],
        extra_text="Your appointment has been rescheduled.",
    )
    sms_body = get_appointment_sms(
        customer_name=customer_name,
        status_title="Appointment Rescheduled",
        appointment_id=appointment["appointment_id"],
        date=user_time.strftime("%d-%m-%Y"),
        time=user_time.strftime("%I:%M %p"),
        doctor_id=db_slot["doctor_id"],
        extra_text="Your appointment has been rescheduled.",
    )
    notify_patient(
        patient=patient,
        subject="Emma Healthcare - Appointment Rescheduled",
        email_body=html_body,
        sms_body=sms_body,
    )
    create_audit_log(
        tenant_id=appointment["tenant_id"],
        hospital_name=appointment.get("hospital_name"),
        actor=EMMA_ACTOR,
        action="RESCHEDULE",
        entity="APPOINTMENT",
        entity_id=appointment["appointment_id"],
        status="SUCCESS",
        metadata={
            "appointment_id": appointment["appointment_id"],
            "patient_id": appointment["patient_id"],
            "old_date": post_data.get("old_date"),
            "new_date": post_data.get("new_date"),
            "specialty": post_data.get("specialty"),
        },
    )
    return {
        "appointment_id": appointment["appointment_id"],
        "message": "Appointment rescheduled successfully",
        "new_date": utc_time.strftime("%d-%m-%Y"),
        "new_time": utc_time.strftime("%I:%M %p"),
        "new_slot_id": slot_id,
    }


async def reschedule_appointment(
    request: Request, body: RescheduleRequest, db=Depends(get_db)
):
    post_data = await request.json()

    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    return await _reschedule_appointment_core(post_data, db)


async def add_to_waitlist(request: Request, body: WaitlistRequest, db=Depends(get_db)):
    post_data = await request.json()

    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    print(post_data)
    required_fields = ["patient_id", "specialty"]
    if not all(field in post_data for field in required_fields):
        missing = [f for f in required_fields if f not in post_data]
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Missing required fields: {', '.join(missing)}",
        )

    patient_id = post_data["patient_id"]
    specialty = post_data["specialty"].upper()
    print(patient_id, specialty)
    doctor_id = post_data.get("doctor_id")

    temp_patient = await db.patient_enc.find_one({"_id": patient_id})
    if not temp_patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    tenant_id = temp_patient.get("tenant_id")
    if not tenant_id:
        raise HTTPException(status_code=400, detail="Patient tenant_id not found")

    patient_collection = get_patient_collection(tenant_id)

    patient = patient_collection.find_one({"_id": patient_id})
    if not patient:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Patient not found"
        )

    query = {"patient_id": patient_id, "specialty": specialty, "status": "waiting"}
    if doctor_id:
        query["doctor_id"] = doctor_id

    existing = await db.waitlist.find_one(query)

    if existing:

        await db.waitlist.delete_one({"_id": existing["_id"]})
        print(f"Removed stale waitlist entry {existing['_id']} for retry.")

    waitlist_id = f"WL{random.randint(100000, 999999)}"

    waitlist_doc = {
        "_id": waitlist_id,
        "patient_id": patient_id,
        "specialty": specialty.upper(),
        "status": "waiting",
        "created_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
    }

    if doctor_id:
        waitlist_doc["doctor_id"] = doctor_id

    await db.waitlist.insert_one(waitlist_doc)
    create_audit_log(
        tenant_id=patient.get("tenant_id"),
        hospital_name=None,
        actor=EMMA_ACTOR,
        action="CREATE",
        entity="WAITLIST",
        entity_id=waitlist_id,
        status="SUCCESS",
        metadata={"waitlist_id": waitlist_id, "patient_id": patient_id},
    )

    name_obj = patient.get("name", {})
    if isinstance(name_obj, dict):
        customer_name = (
            " ".join(name_obj.get("given", [])) + " " + name_obj.get("family", "")
        )
        customer_name = customer_name.strip()
    else:
        customer_name = str(name_obj)
    if not customer_name:
        customer_name = "Patient"

    html_body = get_appointment_html(
        customer_name=customer_name,
        status_title="Waitlist Confirmation",
        appointment_id=waitlist_id,
        date="N/A",
        time="Waiting",
        extra_text=f"You have been successfully added to the waitlist for <strong>{specialty}</strong>. We will notify you as soon as a slot becomes available.",
    )
    sms_body = get_appointment_sms(
        customer_name=customer_name,
        status_title="Waitlist Confirmation",
        appointment_id=waitlist_id,
        date="N/A",
        time="Waiting",
        extra_text=f"You have been added to the waitlist for {specialty}. We will notify you as soon as a slot becomes available.",
    )
    notify_patient(
        patient=patient,
        subject="Waitlist Confirmation",
        email_body=html_body,
        sms_body=sms_body,
    )

    email_body = "No immediate slots available."
    slot_id_found = "N/A"

    return {
        "waitlist_id": waitlist_id,
        "message": "Added to waitlist successfully",
        "email-body": email_body,
        "slot_id": slot_id_found,
    }


async def offer_waitlist_slot(
    request: Request, body: WaitlistOfferRequest, db=Depends(get_db)
):
    post_data = await request.json()

    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    try:
        print("Offer waitlist slot request:", post_data)
        required_fields = ["waitlist_id"]

        if not all(field in post_data for field in required_fields):
            missing = [f for f in required_fields if f not in post_data]
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Missing required fields: {', '.join(missing)}",
            )
        waitlist_id = post_data["waitlist_id"]

        waitlist = await db.waitlist.find_one(
            {"_id": waitlist_id, "status": "notified"}
        )
        if not waitlist:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Waitlist entry not found or already processed",
            )

        print("Found waitlist entry:", waitlist)

        temp_patient = await db.patient_enc.find_one({"_id": waitlist["patient_id"]})
        if not temp_patient:
            raise HTTPException(status_code=404, detail="Patient not found")

        tenant_id = temp_patient.get("tenant_id")
        if not tenant_id:
            raise HTTPException(status_code=400, detail="Patient tenant_id not found")

        patient_collection = get_patient_collection(tenant_id)
        patient = patient_collection.find_one({"_id": waitlist["patient_id"]})
        slot_id = waitlist["assigned_slot_id"]

        slot = await db.slots_new_auto.find_one(
            {"slot_id": slot_id, "reserved_for_waitlist": waitlist["patient_id"]}
        )
        if not slot:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Slot not available"
            )

        print("Found available slot:", slot)
        UTC = pytz.utc
        utc_time_naive = slot["start_time"]
        utc_time = UTC.localize(utc_time_naive)
        User_time_zone = patient["region"]
        user_tz = pytz.timezone(User_time_zone)
        user_time = utc_time.astimezone(user_tz)
        utc_time.astimezone(pytz.timezone("Asia/Riyadh"))

        appointment_request = {
            "patient_id": waitlist["patient_id"],
            "slot_id": slot_id,
            "doctor_id": slot["doctor_id"],
            "specialty": slot["specialty"],
            "date": user_time.strftime("%d-%m-%Y"),
            "time": user_time.strftime("%I:%M %p"),
            "payment": "later",
        }

        print("Booking appointment with:", appointment_request)

        try:

            booking_result = await _book_appointment_core(appointment_request, db)
            if booking_result.get("message") != "Appointment registered successfully":
                return {
                    "status": "error",
                    "message": booking_result["message"],
                    "details": str(booking_result.get("details", {})),
                }

            print("Appointment booked successfully:", booking_result)

            patient.get("email") if patient else None

            await db.waitlist.update_one(
                {"_id": waitlist_id},
                {
                    "$set": {
                        "status": "completed",
                        "appointment_id": booking_result["appointment_id"],
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
            )
            create_audit_log(
                tenant_id=patient.get("tenant_id"),
                hospital_name=None,
                actor=EMMA_ACTOR,
                action="AUTO_BOOK",
                entity="APPOINTMENT",
                entity_id=booking_result["appointment_id"],
                status="SUCCESS",
                metadata={
                    "from": "WAITLIST",
                    "waitlist_id": waitlist_id,
                    "patient_id": waitlist["patient_id"],
                },
            )

            if patient:
                try:

                    name_obj = patient.get("name", {})
                    if isinstance(name_obj, dict):
                        customer_name = (
                            " ".join(name_obj.get("given", []))
                            + " "
                            + name_obj.get("family", "")
                        )
                        customer_name = customer_name.strip()
                    else:
                        customer_name = str(name_obj)
                    if not customer_name:
                        customer_name = "Patient"

                    html_body = get_appointment_html(
                        customer_name=customer_name,
                        status_title="Waitlist Offering",
                        appointment_id=booking_result["appointment_id"],
                        date=user_time.strftime("%d-%m-%Y"),
                        time=user_time.strftime("%I:%M %p"),
                        doctor_id=slot["doctor_id"],
                        extra_text="A slot has become available and we have automatically reserved it for you! Please confirm your booking to complete the process.",
                    )
                    sms_body = get_appointment_sms(
                        customer_name=customer_name,
                        status_title="Waitlist Offering",
                        appointment_id=booking_result["appointment_id"],
                        date=user_time.strftime("%d-%m-%Y"),
                        time=user_time.strftime("%I:%M %p"),
                        doctor_id=slot["doctor_id"],
                        extra_text="A slot has become available and has been reserved for you. Please confirm to complete the booking.",
                    )
                    notify_patient(
                        patient=patient,
                        subject="Emma Healthcare - Appointment Booked from Waitlist",
                        email_body=html_body,
                        sms_body=sms_body,
                    )
                    print(
                        f"Sent confirmation notification to patient {patient.get('_id')}"
                    )
                except Exception as notify_error:
                    print(f"Warning: Failed to send notification: {str(notify_error)}")

            return {
                "status": "success",
                "message": "Appointment booked successfully from waitlist",
                "appointment_id": booking_result["appointment_id"],
                "next_step": "Please confirm your appointment to complete the booking",
            }

        except Exception as e:
            print(f"Failed to book appointment: {str(e)}")

            await db.waitlist.update_one(
                {"_id": waitlist_id},
                {"$set": {"error": str(e), "updated_at": datetime.now(timezone.utc)}},
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to book appointment: {str(e)}",
            )

    except HTTPException as http_exc:
        print(f"HTTP Error: {http_exc.status_code} {http_exc.detail}")
        raise
    except Exception as e:
        error_msg = f"Unexpected error: {str(e)}"
        print(f"Error: {error_msg}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=error_msg
        )


async def response_to_reminder(
    request: Request, body: ReminderResponseRequest, db=Depends(get_db)
):
    post_data = await request.json()

    if STRICT_VERIFY:
        valid = retell.verify(
            json.dumps(post_data, separators=(",", ":"), ensure_ascii=False),
            api_key=os.getenv("RETELL_API_KEY"),
            signature=request.headers.get("X-Retell-Signature"),
        )
        if not valid:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})

    appointment_id = post_data.get("appointment_id")
    response = post_data.get("response")

    if not all([appointment_id, response]):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="appointment_id and response are required",
        )

    valid_responses = ["confirm", "cancel", "reschedule"]
    if response not in valid_responses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid response. Must be one of: {', '.join(valid_responses)}",
        )

    appointment = await db.appointments.find_one({"appointment_id": appointment_id})
    if not appointment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Appointment not found"
        )

    if response == "confirm":

        await add_audit(
            "appointment_reminder_confirmed",
            f"Patient confirmed appointment {appointment_id}",
            db,
        )
        message = "Appointment confirmed"

    elif response == "cancel":

        await db.appointments.update_one(
            {"appointment_id": appointment_id}, {"$set": {"status": "cancelled"}}
        )

        if "slot_id" in appointment:
            await db.slots_new_auto.update_one(
                {"slot_id": appointment["slot_id"]}, {"$set": {"available": True}}
            )

            if "doctor_id" in appointment:
                await offer_slot_fifo(
                    appointment["slot_id"], appointment["doctor_id"], db
                )

        message = "Appointment cancelled"

    elif response == "reschedule":

        await add_audit(
            "appointment_reschedule_requested",
            f"Patient requested to reschedule appointment {appointment_id}",
            db,
        )
        message = "Reschedule requested. Please select a new time."

    return {"message": message}
