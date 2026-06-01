"""Textual TUI for `gitresolve catchup`.

Two screens:
  CatchupDashboardScreen  - 3-column navigable layout with checkboxes
  CatchupPreviewScreen    - per-file side-by-side preview (modal)

The CLI launches CatchupApp(plan, provider), interacts with the user, and
when the app exits inspects `app.action` and `app.plan` to decide whether to
run the apply phase.
"""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import Literal

from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.screen import ModalScreen, Screen
from textual.widgets import Footer, Static

from .models import CatchupFile, CatchupPlan


# --- file-extension → pygments lexer name (mirrors tui.py's _LEXER_MAP) ---
_LEXER_MAP: dict[str, str] = {
    ".py": "python", ".js": "javascript", ".ts": "typescript",
    ".tsx": "typescript", ".jsx": "javascript", ".java": "java",
    ".go": "go", ".rs": "rust", ".rb": "ruby", ".c": "c",
    ".cpp": "cpp", ".json": "json", ".yaml": "yaml", ".yml": "yaml",
    ".toml": "toml", ".html": "html", ".css": "css", ".sql": "sql",
    ".sh": "bash", ".md": "markdown", ".php": "php", ".cs": "csharp",
    ".swift": "swift", ".kt": "kotlin",
}


def _lexer_for(file_path: str) -> str:
    return _LEXER_MAP.get(Path(file_path).suffix.lower(), "text")


def _escape(text: str) -> str:
    """Escape Rich markup metacharacters."""
    return text.replace("[", r"\[")


# Zone styling. Keys: column index (0=yours, 1=theirs, 2=hot/warm combined).
_ZONE_TITLES = {
    0: ("🟩 TUYAS", "green"),
    1: ("🟦 EXTERNAS", "blue"),
    2: ("🟥/🟧 CALIENTES", "yellow"),
}


# ---------------------------------------------------------------------------
# Helper widgets
# ---------------------------------------------------------------------------


def _build_header_text(plan: CatchupPlan) -> str:
    stats = plan.stats()
    # New semantics: checked = "voy a revisar manualmente", unchecked = "auto-aprobar"
    return (
        f"[bold]{_escape(plan.fix_branch)}[/bold]  ←  "
        f"[bold]{_escape(plan.release_branch)}[/bold]   "
        f"[dim]·  {plan.days_diverged} días divergida  ·  "
        f"{len(plan.your_commits)} commits tuyos / "
        f"{len(plan.their_commits)} ajenos[/dim]\n"
        f"[yellow]Para revisión TUI:[/yellow] [bold]{stats['checked']}[/bold]    "
        f"[green]Auto-aprobadas:[/green] [bold]{stats['unchecked']}[/bold]    "
        f"[dim](total {stats['total']})[/dim]"
    )


def _build_summary_text(plan: CatchupPlan) -> str:
    fix = plan.fix_summary or "[dim](sin resumen IA — pasa sin --no-ai)[/dim]"
    rel = plan.release_summary or "[dim](sin resumen IA)[/dim]"
    fix_short = _escape(fix[:280] + ("…" if len(fix) > 280 else ""))
    rel_short = _escape(rel[:280] + ("…" if len(rel) > 280 else ""))
    return (
        f"[bold green]✍️  Tu fix:[/bold green] {fix_short}\n"
        f"[bold blue]📦 Release:[/bold blue] {rel_short}"
    )


class CatchupHeader(Static):
    """Top banner with branch info and stats."""

    def __init__(self, plan: CatchupPlan) -> None:
        super().__init__(_build_header_text(plan), id="catchup-header")
        self.plan = plan

    def render_header(self) -> None:
        self.update(_build_header_text(self.plan))


class SummaryStrip(Static):
    """Two compact summary lines (fix purpose + release delta)."""

    def __init__(self, plan: CatchupPlan) -> None:
        super().__init__(_build_summary_text(plan), id="summary-strip")
        self.plan = plan


