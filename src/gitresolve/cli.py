"""CLI entry point for gitresolve."""

from __future__ import annotations

import os

import click
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import Config, CONFIG_FILE
from . import display
from . import git

console = Console()


@click.group(invoke_without_command=True)
@click.version_option(version=__version__, prog_name="gitresolve")
@click.pass_context
def main(ctx) -> None:
    """AI-powered git merge conflict resolver.

    Run without arguments for interactive mode.
    """
    if ctx.invoked_subcommand is None:
        # No subcommand → launch interactive wizard
        from .interactive import run_interactive
        run_interactive()


@main.command()
def status() -> None:
    """Show files with unresolved merge conflicts."""
    if not git.is_git_repo():
        display.show_error("Not inside a git repository.")
        raise SystemExit(1)

    merge_ctx = git.get_merge_context()
    if merge_ctx.current_branch or merge_ctx.incoming_branch:
        display.show_merge_context(merge_ctx)

    conflicted = git.get_conflicted_files()
    if not conflicted:
        console.print("[green]No merge conflicts found.[/green]")
        return

    from .parser import parse_conflict_file

    repo_root = git.get_repo_root()
    table = Table(title="Unresolved Merge Conflicts")
    table.add_column("File", style="cyan")
    table.add_column("Conflicts", style="yellow", justify="right")

    total = 0
    for fp in conflicted:
        full_path = os.path.join(repo_root, fp)
        if os.path.exists(full_path) and not git.is_binary_file(fp, repo_root):
            cf = parse_conflict_file(full_path)
            count = len(cf.hunks)
            total += count
            table.add_row(fp, str(count))
        else:
            table.add_row(fp, "[dim]binary/missing[/dim]")

    console.print(table)
    console.print(
        f"\n[bold]{total} total conflict{'s' if total != 1 else ''}[/bold] "
        f"in {len(conflicted)} file{'s' if len(conflicted) != 1 else ''}"
    )


@main.command()
@click.argument("files", nargs=-1, type=click.Path())
@click.option("--batch", is_flag=True, default=False, help="Auto-accept all AI resolutions.")
@click.option("--dry-run", is_flag=True, default=False, help="Show suggestions without applying.")
@click.option("--provider", type=str, default=None, help="AI provider (claude, openai, ollama).")
@click.option("--model", type=str, default=None, help="Model override.")
@click.option("--auto-stage", is_flag=True, default=False, help="Auto git-add resolved files.")
@click.option("--context-lines", type=int, default=None, help="Lines of context around conflicts.")
@click.option("--no-tui", is_flag=True, default=False, help="Use simple mode instead of TUI.")
def resolve(
    files: tuple[str, ...],
    batch: bool,
    dry_run: bool,
    provider: str | None,
    model: str | None,
    auto_stage: bool,
    context_lines: int | None,
    no_tui: bool,
) -> None:
    """Resolve merge conflicts using AI.

    Opens an interactive TUI by default. Use --no-tui for simple mode.
    Use --batch for fully automatic resolution.
    """
    if not git.is_git_repo():
        display.show_error("Not inside a git repository.")
        raise SystemExit(1)

    config = Config()
    ctx_lines = context_lines or config.context_lines

    # Use simple mode for batch, dry-run, or --no-tui
    if batch or dry_run or no_tui:
        from .resolver import Resolver

        resolver = Resolver(config, provider_override=provider, model_override=model)
        file_list = list(files) if files else None
        results = resolver.resolve_all(
            files=file_list,
            batch=batch,
            dry_run=dry_run,
            auto_stage=auto_stage,
            context_lines=context_lines,
        )
        if not results:
            raise SystemExit(1)
        total_skipped = sum(r.get("skipped", 0) for r in results.values())
        if total_skipped > 0:
            raise SystemExit(2)
        return

    # TUI mode
    from .parser import parse_conflict_file
    from .models import MergeContext, SessionContext
    from .providers import get_provider

    repo_root = git.get_repo_root()
    merge_ctx = git.get_merge_context()

    if files:
        conflict_paths = list(files)
    else:
        conflict_paths = git.get_conflicted_files()

    if not conflict_paths:
        display.show_warning("No se encontraron archivos con conflictos.")
        raise SystemExit(1)

    conflict_files = []
    for fp in conflict_paths:
        full = os.path.join(repo_root, fp)
        if os.path.exists(full) and not git.is_binary_file(fp, repo_root):
            cf = parse_conflict_file(full, context_lines=ctx_lines)
            if cf.hunks:
                conflict_files.append(cf)

    if not conflict_files:
        display.show_warning("No se encontraron marcadores de conflicto.")
        raise SystemExit(1)

    provider_name = provider or config.provider_name
    provider_config = config.provider_config(provider_name)
    if model:
        provider_config["model"] = model
    ai_provider = get_provider(provider_name, provider_config)

    valid, err = ai_provider.validate_config()
    if not valid:
        display.show_error(err)
        raise SystemExit(1)

    # Build session context
    session_ctx = SessionContext(all_changed_files=conflict_paths)

    from .tui import GitResolveApp

    app = GitResolveApp(
        conflict_files=conflict_files,
        merge_ctx=merge_ctx,
        provider=ai_provider,
        provider_name=provider_name,
        config=config,
        auto_stage=auto_stage or config.auto_stage,
        session_ctx=session_ctx,
    )
    result = app.run()
    if result:
        console.print(f"\n{result}")


