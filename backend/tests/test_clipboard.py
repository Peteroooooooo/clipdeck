from __future__ import annotations

from collections import deque
import ctypes
import io
from types import SimpleNamespace

from PIL import Image

from backend.app.clipboard import ClipboardCapture
from backend.app.clipboard import ClipboardMonitor
from backend.app.clipboard import SelfWriteTracker
from backend.app.clipboard import WindowsClipboardReader
from backend.app.clipboard import WindowsClipboardService
from backend.app.clipboard import build_record_from_capture
from backend.app.models import SettingsState, ShortcutBindings


def settings(
    *,
    record_text: bool = True,
    record_rich_text: bool = True,
    record_images: bool = True,
    record_files: bool = True,
) -> SettingsState:
    return SettingsState(
        launch_on_startup=True,
        close_to_tray=True,
        follow_system_theme=True,
        record_text=record_text,
        record_rich_text=record_rich_text,
        history_limit=25,
        record_images=record_images,
        record_files=record_files,
        storage_path="D:\\Desktop\\clipboard\\data",
        shortcuts=ShortcutBindings(
            toggle_panel="Alt + Space",
            primary_action="Enter",
            paste_plain_text="Ctrl + Shift + V",
            toggle_pin="Ctrl + P",
            delete_record="Delete",
        ),
    )


def test_build_record_from_capture_prioritizes_file_then_image_then_rich_text_then_text() -> None:
    record = build_record_from_capture(
        ClipboardCapture(
            text="plain",
            rich_text="<b>plain</b>",
            image_bytes=b"image",
            image_width=400,
            image_height=300,
            file_paths=["D:\\Docs\\file.txt"],
            source_app="Explorer",
        ),
        settings(),
        captured_at="2026-03-11T12:30:00",
    )

    assert record is not None
    assert record.type == "file"
    assert record.summary == "file.txt"


def test_build_record_from_capture_skips_files_when_disabled() -> None:
    record = build_record_from_capture(
        ClipboardCapture(
            file_paths=["D:\\Docs\\file.txt"],
            source_app="Explorer",
        ),
        settings(record_files=False),
        captured_at="2026-03-11T12:30:30",
    )

    assert record is None


def test_build_record_from_capture_skips_images_when_disabled() -> None:
    record = build_record_from_capture(
        ClipboardCapture(
            image_bytes=b"image",
            image_width=320,
            image_height=240,
            source_app="Snipping Tool",
        ),
        settings(record_images=False),
        captured_at="2026-03-11T12:31:00",
    )

    assert record is None


def test_build_record_from_capture_skips_rich_text_when_disabled_and_uses_plain_text() -> None:
    record = build_record_from_capture(
        ClipboardCapture(
            text="hello",
            rich_text="<p>hello</p>",
            source_app="Word",
        ),
        settings(record_rich_text=False),
        captured_at="2026-03-11T12:31:30",
    )

    assert record is not None
    assert record.type == "text"
    assert record.plain_text == "hello"


def test_build_record_from_capture_uses_rich_text_before_plain_text() -> None:
    record = build_record_from_capture(
        ClipboardCapture(
            text="hello",
            rich_text="<p>hello</p>",
            source_app="Word",
        ),
        settings(),
        captured_at="2026-03-11T12:32:00",
    )

    assert record is not None
    assert record.type == "rich_text"
    assert record.plain_text == "hello"


def test_build_record_from_capture_skips_text_when_disabled() -> None:
    record = build_record_from_capture(
        ClipboardCapture(
            text="hello",
            source_app="VS Code",
        ),
        settings(record_text=False),
        captured_at="2026-03-11T12:32:30",
    )

    assert record is None


class FakeClipboardReader:
    def __init__(self, sequence_numbers: list[int], captures: list[ClipboardCapture | None]) -> None:
        self.sequence_numbers = deque(sequence_numbers)
        self.captures = deque(captures)

    def get_sequence_number(self) -> int:
        if self.sequence_numbers:
            return self.sequence_numbers.popleft()
        return 0

    def read_capture(self) -> ClipboardCapture | None:
        if self.captures:
            return self.captures.popleft()
        return None


