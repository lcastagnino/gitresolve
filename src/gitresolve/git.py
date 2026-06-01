"""Git operations wrapper."""

from __future__ import annotations

import subprocess
from pathlib import Path

from .models import MergeContext


def is_git_repo(path: str = ".") -> bool:
    """Check if the given path is inside a git repository."""
    result = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=path, capture_output=True, text=True,
    )
    return result.returncode == 0


def get_repo_root(path: str = ".") -> str:
    """Get the root directory of the git repository."""
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError("Not inside a git repository")
    return result.stdout.strip()


def get_conflicted_files(path: str = ".") -> list[str]:
    """Get list of files with unresolved merge conflicts."""
    result = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=U"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []

    files = [f.strip() for f in result.stdout.strip().splitlines() if f.strip()]

    result2 = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=UU"],
        cwd=path, capture_output=True, text=True,
    )
    if result2.returncode == 0:
        for f in result2.stdout.strip().splitlines():
            f = f.strip()
            if f and f not in files:
                files.append(f)

    return files


def get_merge_context(path: str = ".") -> MergeContext:
    """Detect the current merge/rebase/cherry-pick operation and involved branches."""
    ctx = MergeContext()
    repo_root = get_repo_root(path)
    git_dir = Path(repo_root) / ".git"

    # Current branch (ours)
    result = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode == 0 and result.stdout.strip():
        ctx.current_branch = result.stdout.strip()
    else:
        # Detached HEAD — try to get a description
        result = subprocess.run(
            ["git", "describe", "--always", "HEAD"],
            cwd=path, capture_output=True, text=True,
        )
        if result.returncode == 0:
            ctx.current_branch = result.stdout.strip()

    # Detect merge
    merge_head_file = git_dir / "MERGE_HEAD"
    if merge_head_file.exists():
        ctx.operation = "merge"
        merge_sha = merge_head_file.read_text().strip()

        # Get branch name for MERGE_HEAD
        result = subprocess.run(
            ["git", "name-rev", "--name-only", "--no-undefined", merge_sha],
            cwd=path, capture_output=True, text=True,
        )
        if result.returncode == 0 and result.stdout.strip():
            branch_name = result.stdout.strip()
            # Clean up name-rev output (remove ~N suffixes, remotes/origin/ prefix)
            branch_name = branch_name.split("~")[0].split("^")[0]
            if branch_name.startswith("remotes/origin/"):
                branch_name = branch_name[len("remotes/origin/"):]
            ctx.incoming_branch = branch_name
        else:
            ctx.incoming_branch = merge_sha[:8]

        # Get commit message
        result = subprocess.run(
            ["git", "log", "--format=%s", "-1", merge_sha],
            cwd=path, capture_output=True, text=True,
        )
        if result.returncode == 0:
            ctx.incoming_description = result.stdout.strip()

        return ctx

    # Detect rebase
    rebase_merge = git_dir / "rebase-merge"
    rebase_apply = git_dir / "rebase-apply"
    if rebase_merge.exists():
        ctx.operation = "rebase"
        head_name = rebase_merge / "head-name"
        if head_name.exists():
            ref = head_name.read_text().strip()
            if ref.startswith("refs/heads/"):
                ctx.incoming_branch = ref[len("refs/heads/"):]
            else:
                ctx.incoming_branch = ref
        onto_file = rebase_merge / "onto"
        if onto_file.exists():
            onto_sha = onto_file.read_text().strip()
            result = subprocess.run(
                ["git", "name-rev", "--name-only", onto_sha],
                cwd=path, capture_output=True, text=True,
            )
            if result.returncode == 0:
                ctx.current_branch = result.stdout.strip().split("~")[0]
        return ctx

    if rebase_apply.exists():
        ctx.operation = "rebase"
        return ctx

    # Detect cherry-pick
    cherry_pick_head = git_dir / "CHERRY_PICK_HEAD"
    if cherry_pick_head.exists():
        ctx.operation = "cherry-pick"
        cp_sha = cherry_pick_head.read_text().strip()
        result = subprocess.run(
            ["git", "log", "--format=%s", "-1", cp_sha],
            cwd=path, capture_output=True, text=True,
        )
        if result.returncode == 0:
            ctx.incoming_description = result.stdout.strip()
            ctx.incoming_branch = f"cherry-pick ({cp_sha[:8]})"
        return ctx

    # Fallback: maybe conflicts left from an already-aborted operation
    # Try to detect from conflict markers themselves
    return ctx


def stage_file(file_path: str, repo_path: str = ".") -> bool:
    """Stage a resolved file with git add."""
    result = subprocess.run(
        ["git", "add", file_path],
        cwd=repo_path, capture_output=True, text=True,
    )
    return result.returncode == 0


