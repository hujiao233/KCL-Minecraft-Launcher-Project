"""编排层测试：把本体与陶瓦组件替换成假的，
验证「自动启动游戏 + 自动打开存档 + 陶瓦开房/加入」这条链路本身是对的。
"""

import json

from plugins.multiplayer import cli, code as c, orchestrator as o
from plugins.multiplayer import terracotta as tc

WORLD = {"name": "测试存档", "folder": "world_alpha",
         "dir": "D:/mc/saves/world_alpha", "version": "1.20.1"}
ROOM = "U/YNZE-U61D-2206-HXRG"


class FakeClient:
    """假的陶瓦客户端，不发网络请求、不拉起进程。"""

    def __init__(self, room=ROOM, url="127.0.0.1:34567", fail=None):
        self.port = 21345
        self.owned = True
        self.room = room
        self.url = url
        self.fail = fail
        self.host_called = False
        self.join_called_with = None
        self.resets = 0
        self.player = ""

    def reset(self):
        self.resets += 1

    def start_host(self, player="", room=None, public_nodes=None):
        self.host_called = True
        self.player = player
        if self.fail == "host":
            raise tc.TerracottaError("陶瓦开房失败")

    def wait_host_room(self, timeout=None, on_state=None):
        if on_state:
            on_state({"state": tc.HOST_OK, "room": self.room})
        return self.room

    def join(self, room, player="", public_nodes=None):
        self.join_called_with = room
        self.player = player
        if self.fail == "join":
            raise tc.TerracottaError("陶瓦加入失败")

    def wait_guest_url(self, timeout=None, on_state=None):
        if on_state:
            on_state({"state": tc.GUEST_OK, "url": self.url})
        return self.url


def _stub_common(monkeypatch, client=None):
    client = client or FakeClient()
    monkeypatch.setattr(tc, "ensure_running", lambda *a, **k: client)
    launched = {}

    def fake_launch(vid, extra, account_name=""):
        launched["vid"] = vid
        launched["extra"] = list(extra or [])
        return {"ok": True, "pid": 4321}

    monkeypatch.setattr(o, "_launch_with_args", fake_launch)
    monkeypatch.setattr(o.world_select, "find_by_ref",
                        lambda ref: dict(WORLD) if ref in ("world_alpha", "@dev") else None)
    monkeypatch.setattr(o, "resolve_version", lambda w, v=None: "1.20.1")
    monkeypatch.setattr(o.world_select, "mark_dev_world", lambda *a, **k: {})
    return client, launched


def test_redact_access_token():
    args = ["java", "--username", "a", "--accessToken", "SECRET123", "--version", "1.20"]
    safe = o._redact(args)
    assert "SECRET123" not in " ".join(safe)
    assert "<已隐藏>" in safe


def test_split_target_variants():
    assert o._split_target("127.0.0.1:34567") == ("127.0.0.1", 34567)
    assert o._split_target("10.0.0.5") == ("10.0.0.5", 25565)
    assert o._split_target("") == ("127.0.0.1", 25565)
    assert o._split_target("http://127.0.0.1:1234/") == ("127.0.0.1", 1234)
    assert o._split_target("127.0.0.1:notnum") == ("127.0.0.1:notnum", 25565)


def test_start_host_auto_opens_world_and_returns_both_codes(monkeypatch):
    client, launched = _stub_common(monkeypatch)
    r = o.start_host("world_alpha")
    assert r["ok"] is True
    assert client.host_called is True and client.resets == 1
    assert r["room_code"] == ROOM
    assert r["network"]["network_name"] == "scaffolding-mc-YNZE-U61D"
    assert r["network"]["network_secret"] == "2206-HXRG"
    assert r["pid"] == 4321
    assert launched["vid"] == "1.20.1"
    assert launched["extra"] == ["--quickPlaySingleplayer", "world_alpha"]
    payload = c.decode_code(r["code"])
    assert payload["room"] == ROOM
    assert payload["mc"] == "1.20.1"
    assert payload["w"] == "world_alpha"
    assert payload["x"] == "terracotta"


def test_start_host_forwards_state_callback(monkeypatch):
    _stub_common(monkeypatch)
    seen = []
    r = o.start_host("world_alpha", on_state=lambda s: seen.append(s["state"]))
    assert r["ok"] is True
    assert tc.HOST_OK in seen


def test_start_host_passes_player_and_nodes(monkeypatch):
    client, _ = _stub_common(monkeypatch)
    r = o.start_host("world_alpha", player="亦闲君",
                     public_nodes=["tcp://1.2.3.4:11010"])
    assert r["ok"] is True
    assert client.player == "亦闲君"


def test_start_host_no_world(monkeypatch):
    _stub_common(monkeypatch)
    r = o.start_host("nope")
    assert r["ok"] is False and "没找到存档" in r["msg"]


