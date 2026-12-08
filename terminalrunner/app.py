from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from itertools import cycle
import math
from pathlib import Path
import sys
from threading import Event, Thread

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.events import (
    Click,
    DescendantFocus,
    Enter,
    MouseScrollDown,
    MouseScrollUp,
    Resize,
)
from textual.timer import Timer
from textual.widgets import Button, Footer, Static

from .config import ConfigurationError, default_config_path, load_catalog
from .models import CommandDefinition
from .runner import CommandExecutor, CommandResult
from .state import AppState, default_state_path, load_state, save_state


class CommandInfoPanel(Vertical):
    def __init__(self, on_close: Callable[[], None]) -> None:
        super().__init__(id="command-details")
        self.on_close = on_close

    def compose(self) -> ComposeResult:
        with Vertical(id="command-info"):
            yield Static("COMMAND INFO", classes="panel-title")
            yield Static("TITLE", classes="info-label")
            yield Static("", id="command-info-title")
            yield Static("DESCRIPTION", classes="info-label")
            yield Static("", id="command-info-description")
            yield Static("COMMAND", classes="info-label")
            yield Static("", id="command-info-command")
            yield Static("F1, Esc, Enter, or Close to return", classes="help-hint")
            yield Button("Close", id="command-info-close", classes="close-button")

    def show_command(self, command: CommandDefinition) -> None:
        self.query_one("#command-info-title", Static).update(command.title)
        self.query_one("#command-info-description", Static).update(
            command.description
        )
        self.query_one("#command-info-command", Static).update(command.command)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "command-info-close":
            self.on_close()
            event.stop()


class CommandGrid(Horizontal):
    """A horizontally scrolling command grid controlled by the mouse wheel."""

    def _on_mouse_scroll_up(self, event: MouseScrollUp) -> None:
        if event.ctrl or event.shift:
            super()._on_mouse_scroll_up(event)
        elif self._scroll_left_for_pointer(animate=False):
            event.stop()

    def _on_mouse_scroll_down(self, event: MouseScrollDown) -> None:
        if event.ctrl or event.shift:
            super()._on_mouse_scroll_down(event)
        elif self._scroll_right_for_pointer(animate=False):
            event.stop()


