"""정리 계획(plan.json) 생성, 실행, 되돌리기."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from .grouping import Group
from .scanner import SIDECAR_EXTS, Item

PLAN_VERSION = 1


def item_to_dict(it: Item, parts: Optional[dict] = None) -> dict:
    d = {
        "path": it.path,
        "name": it.display_name,
        "size": it.size,
        "width": it.width,
        "height": it.height,
        "focus": round(it.focus or it.sharp, 1),
        "exposure": round(it.exposure, 2),
        "taken": datetime.fromtimestamp(it.taken).strftime("%Y-%m-%d %H:%M:%S") if it.taken else None,
    }
    if it.faces is not None:
        d["faces"] = it.faces
    if it.face_q is not None:
        d["face_q"] = round(it.face_q, 3)
    if it.aesthetic is not None:
        d["aesthetic"] = round(it.aesthetic, 3)
    if parts is not None:
        d["score"] = {k: round(v, 3) for k, v in parts.items()}
    if it.uuid:
        d["uuid"] = it.uuid
        d["favorite"] = it.favorite
    return d


def summarize(plan: dict) -> dict:
    groups, junk = plan["groups"], plan.get("junk", [])
    removes = [r for g in groups for r in g["remove"]] + [j["item"] for j in junk]
    plan["summary"] = {
        "groups": len(groups),
        "exact_groups": sum(g["kind"] == "exact" for g in groups),
        "similar_groups": sum(g["kind"] == "similar" for g in groups),
        "junk_count": len(junk),
        "remove_count": len(removes),
        "remove_bytes": sum(r["size"] for r in removes),
    }
    return plan


def build_plan(groups: List[Group], root: str, mode: str, settings: dict,
               junk: Optional[List[Tuple[Item, List[str]]]] = None) -> dict:
    from .grouping import score_breakdown

    out_groups = []
    for g in groups:
        remove = [r for r in g.remove if not r.favorite]  # 즐겨찾기는 절대 지우지 않는다
        if not remove:
            continue
        members = [g.keeper] + remove
        parts = [b["parts"] for b in score_breakdown(members)] if g.kind == "similar" else [None] * len(members)
        out_groups.append(
            {
                "kind": g.kind,
                "distance": g.max_distance,
                "keep": item_to_dict(g.keeper, parts[0]),
                "remove": [item_to_dict(r, p) for r, p in zip(remove, parts[1:])],
            }
        )
    out_groups.sort(key=lambda g: (g["kind"] != "exact", g["keep"]["taken"] or "", g["keep"]["path"]))
    removed = {r["path"] for g in out_groups for r in g["remove"]}
    out_junk = [
        {"item": item_to_dict(it), "reasons": reasons}
        for it, reasons in (junk or [])
        if it.path not in removed and not it.favorite
    ]
    out_junk.sort(key=lambda j: (j["item"]["taken"] or "", j["item"]["path"]))
    return summarize({
        "version": PLAN_VERSION,
        "created": datetime.now().isoformat(timespec="seconds"),
        "mode": mode,
        "root": root,
        "settings": settings,
        "groups": out_groups,
        "junk": out_junk,
    })


def removal_list(plan: dict) -> List[dict]:
    return [r for g in plan["groups"] for r in g["remove"]] + [j["item"] for j in plan.get("junk", [])]


def save_json(obj: dict, path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_json(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1024
    return f"{n:.2f}TB"


def _unique_dest(dst: str) -> str:
    if not os.path.exists(dst):
        return dst
    base, ext = os.path.splitext(dst)
    k = 1
    while os.path.exists(f"{base}__{k}{ext}"):
        k += 1
    return f"{base}__{k}{ext}"


def _sidecars(path: str, keep_paths: set) -> List[str]:
    """같은 폴더/같은 이름의 부속 파일(.AAE, .XMP, 라이브포토 .MOV).
    같은 이름의 사진이 남는 경우(다른 확장자)에는 옮기지 않는다."""
    d = os.path.dirname(path)
    stem = os.path.splitext(os.path.basename(path))[0].lower()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    out = []
    for fn in names:
        s, ext = os.path.splitext(fn)
        full = os.path.join(d, fn)
        if full == path:
            continue
        if s.lower() == stem:
            if full in keep_paths:
                return []  # 같은 이름의 다른 사진(예: RAW+JPEG)이 남으면 부속 파일도 남긴다
            if ext.lower() in SIDECAR_EXTS:
                out.append(full)
    # 아이폰 편집 정보: IMG_1234.AAE 외에 IMG_O1234.AAE 형태도 존재
    return out


def _move_to_trash(paths: List[str]) -> Tuple[List[str], List[str]]:
    """macOS 휴지통으로 이동 (Finder: '되돌려 놓기' 가능). 실패 시 ~/.Trash 로 직접 이동."""
    ok, fail = [], []
    if sys.platform == "darwin":
        for i in range(0, len(paths), 200):
            batch = paths[i:i + 200]
            script = (
                "on run argv\n"
                "  set fl to {}\n"
                "  repeat with p in argv\n"
                "    set end of fl to (POSIX file (p as text))\n"
                "  end repeat\n"
                '  tell application "Finder" to delete fl\n'
                "end run"
            )
            r = subprocess.run(["osascript", "-e", script, *batch], capture_output=True, text=True)
            for p in batch:
                (fail if os.path.exists(p) else ok).append(p)
            if r.returncode != 0 and any(os.path.exists(p) for p in batch):
                sys.stderr.write(f"  Finder 휴지통 이동 실패, 직접 이동 시도: {r.stderr.strip()}\n")
    else:
        fail = list(paths)
    if fail:
        trash = os.path.expanduser("~/.Trash" if sys.platform == "darwin" else "~/.local/share/Trash/files")
        os.makedirs(trash, exist_ok=True)
        rest = []
        for p in fail:
            try:
                shutil.move(p, _unique_dest(os.path.join(trash, os.path.basename(p))))
                ok.append(p)
            except OSError:
                rest.append(p)
        fail = rest
    return ok, fail


def apply_plan(plan: dict, run_dir: str, use_trash: bool = False, with_sidecars: bool = True,
               log=print) -> dict:
    """폴더 모드 실행: 삭제 후보를 run_dir/removed/ 로 옮기거나 휴지통으로 보낸다.
    남길 사진(keep)이 실제로 존재할 때만 나머지를 옮긴다."""
    if plan.get("mode") != "folder":
        raise ValueError("폴더 모드 계획만 apply 할 수 있습니다 (Photos 모드는 'orgalbum photos' 사용)")
    root = plan["root"]
    removed_dir = os.path.join(run_dir, "removed")
    # 최종적으로 남는 사진 (완전 중복의 대표본이 유사 그룹에서 정리될 수 있으므로 차집합)
    remove_paths = {r["path"] for r in removal_list(plan)}
    keep_paths = {g["keep"]["path"] for g in plan["groups"]} - remove_paths
    moves: List[Dict] = []
    skipped: List[Dict] = []
    trash_list: List[Tuple[str, Optional[int]]] = []

    def plan_move(src: str, group_idx: int):
        if use_trash:
            trash_list.append((src, group_idx))
            return
        rel = os.path.relpath(src, root)
        if rel.startswith(".."):
            rel = src.lstrip(os.sep)
        dst = _unique_dest(os.path.join(removed_dir, rel))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.move(src, dst)
        moves.append({"src": src, "dst": dst, "group": group_idx})

    for gi, g in enumerate(plan["groups"]):
        keep = g["keep"]["path"]
        if not os.path.exists(keep):
            skipped.append({"group": gi, "reason": "남길 사진이 없음", "path": keep})
            continue
        for r in g["remove"]:
            src = r["path"]
            if src == keep or src in keep_paths:
                skipped.append({"group": gi, "reason": "남길 사진과 동일 경로", "path": src})
                continue
            if not os.path.exists(src):
                skipped.append({"group": gi, "reason": "이미 없음", "path": src})
                continue
            if os.path.getsize(src) != r.get("size", os.path.getsize(src)):
                skipped.append({"group": gi, "reason": "계획 후 파일이 변경됨", "path": src})
                continue
            side = _sidecars(src, keep_paths) if with_sidecars else []
            try:
                plan_move(src, gi)
                for s in side:
                    if os.path.exists(s):
                        plan_move(s, gi)
            except OSError as e:
                skipped.append({"group": gi, "reason": f"이동 실패: {e}", "path": src})

    for j in plan.get("junk", []):
        src = j["item"]["path"]
        if src in keep_paths or not os.path.exists(src):
            skipped.append({"group": None, "reason": "이미 없음" if not os.path.exists(src) else "남길 사진", "path": src})
            continue
        try:
            plan_move(src, -1)
            for s_ in (_sidecars(src, keep_paths) if with_sidecars else []):
                if os.path.exists(s_):
                    plan_move(s_, -1)
        except OSError as e:
            skipped.append({"group": None, "reason": f"이동 실패: {e}", "path": src})

    trashed: List[str] = []
    if trash_list:
        ok, fail = _move_to_trash([p for p, _ in trash_list])
        trashed = ok
        skipped.extend({"group": None, "reason": "휴지통 이동 실패", "path": p} for p in fail)

    manifest = {
        "version": PLAN_VERSION,
        "created": datetime.now().isoformat(timespec="seconds"),
        "root": root,
        "method": "trash" if use_trash else "move",
        "moves": moves,
        "trashed": trashed,
        "skipped": skipped,
    }
    save_json(manifest, os.path.join(run_dir, "manifest.json"))
    total = len(moves) + len(trashed)
    log(f"  처리 완료: {total}개 파일 {'휴지통으로 이동' if use_trash else '격리 폴더로 이동'}"
        + (f", 건너뜀 {len(skipped)}개" if skipped else ""))
    return manifest


def undo(manifest_path: str, log=print) -> int:
    if os.path.isdir(manifest_path):
        manifest_path = os.path.join(manifest_path, "manifest.json")
    m = load_json(manifest_path)
    restored = 0
    for mv in reversed(m.get("moves", [])):
        src, dst = mv["src"], mv["dst"]
        if not os.path.exists(dst):
            log(f"  없음(건너뜀): {dst}")
            continue
        target = src if not os.path.exists(src) else _unique_dest(src)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.move(dst, target)
        restored += 1
    if m.get("trashed"):
        log(f"  휴지통으로 보낸 {len(m['trashed'])}개는 Finder 휴지통에서 '되돌려 놓기'로 복원하세요.")
    m["undone"] = datetime.now().isoformat(timespec="seconds")
    save_json(m, manifest_path)
    log(f"  복원 완료: {restored}개")
    return restored


def new_run_dir(base: str, suffix: str = "") -> str:
    name = time.strftime("%Y%m%d-%H%M%S") + suffix
    d = os.path.join(base, name)
    os.makedirs(d, exist_ok=True)
    return d
