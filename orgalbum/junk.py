"""'누가 봐도 의미 없는 사진' 후보 찾기.

실수로 찍힌 사진(주머니 속, 바닥, 렌즈 가림), 아무것도 없는 사진을 노출/디테일 지표로 고른다.
항상 '후보'일 뿐이며, 검토 화면에서 확인한 뒤 지운다 (--auto 모드에서는 --include-junk 일 때만 삭제).
"""

from __future__ import annotations

import os
from typing import List, Tuple

from .scanner import Item

# 스크린샷/그래픽일 가능성이 높은 포맷은 제외
SKIP_EXTS = {".png", ".gif", ".bmp", ".webp"}

DARK_LUMA, DARK_P99 = 20.0, 50.0
BRIGHT_LUMA, BRIGHT_P1 = 235.0, 190.0
UNIFORM_STD = 6.0
BLUR_TILE_MAX, BLUR_FOCUS = 8.0, 6.0


def junk_reasons(it: Item) -> List[str]:
    if it.luma is None or it.favorite or it.screenshot:
        return []
    if os.path.splitext(it.display_name)[1].lower() in SKIP_EXTS:
        return []
    r = []
    if it.luma < DARK_LUMA and (it.p99 or 0) < DARK_P99:
        r.append("거의 검은 화면")
    if it.luma > BRIGHT_LUMA and (it.p1 or 0) > BRIGHT_P1:
        r.append("하얗게 날아감")
    if (it.luma_std or 0) < UNIFORM_STD and not r:
        r.append("단색 화면")
    if not r and it.tile_max < BLUR_TILE_MAX and it.focus < BLUR_FOCUS:
        r.append("디테일 없음 (흔들림·초점 없음·빈 화면)")
    return r


def find_junk_candidates(items: List[Item], exclude: set) -> List[Item]:
    return [it for it in items if id(it) not in exclude and junk_reasons(it)]


def confirm_junk(cands: List[Item]) -> List[Tuple[Item, List[str]]]:
    """Vision 결과로 거부권 행사: 얼굴이 잡힌 사진, 문서/영수증(유틸리티) 사진은 제외."""
    out = []
    for it in cands:
        if (it.faces or 0) > 0:
            continue
        if it.utility:
            continue
        reasons = junk_reasons(it)
        if it.aesthetic is not None and it.aesthetic > 0.3 and "디테일" in reasons[0]:
            continue  # AI 가 괜찮은 사진으로 본 미니멀 사진(하늘 등)
        out.append((it, reasons))
    return out