class TerminalRunnerApp(App[None]):
    CSS_PATH = "app.tcss"
    APP_NAME = "TerminalRunner"
    TITLE = APP_NAME
    BINDINGS = [
        Binding("ctrl+d", "open_terminal", "terminal"),
        Binding("ctrl+q", "quit", "quit"),
        Binding("f1", "show_command", "command info"),
        Binding("escape", "close_command_info", show=False),
        Binding("tab", "select_next", show=False, priority=True),
        Binding("shift+tab", "select_previous", show=False, priority=True),
        Binding("left", "select_left", show=False),
        Binding("right", "select_right", show=False),
        Binding("up", "select_previous", show=False),
        Binding("down", "select_next", show=False),
        Binding("ctrl+в", "open_terminal", show=False),
        Binding("ctrl+й", "quit", show=False),
    ]

    def __init__(
        self, config_path: Path | None = None, state_path: Path | None = None
    ) -> None:
        super().__init__()
        self._prioritize_terminal_binding()
        self.config_path = config_path or default_config_path()
        self.state_path = state_path or default_state_path()
        self._restore_saved_theme()
        self.executor = CommandExecutor()
        self.commands: tuple[CommandDefinition, ...] = ()
        self.selected_index: int | None = None
        self.command_columns = 0
        self.command_rows = 0
        self.command_layout_ready = False
        self._theme_restore_timer: Timer | None = None
        self.configuration_error: str | None = None
        self._load_initial_catalog()

    def _prioritize_terminal_binding(self) -> None:
        bindings = self._bindings.key_to_bindings
        terminal_binding = bindings.pop("ctrl+d")
        self._bindings.key_to_bindings = {"ctrl+d": terminal_binding, **bindings}

    def _restore_saved_theme(self) -> None:
        state = load_state(self.state_path)
        if state.theme in self.available_themes:
            self.theme = state.theme

    def _load_initial_catalog(self) -> None:
        try:
            catalog = load_catalog(self.config_path)
        except ConfigurationError as error:
            self.configuration_error = str(error)
            return
        self.commands = catalog.commands
        self.executor.shell = catalog.shell
        self.selected_index = self._first_runnable_index()

    def compose(self) -> ComposeResult:
        if self.configuration_error:
            yield Static(self.configuration_error, id="configuration-error")
            yield Footer(compact=True)
            return

        with Vertical(id="body"):
            yield Static("Commands", classes="panel-title")
            yield CommandGrid(id="command-list")
            yield CommandInfoPanel(self.action_close_command_info)
        with Vertical(id="command-summary"):
            with Vertical(id="command-summary-content"):
                with Horizontal(classes="command-summary-row"):
                    yield Static("Description", classes="command-summary-label")
                    yield Static("", id="command-summary-description")
                with Horizontal(classes="command-summary-row"):
                    yield Static("$", classes="command-summary-label command-prompt")
                    yield Static("", id="command-summary-command")
        with Horizontal(id="status-bar"):
            with Vertical(id="status"):
                with Horizontal(id="status-line"):
                    yield Static("  ", id="status-message")
                    yield Static("", id="status-space")
                    yield Static("", id="status-time")
        yield Footer(compact=True)

    async def on_mount(self) -> None:
        self._set_window_title(self.APP_NAME)
        if self.configuration_error:
            return
        self.query_one(CommandInfoPanel).display = False
        await self._layout_commands(self._command_rows_for_height(self.size.height))
        self._update_command_summary()
        self.command_layout_ready = True

    def on_unmount(self) -> None:
        if self._theme_restore_timer is not None:
            self._theme_restore_timer.stop()
        save_state(self.state_path, AppState(theme=self.theme))

    async def on_resize(self, event: Resize) -> None:
        if not self.configuration_error and self.command_layout_ready:
            await self._layout_commands(
                self._command_rows_for_height(event.size.height)
            )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        command_index = self._command_index_for_button(event.button)
        if command_index is None:
            return
        self.action_close_command_info()
        self._select_index(command_index)
        self.action_run_selected()

    def on_descendant_focus(self, event: DescendantFocus) -> None:
        if isinstance(event.widget, Button):
            command_index = self._command_index_for_button(event.widget)
            if command_index is not None:
                self._select_index(command_index)

    def _watch_theme(self, theme_name: str) -> None:
        super()._watch_theme(theme_name)
        if getattr(self, "command_layout_ready", False):
            # Theme commands run while their modal palette is being dismissed.
            # Wait for that screen to leave the stack before restoring the list.
            self._theme_restore_timer = self.set_timer(
                0.05, self._restore_command_focus
            )

    def _restore_command_focus(self) -> None:
        if self.configuration_error:
            return
        try:
            command_info = self.query_one(CommandInfoPanel)
            command_list = self.query_one("#command-list", CommandGrid)
        except NoMatches:
            return
        if command_info.display:
            return
        command_list.display = True
        command_list.styles.visibility = "visible"
        self._focus_selected_button()

    def on_enter(self, event: Enter) -> None:
        if isinstance(event.node, Button):
            command_index = self._command_index_for_button(event.node)
            if command_index is not None:
                self._select_index(command_index)

    def on_click(self, event: Click) -> None:
        if self.configuration_error or self._command_info_is_open():
            return
        if isinstance(event.widget, (Button, Footer)):
            return
        self._focus_selected_button()

    def action_run_selected(self) -> None:
        if self.configuration_error or self._command_info_is_open():
            return
        command = self._selected_command()
        if command is None or command.is_separator:
            return
        started_at = datetime.now()
        self._set_status("⏳", tooltip=command.description)
        with self._window_spinner(), self.suspend():
            result = self.executor.run_in_terminal(command)
        self._finish_command(
            result,
            started_at=started_at,
            finished_at=datetime.now(),
            description=command.description,
            title=command.title,
        )

    def action_open_terminal(self) -> None:
        with self.suspend():
            result = self.executor.open_terminal()
        if result.error is not None:
            self._finish_command(result)
        else:
            self._set_window_title(self.APP_NAME)

    def action_show_command(self) -> None:
        if self.configuration_error:
            return
        if self._command_info_is_open():
            self.action_close_command_info()
            return
        command = self._selected_command()
        if command is None or command.is_separator:
            return
        panel = self.query_one(CommandInfoPanel)
        panel.show_command(command)
        self.query_one("#command-list", CommandGrid).display = False
        panel.display = True
        panel.query_one("#command-info-close", Button).focus()

    def action_close_command_info(self) -> None:
        if self.configuration_error:
            return
        self.query_one("#command-list", CommandGrid).display = True
        self.query_one(CommandInfoPanel).display = False
        self._focus_selected_button()

    def action_select_previous(self) -> None:
        if not self._command_info_is_open():
            self._select_adjacent_command(-1)

    def action_select_next(self) -> None:
        if not self._command_info_is_open():
            self._select_adjacent_command(1)

    def action_select_left(self) -> None:
        if not self._command_info_is_open():
            self._select_horizontal_command(-1)

    def action_select_right(self) -> None:
        if not self._command_info_is_open():
            self._select_horizontal_command(1)

    async def _layout_commands(self, command_rows: int) -> None:
        if command_rows == self.command_rows:
            return
        command_list = self.query_one("#command-list", CommandGrid)
        self.command_rows = command_rows
        self.command_columns = math.ceil(len(self.commands) / self.command_rows)
        command_list.scroll_to(x=0, animate=False, immediate=True)
        columns = [
            self._build_column(column_index)
            for column_index in range(self.command_columns)
        ]
        async with command_list.batch():
            await command_list.remove_children()
            await command_list.mount_all(columns)
        if self.selected_index is not None:
            selected_button = self.query_one(
                f"#command-{self.selected_index}", Button
            )
            selected_button.add_class("is-selected")
            if not self._command_info_is_open():
                selected_button.focus()

    def _build_column(self, column_index: int) -> Vertical:
        first_index = column_index * self.command_rows
        slice_end = first_index + self.command_rows
        buttons = [
            Button(
                command.title,
                id=f"command-{index}",
                classes=(
                    "command-button command-separator"
                    if command.is_separator
                    else "command-button"
                ),
                tooltip=command.title,
                disabled=command.is_separator,
            )
            for index, command in enumerate(
                self.commands[first_index:slice_end], start=first_index
            )
        ]
        return Vertical(*buttons, classes="command-column")

    @staticmethod
    def _command_rows_for_height(screen_height: int) -> int:
        return max(screen_height - 12, 1)

    def _finish_command(
        self,
        result: CommandResult,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        description: str | None = None,
        title: str | None = None,
    ) -> None:
        is_error = self._result_is_error(result)
        marker = "❌" if is_error else "✅"
        hint = "View command output in the terminal."
        label = f"{title}: {hint}" if title else hint
        time_text = f"🕒 {finished_at:%H:%M:%S}" if finished_at else ""
        tooltip = self._format_timing_tooltip(started_at, finished_at) or description
        self._set_status(
            message=f"{marker} {label}",
            time_text=time_text,
            tooltip=tooltip,
            status_class="status-error" if is_error else "status-success",
        )
        self._set_window_title(f"{marker} {self.APP_NAME}")

    @staticmethod
    def _format_timing_tooltip(
        started_at: datetime | None, finished_at: datetime | None
    ) -> str | None:
        if started_at is None or finished_at is None:
            return None
        duration = str(finished_at - started_at).split(".", maxsplit=1)[0]
        return (
            f"Started {started_at:%H:%M:%S} | "
            f"Finished {finished_at:%H:%M:%S} | "
            f"Duration {duration}"
        )

    def _set_status(
        self,
        message: str,
        time_text: str = "",
        tooltip: str | None = None,
        status_class: str | None = None,
    ) -> None:
        status_time = self.query_one("#status-time", Static)
        status_time.update(time_text)
        status_time.tooltip = tooltip

        status = self.query_one("#status-message", Static)
        status.update(message)
        status.tooltip = tooltip
        status.remove_class("status-success")
        status.remove_class("status-error")
        if status_class is not None:
            status.add_class(status_class)

        self.query_one("#status-line", Horizontal).display = bool(message)

    def _select_index(self, index: int) -> None:
        if self.commands[index].is_separator:
            return
        if self.selected_index is not None:
            self.query_one(f"#command-{self.selected_index}", Button).remove_class(
                "is-selected"
            )
        self.selected_index = index
        self.query_one(f"#command-{index}", Button).add_class("is-selected")
        self._update_command_summary()

    def _update_command_summary(self) -> None:
        command = self._selected_command()
        if command is None:
            return
        description = self.query_one("#command-summary-description", Static)
        description.update(command.description)
        description.tooltip = command.description
        command_text = self.query_one("#command-summary-command", Static)
        command_text.update(command.command)
        command_text.tooltip = command.command

    def _select_adjacent_command(self, direction: int) -> None:
        if not self.commands or self.selected_index is None:
            return
        current_index = self.selected_index
        for _ in range(len(self.commands)):
            current_index = (current_index + direction) % len(self.commands)
            if not self.commands[current_index].is_separator:
                self._select_index(current_index)
                break
        self._focus_selected_button()

    def _select_horizontal_command(self, direction: int) -> None:
        if (
            self.configuration_error
            or self.command_columns <= 1
            or self.command_rows <= 0
            or self.selected_index is None
        ):
            return
        current_column = self.selected_index // self.command_rows
        current_row = self.selected_index % self.command_rows
        for column_offset in range(1, self.command_columns):
            target_column = (
                current_column + direction * column_offset
            ) % self.command_columns
            candidate = self._find_runnable_in_column(target_column, current_row)
            if candidate is not None:
                self._select_index(candidate)
                self.query_one(f"#command-{candidate}", Button).focus()
                return

    def _find_runnable_in_column(
        self, column: int, preferred_row: int
    ) -> int | None:
        start = column * self.command_rows
        end = min(start + self.command_rows, len(self.commands))
        preferred = min(start + preferred_row, end - 1)
        for index in range(preferred, start - 1, -1):
            if not self.commands[index].is_separator:
                return index
        for index in range(preferred + 1, end):
            if not self.commands[index].is_separator:
                return index
        return None

    def _focus_selected_button(self) -> None:
        if self.selected_index is not None:
            self.query_one(f"#command-{self.selected_index}", Button).focus()

    @contextmanager
    def _window_spinner(self) -> Iterator[None]:
        self._set_window_title(f"⠋ {self.APP_NAME}")
        stop_event = Event()
        spinner = Thread(
            target=self._spin_window_title,
            args=(stop_event,),
            daemon=True,
        )
        spinner.start()
        try:
            yield
        finally:
            stop_event.set()
            spinner.join()

    def _set_window_title(self, title: str) -> None:
        self.title = title
        self._set_console_title(title)

    @staticmethod
    def _set_console_title(title: str) -> None:
        if sys.platform != "win32":
            return
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleTitleW(title)
        except OSError:
            pass

    def _spin_window_title(self, stop_event: Event) -> None:
        for frame in cycle(("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")):
            self._set_console_title(f"{frame} {self.APP_NAME}")
            if stop_event.wait(0.1):
                return

    def _selected_command(self) -> CommandDefinition | None:
        if self.selected_index is None:
            return None
        return self.commands[self.selected_index]

    def _command_info_is_open(self) -> bool:
        return (
            not self.configuration_error
            and self.query_one(CommandInfoPanel).display
        )

    def _first_runnable_index(self) -> int | None:
        return next(
            (
                index
                for index, command in enumerate(self.commands)
                if not command.is_separator
            ),
            None,
        )

    def _command_index_for_button(self, button: Button) -> int | None:
        if button.id is None or not button.id.startswith("command-"):
            return None
        try:
            index = int(button.id.removeprefix("command-"))
        except ValueError:
            return None
        if not 0 <= index < len(self.commands) or self.commands[index].is_separator:
            return None
        return index

    @staticmethod
    def _result_is_error(result: CommandResult) -> bool:
        return (
            result.error is not None
            or result.exit_code not in (0, None)
        )
