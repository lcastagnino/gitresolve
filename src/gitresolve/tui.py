"""Textual TUI for navigating and resolving merge conflicts.

Layout: Old (left) | New (right) side-by-side with diff coloring,
merged file panel below, AI analysis panel, file tree toggle.
Uses Pygments via Rich Syntax for highlighting.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from pygments import highlight as pyg_highlight
from pygments.lexers import get_lexer_by_name, TextLexer
from pygments.token import Token as PygToken

from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import Footer, Header, Static, Label, RichLog, Tree, OptionList, TextArea
from textual.widgets.option_list import Option

from .models import (
    Analysis, ConflictFile, ConflictHunk, MergeContext,
    Resolution, SessionContext, TokenUsage,
)
from .parser import parse_conflict_file
from .prompt import build_resolution_prompt, build_summary_prompt
from .providers import AIProvider
from . import git


_LEXER_MAP: dict[str, str] = {
    ".py": "python", ".js": "javascript", ".ts": "typescript",
    ".tsx": "typescript", ".jsx": "javascript", ".java": "java",
    ".go": "go", ".rs": "rust", ".rb": "ruby", ".c": "c",
    ".cpp": "cpp", ".json": "json", ".yaml": "yaml", ".yml": "yaml",
    ".toml": "toml", ".html": "html", ".css": "css", ".sql": "sql",
    ".sh": "bash", ".md": "markdown", ".php": "php", ".cs": "csharp",
    ".swift": "swift", ".kt": "kotlin", ".scala": "scala",
    ".scss": "scss", ".xml": "xml",
}


def _get_lexer(file_path: str) -> str:
    ext = Path(file_path).suffix.lower()
    return _LEXER_MAP.get(ext, "text")


def _escape_markup(text: str) -> str:
    """Escape Rich markup opening brackets in arbitrary user/AI text.

    Only `[` needs escaping — `]` is harmless outside of a tag context.
    """
    if not text:
        return ""
    return text.replace("[", r"\[")


# Monokai-ish token color map for Pygments tokens
_TOKEN_STYLES: dict[str, str] = {
    "Token.Keyword": "bold #f92672",
    "Token.Keyword.Namespace": "bold #f92672",
    "Token.Keyword.Type": "#66d9ef italic",
    "Token.Name.Function": "#a6e22e",
    "Token.Name.Class": "#a6e22e bold",
    "Token.Name.Decorator": "#a6e22e",
    "Token.Name.Builtin": "#66d9ef",
    "Token.String": "#e6db74",
    "Token.Number": "#ae81ff",
    "Token.Comment": "#75715e italic",
    "Token.Operator": "#f92672",
    "Token.Punctuation": "#f8f8f2",
    "Token.Literal.String": "#e6db74",
    "Token.Name": "#f8f8f2",
    "Token.Text": "#f8f8f2",
}


def _get_token_style(token_type) -> str:
    """Get a Rich style string for a Pygments token type."""
    # Walk up the token type hierarchy
    tt = str(token_type)
    while tt:
        if tt in _TOKEN_STYLES:
            return _TOKEN_STYLES[tt]
        # Go up one level: Token.Keyword.Type -> Token.Keyword
        parts = tt.rsplit(".", 1)
        if len(parts) == 1:
            break
        tt = parts[0]
    return "#f8f8f2"


def _pygments_tokenize_lines(code: str, lexer_name: str) -> list[list[tuple[str, str]]]:
    """Tokenize code with Pygments and return per-line token lists.

    Each line is a list of (style, text) tuples. ONE Pygments call for all lines.
    """
    try:
        lexer = get_lexer_by_name(lexer_name, stripnl=False)
    except Exception:
        lexer = TextLexer(stripnl=False)

    tokens = lexer.get_tokens(code)

    # Split tokens into lines
    lines: list[list[tuple[str, str]]] = [[]]
    for token_type, value in tokens:
        style = _get_token_style(token_type)
        # Value may contain newlines — split across lines
        parts = value.split("\n")
        for i, part in enumerate(parts):
            if part:
                lines[-1].append((style, part))
            if i < len(parts) - 1:
                lines.append([])

    return lines


# ─── Widgets ──────────────────────────────────────────────────────────────────

class BranchBanner(Static):
    """Simple static label with merge info."""

    def __init__(self, merge_ctx: MergeContext) -> None:
        op = merge_ctx.operation.upper()
        current = merge_ctx.current_branch or "HEAD"
        incoming = merge_ctx.incoming_branch or "desconocido"
        desc = merge_ctx.incoming_description

        parts = [
            f"[bold white on blue]  {_escape_markup(op)}  [/bold white on blue]",
            "  ",
            f"[bold magenta]{_escape_markup(incoming)}[/bold magenta]",
            "  [dim]→ INTO →[/dim]  ",
            f"[bold green]{_escape_markup(current)}[/bold green]",
            "  [dim](base)[/dim]",
        ]
        if desc:
            parts.append(f'  [dim italic]"{_escape_markup(desc)}"[/dim italic]')

        super().__init__("".join(parts))


class FileTreePanel(Container):
    def __init__(self, conflict_files: list[ConflictFile], file_idx: int = 0) -> None:
        super().__init__(id="file-tree-panel")
        self.conflict_files = conflict_files
        self._file_idx = file_idx

    def _build_leaf_label(
        self, filename: str, count: int, is_selected: bool, is_auto_merged: bool = False,
    ) -> str:
        marker = "→ " if is_selected else "  "
        if is_auto_merged:
            label_marker = "[yellow]A[/yellow]"  # auto-merged
            count_str = "[dim]auto[/dim]"
        else:
            label_marker = "[red]M[/red]"  # conflict
            count_str = f"[dim]({count})[/dim]"

        safe_name = _escape_markup(filename)
        if is_selected:
            return f"{marker}{label_marker} [bold yellow]{safe_name}[/bold yellow]  {count_str}"
        return f"{marker}{label_marker} {safe_name}  {count_str}"

    def _populate_tree(self, tree: Tree, selected_idx: int) -> None:
        dirs: dict[str, list[tuple[int, str]]] = {}
        for i, cf in enumerate(self.conflict_files):
            parts = Path(cf.path).parts
            dir_key = str(Path(*parts[:-1])) if len(parts) > 1 else "."
            dirs.setdefault(dir_key, []).append((i, parts[-1]))
        for dir_path, files in sorted(dirs.items()):
            safe_dir = _escape_markup(dir_path)
            parent = tree.root if dir_path == "." else tree.root.add(
                f"[bold cyan]{safe_dir}[/bold cyan]", expand=True
            )
            for fi, filename in files:
                cf = self.conflict_files[fi]
                count = len(cf.hunks)
                label = self._build_leaf_label(
                    filename, count, fi == selected_idx, cf.is_auto_merged,
                )
                parent.add_leaf(label, data=str(fi))

    def compose(self) -> ComposeResult:
        tree: Tree[str] = Tree("Archivos", id="file-tree")
        tree.show_root = True
        tree.root.expand()
        self._populate_tree(tree, self._file_idx)
        yield tree

    def refresh_selection(self, file_idx: int) -> None:
        self._file_idx = file_idx
        tree = self.query_one("#file-tree", Tree)
        tree.clear()
        tree.root.expand()
        self._populate_tree(tree, file_idx)


class DiffFilePanel(Container):
    """Panel with diff-colored lines: green bg=added, red bg=removed."""

    # Bright, highly visible colors
    BG_ADDED = "#1e5a1e"
    BG_REMOVED = "#7a1e1e"
    BG_CHANGED = "#7a6a00"   # yellow for changed-within-line
    BG_CONFLICT = "#5a5000"
    FG_ADDED = "#a6f0a6"
    FG_REMOVED = "#ffb0b0"
    FG_CHANGED = "#ffe066"

    def __init__(self, title: str, panel_id: str, border_color: str) -> None:
        super().__init__(id=panel_id)
        self._title = title
        self._border_color = border_color

    def compose(self) -> ComposeResult:
        yield Label(
            f"[bold {self._border_color}]── {self._title} ──[/bold {self._border_color}]",
            classes="panel-header",
            id=f"{self.id}-header",
        )
        yield RichLog(
            id=f"{self.id}-log", wrap=False, markup=False, highlight=False,
            max_lines=20000, auto_scroll=False,
        )

    def set_conflict_indicator(self, text: str) -> None:
        """Update the header to show current conflict info."""
        try:
            header = self.query_one(f"#{self.id}-header", Label)
            markup = (
                f"[bold {self._border_color}]── {_escape_markup(self._title)} ──[/bold {self._border_color}]"
                f"  [bold yellow]{_escape_markup(text)}[/bold yellow]"
            )
            header.update(markup)
        except Exception:
            pass

    def set_diff_content(
        self,
        lines: list[str],
        line_types: list[str],
        file_path: str = "",
        conflict_line: int = -1,
    ) -> None:
        """Display with green/red diff backgrounds + prefix symbols."""
        log = self.query_one(f"#{self.id}-log", RichLog)
        log.clear()

        if not lines:
            log.write(Text("(vacío)", style="dim"))
            return

        # Tokenize for syntax highlighting on NORMAL lines
        full_text = "".join(lines)
        lexer = _get_lexer(file_path)
        tokenized = _pygments_tokenize_lines(full_text, lexer)

        first_highlight = -1

        for i, ltype in enumerate(line_types):
            line_content = lines[i].rstrip("\n\r") if i < len(lines) else ""
            num_str = f"{i + 1:>5}"

            if ltype in ("added", "removed", "changed"):
                if first_highlight < 0:
                    first_highlight = i

                if ltype == "added":
                    symbol = "+"
                    fg = self.FG_ADDED
                    bg = self.BG_ADDED
                elif ltype == "removed":
                    symbol = "-"
                    fg = self.FG_REMOVED
                    bg = self.BG_REMOVED
                else:  # changed
                    symbol = "~"
                    fg = self.FG_CHANGED
                    bg = self.BG_CHANGED

                # Build a fully-colored Text (no Pygments to guarantee visibility)
                t = Text()
                bar_style = Style(color=fg, bold=True)
                bg_style = Style(bgcolor=bg, color=fg, bold=True)
                line_bg = Style(bgcolor=bg, color="#ffffff")

                t.append("▎", style=bar_style)
                t.append(f" {symbol} ", style=bg_style)
                t.append(f"{num_str} ", style=bg_style)
                t.append(line_content, style=line_bg)
                # Pad to fill width
                padding = max(0, 300 - len(line_content))
                t.append(" " * padding, style=line_bg)
            else:
                # Normal line: use Pygments syntax highlighting
                t = Text()
                t.append("  ", style=Style())  # space for bar + symbol alignment
                t.append(f"   {num_str} ", style=Style(dim=True))

                if i < len(tokenized):
                    for style_str, text in tokenized[i]:
                        try:
                            t.append(text, style=Style.parse(style_str))
                        except Exception:
                            t.append(text)
                else:
                    t.append(line_content)

            log.write(t)

        # Summary footer
        added = sum(1 for lt in line_types if lt == "added")
        removed = sum(1 for lt in line_types if lt == "removed")
        changed = sum(1 for lt in line_types if lt == "changed")
        if added or removed or changed:
            summary = Text()
            summary.append("  ")
            if added:
                summary.append(f" +{added} ", style=Style(color=self.FG_ADDED, bgcolor=self.BG_ADDED, bold=True))
            if removed:
                summary.append(" ")
                summary.append(f" -{removed} ", style=Style(color=self.FG_REMOVED, bgcolor=self.BG_REMOVED, bold=True))
            if changed:
                summary.append(" ")
                summary.append(f" ~{changed} ", style=Style(color=self.FG_CHANGED, bgcolor=self.BG_CHANGED, bold=True))
            log.write(summary)

    def set_merged_content(
        self,
        content: str,
        file_path: str = "",
        highlight_ranges: list[tuple[int, int, str]] | None = None,
    ) -> None:
        """Display full merged file. Conflict zones get colored background with source labels.

        highlight_ranges: list of (start_line, end_line, source) where source is
        "Old", "In", "IA", "Ed" or "" for the origin of the resolved content.
        """
        log = self.query_one(f"#{self.id}-log", RichLog)
        log.clear()

        if not content.strip():
            log.write(Text("(vacío — presiona 'c' para combinar con IA)", style="dim"))
            return

        # Build a map: line_number -> source label
        source_map: dict[int, str] = {}
        if highlight_ranges:
            for start, end, source in highlight_ranges:
                for ln in range(start, end + 1):
                    source_map[ln] = source

        lexer = _get_lexer(file_path)
        tokenized = _pygments_tokenize_lines(content, lexer)
        content_lines = content.splitlines()

        for i in range(len(tokenized)):
            line_content = content_lines[i] if i < len(content_lines) else ""
            num_str = f"{i + 1:>5}"
            source = source_map.get(i)

            if source is not None:
                # Pick color based on source
                if source == "Old":
                    bar_color = "#f87171"  # red
                    bg_color = self.BG_REMOVED
                elif source == "In":
                    bar_color = "#4ade80"  # green
                    bg_color = self.BG_ADDED
                elif source == "IA":
                    bar_color = "#93c5fd"  # blue
                    bg_color = "#1e3a5a"
                elif source == "Ed":
                    bar_color = "#fde047"  # yellow
                    bg_color = self.BG_CONFLICT
                else:
                    bar_color = "#fde047"
                    bg_color = self.BG_CONFLICT

                bar_style = Style(color=bar_color, bold=True)
                bg_style = Style(bgcolor=bg_color, color=bar_color, bold=True)
                line_bg = Style(bgcolor=bg_color, color="#ffffff")

                # Show source label: !Old, !In, !IA, !Ed
                label = f"!{source}" if source else "!"

                t = Text()
                t.append("▎", style=bar_style)
                t.append(f" {label:>3} ", style=bg_style)
                t.append(f"{num_str} ", style=bg_style)
                t.append(line_content, style=line_bg)
                padding = max(0, 300 - len(line_content))
                t.append(" " * padding, style=line_bg)
            else:
                t = Text()
                t.append("  ")
                t.append(f"   {num_str} ", style=Style(dim=True))
                for style_str, text in tokenized[i]:
                    try:
                        t.append(text, style=Style.parse(style_str))
                    except Exception:
                        t.append(text)

            log.write(t)

    def set_code(self, code: str, file_path: str = "") -> None:
        """Display code with Pygments syntax highlighting."""
        log = self.query_one(f"#{self.id}-log", RichLog)
        log.clear()
        if not code.strip():
            log.write("[dim](vacío)[/dim]")
            return
        lexer = _get_lexer(file_path)
        syntax = Syntax(code.rstrip(), lexer, theme="monokai", line_numbers=True)
        log.write(syntax)


class AnalysisPanel(Container):
    def compose(self) -> ComposeResult:
        yield Label("[bold blue]── Análisis IA ──[/bold blue]", classes="panel-header")
        yield RichLog(id="analysis-log", wrap=True, markup=True)

    def set_analysis(self, analysis: Analysis | None, resolution: Resolution | None) -> None:
        log = self.query_one("#analysis-log", RichLog)
        log.clear()
        if analysis is None and resolution is None:
            log.write(Text.from_markup(
                "[dim]Presiona [bold]r[/bold] para analizar el conflicto[/dim]\n"
                "[dim]Presiona [bold]c[/bold] para combinar con IA[/dim]"
            ))
            return

        if analysis:
            log.write(Text.from_markup("[bold green]⟩ Intención ACTUAL (base):[/bold green]"))
            log.write(Text("  " + analysis.ours_intent))
            log.write("")
            log.write(Text.from_markup("[bold magenta]⟩ Intención ENTRANTE (feature):[/bold magenta]"))
            log.write(Text("  " + analysis.theirs_intent))
            log.write("")
            log.write(Text.from_markup("[bold yellow]⟩ Por qué conflictúan:[/bold yellow]"))
            log.write(Text("  " + analysis.conflict_reason))
            log.write("")
            if analysis.risk_areas:
                log.write(Text.from_markup("[bold red]⟩ Riesgos:[/bold red]"))
                for risk in analysis.risk_areas:
                    log.write(Text.from_markup(f"  [red]![/red] {_escape_markup(str(risk))}"))
                log.write("")
            rec_colors = {
                "combinar": "green", "preferir_actual": "cyan",
                "preferir_entrante": "magenta", "manual": "red",
            }
            color = rec_colors.get(analysis.recommendation, "yellow")
            log.write(Text.from_markup(
                f"[bold {color}]⟩ Recomendación: {_escape_markup(analysis.recommendation)}[/bold {color}]"
            ))
            log.write("")

        if resolution:
            conf_colors = {"alta": "green", "media": "yellow", "baja": "red",
                           "high": "green", "medium": "yellow", "low": "red"}
            cc = conf_colors.get(resolution.confidence, "yellow")
            log.write(Text.from_markup(
                f"[bold {cc}]⟩ Confianza: {_escape_markup(resolution.confidence)}[/bold {cc}]"
            ))
            log.write("")
            log.write(Text.from_markup("[bold]⟩ Explicación:[/bold]"))
            log.write(Text("  " + (resolution.explanation or "")))
            log.write("")

            # Show next step hint
            if resolution.resolved_content:
                log.write(Text.from_markup(
                    "[dim]───────────────────────────[/dim]\n"
                    "[bold green]Código mergeado disponible en panel Merged.[/bold green]\n"
                    "[dim]Enter=aceptar  e=editar  x=saltar[/dim]"
                ))
            else:
                log.write(Text.from_markup(
                    "[dim]───────────────────────────[/dim]\n"
                    "[bold yellow]Solo análisis. Presiona 'c' para generar código mergeado.[/bold yellow]"
                ))


class StatusBar(Static):
    """Bottom status bar with activity indicator."""

    ACTIVITY_READY = ("● Listo", "bold #a6e22e on #1e3a1e")
    ACTIVITY_LOADING = ("◐ Cargando...", "bold #fde047 on #5a5000")
    ACTIVITY_AI = ("◉ IA procesando...", "bold #93c5fd on #1e3a5a")
    ACTIVITY_SAVING = ("◈ Guardando...", "bold #fde047 on #5a5000")
    ACTIVITY_ERROR = ("✕ Error", "bold #ffffff on #7a1e1e")

    def __init__(self, **kwargs) -> None:
        super().__init__(" ● Iniciando... ", **kwargs)
        # Instance-level state, not class-level
        self._status_state: tuple = (1, 1, 1, 1, 0, "", "", "", self.ACTIVITY_READY)

    def set_status(
        self, file_idx: int, total_files: int,
        hunk_idx: int, total_hunks: int,
        resolved_count: int, provider: str,
        file_path: str, tokens: str,
        activity: tuple[str, str] | None = None,
    ) -> None:
        if activity is None:
            activity = self._status_state[8] if len(self._status_state) > 8 else self.ACTIVITY_READY

        self._status_state = (
            file_idx, total_files, hunk_idx, total_hunks,
            resolved_count, provider, file_path, tokens, activity,
        )
        self._update_display()

    def set_activity(self, activity: tuple[str, str]) -> None:
        """Update ONLY the activity indicator (fast)."""
        if len(self._status_state) < 9:
            return
        self._status_state = self._status_state[:8] + (activity,)
        self._update_display()

    def _update_display(self) -> None:
        """Render the status bar content."""
        if len(self._status_state) < 9:
            return
        file_idx, total_files, hunk_idx, total_hunks, resolved_count, provider, file_path, tokens, activity = self._status_state
        act_text, act_style = activity

        text = Text()
        text.append(f" {act_text} ", style=act_style)
        text.append("  ")
        text.append(f" {Path(file_path).name} ", style="bold white on dark_blue")
        text.append("  ")
        text.append(f"Archivo {file_idx}/{total_files} ", style="bold white on grey27")
        text.append("  ")
        text.append(f"Conflicto {hunk_idx}/{total_hunks} ", style="bold white on dark_magenta")
        text.append("  ")
        text.append(f"Resueltos: {resolved_count} ", style="bold white on dark_green")
        text.append("  ")
        text.append(f" {provider} ", style="dim white on grey19")
        text.append("  ")
        text.append(f" Tokens: {tokens} ", style="bold white on dark_red")
        self.update(text)


# ─── Modal Screens ────────────────────────────────────────────────────────────

MENU_OPTIONS = [
    ("resumen", "Resumen General", "La IA analiza TODOS los cambios entrantes y te prepara un informe completo"),
    ("analizar", "Analizar conflicto (r)", "La IA explica qué hace cada lado y por qué conflictúan — NO aplica cambios"),
    ("diff_ai", "Diff semántico IA (d)", "La IA analiza los métodos con conflicto y marca las diferencias semánticas reales"),
    ("ver_analisis", "Ver análisis pantalla completa (v)", "Abre el panel de análisis en pantalla completa"),
    ("combinar", "Combinar con IA (c)", "La IA genera código mergeado y lo muestra para revisión — puedes editar antes de aceptar"),
    ("mecanico", "Merge mecánico (m)", "Combina ambos lados sin IA: mantiene Old + inserta líneas nuevas de New. Sin tokens, instantáneo"),
    ("aceptar", "Aceptar combinación (Enter)", "Acepta el merge que está en el panel Merged"),
    ("actual", "Mantener actual (base)", "Mantiene el código de la rama base sin cambios"),
    ("entrante", "Mantener entrante (feature)", "Mantiene el código de la rama feature"),
    ("editar", "Editar manualmente", "Abre el código en tu editor ($EDITOR) para editar"),
    ("editar_archivo", "Editar archivo completo (E)", "Abre el archivo MERGED completo en editor. Ves todo el código, navegas, pegas líneas de Old/New"),
    ("saltar", "Saltar conflicto", "Deja este conflicto sin resolver por ahora"),
    ("checksyntax", "Check Syntax (g)", "Valida la sintaxis del archivo merged con tree-sitter (C#, Python, JS/TS)"),
    ("archivos", "Ver archivos (tree)", "Abre/cierra el panel de archivos en conflicto"),
    ("maximizar", "Maximizar análisis", "Expande/contrae el panel de análisis de la IA"),
    ("guardar", "Guardar y salir", "Escribe todos los archivos resueltos a disco"),
    ("salir", "Salir", "Salir sin guardar"),
]


class MenuScreen(ModalScreen[str]):
    """Modal menu opened with ESC — like vi command mode."""

    CSS = """
    MenuScreen {
        align: center middle;
    }
    #menu-container {
        width: 70;
        max-height: 80%;
        background: $surface;
        border: solid $primary;
        padding: 1 2;
    }
    #menu-title {
        text-align: center;
        text-style: bold;
        padding: 0 0 1 0;
    }
    #menu-options {
        height: auto;
        max-height: 100%;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Cerrar"),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="menu-container"):
            yield Label("[bold blue]── gitresolve ── Menú de opciones ──[/bold blue]", id="menu-title")
            options = []
            for key, title, desc in MENU_OPTIONS:
                options.append(Option(f"[bold]{title}[/bold]  [dim]{desc}[/dim]", id=key))
            yield OptionList(*options, id="menu-options")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_close(self) -> None:
        self.dismiss("")