def test_start_host_terracotta_error_is_surfaced(monkeypatch):
    _stub_common(monkeypatch, FakeClient(fail="host"))
    r = o.start_host("world_alpha")
    assert r["ok"] is False and "陶瓦开房失败" in r["msg"]
    assert r["pid"] == 4321  # 游戏已经自动启动，不能假装没启动


def test_start_guest_official_room_code(monkeypatch):
    client, launched = _stub_common(monkeypatch)
    r = o.start_guest(ROOM)
    assert r["ok"] is True
    assert r["kind"] == "room"
    assert client.join_called_with == ROOM
    assert client.resets == 1
    assert r["address"] == "127.0.0.1" and r["port"] == 34567
    assert launched["extra"] == ["--quickPlayMultiplayer", "127.0.0.1:34567"]


def test_start_guest_kcl_enhanced_code(monkeypatch):
    client, launched = _stub_common(monkeypatch)
    payload = c.build_kcl_payload(ROOM, world=WORLD, mc_version="1.20.1")
    r = o.start_guest(c.encode_code(payload))
    assert r["ok"] is True
    assert r["kind"] == "kcl"
    assert r["room"] == ROOM
    assert r["version"] == "1.20.1"
    assert r["world"] == "测试存档"
    assert client.join_called_with == ROOM
    assert launched["vid"] == "1.20.1"


def test_start_guest_forwards_state_callback(monkeypatch):
    _stub_common(monkeypatch)
    seen = []
    r = o.start_guest(ROOM, on_state=lambda s: seen.append(s["state"]))
    assert r["ok"] is True and tc.GUEST_OK in seen


def test_start_guest_bad_code(monkeypatch):
    _stub_common(monkeypatch)
    r = o.start_guest("garbage")
    assert r["ok"] is False and "无法识别" in r["msg"]


def test_start_guest_kcl_code_without_room(monkeypatch):
    _stub_common(monkeypatch)
    payload = c.build_payload("127.0.0.1", 25565, provider="terracotta")
    r = o.start_guest(c.encode_code(payload))
    assert r["ok"] is False and "没有陶瓦房间码" in r["msg"]


def test_start_guest_kcl_code_with_invalid_room(monkeypatch):
    _stub_common(monkeypatch)
    payload = c.build_payload("127.0.0.1", 25565,
                              provider="terracotta", room="NOT-A-ROOM")
    r = o.start_guest(c.encode_code(payload))
    assert r["ok"] is False and "房间码无效" in r["msg"]


def test_start_guest_terracotta_error_is_surfaced(monkeypatch):
    _stub_common(monkeypatch, FakeClient(fail="join"))
    r = o.start_guest(ROOM)
    assert r["ok"] is False and "陶瓦加入失败" in r["msg"]


def test_status_shape(monkeypatch):
    monkeypatch.delenv(tc.COMPONENT_ENV, raising=False)
    monkeypatch.setattr(tc, "read_lock_port", lambda *a, **k: None)
    monkeypatch.setattr(o.world_select, "dev_worlds", lambda: [])
    s = o.status()
    assert s["plugin"] == "kcl-multiplayer"
    assert s["version"] == "0.3.0"
    assert "陶瓦" in s["channel"]
    assert s["terracotta"]["component_configured"] is False
    assert s["terracotta"]["env"] == "KCL_TERRACOTTA_PATH"


def test_cli_encode_room(capsys):
    cli.main(["encode", "--room", ROOM, "--mc", "1.20.1",
              "--world", "家园", "--folder", "Home_2026"])
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["room_code"] == ROOM
    payload = c.decode_code(data["code"])
    assert payload["room"] == ROOM
    assert payload["mc"] == "1.20.1"
    assert payload["n"] == "家园"
    assert payload["w"] == "Home_2026"


def test_cli_decode_official_room(capsys):
    cli.main(["decode", ROOM])
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["kind"] == "room" and data["room"] == ROOM
    assert data["network"]["network_name"] == "scaffolding-mc-YNZE-U61D"


def test_cli_decode_rejects_garbage(capsys):
    cli.main(["decode", "not-a-code"])
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is False and "无法识别" in data["msg"]


def test_resolve_version_prefers_explicit_and_world(monkeypatch):
    assert o.resolve_version({"version": "26.3"}, None) == "26.3"
    assert o.resolve_version({"version": "26.3"}, "1.21.4") == "1.21.4"


