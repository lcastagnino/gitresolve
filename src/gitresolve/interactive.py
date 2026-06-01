"""Interactive mode for gitresolve — guided wizard with Rich prompts."""

from __future__ import annotations

import subprocess
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt, Confirm, IntPrompt
from rich.table import Table
from rich.text import Text

from . import git

console = Console()


def run_interactive() -> None:
    """Main interactive wizard — entry point when gitresolve runs without args."""
    console.print()
    console.print(Panel(
        "[bold blue]gitresolve[/bold blue] — Resolución de conflictos con IA\n\n"
        "[dim]Herramienta interactiva para merge, auditoría y resolución de código[/dim]",
        border_style="blue",
    ))
    console.print()

    if not git.is_git_repo():
        console.print("[bold red]Error:[/bold red] No estás en un repositorio git.")
        console.print("[dim]Navega a un repositorio y vuelve a ejecutar.[/dim]")
        return

    repo_root = git.get_repo_root()
    console.print(f"[dim]Repositorio: {repo_root}[/dim]")
    _print_current_model()
    console.print()

    action = _pick_action()
    if action is None:
        return

    if action == "diff":
        _interactive_diff(repo_root)
    elif action == "review":
        _interactive_review(repo_root)
    elif action == "resolve":
        _interactive_resolve()
    elif action == "status":
        _run_command(["status"])
    elif action == "compare_remote":
        _interactive_compare(repo_root, mode="remote")
    elif action == "compare_branch":
        _interactive_compare(repo_root, mode="branch")
    elif action == "change_model":
        _pick_model_quick()
    elif action == "config":
        _interactive_config()


def _print_current_model() -> None:
    """Print the currently active provider/model on a dim line."""
    try:
        from .config import Config
        cfg = Config()
        provider = cfg.provider_name
        model = cfg.provider_config(provider).get("model", "")
        console.print(f"[dim]IA: {provider} / {model}[/dim]")
    except Exception:
        pass


def _pick_action() -> str | None:
    """Show main menu and return chosen action."""
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column("num", style="bold cyan", width=4)
    table.add_column("action", style="bold")
    table.add_column("desc", style="dim")

    options = [
        ("1", "Diff", "Iniciar merge entre dos ramas y resolver conflictos"),
        ("2", "Review", "Re-revisar un archivo específico contra otra rama"),
        ("3", "Resolve", "Resolver conflictos existentes en el worktree"),
        ("4", "Status", "Ver archivos con conflictos actuales"),
        ("5", "Comparar con remoto", "Comparar tu rama local con su versión remota (origin/...)"),
        ("6", "Comparar con otra rama", "Comparar tu rama local contra cualquier otra rama"),
        ("7", "Cambiar modelo", "Cambiar el proveedor y modelo de IA activos (rápido)"),
        ("8", "Config", "Configurar proveedores de IA y opciones (completo)"),
        ("0", "Salir", ""),
    ]
    for num, action, desc in options:
        table.add_row(num, action, desc)

    console.print(table)
    console.print()

    choice = Prompt.ask(
        "[bold]¿Qué quieres hacer?[/bold]",
        choices=["1", "2", "3", "4", "5", "6", "7", "8", "0"],
        default="1",
    )

    action_map = {
        "1": "diff",
        "2": "review",
        "3": "resolve",
        "4": "status",
        "5": "compare_remote",
        "6": "compare_branch",
        "7": "change_model",
        "8": "config",
        "0": None,
    }
    return action_map.get(choice)


