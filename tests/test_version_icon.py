# -*- coding: utf-8 -*-
"""版本目录自定义图标（PCL 风格 icon.png 等）接口测试。"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import core  # noqa: E402
import server  # noqa: E402


@pytest.fixture
def versions(tmp_path, monkeypatch):
    """把版本目录重定向到临时目录，不碰真实游戏目录。"""
    d = tmp_path / "versions"
    d.mkdir()
    monkeypatch.setattr(core, "load", lambda: {})
    monkeypatch.setattr(core, "versions_dir", lambda cfg=None: str(d))
    return d


def test_icon_png(versions):
    """版本目录里有 icon.png 时按原样返回，并带禁用缓存头。"""
    vdir = versions / "1.20.1"
    vdir.mkdir()
    data = open(os.path.join(ROOT, "ui", "assets", "blocks", "Grass.png"), "rb").read()
    (vdir / "icon.png").write_bytes(data)

    r = server.app.test_client().get("/api/version/icon/1.20.1")
    assert r.status_code == 200
    assert r.data == data
    assert r.mimetype == "image/png"
    assert r.headers.get("Cache-Control") == "no-cache"


def test_icon_jpg(versions):
    """除 png 外也认 jpg 等同类文件。"""
    vdir = versions / "1.21"
    vdir.mkdir()
    (vdir / "icon.jpg").write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

    r = server.app.test_client().get("/api/version/icon/1.21")
    assert r.status_code == 200
    assert r.mimetype == "image/jpeg"
    assert r.data.startswith(b"\xff\xd8")


def test_missing_icon(versions):
    """没有图标文件时返回 404，前端据此回退草方块。"""
    (versions / "1.20.4").mkdir()
    r = server.app.test_client().get("/api/version/icon/1.20.4")
    assert r.status_code == 404


@pytest.mark.parametrize("vid", ["..%2F..%2Fetc", "a%2Fb", ".hidden", "%5Cetc"])
def test_reject_path_traversal(versions, vid):
    """版本 id 必须是单层名字，不能借图标接口读别的目录。"""
    r = server.app.test_client().get("/api/version/icon/" + vid)
    assert r.status_code == 404
