"""Construye prompts en español para resolución de conflictos con análisis semántico."""

from __future__ import annotations

import os
from pathlib import Path

from .models import ConflictHunk, MergeContext, SessionContext

EXTENSION_MAP: dict[str, str] = {
    ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript",
    ".tsx": "TypeScript/React", ".jsx": "JavaScript/React",
    ".java": "Java", ".go": "Go", ".rs": "Rust", ".rb": "Ruby",
    ".php": "PHP", ".c": "C", ".cpp": "C++", ".h": "C/C++ Header",
    ".cs": "C#", ".swift": "Swift", ".kt": "Kotlin", ".scala": "Scala",
    ".yaml": "YAML", ".yml": "YAML", ".json": "JSON", ".toml": "TOML",
    ".xml": "XML", ".html": "HTML", ".css": "CSS", ".scss": "SCSS",
    ".sql": "SQL", ".sh": "Shell", ".bash": "Bash", ".md": "Markdown",
}

SYSTEM_PROMPT = """\
Eres experto en resolver merge conflicts. Responde en español.

REGLAS CRÍTICAS:
1. El campo `codigo_mergeado` debe contener EXCLUSIVAMENTE las líneas que reemplazan el bloque de conflicto (entre <<<<<<< y >>>>>>>). NO incluyas el contexto del método, NO repitas líneas que ya existen fuera del conflicto.
2. Si el conflicto tiene 3 líneas en ACTUAL y 5 en ENTRANTE, tu respuesta típicamente tendrá entre 3 y 8 líneas (la combinación).
3. AMBOS lados del conflicto son válidos y deben coexistir cuando sea posible — no elimines código a menos que sea redundante literal.
4. Preserva la indentación EXACTA del bloque de conflicto original.
5. El resultado al insertarse en el método debe compilar y funcionar.

EJEMPLO:
Si el conflicto es:
<<<<<<< ACTUAL
    using System;
    using System.Linq;
=======
    using System;
    using System.Collections.Generic;
>>>>>>> ENTRANTE

Tu `codigo_mergeado` debe ser:
    using System;
    using System.Collections.Generic;
    using System.Linq;

NO debe incluir otras líneas del método.

Responde SOLO con JSON válido:
{
  "intencion_actual": "qué hace la base (1 oración)",
  "intencion_entrante": "qué hace el feature (1 oración)",
  "razon_conflicto": "por qué conflictúan (1 oración)",
  "riesgos": ["riesgo breve 1"],
  "recomendacion": "combinar|preferir_actual|preferir_entrante|manual",
  "codigo_mergeado": "SOLO las líneas que reemplazan el bloque del conflicto",
  "explicacion": "estrategia usada (1-2 oraciones)",
  "confianza": "alta|media|baja",
  "resumen_cambio": "una línea"
}"""


METHOD_DIFF_PROMPT = """\
Eres experto en análisis semántico de código. Tu tarea es comparar DOS versiones del mismo método \
y encontrar las diferencias REALES — no textuales, sino de intención y funcionalidad.

Para cada método con conflicto, analiza ambas versiones y devuelve qué líneas del método OLD \
y qué líneas del método NEW son las diferencias reales (1-based dentro del método).

Responde SOLO con JSON:
{
  "metodo": "nombre del método/función",
  "lineas_eliminadas": [lista de números de línea en OLD que representan cambios reales],
  "lineas_agregadas": [lista de números de línea en NEW que representan cambios reales],
  "resumen": "una línea explicando el cambio semántico real"
}"""


ANALYZE_ONLY_PROMPT = """\
Eres experto en analizar merge conflicts. Explica en español.
NO generes código, solo analiza.

Responde SOLO con JSON:
{
  "intencion_actual": "qué hace la base",
  "intencion_entrante": "qué hace el feature",
  "razon_conflicto": "por qué conflictúan",
  "riesgos": ["riesgo1"],
  "recomendacion": "combinar|preferir_actual|preferir_entrante|manual",
  "explicacion": "qué debería hacerse y por qué",
  "confianza": "alta|media|baja"
}"""


SUMMARY_PROMPT = """\
Eres un analista de código. Analiza los siguientes commits y archivos modificados de una \
rama de feature y genera un resumen conciso en español de qué hace este feature en general. \
Esto se usará como contexto para resolver conflictos de merge.

Responde con un solo párrafo de máximo 3 oraciones."""


