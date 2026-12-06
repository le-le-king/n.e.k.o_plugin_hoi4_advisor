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
    assert calls == ["全线进攻 · 3 省"]                   # 拿下 1 个就叫一次（进度）
    r.tick(None, ours_id=1)                 # 版图没好：这轮不判
    assert t.status == "running"
    r.tick({10: 1, 11: 1, 12: 1}, ours_id=1)
    assert t.status == "done" and t.progress == 3
    assert calls == ["全线进攻 · 3 省", "全线进攻 · 3 省"]     # 进度一次 + 完成一次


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
    assert r2.rows(10) == []                                 # 重载后先挂起，不确认是哪一局不显示
    r2.set_game({"pid": 1, "started": 1})                 # 老文件没有局的指纹 → 归档为上一局
    rows = r2.rows(10)
    assert any(row["title"] == "留档" for row in rows)
    assert rows[0]["status_cn"] in ("执行中", "完成", "已停", "失败")

def test_new_game_archives_last_games_tasks(tmp_path, tasks_mod):
    """0.17.8：换局后上一把的「执行中」命令不能出现在任务窗——文件里记局的指纹，
    游戏连上后比对：一致接着盯，不一致归档。"""
    r = tasks_mod.TaskRegistry(tmp_path, nudge=None)
    r.begin("attack", "上一把 · 全线进攻", targets=[10, 11], chain="old")
    r.begin("attack", "上一把 · 推一格", targets=[12], chain="old")
    # 插件重载（同一局）：先挂起，指纹一致才恢复
    r2 = tasks_mod.TaskRegistry(tmp_path, nudge=None)
    assert r2.resume_pending and r2.rows(10, status="running") == [] and r2.summary()["running"] == 0
    r2.tick({10: 1}, ours_id=1)                         # 挂起时不核对
    assert all(t.progress == 0 for t in r2._tasks)
    r2._file_game = {"pid": 7, "started": 100}
    assert r2.set_game({"pid": 7, "started": 100}) == "resumed"
    assert not r2.resume_pending and len(r2.rows(10, status="running")) == 2
    # 换局：归档、清空、不叫她
    r3 = tasks_mod.TaskRegistry(tmp_path, nudge=None)
    r3._file_game = {"pid": 7, "started": 100}
    assert r3.set_game({"pid": 9, "started": 200}) == "archived"
    assert r3.rows(10, status="running") == []
    stopped = r3.rows(10, status="stopped")
    assert len(stopped) == 2 and all("上一局" in s["note"] for s in stopped)
    assert r3.summary()["failed"] == 0                    # 归档的不算失败

def test_progress_nudges_only_when_a_province_is_taken(tmp_path, tasks_mod):
    """0.17.8（用户定的）：只在**拿下了新省**时叫她——报这轮拿下哪些；没打下来的不报、不催、
    不收口、不判失败，留在任务单上她自己查。"""
    calls: list[tuple] = []
    r = tasks_mod.TaskRegistry(tmp_path, nudge=lambda t, kind="done", newly=None: calls.append((kind, list(newly or []), t.title)) or True,
                               nudge_gap=0.0)
    t = r.begin("attack", "全线进攻 · 3 省", targets=[10, 11, 12], chain="c1")
    r.tick({10: 9, 11: 9, 12: 9}, ours_id=1)
    assert calls == [] and t.status == "running"                  # 一个没拿下：不叫
    r.tick({10: 1, 11: 9, 12: 9}, ours_id=1)                      # 拿下 10
    assert calls == [("progress", [10], "全线进攻 · 3 省")]
    r.tick({10: 1, 11: 9, 12: 9}, ours_id=1)                      # 没变化：不重复
    assert len(calls) == 1
    t.created -= 700                                              # 啃了十来分钟
    r.tick({10: 1, 11: 9, 12: 9}, ours_id=1)
    assert len(calls) == 1 and t.status == "running"              # 停滞不叫、不收口
    r.tick({10: 1, 11: 1, 12: 1}, ours_id=1)                      # 剩下两个一起拿下 + 完成
    assert calls[1][0] == "done"                            # 最后两格一起拿下 = 完成，只叫完成那一次
    assert t.status == "done" and t.meta.get("done_set") == [10, 11, 12]


def test_zero_progress_never_fails_or_calls(tmp_path, tasks_mod):
    calls: list[str] = []
    r = tasks_mod.TaskRegistry(tmp_path, nudge=lambda t, kind="done", newly=None: calls.append(kind) or True,
                               nudge_gap=0.0)
    t = r.begin("attack", "推一格 → 但泽", targets=[362], chain="c2")
    t.created -= 900
    r.tick({362: 9}, ours_id=1)
    assert t.status == "running" and calls == []                  # 不判失败、不叫
    t.created -= 2000                                             # 超过 30 分钟时限：不再盯，也不叫
    r.tick({362: 9}, ours_id=1)
    assert t.status == "stopped" and calls == []
