# -*- coding: utf-8 -*-
"""离线用例：一键拉取（reader_fetch.py）——缺的下载、哈希不对不落地、都在就不下。用本地 file:// 当源。"""

import hashlib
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
def fake_release(tmp_path):
    """本地假装一个 Release：三个假 exe（>1 KB）+ 清单。"""
    RF = _load("reader_fetch")
    src = tmp_path / "release"
    src.mkdir()
    manifest = {}
    for name in RF.FILES:
        data = (name.encode() * 300)[:2048]
        (src / name).write_bytes(data)
        manifest[name] = hashlib.sha256(data).hexdigest()
    return RF, src, manifest


def test_fetch_missing_and_verify(fake_release, tmp_path):
    RF, src, manifest = fake_release
    bindir = tmp_path / "bin"
    log = []
    msg = RF.ensure_readers(bindir, "v9", progress=lambda d, t, m: log.append(m),
                            manifest=manifest, release_url=(src / "{name}").as_uri(),
                            raw_url=(src / "missing" / "{name}").as_uri())
    assert msg.startswith("已拉取 3 个程序")
    assert all((bindir / n).is_file() for n in RF.FILES)
    assert log and "已就位" in log[-1]
    assert RF.missing(bindir, "v9", manifest) == []
    # 都在了就不重下
    assert RF.ensure_readers(bindir, "v9", manifest=manifest, release_url="file:///nonexistent/{name}") == "三个程序都在，哈希对"


def test_bad_hash_not_written(fake_release, tmp_path):
    RF, src, manifest = fake_release
    bad = dict(manifest)
    bad[RF.FILES[0]] = "0" * 64
    bindir = tmp_path / "bin2"
    with pytest.raises(RF.FetchError, match="哈希不对"):
        RF.ensure_readers(bindir, "v9", manifest=bad, release_url=(src / "{name}").as_uri(),
                          raw_url=(src / "{name}").as_uri())
    assert not (bindir / RF.FILES[0]).exists()
    assert not list(bindir.glob("*.part"))


def test_unreachable_raises(fake_release, tmp_path):
    RF, _src, manifest = fake_release
    with pytest.raises(RF.FetchError, match="下载失败"):
        RF.ensure_readers(tmp_path / "bin3", "v9", manifest=manifest,
                          release_url="file:///definitely/not/here/{name}",
                          raw_url="file:///also/not/here/{name}")


def test_manifest_pinned():
    RF = _load("reader_fetch")
    assert set(RF.MANIFEST["v0.1.0"]) == set(RF.FILES)
    assert all(len(v) == 64 for v in RF.MANIFEST["v0.1.0"].values())
