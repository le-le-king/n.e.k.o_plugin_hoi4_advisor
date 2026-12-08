# -*- coding: utf-8 -*-
"""离线用例：薄弱点 + 战役计划 + 包饺子（strategy.py）、存档局势（situation.py）。

地图是一张小网格：
    我方 10 11 12        敌突出部 20 21 22（两肩 20、22，顶点 21）        敌后方 30
    我方 13 14 15
另外一条直线 1(我) - 4(敌,薄) - 7(敌,空) - 9(敌,胜利点)   和   1(我) - 5(敌,厚) - 8(敌,厚)
"""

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


ADJ = {
    1: [4, 5], 4: [1, 7], 5: [1, 8], 7: [4, 9], 9: [7], 8: [5],
    10: [11, 20], 11: [10, 12, 20, 21], 12: [11, 21, 22],
    13: [14, 20], 14: [13, 15, 20, 21], 15: [14, 21, 22],
    20: [10, 11, 13, 14, 21, 30], 21: [11, 12, 14, 15, 20, 22], 22: [12, 15, 21],
    30: [20],
}


def _sit() -> dict:
    S = _load("situation")
    dist = {1: {"德国": 9}, 10: {"德国": 2}, 11: {"德国": 3}, 12: {"德国": 2}, 13: {"德国": 2}, 14: {"德国": 2}, 15: {"德国": 2},
            4: {"波兰": 1}, 5: {"波兰": 8}, 7: {}, 8: {"波兰": 6}, 9: {"波兰": 1},
            20: {"波兰": 1}, 21: {"波兰": 12}, 22: {"波兰": 2}, 30: {"波兰": 3}}
    ctrl = {p: "德国" for p in (1, 10, 11, 12, 13, 14, 15)}
    ctrl.update({p: "波兰" for p in (4, 5, 7, 8, 9, 20, 21, 22, 30)})
    return S.from_live({p: dict(s) for p, s in dist.items() if s}, ctrl, {}, {"德国"}, {"波兰"}, "德国", vp={9: 15}, date_text="1939年9月1日")


def _pic(sit):
    E = _load("enemyfront")
    pic = E.enemy_front(sit["dist"], sit["ctrl"], {}, sit["friend"], ADJ, set(sit["ours"]))
    E.label_sections(pic, namer=lambda p: f"P{p}")
    return pic


def test_from_save_reads_control_divisions_faction_and_wars():
    S = _load("situation")
    root = {
        "player": "GER", "date": "1939.9.1.12",
        "states": {"64": {"owner": "GER"}, "925": {"owner": "POL"}},
        "provinces": {"6521": {"victory_points": 50}, "11034": {"controller": "GER"}},
        "countries": {
            "GER": {"units": {"division": [{"location": 6521}, {"location": 6521}, {"location": 11034}]},
                    "diplomacy": {"active_relations": {"SLO": {"puppet": {"first": "GER", "second": "SLO"}},
                                                       "FRA": {"war_relation": {"x": 1}}}}},
            "POL": {"units": {"division": [{"location": 11034}]}},
        },
        "faction": [{"name": "轴心国", "members": ["GER", "ITA"]}],
    }
    state_provs = {64: [6521, 6520], 925: [11034, 11063]}
    sit = S.from_save("x.hoi4", state_provs, {"GER": "德国", "POL": "波兰", "ITA": "意大利", "SLO": "斯洛伐克", "FRA": "法国"},
                      root=root)
    assert sit["player"] == "德国" and sit["tag"] == "GER"
    assert sit["ctrl"][6521] == "德国" and sit["ctrl"][11034] == "德国" and sit["ctrl"][11063] == "波兰"   # 被占省按 controller
    assert sit["dist"][6521] == {"德国": 2} and sit["dist"][11034] == {"德国": 1, "波兰": 1}
    assert sit["friend"] == {"德国", "意大利", "斯洛伐克"} and sit["enemy"] == {"法国"}
    assert sit["vp"] == {6521: 50} and 6521 in sit["ours"] and sit["total"]["us"] == 3
    assert S.date_cn("1939.8.14.12") == "1939年8月14日"


