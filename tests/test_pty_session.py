from collections.abc import Callable
import ctypes
import sys
from threading import Event
import unittest
from unittest.mock import patch

from terminalrunner.models import CommandDefinition
from terminalrunner.pty_session import MAX_BUFFER_CHARS, PtySession


class FakePtyProcess:
    def __init__(self, chunks: list[str], exitstatus: int = 0) -> None:
        self._chunks = list(chunks)
        self.exitstatus: int | None = exitstatus
        self.written: list[str] = []
        self.winsizes: list[tuple[int, int]] = []
        self.terminated = False
        self.closed = False
        self._alive = True
        self._gate = Event()

    def release(self) -> None:
        self._gate.set()

    def read(self, size: int = 1024) -> str:
        del size
        if self._chunks:
            return self._chunks.pop(0)
        self._gate.wait(timeout=10.0)
        self._alive = False
        raise EOFError("Pty is closed")

    def write(self, s: str) -> int:
        self.written.append(s)
        return len(s)

    def setwinsize(self, rows: int, cols: int) -> None:
        self.winsizes.append((rows, cols))

    def isalive(self) -> bool:
        return self._alive

    def terminate(self, force: bool = False) -> bool:
        del force
        self.terminated = True
        self._alive = False
        self._gate.set()
        return True

    def close(self, force: bool = False) -> None:
        del force
        self.closed = True


