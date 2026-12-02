"""완전 중복 / 유사 사진 그룹핑과 베스트 컷 선택."""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np

from .scanner import Item


@dataclass
class Thresholds:
    phash: int          # 유사 판정: pHash 해밍 거리 상한
    dhash: int          # 유사 판정: dHash 해밍 거리 상한
    color: float        # 유사 판정: 4x4 색상 평균 차이 상한 (0~1)
    near_phash: int = 3  # 거의 동일(재저장/리사이즈) 판정
    near_dhash: int = 5
    near_color: float = 0.04
    time_window: Optional[float] = 600.0  # 거의 동일이 아닌 유사 사진은 촬영 간격이 이 안이어야 함 (None=무제한)
    aspect: float = 0.12  # 가로세로비 차이 허용치 (log 비율)


LEVELS: Dict[str, Thresholds] = {
    "strict": Thresholds(phash=4, dhash=6, color=0.05),
    "normal": Thresholds(phash=8, dhash=10, color=0.08),
    "loose": Thresholds(phash=12, dhash=14, color=0.11),
}


@dataclass
class Group:
    kind: str            # "exact" | "similar"
    keeper: Item
    remove: List[Item]
    max_distance: int = 0

    @property
    def members(self) -> List[Item]:
        return [self.keeper] + self.remove


_COPY_RE = re.compile(
    r"( copy( \d+)?$| \(\d+\)$|복사본|사본|-\d$|~\d+$|_\d$|^copy of )", re.IGNORECASE
)


def looks_like_copy(it: Item) -> bool:
    stem = os.path.splitext(it.display_name)[0]
    return bool(_COPY_RE.search(stem))


def exact_rank(it: Item):
    """완전 중복 중 남길 파일: 즐겨찾기 > 원본처럼 보이는 이름 > 오래된 파일 > 짧은 경로."""
    return (
        0 if it.favorite else 1,
        1 if looks_like_copy(it) else 0,
        0 if it.taken else 1,
        it.mtime or 0,
        it.path.count(os.sep),
        len(it.path),
        it.path,
    )


def _rel(vals: List[Optional[float]]) -> List[Optional[float]]:
    """그룹 내 상대값 0~1 (최댓값 기준). 값이 없으면 None."""
    present = [v for v in vals if v is not None]
    mx = max(present, default=0) or 1
    return [None if v is None else max(0.0, v) / mx for v in vals]


def _minmax(vals: List[Optional[float]]) -> List[Optional[float]]:
    present = [v for v in vals if v is not None]
    if not present:
        return [None] * len(vals)
    lo, hi = min(present), max(present)
    if hi - lo < 1e-9:
        return [1.0 if v is not None else None for v in vals]
    return [None if v is None else (v - lo) / (hi - lo) for v in vals]


# (이름, 가중치) - 값이 없는 항목은 빼고 나머지 가중치로 정규화
WEIGHTS = {"res": 0.25, "focus": 0.25, "face": 0.25, "aesthetic": 0.15, "exposure": 0.10, "size": 0.05}


def score_breakdown(items: List[Item]) -> List[dict]:
    """그룹 내부 상대 점수 구성요소."""
    n = len(items)
    comp = {
        "res": _rel([float(i.pixels) for i in items]),
        "focus": _rel([i.focus or i.sharp for i in items]),
        "exposure": [i.exposure for i in items],
        "size": _rel([float(i.size) for i in items]),
        "aesthetic": _minmax([i.aesthetic for i in items]),
        "face": [None] * n,
    }
    if any((i.faces or 0) > 0 and i.face_q is not None for i in items):
        # 누군가 얼굴이 잘 나온 컷이 있으면, 얼굴이 안 잡힌 컷(고개 돌림/가림)은 0점
        fq = [(i.face_q if (i.faces or 0) > 0 and i.face_q is not None else 0.0) for i in items]
        comp["face"] = _minmax(fq)
    out = []
    for k in range(n):
        parts = {name: comp[name][k] for name in WEIGHTS if comp[name][k] is not None}
        wsum = sum(WEIGHTS[name] for name in parts) or 1
        out.append({"parts": parts, "base": sum(WEIGHTS[name] * v for name, v in parts.items()) / wsum})
    return out


def quality_scores(items: List[Item]) -> List[float]:
    """베스트 컷 점수: 해상도, 초점(피사체 기준), 얼굴 품질(눈 감음 등), 미적 점수, 노출, 용량."""
    out = []
    for it, b in zip(items, score_breakdown(items)):
        s = b["base"] + (0.02 if it.taken else 0) - (0.05 if looks_like_copy(it) else 0)
        if it.favorite:
            s += 10.0
        out.append(s)
    return out


def _popcount(x: np.ndarray) -> np.ndarray:
    return np.bitwise_count(x)