def has_uncommitted_changes(path: str = ".") -> bool:
    """Check if the working tree has uncommitted changes."""
    result = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=path, capture_output=True, text=True,
    )
    return bool(result.stdout.strip())


def branch_exists(branch: str, path: str = ".") -> bool:
    """Check if a branch or ref exists."""
    result = subprocess.run(
        ["git", "rev-parse", "--verify", branch],
        cwd=path, capture_output=True, text=True,
    )
    return result.returncode == 0


def get_current_branch(path: str = ".") -> str:
    """Get the name of the current branch."""
    result = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    # Detached HEAD
    result = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=path, capture_output=True, text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else "HEAD"


def trial_merge(target_branch: str, path: str = ".") -> tuple[bool, str]:
    """Attempt a merge without committing.

    Runs `git merge --no-commit --no-ff <target_branch>`.

    Returns:
        (has_conflicts, message)
        - has_conflicts=True means merge produced conflicts to resolve
        - has_conflicts=False with empty message means clean merge (no conflicts)
        - has_conflicts=False with message means error (couldn't start merge)
    """
    result = subprocess.run(
        ["git", "merge", "--no-commit", "--no-ff", target_branch],
        cwd=path, capture_output=True, text=True,
    )

    combined = (result.stdout + "\n" + result.stderr).strip()

    if result.returncode == 0:
        # Clean merge, no conflicts
        return False, ""

    # Check if it's a conflict situation (return code 1 with CONFLICT in output)
    if "CONFLICT" in combined or "CONFLICTO" in combined:
        return True, combined

    # Some other error (branch doesn't exist, etc.)
    return False, f"Merge failed: {combined}"


def abort_merge(path: str = ".") -> bool:
    """Abort an in-progress merge."""
    result = subprocess.run(
        ["git", "merge", "--abort"],
        cwd=path, capture_output=True, text=True,
    )
    return result.returncode == 0


def commit_merge(message: str, path: str = ".") -> tuple[bool, str]:
    """Commit the current merge."""
    result = subprocess.run(
        ["git", "commit", "-m", message],
        cwd=path, capture_output=True, text=True,
    )
    combined = (result.stdout + "\n" + result.stderr).strip()
    return result.returncode == 0, combined


