"""陶瓦客户端测试：全部用假 HTTP 响应，不碰真实进程与端口。"""

import pytest

from plugins.multiplayer import terracotta as tc

ROOM = "U/YNZE-U61D-2206-HXRG"


class FakeResp:
    def __init__(self, status=200, body=""):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, seq):
        self.seq = list(seq)
        self.calls = []

    def open(self, req, timeout=None):
        self.calls.append((req.full_url, timeout))
        item = self.seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_http_get_builds_loopback_url(monkeypatch):
    opener = FakeOpener([FakeResp(200, "{}")])
    monkeypatch.setattr(tc.urllib.request, "build_opener", lambda *a: opener)
    status, text = tc._http_get(21345, "/meta")
    assert status == 200 and text == "{}"
    assert opener.calls[0][0].startswith("http://127.0.0.1:21345/meta")


def test_http_get_encodes_query_params(monkeypatch):
    opener = FakeOpener([FakeResp(200, "ok")])
    monkeypatch.setattr(tc.urllib.request, "build_opener", lambda *a: opener)
    tc._http_get(21345, "/state/guesting", {"room": ROOM, "player": "亦闲君"})
    assert "room=" in opener.calls[0][0]
    assert "player=" in opener.calls[0][0]


def test_http_get_wraps_network_error(monkeypatch):
    opener = FakeOpener([OSError("refused")])
    monkeypatch.setattr(tc.urllib.request, "build_opener", lambda *a: opener)
    with pytest.raises(tc.TerracottaError, match="请求 /state 失败"):
        tc._http_get(21345, "/state")


def test_json_get_rejects_http_error(monkeypatch):
    monkeypatch.setattr(tc, "_http_get",
                        lambda *a, **k: (500, "boom"))
    with pytest.raises(tc.TerracottaError, match="HTTP 500"):
        tc._json_get(21345, "/state")


def test_json_get_rejects_bad_json(monkeypatch):
    monkeypatch.setattr(tc, "_http_get",
                        lambda *a, **k: (200, "not-json"))
    with pytest.raises(tc.TerracottaError, match="不是 JSON"):
        tc._json_get(21345, "/state")


def _queue(monkeypatch, responses):
    it = iter(responses)
    monkeypatch.setattr(tc, "_json_get", lambda *a, **k: next(it))
    monkeypatch.setattr(tc, "POLL_INTERVAL", 0)


def test_wait_for_reaches_host_ok(monkeypatch):
    _queue(monkeypatch, [
        {"index": 1, "state": "host-scanning"},
        {"index": 2, "state": "host-starting"},
        {"index": 3, "state": "host-ok", "room": ROOM},
    ])
    client = tc.TerracottaClient(21345)
    seen = []
    room = client.wait_host_room(on_state=lambda s: seen.append(s["state"]))
    assert room == ROOM
    assert seen == ["host-scanning", "host-starting", "host-ok"]


def test_wait_for_reaches_guest_ok(monkeypatch):
    _queue(monkeypatch, [
        {"index": 1, "state": "guest-connecting"},
        {"index": 2, "state": "guest-ok", "url": "127.0.0.1:34567"},
    ])
    client = tc.TerracottaClient(21345)
    seen = []
    assert client.wait_guest_url(on_state=lambda s: seen.append(s["state"])) \
        == "127.0.0.1:34567"
    assert seen == ["guest-connecting", "guest-ok"]


def test_wait_for_ignores_stale_index(monkeypatch):
    _queue(monkeypatch, [
        {"index": 5, "state": "host-scanning"},
        {"index": 5, "state": "host-scanning"},
        {"index": 6, "state": "host-ok", "room": ROOM},
    ])
    client = tc.TerracottaClient(21345)
    seen = []
    assert client.wait_host_room(on_state=lambda s: seen.append(s["state"])) == ROOM
    assert seen == ["host-scanning", "host-ok"]


def test_wait_for_raises_on_exception(monkeypatch):
    _queue(monkeypatch, [
        {"index": 1, "state": "exception", "type": 4},
    ])
    with pytest.raises(tc.TerracottaError, match="房主端 Minecraft 服务器失联"):
        tc.TerracottaClient(21345).wait_host_room()


def test_exception_msg_unknown_type():
    assert "未知错误" in tc._exception_msg({"type": 99})


def test_wait_for_timeout(monkeypatch):
    _queue(monkeypatch, [{"index": 1, "state": "host-scanning"}])
    with pytest.raises(tc.TerracottaError, match="超时"):
        tc.TerracottaClient(21345).wait_host_room(timeout=0)