class _Similarity:
    def __init__(self, items: List[Item], th: Thresholds):
        self.th = th
        n = len(items)
        self.ph = np.array([i.phash for i in items], dtype=np.uint64)
        self.dh = np.array([i.dhash for i in items], dtype=np.uint64)
        self.col = np.frombuffer(b"".join(i.color for i in items), dtype=np.uint8).reshape(n, 48).astype(np.int16)
        self.has_t = np.array([i.taken is not None for i in items])
        self.t = np.array([i.taken if i.taken is not None else 0.0 for i in items], dtype=np.float64)
        ar = [math.log((i.width or 1) / (i.height or 1)) for i in items]
        self.ar = np.array(ar, dtype=np.float64)

    def mask(self, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """rows x cols 쌍에 대해 유사 여부 (broadcast)."""
        th = self.th
        pd = _popcount(self.ph[rows][:, None] ^ self.ph[cols][None, :])
        dd = _popcount(self.dh[rows][:, None] ^ self.dh[cols][None, :])
        m = (pd <= th.phash) & (dd <= th.dhash)
        if not m.any():
            return m
        m &= np.abs(self.ar[rows][:, None] - self.ar[cols][None, :]) <= th.aspect
        if not m.any():
            return m
        ri, ci = np.nonzero(m)
        cd = np.abs(self.col[rows[ri]] - self.col[cols[ci]]).mean(axis=1) / 255.0
        p = pd[ri, ci]
        d = dd[ri, ci]
        ok = cd <= th.color
        near = (p <= th.near_phash) & (d <= th.near_dhash) & (cd <= th.near_color)
        if th.time_window is not None:
            a, b = rows[ri], cols[ci]
            in_window = self.has_t[a] & self.has_t[b] & (np.abs(self.t[a] - self.t[b]) <= th.time_window)
            ok &= near | in_window
        m[ri, ci] = ok
        return m

    def dist(self, a: int, b: int) -> int:
        return int(_popcount(self.ph[a] ^ self.ph[b]))


def _find(parent: List[int], x: int) -> int:
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def find_groups(items: List[Item], th: Thresholds, exact_only: bool = False, chunk: int = 256,
                enrich=None) -> List[Group]:
    """enrich: 유사 후보 사진 목록을 받아 추가 분석(Vision 등)을 채우는 콜백. 베스트 컷 선택 전에 호출."""
    groups: List[Group] = []

    # 1) 완전 중복 (바이트 해시 / Photos fingerprint)
    by_key: Dict[str, List[Item]] = {}
    for it in items:
        if it.key:
            by_key.setdefault(it.key, []).append(it)
    removed_exact = set()
    for members in by_key.values():
        if len(members) < 2:
            continue
        members = sorted(members, key=exact_rank)
        groups.append(Group("exact", members[0], members[1:]))
        removed_exact.update(id(m) for m in members[1:])

    if exact_only:
        return groups

    # 2) 유사 사진 (지각 해시) - 완전 중복 대표본만 대상
    cand = [
        it for it in items
        if id(it) not in removed_exact and it.phash is not None and it.dhash is not None and it.color is not None
    ]
    n = len(cand)
    if n < 2:
        return groups
    sim = _Similarity(cand, th)
    parent = list(range(n))
    all_idx = np.arange(n)
    for start in range(0, n, chunk):
        rows = all_idx[start:start + chunk]
        cols = all_idx[start:]
        m = sim.mask(rows, cols)
        ri, ci = np.nonzero(m)
        for r, c in zip(ri.tolist(), ci.tolist()):
            a, b = int(rows[r]), int(cols[c])
            if a >= b:
                continue
            ra, rb = _find(parent, a), _find(parent, b)
            if ra != rb:
                parent[rb] = ra

    comps: Dict[int, List[int]] = {}
    for i in range(n):
        comps.setdefault(_find(parent, i), []).append(i)

    multi = [idxs for idxs in comps.values() if len(idxs) >= 2]
    if enrich and multi:
        enrich([cand[i] for idxs in multi for i in idxs])
    for idxs in multi:
        # 연쇄 연결(A~B~C 이지만 A≁C) 방지: 베스트 컷을 리더로 하는 리더 클러스터링
        scores = quality_scores([cand[i] for i in idxs])
        order = [idx for _, idx in sorted(zip(scores, idxs), key=lambda x: (-x[0], cand[x[1]].path))]
        clusters: List[List[int]] = []
        for idx in order:
            placed = False
            for cl in clusters:
                if sim.mask(np.array([cl[0]]), np.array([idx]))[0, 0]:
                    cl.append(idx)
                    placed = True
                    break
            if not placed:
                clusters.append([idx])
        for cl in clusters:
            if len(cl) < 2:
                continue
            leader = cl[0]
            groups.append(
                Group(
                    "similar",
                    cand[leader],
                    [cand[i] for i in cl[1:]],
                    max_distance=max(sim.dist(leader, i) for i in cl[1:]),
                )
            )
    return groups
