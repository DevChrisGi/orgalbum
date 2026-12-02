"""macOS '사진(Photos)' 앱 라이브러리 지원.

- 읽기: osxphotos 로 라이브러리 DB 를 직접 읽는다 (Photos 앱을 건드리지 않음).
- 정리: Photos 는 외부 프로그램의 직접 삭제를 허용하지 않으므로, 정리 대상을
  AppleScript 로 전용 앨범에 모아 둔다. 앨범에서 ⌘A → ⌘⌫ 하면 라이브러리에서 삭제
  ('최근 삭제된 항목'에 30일 보관)된다.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import List, Optional

from .scanner import Item, analyze_items

DEFAULT_ALBUM = "orgalbum 정리 대상"


def _require_osxphotos():
    try:
        import osxphotos  # noqa: F401
        return osxphotos
    except ImportError:
        raise SystemExit(
            "Photos 라이브러리 모드에는 osxphotos 가 필요합니다:\n"
            "  pip install 'orgalbum[photos]'   (또는 pip install osxphotos)"
        )


def load_library_items(library: Optional[str], workers: Optional[int], cache_path: Optional[str],
                       log=print) -> List[Item]:
    osxphotos = _require_osxphotos()
    log("Photos 라이브러리 읽는 중...")
    db = osxphotos.PhotosDB(dbfile=library) if library else osxphotos.PhotosDB()
    photos = db.photos(images=True, movies=False)
    items: List[Item] = []
    no_local = 0
    for p in photos:
        if getattr(p, "intrash", False) or getattr(p, "shared", False):
            continue
        path = p.path if (p.path and not p.ismissing and os.path.exists(p.path)) else None
        is_original = path is not None
        if path is None:
            derivs = [d for d in (getattr(p, "path_derivatives", None) or []) if os.path.exists(d)]
            if derivs:
                path = derivs[0]  # 가장 큰 미리보기
        if path is None:
            no_local += 1
            continue
        taken = None
        if p.date:
            try:
                taken = p.date.timestamp()
            except (OverflowError, OSError, ValueError):
                pass
        it = Item(
            path=path,
            uuid=p.uuid,
            name=p.original_filename or p.filename,
            favorite=bool(p.favorite),
            taken=taken,
            exact_key=getattr(p, "fingerprint", None) or None,
        )
        it.extra = {
            "original": is_original,
            "width": int(getattr(p, "original_width", 0) or p.width or 0),
            "height": int(getattr(p, "original_height", 0) or p.height or 0),
            "filesize": int(getattr(p, "original_filesize", 0) or 0),
            "taken": taken,
        }
        items.append(it)
    log(f"  사진 {len(items)}장 (로컬 파일/미리보기 없음 {no_local}장 제외)")

    analyze_items(items, workers=workers, cache_path=cache_path)

    for it in items:
        ex = it.extra
        lib_taken = ex["taken"]
        if not ex["original"]:
            it.sha256 = None  # 미리보기 파일 해시는 완전 중복 판정에 쓰지 않는다
        if ex["width"] and ex["height"]:
            it.width, it.height = ex["width"], ex["height"]
        if ex["filesize"]:
            it.size = ex["filesize"]
        if lib_taken is not None:
            it.taken = lib_taken
    return items


_ADD_SCRIPT = """
on run argv
  set albumName to item 1 of argv
  tell application "Photos"
    if not (exists album albumName) then make new album named albumName
    set theAlbum to album albumName
    set theItems to {}
    repeat with i from 2 to count of argv
      try
        set end of theItems to media item id (item i of argv)
      end try
    end repeat
    if (count of theItems) > 0 then add theItems to theAlbum
    return count of theItems
  end tell
end run
"""


def add_to_album(uuids: List[str], album: str = DEFAULT_ALBUM, log=print) -> int:
    if sys.platform != "darwin":
        raise SystemExit("Photos 앨범 추가는 macOS 에서만 가능합니다.")
    added = 0
    for i in range(0, len(uuids), 300):
        batch = uuids[i:i + 300]
        ids = [u if "/" in u else f"{u}/L0/001" for u in batch]
        r = subprocess.run(["osascript", "-e", _ADD_SCRIPT, album, *ids], capture_output=True, text=True)
        if r.returncode != 0:
            log(f"  AppleScript 오류: {r.stderr.strip()}")
            log("  (시스템 설정 > 개인정보 보호 및 보안 > 자동화 에서 터미널의 'Photos' 제어를 허용하세요)")
            continue
        try:
            added += int(r.stdout.strip() or 0)
        except ValueError:
            pass
    return added
