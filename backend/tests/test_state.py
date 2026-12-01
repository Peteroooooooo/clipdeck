from __future__ import annotations

import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from backend.app.clipboard import ClipboardCapture
from backend.app.models import HistoryRecord
from backend.app.state import AppState
from backend.app.storage import AppStorage


class DummyClipboardService:
    def __init__(self) -> None:
        self.writes: list[tuple[str, bool]] = []
        self.paste_shortcuts = 0
        self.captured_targets = 0
        self.restored_targets = 0
        self.target_available = False

    def write_record(self, record, *, as_plain_text: bool) -> None:
        self.writes.append((record.id, as_plain_text))

    def send_paste_shortcut(self) -> None:
        self.paste_shortcuts += 1

    def capture_paste_target(self) -> None:
        self.captured_targets += 1
        self.target_available = True

    def has_paste_target(self) -> bool:
        return self.target_available

    def restore_paste_target(self) -> bool:
        if not self.target_available:
            return False
        self.restored_targets += 1
        self.target_available = False
        return True


def build_state(tmp_path: Path, *, clipboard_service: DummyClipboardService | None = None) -> AppState:
    storage = AppStorage(base_path=tmp_path / "data")
    return AppState(storage=storage, clipboard_service=clipboard_service)


def image_uri_to_path(image_uri: str) -> Path:
    parsed = urlparse(image_uri)
    assert parsed.scheme == "file"
    return Path(url2pathname(unquote(parsed.path)))


def sample_record_for_summary(summary: str, *, captured_at: str) -> HistoryRecord:
    return HistoryRecord(
        id=f"record-{summary.replace(' ', '-')}",
        type="text",
        summary=summary,
        detail=summary,
        meta="Text",
        source_app="VS Code",
        source_glyph="VS",
        pinned=False,
        created_at=captured_at,
        updated_at=captured_at,
        content_hash=f"hash-{summary}",
        plain_text=summary,
    )


def test_snapshot_loads_empty_persistent_state_by_default(tmp_path: Path) -> None:
    state = build_state(tmp_path)

    snapshot = state.snapshot()

    assert snapshot["view"] == "panel"
    assert snapshot["isRecordingPaused"] is False
    assert snapshot["pinnedRecords"] == []
    assert snapshot["recentRecords"] == []


