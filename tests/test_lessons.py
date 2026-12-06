# -*- coding: utf-8 -*-
"""离线用例：技能库（lessons.py）——记错/记可干、相近的合并、查、带进提示词的那几条。"""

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


def test_record_merge_and_list(tmp_path):
    L = _load("lessons")
    book = L.LessonBook(tmp_path)
    r1 = book.record("mistake", "东普鲁士只有一个口子时别把全部师堆进但泽突出部", why="后路会被断", tag="包围")
    assert r1["ok"] and not r1["merged"]
    r2 = book.record("mistake", "东普鲁士只有一个口子时不要把全部的师堆进但泽突出部")   # 换了几个字
    assert r2["merged"] and r2["repeats"] == 2 and r2["id"] == r1["id"]
    book.record("works", "拿下的省里的师立刻往纵深推，不要停在原地", tag="进攻")
    book.record("note", "波兰 1939 开局 30 个师压在但泽对面")
    assert book.summary() == {"total": 3, "mistakes": 1, "works": 1, "notes": 1}
    rows = book.rows(kind="mistake")
    assert len(rows) == 1 and rows[0]["tag"] == "包围" and "后路会被断" in rows[0]["why"]
    assert len(book.rows(q="纵深")) == 1
    # 重载后还在
    book2 = L.LessonBook(tmp_path)
    assert book2.summary()["total"] == 3 and book2.rows(kind="works")[0]["repeats"] == 1


def test_context_prefers_repeated_and_forgets(tmp_path):
    L = _load("lessons")
    book = L.LessonBook(tmp_path)
    book.record("mistake", "山地只从一个方向打会卡住，先绕到第二个方向", tag="进攻")
    a = book.record("mistake", "别在没有制空权的时候强渡大河", tag="空军")
    for _ in range(3):
        book.record("mistake", "别在没制空权时强渡大河")
    book.record("works", "画前线前先加载敌情图看每段敌军", tag="前线")
    text, ids = book.context_text(2, 1)
    assert "不能再犯" in text and "可以照干" in text
    assert text.index("强渡大河") < text.index("山地")          # 记过多次的在前
    assert "记过 4 次" in text and len(ids) == 3
    assert book.forget(a["id"]) is True and book.forget("nope") is False
    assert book.summary()["mistakes"] == 1
    book.bump_uses(ids)
    assert any(x.get("uses") == 1 for x in book.rows(kind="works"))


def test_short_text_rejected_and_unknown_kind(tmp_path):
    L = _load("lessons")
    book = L.LessonBook(tmp_path)
    try:
        book.record("mistake", "别")
    except ValueError:
        pass
    else:
        raise AssertionError("太短的教训应该被拒")
    r = book.record("weird", "这是一条普通见闻而已", tag="不存在")
    assert book.rows()[0]["kind"] == "note" and book.rows()[0]["tag"] == "其它" and r["ok"]
