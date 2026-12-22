from __future__ import annotations

from collections.abc import Callable
import codecs
import os
import shutil
import sys
from threading import Event, Lock
from typing import Protocol

CTRL_D = "\x04"

# ConPTY emits ?9001h (Win32 Input Mode), which encodes keys in a format
# Textual's XTermParser ignores after suspend(). Strip it and reset terminal
# mouse/focus modes on detach so the host TUI stays responsive.
_WIN32_INPUT_MODE_ON = "\x1b[?9001h"
_HOST_TERMINAL_RESET = (
    "\x1b[?9001l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1004l"
)

_ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200
_STD_INPUT_HANDLE = -10
_STD_OUTPUT_HANDLE = -11
_STD_ERROR_HANDLE = -12
_STD_HANDLES = (_STD_INPUT_HANDLE, _STD_OUTPUT_HANDLE, _STD_ERROR_HANDLE)
_WINPTY_SPAWN_LOCK = Lock()
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_KEY_EVENT = 0x0001
_WINDOW_BUFFER_SIZE_EVENT = 0x0004
_RIGHT_ALT_PRESSED = 0x0001
_LEFT_ALT_PRESSED = 0x0002
_RIGHT_CTRL_PRESSED = 0x0004
_LEFT_CTRL_PRESSED = 0x0008
_VK_D = 0x44

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _COORD(ctypes.Structure):
        _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

    class _UChar(ctypes.Union):
        _fields_ = [("AsciiChar", wintypes.CHAR), ("UnicodeChar", wintypes.WCHAR)]

    class _KEY_EVENT_RECORD(ctypes.Structure):
        _fields_ = [
            ("bKeyDown", wintypes.BOOL),
            ("wRepeatCount", wintypes.WORD),
            ("wVirtualKeyCode", wintypes.WORD),
            ("wVirtualScanCode", wintypes.WORD),
            ("uChar", _UChar),
            ("dwControlKeyState", wintypes.DWORD),
        ]

    class _MOUSE_EVENT_RECORD(ctypes.Structure):
        _fields_ = [
            ("dwMousePosition", _COORD),
            ("dwButtonState", wintypes.DWORD),
            ("dwControlKeyState", wintypes.DWORD),
            ("dwEventFlags", wintypes.DWORD),
        ]

    class _WINDOW_BUFFER_SIZE_RECORD(ctypes.Structure):
        _fields_ = [("dwSize", _COORD)]

    class _MENU_EVENT_RECORD(ctypes.Structure):
        _fields_ = [("dwCommandId", wintypes.UINT)]

    class _FOCUS_EVENT_RECORD(ctypes.Structure):
        _fields_ = [("bSetFocus", wintypes.BOOL)]

    class _InputEvent(ctypes.Union):
        _fields_ = [
            ("KeyEvent", _KEY_EVENT_RECORD),
            ("MouseEvent", _MOUSE_EVENT_RECORD),
            ("WindowBufferSizeEvent", _WINDOW_BUFFER_SIZE_RECORD),
            ("MenuEvent", _MENU_EVENT_RECORD),
            ("FocusEvent", _FOCUS_EVENT_RECORD),
        ]

    class _INPUT_RECORD(ctypes.Structure):
        _fields_ = [("EventType", wintypes.WORD), ("Event", _InputEvent)]


class PtyProcessProtocol(Protocol):
    """Minimal cross-platform PTY process interface."""

    exitstatus: int | None

    def read(self, size: int = 1024) -> str: ...

    def write(self, s: str) -> int: ...

    def setwinsize(self, rows: int, cols: int) -> None: ...

    def isalive(self) -> bool: ...

    def terminate(self, force: bool = False) -> bool: ...

    def close(self, force: bool = False) -> None: ...


if sys.platform != "win32":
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

            master_fd, slave_fd = pty.openpty()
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
            fcntl.ioctl(self._master_fd, termios.TIOCSWINSZ, winsize)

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
        return _spawn_winpty_preserving_std_handles(
            argv, dimensions=dimensions, cwd=cwd
        )
    else:
        return _PosixPtyProcess.spawn(argv, dimensions=dimensions, cwd=cwd)


