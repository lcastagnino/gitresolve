"""Build a CatchupPlan from a fix branch and its release branch.

Three-zone classification:
  yours  - files changed only in your fix branch
  theirs - files changed only in the release branch
  hot    - files changed in BOTH branches

The hot zone is then sub-classified by method:
  warm  - intersection set of touched methods is empty → auto-merge candidate
  hot   - same method touched on both sides → manual review

AI calls are optional: if no provider is passed, the plan still computes
correctly (zones and sub-classification), summaries are left empty.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from . import git, method_extractor, prompt
from .models import CatchupFile, CatchupPlan
from .providers.base import AIProvider


# Conventional pattern: "fix_<n>_release_<tag>" or "fix/<release-tag>" etc.
# Used by the CLI to auto-detect the release branch from the current branch.
_FIX_BRANCH_PATTERNS = [
    re.compile(r"^(?:fix|hotfix|bug|bugfix)[_\-/].*?(?:_|-|/)(release[_\-/].+)$"),
    re.compile(r"^(?:fix|hotfix|bug|bugfix)[_\-/](release[_\-/].+)$"),
    re.compile(r"^(?:feature|feat)[_\-/].*?(?:_|-|/)(release[_\-/].+)$"),
]


def infer_release_branch(fix_branch: str) -> str | None:
    """Try to deduce the release branch name from the fix branch name.

    Examples:
      fix_01_release_23_01_26   -> release_23_01_26
      hotfix-release-2024-Q1    -> release-2024-Q1
      fix/release/v3.0          -> release/v3.0

    Returns None if no pattern matches.
    """
    for pat in _FIX_BRANCH_PATTERNS:
        m = pat.match(fix_branch)
        if m:
            return m.group(1)
    return None


def build_catchup_plan(
    fix_branch: str,
    release_branch: str,
    provider: AIProvider | None = None,
    repo_path: str = ".",
) -> CatchupPlan:
    """Compute the full catchup plan.

    Pure except for: git subprocess calls and (optional) AI calls.
    Raises RuntimeError if the merge-base cannot be computed.
    """
    merge_base = git.get_merge_base(fix_branch, release_branch, repo_path)
    if not merge_base:
        raise RuntimeError(
            f"No se pudo calcular merge-base entre '{fix_branch}' y '{release_branch}'"
        )

    yours_set = set(git.get_changed_files_between(merge_base, fix_branch, repo_path))
    theirs_set = set(git.get_changed_files_between(merge_base, release_branch, repo_path))

    only_yours = yours_set - theirs_set
    only_theirs = theirs_set - yours_set
    both = yours_set & theirs_set

    plan = CatchupPlan(
        fix_branch=fix_branch,
        release_branch=release_branch,
        merge_base_sha=merge_base[:10],
        days_diverged=git.get_days_since_commit(merge_base, repo_path),
        your_commits=git.get_commits_between(merge_base, fix_branch, repo_path),
        their_commits=git.get_commits_between(merge_base, release_branch, repo_path),
    )

    for path in sorted(only_yours):
        plan.yours.append(_build_simple_file(path, "yours", merge_base, fix_branch, repo_path))

    for path in sorted(only_theirs):
        plan.theirs.append(_build_simple_file(path, "theirs", merge_base, release_branch, repo_path))

    for path in sorted(both):
        cf = _build_hot_file(path, merge_base, fix_branch, release_branch, repo_path)
        if cf.zone == "warm":
            plan.warm.append(cf)
        else:
            plan.hot.append(cf)

    if provider is not None:
        _generate_summaries(plan, provider, only_yours, only_theirs)

    return plan


def _build_simple_file(
    path: str,
    zone: str,
    merge_base: str,
    side_branch: str,
    repo_path: str,
) -> CatchupFile:
    added, removed = git.get_diff_stat_for_file(merge_base, side_branch, path, repo_path)
    side_label = "tu rama" if zone == "yours" else "release"
    return CatchupFile(
        path=path,
        zone=zone,  # type: ignore[arg-type]
        # Unchecked = auto-approve. Mark to send to manual review.
        checked=False,
        summary=_short_summary(added, removed, side_label),
        lines_added=added,
        lines_removed=removed,
        is_binary=git.is_binary_file(path, repo_path),
    )


def _build_hot_file(
    path: str,
    merge_base: str,
    fix_branch: str,
    release_branch: str,
    repo_path: str,
) -> CatchupFile:
    """Sub-classify a file in the intersection into 'warm' or 'hot'.

    Uses full method categorization (added/modified/deleted/renamed/sig_changed)
    on both sides plus collision detection to make the warm/hot decision.
    """
    is_bin = git.is_binary_file(path, repo_path)
    if is_bin:
        # Binaries can't be auto-merged → always go to manual review.
        return CatchupFile(
            path=path, zone="hot", checked=True, is_binary=True,
            summary="binario · revisión manual obligatoria",
        )

    base_content = git.get_file_at_revision(path, merge_base, repo_path)
    your_content = git.get_file_at_revision(path, fix_branch, repo_path)
    their_content = git.get_file_at_revision(path, release_branch, repo_path)

    base_methods = method_extractor.extract_all_methods(base_content, path)
    your_methods_map = method_extractor.extract_all_methods(your_content, path)
    their_methods_map = method_extractor.extract_all_methods(their_content, path)

    your_cat = method_extractor.categorize_methods(base_methods, your_methods_map)
    their_cat = method_extractor.categorize_methods(base_methods, their_methods_map)
    collisions = method_extractor.detect_collisions(your_cat, their_cat)

    your_touched_any = not your_cat.is_empty()
    their_touched_any = not their_cat.is_empty()

    has_collision = bool(
        collisions["modified"] or collisions["added"]
        or collisions["sig"] or collisions["rename"]
    )

    # Decision tree (semantics: checked=True means "send to manual TUI"):
    #   - any collision    → hot, checked=True (manual review)
    #   - neither side touched a method (config/top-level edit) → hot, checked=True
    #   - both touched methods, no collision → warm, checked=False (auto via IA)
    if has_collision:
        zone = "hot"
        checked = True
        summary = _build_collision_summary(collisions)
    elif not your_touched_any or not their_touched_any:
        zone = "hot"
        checked = True
        summary = "cambios fuera de métodos · revisión manual"
    else:
        zone = "warm"
        checked = False
        summary = _build_warm_summary(your_cat, their_cat)

    added, removed = git.get_diff_stat_for_file(merge_base, release_branch, path, repo_path)

    # Legacy sets — flat union of every name each side touched. Some prompt
    # builders still consume them, so we keep them in sync with the rich data.
    your_legacy = your_cat.touched_names()
    their_legacy = their_cat.touched_names()

    return CatchupFile(
        path=path,
        zone=zone,  # type: ignore[arg-type]
        checked=checked,
        your_methods=your_legacy,
        their_methods=their_legacy,
        your_categorization=your_cat,
        their_categorization=their_cat,
        collisions_modified=collisions["modified"],
        collisions_added=collisions["added"],
        collisions_rename=collisions["rename"],
        collisions_sig=collisions["sig"],
        summary=summary,
        your_content=your_content,
        their_content=their_content,
        base_content=base_content,
        lines_added=added,
        lines_removed=removed,
    )


def _build_collision_summary(collisions: dict[str, list]) -> str:
    parts: list[str] = []
    if collisions["modified"]:
        parts.append(f"modifican: {', '.join(collisions['modified'])}")
    if collisions["added"]:
        parts.append(f"crean ambos: {', '.join(collisions['added'])}")
    if collisions["sig"]:
        parts.append(f"cambian firma: {', '.join(collisions['sig'])}")
    if collisions["rename"]:
        names = ", ".join(f"{old}→{new}" for old, new, _ in collisions["rename"])
        parts.append(f"rename+modify: {names}")
    return "colisión · " + " · ".join(parts) if parts else "colisión"


def _build_warm_summary(your_cat, their_cat) -> str:
    """One-line summary when there's no collision (warm zone)."""
    def _side(cat) -> str:
        bits = []
        if cat.modified:
            bits.append(f"mod {', '.join(cat.modified)}")
        if cat.added:
            bits.append(f"add {', '.join(cat.added)}")
        if cat.renamed:
            bits.append(f"rename {', '.join(f'{o}→{n}' for o, n in cat.renamed)}")
        if cat.deleted:
            bits.append(f"del {', '.join(cat.deleted)}")
        if cat.sig_changed:
            bits.append(f"sig {', '.join(n for n, _, _ in cat.sig_changed)}")
        return " · ".join(bits) or "(sin cambios)"

    return f"tú: {_side(your_cat)[:60]} · release: {_side(their_cat)[:60]}"


