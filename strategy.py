"""薄弱点 + 战役计划（0.18.0）：她"看"和"想"的那部分，纯函数，不碰游戏、不碰存档。

用户 12-08 晚定的：
> 我希望她能看到敌人薄弱点，然后自主进行战略决策，并且向主人以战略计划图的形式展示，类似于历史学科上的某某战争形势图

**什么是弱点**（用户问过，这是定稿口径）：敌人守不住、我们打得下、打下以后有用的那一点——
四个条件同时成立才算：打得下（那一刻局部优势：对面少、我们多，宽度够）、守不住（打穿第一格后面没有二线）、
打下了有用（往里 1–3 跳有城市/胜利点/补给站，或是敌军的侧翼退路）、我们够得着（地形好、补给跟得上、后路不露）。
缺一个只是"看起来薄"，不是弱点。

- `analyze`：每个接壤敌省按五个因子打分并给定性：主攻候选 / 可打 / 围而不打 / 钉住 / 危险。
- `find_axis`：从主攻格穿过敌境找最有价值的目标，给出推进轴线（尽量走平原、避山地沼泽）。
- `plan_campaign`：轴线 → 两阶段 → 钉住段 → 第二梯队 → 风险（后路 ⚠、补给暗区）→ 规模（战术/战役）。
- `find_salients`：「包饺子」——找敌军突出部、两肩、捏口点，算被围的敌军数。

所有函数都吃同一份数据：`sit`（situation.py 的局势）、`pic`（enemyfront.enemy_front 的敌情图）、
`geo`（terrain.GeoData）、`supply`（geo.supply_map 的结果，可空）、`adj`（省 → 邻省）。
"""

from __future__ import annotations

import math
from collections import deque

# 定性阈值（教科书第 18 章"打不打"的规则版）
RATIO_ATTACK = 1.3          # 兵力比 ≥ 1.3 才好攻（有装甲/制空时放宽到 1.2）
RATIO_OK = 1.0
HOP1_THIN = 2               # 一跳以内敌军 ≤ 2 算"后面空"
SUPPLY_OK = 2.0             # 我方补给估算 ≥ 2 才算跟得上
DANGER_RATIO = 1.5          # 敌 ≥ 1.5×我 且敌 ≥ 3 → 危险段


def _troops(sit: dict, p: int, side: str) -> int:
    slot = sit["dist"].get(int(p)) or {}
    if side == "enemy":
        return sum(int(v) for k, v in slot.items() if k not in sit["friend"])
    return sum(int(v) for k, v in slot.items() if k in sit["friend"])


def _is_enemy_prov(sit: dict, p: int) -> bool:
    """这省是不是敌国控制的：交战国名单有时按名单；没有名单（存档没记/ live 不知道）就按"非友邦"。"""
    c = sit["ctrl"].get(int(p))
    if c is None:
        slot = sit["dist"].get(int(p)) or {}
        return bool(slot) and all(k not in sit["friend"] for k in slot)
    if c in sit["friend"]:
        return False
    return (not sit["enemy"]) or (c in sit["enemy"])


def _owner(sit: dict, p: int) -> str:
    return str(sit["ctrl"].get(int(p)) or next((k for k in (sit["dist"].get(int(p)) or {}) if k not in sit["friend"]), ""))


def _supply_at(supply: dict | None, p: int) -> float | None:
    if not supply:
        return None
    v = (supply.get("prov_total") or {}).get(int(p))
    return float(v) if v is not None else None


def _objective_geo(geo, vp: dict) -> tuple[dict[int, int], set[int]]:
    """省 → 目标价值：胜利点（存档里的）+ 静态文件里的；补给站 8 分。"""
    values: dict[int, int] = {}
    for p, n in (vp or {}).items():
        values[int(p)] = values.get(int(p), 0) + int(n)
    for st in (geo.states if geo else {}).values():
        for p, n in (st.get("vp") or {}).items():
            values[int(p)] = values.get(int(p), 0) + int(n)
    hubs = set(geo.hubs) if geo else set()
    for h in hubs:
        values[int(h)] = values.get(int(h), 0) + 8
    return values, hubs


def _land(geo, p: int) -> bool:
    return geo.is_land(int(p)) if geo else True


