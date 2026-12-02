"""폴더 탐색 + 병렬 분석 + SQLite 캐시."""

from __future__ import annotations

import multiprocessing as mp
import os
import sqlite3
import sys
import json
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from typing import Iterable, List, Optional

from . import features

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".jpe", ".png", ".heic", ".heif", ".hif", ".avif",
    ".tif", ".tiff", ".webp", ".bmp", ".gif",
}
# Pillow 로 디코딩할 수 없는 RAW: 완전 중복(바이트 동일)만 판별
RAW_EXTS = {
    ".dng", ".cr2", ".cr3", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".raf",
    ".orf", ".rw2", ".pef", ".srw", ".x3f", ".3fr", ".iiq", ".rwl",
}
VIDEO_EXTS = {".mov", ".mp4", ".m4v", ".avi", ".mkv", ".3gp", ".mts", ".m2ts"}
# 사진을 옮길 때 함께 옮기는 부속 파일 (같은 폴더, 같은 파일명)
SIDECAR_EXTS = {".aae", ".xmp", ".mov", ".mp4"}

WORK_DIR_NAME = "_orgalbum"


@dataclass
class Item:
    path: str
    size: int = 0
    mtime: float = 0.0
    sha256: Optional[str] = None
    width: int = 0
    height: int = 0
    phash: Optional[int] = None
    dhash: Optional[int] = None
    color: Optional[bytes] = None
    sharp: float = 0.0
    focus: float = 0.0
    tile_max: float = 0.0
    luma: Optional[float] = None
    luma_std: Optional[float] = None
    p1: Optional[float] = None
    p99: Optional[float] = None
    exposure: float = 1.0
    taken: Optional[float] = None
    # macOS Vision / Photos 분석 (있을 때만)
    faces: Optional[int] = None
    face_q: Optional[float] = None
    aesthetic: Optional[float] = None  # -1 ~ 1
    utility: Optional[bool] = None
    screenshot: bool = False
    error: Optional[str] = None
    # Photos 라이브러리 모드 전용
    uuid: Optional[str] = None
    name: Optional[str] = None
    favorite: bool = False
    exact_key: Optional[str] = None
    extra: dict = field(default_factory=dict)

    @property
    def display_name(self) -> str:
        return self.name or os.path.basename(self.path)

    @property
    def pixels(self) -> int:
        return self.width * self.height

    @property
    def key(self) -> Optional[str]:
        return self.exact_key or self.sha256

    def apply_features(self, f: dict) -> None:
        self.sha256 = f.get("sha256") or self.sha256
        self.width = int(f.get("width") or self.width or 0)
        self.height = int(f.get("height") or self.height or 0)
        self.phash = int(f["phash"], 16) if f.get("phash") else None
        self.dhash = int(f["dhash"], 16) if f.get("dhash") else None
        self.color = bytes.fromhex(f["color"]) if f.get("color") else None
        self.sharp = float(f.get("sharp") or 0.0)
        self.focus = float(f.get("focus") or 0.0)
        self.tile_max = float(f.get("tile_max") or 0.0)
        for k in ("luma", "luma_std", "p1", "p99"):
            if f.get(k) is not None:
                setattr(self, k, float(f[k]))
        self.exposure = float(f["exposure"]) if f.get("exposure") is not None else 1.0
        if f.get("taken") is not None:
            self.taken = float(f["taken"])
        self.error = f.get("error")


def default_cache_path() -> str:
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Caches/orgalbum")
    else:
        base = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "orgalbum")
    return os.path.join(base, "features.sqlite")