class PtySessionTests(unittest.TestCase):
    def test_buffers_output_and_caps_at_max_chars(self) -> None:
        command = CommandDefinition(title="Echo", command="echo hi")
        chunk_a = "A" * (MAX_BUFFER_CHARS - 10)
        chunk_b = "B" * 50
        fake = FakePtyProcess([chunk_a, chunk_b], exitstatus=0)
        fake.release()

        session = PtySession(
            1,
            command,
            ["cmd", "/c", "echo hi"],
            spawner=lambda _argv, _dim: fake,
        )
        self.assertTrue(session.wait(timeout=2.0))
        self.assertFalse(session.is_running)
        self.assertEqual(session.exit_code, 0)
        self.assertEqual(session.buffered_output(), chunk_b)

    def test_attach_stdio_returns_true_when_detached_while_running(self) -> None:
        command = CommandDefinition(title="Prompt", command="py -i")
        fake = FakePtyProcess(["Enter name: "], exitstatus=0)
        exited: list[int] = []

        session = PtySession(
            2,
            command,
            ["py", "-i"],
            on_exit=lambda s: exited.append(s.id),
            spawner=lambda _argv, _dim: fake,
        )
        with (
            patch.object(session, "_bridge_input", return_value=True),
            patch.object(session, "_write_stdout") as write_stdout,
        ):
            detached = session.attach_stdio()

        self.assertTrue(detached)
        self.assertTrue(session.is_running)
        written_text = "".join(call.args[0] for call in write_stdout.call_args_list)
        self.assertIn("Enter name: ", written_text)

        session.terminate()
        self.assertTrue(session.wait(timeout=2.0))
        self.assertEqual(exited, [2])
        self.assertTrue(fake.terminated)

    def test_attach_stdio_on_finished_session_waits_for_keypress_and_returns_false(
        self,
    ) -> None:
        command = CommandDefinition(title="Done", command="echo done")
        fake = FakePtyProcess(["done\r\n"], exitstatus=3)
        fake.release()

        session = PtySession(
            3,
            command,
            ["cmd", "/c", "echo done"],
            spawner=lambda _argv, _dim: fake,
        )
        self.assertTrue(session.wait(timeout=2.0))

        with (
            patch.object(session, "_wait_for_keypress") as wait_key,
            patch.object(session, "_write_stdout") as write_stdout,
        ):
            detached = session.attach_stdio()

        self.assertFalse(detached)
        wait_key.assert_called_once_with()
        written_text = "".join(call.args[0] for call in write_stdout.call_args_list)
        self.assertIn("done\r\n", written_text)
        self.assertIn("Exited with code 3", written_text)

    def test_attach_stdio_returns_without_keypress_when_process_exits_during_attach(
        self,
    ) -> None:
        command = CommandDefinition(title="Fast", command="echo fast")
        fake = FakePtyProcess(["fast\r\n"], exitstatus=2)

        session = PtySession(
            4,
            command,
            ["cmd", "/c", "echo fast"],
            spawner=lambda _argv, _dim: fake,
        )

        def finish_during_bridge() -> bool:
            fake.release()
            session.wait(timeout=2.0)
            return False

        with (
            patch.object(session, "_bridge_input", side_effect=finish_during_bridge),
            patch.object(session, "_wait_for_keypress") as wait_key,
            patch.object(session, "_write_stdout") as write_stdout,
        ):
            detached = session.attach_stdio()

        self.assertFalse(detached)
        wait_key.assert_not_called()
        written_text = "".join(call.args[0] for call in write_stdout.call_args_list)
        self.assertNotIn("Press Enter", written_text)

    def test_exits_when_process_dies_even_if_read_blocks(self) -> None:
        class InheritedHandlePty(FakePtyProcess):
            def read(self, size: int = 1024) -> str:
                del size
                self._alive = False
                self._gate.wait(timeout=10.0)
                raise EOFError("Pty is closed")

            def close(self, force: bool = False) -> None:
                super().close(force=force)
                self._gate.set()

        command = CommandDefinition(title="Open Editor", command="code .")
        fake = InheritedHandlePty([], exitstatus=0)
        session = PtySession(
            5,
            command,
            ["cmd", "/c", "code ."],
            spawner=lambda _argv, _dim: fake,
        )

        finished = session.wait(timeout=1.5)
        self.assertTrue(finished)
        self.assertTrue(fake.closed)
        self.assertEqual(session.exit_code, 0)

    def test_exits_when_isalive_marks_pty_closed_before_close(self) -> None:
        class _Closable:
            def __init__(self, on_close: Callable[[], None] | None = None) -> None:
                self.closed = False
                self._on_close = on_close

            def close(self) -> None:
                self.closed = True
                if self._on_close is not None:
                    self._on_close()

        class WinptyLikePty(FakePtyProcess):
            def __init__(self) -> None:
                super().__init__([], exitstatus=0)
                self.fileobj = _Closable(on_close=self._gate.set)
                self._server = _Closable()

            def isalive(self) -> bool:
                alive = super().isalive()
                self.closed = not alive
                return alive

            def read(self, size: int = 1024) -> str:
                del size
                self._alive = False
                self._gate.wait(timeout=10.0)
                raise EOFError("Pty is closed")

            def close(self, force: bool = False) -> None:
                del force
                if not self.closed:
                    self.fileobj.close()
                    self._server.close()
                    self.closed = True

        command = CommandDefinition(title="Open Editor", command="code .")
        fake = WinptyLikePty()
        session = PtySession(
            6,
            command,
            ["cmd", "/c", "code ."],
            spawner=lambda _argv, _dim: fake,
        )

        finished = session.wait(timeout=1.5)
        self.assertTrue(finished)
        self.assertTrue(fake.fileobj.closed)
        self.assertTrue(fake._server.closed)
        self.assertEqual(session.exit_code, 0)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_windows_pty_spawn_preserves_std_handles_and_inherit_flags(self) -> None:
        kernel32 = ctypes.windll.kernel32
        std_ids = (-10, -11, -12)

        def snapshot() -> list[tuple[int, int]]:
            result: list[tuple[int, int]] = []
            for std_id in std_ids:
                handle = kernel32.GetStdHandle(std_id)
                flags = ctypes.c_uint32()
                kernel32.GetHandleInformation(handle, ctypes.byref(flags))
                result.append((handle, flags.value))
            return result

        before = snapshot()
        session = PtySession(
            7,
            CommandDefinition(title="Echo", command="echo ok"),
            ["cmd.exe", "/d", "/s", "/c", "echo ok"],
        )
        self.assertTrue(session.wait(timeout=5.0))
        self.assertEqual(session.exit_code, 0)
        self.assertEqual(snapshot(), before)