@main.command("diff")
@click.argument("branch_range")
@click.option("--provider", type=str, default=None, help="AI provider (claude, openai, ollama).")
@click.option("--model", type=str, default=None, help="Model override.")
@click.option("--auto-stage", is_flag=True, default=False, help="Auto git-add resolved files.")
@click.option("--context-lines", type=int, default=None, help="Lines of context around conflicts.")
@click.option("--no-tui", is_flag=True, default=False, help="Use simple mode instead of TUI.")
@click.option("--batch", is_flag=True, default=False, help="Auto-accept all AI resolutions.")
@click.option("--no-commit", is_flag=True, default=False, help="Leave merge uncommitted after resolving.")
@click.option("--fetch/--no-fetch", default=True, help="Run 'git fetch' before merging (default: true).")
@click.option("--pull", is_flag=True, default=False, help="Auto fast-forward local branches from their upstream before merging.")
@click.option("--skip-stale-check", is_flag=True, default=False, help="Skip warning about stale branches.")
@click.option("--verbose", "-v", is_flag=True, default=False, help="Print diagnostic info (SHAs, file previews).")
@click.option("--strict", is_flag=True, default=False, help="Bypass git auto-merge: show every file as base vs feature directly for review. Use when git's 3-way merge removes changes you want to keep.")
def diff_cmd(
    branch_range: str,
    provider: str | None,
    model: str | None,
    auto_stage: bool,
    context_lines: int | None,
    no_tui: bool,
    batch: bool,
    no_commit: bool,
    fetch: bool,
    pull: bool,
    skip_stale_check: bool,
    verbose: bool,
    strict: bool,
) -> None:
    """Attempt a merge and resolve conflicts interactively.

    BRANCH_RANGE specifies BASE..FEATURE where FEATURE merges INTO BASE:

    \b
      base..feature   Checkout base, then merge feature INTO base
      feature         Merge feature INTO the current branch (current = base)

    \b
    Think of it as:  base  ←  feature  (feature se fusiona sobre base)

    \b
    Examples:
      gitresolve diff feature-auth           # merge feature-auth into current branch
      gitresolve diff main..feature-auth     # checkout main, merge feature-auth into main
      gitresolve diff develop..feature/api   # checkout develop, merge feature/api into develop
    """
    if not git.is_git_repo():
        display.show_error("Not inside a git repository.")
        raise SystemExit(1)

    # Parse branch range
    if ".." in branch_range:
        parts = branch_range.split("..", 1)
        ours_branch = parts[0].strip()
        theirs_branch = parts[1].strip()
    else:
        ours_branch = ""  # stay on current branch
        theirs_branch = branch_range.strip()

    if not theirs_branch:
        display.show_error("Must specify a branch to merge.")
        raise SystemExit(1)

    repo_root = git.get_repo_root()

    # Fetch remote updates FIRST (before validating branches)
    if fetch:
        console.print("[dim]Ejecutando git fetch --all --prune...[/dim]")
        ok, fetch_out = git.fetch_all(repo_root)
        if ok:
            if fetch_out:
                console.print(f"[dim]{fetch_out}[/dim]")
        else:
            display.show_warning(f"git fetch falló: {fetch_out}")
        console.print()

    # Validate branches exist
    if ours_branch and not git.branch_exists(ours_branch):
        display.show_error(f"Branch '{ours_branch}' does not exist.")
        raise SystemExit(1)
    if not git.branch_exists(theirs_branch):
        display.show_error(f"Branch '{theirs_branch}' does not exist.")
        raise SystemExit(1)

    current_branch = git.get_current_branch()

    # Show branch info + check if behind remote
    def _show_branch_info(branch: str, label: str) -> bool:
        """Show branch info, return True if behind remote."""
        info = git.get_branch_last_commit(branch, repo_root)
        status = git.get_branch_status_vs_remote(branch, repo_root)
        if info:
            console.print(
                f"  [bold cyan]{label}[/bold cyan] [bold]{branch}[/bold] "
                f"[dim]@ {info['sha']} ({info['date'][:10]})[/dim]"
            )
            console.print(f"    [dim]{info['subject']}[/dim]")
        if status:
            if status['behind'] > 0:
                console.print(
                    f"    [bold red]⚠ {status['behind']} commits atrás de {status['upstream']}[/bold red]"
                )
                return True
            elif status['ahead'] > 0:
                console.print(
                    f"    [yellow]↑ {status['ahead']} commits adelante de {status['upstream']}[/yellow]"
                )
        return False

    console.print("[bold]Estado de las ramas:[/bold]")
    base_for_check = ours_branch or current_branch
    base_behind = _show_branch_info(base_for_check, "BASE ")
    feature_behind = _show_branch_info(theirs_branch, "FEAT ")
    console.print()

    stale_branches: list[str] = []
    if base_behind:
        stale_branches.append(base_for_check)
    if feature_behind:
        stale_branches.append(theirs_branch)

    if stale_branches and not skip_stale_check:
        display.show_warning(
            f"Rama(s) atrás del remoto: {', '.join(stale_branches)}"
        )
        console.print(
            "[dim]El merge usará la versión local (vieja). Los archivos pueden no reflejar los últimos cambios del remoto.[/dim]"
        )
        console.print()

        if pull or click.confirm(
            "¿Actualizar las ramas locales con fast-forward desde el remoto?",
            default=True,
        ):
            console.print()
            for br in stale_branches:
                console.print(f"[dim]Actualizando {br}...[/dim]")
                ok, out = git.pull_branch(br, repo_root)
                if ok:
                    console.print(f"  [green]✓ {br} actualizado[/green]")
                    if out:
                        for line in out.splitlines()[:3]:
                            console.print(f"    [dim]{line}[/dim]")
                else:
                    display.show_error(f"No se pudo actualizar {br}: {out}")
                    if not click.confirm("¿Continuar de todos modos?", default=False):
                        raise SystemExit(1)
            console.print()
            # Re-show branch info after update
            console.print("[bold]Estado después de actualizar:[/bold]")
            _show_branch_info(base_for_check, "BASE ")
            _show_branch_info(theirs_branch, "FEAT ")
            console.print()
        else:
            if not click.confirm("¿Continuar sin actualizar?", default=False):
                console.print("[dim]Aborta. Ejecuta 'git pull' manualmente o usa --pull.[/dim]")
                raise SystemExit(1)

    # Detect active merge (from previous run or manual merge)
    from pathlib import Path as _Path
    merge_head = _Path(repo_root) / ".git" / "MERGE_HEAD"
    if merge_head.exists():
        console.print()
        display.show_warning(
            "Hay un merge en progreso (.git/MERGE_HEAD existe). "
            "Debe abortarse antes de iniciar uno nuevo."
        )
        if click.confirm("¿Abortar el merge en progreso ahora?", default=True):
            import subprocess as _sp
            abort = _sp.run(
                ["git", "merge", "--abort"],
                cwd=repo_root, capture_output=True, text=True,
            )
            if abort.returncode != 0:
                display.show_error(
                    f"No se pudo abortar el merge: {abort.stderr.strip()}"
                )
                raise SystemExit(1)
            console.print("[green]✓ Merge abortado[/green]")
            console.print()
        else:
            console.print("[dim]Aborta. Ejecuta 'git merge --abort' manualmente.[/dim]")
            raise SystemExit(1)

    # Check for uncommitted changes
    if git.has_uncommitted_changes():
        console.print()
        display.show_warning(
            "Hay cambios sin commitear en el working tree."
        )
        console.print("[dim]Opciones:[/dim]")
        console.print("[dim]  1. Stash temporal (se aplicará después del merge)[/dim]")
        console.print("[dim]  2. Descartar cambios (git checkout .)[/dim]")
        console.print("[dim]  3. Abortar gitresolve para commitearlos manualmente[/dim]")
        console.print()

        choice = click.prompt(
            "Elige [1/2/3]",
            type=click.Choice(["1", "2", "3"]),
            default="3",
        )

        if choice == "1":
            import subprocess as _sp
            stash_result = _sp.run(
                ["git", "stash", "push", "-m", "gitresolve auto-stash"],
                cwd=repo_root, capture_output=True, text=True,
            )
            if stash_result.returncode != 0:
                display.show_error(f"No se pudo hacer stash: {stash_result.stderr.strip()}")
                raise SystemExit(1)
            console.print("[green]✓ Cambios guardados en stash[/green]")
            console.print("[dim]Después del merge ejecuta: git stash pop[/dim]")
            console.print()
        elif choice == "2":
            if not click.confirm(
                "¿Seguro que quieres DESCARTAR todos los cambios locales? (no recuperable)",
                default=False,
            ):
                raise SystemExit(1)
            import subprocess as _sp
            _sp.run(["git", "checkout", "."], cwd=repo_root, capture_output=True, text=True)
            _sp.run(["git", "clean", "-fd"], cwd=repo_root, capture_output=True, text=True)
            console.print("[yellow]✓ Cambios descartados[/yellow]")
            console.print()
        else:
            console.print("[dim]Aborta. Commitea los cambios y vuelve a ejecutar.[/dim]")
            raise SystemExit(1)

    # Checkout ours branch if specified and different from current
    checked_out = False
    import subprocess
    target_branch = ours_branch or current_branch
    if ours_branch and ours_branch != current_branch:
        console.print(f"[dim]Checkout de [bold]{ours_branch}[/bold]...[/dim]")
        result = subprocess.run(
            ["git", "checkout", ours_branch],
            cwd=repo_root, capture_output=True, text=True,
        )
        if result.returncode != 0:
            display.show_error(f"No se pudo hacer checkout de '{ours_branch}': {result.stderr.strip()}")
            raise SystemExit(1)
        checked_out = True
        current_branch = ours_branch

    # Ensure working tree matches the ref exactly
    sha_before = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root, capture_output=True, text=True,
    ).stdout.strip()
    sha_ref = subprocess.run(
        ["git", "rev-parse", target_branch],
        cwd=repo_root, capture_output=True, text=True,
    ).stdout.strip()
    sha_theirs = subprocess.run(
        ["git", "rev-parse", theirs_branch],
        cwd=repo_root, capture_output=True, text=True,
    ).stdout.strip()

    if verbose:
        console.print(f"[dim][VERBOSE] HEAD = {sha_before}[/dim]")
        console.print(f"[dim][VERBOSE] {target_branch} = {sha_ref}[/dim]")
        console.print(f"[dim][VERBOSE] {theirs_branch} = {sha_theirs}[/dim]")

    if sha_before != sha_ref:
        console.print(
            f"[yellow]Working tree ({sha_before[:8]}) ≠ {target_branch} ({sha_ref[:8]}). Sincronizando con reset --hard...[/yellow]"
        )
        subprocess.run(
            ["git", "reset", "--hard", target_branch],
            cwd=repo_root, capture_output=True, text=True,
        )

    ours_display = current_branch or "HEAD"
    console.print()
    console.print(f"[bold blue]Iniciando merge:[/bold blue] [magenta]{theirs_branch}[/magenta] [dim]→ INTO →[/dim] [green]{ours_display}[/green]  [dim](base)[/dim]")
    console.print()

    # Gather context BEFORE merge: commits and changed files
    incoming_commits = git.get_branch_log(current_branch, theirs_branch)
    all_changed = git.get_changed_files_between(current_branch, theirs_branch)

    if incoming_commits:
        console.print(f"[dim]Commits entrantes ({len(incoming_commits)}):[/dim]")
        for commit in incoming_commits[:10]:
            console.print(f"  [dim]{commit}[/dim]")
        if len(incoming_commits) > 10:
            console.print(f"  [dim]... y {len(incoming_commits) - 10} más[/dim]")
        console.print()

    if all_changed:
        console.print(f"[dim]Archivos modificados por el feature: {len(all_changed)}[/dim]")
        console.print()

    # Attempt the merge
    has_conflicts, message = git.trial_merge(theirs_branch, repo_root)

    if not has_conflicts and not message:
        console.print("[bold green]Merge completado sin conflictos![/bold green]")
        console.print()
        if no_commit:
            console.print("[dim]Merge staged pero no commiteado (--no-commit). Ejecuta 'git commit' cuando estés listo.[/dim]")
        else:
            merge_msg = f"Merge branch '{theirs_branch}' into {current_branch}"
            ok, out = git.commit_merge(merge_msg, repo_root)
            if ok:
                console.print(f"[green]Commiteado:[/green] {merge_msg}")
            else:
                console.print(f"[yellow]Merge staged. Commitea manualmente:[/yellow] git commit")
        return

    if not has_conflicts and message:
        display.show_error(message)
        if checked_out:
            _safe_abort_and_return(repo_root, checked_out, current_branch)
        raise SystemExit(1)

    console.print(f"[bold yellow]Conflictos detectados![/bold yellow]")
    console.print(f"[dim]{message}[/dim]")
    console.print()

    config = Config()
    ctx_lines = context_lines or config.context_lines

    from .parser import parse_conflict_file
    from .models import MergeContext, SessionContext

    merge_ctx = MergeContext(
        operation="merge",
        current_branch=current_branch,
        incoming_branch=theirs_branch,
    )

    # Build session context with accumulated knowledge
    session_ctx = SessionContext(
        incoming_commits=incoming_commits,
        all_changed_files=all_changed,
    )

    conflict_paths = git.get_conflicted_files(repo_root)
    if not conflict_paths:
        display.show_warning("Git no reporta archivos con conflictos. Revisa 'git status'.")
        git.abort_merge(repo_root)
        raise SystemExit(1)

    # Get ALL files changed by the merge (conflicted + auto-merged)
    all_changed_paths = git.get_files_changed_by_merge(repo_root)
    auto_merged_paths = [p for p in all_changed_paths if p not in conflict_paths]

    from .models import ConflictFile

    conflict_files = []
    # Conflicted files first
    for fp in conflict_paths:
        full = os.path.join(repo_root, fp)
        if os.path.exists(full) and not git.is_binary_file(fp, repo_root):
            cf = parse_conflict_file(full, context_lines=ctx_lines)
            if cf.hunks:
                conflict_files.append(cf)

    # Auto-merged files (for audit)
    # In strict mode, gather ALL files that differ between base and feature
    # (not just auto_merged_paths from git's auto-merge result)
    if strict:
        strict_paths = git.get_changed_files_between(target_branch, theirs_branch, repo_root)
        # Exclude files already in conflict list
        strict_paths = [p for p in strict_paths if p not in conflict_paths]
    else:
        strict_paths = auto_merged_paths

    for fp in strict_paths:
        full = os.path.join(repo_root, fp)
        if git.is_binary_file(fp, repo_root):
            continue
        try:
            if strict:
                # Bypass auto-merge: read base and feature directly from git objects
                base_content = git.get_file_at_revision(fp, target_branch, repo_root)
                new_content = git.get_file_at_revision(fp, theirs_branch, repo_root)
                if not base_content and not new_content:
                    continue
            else:
                if not os.path.exists(full):
                    continue
                with open(full, "r", encoding="utf-8", errors="replace") as f:
                    new_content = f.read()
                base_content = git.get_file_at_revision(fp, "HEAD", repo_root)

            if verbose:
                new_lines_count = len(new_content.splitlines())
                base_lines_count = len(base_content.splitlines())
                source = "git objects (strict)" if strict else "worktree"
                console.print(
                    f"[dim][VERBOSE] {fp}: new={new_lines_count}L, base={base_lines_count}L ({source})[/dim]"
                )

            cf = ConflictFile(
                path=full,
                original_content=new_content,
                hunks=[],
                is_auto_merged=True,
                base_content=base_content,
            )
            conflict_files.append(cf)
        except OSError:
            continue

    if strict:
        console.print(
            f"[bold yellow]Modo STRICT activo:[/bold yellow] "
            f"mostrando diferencias directas base ↔ feature (bypass auto-merge)"
        )

    if not conflict_files:
        display.show_warning("No se encontraron marcadores de conflicto. Revisa 'git status'.")
        git.abort_merge(repo_root)
        raise SystemExit(1)

    total_conflicts = sum(len(cf.hunks) for cf in conflict_files)
    auto_count = sum(1 for cf in conflict_files if cf.is_auto_merged)
    if auto_count:
        console.print(
            f"[dim]{auto_count} archivo(s) auto-mergeado(s) disponibles para auditoría[/dim]"
        )
    console.print(
        f"[bold]{total_conflicts} conflicto{'s' if total_conflicts != 1 else ''}[/bold] "
        f"en [bold]{len(conflict_files)} archivo{'s' if len(conflict_files) != 1 else ''}[/bold]"
    )
    console.print()

    # Setup provider
    provider_name = provider or config.provider_name
    provider_config = config.provider_config(provider_name)
    if model:
        provider_config["model"] = model

    from .providers import get_provider
    ai_provider = get_provider(provider_name, provider_config)

    valid, err = ai_provider.validate_config()
    if not valid:
        display.show_error(err)
        console.print("[dim]Abortando merge...[/dim]")
        git.abort_merge(repo_root)
        raise SystemExit(1)

    # Batch or simple mode
    if batch or no_tui:
        from .resolver import Resolver

        resolver = Resolver(config, provider_override=provider, model_override=model, session_ctx=session_ctx)
        results = resolver.resolve_all(
            files=[cf.path for cf in conflict_files] if no_tui else None,
            batch=batch,
            auto_stage=True,
            context_lines=context_lines,
            merge_ctx=merge_ctx,
        )

        if not results:
            console.print("[dim]Sin conflictos resueltos. Abortando merge...[/dim]")
            git.abort_merge(repo_root)
            raise SystemExit(1)

        total_resolved = sum(r.get("resolved", 0) for r in results.values())
        total_skipped = sum(r.get("skipped", 0) for r in results.values())

        if total_skipped > 0:
            console.print(f"\n[yellow]{total_skipped} conflicto(s) saltados.[/yellow]")
            if click.confirm("Abortar el merge?", default=True):
                git.abort_merge(repo_root)
                console.print("[dim]Merge abortado.[/dim]")
                raise SystemExit(2)

        if not no_commit:
            merge_msg = f"Merge branch '{theirs_branch}' into {current_branch}"
            ok, out = git.commit_merge(merge_msg, repo_root)
            if ok:
                console.print(f"\n[green]Commiteado:[/green] {merge_msg}")
            else:
                console.print(f"\n[yellow]No se pudo auto-commitear:[/yellow] {out}")
                console.print("[dim]Ejecuta 'git commit' manualmente.[/dim]")
        else:
            console.print("\n[dim]Merge resuelto pero no commiteado (--no-commit).[/dim]")
        return

    # TUI mode
    from .tui import GitResolveApp

    app = GitResolveApp(
        conflict_files=conflict_files,
        merge_ctx=merge_ctx,
        provider=ai_provider,
        provider_name=provider_name,
        config=config,
        session_ctx=session_ctx,
        auto_stage=True,  # always stage in diff mode
    )
    tui_result = app.run()

    if tui_result:
        console.print(f"\n{tui_result}")

    # After TUI: check if all conflicts are resolved
    remaining = git.get_conflicted_files(repo_root)
    if remaining:
        console.print(f"\n[yellow]{len(remaining)} archivo(s) aún tienen conflictos.[/yellow]")
        if click.confirm("Abortar el merge?", default=False):
            git.abort_merge(repo_root)
            console.print("[dim]Merge abortado.[/dim]")
        else:
            console.print("[dim]Resuelve los conflictos restantes y ejecuta 'git commit'.[/dim]")
    else:
        if no_commit:
            console.print("\n[green]Todos los conflictos resueltos.[/green] [dim]Ejecuta 'git commit' cuando estés listo.[/dim]")
        else:
            merge_msg = f"Merge branch '{theirs_branch}' into {current_branch}"
            if click.confirm(f"\nTodos los conflictos resueltos. Commitear? [{merge_msg}]", default=True):
                ok, out = git.commit_merge(merge_msg, repo_root)
                if ok:
                    console.print(f"[green]Commiteado:[/green] {merge_msg}")
                else:
                    console.print(f"[yellow]Problema al commitear:[/yellow] {out}")
            else:
                console.print("[dim]No commiteado. Ejecuta 'git commit' cuando estés listo.[/dim]")


