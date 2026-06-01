"""Rich-based terminal UI para gitresolve (modo simple, sin TUI)."""

from __future__ import annotations

import difflib
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from .models import ConflictFile, ConflictHunk, MergeContext, Resolution

console = Console()

_LEXER_MAP: dict[str, str] = {
    ".py": "python", ".js": "javascript", ".ts": "typescript",
    ".tsx": "typescript", ".jsx": "javascript", ".java": "java",
    ".go": "go", ".rs": "rust", ".rb": "ruby", ".php": "php",
    ".c": "c", ".cpp": "cpp", ".h": "c", ".cs": "csharp",
    ".swift": "swift", ".kt": "kotlin", ".yaml": "yaml",
    ".yml": "yaml", ".json": "json", ".toml": "toml",
    ".xml": "xml", ".html": "html", ".css": "css", ".sql": "sql",
    ".sh": "bash", ".md": "markdown",
}


def show_merge_context(ctx: MergeContext) -> None:
    text = Text()
    text.append(f"  {ctx.operation.upper()}  ", style="bold white on dark_blue")
    text.append("  ")
    text.append(ctx.incoming_branch or "desconocido", style="bold magenta")
    text.append("  → INTO →  ", style="dim")
    text.append(ctx.current_branch or "HEAD", style="bold green")
    text.append("  (base)", style="dim")
    if ctx.incoming_description:
        text.append(f'  "{ctx.incoming_description}"', style="dim italic")
    console.print(Panel(text, border_style="blue"))
    console.print()


def show_header(conflict_files: list[ConflictFile], provider: str, model: str) -> None:
    total = sum(len(cf.hunks) for cf in conflict_files)
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column("archivo", style="cyan")
    table.add_column("conflictos", style="yellow", justify="right")
    for cf in conflict_files:
        n = len(cf.hunks)
        table.add_row(cf.path, f"{n} conflicto{'s' if n != 1 else ''}")
    panel = Panel(
        table,
        title="[bold]gitresolve[/bold]",
        subtitle=f"[dim]{total} conflicto{'s' if total != 1 else ''} en {len(conflict_files)} archivo{'s' if len(conflict_files) != 1 else ''}[/dim]",
        border_style="blue",
    )
    console.print(panel)
    console.print(f"\n[dim]Proveedor:[/dim] [bold]{provider}[/bold] ({model})\n")


def show_conflict(hunk: ConflictHunk, file_index: int, total_files: int, hunk_index: int, total_hunks: int) -> None:
    lexer = _get_lexer(hunk.file_path)
    console.rule(
        f"[bold]Archivo {file_index}/{total_files}: {hunk.file_path}[/bold]  "
        f"[dim]Conflicto {hunk_index}/{total_hunks} (líneas {hunk.start_line + 1}-{hunk.end_line + 1})[/dim]"
    )
    console.print()

    ours_syntax = Syntax(hunk.ours_content.rstrip(), lexer, theme="monokai", line_numbers=True)
    console.print(Panel(ours_syntax, title=f"[red]ACTUAL ({hunk.ours_label}) — rama base[/red]", border_style="red"))

    theirs_syntax = Syntax(hunk.theirs_content.rstrip(), lexer, theme="monokai", line_numbers=True)
    console.print(Panel(theirs_syntax, title=f"[green]ENTRANTE ({hunk.theirs_label}) — feature[/green]", border_style="green"))


