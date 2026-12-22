import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from textual.command import CommandPalette
from textual.events import MouseScrollDown
from textual.widgets import Button, Input, Markdown, OptionList, Static, TextArea

from terminalrunner.app import (
    AppInfoPanel,
    CommandInfoPanel,
    ConfigEditorPanel,
    ConfirmCommandDialog,
    ConfirmDiscardDialog,
    ConfirmQuitDialog,
    SessionsPanel,
    TerminalRunnerApp,
    WorkingDirectoryDialog,
)
from terminalrunner.models import CommandDefinition
from terminalrunner.pty_session import PtySession
from terminalrunner.runner import CommandResult
from tests.test_pty_session import FakePtyProcess

CATALOG_PATH = Path(__file__).parents[1] / "terminalrunner" / "commands.yaml"


class TerminalRunnerAppTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tempdir = TemporaryDirectory()
        self.state_path = Path(self.tempdir.name) / "state.json"
        self.state_path_patch = patch(
            "terminalrunner.app.default_state_path", return_value=self.state_path
        )
        self.state_path_patch.start()

    def tearDown(self) -> None:
        self.state_path_patch.stop()
        self.tempdir.cleanup()

    async def test_loads_the_configured_command_catalog(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)

        async with app.run_test() as pilot:
            self.assertTrue(app.commands)
            self.assertEqual(app.title, "TerminalRunner")
            self.assertEqual(app.query_one("#status-message").render(), "  ")
            self.assertTrue(app.query_one("#command-1").has_class("is-selected"))
            self.assertEqual(
                app.query_one("#command-1", Button).tooltip, app.commands[1].title
            )
            await pilot.press("down")
            self.assertEqual(app.selected_index, 2)
            self.assertTrue(app.query_one("#command-2").has_class("is-selected"))
            self.assertFalse(app.query_one("#command-1").has_class("is-selected"))
            self.assertEqual(
                app.query_one("#command-summary-description").render(),
                app.commands[2].description,
            )
            self.assertEqual(
                app.query_one("#command-summary-description").tooltip,
                app.commands[2].description,
            )
            self.assertEqual(
                app.query_one("#command-summary-command").render(),
                app.commands[2].command,
            )
            self.assertEqual(
                app.query_one("#command-summary-command").tooltip,
                app.commands[2].command,
            )

    async def test_commands_fill_columns_from_top_to_bottom(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test(size=(80, 10)) as pilot:
            await pilot.pause()

            self.assertGreater(app.command_columns, 1)
            columns = list(app.query(".command-column"))
            self.assertEqual(len(columns), app.command_columns)
            self.assertEqual(
                [button.id for button in columns[0].query(Button)],
                [f"command-{index}" for index in range(app.command_rows)],
            )
            self.assertEqual(
                columns[1].query_one(Button).id,
                f"command-{app.command_rows}",
            )
            last_button = list(columns[0].query(Button))[-1]
            self.assertLessEqual(
                last_button.region.bottom,
                app.query_one("#command-list").region.bottom,
            )

    async def test_reflows_commands_when_the_window_is_resized(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test(size=(80, 15)) as pilot:
            await pilot.pause()
            initial_rows = app.command_rows

            await pilot.resize_terminal(80, 30)
            await pilot.pause()

            self.assertGreater(app.command_rows, initial_rows)
            self.assertEqual(
                app.command_columns,
                -(-len(app.commands) // app.command_rows),
            )

    async def test_resize_resets_command_list_scroll_target(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test(size=(50, 10)) as pilot:
            await pilot.pause()
            command_list = app.query_one("#command-list")
            command_list._on_mouse_scroll_down(
                MouseScrollDown(command_list, 0, 0, 0, 1, 0, False, False, False)
            )
            self.assertGreater(command_list.scroll_target_x, 0)

            await pilot.resize_terminal(50, 40)
            await pilot.pause()

            self.assertEqual(app.command_columns, 1)
            self.assertEqual(command_list.scroll_x, 0)
            self.assertEqual(command_list.scroll_target_x, 0)
            self.assertEqual(
                len(list(command_list.query(Button))),
                len(app.commands),
            )

    async def test_separator_cannot_be_selected_or_run(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            """commands:
  - title: First command
    command: echo first
  - title: Tools
  - title: Second command
    command: echo second
""",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test() as pilot:
            separator = app.query_one("#command-1", Button)
            self.assertTrue(separator.disabled)

            await pilot.press("down")
            self.assertEqual(app.selected_index, 2)

    async def test_restores_theme(self) -> None:
        state_path = self.state_path
        first_app = TerminalRunnerApp(CATALOG_PATH, state_path)
        theme = next(
            name for name in first_app.available_themes if name != first_app.theme
        )

        async with first_app.run_test():
            first_app.theme = theme

        second_app = TerminalRunnerApp(CATALOG_PATH, state_path)
        async with second_app.run_test():
            self.assertEqual(second_app.theme, theme)

    async def _wait_until(
        self, predicate: Callable[[], bool], timeout: float = 5.0
    ) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        while not predicate():
            if asyncio.get_running_loop().time() >= deadline:
                self.fail(f"Condition was not met within {timeout:.1f}s")
            await asyncio.sleep(0.05)

    def _palette_has_options(
        self, app: TerminalRunnerApp, min_count: int = 1
    ) -> bool:
        if not isinstance(app.screen, CommandPalette):
            return False
        lists = app.screen.query(OptionList)
        return bool(lists) and lists.first().option_count >= min_count

    async def test_changing_theme_keeps_command_buttons_visible(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("ctrl+p")
            await self._wait_until(lambda: self._palette_has_options(app))
            await pilot.press("ctrl+end", "enter")
            await self._wait_until(lambda: self._palette_has_options(app, min_count=4))
            await pilot.press("ctrl+home", "enter")
            await self._wait_until(lambda: not isinstance(app.screen, CommandPalette))
            await pilot.pause()

            self.assertNotIsInstance(app.screen, CommandPalette)
            self.assertEqual(len(list(app.query(".command-button"))), len(app.commands))
            button = app.query_one("#command-1", Button)
            self.assertTrue(button.display)
            self.assertGreater(button.size.width, 0)
            self.assertGreater(button.size.height, 0)
            self.assertIs(app.focused, button)

    async def test_dismissing_command_palette_keeps_command_buttons_visible(
        self,
    ) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("ctrl+p")
            await self._wait_until(lambda: self._palette_has_options(app))
            await pilot.press("escape")
            await self._wait_until(lambda: not isinstance(app.screen, CommandPalette))
            await pilot.pause()

            command_list = app.query_one("#command-list")
            app.update_styles(command_list)

            self.assertNotIsInstance(app.screen, CommandPalette)
            self.assertTrue(command_list.visible)
            self.assertEqual(command_list.styles.visibility, "visible")
            button = app.query_one("#command-1", Button)
            self.assertTrue(button.visible)

    async def test_command_palette_exposes_only_theme_quit_and_app_info(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test() as pilot:
            titles = [
                command.title for command in app.get_system_commands(app.screen)
            ]
            self.assertEqual(titles, ["Theme", "Quit", "App info"])
            await pilot.press("ctrl+p")
            await self._wait_until(lambda: self._palette_has_options(app))
            self.assertFalse(app.screen.query_one("#--input").display)
            await pilot.press("escape")
            await self._wait_until(lambda: not isinstance(app.screen, CommandPalette))
            await pilot.pause()

    async def test_app_info_panel_displays_readme_and_closes(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("ctrl+p")
            await self._wait_until(lambda: self._palette_has_options(app))
            await pilot.press("ctrl+home", "enter")
            await self._wait_until(lambda: app.query_one(AppInfoPanel).display)
            markdown = app.query_one("#app-info-markdown", Markdown)
            await self._wait_until(lambda: "Quick Start" in markdown.source)
            await pilot.pause()

            panel = app.query_one(AppInfoPanel)
            self.assertTrue(panel.display)
            self.assertFalse(app.query_one("#command-list").display)
            self.assertFalse(app.query_one("#command-summary").display)
            self.assertIn("TerminalRunner", markdown.source)
            self.assertIn("Quick Start", markdown.source)

            markdown.post_message(Markdown.LinkClicked(markdown, "README.ru.md"))
            await self._wait_until(lambda: "Быстрый старт" in markdown.source)
            await pilot.pause()
            self.assertIn("Быстрый старт", markdown.source)

            markdown.post_message(Markdown.LinkClicked(markdown, "README.md"))
            await self._wait_until(lambda: "Quick Start" in markdown.source)
            await pilot.pause()
            self.assertIn("Quick Start", markdown.source)

            await pilot.press("escape")
            await pilot.pause()

            self.assertFalse(panel.display)
            self.assertTrue(app.query_one("#command-list").display)
            self.assertTrue(app.query_one("#command-summary").display)

    async def test_resizing_during_command_info_keeps_info_panel_focused(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f1")
            self.assertTrue(app.query_one(CommandInfoPanel).display)
            self.assertIs(app.focused, app.query_one("#command-info-close", Button))

            await pilot.resize_terminal(80, 30)
            await pilot.pause()

            self.assertTrue(app.query_one(CommandInfoPanel).display)
            self.assertIs(app.focused, app.query_one("#command-info-close", Button))

    async def test_left_and_right_switch_columns(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test(size=(80, 10)) as pilot:
            await pilot.pause()
            self.assertGreater(app.command_columns, 1)

            await pilot.press("right")
            self.assertEqual(app.selected_index, 1 + app.command_rows)

            await pilot.press("left")
            self.assertEqual(app.selected_index, 1)

    async def test_left_and_right_wrap_between_columns(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test(size=(80, 20)) as pilot:
            await pilot.pause()
            command_rows = app.command_rows
            app.commands = tuple(
                CommandDefinition(title=f"Command {index}", command="echo")
                for index in range(command_rows * 3)
            )
            app.selected_index = 1
            app.command_rows = 0
            await app._layout_commands(command_rows)

            await pilot.press("right", "right", "right")
            self.assertEqual(app.selected_index, 1)

            await pilot.press("left")
            self.assertEqual(app.selected_index, 1 + command_rows * 2)

    async def test_down_cycles_through_all_runnable_commands(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press(
                *(
                    "down"
                    for command in app.commands
                    if not command.is_separator
                )
            )

            self.assertEqual(app.selected_index, 1)

    async def test_command_summary_does_not_overlap_the_status_bar(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test(size=(80, 10)):
            command_line = app.query_one("#command-summary-command")
            status_bar = app.query_one("#status-bar")

            self.assertLessEqual(command_line.region.bottom, status_bar.region.y)

    async def test_left_and_right_select_command_above_separator(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test(size=(80, 20)) as pilot:
            await pilot.pause()
            command_rows = app.command_rows
            app.commands = tuple(
                CommandDefinition(
                    title=f"Command {index}",
                    command="echo",
                    is_separator=index == command_rows + 1,
                )
                for index in range(command_rows * 3)
            )
            app.selected_index = 1
            app.command_rows = 0
            await app._layout_commands(command_rows)

            await pilot.press("right")

            self.assertEqual(app.selected_index, command_rows)

    async def test_left_and_right_skip_separator_only_columns(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test(size=(80, 20)) as pilot:
            await pilot.pause()
            command_rows = app.command_rows
            app.commands = tuple(
                CommandDefinition(
                    title=f"Command {index}",
                    command="echo",
                    is_separator=command_rows <= index < command_rows * 2,
                )
                for index in range(command_rows * 3)
            )
            app.selected_index = 1
            app.command_rows = 0
            await app._layout_commands(command_rows)

            await pilot.press("right")

            self.assertEqual(app.selected_index, command_rows * 2 + 1)

    async def test_marks_command_failure_in_status(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test():
            app._finish_command(
                CommandResult(exit_code=2),
                datetime(2026, 8, 14, 9, 30),
                datetime(2026, 8, 14, 9, 31),
                "Full command description.",
                title="Build Project",
            )

            self.assertEqual(
                str(app.query_one("#status-message").render()),
                "❌ Build Project: View command output in the terminal.",
            )
            self.assertEqual(
                str(app.query_one("#command-timing").render()),
                "Started  09:30:00\nDuration 00:01:00\nFinished 09:31:00",
            )
            self.assertEqual(app.query_one("#status-bar").region.height, 2)
            self.assertEqual(app.title, "❌ TerminalRunner")

    async def test_marks_launch_error_and_success_in_status(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH, self.state_path)

        async with app.run_test():
            app._finish_command(
                CommandResult(error="Unable to start 'bad': not found"),
                title="Broken",
            )
            self.assertEqual(
                str(app.query_one("#status-message").render()),
                "❌ Broken: View command output in the terminal.",
            )
            self.assertEqual(app.title, "❌ TerminalRunner")

            app._finish_command(CommandResult(exit_code=0), title="Ok")
            self.assertEqual(
                str(app.query_one("#status-message").render()),
                "✅ Ok: View command output in the terminal.",
            )
            self.assertEqual(app.title, "✅ TerminalRunner")

    async def test_f1_shows_selected_command_information(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)

        async with app.run_test() as pilot:
            await pilot.press("f1")

            panel = app.query_one(CommandInfoPanel)
            self.assertEqual(
                panel.query_one("#command-info-title").render(), app.commands[1].title
            )
            self.assertEqual(
                panel.query_one("#command-info-description").render(),
                app.commands[1].description,
            )
            self.assertEqual(
                panel.query_one("#command-info-command").render(),
                app.commands[1].command,
            )

    async def test_command_information_closes_from_its_button(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)

        async with app.run_test() as pilot:
            await pilot.press("f1")
            await pilot.pause()
            await pilot.click("#command-info-close")
            await pilot.pause()

            self.assertFalse(app.query_one(CommandInfoPanel).display)

    async def test_command_information_closes_with_escape(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)

        async with app.run_test() as pilot:
            await pilot.press("f1")
            await pilot.press("escape")

            self.assertFalse(app.query_one(CommandInfoPanel).display)

    async def test_command_information_blocks_navigation_and_closes_with_enter(
        self,
    ) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)
        app.executor.run_in_terminal = Mock()

        async with app.run_test() as pilot:
            await pilot.press("f1")
            await pilot.press("down", "right")
            await pilot.click("#command-info-title")

            self.assertEqual(app.selected_index, 1)
            self.assertTrue(app.query_one(CommandInfoPanel).display)
            self.assertIs(app.focused, app.query_one("#command-info-close", Button))

            await pilot.press("enter")

            self.assertFalse(app.query_one(CommandInfoPanel).display)
            self.assertIs(app.focused, app.query_one("#command-1", Button))

        app.executor.run_in_terminal.assert_not_called()

    async def test_ctrl_d_opens_terminal_from_command_information(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)
        app.executor.open_terminal = Mock(return_value=CommandResult(exit_code=0))

        async with app.run_test() as pilot:
            await pilot.press("f1")
            with patch.object(app, "suspend") as suspend:
                await pilot.press("ctrl+d")

        suspend.assert_called_once()
        app.executor.open_terminal.assert_called_once_with()

    async def test_f1_toggles_command_information(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)

        async with app.run_test() as pilot:
            await pilot.press("f1")
            self.assertTrue(app.query_one(CommandInfoPanel).display)

            await pilot.press("f1")

            self.assertFalse(app.query_one(CommandInfoPanel).display)
            self.assertIs(app.focused, app.query_one("#command-1", Button))

    async def test_command_information_replaces_command_list_and_keeps_summary(
        self,
    ) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)

        async with app.run_test() as pilot:
            await pilot.press("f1")
            self.assertFalse(app.query_one("#commands-title").display)
            self.assertFalse(app.query_one("#command-list").display)
            panel = app.query_one(CommandInfoPanel)
            summary = app.query_one("#command-summary")
            self.assertTrue(panel.display)
            self.assertTrue(summary.display)
            self.assertEqual(panel.region.bottom, summary.region.y)
            await pilot.press("escape")
            self.assertTrue(app.query_one("#commands-title").display)

    async def test_command_opens_a_terminal_and_returns_to_the_interface(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)

        def start_session(
            command: CommandDefinition,
            session_id: int,
            *,
            on_exit: object = None,
        ) -> PtySession:
            del on_exit
            fake = FakePtyProcess(["ok\r\n"], exitstatus=0)
            fake.release()
            session = PtySession(
                session_id,
                command,
                ["cmd", "/c", command.command],
                spawner=lambda _argv, _dim: fake,
            )
            session.wait(timeout=2.0)

            def fake_attach() -> bool:
                self.assertEqual(app.title, "⠋ TerminalRunner")
                return False

            session.attach_stdio = fake_attach  # type: ignore[method-assign]
            return session

        app.executor.start_pty_session = Mock(side_effect=start_session)  # type: ignore[method-assign]

        async with app.run_test():
            with patch.object(app, "suspend") as suspend:
                app.action_run_selected()
            time_lines = str(app.query_one("#command-timing").render()).splitlines()
            self.assertEqual(len(time_lines), 3)
            self.assertTrue(time_lines[0].startswith("Started "))
            self.assertTrue(time_lines[1].startswith("Duration "))
            self.assertTrue(time_lines[2].startswith("Finished "))
            selected_command = app._selected_command()
            assert selected_command is not None
            tooltip = str(app.query_one("#status-message").tooltip or "")
            self.assertIn("Started ", tooltip)
            self.assertIn("Finished ", tooltip)
            self.assertIn("Duration ", tooltip)
            self.assertNotIn(selected_command.description, tooltip)
            self.assertEqual(app.query_one("#command-timing").tooltip, tooltip)
            self.assertEqual(app.title, "✅ TerminalRunner")
            self.assertEqual(
                str(app.query_one("#status-message").render()),
                f"✅ {selected_command.title}: View command output in the terminal.",
            )

        suspend.assert_called_once()
        selected_command = app._selected_command()
        assert selected_command is not None
        app.executor.start_pty_session.assert_called_once()

    async def test_ctrl_d_opens_an_interactive_terminal(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)
        app.executor.open_terminal = Mock(return_value=CommandResult(exit_code=0))

        async with app.run_test() as pilot:
            with patch.object(app, "suspend") as suspend:
                await pilot.press("ctrl+d")

        suspend.assert_called_once()
        app.executor.open_terminal.assert_called_once_with()

    async def test_ctrl_cyrillic_d_opens_an_interactive_terminal(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)
        app.executor.open_terminal = Mock(return_value=CommandResult(exit_code=0))

        async with app.run_test() as pilot:
            with patch.object(app, "suspend") as suspend:
                await pilot.press("ctrl+в")

        suspend.assert_called_once()
        app.executor.open_terminal.assert_called_once_with()

    async def test_clicking_background_restores_command_navigation(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)

        async with app.run_test() as pilot:
            await pilot.click(".panel-title")
            self.assertIs(app.focused, app.query_one("#command-1", Button))
            await pilot.press("down")
            self.assertEqual(app.selected_index, 2)

    async def test_tab_cycles_only_through_commands(self) -> None:
        app = TerminalRunnerApp(CATALOG_PATH)

        async with app.run_test() as pilot:
            await pilot.press("tab")
            self.assertEqual(app.selected_index, 2)
            self.assertIs(app.focused, app.query_one("#command-2", Button))

            await pilot.press("shift+tab")
            self.assertEqual(app.selected_index, 1)
            self.assertIs(app.focused, app.query_one("#command-1", Button))

    async def test_f2_opens_config_editor_and_escape_closes_it(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        initial_yaml = (
            "commands:\n"
            "  - title: Hello\n"
            "    description: Print greeting\n"
            "    command: echo hello\n"
        )
        config_path.write_text(initial_yaml, encoding="utf-8")
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("f2")

            panel = app.query_one(ConfigEditorPanel)
            editor = panel.query_one("#config-editor-input", TextArea)
            self.assertTrue(panel.display)
            self.assertFalse(app.query_one("#commands-title").display)
            self.assertFalse(app.query_one("#command-list").display)
            self.assertFalse(app.query_one("#command-summary").display)
            self.assertTrue(app.query_one("#status-bar").display)
            self.assertEqual(
                str(panel.query_one("#config-editor-path").render()),
                str(config_path),
            )
            self.assertEqual(editor.text, initial_yaml)
            self.assertEqual(editor.language, "yaml")
            self.assertTrue(editor._highlights)
            self.assertIs(app.focused, editor)

            await pilot.press("escape")

            self.assertFalse(panel.display)
            self.assertTrue(app.query_one("#commands-title").display)
            self.assertTrue(app.query_one("#command-list").display)
            self.assertTrue(app.query_one("#command-summary").display)
            self.assertIs(app.focused, app.query_one("#command-0", Button))

    async def test_f2_toggles_config_editor_and_close_button_returns(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: Hello\n    command: echo hello\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("f2")
            self.assertTrue(app.query_one(ConfigEditorPanel).display)

            await pilot.press("f2")
            self.assertFalse(app.query_one(ConfigEditorPanel).display)
            self.assertIs(app.focused, app.query_one("#command-0", Button))

            await pilot.press("f2")
            await pilot.click("#config-editor-close")
            self.assertFalse(app.query_one(ConfigEditorPanel).display)
            self.assertIs(app.focused, app.query_one("#command-0", Button))

    async def test_tab_and_arrows_work_inside_config_editor(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n"
            "  - title: First\n"
            "    command: echo 1\n"
            "  - title: Second\n"
            "    command: echo 2\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("f2")
            editor = app.query_one("#config-editor-input", TextArea)
            editor.load_text("")
            await pilot.press("tab")
            await pilot.press("down")

            self.assertEqual(editor.text, "  ")
            self.assertEqual(app.selected_index, 0)

    async def test_ctrl_s_saves_config_and_reloads_commands(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n"
            "  - title: First\n"
            "    description: Old description\n"
            "    command: echo first\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path, self.state_path)
        updated_yaml = (
            "shell: pwsh\n"
            "commands:\n"
            "  - title: Updated\n"
            "    description: New description\n"
            "    command: Write-Host updated\n"
            "  - title: Second\n"
            "    command: Write-Host second\n"
        )

        async with app.run_test() as pilot:
            await pilot.press("f2")
            editor = app.query_one("#config-editor-input", TextArea)
            editor.load_text(updated_yaml)
            await pilot.press("ctrl+s")
            await pilot.pause()

            panel = app.query_one(ConfigEditorPanel)
            self.assertTrue(panel.display)
            status = app.query_one("#status-message")
            self.assertTrue(status.has_class("status-success"))
            self.assertEqual(str(status.render()), "✅ Config saved and reloaded")
            self.assertEqual(config_path.read_text(encoding="utf-8"), updated_yaml)
            self.assertEqual(app.executor.shell, "pwsh")
            self.assertEqual([cmd.title for cmd in app.commands], ["Updated", "Second"])

            await pilot.press("escape")
            self.assertEqual(
                str(app.query_one("#status-message").render()),
                "✅ Config saved and reloaded",
            )
            self.assertIs(app.focused, app.query_one("#command-0", Button))
            self.assertEqual(
                app.query_one("#command-summary-command").render(),
                "Write-Host updated",
            )

    async def test_ctrl_cyrillic_s_saves_config_and_reloads_commands(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: First\n    command: echo 1\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path, self.state_path)
        updated_yaml = "commands:\n  - title: Reloaded\n    command: echo 2\n"

        async with app.run_test() as pilot:
            await pilot.press("f2")
            app.query_one("#config-editor-input", TextArea).load_text(updated_yaml)
            await pilot.press("ctrl+ы")
            await pilot.pause()

            self.assertEqual([cmd.title for cmd in app.commands], ["Reloaded"])
            self.assertEqual(config_path.read_text(encoding="utf-8"), updated_yaml)

    async def test_ctrl_s_with_invalid_config_does_not_overwrite_file(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        initial_yaml = "commands:\n  - title: First\n    command: echo 1\n"
        config_path.write_text(initial_yaml, encoding="utf-8")
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("f2")
            panel = app.query_one(ConfigEditorPanel)
            panel.query_one("#config-editor-input", TextArea).load_text(
                "commands:\n  - title: Broken\n    unknown_key: 1\n"
            )
            await pilot.press("ctrl+s")
            await pilot.pause()

            status = app.query_one("#status-message")
            self.assertTrue(status.has_class("status-error"))
            self.assertIn("unknown fields: unknown_key", str(status.render()))
            self.assertEqual(config_path.read_text(encoding="utf-8"), initial_yaml)
            self.assertEqual([cmd.title for cmd in app.commands], ["First"])

            await pilot.press("escape")
            self.assertIsInstance(app.screen, ConfirmDiscardDialog)
            await pilot.click("#confirm-discard")
            self.assertEqual(str(app.query_one("#status-message").render()), "  ")

    async def test_f2_recovers_from_broken_startup_configuration(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text("commands: [", encoding="utf-8")
        app = TerminalRunnerApp(config_path, self.state_path)
        fixed_yaml = "commands:\n  - title: Recovered\n    command: echo ok\n"

        async with app.run_test() as pilot:
            self.assertIsNotNone(app.configuration_error)
            self.assertTrue(app.query_one("#configuration-error").display)

            await pilot.press("f2")
            app.query_one("#config-editor-input", TextArea).load_text(fixed_yaml)
            await pilot.press("ctrl+s")
            await pilot.pause()

            self.assertIsNone(app.configuration_error)
            self.assertEqual([cmd.title for cmd in app.commands], ["Recovered"])

            await pilot.press("escape")
            self.assertTrue(app.query_one("#command-list").display)
            self.assertIs(app.focused, app.query_one("#command-0", Button))

    async def test_resizing_during_config_editor_keeps_editor_focused(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: Hello\n    command: echo hi\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f2")
            editor = app.query_one("#config-editor-input", TextArea)
            self.assertIs(app.focused, editor)
            self.assertGreaterEqual(editor.size.height, 15)

            await pilot.resize_terminal(80, 30)
            await pilot.pause()

            self.assertTrue(app.query_one(ConfigEditorPanel).display)
            self.assertIs(app.focused, editor)

    async def test_f2_creates_example_config_when_missing(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test() as pilot:
            self.assertIsNotNone(app.configuration_error)
            self.assertIn(
                "Press F2 to create an example configuration.",
                str(app.query_one("#configuration-error").render()),
            )
            self.assertFalse(config_path.exists())

            await pilot.press("f2")
            await pilot.pause()

            self.assertTrue(config_path.is_file())
            self.assertEqual(
                config_path.read_text(encoding="utf-8"),
                CATALOG_PATH.read_text(encoding="utf-8"),
            )
            self.assertIsNone(app.configuration_error)
            panel = app.query_one(ConfigEditorPanel)
            self.assertTrue(panel.display)
            self.assertFalse(panel.is_dirty())
            self.assertEqual(
                str(app.query_one("#status-message").render()),
                "✅ Created example config",
            )

            await pilot.press("escape")
            self.assertFalse(panel.display)
            self.assertTrue(app.query_one("#command-list").display)
            self.assertGreater(len(app.commands), 0)

    async def test_closing_dirty_config_editor_prompts_and_can_cancel(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        initial_yaml = "commands:\n  - title: Hello\n    command: echo hello\n"
        config_path.write_text(initial_yaml, encoding="utf-8")
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("f2")
            panel = app.query_one(ConfigEditorPanel)
            editor = panel.query_one("#config-editor-input", TextArea)
            editor.load_text(
                "commands:\n  - title: Changed\n    command: echo changed\n"
            )

            await pilot.press("escape")
            self.assertIsInstance(app.screen, ConfirmDiscardDialog)

            await pilot.press("escape")
            self.assertNotIsInstance(app.screen, ConfirmDiscardDialog)
            self.assertTrue(panel.display)
            self.assertIs(app.focused, editor)

            await pilot.press("f2")
            self.assertIsInstance(app.screen, ConfirmDiscardDialog)
            await pilot.click("#confirm-cancel")
            self.assertTrue(panel.display)
            self.assertIs(app.focused, editor)

    async def test_closing_dirty_config_editor_discards_on_confirm(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        initial_yaml = "commands:\n  - title: Hello\n    command: echo hello\n"
        config_path.write_text(initial_yaml, encoding="utf-8")
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("f2")
            panel = app.query_one(ConfigEditorPanel)
            panel.query_one("#config-editor-input", TextArea).load_text(
                "commands:\n  - title: Changed\n    command: echo changed\n"
            )

            await pilot.click("#config-editor-close")
            self.assertIsInstance(app.screen, ConfirmDiscardDialog)
            await self._wait_until(lambda: bool(app.screen.query("#confirm-discard")))
            await pilot.click("#confirm-discard")

            self.assertFalse(panel.display)
            self.assertEqual(config_path.read_text(encoding="utf-8"), initial_yaml)
            self.assertEqual([cmd.title for cmd in app.commands], ["Hello"])

    async def test_quitting_dirty_config_editor_prompts_confirmation(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: Hello\n    command: echo hello\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("f2")
            panel = app.query_one(ConfigEditorPanel)
            panel.query_one("#config-editor-input", TextArea).load_text(
                "commands:\n  - title: Changed\n    command: echo changed\n"
            )

            await pilot.press("ctrl+q")
            self.assertIsInstance(app.screen, ConfirmDiscardDialog)
            await pilot.click("#confirm-cancel")
            self.assertTrue(panel.display)
            self.assertIsNone(app.return_code)

    async def test_f1_and_f3_switch_from_config_editor(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: Hello\n    command: echo hello\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path, self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("f2")
            editor_panel = app.query_one(ConfigEditorPanel)
            self.assertTrue(editor_panel.display)

            await pilot.press("f1")
            self.assertFalse(editor_panel.display)
            self.assertTrue(app.query_one(CommandInfoPanel).display)

            await pilot.press("f2")
            self.assertTrue(editor_panel.display)
            await pilot.press("f3")
            self.assertFalse(editor_panel.display)
            self.assertTrue(app.query_one(SessionsPanel).display)

            # Dirty editor still asks before switching via F1/F3
            await pilot.press("f2")
            editor_panel.query_one("#config-editor-input", TextArea).load_text(
                "commands:\n  - title: Changed\n    command: echo changed\n"
            )
            await pilot.press("f3")
            self.assertIsInstance(app.screen, ConfirmDiscardDialog)
            await pilot.click("#confirm-discard")
            self.assertFalse(editor_panel.display)
            self.assertTrue(app.query_one(SessionsPanel).display)

    async def test_background_run_and_ctrl_d_fork_and_sessions_panel(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            (
                "commands:\n"
                "  - title: First\n"
                "    description: First desc\n"
                "    command: echo first\n"
                "  - title: Second\n"
                "    description: Second desc\n"
                "    command: echo second\n"
            ),
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path, self.state_path)
        fakes: list[FakePtyProcess] = []

        def start_session(
            command: CommandDefinition,
            session_id: int,
            *,
            on_exit: object = None,
        ) -> PtySession:
            del on_exit
            fake = FakePtyProcess(["out\r\n"], exitstatus=0)
            fakes.append(fake)
            return PtySession(
                session_id,
                command,
                ["cmd", "/c", command.command],
                spawner=lambda _argv, _dim: fake,
            )

        app.executor.start_pty_session = Mock(side_effect=start_session)  # type: ignore[method-assign]
        app.executor.open_terminal = Mock(return_value=CommandResult(exit_code=0))  # type: ignore[method-assign]

        async with app.run_test() as pilot:
            # Footer separates Ctrl bindings, window-specific 'b', and F-keys
            self.assertEqual(len(app.query("Footer .footer-separator")), 2)
            self.assertEqual(
                [k.description for k in app.query("Footer FooterKey")[:-1]],
                [
                    "shell",
                    "new shell",
                    "filter",
                    "workdir",
                    "run bg",
                    "cmd info",
                    "edit cmds",
                    "sessions",
                    "reload cmds",
                ],
            )

            self.assertEqual(
                [
                    k.key_display
                    for k in app.query("Footer FooterKey")
                    if k.key in {"1", "2", "3", "5"}
                ],
                ["F1/1", "F2/2", "F3/3", "F5/5"],
            )
            # Launch first command in background with fallback hotkey 'b'
            await pilot.press("b")
            self.assertEqual(len(app.sessions), 1)
            self.assertTrue(
                app.query_one("#command-0", Button).has_class("is-running")
            )

            # With 1 running session, Ctrl+D attaches directly to that session
            with patch.object(app, "_attach_session") as attach_mock:
                await pilot.press("ctrl+d")
            attach_mock.assert_called_once_with(app.sessions[0])

            # F3 opens the SessionsPanel picker
            await pilot.press("f3")
            await pilot.pause()
            sessions_panel = app.query_one(SessionsPanel)
            self.assertTrue(sessions_panel.display)
            self.assertFalse(app.query_one("#commands-title", Static).display)
            self.assertEqual(len(app.query("#sessions-new-terminal")), 1)
            self.assertEqual(len(app.query("Footer .footer-separator")), 1)
            self.assertEqual(
                [k.description for k in app.query("Footer FooterKey")][2:-1],
                ["attach", "kill/clear", "clear done", "close"],
            )
            self.assertEqual(
                app.query("Footer FooterKey")[0].description,
                "shell",
            )
            self.assertEqual(app.query("Footer FooterKey")[2].key_display, "enter")

            # Clicking "New terminal" inside SessionsPanel opens a new interactive shell
            with patch.object(app, "suspend"):
                await pilot.click("#sessions-new-terminal")
            app.executor.open_terminal.assert_called_once()
            await pilot.press("escape")
            self.assertFalse(sessions_panel.display)

            # Launch second command in background using Cyrillic layout ('и' for 'b')
            await pilot.press("down", "и")
            self.assertEqual(len(app.sessions), 2)

            # With 2+ running sessions, Ctrl+D opens the SessionsPanel picker
            await pilot.press("ctrl+d")
            await pilot.pause()
            self.assertTrue(sessions_panel.display)

            # Summary reflects highlighted session and updates on navigation
            # Newest running session ("Second") is sorted to index 0
            self.assertEqual(
                str(app.query_one("#command-summary-description", Static).render()),
                "First desc",
            )
            self.assertIn(
                "First: Running in background",
                str(app.query_one("#status-message", Static).render()),
            )
            running_time = str(
                app.query_one("#command-timing", Static).render()
            ).splitlines()
            self.assertEqual(len(running_time), 3)
            self.assertTrue(running_time[0].startswith("Started "))
            self.assertTrue(running_time[1].startswith("Duration "))
            self.assertEqual(running_time[2], "Finished         ")
            sessions_list = app.query_one("#sessions-list", OptionList)
            self.assertEqual(
                str(sessions_list.get_option_at_index(0).prompt),
                "⏳  Second",
            )
            self.assertEqual(
                str(sessions_list.get_option_at_index(1).prompt),
                "⏳  First",
            )
            await pilot.press("up")
            self.assertEqual(
                str(app.query_one("#command-summary-description", Static).render()),
                "Second desc",
            )
            self.assertIn(
                "Second: Running in background",
                str(app.query_one("#status-message", Static).render()),
            )

            # Ctrl+D inside SessionsPanel attaches to the highlighted session
            with patch.object(app, "_attach_session_by_id") as attach_by_id_mock:
                await pilot.press("ctrl+d")
            attach_by_id_mock.assert_called_once_with(app.sessions[1].id)

            # Finish first session and clear finished sessions with Cyrillic 'с' ('c')
            fakes[0].release()
            app.sessions[0].wait(timeout=2.0)
            await pilot.press("с")
            self.assertEqual(len(app.sessions), 1)

            # Stop remaining session with Cyrillic 'ч' ('x'), then re-launch
            await pilot.press("ч")
            self.assertEqual(len(app.sessions), 0)
            self.assertTrue(fakes[1].terminated)
            await pilot.press("escape", "b")
            self.assertEqual(len(app.sessions), 1)

            # Close panel restores #commands-title and selected command summary
            await pilot.press("f3")
            self.assertTrue(sessions_panel.display)
            await pilot.press("escape")
            self.assertFalse(sessions_panel.display)
            self.assertTrue(app.query_one("#commands-title", Static).display)
            self.assertEqual(
                str(app.query_one("#command-summary-description", Static).render()),
                "Second desc",
            )
            await pilot.press("ctrl+q")
            self.assertIsInstance(app.screen, ConfirmQuitDialog)
            await pilot.click("#confirm-quit")
            await pilot.pause()

        self.assertTrue(fakes[2].terminated)

    async def test_ctrl_d_works_in_config_editor(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n"
            "  - title: First\n"
            "    description: First desc\n"
            "    command: echo 1\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)
        async with app.run_test() as pilot:
            await pilot.press("f2")
            await pilot.pause()
            editor = app.query_one(ConfigEditorPanel)
            self.assertTrue(editor.display)
            self.assertEqual(
                [k.description for k in app.query("Footer FooterKey")[:-1]],
                ["shell", "new shell", "save", "close"],
            )
            with (
                patch.object(app, "suspend") as suspend,
                patch.object(
                    app.executor,
                    "open_terminal",
                    return_value=CommandResult(exit_code=0),
                ) as open_terminal,
            ):
                await pilot.press("ctrl+d")
            suspend.assert_called_once()
            open_terminal.assert_called_once()
            self.assertTrue(editor.display)

    async def test_f3_hides_configuration_error_and_restores_it_on_close(self) -> None:
        missing_path = Path(self.tempdir.name) / "missing.yaml"
        app = TerminalRunnerApp(config_path=missing_path, state_path=self.state_path)

        async with app.run_test() as pilot:
            error_view = app.query_one("#configuration-error", Static)
            sessions_panel = app.query_one(SessionsPanel)
            self.assertTrue(error_view.display)

            await pilot.press("f3")
            self.assertFalse(error_view.display)
            self.assertTrue(sessions_panel.display)

            await pilot.press("escape")
            self.assertFalse(sessions_panel.display)
            self.assertTrue(error_view.display)

    async def test_background_start_error_reports_failure_status(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: Broken\n    command: missing_bin\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)

        def fail_start(
            command: CommandDefinition,
            session_id: int,
            *,
            on_exit: object = None,
        ) -> PtySession:
            del on_exit

            def raise_os_error(
                _argv: list[str], _dim: tuple[int, int]
            ) -> FakePtyProcess:
                raise FileNotFoundError("no such file")

            return PtySession(
                session_id,
                command,
                ["missing_bin"],
                spawner=raise_os_error,
            )

        app.executor.start_pty_session = Mock(side_effect=fail_start)  # type: ignore[method-assign]

        async with app.run_test() as pilot:
            await pilot.press("b")
            status_text = str(app.query_one("#status-message", Static).render())
            self.assertTrue(status_text.startswith("❌"))

    async def test_on_session_exit_ignores_removed_session_and_preserves_editor_status(
        self,
    ) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: First\n    command: echo 1\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)
        command = CommandDefinition(title="First", command="echo 1")
        fake = FakePtyProcess(["1\r\n"], exitstatus=0)
        fake.release()
        session = PtySession(
            1,
            command,
            ["cmd", "/c", "echo 1"],
            spawner=lambda _argv, _dim: fake,
        )
        session.wait(timeout=2.0)

        async with app.run_test() as pilot:
            # Removed session does not update status
            app._set_status("Keep me")
            app._on_session_exit(session)
            self.assertEqual(
                str(app.query_one("#status-message", Static).render()),
                "Keep me",
            )

            # Active session exiting while editor is open does not clobber editor status
            app.sessions.append(session)
            await pilot.press("f2")
            app.query_one("#config-editor-input", TextArea).load_text(
                "commands:\n  - title: Edited\n    command: echo 2\n"
            )
            await pilot.pause()
            self.assertEqual(
                str(app.query_one("#status-message", Static).render()),
                "Unsaved changes",
            )
            app._on_session_exit(session)
            self.assertEqual(
                str(app.query_one("#status-message", Static).render()),
                "Unsaved changes",
            )

    async def test_stopping_running_session_updates_status_bar(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: Worker\n    command: echo work\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)
        fake = FakePtyProcess(["out\r\n"], exitstatus=0)

        def start_session(
            command: CommandDefinition,
            session_id: int,
            *,
            on_exit: object = None,
        ) -> PtySession:
            del on_exit
            return PtySession(
                session_id,
                command,
                ["cmd", "/c", command.command],
                spawner=lambda _argv, _dim: fake,
            )

        app.executor.start_pty_session = Mock(side_effect=start_session)  # type: ignore[method-assign]

        async with app.run_test() as pilot:
            await pilot.press("b")
            self.assertIn(
                "Running in background",
                str(app.query_one("#status-message", Static).render()),
            )
            await pilot.press("f3")
            await pilot.press("x")
            self.assertEqual(app.sessions, [])
            status_text = str(app.query_one("#status-message", Static).render())
            self.assertNotIn("Running in background", status_text)
            self.assertIn("Stopped", status_text)

    async def test_inline_filter_filters_commands_and_resets_on_escape(self) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            """commands:
  - title: Build Tools
  - title: Run Tests
    description: Execute unit suite
    command: py -m unittest
  - title: Deploy
  - title: Ship Prod
    description: Push release
    command: deploy.sh
""",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)
        async with app.run_test() as pilot:
            await pilot.press("slash")
            filter_input = app.query_one("#command-filter-input", Input)
            self.assertTrue(app.query_one("#command-filter-bar").display)
            self.assertIs(app.focused, filter_input)

            filter_input.value = "deploy"
            await pilot.pause()

            self.assertNotIn(
                "close",
                [k.description for k in app.query("Footer FooterKey")],
            )

            buttons = list(app.query("#command-list Button"))
            self.assertEqual(
                [str(btn.label) for btn in buttons],
                ["Deploy", "Ship Prod"],
            )
            self.assertEqual(app.selected_index, 3)

            await pilot.press("escape")
            await pilot.pause()
            self.assertFalse(app.query_one("#command-filter-bar").display)
            self.assertEqual(len(list(app.query("#command-list Button"))), 4)

    async def test_confirm_command_prompts_before_foreground_and_background_run(
        self,
    ) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            """commands:
  - title: Dangerous
    command: rm -rf build
    confirm: true
""",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)
        app._execute_command = Mock()  # type: ignore[method-assign]

        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, ConfirmCommandDialog)
            # Cancel is focused by default
            await pilot.press("enter")
            await pilot.pause()
            app._execute_command.assert_not_called()

            await pilot.press("b")
            await pilot.pause()
            self.assertIsInstance(app.screen, ConfirmCommandDialog)
            await pilot.press("n")
            await pilot.pause()
            app._execute_command.assert_not_called()

            await pilot.press("b")
            await pilot.pause()
            self.assertIsInstance(app.screen, ConfirmCommandDialog)
            await pilot.press("y")
            await pilot.pause()
            app._execute_command.assert_called_once()
            self.assertEqual(
                app._execute_command.call_args.kwargs, {"background": True}
            )

    async def test_working_directory_dialog_sets_and_resets_cwd(self) -> None:
        target_dir = Path(self.tempdir.name) / "subdir"
        target_dir.mkdir()
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: Work\n    command: echo ok\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)
        fake = FakePtyProcess(["ok\r\n"], exitstatus=0)
        captured_cwds: list[str | None] = []

        def start_session(
            command: CommandDefinition,
            session_id: int,
            *,
            cwd: str | None = None,
            on_exit: object = None,
        ) -> PtySession:
            del on_exit
            captured_cwds.append(cwd)
            return PtySession(
                session_id,
                command,
                ["cmd", "/c", command.command],
                cwd=cwd,
                spawner=lambda _argv, _dim, cwd=None: fake,
            )

        app.executor.start_pty_session = Mock(side_effect=start_session)  # type: ignore[method-assign]

        async with app.run_test() as pilot:
            await pilot.press("w")
            await pilot.pause()
            self.assertIsInstance(app.screen, WorkingDirectoryDialog)

            path_input = app.screen.query_one("#working-dir-input", Input)
            path_input.value = str(target_dir / "missing")
            await pilot.pause()
            await pilot.click("#working-dir-apply")
            await pilot.pause()
            self.assertIsInstance(app.screen, WorkingDirectoryDialog)
            self.assertTrue(app.screen.query_one("#working-dir-error").display)

            path_input.value = str(target_dir)
            apply_button = app.screen.query_one("#working-dir-apply", Button)
            await self._wait_until(lambda: not apply_button.has_class("-active"))
            await pilot.click("#working-dir-apply")
            await pilot.pause()
            self.assertEqual(app.working_directory, target_dir.resolve())
            self.assertIn(
                str(target_dir.resolve()),
                str(app.query_one("#commands-title", Static).render()),
            )

            await pilot.press("b")
            await pilot.pause()
            self.assertEqual(captured_cwds, [str(target_dir.resolve())])

            await pilot.press("w")
            await pilot.pause()
            await pilot.click("#working-dir-reset")
            await pilot.pause()
            self.assertIsNone(app.working_directory)
            self.assertEqual(
                str(app.query_one("#commands-title", Static).render()),
                f"Working dir: {Path.cwd()}",
            )

    async def test_f5_reloads_external_changes_and_preserves_catalog_on_error(
        self,
    ) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: Alpha\n    command: echo 1\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)

        async with app.run_test() as pilot:
            config_path.write_text(
                """commands:
  - title: Alpha
    command: echo 1
  - title: Beta
    command: echo 2
""",
                encoding="utf-8",
            )
            await pilot.press("f5")
            await pilot.pause()
            self.assertEqual(len(app.commands), 2)
            self.assertIn(
                "Config reloaded",
                str(app.query_one("#status-message", Static).render()),
            )

            config_path.write_text("commands: [broken", encoding="utf-8")
            await pilot.press("f5")
            await pilot.pause()
            self.assertEqual(len(app.commands), 2)
            self.assertTrue(
                str(app.query_one("#status-message", Static).render()).startswith("❌")
            )

    async def test_background_default_command_swaps_enter_and_b_and_updates_footer(
        self,
    ) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            """commands:
  - title: Regular
    command: echo regular
  - title: Server
    command: echo server
    background: true
""",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)
        fake_proc = FakePtyProcess(["out\r\n"], exitstatus=0)
        session = PtySession(
            1,
            app.commands[1],
            ["cmd", "/c", app.commands[1].command],
            spawner=lambda _argv, _dim: fake_proc,
        )
        app.executor.start_pty_session = Mock(return_value=session)  # type: ignore[method-assign]

        async with app.run_test() as pilot:
            # Default command shows "run bg"
            footer_descriptions = [
                k.description for k in app.query("Footer FooterKey")
            ]
            self.assertIn("run bg", footer_descriptions)
            self.assertNotIn("run shell", footer_descriptions)

            # Moving to background: true command updates footer hint to "run shell"
            await pilot.press("down")
            await pilot.pause()
            footer_descriptions = [
                k.description for k in app.query("Footer FooterKey")
            ]
            self.assertIn("run shell", footer_descriptions)
            self.assertNotIn("run bg", footer_descriptions)

            # Enter launches in background without suspending
            with patch.object(app, "suspend") as suspend:
                await pilot.press("enter")
            suspend.assert_not_called()
            app.executor.start_pty_session.assert_called_once()
            self.assertEqual(len(app.sessions), 1)

            # 'b' launches in terminal (attached)
            with (
                patch.object(app, "suspend") as suspend,
                patch.object(session, "attach_stdio", return_value=False) as attach,
            ):
                await pilot.press("b")
            suspend.assert_called_once()
            attach.assert_called_once()
            fake_proc.release()
            session.wait(timeout=2.0)

    async def test_filter_keeps_running_indicator_and_sessions_panel_updated(
        self,
    ) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            """commands:
  - title: Alpha
    command: echo alpha
  - title: Beta
    command: echo beta
""",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)
        fake_proc = FakePtyProcess(["out\r\n"], exitstatus=0)

        def start_session(
            command: CommandDefinition,
            session_id: int,
            on_exit: Callable[[PtySession], None] | None = None,
        ) -> PtySession:
            return PtySession(
                session_id,
                command,
                ["cmd", "/c", command.command],
                on_exit=on_exit,
                spawner=lambda _argv, _dim: fake_proc,
            )

        app.executor.start_pty_session = Mock(side_effect=start_session)  # type: ignore[method-assign]

        async with app.run_test() as pilot:
            await pilot.press("slash")
            await pilot.press("b", "e", "t", "a")
            await pilot.pause()

            await pilot.press("down", "b")
            await pilot.pause()
            beta_button = app.query_one("#command-1", Button)
            self.assertTrue(beta_button.has_class("is-running"))

            await pilot.press("f3")
            await pilot.pause()
            sessions_list = app.query_one("#sessions-list", OptionList)
            self.assertEqual(sessions_list.option_count, 1)
            self.assertIn("⏳", str(sessions_list.get_option_at_index(0).prompt))

            fake_proc.release()
            app.sessions[0].wait(timeout=2.0)
            await pilot.pause()
            self.assertEqual(
                str(sessions_list.get_option_at_index(0).prompt),
                "✅  Beta",
            )
            finished_time = str(
                app.query_one("#command-timing", Static).render()
            ).splitlines()
            self.assertEqual(len(finished_time), 3)
            self.assertTrue(finished_time[0].startswith("Started "))
            self.assertTrue(finished_time[1].startswith("Duration "))
            self.assertTrue(finished_time[2].startswith("Finished "))
            self.assertNotEqual(finished_time[2], "Finished         ")

            await pilot.press("escape")
            await pilot.pause()
            self.assertFalse(
                app.query_one("#command-1", Button).has_class("is-running")
            )
            await pilot.press("escape")
            await pilot.pause()
            self.assertFalse(app.query_one("#command-filter-bar").display)

    async def test_running_command_duration_updates_live_and_stops_on_exit(
        self,
    ) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: First\n    command: echo 1\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)
        fake = FakePtyProcess(["out\r\n"], exitstatus=0)

        def start_session(
            command: CommandDefinition,
            session_id: int,
            *,
            on_exit: Callable[[PtySession], None] | None = None,
        ) -> PtySession:
            return PtySession(
                session_id,
                command,
                ["cmd", "/c", command.command],
                spawner=lambda _argv, _dim: fake,
                on_exit=on_exit,
            )

        app.executor.start_pty_session = Mock(side_effect=start_session)  # type: ignore[method-assign]

        async with app.run_test() as pilot:
            await pilot.press("b")
            await pilot.pause()
            self.assertIsNotNone(app._timing_timer)
            session = app.sessions[0]
            session.started_at = datetime.now() - timedelta(seconds=5)
            app._refresh_running_timing()
            lines = str(app.query_one("#command-timing", Static).render()).splitlines()
            self.assertEqual(lines[1], "Duration 00:00:05")

            fake.release()
            session.wait(timeout=2.0)
            await pilot.pause()
            self.assertIsNone(app._timing_timer)

    async def test_ctrl_f_opens_new_terminal_with_running_background_session(
        self,
    ) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n  - title: Build\n    command: echo build\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)
        fake = FakePtyProcess(["out\r\n"], exitstatus=0)

        def start_session(
            command: CommandDefinition,
            session_id: int,
            *,
            on_exit: Callable[[PtySession], None] | None = None,
        ) -> PtySession:
            return PtySession(
                session_id,
                command,
                ["cmd", "/c", command.command],
                spawner=lambda _argv, _dim: fake,
                on_exit=on_exit,
            )

        app.executor.start_pty_session = Mock(side_effect=start_session)  # type: ignore[method-assign]
        app.executor.open_terminal = Mock(return_value=CommandResult(exit_code=0))  # type: ignore[method-assign]

        async with app.run_test() as pilot:
            await pilot.press("b")
            await pilot.pause()
            self.assertEqual(len(app.sessions), 1)

            with patch.object(app, "suspend"):
                await pilot.press("ctrl+t")
            app.executor.open_terminal.assert_called_once_with()
            self.assertFalse(app.query_one(SessionsPanel).display)

            fake.release()
            app.sessions[0].wait(timeout=2.0)

    async def test_digit_shortcuts_work_on_main_screen_and_type_in_inputs(
        self,
    ) -> None:
        config_path = Path(self.tempdir.name) / "commands.yaml"
        config_path.write_text(
            "commands:\n"
            "  - title: Cmd 1235\n"
            "    description: Desc\n"
            "    command: echo 1\n",
            encoding="utf-8",
        )
        app = TerminalRunnerApp(config_path=config_path, state_path=self.state_path)

        async with app.run_test() as pilot:
            await pilot.press("1")
            await pilot.pause()
            self.assertTrue(app.query_one(CommandInfoPanel).display)
            await pilot.press("escape")

            await pilot.press("3")
            await pilot.pause()
            self.assertTrue(app.query_one(SessionsPanel).display)
            await pilot.press("escape")

            await pilot.press("2")
            await pilot.pause()
            editor = app.query_one(ConfigEditorPanel)
            self.assertTrue(editor.display)
            await pilot.press("1", "2", "3", "5")
            self.assertTrue(editor.editor_text().startswith("1235"))
            await pilot.press("f2")
            await pilot.click("#confirm-discard")
            await pilot.pause()

            await pilot.press("slash", "1", "2", "3", "5")
            await pilot.pause()
            self.assertEqual(
                app.query_one("#command-filter-input", Input).value, "1235"
            )
            await pilot.press("escape")

            config_path.write_text(
                "commands:\n"
                "  - title: Reloaded\n"
                "    description: New desc\n"
                "    command: echo 2\n",
                encoding="utf-8",
            )
            await pilot.press("5")
            await pilot.pause()
            self.assertEqual(app.commands[0].title, "Reloaded")
