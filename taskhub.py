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


def game_fingerprint() -> dict:
    """哪一局：游戏进程 pid + 进程启动时间（同 pid 不同启动时间 = 重开过）。游戏没开返回空。"""
    try:
        from . import gameguard as _gg
        pid = int(_gg._find_pid() or 0)
    except Exception:  # noqa: BLE001
        pid = 0
    if not pid:
        return {}
    started = 0
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            try:
                c, e, k, x = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
                if k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(x)):
                    started = ((c.dwHighDateTime << 32) | c.dwLowDateTime) // 10_000_000   # 1601 起的秒
            finally:
                k32.CloseHandle(h)
    except Exception:  # noqa: BLE001 拿不到启动时间就只认 pid
        started = 0
    return {"pid": pid, "started": started}


class TaskHub:
    def __init__(self, plugin, data_dir: Path, log=None, lock_key: str = "F11",
                 tasks_key: str = "F12", chat_width: int = 380, tasks_width: int = 330) -> None:
        self._p = plugin
        self._log = log or (lambda msg: None)
        self.chat = HudWindow("命令窗 · 按住 F7 说话", width=chat_width, anchor="right",
                              max_lines=8, log=self._log, class_name="NekoHoi4HudChat")
        self.win = HudWindow("任务窗", width=tasks_width, anchor="left",
                             max_lines=10, log=self._log, class_name="NekoHoi4HudTasks")
        self._fp_checked = False          # 0.17.8：局的指纹核对过没有
        self.enemy_line = ""               # 0.17.8：最近一条敌情变化（任务窗首行）
        self.enemy_line = ""               # 0.17.8：最近一条敌情变化（任务窗首行）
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

    def begin_step(self, title: str) -> None:
        """画前线那种多步命令：先在任务窗挂一步「执行中」，命令自己 finish_step。"""
        try:
            self.tasks.begin("step", title, notify=False)
            self.refresh_tasks()
        except Exception as exc:  # noqa: BLE001
            self._log(f"步骤登记失败：{type(exc).__name__}: {exc}")

    def finish_step(self, title: str, note: str = "", status: str = "done") -> None:
        for r in self.tasks.rows(20, status="running"):
            if r["kind"] == "step" and r["title"] == title:
                self.tasks.finish(r["id"], status, note=note)
                break
        self.refresh_tasks()

    def enemy_changed(self, line: str) -> None:
        """敌情监控：命令窗推一行，任务窗首行换成它。"""
        self.enemy_line = line
        self.chat.add_line("sys", line)
        self.refresh_tasks()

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
        import time as _t
        # 0.17.8（用户定的）：任务窗是给她/用户查的——只列**未完成**的命令、带已打时长；
        # 刚完成（2 分钟内）的打勾显示一会儿再淡出
        rows = [r for r in self.tasks.rows(30) if r["status"] == "running"
                or (r["status"] == "done" and _t.time() - float(r.get("done_at") or 0) < 120)]
        rows = [r for r in rows if r.get("kind") != "step" or r["status"] == "running"]
        lines = []
        for r in rows:
            mark = {"running": "▶", "done": "✓", "failed": "✗", "stopped": "■"}.get(r["status"], "·")
            prog = f" {r['progress']}/{r['total']}" if r["total"] > 1 else ""
            mins = int(r.get("elapsed") or 0) // 60
            dur = f" · 已 {mins} 分钟" if r["status"] == "running" and mins >= 1 else ""
            note = f" · {r['note']}" if r.get("note") else ""
            lines.append(("task" if r["status"] == "running" else "muted",
                          f"{mark} {r['kind_cn']} {r['title']}{prog}{dur}{note}"))
        if self.enemy_line:
            lines.insert(0, ("sys", self.enemy_line))
        if self.enemy_line:
            lines.insert(0, ("sys", self.enemy_line))
        if not lines:
            lines = [("muted", "还没有任务"),
                     ("muted", "她执行「进攻 / 推进 / 调兵 / 画前线」后会列在这里，"),
                     ("muted", "做完了在这里打勾，并在命令窗叫你。")]
        s = self.tasks.summary()
        self.win.set_lines(lines, status=f"执行中 {s['running']} · 完成 {s['done']}" +
                           (f" · 失败 {s['failed']}" if s["failed"] else ""))

    # ── 每 10 秒核对 ────────────────────────────

    def _run_ticker(self) -> None:
        self._confirm_game()
        while not self._stop.wait(10.0):
            try:
                self._confirm_game()
                self.tick()
            except Exception as exc:  # noqa: BLE001 盯任务的线程不能死
                self._log(f"任务核对出错：{type(exc).__name__}: {exc}")

    def _confirm_game(self) -> None:
        """0.17.8：游戏连上后把局的指纹告诉清单——同一局接着盯，换局就把上一把归档、任务窗清空。"""
        if self._fp_checked and not self.tasks.resume_pending:
            return
        fp = game_fingerprint()
        if not fp.get("pid"):
            return
        self._fp_checked = True
        try:
            res = self.tasks.set_game(fp)
        except Exception as exc:  # noqa: BLE001
            self._log(f"核对局的指纹失败：{type(exc).__name__}: {exc}")
            return
        if res == "archived":
            archived = sum(1 for r in self.tasks.rows(100, status="stopped") if (r.get("meta") or {}).get("archived"))
            self.sys(f"换了局：上一局的 {archived} 条命令已归档，任务窗清空")
        elif res == "resumed":
            self.sys("同一局：接着盯上次没完成的命令")
        self.refresh_tasks()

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

    def nudge(self, t: tasks_mod.Task, kind: str = "done", newly: list | None = None) -> bool:
        #" kind="progress" + newly = 这轮新拿下的省（只在拿下了时叫）；"done" = 任务全部完成
        """任务完成 → 叫她：她的模型看一眼通报，说一句下一步，拟出令就由我们照着做（0.17.6）。

        以前是 route.push（以为宿主会跑完整一轮）——其实只会让陪聊会话接一句嘴。
        现在走 author-managed：通报进去，她的话出来；control.command 有令就交给解析器执行，
        这样「推进一格完成 → 她接着下令」才真的接得上。
        """
        from . import voicebrain
        kind_cn = tasks_mod.KIND_CN.get(t.kind, t.kind)
        namer = None
        try:
            namer = self._p._place_namer()
        except Exception:  # noqa: BLE001
            namer = None

        def pn(p) -> str:
            try:
                return namer(int(p)) if namer else f"省{p}"
            except Exception:  # noqa: BLE001
                return f"省{p}"
        s = self.tasks.summary()
        if kind == "progress" and newly:
            # 0.17.8：只在拿下了新省时叫——报这轮拿下哪些、那里现在有几个师、未完成还有几条
            got = "、".join(pn(p) for p in newly[:6])
            here = self._p._our_troops_in([int(p) for p in newly])
            enemy = self._p._enemy_front_summary(self._p._enemy_watch.last
                                                 if self._p._enemy_watch is not None else None)
            text = (f"【参谋部通报·不是玩家】这轮拿下：{got}"
                    + (f"，这些省现在有我方 {here} 个师" if here else "")
                     + f"。{enemy}。未完成的命令还有 {s['running']} 条（hoi4_tasks 查看）。")
            # 0.18.0：带上薄弱点——她拿这个决定往哪推（战术行动直接打，战役先出图）
            try:
                weak = self._p._weak_points_line()
            except Exception:  # noqa: BLE001
                weak = ""
            text += weak + "腾出来的师往纵深推、还是增援还在打的地方，请下令。"
        else:
            note = t.note or "完成了"
            text = (f"【参谋部通报·不是玩家】{kind_cn}「{t.title}」{note}。"
                    f"未完成的命令还有 {s['running']} 条。能拿的已经拿了，下一步你定。")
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
