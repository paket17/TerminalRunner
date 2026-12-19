from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from itertools import cycle
import math
from pathlib import Path
import sys
from threading import Event, Thread
from typing import Any, Literal

from textual.command import CommandList, CommandPalette
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.events import (
    Click,
    DescendantFocus,
    Enter,
    Key,
    MouseScrollDown,
    MouseScrollUp,
    Resize,
)
from textual.screen import ModalScreen, Screen
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import (
    Button,
    Footer,
    Input,
    Markdown,
    OptionList,
    Static,
    TextArea,
)
from textual.widgets._footer import FooterKey
from textual.widgets.option_list import Option

from .config import (
    ConfigurationError,
    default_config_path,
    example_config_text,
    load_catalog,
    parse_catalog_text,
    save_config_text,
)
from .models import CommandCatalog, CommandDefinition
from .pty_session import PtySession
from .runner import CommandExecutor, CommandResult
from .state import AppState, default_state_path, load_state, save_state


def _load_readme_text(filename: str = "README.md") -> str:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / filename)
    module_dir = Path(__file__).resolve().parent
    candidates.append(module_dir.parent / filename)
    candidates.append(module_dir / filename)
    for path in candidates:
        if path.is_file():
            return path.read_text(encoding="utf-8")
    return f"{filename} not found."


class CompactCommandPalette(CommandPalette):
    def on_mount(self) -> None:
        try:
            self.query_one("#--input").display = False
        except NoMatches:
            pass
        command_list = self.query_one(CommandList)
        command_list.can_focus = True
        command_list.focus()


class AppInfoPanel(Vertical):
    def __init__(self, on_close: Callable[[], None]) -> None:
        super().__init__(id="app-info-panel")
        self.on_close = on_close
        self._loaded_filename: str | None = None
        self.display = False

    def compose(self) -> ComposeResult:
        yield Static("App info", classes="panel-title")
        with Vertical(id="app-info-container"):
            with VerticalScroll(id="app-info-scroll"):
                yield Markdown("", id="app-info-markdown", open_links=False)
            yield Button("Close", id="app-info-close", classes="close-button")

    def ensure_loaded(self, filename: str = "README.md") -> None:
        if self._loaded_filename == filename:
            return
        self._loaded_filename = filename
        self.query_one("#app-info-markdown", Markdown).update(
            _load_readme_text(filename)
        )
        self.query_one("#app-info-scroll", VerticalScroll).scroll_home(animate=False)

    def on_markdown_link_clicked(self, event: Markdown.LinkClicked) -> None:
        if event.href in {"README.md", "README.ru.md"}:
            self.ensure_loaded(event.href)
        elif event.href.startswith(("http://", "https://")):
            self.app.open_url(event.href)
        event.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "app-info-close":
            self.on_close()
            event.stop()


class CommandInfoPanel(Vertical):
    def __init__(self, on_close: Callable[[], None]) -> None:
        super().__init__(id="command-details")
        self.on_close = on_close

    def compose(self) -> ComposeResult:
        yield Static("Command info", classes="panel-title")
        with Vertical(id="command-info"):
            yield Static("Title", classes="info-label")
            yield Static("", id="command-info-title")
            yield Static("Description", classes="info-label")
            yield Static("", id="command-info-description")
            yield Static("Command", classes="info-label")
            yield Static("", id="command-info-command")
            yield Static(
                "Confirmation",
                id="command-info-confirm-label",
                classes="info-label",
            )
            yield Static("", id="command-info-confirm")
            yield Static(
                "Default mode",
                id="command-info-background-label",
                classes="info-label",
            )
            yield Static("", id="command-info-background")
            yield Button("Close", id="command-info-close", classes="close-button")

    def show_command(self, command: CommandDefinition) -> None:
        self.query_one("#command-info-title", Static).update(command.title)
        self.query_one("#command-info-description", Static).update(
            command.description
        )
        self.query_one("#command-info-command", Static).update(command.command)
        confirm_label = self.query_one("#command-info-confirm-label", Static)
        confirm_value = self.query_one("#command-info-confirm", Static)
        confirm_label.display = command.confirm
        confirm_value.display = command.confirm
        if command.confirm:
            confirm_value.update("Required before running")
        bg_label = self.query_one("#command-info-background-label", Static)
        bg_value = self.query_one("#command-info-background", Static)
        bg_label.display = command.background
        bg_value.display = command.background
        if command.background:
            bg_value.update("Runs in background")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "command-info-close":
            self.on_close()
            event.stop()


class ConfigEditorPanel(Vertical):
    def __init__(
        self,
        on_save: Callable[[], Awaitable[None]],
        on_close: Callable[[], None],
        on_dirty_change: Callable[[bool], None],
    ) -> None:
        super().__init__(id="config-editor-panel")
        self.on_save = on_save
        self.on_close = on_close
        self.on_dirty_change = on_dirty_change
        self._saved_text = ""

    def compose(self) -> ComposeResult:
        with Vertical(id="config-editor"):
            yield Static("", id="config-editor-path")
            with Vertical(id="config-editor-container"):
                editor = TextArea(
                    id="config-editor-input",
                    theme="css",
                    tab_behavior="indent",
                    show_line_numbers=True,
                    soft_wrap=False,
                )
                editor.indent_width = 2
                if "yaml" in editor.available_languages:
                    editor.language = "yaml"
                yield editor
                with Horizontal(id="config-editor-footer"):
                    yield Button(
                        "Save", id="config-editor-save", classes="editor-button"
                    )
                    yield Button(
                        "Close", id="config-editor-close", classes="editor-button"
                    )

    def load_text(self, path: Path, text: str) -> None:
        editor = self.query_one("#config-editor-input", TextArea)
        self.query_one("#config-editor-path", Static).update(str(path))
        editor.load_text(text)
        self._saved_text = editor.text

    def editor_text(self) -> str:
        return self.query_one("#config-editor-input", TextArea).text

    def is_dirty(self) -> bool:
        return self.editor_text() != self._saved_text

    def mark_saved(self, text: str) -> None:
        self._saved_text = text

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self.on_dirty_change(event.text_area.text != self._saved_text)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "config-editor-save":
            event.stop()
            await self.on_save()
        elif event.button.id == "config-editor-close":
            event.stop()
            self.on_close()


class ConfirmDialog(ModalScreen[bool]):
    BINDINGS = [
        Binding("escape", "dismiss(False)", show=False),
        Binding("y", "dismiss(True)", show=False),
        Binding("н", "dismiss(True)", show=False),
        Binding("n", "dismiss(False)", show=False),
        Binding("т", "dismiss(False)", show=False),
        Binding("left", "app.focus_previous", show=False),
        Binding("right", "app.focus_next", show=False),
    ]

    def __init__(
        self,
        title: str,
        message: str,
        confirm_label: str,
        cancel_label: str = "Cancel",
        *,
        confirm_id: str = "confirm-ok",
        cancel_id: str = "confirm-cancel",
    ) -> None:
        super().__init__()
        self._title = title
        self._message = message
        self._confirm_label = confirm_label
        self._cancel_label = cancel_label
        self._confirm_id = confirm_id
        self._cancel_id = cancel_id

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-dialog"):
            yield Static(self._title, id="confirm-dialog-title")
            yield Static(self._message, id="confirm-dialog-message")
            with Horizontal(id="confirm-dialog-buttons"):
                yield Button(
                    self._confirm_label, id=self._confirm_id, classes="editor-button"
                )
                yield Button(
                    self._cancel_label, id=self._cancel_id, classes="editor-button"
                )

    def on_mount(self) -> None:
        self.query_one(f"#{self._cancel_id}", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == self._confirm_id)