def test_wait_host_room_requires_room(monkeypatch):
    _queue(monkeypatch, [{"index": 1, "state": "host-ok"}])
    with pytest.raises(tc.TerracottaError, match="没给房间码"):
        tc.TerracottaClient(21345).wait_host_room()


def test_join_wraps_http_error(monkeypatch):
    def boom(*a, **k):
        raise tc.TerracottaError("请求 /state/guesting 失败")

    monkeypatch.setattr(tc, "_http_get", boom)
    with pytest.raises(tc.TerracottaError, match="加入房间失败"):
        tc.TerracottaClient(21345).join(ROOM)


def test_shutdown_only_owned_instance(monkeypatch):
    calls = []
    monkeypatch.setattr(tc, "_http_get",
                        lambda *a, **k: calls.append(a))
    tc.TerracottaClient(21345, owned=False).shutdown()
    assert calls == []
    tc.TerracottaClient(21345, owned=True).shutdown()
    assert len(calls) == 1 and calls[0][1] == "/panic"


def test_component_path_from_env(monkeypatch):
    monkeypatch.setenv(tc.COMPONENT_ENV, "  D:/tc/terracotta.exe  ")
    assert tc.component_path() == "D:/tc/terracotta.exe"
    monkeypatch.delenv(tc.COMPONENT_ENV)
    assert tc.component_path() == ""


def test_read_lock_port_reads_two_bytes(tmp_path, monkeypatch):
    base = tmp_path / "terracotta"
    base.mkdir()
    (base / "terracotta.lock").write_bytes((21345).to_bytes(2, "big"))
    monkeypatch.setattr(tc.tempfile, "gettempdir", lambda: str(tmp_path))
    assert tc.read_lock_port() == 21345


def test_read_lock_port_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(tc.tempfile, "gettempdir", lambda: str(tmp_path))
    assert tc.read_lock_port() is None


def test_ensure_running_no_auto_reports(monkeypatch):
    """显式关闭自动获取时, 仍要给出清楚的中文错误而不是静默失败。"""
    monkeypatch.setattr(tc, "read_lock_port", lambda *a, **k: None)
    monkeypatch.delenv(tc.COMPONENT_ENV, raising=False)
    with pytest.raises(tc.TerracottaError, match="已关闭自动获取"):
        tc.ensure_running(auto_install=False)


def test_ensure_running_auto_install_failure_is_chinese(monkeypatch):
    from plugins.multiplayer import core_manager as cm
    monkeypatch.setattr(tc, "read_lock_port", lambda *a, **k: None)
    monkeypatch.delenv(tc.COMPONENT_ENV, raising=False)
    monkeypatch.setattr(cm, "ensure_core",
                        lambda **k: (_ for _ in ()).throw(cm.CoreError("三条线路都不可用")))
    with pytest.raises(tc.TerracottaError, match="陶瓦官方核心不可用"):
        tc.ensure_running()


def test_ensure_running_auto_installs_core(monkeypatch, tmp_path):
    """没配置路径时自动拿核心, 并按官方模式拉起。"""
    from plugins.multiplayer import core_manager as cm
    exe = tmp_path / "core.exe"
    exe.write_bytes(b"fake")
    monkeypatch.setattr(tc, "read_lock_port", lambda *a, **k: None)
    monkeypatch.delenv(tc.COMPONENT_ENV, raising=False)
    monkeypatch.setattr(cm, "ensure_core", lambda **k: str(exe))
    fake = tc.TerracottaClient(21345)
    seen = {}

    def launch(e, t):
        seen["exe"] = e
        return fake

    monkeypatch.setattr(tc, "_launch", launch)
    assert tc.ensure_running() is fake
    assert seen["exe"] == str(exe)


def test_explicit_path_wins_over_auto_install(monkeypatch, tmp_path):
    from plugins.multiplayer import core_manager as cm
    exe = tmp_path / "mine.exe"
    exe.write_bytes(b"fake")
    monkeypatch.setenv(tc.COMPONENT_ENV, str(exe))
    monkeypatch.setattr(tc, "read_lock_port", lambda *a, **k: None)
    monkeypatch.setattr(cm, "ensure_core", lambda **k: (_ for _ in ()).throw(
        AssertionError("显式配置时不应触发自动安装")))
    fake = tc.TerracottaClient(21345)
    monkeypatch.setattr(tc, "_launch", lambda e, t: fake)
    assert tc.ensure_running() is fake


