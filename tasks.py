"""她的任务清单（0.17.0）：每道会动部队的命令登记一条任务，后台核对完成情况，完成后叫她。

为什么要有它（用户 12-05 晚的要求）：打游戏时命令她进攻，部队压上一格之后就不动了——
下一句要等用户再开口。现在每道命令都是一条任务：执行中 / 完成 / 失败，任务窗口里看得见；
任务完成时插件主动「叫」她一下（把一条参谋部通报送进对话，宿主会跑完整的一轮，
她可以接着下命令或者调整）。叫的次数有上限、有间隔，不会自己转个不停。

任务 kinds：
  attack     全线进攻（take_command action=attack）：targets = 压上去的那些省号；全部归我方 = 完成
  advance    推一格：targets = [目标省]；目标省归我方 = 完成
  offensive  进攻线（哨兵一格一格往下走）：targets = 线上待取的省；完成标志由命令自己报
  move       调兵（hoi4_move_units）：targets = [(省号, 师数)]；目的地我方驻军 ≥ 师数 = 完成
  other      其它（画线、接管……）：登记即完成，只留档
  step       步骤（画前线 · 加载敌情图）：任务窗显示「执行中」直到命令自己收口，不核对、不叫
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path

STATUS_CN = {"running": "执行中", "done": "完成", "failed": "失败", "stopped": "已停"}
KIND_CN = {"attack": "全线进攻", "advance": "推一格", "offensive": "进攻线", "step": "步骤",
           "move": "调兵", "other": "命令"}


class Task:
    __slots__ = ("id", "kind", "title", "detail", "targets", "meta", "notify",
                 "status", "created", "updated", "done_at", "total", "progress",
                 "note", "nudges", "last_nudge", "chain", "last_progress", "_pending_event")

    def __init__(self, kind: str, title: str, detail: str = "", targets=None,
                 meta: dict | None = None, notify: bool = True, chain: str = "") -> None:
        self.id = uuid.uuid4().hex[:8]
        self.kind = kind
        self.title = title
        self.detail = detail or ""
        self.targets = list(targets or [])
        self.meta = dict(meta or {})
        self.notify = bool(notify)
        self.status = "running"
        self.created = time.time()
        self.updated = self.created
        self.done_at = 0.0
        self.total = max(1, len(self.targets))
        self.progress = 0
        self.note = ""
        self.nudges = 0
        self.last_nudge = 0.0
        self.chain = chain  # 同一条「叫她」链上的任务共用一个 id，用来数叫了几次
        self.last_progress = self.created   # 上一次进度变化
        self._pending_event = None

    def to_dict(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "kind_cn": KIND_CN.get(self.kind, self.kind),
            "title": self.title, "detail": self.detail,
            "status": self.status, "status_cn": STATUS_CN.get(self.status, self.status),
            "progress": self.progress, "total": self.total,
            "note": self.note, "nudges": self.nudges,
            "created": int(self.created), "updated": int(self.updated),
            "last_progress": int(self.last_progress),
            "elapsed": int(time.time() - self.created),
            "targets": self.targets[:40], "meta": self.meta,
        }


class TaskRegistry:
    """线程安全。`tick(prov_ctrl, ours_id, prov_units)` 每 10 秒左右调一次。"""

    def __init__(self, data_dir: Path, log=None, on_change=None, nudge=None,
                 max_chain_nudges: int = 30, nudge_gap: float = 20.0, ttl: float = 1800.0,
                 stall_s: float = 180.0, fail_s: float = 300.0) -> None:
        self._dir = Path(data_dir)
        self._log = log or (lambda msg: None)
        self._on_change = on_change
        self._nudge = nudge            # callable(task) -> bool  叫到了没有
        self._max_chain = max_chain_nudges
        self._gap = nudge_gap
        self._ttl = ttl
        # 0.17.7：啃不动的省不再拖住整条任务——进度 stall_s 秒没变就按「打到这里为止」收口并叫她；
        # 一个都没打下来、fail_s 秒过了也收口（失败）并叫她。用户 12-06 真机：6 个省里 1 个
        # 啃了半小时，任务永远「执行中」，她一次都没被叫。
        self._stall_s = float(stall_s)
        self._fail_s = float(fail_s)
        self._lock = threading.Lock()
        self._tasks: list[Task] = []
        self._chain_nudges: dict[str, int] = {}
        self._last_any_nudge = 0.0
        self._file_game: dict = {}         # 文件里记的局指纹（pid + 进程启动时间）
        self._resume_state = "ok"          # pending = 上次的 running 还没确认是不是这一局
        self._load()

    # ── 存档 ────────────────────────────────────

    def _path(self) -> Path:
        return self._dir / "tasks.json"

    def _load(self) -> None:
        try:
            raw = json.loads(self._path().read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 没有就读不到
            return
        for row in raw.get("tasks") or []:
            try:
                t = Task(row.get("kind") or "other", row.get("title") or "",
                         row.get("detail") or "", row.get("targets") or [],
                         row.get("meta") or {}, bool(row.get("notify", True)),
                         row.get("chain") or "")
                t.id = row.get("id") or t.id
                t.status = row.get("status") or "stopped"
                t.created = float(row.get("created") or time.time())
                t.updated = float(row.get("updated") or t.created)
                t.done_at = float(row.get("done_at") or 0)
                t.progress = int(row.get("progress") or 0)
                t.note = row.get("note") or ""
                t.nudges = int(row.get("nudges") or 0)
                t.last_progress = float(row.get("last_progress") or row.get("updated") or t.created)
                if t.status == "running":
                    # 0.17.8：上次「执行中」的先挂起——同一局（指纹一致）才接着盯，
                    # 换了局就归档。以前无条件接着盯，用户开新局还能看见上一把的
                    t.status = "running"
                self._tasks.append(t)
            except Exception:  # noqa: BLE001 坏行丢掉
                continue
        self._chain_nudges = dict(raw.get("chain_nudges") or {})
        self._file_game = dict(raw.get("game") or {})
        self._resume_state = "pending" if any(t.status == "running" for t in self._tasks) else "ok"

    def _save(self) -> None:
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            rows = [t.to_dict() for t in self._tasks[-200:]]
            for t, row in zip(self._tasks[-200:], rows):
                row["chain"] = t.chain
                row["done_at"] = t.done_at
            tmp = self._path().with_suffix(".tmp")
            tmp.write_text(json.dumps({"tasks": rows, "chain_nudges": self._chain_nudges,
                                       "game": self._file_game},
                                      ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._path())
        except Exception as exc:  # noqa: BLE001 存不下不影响运行
            self._log(f"任务清单存盘失败：{type(exc).__name__}: {exc}")

    # ── 局的指纹（0.17.8）──────────────────────────

    def set_game(self, fp: dict) -> str:
        """游戏连上后告诉清单「这是哪一局」（pid + 进程启动时间）。

        和文件里记的一致 → 上次挂起的「执行中」任务接着盯（插件重载的情况）；
        不一致 → 它们是上一局的，全部归档（stopped + 「上一局的命令」），任务窗清空。
        返回 "resumed" / "archived" / "same"。
        """
        fp = {"pid": int((fp or {}).get("pid") or 0), "started": int((fp or {}).get("started") or 0)}
        if not fp.get("pid"):
            return "same"
        if self._resume_state == "ok" and self._file_game == fp:
            return "same"
        running = [t for t in self._tasks if t.status == "running"]
        if self._file_game and self._file_game == fp:
            self._resume_state = "ok"
            self._log(f"同一局（pid {fp['pid']}）：接着盯上次的 {len(running)} 条命令")
            self._changed()
            return "resumed"
        n = 0
        with self._lock:
            for t in running:
                t.status = "stopped"
                t.done_at = time.time()
                t.updated = t.done_at
                t.note = "上一局的命令，已归档"
                t.meta["archived"] = True
                n += 1
            self._file_game = fp
            self._resume_state = "ok"
        if n:
            self._log(f"换了局（pid {fp['pid']}）：上一局的 {n} 条命令已归档")
        self._changed()
        return "archived" if n else "same"

    @property
    def resume_pending(self) -> bool:
        return self._resume_state == "pending"

    def _changed(self) -> None:
        self._save()
        cb = self._on_change
        if cb:
            try:
                cb()
            except Exception:  # noqa: BLE001
                pass

    # ── 登记 ────────────────────────────────────

    def begin(self, kind: str, title: str, detail: str = "", targets=None,
              meta: dict | None = None, notify: bool | None = None,
              chain: str = "") -> Task:
        if notify is None:
            notify = kind in ("attack", "advance", "offensive", "move")
        t = Task(kind, title, detail, targets, meta, notify, chain)
        with self._lock:
            self._tasks.append(t)
            if len(self._tasks) > 300:
                self._tasks = self._tasks[-200:]
        if kind == "other":
            self.finish(t.id, "done", note="命令已执行")
        else:
            self._changed()
        self._log(f"任务登记：{KIND_CN.get(kind, kind)} {title}（{t.total} 项）")
        return t

    def update(self, task_id: str, progress: int | None = None, note: str = "",
               status: str | None = None) -> None:
        with self._lock:
            t = next((x for x in self._tasks if x.id == task_id), None)
            if t is None:
                return
            if progress is not None and progress != t.progress:
                t.progress = max(0, min(int(progress), t.total))
                t.updated = time.time()
                t.last_progress = t.updated
            if note:
                t.note = note
                t.updated = time.time()
            if status and status != t.status:
                t.status = status
                t.done_at = time.time() if status != "running" else 0.0
                t.updated = time.time()
        self._changed()

    def finish(self, task_id: str, status: str, note: str = "", keep_progress: bool = False) -> None:
        """收口一条任务。`keep_progress`：按「打到这里为止」收口时进度如实保留（2/3 就是 2/3）。"""
        with self._lock:
            t = next((x for x in self._tasks if x.id == task_id), None)
            if t is None or t.status != "running":
                return
            t.status = status
            t.done_at = time.time()
            t.updated = t.done_at
            if note:
                t.note = note
            if status == "done" and not keep_progress:
                t.progress = t.total
            # 0.17.8（用户 12-06 晚定的）：只在「拿下了」的时候叫；失败/超时不叫，留在任务单上她自己查
            should = bool(t.notify and status == "done" and self._nudge)
        self._changed()
        if should:
            self._call_her(t)

    # ── 核对 ────────────────────────────────────

    def tick(self, prov_ctrl: dict | None, ours_id: int, prov_units: dict | None = None) -> None:
        """每 10 秒一次：看执行中的任务到哪了。`prov_ctrl` 为 None = 版图还没好，这轮不判。"""
        if self._resume_state == "pending":
            return                          # 还没确认是哪一局，不核对
        with self._lock:
            running = [t for t in self._tasks if t.status == "running"]
        if not running:
            return
        now = time.time()
        ctrl = prov_ctrl or {}
        units = prov_units or {}
        for t in running:
            if now - t.created > self._ttl:
                self.update(t.id, status="stopped", note="超时，不再盯")
                continue
            if t.kind in ("attack", "advance", "offensive"):
                if not ctrl or not ours_id:
                    continue
                if t.kind == "offensive" and t.meta.get("done_flag"):
                    self.finish(t.id, "done", note=t.note or "线推完了")
                    continue
                done = [int(p) for p in t.targets if int(ctrl.get(int(p), 0) or 0) == int(ours_id)]
                prog = len(done)
                left = len(t.targets) - prog
                seen = {int(x) for x in (t.meta.get("done_set") or [])}
                newly = [p for p in done if p not in seen]
                if newly or prog != t.progress:
                    note = (f"{prog}/{len(t.targets)} 省已归我方" + (f"，还剩 {left} 个" if left else ""))
                    self.update(t.id, progress=prog, note=note)
                    t.meta["done_set"] = sorted(set(done))
                    t.meta["left_set"] = sorted(int(p) for p in t.targets if int(p) not in set(done))
                if t.targets and prog >= len(t.targets):
                    self.finish(t.id, "done", note="目标省全部归我方")
                    continue
                # 0.17.8（用户定的）：**只在拿下了新省的时候**叫她，报这轮拿下了哪些；
                # 没打下来的一律不报、不催、不收口——留在任务单上她自己查
                if newly and prog < len(t.targets):
                    self._call_her(t, kind="progress", newly=list(newly))
            elif t.kind == "move":
                need = t.meta.get("count") or 0
                to = t.meta.get("to") or 0
                have = int(units.get(int(to), 0) or 0) if to else 0
                if need and have >= need:
                    self.finish(t.id, "done", note=f"{have} 个师已到目的地")
                elif t.progress != (1 if have else 0):
                    self.update(t.id, progress=1 if have else 0,
                                note=f"目的地现在 {have} 个师（要 {need} 个）")

    # ── 叫她 ────────────────────────────────────

    def _call_her(self, t: Task, kind: str = "done", newly: list | None = None) -> None:
        """拿下了新省 / 任务完成 → 叫她。同一条链最多 N 次，两次之间至少 _gap 秒；棋盘没变不会到这。"""
        now = time.time()
        t._pending_event = (kind, list(newly or []))
        chain = t.chain or t.id
        with self._lock:
            n = self._chain_nudges.get(chain, 0)
            if n >= self._max_chain:
                self._log(f"任务 {t.title} 完成了，但这条链已经叫过 {n} 次，不再叫")
                return
            if now - self._last_any_nudge < self._gap:
                self._log(f"任务 {t.title} 完成了，刚叫过（{now - self._last_any_nudge:.0f} 秒前），这次不叫")
                return
            self._chain_nudges[chain] = n + 1
            self._last_any_nudge = now
            t.nudges += 1
            t.last_nudge = now
        self._save()
        try:
            ok = bool(self._nudge(t, kind=kind, newly=list(newly or [])) if self._nudge else False)
        except TypeError:
            try:  # 老式回调只要 task 一个参数
                ok = bool(self._nudge(t)) if self._nudge else False
            except Exception:  # noqa: BLE001
                ok = False
        except Exception as exc:  # noqa: BLE001
            ok = False
            self._log(f"叫她失败：{type(exc).__name__}: {exc}")
        self._log(f"任务完成 → 叫她（第 {n + 1} 次，链 {chain}）：{'成功' if ok else '没送进去'}｜{t.title}")

    # ── 查 ──────────────────────────────────────

    def rows(self, limit: int = 20, status: str | None = None) -> list[dict]:
        with self._lock:
            items = [t.to_dict() for t in reversed(self._tasks)
                     if (not status or t.status == status)
                     and not (t.status == "running" and self._resume_state == "pending")]
        return items[:limit]

    def summary(self) -> dict:
        with self._lock:
            pending = self._resume_state == "pending"
            running = sum(1 for t in self._tasks if t.status == "running" and not pending)
            done = sum(1 for t in self._tasks if t.status == "done" and not t.meta.get("archived"))
            failed = sum(1 for t in self._tasks if t.status in ("failed", "stopped") and not t.meta.get("archived"))
        return {"running": running, "done": done, "failed": failed, "total": len(self._tasks)}

    def new_chain(self) -> str:
        """用户下一次亲口下命令时开一条新链（叫她的次数重新计）。"""
        return uuid.uuid4().hex[:8]
