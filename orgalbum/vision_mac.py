"""macOS Vision 프레임워크(Neural Engine)로 사진 품질을 분석한다. macOS 전용, 없으면 건너뜀.

- VNDetectFaceCaptureQualityRequest: 얼굴별 '촬영 품질' 0~1 (눈 감음, 흔들림, 표정, 가림 등을 반영.
  사진 앱이 연사 중 대표 컷을 고를 때 쓰는 것과 같은 지표)
- VNCalculateImageAestheticsScoresRequest (macOS 15+): 미적 점수 -1~1, 유틸리티 사진(영수증/문서/스크린샷) 여부
"""

from __future__ import annotations

import multiprocessing as mp
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from typing import List, Optional

from .scanner import Cache, Item, _progress

VISION_VERSION = 1


def available() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        import Vision  # noqa: F401
        from Foundation import NSURL  # noqa: F401
        return True
    except ImportError:
        return False


def _num(v) -> Optional[float]:
    try:
        if v is None:
            return None
        if hasattr(v, "floatValue"):
            return float(v.floatValue())
        return float(v)
    except (TypeError, ValueError):
        return None


def analyze_path(path: str) -> dict:
    try:
        import objc
        import Vision
        from Foundation import NSURL
    except ImportError:
        return {}
    out: dict = {}
    try:
        with objc.autorelease_pool():
            url = NSURL.fileURLWithPath_(path)
            handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, {})
            face_req = Vision.VNDetectFaceCaptureQualityRequest.alloc().init()
            reqs = [face_req]
            aest = None
            if hasattr(Vision, "VNCalculateImageAestheticsScoresRequest"):
                aest = Vision.VNCalculateImageAestheticsScoresRequest.alloc().init()
                reqs.append(aest)
            ok, _err = handler.performRequests_error_(reqs, None)
            if not ok:
                return {"error": "vision"}
            faces = list(face_req.results() or [])
            qs = [q for q in (_num(f.faceCaptureQuality()) for f in faces) if q is not None]
            out["faces"] = len(faces)
            # 단체 사진은 '가장 못 나온 얼굴'이 중요하므로 평균과 최솟값을 섞는다
            out["face_q"] = round(0.5 * (sum(qs) / len(qs)) + 0.5 * min(qs), 4) if qs else None
            if aest is not None:
                res = list(aest.results() or [])
                if res:
                    out["aesthetic"] = _num(res[0].overallScore())
                    try:
                        out["utility"] = bool(res[0].isUtility())
                    except Exception:
                        pass
    except Exception as e:
        return {"error": f"vision: {type(e).__name__}"}
    return out


def analyze_items(items: List[Item], workers: Optional[int], cache_path: Optional[str],
                  label: str = "AI 품질 분석") -> None:
    if not items or not available():
        return
    cache = Cache(cache_path, table="vision", version=VISION_VERSION)
    todo = []
    for it in items:
        try:
            st = os.stat(it.path)
        except OSError:
            continue
        c = cache.get(it.path, st.st_size, st.st_mtime_ns)
        if c is not None:
            _apply(it, c)
        else:
            todo.append((it, st.st_size, st.st_mtime_ns))
    if todo:
        t0 = time.time()
        rows = []
        workers = workers or max(1, (os.cpu_count() or 4) // 2)
        paths = [it.path for it, _, _ in todo]
        if len(todo) < 8 or workers == 1:
            results = map(analyze_path, paths)
            pool = None
        else:
            pool = ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn"))
            results = pool.map(analyze_path, paths, chunksize=4)
        try:
            for i, ((it, size, mt), res) in enumerate(zip(todo, results), 1):
                _apply(it, res)
                if res and "error" not in res:
                    rows.append((it.path, size, mt, res))
                _progress(i, len(todo), t0, label)
        finally:
            cache.put_many(rows)
            if pool:
                pool.shutdown()
    cache.close()


def _apply(it: Item, d: dict) -> None:
    if "faces" in d:
        it.faces = int(d["faces"])
    if d.get("face_q") is not None:
        it.face_q = float(d["face_q"])
    if d.get("aesthetic") is not None and it.aesthetic is None:
        it.aesthetic = float(d["aesthetic"])
    if d.get("utility") is not None:
        it.utility = bool(d["utility"])
