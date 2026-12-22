# -*- coding: utf-8 -*-
"""紧急补丁：版本号识别与强制更新（force 绕过开关）。"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import core  # noqa: E402
import server  # noqa: E402


# ---------- 版本比对：补丁号必须能被识别 ----------

def test_vkey_patch_suffix_newer():
    assert server._vkey("1.3.2a") > server._vkey("1.3.2")
    assert server._vkey("1.3.2b") > server._vkey("1.3.2a")


def test_vkey_patch_smaller_than_next_minor():
    assert server._vkey("1.3.2z") < server._vkey("1.3.3")


def test_vkey_plain_versions_still_ordered():
    assert server._vkey("1.3.1") < server._vkey("1.3.2")
    assert server._vkey("1.2.9") < server._vkey("1.3.0")


def test_app_version_matches_release():
    assert core.APP_VERSION == "1.3.3a"


# ---------- 强制更新 ----------

def _cfg(**kw):
    base = {"autoUpdate": False, "offlineMode": False, "updateCheck": True,
            "updateUrl": "http://x/update.json", "lastAutoUpdate": {}}
    base.update(kw)
    return base


@pytest.fixture
def force_env(monkeypatch):
    """autoUpdate 关闭，但清单标记 force，应用成功。"""
    state = {"cfg": _cfg(),
             "info": {"hasUpdate": True, "latest": "1.3.2a", "force": True, "error": None},
             "applied": 0, "saved": []}
    monkeypatch.setattr(core, "load", lambda: dict(state["cfg"]))
    monkeypatch.setattr(core, "update", lambda p: state["saved"].append(dict(p)))
    monkeypatch.setattr(server, "fetch_update", lambda force=False: dict(state["info"]))
    monkeypatch.setattr(server, "_current_remote",
                        lambda: {"version": "1.3.2a", "files": {"server.py": "http://x/s"}})
    monkeypatch.setattr(server, "_apply_update_files", lambda remote: (
        state.__setitem__("applied", state["applied"] + 1) or
        {"count": 1, "latest": "1.3.2a", "updated": ["server.py"]}
    ))
    return state


def test_force_bypasses_auto_update_switch(force_env):
    r = server.app.test_client().post("/api/update/auto")
    d = r.get_json()["data"]
    assert force_env["cfg"]["autoUpdate"] is False
    assert d["applied"] is True and d["force"] is True and d["needRestart"] is True
    assert force_env["applied"] == 1


def test_force_records_to_avoid_reapply(force_env):
    server.app.test_client().post("/api/update/auto")
    assert force_env["saved"][0]["lastAutoUpdate"]["version"] == "1.3.2a"
    force_env["cfg"] = _cfg(lastAutoUpdate={"version": "1.3.2a"})
    r = server.app.test_client().post("/api/update/auto")
    assert r.get_json()["data"]["reason"] == "already"
    assert force_env["applied"] == 1


def test_force_still_skips_offline(force_env):
    force_env["cfg"] = _cfg(offlineMode=True)
    r = server.app.test_client().post("/api/update/auto")
    assert r.get_json()["data"]["reason"] == "offline"
    assert force_env["applied"] == 0


def test_no_force_respects_switch(force_env):
    force_env["info"] = {"hasUpdate": True, "latest": "1.3.2a", "force": False, "error": None}
    r = server.app.test_client().post("/api/update/auto")
    assert r.get_json()["data"]["reason"] == "disabled"
    assert force_env["applied"] == 0


# ---------- fetch_update：force 只在版本确实更新时触发 ----------

class _Resp:
    def __init__(self, payload):
        self._payload = payload
    def raise_for_status(self):
        pass
    def json(self):
        return self._payload


def _fetch(monkeypatch, manifest):
    """让 fetch_update 走一次真实解析，但网络返回伪清单。"""
    monkeypatch.setattr(core, "load", lambda: {"updateUrl": "http://x/u.json",
                                               "updateCheck": True, "offlineMode": False})
    monkeypatch.setattr(server, "_update_cache", {"checkedAt": 0})
    monkeypatch.setattr(server.requests.Session, "get", lambda self, url, **kw: _Resp(manifest))
    monkeypatch.setattr(core, "update", lambda p: None)
    return server.fetch_update(True)


def test_force_not_triggered_when_already_patched(monkeypatch):
    """已是 1.3.2a 且清单 force 指向 1.3.2a，不应再强制更新自己。"""
    out = _fetch(monkeypatch, {"version": "1.3.2a", "force": True,
                               "files": {"server.py": "http://x/s"}})
    assert out["force"] is True
    assert out["hasUpdate"] is False


def test_force_triggered_for_older_version(monkeypatch):
    """1.3.2 用户遇到 force 清单 1.3.2a，必须强制更新。"""
    out = _fetch(monkeypatch, {"version": "1.3.2a", "force": True,
                               "files": {"server.py": "http://x/s"}})
    # 当前代码版本已是 1.3.2a，用更低版本模拟老用户
    monkeypatch.setattr(core, "APP_VERSION", "1.3.2")
    out = _fetch(monkeypatch, {"version": "1.3.2a", "force": True,
                               "files": {"server.py": "http://x/s"}})
    assert out["force"] is True
    assert out["hasUpdate"] is True


# ---------- 条件强制：forceIfCurrent 只对指定当前版本强制 ----------

def test_conditional_force_for_target_current_version(monkeypatch):
    """当前 1.3.3 + 清单 1.3.3a/forceIfCurrent=[1.3.3] → 强制。"""
    monkeypatch.setattr(core, "APP_VERSION", "1.3.3")
    out = _fetch(monkeypatch, {"version": "1.3.3a", "force": False,
                               "forceIfCurrent": ["1.3.3"],
                               "files": {"server.py": "http://x/s"}})
    assert out["force"] is True
    assert out["hasUpdate"] is True


def test_conditional_force_not_for_older_version(monkeypatch):
    """当前 1.3.2a + 同清单 → 有更新但不强制（可不更新）。"""
    monkeypatch.setattr(core, "APP_VERSION", "1.3.2a")
    out = _fetch(monkeypatch, {"version": "1.3.3a", "force": False,
                               "forceIfCurrent": ["1.3.3"],
                               "files": {"server.py": "http://x/s"}})
    assert out["force"] is False
    assert out["hasUpdate"] is True


def test_conditional_force_no_repeat_when_current(monkeypatch):
    """当前已是 1.3.3a → 不强制也不误报有更新。"""
    monkeypatch.setattr(core, "APP_VERSION", "1.3.3a")
    out = _fetch(monkeypatch, {"version": "1.3.3a", "force": False,
                               "forceIfCurrent": ["1.3.3"],
                               "files": {"server.py": "http://x/s"}})
    assert out["force"] is False
    assert out["hasUpdate"] is False


def test_conditional_force_accepts_single_string(monkeypatch):
    """forceIfCurrent 也支持单个字符串。"""
    monkeypatch.setattr(core, "APP_VERSION", "1.3.3")
    out = _fetch(monkeypatch, {"version": "1.3.3a", "force": False,
                               "forceIfCurrent": "1.3.3",
                               "files": {"server.py": "http://x/s"}})
    assert out["force"] is True


# ---------- 条件强制：forceIfCurrent 只对指定当前版本强制 ----------

def test_conditional_force_for_target_current_version(monkeypatch):
    """当前 1.3.3 + 清单 1.3.3a/forceIfCurrent=[1.3.3] → 强制。"""
    monkeypatch.setattr(core, "APP_VERSION", "1.3.3")
    out = _fetch(monkeypatch, {"version": "1.3.3a", "force": False,
                               "forceIfCurrent": ["1.3.3"],
                               "files": {"server.py": "http://x/s"}})
    assert out["force"] is True
    assert out["hasUpdate"] is True


def test_conditional_force_not_for_older_version(monkeypatch):
    """当前 1.3.2a + 同清单 → 有更新但不强制（可不更新）。"""
    monkeypatch.setattr(core, "APP_VERSION", "1.3.2a")
    out = _fetch(monkeypatch, {"version": "1.3.3a", "force": False,
                               "forceIfCurrent": ["1.3.3"],
                               "files": {"server.py": "http://x/s"}})
    assert out["force"] is False
    assert out["hasUpdate"] is True


def test_conditional_force_no_repeat_when_current(monkeypatch):
    """当前已是 1.3.3a → 不强制也不误报有更新。"""
    monkeypatch.setattr(core, "APP_VERSION", "1.3.3a")
    out = _fetch(monkeypatch, {"version": "1.3.3a", "force": False,
                               "forceIfCurrent": ["1.3.3"],
                               "files": {"server.py": "http://x/s"}})
    assert out["force"] is False
    assert out["hasUpdate"] is False


def test_conditional_force_accepts_single_string(monkeypatch):
    """forceIfCurrent 也支持单个字符串。"""
    monkeypatch.setattr(core, "APP_VERSION", "1.3.3")
    out = _fetch(monkeypatch, {"version": "1.3.3a", "force": False,
                               "forceIfCurrent": "1.3.3",
                               "files": {"server.py": "http://x/s"}})
    assert out["force"] is True
