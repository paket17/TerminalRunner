from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import textwrap

from .models import CommandDefinition
from .pty_session import PtySession


@dataclass(frozen=True)
class CommandResult:
    exit_code: int | None = None
    error: str | None = None


class CommandExecutor:
    """Runs configured commands and interactive shells."""

    def __init__(self, shell: str = "auto") -> None:
        self.shell = shell

    def open_terminal(self, cwd: str | None = None) -> CommandResult:
        arguments = self._build_interactive_arguments()
        if Path(self.resolve_shell()).stem.lower() == "cmd":
            return self._open_cmd_in_pty(arguments, cwd=cwd)
        try:
            completed = (
                self._run_process(arguments, cwd=cwd)
                if cwd is not None
                else self._run_process(arguments)
            )
        except KeyboardInterrupt:
            return CommandResult(exit_code=130)
        except OSError as error:
            message = f"Unable to open terminal: {error}"
            print(f"\n{message}", flush=True)
            return CommandResult(error=message)
        return CommandResult(exit_code=completed.returncode)

    @staticmethod
    def _open_cmd_in_pty(
        arguments: list[str], cwd: str | None = None
    ) -> CommandResult:
        session = PtySession(
            0,
            CommandDefinition(title="Terminal", command=arguments[0]),
            arguments,
            cwd=cwd,
        )
        if session.error is not None:
            message = f"Unable to open terminal: {session.error}"
            print(f"\n{message}", flush=True)
            return CommandResult(error=message)
        print(flush=True)
        detached = session.attach_stdio(show_banner=False)
        if detached and session.is_running:
            session.terminate()
            return CommandResult(exit_code=0)
        return CommandResult(exit_code=session.exit_code, error=session.error)

    def run_in_terminal(
        self, command: CommandDefinition, cwd: str | None = None
    ) -> CommandResult:
        print(f"\n{command.command}", flush=True)
        arguments = self._build_command_arguments(command.command)
        try:
            completed = (
                self._run_process(arguments, cwd=cwd)
                if cwd is not None
                else self._run_process(arguments)
            )
        except KeyboardInterrupt:
            return CommandResult(exit_code=130)
        except OSError as error:
            message = f"Unable to start '{command.command}': {error}"
            print(message, flush=True)
            return CommandResult(error=message)
        return CommandResult(exit_code=completed.returncode)

    def start_pty_session(
        self,
        command: CommandDefinition,
        session_id: int,
        *,
        cwd: str | None = None,
        on_exit: Callable[[PtySession], None] | None = None,
    ) -> PtySession:
        arguments = self._build_command_arguments(command.command)
        return PtySession(
            session_id=session_id,
            command=command,
            argv=arguments,
            cwd=cwd,
            on_exit=on_exit,
        )

    def resolve_shell(self) -> str:
        if self.shell != "auto":
            return self.shell
        if sys.platform == "win32":
            return "cmd.exe"
        return os.environ.get("SHELL") or "/bin/sh"

    def _build_command_arguments(self, command_text: str) -> list[str]:
        shell_executable = self.resolve_shell()
        shell_name = Path(shell_executable).stem.lower()
        if shell_name == "cmd":
            return [shell_executable, "/d", "/s", "/c", command_text]
        if shell_name in {"pwsh", "powershell"}:
            return [shell_executable, "-Command", command_text]
        return [shell_executable, "-c", command_text]

    def _build_interactive_arguments(self) -> list[str]:
        shell_executable = self.resolve_shell()
        shell_name = Path(shell_executable).stem.lower()
        if shell_name == "cmd":
            return [
                shell_executable,
                "/d",
                "/k",
                "echo Press Ctrl+D or type exit to return to TerminalRunner.",
            ]
        if shell_name in {"pwsh", "powershell"}:
            hint = (
                "Write-Host 'Press Ctrl+D or type exit to return to "
                "TerminalRunner.'"
            )
            script = (
                f"{hint}; {self._powershell_return_handler()}"
                if sys.platform == "win32"
                else hint
            )
            return [shell_executable, "-NoExit", "-Command", script]
        return [
            shell_executable,
            "-c",
            "printf '%s\\n' 'Press Ctrl+D or type exit to return to "
            f"TerminalRunner.'; exec {shlex.quote(shell_executable)} -i",
        ]

    @staticmethod
    def _run_process(
        arguments: list[str], cwd: str | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        if sys.platform != "win32":
            if cwd is not None:
                return subprocess.run(arguments, cwd=cwd, check=False)
            return subprocess.run(arguments, check=False)

        previous_handler = signal.signal(signal.SIGINT, lambda _signal, _frame: None)
        try:
            if cwd is not None:
                return subprocess.run(arguments, cwd=cwd, check=False)
            return subprocess.run(arguments, check=False)
        finally:
            signal.signal(signal.SIGINT, previous_handler)

    @staticmethod
    def _powershell_return_handler() -> str:
        # PSReadLine bug #1393: Set-PSReadLineKeyHandler resolves key chords
        # against the console layout active at shell startup (via Win32 ToUnicodeEx).
        # Duplicate Ctrl+d across Latin and Cyrillic chords in PSReadLine's table.
        return textwrap.dedent(
            """
            Import-Module PSReadLine -ErrorAction SilentlyContinue;
            Set-PSReadLineKeyHandler -Chord Ctrl+d -ScriptBlock {
                [Console]::WriteLine();
                [Environment]::Exit(0)
            };
            try {
                $flags = [Reflection.BindingFlags]'NonPublic,Static,Instance';
                $engine = [Microsoft.PowerShell.PSConsoleReadLine];
                $inst = $engine.GetField('_singleton', $flags).GetValue($null);
                $table = $inst.GetType().GetField(
                    '_dispatchTable', $flags
                ).GetValue($inst);
                $keyType = $engine.Assembly.GetType('Microsoft.PowerShell.PSKeyInfo');
                $ctor = $keyType.GetConstructor($flags, $null, @([string]), $null);
                $action = ($table.Values |
                    Where-Object { $_.BriefDescription -eq 'CustomAction' })[0];
                foreach ($chord in @('Ctrl+d', 'Ctrl+в', 'Ctrl+D', 'Ctrl+В')) {
                    $table[$ctor.Invoke(@($chord))] = $action
                }
            } catch {}
            """
        ).strip()
