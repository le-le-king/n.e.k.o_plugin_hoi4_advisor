"""地形图 + 补给图（0.17.10）：从游戏的静态文件算出来，给她的工具和敌情图用。

用户 12-08 的话：
> 那你倒是给她地形图啊，你有做地形解析功能吗，补给图有吗？你既然选择给她手册里加地形功能，为什么不给本体加

地形：`map/definition.csv` 第 7 列就是每省的地形（plains/forest/…），第 5 列是陆地/海洋/湖。
     宽度、攻方惩罚这些数字来自 wiki（Terrain 页，1.16/1.19 表），写在 TERRAIN 里。
补给：静态估计——`map/supply_nodes.txt` 补给站、`map/railways.txt` 铁路（等级 + 路径）、
     `history/states/*.txt` 的基建/胜利点/local_supplies/海军基地、`history/countries/*.txt` 的首都。
     铁路吞吐 = 到首都路径上最低一级铁路决定的 15+5×(级-1)；港口 8+3×(级-1)（海运没算护航）；
     补给站范围按省数衰减（wiki 原文没给公式，这里按 1-hops/12 的线性衰减、未机动化估算）；
     州补给 = 0.2(有胜利点)+0.05×VP + 0.3×基建 + local_supplies。
     **游戏里真实的补给还受机动化/火车/天气/损耗影响，以 F4 地图为准；这里是"哪里大概率会断"的静态图。**

邻接表复用世界资料库的（`livegame.adjacency()`，跟 mod 走），所以本模块只管解析文件 + 算。
"""

from __future__ import annotations

import gzip
import json
import re
import time
from collections import deque
from pathlib import Path

# 游戏键 → (中文, 战斗宽度, 每额外方向加宽, 攻方攻击/突破修正, 移动消耗, 补给流惩罚, 要点)
TERRAIN: dict[str, tuple] = {
    "plains":   ("平原", 70, 35, 0.00, 0.00, 0.00, "最好的战场，装甲最爱"),
    "forest":   ("森林", 60, 30, -0.15, 0.50, 0.08, "宽度小一点，攻方略亏"),
    "hills":    ("丘陵", 70, 35, -0.25, 0.50, 0.10, "宽度够但攻方吃亏，装甲难受"),
    "mountain": ("山地", 50, 25, -0.50, 1.00, 0.12, "一个方向只上两个 25 宽；山地师不吃惩罚"),
    "marsh":    ("沼泽", 50, 25, -0.40, 1.00, 0.16, "最烂的进攻地形，绕开"),
    "jungle":   ("丛林", 60, 30, -0.30, 0.50, 0.16, "补给杀手，卡车损耗 3 倍"),
    "desert":   ("沙漠", 70, 35, 0.00, 0.05, 0.14, "宽度好，但补给差、损耗 +15%"),
    "urban":    ("城市", 80, 40, -0.30, 0.20, -0.20, "巷战磨坊，围而不打"),
    "lakes":    ("湖", 0, 0, 0.00, 0.00, 0.00, "水面"),
    "ocean":    ("海", 0, 0, 0.00, 0.00, 0.00, "水面"),
    "unknown":  ("未知", 0, 0, 0.00, 0.00, 0.00, ""),
}
HUB_RANGE = 12           # 未机动化补给站大致能覆盖的省数（估算）
RAIL_BASE, RAIL_STEP = 15, 5     # 1 级铁路 15，每级 +5，最高 35
PORT_BASE, PORT_STEP = 8, 3      # 1 级港口 8，每级 +3，最高 35


def _terrain_key(t: str) -> str:
    t = (t or "").strip().lower()
    return t if t in TERRAIN else "unknown"


def parse_definition(text: str) -> dict[int, dict]:
    """map/definition.csv：id;r;g;b;type;coastal;terrain;continent"""
    out: dict[int, dict] = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 7 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        out[pid] = {"type": parts[4], "coastal": parts[5].lower() == "true",
                    "terrain": _terrain_key(parts[6])}
    return out


def parse_railways(text: str) -> dict[int, dict[int, int]]:
    """map/railways.txt：每行「等级 省数 省1 省2 …」，路径上相邻两省之间一条等级铁路。"""
    edges: dict[int, dict[int, int]] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4 or not parts[0].isdigit():
            continue
        level = int(parts[0])
        path = [int(x) for x in parts[2:] if x.isdigit()]
        for a, b in zip(path, path[1:]):
            edges.setdefault(a, {})
            edges.setdefault(b, {})
            edges[a][b] = max(level, edges[a].get(b, 0))
            edges[b][a] = max(level, edges[b].get(a, 0))
    return edges