def _safe_abort_and_return(repo_root: str, checked_out: bool, original_branch: str) -> None:
    """Abort merge and return to original branch if we checked out a different one."""
    git.abort_merge(repo_root)
    if checked_out:
        import subprocess
        subprocess.run(
            ["git", "checkout", original_branch],
            cwd=repo_root, capture_output=True, text=True,
        )


@main.group()
def config() -> None:
    """Manage gitresolve configuration."""
    pass


@config.command("init")
def config_init() -> None:
    """Create a default configuration file."""
    if CONFIG_FILE.exists():
        if not click.confirm(f"Config already exists at {CONFIG_FILE}. Overwrite?"):
            return

    Config.create_default()
    console.print(f"[green]Config created at {CONFIG_FILE}[/green]")
    console.print("[dim]Edit the file to add your API keys, or use:[/dim]")
    console.print("  gitresolve config set providers.claude.api_key <your-key>")


@config.command("show")
def config_show() -> None:
    """Show current configuration."""
    cfg = Config()
    import tomli_w

    data = _mask_keys(cfg._data)
    output = tomli_w.dumps(data)
    console.print(output)


@config.command("set")
@click.argument("key")
@click.argument("value")
def config_set(key: str, value: str) -> None:
    """Set a configuration value.

    KEY uses dot notation, e.g.: providers.claude.api_key
    """
    cfg = Config()
    keys = key.split(".")

    if value.lower() == "true":
        typed_value: str | bool | int = True
    elif value.lower() == "false":
        typed_value = False
    elif value.isdigit():
        typed_value = int(value)
    else:
        typed_value = value

    cfg.set(*keys, typed_value)
    cfg.save()
    console.print(f"[green]Set {key} = {value}[/green]")