class ConfirmDiscardDialog(ConfirmDialog):
    def __init__(self) -> None:
        super().__init__(
            title="Discard unsaved changes?",
            message="You have unsaved changes. Exit without saving?",
            confirm_label="Exit without saving",
            confirm_id="confirm-discard",
        )


class ConfirmQuitDialog(ConfirmDialog):
    def __init__(self, running_count: int) -> None:
        noun = "command is" if running_count == 1 else "commands are"
        super().__init__(
            title="Background commands running",
            message=(
                f"{running_count} background {noun} still running. "
                "They will be terminated on exit."
            ),
            confirm_label="Terminate and quit",
            confirm_id="confirm-quit",
        )


class ConfirmCommandDialog(ConfirmDialog):
    def __init__(
        self,
        command: CommandDefinition,
        working_directory: Path | None = None,
    ) -> None:
        details = command.command
        if working_directory is not None:
            details = f"{details}\n\nWorking directory: {working_directory}"
        super().__init__(
            title=f"Run '{command.title}'?",
            message=details,
            confirm_label="Run",
            confirm_id="confirm-run",
        )


WorkingDirResult = tuple[Literal["set", "reset"], Path | None] | None


class WorkingDirectoryDialog(ModalScreen[WorkingDirResult]):
    BINDINGS = [
        Binding("escape", "dismiss(None)", show=False),
    ]

    def __init__(self, current_directory: Path | None) -> None:
        super().__init__()
        self._initial_path = str(current_directory or Path.cwd())

    def compose(self) -> ComposeResult:
        with Vertical(id="working-dir-dialog"):
            yield Static("Working directory", id="working-dir-dialog-title")
            yield Input(
                value=self._initial_path,
                placeholder="Enter directory path...",
                id="working-dir-input",
            )
            yield Static("", id="working-dir-error")
            with Horizontal(id="working-dir-dialog-buttons"):
                yield Button(
                    "Apply", id="working-dir-apply", classes="editor-button"
                )
                yield Button(
                    "Reset", id="working-dir-reset", classes="editor-button"
                )
                yield Button(
                    "Cancel", id="working-dir-cancel", classes="editor-button"
                )

    def on_mount(self) -> None:
        self.query_one("#working-dir-error", Static).display = False
        path_input = self.query_one("#working-dir-input", Input)
        path_input.focus()
        path_input.action_end()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "working-dir-input":
            event.stop()
            self._apply_entered_path()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "working-dir-apply":
            self._apply_entered_path()
        elif event.button.id == "working-dir-reset":
            self.dismiss(("reset", None))
        elif event.button.id == "working-dir-cancel":
            self.dismiss(None)

    def _apply_entered_path(self) -> None:
        raw_value = self.query_one("#working-dir-input", Input).value.strip()
        if not raw_value:
            self._show_error("Please enter a directory path or click Reset.")
            return
        candidate = Path(raw_value).expanduser()
        if not candidate.is_dir():
            self._show_error(f"Directory does not exist: {candidate}")
            return
        self.dismiss(("set", candidate.resolve()))

    def _show_error(self, message: str) -> None:
        error_view = self.query_one("#working-dir-error", Static)
        error_view.update(message)
        error_view.display = True


