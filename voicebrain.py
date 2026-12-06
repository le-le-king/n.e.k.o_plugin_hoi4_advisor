"""语音的「脑子」（0.17.6）：把听出来的话交给她的模型，整理成我们解析器认得的一道令。

为什么要有这一层（12-06 真机）：
- 按住说话原来两条路：本地解析器（`voiceorder.parse`）认不出就当聊天塞进宿主游戏路由；
- 宿主游戏路由的会话是「陪玩对话」——同一个模型，但 `max_response_length=100`、不记上下文、
  不带工具（`main_routers/game_router/session_pool.py`），所以只会接一句嘴，不会动手；
- 插件没有任何接口能把一句话交给主对话（带工具的那条），第二根 WebSocket 会把界面的连接顶掉。

宿主给游戏作者留的正道是 `POST /api/game/<game>/chat` 的 **author-managed prompt**
（`prompt.mode == "author-managed"`，`author_prompt.py`）：我们写完整 messages，
宿主用**她的模型**跑一轮（800 token、15 秒），回「一句话 + 末尾一个 JSON 控制键」。
那就让它干它擅长的：听懂口语，翻成解析器认得的标准句；真动手的还是我们自己的代码。
"""

from __future__ import annotations

import json
from typing import Any

# 解析器（voiceorder.parse）真正认得的句式——提示词里只能列这些，列多了它就拟我们做不了的令
ORDER_PHRASES: tuple[tuple[str, str], ...] = (
    ("画前线 / 铺前线 / 把前线摆开", "把接管的部队铺到接邻外国部队的线上"),
    ("进攻 / 全线压上 / 打过去", "接管部队接邻的外国省一起压上去"),
    ("推进 <格数> / 推一格", "接管部队往前推 N 格"),
    ("包围 <国家名> / 合围 <国家名> / 把 <国家名> 围起来", "把接管的师摊到该国整条边境线上"),
    ("停手 / 停止进攻", "停"),
    ("把 <省名> 的 <数量> 个师 调到 <省名>", "调兵"),
    ("在 <省名> 划一条防线 / 守住 <省名>", "划线"),
    ("<省名>附近有什么部队", "报部队"),
    ("我来指挥 <集团军名> / 指挥权给你", "接管集团军"),
    ("你看一下 <地区名>", "看区域"),
)

# 打仗要点（从 doctrine.md 第 8/18 章压出来的 6 条，拟令时带着；全文用 hoi4_doctrine 取）
DOCTRINE_DIGEST = [
    "兵力比不到 1.3 且没装甲/制空/计划加成的段别强攻——钉住，换段打",
    "主攻选平原或沙漠、敌军薄、纵深浅、铁路能跟上的段；山地/沼泽/大河/要塞不当主攻",
    "一个口子只能上宽度那么多的师（平原 70 ≈ 两个 35 或三个 20），多出来的师是第二梯队或换方向",
    "穿插前看走廊两侧敌军薄不薄、后路（插件的 ⚠）稳不稳；合围后守口子不去打口袋",
    "离补给站 4 格以上、铁路还在转换、冬天来了——停，整补，等下一轮",
    "拿下新省后：纵深浅就把师往前推，纵深深就整补；啃不下的格子不加兵，换方向或围而不打",
]

SYSTEM_TEMPLATE = (
    "你是《钢铁雄心4》玩家身边参谋部里负责传令的副官。玩家正在用语音说话，下面是你能听懂的军情。\n"
    "{context}\n"
    "打仗要点：\n{digest}\n"
    "你能做的只有下面这些（括号里是实际会发生的事）：\n{orders}\n"
    "规则：\n"
    "1. 玩家的话如果是下令，就翻成上面某一种**标准命令句**（保留游戏里的地名 / 部队名 / 数字，"
    "别自己编部队名；拿不准是哪支部队就用玩家原话里的称呼）。\n"
    "2. 不是下令（闲聊、问情况、说不清）就不拟令。\n"
    "3. 先说一句话回玩家（不超过 40 字，像副官在回话，不要客套），"
    "最后一行只输出一个 JSON 对象，不要代码块、不要解释：是命令就 {{\"command\": \"标准命令句\"}}，否则 {{}}。\n"
)

