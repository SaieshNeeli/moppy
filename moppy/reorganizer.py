"""
reorganizer.py — reorders top-level statements.
Spacing is intentionally minimal here; black/isort fix it in the next step.
"""

import ast
from typing import Optional

_SCHEMA_BASES = {
    "BaseModel", "BaseSettings", "TypedDict", "Schema",
    "BaseSchema", "SQLModel", "DeclarativeBase", "Base",
}
_SETUP_CALL_NAMES = {
    "load_dotenv", "configure", "setup", "init", "init_app",
    "basicConfig", "setup_logging", "configure_logging",
}
_NEEDS_TWO_BLANK = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _is_schema_class(node: ast.ClassDef) -> bool:
    for dec in node.decorator_list:
        if isinstance(dec, ast.Name) and dec.id == "dataclass":
            return True
        if isinstance(dec, ast.Attribute) and dec.attr == "dataclass":
            return True
    for base in node.bases:
        name = (base.id if isinstance(base, ast.Name)
                else base.attr if isinstance(base, ast.Attribute) else "")
        if name in _SCHEMA_BASES:
            return True
    return False


def _is_setup_call(node: ast.Expr) -> bool:
    call = node.value
    if not isinstance(call, ast.Call):
        return False
    func = call.func
    name = (func.id if isinstance(func, ast.Name)
            else func.attr if isinstance(func, ast.Attribute) else "")
    return name in _SETUP_CALL_NAMES


def _is_main_block(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    if not isinstance(test, ast.Compare):
        return False
    if not (isinstance(test.left, ast.Name) and test.left.id == "__name__"):
        return False
    return (len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq)
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value == "__main__")


def _get_segment(source_lines: list, node: ast.AST) -> Optional[str]:
    if not hasattr(node, "end_lineno"):
        return None
    if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.decorator_list):
        start = node.decorator_list[0].lineno
    else:
        start = node.lineno
    return "".join(source_lines[start - 1 : node.end_lineno]).rstrip("\n")


def reorganize_source(source: str) -> str:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source

    lines = source.splitlines(keepends=True)
    buckets: dict = {
        "imports": [], "setup_calls": [], "variables": [],
        "schemas": [], "classes": [], "functions": [],
        "main": [], "other": [],
    }

    for node in tree.body:
        seg = _get_segment(lines, node)
        if seg is None:
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            buckets["imports"].append(seg)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            buckets["variables"].append(seg)
        elif isinstance(node, ast.ClassDef):
            buckets["schemas" if _is_schema_class(node) else "classes"].append(seg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            buckets["functions"].append(seg)
        elif isinstance(node, ast.Expr):
            buckets["setup_calls" if _is_setup_call(node) else "other"].append(seg)
        elif _is_main_block(node):
            buckets["main"].append(seg)
        else:
            buckets["other"].append(seg)

    order = ["imports", "setup_calls", "variables", "schemas",
             "classes", "functions", "main", "other"]

    # Join imports with single newline (no blank lines — isort fixes grouping)
    # Join everything else with double newline (black fixes to 2 where needed)
    sections = []
    for key in order:
        items = buckets[key]
        if not items:
            continue
        sep = "\n" if key == "imports" else "\n\n"
        sections.append(sep.join(items))

    result = "\n\n".join(sections) + "\n"

    try:
        ast.parse(result)
    except SyntaxError as exc:
        import click
        click.echo(click.style(
            f"  [!] Reorganize skipped ({exc.msg} at line {exc.lineno}).",
            fg="yellow"))
        return source

    return result