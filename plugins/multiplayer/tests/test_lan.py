"""局域网规划与端口探测测试。"""

from plugins.multiplayer import lan


def test_version_tuple_and_quickplay_support():
    assert lan.version_tuple("1.20.1") == (1, 20)
    assert lan.version_tuple("1.19.4") == (1, 19)
    assert lan.version_tuple("") == (0, 0)
    assert lan.supports_quickplay("1.20.1") is True
    assert lan.supports_quickplay("1.19.4") is False


def test_plan_host_modern_enters_world():
    plan = lan.plan_host({"name": "家", "folder": "home", "version": "1.21.4"})
    assert plan.mode == "quickplay-singleplayer"
    assert plan.extra_game_args == ["--quickPlaySingleplayer", "home"]
    assert any("Esc" in s for s in plan.steps)


def test_plan_host_old_version_falls_back():
    plan = lan.plan_host({"name": "家", "folder": "home", "version": "1.19.2"})
    assert plan.mode == "manual"
    assert plan.extra_game_args == []
    assert "不支持" in plan.note


def test_plan_guest_modern_auto_connect():
    plan = lan.plan_guest({"h": "10.0.0.5", "p": 25565, "mc": "1.20.4"})
    assert plan.mode == "quickplay-multiplayer"
    assert plan.extra_game_args == ["--quickPlayMultiplayer", "10.0.0.5:25565"]


def test_plan_guest_old_version_manual():
    plan = lan.plan_guest({"h": "10.0.0.5", "p": 25565, "mc": "1.18.2"})
    assert plan.mode == "manual"
    assert "10.0.0.5:25565" in plan.steps[0]


def test_probe_port_uses_socket(monkeypatch):
    class FakeSock:
        def close(self):
            pass

    monkeypatch.setattr(lan.socket, "create_connection",
                        lambda addr, timeout: FakeSock())
    assert lan.probe_port("1.2.3.4", 25565) is True


def test_discover_port_finds_offset(monkeypatch):
    monkeypatch.setattr(lan, "probe_port",
                        lambda h, p, t: p == 25567)
    assert lan.discover_port("1.2.3.4") == 25567
