"""战争形势图（0.18.0）：把一份局势 + 一份计划画成历史教科书那种「某某战争形势图」。

用户 12-08：
> 向主人以战略计划图的形式展示，类似于历史学科上的某某战争形势图一样

画法（Pillow + numpy，宿主自带）：
- 底图：游戏的 `map/provinces.bmp` 缩到 1800 宽，每个像素按 definition.csv 的颜色查回省号，
  再按**实际控制者**着色：我方蓝灰、盟友浅蓝灰、敌国浅红、未交战米色、海淡蓝；省界细线；**前线一条粗线**。
- 符号：敌军红菱形「7」、我军蓝方块「4」，画在接壤省的重心上；薄弱点红色虚线圈。
- 箭头：阶段一实心蓝箭头，阶段二虚线；包饺子两钳各一支，捏口点画圈；钉住的段画带短齿的线。
- 目标星 + 地名；标题栏「德波战争形势图 · 1939年12月1日 · 参谋部拟」；图例；脚注写数据时刻。

省重心从缩略图上算（每个省号的像素平均坐标），不依赖别的索引。
"""

from __future__ import annotations

import math
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# 颜色（教科书风：低饱和）
SEA = (214, 226, 238)
LAKE = (206, 220, 234)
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

FONT_CANDIDATES = [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\msyhbd.ttc"]


def _font(size: int, bold: bool = False):
    for i, fp in enumerate(FONT_CANDIDATES):
        if bold and i == 0 and Path(FONT_CANDIDATES[2]).exists():
            fp = FONT_CANDIDATES[2]
        try:
            return ImageFont.truetype(fp, size)
        except Exception:  # noqa: BLE001
            continue
    return ImageFont.load_default()


class BaseMap:
    """省位图 → 缩略的省号矩阵 + 重心。按 bmp 的 mtime/大小缓存。"""

    def __init__(self, prov_ids: np.ndarray, x0: int, y0: int, scale: float, centroids: dict, land: np.ndarray) -> None:
        self.ids = prov_ids              # (H, W) 省号，0 = 海/无
        self.x0, self.y0 = x0, y0        # 裁掉四周空海之后的偏移（缩略图坐标）
        self.scale = scale               # 原图 → 缩略图
        self.centroids = centroids       # 省 → (x, y) 缩略图坐标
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
    """width=0 → 原生分辨率（5632 宽），区域裁图才不会被放大糊掉；缓存一份约 3 MB。"""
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
    pos = np.searchsorted(pk, key)
    pos = np.clip(pos, 0, len(pk) - 1)
    ids = np.where(pk[pos] == key, pid[pos], 0).astype(np.int32)
    land = ids > 0
    # 裁掉空海：只留有省的区域 + 一点边
    ys, xs = np.where(land)
    if len(xs) == 0:
        raise ValueError("provinces.bmp 里一个省都没认出来（definition.csv 对不上？）")
    m = 12
    x0, x1 = max(0, int(xs.min()) - m), min(ids.shape[1], int(xs.max()) + m)
    y0, y1 = max(0, int(ys.min()) - m), min(ids.shape[0], int(ys.max()) + m)
    ids = ids[y0:y1, x0:x1]
    land = land[y0:y1, x0:x1]
    # 重心：每个省号的像素平均坐标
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


def render(sit: dict, base: BaseMap, plan: dict | None, pic: dict | None, analysis: dict | None,
           geo, title: str, subtitle: str = "", footnote: str = "", out_path: Path | None = None,
           focus: list[int] | None = None, width: int = 1600) -> dict:
    """画一张形势图。`focus`：要画进画面的省（默认：全部接壤省 + 计划轴线），按它们的外接框裁图。"""
    ids = base.ids
    H, W = ids.shape
    # ── 上色 ──
    # ── 每省属于哪边（查表，不逐像素循环）──
    maxid = int(ids.max()) + 1
    side_arr = np.zeros(maxid, dtype=np.int8)        # 0 none 1 ours 2 ally 3 enemy 4 neutral
    code = {"none": 0, "ours": 1, "ally": 2, "enemy": 3, "neutral": 4}
    for p in np.unique(ids):
        if p > 0:
            side_arr[int(p)] = code[_side(sit, int(p))]
    sides = side_arr[ids]
    palette = np.zeros((5, 3), dtype=np.uint8)
    for k, v in code.items():
        palette[v] = {"none": SEA, "ours": OURS, "ally": ALLY, "enemy": ENEMY, "neutral": NEUTRAL}[k]
    canvas = palette[sides]
    canvas[ids == 0] = SEA
    # 省界：相邻像素省号不同处
    edge = np.zeros((H, W), dtype=bool)
    edge[:, 1:] |= ids[:, 1:] != ids[:, :-1]
    edge[1:, :] |= ids[1:, :] != ids[:-1, :]
    edge &= (ids > 0)
    # 前线：我方/盟友的省 挨着 敌方省（膨两格，线粗一点）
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
    img = Image.fromarray(canvas, "RGB")
    edge_img = Image.fromarray((edge * 255).astype(np.uint8), "L")
    front_img = Image.fromarray((front * 255).astype(np.uint8), "L")
    # ── 裁图：关注区域的外接框 + 边 ──
    cent = base.centroids
    pts_all = [cent[p] for p in (focus or []) if p in cent]
    if not pts_all:
        pts_all = list(cent.values())
    xs = [p[0] for p in pts_all]
    ys = [p[1] for p in pts_all]
    mx = max(40.0, (max(xs) - min(xs)) * 0.25 + 30)
    my = max(40.0, (max(ys) - min(ys)) * 0.25 + 30)
    cx0, cx1 = max(0, int(min(xs) - mx)), min(W, int(max(xs) + mx))
    cy0, cy1 = max(0, int(min(ys) - my)), min(H, int(max(ys) + my))
    # 16:9 附近
    aspect = 16 / 9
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
    # 省界/前线：蒙版跟着缩，叠在缩小后的图上（线不会被缩没，也不会锯齿）
    arr = np.asarray(img).astype(np.float32)
    em = np.asarray(edge_img.crop((cx0, cy0, cx1, cy1)).resize(size, Image.BILINEAR)).astype(np.float32) / 255.0
    fm = np.asarray(front_img.crop((cx0, cy0, cx1, cy1)).resize(size, Image.BILINEAR)).astype(np.float32) / 255.0
    em = np.clip(em * 2.2, 0, 1)[..., None]
    fm = np.clip(fm * 1.6, 0, 1)[..., None]
    arr = arr * (1 - em) + np.asarray(BORDER, dtype=np.float32) * em
    arr = arr * (1 - fm) + np.asarray(FRONT, dtype=np.float32) * fm
    img = Image.fromarray(arr.astype(np.uint8), "RGB")
    draw = ImageDraw.Draw(img)

    def xy(p: int):
        c = cent.get(int(p))
        if not c:
            return None
        return ((c[0] - cx0) * sx, (c[1] - cy0) * sx)

    # ── 包围圈：突出部画红色虚线轮廓（填一层淡红）──
    if plan and plan.get("type") == "encircle" and plan.get("pocket_provs"):
        for p in plan["pocket_provs"]:
            q = xy(p)
            if q:
                draw.ellipse([q[0] - 9, q[1] - 9, q[0] + 9, q[1] + 9], fill=(214, 150, 150))
    # ── 钉住的段：沿接壤省画一条带短齿的灰线 ──
    if pic and plan:
        pin_names = {x["name"] for x in (plan.get("pins") or []) if x.get("hold")}
        for s in pic.get("sections") or []:
            if s.get("name") in pin_names:
                pts = [xy(int(r["prov"])) for r in s["rows"]]
                pts = [p for p in pts if p]
                if len(pts) >= 2:
                    pts.sort()
                    _dashed_line(draw, pts, PIN, 4, 10, 6)
    # ── 符号：敌军红菱形、我军蓝方块 ──
    f_sym = _font(13, bold=True)
    if pic:
        rows = [r for s in pic.get("sections") or [] for r in s["rows"]]
        rows.sort(key=lambda r: -(int(r["enemy"]) + int(r["facing"])))
        drawn = 0
        for r in rows:
            if drawn >= 60:
                break
            q = xy(int(r["prov"]))
            if not q:
                continue
            if int(r["enemy"]) > 0:
                x, y = q
                d = 11
                draw.polygon([(x, y - d), (x + d, y), (x, y + d), (x - d, y)], fill=(190, 60, 60), outline=(120, 20, 20))
                draw.text((x, y), str(r["enemy"]), fill="white", font=f_sym, anchor="mm")
                drawn += 1
        for r in rows:
            if drawn >= 80:
                break
            if int(r["facing"]) > 0 and int(r["enemy"]) == 0:
                q = xy(int(r["prov"]))
                if q:
                    x, y = q
                    draw.rectangle([x - 10, y - 7, x + 10, y + 7], fill=(60, 90, 140), outline=(20, 40, 80))
                    draw.text((x, y), str(r["facing"]), fill="white", font=f_sym, anchor="mm")
                    drawn += 1
    # ── 薄弱点圈 ──
    if analysis:
        for sp in analysis.get("spots") or []:
            if sp["verdict"] != "主攻候选":
                continue
            q = xy(int(sp["prov"]))
            if q:
                x, y = q
                for a in range(0, 360, 30):
                    draw.arc([x - 16, y - 16, x + 16, y + 16], a, a + 18, fill=WEAK, width=3)
    # ── 箭头 ──
    f_lbl = _font(15, bold=True)
    if plan and plan.get("ok"):
        if plan.get("type") == "encircle":
            for key, label in (("pincer_a", "北钳"), ("pincer_b", "南钳")):
                pts = [xy(p) for p in plan[key]]
                pts = [p for p in pts if p]
                if len(pts) >= 2:
                    sm = _smooth(pts)
                    draw.line(sm, fill=ARROW, width=7, joint="curve")
                    _arrowhead(draw, sm[-2], sm[-1], ARROW, 22)
                    draw.text((sm[len(sm) // 2][0], sm[len(sm) // 2][1] - 14), label, fill=ARROW, font=f_lbl, anchor="mm")
            q = xy(int(plan["meet"]))
            if q:
                draw.ellipse([q[0] - 14, q[1] - 14, q[0] + 14, q[1] + 14], outline=POCKET, width=4)
                draw.text((q[0], q[1] - 26), f"捏口 · 围 {plan['pocket_divs']} 师", fill=POCKET, font=f_lbl, anchor="mm")
        else:
            p1 = [xy(p) for p in plan["phase1"]]
            p1 = [p for p in p1 if p]
            if len(p1) >= 2:
                sm = _smooth(p1)
                draw.line(sm, fill=ARROW, width=7, joint="curve")
                _arrowhead(draw, sm[-2], sm[-1], ARROW, 22)
                draw.text((sm[len(sm) // 2][0], sm[len(sm) // 2][1] - 14), "第一阶段", fill=ARROW, font=f_lbl, anchor="mm")
            p2 = [xy(p) for p in plan.get("phase2") or []]
            p2 = [p for p in p2 if p]
            if len(p2) >= 2:
                sm = _smooth(p2)
                _dashed_line(draw, sm, ARROW2, 6, 16, 10)
                _arrowhead(draw, sm[-2], sm[-1], ARROW2, 22)
                draw.text((sm[len(sm) // 2][0], sm[len(sm) // 2][1] - 14), "第二阶段", fill=ARROW2, font=f_lbl, anchor="mm")
            # 目标星
            ax = plan.get("axis") or {}
            q = xy(int(ax.get("target") or 0)) if ax.get("target") else None
            if q:
                x, y = q
                star = []
                for i in range(10):
                    r = 16 if i % 2 == 0 else 7
                    a = -math.pi / 2 + i * math.pi / 5
                    star.append((x + r * math.cos(a), y + r * math.sin(a)))
                draw.polygon(star, fill=(220, 170, 30), outline=(120, 80, 10))
    # ── 标题 / 图例 / 脚注 ──
    f_title = _font(26, bold=True)
    f_sub = _font(15)
    f_leg = _font(14)
    pad = 16
    tw = draw.textlength(title, font=f_title)
    box = [pad, pad, pad + max(tw, draw.textlength(subtitle, font=f_sub)) + 28, pad + 76]
    draw.rectangle(box, fill=(252, 249, 240), outline=(120, 110, 96), width=2)
    draw.text((pad + 14, pad + 8), title, fill=INK, font=f_title)
    draw.text((pad + 14, pad + 46), subtitle, fill=(80, 72, 64), font=f_sub)
    # 图例（左下）
    items = [("我方", OURS), ("盟友", ALLY), ("敌国", ENEMY), ("未交战", NEUTRAL), ("前线", FRONT)]
    lx, ly = pad, img.height - pad - 30 * len(items) - 34
    draw.rectangle([lx, ly, lx + 150, img.height - pad], fill=(252, 249, 240), outline=(120, 110, 96), width=2)
    for i, (label, c) in enumerate(items):
        yy = ly + 10 + i * 26
        draw.rectangle([lx + 10, yy, lx + 34, yy + 14], fill=c, outline=(90, 86, 80))
        draw.text((lx + 44, yy - 1), label, fill=INK, font=f_leg)
    yy = ly + 10 + len(items) * 26
    draw.polygon([(lx + 22, yy), (lx + 32, yy + 7), (lx + 22, yy + 14), (lx + 12, yy + 7)], fill=(190, 60, 60))
    draw.text((lx + 44, yy - 1), "敌军 N 师", fill=INK, font=f_leg)
    draw.line([(lx + 10, yy + 30), (lx + 34, yy + 30)], fill=ARROW, width=5)
    draw.text((lx + 44, yy + 22), "推进箭头（虚线=第二阶段）", fill=INK, font=f_leg)
    # 脚注（右下）
    if footnote:
        fw = draw.textlength(footnote, font=f_leg)
        draw.rectangle([img.width - pad - fw - 20, img.height - pad - 30, img.width - pad, img.height - pad],
                       fill=(252, 249, 240), outline=(120, 110, 96), width=1)
        draw.text((img.width - pad - fw - 10, img.height - pad - 25), footnote, fill=(90, 84, 76), font=f_leg)
    out_path = out_path or (Path(".") / f"warmap_{int(time.time())}.png")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    return {"path": str(out_path), "width": img.width, "height": img.height,
            "crop": [cx0, cy0, cx1, cy1], "scale": round(sx, 4), "base": [W, H]}


__all__ = ["BaseMap", "load_base", "render"]