def _move_cost(geo, p: int) -> float:
    """走这一格的代价：基础 1 + 地形移动消耗 + 攻方惩罚（山地沼泽绕得开就绕）。"""
    if not geo:
        return 1.0
    t = geo.terrain_of(int(p))
    return 1.0 + float(t["move"]) + max(0.0, -float(t["attack_penalty"])) * 2.0


# ── 薄弱点 ────────────────────────────────────────

def analyze(sit: dict, pic: dict, geo, supply: dict | None, adj: dict, namer=None, max_spots: int = 14) -> dict:
    """每个接壤敌省：五因子 → 定性 + 人话理由。"""
    def pn(p: int) -> str:
        try:
            return str(namer(int(p)) or f"省{p}") if namer else f"省{p}"
        except Exception:  # noqa: BLE001
            return f"省{p}"
    values, _hubs = _objective_geo(geo, sit.get("vp"))
    spots: list[dict] = []
    for s in pic.get("sections") or []:
        country = s.get("country") or ""
        at_war = (not sit["enemy"]) or (country in sit["enemy"])
        for r in s["rows"]:
            p = int(r["prov"])
            enemy_n, facing_n = int(r["enemy"]), int(r["facing"])
            # 一跳以内的敌军（二线）
            hop1 = sum(_troops(sit, nb, "enemy") for nb0 in adj.get(p) or []
                       for nb in [int(nb0)] if _is_enemy_prov(sit, nb))
            t = geo.terrain_of(p) if geo else {"name": "?", "width": 0, "attack_penalty": 0.0, "note": "", "key": ""}
            # 目标：往里 3 跳内最有价值的一格
            best_val, best_p, best_d = 0, None, 0
            seen = {p: 0}
            q = deque([p])
            while q:
                x = q.popleft()
                d = seen[x]
                if d >= 3:
                    continue
                for nb0 in adj.get(x) or ():
                    nb = int(nb0)
                    if nb in seen or not _is_enemy_prov(sit, nb) or not _land(geo, nb):
                        continue
                    seen[nb] = d + 1
                    q.append(nb)
                    v = values.get(nb, 0)
                    if v > best_val or (v == best_val and v > 0 and d + 1 < best_d):
                        best_val, best_p, best_d = v, nb, d + 1
            sup = _supply_at(supply, p)
            ratio = (facing_n / enemy_n) if enemy_n else (9.0 if facing_n else 0.0)
            ratio_s = min(1.0, ratio / 2.0)                          # 2:1 就算满
            depth_s = 1.0 if (hop1 <= HOP1_THIN) else max(0.0, 1.0 - (hop1 - HOP1_THIN) / 8.0)
            terr_s = 1.0 + float(t["attack_penalty"])                 # 平原 1.0，山地 0.5
            terr_s = max(0.0, min(1.0, terr_s))
            obj_s = min(1.0, best_val / 15.0) if best_p is not None else 0.0
            sup_s = 1.0 if sup is None else min(1.0, max(0.0, sup / SUPPLY_OK))
            score = 0.35 * ratio_s + 0.25 * depth_s + 0.15 * terr_s + 0.15 * obj_s + 0.10 * sup_s
            # 定性
            if enemy_n >= 3 and facing_n and enemy_n / facing_n >= DANGER_RATIO:
                verdict = "危险"
            elif not at_war:
                verdict = "未交战"
            elif enemy_n == 0:
                verdict = "可打"
            elif ratio >= RATIO_ATTACK and hop1 <= HOP1_THIN and float(t["attack_penalty"]) >= -0.25 and (sup is None or sup >= SUPPLY_OK):
                verdict = "主攻候选"
            elif (t["key"] in ("urban", "mountain", "marsh") and enemy_n >= 3) or float(t["attack_penalty"]) <= -0.4:
                verdict = "围而不打"
            elif ratio >= RATIO_OK:
                verdict = "可打"
            else:
                verdict = "钉住"
            why = [f"敌 {enemy_n} 师，对面我 {facing_n} 师"]
            why.append(f"一跳内敌军 {hop1}")
            why.append(t["name"] + (f" {t['width']} 宽 {int(round(float(t['attack_penalty']) * 100)):+d}%" if t.get("width") else ""))
            if best_p is not None:
                what = "胜利点" if best_val >= 8 and best_p not in _hubs else ("补给站" if best_p in _hubs else "目标")
                why.append(f"往里 {best_d} 格是 {pn(best_p)}（{what} {best_val}）")
            else:
                why.append("往里 3 格没有目标")
            why.append("补给 " + ("未知" if sup is None else f"{sup:.1f}"))
            spots.append({"prov": p, "name": pn(p), "country": country, "at_war": at_war, "enemy": enemy_n,
                          "facing": facing_n, "hop1": hop1, "terrain": t["name"], "width": t["width"],
                          "penalty": float(t["attack_penalty"]), "supply": sup, "ratio": round(ratio, 2),
                          "objective": {"prov": best_p, "value": best_val, "hops": best_d} if best_p is not None else None,
                          "score": round(score, 3), "verdict": verdict, "why": "；".join(why)})
    order = {"主攻候选": 0, "可打": 1, "钉住": 2, "围而不打": 3, "危险": 4, "未交战": 5}
    spots.sort(key=lambda x: (order.get(x["verdict"], 9), -x["score"]))
    # 段级定性
    sections = []
    for s in pic.get("sections") or []:
        rows = [x for x in spots if x["prov"] in {int(r["prov"]) for r in s["rows"]}]
        enemy_t, facing_t = int(s["enemy_total"]), int(s["facing_total"])
        cand = [x for x in rows if x["verdict"] == "主攻候选"]
        danger = [x for x in rows if x["verdict"] == "危险"]
        at_war = (not sit["enemy"]) or (s.get("country") in sit["enemy"])
        ratio = (facing_t / enemy_t) if enemy_t else 9.0
        if not at_war:
            kind = "未交战"
        elif danger and len(danger) >= 2:
            kind = "危险段"
        elif cand:
            kind = "主攻段"
        elif ratio >= RATIO_OK:
            kind = "可压段"
        else:
            kind = "钉住段"
        sections.append({"name": s.get("name") or f"{s.get('country')}段", "country": s.get("country"),
                         "kind": kind, "enemy": enemy_t, "facing": facing_t, "ratio": round(ratio, 2),
                         "second_line": int(s.get("second_line") or 0), "reserve": int(s.get("reserve_total") or 0),
                         "best": cand[0] if cand else None,
                         "hold": math.ceil(enemy_t * 0.8) if kind in ("钉住段", "危险段") else 0})
    return {"spots": spots[:max_spots], "sections": sections,
            "candidates": [x for x in spots if x["verdict"] == "主攻候选"][:3],
            "counts": {v: sum(1 for x in spots if x["verdict"] == v) for v in order}}


