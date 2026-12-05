"""reader 版（0.17.1）：重活交给外部 hoi4-reader 的三个 exe，插件只读它们写的快照。

为什么：DLL 那条读取路径一条命令 1.3 毫秒、还跟哨兵抢同一把锁，全服版图十几秒、前线归属
十几秒，工具一慢就撞宿主 30 秒看门狗。外部进程直接 ReadProcessMemory 没有这两个问题，
而且一直后台刷着，插件这边永远是读文件。

配置：`reader_mode = true`（默认关）。exe 目录按顺序找：`reader_bin_dir` 配置 →
`<数据目录>/reader_bin` → `<插件目录>/reader_bin`。快照在 `<数据目录>/reader/<角色>.json`。
快照不新鲜（exe 没起来、游戏没开）时所有接口返回 None，调用方退回原来的 DLL 路径——
所以开着 reader 版也不会把功能弄坏，只是慢。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROLES = ("provinces", "fronts", "units")
_SHARED: dict[str, "ReaderSource"] = {}


def _pid_alive(pid: int) -> bool:
    """这个 pid 还活着吗。Windows：OpenProcess + GetExitCodeProcess；其它系统：os.kill(pid, 0)。"""
    if not pid or pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(int(pid), 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except Exception:  # noqa: BLE001
            return False
    try:
        import ctypes  # noqa: PLC0415

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        h = k32.OpenProcess(0x1000, False, int(pid))       # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code)):
                return False
            return code.value == 259                        # STILL_ACTIVE
        finally:
            k32.CloseHandle(ctypes.c_void_p(h))
    except Exception:  # noqa: BLE001 没权限：当不活着
        return False


def shared(data_dir, log=None, get_cfg=None, plugin_dir=None) -> "ReaderSource":
    """同一个数据目录只该有一个 ReaderSource（12-06 真机：插件里三处各建一个，拉起 12 个 exe）。

    谁先建就沿用；后来者给的 get_cfg / plugin_dir 更具体就补上。"""
    key = str(Path(data_dir))
    s = _SHARED.get(key)
    if s is None:
        s = ReaderSource(data_dir, log=log, get_cfg=get_cfg, plugin_dir=plugin_dir)
        _SHARED[key] = s
        return s
    if get_cfg is not None:
        s._get_cfg = get_cfg
    if plugin_dir is not None:
        s._plugin_dir = Path(plugin_dir)
    return s


class ReaderSource:
    def __init__(self, data_dir: Path, log=None, get_cfg=None, plugin_dir: Path | None = None) -> None:
        self._data_dir = Path(data_dir)
        self._log = log or (lambda msg: None)
        self._get_cfg = get_cfg or (lambda: {})
        self._plugin_dir = plugin_dir
        self.outdir = self._data_dir / "reader"
        self.procs: dict[str, subprocess.Popen] = {}
        self.adopted: dict[str, int] = {}        # 上一次插件生命周期留下的 pid（认领，不再拉一个）
        self._lock = threading.Lock()
        self._last_start = 0.0
        self.enabled_cached = False

    # ── 配置 / 路径 ──────────────────────────────

    def enabled(self) -> bool:
        try:
            self.enabled_cached = bool(self._get_cfg().get("reader_mode", True))
        except Exception:  # noqa: BLE001
            self.enabled_cached = False
        return self.enabled_cached

    def bindir(self) -> Path:
        cfg = {}
        try:
            cfg = self._get_cfg()
        except Exception:  # noqa: BLE001
            pass
        cands = []
        if cfg.get("reader_bin_dir"):
            cands.append(Path(str(cfg["reader_bin_dir"])))
        cands.append(self._data_dir / "reader_bin")
        if self._plugin_dir is not None:
            cands.append(Path(self._plugin_dir) / "reader_bin")
        for c in cands:
            if (c / "hoi4-provinces.exe").is_file():
                return c
        return cands[0]

    def available(self) -> bool:
        return (self.bindir() / "hoi4-provinces.exe").is_file()

    # ── 拉起 / 停掉 ──────────────────────────────

    def _pidfile(self, role: str) -> Path:
        return self.outdir / f"{role}.pid"

    def _running_pid(self, role: str) -> int:
        """这个角色现在有没有活的进程：自己拉的、或上次留下的（pid 文件）。"""
        p = self.procs.get(role)
        if p is not None and p.poll() is None:
            return int(p.pid)
        pid = self.adopted.get(role) or 0
        if pid and _pid_alive(pid):
            return pid
        try:
            raw = int(self._pidfile(role).read_text(encoding="ascii").strip() or 0)
        except (OSError, ValueError):
            raw = 0
        if raw and _pid_alive(raw):
            self.adopted[role] = raw
            return raw
        return 0

    def ensure_running(self, force: bool = False) -> dict:
        """三个 exe 没在跑就拉起来（不弹窗；游戏没开它们自己空转）。60 秒内不重复拉。

        已在跑的（自己拉的 / 上次插件留下的）一律认领，不再多拉一份。
        """
        if not self.enabled():
            return {}
        now = time.time()
        with self._lock:
            for role in ROLES:
                if self._running_pid(role):
                    continue
                if not force and now - self._last_start < 60.0:
                    continue
                self._last_start = now
                bindir = self.bindir()
                flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                exe = bindir / f"hoi4-{role}.exe"
                if not exe.is_file():
                    self._log(f"reader 版：找不到 {exe}（三个 exe 放到 {bindir}）")
                    continue
                try:
                    self.outdir.mkdir(parents=True, exist_ok=True)
                    p = subprocess.Popen(
                        [str(exe), "--out", str(self.outdir), "--interval", "1000", "--quiet"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
                    self.procs[role] = p
                    self.adopted.pop(role, None)
                    try:
                        self._pidfile(role).write_text(str(p.pid), encoding="ascii")
                    except OSError:
                        pass
                except Exception as exc:  # noqa: BLE001
                    self._log(f"reader 版：拉起 hoi4-{role}.exe 失败：{type(exc).__name__}: {exc}")
            return self.alive()

    def stop(self) -> None:
        with self._lock:
            for p in self.procs.values():
                if p.poll() is None:
                    p.terminate()
            for p in self.procs.values():
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
            self.procs.clear()
            # 认领来的（上次留下的）也一并结束，别越积越多
            for role, pid in list(self.adopted.items()):
                if _pid_alive(pid):
                    try:
                        import ctypes  # noqa: PLC0415

                        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                        k32.OpenProcess.restype = ctypes.c_void_p
                        h = k32.OpenProcess(0x0001, False, int(pid))   # PROCESS_TERMINATE
                        if h:
                            k32.TerminateProcess(ctypes.c_void_p(h), 1)
                            k32.CloseHandle(ctypes.c_void_p(h))
                    except Exception:  # noqa: BLE001
                        pass
                self.adopted.pop(role, None)
                try:
                    self._pidfile(role).unlink()
                except OSError:
                    pass

    def alive(self) -> dict[str, bool]:
        return {r: bool(self._running_pid(r)) for r in ROLES}

    # ── 快照 ────────────────────────────────────

    def _snap(self, role: str, max_age: float) -> dict | None:
        if not self.enabled():
            return None
        path = self.outdir / f"{role}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 没有就当没有
            return None
        if not data.get("ok"):
            return None
        age = max(0.0, time.time() - float(data.get("stamp") or 0))
        if age > max_age:
            return None
        data["age"] = age
        return data

    def control_map(self, max_age: float = 60.0) -> dict | None:
        """形状跟 livegame.control_map 一样（prov_ctrl 是 dict、counts 是 {国序号: 省数}）。"""
        snap = self._snap("provinces", max_age)
        if snap is None:
            return None
        prov_ctrl = {int(p): int(c) for p, c in snap.get("prov_ctrl") or [] if c}
        counts: dict[str, int] = {str(k): int(v) for k, v in (snap.get("counts") or {}).items()}
        names = self.country_names()
        out = {"ok": True, "total": len(prov_ctrl), "prov_ctrl": prov_ctrl, "counts": counts,
               "names": names, "skipped": int(snap.get("skipped") or 0),
               "elapsed": float(snap.get("elapsed_ms") or 0) / 1000.0, "error": "",
               "age": snap["age"], "reader": True,
               "prov_units": {int(p): int(n) for p, n in snap.get("prov_units") or [] if n}}
        return out

    def fronts(self, max_age: float = 30.0) -> list[dict] | None:
        """[{id, front(addr), owner, side_a:[省], secs:[{idx, sid, own:[省], pairs:[省]}]}]"""
        snap = self._snap("fronts", max_age)
        if snap is None:
            return None
        return list(snap.get("fronts") or [])

    def units(self, max_age: float = 60.0) -> dict | None:
        snap = self._snap("units", max_age)
        if snap is None:
            return None
        return {"countries": list(snap.get("countries") or []),
                "battles": list(snap.get("battles") or []), "age": snap["age"]}

    def country_names(self) -> dict[str, str]:
        """{国序号: 短名}，给控制图的 names 用（控制图快照里没有名字，从 units 快照拿）。"""
        snap = self._snap("units", 900.0)
        if snap is None:
            return {}
        return {str(int(c["id"])): str(c.get("short") or c.get("full") or f"国{c.get('id')}")
                for c in snap.get("countries") or [] if c.get("id") is not None}

    def units_by_prov(self, max_age: float = 60.0) -> dict[int, dict[int, int]] | None:
        """省 -> {国家序号: 师数}。注意：DLL 那边的键是国家**地址**，这里是序号；
        调用方（任务核对）按序号比。"""
        u = self.units(max_age)
        if u is None:
            return None
        out: dict[int, dict[int, int]] = {}
        for c in u["countries"]:
            cid = int(c["id"])
            for unit in c.get("units") or []:
                prov = int(unit.get("prov") or 0)
                if not prov:
                    continue
                out.setdefault(prov, {})
                out[prov][cid] = out[prov].get(cid, 0) + 1
        return out

    def units_by_prov_addresses(self, max_age: float = 60.0) -> dict[int, dict[int, int]] | None:
        """省 -> {国家**地址**: 师数}——跟 livegame.units_by_prov 的 DLL 版同一形状，
        调用方拿国家地址当键比（哨兵、局势简报都这么用）。快照里每个国家带自己的地址。"""
        u = self.units(max_age)
        if u is None:
            return None
        out: dict[int, dict[int, int]] = {}
        for c in u["countries"]:
            try:
                caddr = int(c.get("addr") or 0)
            except (TypeError, ValueError):
                caddr = 0
            if not caddr:
                continue
            for unit in c.get("units") or []:
                prov = int(unit.get("prov") or 0)
                if not prov:
                    continue
                out.setdefault(prov, {})
                out[prov][caddr] = out[prov].get(caddr, 0) + 1
        return out

    def status(self) -> dict:
        return {"enabled": self.enabled(), "available": self.available(), "bindir": str(self.bindir()),
                "outdir": str(self.outdir), "alive": self.alive(),
                "fresh": {r: (self._snap(r, 30.0) is not None) for r in ROLES}}