def test_ingest_capture_keeps_pinned_records_and_latest_unpinned_limit(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    state.settings.history_limit = 3

    first = state.ingest_capture(
        ClipboardCapture(text="alpha", source_app="VS Code"),
        captured_at="2026-03-11T10:00:00",
    )
    record_id = first["recentRecords"][0]["id"]

    state.toggle_pin(record_id)
    state.ingest_capture(
        ClipboardCapture(text="beta", source_app="VS Code"),
        captured_at="2026-03-11T10:01:00",
    )
    state.ingest_capture(
        ClipboardCapture(rich_text="<b>gamma</b>", text="gamma", source_app="Word"),
        captured_at="2026-03-11T10:02:00",
    )
    state.ingest_capture(
        ClipboardCapture(file_paths=["D:\\Docs\\spec.docx"], source_app="Explorer"),
        captured_at="2026-03-11T10:03:00",
    )
    state.ingest_capture(
        ClipboardCapture(image_bytes=b"image-1", image_width=640, image_height=480, source_app="Snipping Tool"),
        captured_at="2026-03-11T10:04:00",
    )
    latest = state.ingest_capture(
        ClipboardCapture(image_bytes=b"image-2", image_width=800, image_height=600, source_app="Snipping Tool"),
        captured_at="2026-03-11T10:05:00",
    )

    assert [record["type"] for record in latest["pinnedRecords"]] == ["text"]
    assert [record["summary"] for record in latest["recentRecords"]] == [
        "Image 800 x 600",
        "Image 640 x 480",
        "spec.docx",
    ]


def test_delete_undo_and_restart_restore_persisted_history(tmp_path: Path) -> None:
    state = build_state(tmp_path)

    created = state.ingest_capture(
        ClipboardCapture(text="persist me", source_app="PowerShell"),
        captured_at="2026-03-11T10:10:00",
    )
    record_id = created["recentRecords"][0]["id"]

    deleted = state.delete_record(record_id)
    restored = state.undo_delete()
    restarted = AppState(storage=AppStorage(base_path=tmp_path / "data"))

    assert deleted["recentRecords"] == []
    assert restored["recentRecords"][0]["summary"] == "persist me"
    assert restarted.snapshot()["recentRecords"][0]["summary"] == "persist me"


def test_save_settings_changes_capture_behavior_immediately(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    settings = state.settings.to_dict()
    settings["recordImages"] = False
    settings["historyLimit"] = 1

    state.save_settings(settings, pause_recording=False)
    skipped = state.ingest_capture(
        ClipboardCapture(image_bytes=b"image", image_width=100, image_height=100, source_app="Snipping Tool"),
        captured_at="2026-03-11T10:11:00",
    )
    latest = state.ingest_capture(
        ClipboardCapture(text="keep latest", source_app="VS Code"),
        captured_at="2026-03-11T10:12:00",
    )
    state.ingest_capture(
        ClipboardCapture(text="drop older", source_app="VS Code"),
        captured_at="2026-03-11T10:13:00",
    )

    assert skipped["recentRecords"] == []
    assert latest["recentRecords"][0]["summary"] == "keep latest"
    assert [record["summary"] for record in state.snapshot()["recentRecords"]] == ["drop older"]


def test_primary_action_and_plain_text_paste_restore_hotkey_target(tmp_path: Path) -> None:
    clipboard_service = DummyClipboardService()
    state = build_state(tmp_path, clipboard_service=clipboard_service)
    created = state.ingest_capture(
        ClipboardCapture(
            text="hello world",
            rich_text="<p>hello world</p>",
            source_app="Word",
        ),
        captured_at="2026-03-11T10:14:00",
    )
    record_id = created["recentRecords"][0]["id"]

    state.capture_paste_target()
    state.trigger_primary_action(record_id)
    state.capture_paste_target()
    state.paste_plain_text(record_id)

    assert clipboard_service.writes == [
        (record_id, False),
        (record_id, True),
    ]
    assert clipboard_service.captured_targets == 2
    assert clipboard_service.restored_targets == 2
    assert clipboard_service.paste_shortcuts == 2


def test_paste_is_not_sent_when_the_target_window_will_not_come_back(tmp_path: Path) -> None:
    class StuckTargetService(DummyClipboardService):
        def restore_paste_target(self) -> bool:
            self.restored_targets += 1
            return False

    clipboard_service = StuckTargetService()
    state = build_state(tmp_path, clipboard_service=clipboard_service)
    created = state.ingest_capture(
        ClipboardCapture(text="hello world", source_app="Word"),
        captured_at="2026-03-11T10:14:00",
    )
    record_id = created["recentRecords"][0]["id"]

    state.capture_paste_target()
    snapshot = state.trigger_primary_action(record_id)

    assert clipboard_service.writes == [(record_id, False)]
    assert clipboard_service.restored_targets == 1
    assert clipboard_service.paste_shortcuts == 0
    assert snapshot["toast"]["kind"] == "paste_failed"


def test_copy_record_keeps_copy_only_behavior_without_pasting(tmp_path: Path) -> None:
    clipboard_service = DummyClipboardService()
    state = build_state(tmp_path, clipboard_service=clipboard_service)
    created = state.ingest_capture(
        ClipboardCapture(text="copy me", source_app="VS Code"),
        captured_at="2026-03-11T10:14:30",
    )
    record_id = created["recentRecords"][0]["id"]

    state.capture_paste_target()
    state.copy_record(record_id)

    assert clipboard_service.writes == [(record_id, False)]
    assert clipboard_service.captured_targets == 1
    assert clipboard_service.restored_targets == 0
    assert clipboard_service.paste_shortcuts == 0


def test_save_image_copies_the_png_into_the_image_save_folder_without_overwriting(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    settings = state.settings.to_dict()
    settings["imageSavePath"] = str(tmp_path / "saved")
    state.save_settings(settings, pause_recording=False)
    created = state.ingest_capture(
        ClipboardCapture(image_bytes=b"png-bytes", image_width=10, image_height=10, source_app="Snipping Tool"),
        captured_at="2026-10-28T15:30:12.345",
    )
    record_id = created["recentRecords"][0]["id"]

    first = state.save_image(record_id)
    second = state.save_image(record_id)

    first_file = tmp_path / "saved" / "ClipDeck 2026-10-28 15-30-12.png"
    second_file = tmp_path / "saved" / "ClipDeck 2026-10-28 15-30-12 (2).png"
    assert first_file.read_bytes() == b"png-bytes"
    assert second_file.read_bytes() == b"png-bytes"
    assert first["toast"]["kind"] == "image_saved"
    assert first["toast"]["params"] == {"path": str(first_file)}
    assert second["toast"]["params"] == {"path": str(second_file)}


def test_save_image_reports_a_missing_image_file(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    settings = state.settings.to_dict()
    settings["imageSavePath"] = str(tmp_path / "saved")
    state.save_settings(settings, pause_recording=False)
    created = state.ingest_capture(
        ClipboardCapture(image_bytes=b"png-bytes", image_width=10, image_height=10, source_app="Snipping Tool"),
        captured_at="2026-10-28T15:30:12",
    )
    record = created["recentRecords"][0]
    image_uri_to_path(record["imagePath"]).unlink()

    snapshot = state.save_image(record["id"])

    assert snapshot["toast"]["tone"] == "danger"
    assert snapshot["toast"]["kind"] == "image_missing"
    assert not (tmp_path / "saved").exists() or not any((tmp_path / "saved").iterdir())


def test_image_save_folder_defaults_to_the_desktop_for_older_settings(tmp_path: Path) -> None:
    from backend.app.runtime import resolve_desktop_path

    state = build_state(tmp_path)
    settings = state.settings.to_dict()
    settings.pop("imageSavePath")

    state.save_settings(settings, pause_recording=False)

    assert state.settings.image_save_path == str(resolve_desktop_path())
    assert build_state(tmp_path).settings.image_save_path == str(resolve_desktop_path())


def test_clear_all_history_removes_pinned_and_recent_records(tmp_path: Path) -> None:
    state = build_state(tmp_path)

    created = state.ingest_capture(
        ClipboardCapture(text="keep me?", source_app="VS Code"),
        captured_at="2026-03-11T10:15:00",
    )
    record_id = created["recentRecords"][0]["id"]
    state.toggle_pin(record_id)
    state.ingest_capture(
        ClipboardCapture(text="drop me", source_app="Word"),
        captured_at="2026-03-11T10:16:00",
    )

    cleared = state.clear_all_history()

    assert cleared["pinnedRecords"] == []
    assert cleared["recentRecords"] == []
    assert cleared["toast"]["kind"] == "cleared_all"
    assert cleared["toast"]["actionKind"] is None


def test_clear_unpinned_history_keeps_pinned_records(tmp_path: Path) -> None:
    state = build_state(tmp_path)

    created = state.ingest_capture(
        ClipboardCapture(text="keep pinned", source_app="VS Code"),
        captured_at="2026-03-11T10:17:00",
    )
    pinned_id = created["recentRecords"][0]["id"]
    state.toggle_pin(pinned_id)
    state.ingest_capture(
        ClipboardCapture(text="drop recent", source_app="Word"),
        captured_at="2026-03-11T10:18:00",
    )

    cleared = state.clear_unpinned_history()

    assert [record["summary"] for record in cleared["pinnedRecords"]] == ["keep pinned"]
    assert cleared["recentRecords"] == []
    assert cleared["toast"]["kind"] == "cleared_unpinned"
    assert cleared["toast"]["params"] == {"count": 1}
    assert cleared["toast"]["actionKind"] == "undo_delete"


def test_clearing_recent_clips_can_be_undone_with_their_images(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    state.ingest_capture(ClipboardCapture(text="first", source_app="Word"), captured_at="2026-03-11T10:18:00")
    state.ingest_capture(
        ClipboardCapture(image_bytes=b"png-bytes", image_width=4, image_height=4, source_app="Snipping Tool"),
        captured_at="2026-03-11T10:19:00",
    )

    state.clear_unpinned_history()
    restored = state.undo_delete()

    assert sorted(record["type"] for record in restored["recentRecords"]) == ["image", "text"]
    image = next(record for record in restored["recentRecords"] if record["type"] == "image")
    assert image_uri_to_path(image["imagePath"]).read_bytes() == b"png-bytes"
    assert restored["toast"]["kind"] == "restored_many"
    assert restored["toast"]["params"] == {"count": 2}


def test_a_busy_clipboard_is_reported_and_nothing_is_pasted(tmp_path: Path) -> None:
    clipboard = DummyClipboardService()
    clipboard.write_record = lambda record, *, as_plain_text: False
    state = AppState(storage=AppStorage(base_path=tmp_path / "data"), clipboard_service=clipboard)
    created = state.ingest_capture(ClipboardCapture(text="hello", source_app="Word"), captured_at="2026-03-11T10:18:00")
    clipboard.capture_paste_target()

    snapshot = state.trigger_primary_action(created["recentRecords"][0]["id"])

    assert snapshot["toast"]["kind"] == "clipboard_busy"
    assert clipboard.paste_shortcuts == 0


def test_the_page_gets_clips_without_their_rich_text(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    snapshot = state.ingest_capture(
        ClipboardCapture(text="hello", rich_text="<b>hello</b>", source_app="Word"),
        captured_at="2026-03-11T10:18:00",
    )

    record = snapshot["recentRecords"][0]
    assert {"richText", "plainText", "contentHash", "meta"}.isdisjoint(record)
    assert state.records[0].rich_text == "<b>hello</b>"


def test_text_over_the_size_limit_is_not_recorded(tmp_path: Path) -> None:
    from backend.app.clipboard import MAX_TEXT_CHARS

    state = build_state(tmp_path)
    snapshot = state.ingest_capture(
        ClipboardCapture(text="x" * (MAX_TEXT_CHARS + 1), source_app="Word"),
        captured_at="2026-03-11T10:18:00",
    )

    assert snapshot["recentRecords"] == []


def test_language_is_saved_and_unknown_values_fall_back(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    settings = state.settings.to_dict()
    settings["language"] = "en"
    state.save_settings(settings, pause_recording=False)

    assert build_state(tmp_path).settings.language == "en"

    settings["language"] = "fr"
    state.save_settings(settings, pause_recording=False)
    assert state.settings.language in ("zh", "en")


def test_switching_storage_path_merges_existing_target_history_and_migrates_images(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    current = state.ingest_capture(
        ClipboardCapture(
            image_bytes=b"source-image",
            image_width=320,
            image_height=180,
            source_app="Snipping Tool",
        ),
        captured_at="2026-03-11T10:19:00",
    )
    current_image = current["recentRecords"][0]
    source_image_path = image_uri_to_path(str(current_image["imagePath"]))
    assert source_image_path.exists()

    target_storage = AppStorage(base_path=tmp_path / "external-data")
    target_state = AppState(storage=target_storage)
    target_state.ingest_capture(
        ClipboardCapture(text="target history", source_app="Word"),
        captured_at="2026-03-11T10:20:00",
    )

    settings = state.settings.to_dict()
    settings["storagePath"] = str(target_storage.base_path)

    switched = state.save_settings(settings, pause_recording=False)

    assert {record["summary"] for record in switched["recentRecords"]} == {"Image 320 x 180", "target history"}
    persisted_records = target_storage.load_records()
    assert {record.summary for record in persisted_records} == {"Image 320 x 180", "target history"}

    migrated_image = next(record for record in persisted_records if record.type == "image")
    assert migrated_image.image_path is not None
    migrated_image_path = image_uri_to_path(migrated_image.image_path)
    assert migrated_image_path.exists()
    assert migrated_image_path.parent == target_storage.images_path
    assert migrated_image_path.read_bytes() == b"source-image"


def test_switching_storage_back_does_not_resurrect_cleared_history(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    state.ingest_capture(ClipboardCapture(text="secret", source_app="Notepad"), captured_at="2026-03-11T10:00:00")
    first_path = str(state.storage.base_path)

    settings = state.settings.to_dict()
    settings["storagePath"] = str(tmp_path / "elsewhere")
    state.save_settings(settings, pause_recording=False)
    state.clear_all_history()

    settings = state.settings.to_dict()
    settings["storagePath"] = first_path
    switched = state.save_settings(settings, pause_recording=False)

    assert switched["recentRecords"] == []


def test_unreachable_storage_path_falls_back_to_default_folder(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x", encoding="utf-8")
    bootstrap = AppStorage(base_path=tmp_path / "data")
    seeded = AppState(storage=bootstrap)
    settings = seeded.settings
    settings.storage_path = str(blocker / "data")
    bootstrap.save_settings(settings)

    state = AppState(storage=AppStorage(base_path=tmp_path / "data"))

    assert state.storage.base_path == tmp_path / "data"
    assert state.toast is not None and state.toast.kind == "storage_unavailable"


def test_two_copies_in_the_same_second_keep_their_order_and_limit(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    settings = state.settings.to_dict()
    settings["historyLimit"] = 1
    state.save_settings(settings, pause_recording=False)

    state.ingest_capture(ClipboardCapture(text="first", source_app="Code"), captured_at="2026-03-11T10:00:00")
    snapshot = state.ingest_capture(ClipboardCapture(text="second", source_app="Code"), captured_at="2026-03-11T10:00:00")

    assert [record["summary"] for record in snapshot["recentRecords"]] == ["second"]


def test_default_shortcuts_do_not_touch_saved_settings(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    settings = state.settings.to_dict()
    settings["shortcuts"]["togglePanel"] = "Ctrl + Shift + Space"
    state.save_settings(settings, pause_recording=False)

    defaults = state.default_shortcuts()

    assert defaults["togglePanel"] == "Alt + Space"
    assert state.settings.shortcuts.toggle_panel == "Ctrl + Shift + Space"
    assert state.storage.load_settings().shortcuts.toggle_panel == "Ctrl + Shift + Space"


def test_delete_record_prunes_image_file_and_undo_restores_it(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    created = state.ingest_capture(
        ClipboardCapture(
            image_bytes=b"delete-me",
            image_width=100,
            image_height=100,
            source_app="Snipping Tool",
        ),
        captured_at="2026-03-11T10:21:00",
    )
    record = created["recentRecords"][0]
    image_path = image_uri_to_path(str(record["imagePath"]))

    deleted = state.delete_record(str(record["id"]))

    assert deleted["recentRecords"] == []
    assert not image_path.exists()

    restored = state.undo_delete()

    assert restored["recentRecords"][0]["summary"] == "Image 100 x 100"
    assert image_path.exists()


def test_clear_all_history_prunes_image_files(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    created = state.ingest_capture(
        ClipboardCapture(
            image_bytes=b"clear-all",
            image_width=120,
            image_height=90,
            source_app="Snipping Tool",
        ),
        captured_at="2026-03-11T10:22:00",
    )
    record = created["recentRecords"][0]
    image_path = image_uri_to_path(str(record["imagePath"]))
    assert image_path.exists()

    state.clear_all_history()

    assert not image_path.exists()


def test_clear_unpinned_history_prunes_image_files(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    pinned = state.ingest_capture(
        ClipboardCapture(text="keep pinned", source_app="VS Code"),
        captured_at="2026-03-11T10:22:30",
    )
    state.toggle_pin(str(pinned["recentRecords"][0]["id"]))
    created = state.ingest_capture(
        ClipboardCapture(
            image_bytes=b"clear-unpinned",
            image_width=150,
            image_height=100,
            source_app="Snipping Tool",
        ),
        captured_at="2026-03-11T10:23:00",
    )
    image_record = created["recentRecords"][0]
    image_path = image_uri_to_path(str(image_record["imagePath"]))
    assert image_path.exists()

    cleared = state.clear_unpinned_history()

    assert [record["summary"] for record in cleared["pinnedRecords"]] == ["keep pinned"]
    assert cleared["recentRecords"] == []
    assert not image_path.exists()


def test_retention_prunes_replaced_image_files(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    state.settings.history_limit = 1

    first = state.ingest_capture(
        ClipboardCapture(
            image_bytes=b"first-image",
            image_width=64,
            image_height=64,
            source_app="Snipping Tool",
        ),
        captured_at="2026-03-11T10:23:00",
    )
    first_image_path = image_uri_to_path(str(first["recentRecords"][0]["imagePath"]))
    assert first_image_path.exists()

    second = state.ingest_capture(
        ClipboardCapture(
            image_bytes=b"second-image",
            image_width=96,
            image_height=96,
            source_app="Snipping Tool",
        ),
        captured_at="2026-03-11T10:24:00",
    )
    second_image_path = image_uri_to_path(str(second["recentRecords"][0]["imagePath"]))

    assert not first_image_path.exists()
    assert second_image_path.exists()


def test_restart_uses_persisted_custom_storage_path(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    custom_storage_path = tmp_path / "custom-data"

    settings = state.settings.to_dict()
    settings["storagePath"] = str(custom_storage_path)
    state.save_settings(settings, pause_recording=False)
    state.ingest_capture(
        ClipboardCapture(text="persist custom storage", source_app="VS Code"),
        captured_at="2026-03-11T10:25:00",
    )

    restarted = AppState(storage=AppStorage(base_path=tmp_path / "data"))

    assert restarted.storage.base_path == custom_storage_path
    assert restarted.settings.storage_path == str(custom_storage_path)
    assert [record["summary"] for record in restarted.snapshot()["recentRecords"]] == ["persist custom storage"]


def test_restart_prefers_custom_storage_history_over_default_storage_history(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    default_storage = AppStorage(base_path=tmp_path / "data")
    custom_storage_path = tmp_path / "custom-data"

    settings = state.settings.to_dict()
    settings["storagePath"] = str(custom_storage_path)
    state.save_settings(settings, pause_recording=False)
    state.ingest_capture(
        ClipboardCapture(text="custom history", source_app="VS Code"),
        captured_at="2026-03-11T10:26:00",
    )

    default_storage.save_records([
        sample_record_for_summary("stale default history", captured_at="2026-03-11T10:27:00")
    ])

    restarted = AppState(storage=default_storage)

    assert [record["summary"] for record in restarted.snapshot()["recentRecords"]] == ["custom history"]


def test_ingest_duplicate_of_older_record_bumps_it_instead_of_adding(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    first = state.ingest_capture(
        ClipboardCapture(text="alpha", source_app="VS Code"),
        captured_at="2026-03-11T11:00:00",
    )
    alpha_id = first["recentRecords"][0]["id"]
    state.ingest_capture(
        ClipboardCapture(text="beta", source_app="VS Code"),
        captured_at="2026-03-11T11:01:00",
    )

    again = state.ingest_capture(
        ClipboardCapture(text="alpha", source_app="Word"),
        captured_at="2026-03-11T11:02:00",
    )

    assert [record["summary"] for record in again["recentRecords"]] == ["alpha", "beta"]
    bumped = again["recentRecords"][0]
    assert bumped["id"] == alpha_id
    assert bumped["updatedAt"] == "2026-03-11T11:02:00"
    assert bumped["createdAt"] == "2026-03-11T11:00:00"
    assert bumped["sourceApp"] == "Word"
    assert bumped["sourceGlyph"] == "W"
    assert [record.summary for record in state.storage.load_records()].count("alpha") == 1


def test_same_text_copied_with_different_markup_is_one_clip(tmp_path: Path) -> None:
    # A browser wraps the same words in different markup on every copy.
    state = build_state(tmp_path)
    words = "发挥你的聪明才智，你是苹果的前端设计师。"
    first = state.ingest_capture(
        ClipboardCapture(text=words, rich_text=f"<span style='color:#111'>{words}</span>", source_app="Google Chrome"),
        captured_at="2026-10-22T20:33:16",
    )
    clip_id = first["recentRecords"][0]["id"]
    state.ingest_capture(
        ClipboardCapture(text=words, rich_text=f"<p data-x='2'>{words}</p>", source_app="Google Chrome"),
        captured_at="2026-10-22T20:35:05",
    )
    # The same words as plain text, with other line endings and trailing spaces.
    again = state.ingest_capture(
        ClipboardCapture(text=f"  {words}  \r\n", source_app="Notepad"),
        captured_at="2026-10-22T20:35:22",
    )

    assert [record["id"] for record in again["recentRecords"]] == [clip_id]
    latest = again["recentRecords"][0]
    assert (latest["type"], latest["sourceApp"], latest["updatedAt"]) == ("text", "Notepad", "2026-10-22T20:35:22")
    assert latest["createdAt"] == "2026-10-22T20:33:16"


def test_different_text_with_the_same_words_is_not_merged(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    state.ingest_capture(ClipboardCapture(text="a b"), captured_at="2026-10-22T10:00:00")
    state.ingest_capture(ClipboardCapture(text="a  b"), captured_at="2026-10-22T10:01:00")
    state.ingest_capture(ClipboardCapture(text="def f():\n    return 1"), captured_at="2026-10-22T10:02:00")
    after = state.ingest_capture(ClipboardCapture(text="def f():\nreturn 1"), captured_at="2026-10-22T10:03:00")

    # Spaces inside a line (indentation too) count; only the ends of the text and of each line
    # are trimmed.
    assert [record["detail"] for record in after["recentRecords"]] == ["def f():\nreturn 1", "def f():\n    return 1", "a  b", "a b"]


def test_duplicates_saved_by_an_older_version_are_merged_on_start(tmp_path: Path) -> None:
    storage = AppStorage(base_path=tmp_path / "data")
    copies = [sample_record_for_summary("same words", captured_at=f"2026-10-22T20:3{minute}:00") for minute in range(3)]
    for index, record in enumerate(copies):
        record.id = f"record-{index}"
        record.type = "rich_text"
        record.content_hash = f"markup-{index}"
    copies[0].pinned = True
    storage.save_records([*copies, sample_record_for_summary("other", captured_at="2026-10-22T20:40:00")])

    state = AppState(storage=storage, clipboard_service=DummyClipboardService())

    snapshot = state.snapshot()
    assert [record["id"] for record in snapshot["pinnedRecords"]] == ["record-2"]
    assert snapshot["pinnedRecords"][0]["createdAt"] == "2026-10-22T20:30:00"
    assert [record["summary"] for record in snapshot["recentRecords"]] == ["other"]
    assert len(storage.load_records()) == 2


def test_ingest_duplicate_of_pinned_record_keeps_it_pinned(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    created = state.ingest_capture(
        ClipboardCapture(text="pinned text", source_app="VS Code"),
        captured_at="2026-03-11T11:10:00",
    )
    pinned_id = created["recentRecords"][0]["id"]
    state.toggle_pin(pinned_id)
    state.ingest_capture(
        ClipboardCapture(text="other", source_app="VS Code"),
        captured_at="2099-03-11T11:11:00",
    )

    again = state.ingest_capture(
        ClipboardCapture(text="pinned text", source_app="Edge"),
        captured_at="2099-03-11T11:12:00",
    )

    assert [record["id"] for record in again["pinnedRecords"]] == [pinned_id]
    assert again["pinnedRecords"][0]["updatedAt"] == "2099-03-11T11:12:00"
    assert again["pinnedRecords"][0]["sourceApp"] == "Edge"
    assert [record["summary"] for record in again["recentRecords"]] == ["other"]


def test_duplicate_image_capture_does_not_leave_orphan_image_files(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    state.ingest_capture(
        ClipboardCapture(image_bytes=b"same-image", image_width=10, image_height=10, source_app="Snipping Tool"),
        captured_at="2026-03-11T11:20:00",
    )
    state.ingest_capture(
        ClipboardCapture(text="between", source_app="VS Code"),
        captured_at="2026-03-11T11:21:00",
    )

    saved_paths: list[str] = []
    original_save = state.storage.save_image_bytes

    def tracking_save(*, record_id: str, image_bytes: bytes) -> str:
        saved_paths.append(record_id)
        return original_save(record_id=record_id, image_bytes=image_bytes)

    state.storage.save_image_bytes = tracking_save
    again = state.ingest_capture(
        ClipboardCapture(image_bytes=b"same-image", image_width=10, image_height=10, source_app="Paint"),
        captured_at="2026-03-11T11:22:00",
    )

    assert saved_paths == []
    assert [record["type"] for record in again["recentRecords"]] == ["image", "text"]
    assert len(list(state.storage.images_path.iterdir())) == 1


def test_state_exposes_service_self_written_sequences(tmp_path: Path) -> None:
    clipboard_service = DummyClipboardService()
    clipboard_service.is_self_written_sequence = lambda sequence: sequence == 7
    state = build_state(tmp_path, clipboard_service=clipboard_service)
    plain_state = build_state(tmp_path / "plain", clipboard_service=DummyClipboardService())

    assert state.is_self_written_sequence(7) is True
    assert state.is_self_written_sequence(8) is False
    assert plain_state.is_self_written_sequence(7) is False


def test_listeners_are_notified_outside_the_state_lock(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    observations: list[bool] = []

    def try_acquire(result: list[bool]) -> None:
        acquired = state._lock.acquire(timeout=1)
        if acquired:
            state._lock.release()
        result.append(acquired)

    def listener(_snapshot: dict[str, object]) -> None:
        result: list[bool] = []
        worker = threading.Thread(target=try_acquire, args=(result,))
        worker.start()
        worker.join()
        observations.append(bool(result and result[0]))

    state.subscribe(listener)
    state.ingest_capture(
        ClipboardCapture(text="notify", source_app="VS Code"),
        captured_at="2026-03-11T11:30:00",
    )
    state.toggle_pause()

    assert observations == [True, True]


def test_concurrent_ingest_and_bridge_calls_keep_history_consistent(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    state.settings.history_limit = 500
    errors: list[BaseException] = []

    def ingest_worker(offset: int) -> None:
        try:
            for index in range(40):
                state.ingest_capture(
                    ClipboardCapture(text=f"item-{offset}-{index}", source_app="VS Code"),
                    captured_at=f"2026-03-11T12:{offset:02d}:{index:02d}",
                )
        except BaseException as error:  # pragma: no cover - surfaced by assertion
            errors.append(error)

    def reader_worker() -> None:
        try:
            for _ in range(80):
                snapshot = state.snapshot()
                for record in snapshot["recentRecords"][:1]:
                    state.toggle_pin(str(record["id"]))
        except BaseException as error:  # pragma: no cover - surfaced by assertion
            errors.append(error)

    threads = [threading.Thread(target=ingest_worker, args=(offset,)) for offset in range(3)]
    threads.append(threading.Thread(target=reader_worker))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    snapshot = state.snapshot()
    assert errors == []
    assert len(snapshot["pinnedRecords"]) + len(snapshot["recentRecords"]) == 120
    assert len(state.storage.load_records()) == 120


def test_debounced_persistence_coalesces_writes_and_flush_persists_immediately(tmp_path: Path) -> None:
    storage = AppStorage(base_path=tmp_path / "data")
    state = AppState(storage=storage, persist_debounce_s=0.05)

    save_calls = 0
    original_save_records = storage.save_records

    def counting_save_records(records) -> None:
        nonlocal save_calls
        save_calls += 1
        original_save_records(records)

    storage.save_records = counting_save_records

    first = state.ingest_capture(
        ClipboardCapture(text="first item", source_app="VS Code"),
        captured_at="2026-03-11T13:00:00",
    )
    second = state.ingest_capture(
        ClipboardCapture(text="second item", source_app="VS Code"),
        captured_at="2026-03-11T13:00:01",
    )
    first_id = str(first["recentRecords"][0]["id"])
    second_id = str(second["recentRecords"][0]["id"])
    state.toggle_pin(first_id)
    state.delete_record(second_id)

    assert save_calls == 0

    state.flush_persistence()

    assert save_calls == 1
    reloaded = AppState(storage=AppStorage(base_path=tmp_path / "data"))
    assert [record["summary"] for record in reloaded.snapshot()["pinnedRecords"]] == ["first item"]
    assert reloaded.snapshot()["recentRecords"] == []

    # Subsequent rapid mutations coalesce onto a single timer write.
    third = state.ingest_capture(
        ClipboardCapture(text="third item", source_app="Word"),
        captured_at="2026-03-11T13:00:02",
    )
    state.toggle_pin(str(third["recentRecords"][0]["id"]))

    deadline = time.monotonic() + 1.0
    while save_calls < 2 and time.monotonic() < deadline:
        time.sleep(0.02)

    assert save_calls == 2
    reloaded_after_timer = AppState(storage=AppStorage(base_path=tmp_path / "data"))
    assert [record["summary"] for record in reloaded_after_timer.snapshot()["pinnedRecords"]] == [
        "third item",
        "first item",
    ]



def _png(width: int, height: int) -> bytes:
    import io

    from PIL import Image

    output = io.BytesIO()
    Image.new("RGB", (width, height), (40, 120, 200)).save(output, "PNG")
    return output.getvalue()


def test_a_large_image_clip_gets_a_small_square_preview_and_undo_keeps_it(tmp_path: Path) -> None:
    from PIL import Image

    state = build_state(tmp_path)
    created = state.ingest_capture(
        ClipboardCapture(image_bytes=_png(1600, 900), image_width=1600, image_height=900, source_app="Snipping Tool"),
        captured_at="2026-03-11T10:21:00",
    )
    record = created["recentRecords"][0]
    preview = image_uri_to_path(str(record["imagePreview"]))
    with Image.open(preview) as thumbnail:
        assert thumbnail.size == (96, 96)

    state.delete_record(str(record["id"]))
    assert not preview.exists()

    restored = state.undo_delete()

    assert restored["recentRecords"][0]["imagePreview"] == record["imagePreview"]
    assert preview.exists()


def test_a_small_image_clip_is_shown_as_it_is(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    created = state.ingest_capture(
        ClipboardCapture(image_bytes=_png(120, 80), image_width=120, image_height=80, source_app="Snipping Tool"),
        captured_at="2026-03-11T10:21:00",
    )

    assert created["recentRecords"][0]["imagePreview"] is None


def test_image_clips_saved_without_a_preview_get_one_in_the_background(tmp_path: Path) -> None:
    state = build_state(tmp_path)
    state.ingest_capture(
        ClipboardCapture(image_bytes=_png(1600, 900), image_width=1600, image_height=900, source_app="Snipping Tool"),
        captured_at="2026-03-11T10:21:00",
    )
    # As an older version left it: the image, no thumbnail.
    for thumbnail in state.storage.thumbs_path.iterdir():
        thumbnail.unlink()
    reopened = build_state(tmp_path)
    assert reopened.snapshot()["recentRecords"][0]["imagePreview"] is None
    published = threading.Event()
    reopened.subscribe(lambda snapshot: published.set() if snapshot["recentRecords"][0]["imagePreview"] else None)

    reopened.start_preview_backfill()

    assert published.wait(5)


def test_a_history_write_that_fails_is_tried_again(tmp_path: Path) -> None:
    storage = AppStorage(base_path=tmp_path / "data")
    state = AppState(storage=storage, persist_debounce_s=0.01)
    original_save_records = storage.save_records
    attempts: list[int] = []

    def locked_once(records) -> None:
        attempts.append(len(records))
        if len(attempts) == 1:
            raise PermissionError(32, "history.json is in use")
        original_save_records(records)

    storage.save_records = locked_once
    state.ingest_capture(ClipboardCapture(text="keep me", source_app="VS Code"), captured_at="2026-03-11T13:00:00")
    time.sleep(0.2)
    assert len(attempts) == 1  # the write failed; the retry waits a while

    state.flush_persistence()  # as on exit

    assert len(attempts) == 2
    assert [record.summary for record in AppStorage(base_path=tmp_path / "data").load_records()] == ["keep me"]


def test_snapshots_are_numbered_in_the_order_they_are_made(tmp_path: Path) -> None:
    state = build_state(tmp_path)

    first = state.snapshot()["revision"]
    second = state.toggle_pause()["revision"]

    assert second > first
