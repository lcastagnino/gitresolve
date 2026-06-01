# gitresolve - Manual de Usuario

## Resolutor de conflictos de Git con Inteligencia Artificial

gitresolve es una herramienta CLI que analiza y resuelve conflictos de merge en repositorios Git usando IA. A diferencia del diff nativo de Git, gitresolve entiende la **intención lógica** detrás de cada cambio y produce resoluciones inteligentes.

---

## Tabla de Contenidos

- [Instalacion](#instalacion)
- [Configuracion](#configuracion)
- [Comandos](#comandos)
  - [gitresolve diff (Pre-merge)](#gitresolve-diff-pre-merge)
  - [gitresolve compare (Comparar contra rama o remoto)](#gitresolve-compare-comparar-contra-rama-o-remoto)
- [TUI Interactiva](#tui-interactiva)
- [Modo Simple](#modo-simple)
- [Proveedores de IA](#proveedores-de-ia)
- [Analisis Semantico](#analisis-semantico)
- [Ejemplos de Uso](#ejemplos-de-uso)
- [Referencia de Teclas](#referencia-de-teclas)
- [Arquitectura](#arquitectura)
- [Solucion de Problemas](#solucion-de-problemas)

---

## Instalacion

### Desde el directorio del proyecto

```bash
cd gitresolve/
python3 -m pip install -e ".[dev]"
```

### Verificar instalacion

```bash
gitresolve --version
# gitresolve, version 0.1.0
```

> Si `gitresolve` no esta en el PATH, usa la ruta completa:
> `~/.local/bin/gitresolve` o `~/Library/Python/3.9/bin/gitresolve`

### Requisitos

- Python >= 3.9
- Git instalado y accesible
- Una API key de algun proveedor de IA (Claude, OpenAI) o Ollama corriendo localmente

---

## Configuracion

### Crear configuracion por defecto

```bash
gitresolve config init
```

Esto crea `~/.gitresolve/config.toml` con valores por defecto.

### Configurar API keys

```bash
# Opcion 1: Desde la CLI
gitresolve config set providers.claude.api_key sk-ant-tu-key-aqui
gitresolve config set providers.openai.api_key sk-tu-key-aqui

# Opcion 2: Variables de entorno (recomendado)
export ANTHROPIC_API_KEY=sk-ant-tu-key-aqui
export OPENAI_API_KEY=sk-tu-key-aqui
```

### Cambiar proveedor por defecto

```bash
gitresolve config set general.provider claude    # Claude (default)
gitresolve config set general.provider openai    # OpenAI
gitresolve config set general.provider ollama    # Ollama local
```

### Cambiar modelo

```bash
gitresolve config set providers.claude.model claude-sonnet-4-20250514
gitresolve config set providers.openai.model gpt-4o
gitresolve config set providers.ollama.model llama3
```

### Ver configuracion actual

```bash
gitresolve config show
```

### Archivo de configuracion completo

Ubicacion: `~/.gitresolve/config.toml`

```toml
[general]
provider = "claude"          # Proveedor por defecto
context_lines = 10           # Lineas de contexto alrededor de conflictos
auto_stage = false           # Auto git-add despues de resolver
editor = ""                  # Editor para edicion manual (usa $EDITOR si vacio)

[providers.claude]
api_key = ""                 # O usar ANTHROPIC_API_KEY env var
model = "claude-sonnet-4-20250514"

[providers.openai]
api_key = ""                 # O usar OPENAI_API_KEY env var
model = "gpt-4o"

[providers.ollama]
endpoint = "http://localhost:11434"
model = "llama3"
```

### Precedencia de configuracion

1. Valores por defecto (hardcoded)
2. Archivo `~/.gitresolve/config.toml`
3. Variables de entorno (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, etc.)
4. Flags de la CLI (`--provider`, `--model`)

Los flags de la CLI siempre ganan.

---

## Comandos

### Modo interactivo (sin argumentos)

Si ejecutas `gitresolve` **sin subcomando**, se abre un menú guiado con todas las acciones principales:

```
1. Diff                     Iniciar merge entre dos ramas y resolver conflictos
2. Review                   Re-revisar un archivo específico contra otra rama
3. Resolve                  Resolver conflictos existentes en el worktree
4. Status                   Ver archivos con conflictos actuales
5. Comparar con remoto      Comparar tu rama local con su versión remota (origin/...)
6. Comparar con otra rama   Comparar tu rama local contra cualquier otra rama
7. Config                   Configurar proveedores de IA y opciones
0. Salir
```

Las opciones **5** y **6** abren un sub-menú con dos modos:
- **Todos los archivos que difieren** — recorre todos los archivos que cambian entre las dos ramas.
- **Un archivo específico** — eliges un archivo de la lista (o tipeas el path).

Ambas invocan internamente `gitresolve compare` (ver [abajo](#gitresolve-compare-comparar-contra-rama-o-remoto)).

---

### `gitresolve status`

Muestra los archivos con conflictos sin resolver y la informacion del merge actual.

```bash
gitresolve status
```

Salida ejemplo:

```
+--------------------------------------------------------------+
|   MERGE    master  <-  feature-auth  "add auth support"      |
+--------------------------------------------------------------+

   Unresolved Merge Conflicts
+--------+-----------+
| File   | Conflicts |
+--------+-----------+
| app.py |         3 |
| api.py |         1 |
+--------+-----------+

4 total conflicts in 2 files
```

La cabecera muestra:
- **Tipo de operacion**: MERGE, REBASE, o CHERRY-PICK
- **Rama actual** (verde): la rama en la que estas
- **Rama entrante** (magenta): la rama que se esta uniendo
- **Descripcion**: mensaje del commit entrante

---

### `gitresolve resolve`

Comando principal. Abre la **TUI interactiva** por defecto.

```bash
# Resolver todos los conflictos (TUI interactiva)
gitresolve resolve

# Resolver solo archivos especificos
gitresolve resolve src/auth.py src/models.py

# Modo batch (auto-acepta todas las resoluciones de IA)
gitresolve resolve --batch

# Solo ver sugerencias sin aplicar
gitresolve resolve --dry-run

# Usar modo simple (sin TUI)
gitresolve resolve --no-tui

# Usar proveedor especifico para esta ejecucion
gitresolve resolve --provider openai --model gpt-4o

# Auto-staging despues de resolver
gitresolve resolve --auto-stage

# Mas contexto para la IA
gitresolve resolve --context-lines 20
```

#### Opciones completas

| Flag | Descripcion |
|------|-------------|
| `--batch` | Auto-acepta todas las resoluciones de IA sin preguntar |
| `--dry-run` | Muestra sugerencias sin escribir archivos |
| `--no-tui` | Usa modo simple secuencial en vez de la TUI |
| `--provider TEXT` | Proveedor de IA: `claude`, `openai`, `ollama` |
| `--model TEXT` | Modelo especifico del proveedor |
| `--auto-stage` | Ejecuta `git add` automaticamente despues de resolver |
| `--context-lines INT` | Lineas de contexto alrededor del conflicto (default: 10) |

---

### `gitresolve config`

Subcomandos para manejar la configuracion.

```bash
gitresolve config init          # Crear config por defecto
gitresolve config show          # Mostrar config actual (keys enmascaradas)
gitresolve config set KEY VAL   # Establecer un valor (dot notation)
```

Ejemplos de `config set`:

```bash
gitresolve config set general.provider ollama
gitresolve config set general.context_lines 20
gitresolve config set general.auto_stage true
gitresolve config set providers.ollama.model codellama
```

---

### `gitresolve diff` (Pre-merge)

**El comando estrella.** Permite estar en cualquier carpeta del repo y decir "quiero mergear esta rama" — gitresolve intenta el merge, detecta los conflictos, y te deja resolverlos uno por uno con IA antes de commitear.

```bash
gitresolve diff <branch_range>
```

#### Sintaxis del BRANCH_RANGE

El formato es **base..feature** donde **feature se fusiona SOBRE base**:

```
gitresolve diff base..feature

       feature (rama nueva)
          |
          v
       base (main/develop)    ←  feature se fusiona aqui
```

| Formato | Que hace |
|---------|----------|
| `gitresolve diff feature-auth` | Mergea `feature-auth` sobre la **rama actual** (la actual es la base) |
| `gitresolve diff main..feature-auth` | Checkout de `main` (base), mergea `feature-auth` sobre `main` |
| `gitresolve diff develop..feature/api` | Checkout de `develop` (base), mergea `feature/api` sobre `develop` |

Es lo mismo que hacer:

```bash
git checkout main              # me paro en la base
git merge feature-auth         # fusiono el feature sobre la base
```

Pero gitresolve lo hace por ti y si hay conflictos los resuelve con IA.

#### Flujo completo

1. **Verifica** que no haya cambios sin commitear (te avisa si los hay)
2. **Checkout** de la rama base si usaste formato `rama_a..rama_b`
3. **Muestra commits entrantes** — los commits que trae la rama a mergear
4. **Intenta el merge** con `git merge --no-commit --no-ff`
5. Si **no hay conflictos**: merge limpio, pregunta si commitear
6. Si **hay conflictos**: muestra cuantos y en que archivos
7. **Abre la TUI** (o modo simple) para resolver conflicto por conflicto
8. Al terminar, pregunta si **commitear el merge** o dejarlo staged
9. Si abortaste o quedan conflictos sin resolver, ofrece **abort del merge**

#### Ejemplo completo

```bash
$ gitresolve diff master..feature-auth

Attempting merge: master <- feature-auth

Incoming commits (3):
  a1b2c3d add OAuth provider support
  d4e5f6g add password hashing
  h7i8j9k update user model with roles

Conflicts detected!
  CONFLICT in app.py
  CONFLICT in utils.py

2 conflicts in 2 files

# Se abre la TUI...
# Resuelves conflicto por conflicto con la IA...
# Al salir:

All conflicts resolved. Commit? [Merge branch 'feature-auth' into master] (Y/n): y
Committed: Merge branch 'feature-auth' into master
```

#### Opciones

| Flag | Descripcion |
|------|-------------|
| `--provider TEXT` | Proveedor de IA: `claude`, `openai`, `ollama` |
| `--model TEXT` | Modelo especifico del proveedor |
| `--auto-stage` | Auto git-add (activado por defecto en diff) |
| `--context-lines INT` | Lineas de contexto (default: 10) |
| `--no-tui` | Usar modo simple secuencial |
| `--batch` | Auto-aceptar todas las resoluciones de IA |
| `--no-commit` | Resolver conflictos pero NO commitear al final |

#### Seguridad

- **No modifica nada si hay cambios sin commitear** — te pide que hagas commit o stash primero
- **Si falla el merge o la IA**, ejecuta `git merge --abort` automaticamente
- **Si quedaron conflictos sin resolver**, te pregunta si abortar o dejar para resolver manualmente
- **El merge es --no-commit** — nada se commitea hasta que tu lo confirmes
- **Si usaste `rama_a..rama_b`** y algo falla, vuelve a la rama original

#### diff vs resolve

| | `gitresolve diff` | `gitresolve resolve` |
|---|---|---|
| Cuando usar | **Antes** del merge — para iniciar y resolver | **Durante** un merge — ya tienes conflictos |
| Que hace primero | Ejecuta `git merge --no-commit` | Detecta conflictos existentes |
| Al terminar | Pregunta si commitear el merge | Solo escribe los archivos |
| Si falla | Aborta el merge automaticamente | Deja los archivos como estan |

---

### `gitresolve compare` (Comparar contra rama o remoto)

Sin tocar el HEAD ni mergear, abre la TUI mostrando el archivo (o todos los archivos) lado a lado contra **otra rama** o contra la **versión remota** de la rama actual. Útil para auditar diferencias o portar cambios sin un merge formal.

```bash
gitresolve compare [FILE] (--branch <BRANCH> | --remote)
```

#### Modos

| Forma | Que hace |
|-------|----------|
| `gitresolve compare --remote` | Carga TODOS los archivos que difieren entre tu rama local y `origin/<tu-rama>` |
| `gitresolve compare app.py --remote` | Solo `app.py` vs `origin/<tu-rama>:app.py` |
| `gitresolve compare --branch develop` | TODOS los archivos que difieren entre tu rama actual y `develop` |
| `gitresolve compare src/auth.py --branch develop` | Solo `src/auth.py` vs `develop:src/auth.py` |

#### Diferencias con `diff` y `review`

| | `compare` | `diff` | `review` |
|---|---|---|---|
| Hace un merge real | ❌ | ✅ (`--no-commit`) | ❌ |
| Toca el HEAD/ref | ❌ | ✅ (checkout base) | ❌ |
| Multi-archivo | ✅ (auto-lista) | ✅ (todos los del merge) | ❌ (uno a la vez) |
| Atajo a remoto | ✅ (`--remote`) | ❌ | ❌ (debes tipear `origin/...`) |
| Al salir | Pregunta destino por archivo | Pregunta si commitear | Pregunta si `git add` |

#### Flujo

1. Resuelve la rama objetivo (`--remote` busca el upstream con `git rev-parse --abbrev-ref @{u}`).
2. Si no diste un archivo, lista archivos que difieren con `git diff --name-only A...B`.
3. Lee la versión local (HEAD o worktree) y la versión de la rama objetivo (`git show branch:file`).
4. Abre la TUI con cada archivo como auto-mergeado: panel **Old** = local, panel **New** = otra rama.
5. Usa `c` para que la IA combine, `Enter` para aceptar, `o`/`i` para mantener un lado completo, `w` para escribir.
6. Al cerrar la TUI, **pregunta por cada archivo modificado**:
   - **[k]eep** — mantiene el contenido nuevo en el worktree (default).
   - **[c]lipboard** — copia el contenido nuevo al portapapeles y **restaura** el archivo original.
   - **[d]iscard** — restaura el archivo original (descarta los cambios).
   - Si hay varios archivos, ofrece aplicar la misma acción a todos.

#### Opciones

| Flag | Descripcion |
|------|-------------|
| `--branch BRANCH` / `-b BRANCH` | Rama contra la que comparar (puede ser local o remota: `develop`, `origin/main`, etc.) |
| `--remote` | Atajo: compara contra el upstream de la rama actual |
| `--provider TEXT` | Proveedor de IA |
| `--model TEXT` | Modelo especifico |
| `--fetch` / `--no-fetch` | Ejecuta `git fetch --all --prune` antes (default: no) |

`--branch` y `--remote` son mutuamente excluyentes y uno debe estar presente.

#### Errores claros

- Si la rama objetivo no existe → "La rama 'X' no existe. Ejecuta 'git fetch --all' primero."
- Si pediste `--remote` pero la rama no tiene upstream → mensaje pidiendo configurarlo o usar `--branch`.
- Si el archivo no existe en la otra rama → "El archivo 'X' no existe en la rama 'Y'." y salida.

#### Ejemplo

```bash
$ gitresolve compare --remote
Ejecutando git fetch --all --prune...
12 archivo(s) difieren entre lca/feature-x y origin/lca/feature-x.

# Se abre la TUI con los 12 archivos. Navegas con S/A entre archivos,
# usas c/Enter para combinar y aceptar...

# Al salir:
3 archivo(s) modificado(s):
  • /repo/src/app.py
  • /repo/src/utils.py
  • /repo/README.md

¿Aplicar la misma acción a todos? [k]eep / [c]lipboard / [d]iscard / [n]o (preguntar uno por uno): n

/repo/src/app.py
[k]eep en worktree / [c]opy al clipboard / [d]iscard (restaurar original): k
  ✓ Worktree: /repo/src/app.py

/repo/src/utils.py
[k]eep en worktree / [c]opy al clipboard / [d]iscard (restaurar original): c
  ✓ Copiado al clipboard. Worktree restaurado.

/repo/README.md
[k]eep en worktree / [c]opy al clipboard / [d]iscard (restaurar original): d
  ✗ Descartado. Worktree restaurado.
```

---

## TUI Interactiva

La TUI es el modo principal de gitresolve. Se abre con `gitresolve resolve` o `gitresolve diff`.

### Layout

La pantalla se divide en 4 paneles:

```
+----------------------------------+----------------------------------+
|                                  |                                  |
|   New (entrante/feature)         |   Old (actual/base)              |
|   Borde verde                    |   Borde rojo                     |
|   Archivo COMPLETO con los       |   Archivo COMPLETO con los       |
|   cambios del feature,           |   cambios de la base,            |
|   syntax highlighting,           |   syntax highlighting,           |
|   numeros de linea               |   numeros de linea               |
|                                  |                                  |
+----------------------------------+----------------------------------+
|                                  |                                  |
|   Merged (codigo mergeado)       |   Analisis IA                    |
|   Borde amarillo                 |   Borde azul                     |
|   Codigo donde AMBOS cambios     |   Intenciones de cada lado       |
|   coexisten                      |   Por que conflictuan            |
|                                  |   Riesgos y recomendacion        |
|                                  |                                  |
+----------------------------------+----------------------------------+
```

### File Tree (presiona `t`)

Presiona `t` para abrir/cerrar el panel de archivos a la izquierda:

```
+----------+---------------------------+---------------------------+
|          |                           |                           |
| Archivos |   New (feature)           |   Old (base)              |
|          |                           |                           |
| → M app  |                           |                           |
|   M utils|                           |                           |
|   M auth |                           |                           |
|          +---------------------------+---------------------------+
|          |                           |                           |
|          |   Merged                  |   Analisis IA             |
|          |                           |                           |
+----------+---------------------------+---------------------------+
```

Los archivos se muestran con `M` (modificado) en rojo y organizados por directorio. El archivo activo se marca con `→`.

### Cabecera

```
  MERGE    feature-auth  → INTO →  master  (base)  "add auth support"
```

- Tipo de operacion (MERGE/REBASE/CHERRY-PICK)
- Rama entrante (feature) en magenta
- Rama actual (base) en verde
- Mensaje del commit entrante

### Barra de estado

```
 app.py   Archivo 1/3   Conflicto 2/5   Resueltos: 3   claude   Tokens: 15.2K
```

Muestra: archivo actual, posicion de archivo y conflicto, cantidad resuelta, proveedor de IA, y **tokens acumulados** consumidos por la IA.

### Visualizacion de diff

Los paneles **Old** y **New** muestran el archivo completo con coloreado de diff:

- **Fondo verde oscuro**: lineas agregadas (solo existen en esa version)
- **Fondo rojo oscuro**: lineas eliminadas (solo existen en la otra version)
- **Sin fondo**: lineas sin cambios
- **Fondo amarillo oscuro**: zona del conflicto actual en el panel Merged

El syntax highlighting usa **Pygments** (via Rich Syntax) para detectar automaticamente el lenguaje del archivo.

### Panel Merged (archivo completo)

El panel Merged muestra el **archivo completo**, no solo el hunk del conflicto. Los conflictos resueltos se aplican al archivo y los no resueltos se sombrean en amarillo. Esto permite ver el resultado final en contexto.

### Flujo de trabajo recomendado

1. Se abre la TUI mostrando el primer conflicto
2. **Presiona `ESC`** para abrir el menu y selecciona **"Resumen General"** — la IA analiza TODOS los cambios entrantes y te prepara un informe completo de lo que vas a ver
3. Panel **Old** (izquierda): archivo completo de la base con lineas eliminadas en rojo
4. Panel **New** (derecha): archivo completo del feature con lineas nuevas en verde
5. Presiona **`c`** para combinar con IA — analiza el metodo completo, detecta el lenguaje, genera merge donde ambos lados coexisten
6. Panel **Merged**: archivo completo con la combinacion aplicada (sombreado amarillo en zonas de conflicto)
7. Panel **Analisis IA**: intenciones de cada lado, riesgos, recomendacion
8. Revisa el merge. Si necesitas ajustar, presiona **`e`** para editar (copiar/pegar/cortar en tu editor)
9. Presiona **`Enter`** para aceptar la combinacion
10. Navega al siguiente conflicto con **`s`** (o anterior con **`a`**)
11. Presiona **`w`** para guardar todos los cambios

---

## Menu ESC (estilo vi)

Presiona **`ESC`** en cualquier momento para abrir el menu contextual con todas las opciones disponibles:

```
────── gitresolve ── Menu de opciones ──────

  Resumen General         La IA analiza TODOS los cambios entrantes y te prepara un informe
  Combinar con IA         La IA genera codigo mergeado para el conflicto actual
  Aceptar combinacion     Acepta el merge generado por la IA
  Mantener actual (base)  Mantiene el codigo de la rama base sin cambios
  Mantener entrante       Mantiene el codigo de la rama feature
  Editar manualmente      Abre el codigo en tu editor ($EDITOR) para editar
  Saltar conflicto        Deja este conflicto sin resolver por ahora
  Ver archivos (tree)     Abre/cierra el panel de archivos en conflicto
  Maximizar analisis      Expande/contrae el panel de analisis de la IA
  Guardar y salir         Escribe todos los archivos resueltos a disco
  Salir                   Salir sin guardar
```

Presiona **`ESC`** de nuevo para cerrar el menu sin hacer nada.

### Resumen General

La opcion mas importante del menu. Al seleccionar **"Resumen General"**, la IA:

1. Recibe **todos los commits** de la rama feature
2. Recibe la **lista completa de archivos modificados** y en conflicto
3. Recibe las **estadisticas del diff** entre ambas ramas
4. Genera un informe completo en español con:

```
## Resumen General
[Que hace el feature en general, proposito y alcance]

## Archivos Modificados
[Por cada grupo de archivos, que cambiaron y por que]

## Conflictos Esperados
[Para cada archivo con conflictos, por que hay conflicto y que resolucion probable]

## Riesgos y Consideraciones
[Dependencias entre archivos, orden de resolucion recomendado]

## Recomendacion de Estrategia
[Como abordar los conflictos: que resolver primero, que patrones esperar]
```

El resumen se muestra en pantalla completa (ESC o `q` para cerrar) y se guarda automaticamente como contexto para todas las resoluciones futuras de la sesion. Esto significa que cuando la IA resuelva conflictos individuales, ya tendra el panorama completo del feature.

**Recomendacion**: siempre ejecuta el Resumen General antes de empezar a resolver conflictos.

---

## Referencia de Teclas

### Menu

| Tecla | Accion |
|-------|--------|
| `ESC` | Abrir menu contextual con todas las opciones |

### Navegacion

| Tecla | Accion |
|-------|--------|
| `a` | Conflicto anterior (sincronizado en las 3 pantallas) |
| `s` | Siguiente conflicto (sincronizado en las 3 pantallas) |
| `A` (shift+a) | Archivo anterior |
| `S` (shift+s) | Siguiente archivo |
| `t` | Abrir/cerrar panel de archivos (file tree) |

### Resolucion

| Tecla | Accion |
|-------|--------|
| `c` | Combinar con IA — genera merge donde ambos lados coexisten |
| `Enter` | Aceptar la combinacion actual |
| `o` | Mantener el lado ACTUAL (rama base) |
| `i` | Mantener el lado ENTRANTE (feature) |
| `e` | Editar manualmente — abre en $EDITOR para copiar/pegar/cortar |
| `x` | Saltar conflicto (dejarlo sin resolver) |

### Visualizacion

| Tecla | Accion |
|-------|--------|
| `Espacio` | Maximizar/restaurar panel de analisis IA |
| `t` | Toggle panel de archivos en conflicto |

### Sesion

| Tecla | Accion |
|-------|--------|
| `w` | Guardar todos los cambios a disco y salir |
| `q` | Salir (avisa si hay resoluciones sin guardar) |

### Notas sobre teclas

- `ESC` abre el menu contextual como en vi. Desde ahi puedes acceder a todas las funciones incluyendo el Resumen General
- `c` envia el conflicto a la IA con el archivo completo, el metodo/funcion, y todo el contexto acumulado de la sesion. Puede tardar unos segundos
- `Enter` solo funciona si ya combinaste con `c` primero
- `e` suspende la TUI, abre tu editor con el codigo (puedes copiar, pegar, cortar), y al cerrar vuelve a la TUI con los cambios
- `a`/`s` navegan entre conflictos y las **3 pantallas se sincronizan** (Old, New, Merged se actualizan al mismo conflicto)
- `w` escribe TODOS los archivos con resoluciones, no solo el actual
- `q` pregunta confirmacion si hay resoluciones sin guardar
- El **contador de tokens** en la barra de estado se actualiza con cada llamada a la IA

---

## Modo Simple

Si prefieres una interfaz secuencial sin TUI:

```bash
gitresolve resolve --no-tui
```

En modo simple, gitresolve muestra cada conflicto uno por uno en la terminal:

```
--- File 1/2: src/auth.py --- Conflict 1/3 (lines 42-58) ---

+-- OURS (HEAD) - current branch ---+
| def authenticate(user, password): |
+-----------------------------------+

+-- THEIRS (feature/oauth) - incoming branch ------+
| def authenticate(user, password, method="ldap"): |
|     if method == "oauth":                        |
|         return check_oauth(user)                 |
|     return check_ldap(user, password)            |
+--------------------------------------------------+

+-- AI Analysis --------------------------------+
| OURS intent: [explicacion]                    |
| THEIRS intent: [explicacion]                  |
| Why they conflict: [explicacion]              |
| Risks: [lista de riesgos]                     |
| Recommendation: combine                       |
+-----------------------------------------------+

+-- AI RESOLUTION (confidence: high) ----------+
| def authenticate(user, password, ...):       |
|     ...                                      |
+----------------------------------------------+

Explanation: [explicacion detallada]

[a] Accept  [o] Keep ours  [t] Keep theirs  [e] Edit  [s] Skip  [q] Quit
>
```

---

## Proveedores de IA

### Claude (Anthropic) - Recomendado

```bash
export ANTHROPIC_API_KEY=sk-ant-...
gitresolve resolve --provider claude
```

Modelo por defecto: `claude-sonnet-4-20250514`

### OpenAI

```bash
export OPENAI_API_KEY=sk-...
gitresolve resolve --provider openai
```

Modelo por defecto: `gpt-4o`

### Ollama (Local, sin API key)

```bash
# Primero, inicia Ollama
ollama serve

# Descarga un modelo
ollama pull llama3

# Usa gitresolve
gitresolve resolve --provider ollama
```

Modelo por defecto: `llama3`
Endpoint por defecto: `http://localhost:11434`

Para cambiar:

```bash
gitresolve config set providers.ollama.model codellama
gitresolve config set providers.ollama.endpoint http://mi-server:11434
```

---

## Analisis Semantico

Lo que diferencia a gitresolve de un merge tool comun es el **analisis semantico con contexto acumulativo**. La IA no solo mira las lineas que cambiaron — analiza el metodo/funcion completo, entiende ambos lados, y mantiene contexto entre archivos.

### Que analiza

| Campo | Descripcion |
|-------|-------------|
| **Intencion ACTUAL** | Que intentaba lograr la rama base. Ej: "Agregar sistema de cache para optimizar consultas" |
| **Intencion ENTRANTE** | Que intentaba lograr el feature. Ej: "Agregar autenticacion con soporte OAuth" |
| **Razon del conflicto** | Por que conflictuan. Ej: "Ambas ramas modifican __init__ para agregar dependencias diferentes" |
| **Riesgos** | Que podria romperse. Ej: "get_user usa self.cache, si no se inicializa habra AttributeError" |
| **Recomendacion** | `combinar`, `preferir_actual`, `preferir_entrante`, `manual` |
| **Confianza** | `alta`, `media`, `baja` |

### Contexto acumulativo entre archivos

Cuando un feature toca multiples archivos (por ejemplo, un nuevo sistema de PrinterJobs), gitresolve **NO trata cada archivo como una isla**. Mantiene una **memoria temporal de sesion** que incluye:

1. **Commits entrantes**: todos los commits del feature para entender la intencion global
2. **Archivos modificados**: lista completa de archivos que toca el feature
3. **Resumen del feature**: la IA genera un resumen de que hace el feature en general
4. **Resoluciones previas**: cuando resuelves un conflicto, la IA recuerda como lo resolviste para ser consistente en los siguientes archivos

Ejemplo: si el feature agrega un sistema de "PrinterJobs" y toca 5 archivos:
- Al resolver el archivo 1, la IA entiende que es un feature de PrinterJobs
- Al resolver el archivo 2, ya sabe del feature, sabe como resolviste el archivo 1, y produce una resolucion consistente
- Al resolver el archivo 5, tiene contexto completo de todos los cambios anteriores

### Analisis de metodo completo

La IA no solo analiza las lineas en conflicto — analiza la **funcion o metodo completo** que contiene el conflicto. Esto es critico porque:

- Un `if` nuevo agregado por el feature debe coexistir con el `if` existente
- Los imports nuevos deben combinarse con los existentes
- Las variables inicializadas en una parte del metodo se usan en otra

### Por que es mejor que el diff de Git

Git solo compara texto linea por linea. gitresolve:

1. **Entiende el proposito** - sabe que un lado agrega cache y el otro agrega auth
2. **Analiza el metodo completo** - no solo las lineas del conflicto sino todo el contexto
3. **Ambos lados coexisten** - genera codigo mergeado donde ambos cambios funcionan juntos
4. **Preserva indentacion** - respeta la estructura del codigo
5. **Contexto entre archivos** - no trata cada archivo como una isla aislada
6. **Detecta dependencias** - si el codigo despues del conflicto usa `self.cache`, lo inicializa
7. **Identifica riesgos** - avisa si la resolucion podria romper algo
8. **Explica en español** - toda la comunicacion con la IA es en español

---

## Ejemplos de Uso

### Ejemplo 1: Merge basico

```bash
git merge feature-auth
# CONFLICTO en app.py

gitresolve status
# Muestra: MERGE master <- feature-auth

gitresolve resolve
# Se abre la TUI, navega con j/k, resuelve con r, acepta con a, escribe con w
```

### Ejemplo 2: Resolver rapido en batch

```bash
git merge develop
# Multiples conflictos

gitresolve resolve --batch --auto-stage
# Resuelve todo automaticamente y hace git add

git commit -m "merge develop"
```

### Ejemplo 3: Solo ver que haria la IA

```bash
gitresolve resolve --dry-run
# Muestra las resoluciones sin modificar archivos
```

### Ejemplo 4: Resolver un archivo especifico con OpenAI

```bash
gitresolve resolve src/models.py --provider openai --model gpt-4o
```

### Ejemplo 5: Usar Ollama localmente (sin internet)

```bash
ollama serve &
gitresolve resolve --provider ollama --model codellama
```

### Ejemplo 6: Pre-merge con gitresolve diff (RECOMENDADO)

```bash
# Estas en master y quieres mergear feature-auth
gitresolve diff feature-auth

# Se intenta el merge, se detectan conflictos, se abre la TUI
# Resuelves todo, al final te pregunta si commitear
# Listo! Merge completo en un solo comando
```

### Ejemplo 7: Pre-merge especificando ambas ramas

```bash
# Desde cualquier rama, mergear feature-auth en develop
gitresolve diff develop..feature-auth

# gitresolve hace checkout de develop, intenta merge de feature-auth
# Si hay conflictos, los resuelve con IA
# Al final commitea el merge
```

### Ejemplo 8: Pre-merge en batch (CI/automatizacion)

```bash
gitresolve diff main..feature-branch --batch --provider claude
# Resuelve todo automaticamente con IA y commitea
```

### Ejemplo 9: Pre-merge sin commitear (para revisar)

```bash
gitresolve diff feature-auth --no-commit
# Resuelve conflictos pero deja el merge staged sin commitear
# Puedes revisar con git diff --cached y luego git commit
```

### Ejemplo 10: Pre-merge con Ollama (local, sin internet)

```bash
ollama serve &
gitresolve diff feature-auth --provider ollama --model codellama
```

### Ejemplo 11: Rebase interactivo

```bash
git rebase main
# Conflictos en paso 3/7

gitresolve status
# Muestra: REBASE main <- feature-branch

gitresolve resolve
# Resuelve, luego:
git rebase --continue
```

---

## Arquitectura

### Estructura del proyecto

```
gitresolve/
  pyproject.toml                  # Dependencias y entry point
  src/gitresolve/
    __init__.py                   # Version
    cli.py                        # Comandos Click (status, resolve, config)
    config.py                     # Carga/guarda ~/.gitresolve/config.toml
    git.py                        # Operaciones Git (conflictos, ramas, stage)
    models.py                     # Dataclasses: ConflictHunk, Resolution, Analysis, MergeContext
    parser.py                     # Parsea marcadores de conflicto (<<<<<<<, =======, >>>>>>>)
    prompt.py                     # Construye prompts para la IA con analisis semantico
    resolver.py                   # Orquestador para modo simple (no-tui, batch, dry-run)
    display.py                    # UI Rich para modo simple
    tui.py                        # TUI Textual para modo interactivo navegable
    providers/
      __init__.py                 # Registry de proveedores
      base.py                     # Clase abstracta AIProvider
      anthropic_provider.py       # Proveedor Claude
      openai_provider.py          # Proveedor OpenAI
      ollama_provider.py          # Proveedor Ollama
```

### Flujo de datos

```
git repo con conflictos
        |
        v
    parser.py          Parsea marcadores de conflicto -> ConflictHunk[]
        |
        v
    git.py             Detecta ramas y tipo de operacion -> MergeContext
        |
        v
    prompt.py          Construye prompt con contexto semantico
        |
        v
    providers/*.py     Envia a la IA y parsea respuesta -> Resolution + Analysis
        |
        v
    tui.py / resolver.py    Muestra al usuario y aplica resoluciones
        |
        v
    archivo resuelto (sin marcadores de conflicto)
```

### Parser de conflictos

El parser usa una **maquina de estados** linea por linea:

- Estado `NORMAL` -> detecta `<<<<<<<` -> cambia a `IN_OURS`
- Estado `IN_OURS` -> detecta `=======` -> cambia a `IN_THEIRS`
- Estado `IN_OURS` -> detecta `|||||||` -> cambia a `IN_BASE` (estilo diff3)
- Estado `IN_THEIRS` -> detecta `>>>>>>>` -> finaliza hunk, vuelve a `NORMAL`

Soporta el formato estandar y el formato diff3 (`git merge` con `merge.conflictstyle = diff3`).

### Aplicacion de resoluciones

Las resoluciones se aplican de **abajo hacia arriba** (bottom-to-top) en el archivo para que los numeros de linea no se desplacen al reemplazar bloques de conflicto.

---

## Solucion de Problemas

### "Not inside a git repository"

Ejecuta `gitresolve` dentro de un repositorio Git que tenga conflictos activos.

### "Anthropic API key not configured"

```bash
# Opcion 1: Variable de entorno
export ANTHROPIC_API_KEY=sk-ant-tu-key

# Opcion 2: Config
gitresolve config set providers.claude.api_key sk-ant-tu-key
```

### "Cannot connect to Ollama"

```bash
# Asegurate de que Ollama esta corriendo
ollama serve

# Verifica el endpoint
curl http://localhost:11434/api/tags
```

### "No merge conflicts found"

Asegurate de estar en medio de un merge/rebase con conflictos:

```bash
git status
# Debe mostrar "Unmerged paths" o "both modified"
```

### La TUI no se ve bien

- Usa un terminal con soporte para colores de 256 colores o truecolor
- Asegurate de que el terminal tiene al menos 80 columnas de ancho
- Si no funciona, usa `--no-tui` para el modo simple

### La IA da respuestas de baja calidad

- Usa `--context-lines 20` para dar mas contexto
- Prueba un modelo mas capaz: `--model claude-sonnet-4-20250514` o `--model gpt-4o`
- Para conflictos complejos, usa `e` (editar) para ajustar la resolucion de la IA

### gitresolve no esta en el PATH

```bash
# Agrega al PATH en ~/.zshrc o ~/.bashrc
export PATH="$HOME/Library/Python/3.9/bin:$PATH"

# O usa directamente
python3 -m gitresolve.cli resolve
```
