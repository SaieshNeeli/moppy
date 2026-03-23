"""
editor_diff.py
--------------
Opens a side-by-side diff in the user's code editor (non-blocking).
Temp files are kept alive until the caller explicitly deletes them —
this prevents "file not found" errors when the editor opens asynchronously.
"""

import shutil
import subprocess
import tempfile
from pathlib import Path


_EDITORS = {
    "vscode":   {"bins": ["code"],             "args": ["--diff"]},
    "cursor":   {"bins": ["cursor"],           "args": ["--diff"]},
    "windsurf": {"bins": ["windsurf"],         "args": ["--diff"]},
    "pycharm":  {"bins": ["pycharm", "charm"], "args": ["diff"]},
    "sublime":  {"bins": ["subl"],             "args": ["-n"]},
    "vim":      {"bins": ["vim"],              "args": ["-d"]},
    "nvim":     {"bins": ["nvim"],             "args": ["-d"]},
}


def detect_editor() -> tuple[str, str] | None:
    for key, cfg in _EDITORS.items():
        for binary in cfg["bins"]:
            path = shutil.which(binary)
            if path:
                return key, path
    return None


def open_diff_in_editor(
    original: str,
    cleaned: str,
    filename: str,
    editor: str | None = None,
) -> tuple[bool, list[Path]]:
    """
    Write before/after to temp files and open the editor diff (non-blocking).

    Returns:
        (success, [before_path, after_path])

    The caller is responsible for deleting the temp files AFTER
    the user has finished reviewing — not before.
    """
    stem   = Path(filename).stem
    suffix = Path(filename).suffix or ".py"

    # Write BEFORE temp file
    before_file = tempfile.NamedTemporaryFile(
        mode="w", suffix=suffix,
        prefix=f"{stem}_BEFORE_",
        delete=False, encoding="utf-8",
    )
    before_file.write(original)
    before_file.close()
    before_path = Path(before_file.name)

    # Write AFTER temp file
    after_file = tempfile.NamedTemporaryFile(
        mode="w", suffix=suffix,
        prefix=f"{stem}_AFTER_",
        delete=False, encoding="utf-8",
    )
    after_file.write(cleaned)
    after_file.close()
    after_path = Path(after_file.name)

    # Resolve editor binary
    editor_key = None
    editor_bin = None

    if editor:
        key = editor.lower().strip()
        cfg = _EDITORS.get(key)
        if cfg:
            for binary in cfg["bins"]:
                found = shutil.which(binary)
                if found:
                    editor_key = key
                    editor_bin = found
                    break
        if not editor_bin:
            found = shutil.which(editor)
            if found:
                editor_key = "vscode"
                editor_bin = found
    else:
        result = detect_editor()
        if result:
            editor_key, editor_bin = result

    if not editor_bin:
        # Clean up immediately if we can't open anything
        before_path.unlink(missing_ok=True)
        after_path.unlink(missing_ok=True)
        return False, []

    args = _EDITORS.get(editor_key, _EDITORS["vscode"])["args"]
    cmd  = [editor_bin] + args + [str(before_path), str(after_path)]

    try:
        # Non-blocking — editor opens while terminal prompt is shown
        subprocess.Popen(cmd)
        # Return paths so caller can delete them after user answers
        return True, [before_path, after_path]
    except FileNotFoundError:
        before_path.unlink(missing_ok=True)
        after_path.unlink(missing_ok=True)
        return False, []