def test_explicit_path_missing_reports(monkeypatch, tmp_path):
    monkeypatch.setenv(tc.COMPONENT_ENV, str(tmp_path / "nope.exe"))
    monkeypatch.setattr(tc, "read_lock_port", lambda *a, **k: None)
    with pytest.raises(tc.TerracottaError, match="文件不存在"):
        tc.ensure_running()


def test_launch_modes(monkeypatch):
    monkeypatch.setattr(tc.sys, "platform", "win32")
    assert tc.launch_modes() == ("--hmcl2", "--hmcl")
    monkeypatch.setattr(tc.sys, "platform", "linux")
    assert tc.launch_modes() == ("--hmcl",)


def test_plugin_tmp_isolated(monkeypatch, tmp_path):
    d = tmp_path / "isolated"
    monkeypatch.setenv("KCL_MP_CORE_DIR", str(d))
    assert tc.plugin_tmp() == str(d / "tmp")
    assert (d / "tmp").is_dir()


def test_spawn_sets_tmp_env(monkeypatch, tmp_path):
    """子进程 TMP/TEMP/TMPDIR 必须指向插件目录, 才能绕开官方全局互斥锁。"""
    exe = tmp_path / "core.exe"
    exe.write_bytes(b"fake")
    logf = tmp_path / "tc.log"
    captured = {}

    class FakeProc:
        pass

    def fake_popen(argv, **kw):
        captured["argv"] = argv
        captured["kw"] = kw
        return FakeProc()

    monkeypatch.setattr(tc.subprocess, "Popen", fake_popen)
    tc._spawn(str(exe), "--hmcl2", str(tmp_path / "port.json"), str(logf))
    env = captured["kw"]["env"]
    assert captured["argv"][1] == "--hmcl2"
    assert env["TMP"] == env["TEMP"] == env["TMPDIR"] == tc.plugin_tmp()


def test_launch_falls_back_to_next_mode(monkeypatch, tmp_path):
    """--hmcl2 失败要自动回退 --hmcl, 并把原因汇总。"""
    monkeypatch.setattr(tc.sys, "platform", "win32")
    monkeypatch.setattr(tc, "launch_modes", lambda: ("--hmcl2", "--hmcl"))
    seen = []

    def spawn(exe, mode, portfile, log_file):
        seen.append(mode)
        if mode == "--hmcl2":
            raise OSError("模式不支持")
        return object()

    monkeypatch.setattr(tc, "_spawn", spawn)
    monkeypatch.setattr(tc, "_wait_port", lambda *a: 21345)
    monkeypatch.setattr(tc.TerracottaClient, "meta",
                        lambda self: {"version": "0.4.2"})
    client = tc._launch(str(tmp_path / "core.exe"), 1)
    assert seen == ["--hmcl2", "--hmcl"]
    assert client.port == 21345 and client.owned is True


def test_launch_all_modes_fail_reports(monkeypatch, tmp_path):
    monkeypatch.setattr(tc, "launch_modes", lambda: ("--hmcl2", "--hmcl"))
    monkeypatch.setattr(tc, "_spawn",
                        lambda *a: (_ for _ in ()).throw(OSError("起不来")))
    with pytest.raises(tc.TerracottaError, match="启动失败"):
        tc._launch(str(tmp_path / "core.exe"), 1)


def test_ensure_running_reuses_existing(monkeypatch):
    monkeypatch.setattr(tc, "read_lock_port", lambda *a, **k: 21345)
    monkeypatch.setattr(tc.TerracottaClient, "meta",
                        lambda self: {"version": "0.4.2"})
    client = tc.ensure_running()
    assert client.port == 21345 and client.owned is False


def test_stop_active_only_owned(monkeypatch):
    calls = []
    c = tc.TerracottaClient(21345, owned=True)
    c.shutdown = lambda: calls.append("shutdown")
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", c, raising=False)
    ok, msg = tc.stop_active()
    assert ok is True and calls == ["shutdown"]
    assert tc._ACTIVE_CLIENT is None


def test_stop_active_rejects_foreign_instance(monkeypatch):
    c = tc.TerracottaClient(21345, owned=False)
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", c, raising=False)
    ok, msg = tc.stop_active()
    assert ok is False and "其它程序" in msg


def test_stop_active_when_nothing_running(monkeypatch):
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    ok, msg = tc.stop_active()
    assert ok is True and "没有" in msg


def test_active_client_is_owned(monkeypatch):
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    assert tc.active_client_is_owned() is False
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT",
                        tc.TerracottaClient(21345, owned=True), raising=False)
    assert tc.active_client_is_owned() is True


