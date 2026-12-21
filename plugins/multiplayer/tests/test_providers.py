"""provider 结构与注册表测试。"""

import pytest

from plugins.multiplayer.providers import base, registry
from plugins.multiplayer.providers.local import LocalLanProvider
from plugins.multiplayer.providers.p2p import P2PProvider
from plugins.multiplayer.providers.tailscale import TailscaleProvider
from plugins.multiplayer.providers.zerotier import ZeroTierProvider


@pytest.fixture
def clean_registry():
    """注册表是模块级单例，测试里注册完要还原，避免污染其它测试。"""
    snapshot = dict(registry._PROVIDERS)
    yield
    registry._PROVIDERS.clear()
    registry._PROVIDERS.update(snapshot)


def test_builtin_providers_registered():
    ids = set(registry.all_providers())
    assert {"local", "zerotier", "tailscale", "p2p"} <= ids


def test_local_always_available_and_returns_ip(monkeypatch):
    monkeypatch.setattr(LocalLanProvider, "lan_ip", lambda self: "192.168.1.7")
    info = LocalLanProvider().ensure_ready()
    assert info.ok and info.address == "192.168.1.7"
    assert info.provider == "local"


def test_unknown_provider_raises():
    with pytest.raises(KeyError):
        registry.get_provider("no-such-provider")


def test_custom_provider_can_be_registered(clean_registry):
    class Fake(base.MultiplayerProvider):
        id = "fake-test"
        display_name = "测试用"

        def is_available(self):
            return True

        def ensure_ready(self, network_id=""):
            return base.PeerInfo(self.id, "10.1.1.1", network_id, "", True)

    registry.register(Fake())
    assert registry.get_provider("fake-test").ensure_ready().address == "10.1.1.1"


def test_offline_clients_report_reason(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    for cls in (ZeroTierProvider, TailscaleProvider, P2PProvider):
        info = cls().ensure_ready()
        assert info.ok is False
        assert info.detail  # 必须给用户看得懂的原因，不能静默失败


def test_zerotier_bad_network_id(monkeypatch):
    # 让"已安装"但仍要校验网络 ID 格式（zerotier.py 直接 import 了 shutil）
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/zerotier-cli")
    info = ZeroTierProvider().ensure_ready("bad-id")
    assert info.ok is False and "16 位" in info.detail


def test_summary_shape():
    for item in registry.provider_summary():
        assert {"id", "display_name", "available", "hint"} <= set(item)
