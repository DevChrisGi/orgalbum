"""orgalbum 명령줄 인터페이스."""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
import time
from typing import List, Optional

from . import __version__
from .grouping import LEVELS, Thresholds, find_groups
from .plan import (apply_plan, build_plan, human_bytes, load_json, new_run_dir, removal_list, save_json,
                   summarize, undo)
from .scanner import WORK_DIR_NAME, Item, analyze_items, default_cache_path, discover, is_photos_library


def log(msg: str = "") -> None:
    print(msg, flush=True)


def _thresholds(args) -> Thresholds:
    th = dataclasses.replace(LEVELS[args.level])
    if args.time_window is not None:
        th.time_window = None if args.time_window < 0 else float(args.time_window)
    return th


def _settings(args, th: Thresholds) -> dict:
    return {"level": args.level, "exact_only": args.exact_only, "thresholds": dataclasses.asdict(th)}


def _print_summary(plan: dict) -> None:
    s = plan["summary"]
    log(f"  그룹 {s['groups']}개 (완전 중복 {s['exact_groups']}, 유사 {s['similar_groups']})"
        + (f", 의미 없는 사진 후보 {s.get('junk_count', 0)}장" if s.get("junk_count") else ""))
    log(f"  정리 대상 {s['remove_count']}장, {human_bytes(s['remove_bytes'])}")


def _make_report(plan: dict, run_dir: str, args, title: str) -> Optional[str]:
    if args.no_report or not (plan["groups"] or plan.get("junk")):
        return None
    from .report import write_report

    log("리포트/썸네일 생성 중...")
    return write_report(plan, run_dir, workers=args.workers, title=title)


def _cache(args) -> Optional[str]:
    return None if args.no_cache else default_cache_path()


def _build(items: List[Item], args, th: Thresholds, root: str, mode: str) -> dict:
    """그룹핑 + (macOS) AI 품질 분석 + 의미 없는 사진 후보 → 계획."""
    from . import junk as junkmod
    from . import vision_mac

    use_ai = not args.no_ai and vision_mac.available()
    if not args.no_ai and not use_ai and sys.platform == "darwin":
        log("  (AI 품질 분석 생략: pip install pyobjc-framework-Vision 필요)")

    def enrich(its: List[Item]) -> None:
        if use_ai:
            vision_mac.analyze_items(its, args.workers, _cache(args), label="AI 품질 분석(유사 그룹)")

    log("중복/유사 사진 묶는 중")
    groups = find_groups(items, th, exact_only=args.exact_only, enrich=enrich)
    junk = []
    if not args.exact_only and not args.no_junk:
        removed = {id(r) for g in groups for r in g.remove}
        cands = junkmod.find_junk_candidates(items, removed)
        if cands:
            enrich_label = "AI 확인(의미 없는 사진 후보)"
            if use_ai:
                vision_mac.analyze_items(cands, args.workers, _cache(args), label=enrich_label)
            junk = junkmod.confirm_junk(cands)
    plan = build_plan(groups, root, mode, _settings(args, th), junk=junk)
    _print_summary(plan)
    return plan


def _finish(plan: dict, run_dir: str, args, apply_fn, title: str) -> int:
    """계획 저장 → (리포트) → 미리보기 / 자동 실행 / 검토 화면."""
    plan_path = os.path.join(run_dir, "plan.json")
    save_json(plan, plan_path)
    report = _make_report(plan, run_dir, args, title)
    if args.dry_run:
        log("미리보기 모드: 아무것도 지우지 않았습니다.")
        if report:
            log(f"  리포트: {report}")
        log(f"  검토 후 실행: orgalbum review \"{plan_path}\"   (바로 실행: orgalbum apply ...)")
        return 0
    if args.auto:
        if plan.get("junk") and not args.include_junk:
            log(f"  자동 모드: 의미 없는 사진 후보 {len(plan['junk'])}장은 삭제하지 않습니다 (--include-junk 로 포함).")
            plan = summarize(dict(plan, junk=[]))
        apply_fn(plan, log)
        if report:
            log(f"  리포트: {report}")
        return 0
    from .review import run_review

    run_review(plan, run_dir, apply_fn, open_browser=not args.no_browser, log=log)
    return 0


def _folder_apply_fn(run_dir: str, args):
    def fn(plan: dict, lg) -> None:
        apply_plan(plan, run_dir, use_trash=args.trash, with_sidecars=not args.no_sidecars, log=lg)
        if not args.trash:
            lg(f"  격리 폴더: {os.path.join(run_dir, 'removed')}  (확인 후 직접 삭제하세요)")
        lg(f"  되돌리기: orgalbum undo \"{run_dir}\"")
    return fn


def _photos_apply_fn(run_dir: str, args):
    def fn(plan: dict, lg) -> None:
        _photos_apply(plan, args.album, run_dir, args.album_only, lg)
    return fn