def _mask_keys(data: dict, _depth: int = 0) -> dict:
    result = {}
    for k, v in data.items():
        if isinstance(v, dict):
            result[k] = _mask_keys(v, _depth + 1)
        elif "key" in k.lower() and isinstance(v, str) and len(v) > 8:
            result[k] = v[:4] + "****" + v[-4:]
        else:
            result[k] = v
    return result


@main.command()
@click.argument("file_path", type=click.Path())
@click.option("--branch", "-b", required=True, help="Branch to compare against (e.g., origin/lca_designer_precuenta).")
@click.option("--provider", type=str, default=None, help="AI provider.")
@click.option("--model", type=str, default=None, help="Model override.")
def review(
    file_path: str,
    branch: str,
    provider: str | None,
    model: str | None,
) -> None:
    """Re-review a specific file comparing current worktree vs a branch.

    \b
    Use this when you already merged but need to re-check one file.
    It pulls the file from the specified branch, compares it with your
    current version, and lets you resolve it in the TUI.

    \b
    Examples:
      gitresolve review controller/DeliveryController.cs -b origin/lca_designer_precuenta
      gitresolve review src/auth.py -b feature-auth
    """
    if not git.is_git_repo():
        display.show_error("No estás en un repositorio git.")
        raise SystemExit(1)

    repo_root = git.get_repo_root()

    # Validate branch exists
    if not git.branch_exists(branch):
        display.show_error(f"La rama '{branch}' no existe. Ejecuta 'git fetch --all' primero.")
        raise SystemExit(1)

    # Resolve file path relative to repo root
    full_path = os.path.join(repo_root, file_path)
    if not os.path.exists(full_path):
        # Try as already absolute or relative to cwd
        if os.path.exists(file_path):
            full_path = os.path.abspath(file_path)
            file_path = os.path.relpath(full_path, repo_root)
        else:
            display.show_error(f"Archivo no encontrado: {file_path}")
            raise SystemExit(1)

    # Read CLEAN version from HEAD (not worktree which may have conflict markers)
    current_branch = git.get_current_branch(repo_root)
    current_content = git.get_file_at_revision(file_path, "HEAD", repo_root)
    if not current_content:
        # Fallback: try reading from worktree if HEAD doesn't have the file
        try:
            with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                current_content = f.read()
            console.print("[yellow]Aviso: leyendo desde worktree (HEAD no tiene este archivo)[/yellow]")
        except OSError:
            display.show_error(f"No se pudo leer '{file_path}' desde HEAD ni desde worktree.")
            raise SystemExit(1)

    # Read the version from the specified branch
    branch_content = git.get_file_at_revision(file_path, branch, repo_path=repo_root)
    if not branch_content:
        display.show_error(
            f"No se pudo leer '{file_path}' desde la rama '{branch}'. "
            "Verifica que el archivo exista en esa rama."
        )
        raise SystemExit(1)

    # Show info
    current_branch = git.get_current_branch(repo_root)
    console.print(f"[bold blue]Revisando:[/bold blue] {file_path}")
    console.print(f"  [red]Old (actual):[/red] worktree ({current_branch})")
    console.print(f"  [green]New (rama):[/green]  {branch}")
    console.print()

    current_lines = len(current_content.splitlines())
    branch_lines = len(branch_content.splitlines())
    console.print(f"  [dim]Actual: {current_lines} líneas | Rama: {branch_lines} líneas[/dim]")
    console.print()

    # Create a ConflictFile for the TUI
    from .models import ConflictFile, MergeContext, SessionContext

    cf = ConflictFile(
        path=full_path,
        original_content=branch_content,  # "new" / feature version
        hunks=[],
        is_auto_merged=True,
        base_content=current_content,     # "old" / current worktree version
    )

    merge_ctx = MergeContext(
        operation="review",
        current_branch=current_branch,
        incoming_branch=branch,
    )

    # Setup provider
    config = Config()
    provider_name = provider or config.provider_name
    provider_config = config.provider_config(provider_name)
    if model:
        provider_config["model"] = model

    from .providers import get_provider
    ai_provider = get_provider(provider_name, provider_config)

    valid, err = ai_provider.validate_config()
    if not valid:
        display.show_error(err)
        raise SystemExit(1)

    # Launch TUI with just this one file
    from .tui import GitResolveApp

    app = GitResolveApp(
        conflict_files=[cf],
        merge_ctx=merge_ctx,
        provider=ai_provider,
        provider_name=provider_name,
        config=config,
        auto_stage=False,
        session_ctx=SessionContext(),
    )
    tui_result = app.run()
    if tui_result:
        console.print(f"\n{tui_result}")

    # Check if the file was modified
    with open(full_path, "r", encoding="utf-8", errors="replace") as f:
        new_content = f.read()

    if new_content != current_content:
        console.print(f"\n[green]Archivo actualizado:[/green] {file_path}")
        if click.confirm("¿Hacer git add?", default=False):
            git.stage_file(file_path, repo_root)
            console.print("[green]✓ Staged[/green]")
    else:
        console.print(f"\n[dim]Archivo sin cambios.[/dim]")


