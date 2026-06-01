"""Syntax validation using tree-sitter.

Validates that merged code doesn't have syntax errors (missing ;, unbalanced {}, etc.)
without requiring a full compiler. Works offline and is very fast (~5ms per file).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class SyntaxError:
    """A syntax error found by tree-sitter."""
    line: int          # 1-based line number
    column: int        # 0-based column
    message: str       # description of the error
    context: str       # the problematic text snippet


@dataclass
class SyntaxResult:
    """Result of a syntax check."""
    file_path: str
    language: str
    errors: list[SyntaxError]
    total_lines: int

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0

    def summary(self) -> str:
        if self.ok:
            return f"OK — {self.total_lines} líneas, 0 errores"
        return f"{len(self.errors)} error(es) en {self.total_lines} líneas"


# Map file extensions to tree-sitter language modules
_LANG_MAP: dict[str, tuple[str, str]] = {
    # extension: (display_name, module_import_name)
    ".cs": ("C#", "tree_sitter_c_sharp"),
    ".py": ("Python", "tree_sitter_python"),
    ".js": ("JavaScript", "tree_sitter_javascript"),
    ".jsx": ("JavaScript", "tree_sitter_javascript"),
    ".ts": ("TypeScript", "tree_sitter_typescript"),
    ".tsx": ("TypeScript", "tree_sitter_typescript"),
}

# Languages handled by built-in Python parsers (no tree-sitter needed)
_BUILTIN_LANGS: dict[str, str] = {
    ".xml": "XML",
    ".xaml": "XAML",
    ".csproj": "XML/csproj",
    ".props": "XML/props",
    ".targets": "XML/targets",
    ".config": "XML/config",
    ".resx": "XML/resx",
    ".json": "JSON",
}


def get_supported_languages() -> list[str]:
    """Return list of supported file extensions."""
    return list(_LANG_MAP.keys())


def is_supported(file_path: str) -> bool:
    """Check if a file's language is supported for syntax checking."""
    ext = Path(file_path).suffix.lower()
    return ext in _LANG_MAP or ext in _BUILTIN_LANGS


def _get_language(file_path: str):
    """Get the tree-sitter Language object for a file."""
    ext = Path(file_path).suffix.lower()
    if ext not in _LANG_MAP:
        return None, "Desconocido"

    display_name, module_name = _LANG_MAP[ext]

    try:
        from tree_sitter import Language

        if module_name == "tree_sitter_c_sharp":
            import tree_sitter_c_sharp as mod
        elif module_name == "tree_sitter_python":
            import tree_sitter_python as mod
        elif module_name == "tree_sitter_javascript":
            import tree_sitter_javascript as mod
        elif module_name == "tree_sitter_typescript":
            import tree_sitter_typescript as mod
        else:
            return None, display_name

        # Get the language capsule and wrap it.
        # tree_sitter_typescript exposes language_typescript()/language_tsx()
        # but no plain language(), so we branch by module first.
        if module_name == "tree_sitter_typescript":
            if ext == ".tsx":
                raw_lang = mod.language_tsx()
            else:
                raw_lang = mod.language_typescript()
        else:
            raw_lang = mod.language()

        # Wrap PyCapsule in Language if needed
        if isinstance(raw_lang, Language):
            return raw_lang, display_name
        else:
            # tree-sitter >= 0.23 returns a PyCapsule, needs wrapping
            return Language(raw_lang), display_name
    except (ImportError, AttributeError, TypeError) as e:
        return None, display_name


def _collect_errors(node, source_lines: list[str], depth: int = 0) -> list[SyntaxError]:
    """Walk the AST and collect ERROR and MISSING nodes."""
    errors: list[SyntaxError] = []

    if node.type == "ERROR" or node.is_missing:
        line = node.start_point[0]
        col = node.start_point[1]

        # Get context: the problematic line
        context = ""
        if 0 <= line < len(source_lines):
            context = source_lines[line].rstrip()
            if len(context) > 100:
                context = context[:100] + "..."

        if node.is_missing:
            msg = f"Falta: {node.type!r}"
        else:
            # Try to describe what's wrong
            text = node.text.decode("utf-8", errors="replace")[:50] if node.text else ""
            msg = f"Sintaxis inválida: {text!r}" if text else "Error de sintaxis"

        errors.append(SyntaxError(
            line=line + 1,  # 1-based
            column=col,
            message=msg,
            context=context,
        ))

    # Recurse into children
    for child in node.children:
        errors.extend(_collect_errors(child, source_lines, depth + 1))

    return errors