def test_clipboard_monitor_emits_only_when_sequence_changes() -> None:
    emitted: list[ClipboardCapture] = []
    monitor = ClipboardMonitor(
        reader=FakeClipboardReader(
            sequence_numbers=[1, 1, 2, 2],
            captures=[
                ClipboardCapture(text="first"),
                ClipboardCapture(text="second"),
            ],
        ),
        on_capture=emitted.append,
        is_paused=lambda: False,
    )

    monitor.poll_once()
    monitor.poll_once()
    monitor.poll_once()
    monitor.poll_once()

    assert [capture.text for capture in emitted] == ["first", "second"]


def test_clipboard_monitor_retries_a_copy_it_could_not_read_yet() -> None:
    emitted: list[ClipboardCapture] = []
    # The first read fails (another app still has the clipboard open); the sequence is unchanged.
    monitor = ClipboardMonitor(
        reader=FakeClipboardReader(sequence_numbers=[5, 5], captures=[None, ClipboardCapture(text="late")]),
        on_capture=emitted.append,
        is_paused=lambda: False,
    )

    monitor.poll_once()
    monitor.poll_once()

    assert [capture.text for capture in emitted] == ["late"]


def test_text_copied_with_a_rendered_bitmap_is_kept_as_text() -> None:
    # Excel and other office apps put a picture of the selection next to the text.
    record = build_record_from_capture(
        ClipboardCapture(text="A1\tB1", rich_text="<table>…</table>", image_bytes=b"bitmap", image_width=90, image_height=20),
        settings(),
        captured_at="2026-03-11T12:30:00",
    )

    assert record is not None
    assert record.type == "rich_text"
    assert record.plain_text == "A1\tB1"


def test_clipboard_monitor_skips_capture_while_paused() -> None:
    emitted: list[ClipboardCapture] = []
    paused = True
    monitor = ClipboardMonitor(
        reader=FakeClipboardReader(
            sequence_numbers=[1, 2],
            captures=[
                ClipboardCapture(text="second"),
            ],
        ),
        on_capture=emitted.append,
        is_paused=lambda: paused,
    )

    monitor.poll_once()
    paused = False
    monitor.poll_once()

    assert [capture.text for capture in emitted] == ["second"]


def test_clipboard_monitor_skips_ignored_sequences_and_resumes_on_next_change() -> None:
    emitted: list[ClipboardCapture] = []
    monitor = ClipboardMonitor(
        reader=FakeClipboardReader(
            sequence_numbers=[5, 6],
            captures=[ClipboardCapture(text="external")],
        ),
        on_capture=emitted.append,
        is_paused=lambda: False,
        should_ignore_sequence=lambda sequence: sequence == 5,
    )

    assert monitor.poll_once() is False
    assert monitor.poll_once() is True
    assert [capture.text for capture in emitted] == ["external"]


def test_self_write_tracker_ignores_sequences_inside_active_and_finished_writes() -> None:
    tracker = SelfWriteTracker()

    tracker.begin(start_sequence=10)
    assert tracker.is_self_written(10) is False
    assert tracker.is_self_written(11) is True

    tracker.finish(start_sequence=10, end_sequence=13)
    assert tracker.is_self_written(10) is False
    assert tracker.is_self_written(12) is True
    assert tracker.is_self_written(13) is True
    assert tracker.is_self_written(14) is False


class FakeSequenceUser32:
    def __init__(self, sequence: int) -> None:
        self.sequence = sequence

    def GetClipboardSequenceNumber(self) -> int:
        return self.sequence

    def OpenClipboard(self, owner) -> int:
        return 1

    def EmptyClipboard(self) -> int:
        self.sequence += 1
        return 1

    def CloseClipboard(self) -> int:
        return 1


def test_write_record_marks_resulting_sequences_so_monitor_skips_self_writes() -> None:
    user32 = FakeSequenceUser32(sequence=100)
    clipboard_service = object.__new__(WindowsClipboardService)
    clipboard_service._is_windows = True
    clipboard_service._self_writes = SelfWriteTracker()
    clipboard_service.user32 = user32

    def set_payload(format_id: int, payload: bytes) -> None:
        user32.sequence += 1

    clipboard_service._set_memory_payload = set_payload
    record = build_record_from_capture(
        ClipboardCapture(text="from panel", source_app="VS Code"),
        settings(),
        captured_at="2026-03-11T12:33:00",
    )
    assert record is not None

    clipboard_service.write_record(record, as_plain_text=True)
    self_written_sequence = user32.sequence

    emitted: list[ClipboardCapture] = []
    monitor = ClipboardMonitor(
        reader=FakeClipboardReader(
            sequence_numbers=[self_written_sequence, self_written_sequence + 1],
            captures=[ClipboardCapture(text="external copy")],
        ),
        on_capture=emitted.append,
        is_paused=lambda: False,
        should_ignore_sequence=clipboard_service.is_self_written_sequence,
    )

    assert self_written_sequence > 100
    assert monitor.poll_once() is False
    assert monitor.poll_once() is True
    assert [capture.text for capture in emitted] == ["external copy"]


