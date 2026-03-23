"""
cli.py  —  Moppy command-line interface

Pipeline (always runs in this order):
  1. remove_comments   (if --remove-comments)
  2. remove_docstrings (if --remove-docstrings)
  3. reorganize        (if --reorganize)
  4. autoflake         (remove unused imports/vars)
  5. isort             (sort + group imports)
  6. black             (format)
  7. diff preview      (if --preview / --editor)
  8. write to disk     (if user accepts, or no preview mode)

This means the diff always shows the TRUE final result — no more
blank-line loops caused by showing pre-formatter output.
"""

import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Literal

import click

from moppy.cleaner import remove_comments as _remove_comments
from moppy.cleaner import remove_docstrings as _remove_docstrings
from moppy.editor_diff import detect_editor, open_diff_in_editor
from moppy.reorganizer import reorganize_source
from moppy.reporter import print_file_result, print_header, print_summary

Status = Literal["cleaned", "failed", "skipped", "rejected"]


# ─────────────────────────────────────────────────────────────
#  Full pipeline: transforms + formatters applied to a string
# ─────────────────────────────────────────────────────────────


def _hoist_imports(source: str) -> str:
    """
    Collect ALL import statements from anywhere in the file and move them
    to the top — before any other code. This ensures autoflake never drops
    imports that were placed at the bottom of the file.

    Docstrings and __future__ imports stay first (PEP 8).
    Does NOT reorder non-import code.
    """
    import ast

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source

    lines = source.splitlines(keepends=True)

    import_segs = []
    other_segs  = []
    future_segs = []

    for node in tree.body:
        if not hasattr(node, "end_lineno"):
            continue
        seg = "".join(lines[node.lineno - 1 : node.end_lineno]).rstrip("\n")

        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            future_segs.append(seg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            import_segs.append(seg)
        else:
            other_segs.append(seg)

    if not import_segs:
        return source  # nothing to move

    parts = []
    if future_segs:
        parts.append("\n".join(future_segs))
    if import_segs:
        parts.append("\n".join(import_segs))
    if other_segs:
        parts.append("\n\n".join(other_segs))

    return "\n\n".join(parts) + "\n"

def _run_pipeline(
    source: str,
    *,
    strip_comments: bool,
    strip_docstrings: bool,
    reorganize: bool,
) -> tuple[str, str | None]:
    """
    Apply all transforms + formatters to *source* in memory via a temp file.
    Returns (final_source, error_message).
    error_message is None on success.
    """
    # Step 1-3: text transforms
    result = source
    if strip_comments:
        result = _remove_comments(result)
    if strip_docstrings:
        result = _remove_docstrings(result)
    if reorganize:
        result = reorganize_source(result)

    # Step 4-6: write to temp file, run formatters
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".py", delete=False,
            encoding="utf-8", prefix="moppy_"
        ) as f:
            f.write(result)
            tmp = Path(f.name)

        # Step 1 — always hoist ALL imports to the top of the file
        #           (handles stray imports at bottom before autoflake runs)
        hoisted = _hoist_imports(tmp.read_text(encoding="utf-8"))
        tmp.write_text(hoisted, encoding="utf-8")

        tools = [
            [sys.executable, "-m", "isort", str(tmp)],
            [sys.executable, "-m", "black", "--quiet", str(tmp)],
            [sys.executable, "-m", "autoflake",
             "--in-place", "--remove-all-unused-imports",
             "--remove-unused-variables", str(tmp)],
            [sys.executable, "-m", "black", "--quiet", str(tmp)],
        ]

        for cmd in tools:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                tool_name = cmd[2].lstrip("-")  # e.g. "black"
                err = (r.stderr or r.stdout).strip()
                return source, f"{tool_name}: {err}"

        final = tmp.read_text(encoding="utf-8")
        return final, None

    except Exception as exc:
        return source, str(exc)

    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _is_meaningful_change(original: str, final: str) -> bool:
    """True if the two sources differ by more than trailing whitespace."""
    return original.strip() != final.strip()


# ─────────────────────────────────────────────────────────────
#  CLI
# ─────────────────────────────────────────────────────────────

