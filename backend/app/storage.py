from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname
from collections.abc import Iterable

from .models import HistoryRecord
from .models import SettingsState
from .models import default_settings

_MALFORMED_PAYLOAD_ERRORS = (ValueError, TypeError, KeyError, AttributeError)

# The list shows an image clip in a 38px square (object-fit: cover). Decoding the original for it
# (often a 2000-3000px screenshot) took 35-65 ms each time a row came into view, which stalled the
# page while scrolling. The thumbnail is that square, already cropped, for screens up to 2.5x.
THUMB_SIDE = 96
# Images this small are shown as they are: decoding them costs nothing.
SMALL_IMAGE_PIXELS = THUMB_SIDE * THUMB_SIDE * 4


class AppStorage:
    def __init__(self, *, base_path: Path) -> None:
        self.base_path = Path(base_path)
        self.images_path = self.base_path / "images"
        self.thumbs_path = self.base_path / "thumbs"
        self.icons_path = self.base_path / "icons"
        self.history_path = self.base_path / "history.json"
        self.settings_path = self.base_path / "settings.json"
        self.window_path = self.base_path / "window.json"
        self._icon_cache: dict[str, str | None] = {}
        # Image file stem -> thumbnail URI, or None when it has none (small or unreadable image).
        self._thumbs: dict[str, str | None] = {}
        self._thumb_lock = threading.Lock()
        self._ensure_directories()

    def load_panel_height(self) -> int | None:
        """The panel height the user last stretched the window to (DIPs), if any."""
        try:
            height = json.loads(self.window_path.read_text(encoding="utf-8"))["panelHeight"]
        except (OSError, *_MALFORMED_PAYLOAD_ERRORS):
            return None
        return height if isinstance(height, int) and not isinstance(height, bool) else None

    def save_panel_height(self, height: int) -> None:
        self._ensure_directories()
        atomic_write_text(self.window_path, json.dumps({"panelHeight": int(height)}))

    def load_settings(self) -> SettingsState:
        self._ensure_directories()
        if not self.settings_path.exists():
            return default_settings(storage_path=str(self.base_path))

        try:
            payload = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return SettingsState.from_dict(payload)
        except _MALFORMED_PAYLOAD_ERRORS:
            quarantine_corrupt_file(self.settings_path)
            return default_settings(storage_path=str(self.base_path))

    def save_settings(self, settings: SettingsState) -> None:
        self._ensure_directories()
        atomic_write_text(
            self.settings_path,
            json.dumps(settings.to_dict(), ensure_ascii=False, indent=2),
        )

    def load_records(self) -> list[HistoryRecord]:
        self._ensure_directories()
        if not self.history_path.exists():
            return []

        try:
            payload = json.loads(self.history_path.read_text(encoding="utf-8"))
            if not isinstance(payload, list):
                raise TypeError("history payload must be a list")
            return [HistoryRecord.from_dict(item) for item in payload]
        except _MALFORMED_PAYLOAD_ERRORS:
            quarantine_corrupt_file(self.history_path)
            return []

    def save_records(self, records: list[HistoryRecord]) -> None:
        self._ensure_directories()
        serialized = [record.to_dict() for record in records]
        atomic_write_text(
            self.history_path,
            json.dumps(serialized, ensure_ascii=False, separators=(",", ":")),
        )

    def save_image_bytes(self, *, record_id: str, image_bytes: bytes, thumbnail_png: bytes | None = None) -> str:
        self._ensure_directories()
        image_path = self.images_path / f"{record_id}.png"
        image_path.write_bytes(image_bytes)
        uri = image_path.as_uri()
        self.save_thumbnail(uri, thumbnail_png)
        return uri

    def import_image_path(self, *, record_id: str, image_path: str | None) -> str | None:
        source_path = resolve_local_path(image_path)
        if source_path is None or not source_path.exists():
            return image_path

        suffix = source_path.suffix or ".png"
        target_path = self.images_path / f"{record_id}{suffix}"
        if source_path.resolve() != target_path.resolve():
            self._ensure_directories()
            shutil.copy2(source_path, target_path)
        return target_path.as_uri()

    def app_icon(self, exe_path: str, *, extract=None) -> str | None:
        """URI of the cached icon of an app's exe, extracting it the first time. Icons are tiny
        and one per app, so they are kept for good (a later clip from the same app reuses it)."""
        norm_path = os.path.normcase(exe_path)
        if extract is None and norm_path in self._icon_cache:
            return self._icon_cache[norm_path]

        key = hashlib.sha1(norm_path.encode("utf-8")).hexdigest()[:16]
        icon_path = self.icons_path / f"{key}.png"
        if icon_path.exists():
            uri = icon_path.as_uri()
            if extract is None:
                self._icon_cache[norm_path] = uri
            return uri
        extractor = extract
        if extractor is None:
            from .app_icons import extract_icon_png as extractor
        try:
            png = extractor(exe_path)
        except OSError:
            png = None
        if not png:
            if extract is None:
                self._icon_cache[norm_path] = None
            return None
        self.icons_path.mkdir(parents=True, exist_ok=True)
        icon_path.write_bytes(png)
        uri = icon_path.as_uri()
        if extract is None:
            self._icon_cache[norm_path] = uri
        return uri

    def read_image_bytes(self, image_path: str | None) -> bytes | None:
        source_path = resolve_local_path(image_path)
        if source_path is None or not source_path.exists():
            return None
        return source_path.read_bytes()

    def image_preview(self, image_path: str | None) -> str | None:
        """URI of the small square copy the list shows for an image clip of this folder, if it
        has one (save_image_bytes / save_thumbnail make it). Looked up once per image."""
        stem = self._own_image_stem(image_path)
        if stem is None:
            return None
        with self._thumb_lock:
            if stem not in self._thumbs:
                thumb = self.thumbs_path / f"{stem}.png"
                self._thumbs[stem] = thumb.as_uri() if thumb.is_file() else None
            return self._thumbs[stem]

    def save_thumbnail(self, image_path: str | None, png: bytes | None) -> bool:
        """Stores an image clip's thumbnail (make_thumbnail_png); False if there was none to store."""
        stem = self._own_image_stem(image_path)
        if stem is None or not png:
            return False
        self.thumbs_path.mkdir(parents=True, exist_ok=True)
        thumb = self.thumbs_path / f"{stem}.png"
        thumb.write_bytes(png)
        with self._thumb_lock:
            self._thumbs[stem] = thumb.as_uri()
        return True

    def read_thumbnail_bytes(self, image_path: str | None) -> bytes | None:
        stem = self._own_image_stem(image_path)
        thumb = None if stem is None else self.thumbs_path / f"{stem}.png"
        try:
            return None if thumb is None else thumb.read_bytes()
        except OSError:
            return None

    def _own_image_stem(self, image_path: str | None) -> str | None:
        source = resolve_local_path(image_path)
        if source is None or not _same_path(source.parent, self.images_path):
            return None
        return source.stem

    def prune_unreferenced_images(self, image_paths: Iterable[str | None]) -> None:
        self._ensure_directories()
        referenced_paths: set[str] = set()
        images_root = os.path.normcase(os.path.abspath(str(self.images_path)))
        images_prefix = images_root if images_root.endswith(os.sep) else images_root + os.sep

        for image_path in image_paths:
            resolved_path = resolve_local_path(image_path)
            if resolved_path is None:
                continue

            normalized = os.path.normcase(os.path.abspath(str(resolved_path)))
            if not normalized.startswith(images_prefix):
                continue

            referenced_paths.add(normalized)

        kept_stems: set[str] = set()
        for candidate in self.images_path.iterdir():
            if not candidate.is_file():
                continue
            if os.path.normcase(os.path.abspath(str(candidate))) not in referenced_paths:
                # The startup thumbnail pass (or a virus scanner) may be reading it this moment.
                _unlink_with_retry(candidate)
            else:
                kept_stems.add(candidate.stem)

        # Thumbnails go with their images.
        with self._thumb_lock:
            for stem in [stem for stem in self._thumbs if stem not in kept_stems]:
                del self._thumbs[stem]
        if self.thumbs_path.is_dir():
            for thumb in self.thumbs_path.iterdir():
                if thumb.is_file() and thumb.stem not in kept_stems:
                    try:
                        thumb.unlink()
                    except OSError:
                        pass  # removed by a later prune

    def _ensure_directories(self) -> None:
        self.base_path.mkdir(parents=True, exist_ok=True)
        self.images_path.mkdir(parents=True, exist_ok=True)