def cmd_clean(args) -> int:
    root = os.path.abspath(os.path.expanduser(args.folder))
    if not os.path.isdir(root):
        log(f"폴더가 없습니다: {root}")
        return 2
    if is_photos_library(root):
        log("Photos 라이브러리 번들 내부 파일은 직접 옮기면 라이브러리가 손상됩니다.")
        log("대신 'orgalbum photos' 명령을 사용하세요.")
        return 2
    th = _thresholds(args)
    t0 = time.time()
    log(f"사진 찾는 중: {root}")
    paths = discover(root, include_raw=not args.no_raw)
    log(f"  {len(paths)}개 파일")
    if not paths:
        return 0
    items: List[Item] = [Item(path=p) for p in paths]
    log("사진 분석 중 (처음 한 번만 오래 걸리고, 이후 캐시 사용)")
    analyze_items(items, workers=args.workers, cache_path=_cache(args))
    errors = [i for i in items if i.error]
    if errors:
        log(f"  디코딩 불가 {len(errors)}개 (완전 중복 판별만 적용)")
    plan = _build(items, args, th, root, "folder")
    if not plan["groups"] and not plan["junk"]:
        log("정리할 사진이 없습니다.")
        return 0
    base = os.path.abspath(os.path.expanduser(args.out)) if args.out else os.path.join(root, WORK_DIR_NAME)
    run_dir = new_run_dir(base, "-preview" if args.dry_run else "")
    rc = _finish(plan, run_dir, args, _folder_apply_fn(run_dir, args), f"orgalbum · {os.path.basename(root)}")
    log(f"끝 ({time.time() - t0:.0f}초)")
    return rc


def cmd_apply(args) -> int:
    plan_path = os.path.abspath(os.path.expanduser(args.plan))
    plan = load_json(plan_path)
    run_dir = os.path.dirname(plan_path)
    if plan.get("mode") == "photos":
        return _photos_apply(plan, args.album, run_dir, args.album_only, log)
    if os.path.exists(os.path.join(run_dir, "manifest.json")):
        log("이 계획은 이미 실행되었습니다 (manifest.json 존재).")
        return 1
    _print_summary(plan)
    _folder_apply_fn(run_dir, args)(plan, log)
    return 0


def cmd_review(args) -> int:
    from .review import run_review

    plan_path = os.path.abspath(os.path.expanduser(args.plan))
    plan = load_json(plan_path)
    run_dir = os.path.dirname(plan_path)
    if os.path.exists(os.path.join(run_dir, "manifest.json")) or os.path.exists(
            os.path.join(run_dir, "photos_deleted.json")):
        log("이 계획은 이미 실행되었습니다.")
        return 1
    fn = _photos_apply_fn(run_dir, args) if plan.get("mode") == "photos" else _folder_apply_fn(run_dir, args)
    run_review(plan, run_dir, fn, open_browser=not args.no_browser, log=log)
    return 0


def cmd_undo(args) -> int:
    undo(os.path.abspath(os.path.expanduser(args.target)), log=log)
    return 0


def _photos_apply(plan: dict, album: str, run_dir: str, album_only: bool = False, log=log) -> int:
    from .photos_lib import add_to_album, delete_photos

    uuids = [r["uuid"] for r in removal_list(plan) if r.get("uuid") and not r.get("favorite")]
    if os.path.exists(os.path.join(run_dir, "photos_deleted.json")):
        log("이 계획은 이미 실행되었습니다.")
        return 1
    if not uuids:
        log("삭제할 사진이 없습니다.")
        return 0
    if not album_only:
        log(f"사진 앱에서 {len(uuids)}장 삭제 중...")
        try:
            n = delete_photos(uuids, log=log)
            if n:
                save_json({"deleted": n, "uuids": uuids}, os.path.join(run_dir, "photos_deleted.json"))
                log(f"  삭제됨: {n}장 ('최근 삭제된 항목'에서 30일간 복구 가능)")
                return 0
        except RuntimeError as e:
            log(f"  직접 삭제 불가: {e}")
        log("  대신 정리 대상을 앨범에 모읍니다.")
    log(f"Photos 앨범 '{album}' 에 {len(uuids)}장 추가 중...")
    n = add_to_album(uuids, album, log=log)
    save_json({"album": album, "added": n, "uuids": uuids}, os.path.join(run_dir, "photos_applied.json"))
    log(f"  추가됨: {n}장")
    log("  사진 앱에서 해당 앨범을 열고 ⌘A → ⌘⌫(Command+Delete) 하면 라이브러리에서 삭제됩니다.")
    return 0