@click.command()
@click.argument("path")
@click.option("--remove-comments",   "strip_comments",   is_flag=True, help="Remove all # inline comments.")
@click.option("--remove-docstrings", "strip_docstrings", is_flag=True, help="Remove all docstrings.")
@click.option("--reorganize",        is_flag=True,                     help="Reorder: imports → variables → schemas → classes → functions.")
@click.option("--preview",           is_flag=True,                     help="Show final diff in browser before writing.")
@click.option("--editor",            default=None,                     help="Show final diff in editor (vscode, cursor, vim …).")
@click.option("--no-browser",        is_flag=True,                     help="Terminal diff instead of browser (with --preview).")
@click.option("--dry-run",           is_flag=True,                     help="Run full pipeline but do not write any files.")
@click.option("--recursive/--no-recursive", default=True, show_default=True)
def main(
    path: str,
    strip_comments: bool,
    strip_docstrings: bool,
    reorganize: bool,
    preview: bool,
    editor: str | None,
    no_browser: bool,
    dry_run: bool,
    recursive: bool,
) -> None:
    """
    Moppy — Clean and format your Python files.

    \b
    The full pipeline always runs first (transforms + black + isort + autoflake),
    then the diff is shown. What you see in preview IS the final result.

    \b
    Examples:
      moppy myfile.py --remove-comments --reorganize
      moppy myfile.py --reorganize --preview
      moppy myfile.py --reorganize --preview --no-browser
      moppy myfile.py --reorganize --editor vscode
      moppy ./src --dry-run
    """
    print_header()

    use_editor = editor is not None
    target     = Path(path)

    # ── Collect files ─────────────────────────────────────────
    if target.is_file():
        if target.suffix != ".py":
            click.echo(click.style(f"[-] '{path}' is not a Python file.", fg="red"))
            return
        py_files = [target]
    elif target.is_dir():
        py_files = (list(target.rglob("*.py")) if recursive
                    else list(target.glob("*.py")))
        if not py_files:
            click.echo(click.style(f"[!] No Python files found in '{path}'", fg="yellow"))
            return
        click.echo(f"[*] Found {len(py_files)} Python file(s) in '{path}'\n")
    else:
        click.echo(click.style(f"[-] Path '{path}' does not exist.", fg="red"))
        return

    # ── Run full pipeline for every file first ────────────────
    click.echo(click.style("  [*] Running full pipeline...", fg="bright_black"))

    pipeline_results: list[dict] = []   # {file, original, final, error}
    for file in py_files:
        try:
            original = file.read_text(encoding="utf-8")
        except Exception as exc:
            pipeline_results.append({"file": file, "original": "", "final": "", "error": str(exc)})
            continue

        final, err = _run_pipeline(
            original,
            strip_comments=strip_comments,
            strip_docstrings=strip_docstrings,
            reorganize=reorganize,
        )
        pipeline_results.append({
            "file":     file,
            "original": original,
            "final":    final,
            "error":    err,
        })

    click.echo()

    cleaned_count = skipped_count = failed_count = rejected_count = 0

    # ═══════════════════════════════════════════════════════════
    #  DRY RUN — show summary only, write nothing
    # ═══════════════════════════════════════════════════════════
    if dry_run:
        for r in pipeline_results:
            if r["error"]:
                click.echo(click.style(f"  [-] {r['file']}: {r['error']}", fg="red"))
                failed_count += 1
            elif _is_meaningful_change(r["original"], r["final"]):
                click.echo(click.style(f"  [~] would change: {r['file']}", fg="yellow"))
                cleaned_count += 1
            else:
                click.echo(click.style(f"  (no change) {r['file']}", fg="bright_black"))
                skipped_count += 1

        print_summary(total=len(py_files), cleaned=cleaned_count,
                      skipped=skipped_count, failed=failed_count, dry_run=True)
        return

    # ═══════════════════════════════════════════════════════════
    #  BROWSER PREVIEW
    # ═══════════════════════════════════════════════════════════
    if preview and not no_browser and not use_editor:
        from moppy.preview_server import run_preview_server

        changed = [r for r in pipeline_results
                   if not r["error"] and _is_meaningful_change(r["original"], r["final"])]
        errors  = [r for r in pipeline_results if r["error"]]

        for r in errors:
            click.echo(click.style(f"  [-] {r['file']}: {r['error']}", fg="red"))
            failed_count += 1

        no_change = [r for r in pipeline_results
                     if not r["error"] and not _is_meaningful_change(r["original"], r["final"])]
        for r in no_change:
            click.echo(click.style(f"  (already clean) {r['file']}", fg="bright_black"))
            skipped_count += 1

        if not changed:
            click.echo(click.style("\n  ✓ All files already clean.\n", fg="green"))
            print_summary(total=len(py_files), cleaned=0,
                          skipped=skipped_count, failed=failed_count, dry_run=False)
            return

        entries = [{"name": str(r["file"]), "original": r["original"], "cleaned": r["final"]}
                   for r in changed]
        result  = run_preview_server(entries)

        click.echo()
        for f in result["accepted"]:
            print_file_result(Path(f), success=True)
            cleaned_count += 1
        for f in result["rejected"]:
            click.echo(click.style(f"  [~] {f} — rejected", fg="yellow"))
            rejected_count += 1
        for f in result["failed"]:
            print_file_result(Path(f), success=False)
            failed_count += 1

        print_summary(total=len(py_files), cleaned=cleaned_count,
                      skipped=skipped_count + rejected_count,
                      failed=failed_count, dry_run=False)
        return

    # ═══════════════════════════════════════════════════════════
    #  TERMINAL DIFF  (--preview --no-browser)
    # ═══════════════════════════════════════════════════════════
    if preview and no_browser:
        from moppy.differ import get_unified_diff, print_colored_diff

        for r in pipeline_results:
            file = r["file"]

            if r["error"]:
                click.echo(click.style(f"  [-] {file}: {r['error']}", fg="red"))
                failed_count += 1
                continue

            if not _is_meaningful_change(r["original"], r["final"]):
                click.echo(click.style(f"  (already clean) {file}", fg="bright_black"))
                skipped_count += 1
                continue

            click.echo(click.style(f"\n{'─'*60}", fg="cyan"))
            click.echo(click.style(f"  FILE: {file}", fg="cyan", bold=True))
            click.echo(click.style(f"{'─'*60}\n", fg="cyan"))

            diff = get_unified_diff(r["original"], r["final"], str(file))
            print_colored_diff(diff)
            click.echo()

            if click.confirm(
                click.style("  Accept these changes?", fg="yellow", bold=True),
                default=True
            ):
                file.write_text(r["final"], encoding="utf-8")
                cleaned_count += 1
                print_file_result(file, success=True)
            else:
                rejected_count += 1
                click.echo(click.style(f"  [~] {file} — rejected", fg="yellow"))

        print_summary(total=len(py_files), cleaned=cleaned_count,
                      skipped=skipped_count + rejected_count,
                      failed=failed_count, dry_run=False)
        return

    # ═══════════════════════════════════════════════════════════
    #  EDITOR DIFF  (--editor)
    # ═══════════════════════════════════════════════════════════
    if use_editor:
        detected     = detect_editor()
        editor_label = editor or (detected[0] if detected else None)
        if not detected and not editor:
            click.echo(click.style("  [!] No editor found. Use --preview instead.\n", fg="yellow"))
            use_editor = False
        else:
            click.echo(click.style(f"  [*] Editor: {editor_label}\n", fg="cyan"))

    if use_editor:
        for r in pipeline_results:
            file = r["file"]

            if r["error"]:
                click.echo(click.style(f"  [-] {file}: {r['error']}", fg="red"))
                failed_count += 1
                continue

            if not _is_meaningful_change(r["original"], r["final"]):
                click.echo(click.style(f"  (already clean) {file}", fg="bright_black"))
                skipped_count += 1
                continue

            click.echo(click.style(f"\n{'─'*60}", fg="cyan"))
            click.echo(click.style(f"  FILE: {file.name}", fg="cyan", bold=True))
            click.echo(click.style(f"{'─'*60}", fg="cyan"))
            launched, tmp_files = open_diff_in_editor(
                r["original"], r["final"], str(file), editor=editor
            )

            if not launched:
                click.echo(click.style(
                    "  [!] Could not open editor. Is 'code' on your PATH?\n"
                    "      Try: moppy myfile.py --preview --no-browser\n",
                    fg="red"
                ))
                failed_count += 1
                continue

            click.echo(click.style(
                "  Diff opened in editor  →  LEFT = BEFORE   RIGHT = AFTER\n"
                "  Review the diff, then answer below.\n",
                fg="cyan"
            ))

            try:
                if click.confirm(
                    click.style(f"  Apply changes to {file.name}?", fg="yellow", bold=True),
                    default=True
                ):
                    file.write_text(r["final"], encoding="utf-8")
                    cleaned_count += 1
                    print_file_result(file, success=True)
                else:
                    rejected_count += 1
                    click.echo(click.style(f"  [~] {file.name} -- rejected, file unchanged", fg="yellow"))
            finally:
                # Delete temp files now that the user has decided
                for tmp in tmp_files:
                    try:
                        tmp.unlink(missing_ok=True)
                    except Exception:
                        pass

        print_summary(total=len(py_files), cleaned=cleaned_count,
                      skipped=skipped_count + rejected_count,
                      failed=failed_count, dry_run=False)
        return

    # ═══════════════════════════════════════════════════════════
    #  NORMAL — write directly
    # ═══════════════════════════════════════════════════════════
    for r in pipeline_results:
        file = r["file"]

        if r["error"]:
            click.echo(click.style(f"  [-] {file}: {r['error']}", fg="red"))
            failed_count += 1
            print_file_result(file, success=False)
            continue

        if not _is_meaningful_change(r["original"], r["final"]):
            click.echo(click.style(f"  (already clean) {file}", fg="bright_black"))
            skipped_count += 1
            continue

        file.write_text(r["final"], encoding="utf-8")
        cleaned_count += 1
        print_file_result(file, success=True)

    print_summary(total=len(py_files), cleaned=cleaned_count,
                  skipped=skipped_count, failed=failed_count, dry_run=False)