def make_thumbnail_png(image_bytes: bytes | None) -> bytes | None:
    """The list's square preview of an image (centre crop, as object-fit: cover shows it), as
    PNG bytes; None for a small image (shown as it is) or one that cannot be read."""
    if not image_bytes:
        return None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as image:
            width, height = image.size
            if width * height <= SMALL_IMAGE_PIXELS:
                return None
            if image.mode not in ("RGB", "RGBA"):
                # Palette and 1-bit images would otherwise be resized with nearest-neighbour.
                image = image.convert("RGBA")
            crop = min(width, height)
            left = (width - crop) / 2
            top = (height - crop) / 2
            side = min(THUMB_SIDE, crop)
            thumb = image.resize(
                (side, side),
                Image.Resampling.LANCZOS,
                box=(left, top, left + crop, top + crop),
                reducing_gap=3.0,
            )
        output = io.BytesIO()
        thumb.save(output, "PNG")
        return output.getvalue()
    except Exception:  # noqa: BLE001 - an unreadable image just keeps showing the original
        return None


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(os.path.abspath(str(right)))


def _unlink_with_retry(path: Path, *, attempts: int = 5) -> None:
    for attempt in range(attempts):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05)


def atomic_write_text(path: Path, text: str, *, replace_attempts: int = 5) -> None:
    file_descriptor, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp_path = Path(temp_name)
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(temp_path, path, attempts=replace_attempts)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def quarantine_corrupt_file(path: Path) -> Path | None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.stem}.corrupt-{stamp}{path.suffix}")
    counter = 1
    while target.exists():
        target = path.with_name(f"{path.stem}.corrupt-{stamp}-{counter}{path.suffix}")
        counter += 1

    try:
        os.replace(path, target)
    except OSError:
        return None
    return target


def _replace_with_retry(source: Path, target: Path, *, attempts: int) -> None:
    # Windows briefly locks files that antivirus or indexers are scanning.
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05)


def resolve_local_path(path: str | None) -> Path | None:
    if not path:
        return None

    parsed = urlparse(path)
    if parsed.scheme in {"http", "https"}:
        return None
    if parsed.scheme == "file":
        # Path.as_uri() writes UNC shares as file://server/share/...; keep the server part.
        # url2pathname does the percent-decoding, so the path must not be unquoted first.
        host = parsed.netloc if parsed.netloc.lower() not in {"", "localhost"} else ""
        location = f"//{host}{parsed.path}" if host else parsed.path
        return Path(url2pathname(location))
    # A one-letter "scheme" is a Windows drive (C:\...), not a URL.
    if parsed.scheme and len(parsed.scheme) > 1:
        return None
    return Path(path)
