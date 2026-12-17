from __future__ import annotations

from collections import deque
from collections.abc import Callable
from datetime import datetime
from threading import Event, Lock, Thread
import time

from ._pty_platform import (
    PtyProcessProtocol,
    bridge_console_input,
    close_pty_process,
    reset_host_terminal,
    spawn_pty_process,
    terminal_dimensions,
    wait_for_return_key,
    write_host_stdout,
)
from .models import CommandDefinition

MAX_BUFFER_CHARS = 512_000


class PtySession:
    """Manages a command running in a PTY with buffered output and attach/detach."""

    def __init__(
        self,
        session_id: int,
        command: CommandDefinition,
        argv: list[str],
        *,
        cwd: str | None = None,
        on_exit: Callable[[PtySession], None] | None = None,
        spawner: Callable[..., PtyProcessProtocol] = (
            spawn_pty_process
        ),
    ) -> None:
        self.id = session_id
        self.command = command
        self.argv = argv
        self.cwd = cwd
        self.started_at = datetime.now()
        self.finished_at: datetime | None = None
        self.exit_code: int | None = None
        self.error: str | None = None

        self._on_exit = on_exit
        self._lock = Lock()
        self._buffer: deque[str] = deque()
        self._buffer_chars = 0
        self._on_chunk: Callable[[str], None] | None = None
        self._done_event = Event()
        self._proc: PtyProcessProtocol | None = None

        try:
            dims = terminal_dimensions()
            self._proc = (
                spawner(argv, dims, cwd=cwd)
                if cwd is not None
                else spawner(argv, dims)
            )
        except OSError as error:
            self.error = f"Unable to start '{command.command}': {error}"
            self.finished_at = datetime.now()
            self._done_event.set()
            return

        Thread(target=self._read_loop, daemon=True).start()
        Thread(target=self._watch_process_exit, daemon=True).start()

    @property
    def is_running(self) -> bool:
        return not self._done_event.is_set()

    def buffered_output(self) -> str:
        with self._lock:
            return "".join(self._buffer)

    def append_output(self, chunk: str) -> None:
        if not chunk:
            return
        listener: Callable[[str], None] | None
        with self._lock:
            self._buffer.append(chunk)
            self._buffer_chars += len(chunk)
            while self._buffer_chars > MAX_BUFFER_CHARS and self._buffer:
                self._buffer_chars -= len(self._buffer.popleft())
            listener = self._on_chunk
        if listener is not None:
            listener(chunk)

    def terminate(self) -> None:
        proc = self._proc
        if proc is None or not self.is_running:
            return
        try:
            proc.terminate(force=True)
        except OSError:
            pass
        self._done_event.wait(timeout=1.0)

    def wait(self, timeout: float | None = None) -> bool:
        return self._done_event.wait(timeout=timeout)

    def attach_stdio(self, *, show_banner: bool = True) -> bool:
        """Attach host terminal stdio to this PTY session.

        Returns True if detached with Ctrl+D while still running,
        or False if the process has finished.
        """
        try:
            if show_banner:
                header_note = (
                    "Ctrl+D to detach" if self.is_running else "finished"
                )
                self._write_stdout(
                    f"\r\n[TerminalRunner: {self.command.title} — {header_note}]\r\n"
                )
            with self._lock:
                replay = "".join(self._buffer)
                if replay:
                    self._write_stdout(replay)
                running = self.is_running
                if running:
                    self._on_chunk = self._write_stdout

            detached = False
            if running:
                self._set_winsize(*terminal_dimensions())
                try:
                    detached = self._bridge_input()
                finally:
                    with self._lock:
                        self._on_chunk = None

            if detached:
                self._write_stdout("\r\n")
            if detached and self.is_running:
                return True

            self._done_event.wait(timeout=1.0)
            if not running:
                self._write_finished_banner()
                self._wait_for_keypress()
            return False
        finally:
            reset_host_terminal()

    def _read_loop(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            while True:
                try:
                    chunk = proc.read(4096)
                except (EOFError, OSError):
                    break
                if not chunk:
                    break
                self.append_output(chunk)
        finally:
            self._finalize_process(proc)

    def _watch_process_exit(self) -> None:
        proc = self._proc
        if proc is None:
            return
        while not self._done_event.is_set():
            if not proc.isalive():
                # Give _read_loop a brief window to drain buffered output;
                # if a detached child (e.g. GUI app) inherited the PTY handle,
                # close the PTY so read() unblocks instead of hanging forever.
                if not self._done_event.wait(timeout=0.3):
                    close_pty_process(proc)
                return
            self._done_event.wait(timeout=0.1)

    def _finalize_process(self, proc: PtyProcessProtocol) -> None:
        while proc.isalive():
            time.sleep(0.02)
        self.exit_code = proc.exitstatus if proc.exitstatus is not None else 0
        self.finished_at = datetime.now()
        self._done_event.set()
        close_pty_process(proc)
        if self._on_exit is not None:
            self._on_exit(self)

    def _write_finished_banner(self) -> None:
        status = (
            self.error
            if self.error is not None
            else f"Exited with code {self.exit_code}"
        )
        self._write_stdout(f"\r\n[{status} — Press Enter or Ctrl+D to return]\r\n")

    def _set_winsize(self, rows: int, cols: int) -> None:
        proc = self._proc
        if proc is None or not self.is_running:
            return
        try:
            proc.setwinsize(rows, cols)
        except OSError:
            pass

    def _send_input(self, text: str) -> None:
        proc = self._proc
        if proc is None or not self.is_running:
            return
        try:
            proc.write(text)
        except (EOFError, OSError):
            pass

    def _bridge_input(self) -> bool:
        return bridge_console_input(
            self._done_event, self._send_input, self._set_winsize
        )

    @staticmethod
    def _wait_for_keypress() -> None:
        wait_for_return_key()

    @staticmethod
    def _write_stdout(text: str) -> None:
        write_host_stdout(text)
