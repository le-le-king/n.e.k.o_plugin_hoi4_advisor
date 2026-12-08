"""敌情图（0.17.8）：按前线段列敌省逐格兵力、对面我方兵力、敌人纵深预备队，每 5 秒比对变化。

用户 12-06 晚的要求：
> 那你应该给她一个敌情图，然后在画前线的时候任务栏显示加载这个敌情图，
> 并且敌方出现的兵力部署改变每五秒告知一次。

数据全是现成的：reader 快照里有全服每个国家的每个师在哪个省（DLL 那边是分布表 `units_by_prov`），
版图有每省归谁控制。以前她只能"伸手摸一圈"（自己部队隔壁的敌省），纵深两眼一抹黑。

本模块只有纯函数 + 一个比对器，拿数据的事交给插件（`_enemy_front_compute`）：
- `enemy_front(...)`：算一张敌情图（段 → 逐格 → 小结）；
- `diff_front(prev, cur)`：两张图之间变了什么（段级增减、新出现的接壤敌省）；
- `FrontWatcher`：每 5 秒算一次、比一次，变了就回调（给命令窗 / 任务窗 / 叫她）。

段的划分：敌省里**挨着我方/友邦控制省**的那些，按相邻关系连成几块，一块一段，段名 = 国名 + 该段
敌军最多的那个省名（「波兰·克拉科夫段」）。不依赖引擎的前线对象，换局、重画线都不受影响。
"""

from __future__ import annotations

import threading
import time
from collections import deque

DEPTH = 3            # 敌人纵深往里数几格
WATCH_INTERVAL = 5.0  # 每隔几秒比对一次


def _safe_int_name(names: dict, c) -> str:
    try:
        return names.get(int(c))
    except (TypeError, ValueError):
        return None


def enemy_front(dist: dict, ctrl: dict, names: dict, friend: set[str], adj: dict,
                ours: set[int], depth: int = DEPTH) -> dict:
    """一张敌情图。

    dist   {省: {国名: 师数}}（全服分布表，按国名）
    ctrl   {省: 控制国序号}      names {序号: 国名}
    friend 友邦国名集合（含我们） adj {省: [邻省]}  ours 我方有兵的省
    返回 {"sections": [{name, country, rows: [{prov, name?, country, enemy, facing, reserve}],
                        enemy_total, facing_total, reserve_total}],
          "enemy_total", "facing_total", "reserve_total", "border": [省...]}
    """
    def owner_name(p: int) -> str:
        c = ctrl.get(int(p))
        if c is None:
            return ""
        if isinstance(c, str) and not c.lstrip("-").isdigit():
            return c                      # 调用方给的是显示名（存档局势 / dist_by_name）
        return str(names.get(c) or names.get(str(c)) or (_safe_int_name(names, c)) or f"国{c}")

    def is_friend_prov(p: int) -> bool:
        nm = owner_name(p)
        if nm and nm in friend:
            return True
        # 没有控制者信息（版图缺这格）：看有没有友邦的兵站着
        slot = dist.get(int(p)) or {}
        return bool(slot) and all(str(k) in friend for k in slot)

    def troops(p: int, side: str) -> int:
        slot = dist.get(int(p)) or {}
        if side == "enemy":
            return sum(int(v) for k, v in slot.items() if str(k) not in friend)
        return sum(int(v) for k, v in slot.items() if str(k) in friend)

    # 1. 接壤敌省：挨着我方/友邦省（或我方有兵的省）的非友邦省
    friend_provs = {int(p) for p in set(ctrl) | set(dist) if is_friend_prov(p)} | {int(p) for p in ours}
    border: dict[int, dict] = {}
    for fp in friend_provs:
        for nb0 in adj.get(fp) or ():
            nb = int(nb0)
            if nb in friend_provs or is_friend_prov(nb):
                continue
            slot = dist.get(nb) or {}
            if not slot and not owner_name(nb):
                continue                    # 既没兵也不知道归谁：不算
            row = border.setdefault(nb, {"prov": nb, "country": owner_name(nb), "enemy": 0, "facing": 0})
            row["enemy"] = troops(nb, "enemy")
            row["facing"] += troops(fp, "friend")
            if not row["country"]:
                row["country"] = next((str(k) for k in slot if str(k) not in friend), row["country"])

    # 2. 按相邻关系把接壤敌省连成段
    prov_names: dict[int, str] = {}
    sections: list[dict] = []
    seen: set[int] = set()
    for start in sorted(border):
        if start in seen:
            continue
        comp: list[int] = []
        q = deque([start])
        seen.add(start)
        while q:
            p = q.popleft()
            comp.append(p)
            for nb0 in adj.get(p) or ():
                nb = int(nb0)
                if nb in border and nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        rows = []
        for p in comp:
            b = border[p]
            rows.append({"prov": p, "name": prov_names.get(p, ""), "country": b["country"],
                         "enemy": b["enemy"], "facing": b["facing"]})
        # 纵深：整段一起往里走 depth 格（只走敌省）。第 1 格 = 二线（随时能补上来），
        # 第 2 格起 = 预备队。整段一起算，不按格重复累加
        second_line = 0
        reserve_total = 0
        visited = set(comp)
        frontier = list(comp)
        for hop in range(1, depth + 1):
            nxt = []
            for x in frontier:
                for nb0 in adj.get(x) or ():
                    nb = int(nb0)
                    if nb in visited or nb in friend_provs or is_friend_prov(nb):
                        continue
                    visited.add(nb)
                    nxt.append(nb)
                    if hop == 1:
                        second_line += troops(nb, "enemy")
                    else:
                        reserve_total += troops(nb, "enemy")
            frontier = nxt
            if not frontier:
                break
        rows.sort(key=lambda r: (-r["enemy"], r["prov"]))
        countries = sorted({r["country"] for r in rows if r["country"]})
        # 段以**敌军最多的那国**命名（12-08 真机：法瑞卢三国的一段被叫成「卢森堡段」）
        country = max(countries, key=lambda c: sum(r["enemy"] for r in rows if r["country"] == c)) if countries else "敌军"
        sections.append({"country": country, "countries": countries, "rows": rows,
                         "enemy_total": sum(r["enemy"] for r in rows),
                         "facing_total": sum(r["facing"] for r in rows),
                         "second_line": second_line, "reserve_total": reserve_total,
                         "provs": sorted(comp)})
    sections.sort(key=lambda s: -s["enemy_total"])
    return {"sections": sections,
            "enemy_total": sum(s["enemy_total"] for s in sections),
            "facing_total": sum(s["facing_total"] for s in sections),
            "second_line": sum(s["second_line"] for s in sections),
            "reserve_total": sum(s["reserve_total"] for s in sections),
            "border": sorted(border), "at": time.time()}