class SessionsPanel(Vertical):
    BINDINGS = [
        Binding("x", "clear_or_stop", "kill/clear"),
        Binding("ч", "clear_or_stop", show=False),
        Binding("delete", "clear_or_stop", show=False),
        Binding("c", "clear_finished", "clear done"),
        Binding("с", "clear_finished", show=False),
    ]

    def __init__(
        self,
        on_attach: Callable[[int], None],
        on_new_terminal: Callable[[], None],
        on_clear_or_stop: Callable[[int], None],
        on_clear_finished: Callable[[], None],
        on_close: Callable[[], None],
        on_highlight: Callable[[int | None], None],
    ) -> None:
        super().__init__(id="sessions-panel")
        self._on_attach = on_attach
        self._on_new_terminal = on_new_terminal
        self._on_clear_or_stop = on_clear_or_stop
        self._on_clear_finished = on_clear_finished
        self._on_close = on_close
        self._on_highlight = on_highlight

    def compose(self) -> ComposeResult:
        yield Static("Sessions", classes="panel-title")
        with Vertical(id="sessions-container"):
            yield OptionList(id="sessions-list")
            with Horizontal(id="sessions-footer"):
                yield Button("Attach", id="sessions-attach", classes="editor-button")
                yield Button(
                    "New shell",
                    id="sessions-new-terminal",
                    classes="editor-button",
                )
                yield Button(
                    "Kill / Clear", id="sessions-clear-one", classes="editor-button"
                )
                yield Button(
                    "Clear done",
                    id="sessions-clear-finished",
                    classes="editor-button",
                )
                yield Button("Close", id="sessions-close", classes="editor-button")

    def refresh_sessions(self, sessions: list[PtySession]) -> None:
        option_list = self.query_one("#sessions-list", OptionList)
        previous_id = self.selected_session_id()
        option_list.clear_options()
        if not sessions:
            option_list.add_option(
                Option("No active or buffered sessions", disabled=True)
            )
            self._on_highlight(None)
            return

        ordered_sessions = sorted(
            sessions,
            key=lambda session: (session.is_running, session.started_at, session.id),
            reverse=True,
        )
        target_index = 0
        for index, session in enumerate(ordered_sessions):
            option_list.add_option(
                Option(self._format_session(session), id=str(session.id))
            )
            if previous_id == session.id:
                target_index = index
        option_list.highlighted = target_index
        self._on_highlight(self.selected_session_id())

    def selected_session_id(self) -> int | None:
        option_list = self.query_one("#sessions-list", OptionList)
        highlighted = option_list.highlighted
        if highlighted is None or option_list.option_count == 0:
            return None
        option = option_list.get_option_at_index(highlighted)
        if option.id is None or option.disabled:
            return None
        try:
            return int(option.id)
        except ValueError:
            return None

    @staticmethod
    def _format_session(session: PtySession) -> str:
        if session.is_running:
            marker = "⏳"
        elif session.error is not None or session.exit_code != 0:
            marker = "❌"
        else:
            marker = "✅"
        return f"{marker}  {session.command.title}"

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        self._on_highlight(self.selected_session_id())

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id is None or event.option.disabled:
            return
        try:
            session_id = int(event.option.id)
        except ValueError:
            return
        event.stop()
        self._on_attach(session_id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        event.stop()
        if button_id == "sessions-attach":
            session_id = self.selected_session_id()
            if session_id is not None:
                self._on_attach(session_id)
        elif button_id == "sessions-new-terminal":
            self._on_new_terminal()
        elif button_id == "sessions-clear-one":
            self.action_clear_or_stop()
        elif button_id == "sessions-clear-finished":
            self.action_clear_finished()
        elif button_id == "sessions-close":
            self._on_close()

    def action_clear_or_stop(self) -> None:
        session_id = self.selected_session_id()
        if session_id is not None:
            self._on_clear_or_stop(session_id)

    def action_clear_finished(self) -> None:
        self._on_clear_finished()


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


class _AppFooter(Footer):
    """Footer with separators between Ctrl, function, and panel key bindings."""

    def compose(self) -> ComposeResult:
        children = list(super().compose())
        sessions_open = (
            isinstance(self.app, TerminalRunnerApp)
            and self.app._sessions_panel_is_open()
        )
        hide_f_keys = (
            isinstance(self.app, TerminalRunnerApp) and self.app._panel_is_open()
        )
        selected_command = (
            self.app._selected_command()
            if isinstance(self.app, TerminalRunnerApp) and not hide_f_keys
            else None
        )
        selected_is_bg = selected_command is not None and selected_command.background
        ctrl_keys: list[Widget] = []
        f_keys: list[Widget] = []
        panel_keys: list[Widget] = []
        palette_keys: list[Widget] = []
        other_keys: list[Widget] = []

        for child in children:
            if isinstance(child, FooterKey):
                if child.action == "command_palette":
                    palette_keys.append(child)
                elif child.key in {"x", "c", "ctrl+s", "escape"}:
                    panel_keys.append(child)
                elif child.key.startswith("ctrl+"):
                    ctrl_keys.append(child)
                elif child.key in {"1", "2", "3", "5", "f1", "f2", "f3", "f5"}:
                    if not hide_f_keys:
                        if child.key in {"1", "2", "3", "5"}:
                            child = FooterKey(
                                child.key,
                                f"F{child.key}/{child.key}",
                                child.description,
                                child.action,
                            ).data_bind(compact=Footer.compact)
                        f_keys.append(child)
                else:
                    if (
                        selected_is_bg
                        and child.action == "run_selected_background"
                    ):
                        child = FooterKey(
                            child.key,
                            child.key_display,
                            "run shell",
                            child.action,
                        ).data_bind(compact=Footer.compact)
                    other_keys.append(child)
            else:
                other_keys.append(child)

        if sessions_open:
            panel_keys.insert(
                0,
                FooterKey(
                    "enter",
                    "enter",
                    "attach",
                    "attach_selected_session",
                ).data_bind(compact=Footer.compact),
            )

        window_keys = [*other_keys, *panel_keys]

        yield from ctrl_keys
        if ctrl_keys and window_keys:
            yield Static("│", classes="footer-separator")
        yield from window_keys
        if f_keys and (ctrl_keys or window_keys):
            yield Static("│", classes="footer-separator")
        yield from f_keys
        yield from palette_keys


class TerminalRunnerApp(App[None]):
    CSS_PATH = "app.tcss"
    APP_NAME = "TerminalRunner"
    TITLE = APP_NAME
    BINDINGS = [
        Binding("ctrl+d", "open_terminal", "shell", priority=True),
        Binding("ctrl+t", "open_new_terminal", "new shell", priority=True),
        Binding("ctrl+q", "quit", "quit", show=False),
        Binding("1", "digit_show_command", "cmd info"),
        Binding("f1", "show_command", show=False),
        Binding("2", "digit_toggle_config_editor", "edit cmds"),
        Binding("f2", "toggle_config_editor", show=False),
        Binding("3", "digit_toggle_sessions_panel", "sessions"),
        Binding("f3", "toggle_sessions_panel", show=False),
        Binding("5", "digit_reload_config", "reload cmds"),
        Binding("f5", "reload_config", show=False),
        Binding("slash", "open_filter", "filter"),
        Binding("w", "set_working_directory", "workdir"),
        Binding("ц", "set_working_directory", show=False),
        Binding("b", "run_selected_background", "run bg"),
        Binding("и", "run_selected_background", show=False),
        Binding("shift+enter", "run_selected_background", show=False),
        Binding("ctrl+s", "save_config", "save"),
        Binding("ctrl+ы", "save_config", show=False),
        Binding("escape", "close_active_panel", "close", priority=True),
        Binding("tab", "select_next", show=False, priority=True),
        Binding("shift+tab", "select_previous", show=False, priority=True),
        Binding("left", "select_left", show=False),
        Binding("right", "select_right", show=False),
        Binding("up", "select_previous", show=False),
        Binding("down", "select_next", show=False),
        Binding("ctrl+в", "open_terminal", show=False, priority=True),
        Binding("ctrl+е", "open_new_terminal", show=False, priority=True),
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
        self._timing_timer: Timer | None = None
        self._active_timing_session_id: int | None = None
        self.configuration_error: str | None = None
        self._saved_status: (
            tuple[str, str, str, str | None, str | None, int | None] | None
        ) = None
        self._editor_has_read_error = False
        self.sessions: list[PtySession] = []
        self._next_session_id = 1
        self.working_directory: Path | None = None
        self._filter_query = ""
        self._visible_indices: list[int] = []
        self._footer_background_mode = False
        self._load_initial_catalog()
        self._visible_indices = list(range(len(self.commands)))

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
            if isinstance(error.__cause__, FileNotFoundError):
                self.configuration_error = (
                    f"Configuration file not found: {self.config_path}\n\n"
                    "Press F2 to create an example configuration."
                )
            else:
                self.configuration_error = str(error)
            return
        self.commands = catalog.commands
        self.executor.shell = catalog.shell
        self.selected_index = self._first_runnable_index()

    def compose(self) -> ComposeResult:
        with Vertical(id="body"):
            yield Static(self.configuration_error or "", id="configuration-error")
            yield Static("Commands", id="commands-title", classes="panel-title")
            with Horizontal(id="command-filter-bar"):
                yield Static("/", id="command-filter-prefix")
                yield Input(
                    placeholder="Filter commands...", id="command-filter-input"
                )
            yield CommandGrid(id="command-list")
            yield CommandInfoPanel(self.action_close_command_info)
            yield AppInfoPanel(self.action_close_app_info)
            yield SessionsPanel(
                self._attach_session_by_id,
                self._open_new_shell,
                self._clear_or_stop_session,
                self._clear_finished_sessions,
                self.action_close_sessions_panel,
                self._update_session_summary,
            )
            yield ConfigEditorPanel(
                self.action_save_config,
                self.action_close_config_editor,
                self._on_editor_dirty_change,
            )
        with Horizontal(id="command-summary"):
            with Vertical(id="command-summary-content"):
                with Horizontal(classes="command-summary-row"):
                    yield Static("Description", classes="command-summary-label")
                    yield Static("", id="command-summary-description")
                with Horizontal(classes="command-summary-row"):
                    yield Static("$", classes="command-summary-label command-prompt")
                    yield Static("", id="command-summary-command")
            yield Static("", id="command-timing")
        with Horizontal(id="status-bar"):
            with Vertical(id="status"):
                with Horizontal(id="status-line"):
                    yield Static("  ", id="status-message")
                    yield Static("", id="status-space")
                    yield Static("", id="status-time")
        yield _AppFooter(compact=True)

    async def on_mount(self) -> None:
        self._set_window_title(self.APP_NAME)
        self.query_one("#command-filter-bar", Horizontal).display = False
        self.query_one(CommandInfoPanel).display = False
        self.query_one(SessionsPanel).display = False
        self.query_one(ConfigEditorPanel).display = False
        self._update_commands_title()
        if self.configuration_error:
            self._set_main_views_visible(False)
            self.query_one("#configuration-error", Static).display = True
            return
        self.query_one("#configuration-error", Static).display = False
        await self._layout_commands(self._command_rows_for_height(self.size.height))
        self._update_command_summary()
        self._refresh_sessions_ui()
        self.command_layout_ready = True

    def action_command_palette(self) -> None:
        if self.use_command_palette and not isinstance(self.screen, CommandPalette):
            self.push_screen(CompactCommandPalette(id="--command-palette"))

    def get_system_commands(self, screen: Screen[Any]) -> Iterable[SystemCommand]:
        for command in super().get_system_commands(screen):
            if command.title in {"Theme", "Quit"}:
                yield command
        yield SystemCommand(
            "App info",
            "Show application documentation (README)",
            self.action_show_app_info,
        )

    def check_action(
        self, action: str, parameters: tuple[object, ...]
    ) -> bool | None:
        filter_focused = self._filter_input_focused()
        if action == "toggle_config_editor":
            return len(self.screen_stack) == 1
        if action == "save_config":
            return len(self.screen_stack) == 1 and self._config_editor_is_open()
        if action == "reload_config":
            return len(self.screen_stack) == 1 and not self._config_editor_is_open()
        if action == "close_active_panel":
            return len(self.screen_stack) == 1 and self._panel_is_open()
        if action == "show_command":
            return len(self.screen_stack) == 1 and not self.configuration_error
        if action == "digit_show_command":
            return (
                len(self.screen_stack) == 1
                and not self.configuration_error
                and not self._config_editor_is_open()
                and not filter_focused
            )
        if action in {
            "digit_toggle_config_editor",
            "digit_toggle_sessions_panel",
            "digit_reload_config",
        }:
            return (
                len(self.screen_stack) == 1
                and not self._config_editor_is_open()
                and not filter_focused
            )
        if action == "toggle_sessions_panel":
            return len(self.screen_stack) == 1
        if action in {"open_filter", "set_working_directory"}:
            return (
                len(self.screen_stack) == 1
                and not self.configuration_error
                and not self._panel_is_open()
                and not filter_focused
            )
        if action in {
            "run_selected_background",
            "select_left",
            "select_right",
            "select_next",
            "select_previous",
        }:
            return (
                not self.configuration_error
                and not self._panel_is_open()
                and not filter_focused
            )
        if action in {"open_terminal", "open_new_terminal"}:
            return len(self.screen_stack) == 1
        return True

    def on_unmount(self) -> None:
        if self._theme_restore_timer is not None:
            self._theme_restore_timer.stop()
        if self._timing_timer is not None:
            self._timing_timer.stop()
        self._terminate_all_sessions()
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
            sessions_panel = self.query_one(SessionsPanel)
            config_editor = self.query_one(ConfigEditorPanel)
            command_list = self.query_one("#command-list", CommandGrid)
        except NoMatches:
            return
        if command_info.display or sessions_panel.display or config_editor.display:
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
        if self.configuration_error or self._panel_is_open():
            return
        if isinstance(event.widget, (Button, Footer, Input)):
            return
        self._focus_selected_button()

    def action_run_selected(self) -> None:
        if self.configuration_error or self._panel_is_open():
            return
        command = self._selected_command()
        if command is None or command.is_separator:
            return
        self._request_run_command(command, background=command.background)

    def action_run_selected_background(self) -> None:
        if self.configuration_error or self._panel_is_open():
            return
        command = self._selected_command()
        if command is None or command.is_separator:
            return
        self._request_run_command(command, background=not command.background)

    def _request_run_command(
        self, command: CommandDefinition, *, background: bool
    ) -> None:
        if not command.confirm:
            self._execute_command(command, background=background)
            return

        def handle_confirm(confirmed: bool | None) -> None:
            if confirmed:
                self._execute_command(command, background=background)
            elif not self._panel_is_open():
                self._focus_selected_button()

        self.push_screen(
            ConfirmCommandDialog(command, self.working_directory), handle_confirm
        )

    def _execute_command(
        self, command: CommandDefinition, *, background: bool
    ) -> None:
        session = self._start_session(command)
        if not background:
            self._attach_session(session)
            return
        self._refresh_sessions_ui()
        if session.error is not None:
            self._finish_command(
                CommandResult(error=session.error),
                started_at=session.started_at,
                finished_at=session.finished_at,
                description=command.description,
                title=command.title,
            )
            return
        self._set_status(
            f"⏳ {command.title}: Running in background",
            timing_text=self._format_timing_text(
                session.started_at, None, is_running=True
            ),
            tooltip=command.description,
            timing_session_id=session.id,
        )

    def action_set_working_directory(self) -> None:
        if self.configuration_error or self._panel_is_open():
            return

        def handle_result(result: WorkingDirResult) -> None:
            if result is None:
                self._focus_selected_button()
                return
            action, path = result
            if action == "reset":
                self.working_directory = None
                self._set_status("Working directory reset to default")
            elif path is not None:
                self.working_directory = path
                self._set_status(f"Working directory: {path}")
            self._update_commands_title()
            self._focus_selected_button()

        self.push_screen(
            WorkingDirectoryDialog(self.working_directory), handle_result
        )

    def _update_commands_title(self) -> None:
        try:
            title = self.query_one("#commands-title", Static)
        except NoMatches:
            return
        current_dir = self.working_directory or Path.cwd()
        title.update(f"Working dir: {current_dir}")

    async def action_open_filter(self) -> None:
        if self.configuration_error or self._panel_is_open():
            return
        filter_bar = self.query_one("#command-filter-bar", Horizontal)
        filter_input = self.query_one("#command-filter-input", Input)
        if not filter_bar.display:
            filter_bar.display = True
            await self._layout_commands(
                self._command_rows_for_height(self.size.height), force=True
            )
        filter_input.focus()

    async def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "command-filter-input":
            return
        self._filter_query = event.value
        await self._apply_filter()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "command-filter-input":
            return
        event.stop()
        self.action_run_selected()

    async def on_key(self, event: Key) -> None:
        if event.key == "ctrl+з":
            event.prevent_default()
            event.stop()
            self.action_command_palette()
            return
        if (
            event.key == "escape"
            and len(self.screen_stack) == 1
            and not self._panel_is_open()
            and self._filter_is_open()
        ):
            event.prevent_default()
            event.stop()
            await self._close_filter()
            return
        if (
            self.focused is not None
            and getattr(self.focused, "id", None) == "command-filter-input"
            and event.key in {"down", "tab"}
        ):
            event.prevent_default()
            event.stop()
            self._focus_selected_button()

    def action_open_terminal(self) -> None:
        if self._sessions_panel_is_open():
            session_id = self.query_one(SessionsPanel).selected_session_id()
            if session_id is not None:
                self._attach_session_by_id(session_id)
            else:
                self._open_new_shell()
            return
        running_sessions = [
            session for session in self.sessions if session.is_running
        ]
        if not running_sessions:
            self._open_new_shell()
            return
        if len(running_sessions) == 1:
            self._attach_session(running_sessions[0])
            return
        self.action_toggle_sessions_panel()

    def action_open_new_terminal(self) -> None:
        self._open_new_shell()

    def _open_new_shell(self) -> None:
        with self.suspend():
            if self.working_directory is not None:
                result = self.executor.open_terminal(
                    cwd=str(self.working_directory)
                )
            else:
                result = self.executor.open_terminal()
        if result.error is not None:
            self._finish_command(result)
        else:
            self._set_window_title(self.APP_NAME)

    def action_digit_show_command(self) -> None:
        self.action_show_command()

    async def action_digit_toggle_config_editor(self) -> None:
        await self.action_toggle_config_editor()

    def action_digit_toggle_sessions_panel(self) -> None:
        self.action_toggle_sessions_panel()

    async def action_digit_reload_config(self) -> None:
        await self.action_reload_config()

    def action_show_command(self) -> None:
        if self.configuration_error:
            return
        if self._config_editor_is_open():
            self._leave_config_editor(self.action_show_command)
            return
        if self._command_info_is_open():
            self.action_close_command_info()
            return
        command = self._selected_command()
        if command is None or command.is_separator:
            return
        panel = self.query_one(CommandInfoPanel)
        panel.show_command(command)
        self._set_active_panel("info")
        self._update_command_summary()
        panel.query_one("#command-info-close", Button).focus()

    def action_close_command_info(self) -> None:
        if self.configuration_error:
            return
        self._set_active_panel("main")
        self._focus_selected_button()

    def action_show_app_info(self) -> None:
        if isinstance(self.screen, CommandPalette):
            self.call_after_refresh(self.action_show_app_info)
            return
        if len(self.screen_stack) > 1:
            return
        if self._config_editor_is_open():
            self._leave_config_editor(self.action_show_app_info)
            return
        if self._app_info_is_open():
            self.action_close_app_info()
            return
        panel = self.query_one(AppInfoPanel)
        panel.ensure_loaded()
        self._set_active_panel("app_info")
        self.query_one("#app-info-scroll", VerticalScroll).focus()

    def action_close_app_info(self) -> None:
        if not self._app_info_is_open():
            return
        self._set_active_panel("main")
        if not self.configuration_error:
            self._focus_selected_button()

    def action_toggle_sessions_panel(self) -> None:
        if self._config_editor_is_open():
            self._leave_config_editor(self.action_toggle_sessions_panel)
            return
        if self._sessions_panel_is_open():
            self.action_close_sessions_panel()
            return
        panel = self.query_one(SessionsPanel)
        self._set_active_panel("sessions")
        panel.refresh_sessions(self.sessions)
        panel.query_one("#sessions-list", OptionList).focus()

    def action_close_sessions_panel(self) -> None:
        if not self._sessions_panel_is_open():
            return
        self._set_active_panel("main")
        if not self.configuration_error:
            self._focus_selected_button()

    async def action_toggle_config_editor(self) -> None:
        if self._config_editor_is_open():
            self.action_close_config_editor()
            return
        self._saved_status = self._capture_status()
        self._set_active_panel("editor")
        panel = self.query_one(ConfigEditorPanel)
        self._set_status("  ")
        try:
            content = await self._load_or_create_config()
        except (OSError, UnicodeError, ConfigurationError) as error:
            content = ""
            self._editor_has_read_error = True
            message = f"Unable to read configuration {self.config_path}: {error}"
            self._set_status(
                f"❌ {message}", tooltip=message, status_class="status-error"
            )
        else:
            self._editor_has_read_error = False
        panel.load_text(self.config_path, content)
        panel.display = True
        panel.query_one("#config-editor-input", TextArea).focus()

    async def _load_or_create_config(self) -> str:
        try:
            return self.config_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            content = example_config_text()
            catalog = parse_catalog_text(content, source=self.config_path)
            save_config_text(self.config_path, content)
            await self._apply_catalog(catalog)
            self._set_status(
                "✅ Created example config", status_class="status-success"
            )
            self._saved_status = self._capture_status()
            return content

    def action_close_config_editor(self) -> None:
        if not self._config_editor_is_open():
            return
        if self.query_one(ConfigEditorPanel).is_dirty():
            self._confirm_discard(self._close_config_editor)
            return
        self._close_config_editor()

    async def action_quit(self) -> None:
        if (
            len(self.screen_stack) == 1
            and self._config_editor_is_open()
            and self.query_one(ConfigEditorPanel).is_dirty()
        ):
            self._confirm_discard(self.exit)
            return
        running = sum(1 for session in self.sessions if session.is_running)
        if len(self.screen_stack) == 1 and running > 0:
            self._confirm_quit(running)
            return
        self._terminate_all_sessions()
        await super().action_quit()

    def _confirm_quit(self, running_count: int) -> None:
        def handle(confirmed: bool | None) -> None:
            if confirmed:
                self._terminate_all_sessions()
                self.exit()

        self.push_screen(ConfirmQuitDialog(running_count), handle)

    def _confirm_discard(self, on_discard: Callable[[], object]) -> None:
        def handle(discard: bool | None) -> None:
            if discard:
                on_discard()
            elif self._config_editor_is_open():
                self.query_one("#config-editor-input", TextArea).focus()

        self.push_screen(ConfirmDiscardDialog(), handle)

    def _leave_config_editor(self, after: Callable[[], None]) -> None:
        def finish() -> None:
            self._close_config_editor()
            after()

        if self.query_one(ConfigEditorPanel).is_dirty():
            self._confirm_discard(finish)
        else:
            finish()

    def _close_config_editor(self) -> None:
        if not self._config_editor_is_open():
            return
        self._set_active_panel("main")
        self._restore_status()
        if not self.configuration_error:
            self._focus_selected_button()

    def action_attach_selected_session(self) -> None:
        if self._sessions_panel_is_open():
            session_id = self.query_one(SessionsPanel).selected_session_id()
            if session_id is not None:
                self._attach_session_by_id(session_id)

    async def action_close_active_panel(self) -> None:
        if self._config_editor_is_open():
            self.action_close_config_editor()
        elif self._sessions_panel_is_open():
            self.action_close_sessions_panel()
        elif self._command_info_is_open():
            self.action_close_command_info()
        elif self._app_info_is_open():
            self.action_close_app_info()

    async def action_reload_config(self) -> None:
        if self._config_editor_is_open() or len(self.screen_stack) != 1:
            return
        try:
            catalog = load_catalog(self.config_path)
        except ConfigurationError as error:
            message = str(error)
            if self.configuration_error:
                self.configuration_error = message
                self.query_one("#configuration-error", Static).update(message)
            self._set_status(
                f"❌ {message}", tooltip=message, status_class="status-error"
            )
            return
        await self._apply_catalog(catalog)
        now = datetime.now()
        self._set_status(
            "✅ Config reloaded",
            time_text=f"🕒 {now:%H:%M:%S}",
            status_class="status-success",
        )
        self._saved_status = self._capture_status()

    async def action_save_config(self) -> None:
        if not self._config_editor_is_open():
            return
        panel = self.query_one(ConfigEditorPanel)
        content = panel.editor_text()
        try:
            catalog = parse_catalog_text(content, source=self.config_path)
            save_config_text(self.config_path, content)
        except ConfigurationError as error:
            message = str(error)
            self._set_status(
                f"❌ {message}", tooltip=message, status_class="status-error"
            )
            return
        await self._apply_catalog(catalog)
        self._editor_has_read_error = False
        panel.mark_saved(content)
        now = datetime.now()
        self._set_status(
            "✅ Config saved and reloaded",
            time_text=f"🕒 {now:%H:%M:%S}",
            status_class="status-success",
        )
        self._saved_status = self._capture_status()

    def action_select_previous(self) -> None:
        if not self._panel_is_open():
            self._select_adjacent_command(-1)

    def action_select_next(self) -> None:
        if not self._panel_is_open():
            self._select_adjacent_command(1)

    def action_select_left(self) -> None:
        if not self._panel_is_open():
            self._select_horizontal_command(-1)

    def action_select_right(self) -> None:
        if not self._panel_is_open():
            self._select_horizontal_command(1)

    async def _layout_commands(
        self, command_rows: int, *, force: bool = False
    ) -> None:
        if command_rows == self.command_rows and not force:
            return
        if not self._filter_query:
            self._visible_indices = list(range(len(self.commands)))
        command_list = self.query_one("#command-list", CommandGrid)
        self.command_rows = command_rows
        self.command_columns = (
            math.ceil(len(self._visible_indices) / self.command_rows)
            if self._visible_indices
            else 0
        )
        command_list.scroll_to(x=0, animate=False, immediate=True)
        if not self._visible_indices:
            children: list[Widget] = [
                Static("No matching commands", id="command-filter-empty")
            ]
        else:
            children = [
                self._build_column(column_index)
                for column_index in range(self.command_columns)
            ]
        async with command_list.batch():
            await command_list.remove_children()
            await command_list.mount_all(children)
        self._refresh_sessions_ui()
        if (
            self.selected_index is not None
            and self.selected_index in self._visible_indices
        ):
            selected_button = self.query_one(
                f"#command-{self.selected_index}", Button
            )
            selected_button.add_class("is-selected")
            if not self._panel_is_open() and not self._filter_input_focused():
                selected_button.focus()

    def _build_column(self, column_index: int) -> Vertical:
        first_index = column_index * self.command_rows
        slice_end = first_index + self.command_rows
        buttons = [
            Button(
                self.commands[index].title,
                id=f"command-{index}",
                classes=(
                    "command-button command-separator"
                    if self.commands[index].is_separator
                    else "command-button"
                ),
                tooltip=self.commands[index].title,
                disabled=self.commands[index].is_separator,
            )
            for index in self._visible_indices[first_index:slice_end]
        ]
        return Vertical(*buttons, classes="command-column")

    def _command_rows_for_height(self, screen_height: int) -> int:
        filter_rows = 2 if self._filter_is_open() else 0
        return max(screen_height - 12 - filter_rows, 1)

    def _filter_is_open(self) -> bool:
        try:
            return self.query_one("#command-filter-bar", Horizontal).display
        except NoMatches:
            return False

    def _filter_input_focused(self) -> bool:
        if not self._filter_is_open():
            return False
        try:
            return self.focused is self.query_one("#command-filter-input", Input)
        except NoMatches:
            return False

    async def _close_filter(self) -> None:
        filter_bar = self.query_one("#command-filter-bar", Horizontal)
        filter_input = self.query_one("#command-filter-input", Input)
        self._filter_query = ""
        filter_input.value = ""
        filter_bar.display = False
        await self._apply_filter()
        if not self.configuration_error and not self._panel_is_open():
            self._focus_selected_button()

    async def _apply_filter(self) -> None:
        self._visible_indices = self._compute_visible_indices(self._filter_query)
        runnable_visible = [
            index
            for index in self._visible_indices
            if not self.commands[index].is_separator
        ]
        if self.selected_index not in runnable_visible:
            self.selected_index = runnable_visible[0] if runnable_visible else None
        await self._layout_commands(
            self._command_rows_for_height(self.size.height), force=True
        )
        self._update_command_summary()

    def _compute_visible_indices(self, query: str) -> list[int]:
        needle = query.strip().lower()
        if not needle:
            return list(range(len(self.commands)))
        visible: list[int] = []
        pending_separator: int | None = None
        for index, command in enumerate(self.commands):
            if command.is_separator:
                pending_separator = index
                continue
            haystack = (
                f"{command.title}\n{command.description}\n{command.command}".lower()
            )
            if needle in haystack:
                if pending_separator is not None:
                    visible.append(pending_separator)
                    pending_separator = None
                visible.append(index)
        return visible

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
        timing_text = self._format_timing_text(started_at, finished_at)
        tooltip = self._format_timing_tooltip(started_at, finished_at) or description
        self._set_status(
            message=f"{marker} {label}",
            timing_text=timing_text,
            tooltip=tooltip,
            status_class="status-error" if is_error else "status-success",
        )
        self._set_window_title(f"{marker} {self.APP_NAME}")

    @staticmethod
    def _format_duration(started_at: datetime, finished_at: datetime) -> str:
        delta = max(finished_at - started_at, timedelta(0))
        total_seconds = int(delta.total_seconds())
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    @classmethod
    def _format_timing_text(
        cls,
        started_at: datetime | None,
        finished_at: datetime | None,
        *,
        is_running: bool = False,
    ) -> str:
        if started_at is None and finished_at is None:
            return ""
        start_value = f"{started_at:%H:%M:%S}" if started_at is not None else " " * 8
        if started_at is not None and (finished_at is not None or is_running):
            end_time = finished_at if finished_at is not None else datetime.now()
            duration_value = cls._format_duration(started_at, end_time)
        else:
            duration_value = " " * 8
        finish_value = (
            f"{finished_at:%H:%M:%S}" if finished_at is not None else " " * 8
        )
        return "\n".join(
            (
                f"Started  {start_value}",
                f"Duration {duration_value}",
                f"Finished {finish_value}",
            )
        )

    @classmethod
    def _format_timing_tooltip(
        cls, started_at: datetime | None, finished_at: datetime | None
    ) -> str | None:
        if started_at is None or finished_at is None:
            return None
        duration = cls._format_duration(started_at, finished_at)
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
        timing_text: str = "",
        timing_session_id: int | None = None,
    ) -> None:
        self._set_timing_session(timing_session_id)
        status_time = self.query_one("#status-time", Static)
        status_time.update(time_text)
        status_time.tooltip = tooltip

        command_timing = self.query_one("#command-timing", Static)
        command_timing.update(timing_text)
        command_timing.tooltip = tooltip

        status = self.query_one("#status-message", Static)
        status.update(message)
        status.tooltip = tooltip
        status.remove_class("status-success")
        status.remove_class("status-error")
        if status_class is not None:
            status.add_class(status_class)

        self.query_one("#status-line", Horizontal).display = bool(message)

    def _set_timing_session(self, session_id: int | None) -> None:
        self._active_timing_session_id = session_id
        if session_id is None:
            if self._timing_timer is not None:
                self._timing_timer.stop()
                self._timing_timer = None
            return
        if self._timing_timer is None:
            self._timing_timer = self.set_interval(1.0, self._refresh_running_timing)

    def _refresh_running_timing(self) -> None:
        if self._active_timing_session_id is None:
            self._set_timing_session(None)
            return
        if self._config_editor_is_open() or self._command_info_is_open():
            return
        session = next(
            (
                item
                for item in self.sessions
                if item.id == self._active_timing_session_id
            ),
            None,
        )
        if session is None or not session.is_running:
            self._set_timing_session(None)
            return
        try:
            command_timing = self.query_one("#command-timing", Static)
        except NoMatches:
            return
        command_timing.update(
            self._format_timing_text(session.started_at, None, is_running=True)
        )

    def _select_index(self, index: int) -> None:
        if self.commands[index].is_separator:
            return
        if self.selected_index is not None:
            try:
                self.query_one(
                    f"#command-{self.selected_index}", Button
                ).remove_class("is-selected")
            except NoMatches:
                pass
        self.selected_index = index
        try:
            self.query_one(f"#command-{index}", Button).add_class("is-selected")
        except NoMatches:
            pass
        self._update_command_summary()

    def _update_command_summary(self) -> None:
        selected = self._selected_command()
        self._set_command_summary(selected)
        bg_mode = bool(
            selected is not None
            and selected.background
            and not self._panel_is_open()
        )
        if bg_mode != self._footer_background_mode:
            self._footer_background_mode = bg_mode
            self.refresh_bindings()

    def _update_session_summary(self, session_id: int | None) -> None:
        session = (
            next((item for item in self.sessions if item.id == session_id), None)
            if session_id is not None
            else None
        )
        self._set_command_summary(session.command if session is not None else None)
        if not self._sessions_panel_is_open():
            return
        if session is None:
            self._set_status("")
            return
        if session.is_running:
            self._set_status(
                f"⏳ {session.command.title}: Running in background",
                timing_text=self._format_timing_text(
                    session.started_at, None, is_running=True
                ),
                tooltip=session.command.description,
                timing_session_id=session.id,
            )
            return
        timing_text = self._format_timing_text(session.started_at, session.finished_at)
        tooltip = (
            self._format_timing_tooltip(session.started_at, session.finished_at)
            or session.command.description
        )
        if session.error is not None:
            self._set_status(
                f"❌ {session.command.title}: {session.error}",
                timing_text=timing_text,
                tooltip=tooltip,
                status_class="status-error",
            )
            return
        is_error = session.exit_code not in (None, 0)
        marker = "❌" if is_error else "✅"
        self._set_status(
            f"{marker} {session.command.title}: Exited with code {session.exit_code}",
            timing_text=timing_text,
            tooltip=tooltip,
            status_class="status-error" if is_error else "status-success",
        )

    def _set_command_summary(self, command: CommandDefinition | None) -> None:
        description = self.query_one("#command-summary-description", Static)
        command_text = self.query_one("#command-summary-command", Static)
        if command is None:
            description.update("")
            description.tooltip = None
            command_text.update("")
            command_text.tooltip = None
            return
        description.update(command.description)
        description.tooltip = command.description
        command_text.update(command.command)
        command_text.tooltip = command.command

    def _select_adjacent_command(self, direction: int) -> None:
        if not self._visible_indices or self.selected_index is None:
            return
        try:
            position = self._visible_indices.index(self.selected_index)
        except ValueError:
            position = 0
        count = len(self._visible_indices)
        for _ in range(count):
            position = (position + direction) % count
            candidate = self._visible_indices[position]
            if not self.commands[candidate].is_separator:
                self._select_index(candidate)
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
        try:
            position = self._visible_indices.index(self.selected_index)
        except ValueError:
            return
        current_column = position // self.command_rows
        current_row = position % self.command_rows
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
        end = min(start + self.command_rows, len(self._visible_indices))
        preferred = min(start + preferred_row, end - 1)
        for position in range(preferred, start - 1, -1):
            index = self._visible_indices[position]
            if not self.commands[index].is_separator:
                return index
        for position in range(preferred + 1, end):
            index = self._visible_indices[position]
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
        if self.configuration_error:
            return False
        try:
            return self.query_one(CommandInfoPanel).display
        except NoMatches:
            return False

    def _config_editor_is_open(self) -> bool:
        try:
            return self.query_one(ConfigEditorPanel).display
        except NoMatches:
            return False

    def _sessions_panel_is_open(self) -> bool:
        try:
            return self.query_one(SessionsPanel).display
        except NoMatches:
            return False

    def _app_info_is_open(self) -> bool:
        try:
            return self.query_one(AppInfoPanel).display
        except NoMatches:
            return False

    def _panel_is_open(self) -> bool:
        return (
            self._command_info_is_open()
            or self._app_info_is_open()
            or self._sessions_panel_is_open()
            or self._config_editor_is_open()
        )

    def _start_session(self, command: CommandDefinition) -> PtySession:
        session_id = self._next_session_id
        self._next_session_id += 1
        if self.working_directory is not None:
            session = self.executor.start_pty_session(
                command,
                session_id,
                cwd=str(self.working_directory),
                on_exit=self._schedule_session_exit,
            )
        else:
            session = self.executor.start_pty_session(
                command,
                session_id,
                on_exit=self._schedule_session_exit,
            )
        self.sessions.append(session)
        return session

    def _schedule_session_exit(self, session: PtySession) -> None:
        try:
            self.call_from_thread(self._on_session_exit, session)
        except RuntimeError:
            pass

    def _on_session_exit(self, session: PtySession) -> None:
        if session not in self.sessions:
            return
        self._refresh_sessions_ui()
        if self._config_editor_is_open() or self._sessions_panel_is_open():
            return
        running = sum(1 for item in self.sessions if item.is_running)
        if running > 0:
            self._set_status(f"⏳ {running} running in background")
            return
        result = CommandResult(exit_code=session.exit_code, error=session.error)
        self._finish_command(
            result,
            started_at=session.started_at,
            finished_at=session.finished_at,
            description=session.command.description,
            title=session.command.title,
        )

    def _attach_session_by_id(self, session_id: int) -> None:
        session = next((item for item in self.sessions if item.id == session_id), None)
        if session is not None:
            self._attach_session(session)

    def _attach_session(self, session: PtySession) -> None:
        self._set_status("⏳", tooltip=session.command.description)
        with self._window_spinner(), self.suspend():
            detached = session.attach_stdio()
        if detached and session.is_running:
            self._refresh_sessions_ui()
            self._set_window_title(self.APP_NAME)
            self._set_status(
                f"⏳ {session.command.title}: Running in background (Ctrl+D to attach)",
                timing_text=self._format_timing_text(
                    session.started_at, None, is_running=True
                ),
                tooltip=session.command.description,
                timing_session_id=session.id,
            )
            return

        self.sessions = [item for item in self.sessions if item.id != session.id]
        self._refresh_sessions_ui()
        self._finish_command(
            CommandResult(exit_code=session.exit_code, error=session.error),
            started_at=session.started_at,
            finished_at=session.finished_at or datetime.now(),
            description=session.command.description,
            title=session.command.title,
        )

    def _clear_or_stop_session(self, session_id: int) -> None:
        session = next((item for item in self.sessions if item.id == session_id), None)
        if session is None:
            return
        was_running = session.is_running
        if was_running:
            session.terminate()
        self.sessions = [item for item in self.sessions if item.id != session_id]
        self._refresh_sessions_ui()
        if was_running:
            running = sum(1 for item in self.sessions if item.is_running)
            if running > 0:
                self._set_status(f"⏳ {running} running in background")
            else:
                now = session.finished_at or datetime.now()
                self._set_status(
                    f"⏹ {session.command.title}: Stopped",
                    timing_text=self._format_timing_text(session.started_at, now),
                    tooltip=self._format_timing_tooltip(session.started_at, now)
                    or session.command.description,
                )

    def _clear_finished_sessions(self) -> None:
        self.sessions = [item for item in self.sessions if item.is_running]
        self._refresh_sessions_ui()

    def _terminate_all_sessions(self) -> None:
        for session in list(self.sessions):
            if session.is_running:
                session.terminate()

    def _refresh_sessions_ui(self) -> None:
        running_commands = {
            (session.command.title, session.command.command)
            for session in self.sessions
            if session.is_running
        }
        for index in self._visible_indices:
            command = self.commands[index]
            if command.is_separator:
                continue
            try:
                button = self.query_one(f"#command-{index}", Button)
            except NoMatches:
                continue
            if (command.title, command.command) in running_commands:
                button.add_class("is-running")
            else:
                button.remove_class("is-running")
        try:
            panel = self.query_one(SessionsPanel)
        except NoMatches:
            return
        if panel.display:
            panel.refresh_sessions(self.sessions)

    def _set_active_panel(self, panel: str) -> None:
        body = self.query_one("#body")
        if panel == "editor":
            body.add_class("is-editing")
        else:
            body.remove_class("is-editing")

        self.query_one(CommandInfoPanel).display = panel == "info"
        self.query_one(AppInfoPanel).display = panel == "app_info"
        self.query_one(SessionsPanel).display = panel == "sessions"
        self.query_one(ConfigEditorPanel).display = panel == "editor"

        if panel == "main":
            if self.configuration_error:
                self._set_main_views_visible(False)
                error_view = self.query_one("#configuration-error", Static)
                error_view.update(self.configuration_error)
                error_view.display = True
            else:
                self.query_one("#configuration-error", Static).display = False
                self._set_main_views_visible(True)
                self._update_command_summary()
            return

        self.query_one("#configuration-error", Static).display = False
        self.query_one("#commands-title", Static).display = False
        self.query_one("#command-filter-bar", Horizontal).display = False
        self.query_one("#command-list", CommandGrid).display = False
        if panel in {"editor", "app_info"}:
            self.query_one("#command-summary").display = False
            self.query_one("#status-bar").display = panel == "editor"
        else:
            self.query_one("#command-summary").display = (
                not self.configuration_error or panel == "sessions"
            )

    def _set_main_views_visible(self, visible: bool) -> None:
        self.query_one("#commands-title", Static).display = visible
        self.query_one("#command-filter-bar", Horizontal).display = (
            visible and bool(self._filter_query)
        )
        self.query_one("#command-list", CommandGrid).display = visible
        self.query_one("#command-summary").display = visible
        self.query_one("#status-bar").display = visible

    def _on_editor_dirty_change(self, dirty: bool) -> None:
        if not self._config_editor_is_open():
            return
        if dirty:
            self._set_status("Unsaved changes")
        elif (
            not self._editor_has_read_error
            and str(self.query_one("#status-message", Static).render())
            == "Unsaved changes"
        ):
            self._set_status("  ")

    def _capture_status(
        self,
    ) -> tuple[str, str, str, str | None, str | None, int | None]:
        status = self.query_one("#status-message", Static)
        status_time = self.query_one("#status-time", Static)
        command_timing = self.query_one("#command-timing", Static)
        status_class: str | None = None
        if status.has_class("status-success"):
            status_class = "status-success"
        elif status.has_class("status-error"):
            status_class = "status-error"
        tooltip = str(status.tooltip) if status.tooltip is not None else None
        return (
            str(status.render()),
            str(status_time.render()),
            str(command_timing.render()),
            tooltip,
            status_class,
            self._active_timing_session_id,
        )

    def _restore_status(self) -> None:
        if self._saved_status is None:
            return
        (
            message,
            time_text,
            timing_text,
            tooltip,
            status_class,
            timing_session_id,
        ) = self._saved_status
        self._set_status(
            message,
            time_text=time_text,
            tooltip=tooltip,
            status_class=status_class,
            timing_text=timing_text,
            timing_session_id=timing_session_id,
        )
        self._saved_status = None

    async def _apply_catalog(self, catalog: CommandCatalog) -> None:
        previous = self._selected_command()
        self.configuration_error = None
        self.commands = catalog.commands
        self.executor.shell = catalog.shell
        self._visible_indices = self._compute_visible_indices(self._filter_query)
        runnable_visible = [
            index
            for index in self._visible_indices
            if not self.commands[index].is_separator
        ]
        matched = self._matching_command_index(previous)
        if self._filter_query and matched not in runnable_visible:
            self.selected_index = runnable_visible[0] if runnable_visible else None
        else:
            self.selected_index = matched
        self.command_rows = 0
        self.query_one("#configuration-error", Static).display = False
        if not self._panel_is_open():
            self._set_main_views_visible(True)
        await self._layout_commands(
            self._command_rows_for_height(self.size.height), force=True
        )
        self._update_command_summary()
        self._refresh_sessions_ui()
        self.command_layout_ready = True

    def _matching_command_index(
        self, previous: CommandDefinition | None
    ) -> int | None:
        if previous is not None:
            for index, command in enumerate(self.commands):
                if (
                    not command.is_separator
                    and command.title == previous.title
                    and command.command == previous.command
                ):
                    return index
            for index, command in enumerate(self.commands):
                if not command.is_separator and command.title == previous.title:
                    return index
        return self._first_runnable_index()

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
