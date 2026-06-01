"""Windows-style menu bar for the gitresolve TUI.

Provides a top menu bar with dropdowns: Archivo, IA, Navegar, Herramientas, Ayuda.
Each dropdown shows a list of actions that map to existing TUI actions.
"""

from __future__ import annotations

from typing import Any, Callable

from rich.text import Text

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import Button, Static, Label, OptionList, Input
from textual.widgets.option_list import Option
try:
    from textual.widgets.option_list import Separator
except ImportError:
    # Older Textual: use Option with separator text
    Separator = None


# ─── Menu Data Structure ─────────────────────────────────────────────────────

# Each menu item is (id, label) or None for separator
# The action mapping is done in the TUI app, not here

MENU_STRUCTURE: dict[str, list] = {
    "Archivo": [
        ("guardar", "Guardar                w"),
        ("salir", "Salir                  q"),
    ],
    "IA": [
        ("cambiar_proveedor", "Cambiar proveedor...    "),
        ("cambiar_modelo", "Cambiar modelo...       "),
        ("cambiar_apikey", "Cambiar API Key...      "),
        None,
        ("analizar", "Analizar               r"),
        ("combinar", "Combinar con IA        c"),
        ("mecanico", "Merge mecánico         m"),
        None,
        ("resumen", "Resumen General         "),
        ("diff_ia", "Diff semántico         d"),
    ],
    "Navegar": [
        ("anterior", "← Anterior             a"),
        ("siguiente", "Siguiente →            s"),
        None,
        ("ant_archivo", "← Archivo anterior     A"),
        ("sig_archivo", "Archivo siguiente →    S"),
        None,
        ("archivos", "Panel archivos         t"),
    ],
    "Herramientas": [
        ("checksyntax", "Check Syntax           g"),
        None,
        ("editar", "Editar hunk             e"),
        ("editar_archivo", "Editar archivo         E"),
        None,
        ("base", "Mantener actual         o"),
        ("entrante", "Mantener entrante       i"),
        ("aceptar", "Aceptar              Ent"),
        ("saltar", "Saltar                  x"),
    ],
    "Ayuda": [
        ("ver_analisis", "Ver análisis           v"),
        ("maximizar", "Maximizar análisis   Esp"),
        None,
        ("teclas", "Referencia de teclas     "),
    ],
}


# ─── Menu Bar Widget ──────────────────────────────────────────────────────────

class MenuBar(Horizontal):
    """Top menu bar with clickable menu buttons + provider info."""

    DEFAULT_CSS = """
    MenuBar {
        height: 1;
        width: 100%;
        background: $surface;
        dock: top;
    }
    MenuBar .menu-btn {
        min-width: 14;
        height: 1;
        border: none;
        background: $surface;
        color: $text;
        padding: 0 1;
    }
    MenuBar .menu-btn:hover {
        background: $accent;
    }
    MenuBar .menu-btn:focus {
        background: $accent;
    }
    MenuBar .provider-info {
        width: 1fr;
        text-align: right;
        padding: 0 1;
        height: 1;
    }
    """

    def __init__(self, provider_name: str = "", model_name: str = "") -> None:
        super().__init__()
        self._provider_name = provider_name
        self._model_name = model_name

    def compose(self) -> ComposeResult:
        for menu_name in MENU_STRUCTURE:
            yield Button(f" {menu_name} ▼", id=f"menu-{menu_name}", classes="menu-btn")
        yield Static(
            self._build_provider_text(),
            id="provider-info",
            classes="provider-info",
        )

    def _build_provider_text(self) -> str:
        if self._provider_name:
            return f"[bold]{self._provider_name}[/bold] ({self._model_name})"
        return ""

    def update_provider_info(self, provider_name: str, model_name: str) -> None:
        self._provider_name = provider_name
        self._model_name = model_name
        try:
            info = self.query_one("#provider-info", Static)
            info.update(self._build_provider_text())
        except Exception:
            pass

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id.startswith("menu-"):
            menu_name = btn_id[5:]
            if menu_name in MENU_STRUCTURE:
                self.app.push_screen(
                    MenuDropdown(menu_name, MENU_STRUCTURE[menu_name]),
                    callback=self.app._handle_menu_action,
                )