def _interactive_diff(repo_root: str) -> None:
    """Guided diff setup — pick branches, options, execute."""
    console.print()
    console.print("[bold blue]── Diff: Merge entre ramas ──[/bold blue]")
    console.print()

    # Fetch first?
    if Confirm.ask("[dim]¿Ejecutar git fetch antes?[/dim]", default=True):
        console.print("[dim]Ejecutando git fetch --all --prune...[/dim]")
        git.fetch_all(repo_root)
        console.print()

    # Pick base branch
    branches = _get_branches(repo_root)
    if not branches:
        console.print("[red]No se encontraron ramas.[/red]")
        return

    console.print("[bold]Ramas disponibles:[/bold]")
    base_branch = _pick_branch(branches, "Rama BASE (donde mergear)", suggest_current=True)
    if not base_branch:
        return

    # Pick feature branch
    feature_branch = _pick_branch(branches, "Rama FEATURE (la que traer)", exclude=base_branch)
    if not feature_branch:
        return

    console.print()
    console.print(f"  [green]{base_branch}[/green] [dim]←[/dim] [magenta]{feature_branch}[/magenta]")
    console.print()

    # Options
    options = _pick_diff_options()

    # Build command
    cmd = ["diff", f"{base_branch}..{feature_branch}"]
    if options.get("pull"):
        cmd.append("--pull")
    if options.get("strict"):
        cmd.append("--strict")
    if options.get("verbose"):
        cmd.append("--verbose")
    if options.get("no_commit"):
        cmd.append("--no-commit")

    console.print()
    cmd_str = "gitresolve " + " ".join(cmd)
    console.print(f"[bold]Ejecutando:[/bold] [cyan]{cmd_str}[/cyan]")
    console.print()

    if Confirm.ask("¿Continuar?", default=True):
        _run_command(cmd)


def _interactive_review(repo_root: str) -> None:
    """Guided review setup — pick file and branch."""
    console.print()
    console.print("[bold blue]── Review: Re-revisar un archivo ──[/bold blue]")
    console.print()

    # Fetch
    if Confirm.ask("[dim]¿Ejecutar git fetch antes?[/dim]", default=True):
        git.fetch_all(repo_root)

    # Pick branch to compare against
    branches = _get_branches(repo_root)
    branch = _pick_branch(branches, "Rama para comparar")
    if not branch:
        return

    # Pick or type file
    file_path = _pick_file(repo_root, branch)
    if not file_path:
        return

    console.print()
    console.print(f"  Archivo: [cyan]{file_path}[/cyan]")
    console.print(f"  Rama:    [magenta]{branch}[/magenta]")
    console.print()

    cmd = ["review", file_path, "-b", branch]
    cmd_str = "gitresolve " + " ".join(cmd)
    console.print(f"[bold]Ejecutando:[/bold] [cyan]{cmd_str}[/cyan]")
    console.print()

    if Confirm.ask("¿Continuar?", default=True):
        _run_command(cmd)


def _interactive_resolve() -> None:
    """Guided resolve — pick files or resolve all."""
    console.print()
    console.print("[bold blue]── Resolve: Resolver conflictos existentes ──[/bold blue]")
    console.print()

    conflicted = git.get_conflicted_files()
    if not conflicted:
        console.print("[green]No hay archivos con conflictos.[/green]")
        return

    console.print(f"[bold]{len(conflicted)} archivo(s) con conflictos:[/bold]")
    for i, f in enumerate(conflicted, 1):
        console.print(f"  [cyan]{i}.[/cyan] {f}")
    console.print()

    choice = Prompt.ask(
        "¿Resolver todos o elegir archivos? [a]todos [n]úmeros",
        choices=["a", "n"],
        default="a",
    )

    if choice == "a":
        _run_command(["resolve"])
    else:
        nums = Prompt.ask("Números de archivos (separados por coma)")
        try:
            indices = [int(n.strip()) - 1 for n in nums.split(",")]
            files = [conflicted[i] for i in indices if 0 <= i < len(conflicted)]
            if files:
                _run_command(["resolve"] + files)
            else:
                console.print("[yellow]No se seleccionaron archivos válidos.[/yellow]")
        except (ValueError, IndexError):
            console.print("[red]Números inválidos.[/red]")