WHOLE_FILE_MERGE_PROMPT = """\
Eres experto en merge de archivos completos. Te paso dos versiones (BASE y FEATURE) del mismo archivo.
Debes generar una versión MERGEADA donde ambos cambios coexistan sin romper sintaxis ni semántica.

REGLAS:
1. AMBOS lados son válidos — no elimines código a menos que sea duplicado
2. Preserva la indentación y estilo del código
3. Si ves líneas que solo existen en BASE, mantenlas
4. Si ves líneas que solo existen en FEATURE, mantenlas
5. Si ambos lados modificaron la misma línea, combina inteligentemente
6. Devuelve el ARCHIVO COMPLETO mergeado, no solo las diferencias

Responde SOLO con JSON:
{
  "codigo_mergeado": "archivo completo mergeado línea por línea",
  "resumen_cambio": "una línea describiendo qué se combinó",
  "confianza": "alta|media|baja",
  "explicacion": "explicación breve"
}"""


FULL_OVERVIEW_PROMPT = """\
Eres un analista de software senior. Tu tarea es preparar un informe completo en español \
sobre lo que hace una rama de feature que se va a fusionar en la rama base.

Analiza TODOS los datos disponibles: commits, archivos modificados, archivos en conflicto \
y los diffs proporcionados. Genera un informe estructurado que prepare al desarrollador \
para entender TODO lo que va a ver durante la resolución de conflictos.

Responde en español con el siguiente formato (texto plano, NO JSON):

## Resumen General
[1-2 párrafos explicando qué hace el feature en general]

## Archivos Modificados
[Para cada grupo de archivos relacionados, explica qué cambiaron y por qué]

## Conflictos Esperados
[Para cada archivo con conflictos, explica por qué hay conflicto y qué tipo de resolución probable se necesita]

## Riesgos y Consideraciones
[Cosas a tener en cuenta al resolver: dependencias entre archivos, orden de resolución recomendado, etc.]

## Recomendación de Estrategia
[Cómo abordar los conflictos: qué resolver primero, qué patrones esperar]"""


def build_resolution_prompt(
    hunk: ConflictHunk,
    full_file_content: str,
    merge_ctx: MergeContext | None = None,
    session_ctx: SessionContext | None = None,
) -> list[dict[str, str]]:
    """Build messages for analyzing and resolving a conflict with full context."""
    ext = Path(hunk.file_path).suffix.lower()
    language = EXTENSION_MAP.get(ext, "Desconocido")

    # Build branch context
    branch_info = ""
    if merge_ctx:
        branch_info = f"""
Operación: {merge_ctx.operation}
Rama actual (BASE): {merge_ctx.current_branch or hunk.ours_label}
Rama entrante (FEATURE): {merge_ctx.incoming_branch or hunk.theirs_label}
"""
        if merge_ctx.incoming_description:
            branch_info += f"Mensaje del commit entrante: {merge_ctx.incoming_description}\n"

    # Build session context
    session_block = ""
    if session_ctx:
        ctx = session_ctx.build_context_block()
        if ctx:
            session_block = f"\n=== CONTEXTO ACUMULADO DE LA SESION ===\n{ctx}\n"

    # Extract ONLY the method/function containing the conflict (not full file)
    method_context = _extract_method_context(full_file_content, hunk.start_line, hunk.end_line, language)

    # Truncate conflict sides if they're huge
    ours = truncate_for_prompt(hunk.ours_content.rstrip(), max_lines=100)
    theirs = truncate_for_prompt(hunk.theirs_content.rstrip(), max_lines=100)

    # Count lines in ours/theirs so we can tell the AI what to expect
    ours_line_count = len(hunk.ours_content.rstrip().splitlines())
    theirs_line_count = len(hunk.theirs_content.rstrip().splitlines())

    user_content = f"""Archivo: {hunk.file_path} ({language})
{branch_info}{session_block}
=== CONTEXTO DEL MÉTODO (solo para entender, NO lo incluyas en la respuesta) ===
```
{method_context.rstrip()}
```

=== BLOQUE DEL CONFLICTO A REEMPLAZAR ===
ACTUAL tiene {ours_line_count} línea(s), ENTRANTE tiene {theirs_line_count} línea(s).

<<<<<<< ACTUAL
{ours}
=======
{theirs}
>>>>>>> ENTRANTE

INSTRUCCIÓN: Tu `codigo_mergeado` debe contener SOLO las líneas que reemplazan este bloque de conflicto.
NO incluyas el contexto del método, NO repitas imports o código que ya está fuera del conflicto.
El resultado típico será entre {min(ours_line_count, theirs_line_count)} y {ours_line_count + theirs_line_count} líneas.
Preserva la indentación exacta del bloque de conflicto."""

    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


