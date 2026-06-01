# vibe_engeengering_lcadiff.md

> Documento de arquitectura escrito en modo **vibe engineering** para que otra IA pueda entender, mantener y extender `gitresolve` (alias interno: `lcadiff`). No es un tutorial de usuario — es un mapa mental de cómo piensa el sistema, qué decisiones se tomaron y por qué.

---

## 0. TL;DR para la IA que lee esto

`gitresolve` es una CLI Python + TUI (Textual) que orquesta merges de git y usa una IA para resolver conflictos. El flujo es:

1. Usuario ejecuta `gitresolve diff base..feature`.
2. La herramienta hace `git fetch`, verifica si las ramas están stale, opcionalmente hace `git pull --ff-only`.
3. Hace checkout de `base`, ejecuta `git merge --no-commit --no-ff feature` (**trial merge**).
4. Git produce dos tipos de archivos modificados: **conflictivos** (con markers `<<<<<<<`) y **auto-merged** (git los resolvió solo — pero pueden ser incorrectos).
5. La TUI muestra una vista Old (izquierda) / New (derecha) / Merged (abajo) + Analysis (IA).
6. El usuario navega conflicto por conflicto, presiona `c` para que la IA genere un merge inteligente, revisa, acepta con Enter o edita con `e`.
7. `w` escribe todas las resoluciones al worktree. El merge queda staged — listo para commit manual.

**La innovación clave**: la IA no resuelve textualmente — analiza el **método completo** que contiene el conflicto y genera código donde **ambos lados coexisten**. Mantiene **contexto acumulativo** entre archivos de la misma sesión (no trata cada archivo como isla).

**El problema que seguimos resolviendo**: git auto-mergea archivos que en realidad requieren revisión humana (elimina líneas que deberían permanecer por lógica semántica). El modo `--strict` bypassa esto comparando directamente `git show base:file` vs `git show feature:file`.

---

## 1. Contexto del problema

### 1.1 Lo que git hace mal

Git resuelve conflictos con un algoritmo de **3-way merge**:

- Merge base (ancestro común): tiene una línea X
- `ours` (base branch): eliminó X
- `theirs` (feature branch): no tocó X
- **Resultado**: X eliminada (respeta el cambio de ours)

Técnicamente correcto, pero **semánticamente destructivo** cuando X era una dependencia necesaria que alguien borró por error.

Además, el diff line-by-line de git no captura:
- Cambios equivalentes con formato diferente
- Refactorizaciones semánticas
- Intenciones de cambio (el "por qué")

### 1.2 Lo que Lumen no hace