@main.command()
@click.argument("file_path", type=click.Path(), required=False)
@click.option("--branch", "-b", default=None, help="Branch to compare against (e.g., develop, origin/main).")
@click.option("--remote", is_flag=True, default=False, help="Compare against the upstream/remote version of the current branch.")
@click.option("--provider", type=str, default=None, help="AI provider.")
@click.option("--model", type=str, default=None, help="Model override.")
@click.option("--fetch/--no-fetch", default=False, help="Run 'git fetch --all --prune' before comparing.")
def compare(
    file_path: str | None,
    branch: str | None,
    remote: bool,
    provider: str | None,
    model: str | None,
    fetch: bool,
) -> None:
    """Compare local files against another branch or the remote version.

    \b
    Without FILE_PATH, opens ALL files that differ between the current branch
    and the target. With FILE_PATH, opens just that one file.

    \b
    Examples:
      gitresolve compare --remote                          # All files vs origin/<current>
      gitresolve compare app.py --remote                   # Just app.py vs origin/<current>:app.py
      gitresolve compare --branch develop                  # All files vs develop
      gitresolve compare src/auth.py --branch develop      # Just src/auth.py vs develop:src/auth.py
    """
    if not git.is_git_repo():
        display.show_error("No estás en un repositorio git.")
        raise SystemExit(1)

    if branch and remote:
        display.show_error("Usa --branch O --remote, no ambos.")
        raise SystemExit(1)
    if not branch and not remote:
        display.show_error("Especifica --branch <BRANCH> o --remote.")
        raise SystemExit(1)

    repo_root = git.get_repo_root()

    if fetch:
        console.print("[dim]Ejecutando git fetch --all --prune...[/dim]")
        git.fetch_all(repo_root)

    current_branch = git.get_current_branch(repo_root)

    # Resolve target branch
    if remote:
        upstream = git.get_branch_upstream(current_branch, repo_root)
        if not upstream:
            display.show_error(
                f"La rama '{current_branch}' no tiene upstream configurado. "
                "Configura uno con 'git branch --set-upstream-to=origin/<rama>' o usa --branch."
            )
            raise SystemExit(1)
        target_branch = upstream
    else:
        if not git.branch_exists(branch, repo_root):
            display.show_error(f"La rama '{branch}' no existe. Ejecuta 'git fetch --all' primero.")
            raise SystemExit(1)
        target_branch = branch

    # Resolve list of files to compare
    if file_path:
        full_path = os.path.join(repo_root, file_path)
        if os.path.exists(full_path):
            pass
        elif os.path.exists(file_path):
            full_path = os.path.abspath(file_path)
            file_path = os.path.relpath(full_path, repo_root)
        elif git.file_exists_at_revision(file_path, target_branch, repo_root):
            # File doesn't exist locally but is tracked in target branch
            # (e.g., added on remote, never pulled). The loop below will treat
            # it as "new in remote" and the TUI will show it on the New side.
            pass
        else:
            display.show_error(
                f"'{file_path}' no existe ni en el worktree ni en la rama '{target_branch}'."
            )
            raise SystemExit(1)
        files = [file_path]
    else:
        files = git.get_diverging_files(current_branch, target_branch, repo_root)

        # Diagnostic SHAs + divergence (always useful, doubly so when files is empty)
        local_sha = git.get_rev_sha(current_branch, repo_root) or "?"
        remote_sha = git.get_rev_sha(target_branch, repo_root) or "?"
        divergence = git.get_branch_divergence(current_branch, target_branch, repo_root)

        if not files:
            console.print(
                f"[yellow]No se encontraron archivos que difieran entre "
                f"[bold]{current_branch}[/bold] ({local_sha}) y "
                f"[bold]{target_branch}[/bold] ({remote_sha}).[/yellow]"
            )
            if divergence:
                if divergence["ahead"] or divergence["behind"]:
                    console.print(
                        f"[dim]Aviso: las ramas divergen "
                        f"({divergence['ahead']} commits local, {divergence['behind']} remoto) "
                        f"pero el diff de árboles está vacío.[/dim]"
                    )
                    console.print(
                        f"[dim]Quizá necesitas `git fetch` (la ref local de "
                        f"{target_branch} puede estar desactualizada). "
                        f"Reintenta con --fetch.[/dim]"
                    )
                else:
                    console.print(
                        f"[green]Local y remoto apuntan al mismo commit.[/green]"
                    )
            return

        console.print(
            f"[bold]{len(files)} archivo(s) difieren[/bold] entre "
            f"[green]{current_branch}[/green] ({local_sha}) y "
            f"[magenta]{target_branch}[/magenta] ({remote_sha})."
        )
        if divergence and (divergence["ahead"] or divergence["behind"]):
            console.print(
                f"[dim]Divergencia: {divergence['ahead']} commit(s) local · "
                f"{divergence['behind']} commit(s) remoto.[/dim]"
            )

    # Build ConflictFiles + snapshot originals for post-TUI prompt.
    # Files may legitimately exist on only one side (added/removed). We accept
    # that and feed empty content to the missing side instead of erroring out.
    from .models import ConflictFile, MergeContext, SessionContext

    conflict_files = []
    # snapshot[path] = (existed_before: bool, original_content_or_None)
    original_snapshots: dict[str, tuple[bool, str | None]] = {}

    skipped: list[str] = []
    new_in_local: list[str] = []
    new_in_remote: list[str] = []

    for f in files:
        full_path = os.path.join(repo_root, f)

        local_at_head = git.file_exists_at_revision(f, "HEAD", repo_root)
        local_in_worktree = os.path.exists(full_path)
        remote_in_branch = git.file_exists_at_revision(f, target_branch, repo_root)

        # Local content: prefer HEAD, fall back to worktree, else empty
        if local_at_head:
            local_content = git.get_file_at_revision(f, "HEAD", repo_root)
        elif local_in_worktree:
            try:
                with open(full_path, "r", encoding="utf-8", errors="replace") as fh:
                    local_content = fh.read()
            except OSError:
                local_content = ""
        else:
            local_content = ""

        # Branch content: empty if file not tracked there
        if remote_in_branch:
            branch_content = git.get_file_at_revision(f, target_branch, repo_path=repo_root)
        else:
            branch_content = ""

        # Both sides empty/missing → nothing meaningful to show
        if not local_at_head and not local_in_worktree and not remote_in_branch:
            skipped.append(f)
            continue

        if not remote_in_branch:
            new_in_local.append(f)
        elif not local_at_head and not local_in_worktree:
            new_in_remote.append(f)

        # Snapshot pre-TUI on-disk state so discard can restore (or delete)
        if local_in_worktree:
            try:
                with open(full_path, "r", encoding="utf-8", errors="replace") as fh:
                    original_snapshots[full_path] = (True, fh.read())
            except OSError:
                original_snapshots[full_path] = (True, None)
        else:
            original_snapshots[full_path] = (False, None)

        # Ensure parent dir exists for files new in remote — TUI writes will need it
        parent = os.path.dirname(full_path)
        if parent and not os.path.isdir(parent):
            try:
                os.makedirs(parent, exist_ok=True)
            except OSError as e:
                console.print(f"[yellow]  ⚠ No se pudo crear el directorio {parent}: {e}[/yellow]")
                skipped.append(f)
                del original_snapshots[full_path]
                continue

        cf = ConflictFile(
            path=full_path,
            original_content=branch_content,
            hunks=[],
            is_auto_merged=True,
            base_content=local_content,
        )
        conflict_files.append(cf)

    # Summarize the state of the files we're loading
    if new_in_local:
        console.print(f"[magenta]  + {len(new_in_local)} nuevo(s) en local (no existe(n) en {target_branch})[/magenta]")
    if new_in_remote:
        console.print(f"[cyan]  + {len(new_in_remote)} nuevo(s) en {target_branch} (no existe(n) en local)[/cyan]")
    if skipped:
        console.print(f"[yellow]  ⚠ {len(skipped)} archivo(s) saltado(s) (sin contenido en ningún lado)[/yellow]")

    if not conflict_files:
        display.show_error("No quedaron archivos para comparar tras filtrar.")
        raise SystemExit(1)

    merge_ctx = MergeContext(
        operation="compare",
        current_branch=current_branch,
        incoming_branch=target_branch,
    )

    # Setup provider
    config = Config()
    provider_name = provider or config.provider_name
    provider_config = config.provider_config(provider_name)
    if model:
        provider_config["model"] = model

    from .providers import get_provider
    ai_provider = get_provider(provider_name, provider_config)
    valid, err = ai_provider.validate_config()
    if not valid:
        display.show_error(err)
        raise SystemExit(1)

    # Launch TUI
    from .tui import GitResolveApp

    app = GitResolveApp(
        conflict_files=conflict_files,
        merge_ctx=merge_ctx,
        provider=ai_provider,
        provider_name=provider_name,
        config=config,
        auto_stage=False,
        session_ctx=SessionContext(),
    )
    tui_result = app.run()
    if tui_result:
        console.print(f"\n{tui_result}")

    _post_compare_prompt(original_snapshots)