def format_analysis(an: dict, namer=None, max_rows: int = 10) -> str:
    lines = [f"薄弱点：主攻候选 {an['counts'].get('主攻候选', 0)}、可打 {an['counts'].get('可打', 0)}、"
             f"围而不打 {an['counts'].get('围而不打', 0)}、钉住 {an['counts'].get('钉住', 0)}、危险 {an['counts'].get('危险', 0)}"]
    for s in an["sections"]:
        b = s["best"]
        lines.append(f"■ {s['name']}：{s['kind']}（敌 {s['enemy']} / 我 {s['facing']}，二线 {s['second_line']}，预备 {s['reserve']}）"
                     + (f"——最薄：{b['name']}，{b['why']}" if b else "")
                     + (f"；建议留 {s['hold']} 个师盯着" if s["hold"] else ""))
    for x in an["spots"][:max_rows]:
        lines.append(f"  · {x['name']}（省{x['prov']}，{x['country']}）【{x['verdict']}】{x['why']}")
    return "\n".join(lines)


# ── 轴线 / 计划 ─────────────────────────────────────

def find_axis(sit: dict, geo, adj: dict, start: int, max_hops: int = 6, target: int | None = None) -> dict | None:
    """从主攻格穿过敌境找目标：有 target 就走到 target；没有就找 max_hops 跳内"价值/代价"最高的一格。
    路径代价 = 1 + 地形移动消耗 + 攻方惩罚×2（平原直走，山地沼泽绕）。"""
    start = int(start)
    if not _is_enemy_prov(sit, start):
        return None                       # 主攻格得是接壤的敌省；从我方省出发不算
    values, hubs = _objective_geo(geo, sit.get("vp"))
    dist = {start: 0.0}
    prev: dict[int, int] = {}
    pq: deque[tuple[float, int]] = deque([(0.0, start)])     # 代价只有几档，用桶式的 SPFA 足够
    hops = {start: 0}
    inq = {start}
    while pq:
        d, x = pq.popleft()
        inq.discard(x)
        if d > dist.get(x, 1e9) + 1e-9:
            continue
        if hops[x] >= max_hops:
            continue
        for nb0 in adj.get(x) or ():
            nb = int(nb0)
            if not _is_enemy_prov(sit, nb) or not _land(geo, nb):
                continue
            nd = d + _move_cost(geo, nb)
            if nd < dist.get(nb, 1e9) - 1e-9:
                dist[nb] = nd
                hops[nb] = hops[x] + 1
                prev[nb] = x
                if nb not in inq:
                    inq.add(nb)
                    pq.append((nd, nb))
    if target is not None:
        if int(target) not in dist:
            return None
        goal = int(target)
    else:
        best, goal = 0.0, None
        for p, d in dist.items():
            if p == start:
                continue
            v = values.get(p, 0)
            if v <= 0:
                continue
            sc = v / (1.0 + hops[p])
            if sc > best + 1e-9:
                best, goal = sc, p
        if goal is None:
            return None
    path = [goal]
    while path[-1] != start:
        path.append(prev[path[-1]])
    path.reverse()
    return {"start": start, "target": goal, "path": path, "hops": len(path) - 1, "cost": round(dist[goal], 2),
            "value": values.get(goal, 0), "is_hub": goal in hubs, "vp": values.get(goal, 0) >= 8 and goal not in hubs}


