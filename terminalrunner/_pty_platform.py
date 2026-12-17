from __future__ import annotations

from collections.abc import Callable
import codecs
import os
import shutil
import sys
from threading import Event
import time
from typing import Protocol

CTRL_D = "\x04"

# ConPTY emits ?9001h (Win32 Input Mode), which encodes keys in a format
# Textual's XTermParser ignores after suspend(). Strip it and reset terminal
# mouse/focus modes on detach so the host TUI stays responsive.
_WIN32_INPUT_MODE_ON = "\x1b[?9001h"
_HOST_TERMINAL_RESET = (
    "\x1b[?9001l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1004l"
)

_WINDOWS_SPECIAL_KEYS: dict[str, str] = {
    "H": "\x1b[A",
    "P": "\x1b[B",
    "M": "\x1b[C",
    "K": "\x1b[D",
    "G": "\x1b[H",
    "O": "\x1b[F",
    "I": "\x1b[5~",
    "Q": "\x1b[6~",
    "R": "\x1b[2~",
    "S": "\x1b[3~",
}


class PtyProcessProtocol(Protocol):
    """Minimal cross-platform PTY process interface."""

    exitstatus: int | None

    def read(self, size: int = 1024) -> str: ...

    def write(self, s: str) -> int: ...

    def setwinsize(self, rows: int, cols: int) -> None: ...

    def isalive(self) -> bool: ...

    def terminate(self, force: bool = False) -> bool: ...

    def close(self, force: bool = False) -> None: ...


class _PosixPtyProcess:
    """PtyProcessProtocol adapter over Python's stdlib pty module."""

    def __init__(self, master_fd: int, proc: object) -> None:
        self._master_fd = master_fd
        self._proc = proc
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.exitstatus: int | None = None

    @classmethod
    def spawn(
        cls,
        argv: list[str],
        dimensions: tuple[int, int] = (24, 80),
        cwd: str | None = None,
    ) -> _PosixPtyProcess:
        import pty
        import subprocess

        master_fd, slave_fd = pty.openpty()  # type: ignore[attr-defined]
        instance = cls(master_fd, None)
        instance.setwinsize(*dimensions)
        try:
            proc = subprocess.Popen(
                argv,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=cwd,
                start_new_session=True,
                close_fds=True,
            )
        finally:
            os.close(slave_fd)
        instance._proc = proc
        return instance

    def read(self, size: int = 1024) -> str:
        try:
            data = os.read(self._master_fd, size)
        except OSError as error:
            raise EOFError("Pty is closed") from error
        if not data:
            raise EOFError("Pty is closed")
        return self._decoder.decode(data, final=False)

    def write(self, s: str) -> int:
        return os.write(self._master_fd, s.encode("utf-8"))

    def setwinsize(self, rows: int, cols: int) -> None:
        import fcntl
        import struct
        import termios

        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(self._master_fd, termios.TIOCSWINSZ, winsize)  # type: ignore[attr-defined]

    def isalive(self) -> bool:
        import subprocess

        proc = self._proc
        if not isinstance(proc, subprocess.Popen):
            return False
        code = proc.poll()
        if code is None:
            return True
        self.exitstatus = code
        return False

    def terminate(self, force: bool = False) -> bool:
        import subprocess

        proc = self._proc
        if not isinstance(proc, subprocess.Popen):
            return True
        if force:
            proc.kill()
        else:
            proc.terminate()
        return True

    def close(self, force: bool = False) -> None:
        if force and self.isalive():
            self.terminate(force=True)
        if self._master_fd >= 0:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
            self._master_fd = -1


def spawn_pty_process(
    argv: list[str],
    dimensions: tuple[int, int] = (24, 80),
    cwd: str | None = None,
) -> PtyProcessProtocol:
    """Spawn a command in a cross-platform pseudo-terminal."""
    if sys.platform == "win32":
        from winpty import PtyProcess as WinPtyProcess  # type: ignore[import-untyped]

        return WinPtyProcess.spawn(argv, cwd=cwd, dimensions=dimensions)  # type: ignore[no-any-return]
    return _PosixPtyProcess.spawn(argv, dimensions=dimensions, cwd=cwd)


def terminal_dimensions() -> tuple[int, int]:
    """Return current (rows, cols) of the host terminal."""
    size = shutil.get_terminal_size(fallback=(80, 24))
    return (max(1, size.lines), max(1, size.columns))


