"""Data models for gitresolve."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

ZoneType = Literal["yours", "theirs", "warm", "hot"]


@dataclass
class ConflictHunk:
    """A single conflict region within a file."""

    file_path: str
    index: int
    ours_label: str
    theirs_label: str
    ours_content: str
    theirs_content: str
    context_before: str
    context_after: str
    start_line: int
    end_line: int


@dataclass
class Analysis:
    """AI-produced semantic analysis of a conflict."""

    ours_intent: str
    theirs_intent: str
    conflict_reason: str
    risk_areas: list[str]
    recommendation: str  # "combinar", "preferir_actual", "preferir_entrante", "manual"


@dataclass
class Resolution:
    """AI-produced resolution for one ConflictHunk."""

    hunk: ConflictHunk
    resolved_content: str
    explanation: str
    confidence: str  # "alta", "media", "baja"
    analysis: Analysis | None = None
    merged_method: str = ""
    tokens_used: int = 0  # tokens consumed for this resolution


@dataclass
class TokenUsage:
    """Track accumulated token usage across the session."""

    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens

    def add(self, input_t: int, output_t: int) -> None:
        self.input_tokens += input_t
        self.output_tokens += output_t

    def display(self) -> str:
        total = self.total
        if total >= 1_000_000:
            return f"{total / 1_000_000:.1f}M"
        if total >= 1_000:
            return f"{total / 1_000:.1f}K"
        return str(total)


@dataclass
class ConflictFile:
    """All conflicts in a single file (or an auto-merged file with no conflicts)."""

    path: str
    original_content: str
    hunks: list[ConflictHunk] = field(default_factory=list)
    is_auto_merged: bool = False  # True if git auto-merged without conflicts
    base_content: str = ""  # Base (HEAD) content, for auto-merged files


@dataclass
class MergeContext:
    """Information about the current merge/rebase operation."""

    operation: str = "merge"
    current_branch: str = ""
    incoming_branch: str = ""
    incoming_description: str = ""


@dataclass
class SessionContext:
    """Accumulated AI context across all files in a merge session.

    This prevents the AI from treating each conflict as an isolated island.
    It accumulates knowledge about:
    - What the feature branch is doing overall
    - What has been resolved so far and how
    - Patterns and naming conventions seen
    """

    feature_summary: str = ""  # AI-generated summary of what the feature branch does
    resolved_files: list[dict[str, str]] = field(default_factory=list)
    # Each entry: {"file": path, "summary": what was resolved and how}

    all_changed_files: list[str] = field(default_factory=list)
    # All files that differ between the two branches (not just conflicted)

    incoming_commits: list[str] = field(default_factory=list)
    # Commit messages from the incoming branch

    def add_resolution(self, file_path: str, summary: str) -> None:
        self.resolved_files.append({"file": file_path, "summary": summary})

    def build_context_block(self) -> str:
        """Build a compact text block with session context (token-optimized)."""
        parts: list[str] = []

        # Prefer summary (1 block) over raw commits (many lines)
        if self.feature_summary:
            parts.append(f"FEATURE: {self.feature_summary[:300]}")
        elif self.incoming_commits:
            # Just first 5 commits, max
            parts.append("COMMITS: " + " | ".join(self.incoming_commits[:5]))

        # Only last 5 resolutions to keep consistency
        if self.resolved_files:
            parts.append("RESUELTOS:")
            for r in self.resolved_files[-5:]:
                parts.append(f"  - {Path(r['file']).name}: {r['summary'][:100]}")

        return "\n".join(parts) if parts else ""


@dataclass
class MethodInfo:
    """Metadata about a single method/function/class extracted from a file."""

    name: str
    start_line: int   # 1-based
    end_line: int     # 1-based, inclusive
    body: str         # full method text including the def/declaration line
    signature: str = ""  # e.g. "authenticate(user, password)" — name + params
    params: str = ""     # e.g. "user, password"


@dataclass
class MethodCategorization:
    """How a side (your fix or release) changed methods vs the merge-base.

    A method that ended up unchanged on one side simply doesn't appear here.
    Renames detected by body similarity are recorded in `renamed` and excluded
    from `added`/`deleted` so each method is counted once.
    """

    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    renamed: list[tuple[str, str]] = field(default_factory=list)
    # (old_name, new_name)
    sig_changed: list[tuple[str, str, str]] = field(default_factory=list)
    # (name, old_signature, new_signature)

    def touched_names(self) -> set[str]:
        """Every name this side touched in any way (for legacy compatibility)."""
        names: set[str] = set(self.added) | set(self.modified)
        for old, new in self.renamed:
            names.add(old)
            names.add(new)
        for name, _, _ in self.sig_changed:
            names.add(name)
        return names

    def is_empty(self) -> bool:
        return not (
            self.added or self.modified or self.deleted
            or self.renamed or self.sig_changed
        )


@dataclass
class CatchupFile:
    """One file classified by `gitresolve catchup` into a zone.

    Zones:
      yours  - changed only in your fix branch
      theirs - changed only in the release branch (safe to auto-accept)
      warm   - both sides touched the file but DIFFERENT methods
      hot    - both sides touched the SAME method (requires manual review)
    """

    path: str
    zone: ZoneType
    # New semantics: checked = "I want to review this in the TUI".
    # Unchecked = "auto-apply the zone's default action".
    # Defaults are set per-zone in catchup._build_*: hot/binary start checked
    # (require manual review), everything else starts unchecked (auto-approve).
    checked: bool = False

    # Legacy fields kept for prompt builders that already use them
    your_methods: set[str] = field(default_factory=set)
    their_methods: set[str] = field(default_factory=set)

    # Granular categorization (filled when zone is warm/hot)
    your_categorization: MethodCategorization = field(default_factory=MethodCategorization)
    their_categorization: MethodCategorization = field(default_factory=MethodCategorization)

    # Collision buckets — what actually justifies sending this file to manual review
    collisions_modified: list[str] = field(default_factory=list)
    # both sides modified the same existing method
    collisions_added: list[str] = field(default_factory=list)
    # both sides created a NEW method with the same name (different impls)
    collisions_rename: list[tuple[str, str, str]] = field(default_factory=list)
    # (old_name, new_name, who_renamed_who_modified) — rename on one side, modify on the other
    collisions_sig: list[str] = field(default_factory=list)
    # both sides changed the signature of the same method

    summary: str = ""
    your_content: str = ""  # content at fix branch HEAD
    their_content: str = ""  # content at release branch HEAD
    base_content: str = ""  # content at merge-base
    lines_added: int = 0
    lines_removed: int = 0
    is_binary: bool = False

    def has_any_collision(self) -> bool:
        return bool(
            self.collisions_modified or self.collisions_added
            or self.collisions_rename or self.collisions_sig
        )


@dataclass
class CatchupPlan:
    """The full plan computed by `gitresolve catchup`."""

    fix_branch: str
    release_branch: str
    merge_base_sha: str
    yours: list[CatchupFile] = field(default_factory=list)
    theirs: list[CatchupFile] = field(default_factory=list)
    warm: list[CatchupFile] = field(default_factory=list)
    hot: list[CatchupFile] = field(default_factory=list)
    fix_summary: str = ""  # AI summary of what your fix does
    release_summary: str = ""  # AI summary of what release did
    days_diverged: int = 0
    your_commits: list[str] = field(default_factory=list)
    their_commits: list[str] = field(default_factory=list)

    def all_files(self) -> list[CatchupFile]:
        return self.yours + self.theirs + self.warm + self.hot

    def hot_zone(self) -> list[CatchupFile]:
        """warm + hot combined — shown together in the 3rd dashboard column."""
        return self.warm + self.hot

    def stats(self) -> dict[str, int]:
        all_f = self.all_files()
        return {
            "yours": len(self.yours),
            "theirs": len(self.theirs),
            "warm": len(self.warm),
            "hot": len(self.hot),
            "total": len(all_f),
            "checked": sum(1 for f in all_f if f.checked),
            "unchecked": sum(1 for f in all_f if not f.checked),
        }

    def find_file(self, path: str) -> CatchupFile | None:
        for f in self.all_files():
            if f.path == path:
                return f
        return None