def cmd_photos(args) -> int:
    from .photos_lib import load_library_items

    th = _thresholds(args)
    t0 = time.time()
    items = load_library_items(
        os.path.expanduser(args.library) if args.library else None, args.workers, _cache(args), log=log,
    )
    plan = _build(items, args, th, args.library or "(기본 라이브러리)", "photos")
    if not plan["groups"] and not plan["junk"]:
        log("정리할 사진이 없습니다.")
        return 0
    base = os.path.abspath(os.path.expanduser(args.out or "~/Pictures/orgalbum"))
    run_dir = new_run_dir(base, "-photos" + ("-preview" if args.dry_run else ""))
    rc = _finish(plan, run_dir, args, _photos_apply_fn(run_dir, args), "orgalbum · 사진 앱 라이브러리")
    log(f"끝 ({time.time() - t0:.0f}초)")
    return rc


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--level", choices=list(LEVELS), default="normal",
                   help="유사 판정 강도: strict(거의 같은 것만) / normal(기본) / loose(넓게)")
    p.add_argument("--time-window", type=float, default=None, metavar="초",
                   help="유사 사진으로 묶을 최대 촬영 간격(초). 기본 600. -1=제한 없음. "
                        "거의 동일한 사진은 간격과 무관하게 묶임")
    p.add_argument("--exact-only", action="store_true", help="바이트까지 동일한 완전 중복만 정리")
    p.add_argument("--auto", action="store_true", help="검토 화면 없이 바로 정리 (의미 없는 사진 후보는 제외)")
    p.add_argument("--include-junk", action="store_true", help="--auto 에서 의미 없는 사진 후보도 정리")
    p.add_argument("--no-junk", action="store_true", help="의미 없는 사진 찾기 끄기")
    p.add_argument("--no-ai", action="store_true", help="macOS Vision AI 품질 분석 끄기 (더 빠름)")
    p.add_argument("--dry-run", action="store_true", help="계획과 리포트만 만들고 아무것도 지우지 않음")
    p.add_argument("--no-browser", action="store_true", help="검토 화면 주소만 출력 (브라우저 자동 열기 안 함)")
    p.add_argument("--out", metavar="DIR", help="계획/리포트/격리 폴더를 만들 위치")
    p.add_argument("--no-report", action="store_true", help="정적 HTML 리포트 생략")
    p.add_argument("--workers", type=int, default=None, help="병렬 프로세스 수 (기본: CPU 코어 수)")
    p.add_argument("--no-cache", action="store_true", help="분석 캐시 사용 안 함")


def _folder_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument("--trash", action="store_true", help="격리 폴더 대신 macOS 휴지통으로 보냄")
    p.add_argument("--no-raw", action="store_true", help="RAW 파일 제외")
    p.add_argument("--no-sidecars", action="store_true", help=".AAE/.XMP/라이브포토 .MOV 를 함께 옮기지 않음")


def _photos_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument("--album-only", action="store_true", help="(사진 앱) 삭제하지 않고 정리 대상을 앨범에 모으기만")
    p.add_argument("--album", default=None, help="(사진 앱) --album-only 또는 삭제 실패 시 사용할 앨범 이름")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="orgalbum", description="중복/유사/의미 없는 사진 정리")
    ap.add_argument("--version", action="version", version=f"orgalbum {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("clean", help="폴더 정리: 분석 → 검토 화면 → 실행")
    p.add_argument("folder")
    _common(p)
    _folder_opts(p)
    p.set_defaults(func=cmd_clean)

    p = sub.add_parser("scan", help="clean --dry-run 과 같음 (분석과 계획만)")
    p.add_argument("folder")
    _common(p)
    _folder_opts(p)
    p.set_defaults(func=cmd_clean, scan=True)

    p = sub.add_parser("photos", help="사진 앱 라이브러리 정리: 분석 → 검토 화면 → 일괄 삭제(확인창 1회)")
    p.add_argument("--library", help="라이브러리 경로 (기본: 시스템 사진 라이브러리)")
    _common(p)
    _photos_opts(p)
    p.set_defaults(func=cmd_photos)

    p = sub.add_parser("review", help="저장된 plan.json 을 검토 화면에서 확인 후 실행")
    p.add_argument("plan")
    p.add_argument("--no-browser", action="store_true")
    _folder_opts(p)
    _photos_opts(p)
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("apply", help="plan.json 을 검토 없이 바로 실행")
    p.add_argument("plan")
    _folder_opts(p)
    _photos_opts(p)
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("undo", help="폴더 정리 되돌리기 (실행 폴더 또는 manifest.json)")
    p.add_argument("target")
    p.set_defaults(func=cmd_undo)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "scan", False):
        args.dry_run = True
    if hasattr(args, "album") and not args.album:
        from .photos_lib import DEFAULT_ALBUM

        args.album = DEFAULT_ALBUM
    try:
        return args.func(args) or 0
    except KeyboardInterrupt:
        log("\n중단됨")
        return 130


if __name__ == "__main__":
    sys.exit(main())
