"""
differ.py
---------
Generate diffs between original and cleaned source code.
Supports:
  - Colored unified diff for terminal display
  - Side-by-side HTML diff for browser review
"""

import difflib
import os
import tempfile
import webbrowser
from pathlib import Path


def get_unified_diff(original: str, cleaned: str, filename: str) -> list[str]:
    """Return a list of unified diff lines (with +/- markers)."""
    return list(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            cleaned.splitlines(keepends=True),
            fromfile=f"BEFORE  {filename}",
            tofile=f"AFTER   {filename}",
            lineterm="",
        )
    )


def print_colored_diff(diff_lines: list[str]) -> None:
    """Print a unified diff with colors in the terminal."""
    import click

    if not diff_lines:
        click.echo(click.style("  (no changes)", fg="bright_black"))
        return

    for line in diff_lines:
        if line.startswith("+++") or line.startswith("---"):
            click.echo(click.style(line, fg="cyan", bold=True))
        elif line.startswith("+"):
            click.echo(click.style(line, fg="green"))
        elif line.startswith("-"):
            click.echo(click.style(line, fg="red"))
        elif line.startswith("@@"):
            click.echo(click.style(line, fg="magenta"))
        else:
            click.echo(line)


def build_html_diff(files: list[dict]) -> str:
    """
    Build a full side-by-side HTML diff page for multiple files.
    Each entry in `files` is: {"name": str, "original": str, "cleaned": str}
    """
    differ = difflib.HtmlDiff(wrapcolumn=100)

    tab_buttons = ""
    tab_panels = ""

    for i, f in enumerate(files):
        active = "active" if i == 0 else ""
        name = f["name"]
        original_lines = f["original"].splitlines(keepends=False)
        cleaned_lines  = f["cleaned"].splitlines(keepends=False)

        table = differ.make_table(
            original_lines,
            cleaned_lines,
            fromdesc="BEFORE",
            todesc="AFTER",
            context=True,
            numlines=3,
        )

        changed = original_lines != cleaned_lines
        badge = (
            '<span class="badge changed">changed</span>'
            if changed
            else '<span class="badge unchanged">unchanged</span>'
        )

        tab_buttons += f'<button class="tab-btn {active}" onclick="showTab({i})">{Path(name).name} {badge}</button>\n'
        tab_panels  += f'<div class="tab-panel {active}" id="panel-{i}"><h2 class="file-title">{name}</h2>{table}</div>\n'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>moppy — Diff Preview</title>