# ─── Menu Dropdown ────────────────────────────────────────────────────────────

class MenuDropdown(ModalScreen):
    """Dropdown menu that appears below the menu bar."""

    DEFAULT_CSS = """
    MenuDropdown {
        align: left top;
    }
    #dropdown-container {
        margin: 1 0 0 0;
        width: 40;
        max-height: 80%;
        background: $surface;
        border: solid $primary;
        padding: 0;
    }
    #dropdown-title {
        text-align: center;
        text-style: bold;
        background: $accent;
        height: 1;
        padding: 0 1;
    }
    #dropdown-options {
        height: auto;
        max-height: 100%;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Cerrar"),
    ]

    def __init__(self, title: str, items: list) -> None:
        super().__init__()
        self._title = title
        self._items = items

    def compose(self) -> ComposeResult:
        with Vertical(id="dropdown-container"):
            yield Label(f"[bold] {self._title} [/bold]", id="dropdown-title")
            options = []
            for item in self._items:
                if item is None:
                    if Separator is not None:
                        options.append(Separator())
                    else:
                        options.append(Option("─" * 30, disabled=True))
                else:
                    item_id, label = item
                    options.append(Option(label, id=item_id))
            yield OptionList(*options, id="dropdown-options")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_close(self) -> None:
        self.dismiss(None)


# ─── Change Provider Screen ──────────────────────────────────────────────────

class ChangeProviderScreen(ModalScreen):
    """Modal to change AI provider, model, or API key during a session."""

    DEFAULT_CSS = """
    ChangeProviderScreen {
        align: center middle;
    }
    #change-container {
        width: 60;
        height: auto;
        max-height: 80%;
        background: $surface;
        border: solid #61afef;
        padding: 1 2;
    }
    #change-title {
        text-align: center;
        text-style: bold;
        padding: 0 0 1 0;
        height: 1;
    }
    .change-label {
        padding: 0 0 0 1;
        height: 1;
    }
    #provider-select {
        height: auto;
        max-height: 8;
        margin: 0 1;
    }
    .change-input {
        margin: 0 1 1 1;
    }
    #change-buttons {
        height: 1;
        align: center middle;
        padding: 1 0 0 0;
    }
    #change-buttons Button {
        margin: 0 1;
    }
    """

    BINDINGS = [
        Binding("escape", "cancel", "Cancelar"),
    ]

    def __init__(
        self,
        current_provider: str,
        current_model: str,
        current_key: str = "",
    ) -> None:
        super().__init__()
        self._current_provider = current_provider
        self._current_model = current_model
        self._current_key = current_key

    def compose(self) -> ComposeResult:
        from .providers import list_providers

        with Vertical(id="change-container"):
            yield Label(
                f"[bold blue]── Cambiar IA ──[/bold blue]  "
                f"[dim]Actual: {self._current_provider} ({self._current_model})[/dim]",
                id="change-title",
            )

            yield Label("[bold]Proveedor:[/bold]", classes="change-label")
            providers = list_providers()
            options = []
            for p in providers:
                prefix = "● " if p == self._current_provider else "  "
                options.append(Option(f"{prefix}{p}", id=p))
            yield OptionList(*options, id="provider-select")

            yield Label("[bold]Modelo:[/bold]", classes="change-label")
            yield Input(
                value=self._current_model,
                placeholder="Ej: gemini-2.5-flash, gpt-4o, claude-sonnet-4-20250514",
                id="model-input",
                classes="change-input",
            )

            yield Label("[bold]API Key:[/bold] [dim](dejar vacío para mantener actual)[/dim]", classes="change-label")
            yield Input(
                placeholder="sk-ant-... / sk-... / AI...",
                password=True,
                id="key-input",
                classes="change-input",
            )

            with Horizontal(id="change-buttons"):
                yield Button("Aplicar", variant="success", id="btn-apply")
                yield Button("Cancelar", variant="error", id="btn-cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-apply":
            self._apply()
        elif event.button.id == "btn-cancel":
            self.dismiss(None)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """When provider is selected, update the model placeholder."""
        provider = event.option.id
        default_models = {
            "claude": "claude-sonnet-4-20250514",
            "openai": "gpt-4o",
            "gemini": "gemini-2.5-flash",
            "ollama": "llama3",
        }
        model_input = self.query_one("#model-input", Input)
        if provider in default_models:
            model_input.value = default_models[provider]

    def _apply(self) -> None:
        provider_list = self.query_one("#provider-select", OptionList)
        highlighted = provider_list.highlighted
        if highlighted is not None:
            option = provider_list.get_option_at_index(highlighted)
            provider_name = option.id
        else:
            provider_name = self._current_provider

        model = self.query_one("#model-input", Input).value.strip()
        key = self.query_one("#key-input", Input).value.strip()

        self.dismiss({
            "provider": provider_name,
            "model": model or self._current_model,
            "api_key": key,  # empty = keep current
        })

    def action_cancel(self) -> None:
        self.dismiss(None)


# ─── Help Screen ──────────────────────────────────────────────────────────────

class HelpScreen(ModalScreen):
    """Full-screen help reference."""

    DEFAULT_CSS = """
    HelpScreen {
        align: center middle;
    }
    #help-container {
        width: 70;
        height: 80%;
        background: $surface;
        border: solid #61afef;
        padding: 1 2;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Cerrar"),
        Binding("q", "close", "Cerrar"),
    ]

    def compose(self) -> ComposeResult:
        from rich.table import Table

        with Vertical(id="help-container"):
            yield Label("[bold blue]── Referencia de Teclas ──[/bold blue]")
            from textual.widgets import RichLog
            yield RichLog(id="help-log", wrap=True, markup=False)
            yield Label("[dim]ESC o q para cerrar[/dim]")

    def on_mount(self) -> None:
        from textual.widgets import RichLog
        log = self.query_one("#help-log", RichLog)

        sections = [
            ("Navegación", [
                ("a / s", "Conflicto anterior / siguiente"),
                ("A / S", "Archivo anterior / siguiente"),
                ("t", "Panel de archivos"),
            ]),
            ("IA", [
                ("r", "Analizar (solo explicación)"),
                ("c", "Combinar con IA (genera código)"),
                ("d", "Diff semántico IA"),
            ]),
            ("Resolución", [
                ("o", "Mantener actual (base/Old)"),
                ("i", "Mantener entrante (feature/New)"),
                ("m", "Merge mecánico (sin IA)"),
                ("Enter", "Aceptar estado actual"),
                ("x", "Saltar"),
            ]),
            ("Edición", [
                ("e", "Editar hunk en editor inline"),
                ("E", "Editar archivo completo"),
            ]),
            ("Herramientas", [
                ("g", "Check syntax (tree-sitter)"),
                ("v", "Ver análisis pantalla completa"),
                ("Espacio", "Maximizar panel análisis"),
            ]),
            ("Sesión", [
                ("w", "Guardar todo y salir"),
                ("q", "Salir"),
                ("F10", "Abrir menú superior"),
                ("ESC", "Menú / cerrar modales"),
            ]),
        ]

        for title, keys in sections:
            log.write(Text(f"\n  {title}", style="bold blue"))
            for key, desc in keys:
                t = Text()
                t.append(f"    {key:>8}", style="bold cyan")
                t.append(f"  {desc}")
                log.write(t)

    def action_close(self) -> None:
        self.dismiss(None)
