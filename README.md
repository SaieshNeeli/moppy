# Moppy 🧹

A CLI tool that cleans and restructures Python source files.

## What it does

| Step | Action |
|------|--------|
| 1 | Remove `#` inline comments (`--remove-comments`) |
| 2 | Remove docstrings (`--remove-docstrings`) |
| 3 | Reorder code structure (`--reorganize`) |
| 4 | Auto-format with **black**, **isort**, **autoflake** |

### Code order after `--reorganize`

```
imports          →  import / from … import
variables        →  module-level constants and assignments
schemas/models   →  dataclasses, Pydantic BaseModel, TypedDict …
classes          →  regular class definitions
functions        →  def / async def
other            →  if __name__ == "__main__", bare expressions …
```

---

## Install

```bash
pip install .
```

Or in editable / development mode:

```bash
pip install -e .
```

---

## Usage

```bash
# Clean a single file (format only)
moppy myfile.py

# Remove comments
moppy myfile.py --remove-comments

# Remove comments + docstrings + reorder structure
moppy myfile.py --remove-comments --remove-docstrings --reorganize

# Clean an entire directory recursively
moppy ./src --reorganize

# Only current directory, no sub-folders
moppy ./src --no-recursive

# Preview changes without writing any files
moppy ./src --dry-run --reorganize
```

---

## Options

| Flag | Description |
|------|-------------|
| `--remove-comments` | Strip all `#` comments |
| `--remove-docstrings` | Strip all docstrings |
| `--reorganize` | Reorder top-level statements |
| `--dry-run` | Show results without modifying files |
| `--recursive / --no-recursive` | Recurse into sub-directories (default: on) |

---

## Dependencies

- [click](https://click.palletsprojects.com/) — CLI framework  
- [black](https://black.readthedocs.io/) — code formatter  
- [isort](https://pycqa.github.io/isort/) — import sorter  
- [autoflake](https://github.com/PyCQA/autoflake) — unused import/variable remover

## PyPI badge

[![PyPI](https://img.shields.io/pypi/v/moppy-tool)](https://pypi.org/project/moppy-tool/)
[![Python](https://img.shields.io/pypi/pyversions/moppy-tool)](https://pypi.org/project/moppy-tool/)