def test_windows_clipboard_reader_configures_pointer_sized_winapi_signatures() -> None:
    if not hasattr(ctypes, "windll"):
        return

    reader = WindowsClipboardReader()

    assert reader.user32.GetClipboardData.restype is ctypes.c_void_p
    assert reader.kernel32.GlobalLock.restype is ctypes.c_void_p


class FakeWindows:
    """user32 for the paste-target code: a few top-level windows, each with a class and process."""

    def __init__(self, windows: dict[int, tuple[str, int]], *, foreground: int | None = None, iconic: bool = False):
        self.windows = windows
        self.foreground = foreground
        self.iconic = iconic
        self.calls: list[tuple] = []
        # Where SetForegroundWindow really puts the front; None = Windows refuses to switch.
        self.switch_to: dict[int, int | None] = {}

    def IsWindow(self, hwnd):
        return hwnd in self.windows

    def IsWindowVisible(self, hwnd):
        return hwnd in self.windows

    def IsIconic(self, hwnd):
        return self.iconic

    def GetAncestor(self, hwnd, flags):
        return hwnd

    def GetWindowThreadProcessId(self, hwnd, process_id_ref):
        process_id_ref._obj.value = self.windows.get(hwnd, ("", 0))[1]
        return 1

    def GetClassNameW(self, hwnd, buffer, size):
        buffer.value = self.windows.get(hwnd, ("", 0))[0]
        return len(buffer.value)

    def GetForegroundWindow(self):
        return self.foreground

    def ShowWindow(self, hwnd, command):
        self.calls.append(("show", hwnd, command))
        return True

    def SetForegroundWindow(self, hwnd):
        self.calls.append(("foreground", hwnd))
        self.foreground = self.switch_to.get(hwnd, hwnd) or self.foreground
        return True


def service_with(user32: FakeWindows) -> WindowsClipboardService:
    clipboard_service = object.__new__(WindowsClipboardService)
    clipboard_service._is_windows = True
    clipboard_service.user32 = user32
    clipboard_service._paste_target_hwnd = None
    return clipboard_service


OTHER_APP = 4242


def test_restore_paste_target_does_not_restore_non_minimized_window() -> None:
    user32 = FakeWindows({99: ("Notepad", OTHER_APP)})
    clipboard_service = service_with(user32)
    clipboard_service._paste_target_hwnd = 99

    restored = clipboard_service.restore_paste_target()

    assert restored is True
    assert user32.calls == [("foreground", 99)]


def test_restore_paste_target_restores_minimized_window_before_foregrounding() -> None:
    user32 = FakeWindows({42: ("Notepad", OTHER_APP)}, iconic=True)
    clipboard_service = service_with(user32)
    clipboard_service._paste_target_hwnd = 42

    restored = clipboard_service.restore_paste_target()

    assert restored is True
    assert user32.calls == [("show", 42, 9), ("foreground", 42)]


def test_restore_paste_target_keeps_the_target_for_the_next_clip() -> None:
    # Kept on top, the panel stays open after a paste: the next click pastes into the same place.
    clipboard_service = service_with(FakeWindows({99: ("Notepad", OTHER_APP)}))
    clipboard_service._paste_target_hwnd = 99

    assert clipboard_service.restore_paste_target() is True
    assert clipboard_service.restore_paste_target() is True
    assert clipboard_service.has_paste_target() is True


def test_restore_paste_target_reports_a_window_that_never_comes_to_the_front(monkeypatch) -> None:
    monkeypatch.setattr("backend.app.clipboard.FOREGROUND_WAIT_S", 0.05)
    user32 = FakeWindows({99: ("Notepad", OTHER_APP), 7: ("Chrome_WidgetWin_1", OTHER_APP + 1)}, foreground=7)
    user32.switch_to[99] = None
    clipboard_service = service_with(user32)
    clipboard_service._paste_target_hwnd = 99

    assert clipboard_service.restore_paste_target() is False


