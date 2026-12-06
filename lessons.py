"""技能库（0.17.9）：她每局记下「哪些错误不能再犯、哪些做法可以照干」，下次拟令/叫她时带着。

用户 12-06 晚的要求：
> 去做一个技能库，里面让猫娘每局记那些错误不能犯，哪些可以干

一条教训 = 一行 JSON（`data/lessons.jsonl`）：
    kind   mistake（不能再犯）/ works（可以照干）/ note（见闻）
    tag    前线 / 补给 / 编制 / 空军 / 海军 / 包围 / 防守 / 进攻 / 侦查 / 其它
    text   一句话说清「什么情况下别干什么 / 该干什么」
    why    为什么（她写的，下次好判断要不要照办）
    game   哪一局记的（pid + 启动时间）、国家、日期——同一局的可能只对那一局成立
    repeats 同一条被记了几次（相近的话不重复存，只加次数）

- `record` 相似度高的旧条目只加 repeats 并更新时间，不堆重复；
- `context_text` 给拟令/叫她的提示词用：最近的「不能再犯」在前，「可以照干」在后，各带次数；
- 游戏退出时插件会叫她复盘一次（见 __init__._game_exit_review），平时她随时可以用工具记。
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

KINDS = ("mistake", "works", "note")
KIND_CN = {"mistake": "不能再犯", "works": "可以照干", "note": "见闻"}
TAGS = ("前线", "补给", "编制", "空军", "海军", "包围", "防守", "进攻", "侦查", "经济", "外交", "其它")


def _tokens(text: str) -> set[str]:
    """中文按字、英文/数字按词，去掉标点——够用来判「两条教训是不是一回事」。"""
    out: set[str] = set()
    buf = []
    for ch in str(text or "").lower():
        if ch.isalnum() and (ch.isascii()):
            buf.append(ch)
            continue
        if buf:
            out.add("".join(buf))
            buf = []
        if "\u4e00" <= ch <= "\u9fff":
            out.add(ch)
    if buf:
        out.add("".join(buf))
    return {t for t in out if len(t) > 1 or ("\u4e00" <= t <= "\u9fff")}


def similarity(a: str, b: str) -> float:
    sa, sb = _tokens(a), _tokens(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / min(len(sa), len(sb))


class LessonBook:
    def __init__(self, data_dir: Path, log=None) -> None:
        self._path = Path(data_dir) / "lessons.jsonl"
        self._log = log or (lambda m: None)
        self._items: list[dict] = []
        self._load()

    # ── 存取 ──────────────────────────────────

    def _load(self) -> None:
        try:
            for line in self._path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("text"):
                    self._items.append(row)
        except FileNotFoundError:
            pass
        except Exception as exc:  # noqa: BLE001 读不了就当空的，别拦住插件
            self._log(f"技能库读不到：{type(exc).__name__}: {exc}")

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in self._items[-500:]) + "\n",
                            encoding="utf-8")
            tmp.replace(self._path)
        except Exception as exc:  # noqa: BLE001
            self._log(f"技能库存盘失败：{type(exc).__name__}: {exc}")

    # ── 记 ──────────────────────────────────

    def record(self, kind: str, text: str, why: str = "", tag: str = "", country: str = "",
               game: dict | None = None, date_text: str = "", source: str = "her") -> dict:
        kind = kind if kind in KINDS else "note"
        text = str(text or "").strip()
        if len(text) < 4:
            raise ValueError("教训太短，说不清什么情况下别干什么")
        tag = tag if tag in TAGS else "其它"
        # 相近的旧条目：只加次数
        for it in reversed(self._items):
            if it.get("kind") == kind and similarity(it.get("text", ""), text) >= 0.72:
                it["repeats"] = int(it.get("repeats") or 1) + 1
                it["at"] = time.time()
                if why and why not in (it.get("why") or ""):
                    it["why"] = (it.get("why") or "") + "；" + why
                self._save()
                return {"ok": True, "merged": True, "id": it["id"], "repeats": it["repeats"]}
        row = {"id": uuid.uuid4().hex[:8], "at": time.time(), "kind": kind, "kind_cn": KIND_CN[kind],
               "tag": tag, "text": text, "why": str(why or "").strip(), "country": str(country or ""),
               "game": dict(game or {}), "date_text": str(date_text or ""), "source": source,
               "repeats": 1, "uses": 0}
        self._items.append(row)
        self._save()
        self._log(f"技能库记了一条（{KIND_CN[kind]}·{tag}）：{text[:40]}")
        return {"ok": True, "merged": False, "id": row["id"], "repeats": 1}

    def forget(self, lesson_id: str) -> bool:
        n = len(self._items)
        self._items = [x for x in self._items if x.get("id") != lesson_id]
        if len(self._items) != n:
            self._save()
            return True
        return False

    def bump_uses(self, ids: list[str]) -> None:
        for it in self._items:
            if it.get("id") in ids:
                it["uses"] = int(it.get("uses") or 0) + 1

    # ── 查 ──────────────────────────────────

    def rows(self, kind: str = "", tag: str = "", q: str = "", limit: int = 30) -> list[dict]:
        out = []
        for it in reversed(self._items):
            if kind and it.get("kind") != kind:
                continue
            if tag and it.get("tag") != tag:
                continue
            if q and q not in (it.get("text", "") + it.get("why", "")):
                continue
            row = dict(it)
            row["age_min"] = int((time.time() - float(it.get("at") or 0)) / 60)
            out.append(row)
            if len(out) >= limit:
                break
        return out

    def summary(self) -> dict:
        return {"total": len(self._items),
                "mistakes": sum(1 for x in self._items if x.get("kind") == "mistake"),
                "works": sum(1 for x in self._items if x.get("kind") == "works"),
                "notes": sum(1 for x in self._items if x.get("kind") == "note")}

    def pick(self, n_mistakes: int = 4, n_works: int = 3) -> list[dict]:
        """给她带上的那几条：最近的「不能再犯」+ 最近的「可以照干」，被记过多次的优先。"""
        def take(kind: str, n: int) -> list[dict]:
            xs = [x for x in self._items if x.get("kind") == kind]
            xs.sort(key=lambda x: (int(x.get("repeats") or 1), float(x.get("at") or 0)), reverse=True)
            return xs[:n]
        return take("mistake", n_mistakes) + take("works", n_works)

    def context_text(self, n_mistakes: int = 4, n_works: int = 3) -> tuple[str, list[str]]:
        """「之前的教训（不能再犯）：…；行之有效的：…」+ 用到的条目 id（拟令成功后 bump_uses）。"""
        got = self.pick(n_mistakes, n_works)
        if not got:
            return "", []
        parts = []
        for kind, head in (("mistake", "之前的教训（不能再犯）"), ("works", "行之有效的（可以照干）")):
            xs = [x for x in got if x["kind"] == kind]
            if not xs:
                continue
            bits = [f"·{x['text']}" + (f"（记过 {x['repeats']} 次）" if int(x.get("repeats") or 1) > 1 else "")
                    + (f"——{x['why']}" if x.get("why") else "") for x in xs]
            parts.append(head + "：\n" + "\n".join(bits))
        return "\n".join(parts), [x["id"] for x in got]


__all__ = ["KIND_CN", "KINDS", "TAGS", "LessonBook", "similarity"]