def label_sections(pic: dict, namer=None) -> None:
    """给每段起名：「国名·敌军最多的省名段」（名字表由调用方给）。"""
    for s in pic.get("sections") or []:
        top = next((r for r in s["rows"] if r["enemy"] > 0), s["rows"][0] if s["rows"] else None)
        pn = ""
        if top and namer:
            try:
                pn = str(namer(int(top["prov"])) or "")
                top["name"] = pn
            except Exception:  # noqa: BLE001
                pn = ""
        s["name"] = f"{s['country']}·{pn}段" if pn else f"{s['country']}段"


def diff_front(prev: dict | None, cur: dict) -> dict:
    """两张敌情图之间：哪格敌军增减、哪格是新出现的接壤、哪格不再接壤。"""
    out = {"changes": [], "new_border": [], "gone_border": [], "section_delta": {}, "at": cur.get("at")}
    cur_rows = {r["prov"]: r for s in cur.get("sections") or [] for r in s["rows"]}
    if not prev:
        return out
    prev_rows = {r["prov"]: r for s in prev.get("sections") or [] for r in s["rows"]}
    for p, r in cur_rows.items():
        was = prev_rows.get(p)
        if was is None:
            out["new_border"].append(r)
            continue
        d = int(r["enemy"]) - int(was["enemy"])
        if d:
            out["changes"].append(dict(r, delta=d, before=int(was["enemy"])))
    for p, r in prev_rows.items():
        if p not in cur_rows:
            out["gone_border"].append(r)
    # 段级增减：按国名归并（段名会随省名变，国名稳定）
    by_country: dict[str, int] = {}
    for r in out["changes"]:
        by_country[r["country"]] = by_country.get(r["country"], 0) + int(r["delta"])
    for r in out["new_border"]:
        by_country[r["country"]] = by_country.get(r["country"], 0) + int(r["enemy"])
    for r in out["gone_border"]:
        by_country[r["country"]] = by_country.get(r["country"], 0) - int(r["enemy"])
    out["section_delta"] = by_country
    return out