def show_resolution(resolution: Resolution) -> None:
    lexer = _get_lexer(resolution.hunk.file_path)
    conf_colors = {"alta": "green", "media": "yellow", "baja": "red", "high": "green", "medium": "yellow", "low": "red"}
    conf_color = conf_colors.get(resolution.confidence, "yellow")

    if resolution.analysis:
        a = resolution.analysis
        console.print()
        console.print(Panel(
            f"[bold green]Intención ACTUAL (base):[/bold green] {a.ours_intent}\n\n"
            f"[bold magenta]Intención ENTRANTE (feature):[/bold magenta] {a.theirs_intent}\n\n"
            f"[bold yellow]Por qué conflictúan:[/bold yellow] {a.conflict_reason}\n\n"
            + (f"[bold red]Riesgos:[/bold red] {', '.join(a.risk_areas)}\n\n" if a.risk_areas else "")
            + f"[bold cyan]Recomendación:[/bold cyan] {a.recommendation}",
            title="[bold blue]Análisis IA[/bold blue]",
            border_style="blue",
        ))

    suggestion_syntax = Syntax(resolution.resolved_content.rstrip(), lexer, theme="monokai", line_numbers=True)
    console.print(Panel(
        suggestion_syntax,
        title=f"[bold {conf_color}]CÓDIGO MERGEADO (confianza: {resolution.confidence})[/bold {conf_color}]",
        border_style=conf_color,
    ))

    console.print(f"\n[bold blue]Explicación:[/bold blue] {resolution.explanation}\n")
    _show_diff(resolution)


def _show_diff(resolution: Resolution) -> None:
    ours_lines = resolution.hunk.ours_content.splitlines(keepends=True)
    resolved_lines = resolution.resolved_content.splitlines(keepends=True)
    diff = difflib.unified_diff(ours_lines, resolved_lines, fromfile="actual", tofile="mergeado", lineterm="")

    diff_text = Text()
    for line in diff:
        line = line.rstrip("\n")
        if line.startswith("+++") or line.startswith("---"):
            diff_text.append(line + "\n", style="bold")
        elif line.startswith("@@"):
            diff_text.append(line + "\n", style="cyan")
        elif line.startswith("+"):
            diff_text.append(line + "\n", style="green")
        elif line.startswith("-"):
            diff_text.append(line + "\n", style="red")
        else:
            diff_text.append(line + "\n")

    if diff_text:
        console.print(Panel(diff_text, title="[dim]Diff[/dim]", border_style="dim"))


def prompt_action() -> str:
    console.print(
        "[bold][green][a][/green] Aceptar  "
        "[red][o][/red] Mantener actual  "
        "[blue][i][/blue] Mantener entrante  "
        "[yellow][e][/yellow] Editar  "
        "[dim][s][/dim] Saltar  "
        "[dim][q][/dim] Salir[/bold]"
    )
    action_map = {"a": "accept", "o": "ours", "i": "theirs", "e": "edit", "s": "skip", "q": "quit"}
    while True:
        choice = Prompt.ask("[bold]>[/bold]", choices=list(action_map.keys()), default="a", show_choices=False)
        if choice in action_map:
            return action_map[choice]


def show_file_complete(file_path: str, resolved: int, skipped: int, total: int) -> None:
    status = f"[green]{resolved}/{total} resueltos[/green]"
    if skipped > 0:
        status += f" [yellow]({skipped} saltados)[/yellow]"
    console.print(f"\n  {file_path} ... {status}")


def show_summary(results: dict[str, dict[str, int]]) -> None:
    console.print()
    console.rule("[bold]Resumen[/bold]")
    console.print()
    total_resolved = 0
    total_skipped = 0
    for file_path, counts in results.items():
        resolved = counts.get("resolved", 0)
        skipped = counts.get("skipped", 0)
        total = counts.get("total", 0)
        total_resolved += resolved
        total_skipped += skipped
        if resolved == total:
            mark = "[green]OK[/green]"
        elif resolved > 0:
            mark = "[yellow]PARCIAL[/yellow]"
        else:
            mark = "[red]SALTADO[/red]"
        console.print(f"  {mark}  {file_path}  {resolved}/{total} resueltos")
    console.print()
    summary = f"  [bold]{total_resolved} conflicto{'s' if total_resolved != 1 else ''} resuelto{'s' if total_resolved != 1 else ''}[/bold]"
    if total_skipped > 0:
        summary += f", [yellow]{total_skipped} saltado{'s' if total_skipped != 1 else ''}[/yellow]"
    console.print(summary)
    console.print()


def show_error(message: str) -> None:
    console.print(f"[bold red]Error:[/bold red] {message}")


def show_warning(message: str) -> None:
    console.print(f"[bold yellow]Aviso:[/bold yellow] {message}")


def _get_lexer(file_path: str) -> str:
    ext = Path(file_path).suffix.lower()
    return _LEXER_MAP.get(ext, "text")
