"""战争形势图（0.18.1）：把一份局势 + 一份计划画成历史教科书那种「某某战争形势图」。

用户 12-09 早看过第一版后的三条：
> 为什么这个战役图上面有针对盟友的作战计划，而且为什么没有兵力情况，也没有补给，地形情况

所以一张图上必须有四样东西，缺一样就只是"示意图"：
- **地形**：非平原的省上底色（森林绿、丘陵/山地褐、沼泽青、城市灰、沙漠黄），山地画 ▲、沼泽画 ≈、城市画 ■；
- **补给**：铁路（线粗按等级）、补给站（我方蓝方块写吞吐，敌方红圈）、轴线上的补给暗区画红斜纹 + 「暗区」；
- **兵力**：接壤省的敌军红菱形 / 我军蓝方块（数字写大），一跳内的敌军二线画空心菱形；右侧「兵力」面板按段列敌/我/二线/预备；
- **计划**：阶段一实心箭头、阶段二虚线、目标星、钉住的段（只钉**交战中**的段）、合围两钳与捏口；右侧「轴线」面板逐省写地形/补给/敌军。
没交战的国家（中立/盟友）不进计划、不画钉住线。

底图：游戏的 `map/provinces.bmp` 原生分辨率 → 按 definition.csv 的颜色查回省号 → 按实际控制者着色 → 裁关注区域 → 缩到 1600 宽；
省界/前线做成蒙版在缩放后叠上去；其余全是矢量绘制（Pillow，宿主自带；字体微软雅黑）。
"""

from __future__ import annotations

import math
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# 颜色（教科书风：低饱和）
SEA = (214, 226, 238)
OURS = (126, 152, 184)
ALLY = (176, 196, 216)
ENEMY = (214, 160, 160)
NEUTRAL = (232, 226, 208)
BORDER = (150, 148, 140)
FRONT = (120, 20, 20)
ARROW = (28, 56, 110)
ARROW2 = (90, 110, 160)
PIN = (110, 110, 110)
WEAK = (200, 40, 40)
POCKET = (170, 30, 30)
INK = (40, 36, 32)
PAPER = (246, 242, 232)
RAIL = (96, 96, 96)
HUB_OURS = (30, 70, 130)
HUB_ENEMY = (160, 40, 40)
DARK = (190, 60, 60)
# 地形底色（叠在控制色上，半透明）
TERRAIN_TINT = {
    "forest": (96, 140, 92), "jungle": (70, 125, 80), "hills": (168, 146, 104), "mountain": (146, 118, 86),
    "marsh": (112, 138, 150), "urban": (118, 118, 122), "desert": (226, 206, 150), "lakes": SEA, "ocean": SEA,
}
TERRAIN_ALPHA = {"forest": 0.32, "jungle": 0.38, "hills": 0.30, "mountain": 0.42, "marsh": 0.38, "urban": 0.40, "desert": 0.28}
TERRAIN_GLYPH = {"mountain": "▲", "marsh": "≈", "urban": "■", "hills": "△", "forest": "♣", "jungle": "♣", "desert": "٭"}
TERRAIN_CN = {"plains": "平原", "forest": "森林", "hills": "丘陵", "mountain": "山地", "marsh": "沼泽", "jungle": "丛林",
              "desert": "沙漠", "urban": "城市", "lakes": "湖", "ocean": "海", "unknown": "?"}