def _interactive_config() -> None:
    """Config menu."""
    console.print()
    console.print("[bold blue]── Configuración ──[/bold blue]")
    console.print()

    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column("num", style="bold cyan", width=4)
    table.add_column("opt", style="bold")

    table.add_row("1", "Ver configuración actual")
    table.add_row("2", "Configurar IA (proveedor + modelo + key)")
    table.add_row("3", "Crear configuración por defecto")
    table.add_row("0", "Volver")

    console.print(table)
    console.print()

    choice = Prompt.ask("Elige", choices=["1", "2", "3", "0"], default="1")

    if choice == "1":
        _run_command(["config", "show"])
    elif choice == "2":
        _configure_ia()
    elif choice == "3":
        _run_command(["config", "init"])


def _configure_ia() -> None:
    """Unified IA configuration: provider + model + API key in one flow."""
    from .providers import list_providers
    from .config import Config

    config = Config()

    console.print()
    console.print("[bold blue]── Configurar IA ──[/bold blue]")
    console.print()

    current_provider = config.provider_name
    current_config = config.provider_config(current_provider)
    current_model = current_config.get("model", "")
    current_key = current_config.get("api_key", "")

    # Show current
    key_display = current_key[:4] + "****" + current_key[-4:] if len(current_key) > 8 else "(no configurada)"
    console.print(f"  [dim]Actual:[/dim] [bold]{current_provider}[/bold] | modelo: {current_model} | key: {key_display}")
    console.print()

    # Step 1: Provider
    providers = list_providers()
    default_models = {
        "claude": "claude-sonnet-4-20250514",
        "openai": "gpt-4o",
        "gemini": "gemini-2.5-flash",
        "ollama": "llama3",
    }

    console.print("[bold]Proveedores disponibles:[/bold]")
    for i, p in enumerate(providers, 1):
        marker = " ← actual" if p == current_provider else ""
        console.print(f"  [cyan]{i}.[/cyan] {p}{marker}")
    console.print()

    provider_choice = Prompt.ask(
        "Proveedor (# o nombre)",
        default=current_provider,
    )

    # Resolve by number or name
    try:
        idx = int(provider_choice) - 1
        if 0 <= idx < len(providers):
            provider_choice = providers[idx]
    except ValueError:
        pass

    if provider_choice not in providers:
        console.print(f"[red]Proveedor '{provider_choice}' no existe.[/red]")
        return

    # Step 2: Model
    default_model = default_models.get(provider_choice, "")
    if provider_choice == current_provider:
        default_model = current_model or default_model

    model = Prompt.ask(
        f"Modelo para {provider_choice}",
        default=default_model,
    )

    # Step 3: API Key
    if provider_choice == "ollama":
        console.print("[dim]Ollama no necesita API key (local).[/dim]")
        key = ""
    else:
        existing_key = ""
        if provider_choice == current_provider and current_key:
            existing_key = current_key
            console.print(f"[dim]Key actual: {key_display}[/dim]")

        key = Prompt.ask(
            f"API Key para {provider_choice} (Enter para mantener actual, o pega nueva)",
            default="",
            show_default=False,
        )

        if not key and existing_key:
            key = existing_key
            console.print("[dim]Manteniendo key actual.[/dim]")
        elif not key:
            console.print("[yellow]Sin API key — necesitarás configurarla para usar este proveedor.[/yellow]")

    # Apply
    console.print()
    console.print("[bold]Configuración a aplicar:[/bold]")
    console.print(f"  Proveedor: [bold]{provider_choice}[/bold]")
    console.print(f"  Modelo:    [bold]{model}[/bold]")
    key_show = key[:4] + "****" if len(key) > 4 else ("(sin key)" if not key else key)
    console.print(f"  API Key:   [bold]{key_show}[/bold]")
    console.print()

    if Confirm.ask("¿Aplicar esta configuración?", default=True):
        _run_command(["config", "set", "general.provider", provider_choice])
        _run_command(["config", "set", f"providers.{provider_choice}.model", model])
        if key:
            _run_command(["config", "set", f"providers.{provider_choice}.api_key", key])
        console.print()
        console.print(f"[green]✓ IA configurada: {provider_choice} ({model})[/green]")
    else:
        console.print("[dim]Configuración cancelada.[/dim]")


