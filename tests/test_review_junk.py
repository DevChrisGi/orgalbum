import json
import os
import threading
import time
import urllib.request

import numpy as np
from PIL import Image, ImageFilter

from orgalbum import cli
from orgalbum.grouping import quality_scores
from orgalbum.junk import confirm_junk, find_junk_candidates
from orgalbum.scanner import Item, analyze_items, discover
from test_orgalbum import save, scene


def _junk_album(root):
    rng = np.random.default_rng(0)
    save(scene(1), str(root / "a/IMG_1.jpg"), "2024:01:01 10:00:00")
    save(Image.fromarray(np.clip(rng.normal(6, 3, (1200, 1600, 3)), 0, 255).astype(np.uint8)),
         str(root / "a/IMG_2.jpg"), "2024:01:01 11:00:00")  # 주머니 속
    save(Image.fromarray(np.clip(rng.normal(250, 2, (1200, 1600, 3)), 0, 255).astype(np.uint8)),
         str(root / "a/IMG_3.jpg"), "2024:01:01 12:00:00")  # 하얗게 날아감
    save(scene(9).filter(ImageFilter.BoxBlur(25)), str(root / "a/IMG_4.jpg"), "2024:01:01 13:00:00")  # 심한 흔들림
    bokeh = scene(2).filter(ImageFilter.GaussianBlur(12))
    bokeh.paste(scene(3).crop((0, 0, 400, 400)), (600, 400))
    save(bokeh, str(root / "a/IMG_5.jpg"), "2024:01:01 14:00:00")  # 배경 흐림 인물사진 → 정상
    night = Image.fromarray((np.asarray(scene(4)) * 0.5).astype(np.uint8))
    save(night, str(root / "a/IMG_6.jpg"), "2024:01:01 15:00:00")  # 어둡지만 정상
    save(Image.new("RGB", (1200, 800), (255, 255, 255)), str(root / "a/screenshot.png"))  # PNG 제외


def test_junk_detection(tmp_path):
    _junk_album(tmp_path)
    items = [Item(path=p) for p in discover(str(tmp_path))]
    analyze_items(items, workers=1)
    junk = {os.path.basename(i.path): r for i, r in confirm_junk(find_junk_candidates(items, set()))}
    assert set(junk) == {"IMG_2.jpg", "IMG_3.jpg", "IMG_4.jpg"}, junk


def test_junk_vision_veto(tmp_path):
    _junk_album(tmp_path)
    items = [Item(path=p) for p in discover(str(tmp_path))]
    analyze_items(items, workers=1)
    for i in items:
        if i.path.endswith("IMG_4.jpg"):
            i.faces = 1  # 얼굴이 잡히면 후보에서 제외
    junk = {os.path.basename(i.path) for i, _ in confirm_junk(find_junk_candidates(items, set()))}
    assert "IMG_4.jpg" not in junk


def test_ranking_prefers_open_eyes_and_subject_focus():
    a = Item(path="/a.jpg", width=4000, height=3000, size=3_000_000, focus=100, face_q=0.3, faces=2)
    b = Item(path="/b.jpg", width=4000, height=3000, size=3_000_000, focus=95, face_q=0.8, faces=2)
    s = quality_scores([a, b])
    assert s[1] > s[0]  # 살짝 덜 선명해도 얼굴(눈 뜸) 품질이 좋은 컷
    c = Item(path="/c.jpg", width=4000, height=3000, size=3_000_000, focus=100, exposure=1.0)
    d = Item(path="/d.jpg", width=4000, height=3000, size=3_000_000, focus=100, exposure=0.3)
    s = quality_scores([c, d])
    assert s[0] > s[1]