<style>
  *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}

  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    background: #0d1117;
    color: #e6edf3;
    min-height: 100vh;
  }}

  header {{
    background: #161b22;
    border-bottom: 1px solid #30363d;
    padding: 16px 32px;
    display: flex;
    align-items: center;
    gap: 16px;
    position: sticky;
    top: 0;
    z-index: 100;
  }}

  header h1 {{ font-size: 1.2rem; color: #58a6ff; }}
  header p  {{ font-size: 0.85rem; color: #8b949e; }}

  .accept-all {{
    margin-left: auto;
    background: #238636;
    color: #fff;
    border: none;
    padding: 8px 20px;
    border-radius: 6px;
    font-size: 0.9rem;
    cursor: pointer;
    font-weight: 600;
  }}
  .accept-all:hover {{ background: #2ea043; }}

  .tabs {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    padding: 16px 32px 0;
    background: #161b22;
    border-bottom: 1px solid #30363d;
  }}

  .tab-btn {{
    background: transparent;
    color: #8b949e;
    border: 1px solid transparent;
    padding: 8px 14px;
    border-radius: 6px 6px 0 0;
    cursor: pointer;
    font-size: 0.82rem;
    display: flex;
    align-items: center;
    gap: 8px;
  }}
  .tab-btn:hover  {{ color: #e6edf3; background: #21262d; }}
  .tab-btn.active {{ color: #e6edf3; border-color: #30363d; border-bottom-color: #0d1117; background: #0d1117; }}

  .badge {{
    font-size: 0.7rem;
    padding: 1px 6px;
    border-radius: 10px;
    font-weight: 600;
  }}
  .badge.changed   {{ background: #3d2b00; color: #d29922; }}
  .badge.unchanged {{ background: #1c2d1e; color: #3fb950; }}

  .tab-panel {{ display: none; padding: 24px 32px; }}
  .tab-panel.active {{ display: block; }}

  .file-title {{
    font-size: 0.9rem;
    color: #8b949e;
    margin-bottom: 16px;
    font-weight: 400;
    font-family: monospace;
  }}

  /* difflib table overrides */
  table.diff {{
    width: 100%;
    border-collapse: collapse;
    font-family: "Cascadia Code", "Fira Code", "JetBrains Mono", monospace;
    font-size: 0.78rem;
    border: 1px solid #30363d;
    border-radius: 8px;
    overflow: hidden;
  }}

  .diff_header, td.diff_header {{
    background: #161b22 !important;
    color: #58a6ff !important;
    padding: 6px 12px;
    text-align: center;
    font-weight: 600;
    border-bottom: 1px solid #30363d;
  }}

  td {{ padding: 1px 12px; vertical-align: top; white-space: pre; }}

  .diff_add    {{ background: #1c2d1e !important; color: #3fb950; }}
  .diff_chg    {{ background: #2d2209 !important; color: #d29922; }}
  .diff_sub    {{ background: #2d0f0f !important; color: #f85149; }}
  .diff_next   {{ background: #161b22; color: #30363d; }}

  td:nth-child(1), td:nth-child(4) {{   /* line numbers */
    color: #484f58;
    text-align: right;
    width: 40px;
    user-select: none;
    border-right: 1px solid #21262d;
  }}

  tr:hover td {{ background: rgba(255,255,255,0.02); }}

  .actions {{
    display: flex;
    gap: 10px;
    margin-top: 16px;
  }}

  .btn-accept {{
    background: #238636;
    color: #fff;
    border: none;
    padding: 8px 20px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 0.88rem;
    font-weight: 600;
  }}
  .btn-accept:hover {{ background: #2ea043; }}
  .btn-accept.done  {{ background: #1c2d1e; color: #3fb950; cursor: default; }}

  .btn-reject {{
    background: transparent;
    color: #f85149;
    border: 1px solid #f85149;
    padding: 8px 20px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 0.88rem;
  }}
  .btn-reject:hover {{ background: #2d0f0f; }}
  .btn-reject.done  {{ opacity: 0.4; cursor: default; }}

  .status-msg {{
    font-size: 0.85rem;
    padding: 8px 12px;
    border-radius: 6px;
    display: none;
  }}
  .status-msg.accepted {{ background: #1c2d1e; color: #3fb950; display: block; }}
  .status-msg.rejected {{ background: #2d0f0f; color: #f85149; display: block; }}
</style>
</head>
<body>

<header>
  <div>
    <h1>🧹 moppy — Diff Preview</h1>
    <p>Review changes before applying. Accept or reject each file individually.</p>
  </div>
  <button class="accept-all" onclick="acceptAll()">✓ Accept All Changes</button>
</header>

<div class="tabs">
{tab_buttons}
</div>

<div id="panels">
{tab_panels}
</div>

<script>
  // Inject per-panel action buttons
  document.querySelectorAll('.tab-panel').forEach((panel, i) => {{
    const actions = document.createElement('div');
    actions.className = 'actions';
    actions.innerHTML = `
      <button class="btn-accept" id="accept-${{i}}" onclick="acceptFile(${{i}})">✓ Accept Changes</button>
      <button class="btn-reject" id="reject-${{i}}" onclick="rejectFile(${{i}})">✗ Reject Changes</button>
      <span class="status-msg" id="status-${{i}}"></span>
    `;
    panel.appendChild(actions);
  }});

  function showTab(i) {{
    document.querySelectorAll('.tab-btn').forEach((b, j) => b.classList.toggle('active', i === j));
    document.querySelectorAll('.tab-panel').forEach((p, j) => p.classList.toggle('active', i === j));
  }}

  const decisions = {{}};

  function acceptFile(i) {{
    decisions[i] = 'accepted';
    document.getElementById(`status-${{i}}`).textContent = '✓ Marked as accepted — run moppy without --preview to apply.';
    document.getElementById(`status-${{i}}`).className = 'status-msg accepted';
    document.getElementById(`accept-${{i}}`).classList.add('done');
    document.getElementById(`reject-${{i}}`).classList.add('done');
  }}

  function rejectFile(i) {{
    decisions[i] = 'rejected';
    document.getElementById(`status-${{i}}`).textContent = '✗ Marked as rejected — this file will be skipped.';
    document.getElementById(`status-${{i}}`).className = 'status-msg rejected';
    document.getElementById(`accept-${{i}}`).classList.add('done');
    document.getElementById(`reject-${{i}}`).classList.add('done');
  }}

  function acceptAll() {{
    document.querySelectorAll('.tab-panel').forEach((_, i) => acceptFile(i));
  }}
</script>
</body>
</html>"""


def open_html_diff(files: list[dict]) -> None:
    """Write the HTML diff to a temp file and open it in the browser."""
    html = build_html_diff(files)
    tmp = tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".html",
        prefix="moppy_diff_",
        delete=False,
        encoding="utf-8",
    )
    tmp.write(html)
    tmp.close()
    webbrowser.open(f"file://{tmp.name}")
    return tmp.name