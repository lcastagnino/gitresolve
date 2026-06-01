"""Core resolver: orchestrates parsing, AI calls, and file updates.

Used for non-TUI modes (batch, dry-run, basic interactive).
"""

from __future__ import annotations

import os
import subprocess
import tempfile

from . import display
from .config import Config
from .models import Analysis, ConflictFile, ConflictHunk, MergeContext, Resolution, SessionContext
from .parser import parse_conflict_file
from .prompt import build_resolution_prompt
from .providers import AIProvider, get_provider
from . import git


class Resolver:
    """Orchestrates conflict resolution for one or more files."""

    def __init__(
        self,
        config: Config,
        provider_override: str | None = None,
        model_override: str | None = None,
        session_ctx: SessionContext | None = None,
    ) -> None:
        self.config = config
        provider_name = provider_override or config.provider_name
        provider_config = config.provider_config(provider_name)
        if model_override:
            provider_config["model"] = model_override
        self.provider = get_provider(provider_name, provider_config)
        self.provider_name = provider_name
        self.model_name = provider_config.get("model", "unknown")
        self.session_ctx = session_ctx or SessionContext()

    def resolve_all(
        self,
        files: list[str] | None = None,
        batch: bool = False,
        dry_run: bool = False,
        auto_stage: bool = False,
        context_lines: int | None = None,
        merge_ctx: MergeContext | None = None,
    ) -> dict[str, dict[str, int]]:
        ctx_lines = context_lines or self.config.context_lines
        repo_root = git.get_repo_root()
        if merge_ctx is None:
            merge_ctx = git.get_merge_context()

        if files:
            conflict_paths = files
        else:
            conflict_paths = git.get_conflicted_files()

        if not conflict_paths:
            display.show_warning("No se encontraron archivos con conflictos de merge.")
            return {}

        text_paths = []
        for fp in conflict_paths:
            full = os.path.join(repo_root, fp)
            if git.is_binary_file(fp, repo_root):
                display.show_warning(f"Saltando archivo binario: {fp}")
            elif not os.path.exists(full):
                display.show_warning(f"Archivo no encontrado: {fp}")
            else:
                text_paths.append(fp)

        if not text_paths:
            display.show_warning("No hay archivos de texto con conflictos.")
            return {}

        conflict_files: list[ConflictFile] = []
        for fp in text_paths:
            full = os.path.join(repo_root, fp)
            cf = parse_conflict_file(full, context_lines=ctx_lines)
            if cf.hunks:
                conflict_files.append(cf)

        if not conflict_files:
            display.show_warning("No se encontraron marcadores de conflicto.")
            return {}

        valid, err = self.provider.validate_config()
        if not valid:
            display.show_error(err)
            return {}

        display.show_header(conflict_files, self.provider_name, self.model_name)
        if merge_ctx.current_branch or merge_ctx.incoming_branch:
            display.show_merge_context(merge_ctx)

        results: dict[str, dict[str, int]] = {}
        quit_requested = False

        for file_idx, cf in enumerate(conflict_files, 1):
            if quit_requested:
                results[cf.path] = {"resolved": 0, "skipped": len(cf.hunks), "total": len(cf.hunks)}
                continue

            # Read full file for context
            try:
                with open(cf.path, "r", encoding="utf-8", errors="replace") as f:
                    full_content = f.read()
            except OSError:
                full_content = cf.original_content

            resolved_count = 0
            skipped_count = 0
            resolutions: dict[int, str] = {}

            for hunk_idx, hunk in enumerate(cf.hunks, 1):
                if quit_requested:
                    skipped_count += 1
                    continue

                display.show_conflict(hunk, file_idx, len(conflict_files), hunk_idx, len(cf.hunks))

                resolution = self._get_ai_resolution(hunk, full_content, merge_ctx)
                if resolution is None:
                    display.show_error("No se pudo obtener resolución de la IA.")
                    skipped_count += 1
                    continue

                display.show_resolution(resolution)

                if dry_run:
                    display.console.print("[dim]  (dry-run: no se aplica)[/dim]")
                    resolved_count += 1
                    continue

                if batch:
                    resolutions[hunk.index] = resolution.resolved_content
                    resolved_count += 1
                    display.console.print("[green]  Auto-aceptado (modo batch)[/green]")
                    continue

                action = display.prompt_action()

                if action == "accept":
                    resolutions[hunk.index] = resolution.resolved_content
                    resolved_count += 1
                elif action == "ours":
                    resolutions[hunk.index] = hunk.ours_content
                    resolved_count += 1
                elif action == "theirs":
                    resolutions[hunk.index] = hunk.theirs_content
                    resolved_count += 1
                elif action == "edit":
                    edited = self._manual_edit(resolution.resolved_content)
                    if edited is not None:
                        resolutions[hunk.index] = edited
                        resolved_count += 1
                    else:
                        skipped_count += 1
                elif action == "skip":
                    skipped_count += 1
                elif action == "quit":
                    quit_requested = True
                    skipped_count += 1

            if resolutions and not dry_run:
                new_content = self._apply_resolutions(cf, resolutions)
                with open(cf.path, "w", encoding="utf-8") as f:
                    f.write(new_content)

                if auto_stage or self.config.auto_stage:
                    rel_path = os.path.relpath(cf.path, repo_root)
                    git.stage_file(rel_path, repo_root)
                    display.console.print(f"  [green]Staged: {rel_path}[/green]")

            display.show_file_complete(cf.path, resolved_count, skipped_count, len(cf.hunks))
            results[cf.path] = {
                "resolved": resolved_count,
                "skipped": skipped_count,
                "total": len(cf.hunks),
            }

        display.show_summary(results)
        return results

    def _get_ai_resolution(
        self, hunk: ConflictHunk, full_content: str, merge_ctx: MergeContext | None = None
    ) -> Resolution | None:
        messages = build_resolution_prompt(hunk, full_content, merge_ctx, self.session_ctx)
        try:
            with display.console.status("[bold blue]Analizando con IA...[/bold blue]"):
                result = self.provider.resolve_conflict(messages)

            analysis = Analysis(
                ours_intent=result.get("intencion_actual", result.get("ours_intent", "")),
                theirs_intent=result.get("intencion_entrante", result.get("theirs_intent", "")),
                conflict_reason=result.get("razon_conflicto", result.get("conflict_reason", "")),
                risk_areas=result.get("riesgos", result.get("risk_areas", [])),
                recommendation=result.get("recomendacion", result.get("recommendation", "combinar")),
            )

            resolved_code = result.get("codigo_mergeado", result.get("resolved_code", ""))

            resolution = Resolution(
                hunk=hunk,
                resolved_content=resolved_code,
                explanation=result.get("explicacion", result.get("explanation", "")),
                confidence=result.get("confianza", result.get("confidence", "media")),
                analysis=analysis,
            )

            # Update session context
            summary = result.get("resumen_cambio", "")
            if summary:
                self.session_ctx.add_resolution(hunk.file_path, summary)

            return resolution
        except Exception as e:
            display.show_error(f"Error del proveedor de IA: {e}")
            return None

    def _apply_resolutions(self, conflict_file: ConflictFile, resolutions: dict[int, str]) -> str:
        lines = conflict_file.original_content.splitlines(keepends=True)
        sorted_hunks = sorted(conflict_file.hunks, key=lambda h: h.start_line, reverse=True)
        for hunk in sorted_hunks:
            if hunk.index not in resolutions:
                continue
            resolved = resolutions[hunk.index]
            if resolved and not resolved.endswith("\n"):
                resolved += "\n"
            resolved_lines = resolved.splitlines(keepends=True)
            lines[hunk.start_line : hunk.end_line + 1] = resolved_lines
        return "".join(lines)

    def _manual_edit(self, initial_content: str) -> str | None:
        editor = self.config.get("general", "editor") or os.environ.get("EDITOR", "vim")
        try:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".tmp", delete=False, encoding="utf-8") as f:
                f.write(initial_content)
                tmp_path = f.name
            subprocess.run([editor, tmp_path], check=True)
            with open(tmp_path, "r", encoding="utf-8") as f:
                edited = f.read()
            os.unlink(tmp_path)
            return edited
        except (subprocess.CalledProcessError, OSError) as e:
            display.show_error(f"Error del editor: {e}")
            return None