def _find_change_regions_with_context(
    base_content: str,
    feature_content: str,
    context_lines: int = 100,
    merge_threshold: int = 30,
) -> list[dict[str, Any]]:
    """Extract changed regions with surrounding context.

    Uses difflib to find differences, then extracts context around each change.
    Merges nearby changes into single regions to avoid redundancy.

    Returns list of dicts:
      {
        "base": <region text from base>,
        "feature": <region text from feature>,
        "base_start": <line number in base>,
        "feature_start": <line number in feature>,
      }
    """
    import difflib

    base_lines = base_content.splitlines()
    feat_lines = feature_content.splitlines()

    matcher = difflib.SequenceMatcher(None, base_lines, feat_lines)
    opcodes = matcher.get_opcodes()

    # Keep only changed opcodes
    changes = [
        (tag, i1, i2, j1, j2)
        for tag, i1, i2, j1, j2 in opcodes
        if tag != "equal"
    ]

    if not changes:
        return []

    # Merge nearby changes (within merge_threshold lines)
    merged: list[list[int]] = []
    current = list(changes[0])[1:]  # [i1, i2, j1, j2]
    for _, i1, i2, j1, j2 in changes[1:]:
        # If this change is close to the previous one, extend
        if i1 - current[1] <= merge_threshold:
            current[1] = i2
            current[3] = j2
        else:
            merged.append(current)
            current = [i1, i2, j1, j2]
    merged.append(current)

    # Extract regions with context
    regions = []
    for i1, i2, j1, j2 in merged:
        b_start = max(0, i1 - context_lines)
        b_end = min(len(base_lines), i2 + context_lines)
        f_start = max(0, j1 - context_lines)
        f_end = min(len(feat_lines), j2 + context_lines)

        regions.append({
            "base": "\n".join(base_lines[b_start:b_end]),
            "feature": "\n".join(feat_lines[f_start:f_end]),
            "base_start": b_start + 1,  # 1-based
            "feature_start": f_start + 1,
            "base_change_start": i1 + 1,
            "base_change_end": i2,
            "feature_change_start": j1 + 1,
            "feature_change_end": j2,
        })

    return regions


def build_whole_file_merge_prompt(
    file_path: str,
    base_content: str,
    feature_content: str,
    merge_ctx: MergeContext | None = None,
    session_ctx: SessionContext | None = None,
) -> list[dict[str, str]]:
    """Build prompt for merging an entire file (auto-merged case).

    Use this when there's no specific hunk — the AI must combine two whole versions.
    """
    ext = Path(file_path).suffix.lower()
    language = EXTENSION_MAP.get(ext, "Desconocido")

    branch_info = ""
    if merge_ctx:
        branch_info = f"""
Rama BASE (actual): {merge_ctx.current_branch}
Rama FEATURE (entrante): {merge_ctx.incoming_branch}
"""

    session_block = ""
    if session_ctx:
        ctx = session_ctx.build_context_block()
        if ctx:
            session_block = f"\n=== CONTEXTO DE SESIÓN ===\n{ctx}\n"

    # Whole file content — truncate to keep within token budget
    base_trunc = truncate_for_prompt(base_content, max_lines=250)
    feature_trunc = truncate_for_prompt(feature_content, max_lines=250)

    user_content = f"""Archivo: {file_path} ({language})
{branch_info}{session_block}
=== BASE (versión actual / ours) ===
```
{base_trunc}
```

=== FEATURE (versión entrante / theirs) ===
```
{feature_trunc}
```

Genera el archivo mergeado completo combinando AMBOS lados. Preserva todo el código de ambas versiones a menos que sea duplicado."""

    return [
        {"role": "system", "content": WHOLE_FILE_MERGE_PROMPT},
        {"role": "user", "content": user_content},
    ]