def test_weak_spot_verdicts_and_axis():
    ST = _load("strategy")
    sit = _sit()
    pic = _pic(sit)
    an = ST.analyze(sit, pic, None, None, ADJ, namer=lambda p: f"P{p}")
    by = {x["prov"]: x for x in an["spots"]}
    # 4：敌 1 / 我 9，一跳内敌军 0，往里 2 格是胜利点 → 主攻候选
    assert by[4]["verdict"] == "主攻候选" and by[4]["objective"]["prov"] == 9 and by[4]["hop1"] == 0
    # 5：敌 8 / 我 9，一跳内敌军 6 → 可打但不是候选（二线厚）
    assert by[5]["verdict"] == "可打"
    # 突出部两肩 20 / 22：敌 1、2，后面是 12 个师的 21 → 一跳内敌军多 → 可打
    assert by[20]["verdict"] in ("可打", "主攻候选") and by[20]["hop1"] == 15     # 旁边 21 的 12 + 后方 30 的 3
    assert by[20]["at_war"] and "敌 1 师，对面我 9 师" in by[20]["why"]
    # 轴线：从 4 走到 9（2 格），阶段一/二切开
    ax = ST.find_axis(sit, None, ADJ, 4)
    assert ax["path"] == [4, 7, 9] and ax["hops"] == 2 and ax["vp"] is True
    # 指定目标也能走到
    assert ST.find_axis(sit, None, ADJ, 4, target=9)["target"] == 9
    assert ST.find_axis(sit, None, ADJ, 1) is None                 # 从我方省出发穿不进敌境


def test_plan_scale_and_pins():
    ST = _load("strategy")
    sit = _sit()
    pic = _pic(sit)
    pl = ST.plan_campaign(sit, pic, None, None, ADJ, 4, namer=lambda p: f"P{p}")
    assert pl["ok"] and pl["type"] == "advance" and pl["phase1"] == [4, 7] and pl["phase2"] == [7, 9]
    assert pl["scale"] == "战役" and pl["show_master"] is True      # 打的是胜利点 → 战役 → 先给主人看
    assert "打的是胜利点" in pl["scale_why"]
    assert pl["committed"] == 9 and pl["second_echelon"] == 3        # 投入 = 主攻格沿边境 2 跳内的我军
    txt = ST.format_plan(pl, lambda p: f"P{p}")
    assert "阶段一：P4 → P7" in txt and "先出图给主人看" in txt
    # 作战命令：一、突击集团 … 二、第二梯队 … 三、风险 … 要主人
    assert pl["order"][0].startswith("一、突击集团：") and "共 9 师" in pl["order"][0] and "从P4突破" in pl["order"][0]
    assert any("、第二梯队：3 师" in x for x in pl["order"]) and pl["order"][-1].startswith("要主人：")
    assert any("、钉住：" in x and "留 7 个师" in x for x in pl["order"])      # P5 段（敌 8）留 80%
    assert "作战计划（参谋部拟）" in txt and pl["country"] == "波兰"
    # 别的国家的段（这里没有）不进计划；未交战的不钉
    assert all(pin["country"] == "波兰" for pin in pl["pins"])
    # 没有胜利点、目标又近的格子 → 战术行动，她自己打
    sit2 = dict(sit, vp={})
    pl2 = ST.plan_campaign(sit2, pic, None, None, ADJ, 4, objective=7, namer=lambda p: f"P{p}")
    # 这张小图上 9 个师已超过我方总兵力的三分之一 → 仍算战役；规模由规则定，不由她定
    assert pl2["scale"] == "战役" and "超过总兵力的三分之一" in pl2["scale_why"]
    sit3 = dict(sit2, total={"us": 60, "them": 20})
    pl3 = ST.plan_campaign(sit3, pic, None, None, ADJ, 4, objective=7, namer=lambda p: f"P{p}")
    assert pl3["scale"] == "战术行动" and pl3["show_master"] is False and "单一方向" in pl3["scale_why"]


def test_salient_and_pocket():
    ST = _load("strategy")
    sit = _sit()
    pic = _pic(sit)
    sal = ST.find_salients(sit, pic, None, ADJ)
    assert len(sal) == 1 and set(sal[0]["provs"]) == {20, 21, 22} and sal[0]["divs"] == 15
    assert sorted(sal[0]["shoulders"]) == [20, 22]
    enc = ST.plan_encirclement(sit, pic, None, ADJ, sal[0])
    assert enc["ok"] and enc["type"] == "encircle" and enc["meet"] == 30
    assert enc["pincer_a"][0] == 20 and enc["pincer_a"][-1] == 30 and enc["pincer_b"][0] == 22
    assert enc["pocket_divs"] == 15 and enc["show_master"] is True and enc["scale"] == "战役"
    txt = ST.format_plan(enc, lambda p: f"P{p}")
    assert "包饺子" in txt and "围住约 15 个敌军师" in txt and "按规矩必须给主人看" in txt