class AnalysisFullScreen(ModalScreen[None]):
    """Full-screen modal for the AI analysis panel."""

    CSS = """
    AnalysisFullScreen {
        align: center middle;
    }
    #analysis-fs-container {
        width: 90%;
        height: 90%;
        background: $surface;
        border: solid #61afef;
        padding: 1 2;
    }
    #analysis-fs-title {
        text-align: center;
        text-style: bold;
        padding: 0 0 1 0;
        height: 1;
    }
    #analysis-fs-log {
        height: 1fr;
    }
    #analysis-fs-footer {
        height: 1;
        text-align: center;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Cerrar"),
        Binding("v", "close", "Cerrar"),
        Binding("q", "close", "Cerrar"),
    ]

    def __init__(self, analysis: Analysis | None, resolution: Resolution | None) -> None:
        super().__init__()
        self._analysis = analysis
        self._resolution = resolution

    def compose(self) -> ComposeResult:
        with Vertical(id="analysis-fs-container"):
            yield Label(
                "[bold blue]── Análisis IA — Pantalla Completa ──[/bold blue]",
                id="analysis-fs-title",
            )
            yield RichLog(id="analysis-fs-log", wrap=True, markup=True)
            yield Label("[dim]ESC, v o q para cerrar[/dim]", id="analysis-fs-footer")

    def on_mount(self) -> None:
        log = self.query_one("#analysis-fs-log", RichLog)
        a = self._analysis
        r = self._resolution

        if a is None and r is None:
            log.write("[dim]Sin análisis. Presiona 'r' para analizar.[/dim]")
            return

        if a:
            log.write(Text.from_markup("[bold green]═══ Intención ACTUAL (base) ═══[/bold green]"))
            log.write(Text(a.ours_intent or ""))
            log.write("")
            log.write(Text.from_markup("[bold magenta]═══ Intención ENTRANTE (feature) ═══[/bold magenta]"))
            log.write(Text(a.theirs_intent or ""))
            log.write("")
            log.write(Text.from_markup("[bold yellow]═══ Por qué conflictúan ═══[/bold yellow]"))
            log.write(Text(a.conflict_reason or ""))
            log.write("")
            if a.risk_areas:
                log.write(Text.from_markup("[bold red]═══ Riesgos ═══[/bold red]"))
                for risk in a.risk_areas:
                    log.write(Text.from_markup(f"  [red]•[/red] {_escape_markup(str(risk))}"))
                log.write("")
            rec_colors = {
                "combinar": "green", "preferir_actual": "cyan",
                "preferir_entrante": "magenta", "manual": "red",
            }
            color = rec_colors.get(a.recommendation, "yellow")
            log.write(Text.from_markup(
                f"[bold {color}]═══ Recomendación: {_escape_markup(a.recommendation)} ═══[/bold {color}]"
            ))
            log.write("")

        if r:
            conf_colors = {"alta": "green", "media": "yellow", "baja": "red"}
            cc = conf_colors.get(r.confidence, "yellow")
            log.write(Text.from_markup(
                f"[bold {cc}]═══ Confianza: {_escape_markup(r.confidence)} ═══[/bold {cc}]"
            ))
            log.write("")
            log.write(Text.from_markup("[bold]═══ Explicación completa ═══[/bold]"))
            log.write(Text(r.explanation or ""))

    def action_close(self) -> None:
        self.dismiss(None)


class OverviewScreen(ModalScreen[None]):
    """Full-screen modal showing the AI-generated overview."""

    CSS = """
    OverviewScreen {
        align: center middle;
    }
    #overview-container {
        width: 90%;
        height: 90%;
        background: $surface;
        border: solid #61afef;
        padding: 1 2;
    }
    #overview-title {
        text-align: center;
        text-style: bold;
        padding: 0 0 1 0;
        height: 1;
    }
    #overview-log {
        height: 1fr;
    }
    #overview-footer {
        height: 1;
        text-align: center;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Cerrar"),
        Binding("q", "close", "Cerrar"),
    ]

    def __init__(self, content: str = "") -> None:
        super().__init__()
        self._content = content

    def compose(self) -> ComposeResult:
        with Vertical(id="overview-container"):
            yield Label(
                "[bold blue]── Resumen General — Análisis IA ──[/bold blue]",
                id="overview-title",
            )
            yield RichLog(id="overview-log", wrap=True, markup=True)
            yield Label("[dim]ESC o q para cerrar[/dim]", id="overview-footer")

    def on_mount(self) -> None:
        log = self.query_one("#overview-log", RichLog)
        if self._content:
            for line in self._content.splitlines():
                if line.startswith("## "):
                    log.write(Text.from_markup(f"\n[bold blue]{_escape_markup(line)}[/bold blue]"))
                elif line.startswith("- ") or line.startswith("  - "):
                    clean = line.lstrip("- ")
                    log.write(Text.from_markup(f"[dim]  •[/dim] {_escape_markup(clean)}"))
                else:
                    log.write(Text(line))
        else:
            log.write(Text("Generando resumen...", style="dim"))

    def set_content(self, content: str) -> None:
        self._content = content
        try:
            log = self.query_one("#overview-log", RichLog)
            log.clear()
            self.on_mount()
        except Exception:
            pass

    def action_close(self) -> None:
        self.dismiss(None)