def check_syntax(file_path: str, content: str) -> SyntaxResult:
    """Check the syntax of a file's content.

    Uses tree-sitter for code languages and Python's built-in parsers for XML/JSON.
    Fast: typically < 10ms for files up to 5000 lines.
    """
    ext = Path(file_path).suffix.lower()
    lines = content.splitlines()

    # Check if it's a built-in language (XML, XAML, JSON)
    if ext in _BUILTIN_LANGS:
        return _check_builtin(file_path, content, _BUILTIN_LANGS[ext])

    # Tree-sitter languages
    from tree_sitter import Parser

    lang, display_name = _get_language(file_path)

    if lang is None:
        return SyntaxResult(
            file_path=file_path,
            language=display_name,
            errors=[SyntaxError(
                line=0, column=0,
                message=f"Lenguaje no soportado para check de sintaxis: {display_name}",
                context="",
            )],
            total_lines=len(lines),
        )

    try:
        parser = Parser(lang)
        tree = parser.parse(content.encode("utf-8"))
        errors = _collect_errors(tree.root_node, lines)

        return SyntaxResult(
            file_path=file_path,
            language=display_name,
            errors=errors,
            total_lines=len(lines),
        )
    except Exception as e:
        return SyntaxResult(
            file_path=file_path,
            language=display_name,
            errors=[SyntaxError(
                line=0, column=0,
                message=f"Error al parsear: {e}",
                context="",
            )],
            total_lines=len(lines),
        )


def _check_builtin(file_path: str, content: str, lang_name: str) -> SyntaxResult:
    """Check XML/XAML/JSON using Python's built-in parsers."""
    lines = content.splitlines()

    if lang_name == "JSON":
        return _check_json(file_path, content, lines)
    else:
        # XML-based (XML, XAML, csproj, etc.)
        return _check_xml(file_path, content, lines, lang_name)


def _check_xml(file_path: str, content: str, lines: list[str], lang_name: str) -> SyntaxResult:
    """Validate XML/XAML syntax."""
    import xml.etree.ElementTree as ET

    try:
        ET.fromstring(content)
        return SyntaxResult(
            file_path=file_path,
            language=lang_name,
            errors=[],
            total_lines=len(lines),
        )
    except ET.ParseError as e:
        # ParseError includes line and column info
        msg = str(e)
        line_num = 0
        col = 0

        # Parse "syntax error: line X, column Y" format
        import re
        m = re.search(r"line (\d+), column (\d+)", msg)
        if m:
            line_num = int(m.group(1))
            col = int(m.group(2))

        context = ""
        if 0 < line_num <= len(lines):
            context = lines[line_num - 1].rstrip()
            if len(context) > 100:
                context = context[:100] + "..."

        return SyntaxResult(
            file_path=file_path,
            language=lang_name,
            errors=[SyntaxError(
                line=line_num,
                column=col,
                message=msg,
                context=context,
            )],
            total_lines=len(lines),
        )


def _check_json(file_path: str, content: str, lines: list[str]) -> SyntaxResult:
    """Validate JSON syntax."""
    import json as json_mod

    try:
        json_mod.loads(content)
        return SyntaxResult(
            file_path=file_path,
            language="JSON",
            errors=[],
            total_lines=len(lines),
        )
    except json_mod.JSONDecodeError as e:
        context = ""
        if 0 < e.lineno <= len(lines):
            context = lines[e.lineno - 1].rstrip()

        return SyntaxResult(
            file_path=file_path,
            language="JSON",
            errors=[SyntaxError(
                line=e.lineno,
                column=e.colno,
                message=e.msg,
                context=context,
            )],
            total_lines=len(lines),
        )


def check_syntax_batch(files: list[tuple[str, str]]) -> list[SyntaxResult]:
    """Check syntax for multiple files.

    files: list of (file_path, content) tuples.
    Returns list of SyntaxResult.
    """
    results = []
    for file_path, content in files:
        if is_supported(file_path):
            results.append(check_syntax(file_path, content))
    return results