def parse_supply_nodes(text: str) -> set[int]:
    return {int(p) for line in text.splitlines() for p in line.split()[1:2] if p.isdigit()}


_STATE_ID = re.compile(r"\bid\s*=\s*(\d+)")
_STATE_NAME = re.compile(r'\bname\s*=\s*"([^"]+)"')
_STATE_MANPOWER = re.compile(r"\bmanpower\s*=\s*(\d+)")
_STATE_INFRA = re.compile(r"\binfrastructure\s*=\s*(\d+)")
_STATE_LOCAL = re.compile(r"\blocal_supplies\s*=\s*([\d.]+)")
_STATE_VP = re.compile(r"victory_points\s*=\s*\{([^}]*)\}", re.S)
_STATE_PROVS = re.compile(r"\bprovinces\s*=\s*\{([^}]*)\}", re.S)
_STATE_NAVAL = re.compile(r"(\d+)\s*=\s*\{\s*naval_base\s*=\s*(\d+)")
_STATE_FACT = re.compile(r"\b(arms_factory|industrial_complex)\s*=\s*(\d+)")
_STATE_OWNER = re.compile(r"\bowner\s*=\s*([A-Z]{3})")


def parse_states(text: str) -> dict:
    """history/states/*.txt 里的一个州 → {id,name,manpower,infra,local,vp{prov:vp},provs,naval{prov:lvl},factories}"""
    def g(rx, default):
        m = rx.search(text)
        return m.group(1) if m else default
    vp: dict[int, int] = {}
    for block in _STATE_VP.findall(text):
        nums = [int(x) for x in block.split() if x.lstrip("-").isdigit()]
        for a, b in zip(nums[0::2], nums[1::2]):
            vp[a] = b
    naval = {int(a): int(b) for a, b in _STATE_NAVAL.findall(text)}
    factories = sum(int(n) for _k, n in _STATE_FACT.findall(text))
    provs = [int(x) for x in _STATE_PROVS.search(text).group(1).split()] if _STATE_PROVS.search(text) else []
    try:
        local = float(g(_STATE_LOCAL, "0"))
    except ValueError:
        local = 0.0
    try:
        sid = int(g(_STATE_ID, "0"))
    except ValueError:
        sid = 0
    return {"id": sid, "name": g(_STATE_NAME, "").split("#")[-1].strip() or f"州{sid}", "owner": g(_STATE_OWNER, ""),
            "manpower": int(g(_STATE_MANPOWER, "0") or 0), "infra": int(g(_STATE_INFRA, "0") or 0),
            "local": local, "vp": vp, "provs": provs, "naval": naval, "factories": factories}


_CAPITAL = re.compile(r"^\s*capital\s*=\s*(\d+)", re.M)


def parse_capitals(files: dict[str, str]) -> dict[str, int]:
    """{文件名: 内容}（history/countries/*.txt）→ {TAG: 首都**州** id}，文件名前三个字母是 TAG。
    游戏里 `capital = 64` 写的是州 id（64 = 勃兰登堡），不是省 id——省要再从州的胜利点里挑。"""
    out = {}
    for fname, text in files.items():
        m = _CAPITAL.search(text)
        if m:
            out[fname[:3].upper()] = int(m.group(1))
    return out


def parse_supply_areas(files: dict[str, str]) -> dict[int, float]:
    """map/supplyareas/*.txt：{州 id: 该区每个州摊到的基础补给}。"""
    per_state: dict[int, float] = {}
    for text in files.values():
        mv = re.search(r"\bvalue\s*=\s*([\d.]+)", text)
        ms = re.search(r"\bstates\s*=\s*\{([^}]*)\}", text, re.S)
        if not mv or not ms:
            continue
        states = [int(x) for x in ms.group(1).split() if x.isdigit()]
        if states:
            for sid in states:
                per_state[sid] = float(mv.group(1)) / len(states)
    return per_state