def _build_column_text(
    col_index: int, files: list[CatchupFile], cursor: int, is_active: bool,
) -> Text:
    """Render a column as a Rich Text. no_wrap=True guarantees one file per row,
    so the cursor-to-scroll mapping stays correct regardless of path length.

    Checkbox semantics:
      [x] yellow = marked for manual review in the TUI
      [ ] green  = will be auto-applied with the zone's default action
    """
    title, color = _ZONE_TITLES[col_index]
    lines: list[str] = []
    title_marker = "▶ " if is_active else "  "
    lines.append(
        f"[bold {color}]{title_marker}{title} ({len(files)})[/bold {color}]"
    )
    lines.append("")
    if not files:
        lines.append("[dim]  (ninguno)[/dim]")
    for i, f in enumerate(files):
        if f.checked:
            checkbox = "[yellow]\\[x][/yellow]"  # → revisar manualmente
        else:
            checkbox = "[green]\\[ ][/green]"   # → auto
        cur = "[reverse]▶[/reverse]" if (is_active and i == cursor) else " "
        zone_tag = ""
        if col_index == 2:
            zone_tag = " 🟧" if f.zone == "warm" else " 🟥"
        path_safe = _escape(f.path)
        if is_active and i == cursor:
            lines.append(f"{cur} {checkbox} [bold]{path_safe}[/bold]{zone_tag}")
        else:
            lines.append(f"{cur} {checkbox} {path_safe}{zone_tag}")
    text = Text.from_markup("\n".join(lines))
    text.no_wrap = True
    text.overflow = "ellipsis"
    return text


class ZoneColumn(Static):
    """A single column showing files for one zone, with cursor + checkboxes."""

    cursor = reactive(0)

    def __init__(self, col_index: int, files: list[CatchupFile]) -> None:
        super().__init__(
            _build_column_text(col_index, files, 0, False),
            id=f"zone-col-{col_index}", classes="zone-col",
        )
        self.col_index = col_index
        self.files = files
        self.is_active = False  # set externally when this column has focus

    def watch_cursor(self, old: int, new: int) -> None:
        self.refresh_display()

    def set_active(self, active: bool) -> None:
        if self.is_active != active:
            self.is_active = active
            self.refresh_display()

    def refresh_display(self) -> None:
        self.update(_build_column_text(
            self.col_index, self.files, self.cursor, self.is_active,
        ))


class FileFooter(Static):
    """Dynamic detail of the currently-focused file."""

    def __init__(self) -> None:
        super().__init__("[dim](selecciona un archivo)[/dim]", id="file-footer")

    def set_file(self, cf: CatchupFile | None) -> None:
        if cf is None:
            self.update("[dim](sin archivo seleccionado)[/dim]")
            return
        zone_color = {
            "yours": "green", "theirs": "blue", "warm": "yellow", "hot": "red",
        }.get(cf.zone, "white")
        zone_label = {
            "yours": "🟩 tuya — solo en tu rama",
            "theirs": "🟦 externa — solo en release",
            "warm": "🟧 warm — métodos no colisionan, IA puede combinar",
            "hot":  "🟥 hot — requiere revisión manual",
        }.get(cf.zone, cf.zone)

        if cf.checked:
            action_hint = "[yellow]→ se abrirá en la TUI tradicional para revisar[/yellow]"
        else:
            auto_action = {
                "yours":  "→ se mantiene tu versión",
                "theirs": "→ se acepta la versión de release",
                "warm":   "→ la IA combinará ambos cambios",
                "hot":    "→ la IA intentará combinar (best-effort)",
            }.get(cf.zone, "→ auto")
            action_hint = f"[green]{auto_action}[/green]"

        parts = [
            f"[bold {zone_color}]{_escape(cf.path)}[/bold {zone_color}]  ·  {zone_label}",
            f"  {action_hint}",
        ]

        if cf.zone in ("warm", "hot"):
            parts.extend(_render_side_breakdown("✏️  Tu fix", cf.your_categorization, "green"))
            parts.extend(_render_side_breakdown("📦 Release", cf.their_categorization, "blue"))
            if cf.has_any_collision():
                parts.append(_render_collisions(cf))
        else:
            # yours / theirs zones: simple line count
            if cf.lines_added or cf.lines_removed:
                parts.append(
                    f"  [green]+{cf.lines_added}[/green] "
                    f"[red]−{cf.lines_removed}[/red] líneas"
                )
            elif cf.summary:
                parts.append(f"  [dim]{_escape(cf.summary)}[/dim]")
        self.update("\n".join(parts))


def _render_side_breakdown(label: str, cat, color: str) -> list[str]:
    """Render one side (your fix / release) of the method breakdown."""
    bullets: list[str] = []
    if cat.modified:
        bullets.append(f"     modificó: {_escape(', '.join(cat.modified))}")
    if cat.added:
        bullets.append(f"     agregó:   {_escape(', '.join(cat.added))}")
    if cat.deleted:
        bullets.append(f"     eliminó:  {_escape(', '.join(cat.deleted))}")
    if cat.renamed:
        rn = ", ".join(f"{old}→{new}" for old, new in cat.renamed)
        bullets.append(f"     renombró: {_escape(rn)}")
    if cat.sig_changed:
        sigs = ", ".join(n for n, _, _ in cat.sig_changed)
        bullets.append(f"     firma:    {_escape(sigs)}")
    if not bullets:
        return [f"  [bold {color}]{label}[/bold {color}]  [dim](sin cambios de métodos detectados)[/dim]"]
    return [f"  [bold {color}]{label}[/bold {color}]"] + bullets


