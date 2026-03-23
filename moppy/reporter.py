"""
reporter.py
-----------
Pretty-print helpers for the CLI.
"""

import click

from moppy import __version__


def print_header() -> None:
    w = 32
    border = "═" * w
    title  = f"  Moppy v{__version__}  ".center(w)
    click.echo(click.style(f"\n╔{border}╗", fg="cyan", bold=True))
    click.echo(click.style(f"║{title}║", fg="cyan", bold=True))
    click.echo(click.style(f"╚{border}╝\n", fg="cyan", bold=True))


def print_file_result(path, *, success: bool = False, skipped: bool = False) -> None:
    if skipped:
        click.echo(click.style(f"  [~] {path}", fg="yellow"))
    elif success:
        click.echo(click.style(f"  [✓] {path}", fg="green"))
    else:
        click.echo(click.style(f"  [✗] {path}", fg="red"))


def print_summary(
    *,
    total: int,
    cleaned: int,
    skipped: int,
    failed: int,
    dry_run: bool,
) -> None:
    label = "  (dry-run — no files were modified)" if dry_run else ""
    click.echo(click.style("\n" + "─" * 40, fg="cyan"))
    click.echo(click.style(f"\n  Summary{label}", fg="cyan", bold=True))
    click.echo(f"  Total   : {total}")
    click.echo(click.style(f"  Cleaned : {cleaned}", fg="green"))
    click.echo(click.style(f"  Skipped : {skipped}", fg="yellow"))
    click.echo(
        click.style(f"  Failed  : {failed}", fg="red" if failed else "white")
    )
    click.echo()