# ─── Inline Editor ────────────────────────────────────────────────────────────

# Map file extensions to TextArea language identifiers
_TEXTAREA_LANG: dict[str, str] = {
    ".py": "python", ".js": "javascript", ".ts": "typescript",
    ".tsx": "typescript", ".jsx": "javascript", ".json": "json",
    ".yaml": "yaml", ".yml": "yaml", ".toml": "toml",
    ".html": "html", ".css": "css", ".sql": "sql",
    ".md": "markdown", ".sh": "bash",
}


class SyntaxResultScreen(ModalScreen):
    """Modal showing syntax check results."""

    CSS = """
    SyntaxResultScreen {
        align: center middle;
    }
    #syntax-container {
        width: 90%;
        height: 80%;
        background: $surface;
        border: solid #61afef;
        padding: 1 2;
    }
    #syntax-title {
        text-align: center;
        text-style: bold;
        padding: 0 0 1 0;
        height: 1;
    }
    #syntax-log {
        height: 1fr;
    }
    #syntax-footer {
        height: 1;
        text-align: center;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Cerrar"),
        Binding("q", "close", "Cerrar"),
    ]

    def __init__(self, results: list) -> None:
        super().__init__()
        self._results = results

    def compose(self) -> ComposeResult:
        with Vertical(id="syntax-container"):
            yield Label(
                "[bold blue]── Check Syntax — tree-sitter ──[/bold blue]",
                id="syntax-title",
            )
            yield RichLog(id="syntax-log", wrap=True, markup=False)
            yield Label("[dim]ESC o q para cerrar[/dim]", id="syntax-footer")

    def on_mount(self) -> None:
        log = self.query_one("#syntax-log", RichLog)

        total_errors = sum(len(r.errors) for r in self._results)
        total_files = len(self._results)
        ok_files = sum(1 for r in self._results if r.ok)

        # Summary header
        if total_errors == 0:
            log.write(Text(
                f"  SINTAXIS OK — {ok_files}/{total_files} archivos sin errores",
                style=Style(color="#4ade80", bold=True),
            ))
        else:
            log.write(Text(
                f"  {total_errors} ERROR(ES) en {total_files - ok_files} archivo(s)",
                style=Style(color="#f87171", bold=True),
            ))
        log.write(Text(""))

        for result in self._results:
            fname = Path(result.file_path).name
            lang = result.language

            if result.ok:
                log.write(Text(
                    f"  {fname} ({lang}) — {result.total_lines}L — OK",
                    style=Style(color="#4ade80"),
                ))
            else:
                log.write(Text(
                    f"  {fname} ({lang}) — {result.total_lines}L — {len(result.errors)} error(es)",
                    style=Style(color="#f87171", bold=True),
                ))
                for err in result.errors:
                    t = Text()
                    t.append(f"    L{err.line}", style=Style(color="#f87171", bold=True))
                    t.append(f":{err.column} ", style=Style(dim=True))
                    t.append(err.message, style=Style(color="#ffffff"))
                    log.write(t)
                    if err.context:
                        log.write(Text(
                            f"      {err.context}",
                            style=Style(dim=True),
                        ))
            log.write(Text(""))

    def action_close(self) -> None:
        self.dismiss(None)


class EditScreen(ModalScreen):
    """Full-screen inline code editor. Ctrl+S saves, ESC cancels."""

    CSS = """
    EditScreen {
        align: center middle;
    }
    #edit-container {
        width: 100%;
        height: 100%;
        background: $surface;
    }
    #edit-header {
        height: 1;
        text-align: center;
        text-style: bold;
        background: $accent;
        color: $text;
    }
    #edit-area {
        height: 1fr;
    }
    #edit-footer {
        height: 1;
        text-align: center;
        background: $accent;
    }
    """

    BINDINGS = [
        Binding("ctrl+s", "save", "Guardar (Ctrl+S)", show=True),
        Binding("escape", "cancel", "Cancelar (ESC)", show=True),
    ]

    def __init__(self, content: str, file_path: str, region_label: str = "") -> None:
        super().__init__()
        self._content = content
        self._file_path = file_path
        self._region_label = region_label

    def compose(self) -> ComposeResult:
        ext = Path(self._file_path).suffix.lower()
        lang = _TEXTAREA_LANG.get(ext)
        label = f"Editando: {Path(self._file_path).name}"
        if self._region_label:
            label += f" — {self._region_label}"

        with Vertical(id="edit-container"):
            yield Label(
                f"[bold] {_escape_markup(label)} [/bold]  "
                "[dim]Ctrl+S = guardar | ESC = cancelar[/dim]",
                id="edit-header",
            )
            yield TextArea(
                self._content,
                language=lang,
                theme="monokai",
                show_line_numbers=True,
                id="edit-area",
            )
            yield Label(
                "[bold green]Ctrl+S[/bold green] Guardar   "
                "[bold red]ESC[/bold red] Cancelar sin guardar",
                id="edit-footer",
            )

    def action_save(self) -> None:
        text_area = self.query_one("#edit-area", TextArea)
        self.dismiss(text_area.text)

    def action_cancel(self) -> None:
        self.dismiss(None)


# ─── Main App ─────────────────────────────────────────────────────────────────

class GitResolveApp(App):
    TITLE = "gitresolve"

    CSS = """
    Screen { layout: vertical; }
    BranchBanner { height: 1; width: 100%; }
    #main-container { height: 1fr; }
    #file-tree-panel {
        width: 35; height: 100%;
        border: solid $primary-background;
        display: none;
    }
    #file-tree-panel.visible { display: block; }
    #file-tree { height: 100%; }
    #content-area { width: 1fr; height: 100%; }
    #code-area { height: 2fr; min-height: 10; }
    #old-panel, #new-panel {
        width: 1fr; height: 100%;
        border: solid $primary-background; overflow: auto;
    }
    #old-panel { border: solid #e06c75; }
    #new-panel { border: solid #4ec9b0; }
    #bottom-area { height: 1fr; min-height: 8; }
    #bottom-area.maximized { height: 3fr; }
    #merged-panel {
        width: 1fr; height: 100%;
        border: solid #e5c07b; overflow: auto;
    }
    #analysis-panel {
        width: 45; height: 100%;
        border: solid #61afef; overflow: auto;
    }
    #analysis-panel.maximized {
        width: 1fr;
    }
    .panel-header { text-style: bold; padding: 0 1; height: 1; }
    #status-bar { height: 1; dock: bottom; background: $surface; }
    """

    BINDINGS = [
        Binding("escape", "open_menu", "Menú", show=True, key_display="ESC"),
        Binding("f10", "open_menu", "Menú", show=False),
        Binding("a", "prev_conflict", "← Anterior", show=True),
        Binding("s", "next_conflict", "Siguiente →", show=True),
        Binding("A", "prev_file", "← Archivo ant.", show=True),
        Binding("S", "next_file", "Archivo sig. →", show=True),
        Binding("t", "toggle_tree", "Archivos", show=True),
        Binding("r", "analyze_ai", "Analizar", show=True),
        Binding("c", "combine_ai", "Combinar IA", show=True),
        Binding("d", "diff_ai", "Diff IA", show=True),
        Binding("v", "view_analysis", "Ver análisis", show=True),
        Binding("space", "toggle_analysis", "Maximizar", show=True, key_display="Esp"),
        Binding("enter", "accept", "Aceptar", show=True),
        Binding("o", "keep_ours", "Actual", show=True),
        Binding("i", "keep_theirs", "Entrante", show=True),
        Binding("m", "mechanical_merge", "Merge auto", show=True),
        Binding("e", "edit", "Editar", show=True),
        Binding("E", "edit_full_file", "Editar archivo", show=True),
        Binding("x", "skip", "Saltar", show=True),
        Binding("g", "check_syntax", "CheckSyntax", show=True),
        Binding("w", "write_all", "Guardar", show=True),
        Binding("q", "quit_app", "Salir", show=True),
    ]

    current_file_idx: reactive[int] = reactive(0)
    current_hunk_idx: reactive[int] = reactive(0)
    tree_visible: reactive[bool] = reactive(False)
    analysis_maximized: reactive[bool] = reactive(False)

    def __init__(
        self,
        conflict_files: list[ConflictFile],
        merge_ctx: MergeContext,
        provider: AIProvider,
        provider_name: str,
        config: Any,
        auto_stage: bool = False,
        session_ctx: SessionContext | None = None,
    ) -> None:
        super().__init__()
        self.conflict_files = conflict_files
        self.merge_ctx = merge_ctx
        self.provider = provider
        self.provider_name = provider_name
        self._config = config
        self.auto_stage = auto_stage
        self.session_ctx = session_ctx or SessionContext()
        self.token_usage = TokenUsage()

        self.resolutions: dict[str, dict[int, str]] = {}
        self.ai_results: dict[str, dict[int, Resolution]] = {}
        self.resolved_count = 0

        # Cache: per-file pre-computed data
        # key = file_path, value = {
        #   "old_content", "old_types", "old_positions",
        #   "new_content", "new_types", "new_positions",
        # }
        self._version_cache: dict[str, dict] = {}
        self._last_rendered_file: str = ""

        # AI-computed diff highlights (overrides parser highlights when set)
        self._ai_diff: dict[str, tuple[set[int], set[int]]] = {}

    def compose(self) -> ComposeResult:
        from .menubar import MenuBar
        model_name = self.provider.config.get("model", "")
        yield MenuBar(self.provider_name, model_name)
        yield BranchBanner(self.merge_ctx)
        with Horizontal(id="main-container"):
            yield FileTreePanel(self.conflict_files, 0)
            with Vertical(id="content-area"):
                with Horizontal(id="code-area"):
                    yield DiffFilePanel("Old (actual/base)", "old-panel", "#e06c75")
                    yield DiffFilePanel("New (entrante/feature)", "new-panel", "#4ec9b0")
                with Horizontal(id="bottom-area"):
                    yield DiffFilePanel("Merged (archivo completo)", "merged-panel", "#e5c07b")
                    yield AnalysisPanel(id="analysis-panel")
        yield StatusBar(id="status-bar")
        yield Footer()

    def on_mount(self) -> None:
        self._refresh_view()
        if self.session_ctx.incoming_commits and not self.session_ctx.feature_summary:
            self._generate_feature_summary()

    def _current_file(self) -> ConflictFile:
        return self.conflict_files[self.current_file_idx]

    def _current_hunk(self) -> ConflictHunk | None:
        cf = self._current_file()
        if not cf.hunks or self.current_hunk_idx >= len(cf.hunks):
            return None
        return cf.hunks[self.current_hunk_idx]

    def _refresh_view(self) -> None:
        cf = self._current_file()

        # Lazy-populate hunks for auto-merged files (first time we see the file)
        if cf.is_auto_merged and not cf.hunks:
            self._populate_auto_merged_hunks(cf)

        hunk = self._current_hunk()

        needs_rerender = (
            self._last_rendered_file != cf.path
            or cf.path not in self._version_cache
        )

        status = self.query_one("#status-bar", StatusBar)

        total_hunks = len(cf.hunks) if not cf.is_auto_merged else 0
        current_hunk_display = (self.current_hunk_idx + 1) if total_hunks > 0 else 0

        if needs_rerender:
            status.set_status(
                self.current_file_idx + 1, len(self.conflict_files),
                current_hunk_display, total_hunks,
                self.resolved_count, self.provider_name,
                cf.path, self.token_usage.display(),
                activity=StatusBar.ACTIVITY_LOADING,
            )

            self._render_diff_panels()
            self._last_rendered_file = cf.path

            try:
                tree_panel = self.query_one(FileTreePanel)
                tree_panel.refresh_selection(self.current_file_idx)
            except Exception:
                pass

        # Always re-render merged panel (resolutions may have changed)
        self._render_merged_panel()

        # Scroll to current hunk (fast)
        self._scroll_to_current_hunk()

        # Analysis panel (fast, small)
        analysis_panel = self.query_one(AnalysisPanel)
        if hunk is not None:
            file_ai = self.ai_results.get(cf.path, {})
            resolution = file_ai.get(hunk.index)
            analysis = resolution.analysis if resolution else None
            analysis_panel.set_analysis(analysis, resolution)
        else:
            analysis_panel.set_analysis(None, None)

        # Final status update with READY activity
        status.set_status(
            self.current_file_idx + 1, len(self.conflict_files),
            current_hunk_display, total_hunks,
            self.resolved_count, self.provider_name,
            cf.path, self.token_usage.display(),
            activity=StatusBar.ACTIVITY_READY,
        )

        if cf.is_auto_merged:
            self.sub_title = f"{cf.path} — AUTO-MERGED (auditoría)"
        else:
            self.sub_title = f"{cf.path} — conflicto {self.current_hunk_idx + 1}/{len(cf.hunks)}"

    def _render_panels(self) -> None:
        """Render Old, New and Merged panels. Called on file change."""
        self._render_diff_panels()
        self._render_merged_panel()

    def _render_diff_panels(self) -> None:
        """Render Old and New panels (only re-renders on file change)."""
        cf = self._current_file()

        # Auto-merged files: show base vs merged-worktree directly
        if cf.is_auto_merged:
            self._render_auto_merged_file(cf)
            return

        if cf.path not in self._version_cache:
            old_content, old_types_map, old_positions = self._build_file_with_conflict_marks(cf, "ours")
            new_content, new_types_map, new_positions = self._build_file_with_conflict_marks(cf, "theirs")
            self._version_cache[cf.path] = {
                "old_content": old_content,
                "old_types": old_types_map,
                "old_positions": old_positions,
                "new_content": new_content,
                "new_types": new_types_map,
                "new_positions": new_positions,
            }

        cache = self._version_cache[cf.path]
        old_content = cache["old_content"]
        new_content = cache["new_content"]
        old_types_map = cache["old_types"]
        new_types_map = cache["new_types"]

        if cf.path in self._ai_diff:
            ai_old, ai_new = self._ai_diff[cf.path]
            old_types_map = {i: "removed" for i in ai_old}
            new_types_map = {i: "added" for i in ai_new}

        old_lines = old_content.splitlines(keepends=True)
        old_types = [old_types_map.get(i, "normal") for i in range(len(old_lines))]
        self.query_one("#old-panel", DiffFilePanel).set_diff_content(
            old_lines, old_types, cf.path,
        )

        new_lines = new_content.splitlines(keepends=True)
        new_types = [new_types_map.get(i, "normal") for i in range(len(new_lines))]
        self.query_one("#new-panel", DiffFilePanel).set_diff_content(
            new_lines, new_types, cf.path,
        )

    def _render_auto_merged_file(self, cf: ConflictFile) -> None:
        """Render an auto-merged file: base (HEAD) vs feature (branch).

        Shows the FULL file in each panel with only hunk regions highlighted.
        This avoids the problem where difflib marks everything as changed
        in very divergent files.
        """
        base_lines = cf.base_content.splitlines(keepends=True)
        new_lines = cf.original_content.splitlines(keepends=True)

        # Build sets of highlighted lines from the hunks
        # Each hunk has start_line/end_line in BASE coordinates
        old_highlight: dict[int, str] = {}
        new_highlight: dict[int, str] = {}

        import difflib
        base_text_lines = cf.base_content.splitlines()
        feat_text_lines = cf.original_content.splitlines()

        for h in cf.hunks:
            # Mark base lines in the hunk range as "removed"
            for i in range(h.start_line, h.end_line + 1):
                if 0 <= i < len(base_lines):
                    old_highlight[i] = "removed"

        # For new panel highlights, use the difflib to find corresponding feature lines
        matcher = difflib.SequenceMatcher(None, base_text_lines, feat_text_lines)
        opcodes = matcher.get_opcodes()

        # Map hunk start_line (base) to feature line ranges via opcodes
        new_positions: dict[int, int] = {}
        for h in cf.hunks:
            best_feat_pos = 0
            for tag, i1, i2, j1, j2 in opcodes:
                if i1 <= h.start_line < i2:
                    if tag == "equal":
                        offset = h.start_line - i1
                        best_feat_pos = j1 + offset
                    else:
                        best_feat_pos = j1
                    break
                elif i1 > h.start_line:
                    break
                best_feat_pos = j2  # track last known position
            new_positions[h.index] = best_feat_pos

            # Highlight corresponding feature lines
            feat_start = best_feat_pos
            # Estimate feat range from theirs_content line count
            theirs_ln = len(h.theirs_content.splitlines())
            for i in range(feat_start, min(feat_start + max(1, theirs_ln), len(new_lines))):
                new_highlight[i] = "added"

        # Old panel types: only hunk lines are highlighted
        old_types = [old_highlight.get(i, "normal") for i in range(len(base_lines))]
        # New panel types: only hunk corresponding lines are highlighted
        new_types = [new_highlight.get(i, "normal") for i in range(len(new_lines))]

        # Old positions = hunk start_line directly (it's base coordinates = display line)
        old_positions = {h.index: h.start_line for h in cf.hunks}

        self._version_cache[cf.path] = {
            "old_content": cf.base_content,
            "old_types": old_highlight,
            "old_positions": old_positions,
            "new_content": cf.original_content,
            "new_types": new_highlight,
            "new_positions": new_positions,
        }

        self.query_one("#old-panel", DiffFilePanel).set_diff_content(
            base_lines, old_types, cf.path,
        )
        self.query_one("#new-panel", DiffFilePanel).set_diff_content(
            new_lines, new_types, cf.path,
        )

    def _render_merged_panel(self) -> None:
        """Render the Merged panel. Called whenever resolutions change or file changes."""
        cf = self._current_file()
        merged_panel = self.query_one("#merged-panel", DiffFilePanel)

        file_name = Path(cf.path).name
        file_res = self.resolutions.get(cf.path, {})

        # Full-file override from E (edit full file)
        if "_full" in file_res:
            merged_panel.set_conflict_indicator(f"{file_name} [EDITADO COMPLETO]")
            merged_panel.set_merged_content(file_res["_full"], cf.path, [])
            return

        total_hunks = len(cf.hunks)
        resolved_hunks = sum(1 for i in range(total_hunks) if i in file_res)

        if cf.is_auto_merged:
            status = f"[{resolved_hunks}/{total_hunks} regiones resueltas]" if total_hunks > 0 else "[AUTO-MERGED]"
            merged_panel.set_conflict_indicator(f"{file_name} {status}")
            merged_content = self._build_auto_merged_file(cf)
            highlight_ranges = self._get_auto_merged_highlight_ranges(cf)
            merged_panel.set_merged_content(merged_content, cf.path, highlight_ranges)
        else:
            merged_panel.set_conflict_indicator(f"{file_name}")
            merged_content = self._build_merged_file(cf)
            merged_conflict_ranges = self._get_merged_conflict_ranges(cf)
            merged_panel.set_merged_content(merged_content, cf.path, merged_conflict_ranges)

        # Reset scroll to top after content change
        try:
            log = merged_panel.query_one("#merged-panel-log", RichLog)
            log.scroll_home(animate=False)
        except Exception:
            pass

    def _build_auto_merged_file(self, cf: ConflictFile) -> str:
        """Build the merged file for auto-merged files by applying hunk resolutions.

        Starts from base_content. For each hunk:
        - If resolved: apply resolution
        - If unresolved: use theirs_content (feature version — the default)
        Works bottom-to-top to preserve line positions.
        """
        lines = cf.base_content.splitlines(keepends=True)
        # Ensure trailing newline handling matches original
        file_res = self.resolutions.get(cf.path, {})

        # Sort hunks descending by start_line
        sorted_hunks = sorted(cf.hunks, key=lambda h: h.start_line, reverse=True)
        for hunk in sorted_hunks:
            if hunk.index in file_res:
                content = file_res[hunk.index]
            else:
                # Default: feature side (accept git's intent)
                content = hunk.theirs_content

            if content and not content.endswith("\n"):
                content += "\n"
            content_lines = content.splitlines(keepends=True)

            # Replace [start_line, end_line] range
            # end_line is inclusive in base coordinates
            replace_end = hunk.end_line + 1
            lines[hunk.start_line:replace_end] = content_lines

        return "".join(lines)

    def _get_auto_merged_highlight_ranges(self, cf: ConflictFile) -> list[tuple[int, int, str]]:
        """Get line ranges + source labels for all hunks in the rebuilt merged file."""
        file_res = self.resolutions.get(cf.path, {})
        file_ai = self.ai_results.get(cf.path, {})

        ranges: list[tuple[int, int, str]] = []
        offset = 0
        for hunk in sorted(cf.hunks, key=lambda h: h.start_line):
            orig_len = hunk.end_line - hunk.start_line + 1
            if hunk.index in file_res:
                resolved = file_res[hunk.index]
                new_len = len(resolved.splitlines())
                # Determine source
                if hunk.index in file_ai and resolved == file_ai[hunk.index].resolved_content:
                    source = "IA"
                elif resolved == hunk.ours_content:
                    source = "Old"
                elif resolved == hunk.theirs_content:
                    source = "In"
                else:
                    source = "Ed"  # edited
            else:
                # Default: theirs (feature) for auto-merged
                new_len = len(hunk.theirs_content.splitlines())
                source = "In"

            merged_start = hunk.start_line + offset
            merged_end = merged_start + max(0, new_len - 1)
            ranges.append((merged_start, merged_end, source))
            offset += new_len - orig_len

        return ranges

    def _scroll_to_current_hunk(self) -> None:
        """Scroll all 3 panels to the current hunk's position. Fast."""
        cf = self._current_file()

        hunk = self._current_hunk()
        if hunk is None:
            # No hunks at all (empty auto-merged file)
            label = "[AUTO-MERGED]"
            self._safe_set_label("#old-panel", label)
            self._safe_set_label("#new-panel", label)
            self._safe_set_label("#merged-panel", label)
            self.call_after_refresh(self._do_scrolls, 0, 0, 0)
            return

        total = len(cf.hunks)
        prefix = "Región" if cf.is_auto_merged else "Conflicto"
        conflict_label = f"[{prefix} {self.current_hunk_idx + 1}/{total}]"

        cache = self._version_cache.get(cf.path)
        if not cache:
            return

        old_pos = cache["old_positions"].get(hunk.index, 0)
        new_pos = cache["new_positions"].get(hunk.index, 0)

        merged_pos = None
        merged_ranges = self._get_merged_conflict_ranges(cf)
        if merged_ranges:
            hunk_in_order = sorted(cf.hunks, key=lambda h: h.start_line)
            try:
                pos_in_ranges = [h.index for h in hunk_in_order].index(hunk.index)
                if pos_in_ranges < len(merged_ranges):
                    merged_pos = merged_ranges[pos_in_ranges][0]
            except (ValueError, IndexError):
                pass

        # Fallback: if we couldn't compute merged position, use old_pos
        if merged_pos is None:
            merged_pos = old_pos

        self._safe_set_label("#old-panel", f"{conflict_label} línea {old_pos + 1}")
        self._safe_set_label("#new-panel", f"{conflict_label} línea {new_pos + 1}")
        file_name = Path(cf.path).name
        self._safe_set_label("#merged-panel", f"{file_name} {conflict_label}")

        self.call_after_refresh(self._do_scrolls, old_pos, new_pos, merged_pos)

    def _safe_set_label(self, panel_id: str, text: str) -> None:
        try:
            panel = self.query_one(panel_id, DiffFilePanel)
            panel.set_conflict_indicator(text)
        except Exception:
            pass

    def _do_scrolls(self, old_pos: int, new_pos: int, merged_pos: int | None) -> None:
        """Perform scrolls after the refresh cycle completes."""
        def _scroll(panel_id: str, line_idx: int) -> None:
            try:
                panel = self.query_one(panel_id, DiffFilePanel)
                log_id = f"#{panel_id.lstrip('#')}-log"
                log = panel.query_one(log_id, RichLog)
                log.scroll_to(y=max(0, line_idx - 3), animate=False)
            except Exception:
                pass

        _scroll("#old-panel", old_pos)
        _scroll("#new-panel", new_pos)
        if merged_pos is not None:
            _scroll("#merged-panel", merged_pos)

    def _build_file_with_conflict_marks(
        self, cf: ConflictFile, side: str,
    ) -> tuple[str, dict[int, str], dict[int, int]]:
        """Build a clean file version and classify conflict lines.

        Returns (file_content, line_type_map, hunk_positions):
          - file_content: clean file without markers
          - line_type_map: {line_idx: "added"|"removed"|"changed"|"normal"}
          - hunk_positions: {hunk_index: first_line_idx_in_result}
        """
        import difflib

        lines = cf.original_content.splitlines(keepends=True)
        result: list[str] = []
        line_types: dict[int, str] = {}
        hunk_positions: dict[int, int] = {}
        hunk_idx = 0
        i = 0
        while i < len(lines):
            stripped = lines[i].rstrip("\n\r")
            if stripped.startswith("<<<<<<<"):
                ours_lines: list[str] = []
                theirs_lines: list[str] = []
                in_ours = True
                i += 1
                while i < len(lines):
                    s = lines[i].rstrip("\n\r")
                    if s.startswith("|||||||"):
                        in_ours = False
                        i += 1
                        while i < len(lines) and not lines[i].rstrip("\n\r").startswith("======="):
                            i += 1
                        continue
                    elif s.startswith("======="):
                        in_ours = False
                        i += 1
                        continue
                    elif s.startswith(">>>>>>>"):
                        i += 1
                        break
                    else:
                        if in_ours:
                            ours_lines.append(lines[i])
                        else:
                            theirs_lines.append(lines[i])
                        i += 1

                chosen = ours_lines if side == "ours" else theirs_lines
                start = len(result)
                hunk_positions[hunk_idx] = start
                hunk_idx += 1
                result.extend(chosen)

                matcher = difflib.SequenceMatcher(None, ours_lines, theirs_lines)
                ours_types = ["added"] * len(ours_lines)
                theirs_types = ["added"] * len(theirs_lines)

                for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                    if tag == "equal":
                        for k in range(i1, i2):
                            ours_types[k] = "normal"
                        for k in range(j1, j2):
                            theirs_types[k] = "normal"
                    elif tag == "delete":
                        for k in range(i1, i2):
                            ours_types[k] = "removed"
                    elif tag == "insert":
                        for k in range(j1, j2):
                            theirs_types[k] = "added"
                    elif tag == "replace":
                        for k in range(i1, i2):
                            ours_types[k] = "changed"
                        for k in range(j1, j2):
                            theirs_types[k] = "changed"

                types_for_chosen = ours_types if side == "ours" else theirs_types
                for k, ltype in enumerate(types_for_chosen):
                    line_types[start + k] = ltype
            else:
                result.append(lines[i])
                i += 1
        return "".join(result), line_types, hunk_positions

    def _build_merged_file(self, cf: ConflictFile) -> str:
        """Build the merged file: resolved hunks applied, unresolved show ours side."""
        lines = cf.original_content.splitlines(keepends=True)
        file_res = self.resolutions.get(cf.path, {})

        # Apply resolutions bottom-to-top
        sorted_hunks = sorted(cf.hunks, key=lambda h: h.start_line, reverse=True)
        for hunk in sorted_hunks:
            if hunk.index in file_res:
                resolved = file_res[hunk.index]
                if resolved and not resolved.endswith("\n"):
                    resolved += "\n"
                resolved_lines = resolved.splitlines(keepends=True)
                lines[hunk.start_line:hunk.end_line + 1] = resolved_lines
            else:
                # Unresolved: show ours content (remove markers)
                ours: list[str] = []
                in_ours = True
                for j in range(hunk.start_line + 1, hunk.end_line):
                    s = lines[j].rstrip("\n\r") if j < len(lines) else ""
                    if s.startswith("|||||||"):
                        in_ours = False
                    elif s.startswith("======="):
                        in_ours = False
                    elif not s.startswith(">>>>>>>") and in_ours:
                        ours.append(lines[j])
                lines[hunk.start_line:hunk.end_line + 1] = ours

        return "".join(lines)

    def _get_merged_conflict_ranges(self, cf: ConflictFile) -> list[tuple[int, int, str]]:
        """Get conflict zone ranges + source labels in the merged file."""
        file_res = self.resolutions.get(cf.path, {})
        file_ai = self.ai_results.get(cf.path, {})
        ranges: list[tuple[int, int, str]] = []

        offset = 0
        for hunk in sorted(cf.hunks, key=lambda h: h.start_line):
            original_hunk_lines = hunk.end_line - hunk.start_line + 1

            if hunk.index in file_res:
                resolved = file_res[hunk.index]
                resolved_count = len(resolved.splitlines())
                if hunk.index in file_ai and resolved == file_ai[hunk.index].resolved_content:
                    source = "IA"
                elif resolved == hunk.ours_content:
                    source = "Old"
                elif resolved == hunk.theirs_content:
                    source = "In"
                else:
                    source = "Ed"
            else:
                resolved_count = len(hunk.ours_content.splitlines())
                source = "Old"  # default for unresolved conflicts

            merged_start = hunk.start_line + offset
            merged_end = merged_start + max(0, resolved_count - 1)

            current = self._current_hunk()
            if current and (hunk.index == current.index or hunk.index not in file_res):
                ranges.append((merged_start, max(merged_start, merged_end), source))

            # Offset changes: original had original_hunk_lines, now has resolved_count
            offset += resolved_count - original_hunk_lines

        return ranges

    # ─── ESC Menu ───

    def action_open_menu(self) -> None:
        """ESC or F10: open the legacy menu OR use the menu bar."""
        self.push_screen(MenuScreen(), callback=self._handle_menu_action)

    def _handle_menu_action(self, choice) -> None:
        """Unified handler for both ESC menu and Windows-style menu bar."""
        if not choice:
            return
        actions = {
            # IA
            "resumen": self._run_overview,
            "analizar": self.action_analyze_ai,
            "diff_ia": self.action_diff_ai,
            "cambiar_proveedor": self._action_change_provider,
            "cambiar_modelo": self._action_change_model,
            "cambiar_apikey": self._action_change_api_key,
            "combinar": self.action_combine_ai,
            "mecanico": self.action_mechanical_merge,
            # Navegar
            "anterior": self.action_prev_conflict,
            "siguiente": self.action_next_conflict,
            "ant_archivo": self.action_prev_file,
            "sig_archivo": self.action_next_file,
            "archivos": self.action_toggle_tree,
            # Herramientas
            "checksyntax": self.action_check_syntax,
            "editar": self.action_edit,
            "editar_archivo": self.action_edit_full_file,
            "base": self.action_keep_ours,
            "entrante": self.action_keep_theirs,
            "aceptar": self.action_accept,
            "saltar": self.action_skip,
            # Ayuda
            "ver_analisis": self.action_view_analysis,
            "maximizar": self.action_toggle_analysis,
            "teclas": self._action_show_help,
            # Archivo
            "guardar": self.action_write_all,
            "salir": self.action_quit_app,
            # Legacy ESC menu IDs
            "diff_ai": self.action_diff_ai,
            "actual": self.action_keep_ours,
        }
        action = actions.get(choice)
        if action:
            action()

    # ─── Change IA actions (from menu) ───

    def _action_change_provider(self) -> None:
        """Open the full change provider screen."""
        from .menubar import ChangeProviderScreen
        model = self.provider.config.get("model", "")
        screen = ChangeProviderScreen(self.provider_name, model)
        self.push_screen(screen, callback=self._apply_provider_change)

    def _action_change_model(self) -> None:
        """Quick model change via the change provider screen."""
        self._action_change_provider()  # same screen, user changes model field

    def _action_change_api_key(self) -> None:
        """Quick API key change via the change provider screen."""
        self._action_change_provider()  # same screen, user changes key field

    def _apply_provider_change(self, result) -> None:
        """Apply the new provider/model/key from the ChangeProviderScreen."""
        if result is None:
            return

        from .providers import get_provider

        provider_name = result.get("provider", self.provider_name)
        model = result.get("model", "")
        api_key = result.get("api_key", "")

        # Build config for the new provider
        new_config = self._config.provider_config(provider_name).copy()
        if model:
            new_config["model"] = model
        if api_key:
            new_config["api_key"] = api_key

        try:
            new_provider = get_provider(provider_name, new_config)
            valid, err = new_provider.validate_config()
            if not valid:
                self.notify(f"Error: {err}", severity="error", timeout=5)
                return

            self.provider = new_provider
            self.provider_name = provider_name
            self.notify(
                f"IA cambiada a {provider_name} ({model})",
                severity="information", timeout=3,
            )

            # Update menu bar info
            try:
                from .menubar import MenuBar
                menubar = self.query_one(MenuBar)
                menubar.update_provider_info(provider_name, model)
            except Exception:
                pass

            self._refresh_view()
        except Exception as e:
            self.notify(f"Error al cambiar IA: {e}", severity="error", timeout=5)

    def _action_show_help(self) -> None:
        """Show help screen with key reference."""
        from .menubar import HelpScreen
        self.push_screen(HelpScreen())

    def _run_overview(self) -> None:
        """Open overview screen and generate AI summary."""
        screen = OverviewScreen("Generando resumen completo con IA...\n\nEsto puede tomar unos segundos.")
        self.push_screen(screen)
        self._generate_overview(screen)

    @work(thread=True)
    def _generate_overview(self, screen: OverviewScreen) -> None:
        from .prompt import build_overview_prompt

        commits = self.session_ctx.incoming_commits
        changed = self.session_ctx.all_changed_files
        conflicted = [cf.path for cf in self.conflict_files]

        # Get diff stats
        diff_stat = ""
        if self.merge_ctx.current_branch and self.merge_ctx.incoming_branch:
            diff_stat = git.get_diff_between(
                self.merge_ctx.current_branch,
                self.merge_ctx.incoming_branch,
            )

        messages = build_overview_prompt(
            commits, changed, conflicted, diff_stat, self.merge_ctx,
        )

        try:
            self.call_from_thread(
                self.notify, "Generando resumen completo...",
                severity="information", timeout=3,
            )

            result = self.provider.resolve_conflict(messages)
            self.token_usage.add(self.provider.last_input_tokens, self.provider.last_output_tokens)

            # The overview returns free text, not JSON — extract it
            if isinstance(result, dict):
                content = (
                    result.get("codigo_mergeado", "")
                    or result.get("explicacion", "")
                    or result.get("resolved_code", "")
                    or str(result)
                )
            else:
                content = str(result)

            # Save as feature summary for future conflict context
            if content:
                self.session_ctx.feature_summary = content[:1000]

            self.call_from_thread(screen.set_content, content)
            tokens = self.provider.last_input_tokens + self.provider.last_output_tokens
            self.call_from_thread(
                self.notify,
                f"Resumen generado — {tokens} tokens",
                severity="information", timeout=3,
            )
        except Exception as e:
            self.call_from_thread(
                screen.set_content,
                f"Error al generar resumen: {e}\n\nIntenta de nuevo con ESC → Resumen General.",
            )

    # ─── File Tree ───

    def action_toggle_tree(self) -> None:
        panel = self.query_one("#file-tree-panel", FileTreePanel)
        if self.tree_visible:
            panel.remove_class("visible")
            self.tree_visible = False
        else:
            panel.add_class("visible")
            self.tree_visible = True

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        if event.node.data is not None:
            try:
                idx = int(event.node.data)
                if 0 <= idx < len(self.conflict_files):
                    self.current_file_idx = idx
                    self.current_hunk_idx = 0
                    self._refresh_view()
            except (ValueError, TypeError):
                pass

    # ─── Toggle maximize analysis ───

    def action_toggle_analysis(self) -> None:
        bottom = self.query_one("#bottom-area")
        analysis = self.query_one("#analysis-panel")
        if self.analysis_maximized:
            bottom.remove_class("maximized")
            analysis.remove_class("maximized")
            self.analysis_maximized = False
        else:
            bottom.add_class("maximized")
            analysis.add_class("maximized")
            self.analysis_maximized = True

    # ─── Navigation ───

    def action_next_conflict(self) -> None:
        cf = self._current_file()
        # Lazy-populate hunks for auto-merged files so navigation works
        if cf.is_auto_merged and not cf.hunks:
            self._populate_auto_merged_hunks(cf)

        moved = False
        if self.current_hunk_idx < len(cf.hunks) - 1:
            self.current_hunk_idx += 1
            moved = True
        elif self.current_file_idx < len(self.conflict_files) - 1:
            self.current_file_idx += 1
            self.current_hunk_idx = 0
            moved = True

        if moved:
            self._refresh_view()
        else:
            self.notify("Último archivo/conflicto", severity="warning", timeout=1)

    def action_prev_conflict(self) -> None:
        moved = False
        if self.current_hunk_idx > 0:
            self.current_hunk_idx -= 1
            moved = True
        elif self.current_file_idx > 0:
            self.current_file_idx -= 1
            prev_cf = self.conflict_files[self.current_file_idx]
            if prev_cf.is_auto_merged and not prev_cf.hunks:
                self._populate_auto_merged_hunks(prev_cf)
            self.current_hunk_idx = max(0, len(prev_cf.hunks) - 1)
            moved = True

        if moved:
            self._refresh_view()
        else:
            self.notify("Primer archivo/conflicto", severity="warning", timeout=1)

    def action_next_file(self) -> None:
        if self.current_file_idx < len(self.conflict_files) - 1:
            self.current_file_idx += 1
            self.current_hunk_idx = 0
            self._refresh_view()

    def _invalidate_ai_diff(self) -> None:
        cf = self._current_file()
        if cf.path in self._ai_diff:
            del self._ai_diff[cf.path]

    def action_prev_file(self) -> None:
        if self.current_file_idx > 0:
            self.current_file_idx -= 1
            self.current_hunk_idx = 0
            self._refresh_view()

    # ─── AI: Analyze (r) vs Combine (c) ───

    def _format_ai_error(self, err: Exception) -> str:
        """Format AI errors with user-friendly messages for common cases."""
        msg = str(err).lower()
        if "429" in msg or "rate_limit" in msg or "rate limit" in msg:
            return (
                "⚠ Rate limit alcanzado. Espera 1 minuto o usa --provider ollama. "
                "Tip: reduce el tamaño del contexto en config."
            )
        if "401" in msg or "unauthorized" in msg or "invalid_api_key" in msg:
            return "⚠ API key inválida. Revisa config: gitresolve config show"
        if "timeout" in msg or "timed out" in msg:
            return "⚠ Timeout. La IA tardó demasiado. Intenta de nuevo."
        if "connection" in msg or "resolve host" in msg:
            return "⚠ Sin conexión. Verifica tu internet o usa --provider ollama."
        return f"Error de IA: {str(err)[:200]}"

    def _read_full_file(self, cf: ConflictFile) -> str:
        try:
            with open(cf.path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return cf.original_content

    def _populate_auto_merged_hunks(self, cf: ConflictFile) -> None:
        """Generate pseudo-hunks from diff regions for an auto-merged file.

        Each region of change (grouped if close together) becomes a hunk that
        can be navigated, analyzed, and resolved independently.
        """
        if not cf.is_auto_merged or cf.hunks:
            return

        import difflib
        base_lines = cf.base_content.splitlines()
        feat_lines = cf.original_content.splitlines()

        matcher = difflib.SequenceMatcher(None, base_lines, feat_lines)
        opcodes = matcher.get_opcodes()

        # Keep only changed opcodes
        changes = [
            (tag, i1, i2, j1, j2)
            for tag, i1, i2, j1, j2 in opcodes
            if tag != "equal"
        ]
        if not changes:
            return

        # Merge changes that are within MERGE_THRESHOLD lines of each other
        MERGE_THRESHOLD = 15
        merged: list[list[int]] = []
        current = [changes[0][1], changes[0][2], changes[0][3], changes[0][4]]
        for _, i1, i2, j1, j2 in changes[1:]:
            if i1 - current[1] <= MERGE_THRESHOLD:
                current[1] = i2
                current[3] = j2
            else:
                merged.append(current)
                current = [i1, i2, j1, j2]
        merged.append(current)

        # Create a hunk per merged region
        hunks: list[ConflictHunk] = []
        CONTEXT = 10
        for idx, (i1, i2, j1, j2) in enumerate(merged):
            ours_content = "\n".join(base_lines[i1:i2])
            theirs_content = "\n".join(feat_lines[j1:j2])
            if ours_content:
                ours_content += "\n"
            if theirs_content:
                theirs_content += "\n"

            ctx_start = max(0, i1 - CONTEXT)
            ctx_before = "\n".join(base_lines[ctx_start:i1])
            if ctx_before:
                ctx_before += "\n"
            ctx_end_base = min(len(base_lines), i2 + CONTEXT)
            ctx_after = "\n".join(base_lines[i2:ctx_end_base])
            if ctx_after:
                ctx_after += "\n"

            hunks.append(ConflictHunk(
                file_path=cf.path,
                index=idx,
                ours_label="base",
                theirs_label="feature",
                ours_content=ours_content,
                theirs_content=theirs_content,
                context_before=ctx_before,
                context_after=ctx_after,
                start_line=i1,
                end_line=i2 - 1,  # i2-1 for normal replace; i1-1 for insert (empty base range)
            ))

        cf.hunks = hunks

    def _make_pseudo_hunk(self, cf: ConflictFile) -> ConflictHunk:
        """Create a pseudo-hunk representing the whole file (for auto-merged files)."""
        return ConflictHunk(
            file_path=cf.path,
            index=0,
            ours_label="base",
            theirs_label="feature",
            ours_content=cf.base_content,
            theirs_content=cf.original_content,
            context_before="",
            context_after="",
            start_line=0,
            end_line=len(cf.original_content.splitlines()),
        )

    def _current_hunk_or_pseudo(self) -> ConflictHunk | None:
        """Get current hunk, or a pseudo-hunk for auto-merged files."""
        cf = self._current_file()
        if cf.is_auto_merged:
            return self._make_pseudo_hunk(cf)
        return self._current_hunk()

    def _parse_ai_analysis(self, result: dict) -> Analysis:
        return Analysis(
            ours_intent=result.get("intencion_actual", result.get("ours_intent", "")),
            theirs_intent=result.get("intencion_entrante", result.get("theirs_intent", "")),
            conflict_reason=result.get("razon_conflicto", result.get("conflict_reason", "")),
            risk_areas=result.get("riesgos", result.get("risk_areas", [])),
            recommendation=result.get("recomendacion", result.get("recommendation", "combinar")),
        )

    # --- r = Analyze only (explain the conflict, do NOT generate code) ---

    def action_analyze_ai(self) -> None:
        self._do_analyze()

    def _set_activity(self, activity: tuple[str, str]) -> None:
        """Update the status bar activity indicator from anywhere."""
        try:
            status = self.query_one("#status-bar", StatusBar)
            status.set_activity(activity)
        except Exception:
            pass

    @work(thread=True)
    def _do_analyze(self) -> None:
        from .prompt import build_analyze_only_prompt

        hunk = self._current_hunk_or_pseudo()
        if hunk is None:
            return
        cf = self._current_file()
        full_content = self._read_full_file(cf)

        messages = build_analyze_only_prompt(
            hunk, full_content, self.merge_ctx, self.session_ctx,
        )

        self.call_from_thread(self._set_activity, StatusBar.ACTIVITY_AI)
        self.call_from_thread(
            self.notify, "Analizando conflicto...", severity="information", timeout=2,
        )

        try:
            result = self.provider.resolve_conflict(messages)
            self.token_usage.add(self.provider.last_input_tokens, self.provider.last_output_tokens)
            tokens = self.provider.last_input_tokens + self.provider.last_output_tokens

            analysis = self._parse_ai_analysis(result)

            # Store analysis without resolved code — panel Merged stays empty
            resolution = Resolution(
                hunk=hunk,
                resolved_content="",  # NO code generated
                explanation=result.get("explicacion", result.get("explanation", "")),
                confidence=result.get("confianza", result.get("confidence", "media")),
                analysis=analysis,
                tokens_used=tokens,
            )

            if cf.path not in self.ai_results:
                self.ai_results[cf.path] = {}
            self.ai_results[cf.path][hunk.index] = resolution

            self.call_from_thread(self._refresh_view)
            self.call_from_thread(
                self.notify,
                f"Análisis listo — {tokens} tokens. Presiona 'c' para combinar.",
                severity="information", timeout=4,
            )
        except Exception as e:
            self.call_from_thread(self._set_activity, StatusBar.ACTIVITY_ERROR)
            self.call_from_thread(
                self.notify, self._format_ai_error(e), severity="error", timeout=10,
            )

    # --- c = Combine (generate merged code and show in panel) ---

    def action_combine_ai(self) -> None:
        self._do_combine()

    @work(thread=True)
    def _do_combine(self) -> None:
        cf = self._current_file()
        regions = None  # unused in this path (legacy)

        hunk = self._current_hunk()
        if hunk is None:
            self.call_from_thread(
                self.notify, "No hay hunk/región actual", severity="warning", timeout=2,
            )
            return

        # Use the same resolution prompt for both conflicts and auto-merged regions
        # The hunk carries ours/theirs content and start/end_line positions
        # For auto-merged files, hunk coordinates are in base_content space
        if cf.is_auto_merged:
            full_content = cf.base_content
        else:
            full_content = self._read_full_file(cf)

        messages = build_resolution_prompt(
            hunk, full_content, self.merge_ctx, self.session_ctx,
        )

        self.call_from_thread(self._set_activity, StatusBar.ACTIVITY_AI)
        self.call_from_thread(
            self.notify, "Combinando con IA — generando código mergeado...",
            severity="information", timeout=3,
        )

        try:
            result = self.provider.resolve_conflict(messages)
            self.token_usage.add(self.provider.last_input_tokens, self.provider.last_output_tokens)
            tokens = self.provider.last_input_tokens + self.provider.last_output_tokens

            analysis = self._parse_ai_analysis(result)

            # If we used regional merge, stitch the regions back into the full file
            if regions is not None:
                resolved_code = self._apply_regional_merge(cf, regions, result)
            else:
                resolved_code = result.get("codigo_mergeado", result.get("resolved_code", ""))

                # Sanity check: if the AI returned WAY too many lines, it probably
                # included context it shouldn't have. Reject and fallback.
                ours_ln = len(hunk.ours_content.rstrip().splitlines()) or 1
                theirs_ln = len(hunk.theirs_content.rstrip().splitlines()) or 1
                expected_max = (ours_ln + theirs_ln) * 3 + 10  # generous ceiling
                actual_lines = len(resolved_code.splitlines())
                if actual_lines > expected_max:
                    self.call_from_thread(
                        self.notify,
                        f"IA devolvió {actual_lines} líneas pero el bloque era de "
                        f"{ours_ln}+{theirs_ln}. Rechazado para prevenir duplicación.",
                        severity="error", timeout=6,
                    )
                    return

            resolution = Resolution(
                hunk=hunk,
                resolved_content=resolved_code,
                explanation=result.get("explicacion", result.get("explanation", "")),
                confidence=result.get("confianza", result.get("confidence", "media")),
                analysis=analysis,
                tokens_used=tokens,
            )

            if cf.path not in self.ai_results:
                self.ai_results[cf.path] = {}
            self.ai_results[cf.path][hunk.index] = resolution

            if cf.path not in self.resolutions:
                self.resolutions[cf.path] = {}
            self.resolutions[cf.path][hunk.index] = resolved_code

            summary = result.get("resumen_cambio", "")
            if summary:
                self.session_ctx.add_resolution(cf.path, summary)

            self.call_from_thread(self._refresh_view)
            self.call_from_thread(
                self.notify,
                f"Código mergeado listo (confianza: {resolution.confidence}) — {tokens} tokens. "
                f"Revisa en Merged. Enter=aceptar, e=editar.",
                severity="information", timeout=5,
            )
        except Exception as e:
            self.call_from_thread(self._set_activity, StatusBar.ACTIVITY_ERROR)
            self.call_from_thread(
                self.notify, self._format_ai_error(e), severity="error", timeout=10,
            )

    def _apply_regional_merge(
        self,
        cf: ConflictFile,
        regions: list[dict[str, Any]],
        ai_result: dict[str, Any],
    ) -> str:
        """Apply the AI's regional merge results back to the full file.

        Takes the base file and replaces each region with the AI-merged version.
        Works bottom-to-top to preserve line positions.
        """
        regiones_ai = ai_result.get("regiones", [])
        if not regiones_ai:
            # AI didn't return the expected format; fall back
            return ai_result.get("codigo_mergeado", "") or cf.base_content

        # Map indice → codigo_mergeado
        merged_by_idx: dict[int, str] = {}
        for r in regiones_ai:
            if isinstance(r, dict) and "indice" in r:
                try:
                    merged_by_idx[int(r["indice"])] = r.get("codigo_mergeado", "")
                except (ValueError, TypeError):
                    pass

        # Start from base_content and apply regions bottom-to-top
        lines = cf.base_content.splitlines()

        # Sort regions by base_change_start descending
        sorted_regions = sorted(
            enumerate(regions, 1),
            key=lambda t: t[1]["base_change_start"],
            reverse=True,
        )

        for idx, region in sorted_regions:
            merged_text = merged_by_idx.get(idx)
            if merged_text is None:
                continue
            # Replace lines from base_start to (base_start + len of original region)
            # base_start is 1-based, so subtract 1 for 0-based index
            start_0 = region["base_start"] - 1
            # The original base region spans base_start to the end of its context window
            # We need to know how many lines were in the base region
            base_region_lines = region["base"].splitlines()
            end_0 = start_0 + len(base_region_lines)

            merged_lines = merged_text.splitlines()
            lines[start_0:end_0] = merged_lines

        return "\n".join(lines) + ("\n" if cf.base_content.endswith("\n") else "")

    # ─── Mechanical Merge (no AI) ───

    def action_mechanical_merge(self) -> None:
        """Merge both sides mechanically: keep Old + insert New additions. No AI, no tokens."""
        import difflib

        cf = self._current_file()
        hunk = self._current_hunk()
        if hunk is None:
            return

        ours_lines = hunk.ours_content.splitlines(keepends=True)
        theirs_lines = hunk.theirs_content.splitlines(keepends=True)

        # Use SequenceMatcher to combine both sides
        matcher = difflib.SequenceMatcher(None, ours_lines, theirs_lines)
        result: list[str] = []

        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                # Same in both — keep once
                result.extend(ours_lines[i1:i2])
            elif tag == "delete":
                # Only in Old — keep (don't lose existing code)
                result.extend(ours_lines[i1:i2])
            elif tag == "insert":
                # Only in New — INSERT (this is what was missing)
                result.extend(theirs_lines[j1:j2])
            elif tag == "replace":
                # Both sides changed same area — keep BOTH (Old first, New after)
                result.extend(ours_lines[i1:i2])
                # Only add theirs if they're truly different
                theirs_block = theirs_lines[j1:j2]
                ours_block = ours_lines[i1:i2]
                if theirs_block != ours_block:
                    result.extend(theirs_block)

        merged = "".join(result)

        # Store as resolution
        if cf.path not in self.resolutions:
            self.resolutions[cf.path] = {}
        self.resolutions[cf.path][hunk.index] = merged

        added = sum(1 for tag, _, _, _, _ in matcher.get_opcodes() if tag == "insert")
        replaced = sum(1 for tag, _, _, _, _ in matcher.get_opcodes() if tag == "replace")

        self.notify(
            f"Merge mecánico: {added} inserciones, {replaced} combinaciones. "
            "Revisa en Merged, edita con 'e' si necesitas ajustar.",
            severity="information", timeout=4,
        )
        self._refresh_view()

    @work(thread=True)
    def _generate_feature_summary(self) -> None:
        if not self.session_ctx.incoming_commits:
            return
        try:
            messages = build_summary_prompt(
                self.session_ctx.incoming_commits,
                self.session_ctx.all_changed_files,
            )
            result = self.provider.resolve_conflict(messages)
            self.token_usage.add(self.provider.last_input_tokens, self.provider.last_output_tokens)
            if isinstance(result, dict):
                summary = result.get("codigo_mergeado", "") or result.get("resolved_code", "") or str(result)
            else:
                summary = str(result)
            self.session_ctx.feature_summary = summary[:500]
        except Exception:
            pass

    # ─── View Analysis Fullscreen ───

    def action_view_analysis(self) -> None:
        cf = self._current_file()
        hunk = self._current_hunk()
        file_ai = self.ai_results.get(cf.path, {})
        resolution = file_ai.get(hunk.index)
        analysis = resolution.analysis if resolution else None
        self.push_screen(AnalysisFullScreen(analysis, resolution))

    # ─── Syntax Check ───

    def action_check_syntax(self) -> None:
        """Check syntax of all merged files using tree-sitter."""
        from .syntax_checker import check_syntax, is_supported

        self._set_activity(StatusBar.ACTIVITY_LOADING)

        results = []
        for cf in self.conflict_files:
            if not is_supported(cf.path):
                continue

            # Build the merged content for this file
            if cf.is_auto_merged:
                merged = self._build_auto_merged_file(cf)
            elif self.resolutions.get(cf.path):
                merged = self._build_merged_file(cf)
            else:
                continue  # no resolutions, skip

            result = check_syntax(cf.path, merged)
            results.append(result)

        self._set_activity(StatusBar.ACTIVITY_READY)

        if not results:
            self.notify(
                "No hay archivos soportados para check de sintaxis (soportados: .cs, .py, .js, .ts)",
                severity="warning", timeout=4,
            )
            return

        total_errors = sum(len(r.errors) for r in results)
        if total_errors == 0:
            self.notify(
                f"Sintaxis OK en {len(results)} archivo(s)",
                severity="information", timeout=3,
            )
        else:
            self.notify(
                f"{total_errors} error(es) de sintaxis en {sum(1 for r in results if not r.ok)} archivo(s)",
                severity="error", timeout=5,
            )

        self.push_screen(SyntaxResultScreen(results))

    # ─── AI Diff (semantic method-level diff) ───

    def action_diff_ai(self) -> None:
        self._do_ai_diff()

    @work(thread=True)
    def _do_ai_diff(self) -> None:
        """Ask the AI to find real semantic differences in the conflicted methods."""
        from .prompt import build_method_diff_prompt, EXTENSION_MAP

        cf = self._current_file()
        if cf.path not in self._version_cache:
            return

        cache = self._version_cache[cf.path]
        old_lines_all = cache["old_content"].splitlines()
        new_lines_all = cache["new_content"].splitlines()

        ext = Path(cf.path).suffix.lower()
        language = EXTENSION_MAP.get(ext, "Desconocido")

        self.call_from_thread(self._set_activity, StatusBar.ACTIVITY_AI)
        self.call_from_thread(
            self.notify, "Analizando métodos con IA...",
            severity="information", timeout=3,
        )

        ai_old: set[int] = set()
        ai_new: set[int] = set()

        # For each hunk, extract the method from both versions and ask AI
        try:
            for hunk in cf.hunks:
                # Get method from old version
                old_method, old_method_start = self._extract_method_with_offset(
                    old_lines_all, hunk.start_line,
                )
                new_method, new_method_start = self._extract_method_with_offset(
                    new_lines_all, hunk.start_line,
                )

                if not old_method or not new_method:
                    continue

                # Ask AI to find real diffs
                messages = build_method_diff_prompt(
                    f"hunk_{hunk.index}", old_method, new_method, language,
                )
                result = self.provider.resolve_conflict(messages)
                self.token_usage.add(self.provider.last_input_tokens, self.provider.last_output_tokens)

                # Parse result — lines are 1-based within the method
                removed = result.get("lineas_eliminadas", []) or []
                added = result.get("lineas_agregadas", []) or []

                for ln in removed:
                    try:
                        absolute = old_method_start + int(ln) - 1
                        ai_old.add(absolute)
                    except (ValueError, TypeError):
                        pass

                for ln in added:
                    try:
                        absolute = new_method_start + int(ln) - 1
                        ai_new.add(absolute)
                    except (ValueError, TypeError):
                        pass

            self._ai_diff[cf.path] = (ai_old, ai_new)
            # Force rerender since we changed the diff highlights
            self._last_rendered_file = ""
            self.call_from_thread(self._refresh_view)
            self.call_from_thread(
                self.notify,
                f"Diff IA listo — {len(ai_old)} cambios en OLD, {len(ai_new)} en NEW",
                severity="information", timeout=4,
            )
        except Exception as e:
            self.call_from_thread(self._set_activity, StatusBar.ACTIVITY_ERROR)
            self.call_from_thread(
                self.notify, f"Error diff IA: {e}", severity="error", timeout=5,
            )

    def _extract_method_with_offset(
        self, lines: list[str], around_line: int,
    ) -> tuple[str, int]:
        """Extract the method containing a line, and return (method_text, start_line_0based)."""
        if not lines or around_line >= len(lines):
            return "", 0

        def_patterns = [
            "def ", "async def ", "function ", "async function ",
            "func ", "fn ", "public ", "private ", "protected ",
            "class ", "export function ", "export async function ",
        ]

        # Search backwards for method start
        method_start = max(0, around_line - 30)
        for i in range(min(around_line, len(lines) - 1), -1, -1):
            stripped = lines[i].lstrip()
            if any(stripped.startswith(p) for p in def_patterns):
                method_start = i
                break

        # Search forward for method end (heuristic: next top-level definition)
        base_indent = len(lines[method_start]) - len(lines[method_start].lstrip()) if method_start < len(lines) else 0
        method_end = min(len(lines) - 1, around_line + 30)
        for i in range(around_line + 1, len(lines)):
            if not lines[i].strip():
                continue
            indent = len(lines[i]) - len(lines[i].lstrip())
            if indent <= base_indent:
                stripped = lines[i].lstrip()
                if any(stripped.startswith(p) for p in def_patterns):
                    method_end = i - 1
                    break

        method_text = "\n".join(lines[method_start:method_end + 1])
        return method_text, method_start

    # ─── Actions ───

    def _guard_auto_merged(self) -> bool:
        """Deprecated: auto-merged files can now be resolved like conflicts."""
        return False

    def action_accept(self) -> None:
        """Accept the current state of the merged panel for the current region/hunk."""
        cf = self._current_file()
        hunk = self._current_hunk()
        if hunk is None:
            return

        if cf.path not in self.resolutions:
            self.resolutions[cf.path] = {}
        file_res = self.resolutions[cf.path]

        if hunk.index in file_res:
            source = "actual"
            file_ai = self.ai_results.get(cf.path, {})
            if hunk.index in file_ai and file_res[hunk.index] == file_ai[hunk.index].resolved_content:
                source = "combinación IA"
        else:
            # Default: feature side (theirs) for auto-merged regions
            default = hunk.theirs_content if cf.is_auto_merged else hunk.ours_content
            file_res[hunk.index] = default
            source = "entrante (default)" if cf.is_auto_merged else "lado actual (default)"

        self.resolved_count += 1
        self.notify(f"Aceptado: {source}", severity="information", timeout=2)
        self._refresh_view()
        self._auto_advance()

    def action_keep_ours(self) -> None:
        cf = self._current_file()
        hunk = self._current_hunk()
        if hunk is None:
            return
        if cf.path not in self.resolutions:
            self.resolutions[cf.path] = {}
        self.resolutions[cf.path][hunk.index] = hunk.ours_content
        self.resolved_count += 1
        label = "Se mantuvo BASE" if cf.is_auto_merged else "Se mantuvo ACTUAL (base)"
        self.notify(label, severity="information", timeout=2)
        self._refresh_view()
        self._auto_advance()

    def action_keep_theirs(self) -> None:
        cf = self._current_file()
        hunk = self._current_hunk()
        if hunk is None:
            return
        if cf.path not in self.resolutions:
            self.resolutions[cf.path] = {}
        self.resolutions[cf.path][hunk.index] = hunk.theirs_content
        self.resolved_count += 1
        label = "Se mantuvo FEATURE" if cf.is_auto_merged else "Se mantuvo ENTRANTE (feature)"
        self.notify(label, severity="information", timeout=2)
        self._refresh_view()
        self._auto_advance()

    def action_edit(self) -> None:
        cf = self._current_file()
        file_res = self.resolutions.get(cf.path, {})
        hunk = self._current_hunk()
        if hunk is None:
            return

        # Start with AI result if available, else existing resolution, else theirs/ours
        file_ai = self.ai_results.get(cf.path, {})
        if hunk.index in file_res:
            initial = file_res[hunk.index]
        elif hunk.index in file_ai:
            initial = file_ai[hunk.index].resolved_content
        elif cf.is_auto_merged:
            initial = hunk.theirs_content
        else:
            initial = hunk.ours_content

        # Build region label
        total = len(cf.hunks)
        idx = self.current_hunk_idx + 1
        prefix = "Región" if cf.is_auto_merged else "Conflicto"
        label = f"{prefix} {idx}/{total}"

        # Open inline editor
        screen = EditScreen(initial, cf.path, label)
        self.push_screen(screen, callback=self._handle_edit_result)

    def _handle_edit_result(self, result: str | None) -> None:
        """Callback when the inline editor closes."""
        if result is None:
            self.notify("Edición cancelada", severity="warning", timeout=2)
            return

        cf = self._current_file()
        hunk = self._current_hunk()
        if hunk is None:
            return

        if cf.path not in self.resolutions:
            self.resolutions[cf.path] = {}
        self.resolutions[cf.path][hunk.index] = result
        self.resolved_count += 1
        self.notify("Edición guardada", severity="information", timeout=2)
        self._refresh_view()
        self._auto_advance()

    def action_edit_full_file(self) -> None:
        """Open the COMPLETE merged file in the inline editor.

        The user sees ALL the code with line numbers, can navigate anywhere,
        copy/paste lines from Old or New, and edit freely.
        """
        cf = self._current_file()

        # Build the full merged content
        if cf.is_auto_merged:
            full_content = self._build_auto_merged_file(cf)
        else:
            full_content = self._build_merged_file(cf)

        file_name = Path(cf.path).name
        screen = EditScreen(full_content, cf.path, f"Archivo completo — {file_name}")
        self.push_screen(screen, callback=self._handle_full_file_edit_result)

    def _handle_full_file_edit_result(self, result: str | None) -> None:
        """Callback when the full-file editor closes."""
        if result is None:
            self.notify("Edición cancelada", severity="warning", timeout=2)
            return

        cf = self._current_file()

        # Store as a full-file override: key "_full" marks it as a complete file replacement
        if cf.path not in self.resolutions:
            self.resolutions[cf.path] = {}
        self.resolutions[cf.path]["_full"] = result

        # Mark all hunks as resolved
        for hunk in cf.hunks:
            self.resolutions[cf.path][hunk.index] = "__full_override__"
        self.resolved_count += len(cf.hunks)

        self.notify(
            f"Archivo completo guardado ({len(result.splitlines())} líneas)",
            severity="information", timeout=3,
        )

        # Force re-render merged panel
        self._last_rendered_file = ""
        self._refresh_view()

    def action_skip(self) -> None:
        cf = self._current_file()
        file_res = self.resolutions.get(cf.path, {})
        hunk = self._current_hunk()
        if hunk is None:
            return
        if hunk.index in file_res:
            del file_res[hunk.index]
        self.notify("Saltado", severity="warning", timeout=1)
        self._refresh_view()
        self._auto_advance()

    def _auto_advance(self) -> None:
        cf = self._current_file()
        file_res = self.resolutions.get(cf.path, {})
        # Try next hunk in current file
        if not cf.is_auto_merged:
            for i in range(self.current_hunk_idx + 1, len(cf.hunks)):
                if i not in file_res:
                    self.current_hunk_idx = i
                    self._refresh_view()
                    return
        # Move to next file with unresolved hunks
        for fi in range(self.current_file_idx + 1, len(self.conflict_files)):
            next_cf = self.conflict_files[fi]
            if next_cf.is_auto_merged:
                continue
            next_res = self.resolutions.get(next_cf.path, {})
            for hi in range(len(next_cf.hunks)):
                if hi not in next_res:
                    self.current_file_idx = fi
                    self.current_hunk_idx = hi
                    self._refresh_view()
                    return
        self._refresh_view()

    def action_write_all(self) -> None:
        if not self.resolutions:
            self.notify("Nada que guardar", severity="warning")
            return
        self._set_activity(StatusBar.ACTIVITY_SAVING)
        repo_root = git.get_repo_root()
        written = 0
        for cf in self.conflict_files:
            file_res = self.resolutions.get(cf.path, {})
            if not file_res:
                continue

            # Full-file override takes priority
            if "_full" in file_res:
                new_content = file_res["_full"]
            elif cf.is_auto_merged:
                new_content = self._build_auto_merged_file_for_save(cf, file_res)
            else:
                new_content = self._apply_resolutions(cf, file_res)

            with open(cf.path, "w", encoding="utf-8") as f:
                f.write(new_content)
            written += 1
            if self.auto_stage:
                rel_path = os.path.relpath(cf.path, repo_root)
                git.stage_file(rel_path, repo_root)

        self.exit(
            message=f"{written} archivo(s), {self.resolved_count} cambios — {self.token_usage.display()} tokens"
        )

    def _build_auto_merged_file_for_save(
        self, cf: ConflictFile, file_res: dict[int, str],
    ) -> str:
        """Build final file content for save: base + resolutions.

        For hunks without an explicit resolution, uses the feature version
        (which is git's auto-merge default).
        """
        lines = cf.base_content.splitlines(keepends=True)
        sorted_hunks = sorted(cf.hunks, key=lambda h: h.start_line, reverse=True)
        for hunk in sorted_hunks:
            if hunk.index in file_res:
                content = file_res[hunk.index]
            else:
                # Unresolved: keep feature (git's auto-merge intent)
                content = hunk.theirs_content
            if content and not content.endswith("\n"):
                content += "\n"
            content_lines = content.splitlines(keepends=True)
            lines[hunk.start_line:hunk.end_line + 1] = content_lines
        return "".join(lines)

    def action_quit_app(self) -> None:
        if self.resolutions:
            self.notify(
                "Resoluciones sin guardar. 'w' guardar o 'q' de nuevo para salir.",
                severity="warning", timeout=3,
            )
            self._bindings.bind("q", "force_quit", "Forzar salir")
        else:
            self.exit()

    def action_force_quit(self) -> None:
        self.exit()

    def _apply_resolutions(self, cf: ConflictFile, resolutions: dict[int, str]) -> str:
        lines = cf.original_content.splitlines(keepends=True)
        for hunk in sorted(cf.hunks, key=lambda h: h.start_line, reverse=True):
            if hunk.index not in resolutions:
                continue
            resolved = resolutions[hunk.index]
            if resolved and not resolved.endswith("\n"):
                resolved += "\n"
            lines[hunk.start_line:hunk.end_line + 1] = resolved.splitlines(keepends=True)
        return "".join(lines)
