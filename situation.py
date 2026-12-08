"""局势（0.18.0）：把「一局现在什么样」整理成一份统一的数据，给薄弱点分析和战争形势图用。

两条来路，同一个结构：
- `from_live(...)`：游戏开着，reader 快照/引擎给的控制者、兵力分布、国名（都是现成的，只是打包）。
- `from_save(...)`：游戏没开也能干——**从存档文件**读：`states`（每州的归属）、`provinces`（被占省的
  controller、胜利点）、`countries[tag].units.division`（每个师在哪个省）、`faction`（阵营成员）、
  附属国关系。用户 12-08 晚：「找游戏里一个存档，出一张计划图给我验收」——就是这条路。

结构里的"国"一律用**显示名**（德国 / 苏联 / 斯洛伐克），和敌情图那套 `dist_by_name` 的口径一致，
`enemyfront.enemy_front` 原样能用。

    sit = {
      "source": "save" | "live", "player": "德国", "tag": "GER", "date": "1939.8.14.12",
      "names": {tag: 显示名}, "ctrl": {省: 显示名}, "dist": {省: {显示名: 师数}},
      "friend": {显示名…}, "enemy": {显示名…}（和玩家交战的；空 = 不知道，按"非友邦接壤"算）,
      "vp": {省: 胜利点}, "ours": [有我方兵的省…], "total": {"我们": n, "敌": n},
    }
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from . import pdx_parser as P


def _as_str_list(v) -> list[str]:
    return [str(x) for x in P.as_list(v) if isinstance(x, (str, int))]


def _wars_of(root: dict, player: str, dip: dict) -> set[str]:
    """和玩家交战的国家 tag。这份存档里战争不在根上（`active_war` 不存在），在玩家外交的
    `active_relations=<tag>={ ... war_relation={ ... } }`：有 war_relation 就是在打。"""
    out: set[str] = set()
    for w in P.as_list(root.get("active_war")):          # 原版档的写法，有就用
        if not isinstance(w, dict):
            continue
        att = _as_str_list((w.get("attacker") or {}).get("participant")) if isinstance(w.get("attacker"), dict) else []
        dfd = _as_str_list((w.get("defender") or {}).get("participant")) if isinstance(w.get("defender"), dict) else []
        if player in att:
            out |= set(dfd)
        elif player in dfd:
            out |= set(att)
    rel = dip.get("active_relations") if isinstance(dip, dict) else None
    if isinstance(rel, dict):
        for tag, r in rel.items():
            if isinstance(r, dict) and isinstance(r.get("war_relation"), dict):
                out.add(str(tag))
    # 对方那边记的也要算（法国对德宣战时 war_relation 可能只写在法国的外交里）
    for tag, node in (root.get("countries") or {}).items():
        if tag == player or not isinstance(node, dict):
            continue
        d2 = node.get("diplomacy")
        r2 = (d2.get("active_relations") if isinstance(d2, dict) else None) or {}
        mine = r2.get(player) if isinstance(r2, dict) else None
        if isinstance(mine, dict) and isinstance(mine.get("war_relation"), dict):
            out.add(str(tag))
    return out


def from_save(path: str | Path, state_provs: dict[int, list[int]], tag_names: dict | None = None,
              root: dict | None = None, log=None) -> dict:
    """从存档建局势。`state_provs`：州 id → 省列表（terrain.GeoData 里就有）。
    `tag_names`：tag → 中文名（cache_parse/country_names.json 的 map）。解析整份档约 30–40 秒。"""
    log = log or (lambda m: None)
    t0 = time.time()
    root = root or P.load_save(path)
    player = str(root.get("player") or "")
    if not player:
        raise ValueError("存档里没有 player")
    tag_names = tag_names or {}
    # 归属：州的 owner 铺到每个省，再让 provinces 里的 controller 覆盖（被占领的省）
    ctrl: dict[int, str] = {}
    for sid, st in (root.get("states") or {}).items():
        if not isinstance(st, dict) or not st.get("owner"):
            continue
        try:
            provs = state_provs.get(int(sid)) or []
        except (TypeError, ValueError):
            provs = []
        owner = str(st["owner"])
        for p in provs:
            ctrl[int(p)] = owner
    vp: dict[int, int] = {}
    for k, v in (root.get("provinces") or {}).items():
        if not isinstance(v, dict):
            continue
        try:
            p = int(k)
        except (TypeError, ValueError):
            continue
        c = str(v.get("controller") or "")
        if c:
            ctrl[p] = c
        n = P.get_int(v, "victory_points", 0)
        if n > 0:
            vp[p] = n
    # 兵力
    dist: dict[int, dict[str, int]] = {}
    for tag, node in (root.get("countries") or {}).items():
        if not isinstance(node, dict):
            continue
        box = node.get("units")
        for div in P.as_list(box.get("division") if isinstance(box, dict) else None):
            if not isinstance(div, dict):
                continue
            p = P.get_int(div, "location", 0)
            if p:
                slot = dist.setdefault(p, {})
                slot[str(tag)] = slot.get(str(tag), 0) + 1
    # 友邦：阵营成员 + 附属国
    friends: set[str] = {player}
    for fac in P.as_list(root.get("faction")):
        if isinstance(fac, dict):
            members = _as_str_list(fac.get("members"))
            if player in members:
                friends |= set(members)
    dip = ((root.get("countries") or {}).get(player) or {}).get("diplomacy") or {}
    rel = dip.get("active_relations") if isinstance(dip, dict) else None
    if isinstance(rel, dict):
        for tag, r in rel.items():
            pup = r.get("puppet") if isinstance(r, dict) else None
            if isinstance(pup, dict) and str(pup.get("first") or "") == player:
                friends.add(str(tag))
    enemies = _wars_of(root, player, dip)
    tags = set(ctrl.values()) | {k for slot in dist.values() for k in slot} | friends | enemies
    names = {t: str(tag_names.get(t) or t) for t in tags}
    names.setdefault(player, str(tag_names.get(player) or player))
    player_name = names[player]
    nctrl = {p: names.get(c, c) for p, c in ctrl.items()}
    ndist = {p: {names.get(k, k): int(v) for k, v in slot.items()} for p, slot in dist.items()}
    friend = {names.get(t, t) for t in friends}
    enemy = {names.get(t, t) for t in enemies if t not in friends}
    ours = sorted(p for p, slot in ndist.items() if player_name in slot)
    total_us = sum(v for slot in ndist.values() for k, v in slot.items() if k in friend)
    total_them = sum(v for slot in ndist.values() for k, v in slot.items() if k not in friend)
    # 我方的集团军：哪个集团军的哪几个师在哪个省（作战计划里要写"以第 X 集团军 N 个师…"）
    army_at: dict[int, dict[str, int]] = {}
    armies: dict[str, dict] = {}
    try:
        from . import oob as _oob
        ob = _oob.build(root)
        groups = [a for g in (ob.get("army_groups") or []) for a in (g.get("armies") or [])] + list(ob.get("direct_armies") or [])
        for a in groups:
            nm = str(a.get("name") or "")
            if not nm:
                continue
            armies[nm] = {"divs": int(a.get("count") or 0), "provs": {}}
            for d in a.get("divisions") or []:
                pv = int(d.get("prov") or 0)
                if pv:
                    army_at.setdefault(pv, {})
                    army_at[pv][nm] = army_at[pv].get(nm, 0) + 1
                    armies[nm]["provs"][pv] = armies[nm]["provs"].get(pv, 0) + 1
    except Exception as exc:  # noqa: BLE001 编制读不出来只影响计划里的部队名
        log(f"集团军名册读不出来：{type(exc).__name__}: {exc}")
    log(f"存档局势：{len(nctrl)} 省有归属、{len(ndist)} 省有兵（友邦 {total_us} 师 / 其它 {total_them} 师），"
        f"阵营 {len(friend)} 国，交战国 {len(enemy)} 国，集团军 {len(armies)} 个（{time.time() - t0:.0f} 秒）")
    return {"source": "save", "player": player_name, "tag": player, "date": str(root.get("date") or ""),
            "army_at": army_at, "armies": armies,
            "names": names, "ctrl": nctrl, "dist": ndist, "friend": friend, "enemy": enemy,
            "vp": vp, "ours": ours, "total": {"us": total_us, "them": total_them}, "at": time.time()}


def _cname(cid_names: dict, c) -> str:
    """控制者可能是引擎 id（查表），也可能已经是显示名（存档局势）。"""
    if isinstance(c, str) and not c.lstrip("-").isdigit():
        return c
    return str(cid_names.get(c) or cid_names.get(str(c)) or f"国{c}")


def from_live(dist_by_name: dict, prov_ctrl: dict, cid_names: dict, friend: set[str], enemy: set[str],
              player_name: str, vp: dict | None = None, date_text: str = "") -> dict:
    """游戏开着时：把 reader 快照 / 引擎给的东西打包（国名已经是显示名）。"""
    ctrl = {int(p): (_cname(cid_names, c)) for p, c in (prov_ctrl or {}).items()}
    dist = {int(p): {str(k): int(v) for k, v in (slot or {}).items()} for p, slot in (dist_by_name or {}).items()}
    fr = {str(x) for x in friend} | {player_name}
    en = {str(x) for x in enemy if str(x) not in fr}
    ours = sorted(p for p, slot in dist.items() if player_name in slot)
    return {"source": "live", "player": player_name, "tag": "", "date": date_text,
            "names": {}, "ctrl": ctrl, "dist": dist, "friend": fr, "enemy": en,
            "vp": dict(vp or {}), "ours": ours,
            "total": {"us": sum(v for s in dist.values() for k, v in s.items() if k in fr),
                      "them": sum(v for s in dist.values() for k, v in s.items() if k not in fr)},
            "at": time.time()}


def date_cn(raw: str) -> str:
    """1939.8.14.12 → 1939年8月14日"""
    m = re.match(r"\s*(\d{4})\.(\d{1,2})\.(\d{1,2})", str(raw or ""))
    return f"{int(m.group(1))}年{int(m.group(2))}月{int(m.group(3))}日" if m else str(raw or "")


__all__ = ["date_cn", "from_live", "from_save"]
