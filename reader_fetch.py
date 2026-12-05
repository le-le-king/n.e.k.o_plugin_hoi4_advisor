"""一键拉取读内存程序（0.17.3）：点「启动游戏」时把 hoi4-reader 的三个 exe 拉到本地并启动。

为什么要拉：插件仓库不许放二进制（市场规则），三个 exe 住在 hoi4-reader 仓库的 Release 里。
第一次启动游戏时下载（一共不到 150 KB），之后校验过哈希就不重下。

下载地址：GitHub Release `https://github.com/le-le-king/hoi4-reader/releases/download/<tag>/<name>`，
不通就退到仓库 main 分支的 bin/。每个文件的 SHA-256 钉在 `MANIFEST` 里（跟 hoi4-reader 的
`bin/sha256.txt` 同源），对不上的文件不会落地——宁可用不了 reader 版，也不跑来路不明的 exe。
拉不到不算启动失败：读内存退回 DLL 那条路。
"""

from __future__ import annotations

import hashlib
import os
import time
import urllib.request
from pathlib import Path

ROLES = ("provinces", "fronts", "units")
FILES = tuple(f"hoi4-{r}.exe" for r in ROLES)

# 跟 hoi4-reader 的 bin/sha256.txt 同源；换版本时两个地方一起改
MANIFEST = {
    "v0.1.0": {
        "hoi4-provinces.exe": "0007f563d2831de7f6f3834ec355a9eaaf088ea1bee09aa80e6a34a76e5cd299",
        "hoi4-fronts.exe": "fd6544963bc7b3b4b924e0e03a5fb43ee9428e0c625faed970ae5c4987e95063",
        "hoi4-units.exe": "4ec349055cc3dc314068fbf6e07a50a850f252d95f30fbfa78013b981fa0d537",
    }
}
RELEASE_URL = "https://github.com/le-le-king/hoi4-reader/releases/download/{tag}/{name}"
RAW_URL = "https://raw.githubusercontent.com/le-le-king/hoi4-reader/main/bin/{name}"
MAX_BYTES = 4 * 1024 * 1024          # 四个文件最大也就几十 KB，给 4 MB 上限防下到网页
_UA = "hoi4-advisor-plugin/0.17 (reader fetch)"


class FetchError(RuntimeError):
    pass


def sha256_file(path: str | os.PathLike) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def missing(bindir: str | os.PathLike, release: str, manifest: dict | None = None) -> list[str]:
    """哪些文件缺了或哈希不对。"""
    want = (manifest or MANIFEST.get(release) or {})
    out = []
    for name in FILES:
        p = Path(bindir) / name
        if not p.is_file():
            out.append(name)
        elif want and sha256_file(p) != want.get(name):
            out.append(name)
    return out


def _download(url: str, timeout: float = 60.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise FetchError(f"{url} 太大了（>{MAX_BYTES} 字节），不是我们要的文件")
    if len(data) < 1024:
        raise FetchError(f"{url} 只有 {len(data)} 字节，多半是 404 页")
    return data


def ensure_readers(bindir: str | os.PathLike, release: str = "v0.1.0", progress=None,
                   manifest: dict | None = None, release_url: str | None = None,
                   raw_url: str | None = None) -> str:
    """三个 exe 都在且哈希对 → 返回「已有」；否则下载、校验、落地。

    progress(done, total, msg) 给面板进度条用。返回一句人话给启动清单。
    """
    tag = release or "v0.1.0"
    want = manifest or MANIFEST.get(tag) or {}
    bindir = Path(bindir)
    todo = missing(bindir, tag, manifest)
    if not todo:
        return "三个程序都在，哈希对"
    bindir.mkdir(parents=True, exist_ok=True)
    rel_tpl = release_url or RELEASE_URL
    raw_tpl = raw_url or RAW_URL
    errors: list[str] = []
    for i, name in enumerate(todo):
        if progress:
            progress(i, len(todo), f"下载 {name}（{i + 1}/{len(todo)}）")
        data = None
        for url in (rel_tpl.format(tag=tag, name=name), raw_tpl.format(tag=tag, name=name)):
            try:
                data = _download(url)
                break
            except Exception as exc:  # noqa: BLE001 两个源都不通才算失败
                errors.append(f"{url.split('/')[2]}: {type(exc).__name__}")
        if data is None:
            raise FetchError(f"{name} 下载失败（{'；'.join(errors[-2:])}）")
        digest = hashlib.sha256(data).hexdigest()
        if want.get(name) and digest != want[name]:
            raise FetchError(f"{name} 哈希不对（下到 {digest[:12]}，应为 {want[name][:12]}），不落地")
        tmp = bindir / f"{name}.part"
        tmp.write_bytes(data)
        os.replace(tmp, bindir / name)
        if progress:
            progress(i + 1, len(todo), f"{name} 已就位（{len(data) // 1024} KB）")
    return f"已拉取 {len(todo)} 个程序（{tag}）"


def _noop(*_a) -> None:
    pass


def ensure_async(bindir, release: str = "v0.1.0", done=None) -> None:
    """插件启动时的后台预热：缺就拉，拉不到只记一句。"""
    import threading

    def _run() -> None:
        try:
            ensure_readers(bindir, release)
            msg = "ok"
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"
        if done:
            done(msg)

    threading.Thread(target=_run, daemon=True, name="hoi4-reader-fetch").start()


__all__ = ["MANIFEST", "FILES", "FetchError", "ensure_readers", "ensure_async", "missing", "sha256_file"]
_ = time  # 保留：后面要加下载耗时统计