NUDGE_SYSTEM = (
    "你是《钢铁雄心4》玩家身边参谋部里负责传令的副官。参谋部刚完成了一项任务，把结果通报给你。"
    "请看一眼通报，替玩家决定下一步：\n"
    "能下的令只有这些（括号里是实际会发生的事）：\n{orders}\n"
    "规则：先说一句话告诉玩家结果和你的判断（不超过 50 字，不要客套），"
    "最后一行只输出一个 JSON 对象：要继续就 {{\"command\": \"标准命令句\"}}，"
    "觉得该停下来等玩家就 {{}}。\n"
)


ENEMY_SYSTEM = (
    "你是《钢铁雄心4》玩家身边参谋部里负责传令的副官。前线敌军的部署刚发生了变化，参谋部把变化报给你。"
    "请先说一句话告诉玩家变化在哪、意味着什么（不超过 50 字，不要客套），"
    "然后决定要不要动：能下的令只有这些（括号里是实际会发生的事）：\n{orders}\n"
    "最后一行只输出一个 JSON 对象：要动就 {{\"command\": \"标准命令句\"}}，只提醒不动就 {{{{}}}}。\n"
)


ENEMY_SYSTEM = (
    "你是《钢铁雄心4》玩家身边参谋部里负责传令的副官。前线敌军的部署刚发生了变化，参谋部把变化报给你。"
    "请先说一句话告诉玩家变化在哪、意味着什么（不超过 50 字，不要客套），"
    "然后决定要不要动：能下的令只有这些（括号里是实际会发生的事）：\n{orders}\n"
    "最后一行只输出一个 JSON 对象：要动就 {{\"command\": \"标准命令句\"}}，只提醒不动就 {{{{}}}}。\n"
)


ENEMY_SYSTEM = (
    "你是《钢铁雄心4》玩家身边参谋部里负责传令的副官。前线敌军的部署刚发生了变化，参谋部把变化报给你。"
    "请先说一句话告诉玩家变化在哪、意味着什么（不超过 50 字，不要客套），"
    "然后决定要不要动：能下的令只有这些（括号里是实际会发生的事）：\n{orders}\n"
    "最后一行只输出一个 JSON 对象：要动就 {{\"command\": \"标准命令句\"}}，只提醒不动就 {{{{}}}}。\n"
)


def format_orders() -> str:
    return "\n".join(f"- {a}（{b}）" for a, b in ORDER_PHRASES)


def build_messages(text: str, context: str = "", *, nudge: bool = False,
                   kind: str = "") -> list[dict[str, str]]:
    """author-managed prompt 的 messages：system（身份 + 军情 + 句式）+ user（听到的原话 / 通报）。
    kind="enemy"：敌情变化的通报。"""
    tpl = {"nudge": NUDGE_SYSTEM, "enemy": ENEMY_SYSTEM}.get(kind or ("nudge" if nudge else ""), SYSTEM_TEMPLATE)
    sys = tpl.format(context=context.strip() or "（暂无军情）", orders=format_orders(),
                     digest="\n".join(f"{i + 1}. {x}" for i, x in enumerate(DOCTRINE_DIGEST)))
    return [{"role": "system", "content": sys}, {"role": "user", "content": str(text or "").strip()}]


def extract_command(control: dict[str, Any] | None, line: str = "") -> str:
    """宿主已经把末尾 JSON 切到 control 里；拿 command，顺手兜底从 line 末尾再找一次。"""
    cmd = str((control or {}).get("command") or "").strip()
    if cmd:
        return cmd
    text = str(line or "").strip()
    start = text.rfind("{")
    if start < 0 or not text.endswith("}"):
        return ""
    try:
        got = json.loads(text[start:])
    except (TypeError, ValueError):
        return ""
    return str((got or {}).get("command") or "").strip() if isinstance(got, dict) else ""


def clean_line(line: str, command: str) -> str:
    """她的话里要是把 JSON 也念出来了，把那段去掉。"""
    text = str(line or "").strip()
    if not text:
        return ""
    idx = text.rfind("{")
    if idx >= 0 and text[idx:].strip().endswith("}"):
        text = text[:idx].strip()
    return text


__all__ = ["DOCTRINE_DIGEST", "ENEMY_SYSTEM", "ORDER_PHRASES", "build_messages", "clean_line", "extract_command", "format_orders"]