def _post_compare_prompt(original_snapshots: dict[str, tuple[bool, str | None]]) -> None:
    """For each file modified during the compare TUI session, ask what to do with the change.

    Snapshot value is (existed_before, original_content_or_None). If the file didn't
    exist before, `discard` means delete it (return to its prior non-existent state).
    """
    # rows: (path, existed_before, original, new_content_or_None, file_now_exists)
    modified: list[tuple[str, bool, str | None, str | None, bool]] = []
    for path, (existed_before, original) in original_snapshots.items():
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                new_content = fh.read()
            file_now_exists = True
        except OSError:
            new_content = None
            file_now_exists = False

        if existed_before:
            if not file_now_exists or new_content != original:
                modified.append((path, existed_before, original, new_content, file_now_exists))
        else:
            if file_now_exists and (new_content or ""):
                modified.append((path, existed_before, original, new_content, file_now_exists))

    if not modified:
        console.print("\n[dim]Ningún archivo fue modificado.[/dim]")
        return

    console.print(f"\n[bold]{len(modified)} archivo(s) modificado(s):[/bold]")
    for path, existed_before, _, _, _ in modified:
        tag = "" if existed_before else " [cyan](nuevo)[/cyan]"
        console.print(f"  [cyan]•[/cyan] {path}{tag}")
    console.print()

    apply_all: str | None = None
    if len(modified) > 1:
        choice = click.prompt(
            "¿Aplicar la misma acción a todos? [k]eep / [c]lipboard / [d]iscard / [n]o (preguntar uno por uno)",
            default="n",
        ).lower().strip()
        if choice in ("k", "c", "d"):
            apply_all = choice

    for path, existed_before, original, new_content, file_now_exists in modified:
        if apply_all:
            action = apply_all
        else:
            console.print(f"\n[bold]{path}[/bold]")
            action = click.prompt(
                "[k]eep en worktree / [c]opy al clipboard / [d]iscard (restaurar original)",
                default="k",
            ).lower().strip()

        if action == "k":
            console.print(f"  [green]✓ Worktree:[/green] {path}")
        elif action == "c":
            if new_content is not None and _copy_to_clipboard(new_content):
                _restore_original(path, existed_before, original)
                console.print(f"  [green]✓ Copiado al clipboard.[/green] Worktree restaurado.")
            else:
                console.print(f"  [yellow]No se pudo copiar al clipboard. Manteniendo en worktree.[/yellow]")
        elif action == "d":
            _restore_original(path, existed_before, original)
            if existed_before:
                console.print(f"  [yellow]✗ Descartado.[/yellow] Worktree restaurado.")
            else:
                console.print(f"  [yellow]✗ Descartado.[/yellow] Archivo borrado (no existía antes).")
        else:
            console.print(f"  [dim]Acción desconocida, manteniendo en worktree.[/dim]")


def _restore_original(path: str, existed_before: bool, original: str | None) -> None:
    """Revert path to its pre-TUI state: write original content, or delete if it didn't exist."""
    if existed_before:
        if original is None:
            return  # can't restore content we never had
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original)
        except OSError as e:
            console.print(f"  [red]Error restaurando {path}: {e}[/red]")
    else:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as e:
            console.print(f"  [red]Error borrando {path}: {e}[/red]")


def _copy_to_clipboard(content: str) -> bool:
    """Copy text to clipboard using platform-appropriate command."""
    import subprocess
    import sys

    if sys.platform == "darwin":
        cmd = ["pbcopy"]
    elif sys.platform == "win32":
        cmd = ["clip"]
    elif sys.platform.startswith("linux"):
        for trial in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
            try:
                p = subprocess.run(trial, input=content, text=True, timeout=2)
                if p.returncode == 0:
                    return True
            except (FileNotFoundError, subprocess.SubprocessError):
                continue
        return False
    else:
        return False

    try:
        subprocess.run(cmd, input=content, text=True, check=True, timeout=2)
        return True
    except (FileNotFoundError, subprocess.SubprocessError):
        return False


@main.command(name="catchup")
@click.argument("release_branch", required=False)
@click.option("--provider", type=str, default=None, help="AI provider (claude, openai, ollama, gemini).")
@click.option("--model", type=str, default=None, help="Model override.")
@click.option("--no-ai", is_flag=True, default=False, help="Skip AI summaries (faster, no API calls).")
@click.option("--fetch/--no-fetch", default=True, help="git fetch before computing the plan (default: true).")
@click.option("--pull", is_flag=True, default=False,
              help="Auto fast-forward the release branch from its upstream before computing the plan.")
@click.option("--apply", "apply_plan", is_flag=True, default=False,
              help="Auto-execute: skip the dashboard and apply all marked-by-default actions.")
@click.option("--no-tui", is_flag=True, default=False,
              help="Show the console dashboard (3 tables) instead of launching the interactive TUI.")