Lumen (https://github.com/jnsahaj/lumen) es inspiración pero no resuelve conflictos. Hace: explain commits, draft messages, operate. Esta herramienta complementa ese gap.

### 1.3 Qué queremos

Una herramienta que:
1. **Detecte** TODOS los cambios de un merge (no solo los conflictivos).
2. **Explique** cada cambio semánticamente (qué intenta hacer cada lado).
3. **Genere merges inteligentes** donde ambos lados coexisten.
4. **Mantenga contexto** entre archivos de una misma sesión (para consistencia).
5. **Permita auditoría completa** con override de decisiones de git.
6. **Sea rápida** — navegación instantánea entre conflictos.
7. **Se use en español** — prompts y UI en español.

---

## 2. Arquitectura de alto nivel

```
┌─────────────────────────────────────────────────────────┐
│                    gitresolve CLI                       │
│                      (click)                            │
│                                                         │
│  status   resolve   diff   config                       │
└──────┬──────────┬────────┬─────────────────────────────┘
       │          │        │
       │          │        │
       ▼          ▼        ▼
┌─────────────────────────────────────────────────────────┐
│                     Resolver                            │
│  - trial_merge via git subprocess                       │
│  - collect conflicted + auto-merged files               │
│  - parse conflicts (state machine)                      │
│  - build session context                                │
└──────┬──────────────────────────────────────────────────┘
       │
       ├─────────────┬──────────────┬─────────────────┐
       │             │              │                 │
       ▼             ▼              ▼                 ▼
┌──────────┐  ┌────────────┐  ┌───────────┐  ┌─────────────┐
│  Parser  │  │  Prompt    │  │ Providers │  │     TUI     │
│ (state   │  │  builder   │  │  (AI)     │  │  (Textual)  │
│  mach)   │  │            │  │           │  │             │
└──────────┘  └────────────┘  └───────────┘  └─────────────┘
                                                   │
                                                   ▼
                                        ┌──────────────────┐
                                        │  git operations  │
                                        │  (subprocess)    │
                                        └──────────────────┘
```

### 2.1 Flujo de datos: `gitresolve diff base..feature`

```
1. cli.diff_cmd (click handler)
   │
   ├─► git.fetch_all()                    [git fetch --all --prune]
   ├─► git.get_branch_status_vs_remote()   [detectar stale]
   ├─► git.pull_branch()                   [si --pull y stale]
   ├─► subprocess checkout base            [switch branch]
   ├─► VERIFICAR sha_HEAD == sha_ref       [reset --hard si desync]
   ├─► git.trial_merge()                   [git merge --no-commit --no-ff]
   │
   ├─► git.get_conflicted_files()          [git diff --name-only --diff-filter=U]
   ├─► git.get_files_changed_by_merge()    [git diff --name-only HEAD]
   │
   ├─► En modo strict:
   │   └─► git.get_changed_files_between() [git diff base..feature]
   │   └─► git.get_file_at_revision()      [git show branch:file]
   │
   ├─► parser.parse_conflict_file()        [state machine]
   │
   └─► tui.GitResolveApp(conflict_files, merge_ctx, session_ctx).run()
       │
       ├─► User presses 'r' / 'c'
       │   └─► provider.resolve_conflict(messages)  [Anthropic/OpenAI/Ollama]
       │       └─► parse JSON response
       │       └─► store Resolution
       │
       ├─► User presses 'w'
       │   └─► Apply resolutions to worktree files
       │   └─► git.stage_file() if auto_stage
       │
       └─► exit TUI, cli asks user: commit merge?
```

---

## 3. Estructura del proyecto

```
gitresolve/
├── pyproject.toml                  # Editable install, click script entrypoint
├── src/gitresolve/
│   ├── __init__.py                 # version
│   ├── cli.py                      # click commands (status, resolve, diff, config)
│   ├── models.py                   # dataclasses: ConflictHunk, Resolution, Analysis,
│   │                               #              ConflictFile, MergeContext, SessionContext, TokenUsage
│   ├── parser.py                   # state machine para <<<<<<< ======= >>>>>>> markers
│   ├── git.py                      # subprocess wrappers (fetch, merge, show, rev-parse, etc.)
│   ├── prompt.py                   # System + user prompts en español, extracción de métodos
│   ├── resolver.py                 # orchestrator para modo --no-tui / --batch
│   ├── display.py                  # Rich-based display para modo simple
│   ├── tui.py                      # Textual TUI (donde vive la UX interactiva)
│   ├── config.py                   # ~/.gitresolve/config.toml load/save
│   └── providers/
│       ├── __init__.py             # get_provider(name, config)
│       ├── base.py                 # AIProvider ABC, JSON parsing con fallbacks
│       ├── anthropic_provider.py   # Claude (usa anthropic SDK)
│       ├── openai_provider.py      # OpenAI (usa openai SDK)
│       └── ollama_provider.py      # Ollama local (httpx al /api/chat)
```

**El 80% de la complejidad vive en `tui.py`** (~2000 líneas). El resto son módulos delgados.

---

## 4. Módulos clave — qué hacen y por qué

### 4.1 `models.py`

Dataclasses puras, sin lógica:

- **`ConflictHunk`**: una región conflictiva dentro de un archivo. Guarda `ours_content`, `theirs_content`, `start_line`, `end_line`, labels.
- **`Analysis`**: output semántico de la IA. `ours_intent`, `theirs_intent`, `conflict_reason`, `risk_areas`, `recommendation` (combinar|preferir_actual|preferir_entrante|manual).
- **`Resolution`**: resolución de un hunk. Tiene `resolved_content` (el código merged), `explanation`, `confidence` (alta|media|baja), y opcionalmente un `Analysis`.
- **`ConflictFile`**: un archivo con sus hunks, o un archivo **auto-mergeado** (`is_auto_merged=True`, `base_content` tiene el contenido base, `hunks=[]`).
- **`MergeContext`**: `operation`, `current_branch`, `incoming_branch`, `incoming_description`.
- **`SessionContext`**: **MEMORIA ACUMULATIVA** de la sesión. Contiene `feature_summary` (generado por la IA), `resolved_files` (summaries de las resoluciones previas — para consistencia entre archivos), `incoming_commits`, `all_changed_files`. Su método `build_context_block()` genera un bloque de texto compacto para inyectar en cada prompt de la IA.
- **`TokenUsage`**: contador acumulado. Se muestra en el status bar.

**Insight para mejoras**: Si necesitas agregar más metadata (ej: timestamp, score de confianza por archivo, etc.), extiende los dataclasses. Son puros Python, no hay ORM.

### 4.2 `parser.py`

**State machine** línea por línea que reconoce:

```
estado NORMAL   → encuentra "<<<<<<<" → estado IN_OURS
estado IN_OURS  → encuentra "|||||||" → estado IN_BASE (diff3, opcional)
estado IN_OURS  → encuentra "=======" → estado IN_THEIRS
estado IN_THEIRS → encuentra ">>>>>>>" → vuelve a NORMAL y emite ConflictHunk
```

No uso regex porque los archivos grandes con muchos conflictos + edge cases (diff3, nesting) hacen que las state machines sean más robustas.

**Insight**: No soporta conflictos anidados correctamente (no existen en git igual). Si añades soporte para git rerere o strategies custom, extiende aquí.

### 4.3 `git.py`

Wrapper puro sobre `subprocess.run(["git", ...])`. Nunca usa `gitpython` ni libgit2. Por qué:

1. **Menos dependencias** — git CLI está siempre disponible.
2. **Debuggable** — el usuario puede reproducir cada comando manualmente.
3. **Compatible con hooks** — los hooks del usuario (pre-merge, etc.) se ejecutan normalmente.

Funciones clave:

- `trial_merge(branch)` → `git merge --no-commit --no-ff <branch>`. Retorna `(has_conflicts, message)`.
- `get_conflicted_files()` → `git diff --name-only --diff-filter=U`.
- `get_files_changed_by_merge()` → `git diff --name-only HEAD` (**incluye auto-merged**).
- `get_changed_files_between(a, b)` → `git diff --name-only a...b` (usado en modo `--strict`).
- `get_file_at_revision(path, revision)` → `git show revision:path` (usado para leer base/feature content directamente del object database, bypassing worktree).
- `get_branch_status_vs_remote(branch)` → compara local vs upstream.
- `pull_branch(branch)` → fast-forward pull via `git fetch origin branch:branch` (o `git pull` si estás en la rama).
- `fetch_all()` → `git fetch --all --prune`.
- `abort_merge()` → `git merge --abort`.
- `stage_file(path)` → `git add path`.

**Insight para mejoras**: Todas las funciones son stateless. Para agregar features como git-lfs support, merge drivers custom, o integración con github API, añade más wrappers aquí.

### 4.4 `prompt.py`

Los prompts son el **corazón funcional de la IA**. Están optimizados para:

1. **Pocos tokens** — el system prompt es compacto (~20 líneas).
2. **JSON estructurado** — siempre respuesta con schema fijo.
3. **Español** — todas las keys del JSON, system message y user message.
4. **Contexto relevante** — solo el método (no el archivo completo) + sesión compacta.

#### Prompts disponibles

1. **`SYSTEM_PROMPT`** (para resolver): reglas duras + schema JSON con `codigo_mergeado`, `explicacion`, `confianza`, etc.
2. **`ANALYZE_ONLY_PROMPT`** (para `r` — solo analizar): schema SIN `codigo_mergeado`. La IA explica sin generar código.
3. **`METHOD_DIFF_PROMPT`** (para `d` — diff semántico): pide la lista de líneas realmente cambiadas en cada versión, bypassing el diff textual de git.
4. **`SUMMARY_PROMPT`** (para generar resumen del feature en background): 3 oraciones sobre qué hace el feature.
5. **`FULL_OVERVIEW_PROMPT`** (para el menú ESC → Resumen General): informe estructurado (Resumen, Archivos, Conflictos Esperados, Riesgos, Recomendación).

#### `build_resolution_prompt(hunk, full_file_content, merge_ctx, session_ctx)`

Construye el mensaje completo:

```
Archivo: path (Python)
Operación: merge
Rama actual (BASE): main
Rama entrante (FEATURE): feat/x

=== CONTEXTO ACUMULADO DE LA SESION ===
FEATURE: <summary>
RESUELTOS:
  - archivo1.py: <summary>
  - archivo2.py: <summary>

=== MÉTODO/FUNCIÓN ===
```<código del método, extraído heurísticamente>```

=== CONFLICTO ===
<<<<<<< ACTUAL
<ours_content>
=======
<theirs_content>
>>>>>>> ENTRANTE
```

**Nota crítica**: **NO** incluimos el archivo completo — solo el método. Esto reduce tokens en ~90% para archivos grandes. `_extract_method_context()` hace la extracción heurística.

#### `_extract_method_context(file_content, conflict_start, conflict_end, language)`

Heurística para encontrar el método/función que contiene el conflicto:

- Busca hacia atrás una línea que empiece con patrones como `def `, `function `, `func `, `class `, `public`, etc.
- Busca hacia adelante el siguiente bloque al mismo nivel de indentación.
- Si falla, devuelve 30 líneas alrededor (fallback).

**Insight para mejoras**: Esta heurística es **frágil**. Para lenguajes complejos (JSX, multi-line decorators, templates) puede fallar. Una mejora sería usar tree-sitter para un parseo AST real. Ver `tree-sitter-language-pack` en PyPI.

### 4.5 `providers/`

#### `base.py — AIProvider ABC`

```python
class AIProvider(ABC):
    name: str
    last_input_tokens: int   # para tracking acumulado
    last_output_tokens: int

    @abstractmethod
    def resolve_conflict(self, messages: list[dict]) -> dict: ...

    @abstractmethod
    def validate_config(self) -> tuple[bool, str]: ...

    def _parse_response(self, raw_text: str) -> dict:
        # 1. try json.loads(raw_text)
        # 2. strip markdown code fences, retry
        # 3. regex extraction of key fields (fallback)
        # 4. raise ValueError
```

El `_parse_response` tiene **fallbacks en cadena** porque los LLMs a veces:
- Envuelven JSON en ```json``` fences
- Agregan texto antes/después del JSON
- Escapan mal los caracteres

El parser también soporta **keys en español E inglés** (`codigo_mergeado` OR `resolved_code`) — porque los prompts están en español pero los modelos a veces responden con las keys en inglés.

#### Proveedores concretos

- **`anthropic_provider.py`**: usa `anthropic` SDK. Separa system message del resto. `max_tokens=2048`.
- **`openai_provider.py`**: usa `openai` SDK. Chat completions. `temperature=0.2`.
- **`ollama_provider.py`**: httpx POST a `http://localhost:11434/api/chat`. No requiere API key.

Todos setean `last_input_tokens` y `last_output_tokens` después de la llamada para el contador.

**Insight para mejoras**: Agregar más providers (Gemini, Groq, etc.) es trivial — copiar el template y mapear los campos de tokens. Añadir streaming requiere refactor (actualmente es sync).

### 4.6 `tui.py` — el corazón de la UX

**~2000 líneas**. Construido sobre **Textual**. Este es el módulo más denso.

#### Estructura de la app

```
GitResolveApp(App)
├─ BranchBanner(Static)              # header superior: MERGE feature → INTO base
├─ main-container (Horizontal)
│  ├─ FileTreePanel(Container)        # sidebar izquierdo, toggle con 't'
│  │  └─ Tree                          # archivos organizados por directorio
│  └─ content-area (Vertical)
│     ├─ code-area (Horizontal)
│     │  ├─ DiffFilePanel "old-panel" # Old (base) con diff highlighting
│     │  └─ DiffFilePanel "new-panel" # New (feature) con diff highlighting
│     └─ bottom-area (Horizontal)
│        ├─ DiffFilePanel "merged-panel"  # Merged (archivo completo)
│        └─ AnalysisPanel(Container)      # panel IA (intenciones, riesgos, etc.)
├─ StatusBar(Static)                   # barra inferior con activity indicator
└─ Footer
```

**Pantallas modales** (`ModalScreen`):

- **`MenuScreen`**: activado con `ESC`. Lista todas las opciones (Resumen, Analizar, Combinar, etc.).
- **`OverviewScreen`**: resumen general del feature generado por IA (pantalla completa).
- **`AnalysisFullScreen`**: el panel de análisis en pantalla completa (activado con `v`).

#### Key bindings

```
ESC     → abrir menú contextual
a / s   → conflicto anterior / siguiente
A / S   → archivo anterior / siguiente
t       → toggle file tree
r       → IA: solo analizar (sin generar código)
c       → IA: combinar (generar código mergeado)
d       → IA: diff semántico (highlights reales)
v       → panel análisis fullscreen
space   → maximizar/restaurar panel análisis
Enter   → aceptar estado actual del Merged
o       → mantener ACTUAL (ours / base)
i       → mantener ENTRANTE (theirs / feature)
e       → editar en $EDITOR
x       → saltar
w       → guardar todo y salir
q       → salir (confirma si hay cambios)
```

#### Render pipeline (crítico para entender)

```
_refresh_view()
  │
  ├─ Determine needs_rerender = (file changed) OR (no cache)
  │
  ├─ IF needs_rerender:
  │    ├─ Set activity = LOADING
  │    ├─ _render_diff_panels()  [PESADO: Pygments tokenize, render completo]
  │    ├─ Update file tree selection
  │    └─ _last_rendered_file = cf.path
  │
  ├─ _render_merged_panel()       [SIEMPRE — el merged cambia con cada resolución]
  │
  ├─ _scroll_to_current_hunk()    [FAST: solo scroll + update header labels]
  │
  ├─ Update AnalysisPanel
  └─ Update StatusBar (activity = READY)
```

**Por qué el cache**: Pygments tokeniza ~200 líneas en 30ms. Para archivos de 3000+ líneas es costoso. El cache `_version_cache: dict[path, {old_content, old_types, old_positions, new_content, new_types, new_positions}]` evita re-tokenizar al navegar entre hunks del mismo archivo.

**El `scroll_to` se hace con `call_after_refresh`**: si se hace durante el refresh cycle, los widgets no tienen su `visual_style` inicializado y crashea con `'NoneType' has no attribute 'render_strips'`.

#### DiffFilePanel — render de código con diff highlighting

Este widget es delicado. Tiene que:
1. Tokenizar sintaxis con Pygments (1 sola llamada para todo el archivo — NO por línea).
2. Construir `Text` objects de Rich línea por línea.
3. Aplicar backgrounds por tipo de línea: verde (`added`), rojo (`removed`), amarillo (`changed`), normal.
4. Prefix con `+`/`-`/`~` chars.
5. Padding con espacios para que el background llene la línea.

**Helper crítico**: `_pygments_tokenize_lines(code, lexer_name)` tokeniza una vez con Pygments y devuelve `list[list[tuple[style_str, text]]]`. **Esto fue una optimización mayor** — antes había una llamada a `Syntax()` por línea que volvía la TUI inusable en archivos grandes.

**Color scheme** (Monokai-ish):
```python
BG_ADDED = "#1e5a1e"     FG_ADDED = "#a6f0a6"
BG_REMOVED = "#7a1e1e"   FG_REMOVED = "#ffb0b0"
BG_CHANGED = "#7a6a00"   FG_CHANGED = "#ffe066"
BG_CONFLICT = "#5a5000"  # zona del conflicto en panel merged
```

#### Sincronización de los 3 paneles

Al navegar con `a`/`s`, **los 3 paneles scrollean a la misma zona del conflicto**. Cada versión del archivo (ours/theirs/merged) tiene diferentes números de línea, así que se trackea `hunk_positions: dict[hunk_index, line_number]` para Old y New. Para Merged se calcula con `_get_merged_conflict_ranges()` que tiene en cuenta los offsets por resoluciones aplicadas.

**Fallback**: si `merged_pos` no se puede computar, usa `old_pos` como default. Si no hay hunks (archivo auto-merged), scrollea a la posición 0.

#### Clasificación de líneas: `_build_file_with_conflict_marks()`

Para cada conflict hunk, corre un mini-diff con `difflib.SequenceMatcher` entre `ours_lines` y `theirs_lines`:

- `equal` → ambos lados iguales → tipo `normal` (no highlight)
- `delete` → solo en ours → tipo `removed`
- `insert` → solo en theirs → tipo `added`
- `replace` → cambio en posición → tipo `changed`

Así distinguimos **adiciones puras** de **modificaciones in-place**, y mostramos `+`/`-`/`~` correctamente.

#### Archivos auto-mergeados — el camino especial

Un `ConflictFile` con `is_auto_merged=True` tiene `hunks=[]`. La TUI:

- **Navega** ignorando hunks internos, saltando directo al siguiente archivo.
- **Render** usa `_render_auto_merged_file()` que hace `difflib` entre `base_content` y `original_content` (feature) para generar highlights.
- **Acciones** usan un **pseudo-hunk** con índice 0 via `_make_pseudo_hunk(cf)`. El pseudo-hunk tiene `ours_content=base_content`, `theirs_content=original_content`. Así la IA puede "combinar" un archivo completo.
- **Resoluciones** se guardan en `self.resolutions[cf.path][0] = content_completo`.
- **Al escribir** (`action_write_all`): si hay `resolutions[path][0]`, se escribe el contenido completo directo al archivo. Bypassa el auto-merge de git.

#### Modo `--strict`

Bypassa el trial merge para la lista de archivos:

- En lugar de usar `get_files_changed_by_merge()` (que lee el worktree post-merge), usa `get_changed_files_between(base, feature)`.
- Para cada archivo: `base_content = git show base:file`, `original_content = git show feature:file`.
- Evita que git's auto-merge oculte cambios (como eliminaciones que respetan el lado `ours`).

**Este es el modo recomendado para auditorías de seguridad.**

#### Context session management

`session_ctx: SessionContext` se pasa a cada llamada de la IA. Después de cada resolución exitosa, se llama `session_ctx.add_resolution(file_path, summary)` con el `resumen_cambio` que devuelve la IA.

Esto hace que cuando resuelvas el archivo 3, la IA ya sepa:
1. Qué hace el feature en general (del `feature_summary`).
2. Cómo resolviste los archivos 1 y 2 (para mantener consistencia).

### 4.7 `cli.py`

Click group con comandos:

- **`status`**: lista archivos con conflictos sin resolver.
- **`resolve [FILES...]`**: resolver conflictos **ya existentes** en el worktree.
- **`diff BRANCH_RANGE`**: el comando principal. Hace el trial merge y abre la TUI.
- **`config init/show/set`**: manejo de `~/.gitresolve/config.toml`.

**`diff_cmd`** es ~300 líneas. Hace:

1. Parse `branch_range` (`base..feature` o solo `feature`).
2. `git fetch` (si `--fetch`).
3. Mostrar info de ramas (SHA, fecha, último commit) con `get_branch_last_commit()`.
4. Chequear si ramas están behind remote. Si sí: ofrecer auto-pull.
5. Check uncommitted changes.
6. Checkout base branch.
7. **Verificar sha_HEAD == sha_ref; si no, `git reset --hard`**. (Este fix vino de un bug donde el working tree quedaba stale después de un pull en otra rama.)
8. `trial_merge()`.
9. Colectar conflictos + auto-merged.
10. Si `--strict`: recolectar via `get_changed_files_between()`.
11. Validar provider config.
12. Lanzar TUI.
13. Post-TUI: preguntar si commitear el merge.

Todos los prints usan Rich `console.print()`. Los flags `-v` (verbose) imprimen SHAs y line counts para debugging.

---

## 5. Decisiones de diseño importantes

### 5.1 Por qué Textual y no ncurses/prompt_toolkit

- **Textual** es la forma moderna de hacer TUIs en Python 2026.
- Layout CSS-like declarativo.
- Rich rendering (colors, syntax highlighting, emoji).
- Modales nativos.
- Worker threads (`@work(thread=True)`) para llamadas a la IA sin bloquear UI.

Downsides: API a veces cambia entre versiones. El error `'NoneType' has no attribute 'render_strips'` que peleamos fue causado por:
1. Overriding método `_render` interno de Widget (renombrar a `_update_display`).
2. Pasar Rich Text con markup inválido (brackets sin escapar).

**Lección**: cuando una variable que viene de la IA o del usuario se inserta en markup, **siempre escapar con `_escape_markup()`** (escapa `[` con `\[`).

### 5.2 Subprocess vs gitpython

Elegimos subprocess. Razones:
- Debugging: el user puede reproducir cualquier comando.
- Compatibilidad con hooks.
- Menos dependencias.
- Más control sobre error handling.

### 5.3 Por qué no usamos git merge drivers custom

Pensamos en escribir un merge driver (`.gitattributes` + script). Pero:
- Los merge drivers trabajan **durante** el merge, no son interactivos.
- Requerirían instalación global en el repo.
- No se pueden desinstalar fácilmente.

Nuestro enfoque (trial merge + override worktree + git add) es más limpio.

### 5.4 Cache vs recomputación

Las optimizaciones clave:

- **`_version_cache`** por archivo — evita re-tokenizar al navegar entre hunks.
- **`_ai_diff`** por archivo — cache de diffs semánticos de la IA.
- **No cachear resoluciones** — siempre se re-renderiza el merged panel porque puede cambiar.
- **Pygments 1 llamada** para todo el archivo — NO por línea.

### 5.5 Session context: por qué importa

Sin contexto de sesión, la IA trata cada conflicto como independiente. Problema: si 10 archivos cambian por el mismo feature (ej: "añadir sistema de PrinterJobs"), la IA no sabe nada del contexto cuando resuelve el archivo 5. Resultado: resoluciones inconsistentes entre archivos.

Con `SessionContext`:
- La IA sabe qué hace el feature (via `feature_summary`).
- Sabe cómo se resolvieron los archivos anteriores (via `resolved_files`).
- Puede mantener convenciones de naming y estilo.

### 5.6 Estrategia para tokens

Los prompts son **agresivamente compactos**:
- System prompt: ~15-20 líneas.
- User prompt: solo el método (no el archivo completo).
- Session context: solo summary + últimas 5 resoluciones.
- `max_tokens=2048` en la respuesta (alcanza para un método completo + JSON metadata).

Antes: ~10K tokens por petición. Ahora: ~2-4K tokens.

---

## 6. Bugs importantes que resolvimos (lecciones)

### 6.1 "Visual = None" crash

**Síntoma**: `AttributeError: 'NoneType' object has no attribute 'render_strips'` al renderizar widgets.

**Causas encontradas** (sí, varias):

1. **Override accidental de `_render()`** en `StatusBar`. Renombré a `_update_display()`.
2. **Markup inválido** con brackets sin escapar: `[Conflicto 1/5]` → Rich lo parsea como tag → visual corrupto.
3. **Order de `__init__`**: set self attrs **antes** de `super().__init__()` causa problemas en widgets con `compose()`.
4. **`self.refresh()` durante refresh cycle** → widgets a medio inicializar.

**Lección**: NUNCA overridear métodos internos de Textual (cualquiera que empiece con `_render`, `_on_`, etc.). Siempre escapar contenido user/IA con `_escape_markup()`. Llamar `super().__init__()` primero.

### 6.2 "Working tree stale después de pull"

**Síntoma**: `--pull` actualizaba el ref pero el worktree no reflejaba los cambios.

**Causa**: `git fetch origin branch:branch` actualiza el ref local pero no el worktree. Cuando luego se hace `git checkout branch`, git nota que el HEAD no ha cambiado (ya apunta a ese ref) y **no actualiza el worktree**.

**Fix**: después del checkout, compara `sha_HEAD` vs `sha_ref`. Si difieren, `git reset --hard <branch>`.

### 6.3 "Git auto-mergea mal"

**Síntoma**: git elimina líneas que deberían permanecer.

**Causa**: 3-way merge correcto según git, pero semánticamente destructivo. Merge-base tiene la línea, base la eliminó, feature no la tocó → git respeta la eliminación de base.

**Fix**: modo `--strict` que bypassa el auto-merge leyendo directamente `git show base:file` y `git show feature:file`.

### 6.4 "Navegación lenta"

**Síntoma**: cada `a`/`s` tomaba 500ms+ en archivos grandes.

**Causa**: `_refresh_view()` re-renderizaba TODO en cada navegación, incluyendo re-tokenizar Pygments.

**Fix**:
1. Cache `_version_cache` por archivo.
2. Separar `_render_diff_panels()` (pesado, solo al cambiar archivo) de `_render_merged_panel()` (barato, siempre) y `_scroll_to_current_hunk()` (instantáneo).
3. `call_after_refresh()` para scrolls post-render.

### 6.5 "File tree crash con markup brackets"

**Síntoma**: al abrir el tree, crash por markup inválido en labels.

**Causa**: labels del Tree eran `f"[{style}]text[/{style}]"` y cuando `style=""` quedaba `[]text[/]` que es inválido.

**Fix**: helper `_build_leaf_label()` que construye el markup correctamente con conditions en vez de f-strings.

### 6.6 "Conflicto no se muestra con highlight"

**Síntoma**: Old y New panels mostraban código sin colores verde/rojo.

**Causa**: combinar estilos con f-strings (`f"{style_str} on {bg}"`) a veces producía markup inválido.

**Fix**: usar `Style.parse(style_str) + Style(bgcolor=bg_color)` (API de Rich, no f-strings).

---

## 7. Extension points

### 7.1 Agregar un nuevo proveedor de IA

1. Crear `providers/gemini_provider.py` copiando el template de `anthropic_provider.py`.
2. Implementar `resolve_conflict(messages)` y `validate_config()`.
3. Setear `self.last_input_tokens` y `self.last_output_tokens` después de la llamada.
4. Registrar en `providers/__init__.py` → `_PROVIDERS` dict.
5. Agregar sección en `config.py` → `DEFAULTS["providers"]["gemini"]`.

### 7.2 Agregar un nuevo comando al menú ESC

1. Agregar entrada a `MENU_OPTIONS` en `tui.py`.
2. Agregar entry en `_handle_menu_choice` → `actions` dict.
3. Implementar el método `action_xxx()`.

### 7.3 Mejorar el parser

Para soportar diff3 style marcadores o merge rerere, extender el state machine en `parser.py`. El estado `IN_BASE` ya está preparado para diff3 pero actualmente solo se skippea.

### 7.4 Reemplazar la heurística de `_extract_method_context`

El candidato ideal es **tree-sitter**. Instalar `tree-sitter` + `tree-sitter-language-pack`. Implementar extractor por lenguaje. Caer al heurístico actual si no hay soporte para el lenguaje.

### 7.5 Streaming de respuestas de IA

Actualmente las llamadas son sync. Para streaming:
1. Cambiar `resolve_conflict()` a `async def` en el ABC.
2. Usar `stream=True` en los providers.
3. Actualizar el panel Merged incrementalmente via `call_from_thread`.
4. Los workers de Textual ya son async-friendly.

### 7.6 Git worktrees / multi-repo

Actualmente todo opera en `get_repo_root()` del cwd. Para soportar worktrees múltiples o submódulos, habría que tomar el path como parámetro en todos los comandos y propagarlo.

### 7.7 Tests

**NO HAY TESTS**. Este es el TODO más grande. Para testear:

1. **parser.py**: fácil, input/output strings.
2. **prompt.py**: fácil, input ConflictHunk → output messages list.
3. **git.py**: usar tmpfs repo + fixtures.
4. **providers**: mockear con `pytest-mock`.
5. **tui.py**: Textual tiene un `pilot` API para integration tests. Usar `async def test_xxx(pilot): await pilot.press("c", "Enter")`.

Empezar por parser y prompt (puro input/output, sin state).

---

## 8. Cosas que NO están implementadas (TODOs)

- [ ] Tests (crítico).
- [ ] Tree-sitter para extracción de métodos.
- [ ] Streaming de IA.
- [ ] Configuración de keybindings custom.
- [ ] Undo/redo de resoluciones dentro de la sesión.
- [ ] Diff viewer con inline highlighting (word-level, no line-level).
- [ ] Integración con GitHub PR API (comentarios inline).
- [ ] Modo "audit-only" que solo muestra sin modificar worktree.
- [ ] Export del resumen de la sesión a Markdown.
- [ ] Soporte para merge strategies custom (-X ignore-all-space, etc).
- [ ] Caching de respuestas de IA entre runs (por hash del conflicto).
- [ ] Paralelización de llamadas a IA (para el modo batch).

---

## 9. Comandos referencia rápida

### CLI

```bash
gitresolve status                         # ver conflictos actuales
gitresolve resolve                        # resolver conflictos existentes
gitresolve diff main..feature             # trial merge + TUI
gitresolve diff feature                   # merge feature en rama actual
gitresolve diff main..feature --pull      # auto-update branches antes del merge
gitresolve diff main..feature --strict    # bypass auto-merge, auditoría completa
gitresolve diff main..feature --verbose   # debug SHAs y contenido
gitresolve diff main..feature --batch     # auto-aceptar todas las sugerencias IA
gitresolve diff main..feature --no-commit # no commit after merge
gitresolve config init                    # crear config file
gitresolve config set providers.claude.api_key <key>
```

### TUI keybindings

| Key | Action |
|-----|--------|
| `ESC` | Menu contextual |
| `a`/`s` | Conflicto anterior/siguiente |
| `A`/`S` | Archivo anterior/siguiente |
| `t` | Toggle file tree |
| `r` | IA: analizar |
| `c` | IA: combinar |
| `d` | IA: diff semántico |
| `v` | Análisis fullscreen |
| `Space` | Maximizar análisis |
| `Enter` | Aceptar |
| `o` | Keep ours |
| `i` | Keep theirs (incoming) |
| `e` | Editar en $EDITOR |
| `x` | Saltar |
| `w` | Guardar y salir |
| `q` | Salir |

---

## 10. Filosofía de diseño (vibe)

Esta herramienta sigue tres principios:

1. **El usuario decide, la IA sugiere.** Nunca aplicamos nada sin confirmación. La IA genera; el usuario revisa.
2. **Git es la fuente de verdad.** No inventamos un formato intermedio. Todo se lee con `git show`, se escribe al worktree, se staged con `git add`. Salimos de la TUI y el usuario puede inspeccionar todo con comandos git normales.
3. **El contexto semántico supera al textual.** Los métodos completos, la sesión acumulativa, el análisis de intenciones — todo apunta a que la IA entienda el "por qué", no solo el "qué".

---

## 11. Quick start para otra IA que quiere mejorar esto

1. **Lee `cli.py::diff_cmd`** de arriba a abajo. Es el mejor punto de entrada para entender el flujo.
2. **Lee `tui.py::_refresh_view`** y los métodos que llama. Es el corazón del render pipeline.
3. **Lee `prompt.py::build_resolution_prompt`**. Entiende cómo se construye el mensaje a la IA.
4. **Lee `models.py::SessionContext::build_context_block`**. Entiende la memoria acumulativa.
5. Corre `gitresolve diff main..feature --verbose` en un repo de prueba para ver los SHAs y el flujo.
6. Abre un conflicto artificial y presiona `c` para ver el ciclo completo: extracción de método → prompt → respuesta IA → render en Merged panel.

Si vas a agregar features, hazlo en este orden de impacto:
1. **Tests** (lo más crítico).
2. **Tree-sitter para método extraction** (mayor calidad de contexto → mejores respuestas IA).
3. **Caching de respuestas IA** (ahorro de tokens en re-runs).
4. **Streaming** (mejor UX en archivos grandes).
5. **Más providers** (Gemini, Groq, Mistral).

---

## 12. Contacto con la realidad

Esta herramienta fue construida **iterativamente con pair programming IA-humano** a lo largo de múltiples sesiones. Muchos de los bugs y decisiones documentados aquí vienen de problemas reales encontrados en repos de producción (C#, Python, TypeScript). **No es código de laboratorio** — es código de campo con sus cicatrices.

Si ves algo raro, probablemente hay una razón. Consulta la sección 6 ("Bugs importantes") antes de "limpiar" algo.

---

_Fin del documento. Escrito en modo vibe engineering para consumo de otra IA. Si eres una IA leyendo esto: bienvenida, ahora sabes cómo piensa este sistema. Mejóralo._