FONT_CANDIDATES = [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\msyhbd.ttc"]


def _font(size: int, bold: bool = False):
    fp_try = ([FONT_CANDIDATES[2]] if bold else []) + FONT_CANDIDATES
    for fp in fp_try:
        try:
            return ImageFont.truetype(fp, size)
        except Exception:  # noqa: BLE001
            continue
    return ImageFont.load_default()


class BaseMap:
    """省位图 → 原生分辨率的省号矩阵 + 重心。按 bmp 的 mtime/大小缓存。"""

    def __init__(self, prov_ids: np.ndarray, x0: int, y0: int, scale: float, centroids: dict, land: np.ndarray) -> None:
        self.ids = prov_ids              # (H, W) 省号，0 = 海/无
        self.x0, self.y0 = x0, y0        # 裁掉四周空海之后的偏移
        self.scale = scale               # 原图 → 矩阵
        self.centroids = centroids       # 省 → (x, y) 矩阵坐标
        self.land = land                 # (H, W) bool

    @property
    def size(self) -> tuple[int, int]:
        return int(self.ids.shape[1]), int(self.ids.shape[0])


def _palette(defn_path: Path) -> tuple[np.ndarray, np.ndarray]:
    """definition.csv → (打包颜色, 省号)，都排好序。"""
    keys, ids = [], []
    for line in defn_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        r, g, b = int(parts[1]), int(parts[2]), int(parts[3])
        keys.append((r << 16) | (g << 8) | b)
        ids.append(int(parts[0]))
    order = np.argsort(np.asarray(keys, dtype=np.int64))
    return np.asarray(keys, dtype=np.int64)[order], np.asarray(ids, dtype=np.int64)[order]


def load_base(bmp_path: Path, defn_path: Path, cache_dir: Path, width: int = 0, log=None) -> BaseMap:
    """width=0 → 原生分辨率（5632 宽），区域裁图才不会被放大糊掉；缓存一份约 1–3 MB。"""
    log = log or (lambda m: None)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tag = f"{bmp_path.stat().st_mtime_ns:x}_{bmp_path.stat().st_size:x}_{width}"
    cache = cache_dir / f"basemap_{tag}.npz"
    if cache.exists():
        try:
            z = np.load(cache, allow_pickle=False)
            cent = {int(k): (float(v[0]), float(v[1])) for k, v in zip(z["ck"], z["cv"])}
            return BaseMap(z["ids"], int(z["x0"]), int(z["y0"]), float(z["scale"]), cent, z["land"])
        except Exception as exc:  # noqa: BLE001 缓存坏了就重算
            log(f"底图缓存读不了，重算：{type(exc).__name__}: {exc}")
    t0 = time.time()
    img = Image.open(bmp_path).convert("RGB")
    W0, H0 = img.size
    if not width or width >= W0:
        small = img
    else:
        small = img.resize((width, max(1, round(H0 * width / W0))), Image.NEAREST)
    arr = np.asarray(small).astype(np.int64)
    key = (arr[..., 0] << 16) | (arr[..., 1] << 8) | arr[..., 2]
    pk, pid = _palette(defn_path)
    pos = np.clip(np.searchsorted(pk, key), 0, len(pk) - 1)
    ids = np.where(pk[pos] == key, pid[pos], 0).astype(np.int32)
    land = ids > 0
    ys, xs = np.where(land)
    if len(xs) == 0:
        raise ValueError("provinces.bmp 里一个省都没认出来（definition.csv 对不上？）")
    m = 12
    x0, x1 = max(0, int(xs.min()) - m), min(ids.shape[1], int(xs.max()) + m)
    y0, y1 = max(0, int(ys.min()) - m), min(ids.shape[0], int(ys.max()) + m)
    ids = ids[y0:y1, x0:x1]
    land = land[y0:y1, x0:x1]
    flat = ids.ravel()
    yy, xx = np.mgrid[0:ids.shape[0], 0:ids.shape[1]]
    cnt = np.bincount(flat)
    sx = np.bincount(flat, weights=xx.ravel())
    sy = np.bincount(flat, weights=yy.ravel())
    cent = {int(p): (float(sx[p] / cnt[p]), float(sy[p] / cnt[p])) for p in np.nonzero(cnt)[0] if p > 0 and cnt[p] >= 2}
    del xx, yy
    scale = small.width / W0
    base = BaseMap(ids, x0, y0, scale, cent, land)
    try:
        np.savez_compressed(cache, ids=ids, x0=x0, y0=y0, scale=scale, land=land,
                            ck=np.asarray(list(cent.keys())), cv=np.asarray(list(cent.values())))
    except Exception as exc:  # noqa: BLE001
        log(f"底图缓存写不了：{type(exc).__name__}: {exc}")
    log(f"战争形势图底图已算：{W0}×{H0} → {ids.shape[1]}×{ids.shape[0]}，{len(cent)} 个省有重心（{time.time() - t0:.1f} 秒）")
    return base


def _side(sit: dict, prov: int) -> str:
    """这省算哪边：ours / ally / enemy / neutral / none"""
    c = sit["ctrl"].get(int(prov))
    if c is None:
        return "none"
    if c == sit["player"]:
        return "ours"
    if c in sit["friend"]:
        return "ally"
    if (not sit["enemy"]) or (c in sit["enemy"]):
        return "enemy"
    return "neutral"


def _arrowhead(draw: ImageDraw.ImageDraw, p0: tuple, p1: tuple, color, size: int) -> None:
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    n = math.hypot(dx, dy) or 1.0
    ux, uy = dx / n, dy / n
    px, py = -uy, ux
    a = (x1, y1)
    b = (x1 - ux * size + px * size * 0.55, y1 - uy * size + py * size * 0.55)
    c = (x1 - ux * size - px * size * 0.55, y1 - uy * size - py * size * 0.55)
    draw.polygon([a, b, c], fill=color)


def _dashed_line(draw: ImageDraw.ImageDraw, pts: list, color, width: int, dash: int = 14, gap: int = 10) -> None:
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        n = math.hypot(x1 - x0, y1 - y0)
        if n == 0:
            continue
        ux, uy = (x1 - x0) / n, (y1 - y0) / n
        t = 0.0
        while t < n:
            e = min(n, t + dash)
            draw.line([(x0 + ux * t, y0 + uy * t), (x0 + ux * e, y0 + uy * e)], fill=color, width=width)
            t = e + gap


def _smooth(pts: list, k: int = 6) -> list:
    """折线 → 二次贝塞尔采样，箭头看着像手画的。"""
    if len(pts) < 3:
        return pts
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        p0, p1, p2 = pts[i - 1], pts[i], pts[i + 1]
        for t in [j / k for j in range(k)]:
            x = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t ** 2 * p2[0]
            y = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t ** 2 * p2[1]
            out.append((x, y))
    out.append(pts[-1])
    return out


def _text_w(draw, s: str, font) -> float:
    try:
        return float(draw.textlength(s, font=font))
    except Exception:  # noqa: BLE001
        return len(s) * font.size * 0.6


def _wrap(draw, s: str, font, max_w: float) -> list[str]:
    """中文按字折行。"""
    lines, cur = [], ""
    for ch in str(s or ""):
        if _text_w(draw, cur + ch, font) > max_w and cur:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def render(sit: dict, base: BaseMap, plan: dict | None, pic: dict | None, analysis: dict | None,
           geo, title: str, subtitle: str = "", footnote: str = "", out_path: Path | None = None,
           focus: list[int] | None = None, width: int = 1600, supply: dict | None = None,
           adj: dict | None = None, side_panel: bool = True, namer=None) -> dict:
    """画一张形势图。`focus`：要画进画面的省（默认：全部接壤省 + 计划轴线），按它们的外接框裁图。
    `supply`：geo.supply_map 的结果（我方补给网估算，可空）；`adj`：邻接表（画一跳内的敌军二线用，可空）；
    `namer`：省号 → 地名。"""
    ids = base.ids
    H, W = ids.shape
    # ── 控制色 ──
    maxid = int(ids.max()) + 1
    side_arr = np.zeros(maxid, dtype=np.int8)        # 0 none 1 ours 2 ally 3 enemy 4 neutral
    code = {"none": 0, "ours": 1, "ally": 2, "enemy": 3, "neutral": 4}
    for p in np.unique(ids):
        if p > 0:
            side_arr[int(p)] = code[_side(sit, int(p))]
    sides = side_arr[ids]
    palette = np.zeros((5, 3), dtype=np.float32)
    for k, v in code.items():
        palette[v] = {"none": SEA, "ours": OURS, "ally": ALLY, "enemy": ENEMY, "neutral": NEUTRAL}[k]
    canvas = palette[sides]
    # ── 地形底色（半透明叠在控制色上）──
    terr_arr = np.zeros(maxid, dtype=np.int8)
    tkeys = ["plains", "forest", "jungle", "hills", "mountain", "marsh", "urban", "desert"]
    tindex = {k: i + 1 for i, k in enumerate(tkeys)}
    if geo is not None:
        for p in np.unique(ids):
            if p > 0:
                terr_arr[int(p)] = tindex.get(geo.terrain_of(int(p))["key"], 0)
    terrs = terr_arr[ids]
    tint = np.zeros((len(tkeys) + 1, 3), dtype=np.float32)
    alpha = np.zeros(len(tkeys) + 1, dtype=np.float32)
    for k, i in tindex.items():
        if k in TERRAIN_TINT:
            tint[i] = TERRAIN_TINT[k]
            alpha[i] = TERRAIN_ALPHA.get(k, 0.3)
    a = alpha[terrs][..., None]
    canvas = canvas * (1.0 - a) + tint[terrs] * a
    # ── 省界 / 前线蒙版 ──
    edge = np.zeros((H, W), dtype=bool)
    edge[:, 1:] |= ids[:, 1:] != ids[:, :-1]
    edge[1:, :] |= ids[1:, :] != ids[:-1, :]
    edge &= (ids > 0)
    fr = (sides == 1) | (sides == 2)
    en = sides == 3
    front = np.zeros_like(edge)
    front[:, 1:] |= fr[:, :-1] & en[:, 1:]
    front[:, :-1] |= fr[:, 1:] & en[:, :-1]
    front[1:, :] |= fr[:-1, :] & en[1:, :]
    front[:-1, :] |= fr[1:, :] & en[:-1, :]
    for _ in range(2):
        front[:, 1:] |= front[:, :-1]
        front[:-1, :] |= front[1:, :]
    img = Image.fromarray(np.clip(canvas, 0, 255).astype(np.uint8), "RGB")
    edge_img = Image.fromarray((edge * 255).astype(np.uint8), "L")
    front_img = Image.fromarray((front * 255).astype(np.uint8), "L")
    # ── 裁图 ──
    cent = base.centroids
    # 默认画面 = 主攻格所在段 + 轴线（12-09：生成关于谁的计划就画多大）
    me = int(((plan or {}).get("main_effort") or 0))
    main_sec = next((s for s in (pic or {}).get("sections") or [] if me and me in {int(r["prov"]) for r in s["rows"]}), None)
    default_focus = {int(r["prov"]) for r in (main_sec or {}).get("rows") or []} | set(((plan or {}).get("axis") or {}).get("path") or [])
    if not default_focus:
        default_focus = {int(r["prov"]) for s in (pic or {}).get("sections") or [] for r in s["rows"]}
    pts_all = [cent[p] for p in (focus or default_focus) if p in cent] or list(cent.values())
    xs = [p[0] for p in pts_all]
    ys = [p[1] for p in pts_all]
    mx = max(24.0, (max(xs) - min(xs)) * 0.06 + 12)
    my = max(24.0, (max(ys) - min(ys)) * 0.06 + 12)
    cx0, cx1 = max(0, int(min(xs) - mx)), min(W, int(max(xs) + mx))
    cy0, cy1 = max(0, int(min(ys) - my)), min(H, int(max(ys) + my))
    aspect = 16 / 10
    # 内容本来就窄/扁时不硬撑成 16:10，只保证不小于 4:3 到 2:1 之间
    w, h = cx1 - cx0, cy1 - cy0
    if w / max(1, h) < aspect:
        need = int(h * aspect)
        extra = (need - w) // 2
        cx0, cx1 = max(0, cx0 - extra), min(W, cx1 + extra)
    else:
        need = int(w / aspect)
        extra = (need - h) // 2
        cy0, cy1 = max(0, cy0 - extra), min(H, cy1 + extra)
    img = img.crop((cx0, cy0, cx1, cy1))
    sx = width / img.width
    size = (width, max(1, int(round(img.height * sx))))
    img = img.resize(size, Image.LANCZOS)
    arr = np.asarray(img).astype(np.float32)
    em = np.asarray(edge_img.crop((cx0, cy0, cx1, cy1)).resize(size, Image.BILINEAR)).astype(np.float32) / 255.0
    fm = np.asarray(front_img.crop((cx0, cy0, cx1, cy1)).resize(size, Image.BILINEAR)).astype(np.float32) / 255.0
    em = np.clip(em * 2.2, 0, 1)[..., None]
    fm = np.clip(fm * 1.6, 0, 1)[..., None]
    arr = arr * (1 - em) + np.asarray(BORDER, dtype=np.float32) * em
    arr = arr * (1 - fm) + np.asarray(FRONT, dtype=np.float32) * fm
    img = Image.fromarray(arr.astype(np.uint8), "RGB")
    PW = 540 if side_panel else 0
    sheet = Image.new("RGB", (width + PW, img.height), PAPER)
    sheet.paste(img, (0, 0))
    draw = ImageDraw.Draw(sheet)

    def xy(p: int):
        c = cent.get(int(p))
        if not c:
            return None
        return ((c[0] - cx0) * sx, (c[1] - cy0) * sx)

    def in_crop(p: int) -> bool:
        q = xy(p)
        return bool(q) and 0 <= q[0] < width and 0 <= q[1] < img.height

    def pn(p: int) -> str:
        try:
            return str(namer(int(p))) if namer else f"省{p}"
        except Exception:  # noqa: BLE001
            return f"省{p}"

    plan_country = (plan or {}).get("country") or ((pic or {}).get("sections") or [{}])[0].get("country") or ""
    if not plan_country and pic and len(pic.get("sections") or []) == 1:
        plan_country = pic["sections"][0].get("country") or ""

    def is_plan_enemy(p: int) -> bool:
        c = sit["ctrl"].get(int(p))
        return bool(plan_country) and c == plan_country

    def terr(p: int) -> dict:
        return geo.terrain_of(int(p)) if geo is not None else {"name": "", "key": "", "width": 0, "attack_penalty": 0.0}

    def sup_at(p: int):
        if not supply:
            return None
        v = (supply.get("prov_total") or {}).get(int(p))
        return float(v) if v is not None else None

    def enemies(p: int) -> int:
        slot = sit["dist"].get(int(p)) or {}
        return sum(int(v) for k, v in slot.items() if k not in sit["friend"])

    # ── 铁路（线粗按等级）──
    rail = getattr(geo, "rail", None) if geo is not None else None
    if rail:
        seen = set()
        for a_, nbrs in rail.items():
            if not in_crop(a_):
                continue
            for b_, lv in nbrs.items():
                key = (a_, b_) if a_ < b_ else (b_, a_)
                if key in seen or not in_crop(b_):
                    continue
                seen.add(key)
                draw.line([xy(a_), xy(b_)], fill=RAIL, width=max(1, min(4, int(lv))))
    # ── 补给站（我方蓝方块写吞吐；敌方红圈）──
    hubs = getattr(geo, "hubs", None) if geo is not None else None
    f_hub = _font(12, bold=True)
    if hubs:
        hub_thr = (supply or {}).get("hubs") or {}
        for hp in hubs:
            if not in_crop(hp):
                continue
            q = xy(hp)
            side = _side(sit, hp)
            if side == "enemy" and plan_country and not is_plan_enemy(hp):
                continue                                   # 别国的补给站不画（这份计划只针对一国）
            thr = (hub_thr.get(hp) or {}).get("throughput")
            if side in ("ours", "ally") and thr:
                draw.rectangle([q[0] - 9, q[1] - 9, q[0] + 9, q[1] + 9], fill=(235, 240, 248), outline=HUB_OURS, width=3)
                draw.text((q[0], q[1]), str(int(thr)), fill=HUB_OURS, font=f_hub, anchor="mm")
            elif side == "enemy":
                draw.ellipse([q[0] - 8, q[1] - 8, q[0] + 8, q[1] + 8], fill=(240, 220, 220), outline=HUB_ENEMY, width=3)
    # ── 胜利点：小黑点 + 名字（≥10 的写名）──
    f_vp = _font(12)
    vp = sit.get("vp") or {}
    for p, v in vp.items():
        if v < 5 or not in_crop(p):
            continue
        if plan_country and not is_plan_enemy(p) and not (plan and plan.get("axis") and int(plan["axis"].get("target") or 0) == int(p)):
            continue
        q = xy(p)
        draw.ellipse([q[0] - 3, q[1] - 3, q[0] + 3, q[1] + 3], fill=(30, 30, 30))
        if v >= 10 and not (plan and plan.get("axis") and int(plan["axis"].get("target") or 0) == int(p)):
            draw.text((q[0] + 6, q[1] - 6), f"{pn(p)} {v}", fill=INK, font=f_vp)
    # ── 地形符号（山地 ▲ / 沼泽 ≈ / 城市 ■）──
    f_glyph = _font(15, bold=True)
    if geo is not None:
        shown = 0
        for p in np.unique(ids):
            if p <= 0 or not in_crop(p):
                continue
            k = terr(p)["key"]
            g = TERRAIN_GLYPH.get(k)
            if g and shown < 140:
                q = xy(p)
                col = {"mountain": (70, 50, 30), "marsh": (40, 70, 90), "urban": (40, 40, 40)}.get(k, (60, 80, 60))
                draw.text((q[0] + 10, q[1] + 8), g, fill=col, font=f_glyph, anchor="mm")
                shown += 1
    # ── 包围圈：突出部淡红 ──
    if plan and plan.get("type") == "encircle" and plan.get("pocket_provs"):
        for p in plan["pocket_provs"]:
            q = xy(p)
            if q:
                draw.ellipse([q[0] - 10, q[1] - 10, q[0] + 10, q[1] + 10], fill=(214, 150, 150))
    # ── 钉住的段（只钉交战中的）：带短齿的灰线 ──
    if pic and plan:
        pin_names = {x["name"] for x in (plan.get("pins") or []) if x.get("hold") and x.get("kind") != "未交战"}
        for s in pic.get("sections") or []:
            if s.get("name") in pin_names:
                pts = [xy(int(r["prov"])) for r in s["rows"]]
                pts = [p for p in pts if p]
                if len(pts) >= 2:
                    pts.sort()
                    _dashed_line(draw, pts, PIN, 5, 10, 6)
                    mid = pts[len(pts) // 2]
                    draw.text((mid[0], mid[1] - 18), "钉住", fill=PIN, font=_font(14, bold=True), anchor="mm")
    # ── 兵力符号 ──
    f_sym = _font(11, bold=True)
    f_sym2 = _font(11, bold=True)
    if pic:
        rows = [r for s in pic.get("sections") or [] for r in s["rows"]]
        # 二线：接壤省往里一跳的敌军（空心菱形）
        depth_rows = {}
        if adj:
            for r in rows:
                for nb0 in adj.get(int(r["prov"])) or ():
                    nb = int(nb0)
                    if _side(sit, nb) != "enemy" or any(int(x["prov"]) == nb for x in rows):
                        continue
                    n = enemies(nb)
                    if n > 0:
                        depth_rows[nb] = n
        for p, n in list(depth_rows.items())[:80]:
            q = xy(p)
            if q:
                x, y = q
                d = 5
                draw.polygon([(x, y - d), (x + d, y), (x, y + d), (x - d, y)], outline=(150, 60, 60), fill=(236, 200, 200))
                if n >= 3:
                    draw.text((x + d + 1, y - 6), str(n), fill=(120, 30, 30), font=_font(10, bold=True), anchor="lm")
        rows.sort(key=lambda r: -(int(r["enemy"]) + int(r["facing"])))
        drawn = 0
        for r in rows:
            if drawn >= 80:
                break
            q = xy(int(r["prov"]))
            if not q:
                continue
            x, y = q
            if int(r["enemy"]) > 0:
                d = 7                                              # 菱形 14px，不把省盖住；数字写在右边
                draw.polygon([(x, y - d), (x + d, y), (x, y + d), (x - d, y)], fill=(190, 60, 60), outline=(110, 15, 15))
                draw.text((x + d + 2, y), str(r["enemy"]), fill=(110, 15, 15), font=f_sym, anchor="lm")
                drawn += 1
            if int(r["facing"]) > 0:
                draw.rectangle([x - 17, y + 6, x - 3, y + 15], fill=(60, 90, 140), outline=(20, 40, 80))
                draw.text((x - 19, y + 10), str(r["facing"]), fill=(20, 40, 80), font=f_sym2, anchor="rm")
                drawn += 1
    # ── 薄弱点圈 ──
    if analysis:
        for sp in analysis.get("spots") or []:
            if sp["verdict"] != "主攻候选":
                continue
            q = xy(int(sp["prov"]))
            if q:
                x, y = q
                for a_ in range(0, 360, 30):
                    draw.arc([x - 12, y - 12, x + 12, y + 12], a_, a_ + 18, fill=WEAK, width=2)
    # ── 计划：箭头 / 目标星 / 暗区 ──
    f_lbl = _font(14, bold=True)
    axis_rows = []
    if plan and plan.get("ok"):
        paths = []
        if plan.get("type") == "encircle":
            for key, label in (("pincer_a", "北钳"), ("pincer_b", "南钳")):
                pts = [xy(p) for p in plan[key]]
                pts = [p for p in pts if p]
                if len(pts) >= 2:
                    sm = _smooth(pts)
                    draw.line(sm, fill=ARROW, width=6, joint="curve")
                    _arrowhead(draw, sm[-2], sm[-1], ARROW, 20)
                    draw.text((sm[len(sm) // 2][0], sm[len(sm) // 2][1] - 16), label, fill=ARROW, font=f_lbl, anchor="mm")
                    paths.append((label, plan[key]))
            q = xy(int(plan["meet"]))
            if q:
                draw.ellipse([q[0] - 16, q[1] - 16, q[0] + 16, q[1] + 16], outline=POCKET, width=5)
                draw.text((q[0], q[1] - 30), f"捏口 · 围 {plan['pocket_divs']} 师", fill=POCKET, font=f_lbl, anchor="mm")
        else:
            p1 = [xy(p) for p in plan["phase1"]]
            p1 = [p for p in p1 if p]
            if len(p1) >= 2:
                sm = _smooth(p1)
                draw.line(sm, fill=ARROW, width=6, joint="curve")
                _arrowhead(draw, sm[-2], sm[-1], ARROW, 20)
                draw.text((sm[len(sm) // 2][0], sm[len(sm) // 2][1] - 16), "第一阶段", fill=ARROW, font=f_lbl, anchor="mm")
            p2 = [xy(p) for p in plan.get("phase2") or []]
            p2 = [p for p in p2 if p]
            if len(p2) >= 2:
                sm = _smooth(p2)
                _dashed_line(draw, sm, ARROW2, 5, 14, 9)
                _arrowhead(draw, sm[-2], sm[-1], ARROW2, 20)
                draw.text((sm[len(sm) // 2][0], sm[len(sm) // 2][1] - 16), "第二阶段", fill=ARROW2, font=f_lbl, anchor="mm")
            paths.append(("轴线", (plan.get("axis") or {}).get("path") or []))
            ax = plan.get("axis") or {}
            q = xy(int(ax.get("target") or 0)) if ax.get("target") else None
            if q:
                x, y = q
                star = []
                for i in range(10):
                    r = 13 if i % 2 == 0 else 6
                    a_ = -math.pi / 2 + i * math.pi / 5
                    star.append((x + r * math.cos(a_), y + r * math.sin(a_)))
                draw.polygon(star, fill=(220, 170, 30), outline=(120, 80, 10))
                draw.text((x, y + 22), f"目标 {pn(int(ax['target']))}", fill=(120, 80, 10), font=_font(13, bold=True), anchor="mm")
        # 轴线逐省：暗区画红斜纹 + 「暗区」，地形写在省名旁
        for _label, path in paths:
            for i, p in enumerate(path):
                q = xy(int(p))
                if not q:
                    continue
                x, y = q
                t = terr(p)
                s_ = sup_at(p)
                axis_rows.append({"prov": int(p), "name": pn(p), "hop": i, "terrain": t["name"], "penalty": float(t["attack_penalty"]),
                                  "supply": s_, "enemy": enemies(p)})
                if s_ is not None and s_ < 2.0:
                    for k in range(-16, 17, 6):               # 红斜纹
                        draw.line([(x + k, y - 18), (x + k + 12, y + 18)], fill=DARK, width=2)
                    draw.text((x, y - 28), "暗区", fill=DARK, font=_font(13, bold=True), anchor="mm")
                if t["name"] and t["name"] not in ("平原",):
                    draw.text((x - 12, y + 24), t["name"], fill=(60, 50, 40), font=_font(13, bold=True), anchor="mm")
    # ── 标题 ──
    f_title = _font(26, bold=True)
    f_sub = _font(15)
    f_leg = _font(14)
    f_panel = _font(14)
    f_panel_b = _font(16, bold=True)
    pad = 16
    tw = _text_w(draw, title, f_title)
    box = [pad, pad, pad + max(tw, _text_w(draw, subtitle, f_sub)) + 28, pad + 78]
    draw.rectangle(box, fill=(252, 249, 240), outline=(120, 110, 96), width=2)
    draw.text((pad + 14, pad + 8), title, fill=INK, font=f_title)
    draw.text((pad + 14, pad + 46), subtitle, fill=(80, 72, 64), font=f_sub)
    # ── 图例（左下）──
    items = [("我方", OURS), ("盟友", ALLY), ("敌国（交战中）", ENEMY), ("未交战", NEUTRAL), ("前线", FRONT)]
    n_leg = len(items) + 9
    lx, ly = pad, img.height - pad - 24 * n_leg - 24
    draw.rectangle([lx, ly, lx + 190, img.height - pad], fill=(252, 249, 240), outline=(120, 110, 96), width=2)
    yy = ly + 10
    for label, c in items:
        draw.rectangle([lx + 10, yy + 2, lx + 34, yy + 15], fill=c, outline=(90, 86, 80))
        draw.text((lx + 44, yy), label, fill=INK, font=f_leg)
        yy += 24
    draw.polygon([(lx + 22, yy - 2), (lx + 34, yy + 6), (lx + 22, yy + 14), (lx + 10, yy + 6)], fill=(190, 60, 60), outline=(110, 15, 15))
    draw.text((lx + 44, yy), "敌军 N 师（接壤省）", fill=INK, font=f_leg)
    yy += 24
    draw.polygon([(lx + 22, yy - 2), (lx + 32, yy + 6), (lx + 22, yy + 14), (lx + 12, yy + 6)], outline=(150, 60, 60), fill=(236, 200, 200))
    draw.text((lx + 44, yy), "敌军二线（往里一跳）", fill=INK, font=f_leg)
    yy += 24
    draw.rectangle([lx + 10, yy, lx + 36, yy + 16], fill=(60, 90, 140), outline=(20, 40, 80))
    draw.text((lx + 18, yy + 8), "9", fill="white", font=f_sym2, anchor="mm")
    draw.text((lx + 44, yy), "我军 N 师（接壤省旁）", fill=INK, font=f_leg)
    yy += 24
    draw.line([(lx + 10, yy + 8), (lx + 36, yy + 8)], fill=ARROW, width=6)
    draw.text((lx + 44, yy), "推进：实线一阶段，虚线二阶段", fill=INK, font=f_leg)
    yy += 24
    draw.line([(lx + 10, yy + 8), (lx + 36, yy + 8)], fill=RAIL, width=3)
    draw.text((lx + 44, yy), "铁路（粗=等级高）", fill=INK, font=f_leg)
    yy += 24
    draw.rectangle([lx + 12, yy, lx + 34, yy + 16], fill=(235, 240, 248), outline=HUB_OURS, width=3)
    draw.text((lx + 44, yy), "我方补给站（数字=吞吐）", fill=INK, font=f_leg)
    yy += 24
    draw.ellipse([lx + 12, yy, lx + 34, yy + 16], fill=(240, 220, 220), outline=HUB_ENEMY, width=3)
    draw.text((lx + 44, yy), "敌方补给站", fill=INK, font=f_leg)
    yy += 24
    for k in range(-6, 7, 6):
        draw.line([(lx + 20 + k, yy + 2), (lx + 26 + k, yy + 16)], fill=DARK, width=2)
    draw.text((lx + 44, yy), "补给暗区（估算<2）", fill=INK, font=f_leg)
    yy += 24
    draw.text((lx + 12, yy), "▲山地 △丘陵 ≈沼泽 ■城市", fill=INK, font=f_leg)
    yy += 24
    draw.text((lx + 12, yy), "●胜利点  ○薄弱点  星=目标", fill=INK, font=f_leg)
    # ── 右侧面板：兵力 / 轴线 / 钉住 ──
    if side_panel:
        px0 = width + 14
        py = pad + 4
        f_order = _font(15)
        f_order_b = _font(17, bold=True)
        if plan and plan.get("order"):
            draw.text((px0, py), "作战计划（参谋部拟）", fill=(120, 20, 20), font=f_order_b)
            py += 28
            for clause in plan["order"]:
                for ln in _wrap(draw, clause, f_order, PW - 24):
                    draw.text((px0, py), ln, fill=INK, font=f_order)
                    py += 21
                py += 4
            py += 10
        draw.text((px0, py), f"兵力对比（{'按段' if not plan_country else plan_country}）", fill=INK, font=f_panel_b)
        py += 26
        tot_e = tot_f = 0
        for s in (pic or {}).get("sections") or []:
            e_, f_ = int(s.get("enemy_total") or 0), int(s.get("facing_total") or 0)
            tot_e += e_
            tot_f += f_
            nm = str(s.get("name") or s.get("country") or "")
            line1 = f"{nm[:14]}  敌 {e_} / 我 {f_}"
            draw.text((px0, py), line1, fill=INK, font=f_panel)
            py += 20
            draw.text((px0 + 14, py), f"二线 {int(s.get('second_line') or 0)} · 预备 {int(s.get('reserve_total') or 0)}", fill=(90, 84, 76), font=f_leg)
            py += 20
        draw.text((px0, py), f"合计：敌 {tot_e} 师 / 我 {tot_f} 师", fill=(120, 20, 20), font=f_panel_b)
        py += 34
        draw.text((px0, py), "推进轴线（逐省）", fill=INK, font=f_panel_b)
        py += 24
        if axis_rows:
            for row in axis_rows:
                sup_s = "补给?" if row["supply"] is None else f"补给 {row['supply']:.1f}" + ("⚠" if row["supply"] < 2 else "")
                pen = f" {int(round(row['penalty'] * 100)):+d}%" if row["penalty"] else ""
                draw.text((px0, py), f"{row['hop']}格 {row['name'][:8]}", fill=INK, font=f_panel)
                draw.text((px0 + 150, py), f"{row['terrain']}{pen}", fill=(60, 50, 40), font=f_panel)
                draw.text((px0 + 290, py), f"敌 {row['enemy']}", fill=(120, 20, 20), font=f_panel)
                draw.text((px0 + 345, py), sup_s, fill=(120, 20, 20) if (row["supply"] is not None and row["supply"] < 2) else (40, 70, 120), font=f_panel)
                py += 20
        else:
            draw.text((px0, py), "（没有推进轴线）", fill=(90, 84, 76), font=f_panel)
            py += 20
        py += 14
        if plan and plan.get("ok"):
            if plan.get("second_echelon"):
                draw.text((px0, py), f"投入 {plan.get('committed', '?')} 师 · 第二梯队 {plan['second_echelon']} 师", fill=INK, font=f_panel)
                py += 22
            pins = [x for x in (plan.get("pins") or []) if x.get("hold") and x.get("kind") != "未交战"]
            if pins:
                draw.text((px0, py), "钉住（只画前线不进攻）", fill=INK, font=f_panel_b)
                py += 22
                for x in pins[:6]:
                    draw.text((px0, py), f"{x['name'][:12]}：敌 {x['enemy']}，留 {x['hold']} 师", fill=(70, 66, 60), font=f_panel)
                    py += 20
            rk = plan.get("risks") or {}
            risks = []
            for x in (rk.get("dark") or [])[:3]:
                risks.append(f"暗区 {pn(x['prov'])}（第 {x['hops']} 格）")
            for x in (rk.get("exposed") or [])[:3]:
                risks.append(f"走廊旁敌 {pn(x['prov'])} {x['flank']} 师")
            for x in (rk.get("bad_terrain") or [])[:3]:
                risks.append(f"{pn(x['prov'])} {x['terrain']} {int(x['penalty'] * 100)}%")
            if risks:
                py += 8
                draw.text((px0, py), "风险", fill=(120, 20, 20), font=f_panel_b)
                py += 22
                for s_ in risks[:6]:
                    for ln in _wrap(draw, "⚠ " + s_, f_panel, PW - 20)[:2]:
                        draw.text((px0, py), ln, fill=(120, 20, 20), font=f_panel)
                        py += 20
    # ── 脚注（地图右下）──
    if footnote:
        fw = _text_w(draw, footnote, f_leg)
        draw.rectangle([width - pad - fw - 20, img.height - pad - 28, width - pad, img.height - pad],
                       fill=(252, 249, 240), outline=(120, 110, 96), width=1)
        draw.text((width - pad - fw - 10, img.height - pad - 24), footnote, fill=(90, 84, 76), font=f_leg)
    out_path = out_path or (Path(".") / f"warmap_{int(time.time())}.png")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, "PNG")
    return {"path": str(out_path), "width": sheet.width, "height": sheet.height,
            "crop": [cx0, cy0, cx1, cy1], "scale": round(sx, 4), "base": [W, H]}


__all__ = ["BaseMap", "load_base", "render", "TERRAIN_CN"]