def _pick_model_quick() -> None:
    """Fast provider + model picker. Saves to config. Skips API key prompt."""
    from .providers import list_providers
    from .config import Config

    config = Config()

    console.print()
    console.print("[bold blue]── Cambiar modelo ──[/bold blue]")
    console.print()

    current_provider = config.provider_name
    current_model = config.provider_config(current_provider).get("model", "")
    console.print(f"  [dim]Actual:[/dim] [bold]{current_provider}[/bold] / [bold]{current_model}[/bold]")
    console.print()

    # Provider picker
    providers = list_providers()
    console.print("[bold]Proveedor:[/bold]")
    for i, p in enumerate(providers, 1):
        marker = "  [green]← actual[/green]" if p == current_provider else ""
        console.print(f"  [cyan]{i}.[/cyan] {p}{marker}")
    console.print()

    provider_choice = Prompt.ask(
        "Proveedor (# o nombre, Enter para mantener)",
        default=current_provider,
    ).strip()

    try:
        idx = int(provider_choice) - 1
        if 0 <= idx < len(providers):
            provider_choice = providers[idx]
    except ValueError:
        pass

    if provider_choice not in providers:
        console.print(f"[red]Proveedor '{provider_choice}' no existe.[/red]")
        return

    # Model picker — list current + common suggestions, allow free text
    model_suggestions = {
        "claude": [
            "claude-opus-4-7",
            "claude-sonnet-4-6",
            "claude-haiku-4-5-20251001",
            "claude-sonnet-4-20250514",
        ],
        "openai": [
            "gpt-4o",
            "gpt-4o-mini",
            "o1",
            "o1-mini",
        ],
        "gemini": [
            "gemini-2.5-pro",
            "gemini-2.5-flash",
        ],
        "ollama": [
            "llama3",
            "codellama",
            "mistral",
            "qwen2.5-coder",
        ],
    }
    suggestions = model_suggestions.get(provider_choice, [])

    if provider_choice == current_provider:
        current_for_picked = current_model
    else:
        current_for_picked = config.provider_config(provider_choice).get("model", "")

    options: list[str] = []
    if current_for_picked:
        options.append(current_for_picked)
    for s in suggestions:
        if s not in options:
            options.append(s)

    console.print()
    console.print(f"[bold]Modelo para {provider_choice}:[/bold]")
    for i, m in enumerate(options, 1):
        marker = "  [green]← actual[/green]" if m == current_for_picked else ""
        console.print(f"  [cyan]{i}.[/cyan] {m}{marker}")
    console.print(f"  [dim](o escribe un modelo personalizado)[/dim]")
    console.print()

    default_pick = current_for_picked or (options[0] if options else "")
    answer = Prompt.ask("Modelo (# o nombre)", default=default_pick).strip()

    if not answer:
        console.print("[dim]Cancelado.[/dim]")
        return

    try:
        idx = int(answer) - 1
        if 0 <= idx < len(options):
            answer = options[idx]
    except ValueError:
        pass

    # Warn if non-ollama and no API key
    if provider_choice != "ollama":
        existing_key = config.provider_config(provider_choice).get("api_key", "")
        if not existing_key:
            console.print()
            console.print(
                f"[yellow]Aviso:[/yellow] no hay API key configurada para "
                f"[bold]{provider_choice}[/bold]. Configúrala con la opción 'Config'."
            )

    # Persist
    config.set("general", "provider", provider_choice)
    config.set("providers", provider_choice, "model", answer)
    config.save()

    console.print()
    console.print(f"[green]✓ Guardado:[/green] [bold]{provider_choice}[/bold] / [bold]{answer}[/bold]")