def test_stop_active_only_owned(monkeypatch):
    calls = []
    c = tc.TerracottaClient(21345, owned=True)
    c.shutdown = lambda: calls.append("shutdown")
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", c, raising=False)
    ok, msg = tc.stop_active()
    assert ok is True and calls == ["shutdown"]
    assert tc._ACTIVE_CLIENT is None


def test_stop_active_rejects_foreign_instance(monkeypatch):
    c = tc.TerracottaClient(21345, owned=False)
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", c, raising=False)
    ok, msg = tc.stop_active()
    assert ok is False and "其它程序" in msg


def test_stop_active_when_nothing_running(monkeypatch):
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    ok, msg = tc.stop_active()
    assert ok is True and "没有" in msg


def test_active_client_is_owned(monkeypatch):
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    assert tc.active_client_is_owned() is False
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT",
                        tc.TerracottaClient(21345, owned=True), raising=False)
    assert tc.active_client_is_owned() is True


# ---------- 停止键 / 复用实例可停止 ----------

def test_has_stoppable_room_with_active_client(monkeypatch):
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT",
                        tc.TerracottaClient(21345, owned=True), raising=False)
    assert tc.has_stoppable_room() is True


def test_has_stoppable_room_via_plugin_lock(monkeypatch):
    """界面重启过、内存没实例，但插件 tmp lock 指向可达实例 → 仍显示停止键。"""
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    monkeypatch.setattr(tc, "read_lock_port", lambda base=None: 21345, raising=False)
    monkeypatch.setattr(tc.TerracottaClient, "meta", lambda self: {}, raising=False)
    assert tc.has_stoppable_room() is True


def test_has_stoppable_room_ignores_system_lock(monkeypatch):
    """系统全局 lock（别人开的）不算可停止，绝不显示停止键去误杀。"""
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    monkeypatch.setattr(tc, "read_lock_port", lambda base=None: None, raising=False)
    assert tc.has_stoppable_room() is False


def test_has_stoppable_room_lock_dead(monkeypatch):
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    monkeypatch.setattr(tc, "read_lock_port", lambda base=None: 21345, raising=False)
    def boom(self):
        raise tc.TerracottaError("连不上")
    monkeypatch.setattr(tc.TerracottaClient, "meta", boom, raising=False)
    assert tc.has_stoppable_room() is False


def test_stop_active_via_plugin_lock(monkeypatch):
    """复用/残留实例：内存没登记，靠插件 tmp lock 也能停掉。"""
    calls = []
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    monkeypatch.setattr(tc, "read_lock_port", lambda base=None: 21345, raising=False)
    monkeypatch.setattr(tc.TerracottaClient, "shutdown",
                        lambda self: calls.append(self.port), raising=False)
    ok, msg = tc.stop_active()
    assert ok is True and calls == [21345]


# ---------- 停止键 / 复用实例可停止 ----------

def test_has_stoppable_room_with_active_client(monkeypatch):
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT",
                        tc.TerracottaClient(21345, owned=True), raising=False)
    assert tc.has_stoppable_room() is True


def test_has_stoppable_room_via_plugin_lock(monkeypatch):
    """界面重启过、内存没实例，但插件 tmp lock 指向可达实例 → 仍显示停止键。"""
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    monkeypatch.setattr(tc, "read_lock_port", lambda base=None: 21345, raising=False)
    monkeypatch.setattr(tc.TerracottaClient, "meta", lambda self: {}, raising=False)
    assert tc.has_stoppable_room() is True


def test_has_stoppable_room_ignores_system_lock(monkeypatch):
    """系统全局 lock（别人开的）不算可停止，绝不显示停止键去误杀。"""
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    monkeypatch.setattr(tc, "read_lock_port", lambda base=None: None, raising=False)
    assert tc.has_stoppable_room() is False


def test_has_stoppable_room_lock_dead(monkeypatch):
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    monkeypatch.setattr(tc, "read_lock_port", lambda base=None: 21345, raising=False)
    def boom(self):
        raise tc.TerracottaError("连不上")
    monkeypatch.setattr(tc.TerracottaClient, "meta", boom, raising=False)
    assert tc.has_stoppable_room() is False


def test_stop_active_via_plugin_lock(monkeypatch):
    """复用/残留实例：内存没登记，靠插件 tmp lock 也能停掉。"""
    calls = []
    monkeypatch.setattr(tc, "_ACTIVE_CLIENT", None, raising=False)
    monkeypatch.setattr(tc, "read_lock_port", lambda base=None: 21345, raising=False)
    monkeypatch.setattr(tc.TerracottaClient, "shutdown",
                        lambda self: calls.append(self.port), raising=False)
    ok, msg = tc.stop_active()
    assert ok is True and calls == [21345]