def format_change_line(d: dict, when: str = "") -> str:
    """「敌情 22:10：波兰 埃尔宾对面 5→7（+2）；新接壤：但泽（3 师）」"""
    bits = []
    for r in d.get("changes") or []:
        bits.append(f"{r['country']} {r.get('name') or ('省' + str(r['prov']))} 对面 {r['before']}→{r['enemy']}"
                    f"（{'+' if r['delta'] > 0 else ''}{r['delta']}）")
    for r in d.get("new_border") or []:
        bits.append(f"新接壤：{r['country']} {r.get('name') or ('省' + str(r['prov']))}（{r['enemy']} 师）")
    for r in d.get("gone_border") or []:
        bits.append(f"不再接壤：{r.get('name') or ('省' + str(r['prov']))}")
    if not bits:
        return ""
    return (f"敌情 {when}：" if when else "敌情：") + "；".join(bits[:6]) + ("…" if len(bits) > 6 else "")


def alert_worthy(d: dict, threshold: int) -> bool:
    """要不要叫她：某国净变化 ≥ threshold 师，或出现新的接壤敌省。"""
    if d.get("new_border"):
        return True
    return any(abs(int(v)) >= int(threshold) for v in (d.get("section_delta") or {}).values())


class FrontWatcher:
    """每 5 秒算一张敌情图、和上一张比，变了就回调。"""

    def __init__(self, compute, on_change=None, on_alert=None, log=None,
                 interval: float = WATCH_INTERVAL, threshold: int = 3,
                 alert_gap: float = 30.0) -> None:
        self._compute = compute                 # () -> (pic, d)  已比对好
        self._on_change = on_change             # (pic, d, line) -> None  命令窗/任务窗
        self._on_alert = on_alert               # (pic, d, line) -> None  叫她
        self._log = log or (lambda m: None)
        self._interval = float(interval)
        self._threshold = int(threshold)
        self._alert_gap = float(alert_gap)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last: dict | None = None
        self.last_diff: dict | None = None
        self.last_change_at = 0.0
        self.last_alert_at = 0.0
        self.last_line = ""
        self.errors = 0

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="hoi4-enemyfront")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def set_threshold(self, n: int) -> None:
        self._threshold = max(0, int(n))

    def check(self) -> dict | None:
        """算一次并比对（线程里每 5 秒一次；也给「画前线」和工具直接用）。"""
        pic = self._compute()
        if pic is None:
            # 算不出（没进档/不知道玩哪国）就把上一张忘掉：下一张是"第一张"，不拿它和过时的图比
            self.last = None
            return None
        d = diff_front(self.last, pic)
        self.last, self.last_diff = pic, d
        if not self.last_change_at:
            self.last_change_at = time.time()
        line = format_change_line(d, time.strftime("%H:%M")) if d else ""
        if line:
            self.last_line = line
            self.last_change_at = time.time()
            if self._on_change:
                try:
                    self._on_change(pic, d, line)
                except Exception as exc:  # noqa: BLE001
                    self._log(f"敌情图回调出错：{type(exc).__name__}: {exc}")
            if self._on_alert and alert_worthy(d, self._threshold) \
                    and time.time() - self.last_alert_at >= self._alert_gap:
                self.last_alert_at = time.time()
                try:
                    self._on_alert(pic, d, line)
                except Exception as exc:  # noqa: BLE001
                    self._log(f"敌情叫她出错：{type(exc).__name__}: {exc}")
        return pic

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.check()
                self.errors = 0
            except Exception as exc:  # noqa: BLE001 监控线程不能死
                self.errors += 1
                if self.errors <= 3:
                    self._log(f"敌情图算不出来：{type(exc).__name__}: {exc}")

    def status(self) -> dict:
        s = self.last or {}
        return {"alive": self._thread is not None and self._thread.is_alive(),
                "interval": self._interval, "threshold": self._threshold,
                "sections": len(s.get("sections") or []),
                "enemy_total": s.get("enemy_total", 0),
                "facing_total": s.get("facing_total", 0),
                "reserve_total": s.get("reserve_total", 0),
                "last_change": self.last_line, "last_change_at": self.last_change_at,
                "errors": self.errors}


__all__ = ["DEPTH", "WATCH_INTERVAL", "FrontWatcher", "alert_worthy", "diff_front",
           "enemy_front", "format_change_line", "label_sections"]
