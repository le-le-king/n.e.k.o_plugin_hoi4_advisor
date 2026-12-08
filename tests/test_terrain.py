# -*- coding: utf-8 -*-
"""离线用例：地形图 + 补给图（terrain.py）——文件解析、铁路瓶颈吞吐、首都州→省、本国过滤、暗省。"""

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


DEFN = "0;0;0;0;land;false;unknown;0\n1;230;81;119;lake;false;lakes;7\n64;0;0;55;land;false;plains;1\n65;0;0;205;land;true;mountain;1\n"
RAIL = "3 2 64 65\n1 3 65 66 67\n"
STATE = '''
state = {
	id = 64
	name = "STATE_64" # Brandenburg
	manpower = 7265029
	history = {
		owner = GER
		victory_points = {
			64 50 # Berlin
		}
		buildings = {
			infrastructure = 4
			arms_factory = 5
			65 = { naval_base = 3 }
		}
	}
	provinces={ 64 65 66 }
	local_supplies=1.0
}
'''
STATE_POL = '''
state = {
	id = 2
	name = "STATE_2"
	history = {
		owner = POL
		victory_points = { 67 5 }
		buildings = { infrastructure = 1 }
	}
	provinces={ 67 68 }
	local_supplies = 0.0
}
'''


def test_parsers():
    T = _load("terrain")
    provs = T.parse_definition(DEFN)
    assert provs[64]["terrain"] == "plains" and provs[65]["coastal"] and provs[1]["type"] == "lake"
    rail = T.parse_railways(RAIL)
    assert rail[64][65] == 3 and rail[65][64] == 3 and rail[66][67] == 1 and rail[67][66] == 1
    st = T.parse_states(STATE)
    assert st["id"] == 64 and st["owner"] == "GER" and st["vp"] == {64: 50} and st["infra"] == 4
    assert st["naval"] == {65: 3} and st["local"] == 1.0 and st["provs"] == [64, 65, 66] and st["factories"] == 5
    caps = T.parse_capitals({"GER - Germany.txt": "capital = 64 # Berlin\n", "POL - Poland.txt": "capital = 2\n"})
    assert caps == {"GER": 64, "POL": 2}
    areas = T.parse_supply_areas({"1-SupplyArea.txt": 'supply_area={\n id=1\n value=12\n states={ 64 2 }\n}'})
    assert areas == {64: 6.0, 2: 6.0}


def _geo():
    T = _load("terrain")
    provs = T.parse_definition(DEFN + "66;0;0;1;land;false;forest;1\n67;0;0;2;land;false;plains;1\n68;0;0;3;land;false;marsh;1\n")
    states = {64: T.parse_states(STATE), 2: T.parse_states(STATE_POL)}
    return T, T.GeoData(provs, T.parse_railways(RAIL + "1 2 66 67\n"), {66}, states,
                        {"GER": 64, "POL": 2}, {})


ADJ = {64: [65], 65: [64, 66], 66: [65, 67], 67: [66]}          # 68 孤悬：任何补给站都够不着


def test_capital_is_state_and_province_is_its_vp():
    T, geo = _geo()
    assert geo.capital_state("GER") == 64
    assert geo.capital_province("GER") == 64          # 州 64 里胜利点最高的省
    assert geo.owned_states("GER") == {64} and geo.owned_states("pol") == {2}


def test_supply_map_bottleneck_owner_and_dark():
    T, geo = _geo()
    sm = geo.supply_map(64, ADJ, "GER")
    hubs = sm["hubs"]
    # 铁路站 66（在本国州 64）：64→65 是 3 级，65→66 是 1 级 → 瓶颈 1 级 → 15
    assert hubs[66]["rail_level"] == 1 and hubs[66]["throughput"] == 15
    # 港口 65（naval_base 3）在本国州 → 8+3×2 = 14
    assert hubs[65]["port"] and hubs[65]["throughput"] == 14
    # 首都 64 自己是 hub：5 + 5 个工厂×0.5 = 7.5
    assert hubs[64]["capital"] and hubs[64]["throughput"] == 7.5
    # 67 在波兰的州 → 不算 GER 的补给站
    assert 67 not in hubs
    # 覆盖含本省：64 的 prov_hub > 0；州补给 = 0.2 + 0.05×50 + 0.3×4 + 1.0 = 4.9
    assert sm["prov_hub"][64] > 0 and abs(sm["prov_state"][64] - 4.9) < 1e-6
    # 68 孤悬在任何补给站范围外，州补给又低 → 暗
    d = geo.describe_supply([67, 68], sm)
    assert 68 in d["dark"] and d["min"] == min(r["total"] for r in d["rows"])


def test_terrain_summary():
    T, geo = _geo()
    s = geo.summarize([64, 65, 66, 67, 68])
    assert s["counts"] == {"平原": 2, "山地": 1, "森林": 1, "沼泽": 1}
    assert set(s["good"]) == {64, 67} and set(s["bad"]) == {65, 68}
    assert round(s["avg_penalty"], 2) == round((0 - 0.5 - 0.15 + 0 - 0.4) / 5, 2)
    t = geo.terrain_of(65)
    assert t["name"] == "山地" and t["width"] == 50 and t["attack_penalty"] == -0.5 and t["coastal"]
