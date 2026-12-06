# -*- coding: utf-8 -*-
"""离线用例：敌情图（enemyfront.py）——段的划分、逐格敌/我、二线/预备队、变化比对、监控节流与叫她阈值。"""

import importlib
import importlib.util
import sys
import types
from pathlib import Path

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


G, E = "德国", "波兰"


def _grid(rows, cols, ours_rows, dist):
    def P(r, c):
        return r * 10 + c
    adj = {P(r, c): [P(r + 1, c), P(r - 1, c), P(r, c + 1), P(r, c - 1)]
           for r in range(rows) for c in range(cols)}
    ctrl = {P(r, c): (1 if r < ours_rows else 2) for r in range(rows) for c in range(cols)}
    return adj, ctrl, P


def test_sections_rows_and_depth():
    E_ = _load("enemyfront")
    adj, ctrl, P = _grid(5, 5, 2, None)
    dist = {P(1, 1): {G: 6}, P(1, 2): {G: 4}, P(1, 3): {G: 2},
            P(2, 1): {E: 5}, P(2, 2): {E: 7}, P(2, 3): {E: 1}, P(2, 0): {E: 2},
            P(3, 1): {E: 9}, P(3, 2): {E: 3}, P(4, 0): {E: 4}}
    pic = E_.enemy_front(dist, ctrl, {1: G, 2: E}, {G}, adj, ours={P(1, 1), P(1, 2), P(1, 3)})
    E_.label_sections(pic, namer=lambda p: f"省{p}")
    assert len(pic["sections"]) == 1
    s = pic["sections"][0]
    assert s["country"] == E and s["name"].startswith("波兰·")
    assert s["enemy_total"] == 5 + 7 + 1 + 2            # 接壤敌省的师（空省算 0）
    assert s["facing_total"] == 6 + 4 + 2              # 对面我方的师
    assert s["second_line"] == 9 + 3                   # 第 1 格纵深
    assert s["reserve_total"] == 4                     # 第 2 格起
    rows = {r["prov"]: r for r in s["rows"]}
    assert rows[P(2, 2)]["enemy"] == 7 and rows[P(2, 2)]["facing"] == 4
    assert rows[P(2, 4)]["enemy"] == 0                 # 空着的敌省也算接壤


def test_diff_and_alert_threshold():
    E_ = _load("enemyfront")
    adj, ctrl, P = _grid(5, 5, 2, None)
    dist = {P(1, 1): {G: 6}, P(2, 1): {E: 5}, P(2, 2): {E: 7}}
    ours = {P(1, 1)}
    a = E_.enemy_front(dist, ctrl, {1: G, 2: E}, {G}, adj, ours)
    d0 = E_.diff_front(None, a)
    assert d0["changes"] == [] and d0["new_border"] == []      # 第一张不报
    d1 = E_.diff_front(a, a)
    assert d1["changes"] == [] and not E_.alert_worthy(d1, 3)
    dist2 = dict(dist)
    dist2[P(2, 1)] = {E: 6}                                      # +1
    b = E_.enemy_front(dist2, ctrl, {1: G, 2: E}, {G}, adj, ours)
    d2 = E_.diff_front(a, b)
    assert any(c["prov"] == P(2, 1) and c["delta"] == 1 for c in d2["changes"])
    assert not E_.alert_worthy(d2, 3) and E_.alert_worthy(d2, 0)
    assert "+1" in E_.format_change_line(d2, "22:10")
    dist3 = dict(dist2)
    dist3[P(2, 1)] = {E: 9}                                      # +3
    c = E_.enemy_front(dist3, ctrl, {1: G, 2: E}, {G}, adj, ours)
    d3 = E_.diff_front(b, c)
    assert E_.alert_worthy(d3, 3) and d3["section_delta"] == {E: 3}
    ctrl4 = dict(ctrl)
    ctrl4[P(1, 0)] = 2                                           # 我们的 (1,0) 被敌人占了：新接壤
    dist4 = dict(dist3)
    dist4[P(1, 0)] = {E: 2}
    e = E_.enemy_front(dist4, ctrl4, {1: G, 2: E}, {G}, adj, ours)
    d4 = E_.diff_front(c, e)
    assert [r["prov"] for r in d4["new_border"]] == [P(1, 0)] and E_.alert_worthy(d4, 3)


def test_watcher_only_speaks_when_picture_changes():
    E_ = _load("enemyfront")
    adj, ctrl, P = _grid(5, 5, 2, None)
    state = {"dist": {P(1, 1): {G: 6}, P(2, 1): {E: 5}}, "calls": [], "alerts": []}

    def compute():
        pic = E_.enemy_front(state["dist"], ctrl, {1: G, 2: E}, {G}, adj, ours={P(1, 1)})
        E_.label_sections(pic, namer=lambda p: f"省{p}")
        return pic

    w = E_.FrontWatcher(compute=compute,
                        on_change=lambda pic, d, line: state["calls"].append(line),
                        on_alert=lambda pic, d, line: state["alerts"].append(line),
                        interval=60.0, threshold=3, alert_gap=0.0)
    w.check()
    assert state["calls"] == []
    w.check()                                                    # 没变化不重复
    assert state["calls"] == []
    state["dist"] = {P(1, 1): {G: 6}, P(2, 1): {E: 6}}
    w.check()
    assert len(state["calls"]) == 1 and state["alerts"] == []    # +1 只进窗
    state["dist"] = {P(1, 1): {G: 6}, P(2, 1): {E: 9}}
    w.check()
    assert len(state["calls"]) == 2 and len(state["alerts"]) == 1
    st = w.status()
    assert st["threshold"] == 3 and st["sections"] == 1
