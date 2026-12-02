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
from .plan import apply_plan, build_plan, human_bytes, load_json, new_run_dir, save_json, undo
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
    log(f"  그룹 {s['groups']}개 (완전 중복 {s['exact_groups']}, 유사 {s['similar_groups']})")
    log(f"  정리 대상 {s['remove_count']}장, {human_bytes(s['remove_bytes'])}")


def _make_report(plan: dict, run_dir: str, args, title: str) -> Optional[str]:
    if args.no_report or not plan["groups"]:
        return None
    from .report import write_report

    log("리포트 생성 중...")
    return write_report(plan, run_dir, workers=args.workers, title=title)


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
    log(f"[1/4] 사진 찾는 중: {root}")
    paths = discover(root, include_raw=not args.no_raw)
    log(f"  {len(paths)}개 파일")
    if not paths:
        return 0
    items: List[Item] = [Item(path=p) for p in paths]
    log("[2/4] 사진 분석 중 (처음 한 번만 오래 걸리고, 이후 캐시 사용)")
    analyze_items(items, workers=args.workers, cache_path=None if args.no_cache else default_cache_path())
    errors = [i for i in items if i.error]
    if errors:
        log(f"  디코딩 불가 {len(errors)}개 (완전 중복 판별만 적용)")
    log("[3/4] 중복/유사 사진 묶는 중")
    groups = find_groups(items, th, exact_only=args.exact_only)
    plan = build_plan(groups, root, "folder", _settings(args, th))
    _print_summary(plan)
    if not plan["groups"]:
        log("정리할 사진이 없습니다.")
        return 0

    base = os.path.abspath(os.path.expanduser(args.out)) if args.out else os.path.join(root, WORK_DIR_NAME)
    run_dir = new_run_dir(base, "-preview" if args.dry_run else "")
    plan_path = os.path.join(run_dir, "plan.json")
    save_json(plan, plan_path)
    report = _make_report(plan, run_dir, args, f"orgalbum · {os.path.basename(root)}")

    if args.dry_run:
        log("[4/4] 미리보기 모드: 파일은 옮기지 않았습니다.")
        log(f"  계획: {plan_path}")
        if report:
            log(f"  리포트: {report}")
        log(f"  실행하려면: orgalbum apply \"{plan_path}\"")
        return 0

    log("[4/4] 정리 실행 중")
    apply_plan(plan, run_dir, use_trash=args.trash, with_sidecars=not args.no_sidecars, log=log)
    log(f"완료 ({time.time() - t0:.0f}초)")
    if not args.trash:
        log(f"  격리 폴더: {os.path.join(run_dir, 'removed')}  (확인 후 직접 삭제하세요)")
    if report:
        log(f"  리포트: {report}")
    log(f"  되돌리기: orgalbum undo \"{run_dir}\"")
    return 0


def cmd_apply(args) -> int:
    plan_path = os.path.abspath(os.path.expanduser(args.plan))
    plan = load_json(plan_path)
    run_dir = os.path.dirname(plan_path)
    if plan.get("mode") == "photos":
        return _photos_apply(plan, args.album, run_dir, args.album_only)
    if os.path.exists(os.path.join(run_dir, "manifest.json")):
        log("이 계획은 이미 실행되었습니다 (manifest.json 존재).")
        return 1
    _print_summary(plan)
    apply_plan(plan, run_dir, use_trash=args.trash, with_sidecars=not args.no_sidecars, log=log)
    if not args.trash:
        log(f"  격리 폴더: {os.path.join(run_dir, 'removed')}")
    log(f"  되돌리기: orgalbum undo \"{run_dir}\"")
    return 0


def cmd_undo(args) -> int:
    undo(os.path.abspath(os.path.expanduser(args.target)), log=log)
    return 0


def _photos_apply(plan: dict, album: str, run_dir: str, album_only: bool = False) -> int:
    from .photos_lib import add_to_album, delete_photos

    uuids = [r["uuid"] for g in plan["groups"] for r in g["remove"] if r.get("uuid") and not r.get("favorite")]
    if os.path.exists(os.path.join(run_dir, "photos_deleted.json")):
        log("이 계획은 이미 실행되었습니다.")
        return 1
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
    log("  (삭제 항목은 '최근 삭제된 항목'에 30일간 보관됩니다)")
    return 0


