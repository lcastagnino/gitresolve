"""Identify which methods/functions are touched by a set of hunks, and
extract full metadata (body + signature) per method when we need to compare
the same method across three versions of a file (base / fix / release).

Used by `gitresolve catchup` to sub-classify the hot zone: if your fix and the
release branch both modify the same file but DIFFERENT methods, the file is
"warm" (auto-mergeable). If they hit the SAME method, it's "hot" (manual).
"""

from __future__ import annotations

import re
from pathlib import Path

from . import syntax_checker
from .models import MethodCategorization, MethodInfo


# tree-sitter node types that represent a method/function/class scope.
# Keyed by the display name returned by syntax_checker._get_language.
# Used by extract_methods_for_hunks: any of these is a valid "container" for a hunk.
_NODE_TYPES_BY_LANG: dict[str, set[str]] = {
    "Python": {
        "function_definition",
        "class_definition",
    },
    "JavaScript": {
        "function_declaration",
        "method_definition",
        "class_declaration",
        "function_expression",
    },
    "TypeScript": {
        "function_declaration",
        "method_definition",
        "class_declaration",
        "function_expression",
        "method_signature",
        "function_signature",
        "interface_declaration",
    },
    "C#": {
        "method_declaration",
        "constructor_declaration",
        "destructor_declaration",
        "property_declaration",
        "class_declaration",
        "struct_declaration",
        "interface_declaration",
    },
}

# Subset used by extract_all_methods: only "callable" definitions, no enclosing
# class/struct/interface — those would otherwise report as "modified" any time
# any inner method changed, drowning out the signal.
_METHOD_NODE_TYPES_BY_LANG: dict[str, set[str]] = {
    "Python": {
        "function_definition",
    },
    "JavaScript": {
        "function_declaration",
        "method_definition",
        "function_expression",
    },
    "TypeScript": {
        "function_declaration",
        "method_definition",
        "function_expression",
        "method_signature",
        "function_signature",
    },
    "C#": {
        "method_declaration",
        "constructor_declaration",
        "destructor_declaration",
        "property_declaration",
    },
}


def extract_methods_for_hunks(
    file_content: str,
    file_path: str,
    hunks: list[tuple[int, int]],
) -> set[str]:
    """Return method/function names that contain any of the given hunks.

    Hunks are 1-based (start_line, end_line) tuples. A hunk "touches" a method
    when their line ranges overlap. For nested definitions we return the
    innermost match (e.g. inner method, not enclosing class).

    Tries tree-sitter for C#, Python, JS, TS; falls back to a regex heuristic
    for other languages.
    """
    if not hunks or not file_content:
        return set()

    methods = _extract_with_tree_sitter(file_content, file_path, hunks)
    if methods is not None:
        return methods
    return _extract_with_heuristic(file_content, hunks)


def extract_all_methods(
    file_content: str,
    file_path: str,
) -> dict[str, MethodInfo]:
    """Return every method/function/class in the file, keyed by name.

    Includes the full body text and (when tree-sitter recognizes parameters)
    the signature, so callers can compare methods across versions to detect
    modifications, renames and signature changes.

    For files with overloaded methods (same name, different params — common in
    C#/Java), we synthesize the key as `name(params)` when a name collision
    would otherwise drop entries. The MethodInfo.name field always holds the
    bare name.
    """
    if not file_content:
        return {}

    methods = _extract_all_with_tree_sitter(file_content, file_path)
    if methods is not None:
        return methods
    return _extract_all_with_heuristic(file_content)


def _extract_with_tree_sitter(
    file_content: str,
    file_path: str,
    hunks: list[tuple[int, int]],
) -> set[str] | None:
    """Try tree-sitter. Returns None if the language isn't supported."""
    language, display_name = syntax_checker._get_language(file_path)
    if language is None:
        return None

    node_types = _NODE_TYPES_BY_LANG.get(display_name)
    if not node_types:
        return None

    try:
        from tree_sitter import Parser
        parser = Parser(language)
        source_bytes = file_content.encode("utf-8", errors="replace")
        tree = parser.parse(source_bytes)
    except Exception:
        return None

    spans: list[tuple[str, int, int]] = []
    _walk(tree.root_node, node_types, spans, source_bytes)
    return _match_hunks_to_spans(hunks, spans)


