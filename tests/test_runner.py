import signal
import subprocess
import unittest
from unittest.mock import Mock, patch

from terminalrunner.models import CommandDefinition
from terminalrunner.runner import CommandExecutor


class CommandExecutorTests(unittest.TestCase):
    @patch("terminalrunner.runner.sys.platform", "win32")
    def test_auto_shell_uses_cmd_on_windows(self) -> None:
        executor = CommandExecutor("auto")
        self.assertEqual(executor.resolve_shell(), "cmd.exe")
        self.assertEqual(
            executor._build_command_arguments("echo %USERNAME%"),
            ["cmd.exe", "/d", "/s", "/c", "echo %USERNAME%"],
        )

    @patch("terminalrunner.runner.sys.platform", "linux")
    def test_auto_shell_uses_env_shell_or_bin_sh_on_unix(self) -> None:
        executor = CommandExecutor("auto")
        with patch.dict("os.environ", {"SHELL": "/bin/bash"}, clear=True):
            self.assertEqual(executor.resolve_shell(), "/bin/bash")
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(executor.resolve_shell(), "/bin/sh")
            self.assertEqual(
                executor._build_command_arguments("echo $USER"),
                ["/bin/sh", "-c", "echo $USER"],
            )

    def test_pwsh_shell_builds_command_arguments(self) -> None:
        executor = CommandExecutor("pwsh")
        self.assertEqual(
            executor._build_command_arguments("Write-Host $env:USERNAME"),
            ["pwsh", "-Command", "Write-Host $env:USERNAME"],
        )

    @patch("builtins.print")
    @patch.object(CommandExecutor, "_run_process")
    def test_runs_command_and_prints_it_first(
        self, run: Mock, mock_print: Mock
    ) -> None:
        command = CommandDefinition(title="Test", command="echo hello")
        run.return_value = subprocess.CompletedProcess([], 0)

        result = CommandExecutor("sh").run_in_terminal(command)

        self.assertEqual(result.exit_code, 0)
        self.assertIsNone(result.error)
        mock_print.assert_called_once_with("\necho hello", flush=True)
        run.assert_called_once_with(["sh", "-c", "echo hello"])

    @patch("builtins.print")
    @patch.object(CommandExecutor, "_run_process", side_effect=OSError("not found"))
    def test_returns_and_prints_error_when_command_cannot_start(
        self, run: Mock, mock_print: Mock
    ) -> None:
        command = CommandDefinition(title="Test", command="missing")

        result = CommandExecutor("pwsh").run_in_terminal(command)

        self.assertIsNone(result.exit_code)
        self.assertEqual(result.error, "Unable to start 'missing': not found")
        self.assertEqual(
            mock_print.call_args_list[1].args,
            ("Unable to start 'missing': not found",),
        )

    @patch("terminalrunner.runner.subprocess.run", side_effect=KeyboardInterrupt)
    def test_returns_interrupt_exit_code_when_command_is_cancelled(
        self, run: Mock
    ) -> None:
        command = CommandDefinition(title="Test", command="tool")

        result = CommandExecutor().run_in_terminal(command)

        self.assertEqual(result.exit_code, 130)
        run.assert_called_once()

    @patch("terminalrunner.runner.subprocess.run", side_effect=KeyboardInterrupt)
    def test_returns_interrupt_exit_code_when_terminal_is_cancelled(
        self, run: Mock
    ) -> None:
        result = CommandExecutor("pwsh").open_terminal()

        self.assertEqual(result.exit_code, 130)
        run.assert_called_once()

    @patch("terminalrunner.runner.sys.platform", "win32")
    @patch(
        "terminalrunner.runner.signal.signal", return_value=signal.default_int_handler
    )
    @patch("terminalrunner.runner.subprocess.run")
    def test_keeps_ctrl_c_for_windows_child_processes(
        self, run: Mock, set_signal_handler: Mock
    ) -> None:
        run.return_value = subprocess.CompletedProcess([], 0)

        result = CommandExecutor("pwsh").open_terminal()

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(set_signal_handler.call_args_list[0].args[0], signal.SIGINT)
        self.assertEqual(
            set_signal_handler.call_args_list[1].args,
            (signal.SIGINT, signal.default_int_handler),
        )

    @patch("terminalrunner.runner.sys.platform", "win32")
    @patch("terminalrunner.runner.PtySession")
    def test_open_terminal_uses_cmd_when_shell_is_auto_on_windows(
        self, session_cls: Mock
    ) -> None:
        session = session_cls.return_value
        session.error = None
        session.exit_code = 0
        session.attach_stdio.return_value = False

        result = CommandExecutor("auto").open_terminal()

        self.assertEqual(result.exit_code, 0)
        session_cls.assert_called_once()
        self.assertEqual(
            session_cls.call_args.args[2],
            [
                "cmd.exe",
                "/d",
                "/k",
                "echo Press Ctrl+D or type exit to return to TerminalRunner.",
            ],
        )
        session.attach_stdio.assert_called_once_with(show_banner=False)

    @patch("terminalrunner.runner.sys.platform", "win32")
    @patch("terminalrunner.runner.PtySession")
    def test_open_terminal_terminates_cmd_pty_on_ctrl_d(
        self, session_cls: Mock
    ) -> None:
        session = session_cls.return_value
        session.error = None
        session.is_running = True
        session.attach_stdio.return_value = True

        result = CommandExecutor("auto").open_terminal()

        self.assertEqual(result.exit_code, 0)
        session.terminate.assert_called_once_with()

    @patch("terminalrunner.runner.sys.platform", "win32")
    @patch("terminalrunner.runner.subprocess.run")
    def test_open_terminal_uses_pwsh_when_configured(self, run: Mock) -> None:
        run.return_value = subprocess.CompletedProcess([], 0)

        result = CommandExecutor("pwsh").open_terminal()

        self.assertEqual(result.exit_code, 0)
        run.assert_called_once_with(
            [
                "pwsh",
                "-NoExit",
                "-Command",
                "Write-Host 'Press Ctrl+D or type exit to return to TerminalRunner.'; "
                f"{CommandExecutor._powershell_return_handler()}",
            ],
            check=False,
        )

    @patch("terminalrunner.runner.sys.platform", "linux")
    def test_open_terminal_uses_posix_shell_with_return_hint(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(
                CommandExecutor("auto")._build_interactive_arguments(),
                [
                    "/bin/sh",
                    "-c",
                    "printf '%s\\n' 'Press Ctrl+D or type exit to return to "
                    "TerminalRunner.'; exec /bin/sh -i",
                ],
            )

    def test_powershell_return_handler_binds_latin_and_cyrillic_chords(self) -> None:
        handler = CommandExecutor._powershell_return_handler()
        self.assertIn("Ctrl+d", handler)
        self.assertIn("Ctrl+в", handler)
        self.assertIn("Ctrl+D", handler)
        self.assertIn("Ctrl+В", handler)
        self.assertIn("[Console]::WriteLine()", handler)

    @patch("terminalrunner.runner.sys.platform", "win32")
    @patch("terminalrunner.runner.PtySession")
    def test_open_terminal_forwards_cwd_when_provided(
        self, session_cls: Mock
    ) -> None:
        session = session_cls.return_value
        session.error = None
        session.exit_code = 0
        session.attach_stdio.return_value = False

        result = CommandExecutor("auto").open_terminal(cwd="C:/temp")

        self.assertEqual(result.exit_code, 0)
        session_cls.assert_called_once()
        self.assertEqual(session_cls.call_args.kwargs["cwd"], "C:/temp")

    @patch("terminalrunner.runner.PtySession")
    def test_start_pty_session_forwards_cwd(self, session_cls: Mock) -> None:
        command = CommandDefinition(title="Build", command="make")
        CommandExecutor("pwsh").start_pty_session(command, 7, cwd="/tmp/work")

        session_cls.assert_called_once()
        self.assertEqual(session_cls.call_args.kwargs["cwd"], "/tmp/work")
