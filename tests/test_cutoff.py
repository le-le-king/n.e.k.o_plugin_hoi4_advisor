# -*- coding: utf-8 -*-
"""离线用例：断后路判定（command.cut_off_report）——按地块有没有兵判，不按"这次有没有空"。
4 邻接矩阵：情形一一块地接壤不报 / 情形二走廊会空且两侧有敌报断 / 情形四有第二条路只报空 / 敌省没兵不算。"""

import importlib
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
G, E = "德国", "波兰"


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


def _setup():
    def P(r, c):
        return r * 10 + c
    adj = {P(r, c): [P(r + 1, c), P(r - 1, c), P(r, c + 1), P(r, c - 1)] for r in range(6) for c in range(4)}
    ctrl = {P(r, c): (1 if r <= 3 else 2) for r in range(6) for c in range(4)}
    return adj, ctrl, P


ROWS = [{"dst": 42, "addrs": [1, 2, 3], "origin": {1: 32, 2: 32, 3: 32}}]       # 3 个师从 32 打 42


def _report(C, dist, ctrl, adj):
    return C.cut_off_report(ROWS, dist, ctrl, {1: G, 2: E}, {G}, adj)


def test_single_border_no_warning():
    C = _load("command")
    adj, ctrl, P = _setup()
    dist = {32: {G: 3}, 42: {E: 1}, 22: {G: 2}, 21: {G: 2}, 23: {G: 2}, 12: {G: 2}, 31: {G: 2}, 33: {G: 2}}
    r = _report(C, dist, ctrl, adj)
    assert r["cut_off"] == [] and r["exposed_origins"] == []


def test_empty_corridor_flanked_by_enemy_is_cut_off():
    C = _load("command")
    adj, ctrl, P = _setup()
    ctrl = dict(ctrl)
    ctrl.update({31: 2, 33: 2, 41: 2, 43: 2, 21: 2, 23: 2})
    dist = {32: {G: 3}, 42: {E: 1}, 31: {E: 2}, 33: {E: 2}, 41: {E: 2}, 43: {E: 2}, 22: {G: 2}, 12: {G: 2}}
    r = _report(C, dist, ctrl, adj)
    assert r["exposed_origins"] == [32]
    assert r["cut_off"] and r["cut_off"][0]["dst"] == 42 and r["cut_off"][0]["corridor"] == [32]
    assert sorted(r["cut_off"][0]["via"]) == [31, 33]


def test_second_route_home_means_not_cut_off():
    C = _load("command")
    adj, ctrl, P = _setup()
    ctrl = dict(ctrl)
    ctrl.update({31: 2, 33: 2, 41: 2, 43: 2, 21: 2, 23: 2})
    ctrl[52] = 1                                                   # (5,2) 是我们另一块地
    dist = {32: {G: 3}, 42: {E: 1}, 31: {E: 2}, 33: {E: 2}, 41: {E: 2}, 43: {E: 2}, 22: {G: 2}, 12: {G: 2}, 52: {G: 2}}
    r = _report(C, dist, ctrl, adj)
    assert r["cut_off"] == [] and r["exposed_origins"] == [32]    # 只报 32 会空


def test_enemy_province_without_troops_is_no_threat():
    C = _load("command")
    adj, ctrl, P = _setup()
    ctrl = dict(ctrl)
    ctrl.update({31: 2, 33: 2, 41: 2, 43: 2, 21: 2, 23: 2})
    dist = {32: {G: 3}, 42: {E: 1}, 22: {G: 2}, 12: {G: 2}}       # 两侧敌省都没兵
    r = _report(C, dist, ctrl, adj)
    assert r["exposed_origins"] == [] and r["cut_off"] == []


def test_corridor_with_troops_is_guarded_not_open():
    """走廊省有兵（比如 32 只派了 1 个师出去，还剩 2 个）→ 是「守」，不是「可进」。"""
    C = _load("command")
    adj, ctrl, P = _setup()
    ctrl = dict(ctrl)
    ctrl.update({31: 2, 33: 2, 41: 2, 43: 2, 21: 2, 23: 2})
    dist = {32: {G: 3}, 42: {E: 1}, 31: {E: 2}, 33: {E: 2}, 41: {E: 2}, 43: {E: 2}, 12: {G: 2}}
    rows = [{"dst": 42, "addrs": [1], "origin": {1: 32}}]
    r = C.cut_off_report(rows, dist, ctrl, {1: G, 2: E}, {G}, adj)
    assert r["cut_off"] == [] and r["exposed_origins"] == []
    assert any(g["dst"] == 42 for g in r["guarded"])               # 后路靠守军 32