def get_branch_log(branch_a: str, branch_b: str, path: str = ".") -> list[str]:
    """Get commit messages that branch_b has but branch_a doesn't."""
    result = subprocess.run(
        ["git", "log", "--oneline", f"{branch_a}..{branch_b}"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.strip().splitlines() if line.strip()]


def fetch_all(path: str = ".") -> tuple[bool, str]:
    """Run git fetch --all --prune."""
    result = subprocess.run(
        ["git", "fetch", "--all", "--prune"],
        cwd=path, capture_output=True, text=True,
    )
    combined = (result.stdout + "\n" + result.stderr).strip()
    return result.returncode == 0, combined


def pull_branch(branch: str, path: str = ".") -> tuple[bool, str]:
    """Fast-forward pull a specific branch from its upstream.

    Uses `git fetch origin <branch>:<branch>` to update the local branch
    without needing to check it out. Works even if another branch is currently
    checked out (as long as branch isn't the current one).
    """
    upstream = get_branch_upstream(branch, path)
    if not upstream:
        return False, f"'{branch}' no tiene upstream"

    # Parse upstream to get remote and remote_branch
    # e.g., "origin/main" -> remote="origin", rbranch="main"
    if "/" in upstream:
        remote, rbranch = upstream.split("/", 1)
    else:
        return False, f"Upstream inesperado: {upstream}"

    current = get_current_branch(path)
    if current == branch:
        # Can't use fetch refspec, use regular pull
        result = subprocess.run(
            ["git", "pull", "--ff-only", remote, rbranch],
            cwd=path, capture_output=True, text=True,
        )
    else:
        # Use fetch with refspec to update the branch without checkout
        result = subprocess.run(
            ["git", "fetch", remote, f"{rbranch}:{branch}"],
            cwd=path, capture_output=True, text=True,
        )
    combined = (result.stdout + "\n" + result.stderr).strip()
    return result.returncode == 0, combined


def get_branch_upstream(branch: str, path: str = ".") -> str | None:
    """Get the upstream tracking branch (e.g., 'origin/main') for a local branch."""
    result = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", f"{branch}@{{upstream}}"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def get_branch_status_vs_remote(branch: str, path: str = ".") -> dict[str, int] | None:
    """Check how many commits ahead/behind the local branch is vs its upstream.

    Returns {"ahead": N, "behind": M} or None if no upstream exists.
    """
    upstream = get_branch_upstream(branch, path)
    if not upstream:
        return None

    # Commits in upstream but not in local (behind)
    result = subprocess.run(
        ["git", "rev-list", "--count", f"{branch}..{upstream}"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    behind = int(result.stdout.strip() or "0")

    # Commits in local but not in upstream (ahead)
    result = subprocess.run(
        ["git", "rev-list", "--count", f"{upstream}..{branch}"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    ahead = int(result.stdout.strip() or "0")

    return {"ahead": ahead, "behind": behind, "upstream": upstream}


def get_branch_last_commit(branch: str, path: str = ".") -> dict[str, str] | None:
    """Get the last commit info of a branch: sha, date, subject."""
    result = subprocess.run(
        ["git", "log", "-1", "--format=%h|%ci|%s", branch],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    parts = result.stdout.strip().split("|", 2)
    if len(parts) < 3:
        return None
    return {"sha": parts[0], "date": parts[1], "subject": parts[2]}


def get_files_changed_by_merge(path: str = ".") -> list[str]:
    """Get all files modified in the worktree by the in-progress merge.

    This includes both conflicted and auto-merged files.
    """
    result = subprocess.run(
        ["git", "diff", "--name-only", "HEAD"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []
    return [f.strip() for f in result.stdout.strip().splitlines() if f.strip()]


def get_file_at_revision(file_path: str, revision: str = "HEAD", repo_path: str = ".") -> str:
    """Get the contents of a file at a specific git revision.

    Handles non-UTF-8 files (e.g., Latin-1 encoded C# files with accented chars).
    """
    result = subprocess.run(
        ["git", "show", f"{revision}:{file_path}"],
        cwd=repo_path, capture_output=True,
    )
    if result.returncode != 0:
        return ""
    # Try UTF-8 first, fall back to latin-1, then replace errors
    raw = result.stdout
    for encoding in ("utf-8", "latin-1", "cp1252"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, ValueError):
            continue
    return raw.decode("utf-8", errors="replace")


def get_changed_files_between(branch_a: str, branch_b: str, path: str = ".") -> list[str]:
    """Get list of files that differ between two branches."""
    result = subprocess.run(
        ["git", "diff", "--name-only", f"{branch_a}...{branch_b}"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []
    return [f.strip() for f in result.stdout.strip().splitlines() if f.strip()]


def get_diff_between(branch_a: str, branch_b: str, path: str = ".") -> str:
    """Get the full diff between two branches (for AI context)."""
    result = subprocess.run(
        ["git", "diff", "--stat", f"{branch_a}...{branch_b}"],
        cwd=path, capture_output=True, text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def file_exists_at_revision(file_path: str, revision: str, repo_path: str = ".") -> bool:
    """Return True if `file_path` is tracked at `revision`. Distinguishes 'missing' from 'empty'."""
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{revision}:{file_path}"],
        cwd=repo_path, capture_output=True,
    )
    return result.returncode == 0


def get_diverging_files(branch_a: str, branch_b: str, path: str = ".") -> list[str]:
    """Return every file whose tree differs between two branch tips.

    Uses two-dot diff (`A..B`) so divergent histories surface differences from
    both sides, unlike the three-dot form used by `get_changed_files_between`.
    """
    result = subprocess.run(
        ["git", "diff", "--name-only", f"{branch_a}..{branch_b}"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []
    return [f.strip() for f in result.stdout.strip().splitlines() if f.strip()]


def get_branch_divergence(branch_a: str, branch_b: str, path: str = ".") -> dict[str, int] | None:
    """Return ahead/behind counts of branch_a vs branch_b (None on failure)."""
    result = subprocess.run(
        ["git", "rev-list", "--left-right", "--count", f"{branch_a}...{branch_b}"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    parts = result.stdout.strip().split()
    if len(parts) != 2:
        return None
    try:
        return {"ahead": int(parts[0]), "behind": int(parts[1])}
    except ValueError:
        return None


def get_rev_sha(revision: str, path: str = ".") -> str | None:
    """Return short SHA for a revision, or None on failure."""
    result = subprocess.run(
        ["git", "rev-parse", "--short", revision],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def is_binary_file(file_path: str, repo_path: str = ".") -> bool:
    """Check if a file is binary using git's detection."""
    result = subprocess.run(
        ["git", "diff", "--numstat", "--", file_path],
        cwd=repo_path, capture_output=True, text=True,
    )
    if result.returncode == 0 and result.stdout.strip():
        parts = result.stdout.strip().split("\t")
        if len(parts) >= 2 and parts[0] == "-" and parts[1] == "-":
            return True
    return False


def get_merge_base(branch_a: str, branch_b: str, path: str = ".") -> str | None:
    """Return the merge-base SHA between two branches, or None if it fails."""
    result = subprocess.run(
        ["git", "merge-base", branch_a, branch_b],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def get_hunks_between(
    rev_a: str, rev_b: str, file_path: str, repo_path: str = ".",
) -> list[tuple[int, int]]:
    """Return list of (start_line, end_line) hunk ranges in rev_b for file_path.

    Uses `git diff -U0` so output is just the changed lines (no context). Line
    numbers are 1-based and refer to rev_b (the "after" side of the diff).

    A hunk header looks like: `@@ -A,B +C,D @@`. We extract C and D and return
    (C, C + D - 1). If D is 0 (pure deletion), we still emit (C, C).
    """
    result = subprocess.run(
        ["git", "diff", "-U0", "--no-color", f"{rev_a}..{rev_b}", "--", file_path],
        cwd=repo_path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []

    hunks: list[tuple[int, int]] = []
    for line in result.stdout.splitlines():
        if not line.startswith("@@"):
            continue
        # Format: @@ -A[,B] +C[,D] @@ ...
        try:
            after = line.split("+", 1)[1].split(" ", 1)[0]
            if "," in after:
                start_s, length_s = after.split(",", 1)
                start = int(start_s)
                length = int(length_s)
            else:
                start = int(after)
                length = 1
            if length == 0:
                hunks.append((start, start))
            else:
                hunks.append((start, start + length - 1))
        except (ValueError, IndexError):
            continue
    return hunks


def apply_file_from_branch(
    file_path: str, branch: str, repo_path: str = ".",
) -> tuple[bool, str]:
    """Replace `file_path` in the worktree with its version from `branch` and stage it.

    Used by the catchup auto-accept path for files that only changed in the
    release branch (zone 'theirs'). Equivalent to:
        git checkout <branch> -- <file_path>
        git add <file_path>
    """
    co = subprocess.run(
        ["git", "checkout", branch, "--", file_path],
        cwd=repo_path, capture_output=True, text=True,
    )
    if co.returncode != 0:
        return False, (co.stdout + co.stderr).strip()

    add = subprocess.run(
        ["git", "add", "--", file_path],
        cwd=repo_path, capture_output=True, text=True,
    )
    if add.returncode != 0:
        return False, (add.stdout + add.stderr).strip()
    return True, ""


def remove_file_from_branch(
    file_path: str, repo_path: str = ".",
) -> tuple[bool, str]:
    """Stage a deletion of `file_path` (when the target branch deleted it)."""
    rm = subprocess.run(
        ["git", "rm", "-f", "--", file_path],
        cwd=repo_path, capture_output=True, text=True,
    )
    return rm.returncode == 0, (rm.stdout + rm.stderr).strip()


def get_commits_between(
    rev_a: str, rev_b: str, path: str = ".", max_commits: int = 200,
) -> list[str]:
    """Return commit subjects in `rev_b` that aren't in `rev_a` (oldest-first).

    Used to build the AI summary of "what your fix did" and "what release did".
    """
    result = subprocess.run(
        ["git", "log", "--reverse", "--no-merges", f"--max-count={max_commits}",
         "--format=%h %s", f"{rev_a}..{rev_b}"],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []
    return [ln.strip() for ln in result.stdout.splitlines() if ln.strip()]


def get_days_since_commit(sha: str, path: str = ".") -> int:
    """Return age in days of `sha`, or 0 on failure."""
    result = subprocess.run(
        ["git", "log", "-1", "--format=%ct", sha],
        cwd=path, capture_output=True, text=True,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return 0
    try:
        import time
        commit_ts = int(result.stdout.strip())
        now = int(time.time())
        return max(0, (now - commit_ts) // 86400)
    except (ValueError, OSError):
        return 0


def file_changed_between(
    rev_a: str, rev_b: str, file_path: str, repo_path: str = ".",
) -> bool:
    """Cheap check: does `file_path` differ between two revisions?"""
    result = subprocess.run(
        ["git", "diff", "--quiet", f"{rev_a}..{rev_b}", "--", file_path],
        cwd=repo_path, capture_output=True, text=True,
    )
    # quiet returns 0 if same, 1 if different
    return result.returncode == 1


def get_diff_stat_for_file(
    rev_a: str, rev_b: str, file_path: str, repo_path: str = ".",
) -> tuple[int, int]:
    """Return (lines_added, lines_removed) between two revisions for one file."""
    result = subprocess.run(
        ["git", "diff", "--numstat", f"{rev_a}..{rev_b}", "--", file_path],
        cwd=repo_path, capture_output=True, text=True,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return 0, 0
    parts = result.stdout.strip().split("\t")
    if len(parts) < 2:
        return 0, 0
    try:
        added = int(parts[0]) if parts[0] != "-" else 0
        removed = int(parts[1]) if parts[1] != "-" else 0
        return added, removed
    except ValueError:
        return 0, 0