def cmd_photos(args) -> int:
    from .photos_lib import load_library_items

    th = _thresholds(args)
    t0 = time.time()
    items = load_library_items(
        os.path.expanduser(args.library) if args.library else None,
        args.workers,
        None if args.no_cache else default_cache_path(),
        log=log,
    )
    log("중복/유사 사진 묶는 중")
    groups = find_groups(items, th, exact_only=args.exact_only)
    plan = build_plan(groups, args.library or "(기본 라이브러리)", "photos", _settings(args, th))
    _print_summary(plan)
    if not plan["groups"]:
        log("정리할 사진이 없습니다.")
        return 0
    base = os.path.abspath(os.path.expanduser(args.out or "~/Pictures/orgalbum"))
    run_dir = new_run_dir(base, "-photos" + ("-preview" if args.dry_run else ""))
    plan_path = os.path.join(run_dir, "plan.json")
    save_json(plan, plan_path)
    report = _make_report(plan, run_dir, args, "orgalbum · Photos 라이브러리")
    if report:
        log(f"  리포트: {report}")
    if args.dry_run:
        log(f"미리보기 모드. 실행하려면: orgalbum apply \"{plan_path}\"")
        return 0
    rc = _photos_apply(plan, args.album, run_dir, args.album_only)
    log(f"완료 ({time.time() - t0:.0f}초)")
    return rc


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--level", choices=list(LEVELS), default="normal",
                   help="유사 판정 강도: strict(거의 같은 것만) / normal(기본) / loose(넓게)")
    p.add_argument("--time-window", type=float, default=None, metavar="초",
                   help="유사 사진으로 묶을 최대 촬영 간격(초). 기본 600. -1=제한 없음. "
                        "거의 동일한 사진은 간격과 무관하게 묶임")
    p.add_argument("--exact-only", action="store_true", help="바이트까지 동일한 완전 중복만 정리")
    p.add_argument("--dry-run", action="store_true", help="계획과 리포트만 만들고 실제로 옮기지 않음")
    p.add_argument("--out", metavar="DIR", help="계획/리포트/격리 폴더를 만들 위치")
    p.add_argument("--no-report", action="store_true", help="HTML 리포트 생략 (더 빠름)")
    p.add_argument("--workers", type=int, default=None, help="병렬 프로세스 수 (기본: CPU 코어 수)")
    p.add_argument("--no-cache", action="store_true", help="분석 캐시 사용 안 함")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="orgalbum", description="중복/유사 사진 자동 정리")
    ap.add_argument("--version", action="version", version=f"orgalbum {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("clean", help="폴더의 중복/유사 사진을 찾아 자동 정리")
    p.add_argument("folder")
    _common(p)
    p.add_argument("--trash", action="store_true", help="격리 폴더 대신 macOS 휴지통으로 보냄")
    p.add_argument("--no-raw", action="store_true", help="RAW 파일 제외")
    p.add_argument("--no-sidecars", action="store_true", help=".AAE/.XMP/라이브포토 .MOV 를 함께 옮기지 않음")
    p.set_defaults(func=cmd_clean)

    p = sub.add_parser("scan", help="clean --dry-run 과 같음 (미리보기)")
    p.add_argument("folder")
    _common(p)
    p.add_argument("--no-raw", action="store_true")
    p.set_defaults(func=cmd_clean, scan=True, trash=False, no_sidecars=False)

    p = sub.add_parser("apply", help="미리보기로 만든 plan.json 실행")
    p.add_argument("plan")
    p.add_argument("--trash", action="store_true")
    p.add_argument("--no-sidecars", action="store_true")
    p.add_argument("--album", default=None, help="(Photos 모드) 앨범 이름")
    p.add_argument("--album-only", action="store_true", help="(Photos 모드) 삭제 대신 앨범에 모으기만")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("undo", help="정리 되돌리기 (실행 폴더 또는 manifest.json)")
    p.add_argument("target")
    p.set_defaults(func=cmd_undo)

    p = sub.add_parser("photos", help="macOS 사진 앱 라이브러리 정리 (일괄 삭제, 확인창 1회)")
    p.add_argument("--library", help="라이브러리 경로 (기본: 시스템 사진 라이브러리)")
    p.add_argument("--album-only", action="store_true", help="삭제하지 않고 정리 대상을 앨범에 모으기만")
    p.add_argument("--album", default=None, help="--album-only 또는 삭제 실패 시 사용할 앨범 이름")
    _common(p)
    p.set_defaults(func=cmd_photos)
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