def _walk(
    node,
    target_types: set[str],
    out: list[tuple[str, int, int]],
    source_bytes: bytes,
) -> None:
    if node.type in target_types:
        name = _node_name(node, source_bytes)
        if name:
            # tree-sitter rows are 0-based; convert to 1-based
            out.append((name, node.start_point[0] + 1, node.end_point[0] + 1))
    for child in node.children:
        _walk(child, target_types, out, source_bytes)


def _extract_all_with_tree_sitter(
    file_content: str, file_path: str,
) -> dict[str, MethodInfo] | None:
    """Walk every method-like node and capture body + signature.

    Excludes class/struct/interface declarations — otherwise any change to an
    inner method would make the enclosing type appear as "modified" too.
    """
    language, display_name = syntax_checker._get_language(file_path)
    if language is None:
        return None

    node_types = _METHOD_NODE_TYPES_BY_LANG.get(display_name)
    if not node_types:
        return None

    try:
        from tree_sitter import Parser
        parser = Parser(language)
        source_bytes = file_content.encode("utf-8", errors="replace")
        tree = parser.parse(source_bytes)
    except Exception:
        return None

    methods: dict[str, MethodInfo] = {}
    _walk_full(tree.root_node, node_types, methods, source_bytes)
    return methods


def _walk_full(
    node,
    target_types: set[str],
    out: dict[str, MethodInfo],
    source_bytes: bytes,
) -> None:
    if node.type in target_types:
        info = _node_to_method_info(node, source_bytes)
        if info is not None:
            # Prefer the full signature as key for overloads; fall back to name
            key = info.signature if info.signature else info.name
            if key in out:
                # Two methods with same key — disambiguate with line number
                key = f"{key}@L{info.start_line}"
            out[key] = info
    for child in node.children:
        _walk_full(child, target_types, out, source_bytes)


def _node_to_method_info(node, source_bytes: bytes) -> MethodInfo | None:
    name = _node_name(node, source_bytes)
    if not name:
        return None
    body = source_bytes[node.start_byte:node.end_byte].decode(
        "utf-8", errors="replace"
    )
    params = _extract_params(node, source_bytes)
    signature = f"{name}({params})" if params is not None else name
    return MethodInfo(
        name=name,
        start_line=node.start_point[0] + 1,
        end_line=node.end_point[0] + 1,
        body=body,
        signature=signature,
        params=params or "",
    )


def _extract_params(node, source_bytes: bytes) -> str | None:
    """Try to extract the parameter list as a normalized string.

    Returns None for nodes without a parameters field (e.g. class declarations).
    Normalizes whitespace so that minor formatting changes don't look like
    signature changes.
    """
    # tree-sitter exposes "parameters" (Python, JS/TS) or "parameter_list" (C#)
    for field_name in ("parameters", "parameter_list"):
        try:
            params_node = node.child_by_field_name(field_name)
        except Exception:
            params_node = None
        if params_node is not None:
            text = source_bytes[params_node.start_byte:params_node.end_byte].decode(
                "utf-8", errors="replace"
            )
            # Strip outer parens if present, then collapse whitespace
            text = text.strip()
            if text.startswith("(") and text.endswith(")"):
                text = text[1:-1]
            return " ".join(text.split())
    return None


def _node_name(node, source_bytes: bytes) -> str | None:
    """Extract the textual name of a definition node."""
    try:
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            return source_bytes[name_node.start_byte:name_node.end_byte].decode(
                "utf-8", errors="replace"
            )
    except Exception:
        pass
    for child in node.children:
        if child.type in ("identifier", "type_identifier", "property_identifier"):
            return source_bytes[child.start_byte:child.end_byte].decode(
                "utf-8", errors="replace"
            )
    return None