def _render_collisions(cf: CatchupFile) -> str:
    """Render the collision banner (only called when there's at least one)."""
    parts: list[str] = []
    if cf.collisions_modified:
        parts.append(
            f"ambos modifican [bold]{_escape(', '.join(cf.collisions_modified))}[/bold]"
        )
    if cf.collisions_added:
        parts.append(
            f"ambos crean [bold]{_escape(', '.join(cf.collisions_added))}[/bold]"
        )
    if cf.collisions_sig:
        parts.append(
            f"ambos cambian firma de [bold]{_escape(', '.join(cf.collisions_sig))}[/bold]"
        )
    if cf.collisions_rename:
        names = ", ".join(f"{old}→{new}" for old, new, _ in cf.collisions_rename)
        parts.append(f"rename+modify en [bold]{_escape(names)}[/bold]")
    return "  [bold red]⚠️  COLISIÓN REAL:[/bold red] " + "  ·  ".join(parts)


# ---------------------------------------------------------------------------
# Preview modal (side-by-side per file)
# ---------------------------------------------------------------------------


# Diff line-style colors. Backgrounds are dark variants so syntax-highlight
# foregrounds remain readable on top.
_DIFF_STYLES: dict[str, Style] = {
    "equal":     Style(),
    "added":     Style(bgcolor="#1e5a1e"),      # this side added vs base
    "removed":   Style(bgcolor="#7a1e1e"),      # this side removed vs base (placeholder line)
    "changed":   Style(bgcolor="#7a6a00"),      # this side changed vs base
    "collision": Style(bgcolor="#9a3a00", bold=True),  # both sides changed same region
    "skip":      Style(color="grey50", italic=True),    # collapsed equal region
}
_DIFF_PREFIX: dict[str, str] = {
    "equal":     "  ",
    "added":     "+ ",
    "removed":   "- ",
    "changed":   "~ ",
    "collision": "! ",
    "skip":      "  ",
}

# Performance tuning. With these defaults, a 4000-line file with changes in
# just a few regions renders ~100-300 lines instead of the full file.
PREVIEW_CONTEXT_LINES = 4
PREVIEW_COLLAPSE_THRESHOLD = 12  # only collapse equal runs longer than this


def _changed_base_ranges(base_lines: list[str], side_lines: list[str]) -> list[tuple[int, int]]:
    """Return base-line ranges (start, end_exclusive) that this side modified."""
    out: list[tuple[int, int]] = []
    for tag, i1, i2, _j1, _j2 in difflib.SequenceMatcher(
        None, base_lines, side_lines, autojunk=False,
    ).get_opcodes():
        if tag != "equal":
            out.append((i1, i2))
    return out


def _classify_side(
    base_lines: list[str],
    side_lines: list[str],
    other_changed: list[tuple[int, int]] | None,
    compact: bool = True,
    context_lines: int = PREVIEW_CONTEXT_LINES,
    collapse_threshold: int = PREVIEW_COLLAPSE_THRESHOLD,
) -> list[tuple[str, str]]:
    """Return per-line (text, style_key) for `side_lines`.

    style_key in: equal / added / removed / changed / collision / skip.
    If `other_changed` is given, regions that both sides modified are marked
    "collision" instead of plain added/changed.

    When `compact=True`, long runs of "equal" lines get collapsed to a single
    "skip" line ("… N líneas sin cambios …") preserving `context_lines` on
    each side of every change region. This makes huge files (config dumps,
    .vdproj, lock files) render in O(changes) instead of O(file size).
    """
    result: list[tuple[str, str]] = []

    def overlaps(i1: int, i2: int) -> bool:
        if other_changed is None:
            return False
        for o1, o2 in other_changed:
            if not (o2 <= i1 or o1 >= i2):
                return True
        return False

    opcodes = difflib.SequenceMatcher(
        None, base_lines, side_lines, autojunk=False,
    ).get_opcodes()

    for idx, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "equal":
            if not compact:
                for j in range(j1, j2):
                    result.append((side_lines[j], "equal"))
                continue
            equal_len = j2 - j1
            if equal_len <= collapse_threshold:
                for j in range(j1, j2):
                    result.append((side_lines[j], "equal"))
                continue
            is_first = (idx == 0)
            is_last = (idx == len(opcodes) - 1)
            head = 0 if is_first else context_lines
            tail = 0 if is_last else context_lines
            for j in range(j1, min(j1 + head, j2)):
                result.append((side_lines[j], "equal"))
            skipped = equal_len - head - tail
            if skipped > 0:
                result.append(
                    (f"… {skipped} líneas sin cambios …", "skip")
                )
            tail_start = max(j2 - tail, j1 + head)
            for j in range(tail_start, j2):
                result.append((side_lines[j], "equal"))
        elif tag == "insert":
            style = "collision" if overlaps(i1, i2) else "added"
            for j in range(j1, j2):
                result.append((side_lines[j], style))
        elif tag == "replace":
            style = "collision" if overlaps(i1, i2) else "changed"
            for j in range(j1, j2):
                result.append((side_lines[j], style))
        elif tag == "delete":
            # Lines that exist in base but were removed by this side.
            for i in range(i1, i2):
                result.append((base_lines[i], "removed"))
    return result