class GeoData:
    """解析结果 + 两个算法（地形汇总、补给估计）。`files` 由调用方按 WorldFiles 规则读好传进来。"""

    def __init__(self, provinces: dict, rail: dict, hubs: set[int], states: dict[int, dict],
                 capitals: dict[str, int], area_supply: dict[int, float]) -> None:
        self.provinces = provinces
        self.rail = rail
        self.hubs = set(hubs)
        self.states = states
        self.capitals = capitals
        self.area_supply = area_supply
        self.state_of: dict[int, int] = {}
        for sid, st in states.items():
            for p in st["provs"]:
                self.state_of[int(p)] = sid
        self._supply_cache: dict[tuple, dict] = {}

    def capital_state(self, tag: str) -> int:
        return int(self.capitals.get(str(tag).upper(), 0) or 0)

    def capital_province(self, tag: str) -> int:
        """首都州里胜利点最高的省（没有胜利点就第一个省）。"""
        sid = self.capital_state(tag)
        st = self.states.get(sid) or {}
        if st.get("vp"):
            return int(max(st["vp"], key=lambda p: st["vp"][p]))
        return int(st["provs"][0]) if st.get("provs") else 0

    def owned_states(self, tag: str) -> set[int]:
        tg = str(tag).upper()
        return {sid for sid, st in self.states.items() if (st.get("owner") or "").upper() == tg}

    # ── 地形 ──────────────────────────────────

    def is_land(self, p: int) -> bool:
        return (self.provinces.get(int(p)) or {}).get("type") == "land"

    def terrain_of(self, p: int) -> dict:
        info = self.provinces.get(int(p)) or {}
        key = info.get("terrain") or "unknown"
        cn, width, per_dir, pen, move, sflow, note = TERRAIN[key]
        return {"prov": int(p), "key": key, "name": cn, "width": width, "per_dir": per_dir,
                "attack_penalty": pen, "move": move, "supply_flow": sflow, "note": note,
                "coastal": bool(info.get("coastal")), "type": info.get("type", "?")}

    def summarize(self, provs: list[int]) -> dict:
        """一组省的地形汇总：各几种、能当主攻的、别碰的、平均攻方惩罚。"""
        counts: dict[str, int] = {}
        good, bad = [], []
        pen_sum, n = 0.0, 0
        for p in provs:
            t = self.terrain_of(int(p))
            if t["type"] != "land":
                continue
            counts[t["name"]] = counts.get(t["name"], 0) + 1
            pen_sum += t["attack_penalty"]
            n += 1
            if t["attack_penalty"] >= -0.05 and t["width"] >= 60:
                good.append(int(p))
            elif t["attack_penalty"] <= -0.40 or t["width"] <= 50:
                bad.append(int(p))
        return {"counts": counts, "good": good, "bad": bad, "n": n,
                "avg_penalty": round(pen_sum / n, 2) if n else 0.0}

    # ── 补给 ──────────────────────────────────

    def rail_throughput(self, capital_state: int, owner_tag: str = "") -> dict[int, dict]:
        """本国每个补给站/港口的吞吐：铁路站 = 到首都路径上最低一级铁路（15+5×(级-1)），
        港口 = 8+3×(级-1)（海运，没算护航）。只算 owner_tag 拥有的州里的（空 = 全算）。
        首都州本身算一个补给站（wiki：首都 hub 基础 5 + 工厂），至少给 5。"""
        own = self.owned_states(owner_tag) if owner_tag else None
        st_cap0 = self.states.get(int(capital_state)) or {}
        cap0 = int(max(st_cap0["vp"], key=lambda p: st_cap0["vp"][p])) if st_cap0.get("vp") else None
        # 首都**那个省**是铁路网的起点；它没铁路就拿州里第一个有铁路的省
        starts = [cap0] if (cap0 is not None and self.rail.get(cap0)) else [
            int(p) for p in st_cap0.get("provs", []) if self.rail.get(int(p))][:1]
        best: dict[int, int] = {p: 5 for p in starts}
        pq: deque[tuple[int, int]] = deque([(5, p) for p in starts])   # (瓶颈等级, 省)，等级只有 1–5
        while pq:
            lvl, p = pq.popleft()
            for nb, lv in (self.rail.get(p) or {}).items():
                nl = min(lvl, lv)
                if nl > best.get(nb, 0):
                    best[nb] = nl
                    pq.append((nl, nb))
        out: dict[int, dict] = {}
        st_cap = self.states.get(int(capital_state)) or {}
        cap_prov = None
        if st_cap.get("vp"):
            cap_prov = int(max(st_cap["vp"], key=lambda p: st_cap["vp"][p]))
        elif st_cap.get("provs"):
            cap_prov = int(st_cap["provs"][0])
        if cap_prov is not None:
            out[cap_prov] = {"rail_level": 5, "throughput": 5 + int(st_cap.get("factories") or 0) * 0.5, "capital": True}
        for h in self.hubs:
            sid = self.state_of.get(int(h))
            if own is not None and sid is not None and sid not in own:
                continue
            lvl = best.get(int(h), 0)
            out[int(h)] = {"rail_level": lvl, "throughput": RAIL_BASE + RAIL_STEP * (lvl - 1) if lvl else 0}
        for sid, st in self.states.items():
            if own is not None and sid not in own:
                continue
            for p, lv in st["naval"].items():
                row = out.setdefault(int(p), {"rail_level": 0, "throughput": 0})
                row["port_level"] = lv
                row["throughput"] = max(int(row.get("throughput") or 0), PORT_BASE + PORT_STEP * (lv - 1))
                row["port"] = True
        return out

    def state_supply(self, sid: int) -> float:
        st = self.states.get(int(sid)) or {}
        vp_total = sum(st.get("vp", {}).values())
        s = (0.2 if st.get("vp") else 0.0) + 0.05 * vp_total + 0.3 * int(st.get("infra") or 0) \
            + float(st.get("local") or 0.0) + float(self.area_supply.get(int(sid), 0.0))
        return round(s, 2)

    def supply_map(self, capital_state: int, adjacency: dict, owner_tag: str = "") -> dict:
        """补给网估计：每个补给站 {throughput, rail_level, range 覆盖省}，每省 {hub, state, total}。
        `capital_state` 是首都**州** id（见 capital_state()）。"""
        key = (int(capital_state), str(owner_tag or "").upper())
        if key in self._supply_cache:
            return self._supply_cache[key]
        thr = self.rail_throughput(key[0], key[1])
        prov_hub: dict[int, float] = {}
        hub_cover: dict[int, int] = {}
        for h, info in thr.items():
            if info["throughput"] <= 0:
                continue
            # BFS 走陆地邻接数省数，带衰减；覆盖省数用来摊吞吐
            seen = {h: 0}
            q = deque([h])
            shares = []
            while q:
                p = q.popleft()
                d = seen[p]
                shares.append((p, max(0.0, 1.0 - d / HUB_RANGE)))      # 本省 1.0，往外线性衰减
                if d >= HUB_RANGE:
                    continue
                for nb0 in adjacency.get(p) or ():
                    nb = int(nb0)
                    if nb in seen or not self.is_land(nb):
                        continue
                    seen[nb] = d + 1
                    q.append(nb)
            hub_cover[h] = len(shares)
            if not shares:
                continue
            per = info["throughput"] / len(shares)
            for p, f in shares:
                prov_hub[p] = prov_hub.get(p, 0.0) + per * f
        prov_state = {p: self.state_supply(sid) for p, sid in self.state_of.items()}
        total = {}
        for p in set(prov_hub) | set(prov_state):
            v = round(prov_hub.get(p, 0.0) + prov_state.get(p, 0.0), 2)
            if v > 0:
                total[p] = v
        out = {"capital": key[0], "owner": key[1], "hubs": thr, "hub_cover": hub_cover,
               "prov_hub": {p: round(v, 2) for p, v in prov_hub.items()},
               "prov_state": prov_state, "prov_total": total}
        self._supply_cache[key] = out
        return out

    def describe_supply(self, provs: list[int], smap: dict) -> dict:
        """给一组省（比如一段接壤敌省、一个集团军的驻地）的补给判断。"""
        rows, dark = [], []
        for p in provs:
            p = int(p)
            if not self.is_land(p):
                continue
            hub = round(float((smap.get("prov_hub") or {}).get(p, 0.0)), 2)
            state = float((smap.get("prov_state") or {}).get(p, 0.0))
            tot = round(hub + state, 2)
            rows.append({"prov": p, "hub": hub, "state": round(state, 2), "total": tot,
                         "sid": self.state_of.get(p)})
            if tot < 2.0:
                dark.append(p)
        rows.sort(key=lambda r: r["total"])
        return {"rows": rows, "dark": dark,
                "min": rows[0]["total"] if rows else 0.0,
                "avg": round(sum(r["total"] for r in rows) / len(rows), 2) if rows else 0.0}


