# -*- coding: utf-8 -*-
"""离线用例：游戏路由的 CSRF 令牌（hostroute.py）——按宿主源码的顺序取：
环境变量 NEKO_AUTOSTART_CSRF_TOKEN → NEKO_INSTANCE_ID → 主服务器 /health 的 instance_id →
插件服务器 /security/csrf-token；主服务器只认自己那个令牌，拿错就是 403（12-06 真机语音回合）。"""

import importlib
import importlib.util
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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


class _FakeMain(BaseHTTPRequestHandler):
    seen: dict = {}
    port = 0
    # HTTP/1.1 长连接：HTTP/1.0 下服务端先关连接会在 Windows 回环上偶发 RST（WinError 10053），
    # 客户端这边就成了「路由起不来」——用例就飘了
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # noqa: D102
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._send(200, {"instance_id": "inst-123"})
        self._send(404, {"detail": "Not Found"})          # 主服务器没有 /security/csrf-token

    def do_POST(self):  # noqa: N802
        seen = type(self).seen
        seen["origin"] = self.headers.get("Origin")
        seen["token"] = self.headers.get("X-CSRF-Token")
        ok = seen["token"] in ("envtok", "inst-123") and seen["origin"] == f"http://127.0.0.1:{type(self).port}"
        if ok:
            self._send(200, {"ok": True, "state": {"session_id": "default"}})
        else:
            self._send(403, {"ok": False, "reason": "csrf_validation_failed"})


@pytest.fixture()
def fake_host(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeMain)
    _FakeMain.port = srv.server_address[1]
    _FakeMain.seen = {}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    N = _load("nekohost")
    monkeypatch.setattr(N, "main_port", lambda: _FakeMain.port)
    for k in ("NEKO_AUTOSTART_CSRF_TOKEN", "NEKO_INSTANCE_ID"):
        monkeypatch.delenv(k, raising=False)
    yield _FakeMain
    srv.shutdown()


def test_token_from_health_when_no_env(fake_host):
    H = _load("hostroute")
    r = H.HostRoute()
    assert r.start() is True
    assert fake_host.seen["token"] == "inst-123"
    assert fake_host.seen["origin"] == f"http://127.0.0.1:{fake_host.port}"


def test_token_env_preferred(fake_host, monkeypatch):
    H = _load("hostroute")
    monkeypatch.setenv("NEKO_AUTOSTART_CSRF_TOKEN", "envtok")
    assert H.HostRoute().start() is True
    assert fake_host.seen["token"] == "envtok"
    monkeypatch.delenv("NEKO_AUTOSTART_CSRF_TOKEN")
    monkeypatch.setenv("NEKO_INSTANCE_ID", "inst-123")
    assert H.HostRoute().start() is True
    assert fake_host.seen["token"] == "inst-123"