def _collision_region_starts(classified: list[tuple[str, str]]) -> list[int]:
    """Return the index (within `classified`) of each collision region's first line.

    A run of consecutive "collision" entries counts as ONE region, so 5 contiguous
    naranja lines yield a single jump target.
    """
    starts: list[int] = []
    in_region = False
    for i, (_text, key) in enumerate(classified):
        if key == "collision":
            if not in_region:
                starts.append(i)
                in_region = True
        else:
            in_region = False
    return starts


def _build_diff_text(classified: list[tuple[str, str]]) -> Text:
    """Render classified lines as a single Text with backgrounds + line numbers.

    Uses a single Text built from a list of (string, style) spans — much faster
    than `text.append(Text(...))` per line for big files.
    """
    spans: list[tuple[str, Style]] = []
    line_no = 0
    for raw, key in classified:
        if key == "skip":
            spans.append((f"     {_DIFF_PREFIX[key]}{raw}\n", _DIFF_STYLES[key]))
            continue
        if key != "removed":
            line_no += 1
            num_str = f"{line_no:4} "
        else:
            num_str = "   · "
        spans.append((f"{num_str}{_DIFF_PREFIX[key]}{raw}\n", _DIFF_STYLES[key]))

    text = Text(no_wrap=True, overflow="ellipsis")
    for s, style in spans:
        text.append(s, style=style)
    return text


