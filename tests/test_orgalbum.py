import os
import shutil

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

from orgalbum import cli
from orgalbum.features import analyze_path
from orgalbum.grouping import LEVELS, find_groups
from orgalbum.scanner import Item, analyze_items, discover


def scene(seed, size=(1600, 1200)):
    rng = np.random.default_rng(seed)
    w, h = size
    base = rng.integers(0, 255, (h // 100 + 1, w // 100 + 1, 3), dtype=np.uint8)
    im = Image.fromarray(base).resize(size, Image.BICUBIC)
    d = ImageDraw.Draw(im)
    for _ in range(25):
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        r = int(rng.integers(20, 200))
        c = tuple(int(v) for v in rng.integers(0, 255, 3))
        d.ellipse([x - r, y - r, x + r, y + r], fill=c)
    return im


def save(im, path, when=None, **kw):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    exif = Image.Exif()
    if when:
        exif.get_ifd(0x8769)[36867] = when
    if path.lower().endswith((".jpg", ".jpeg")):
        im.save(path, "JPEG", quality=kw.get("quality", 92), exif=exif)
    else:
        im.save(path)


@pytest.fixture
def album(tmp_path):
    root = tmp_path / "album"
    a = scene(1)
    save(a, str(root / "trip/IMG_0001.jpg"), "2024:05:01 10:00:00")
    os.makedirs(root / "backup")
    shutil.copy2(root / "trip/IMG_0001.jpg", root / "backup/IMG_0001 (1).jpg")
    # 리사이즈 + 재압축 (거의 동일, 촬영시각 없음)
    save(a.resize((800, 600), Image.LANCZOS), str(root / "kakao/received.jpg"), quality=70)
    # 연사: 같은 장면 살짝 흔들림(블러) + 1초 뒤
    b = scene(2)
    save(b, str(root / "trip/IMG_0002.jpg"), "2024:05:01 10:05:00")
    save(b.filter(ImageFilter.GaussianBlur(3)), str(root / "trip/IMG_0003.jpg"), "2024:05:01 10:05:01")
    (root / "trip/IMG_0003.MOV").write_bytes(b"live photo video")
    (root / "trip/IMG_0003.AAE").write_bytes(b"edits")
    # 전혀 다른 사진들
    save(scene(3), str(root / "trip/IMG_0004.jpg"), "2024:05:01 10:06:00")
    save(scene(4), str(root / "trip/IMG_0005.png"))
    # 비슷하지만 다른 순간(물체 추가) + 촬영시각 정보 없음 → 시간창 규칙상 묶이면 안 됨
    c = scene(5)
    save(c, str(root / "misc/a.jpg"))
    c2 = c.copy()
    ImageDraw.Draw(c2).ellipse([700, 500, 900, 700], fill=(250, 20, 20))
    save(c2, str(root / "misc/b.jpg"))
    # 같은 장면 살짝 구도 변경, 촬영 20초 간격 → 유사로 묶여야 함
    d = scene(6)
    save(d, str(root / "trip/IMG_0010.jpg"), "2024:05:01 11:00:00")
    save(d.crop((30, 20, 1600, 1200)).resize((1400, 1050)), str(root / "trip/IMG_0011.jpg"), "2024:05:01 11:00:20")
    return root


def test_features_roundtrip(album):
    f = analyze_path(str(album / "trip/IMG_0001.jpg"))
    assert f["width"] == 1600 and f["height"] == 1200
    assert len(f["phash"]) == 16 and f["taken"] is not None


def test_grouping(album):
    items = [Item(path=p) for p in discover(str(album))]
    analyze_items(items, workers=1)
    groups = find_groups(items, LEVELS["normal"])
    removed = sorted(os.path.relpath(r.path, album) for g in groups for r in g.remove)
    assert len(removed) == len(set(removed))
    assert "backup/IMG_0001 (1).jpg" in removed
    assert "kakao/received.jpg" in removed      # 저해상도 재압축본 정리
    assert "trip/IMG_0003.jpg" in removed       # 흔들린 연사 정리
    assert "trip/IMG_0002.jpg" not in removed   # 선명한 컷은 남김
    assert "trip/IMG_0001.jpg" not in removed
    assert not any(r.startswith("misc/") for r in removed)  # 시간정보 없는 비동일 사진은 보호
    assert "trip/IMG_0004.jpg" not in removed and "trip/IMG_0005.png" not in removed
    assert "trip/IMG_0011.jpg" in removed and "trip/IMG_0010.jpg" not in removed
    assert len(removed) == 4


def test_time_window_unlimited_groups_misc(album):
    items = [Item(path=p) for p in discover(str(album))]
    analyze_items(items, workers=1)
    th = LEVELS["normal"]
    import dataclasses
    th = dataclasses.replace(th, time_window=None)
    removed = [os.path.relpath(r.path, album) for g in find_groups(items, th) for r in g.remove]
    assert len([r for r in removed if r.startswith("misc/")]) == 1


def test_clean_and_undo(album, tmp_path):
    before = sorted(str(p.relative_to(album)) for p in album.rglob("*") if p.is_file())
    rc = cli.main(["clean", str(album), "--workers", "1", "--no-cache", "--auto"])
    assert rc == 0
    after = sorted(str(p.relative_to(album)) for p in album.rglob("*") if p.is_file() and "_orgalbum" not in p.parts)
    assert "trip/IMG_0003.jpg" not in after
    assert "trip/IMG_0003.MOV" not in after and "trip/IMG_0003.AAE" not in after  # 부속 파일 동반 이동
    assert "trip/IMG_0001.jpg" in after and "trip/IMG_0002.jpg" in after
    run_dirs = list((album / "_orgalbum").iterdir())
    assert len(run_dirs) == 1
    assert (run_dirs[0] / "report.html").exists()
    assert (run_dirs[0] / "removed/trip/IMG_0003.jpg").exists()

    # 재실행해도 작업 폴더는 스캔하지 않음 → 추가 정리 없음
    assert cli.main(["scan", str(album), "--workers", "1", "--no-cache"]) == 0

    cli.main(["undo", str(run_dirs[0])])
    restored = sorted(str(p.relative_to(album)) for p in album.rglob("*") if p.is_file() and "_orgalbum" not in p.parts)
    assert restored == before


def test_dry_run_then_apply(album):
    cli.main(["scan", str(album), "--workers", "1", "--no-cache", "--no-report"])
    run = next((album / "_orgalbum").iterdir())
    assert (album / "trip/IMG_0003.jpg").exists()
    cli.main(["apply", str(run / "plan.json")])
    assert not (album / "trip/IMG_0003.jpg").exists()
    assert cli.main(["apply", str(run / "plan.json")]) == 1  # 중복 실행 방지


def test_exact_only(album):
    cli.main(["clean", str(album), "--workers", "1", "--no-cache", "--exact-only", "--no-report", "--auto"])
    assert not (album / "backup/IMG_0001 (1).jpg").exists()
    assert (album / "kakao/received.jpg").exists()
    assert (album / "trip/IMG_0003.jpg").exists()


def test_heic(tmp_path):
    pillow_heif = pytest.importorskip("pillow_heif")
    pillow_heif.register_heif_opener()
    im = scene(7, (800, 600))
    p1, p2 = tmp_path / "a.heic", tmp_path / "b.jpg"
    im.save(p1, quality=90)
    im.save(p2, quality=90)
    items = [Item(path=str(p1)), Item(path=str(p2))]
    analyze_items(items, workers=1)
    assert all(i.phash is not None for i in items)
    assert len(find_groups(items, LEVELS["normal"])) == 1


def test_parallel_and_cache(album, tmp_path):
    cache = str(tmp_path / "c.sqlite")
    items = [Item(path=p) for p in discover(str(album))]
    analyze_items(items, workers=2, cache_path=cache)
    items2 = [Item(path=p) for p in discover(str(album))]
    analyze_items(items2, workers=2, cache_path=cache)
    assert [i.phash for i in items] == [i.phash for i in items2]