# Patterns for the heuristic fallback. Order matters: more specific first.
_HEURISTIC_PATTERNS = [
    # C#/Java method:  "public static async Task<int> Foo(int x)"
    re.compile(
        r"^\s*(?:public|private|protected|internal|static|virtual|override|"
        r"async|abstract|sealed|new|partial)[\w<>\[\],\s\?]*?\s+(\w+)\s*\("
    ),
    re.compile(r"^\s*(?:async\s+)?def\s+(\w+)"),                # Python
    re.compile(r"^\s*(?:async\s+)?function\s+(\w+)"),           # JS/TS
    re.compile(r"^\s*func\s+(\w+)"),                            # Go
    re.compile(r"^\s*fn\s+(\w+)"),                              # Rust
    re.compile(r"^\s*class\s+(\w+)"),                           # generic
    re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?\("),  # arrow
]


def _extract_with_heuristic(
    file_content: str,
    hunks: list[tuple[int, int]],
) -> set[str]:
    """Regex scan for definitions; estimate spans by indent level.

    Not as accurate as tree-sitter but good enough for languages without one.
    """
    lines = file_content.splitlines()
    defs: list[tuple[str, int, int]] = []  # (name, start_line, indent_level)

    for idx, raw in enumerate(lines, 1):
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip())
        for pat in _HEURISTIC_PATTERNS:
            m = pat.match(raw)
            if m:
                defs.append((m.group(1), idx, indent))
                break

    if not defs:
        return set()

    # End of each def = first subsequent def at same-or-lower indent (or EOF)
    spans: list[tuple[str, int, int]] = []
    for i, (name, start, indent) in enumerate(defs):
        end = len(lines)
        for _, start2, indent2 in defs[i + 1:]:
            if indent2 <= indent and start2 > start:
                end = start2 - 1
                break
        spans.append((name, start, end))

    return _match_hunks_to_spans(hunks, spans)


def _match_hunks_to_spans(
    hunks: list[tuple[int, int]],
    spans: list[tuple[str, int, int]],
) -> set[str]:
    """For each hunk, find the innermost containing span and collect its name."""
    result: set[str] = set()
    for hs, he in hunks:
        best: tuple[str, int, int] | None = None
        for name, ms, me in spans:
            # Overlap (not just full containment): a hunk that adds lines at
            # the end of a method still "touches" it.
            if ms <= he and me >= hs:
                if best is None or (me - ms) < (best[2] - best[1]):
                    best = (name, ms, me)
        if best:
            result.add(best[0])
    return result


def _extract_all_with_heuristic(file_content: str) -> dict[str, MethodInfo]:
    """Regex fallback: scan for def lines, estimate spans by indent, capture body."""
    lines = file_content.splitlines()
    defs: list[tuple[str, int, int]] = []  # (name, start_line, indent)

    for idx, raw in enumerate(lines, 1):
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip())
        for pat in _HEURISTIC_PATTERNS:
            m = pat.match(raw)
            if m:
                defs.append((m.group(1), idx, indent))
                break

    if not defs:
        return {}

    methods: dict[str, MethodInfo] = {}
    for i, (name, start, indent) in enumerate(defs):
        end = len(lines)
        for _, start2, indent2 in defs[i + 1:]:
            if indent2 <= indent and start2 > start:
                end = start2 - 1
                break
        body = "\n".join(lines[start - 1:end])
        key = name if name not in methods else f"{name}@L{start}"
        methods[key] = MethodInfo(
            name=name, start_line=start, end_line=end, body=body,
            signature=name,  # heuristic can't reliably extract params
            params="",
        )
    return methods


# ---------------------------------------------------------------------------
# Cross-version categorization
# ---------------------------------------------------------------------------

# Body similarity ratio above which a deleted+added pair is treated as a rename.
# Tuned to be permissive (catches renames that also tweak the body) without
# matching unrelated methods. difflib.SequenceMatcher.ratio() returns 0..1.
RENAME_SIMILARITY_THRESHOLD = 0.75