class CatchupPreviewScreen(ModalScreen[None]):
    """Side-by-side preview of one file: your version vs release version.

    Each panel shows the file with diff highlighting against the merge-base:
      green   - this side added vs base
      red     - this side removed vs base (placeholder line)
      yellow  - this side changed vs base
      orange  - both sides changed this region (real collision)
    """

    CSS = """
    CatchupPreviewScreen {
        align: center middle;
    }
    #preview-container {
        width: 98%;
        height: 98%;
        background: $surface;
        border: solid $primary;
        padding: 0 1;
    }
    #preview-title {
        text-align: center;
        text-style: bold;
        height: 1;
        padding: 0 0 1 0;
    }
    #preview-analysis {
        height: auto;
        max-height: 12;
        padding: 0 1;
        border-bottom: solid $accent;
    }
    #preview-panes {
        height: 1fr;
    }
    .preview-pane {
        width: 1fr;
        padding: 0 1;
    }
    #preview-pane-yours  { border: solid green; }
    #preview-pane-theirs { border: solid blue; }
    #preview-help {
        height: 1;
        text-align: center;
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Cerrar"),
        Binding("q", "close", "Cerrar"),
        Binding("space", "toggle", "Marcar"),
        Binding("right", "next_file", "Siguiente"),
        Binding("left", "prev_file", "Anterior"),
        Binding("n", "next_collision", "Próxima colisión"),
        Binding("N", "prev_collision", "Colisión anterior"),
    ]

    def __init__(
        self,
        files: list[CatchupFile],
        index: int,
        on_toggle,
        on_navigate,
    ) -> None:
        super().__init__()
        self.files = files
        self.index = index
        self._on_toggle = on_toggle
        self._on_navigate = on_navigate
        # Per-render collision tracking
        self._collision_starts_yours: list[int] = []
        self._collision_starts_theirs: list[int] = []
        self._collision_cursor: int = -1  # -1 = haven't jumped yet
        # Cache: path → (yours_text, theirs_text, your_collision_starts, their_collision_starts)
        # Filled by the worker. Cheap to keep in memory because compact diffs
        # are usually < 500 lines even for huge files.
        self._diff_cache: dict[str, tuple] = {}
        # Token to drop stale worker results when the user navigates quickly
        self._render_token: int = 0

    @property
    def current_file(self) -> CatchupFile:
        return self.files[self.index]

    def compose(self) -> ComposeResult:
        with Vertical(id="preview-container"):
            yield Static("", id="preview-title")
            yield Static("", id="preview-analysis")
            with Horizontal(id="preview-panes"):
                with VerticalScroll(classes="preview-pane", id="preview-pane-yours"):
                    yield Static("", id="preview-text-yours")
                with VerticalScroll(classes="preview-pane", id="preview-pane-theirs"):
                    yield Static("", id="preview-text-theirs")
            yield Static(
                "[dim]+ verde: agregado  ·  ~ amarillo: modificado  ·  "
                "- rojo: eliminado  ·  ! naranja: colisión real    "
                "n/N: saltar colisión  ·  Espacio: marcar  ·  ←→ navegar  ·  ESC: volver[/dim]",
                id="preview-help",
            )

    def on_mount(self) -> None:
        self._render_current()

    def _render_current(self) -> None:
        """Render title+analysis immediately; kick the heavy diff off the UI thread."""
        cf = self.current_file
        self.query_one("#preview-analysis", Static).update(_build_analysis_block(cf))
        self._collision_cursor = -1

        yours_w = self.query_one("#preview-text-yours", Static)
        theirs_w = self.query_one("#preview-text-theirs", Static)

        # Drop any in-flight worker for the previous file
        self._render_token += 1
        token = self._render_token

        # Cached? apply immediately, no worker needed.
        cached = self._diff_cache.get(cf.path)
        if cached is not None:
            y_text, t_text, y_starts, t_starts = cached
            yours_w.update(y_text)
            theirs_w.update(t_text)
            self._collision_starts_yours = y_starts
            self._collision_starts_theirs = t_starts
            self._refresh_title_with_counter()
            return

        # Yours/theirs simple zones: cheap path, do it synchronously.
        if cf.zone not in ("warm", "hot") or not cf.base_content:
            self._render_simple_panes(cf, yours_w, theirs_w)
            self._collision_starts_yours = []
            self._collision_starts_theirs = []
            self._refresh_title_with_counter()
            return

        # Heavy 3-way path: show placeholder, kick worker
        yours_w.update("[dim]Calculando diff…[/dim]")
        theirs_w.update("[dim]Calculando diff…[/dim]")
        self._collision_starts_yours = []
        self._collision_starts_theirs = []
        self._refresh_title_with_counter()
        self._compute_diff_async(cf, token)

    def _render_simple_panes(self, cf, yours_w: Static, theirs_w: Static) -> None:
        """Plain syntax-highlighted display for yours/theirs zones."""
        lexer = _lexer_for(cf.path)
        yours = cf.your_content or self._load_local(cf.path)
        theirs = cf.their_content
        if yours:
            yours_w.update(Syntax(
                yours, lexer, theme="monokai", line_numbers=True, word_wrap=False,
            ))
        else:
            yours_w.update("[dim](sin contenido en tu rama)[/dim]")
        if theirs:
            theirs_w.update(Syntax(
                theirs, lexer, theme="monokai", line_numbers=True, word_wrap=False,
            ))
        else:
            theirs_w.update("[dim](sin contenido en release)[/dim]")

    @work(thread=True, exclusive=True)
    def _compute_diff_async(self, cf: CatchupFile, token: int) -> None:
        """Heavy diff classification on a thread; results posted back via call_from_thread."""
        base_lines = cf.base_content.splitlines()
        your_lines = (cf.your_content or "").splitlines()
        their_lines = (cf.their_content or "").splitlines()

        their_changed = _changed_base_ranges(base_lines, their_lines)
        your_changed = _changed_base_ranges(base_lines, your_lines)

        your_classified = _classify_side(base_lines, your_lines, their_changed)
        their_classified = _classify_side(base_lines, their_lines, your_changed)

        y_text = _build_diff_text(your_classified)
        t_text = _build_diff_text(their_classified)
        y_starts = _collision_region_starts(your_classified)
        t_starts = _collision_region_starts(their_classified)

        self.app.call_from_thread(
            self._apply_diff_result, cf.path, token, y_text, t_text, y_starts, t_starts,
        )

    def _apply_diff_result(
        self, path: str, token: int,
        y_text: Text, t_text: Text,
        y_starts: list[int], t_starts: list[int],
    ) -> None:
        """Called on the UI thread when the worker finishes."""
        # Drop result if the user navigated away
        if token != self._render_token:
            return
        self._diff_cache[path] = (y_text, t_text, y_starts, t_starts)
        # Only paint if the user is still on this file
        if self.current_file.path != path:
            return
        self.query_one("#preview-text-yours", Static).update(y_text)
        self.query_one("#preview-text-theirs", Static).update(t_text)
        self._collision_starts_yours = y_starts
        self._collision_starts_theirs = t_starts
        self._refresh_title_with_counter()

    def _load_local(self, path: str) -> str:
        """Best-effort load of the worktree version when zone is yours/theirs."""
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def action_close(self) -> None:
        self.dismiss(None)

    def action_toggle(self) -> None:
        cf = self.current_file
        cf.checked = not cf.checked
        self._on_toggle()
        self._render_current()

    def action_next_file(self) -> None:
        if self.index + 1 < len(self.files):
            self.index += 1
            self._on_navigate(self.index)
            self._render_current()

    def action_prev_file(self) -> None:
        if self.index > 0:
            self.index -= 1
            self._on_navigate(self.index)
            self._render_current()

    def action_next_collision(self) -> None:
        n = self._collision_count()
        if n == 0:
            self._flash_help("Sin colisiones en este archivo.")
            return
        self._collision_cursor = (self._collision_cursor + 1) % n
        self._scroll_to_collision()

    def action_prev_collision(self) -> None:
        n = self._collision_count()
        if n == 0:
            self._flash_help("Sin colisiones en este archivo.")
            return
        if self._collision_cursor <= 0:
            self._collision_cursor = n - 1
        else:
            self._collision_cursor -= 1
        self._scroll_to_collision()

    def _collision_count(self) -> int:
        # Use min to keep both panels in sync — if one side has more regions
        # we cap to what both can show as a true pair.
        return min(
            len(self._collision_starts_yours),
            len(self._collision_starts_theirs),
        )

    def _scroll_to_collision(self) -> None:
        idx = self._collision_cursor
        y_line = self._collision_starts_yours[idx] if idx < len(self._collision_starts_yours) else 0
        t_line = self._collision_starts_theirs[idx] if idx < len(self._collision_starts_theirs) else 0
        yours_pane = self.query_one("#preview-pane-yours", VerticalScroll)
        theirs_pane = self.query_one("#preview-pane-theirs", VerticalScroll)
        # Center the collision in the viewport with a small top margin
        margin = 3
        yours_pane.scroll_to(y=max(0, y_line - margin), animate=False)
        theirs_pane.scroll_to(y=max(0, t_line - margin), animate=False)
        # Update title to reflect the cursor position
        self._refresh_title_with_counter()

    def _refresh_title_with_counter(self) -> None:
        cf = self.current_file
        zone_label = {
            "yours": "🟩 ZONA TUYA",
            "theirs": "🟦 ZONA EXTERNA",
            "warm": "🟧 WARM — métodos no colisionan (IA puede combinar)",
            "hot":  "🟥 HOT — requiere revisión manual",
        }.get(cf.zone, cf.zone)
        check = "[x]" if cf.checked else "[ ]"
        n = self._collision_count()
        if n > 0 and self._collision_cursor >= 0:
            counter = f"  [bold yellow]Colisión {self._collision_cursor + 1}/{n}[/bold yellow]"
        elif n > 0:
            counter = f"  [dim]{n} colisión(es) · presiona [bold]n[/bold] para saltar[/dim]"
        else:
            counter = ""
        self.query_one("#preview-title", Static).update(
            f"{check} {_escape(cf.path)}  ·  {zone_label}{counter}  "
            f"[dim]({self.index + 1}/{len(self.files)})[/dim]"
        )

    def _flash_help(self, msg: str) -> None:
        self.query_one("#preview-help", Static).update(f"[bold yellow]{msg}[/bold yellow]")
        self.set_timer(2.0, self._restore_help)

    def _restore_help(self) -> None:
        self.query_one("#preview-help", Static).update(
            "[dim]+ verde: agregado  ·  ~ amarillo: modificado  ·  "
            "- rojo: eliminado  ·  ! naranja: colisión real    "
            "n/N: saltar colisión  ·  Espacio: marcar  ·  ←→ navegar  ·  ESC: volver[/dim]"
        )


def _build_analysis_block(cf: CatchupFile) -> str:
    """Build the rich analysis banner shown above the split-view."""
    if cf.zone not in ("warm", "hot"):
        if cf.lines_added or cf.lines_removed:
            return (
                f"  [green]+{cf.lines_added}[/green] "
                f"[red]−{cf.lines_removed}[/red] líneas  ·  "
                f"[dim]{_escape(cf.summary)}[/dim]"
            )
        return f"[dim]{_escape(cf.summary)}[/dim]"

    rows: list[str] = []
    rows.extend(_render_side_breakdown("✏️  Tu fix", cf.your_categorization, "green"))
    rows.extend(_render_side_breakdown("📦 Release", cf.their_categorization, "blue"))
    if cf.has_any_collision():
        rows.append(_render_collisions(cf))
    elif cf.zone == "warm":
        rows.append(
            "  [bold yellow]✓ Sin colisión real.[/bold yellow]  "
            "[dim]Al ejecutar el plan, la IA combinará ambos cambios automáticamente.[/dim]"
        )
    return "\n".join(rows)


# ---------------------------------------------------------------------------
# Dashboard screen
# ---------------------------------------------------------------------------


class CatchupDashboardScreen(Screen):
    """Main dashboard with 3 navigable columns."""

    CSS = """
    Screen { layout: vertical; }

    #catchup-header {
        height: auto;
        padding: 0 1;
        background: $boost;
    }
    #summary-strip {
        height: auto;
        padding: 0 1;
        background: $surface;
    }
    #columns-row {
        height: 1fr;
        padding: 0 1;
    }
    .zone-col-wrap {
        width: 1fr;
        height: 100%;
        border: round $accent;
        padding: 0 1;
        margin: 0 1 0 0;
    }
    .zone-col {
        height: auto;
        width: 100%;
    }
    #file-footer {
        height: auto;
        min-height: 3;
        padding: 0 1;
        border-top: solid $accent;
    }
    """

    BINDINGS = [
        Binding("up",       "cursor_up",   "Anterior"),
        Binding("down",     "cursor_down", "Siguiente"),
        Binding("left",     "col_left",   "Zona ←"),
        Binding("right",    "col_right",  "Zona →"),
        Binding("space",    "toggle",     "Revisar/auto"),
        Binding("enter",    "preview",    "Preview"),
        Binding("a",        "toggle_col", "Toda la columna"),
        Binding("A",        "toggle_all", "Toda la pantalla"),
        Binding("i",        "invert_col", "Invertir columna"),
        Binding("x",        "execute",    "Ejecutar"),
        Binding("d",        "dry_run",    "Dry-run"),
        Binding("q",        "cancel",     "Salir"),
    ]

    def __init__(self, plan: CatchupPlan) -> None:
        super().__init__()
        self.plan = plan
        # Three columns: 0=yours, 1=theirs, 2=hot_zone (warm+hot)
        self.columns: list[list[CatchupFile]] = [
            plan.yours,
            plan.theirs,
            plan.hot_zone(),
        ]
        self.active_col = 0
        # Land on the first column that actually has files
        for i, col in enumerate(self.columns):
            if col:
                self.active_col = i
                break
        self.cursors = [0, 0, 0]

    def compose(self) -> ComposeResult:
        yield CatchupHeader(self.plan)
        yield SummaryStrip(self.plan)
        with Horizontal(id="columns-row"):
            for i, files in enumerate(self.columns):
                wrap = VerticalScroll(classes="zone-col-wrap", id=f"zone-wrap-{i}")
                # Non-focusable: otherwise the scrollable container grabs focus and
                # swallows ↑/↓ for its own scrolling, so the screen's cursor bindings
                # never fire (only the first/scrollable column appears to move). The
                # screen manages the cursor + scrolling itself via _scroll_cursor_into_view.
                wrap.can_focus = False
                with wrap:
                    yield ZoneColumn(i, files)
        yield FileFooter()
        yield Footer()

    def on_mount(self) -> None:
        self._refresh_active_marks()
        self._refresh_footer()
        self._refresh_header()
        self._scroll_cursor_into_view()

    # --- helpers -----------------------------------------------------------

    def _column(self, idx: int) -> ZoneColumn:
        return self.query_one(f"#zone-col-{idx}", ZoneColumn)

    def _wrap(self, idx: int) -> VerticalScroll:
        return self.query_one(f"#zone-wrap-{idx}", VerticalScroll)

    def _scroll_cursor_into_view(self) -> None:
        """Make sure the file under the cursor in the active column is visible."""
        col_idx = self.active_col
        cursor = self.cursors[col_idx]
        # Layout inside the Static: title(line 0), blank(line 1), file 0(line 2),
        # file 1(line 3), ... → cursor row N maps to absolute y = N + 2.
        target_y = cursor + 2
        wrap = self._wrap(col_idx)
        size = wrap.size
        visible_h = max(1, size.height)
        current_top = wrap.scroll_y
        margin = 2
        if target_y < current_top + margin:
            wrap.scroll_to(y=max(0, target_y - margin), animate=False)
        elif target_y > current_top + visible_h - 1 - margin:
            wrap.scroll_to(y=target_y - visible_h + 1 + margin, animate=False)

    def _current_file(self) -> CatchupFile | None:
        col = self.columns[self.active_col]
        if not col:
            return None
        cursor = self.cursors[self.active_col]
        if cursor >= len(col):
            cursor = len(col) - 1
            self.cursors[self.active_col] = cursor
        return col[cursor]

    def _refresh_active_marks(self) -> None:
        for i in range(3):
            self._column(i).set_active(i == self.active_col)
            self._column(i).cursor = self.cursors[i]

    def _refresh_footer(self) -> None:
        self.query_one(FileFooter).set_file(self._current_file())

    def _refresh_header(self) -> None:
        self.query_one(CatchupHeader).render_header()

    def _refresh_column(self, idx: int) -> None:
        self._column(idx).refresh_display()

    # --- navigation actions ------------------------------------------------

    def action_cursor_up(self) -> None:
        if self.cursors[self.active_col] > 0:
            self.cursors[self.active_col] -= 1
            self._refresh_active_marks()
            self._refresh_footer()
            self._scroll_cursor_into_view()

    def action_cursor_down(self) -> None:
        col_len = len(self.columns[self.active_col])
        if self.cursors[self.active_col] < col_len - 1:
            self.cursors[self.active_col] += 1
            self._refresh_active_marks()
            self._refresh_footer()
            self._scroll_cursor_into_view()

    def action_col_left(self) -> None:
        for i in range(self.active_col - 1, -1, -1):
            if self.columns[i]:
                self.active_col = i
                break
        self._refresh_active_marks()
        self._refresh_footer()
        self._scroll_cursor_into_view()

    def action_col_right(self) -> None:
        for i in range(self.active_col + 1, 3):
            if self.columns[i]:
                self.active_col = i
                break
        self._refresh_active_marks()
        self._refresh_footer()
        self._scroll_cursor_into_view()

    # --- toggling ----------------------------------------------------------

    def action_toggle(self) -> None:
        cf = self._current_file()
        if cf is None:
            return
        cf.checked = not cf.checked
        self._refresh_column(self.active_col)
        self._refresh_header()
        self._refresh_footer()

    def action_toggle_col(self) -> None:
        files = self.columns[self.active_col]
        if not files:
            return
        # If any unchecked, mark all; else unmark all
        any_unchecked = any(not f.checked for f in files)
        for f in files:
            f.checked = any_unchecked
        self._refresh_column(self.active_col)
        self._refresh_header()

    def action_toggle_all(self) -> None:
        all_files = self.plan.all_files()
        any_unchecked = any(not f.checked for f in all_files)
        for f in all_files:
            f.checked = any_unchecked
        for i in range(3):
            self._refresh_column(i)
        self._refresh_header()

    def action_invert_col(self) -> None:
        for f in self.columns[self.active_col]:
            f.checked = not f.checked
        self._refresh_column(self.active_col)
        self._refresh_header()

    # --- preview, execute, cancel -----------------------------------------

    def action_preview(self) -> None:
        col = self.columns[self.active_col]
        if not col:
            return
        cursor = self.cursors[self.active_col]

        def _on_toggle() -> None:
            self._refresh_column(self.active_col)
            self._refresh_header()
            self._refresh_footer()

        def _on_navigate(new_idx: int) -> None:
            self.cursors[self.active_col] = new_idx
            self._refresh_active_marks()
            self._refresh_footer()

        self.app.push_screen(
            CatchupPreviewScreen(col, cursor, _on_toggle, _on_navigate)
        )

    def action_execute(self) -> None:
        app: CatchupApp = self.app  # type: ignore[assignment]
        app.action_result = "execute"
        app.exit()

    def action_dry_run(self) -> None:
        app: CatchupApp = self.app  # type: ignore[assignment]
        app.action_result = "dry_run"
        app.exit()

    def action_cancel(self) -> None:
        app: CatchupApp = self.app  # type: ignore[assignment]
        app.action_result = "cancel"
        app.exit()


# ---------------------------------------------------------------------------
# App entrypoint
# ---------------------------------------------------------------------------


ActionResult = Literal["execute", "dry_run", "cancel", "pending"]


class CatchupApp(App):
    """Standalone Textual app for the catchup dashboard.

    After exit, inspect `app.action_result`:
      execute  → user accepted; apply the plan with current checkbox state
      dry_run  → user asked to preview the actions but not write
      cancel   → user pressed q; do nothing

    `app.plan` always carries the final checkbox state.
    """

    TITLE = "gitresolve catchup"

    def __init__(self, plan: CatchupPlan) -> None:
        super().__init__()
        self.plan = plan
        self.action_result: ActionResult = "pending"

    def on_mount(self) -> None:
        self.push_screen(CatchupDashboardScreen(self.plan))