def axis_risks(sit: dict, geo, adj: dict, path: list[int], supply: dict | None) -> dict:
    """轴线上的风险：哪一格我方补给估算低于 2（暗区）、哪一格地形差、走廊两侧的敌军。"""
    dark, bad_terrain, exposed = [], [], []
    for i, p in enumerate(path[1:], start=1):
        sup = _supply_at(supply, p)
        if sup is not None and sup < SUPPLY_OK:
            dark.append({"prov": p, "hops": i, "supply": round(sup, 1)})
        t = geo.terrain_of(p) if geo else None
        if t and (float(t["attack_penalty"]) <= -0.3 or t["key"] in ("mountain", "marsh", "urban")):
            bad_terrain.append({"prov": p, "hops": i, "terrain": t["name"], "penalty": float(t["attack_penalty"])})
        flank = sum(_troops(sit, nb, "enemy") for nb0 in adj.get(p) or [] for nb in [int(nb0)] if nb not in path)
        if flank >= 4:
            exposed.append({"prov": p, "hops": i, "flank": flank})
    return {"dark": dark, "bad_terrain": bad_terrain, "exposed": exposed,
            "cut_off_risk": bool(exposed) or bool(dark)}



def _border_within(pic: dict, adj: dict, start: int, hops: int) -> set[int]:
    """从一格沿"接壤敌省"走 hops 跳能到的接壤省（主攻集群的范围）。"""
    rows = {int(r["prov"]) for s in pic.get("sections") or [] for r in s["rows"]}
    seen = {int(start)}
    q = deque([(int(start), 0)])
    out = set(seen)
    while q:
        x, d = q.popleft()
        if d >= hops:
            continue
        for nb0 in adj.get(x) or ():
            nb = int(nb0)
            if nb in rows and nb not in seen:
                seen.add(nb)
                out.add(nb)
                q.append((nb, d + 1))
    return out
def units_text(sit: dict, provs, namer=None) -> str:
    """这些省里的我方部队写成「第 2 集团军（3 师）、第 3 集团军（2 师），另 6 师未编入集团军」；
    不知道集团军名就写「克拉科夫、扎莫希奇当面的 11 个师」。"""
    provs = [int(p) for p in provs]
    army_at = sit.get("army_at") or {}
    by_army: dict[str, int] = {}
    for p in provs:
        for nm, n in (army_at.get(p) or {}).items():
            by_army[nm] = by_army.get(nm, 0) + int(n)
    total = sum(_troops(sit, p, "friend") for p in provs)
    if not total:
        return "无兵"
    if by_army:
        named = "、".join(f"{nm}（{n} 师）" for nm, n in sorted(by_army.items(), key=lambda kv: -kv[1])[:4])
        rest = total - sum(by_army.values())
        return named + (f"，另 {rest} 师未编入集团军" if rest > 0 else "")
    where = "、".join((str(namer(p)) if namer else f"省{p}") for p in provs[:2])
    return f"{where}当面的 {total} 个师"