def test_clicking_into_another_window_makes_it_the_paste_target() -> None:
    clipboard_service = service_with(FakeWindows({10: ("Notepad", OTHER_APP), 11: ("Chrome_WidgetWin_1", OTHER_APP + 1)}))

    clipboard_service.note_foreground_window(10)
    clipboard_service.note_foreground_window(11)

    assert clipboard_service._paste_target_hwnd == 11


def test_clipdeck_and_shell_windows_never_become_the_paste_target() -> None:
    import os

    clipboard_service = service_with(
        FakeWindows(
            {
                10: ("Notepad", OTHER_APP),
                20: ("WindowsForms10.Window.8.app.0.1", os.getpid()),
                30: ("Shell_TrayWnd", OTHER_APP + 1),
                31: ("XamlExplorerHostIslandWindow", OTHER_APP + 1),
            }
        )
    )
    clipboard_service.note_foreground_window(10)

    for hwnd in (20, 30, 31, 404):
        clipboard_service.note_foreground_window(hwnd)

    assert clipboard_service._paste_target_hwnd == 10


def test_shortcut_pressed_from_the_taskbar_leaves_no_paste_target() -> None:
    user32 = FakeWindows({30: ("Shell_TrayWnd", OTHER_APP)}, foreground=30)
    clipboard_service = service_with(user32)

    clipboard_service.capture_paste_target()

    assert clipboard_service.has_paste_target() is False

    user32.windows[10] = ("Notepad", OTHER_APP)
    user32.foreground = 10
    clipboard_service.capture_paste_target()

    assert clipboard_service._paste_target_hwnd == 10


def test_set_image_resolves_file_uri_paths(tmp_path) -> None:
    image_path = tmp_path / "preview.png"
    Image.new("RGB", (2, 2), (20, 40, 60)).save(image_path)
    payloads: list[tuple[int, bytes]] = []

    clipboard_service = object.__new__(WindowsClipboardService)
    clipboard_service.CF_DIB = WindowsClipboardService.CF_DIB
    clipboard_service.user32 = SimpleNamespace(RegisterClipboardFormatW=lambda _name: 0xC100)
    clipboard_service._set_memory_payload = lambda format_id, payload: payloads.append((format_id, payload))

    assert clipboard_service._set_image(image_path.as_uri()) is True
    assert payloads
    assert payloads[0][0] == WindowsClipboardService.CF_DIB
    assert not payloads[0][1].startswith(b"BM")


def test_set_image_also_offers_png_so_transparency_survives(tmp_path) -> None:
    image_path = tmp_path / "logo.png"
    Image.new("RGBA", (2, 2), (255, 0, 0, 0)).save(image_path)
    payloads: dict[int, bytes] = {}

    clipboard_service = object.__new__(WindowsClipboardService)
    clipboard_service.CF_DIB = WindowsClipboardService.CF_DIB
    clipboard_service.user32 = SimpleNamespace(RegisterClipboardFormatW=lambda _name: 0xC100)
    clipboard_service._set_memory_payload = lambda format_id, payload: payloads.__setitem__(format_id, payload)

    assert clipboard_service._set_image(image_path.as_uri()) is True
    with Image.open(io.BytesIO(payloads[0xC100])) as png:
        assert png.mode == "RGBA"
        assert png.getpixel((0, 0))[3] == 0


def test_set_image_skips_missing_file_uri_paths(tmp_path) -> None:
    payloads: list[tuple[int, bytes]] = []

    clipboard_service = object.__new__(WindowsClipboardService)
    clipboard_service.CF_DIB = WindowsClipboardService.CF_DIB
    clipboard_service._set_memory_payload = lambda format_id, payload: payloads.append((format_id, payload))

    assert clipboard_service._set_image((tmp_path / "missing.png").as_uri()) is False
    assert payloads == []


def test_clipboard_data_that_cannot_be_read_is_left_after_a_few_tries() -> None:
    class BrokenImageReader:
        reads = 0

        def get_sequence_number(self) -> int:
            return 7

        def read_capture(self) -> ClipboardCapture | None:
            BrokenImageReader.reads += 1
            raise SyntaxError("broken PNG file")

    monitor = ClipboardMonitor(reader=BrokenImageReader(), on_capture=lambda capture: None, is_paused=lambda: False)

    for _ in range(10):
        try:
            monitor.poll_once()
        except SyntaxError:
            pass

    assert BrokenImageReader.reads == 3
