# -*- coding: utf-8 -*-
"""离线用例：任务清单（tasks.py）——登记 / 进度 / 完成 / 叫她的次数上限。

不依赖宿主 SDK，也不依赖游戏：把 hoi4_advisor 做成空包，按文件路径加载模块。
"""

import importlib
import importlib.util
import sys
import types
from pathlib import Path

import pytest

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


@pytest.fixture()
def tasks_mod():
    return _load("tasks")


@pytest.fixture()
def reg(tmp_path, tasks_mod):
    calls: list[str] = []
    return tasks_mod.TaskRegistry(tmp_path, nudge=lambda t: calls.append(t.title) or True,
                                  max_chain_nudges=2, nudge_gap=0.0), calls


def test_attack_progress_and_completion(reg, tasks_mod):
    r, calls = reg
    t = r.begin("attack", "全线进攻 · 3 省", targets=[10, 11, 12], chain="c1")
    assert t.status == "running" and t.total == 3
    r.tick({10: 1, 11: 2, 12: 3}, ours_id=1)
    assert t.progress == 1 and "1/3" in t.note
    r.tick(None, ours_id=1)                 # 版图没好：这轮不判
    assert t.status == "running"
    r.tick({10: 1, 11: 1, 12: 1}, ours_id=1)
    assert t.status == "done" and t.progress == 3
    assert calls == ["全线进攻 · 3 省"]


def test_chain_cap_and_timeout(reg, tasks_mod):
    r, calls = reg
    t2 = r.begin("advance", "推一格 → 柯尼斯堡", targets=[3384], chain="c1")
    t2.created -= 3600
    r.tick({3384: 1}, ours_id=1)
    assert t2.status == "stopped" and calls == []        # 超时不叫
    r.begin("attack", "再来", targets=[20], chain="c1")
    r.tick({20: 1}, ours_id=1)
    r.begin("attack", "第三次", targets=[21], chain="c1")
    r.tick({21: 1}, ours_id=1)
    t5 = r.begin("attack", "第四次", targets=[22], chain="c1")
    r.tick({22: 1}, ours_id=1)
    assert len(calls) == 2 and t5.nudges == 0              # 链上限 2：第三次完成也不叫
    assert t5.status == "done"


def test_move_and_other(reg, tasks_mod):
    r, calls = reg
    t6 = r.begin("move", "调兵 3 个师", targets=[6576], meta={"to": 6576, "count": 3}, chain="c2")
    r.tick({}, ours_id=1, prov_units={6576: 1})
    assert t6.status == "running"
    r.tick({}, ours_id=1, prov_units={6576: 3})
    assert t6.status == "done" and len(calls) == 1
    t7 = r.begin("other", "画前线 66:2", notify=False)
    assert t7.status == "done"


def test_persist_and_reload(tmp_path, reg, tasks_mod):
    r, _calls = reg
    r.begin("attack", "留档", targets=[1], chain="c9")
    r2 = tasks_mod.TaskRegistry(tmp_path, nudge=lambda t: True)
    rows = r2.rows(10)
    assert any(row["title"] == "留档" for row in rows)
    assert rows[0]["status_cn"] in ("执行中", "完成", "已停", "失败")

def test_stuck_province_closes_task_and_calls_her(tmp_path, tasks_mod):
    """0.17.7：6 个省里 1 个啃不动——进度 stall_s 秒没变就按「打到这里为止」收口并叫她，
    剩下的省号记在 meta.stuck 里（12-06 真机：卡了半小时，她一次都没被叫）。"""
    calls: list[str] = []
    r = tasks_mod.TaskRegistry(tmp_path, nudge=lambda t: calls.append((t.title, t.status, t.meta.get("stuck"))) or True,
                               nudge_gap=0.0, stall_s=100.0, fail_s=1000.0)
    t = r.begin("attack", "全线进攻 · 3 省", targets=[10, 11, 12], chain="c1")
    r.tick({10: 1, 11: 1, 12: 7}, ours_id=1)
    assert t.progress == 2 and t.status == "running"
    # 刚有进度：不算啃不动
    r.tick({10: 1, 11: 1, 12: 7}, ours_id=1)
    assert t.status == "running"
    t.last_progress -= 150                      # 假装 150 秒没动了
    r.tick({10: 1, 11: 1, 12: 7}, ours_id=1)
    assert t.status == "done" and "啃不动" in t.note and t.meta.get("stuck") == [12]
    assert calls == [("全线进攻 · 3 省", "done", [12])]
    # 叫完之后重载也读得回来
    r2 = tasks_mod.TaskRegistry(tmp_path, nudge=None)
    assert r2.rows(1)[0]["meta"].get("stuck") == [12]


def test_zero_progress_fails_and_calls_her(tmp_path, tasks_mod):
    """一个省都没打下来，fail_s 秒后收口成「失败」——也叫她，该她决定增兵还是绕开。"""
    calls: list[str] = []
    r = tasks_mod.TaskRegistry(tmp_path, nudge=lambda t: calls.append(t.status) or True,
                               nudge_gap=0.0, stall_s=100.0, fail_s=200.0)
    t = r.begin("attack", "推一格 → 但泽", targets=[362], chain="c2")
    r.tick({362: 9}, ours_id=1)
    assert t.status == "running"
    t.created -= 250
    r.tick({362: 9}, ours_id=1)
    assert t.status == "failed" and "一个省都没打下来" in t.note
    assert calls == ["failed"]
