"""插件测试公共夹具。

关键：把日志重定向到临时文件，测试绝不碰用户真实的 启动器日志.txt。
"""

import sys
import types

import pytest

WORLDS = [
    {
        "name": "测试存档甲", "folder": "world_alpha",
        "dir": "D:/mc/saves/world_alpha", "version": "1.20.1",
        "lastPlayed": 200,
    },
    {
        "name": "开发中存档", "folder": "world_beta",
        "dir": "D:/mc/saves/world_beta", "version": "1.21.4",
        "lastPlayed": 100,
    },
]


@pytest.fixture(autouse=True)
def tmp_log(tmp_path, monkeypatch):
    monkeypatch.setenv("KCL_MP_LOG", str(tmp_path / "mp.log"))


@pytest.fixture(autouse=True)
def tmp_core_dir(tmp_path, monkeypatch):
    """核心下载/解压绝不能落到用户真实的 %APPDATA%。"""
    monkeypatch.setenv("KCL_MP_CORE_DIR", str(tmp_path / "core_data"))


@pytest.fixture
def fake_world(monkeypatch):
    """用假的 world 模块替换本体，保证测试不依赖真实存档。"""
    mod = types.ModuleType("world")
    mod.list_worlds = lambda: [dict(w) for w in WORLDS]
    monkeypatch.setitem(sys.modules, "world", mod)
    return mod
