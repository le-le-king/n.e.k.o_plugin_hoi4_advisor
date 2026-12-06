# -*- coding: utf-8 -*-
"""离线用例：全线进攻的分配表（command.plan_attack）——接邻的压上去、纵深的往目标开、每省留 1。
东普鲁士式的布局：两个接邻省各 3 师、内地两省各 10 师、一个只有 1 师的省。"""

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


def _unit(prov, i):
    return {"prov": prov, "addr": 1000 + prov * 100 + i, "uid": 100 + prov * 10 + i}


def _layout():
    by_prov = {10: [_unit(10, i) for i in range(3)], 11: [_unit(11, i) for i in range(3)],
               12: [_unit(12, i) for i in range(10)], 13: [_unit(13, i) for i in range(10)],
               14: [_unit(14, 0)]}
    adj = {10: [20, 11, 12], 11: [21, 10, 13], 12: [10, 13, 14], 13: [11, 12], 14: [12],
           20: [10, 21], 21: [11, 20]}
    usable = [{"prov": 20, "from": [10], "who": {"波兰": 4}, "enemy": True, "ally": False},
              {"prov": 21, "from": [11], "who": {"波兰": 3}, "enemy": True, "ally": False}]
    return by_prov, adj, usable


def test_adjacent_attack_keeps_one_defender_each():
    C = _load("command")
    by_prov, adj, usable = _layout()
    pg = C.plan_attack(usable, by_prov, adj, None)            # 没版图：不做纵深
    assert [(r["dst"], len(r["addrs"])) for r in pg["rows"]] == [(20, 3), (21, 3)]      # 全上，不留守家
    assert pg["depth_rows"] == [] and len(pg["used"]) == 6
    assert pg["all_targets"] == [20, 21] and pg["left_over"] == 0


def test_depth_units_move_toward_nearest_target():
    C = _load("command")
    by_prov, adj, usable = _layout()
    friendly = {10, 11, 12, 13, 14}
    pg = C.plan_attack(usable, by_prov, adj, lambda p: p in friendly)
    per_origin: dict[int, int] = {}
    hops: dict[int, int] = {}
    for r in pg["depth_rows"]:
        for a, o in r["origin"].items():
            per_origin[o] = per_origin.get(o, 0) + 1
            hops[o] = r["unit_hops"][int(a)]
    assert per_origin == {12: 10, 13: 10, 14: 1}         # 全上：10 个师全派，只有 1 个的也派
    assert hops[12] == 2 and hops[14] == 3                # 借道我方省过去
    assert len(pg["used"]) == 27 and len(pg["used_uids"]) == 27   # 一个师只接一道令（3+3+10+10+1）
    assert sum(p["units"] for p in pg["depth_plan"]) == 21


def test_depth_does_not_path_through_enemy():
    C = _load("command")
    by_prov, _adj, usable = _layout()
    # 12/13/14 和 10/11 之间被敌人隔开（互不邻接）：纵深的师绕不到，就一个都不动
    adj = {10: [20, 11], 11: [21, 10], 12: [13, 14], 13: [12], 14: [12], 20: [10, 21], 21: [11, 20]}
    pg = C.plan_attack(usable, by_prov, adj, lambda p: p in {10, 11})
    origins = {o for r in pg["depth_rows"] for o in r["origin"].values()}
    assert origins == set() and len(pg["used"]) == 6


def test_max_targets_cap_and_left_over():
    C = _load("command")
    by_prov = {10: [_unit(10, i) for i in range(25)]}         # 一个省 25 个师，全上够派 12 格
    adj = {10: list(range(20, 32)), 11: []}
    usable = [{"prov": 20 + i, "from": [10], "who": {"波兰": 1}, "enemy": True, "ally": False}
              for i in range(12)]
    pg = C.plan_attack(usable, by_prov, adj, None, max_targets=10)
    assert len(pg["rows"]) == 10 and pg["left_over"] == 2 and len(pg["all_targets"]) == 12
    assert len(pg["used"]) == 25                                   # 全上：25 个全派出去


def test_round_robin_does_not_starve_neighbouring_targets():
    """一个省 29 个师挨着 3 格、旁边省 4 个师挨着其中 1 格：轮流分，哪一格都不能先被塞满
    （12-06 真机：第一格拿走 28 个，旁边两格一个没有，于是「一个地点啃了很久」）。"""
    C = _load("command")
    by_prov = {10: [_unit(10, i) for i in range(29)], 11: [_unit(11, i) for i in range(4)]}
    adj = {10: [20, 21, 22, 11], 11: [22, 10], 20: [10], 21: [10], 22: [10, 11]}
    usable = [{"prov": 20, "from": [10], "who": {"波兰": 2}, "enemy": True, "ally": False},
              {"prov": 21, "from": [10], "who": {"波兰": 2}, "enemy": True, "ally": False},
              {"prov": 22, "from": [10, 11], "who": {"波兰": 2}, "enemy": True, "ally": False}]
    pg = C.plan_attack(usable, by_prov, adj, None)
    got = {p["prov"]: p["units"] for p in pg["plan"]}
    assert set(got) == {20, 21, 22}
    assert abs(got[20] - got[21]) <= 1 and got[22] >= got[20] and sum(got.values()) == 33   # 29 轮着分给三格；11 省的 4 个只能去 22
