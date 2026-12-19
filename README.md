# TerminalRunner

[🇷🇺 Читать на русском](README.ru.md)

TerminalRunner is a cross-platform TUI launcher for running preconfigured commands in a standard terminal.
<img width="1100" height="620" alt="image" src="https://github.com/user-attachments/assets/d3ea13e9-3582-4be6-95bb-1e848a36278c" />


## Quick Start

Requires Python 3.11 or newer.

### Windows

```powershell
py -m pip install .
terminalrunner
```

### Linux

```bash
python3 -m pip install .
terminalrunner
```

On Linux, use Linux paths and commands in your `commands.yaml`.

## Usage

1. Launch `terminalrunner`.
2. Select a command using arrow keys, `Tab`, `Shift+Tab`, or the mouse.
3. Press `Enter` or click the command button to run it.
4. The application temporarily yields the screen to the terminal and returns once the command finishes. The status bar displays the result and execution duration; the command's output (including any launch error) remains in the terminal.

### Keybindings

| Key | Action |
| --- | --- |
| `Enter` | Run selected command (press `Ctrl+D` anytime to detach to background) |
| `b` | Run selected command directly in background |
| `/` | Filter commands inline above the list |
| `w` | Set or reset working directory for commands and `Ctrl+D` |
| `1` / `F1` | Open or close the command details popup |
| `2` / `F2` | Open or close the configuration editor |
| `3` / `F3` | Open or close the background sessions panel |
| `5` / `F5` | Reload `commands.yaml` from disk |
| `Ctrl+S` | Save configuration and reload commands (inside the editor) |
| `Esc` | Close the active panel |
| `Ctrl+D` | Open shell (attach directly when 1 background command is running, or open sessions list when 2+ are running) |
| `Ctrl+T` | Always open a new interactive shell (even when background commands are running) |
| `Ctrl+Q` | Quit application (prompts before terminating active background commands) |

`Ctrl+D` opens an interactive session in the same shell configured for commands (`shell:` in `commands.yaml`) when no background commands are running. When 1 background command is running, `Ctrl+D` attaches directly to it; when 2 or more background commands are running, `Ctrl+D` opens the `3` (`F3`) Sessions panel (sorted with running sessions first, newest at the top) where `Ctrl+D` or `Enter` attaches to the selected session, `x`/`Delete` kills or clears buffers, `c` clears done sessions, and **New shell** (`Ctrl+T`) opens a plain shell. Press `Ctrl+D` or type `exit` in the opened shell to return to TerminalRunner.

In the `F1` info view, the command list is replaced with full details, while the bottom pane displaying the description and command remains visible.

In the `F2` configuration editor, if `commands.yaml` does not exist yet, an example configuration is created automatically; exiting with unsaved changes asks for confirmation.

## Custom Commands

Create a `commands.yaml` in the current working directory, specify it via `TERMINALRUNNER_CONFIG`, or edit `commands.yaml` located next to the EXE. The bundled catalog contains test and platform examples and is intended only as a structural reference.

### Catalog Format

Top-level fields:

| Parameter | Required | Description |
| --- | --- | --- |
| `shell` | No | Shell used to run commands and `Ctrl+D`. Defaults to `auto` (`cmd.exe` on Windows, `$SHELL` or `/bin/sh` on Linux/macOS). Can be set to `pwsh`, `powershell`, `cmd`, `bash`, `zsh`, `sh`, or a custom shell path. |
| `commands` | Yes | Non-empty list of command entries and separators. |

Each entry in `commands` may only include the following fields:

| Parameter | Required | Description |
| --- | --- | --- |
| `title` | Yes | Title displayed in the command list. |
| `description` | No | Explanation of the command. Displayed in the UI and opened in full via `F1`. Defaults to an empty string. |
| `command` | Yes, except for separators | Non-empty shell command string executed in the configured `shell`. |
| `confirm` | No | When `true`, asks for confirmation before running the command. Defaults to `false`. |
| `background` | No | When `true`, runs the command in background on `Enter` (and `b` opens it in the terminal). Defaults to `false`. |

Example catalog:

```yaml
shell: auto

commands:
  # Entries containing only `title` create separators in the list and cannot be run
  - title: Checks

  - title: Check Project
    description: Runs linter, type checker, and tests in sequence.
    command: >
      ruff check . &&
      mypy &&
      python3 -m unittest discover -v
```

An entry containing only a `title` creates a non-executable separator. Unknown fields and separators with extra fields are rejected.

### Writing Quotes, Special Characters, and Multiline Commands

TerminalRunner passes `command` straight to the configured shell without stripping or rejecting shell operators (`&&`, `|`, `>`, `%VAR%`, `$VAR`). Only standard YAML syntax rules apply:

- Simple commands need no extra quotes: `command: py --version`.
- If a command starts with a YAML indicator (`"`, `'`, `[`, `{`, `&`, `%`, `*`, etc.) or contains `: ` or ` #`, wrap it in single quotes `'...'` (double internal single quotes as `''`):
  ```yaml
  command: '"C:\Program Files\Git\bin\git.exe" status'
  command: 'py -c "print(''Status: ok #1'')"'
  ```
- For multiline scripts in `pwsh` or `bash`/`sh`, use YAML literal block scalar `|-` (no quote escaping needed):
  ```yaml
  command: |-
    $user = $env:USERNAME
    Write-Host "User: '$user'"
  ```
- For `cmd.exe`, use YAML folded scalar `>` with `&&` so lines fold into one command line (`cmd.exe /c` stops at internal newlines):
  ```yaml
  command: >
    git fetch origin &&
    git pull --rebase
  ```

## Building the Windows EXE

On Windows, run from the repository root:

```bat
build-exe.bat
```

You can also double-click `build-exe.bat` in File Explorer. The script will install dev dependencies, remove existing `build/` and `dist/` directories, build the application using PyInstaller (`onedir`, without UPX), and produce `dist\TerminalRunner\TerminalRunner.exe` along with `dist\TerminalRunner\commands.yaml`. Edit `dist\TerminalRunner\commands.yaml` to modify the command catalog without rebuilding.

## Configuration and Development

### Configuration Resolution Order

Configuration is loaded in the following order:

1. Path specified in the `TERMINALRUNNER_CONFIG` environment variable.
2. `commands.yaml` located next to the built EXE.
3. `commands.yaml` in the current working directory.
4. Bundled fallback catalog at `terminalrunner/commands.yaml`.

Example running with a custom catalog:

```powershell
$env:TERMINALRUNNER_CONFIG = "D:\Repos\TerminalRunner\commands.yaml"
terminalrunner
```

### Application State

The selected theme is saved on exit.

- Windows: `%LOCALAPPDATA%\TerminalRunner\state.json`
- Linux: `$XDG_STATE_HOME/terminalrunner/state.json` or `~/.local/state/terminalrunner/state.json`
- `TERMINALRUNNER_STATE` sets a custom path for the state file.

### Local Checks

```powershell
py -m pip install -e ".[dev]"
ruff check .
mypy
py -m unittest discover -v
py -m build --wheel
```
