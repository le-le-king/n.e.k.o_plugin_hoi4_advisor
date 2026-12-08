# -*- coding: utf-8 -*-
"""离线用例：战争形势图渲染（warmap.py）。需要 numpy/Pillow（宿主自带）；没有就跳过。"""

import importlib
import importlib.util
import sys
import types
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("PIL")

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    pkg_name = "hoi4_advisor"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(ROOT)]
        sys.modules[pkg_name] = pkg
    full = f"{pkg_name}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, ROOT / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


def _base() -> "object":
    W = importlib.import_module("hoi4_advisor.warmap")
    # 48×27 的假省图：1..3 我方（左三列），4..6 敌方（右三列），中间 7 是接壤省
    ids = np.zeros((27, 48), dtype=np.int32)
    for y in range(27):
        for x in range(48):
            if x < 16:
                ids[y, x] = 1 + (y // 9)
            elif x < 32:
                ids[y, x] = 7
            else:
                ids[y, x] = 4 + (y // 9)
    cent = {int(p): (float(x), float(y)) for p in np.unique(ids) if p > 0
            for x, y in [np.argwhere(ids == p).mean(axis=0)[::-1]]}
    land = ids > 0
    return W, W.BaseMap(ids, 0, 0, 1.0, cent, land)


def test_render_advance_map(tmp_path):
    W, base = _base()
    sit = {"ctrl": {1: "德国", 2: "德国", 3: "德国", 4: "波兰", 5: "波兰", 6: "波兰", 7: "波兰"},
           "friend": {"德国"}, "enemy": {"波兰"}, "player": "德国", "dist": {}}
    pic = {"sections": [{"name": "波兰·P7段", "country": "波兰", "rows": [{"prov": 7, "name": "P7", "country": "波兰", "enemy": 2, "facing": 5}],
                         "enemy_total": 2, "facing_total": 5, "second_line": 0, "reserve_total": 4}]}
    plan = {"ok": True, "type": "advance", "scale": "战役", "show_master": True, "main_effort": 7,
            "axis": {"target": 5, "path": [7, 5], "hops": 1, "value": 15, "vp": True, "is_hub": False},
            "phase1": [7], "phase2": [7, 5], "committed": 5, "second_echelon": 2, "pins": [], "risks": {"dark": [], "bad_terrain": [], "exposed": []}}
    out = tmp_path / "plan.png"
    info = W.render(sit, base, plan, pic, None, None, title="德波战争形势图 · 1939年9月1日 · 参谋部拟",
                    subtitle="战役 · 先给主人看", footnote="数据：测试", out_path=out, focus=[1, 4, 5, 7], width=800)
    assert out.exists() and info["width"] == 800 + 430 + 430 and info["height"] >= 400     # 地图 800 + 右侧面板 430
    panel = arr[:, 800:]
    assert int((np.abs(panel - np.array((246, 242, 232))).max(axis=2) <= 2).sum()) > 1000   # 面板纸色
    assert int((np.abs(panel - np.array((40, 36, 32))).max(axis=2) <= 30).sum()) > 200        # 面板里有字
    from PIL import Image
    arr = np.asarray(Image.open(out).convert("RGB")).astype(int)

    def cnt(c, tol=8):
        return int((np.abs(arr - np.array(c)).max(axis=2) <= tol).sum())
    assert cnt(W.OURS) > 1000 and cnt(W.ENEMY) > 1000            # 两边都上色了
    assert cnt(W.FRONT) > 50                                      # 前线
    assert cnt(W.ARROW) > 50 or cnt((28, 56, 110), 30) > 50      # 箭头/虚线箭头
    assert cnt((252, 249, 240)) > 2000                            # 标题框 + 图例的纸色
    assert cnt((190, 60, 60)) > 10                                # 敌军菱形


def test_render_encircle_map(tmp_path):
    W, base = _base()
    sit = {"ctrl": {1: "德国", 2: "波兰", 3: "德国", 4: "德国", 5: "波兰", 6: "德国", 7: "德国"},
           "friend": {"德国"}, "enemy": {"波兰"}, "player": "德国", "dist": {}}
    plan = {"ok": True, "type": "encircle", "meet": 5, "meet_hops": [1, 1], "pincer_a": [2, 5], "pincer_b": [6, 5],
            "pocket_divs": 9, "pocket_provs": [2, 5], "phase1": [[2, 5], [6, 5]], "phase2": [5]}
    out = tmp_path / "enc.png"
    info = W.render(sit, base, plan, None, None, None, title="合围计划", subtitle="包饺子", out_path=out, focus=[2, 5, 6], width=800)
    assert out.exists() and info["width"] == 800 + 430
    from PIL import Image
    arr = np.asarray(Image.open(out).convert("RGB")).astype(int)
    assert int((np.abs(arr - np.array((170, 30, 30))).max(axis=2) <= 8).sum()) > 10      # 捏口圈
    assert int((np.abs(arr - np.array(W.ARROW)).max(axis=2) <= 8).sum()) > 50           # 两钳


def test_palette_lookup(tmp_path):
    W = importlib.import_module("hoi4_advisor.warmap")
    d = tmp_path / "definition.csv"
    d.write_text("0;0;0;0;land;false;unknown;0\n1;230;81;119;lake;false;lakes;7\n64;0;0;55;land;false;plains;1\n", encoding="utf-8")
    keys, ids = W._palette(d)
    assert int(ids[np.searchsorted(keys, (230 << 16) | (81 << 8) | 119)]) == 1
    assert int(ids[np.searchsorted(keys, 55)]) == 64
