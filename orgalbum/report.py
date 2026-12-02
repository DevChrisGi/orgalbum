"""검토용 HTML 리포트 (썸네일 포함). 파일 이동 전에 만들어 둔다."""

from __future__ import annotations

import hashlib
import html
import multiprocessing as mp
import os
from concurrent.futures import ProcessPoolExecutor
from typing import Optional

from . import features
from .plan import human_bytes


def _thumb_job(args):
    src, dst = args
    if os.path.exists(dst):
        return True
    return features.make_thumbnail(src, dst)


def _thumb_name(path: str) -> str:
    return hashlib.sha1(path.encode("utf-8", "surrogatepass")).hexdigest()[:16] + ".jpg"


def write_report(plan: dict, out_dir: str, workers: Optional[int] = None, title: str = "orgalbum 리포트") -> str:
    thumbs_dir = os.path.join(out_dir, "thumbs")
    jobs = []
    for g in plan["groups"]:
        for it in [g["keep"]] + g["remove"]:
            jobs.append((it["path"], os.path.join(thumbs_dir, _thumb_name(it["path"]))))
    for j in plan.get("junk", []):
        jobs.append((j["item"]["path"], os.path.join(thumbs_dir, _thumb_name(j["item"]["path"]))))
    if jobs:
        os.makedirs(thumbs_dir, exist_ok=True)
        if len(jobs) < 16 or workers == 1:
            for j in jobs:
                _thumb_job(j)
        else:
            with ProcessPoolExecutor(
                max_workers=workers or os.cpu_count() or 4,
                mp_context=mp.get_context("spawn"),
                initializer=features.ensure_heif,
            ) as ex:
                list(ex.map(_thumb_job, jobs, chunksize=8))

    s = plan["summary"]
    e = html.escape

    def card(it: dict, keep: bool) -> str:
        meta = f'{it["width"]}×{it["height"]} · {human_bytes(it["size"])} · 초점 {it.get("focus", "")}'
        if it.get("taken"):
            meta += f' · {it["taken"]}'
        cls = "keep" if keep else "rm"
        label = "남김" if keep else "정리"
        return (
            f'<figure class="{cls}"><img loading="lazy" src="thumbs/{_thumb_name(it["path"])}" alt="">'
            f'<figcaption><b>{label}</b> {e(it["name"])}<br><small>{e(meta)}</small>'
            f'<br><small class="p">{e(it["path"])}</small></figcaption></figure>'
        )

    rows = []
    for i, g in enumerate(plan["groups"], 1):
        kind = "완전 중복" if g["kind"] == "exact" else f'유사 (거리 {g["distance"]})'
        rows.append(
            f'<section><h3>#{i} {kind}</h3><div class="row">'
            + card(g["keep"], True)
            + "".join(card(r, False) for r in g["remove"])
            + "</div></section>"
        )

    if plan.get("junk"):
        rows.append(
            '<section><h3>의미 없는 사진 후보</h3><div class="row">'
            + "".join(card(dict(j["item"], name=j["item"]["name"] + " — " + ", ".join(j["reasons"])), False)
                      for j in plan["junk"])
            + "</div></section>"
        )

    doc = f"""<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)}</title>
<style>
body{{font:14px -apple-system,system-ui,sans-serif;margin:16px;background:#fff;color:#111}}
@media (prefers-color-scheme:dark){{body{{background:#1c1c1e;color:#eee}}}}
section{{margin:18px 0;border-top:1px solid #8884;padding-top:6px}}
.row{{display:flex;flex-wrap:wrap;gap:10px}}
figure{{margin:0;width:240px}} img{{width:240px;height:240px;object-fit:contain;background:#8882;border-radius:6px}}
.keep img{{outline:3px solid #2a2}} .rm img{{outline:3px solid #d33;opacity:.85}}
.p{{color:#888;word-break:break-all}}
</style>
<h1>{e(title)}</h1>
<p>그룹 {s["groups"]}개 (완전 중복 {s["exact_groups"]}, 유사 {s["similar_groups"]}) ·
의미 없는 사진 {s.get("junk_count", 0)}장 · 정리 대상 {s["remove_count"]}장 · {human_bytes(s["remove_bytes"])}</p>
<p><small>초록 = 남김, 빨강 = 정리 대상. 경로는 정리 전 위치입니다.</small></p>
{''.join(rows)}
</html>"""
    path = os.path.join(out_dir, "report.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    return path
