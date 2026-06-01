"""Parse git merge conflict markers from files."""

from __future__ import annotations

from enum import Enum, auto

from .models import ConflictFile, ConflictHunk


class _State(Enum):
    NORMAL = auto()
    IN_OURS = auto()
    IN_BASE = auto()  # diff3 style ||||||| marker
    IN_THEIRS = auto()


def parse_conflict_file(file_path: str, context_lines: int = 10) -> ConflictFile:
    """Parse a file and extract all conflict hunks.

    Uses a line-by-line state machine to handle standard and diff3-style markers.
    """
    with open(file_path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()

    lines = content.splitlines(keepends=True)
    hunks: list[ConflictHunk] = []

    state = _State.NORMAL
    hunk_index = 0
    start_line = 0
    ours_label = ""
    theirs_label = ""
    ours_lines: list[str] = []
    theirs_lines: list[str] = []

    # Track where non-conflict regions are for context extraction
    normal_regions: list[tuple[int, int]] = []  # (start, end) line indices
    region_start = 0

    for i, line in enumerate(lines):
        stripped = line.rstrip("\n\r")

        if state == _State.NORMAL:
            if stripped.startswith("<<<<<<<"):
                # End current normal region
                if i > region_start:
                    normal_regions.append((region_start, i))

                state = _State.IN_OURS
                start_line = i
                ours_label = stripped[7:].strip()
                ours_lines = []
                theirs_lines = []

            # else: normal line, keep going

        elif state == _State.IN_OURS:
            if stripped.startswith("|||||||"):
                # diff3 base marker - skip base section
                state = _State.IN_BASE
            elif stripped.startswith("======="):
                state = _State.IN_THEIRS
            else:
                ours_lines.append(line)

        elif state == _State.IN_BASE:
            if stripped.startswith("======="):
                state = _State.IN_THEIRS
            # else: skip base lines

        elif state == _State.IN_THEIRS:
            if stripped.startswith(">>>>>>>"):
                theirs_label = stripped[7:].strip()
                end_line = i

                # Extract context
                ctx_before = _extract_context_before(
                    lines, normal_regions, start_line, context_lines
                )
                ctx_after = _extract_context_after(
                    lines, i, context_lines
                )

                hunks.append(
                    ConflictHunk(
                        file_path=file_path,
                        index=hunk_index,
                        ours_label=ours_label,
                        theirs_label=theirs_label,
                        ours_content="".join(ours_lines),
                        theirs_content="".join(theirs_lines),
                        context_before=ctx_before,
                        context_after=ctx_after,
                        start_line=start_line,
                        end_line=end_line,
                    )
                )
                hunk_index += 1
                state = _State.NORMAL
                region_start = i + 1
            else:
                theirs_lines.append(line)

    return ConflictFile(path=file_path, original_content=content, hunks=hunks)


def _extract_context_before(
    lines: list[str],
    normal_regions: list[tuple[int, int]],
    conflict_start: int,
    n: int,
) -> str:
    """Get up to n lines of non-conflict content before a conflict."""
    # Gather lines from normal regions that precede this conflict
    available: list[str] = []
    for start, end in normal_regions:
        if end <= conflict_start:
            available.extend(lines[start:end])

    return "".join(available[-n:])


def _extract_context_after(
    lines: list[str],
    conflict_end: int,
    n: int,
) -> str:
    """Get up to n lines of non-conflict content after a conflict."""
    result: list[str] = []
    count = 0
    for i in range(conflict_end + 1, len(lines)):
        stripped = lines[i].rstrip("\n\r")
        if stripped.startswith("<<<<<<<"):
            break
        result.append(lines[i])
        count += 1
        if count >= n:
            break
    return "".join(result)


def has_conflict_markers(file_path: str) -> bool:
    """Quick check if a file contains merge conflict markers."""
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("<<<<<<<"):
                    return True
    except (OSError, UnicodeDecodeError):
        pass
    return False