def test_resolve_version_from_pack_dir_not_installed_first(tmp_path, monkeypatch):
    """存档在 <版本>/saves/<存档> 下时按目录归属推断，绝不退回 installed[0]。"""
    import sys
    import types
    vdir = tmp_path / "versions"
    pack = vdir / "红石"
    worlddir = pack / "saves" / "我的世界"
    worlddir.mkdir(parents=True)
    (pack / "红石.json").write_text("{}", encoding="utf-8")
    (vdir / "1.21.4").mkdir()
    (vdir / "1.21.4" / "1.21.4.json").write_text("{}", encoding="utf-8")
    # installed[0] 会按目录名排序取 1.21.4；我们期望的是存档目录的「红石」
    fake_core = types.ModuleType("core")
    fake_core.load = lambda: {"lastVersion": "红石"}
    monkeypatch.setitem(sys.modules, "core", fake_core)
    vmod = types.ModuleType("version")
    vmod.list_installed = lambda: [{"id": "1.21.4"}]
    monkeypatch.setitem(sys.modules, "version", vmod)
    got = o.resolve_version({"dir": str(worlddir), "version": ""}, None)
    assert got == "红石", got


def test_resolve_version_falls_back_to_selected_not_installed_first(monkeypatch):
    """存档版本和目录都认不出时，沿用户当前选中版本，不用 installed[0]。"""
    import sys
    import types
    fake_core = types.ModuleType("core")
    fake_core.load = lambda: {"lastVersion": "机械动力航空学整合包"}
    monkeypatch.setitem(sys.modules, "core", fake_core)
    vmod = types.ModuleType("version")
    vmod.list_installed = lambda: [{"id": "1.21.4"}]
    monkeypatch.setitem(sys.modules, "version", vmod)
    got = o.resolve_version({"dir": "D:/mc/saves/world", "version": ""}, None)
    assert got == "机械动力航空学整合包", got


def test_resolve_version_prefers_explicit_and_world(monkeypatch):
    assert o.resolve_version({"version": "26.3"}, None) == "26.3"
    assert o.resolve_version({"version": "26.3"}, "1.21.4") == "1.21.4"


def test_resolve_version_from_pack_dir_not_installed_first(tmp_path, monkeypatch):
    """存档在 <版本>/saves/<存档> 下时按目录归属推断，绝不退回 installed[0]。"""
    import sys
    import types
    vdir = tmp_path / "versions"
    pack = vdir / "红石"
    worlddir = pack / "saves" / "我的世界"
    worlddir.mkdir(parents=True)
    (pack / "红石.json").write_text("{}", encoding="utf-8")
    (vdir / "1.21.4").mkdir()
    (vdir / "1.21.4" / "1.21.4.json").write_text("{}", encoding="utf-8")
    # installed[0] 会按目录名排序取 1.21.4；我们期望的是存档目录的「红石」
    fake_core = types.ModuleType("core")
    fake_core.load = lambda: {"lastVersion": "红石"}
    monkeypatch.setitem(sys.modules, "core", fake_core)
    vmod = types.ModuleType("version")
    vmod.list_installed = lambda: [{"id": "1.21.4"}]
    monkeypatch.setitem(sys.modules, "version", vmod)
    got = o.resolve_version({"dir": str(worlddir), "version": ""}, None)
    assert got == "红石", got


def test_resolve_version_falls_back_to_selected_not_installed_first(monkeypatch):
    """存档版本和目录都认不出时，沿用户当前选中版本，不用 installed[0]。"""
    import sys
    import types
    fake_core = types.ModuleType("core")
    fake_core.load = lambda: {"lastVersion": "机械动力航空学整合包"}
    monkeypatch.setitem(sys.modules, "core", fake_core)
    vmod = types.ModuleType("version")
    vmod.list_installed = lambda: [{"id": "1.21.4"}]
    monkeypatch.setitem(sys.modules, "version", vmod)
    got = o.resolve_version({"dir": "D:/mc/saves/world", "version": ""}, None)
    assert got == "机械动力航空学整合包", got


def test_resolve_version_returns_empty_not_installed_first(monkeypatch):
    """认不出版本时返回空，绝不退回 installed[0] 瞎猜（测试版/英文原版）。"""
    import sys
    import types
    fake_core = types.ModuleType("core")
    fake_core.load = lambda: {}
    monkeypatch.setitem(sys.modules, "core", fake_core)
    vmod = types.ModuleType("version")
    vmod.list_installed = lambda: [{"id": "1.21.4"}]
    monkeypatch.setitem(sys.modules, "version", vmod)
    got = o.resolve_version({"dir": "D:/mc/saves/world", "version": ""}, None)
    assert got == "", got


def test_resolve_version_returns_empty_not_installed_first(monkeypatch):
    """认不出版本时返回空，绝不退回 installed[0] 瞎猜（测试版/英文原版）。"""
    import sys
    import types
    fake_core = types.ModuleType("core")
    fake_core.load = lambda: {}
    monkeypatch.setitem(sys.modules, "core", fake_core)
    vmod = types.ModuleType("version")
    vmod.list_installed = lambda: [{"id": "1.21.4"}]
    monkeypatch.setitem(sys.modules, "version", vmod)
    got = o.resolve_version({"dir": "D:/mc/saves/world", "version": ""}, None)
    assert got == "", got