@click.option("--verbose", "-v", is_flag=True, default=False, help="Print extra diagnostics.")
def catchup_cmd(
    release_branch: str | None,
    provider: str | None,
    model: str | None,
    no_ai: bool,
    fetch: bool,
    pull: bool,
    apply_plan: bool,
    no_tui: bool,
    verbose: bool,
) -> None:
    """Traer cambios de la rama release a tu rama de fix sin pisar tu trabajo.

    Clasifica los archivos en 3 zonas (tuyas/externas/calientes) y sub-clasifica
    las calientes por método: si ambos lados tocan métodos DISTINTOS, la IA
    puede combinarlos automáticamente. Solo entras a revisión manual cuando
    realmente hay colisión en el mismo método.

    \b
    Ejemplos:
      gitresolve catchup                       # infiere release; abre TUI interactiva
      gitresolve catchup release_23_01_26      # rama explícita
      gitresolve catchup --no-tui              # solo dashboard en consola, sin TUI
      gitresolve catchup --no-ai               # sin resúmenes IA (más rápido)
      gitresolve catchup --apply               # ejecuta directo, sin TUI (modo batch)
    """
    if not git.is_git_repo():
        display.show_error("Not inside a git repository.")
        raise SystemExit(1)

    repo_root = git.get_repo_root()
    fix_branch = git.get_current_branch(repo_root)

    if not release_branch:
        from .catchup import infer_release_branch
        inferred = infer_release_branch(fix_branch)
        if not inferred:
            display.show_error(
                f"No pude inferir la rama de release desde '{fix_branch}'.\n"
                f"Pasala explícita: gitresolve catchup <release_branch>"
            )
            raise SystemExit(1)
        release_branch = inferred
        console.print(f"[dim]Rama de release inferida: [bold]{release_branch}[/bold][/dim]\n")

    if fetch:
        console.print("[dim]Ejecutando git fetch --all --prune...[/dim]")
        ok, fetch_out = git.fetch_all(repo_root)
        if not ok:
            display.show_warning(f"git fetch falló: {fetch_out}")

    if not git.branch_exists(release_branch, repo_root):
        display.show_error(f"Rama '{release_branch}' no existe.")
        raise SystemExit(1)
    if not git.branch_exists(fix_branch, repo_root):
        display.show_error(f"Rama actual '{fix_branch}' no existe.")
        raise SystemExit(1)

    # Stale check: if the release branch is a local branch with an upstream
    # that has new commits, the plan would compare against an outdated snapshot
    # and the "externas" zone would be empty.
    if "/" not in release_branch:  # only check for local branches, not e.g. origin/x
        status = git.get_branch_status_vs_remote(release_branch, repo_root)
        if status and status.get("behind", 0) > 0:
            upstream = status.get("upstream", f"origin/{release_branch}")
            behind = status["behind"]
            if pull:
                console.print(
                    f"[dim]Actualizando {release_branch} ← {upstream} "
                    f"({behind} commits)...[/dim]"
                )
                ok, msg = git.pull_branch(release_branch, repo_root)
                if not ok:
                    display.show_error(f"No se pudo actualizar {release_branch}: {msg}")
                    raise SystemExit(1)
            else:
                display.show_warning(
                    f"La rama local '{release_branch}' está {behind} commit(s) atrás de "
                    f"'{upstream}'. El plan no verá esos cambios y la zona EXTERNAS "
                    f"saldrá vacía o incompleta."
                )
                console.print(
                    "\n[bold]Opciones:[/bold]\n"
                    f"  1. Comparar directamente contra el remoto:\n"
                    f"     [cyan]gitresolve catchup {upstream}[/cyan]\n"
                    f"  2. Actualizar la rama local automáticamente:\n"
                    f"     [cyan]gitresolve catchup --pull[/cyan]\n"
                    f"  3. Hacer pull manual y reintentar:\n"
                    f"     [cyan]git fetch origin {release_branch}:{release_branch}[/cyan]"
                )
                raise SystemExit(2)

    ai_provider = None
    if not no_ai:
        from .providers import get_provider
        config = Config()
        provider_name = provider or config.provider_name
        provider_config = config.provider_config(provider_name)
        if model:
            provider_config["model"] = model
        try:
            ai_provider = get_provider(provider_name, provider_config)
            valid, err = ai_provider.validate_config()
            if not valid:
                display.show_warning(f"IA no disponible: {err}. Continuando sin resúmenes.")
                ai_provider = None
        except Exception as e:
            display.show_warning(f"No se pudo cargar provider: {e}. Continuando sin IA.")
            ai_provider = None

    from .catchup import build_catchup_plan
    console.print(f"\n[bold]Computando plan...[/bold]  "
                  f"fix=[cyan]{fix_branch}[/cyan]  release=[cyan]{release_branch}[/cyan]")

    try:
        plan = build_catchup_plan(
            fix_branch, release_branch, provider=ai_provider, repo_path=repo_root,
        )
    except Exception as e:
        display.show_error(f"Falló construir el plan: {e}")
        raise SystemExit(1)

    # Three modes:
    #   --apply           → skip everything visual, execute with default checkboxes.
    #   --no-tui          → print the console dashboard (3 tables) + suggest --apply.
    #   default           → launch the interactive TUI dashboard.
    if apply_plan:
        _show_catchup_plan(plan, verbose=verbose)
        if git.has_uncommitted_changes(repo_root):
            display.show_error("Hay cambios sin commitear. Commit o stash antes de --apply.")
            raise SystemExit(1)
        to_review = _apply_catchup_plan(plan, ai_provider, repo_root)
        _launch_catchup_review(to_review, plan, ai_provider, repo_root)
        return

    if no_tui:
        _show_catchup_plan(plan, verbose=verbose)
        console.print(
            "\n[dim]Modo consola. Pasa [bold]--apply[/bold] para ejecutar, "
            "o quita [bold]--no-tui[/bold] para usar el dashboard interactivo.[/dim]"
        )
        return

    # Interactive TUI
    from .catchup_tui import CatchupApp

    app = CatchupApp(plan)
    app.run()
    result = app.action_result

    if result == "cancel" or result == "pending":
        console.print("[dim]Cancelado. Nada se modificó.[/dim]")
        return

    # Re-render the final plan state (user may have toggled checkboxes)
    _show_catchup_plan(plan, verbose=verbose)

    if result == "dry_run":
        console.print(
            "\n[dim]Dry-run. Estas son las acciones que se ejecutarían con --apply.[/dim]"
        )
        return

    # result == "execute"
    if git.has_uncommitted_changes(repo_root):
        display.show_error("Hay cambios sin commitear. Commit o stash antes de ejecutar.")
        raise SystemExit(1)
    to_review = _apply_catchup_plan(plan, ai_provider, repo_root)
    _launch_catchup_review(to_review, plan, ai_provider, repo_root)


def _show_catchup_plan(plan, verbose: bool = False) -> None:
    """Render the plan to console using Rich panels and tables."""
    from rich.panel import Panel
    from rich.table import Table

    stats = plan.stats()
    header = (
        f"[bold]{plan.fix_branch}[/bold]  ←  [bold]{plan.release_branch}[/bold]\n"
        f"Divergencia: [bold]{plan.days_diverged}[/bold] días · "
        f"[bold]{len(plan.your_commits)}[/bold] commits tuyos · "
        f"[bold]{len(plan.their_commits)}[/bold] ajenos\n"
        f"Para revisión manual: [yellow]{stats['checked']}[/yellow] · "
        f"Auto-aprobadas: [green]{stats['unchecked']}[/green]/{stats['total']}"
    )
    console.print()
    console.print(Panel(header, title="gitresolve catchup", border_style="cyan"))

    if plan.fix_summary:
        console.print(Panel(plan.fix_summary, title="✍️  Tu fix", border_style="green"))
    if plan.release_summary:
        console.print(Panel(plan.release_summary, title="📦 Release", border_style="blue"))

    def _table(title: str, files: list, style: str) -> Table:
        t = Table(title=f"{title} ({len(files)})", show_header=False, title_style=style, expand=False)
        t.add_column("File", overflow="fold")
        if not files:
            t.add_row("[dim](ninguno)[/dim]")
        for f in files[:40]:
            # checked = manual review (yellow [x]); unchecked = auto (green [ ]).
            mark = "[yellow][x][/yellow]" if f.checked else "[green][ ][/green]"
            t.add_row(f"{mark} {f.path}")
        if len(files) > 40:
            t.add_row(f"[dim]... y {len(files) - 40} más[/dim]")
        return t

    console.print()
    console.print(_table("🟩 TUYAS", plan.yours, "green"))
    console.print()
    console.print(_table("🟦 EXTERNAS", plan.theirs, "blue"))
    console.print()
    console.print(_table("🟥/🟧 CALIENTES", plan.hot_zone(), "yellow"))

    if plan.warm:
        console.print("\n[bold yellow]🟧 Warm — IA puede auto-combinar (métodos distintos):[/bold yellow]")
        for f in plan.warm:
            console.print(f"  • [bold]{f.path}[/bold]")
            console.print(f"    [dim]{f.summary}[/dim]")
    if plan.hot:
        console.print("\n[bold red]🟥 Hot — revisión manual (mismo método):[/bold red]")
        for f in plan.hot:
            console.print(f"  • [bold]{f.path}[/bold]")
            console.print(f"    [dim]{f.summary}[/dim]")

    if verbose:
        console.print(f"\n[dim]merge-base SHA: {plan.merge_base_sha}[/dim]")