def plan_campaign(sit: dict, pic: dict, geo, supply: dict | None, adj: dict, main_effort: int,
                  objective: int | None = None, namer=None, plan_type: str = "advance") -> dict:
    """一份战役计划。`main_effort` 是主攻格（接壤敌省），`objective` 可指定目标省。"""
    axis = find_axis(sit, geo, adj, main_effort, max_hops=6, target=objective)
    if axis is None:
        return {"ok": False, "error": f"从省{main_effort}穿不进敌境（不接壤/没有可达目标）"}
    risks = axis_risks(sit, geo, adj, axis["path"], supply)
    an = analyze(sit, pic, geo, supply, adj, namer)
    total_us = int((sit.get("total") or {}).get("us") or 0)
    # 两阶段：按跳数对半（至少 1 格）
    h = axis["hops"]
    split = max(1, math.ceil(h / 2)) if h >= 2 else h
    phase1 = axis["path"][:split + 1]
    phase2 = axis["path"][split:]
    # 主攻格所在的段（pic 和 an["sections"] 顺序一致）
    sec_idx = next((i for i, s in enumerate(pic.get("sections") or [])
                    if int(main_effort) in {int(r["prov"]) for r in s["rows"]}), None)
    sec = an["sections"][sec_idx] if sec_idx is not None else None
    # 投入 = 主攻格沿边境 2 跳内的我军（突破集群），不是整条段的兵力
    near_rows = _border_within(pic, adj, int(main_effort), 2)
    # 投入 = 主攻格沿边境 2 跳内、我方省里的兵（按省去重：一个师挨着两个敌省只算一次）
    our_provs = sorted({int(nb) for r in near_rows for nb in adj.get(int(r)) or ()
                        if sit["ctrl"].get(int(nb)) in sit["friend"] or int(nb) in (sit.get("ours") or [])})
    committed = sum(_troops(sit, p, "friend") for p in our_provs)
    second = math.ceil(committed * 0.3)
    # 一份计划只针对**一个国家**（主攻格所在的那国）：别的国家——不管是盟友、中立还是别的交战国——
    # 都不进这份计划（12-09 用户：让她打波兰，为什么出对意大利作战的图）。只钉同一国交战中的其它段。
    country = sec["country"] if sec else ""
    pins = [{"name": s["name"], "country": s["country"], "hold": max(s["hold"], math.ceil(s["enemy"] * 0.8)),
             "enemy": s["enemy"], "kind": s["kind"]}
            for s in an["sections"] if s["name"] != (sec["name"] if sec else None) and s["kind"] != "未交战"
            and (not country or s["country"] == country)]
    other_fronts = [s["name"] for s in an["sections"] if s["kind"] != "未交战" and country and s["country"] != country]
    neutral = [s["name"] for s in an["sections"] if s["kind"] == "未交战"]
    scale = "战术行动"
    reasons = []
    if h >= 3 or axis["vp"] or axis["is_hub"] or risks["cut_off_risk"] or plan_type == "encircle" \
            or committed > max(1, total_us // 3) or (sec and sec["facing"] >= 24):
        scale = "战役"
        if h >= 3:
            reasons.append(f"目标在 {h} 格外")
        if axis["vp"]:
            reasons.append("打的是胜利点")
        if risks["cut_off_risk"]:
            reasons.append("轴线有后路/补给风险")
        if plan_type == "encircle":
            reasons.append("要合围")
        if committed > max(1, total_us // 3):
            reasons.append(f"投入 {committed} 师，超过总兵力的三分之一")
    show_master = scale == "战役" or risks["cut_off_risk"] or plan_type == "encircle"
    # 作战命令（正经的写法：以谁、多少兵、做什么、在哪里——刘亚楼「我作如下部署调整」那种）
    def _n(p: int) -> str:
        try:
            return str(namer(int(p))) if namer else f"省{p}"
        except Exception:  # noqa: BLE001
            return f"省{p}"
    main_name = _n(int(main_effort))
    p1_end = _n(int(phase1[-1])) if phase1 else main_name
    tgt_name = _n(int(axis["target"]))
    tgt_kind = "胜利点" if axis["vp"] else ("补给站" if axis["is_hub"] else "要点")
    order = []
    cn = "一二三四五六七八九十"
    order.append(f"{cn[0]}、突击集团：{units_text(sit, our_provs, namer)}，共 {committed} 师，从{main_name}突破，"
                 f"第一步夺占{p1_end}{'（补给站）' if any(int(x) in (geo.hubs if geo else set()) for x in phase1) else ''}；"
                 f"整补后第二步攻取{tgt_name}（{tgt_kind}）。")
    for i, pin in enumerate(pins, start=2):
        order.append(f"{cn[i - 1]}、钉住：{pin['name']}留 {pin['hold']} 个师，只画前线不进攻。")
    order.append(f"{cn[len(pins) + 1]}、第二梯队：{second} 师，"
                 f"留在{main_name}我方一侧，口子打开后跟进扩大战果、接替打光的师。")
    risk_bits = []
    if risks["dark"]:
        risk_bits.append("、".join(_n(x["prov"]) for x in risks["dark"][:3]) + " 是补给暗区，推进到那里停一停等铁路")
    if risks["bad_terrain"]:
        risk_bits.append("、".join(f"{_n(x['prov'])}{x['terrain']}" for x in risks["bad_terrain"][:2]) + " 地形吃亏")
    if risks["exposed"]:
        risk_bits.append("、".join(_n(x["prov"]) for x in risks["exposed"][:2]) + " 走廊两侧敌军厚")
    order.append(f"{cn[len(pins) + 2]}、风险："
                 + ("；".join(risk_bits) if risk_bits else "无") + "。")
    order.append("要主人：" + ("点头（这一仗算战役）；" if show_master else "") + f"把{main_name}到{tgt_name}的铁路升一级；"
                 "造战斗机压住制空。")
    return {"ok": True, "type": plan_type, "scale": scale, "show_master": show_master,
            "country": country, "other_fronts": other_fronts, "order": order,
            "scale_why": "；".join(reasons) or "单一方向、目标近、没有后路风险",
            "main_effort": int(main_effort), "axis": axis, "phase1": phase1, "phase2": phase2,
            "frontage": sorted(near_rows), "our_provs": our_provs,
            "committed": committed, "second_echelon": second, "pins": pins, "neutral": neutral, "risks": risks,
            "candidates": an["candidates"]}


# ── 包饺子 ─────────────────────────────────────────

def find_salients(sit: dict, pic: dict, geo, adj: dict, min_divs: int = 3, max_size: int = 60) -> list[dict]:
    """敌军突出部：敌人控制、和我方接壤、而且**外侧邻居大多是我们/友邦**的一簇省。
    返回每簇：里面的敌军数、两肩（接壤行里相距最远的两格）、每肩一跳内的敌军。"""
    border_rows = {int(r["prov"]): r for s in pic.get("sections") or [] for r in s["rows"]}
    if not border_rows:
        return []
    enemy_prov = {p for p in sit["ctrl"] if _is_enemy_prov(sit, p)} | {p for p in sit["dist"] if _is_enemy_prov(sit, p)}
    friend_prov = {p for p in sit["ctrl"] if sit["ctrl"].get(p) in sit["friend"]} | set(sit.get("ours") or [])
    seen: set[int] = set()
    out = []
    for start in sorted(border_rows):
        if start in seen:
            continue
        comp, q = [], deque([start])
        seen.add(start)
        while q:                                   # 在敌省里走，但只收"离我方 ≤ 2 跳"的那层（突出部的外壳）
            x = q.popleft()
            comp.append(x)
            if len(comp) > max_size:
                break
            for nb0 in adj.get(x) or ():
                nb = int(nb0)
                if nb in seen or nb not in enemy_prov:
                    continue
                # 只收**自己**挨着我方的敌省（突出部的外壳）；敌军后方不挨着我方的省不算，
                # 否则整条敌国领土都能被"邻居的邻居"拖进来
                near = any(int(m) in friend_prov for m in adj.get(nb) or ())
                if near:
                    seen.add(nb)
                    q.append(nb)
        if len(comp) > max_size:
            continue
        cset = set(comp)
        outer = [int(m) for x in comp for m0 in adj.get(x) or [] for m in [int(m0)] if m not in cset]
        friendly_outer = sum(1 for m in outer if m in friend_prov)
        if not outer or friendly_outer / len(outer) < 0.5:
            continue                               # 不是突出部：外面大多是它自己的地
        divs = sum(_troops(sit, p, "enemy") for p in comp)
        if divs < min_divs:
            continue
        rows = [p for p in comp if p in border_rows]
        if len(rows) < 2:
            continue
        # 两肩：接壤行里彼此最远的两格（按省号图上的距离近似：邻接 BFS 距离）
        def farthest(a: int) -> tuple[int, int]:
            d = {a: 0}
            qq = deque([a])
            while qq:
                x = qq.popleft()
                for nb0 in adj.get(x) or ():
                    nb = int(nb0)
                    if nb in cset and nb not in d:
                        d[nb] = d[x] + 1
                        qq.append(nb)
            best = max((d[r], r) for r in rows if r in d)
            return best
        d0, _ = farthest(rows[0])
        s1 = max((r for r in rows), key=lambda r: 0)
        _, s1 = farthest(rows[0]) if rows else (0, rows[0])
        _, s2 = farthest(s1)
        if s1 == s2:
            s2 = max((r for r in rows if r != s1), key=lambda r: abs(r - s1), default=s1)
        out.append({"provs": sorted(comp), "divs": divs, "size": len(comp),
                    "shoulders": sorted([s1, s2]),
                    "shoulder_rows": [dict(border_rows.get(s1, {})), dict(border_rows.get(s2, {}))],
                    "friendly_outer": friendly_outer, "outer": len(outer),
                    "countries": sorted({_owner(sit, p) for p in comp})})
    out.sort(key=lambda x: -x["divs"])
    return out


def plan_encirclement(sit: dict, pic: dict, geo, adj: dict, salient: dict, max_hops: int = 8) -> dict | None:
    """两钳：从两肩各穿过敌境找会合点，选**捏口后围住敌军最多**的那一格。"""
    s1, s2 = salient["shoulders"]
    enemy_prov = {p for p in sit["ctrl"] if _is_enemy_prov(sit, p)} | {p for p in sit["dist"] if _is_enemy_prov(sit, p)}

    def bfs(src: int) -> tuple[dict, dict]:
        d, prev = {src: 0}, {}
        q = deque([src])
        while q:
            x = q.popleft()
            if d[x] >= max_hops:
                continue
            for nb0 in adj.get(x) or ():
                nb = int(nb0)
                if nb in d or nb not in enemy_prov or not _land(geo, nb):
                    continue
                d[nb] = d[x] + 1
                prev[nb] = x
                q.append(nb)
        return d, prev
    d1, p1 = bfs(s1)
    d2, p2 = bfs(s2)
    cset = set(salient["provs"])
    cands = [p for p in d1 if p in d2 and p not in cset]
    if not cands:
        return None
    # 敌军"后方"：从突出部往敌境走 ≥2 跳的敌省（补给从那边来）。
    # 捏口价值：把候选点从敌国图里拿掉后，从后方走不到的敌省里的敌军 = 被围的
    rear_dist = {}
    qr = deque([(p, 0) for p in cset])
    for p in cset:
        rear_dist[p] = 0
    while qr:
        x, dd = qr.popleft()
        if dd >= 2:
            continue
        for nb0 in adj.get(x) or ():
            nb = int(nb0)
            if nb in rear_dist or nb not in enemy_prov:
                continue
            rear_dist[nb] = dd + 1
            qr.append((nb, dd + 1))
    rear = [p for p, dd in rear_dist.items() if dd >= 2]
    if not rear:
        rear = [p for p in enemy_prov if p not in cset]        # 没有后方（整块都被围）：拿所有非突出部敌省凑

    def pocket_divs(m: int) -> int:
        reach = set()
        q = deque([r for r in rear if r != m])
        reach.update(q)
        while q:
            x = q.popleft()
            for nb0 in adj.get(x) or ():
                nb = int(nb0)
                if nb != m and nb in enemy_prov and nb not in reach:
                    reach.add(nb)
                    q.append(nb)
        return sum(_troops(sit, p, "enemy") for p in (set(d1) | set(d2) | cset) if p != m and p not in reach)
    best = max(cands, key=lambda m: (pocket_divs(m), -(d1[m] + d2[m])))
    def path(prev: dict, src: int, goal: int) -> list[int]:
        out = [goal]
        while out[-1] != src:
            out.append(prev[out[-1]])
        return out[::-1]
    a1, a2 = path(p1, s1, best), path(p2, s2, best)
    caught = pocket_divs(best)
    return {"ok": True, "type": "encircle", "meet": best, "meet_hops": [d1[best], d2[best]],
            "pincer_a": a1, "pincer_b": a2, "pocket_divs": caught, "pocket_provs": sorted(cset),
            "salient": salient, "scale": "战役", "show_master": True,
            "scale_why": "要合围——按规矩必须给主人看",
            "phase1": [a1, a2], "phase2": [best], "pins": [],
            "committed": int(salient["shoulder_rows"][0].get("facing") or 0) + int(salient["shoulder_rows"][1].get("facing") or 0),
            "second_echelon": 0}


def format_plan(pl: dict, namer=None) -> str:
    if not pl.get("ok"):
        return f"计划出不来：{pl.get('error')}"
    def pn(p: int) -> str:
        try:
            return str(namer(int(p)) or f"省{p}") if namer else f"省{p}"
        except Exception:  # noqa: BLE001
            return f"省{p}"
    lines = []
    if pl.get("order"):
        lines.append("作战计划（参谋部拟）：")
        lines.extend("  " + x for x in pl["order"])
    if pl["type"] == "encircle":
        lines.append(f"包饺子：在 {pn(pl['meet'])} 捏口，两钳分别 {pl['meet_hops'][0]} / {pl['meet_hops'][1]} 格会合，"
                     f"能围住约 {pl['pocket_divs']} 个敌军师（突出部 {len(pl['pocket_provs'])} 省）。")
        lines.append("  北钳/甲钳：" + " → ".join(pn(p) for p in pl["pincer_a"]))
        lines.append("  南钳/乙钳：" + " → ".join(pn(p) for p in pl["pincer_b"]))
        lines.append("  捏口后：守住捏口点，不去打口袋，等被围的师断补自己垮。")
    else:
        ax = pl["axis"]
        lines.append(f"{'战役' if pl['scale'] == '战役' else '战术行动'}：从 {pn(pl['main_effort'])} 往 "
                     f"{pn(ax['target'])}（{'胜利点' if ax['vp'] else '补给站' if ax['is_hub'] else '目标'}，价值 {ax['value']}）推，"
                     f"{ax['hops']} 格。")
        lines.append("  阶段一：" + " → ".join(pn(p) for p in pl["phase1"]))
        if len(pl["phase2"]) > 1:
            lines.append("  阶段二（整补后）：" + " → ".join(pn(p) for p in pl["phase2"]))
        lines.append(f"  投入 {pl['committed']} 师，第二梯队 {pl['second_echelon']} 师留在主攻格后面。")
    for pin in pl.get("pins") or []:
        if pin["hold"]:
            lines.append(f"  钉住：{pin['name']}（{pin['kind']}，敌 {pin['enemy']}）留 {pin['hold']} 个师，只画前线不进攻。")
    if pl.get("neutral"):
        lines.append("  未交战（不动）：" + "、".join(pl["neutral"][:4]))
    rk = pl.get("risks") or {}
    if rk.get("dark"):
        lines.append("  ⚠ 补给暗区（打进这里会断补）：" + "、".join(f"{pn(x['prov'])}（第 {x['hops']} 格，{x['supply']}）" for x in rk["dark"][:4]))
    if rk.get("exposed"):
        lines.append("  ⚠ 走廊两侧敌军厚（后路会被断）：" + "、".join(f"{pn(x['prov'])}（旁边 {x['flank']} 师）" for x in rk["exposed"][:4]))
    if rk.get("bad_terrain"):
        lines.append("  轴线上的烂地形：" + "、".join(f"{pn(x['prov'])}（{x['terrain']} {int(x['penalty'] * 100)}%）" for x in rk["bad_terrain"][:4]))
    lines.append(f"规模：{pl['scale']}（{pl['scale_why']}）——" + ("先出图给主人看，点头再打。" if pl["show_master"] else "她自己决定、直接打、事后报一句。"))
    return "\n".join(lines)


__all__ = ["analyze", "axis_risks", "find_axis", "find_salients", "format_analysis", "format_plan", "_border_within",
           "plan_campaign", "plan_encirclement"]