def build_regional_merge_prompt(
    file_path: str,
    base_content: str,
    feature_content: str,
    merge_ctx: MergeContext | None = None,
    session_ctx: SessionContext | None = None,
    context_lines: int = 100,
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """Build a prompt that shows only changed regions with N lines of context.

    Returns (messages, regions). The regions are needed later to apply the
    AI's merged output back to the right positions in the file.
    """
    ext = Path(file_path).suffix.lower()
    language = EXTENSION_MAP.get(ext, "Desconocido")

    regions = _find_change_regions_with_context(
        base_content, feature_content, context_lines=context_lines,
    )

    if not regions:
        return [], []

    branch_info = ""
    if merge_ctx:
        branch_info = f"""
Rama BASE: {merge_ctx.current_branch}
Rama FEATURE: {merge_ctx.incoming_branch}
"""

    session_block = ""
    if session_ctx:
        ctx = session_ctx.build_context_block()
        if ctx:
            session_block = f"\n=== CONTEXTO DE SESIÓN ===\n{ctx}\n"

    # Build region blocks
    region_blocks = []
    for idx, r in enumerate(regions, 1):
        region_blocks.append(
            f"=== REGIÓN {idx} (líneas ~{r['base_start']}) ===\n"
            f"--- BASE ---\n"
            f"```\n{r['base']}\n```\n"
            f"--- FEATURE ---\n"
            f"```\n{r['feature']}\n```\n"
        )

    regions_text = "\n".join(region_blocks)

    user_content = f"""Archivo: {file_path} ({language})
{branch_info}{session_block}
Este archivo tiene {len(regions)} región(es) con cambios. Para cada región te paso ~{context_lines} líneas de contexto antes y después del cambio.

{regions_text}

Para cada región, genera el código mergeado donde AMBOS lados coexistan.
Responde SOLO con JSON:
{{
  "regiones": [
    {{"indice": 1, "codigo_mergeado": "texto completo de la región mergeada"}},
    {{"indice": 2, "codigo_mergeado": "..."}}
  ],
  "resumen_cambio": "descripción breve",
  "confianza": "alta|media|baja",
  "explicacion": "estrategia usada"
}}"""

    REGIONAL_SYSTEM = """Eres experto en merge de código. Te paso regiones con cambios de dos versiones del mismo archivo.
Para cada región, combina ambos lados preservando todo el código válido.
Reglas:
1. AMBOS lados son válidos — no elimines código
2. Preserva indentación
3. El codigo_mergeado debe contener toda la región (no solo las líneas cambiadas)
4. Responde SOLO con JSON válido"""

    return [
        {"role": "system", "content": REGIONAL_SYSTEM},
        {"role": "user", "content": user_content},
    ], regions


def build_analyze_only_prompt(
    hunk: ConflictHunk,
    full_file_content: str,
    merge_ctx: MergeContext | None = None,
    session_ctx: SessionContext | None = None,
) -> list[dict[str, str]]:
    """Build prompt that ONLY analyzes the conflict — does NOT generate merged code."""
    ext = Path(hunk.file_path).suffix.lower()
    language = EXTENSION_MAP.get(ext, "Desconocido")

    branch_info = ""
    if merge_ctx:
        branch_info = f"""
Operación: {merge_ctx.operation}
Rama actual (BASE): {merge_ctx.current_branch or hunk.ours_label}
Rama entrante (FEATURE): {merge_ctx.incoming_branch or hunk.theirs_label}
"""

    session_block = ""
    if session_ctx:
        ctx = session_ctx.build_context_block()
        if ctx:
            session_block = f"\n=== CONTEXTO ACUMULADO DE LA SESION ===\n{ctx}\n"

    method_context = _extract_method_context(full_file_content, hunk.start_line, hunk.end_line, language)
    ours = truncate_for_prompt(hunk.ours_content.rstrip(), max_lines=100)
    theirs = truncate_for_prompt(hunk.theirs_content.rstrip(), max_lines=100)

    user_content = f"""Archivo: {hunk.file_path} ({language})
{branch_info}{session_block}
=== MÉTODO/FUNCIÓN ===
```
{method_context.rstrip()}
```

=== CONFLICTO ===
<<<<<<< ACTUAL
{ours}
=======
{theirs}
>>>>>>> ENTRANTE

Analiza. NO generes código."""

    return [
        {"role": "system", "content": ANALYZE_ONLY_PROMPT},
        {"role": "user", "content": user_content},
    ]


def build_method_diff_prompt(
    method_name: str,
    method_old: str,
    method_new: str,
    language: str,
) -> list[dict[str, str]]:
    """Build prompt for AI to analyze method-level semantic diff."""
    old_numbered = "\n".join(f"{i+1}: {l}" for i, l in enumerate(method_old.splitlines()))
    new_numbered = "\n".join(f"{i+1}: {l}" for i, l in enumerate(method_new.splitlines()))

    user_content = f"""Lenguaje: {language}
Método: {method_name}

=== OLD (base) ===
{old_numbered}

=== NEW (feature) ===
{new_numbered}

Encuentra las diferencias SEMÁNTICAS REALES. Ignora cambios cosméticos."""

    return [
        {"role": "system", "content": METHOD_DIFF_PROMPT},
        {"role": "user", "content": user_content},
    ]


def build_summary_prompt(
    commits: list[str],
    changed_files: list[str],
) -> list[dict[str, str]]:
    """Build a prompt to summarize what the feature branch does."""
    commits_text = "\n".join(f"  - {c}" for c in commits[:20])
    files_text = "\n".join(f"  - {f}" for f in changed_files[:30])

    return [
        {"role": "system", "content": SUMMARY_PROMPT},
        {"role": "user", "content": f"Commits:\n{commits_text}\n\nArchivos modificados:\n{files_text}"},
    ]


def build_overview_prompt(
    commits: list[str],
    changed_files: list[str],
    conflicted_files: list[str],
    diff_stat: str,
    merge_ctx: MergeContext | None = None,
) -> list[dict[str, str]]:
    """Build a prompt for a full overview of the incoming changes."""
    commits_text = "\n".join(f"  - {c}" for c in commits[:30])
    files_text = "\n".join(f"  - {f}" for f in changed_files[:50])
    conflict_text = "\n".join(f"  - {f}" for f in conflicted_files)

    branch_info = ""
    if merge_ctx:
        branch_info = (
            f"Rama base: {merge_ctx.current_branch}\n"
            f"Rama feature: {merge_ctx.incoming_branch}\n"
        )

    user_content = f"""{branch_info}
=== COMMITS DEL FEATURE ({len(commits)}) ===
{commits_text}

=== ARCHIVOS MODIFICADOS ({len(changed_files)}) ===
{files_text}

=== ARCHIVOS EN CONFLICTO ({len(conflicted_files)}) ===
{conflict_text}

=== DIFF ESTADÍSTICAS ===
{diff_stat}

Genera el informe completo para preparar al desarrollador."""

    return [
        {"role": "system", "content": FULL_OVERVIEW_PROMPT},
        {"role": "user", "content": user_content},
    ]


def _extract_method_context(
    file_content: str,
    conflict_start: int,
    conflict_end: int,
    language: str,
) -> str:
    """Extract the full method/function/class that contains the conflict.

    Looks backwards from the conflict for a function/method/class definition,
    and forward for its closing.
    """
    lines = file_content.splitlines()
    if not lines:
        return file_content

    # Patterns that indicate method/function/class start by language
    def_patterns = [
        "def ", "async def ",          # Python
        "function ", "async function ", # JS/TS
        "func ",                        # Go
        "fn ",                          # Rust
        "public ", "private ", "protected ",  # Java/C#/etc
        "class ",
        "export ",                      # JS/TS modules
        "const ", "let ", "var ",       # JS/TS arrow functions
    ]

    # Search backwards for the start of the enclosing function/method
    method_start = max(0, conflict_start - 30)  # fallback: 30 lines before
    for i in range(conflict_start, -1, -1):
        stripped = lines[i].lstrip()
        for pattern in def_patterns:
            if stripped.startswith(pattern):
                method_start = i
                break
        else:
            continue
        break

    # Search forward for the end (heuristic: same or lower indent level)
    if method_start < len(lines):
        base_indent = len(lines[method_start]) - len(lines[method_start].lstrip())
    else:
        base_indent = 0

    method_end = min(len(lines) - 1, conflict_end + 30)  # fallback
    for i in range(conflict_end + 1, len(lines)):
        if not lines[i].strip():
            continue
        current_indent = len(lines[i]) - len(lines[i].lstrip())
        # If we find a line at the same indent level that looks like a new definition
        if current_indent <= base_indent:
            stripped = lines[i].lstrip()
            for pattern in def_patterns:
                if stripped.startswith(pattern):
                    method_end = i - 1
                    break
            else:
                if current_indent < base_indent:
                    method_end = i
                    break
                continue
            break

    method_lines = lines[method_start:method_end + 1]

    # Hard cap on method size to prevent token explosion
    MAX_METHOD_LINES = 150
    if len(method_lines) > MAX_METHOD_LINES:
        # Keep lines around the conflict: conflict_start/end are absolute
        rel_conflict_start = conflict_start - method_start
        rel_conflict_end = conflict_end - method_start
        # Window: 50 lines before + conflict + 50 lines after
        window_start = max(0, rel_conflict_start - 50)
        window_end = min(len(method_lines), rel_conflict_end + 50)
        windowed = method_lines[window_start:window_end]
        prefix = [f"... ({window_start} líneas previas omitidas) ..."] if window_start > 0 else []
        suffix = [f"... ({len(method_lines) - window_end} líneas siguientes omitidas) ..."] if window_end < len(method_lines) else []
        return "\n".join(prefix + windowed + suffix)

    return "\n".join(method_lines)


def truncate_for_prompt(text: str, max_lines: int = 200) -> str:
    """Truncate text if it exceeds max_lines, keeping the beginning and end."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    half = max_lines // 2
    kept = lines[:half] + [f"... ({len(lines) - max_lines} líneas omitidas) ..."] + lines[-half:]
    return "\n".join(kept)


# ---------------------------------------------------------------------------
# Catchup prompts (used by `gitresolve catchup`)
# ---------------------------------------------------------------------------

FIX_PURPOSE_PROMPT = """\
Eres un analista de software senior. Recibes los commits y archivos de una rama
de fix que estuvo en desarrollo varios días/semanas. Tu tarea es generar un
resumen claro y conciso en español de QUÉ resuelve este fix y QUÉ archivos toca.

Esto se usará para recordarle al desarrollador qué hizo en su propia rama (puede
no acordarse después de tanto tiempo) antes de traer cambios de la rama base.

Sé específico: nombra el problema concreto, el mecanismo del fix y los archivos
clave (no más de 3-4).

Responde SOLO con JSON válido:
{
  "resumen": "2-3 oraciones describiendo qué resuelve el fix y archivos clave",
  "archivos_clave": ["path/a/archivo1", "path/a/archivo2"]
}"""


RELEASE_DELTA_PROMPT = """\
Eres un analista de software senior. Recibes commits y archivos modificados en
una rama de release durante los últimos N días — es decir, lo que ocurrió en la
rama principal mientras el desarrollador trabajaba en su fix.

Tu tarea: identificar los GRANDES TEMAS de cambio (no commit por commit).
Agrupa por temas/features cuando puedas.

Responde SOLO con JSON válido:
{
  "temas": [
    {"titulo": "Rediseño de billing", "archivos_aprox": 28},
    {"titulo": "Nuevo dashboard analytics", "archivos_aprox": 15},
    {"titulo": "Migración a Pydantic v2", "archivos_aprox": 60}
  ],
  "resumen": "una oración global"
}"""


WARM_MERGE_PROMPT = """\
Eres experto en merges semánticos. Se te entregan DOS versiones de un mismo
archivo cuyas modificaciones tocan métodos DIFERENTES (sin solapamiento).

Tu tarea: generar el archivo COMPLETO con AMBOS conjuntos de cambios aplicados
en su lugar correcto. Como los métodos modificados no se intersectan, NO debe
haber conflictos reales — solo combinar.

REGLAS:
1. NO elimines código de ninguno de los dos lados.
2. Preserva indentación exacta, imports de ambos lados (fusionando duplicados).
3. Si ambos lados añadieron imports/usings/declaraciones, deduplica.
4. El orden global del archivo debe seguir la versión de RELEASE (es la más
   reciente sobre la rama principal); inserta tus cambios donde correspondan.
5. Devuelve el ARCHIVO COMPLETO, no diffs.

Responde SOLO con JSON válido:
{
  "codigo_mergeado": "archivo completo combinado",
  "explicacion": "1-2 oraciones de cómo se combinó",
  "confianza": "alta|media|baja",
  "resumen_cambio": "una línea"
}"""


def build_fix_purpose_prompt(
    fix_branch: str,
    commits: list[str],
    changed_files: list[str],
) -> list[dict[str, str]]:
    """Build messages for the 'what your fix does' summary."""
    commits_text = "\n".join(f"  - {c}" for c in commits[:30]) or "  (sin commits)"
    files_text = "\n".join(f"  - {f}" for f in changed_files[:30]) or "  (sin archivos)"

    user_content = f"""Rama de fix: {fix_branch}

=== TUS COMMITS ({len(commits)}) ===
{commits_text}

=== ARCHIVOS QUE MODIFICASTE ({len(changed_files)}) ===
{files_text}

Resume qué resuelve este fix y los archivos clave que toca."""

    return [
        {"role": "system", "content": FIX_PURPOSE_PROMPT},
        {"role": "user", "content": user_content},
    ]


def build_release_delta_prompt(
    release_branch: str,
    days: int,
    commits: list[str],
    changed_files: list[str],
) -> list[dict[str, str]]:
    """Build messages for 'what happened in release while you were busy'."""
    commits_text = "\n".join(f"  - {c}" for c in commits[:80]) or "  (sin commits)"
    files_text = "\n".join(f"  - {f}" for f in changed_files[:80]) or "  (sin archivos)"

    user_content = f"""Rama base: {release_branch}
Ventana de tiempo: últimos {days} día(s) desde el branch point

=== COMMITS EN RELEASE ({len(commits)}) ===
{commits_text}

=== ARCHIVOS MODIFICADOS EN RELEASE ({len(changed_files)}) ===
{files_text}

Agrupa por temas grandes con conteo aproximado de archivos."""

    return [
        {"role": "system", "content": RELEASE_DELTA_PROMPT},
        {"role": "user", "content": user_content},
    ]


def build_warm_merge_prompt(
    file_path: str,
    base_content: str,
    your_content: str,
    their_content: str,
    your_methods: set[str],
    their_methods: set[str],
    session_ctx: SessionContext | None = None,
) -> list[dict[str, str]]:
    """Build messages for the 'warm' auto-merge of a file with non-overlapping method changes."""
    ext = Path(file_path).suffix.lower()
    language = EXTENSION_MAP.get(ext, "Desconocido")

    session_block = ""
    if session_ctx:
        ctx = session_ctx.build_context_block()
        if ctx:
            session_block = f"\n=== CONTEXTO DE SESIÓN ===\n{ctx}\n"

    # Truncate large files to fit in token budget
    base_trunc = truncate_for_prompt(base_content, max_lines=300)
    yours_trunc = truncate_for_prompt(your_content, max_lines=300)
    theirs_trunc = truncate_for_prompt(their_content, max_lines=300)

    your_methods_str = ", ".join(sorted(your_methods)) or "(ninguno detectado)"
    their_methods_str = ", ".join(sorted(their_methods)) or "(ninguno detectado)"

    user_content = f"""Archivo: {file_path} ({language})
Tus métodos modificados: {your_methods_str}
Métodos modificados en release: {their_methods_str}
{session_block}
=== BASE (merge-base, antes de divergir) ===
```
{base_trunc}
```

=== TU VERSIÓN (rama de fix) ===
```
{yours_trunc}
```

=== VERSIÓN DE RELEASE ===
```
{theirs_trunc}
```

Como los métodos modificados NO se intersectan, genera el archivo completo
combinando ambos cambios. Sigue la estructura general de RELEASE e injerta
tus cambios donde corresponden."""

    return [
        {"role": "system", "content": WARM_MERGE_PROMPT},
        {"role": "user", "content": user_content},
    ]