def _interactive_compare(repo_root: str, mode: str) -> None:
    """Guided compare flow against remote (origin/<current>) or any other branch.

    mode: "remote" → compares against the upstream of the current branch.
          "branch" → user picks any branch to compare against.
    """
    current_branch = git.get_current_branch(repo_root)

    console.print()
    if mode == "remote":
        console.print("[bold blue]── Comparar con remoto ──[/bold blue]")
    else:
        console.print("[bold blue]── Comparar con otra rama ──[/bold blue]")
    console.print()

    if Confirm.ask("[dim]¿Ejecutar git fetch antes?[/dim]", default=True):
        console.print("[dim]Ejecutando git fetch --all --prune...[/dim]")
        git.fetch_all(repo_root)
        console.print()

    # Resolve target branch
    if mode == "remote":
        upstream = git.get_branch_upstream(current_branch, repo_root)
        if not upstream:
            console.print(
                f"[red]La rama '{current_branch}' no tiene upstream configurado.[/red]\n"
                "[dim]Configura uno con 'git branch --set-upstream-to=origin/<rama>' "
                "o usa la opción 'Comparar con otra rama'.[/dim]"
            )
            return
        target_branch = upstream
        console.print(f"  Local:  [green]{current_branch}[/green]")
        console.print(f"  Remoto: [magenta]{target_branch}[/magenta]")
    else:
        branches = _get_branches(repo_root)
        if not branches:
            console.print("[red]No se encontraron ramas.[/red]")
            return
        target_branch = _pick_branch(branches, "Rama para comparar", exclude=current_branch)
        if not target_branch:
            return
        console.print(f"  Local:  [green]{current_branch}[/green]")
        console.print(f"  Otra:   [magenta]{target_branch}[/magenta]")

    console.print()

    # Submenu: all files or single file
    console.print("[bold]¿Qué quieres comparar?[/bold]")
    console.print("  [cyan]1.[/cyan] Todos los archivos que difieren")
    console.print("  [cyan]2.[/cyan] Un archivo específico")
    console.print()
    sub = Prompt.ask("Elige", choices=["1", "2"], default="1")

    cmd = ["compare", "--branch", target_branch]

    if sub == "2":
        file_path = _pick_file(repo_root, target_branch)
        if not file_path:
            return
        cmd.append(file_path)

    cmd_str = "gitresolve " + " ".join(cmd)
    console.print()
    console.print(f"[bold]Ejecutando:[/bold] [cyan]{cmd_str}[/cyan]")
    console.print()

    if Confirm.ask("¿Continuar?", default=True):
        _run_command(cmd)


# ─── Helpers ──────────────────────────────────────────────────────────────────