def _short_summary(added: int, removed: int, side: str) -> str:
    if added == 0 and removed == 0:
        return f"sin cambios netos de líneas en {side}"
    return f"+{added} −{removed} en {side}"


def _generate_summaries(
    plan: CatchupPlan,
    provider: AIProvider,
    yours_files: set[str],
    theirs_files: set[str],
) -> None:
    """Generate fix_summary and release_summary in parallel.

    Failures are swallowed (the plan still works without summaries).
    """
    fix_messages = prompt.build_fix_purpose_prompt(
        plan.fix_branch, plan.your_commits, sorted(yours_files),
    )
    rel_messages = prompt.build_release_delta_prompt(
        plan.release_branch, plan.days_diverged, plan.their_commits, sorted(theirs_files),
    )

    def _call_fix() -> str:
        try:
            res = provider.resolve_conflict(fix_messages)
            return _extract_summary_text(res)
        except Exception as e:
            return f"(no se pudo generar resumen: {e})"

    def _call_rel() -> str:
        try:
            res = provider.resolve_conflict(rel_messages)
            return _extract_release_summary(res)
        except Exception as e:
            return f"(no se pudo generar resumen: {e})"

    with ThreadPoolExecutor(max_workers=2) as ex:
        fix_fut = ex.submit(_call_fix)
        rel_fut = ex.submit(_call_rel)
        plan.fix_summary = fix_fut.result()
        plan.release_summary = rel_fut.result()


def _extract_summary_text(res: dict) -> str:
    """Pull the 'resumen' field out of a parsed JSON response."""
    if not isinstance(res, dict):
        return str(res)
    for key in ("resumen", "summary"):
        if key in res and isinstance(res[key], str):
            return res[key].strip()
    return ""


def _extract_release_summary(res: dict) -> str:
    """Format the release delta JSON into a multi-line bullet list."""
    if not isinstance(res, dict):
        return str(res)
    temas = res.get("temas") or res.get("themes") or []
    lines: list[str] = []
    if isinstance(temas, list):
        for t in temas:
            if isinstance(t, dict):
                title = t.get("titulo") or t.get("title") or ""
                count = t.get("archivos_aprox") or t.get("files_approx") or ""
                if title and count:
                    lines.append(f"• {title} ({count} archivos)")
                elif title:
                    lines.append(f"• {title}")
    extra = res.get("resumen") or res.get("summary") or ""
    if extra and not lines:
        return extra.strip()
    if extra:
        lines.append("")
        lines.append(extra.strip())
    return "\n".join(lines) if lines else ""