def _post(url, token, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Token": token})
    return json.load(urllib.request.urlopen(req))


def test_review_flow(tmp_path, monkeypatch):
    from orgalbum import review

    from test_orgalbum import album as _  # noqa: F401  (fixture 재사용 대신 직접 구성)
    root = tmp_path / "album"
    a = scene(1)
    save(a, str(root / "IMG_1.jpg"), "2024:05:01 10:00:00")
    save(a.filter(ImageFilter.GaussianBlur(3)), str(root / "IMG_2.jpg"), "2024:05:01 10:00:01")
    b = scene(2)
    save(b, str(root / "IMG_3.jpg"), "2024:05:01 11:00:00")
    save(b.resize((800, 600)), str(root / "IMG_4.jpg"), "2024:05:01 11:00:01")
    save(Image.new("RGB", (1600, 1200), (3, 3, 3)), str(root / "IMG_5.jpg"), "2024:05:01 12:00:00")

    captured = {}
    orig = review.run_review

    def fake_run_review(plan, run_dir, apply_fn, open_browser=True, port=0, log=print, timeout=None):
        sess_holder = {}
        orig_init = review.ReviewSession.__init__

        def init(self, *a, **k):
            orig_init(self, *a, **k)
            sess_holder["s"] = self
        monkeypatch.setattr(review.ReviewSession, "__init__", init)

        def client():
            while "s" not in sess_holder or not hasattr(review, "_last_url"):
                time.sleep(0.05)
            s = sess_holder["s"]
            url = review._last_url
            view = json.load(urllib.request.urlopen(url + "api/plan"))
            assert urllib.request.urlopen(url).status == 200
            assert urllib.request.urlopen(url + f"thumb/{view['groups'][0]['members'][0]['id']}").status == 200
            assert len(view["junk"]) == 1
            dec = {"groups": [], "junk": [{"id": j["id"], "remove": False} for j in view["junk"]]}
            for gi, g in enumerate(view["groups"]):
                if gi == 0:  # 첫 그룹: 남김/삭제를 뒤집는다
                    ms = [{"id": m["id"], "state": "remove" if m["state"] == "keep" else "keep"} for m in g["members"]]
                    dec["groups"].append({"skip": False, "primary": ms[1]["id"], "members": ms})
                    captured["flipped"] = [m["path"] for m in g["members"]]
                else:
                    dec["groups"].append({"skip": True, "primary": g["members"][0]["id"],
                                          "members": [{"id": m["id"], "state": m["state"]} for m in g["members"]]})
            # 토큰 없는 요청은 거부
            try:
                _post(url + "api/apply", "bad", dec)
                captured["no_token_ok"] = True
            except urllib.error.HTTPError as e:
                captured["no_token_ok"] = e.code != 403
            _post(url + "api/apply", s.token, dec)
            for _ in range(200):
                st = json.load(urllib.request.urlopen(url + "api/status"))
                if st["state"] == "done":
                    captured["log"] = st["log"]
                    break
                time.sleep(0.05)

        threading.Thread(target=client, daemon=True).start()
        return orig(plan, run_dir, apply_fn, open_browser=False, port=port, log=log, timeout=30)

    orig_print = review.ThreadingHTTPServer.__init__

    def srv_init(self, addr, h):
        orig_print(self, addr, h)
        review._last_url = f"http://127.0.0.1:{self.server_address[1]}/"
    monkeypatch.setattr(review.ThreadingHTTPServer, "__init__", srv_init)
    monkeypatch.setattr(review, "run_review", fake_run_review)

    assert cli.main(["clean", str(root), "--workers", "1", "--no-cache", "--no-browser"]) == 0
    assert captured["no_token_ok"] is False
    kept_before, removed_before = captured["flipped"]
    assert not os.path.exists(kept_before)      # 원래 남길 사진이 삭제로 바뀜
    assert os.path.exists(removed_before)       # 원래 지울 사진이 남김으로 바뀜
    assert os.path.exists(root / "IMG_5.jpg")   # 의미 없는 사진 후보를 '남김' 으로 바꿈
    assert sum(os.path.exists(root / f"IMG_{i}.jpg") for i in (1, 2, 3, 4)) == 3  # 두번째 그룹은 건너뜀
    assert any("처리 완료" in line for line in captured["log"])


def test_auto_excludes_junk_by_default(tmp_path):
    _junk_album(tmp_path)
    cli.main(["clean", str(tmp_path), "--workers", "1", "--no-cache", "--auto", "--no-report"])
    assert (tmp_path / "a/IMG_2.jpg").exists()
    cli.main(["clean", str(tmp_path), "--workers", "1", "--no-cache", "--auto", "--include-junk", "--no-report"])
    assert not (tmp_path / "a/IMG_2.jpg").exists()
    assert (tmp_path / "a/IMG_5.jpg").exists() and (tmp_path / "a/IMG_6.jpg").exists()