def load(game_dir: Path, mods: list | None, data_dir: Path, log=None, force: bool = False) -> GeoData | None:
    """解析 + 缓存（data/geo_cache.json.gz；源文件 mtime 变了才重算，解析约 1–2 秒）。"""
    from . import atlas
    log = log or (lambda m: None)
    try:
        wf = atlas.WorldFiles(Path(game_dir), list(mods or []))
        defn = wf.find("map/definition.csv")
        if defn is None:
            log("地形图：找不到 map/definition.csv")
            return None
        sources = [defn, wf.find("map/railways.txt"), wf.find("map/supply_nodes.txt"),
                   wf.find_dir("history/states"), wf.find_dir("history/countries"), wf.find_dir("map/supplyareas")]
        stamp = "|".join(f"{p}:{int(p.stat().st_mtime)}" for p in sources if p)
        cache = Path(data_dir) / "geo_cache.json.gz"
        if not force and cache.exists():
            try:
                with gzip.open(cache, "rt", encoding="utf8") as f:
                    got = json.load(f)
                if got.get("stamp") == stamp:
                    return GeoData({int(k): v for k, v in got["provinces"].items()},
                                    {int(k): {int(a): int(b) for a, b in v.items()} for k, v in got["rail"].items()},
                                    set(got["hubs"]), {int(k): v for k, v in got["states"].items()},
                                    got["capitals"], {int(k): v for k, v in got["area_supply"].items()})
            except Exception as exc:  # noqa: BLE001 缓存坏了就重算
                log(f"地形图缓存读不了，重算：{type(exc).__name__}: {exc}")
        t0 = time.time()
        provinces = parse_definition(defn.read_text(encoding="utf-8-sig", errors="replace"))
        rail = parse_railways(wf.find("map/railways.txt").read_text(encoding="utf-8-sig", errors="replace")) \
            if wf.find("map/railways.txt") else {}
        hubs = parse_supply_nodes(wf.find("map/supply_nodes.txt").read_text(encoding="utf-8-sig", errors="replace")) \
            if wf.find("map/supply_nodes.txt") else set()
        states: dict[int, dict] = {}
        sd = wf.find_dir("history/states")
        if sd:
            for f in sorted(sd.glob("*.txt")):
                try:
                    st = parse_states(f.read_text(encoding="utf-8-sig", errors="replace"))
                except Exception:  # noqa: BLE001 坏文件跳过
                    continue
                if st["id"]:
                    states[st["id"]] = st
        capitals: dict[str, int] = {}
        cd = wf.find_dir("history/countries")
        if cd:
            capitals = parse_capitals({f.name: f.read_text(encoding="utf-8-sig", errors="replace")
                                       for f in sorted(cd.glob("*.txt"))})
        area_supply: dict[int, float] = {}
        ad = wf.find_dir("map/supplyareas")
        if ad:
            area_supply = parse_supply_areas({f.name: f.read_text(encoding="utf-8-sig", errors="replace")
                                               for f in sorted(ad.glob("*.txt"))})
        data = {"stamp": stamp, "provinces": provinces,
                "rail": {k: v for k, v in rail.items()}, "hubs": sorted(hubs),
                "states": states, "capitals": capitals, "area_supply": area_supply}
        try:
            Path(data_dir).mkdir(parents=True, exist_ok=True)
            with gzip.open(cache, "wt", encoding="utf8") as f:
                json.dump(data, f, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001 存不下不影响用
            log(f"地形图缓存写不了：{type(exc).__name__}: {exc}")
        log(f"地形图已算：{len(provinces)} 省、{len(rail)} 省有铁路、{len(hubs)} 个补给站、{len(states)} 个州（{time.time() - t0:.1f} 秒）")
        return GeoData(provinces, rail, hubs, states, capitals, area_supply)
    except Exception as exc:  # noqa: BLE001 游戏目录坏了/文件格式变了：报一句，返回 None
        log(f"地形图算不出来：{type(exc).__name__}: {exc}")
        return None


__all__ = ["TERRAIN", "HUB_RANGE", "GeoData", "load", "parse_capitals", "parse_definition",
           "parse_railways", "parse_supply_areas", "parse_supply_nodes", "parse_states"]
