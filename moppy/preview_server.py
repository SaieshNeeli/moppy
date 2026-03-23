"""
preview_server.py
-----------------
Spins up a local HTTP server so browser diff buttons actually apply changes.
"""

import json
import socket
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        return s.getsockname()[1]


def _build_page(files: list[dict], port: int) -> str:
    import difflib

    differ = difflib.HtmlDiff(wrapcolumn=100)
    tab_buttons = ""
    tab_panels  = ""

    for i, f in enumerate(files):
        active         = "active" if i == 0 else ""
        name           = f["name"]
        original_lines = f["original"].splitlines()
        cleaned_lines  = f["cleaned"].splitlines()
        changed        = original_lines != cleaned_lines

        table = differ.make_table(
            original_lines, cleaned_lines,
            fromdesc="BEFORE", todesc="AFTER",
            context=True, numlines=3,
        )
        badge = (
            '<span class="badge changed">changed</span>'
            if changed
            else '<span class="badge unchanged">no changes</span>'
        )
        disabled = "" if changed else "disabled"

        tab_buttons += (
            f'<button class="tab-btn {active}" onclick="showTab({i})">'
            f'{Path(name).name} {badge}</button>\n'
        )
        tab_panels += (
            f'<div class="tab-panel {active}" id="panel-{i}">'
            f'<p class="file-path">{name}</p>'
            f'{table}'
            f'<div class="actions" id="actions-{i}">'
            f'  <button class="btn-accept" id="accept-{i}" onclick="decide({i},true)" {disabled}>'
            f'    ✓ Accept Changes</button>'
            f'  <button class="btn-reject" id="reject-{i}" onclick="decide({i},false)">'
            f'    ✗ Reject</button>'
            f'  <span class="status-msg" id="status-{i}"></span>'
            f'</div></div>\n'
        )

    files_json = json.dumps([
        {"name": f["name"], "changed": f["original"] != f["cleaned"]}
        for f in files
    ])

    # Count only files that actually have changes
    changeable_count = sum(1 for f in files if f["original"] != f["cleaned"])

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>moppy — Review Changes</title>
<style>
  *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
          background: #0d1117; color: #e6edf3; min-height: 100vh; }}

  header {{ background: #161b22; border-bottom: 1px solid #30363d;
            padding: 14px 28px; display: flex; align-items: center; gap: 14px;
            position: sticky; top: 0; z-index: 100; }}
  header h1 {{ font-size: 1.1rem; color: #58a6ff; }}
  header p  {{ font-size: 0.82rem; color: #8b949e; }}
  .counter  {{ font-size: 0.82rem; color: #8b949e; white-space: nowrap; }}

  .header-actions {{ margin-left: auto; display: flex; gap: 8px; align-items: center; }}
  .btn-accept-all {{
    background: #238636; color: #fff; border: none;
    padding: 7px 18px; border-radius: 6px; font-size: 0.88rem;
    cursor: pointer; font-weight: 600; }}
  .btn-accept-all:hover {{ background: #2ea043; }}
  .btn-reject-all {{
    background: transparent; color: #f85149; border: 1px solid #f85149;
    padding: 7px 18px; border-radius: 6px; font-size: 0.88rem; cursor: pointer; }}
  .btn-reject-all:hover {{ background: #2d0f0f; }}

  .tabs {{ display: flex; flex-wrap: wrap; gap: 4px;
           padding: 12px 28px 0; background: #161b22;
           border-bottom: 1px solid #30363d; }}
  .tab-btn {{ background: transparent; color: #8b949e; border: 1px solid transparent;
              padding: 7px 13px; border-radius: 6px 6px 0 0;
              cursor: pointer; font-size: 0.8rem;
              display: flex; align-items: center; gap: 7px; }}
  .tab-btn:hover  {{ color: #e6edf3; background: #21262d; }}
  .tab-btn.active {{ color: #e6edf3; border-color: #30363d;
                     border-bottom-color: #0d1117; background: #0d1117; }}
  .tab-btn.accepted {{ color: #3fb950 !important; }}
  .tab-btn.rejected  {{ color: #f85149 !important; }}

  .badge {{ font-size: 0.68rem; padding: 1px 6px; border-radius: 10px; font-weight: 600; }}
  .badge.changed   {{ background: #3d2b00; color: #d29922; }}
  .badge.unchanged {{ background: #1c2d1e; color: #3fb950; }}

  .tab-panel {{ display: none; padding: 20px 28px; }}
  .tab-panel.active {{ display: block; }}
  .file-path {{ font-family: monospace; font-size: 0.82rem;
                color: #8b949e; margin-bottom: 14px; }}

  table.diff {{ width: 100%; border-collapse: collapse;
                font-family: "Cascadia Code","Fira Code","JetBrains Mono",monospace;
                font-size: 0.76rem; border: 1px solid #30363d;
                border-radius: 8px; overflow: hidden; }}
  .diff_header, td.diff_header {{
    background: #161b22 !important; color: #58a6ff !important;
    padding: 5px 12px; text-align: center; font-weight: 600;
    border-bottom: 1px solid #30363d; }}
  td {{ padding: 1px 12px; vertical-align: top; white-space: pre; }}
  .diff_add  {{ background: #1c2d1e !important; color: #3fb950; }}
  .diff_chg  {{ background: #2d2209 !important; color: #d29922; }}
  .diff_sub  {{ background: #2d0f0f !important; color: #f85149; }}
  .diff_next {{ background: #161b22; color: #30363d; }}
  td:nth-child(1), td:nth-child(4) {{
    color: #484f58; text-align: right; width: 40px;
    user-select: none; border-right: 1px solid #21262d; }}

  .actions {{ display: flex; align-items: center; gap: 10px; margin-top: 14px; }}
  .btn-accept {{
    background: #238636; color: #fff; border: none;
    padding: 8px 20px; border-radius: 6px; cursor: pointer;
    font-size: 0.88rem; font-weight: 600; }}
  .btn-accept:hover:not(:disabled) {{ background: #2ea043; }}
  .btn-accept:disabled {{ opacity: 0.35; cursor: default; }}
  .btn-reject {{
    background: transparent; color: #f85149; border: 1px solid #f85149;
    padding: 8px 20px; border-radius: 6px; cursor: pointer; font-size: 0.88rem; }}
  .btn-reject:hover:not(:disabled) {{ background: #2d0f0f; }}
  .btn-reject:disabled {{ opacity: 0.35; cursor: default; }}

  .status-msg {{ font-size: 0.85rem; padding: 6px 12px;
                 border-radius: 6px; display: none; }}
  .status-msg.loading  {{ background: #1c2233; color: #58a6ff;  display: inline-block; }}
  .status-msg.accepted {{ background: #1c2d1e; color: #3fb950;  display: inline-block; }}
  .status-msg.rejected {{ background: #2d0f0f; color: #f85149;  display: inline-block; }}
  .status-msg.error    {{ background: #2d0f0f; color: #ffa198;  display: inline-block; }}

  #done-banner {{
    display: none; position: fixed; bottom: 24px;
    left: 50%; transform: translateX(-50%);
    background: #1c2d1e; color: #3fb950; border: 1px solid #3fb950;
    padding: 14px 28px; border-radius: 10px; font-size: 1rem;
    font-weight: 600; z-index: 999; box-shadow: 0 4px 20px rgba(0,0,0,0.5); }}
</style>
</head>
<body>

<header>
  <div>
    <h1>🧹 moppy — Review Changes</h1>
    <p>Accept or reject each file. Changes are written immediately when you click Accept.</p>
  </div>
  <div class="header-actions">
    <span class="counter" id="counter">0 / {changeable_count} decided</span>
    <button class="btn-reject-all" onclick="decideAll(false)">✗ Reject All</button>
    <button class="btn-accept-all" onclick="decideAll(true)">✓ Accept All</button>
  </div>
</header>

<div class="tabs">{tab_buttons}</div>
<div id="panels">{tab_panels}</div>
<div id="done-banner">✓ All files processed — you can close this tab.</div>

<script>
  const PORT             = {port};
  const FILES            = {files_json};
  const CHANGEABLE_COUNT = {changeable_count};
  let   decidedCount     = 0;
  const decided          = new Set();

  function showTab(i) {{
    document.querySelectorAll('.tab-btn').forEach((b,j)   => b.classList.toggle('active', i===j));
    document.querySelectorAll('.tab-panel').forEach((p,j) => p.classList.toggle('active', i===j));
  }}

  function updateCounter() {{
    document.getElementById('counter').textContent =
      decidedCount + ' / ' + CHANGEABLE_COUNT + ' decided';
  }}

  async function decide(i, accept) {{
    if (decided.has(i)) return;   // prevent double-click

    const acceptBtn = document.getElementById('accept-' + i);
    const rejectBtn = document.getElementById('reject-' + i);
    const statusEl  = document.getElementById('status-' + i);
    const tabBtn    = document.querySelectorAll('.tab-btn')[i];

    // Disable buttons immediately to prevent double submit
    acceptBtn.disabled = true;
    rejectBtn.disabled = true;
    statusEl.className = 'status-msg loading';
    statusEl.textContent = accept ? '⏳ Applying...' : '⏳ Rejecting...';

    try {{
      const res = await fetch('http://localhost:' + PORT + '/decide', {{
        method:  'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body:    JSON.stringify({{ index: i, accept: accept }})
      }});

      if (!res.ok) {{
        throw new Error('Server returned ' + res.status);
      }}

      const data = await res.json();

      if (data.ok) {{
        decided.add(i);
        decidedCount++;
        updateCounter();

        if (accept) {{
          statusEl.className   = 'status-msg accepted';
          statusEl.textContent = '✓ Changes written to disk';
          tabBtn.classList.add('accepted');
        }} else {{
          statusEl.className   = 'status-msg rejected';
          statusEl.textContent = '✗ File unchanged';
          tabBtn.classList.add('rejected');
        }}

        // Only show done banner + signal shutdown when ALL changed files are decided
        if (decidedCount >= CHANGEABLE_COUNT) {{
          document.getElementById('done-banner').style.display = 'block';
          setTimeout(() => {{
            fetch('http://localhost:' + PORT + '/done', {{ method: 'POST' }})
              .catch(() => {{}});
          }}, 800);   // small delay so user sees the banner
        }}

      }} else {{
        throw new Error(data.error || 'Unknown error');
      }}

    }} catch(e) {{
      statusEl.className   = 'status-msg error';
      statusEl.textContent = '⚠ ' + e.message;
      // Re-enable buttons so user can retry
      acceptBtn.disabled = !decided.has(i);
      rejectBtn.disabled = !decided.has(i);
    }}
  }}

  function decideAll(accept) {{
    FILES.forEach((f, i) => {{
      if (f.changed && !decided.has(i)) decide(i, accept);
    }});
  }}
</script>
</body>
</html>"""


def run_preview_server(files: list[dict]) -> dict:
    """Start server, open browser, wait for all decisions, return summary."""
    from moppy.formatter import format_python_file

    port           = _find_free_port()
    page_html      = _build_page(files, port)
    changeable     = sum(1 for f in files if f["original"] != f["cleaned"])

    results        = {"accepted": [], "rejected": [], "failed": []}
    decided_count  = [0]
    shutdown_event = threading.Event()

    # If nothing changed, shut down immediately
    if changeable == 0:
        import click
        click.echo("  (no changes to review)")
        return results

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass   # suppress access logs

        def _cors(self):
            self.send_header("Access-Control-Allow-Origin",  "*")
            self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")

        def _json(self, data: dict, status: int = 200):
            body = json.dumps(data).encode()
            self.send_response(status)
            self._cors()
            self.send_header("Content-Type",   "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.end_headers()

        def do_GET(self):
            if urlparse(self.path).path in ("/", "/index.html"):
                body = page_html.encode("utf-8")
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type",   "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            route = urlparse(self.path).path

            if route == "/decide":
                length = int(self.headers.get("Content-Length", 0))
                body   = json.loads(self.rfile.read(length))
                idx    = body["index"]
                accept = body["accept"]
                entry  = files[idx]
                fpath  = Path(entry["name"])

                if accept:
                    try:
                        fpath.write_text(entry["cleaned"], encoding="utf-8")
                        fmt = format_python_file(fpath)
                        if any(not ok for ok, _ in fmt.values()):
                            results["failed"].append(str(fpath))
                            self._json({"ok": False, "error": "Formatter (black/isort) failed"})
                        else:
                            results["accepted"].append(str(fpath))
                            self._json({"ok": True})
                    except Exception as e:
                        results["failed"].append(str(fpath))
                        self._json({"ok": False, "error": str(e)})
                else:
                    results["rejected"].append(str(fpath))
                    self._json({"ok": True})

                decided_count[0] += 1
                # Shutdown only after ALL changeable files decided
                if decided_count[0] >= changeable:
                    threading.Thread(
                        target=shutdown_event.set, daemon=True
                    ).start()

            elif route == "/done":
                self.send_response(204)
                self._cors()
                self.end_headers()
                shutdown_event.set()

            else:
                self.send_response(404)
                self.end_headers()

    server        = HTTPServer(("localhost", port), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    webbrowser.open(f"http://localhost:{port}")

    import click
    click.echo(click.style(f"  [*] Browser opened → http://localhost:{port}", fg="cyan"))
    click.echo(click.style(
        f"  [*] {changeable} file(s) to review. "
        "Waiting for your decisions in the browser...\n",
        fg="bright_black"
    ))

    shutdown_event.wait()    # block until all files are decided
    server.shutdown()
    return results