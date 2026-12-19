# -*- coding: utf-8 -*-
"""自动更新：开关、去重、离线跳过与配置白名单。"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import core  # noqa: E402
import server  # noqa: E402


def _cfg(**kw):
    base = {"autoUpdate": False, "offlineMode": False, "updateCheck": True,
            "updateUrl": "http://x/update.json", "lastAutoUpdate": {}}
    base.update(kw)
    return base


@pytest.fixture
def auto_env(monkeypatch):
    """默认：有新版、有更新包；应用成功。"""
    state = {"cfg": _cfg(), "info": {"hasUpdate": True, "latest": "9.9.9", "error": None},
             "applied": 0, "saved": []}
    monkeypatch.setattr(core, "load", lambda: dict(state["cfg"]))
    monkeypatch.setattr(core, "update", lambda p: state["saved"].append(dict(p)))
    monkeypatch.setattr(server, "fetch_update", lambda force=False: dict(state["info"]))
    monkeypatch.setattr(server, "_current_remote", lambda: {"version": "9.9.9", "files": {"a.txt": "http://x/a"}})

    def fake_apply(remote):
        state["applied"] += 1
        return {"count": 1, "latest": "9.9.9", "updated": ["a.txt"]}
    monkeypatch.setattr(server, "_apply_update_files", fake_apply)
    return state


def test_auto_update_disabled(auto_env):
    r = server.app.test_client().post("/api/update/auto")
    assert r.get_json()["data"]["reason"] == "disabled"
    assert auto_env["applied"] == 0


def test_auto_update_applies_and_records(auto_env):
    auto_env["cfg"] = _cfg(autoUpdate=True)
    r = server.app.test_client().post("/api/update/auto")
    d = r.get_json()["data"]
    assert d["applied"] is True and d["needRestart"] is True
    assert auto_env["applied"] == 1
    assert auto_env["saved"][0]["lastAutoUpdate"]["version"] == "9.9.9"


def test_auto_update_skips_already_applied(auto_env):
    auto_env["cfg"] = _cfg(autoUpdate=True, lastAutoUpdate={"version": "9.9.9"})
    r = server.app.test_client().post("/api/update/auto")
    assert r.get_json()["data"]["reason"] == "already"
    assert auto_env["applied"] == 0


def test_auto_update_offline(auto_env):
    auto_env["cfg"] = _cfg(autoUpdate=True, offlineMode=True)
    assert server.app.test_client().post("/api/update/auto").get_json()["data"]["reason"] == "offline"
    assert auto_env["applied"] == 0


def test_auto_update_no_update(auto_env):
    auto_env["cfg"] = _cfg(autoUpdate=True)
    auto_env["info"] = {"hasUpdate": False, "latest": "1.3.2", "error": None}
    assert server.app.test_client().post("/api/update/auto").get_json()["data"]["reason"] == "noUpdate"
    assert auto_env["applied"] == 0


def test_config_allows_auto_update(monkeypatch):
    """autoUpdate 必须能写进配置，否则开关保存不了。"""
    monkeypatch.setattr(core, "load", lambda: {})
    saved = {}
    monkeypatch.setattr(core, "update", lambda p: saved.update(p))
    monkeypatch.setattr(core, "save", lambda: None)
    r = server.app.test_client().post("/api/config", json={"autoUpdate": True})
    assert r.status_code == 200
    assert saved.get("autoUpdate") is True
