"""
cleaner.py
----------
Remove comments and docstrings from Python source while preserving
the EXACT original spacing and formatting of all other code.
"""

import ast
import io
import tokenize
from typing import Set, Tuple


def remove_comments(source: str) -> str:
    """
    Remove all # inline comments while keeping original formatting intact.

    Instead of using tokenize.untokenize() (which recalculates spacing),
    we locate each comment token's column position and slice it out of
    the original source line directly — so spacing is never touched.
    """
    lines = source.splitlines(keepends=True)

    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except tokenize.TokenError:
        return source

    # Collect (line_index, col_start) for every COMMENT token
    # tokenize lines are 1-indexed; we store 0-indexed
    comment_cols: dict[int, int] = {}
    for tok_type, _, tok_start, _, _ in tokens:
        if tok_type == tokenize.COMMENT:
            line_idx = tok_start[0] - 1   # 0-indexed
            col      = tok_start[1]        # column where # starts
            # Keep the earliest comment on a line (should only be one)
            if line_idx not in comment_cols or col < comment_cols[line_idx]:
                comment_cols[line_idx] = col

    result = []
    for i, line in enumerate(lines):
        if i in comment_cols:
            col      = comment_cols[i]
            stripped = line[:col].rstrip()
            ending   = "\n" if line.endswith("\n") else ""
            # Only keep line if there's non-whitespace before the comment
            result.append(stripped + ending if stripped.strip() else ending)
        else:
            result.append(line)

    return "".join(result)


def _find_docstring_positions(source: str) -> Set[Tuple[int, int]]:
    """
    Use the AST to find the exact (lineno, col_offset) of real docstrings.
    A real docstring is the first Expr(Constant(str)) in a module/class/function.
    """
    positions: Set[Tuple[int, int]] = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return positions

    def _check(body):
        if not body:
            return
        first = body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
            if isinstance(first.value.value, str):
                positions.add((first.value.lineno, first.value.col_offset))

    _check(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _check(node.body)

    return positions


def remove_docstrings(source: str) -> str:
    """
    Remove only real docstrings (module / class / function level).
    All other strings (dict keys, return values, etc.) are untouched.
    Uses line-based removal to preserve original spacing.
    """
    docstring_positions = _find_docstring_positions(source)
    if not docstring_positions:
        return source

    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except tokenize.TokenError:
        return source

    # Find line ranges to blank out for each docstring token
    line_ranges_to_remove: list[Tuple[int, int]] = []
    for tok_type, _, tok_start, tok_end, _ in tokens:
        if tok_type == tokenize.STRING:
            lineno, col = tok_start
            if (lineno, col) in docstring_positions:
                line_ranges_to_remove.append((tok_start[0], tok_end[0]))

    if not line_ranges_to_remove:
        return source

    lines = source.splitlines(keepends=True)
    # Blank out the lines covered by each docstring
    for start_line, end_line in line_ranges_to_remove:
        for i in range(start_line - 1, end_line):
            lines[i] = ""

    return "".join(lines)