class Cache:
    def __init__(self, path: Optional[str], table: str = "features", version: int = features.FEATURE_VERSION):
        self.db = None
        self.table = table
        self.version = version
        if not path:
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute(
            f"CREATE TABLE IF NOT EXISTS {table} (path TEXT PRIMARY KEY, size INTEGER,"
            " mtime_ns INTEGER, ver INTEGER, data TEXT)"
        )

    def get(self, path: str, size: int, mtime_ns: int, need_decode: bool = False) -> Optional[dict]:
        if not self.db:
            return None
        row = self.db.execute(
            f"SELECT size, mtime_ns, ver, data FROM {self.table} WHERE path=?", (path,)
        ).fetchone()
        if not row or row[0] != size or row[1] != mtime_ns or row[2] != self.version:
            return None
        data = json.loads(row[3])
        if need_decode and "phash" not in data and "error" not in data:
            return None
        return data

    def put_many(self, rows: Iterable[tuple]) -> None:
        if not self.db:
            return
        self.db.executemany(
            f"INSERT OR REPLACE INTO {self.table} (path, size, mtime_ns, ver, data) VALUES (?,?,?,?,?)",
            [(p, s, m, self.version, json.dumps(d)) for p, s, m, d in rows],
        )
        self.db.commit()

    def close(self) -> None:
        if self.db:
            self.db.close()


def is_photos_library(path: str) -> bool:
    parts = os.path.abspath(path).split(os.sep)
    return any(p.lower().endswith(".photoslibrary") for p in parts)


def discover(root: str, include_raw: bool = True) -> List[str]:
    """root 아래의 사진 파일 목록. 숨김 폴더, 작업 폴더, Photos 라이브러리 번들은 건너뛴다."""
    exts = set(IMAGE_EXTS)
    if include_raw:
        exts |= RAW_EXTS
    out: List[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".")
            and d != WORK_DIR_NAME
            and not d.lower().endswith((".photoslibrary", ".app", ".aplibrary"))
        )
        for fn in sorted(filenames):
            if fn.startswith("._") or fn.startswith("."):
                continue
            if os.path.splitext(fn)[1].lower() in exts:
                out.append(os.path.join(dirpath, fn))
    return out


def _worker_init() -> None:
    features.ensure_heif()


def _work(args):
    path, decode = args
    return features.analyze_path(path, decode=decode)


def _progress(done: int, total: int, t0: float, label: str) -> None:
    if not sys.stderr.isatty() and done != total and done % 500:
        return
    el = time.time() - t0
    rate = done / el if el > 0 else 0
    eta = (total - done) / rate if rate > 0 else 0
    sys.stderr.write(f"\r  {label} {done}/{total}  ({rate:.0f}장/초, 남은 시간 {eta:.0f}초)   ")
    if done == total:
        sys.stderr.write("\n")
    sys.stderr.flush()


def analyze_items(
    items: List[Item],
    workers: Optional[int] = None,
    cache_path: Optional[str] = None,
    label: str = "분석 중",
) -> List[Item]:
    """items 의 path 를 분석해 특징값을 채운다 (캐시 재사용)."""
    cache = Cache(cache_path)
    todo = []
    for it in items:
        try:
            st = os.stat(it.path)
        except OSError as e:
            it.error = f"stat: {e}"
            continue
        it.size = st.st_size
        it.mtime = st.st_mtime
        decode = os.path.splitext(it.path)[1].lower() not in RAW_EXTS
        cached = cache.get(it.path, st.st_size, st.st_mtime_ns, decode)
        if cached is not None:
            it.apply_features(cached)
        else:
            todo.append((it, decode, st.st_mtime_ns))

    total = len(todo)
    if total:
        workers = workers or max(1, (os.cpu_count() or 4))
        t0 = time.time()
        pending = []
        if workers == 1 or total < 8:
            features.ensure_heif()
            results = (_work((it.path, d)) for it, d, _ in todo)
            pool = None
        else:
            pool = ProcessPoolExecutor(
                max_workers=workers, mp_context=mp.get_context("spawn"), initializer=_worker_init
            )
            results = pool.map(_work, [(it.path, d) for it, d, _ in todo], chunksize=8)
        try:
            for i, ((it, _d, mtime_ns), res) in enumerate(zip(todo, results), 1):
                it.apply_features(res)
                if res.get("sha256"):  # 읽기 실패는 캐시하지 않는다
                    pending.append((it.path, it.size, mtime_ns, res))
                if len(pending) >= 500:
                    cache.put_many(pending)
                    pending = []
                _progress(i, total, t0, label)
        finally:
            cache.put_many(pending)
            if pool:
                pool.shutdown()
    cache.close()
    return items