if sys.platform == "win32":
    def _spawn_winpty_preserving_std_handles(
        argv: list[str],
        dimensions: tuple[int, int] = (24, 80),
        cwd: str | None = None,
    ) -> PtyProcessProtocol:
        from winpty import PtyProcess as WinPtyProcess  # type: ignore[import-untyped]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.SetStdHandle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
        kernel32.SetStdHandle.restype = wintypes.BOOL
        invalid_handle = wintypes.HANDLE(-1).value

        # pywinpty's spawn() replaces the host process's standard handles with
        # non-inheritable handles, causing grandchildren in subsequent shells to
        # lose stdout/stderr.
        with _WINPTY_SPAWN_LOCK:
            saved_handles = [
                (std_id, kernel32.GetStdHandle(std_id)) for std_id in _STD_HANDLES
            ]
            try:
                return WinPtyProcess.spawn(argv, cwd=cwd, dimensions=dimensions)  # type: ignore[no-any-return]
            finally:
                for std_id, handle in saved_handles:
                    if handle and handle != invalid_handle:
                        kernel32.SetStdHandle(std_id, handle)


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
    else:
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
        old_settings = termios.tcgetattr(fd)
        tty.setraw(fd)
        try:
            termios.tcflush(fd, termios.TCIFLUSH)
            while True:
                ch = os.read(fd, 1).decode("utf-8", errors="replace")
                if ch in ("\r", "\n", CTRL_D, "\x1b"):
                    return
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


if sys.platform == "win32":
    def _bridge_input_windows(
        done_event: Event,
        on_input: Callable[[str], None],
        on_resize: Callable[[int, int], None],
    ) -> bool:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetConsoleMode.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetConsoleMode.restype = wintypes.BOOL
        kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetConsoleMode.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.ReadConsoleInputW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_INPUT_RECORD),
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.ReadConsoleInputW.restype = wintypes.BOOL

        handle = kernel32.GetStdHandle(_STD_INPUT_HANDLE)
        previous_mode = wintypes.DWORD()
        has_mode = bool(kernel32.GetConsoleMode(handle, ctypes.byref(previous_mode)))
        if has_mode:
            kernel32.SetConsoleMode(handle, _ENABLE_VIRTUAL_TERMINAL_INPUT)

        max_events = 1024
        input_records = (_INPUT_RECORD * max_events)()
        read_count = wintypes.DWORD(0)
        last_size = terminal_dimensions()

        try:
            while not done_event.is_set():
                current_size = terminal_dimensions()
                if current_size != last_size:
                    last_size = current_size
                    on_resize(*current_size)

                if not has_mode:
                    done_event.wait(timeout=0.05)
                    continue

                wait_result = kernel32.WaitForSingleObject(handle, 50)
                if wait_result != _WAIT_OBJECT_0:
                    if wait_result != _WAIT_TIMEOUT:
                        done_event.wait(timeout=0.05)
                    continue

                if not kernel32.ReadConsoleInputW(
                    handle,
                    input_records,
                    max_events,
                    ctypes.byref(read_count),
                ):
                    continue

                keys: list[str] = []
                for record in input_records[: read_count.value]:
                    if record.EventType == _KEY_EVENT:
                        key_event = record.Event.KeyEvent
                        if not key_event.bKeyDown:
                            continue
                        if (
                            key_event.dwControlKeyState
                            and key_event.wVirtualKeyCode == 0
                        ):
                            continue
                        key = key_event.uChar.UnicodeChar
                        ctrl_pressed = bool(
                            key_event.dwControlKeyState
                            & (_LEFT_CTRL_PRESSED | _RIGHT_CTRL_PRESSED)
                        )
                        alt_pressed = bool(
                            key_event.dwControlKeyState
                            & (_LEFT_ALT_PRESSED | _RIGHT_ALT_PRESSED)
                        )
                        if key == CTRL_D or (
                            key_event.wVirtualKeyCode == _VK_D
                            and ctrl_pressed
                            and not alt_pressed
                        ):
                            if keys:
                                on_input("".join(keys))
                            return True
                        if key and key != "\x00":
                            keys.append(key)
                    elif record.EventType == _WINDOW_BUFFER_SIZE_EVENT:
                        size = record.Event.WindowBufferSizeEvent.dwSize
                        new_size = (max(1, int(size.Y)), max(1, int(size.X)))
                        if new_size != last_size:
                            last_size = new_size
                            on_resize(*new_size)

                if keys:
                    on_input("".join(keys))
        finally:
            if has_mode:
                kernel32.SetConsoleMode(handle, previous_mode.value)
        return False


else:
    def _bridge_input_posix(
        done_event: Event,
        on_input: Callable[[str], None],
        on_resize: Callable[[int, int], None],
    ) -> bool:
        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        tty.setraw(fd)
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
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        return False