def _apply_catchup_plan(plan, ai_provider, repo_path: str) -> list:
    """Execute the plan under the inverted checkbox semantics.

    Semantics:
      - checked == False  → AUTO-APPLY the zone's default action (no review).
      - checked == True   → collect for MANUAL review in the traditional TUI.

    Auto-actions per zone:
      - yours  : no-op (your worktree version stays).
      - theirs : checkout the release version into the worktree + stage.
      - warm   : AI combines both sides + writes + stages.
      - hot    : AI best-effort combine + writes + stages (no real collision
                 detected, so we still try; the dev can re-mark if unsure).

    Returns the list of CatchupFile marked for manual review, so the caller can
    hand them to GitResolveApp.
    """
    from rich.progress import Progress, SpinnerColumn, TextColumn

    applied_yours = 0
    applied_theirs = 0
    applied_warm = 0
    applied_hot = 0
    # The review set is EXACTLY the files the user marked (checked=True). Nothing
    # else is ever injected here — see `unmerged` below for the auto files that
    # could not be applied, which are reported but NOT sent to the review TUI.
    to_review: list = [cf for cf in plan.all_files() if cf.checked]
    failed: list[tuple[str, str]] = []      # auto-apply errored (theirs checkout / AI)
    unmerged: list = []                     # unchecked but couldn't auto-merge (--no-ai)

    # yours unchecked → keep your version (no-op).
    applied_yours = sum(1 for cf in plan.yours if not cf.checked)

    # theirs unchecked → apply from release.
    theirs_auto = [cf for cf in plan.theirs if not cf.checked]
    if theirs_auto:
        with Progress(SpinnerColumn(), TextColumn("{task.description}"), console=console) as prog:
            task = prog.add_task("Aplicando archivos externos...", total=len(theirs_auto))
            for cf in theirs_auto:
                prog.update(task, description=f"Aplicando {cf.path}")
                ok, err = git.apply_file_from_branch(cf.path, plan.release_branch, repo_path)
                if ok:
                    applied_theirs += 1
                else:
                    failed.append((cf.path, err))
                prog.advance(task)

    # warm + hot unchecked → AI best-effort combine. checked ones are already in
    # to_review and are NOT auto-merged here.
    ai_auto = [cf for cf in plan.warm if not cf.checked]
    ai_auto += [cf for cf in plan.hot if not cf.checked]
    if ai_auto and ai_provider is None:
        # No AI available: these can't be auto-combined. They are NOT forced into
        # review (the user didn't select them) — reported instead, left as-is.
        unmerged.extend(ai_auto)
        ai_auto = []
    if ai_auto:
        with Progress(SpinnerColumn(), TextColumn("{task.description}"), console=console) as prog:
            task = prog.add_task("IA combinando archivos...", total=len(ai_auto))
            for cf in ai_auto:
                prog.update(task, description=f"IA: {cf.path}")
                ok, err = _ai_merge_warm_file(cf, ai_provider, repo_path)
                if ok:
                    if cf.zone == "hot":
                        applied_hot += 1
                    else:
                        applied_warm += 1
                else:
                    failed.append((cf.path, err))
                prog.advance(task)

    # Report
    console.print()
    console.print("[bold]Resumen de ejecución:[/bold]")
    console.print(f"  🟩 Tuyas mantenidas (no-op): [green]{applied_yours}[/green]")
    console.print(f"  🟦 Externas aplicadas:        [green]{applied_theirs}[/green]")
    console.print(f"  🟧 Warm combinadas por IA:    [green]{applied_warm}[/green]")
    console.print(f"  🟥 Hot auto-combinadas (IA):  [green]{applied_hot}[/green]")
    if to_review:
        console.print(f"  📝 Marcados para revisión:   [yellow]{len(to_review)}[/yellow]")
    if unmerged:
        console.print(
            f"  ⚠ Sin auto-combinar (--no-ai): [yellow]{len(unmerged)}[/yellow] "
            f"[dim]— quedaron en tu versión; márcalos para revisarlos o re-ejecuta sin --no-ai[/dim]"
        )
        for cf in unmerged:
            console.print(f"     • [dim]{cf.path}[/dim]  ({cf.zone})")
    if failed:
        console.print(
            f"  ❌ Fallaron al aplicar:       [red]{len(failed)}[/red] "
            f"[dim]— quedaron en tu versión; revísalos manualmente[/dim]"
        )
        for path, err in failed:
            console.print(f"     • [red]{path}[/red] — {err[:120]}")

    return to_review


class _NullProvider:
    """Stand-in provider used when catchup runs with --no-ai.

    Lets the traditional resolution TUI open for purely-manual review: the dev
    accepts/rejects incoming vs local changes by hand. Any AI-triggered action
    raises a clear message that the TUI catches and shows inline.
    """

    name = "sin-ia"
    last_input_tokens = 0
    last_output_tokens = 0

    def __init__(self) -> None:
        self.config: dict = {"model": "(IA desactivada)"}

    def resolve_conflict(self, messages):  # noqa: ARG002
        raise RuntimeError(
            "IA desactivada (--no-ai). Resuelve este archivo manualmente "
            "(o re-ejecuta sin --no-ai para sugerencias)."
        )

    def validate_config(self):
        return False, "IA desactivada (--no-ai)."


def _launch_catchup_review(to_review: list, plan, ai_provider, repo_path: str) -> None:
    """Open the traditional resolution TUI (GitResolveApp) for the marked files.

    Each marked CatchupFile is turned into an auto-merged ConflictFile where:
      - left/old  = your version   (your fix branch / current worktree)
      - right/new = their version  (the incoming release)
    GitResolveApp lazily derives the diff regions, so no conflict markers are
    needed. The dev steps file by file accepting/rejecting incoming changes.

    With --no-ai (ai_provider is None) the TUI still opens for manual review,
    backed by a _NullProvider — the AI suggestions are simply unavailable.
    """
    if not to_review:
        console.print("\n[green]✓ No quedaron archivos para revisión manual.[/green]")
        return

    from .models import ConflictFile, MergeContext, SessionContext

    conflict_files: list = []
    for cf in to_review:
        your = cf.your_content or git.get_file_at_revision(cf.path, plan.fix_branch, repo_path)
        their = cf.their_content or git.get_file_at_revision(cf.path, plan.release_branch, repo_path)
        conflict_files.append(
            ConflictFile(
                path=os.path.join(repo_path, cf.path),
                original_content=their,   # "new" / incoming release version
                hunks=[],
                is_auto_merged=True,
                base_content=your,         # "old" / your current version
            )
        )

    merge_ctx = MergeContext(
        operation="catchup",
        current_branch=plan.fix_branch,
        incoming_branch=plan.release_branch,
    )

    config = Config()
    if ai_provider is None:
        provider = _NullProvider()
        provider_name = provider.name
        console.print(
            f"\n[bold]Abriendo {len(conflict_files)} archivo(s) para revisión manual[/bold] "
            f"[dim](IA desactivada — resolución manual)[/dim]"
        )
    else:
        provider = ai_provider
        provider_name = getattr(ai_provider, "name", None) or config.provider_name
        console.print(
            f"\n[bold]Abriendo {len(conflict_files)} archivo(s) para revisión manual...[/bold]"
        )

    from .tui import GitResolveApp

    app = GitResolveApp(
        conflict_files=conflict_files,
        merge_ctx=merge_ctx,
        provider=provider,
        provider_name=provider_name,
        config=config,
        auto_stage=True,
        session_ctx=SessionContext(),
    )
    result = app.run()
    if result:
        console.print(f"\n{result}")


def _ai_merge_warm_file(cf, ai_provider, repo_path: str) -> tuple[bool, str]:
    """Send a warm file to the AI and write the merged result to the worktree."""
    from .prompt import build_warm_merge_prompt
    import os

    try:
        messages = build_warm_merge_prompt(
            file_path=cf.path,
            base_content=cf.base_content,
            your_content=cf.your_content,
            their_content=cf.their_content,
            your_methods=cf.your_methods,
            their_methods=cf.their_methods,
        )
        response = ai_provider.resolve_conflict(messages)
    except Exception as e:
        return False, f"IA falló: {e}"

    merged = ""
    if isinstance(response, dict):
        merged = response.get("codigo_mergeado") or response.get("resolved_code") or ""
    if not merged:
        return False, "respuesta IA sin codigo_mergeado"

    full_path = os.path.join(repo_path, cf.path)
    try:
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "w", encoding="utf-8") as fh:
            fh.write(merged)
    except OSError as e:
        return False, f"escritura falló: {e}"

    ok, err = git.stage_file(cf.path, repo_path), ""
    if not ok:
        return False, "git add falló"
    return True, ""


if __name__ == "__main__":
    main()
