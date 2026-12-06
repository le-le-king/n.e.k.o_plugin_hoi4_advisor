# -*- coding: utf-8 -*-
"""离线用例：语音的脑子（voicebrain.py）——拟令提示词只列解析器认得的句式；control / 末尾 JSON 的命令提取。"""

import importlib
import importlib.util
import sys
import types
from pathlib import Path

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


def test_build_messages_lists_only_supported_orders():
    VB = _load("voicebrain")
    msgs = VB.build_messages("所以我说让你指挥这一个集团军群去打波兰", "玩家玩的是：德国\n兵力架构（存档）：\n  A集团军群")
    assert [m["role"] for m in msgs] == ["system", "user"]
    assert msgs[1]["content"] == "所以我说让你指挥这一个集团军群去打波兰"
    sys = msgs[0]["content"]
    for phrase, _ in VB.ORDER_PHRASES:
        assert phrase.split(" / ")[0] in sys
    assert "玩家玩的是：德国" in sys and "A集团军群" in sys
    assert '"command"' in sys and "最后一行只输出一个 JSON" in sys
    # 没军情也不许炸
    assert "（暂无军情）" in VB.build_messages("x")[0]["content"]


def test_nudge_prompt_asks_for_next_step():
    VB = _load("voicebrain")
    sys = VB.build_messages("【参谋部通报】推进「一格」完成", "", nudge=True)[0]["content"]
    assert "参谋部刚完成了一项任务" in sys and '"command"' in sys


def test_extract_command_from_control_and_line():
    VB = _load("voicebrain")
    assert VB.extract_command({"command": "南方集团军群 进攻 波兰"}) == "南方集团军群 进攻 波兰"
    assert VB.extract_command({}, "明白。\n{\"command\": \"画前线\"}") == "画前线"
    assert VB.extract_command({}, "今天天气不错。") == ""
    assert VB.extract_command(None, "话里带个 { 不是 json }") == ""


def test_clean_line_strips_trailing_json():
    VB = _load("voicebrain")
    assert VB.clean_line("明白，集团军群全力指向波兰。\n{\"command\": \"x\"}", "x") == "明白，集团军群全力指向波兰。"
    assert VB.clean_line("就一句。", "") == "就一句。"
    assert VB.clean_line("", "") == ""

def test_doctrine_digest_is_in_the_order_prompt():
    """0.17.9：拟令提示词带 6 条打仗要点（教科书第 8/18 章压出来的），全文靠 hoi4_doctrine 取。"""
    VB = _load("voicebrain")
    assert len(VB.DOCTRINE_DIGEST) == 6
    sys = VB.build_messages("进攻", "")[0]["content"]
    assert "打仗要点" in sys and "1. " in sys and "合围后守口子" in sys