def _get_branches(repo_root: str) -> list[str]:
    """Get list of local and remote branches."""
    result = subprocess.run(
        ["git", "branch", "-a", "--format=%(refname:short)"],
        cwd=repo_root, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []
    branches = []
    seen = set()
    for line in result.stdout.strip().splitlines():
        b = line.strip()
        if not b or b in seen or "HEAD" in b:
            continue
        seen.add(b)
        branches.append(b)
    return sorted(branches)


def _pick_branch(
    branches: list[str],
    label: str,
    suggest_current: bool = False,
    exclude: str = "",
) -> str | None:
    """Interactive branch picker with search."""
    filtered = [b for b in branches if b != exclude]

    # Show numbered list (max 20, then prompt for search)
    console.print(f"\n[bold]{label}:[/bold]")

    if len(filtered) <= 25:
        for i, b in enumerate(filtered, 1):
            current_marker = " ←" if suggest_current and i == 1 else ""
            console.print(f"  [cyan]{i:>3}.[/cyan] {b}{current_marker}")
    else:
        # Show first 10 and last 5
        for i, b in enumerate(filtered[:10], 1):
            console.print(f"  [cyan]{i:>3}.[/cyan] {b}")
        console.print(f"  [dim]... {len(filtered) - 15} más ...[/dim]")
        for i, b in enumerate(filtered[-5:], len(filtered) - 4):
            console.print(f"  [cyan]{i:>3}.[/cyan] {b}")
        console.print()
        console.print("[dim]Escribe un número o parte del nombre para buscar[/dim]")

    console.print()
    while True:
        answer = Prompt.ask(f"  {label} (# o nombre)", default="")
        if not answer:
            return None

        # Try as number
        try:
            idx = int(answer) - 1
            if 0 <= idx < len(filtered):
                chosen = filtered[idx]
                console.print(f"  [green]✓[/green] {chosen}")
                return chosen
        except ValueError:
            pass

        # Try as name search
        matches = [b for b in filtered if answer.lower() in b.lower()]
        if len(matches) == 1:
            console.print(f"  [green]✓[/green] {matches[0]}")
            return matches[0]
        elif len(matches) > 1:
            console.print(f"  [yellow]Múltiples coincidencias:[/yellow]")
            for i, m in enumerate(matches[:10], 1):
                console.print(f"    [cyan]{i}.[/cyan] {m}")
            sub = Prompt.ask("    Número", default="1")
            try:
                idx = int(sub) - 1
                if 0 <= idx < len(matches):
                    console.print(f"  [green]✓[/green] {matches[idx]}")
                    return matches[idx]
            except ValueError:
                pass
        else:
            # Try as exact branch name
            if git.branch_exists(answer):
                console.print(f"  [green]✓[/green] {answer}")
                return answer
            console.print(f"  [red]No encontrado: {answer}[/red]")


def _pick_file(repo_root: str, branch: str) -> str | None:
    """Pick a file — show changed files or type a path."""
    current_branch = git.get_current_branch(repo_root)
    changed = git.get_diverging_files(current_branch, branch, repo_root)

    if changed:
        console.print(f"\n[bold]Archivos que difieren con {branch} ({len(changed)}):[/bold]")
        show = changed[:30]
        for i, f in enumerate(show, 1):
            console.print(f"  [cyan]{i:>3}.[/cyan] {f}")
        if len(changed) > 30:
            console.print(f"  [dim]... {len(changed) - 30} más[/dim]")
        console.print()

    answer = Prompt.ask("Archivo (# o path)", default="")
    if not answer:
        return None

    try:
        idx = int(answer) - 1
        if changed and 0 <= idx < len(changed):
            return changed[idx]
    except ValueError:
        pass

    return answer


def _pick_diff_options() -> dict[str, bool]:
    """Interactive options for diff command."""
    console.print("[bold]Opciones:[/bold]")

    options = {}
    options["pull"] = Confirm.ask(
        "  [cyan]--pull[/cyan] ¿Actualizar ramas locales antes del merge?",
        default=True,
    )
    options["strict"] = Confirm.ask(
        "  [cyan]--strict[/cyan] ¿Auditoría completa (bypass auto-merge de git)?",
        default=True,
    )
    options["verbose"] = Confirm.ask(
        "  [cyan]--verbose[/cyan] ¿Mostrar información de diagnóstico?",
        default=False,
    )
    options["no_commit"] = Confirm.ask(
        "  [cyan]--no-commit[/cyan] ¿No commitear al final (dejar staged)?",
        default=True,
    )

    return options


def _run_command(args: list[str]) -> None:
    """Run a gitresolve subcommand by invoking the CLI."""
    import sys
    from .cli import main as cli_main

    # Inject args and run
    old_argv = sys.argv
    sys.argv = ["gitresolve"] + args
    try:
        cli_main(standalone_mode=False)
    except SystemExit:
        pass
    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
    finally:
        sys.argv = old_argv
