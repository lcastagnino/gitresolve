# Manual de instalación — gitresolve

`gitresolve` es un resolvedor de conflictos de merge de git asistido por IA, con
una TUI interactiva. Incluye el comando `catchup` para traer cambios de una rama
release a tu rama de fix sin pisar tu trabajo.

---

## 1. Requisitos previos

| Requisito | Versión mínima | Verificar con |
|-----------|----------------|---------------|
| Python    | 3.9            | `python3 --version` |
| git       | 2.x            | `git --version` |
| pip       | reciente       | `python3 -m pip --version` |

> Probado con Python 3.9.6 y git 2.50.1 en macOS.

Una **API key** de al menos un proveedor de IA (opcional pero recomendado):

- **Claude** (Anthropic) — proveedor por defecto
- **OpenAI**
- **Gemini** (Google)
- **Ollama** — modelos locales, sin API key (corre en `http://localhost:11434`)

Sin API key igual podés usar la resolución **manual** (con `--no-ai`); las
sugerencias de IA simplemente no estarán disponibles.

---

## 2. Instalación

### Opción A — Instalación normal (recomendada para usar)

Desde la raíz del proyecto (donde está `pyproject.toml`):

```bash
cd /Users/lcastagnino/Documents/Windows/sourceia/gitresolve
python3 -m pip install .
```

Esto instala el ejecutable `gitresolve` y todas las dependencias.

### Opción B — Instalación editable (para desarrollar)

Los cambios en `src/gitresolve/` se reflejan sin reinstalar:

```bash
cd /Users/lcastagnino/Documents/Windows/sourceia/gitresolve
python3 -m pip install -e .
```

Para incluir las herramientas de test (`pytest`):

```bash
python3 -m pip install -e ".[dev]"
```

### Opción C — En un entorno virtual (aísla las dependencias)

```bash
cd /Users/lcastagnino/Documents/Windows/sourceia/gitresolve
python3 -m venv .venv
source .venv/bin/activate          # en zsh/bash
python3 -m pip install -e .
```

Para salir del entorno: `deactivate`.

---

## 3. Verificar la instalación

```bash
gitresolve --help
gitresolve status
```

Si `gitresolve` no se encuentra en el PATH (instalación con `--user`), podés
ejecutarlo así:

```bash
python3 -m gitresolve.cli --help
```

o agregar al PATH la carpeta de scripts de Python del usuario, p. ej. en macOS:

```bash
export PATH="$HOME/Library/Python/3.9/bin:$PATH"
```

(agregá esa línea a tu `~/.zshrc` para que sea permanente).

---

## 4. Configuración de la IA

La configuración vive en `~/.gitresolve/config.toml`.

### 4.1 Crear el archivo de configuración

```bash
gitresolve config init
```

### 4.2 Cargar tu API key

Por línea de comandos (recomendado):

```bash
# Claude (Anthropic) — proveedor por defecto
gitresolve config set providers.claude.api_key sk-ant-...

# OpenAI
gitresolve config set providers.openai.api_key sk-...

# Gemini
gitresolve config set providers.gemini.api_key AIza...
```

Cambiar el proveedor por defecto:

```bash
gitresolve config set general.provider claude     # claude | openai | ollama | gemini
```

Cambiar el modelo de un proveedor:

```bash
gitresolve config set providers.claude.model claude-sonnet-4-20250514
```

### 4.3 Ver la configuración (las API keys salen enmascaradas)

```bash
gitresolve config show
```

### 4.4 Alternativa: variables de entorno

En vez de guardar las keys en el archivo, podés exportarlas. Tienen prioridad y
no se persisten en disco:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
export OPENAI_API_KEY=sk-...
export GOOGLE_API_KEY=AIza...        # o GEMINI_API_KEY
export OLLAMA_ENDPOINT=http://localhost:11434
export GITRESOLVE_PROVIDER=claude
```

### Valores por defecto

| Clave | Valor por defecto |
|-------|-------------------|
| `general.provider` | `claude` |
| `general.context_lines` | `10` |
| `general.auto_stage` | `false` |
| `providers.claude.model` | `claude-sonnet-4-20250514` |
| `providers.openai.model` | `gpt-4o` |
| `providers.ollama.endpoint` | `http://localhost:11434` |
| `providers.ollama.model` | `llama3` |
| `providers.gemini.model` | `gemini-2.5-flash` |

---

## 5. Uso rápido

> Todos los comandos se ejecutan **dentro de un repositorio git**.

```bash
# Estado / diagnóstico
gitresolve status

# Resolver conflictos del merge actual (abre la TUI)
gitresolve resolve
gitresolve resolve --no-tui          # modo simple en consola
gitresolve resolve --batch           # acepta todas las resoluciones IA

# Traer cambios de una release a tu rama de fix
gitresolve catchup                       # infiere la release; abre la TUI interactiva
gitresolve catchup release_23_01_26      # rama explícita
gitresolve catchup --no-ai               # sin IA (resolución 100% manual)
gitresolve catchup --no-tui              # solo dashboard en consola
gitresolve catchup --apply               # ejecuta directo, sin dashboard (batch)

# Comparar / revisar un archivo contra otra rama
gitresolve compare app.py --branch develop
gitresolve compare --remote              # todos los archivos vs origin/<rama actual>
gitresolve review archivo.cs
```

### Flujo de `catchup` (resumen)

1. Clasifica los archivos en 3 zonas: **tuyas**, **externas** y **calientes**.
2. En el dashboard marcás con `space` los archivos que querés **revisar
   manualmente** (los calientes vienen marcados por defecto).
3. Presionás `x` para ejecutar:
   - Los **desmarcados** se auto-aplican (tuyas → se mantienen; externas → se
     traen de release; warm → la IA combina).
   - Los **marcados** abren la TUI tradicional para que aceptes/rechaces cambios
     archivo por archivo.

Atajos del dashboard: `space` revisar/auto · `a` toda la columna · `A` toda la
pantalla · `i` invertir columna · `Enter` preview · `x` ejecutar · `q` salir.

---

## 6. Solución de problemas

**`gitresolve: command not found`**
La carpeta de scripts de Python no está en el PATH. Usá
`python3 -m gitresolve.cli ...` o agregá `~/Library/Python/3.9/bin` al PATH
(ver sección 3).

**`Not inside a git repository`**
Ejecutá el comando dentro de un repo git (`git status` debe funcionar).

**`IA no disponible` / `IA desactivada`**
Falta la API key o es inválida. Cargala con `gitresolve config set` (sección 4)
o exportá la variable de entorno. Para trabajar sin IA usá `--no-ai`.

**Conflictos de dependencias al instalar**
Usá un entorno virtual (Opción C) para aislar las dependencias del sistema.

**Reinstalar / actualizar**
```bash
python3 -m pip install --upgrade --force-reinstall .
```

**Desinstalar**
```bash
python3 -m pip uninstall gitresolve
```

---

## 7. Dependencias instaladas

Se instalan automáticamente con pip:

`click`, `rich`, `textual` (CLI/TUI) · `anthropic`, `openai`, `google-genai`,
`httpx` (proveedores de IA) · `tree-sitter` + gramáticas de C#, Python,
JavaScript y TypeScript (análisis de métodos) · `tomli-w` / `tomli`
(configuración TOML).