def write_host_stdout(text: str) -> None:
    """Write PTY output to the host terminal, filtering unsafe mode switches."""
    cleaned = text.replace(_WIN32_INPUT_MODE_ON, "")
    if not cleaned:
        return
    try:
        sys.stdout.write(cleaned)
        sys.stdout.flush()
    except OSError:
        pass


def close_pty_process(proc: PtyProcessProtocol) -> None:
    """Close a PTY process and its underlying transport even if marked closed."""
    try:
        proc.close()
    except OSError:
        pass
    # pywinpty's isalive() sets closed=True once the child exits, which makes
    # PtyProcess.close() a no-op and leaves the reader socket open when a
    # detached descendant (e.g. VS Code) inherited the ConPTY handle.
    pty_obj = getattr(proc, "pty", None)
    cancel_io = getattr(pty_obj, "cancel_io", None)
    if callable(cancel_io):
        try:
            cancel_io()
        except Exception:
            pass
    for attr in ("fileobj", "_server"):
        handle = getattr(proc, attr, None)
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass


def reset_host_terminal() -> None:
    """Reset host terminal input/mouse modes before returning to Textual."""
    write_host_stdout(_HOST_TERMINAL_RESET)


def bridge_console_input(
    done_event: Event,
    on_input: Callable[[str], None],
    on_resize: Callable[[int, int], None],
) -> bool:
    """Forward raw host keyboard input to a PTY until done_event or Ctrl+D."""
    if sys.platform == "win32":
        return _bridge_input_windows(done_event, on_input, on_resize)
    return _bridge_input_posix(done_event, on_input, on_resize)


def wait_for_return_key() -> None:
    """Wait for Enter, Ctrl+D, or Esc on the host terminal."""
    if sys.platform == "win32":
        import msvcrt

        while msvcrt.kbhit():
            msvcrt.getwch()
        while True:
            ch = msvcrt.getwch()
            if ch in ("\r", "\n", CTRL_D, "\x1b"):
                return
            if ch in ("\x00", "\xe0") and msvcrt.kbhit():
                msvcrt.getwch()
    else:
        import termios
        import tty

        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)  # type: ignore[attr-defined]
        tty.setraw(fd)  # type: ignore[attr-defined]
        try:
            termios.tcflush(fd, termios.TCIFLUSH)  # type: ignore[attr-defined]
            while True:
                ch = os.read(fd, 1).decode("utf-8", errors="replace")
                if ch in ("\r", "\n", CTRL_D, "\x1b"):
                    return
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)  # type: ignore[attr-defined]


def _bridge_input_windows(
    done_event: Event,
    on_input: Callable[[str], None],
    on_resize: Callable[[int, int], None],
) -> bool:
    import ctypes
    import msvcrt

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
    previous_mode = ctypes.c_ulong()
    has_mode = bool(kernel32.GetConsoleMode(handle, ctypes.byref(previous_mode)))
    if has_mode:
        # Disable ENABLE_PROCESSED_INPUT so Ctrl+C arrives as \x03 for the PTY.
        kernel32.SetConsoleMode(handle, previous_mode.value & ~0x0001)

    last_size = terminal_dimensions()
    try:
        while not done_event.is_set():
            current_size = terminal_dimensions()
            if current_size != last_size:
                last_size = current_size
                on_resize(*current_size)

            if not msvcrt.kbhit():
                time.sleep(0.015)
                continue

            ch = msvcrt.getwch()
            if ch == CTRL_D:
                return True
            if ch in ("\x00", "\xe0") and msvcrt.kbhit():
                mapped = _WINDOWS_SPECIAL_KEYS.get(msvcrt.getwch())
                if mapped is not None:
                    on_input(mapped)
                continue
            on_input(ch)
    finally:
        if has_mode:
            kernel32.SetConsoleMode(handle, previous_mode.value)
    return False


def _bridge_input_posix(
    done_event: Event,
    on_input: Callable[[str], None],
    on_resize: Callable[[int, int], None],
) -> bool:
    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)  # type: ignore[attr-defined]
    tty.setraw(fd)  # type: ignore[attr-defined]
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    last_size = terminal_dimensions()
    try:
        while not done_event.is_set():
            current_size = terminal_dimensions()
            if current_size != last_size:
                last_size = current_size
                on_resize(*current_size)

            readable, _, _ = select.select([fd], [], [], 0.05)
            if not readable:
                continue
            data = os.read(fd, 1024)
            if not data:
                return True
            text = decoder.decode(data, final=False)
            if not text:
                continue
            if CTRL_D in text:
                before, _, _ = text.partition(CTRL_D)
                if before:
                    on_input(before)
                return True
            on_input(text)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)  # type: ignore[attr-defined]
    return False