def categorize_methods(
    base: dict[str, MethodInfo],
    side: dict[str, MethodInfo],
    rename_threshold: float = RENAME_SIMILARITY_THRESHOLD,
) -> MethodCategorization:
    """Compute how `side` changed methods compared to `base`.

    Buckets reported on the returned MethodCategorization:
      - added       : new method on the side (no base counterpart, no rename match)
      - deleted     : method gone from side (no rename match)
      - modified    : same key on both sides, body differs
      - sig_changed : subset of modified where parameters changed
      - renamed     : (old_name, new_name) pairs detected via body similarity

    Renames are detected greedily: for every deleted method we look at every
    added method and compute body similarity; the best match above the threshold
    wins. The participants are then removed from the deleted/added buckets so
    each method is reported exactly once.
    """
    import difflib

    base_keys = set(base.keys())
    side_keys = set(side.keys())

    common = base_keys & side_keys
    only_base = set(base_keys - side_keys)
    only_side = set(side_keys - base_keys)

    cat = MethodCategorization()

    # Methods present on both sides — modification + signature change checks
    for key in common:
        b = base[key]
        s = side[key]
        if b.body.strip() == s.body.strip():
            continue
        cat.modified.append(b.name)
        if b.signature and s.signature and b.signature != s.signature:
            cat.sig_changed.append((b.name, b.signature, s.signature))

    # Same-name signature change: if a base-only key and a side-only key share
    # the bare method name, it's not a rename, it's an overload/sig change.
    # Match these BEFORE rename detection so they don't get paired as renames.
    base_by_name: dict[str, list[str]] = {}
    for bk in only_base:
        base_by_name.setdefault(base[bk].name, []).append(bk)
    side_by_name: dict[str, list[str]] = {}
    for sk in only_side:
        side_by_name.setdefault(side[sk].name, []).append(sk)

    for name in list(base_by_name.keys() & side_by_name.keys()):
        bks = base_by_name[name]
        sks = side_by_name[name]
        # Pair greedily (rare to have many overloads renamed at once)
        for bk, sk in zip(bks, sks):
            cat.modified.append(name)
            cat.sig_changed.append((name, base[bk].signature, side[sk].signature))
            only_base.discard(bk)
            only_side.discard(sk)

    # Rename detection: pair deletions with additions by body similarity.
    # Two-stage filter: quick_ratio() to prune, then ratio() to confirm.
    candidates: list[tuple[float, str, str]] = []
    for bk in only_base:
        b_body = base[bk].body
        for sk in only_side:
            s_body = side[sk].body
            sm = difflib.SequenceMatcher(None, b_body, s_body, autojunk=False)
            if sm.quick_ratio() < rename_threshold:
                continue
            ratio = sm.ratio()
            if ratio >= rename_threshold:
                candidates.append((ratio, bk, sk))

    candidates.sort(reverse=True)
    matched_base: set[str] = set()
    matched_side: set[str] = set()
    for _ratio, bk, sk in candidates:
        if bk in matched_base or sk in matched_side:
            continue
        old_name = base[bk].name
        new_name = side[sk].name
        if old_name == new_name:
            # Same name, just different key (e.g. overload signature change).
            # That's a signature change, not a rename.
            if base[bk].signature != side[sk].signature:
                cat.sig_changed.append(
                    (old_name, base[bk].signature, side[sk].signature)
                )
            matched_base.add(bk)
            matched_side.add(sk)
            continue
        cat.renamed.append((old_name, new_name))
        matched_base.add(bk)
        matched_side.add(sk)

    for bk in only_base:
        if bk not in matched_base:
            cat.deleted.append(base[bk].name)
    for sk in only_side:
        if sk not in matched_side:
            cat.added.append(side[sk].name)

    # Stable ordering for deterministic UI
    cat.added.sort()
    cat.modified.sort()
    cat.deleted.sort()
    cat.renamed.sort()
    cat.sig_changed.sort()
    return cat


def detect_collisions(
    your_cat: MethodCategorization,
    their_cat: MethodCategorization,
) -> dict[str, list]:
    """Find the four kinds of collisions between two categorizations.

    Returns a dict with keys:
      modified  - both sides modified the same existing method
      added     - both sides created a new method with the same name
      sig       - both sides changed the signature of the same method
      rename    - one side renamed a method the other side modified
    """
    your_modified = set(your_cat.modified)
    their_modified = set(their_cat.modified)
    your_added = set(your_cat.added)
    their_added = set(their_cat.added)
    your_sig = {n for n, _, _ in your_cat.sig_changed}
    their_sig = {n for n, _, _ in their_cat.sig_changed}

    modified_coll = sorted(your_modified & their_modified)
    added_coll = sorted(your_added & their_added)
    sig_coll = sorted(your_sig & their_sig)

    rename_coll: list[tuple[str, str, str]] = []
    for old, new in your_cat.renamed:
        if old in their_modified:
            rename_coll.append((old, new, "tú renombraste, release modificó"))
    for old, new in their_cat.renamed:
        if old in your_modified:
            rename_coll.append((old, new, "release renombró, tú modificaste"))

    return {
        "modified": modified_coll,
        "added": added_coll,
        "sig": sig_coll,
        "rename": rename_coll,
    }
