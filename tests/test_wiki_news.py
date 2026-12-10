# -*- coding: utf-8 -*-
"""主页公告板：中文 Minecraft Wiki 更新信息解析与接口测试。"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import core  # noqa: E402
import server  # noqa: E402


RAW = """{{about|目前的Java版版本更新}}
== 正式版 ==
=== 26.x ===
{| class="wikitable"
! 更新 !! 版本 !! 开发版本 !! 正式版本
|-
| [[至深寒意]]<br>（[[Java版版本概览/至深寒意|版本概览]]）
| [[Java版26.4|26.4]]
| 2026年9月22日
| 2026年12月8日
|-
| [[奔赴荒野]]<br>（[[Java版版本概览/奔赴荒野|版本概览]]）
| [[Java版26.3|26.3]]
| 2026年6月23日
| 2026年9月15日
|-
| rowspan="3" | [[小鬼当家|小鬼當家]]<br>（[[Java版版本概览/小鬼当家|版本概览]]）
| [[Java版26.1.2|26.1.2]]
| 2026年4月8日
| 2026年4月9日
|}
"""


def test_parse_version_history():
    out = server.parse_version_history(RAW)
    assert len(out) == 3
    assert out[0]["name"] == "至深寒意"
    assert out[0]["version"] == "26.4"
    assert out[0]["date"] == "2026年12月8日"
    assert out[0]["url"].startswith("https://zh.minecraft.wiki/w/Java%E7%89%88")
    assert out[2]["name"] == "小鬼当家"  # 去掉 rowspan 与链接显示名


def test_parse_recent_changes_version_first():
    items = [
        {"title": "调试模式", "comment": "[[Java版]]内部更新", "user": "A", "timestamp": "2026-12-09T12:00:00Z"},
        {"title": "Java版26.4", "comment": "增加一些特性", "user": "B", "timestamp": "2026-12-09T12:30:00Z"},
        {"title": "Minecraft Wiki:字词转换请求", "comment": "4次更改", "user": "C", "timestamp": "2026-12-09T12:45:00Z"},
    ]
    out = server.parse_recent_changes(items, limit=3)
    assert out[0]["title"] == "Java版26.4"
    assert out[0]["comment"] == "增加一些特性"
    assert all(":" not in x["title"] for x in out)  # 带名字空间的讨论页不展示


def test_recent_comment_cleans_wikitext():
    """编辑摘要里的模板/段落/链接标记不应出现在公告卡片上。"""
    items = [
        {"title": "Java版26.4.1", "comment": "创建页面，内容为 {{infobox version|title=26.4.1}} /* 新内容 */ [[Java版26.4|上一版本]]",
         "user": "A", "timestamp": "2026-12-10T13:00:00Z"},
    ]
    out = server.parse_recent_changes(items)
    assert "{{" not in out[0]["comment"]
    assert "/*" not in out[0]["comment"]
    assert "[[" not in out[0]["comment"]
    assert "Java版26.4" in out[0]["comment"]  # 链接保留显示前的页面名


def test_api_returns_cached_shape(monkeypatch):
    """接口结构稳定：有 updates / recent / source，离线时给 error。"""
    monkeypatch.setattr(core, "load", lambda: {"offlineMode": True})
    server._wiki_cache.update({"fetchedAt": 0, "data": None, "error": None})
    r = server.app.test_client().get("/api/wiki/news?force=1")
    assert r.status_code == 200
    j = r.get_json()
    assert j["ok"] is True
    d = j["data"]
    assert d["updates"] == [] and d["recent"] == []
    assert "关闭" in d["error"]
    assert d["source"] == "https://zh.minecraft.wiki"
