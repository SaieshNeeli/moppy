"""
formatter.py
------------
Thin wrappers around black, isort, and autoflake.
Each tool is run as a subprocess so the package does not hard-depend on them
at import time — a missing tool produces a clear error instead of a crash.
"""

import subprocess
import sys
from pathlib import Path
from typing import Dict, Tuple


# (success: bool, error_message: str)
ToolResult = Tuple[bool, str]


def _run(cmd: list[str]) -> ToolResult:
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        return False, (result.stderr or result.stdout).strip()
    return True, ""


def format_python_file(path: Path) -> Dict[str, ToolResult]:
    """
    Run black → isort → autoflake on *path* in-place.
    Returns a dict mapping tool name → (success, error_message).
    """
    py = str(path)
    tools = {
        "autoflake": [
            sys.executable, "-m", "autoflake",
            "--in-place",
            "--remove-all-unused-imports",
            "--remove-unused-variables",
            py,
        ],
        "isort": [sys.executable, "-m", "isort", py],
        "black": [sys.executable, "-m", "black", "--quiet", py],
    }

    results: Dict[str, ToolResult] = {}
    for name, cmd in tools.items():
        results[name] = _run(cmd)

    return results