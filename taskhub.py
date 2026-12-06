"""把「任务清单」「两个浮窗」「叫她」接在一起（0.17.0）。

插件只管三件事：
  hub.register(kind, title, targets=..., meta=...)   每道会动部队的命令登记一条任务
  hub.on_turn(kind, text, reply, err)                 按住说话的一轮：命令窗里多两行
  hub.start()/stop()
其余（每 10 秒核对任务、完成后叫她、刷新任务窗、F11 锁、F12 开关任务窗）都在这里。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from . import tasks as tasks_mod
from .hud import HudWindow


class TaskHub:
    def __init__(self, plugin, data_dir: Path, log=None, lock_key: str = "F11",
                 tasks_key: str = "F12", chat_width: int = 380, tasks_width: int = 330) -> None:
        self._p = plugin
        self._log = log or (lambda msg: None)
        self.chat = HudWindow("命令窗 · 按住 F7 说话", width=chat_width, anchor="right",
                              max_lines=8, log=self._log, class_name="NekoHoi4HudChat")
        self.win = HudWindow("任务窗", width=tasks_width, anchor="left",
                             max_lines=10, log=self._log, class_name="NekoHoi4HudTasks")
        self.tasks = tasks_mod.TaskRegistry(data_dir, log=self._log,
                                            on_change=self.refresh_tasks, nudge=self.nudge)
        self._lock_key = lock_key
        self._tasks_key = tasks_key
        self._ticker: threading.Thread | None = None
        self._stop = threading.Event()
        self._chain = ""            # 用户亲口下的命令算一条链；叫她之后她下的命令算同一条链
        self._chain_at = 0.0
        self._ours_id = 0
        self._ours_at = 0.0

    # ── 生命周期 ────────────────────────────────

    def start(self) -> None:
        if not self.chat.start():
            self._log("命令窗没起来，任务清单照样跑（只是看不见）")
            return
        self.win.start()
        self.chat.add_line("muted", "按住 F7 说话；F11 锁定/解锁，F9 开关任务窗")
        self.refresh_tasks()
        self.chat.add_hotkey(self._lock_key, self._toggle_lock)
        self.chat.add_hotkey(self._tasks_key, self._toggle_tasks)
        self._stop.clear()
        self._ticker = threading.Thread(target=self._run_ticker, daemon=True, name="hoi4-tasks")
        self._ticker.start()

    def stop(self) -> None:
        self._stop.set()
        self.chat.stop()
        self.win.stop()

    # ── 登记 ────────────────────────────────────

    def new_chain(self) -> None:
        """用户亲口下了一道命令：开一条新的「叫她」链。"""
        self._chain = self.tasks.new_chain()
        self._chain_at = time.time()

    def register(self, kind: str, title: str, targets=None, meta: dict | None = None,
                 detail: str = "", notify: bool | None = None) -> None:
        # 0.17.7：同一道令（同 kind、同一组目标省）还在执行中就不重复登记——12-06 真机
        # 两句「进攻」登记了两条一模一样的任务，一条 6/6 完成叫了她，另一条 5/6 卡死
        want = sorted({int(t) for t in (targets or []) if str(t).isdigit() or isinstance(t, int)})
        for r in self.tasks.rows(50, status="running"):
            if r["kind"] != kind:
                continue
            have = sorted({int(t) for t in (r.get("targets") or [])})
            if have and want and (have == want or set(want) <= set(have)):
                self.sys(f"这道令已经在执行中（{r['title']}），不重复登记")
                return
        chain = self._chain if (self._chain and time.time() - self._chain_at < 6 * 3600) else ""
        self.tasks.begin(kind, title, detail=detail, targets=targets, meta=meta,
                         notify=notify, chain=chain)
        self.chat.add_line("task", f"{tasks_mod.KIND_CN.get(kind, kind)}：{title}")

    def mark(self, title: str, note: str = "", status: str = "done") -> None:
        """已经办完的事（画线、接管……）：只留档。"""
        self.tasks.begin("other", title, detail=note, notify=False)
        self.tasks.rows(1)

    # ── 按住说话的一轮 ──────────────────────────

    def on_turn(self, kind: str, text: str, reply: str, err: str) -> None:
        if text:
            self.chat.add_line("me", text)
        if reply:
            self.chat.add_line("her" if kind != "order" else "task", reply)
        elif err:
            self.chat.add_line("warn", err)
        # 用户亲口说了话 = 新的一条链
        if text:
            self.new_chain()

    def sys(self, text: str) -> None:
        self.chat.add_line("sys", text)

    # ── 窗口控制 ────────────────────────────────

    def _toggle_lock(self) -> None:
        locked = self.chat.toggle_lock()
        self.win.set_locked(locked)

    def _toggle_tasks(self) -> None:
        self.win.toggle_visible()

    def set_locked(self, locked: bool) -> None:
        self.chat.set_locked(locked)
        self.win.set_locked(locked)

    def set_tasks_visible(self, visible: bool) -> None:
        if visible:
            self.win.show()
        else:
            self.win.hide()

    def refresh_tasks(self) -> None:
        rows = self.tasks.rows(10)
        lines = []
        for r in rows:
            mark = {"running": "▶", "done": "✓", "failed": "✗", "stopped": "■"}.get(r["status"], "·")
            prog = f" {r['progress']}/{r['total']}" if r["total"] > 1 else ""
            note = f" · {r['note']}" if r.get("note") else ""
            lines.append(("task" if r["status"] == "running" else "muted",
                          f"{mark} {r['kind_cn']} {r['title']}{prog}{note}"))
        if not lines:
            lines = [("muted", "还没有任务"),
                     ("muted", "她执行「进攻 / 推进 / 调兵 / 画前线」后会列在这里，"),
                     ("muted", "做完了在这里打勾，并在命令窗叫你。")]
        s = self.tasks.summary()
        self.win.set_lines(lines, status=f"执行中 {s['running']} · 完成 {s['done']}" +
                           (f" · 失败 {s['failed']}" if s["failed"] else ""))

    # ── 每 10 秒核对 ────────────────────────────

    def _run_ticker(self) -> None:
        while not self._stop.wait(10.0):
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 盯任务的线程不能死
                self._log(f"任务核对出错：{type(exc).__name__}: {exc}")

    def _ours(self) -> int:
        """玩家国家序号（缓存 5 分钟）。"""
        if self._ours_id and time.time() - self._ours_at < 300:
            return self._ours_id
        live = self._p._live()
        hint = self._p._player_hint()
        want = hint.get("name") or hint.get("tag") or ""
        loc = live.locate_named(want) if want else None
        addr = ((loc.get("addr") if isinstance(loc, dict) else loc) or 0) if loc else 0
        if not addr:
            return 0
        ag = live.connect()
        try:
            self._ours_id = int(ag.d(addr + 0x18))
            self._ours_at = time.time()
        finally:
            ag.close()
        return self._ours_id

    def tick(self) -> None:
        if not self.tasks.rows(50, status="running"):
            return
        live = self._p._live()
        cm = live.control_map(peek_only=True, max_stale=900.0) or {}
        prov_ctrl = {int(k): int(v) for k, v in (cm.get("prov_ctrl") or {}).items()}
        ours = self._ours()
        need_units = any(t["kind"] == "move" for t in self.tasks.rows(50, status="running"))
        prov_units: dict[int, int] = {}
        if need_units and ours:
            try:
                rd = getattr(live, "reader", None)
                ubp = (rd.units_by_prov() if rd is not None and rd.enabled() else None)
                if ubp is None:
                    # DLL 那边的键是国家地址
                    ubp = live.units_by_prov(peek_only=True) or {}
                    for prov, sides in ubp.items():
                        n = sum(int(c) for a, c in (sides or {}).items()
                                if self._addr_country(a) == ours)
                        if n:
                            prov_units[int(prov)] = n
                else:
                    # reader 快照的键是国家序号
                    for prov, sides in ubp.items():
                        n = sum(int(c) for cid, c in (sides or {}).items() if int(cid) == ours)
                        if n:
                            prov_units[int(prov)] = n
            except Exception as exc:  # noqa: BLE001
                self._log(f"读驻地分布失败：{type(exc).__name__}: {exc}")
        self.tasks.tick(prov_ctrl or None, ours, prov_units)

    def _addr_country(self, addr: int) -> int:
        try:
            ag = self._p._live().connect()
            try:
                return int(ag.d(int(addr) + 0x18))
            finally:
                ag.close()
        except Exception:  # noqa: BLE001
            return -1

    # ── 叫她 ────────────────────────────────────

    def nudge(self, t: tasks_mod.Task) -> bool:
        """任务完成 → 叫她：她的模型看一眼通报，说一句下一步，拟出令就由我们照着做（0.17.6）。

        以前是 route.push（以为宿主会跑完整一轮）——其实只会让陪聊会话接一句嘴。
        现在走 author-managed：通报进去，她的话出来；control.command 有令就交给解析器执行，
        这样「推进一格完成 → 她接着下令」才真的接得上。
        """
        from . import voicebrain
        kind_cn = tasks_mod.KIND_CN.get(t.kind, t.kind)
        note = t.note or "完成了"
        stuck = [int(p) for p in (t.meta.get("stuck") or []) if str(p).lstrip("-").isdigit()]
        stuck_txt = ""
        if stuck:
            namer = None
            try:
                namer = self._p._place_namer()
            except Exception:  # noqa: BLE001
                namer = None
            names = []
            for p in stuck[:6]:
                try:
                    names.append(namer(int(p)) if namer else f"省{p}")
                except Exception:  # noqa: BLE001
                    names.append(f"省{p}")
            stuck_txt = "没打下来的是：" + "、".join(names) + "。"
        failed = t.status == "failed"
        text = (f"【参谋部通报·不是玩家】{kind_cn}「{t.title}」{note}。{stuck_txt}"
                + ("一个省都没拿下来——是增兵、换方向还是停下来等玩家，请拿主意。"
                   if failed else
                   "能拿的已经拿了。请决定下一步：继续压、换个方向，或者停下来等玩家。"))
        route = self._p._ensure_route()
        was_active = bool(route.status().get("route_active"))
        if not route.start():
            self.sys(f"想叫她，但游戏路由没接上：{route.status().get('route_error')}")
            return False
        reply, err, cmd = "", "", ""
        try:
            got = route.author_chat(self._p._nudge_brain(text), event={"type": "task_done", "text": text})
            cmd = voicebrain.extract_command(got.get("control"), got.get("line"))
            reply = voicebrain.clean_line(got.get("line"), cmd)
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        finally:
            if not was_active:
                try:
                    route.end()
                except Exception:  # noqa: BLE001
                    pass
        if reply:
            self.chat.add_line("her", reply)
            try:
                route.speak(reply)
            except Exception as exc:  # noqa: BLE001
                self._log(f"叫她的话没能念出来：{exc}")
        if cmd:
            try:
                res = self._p._voice_order(cmd)
            except Exception as exc:  # noqa: BLE001
                res = {"ok": False, "say": f"{type(exc).__name__}: {exc}"}
            if res and res.get("ok"):
                self.chat.add_line("task", f"她接着下令：{cmd} → {res.get('say', '')}")
                self.sys(f"她接着下令：{cmd}")
            else:
                self.sys(f"她拟的令没做成：{cmd}（{(res or {}).get('say', '')}）")
        self.sys(f"叫她了：{kind_cn}「{t.title}」{note}" + (f"｜{err}" if err else ""))
        return True

    # ── 状态 ────────────────────────────────────

    def status(self) -> dict:
        return {"chat": self.chat.status(), "tasks_win": self.win.status(),
                "tasks": self.tasks.summary(),
                "lock_key": self._lock_key, "tasks_key": self._tasks_key}
