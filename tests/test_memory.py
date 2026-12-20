# -*- coding: utf-8 -*-
"""内存自动分配：基准档位调高、地板保护、极端占用才下调、上限。"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import core  # noqa: E402


def _adv(monkeypatch, total, avail, load, cfg=None):
    monkeypatch.setattr(core, "load", lambda: cfg if cfg is not None else {})
    monkeypatch.setattr(core, "system_memory_info",
                        lambda: {"total": total, "available": avail,
                                 "used": total - avail, "load": load})
    return core.memory_advice({})


# ---------- 基准档位：约物理内存一半，不再偏保守 ----------

def test_base_tiers_raised(monkeypatch):
    assert core._mem_base_by_total(8 * 1024) == 4096
    assert core._mem_base_by_total(16 * 1024) == 8192
    assert core._mem_base_by_total(32 * 1024) == 16384
    assert core._mem_base_by_total(64 * 1024) == 20480   # 上限 20G


# ---------- 可用充足时按基准给（关键：以前 16G 只给 4G） ----------

def test_recommend_base_when_plenty(monkeypatch):
    # 16G 物理、可用 12G、占用 25% -> 从容给到 8192
    d = _adv(monkeypatch, 16 * 1024, 12 * 1024, 25)
    assert d["recommended"] == 8192
    assert d["base"] == 8192
    assert d["level"] == "ok"


# ---------- 地板保护：后台程序占用不会把游戏内存砍半 ----------

def test_floor_protects_against_transient_usage(monkeypatch):
    # 16G 物理、可用只有 5G、占用 65%（未到 90%）：不该按 cap=3G 砍
    d = _adv(monkeypatch, 16 * 1024, 5 * 1024, 65)
    floor = core._mem_round(8192 * 0.65)   # 5324 -> 5120
    assert d["recommended"] == floor
    assert d["recommended"] > d["cap"]


def test_cap_used_when_between_floor_and_base(monkeypatch):
    # 16G、可用 9G、占用 45% -> cap=7G 落在 [floor, base] 之间，按 cap 给
    d = _adv(monkeypatch, 16 * 1024, 9 * 1024, 45)
    assert d["recommended"] == d["cap"] == 7168


# ---------- 极端占用才跌破地板 ----------

def test_extreme_load_uses_cap(monkeypatch):
    # 16G、可用 2.5G、占用 92% -> 系统真的紧张，让到 cap
    d = _adv(monkeypatch, 16 * 1024, 2560, 92)
    assert d["recommended"] == d["cap"]
    assert d["level"] == "tight"


# ---------- 上限 32768 ----------

def test_recommend_capped_at_32g(monkeypatch):
    # 128G 物理、几乎全空闲 -> 基准封顶 20480，不超 32768
    d = _adv(monkeypatch, 128 * 1024, 120 * 1024, 6)
    assert d["recommended"] == 20480
    assert d["recommended"] <= 32768


# ---------- 一键优化写回推荐值 ----------

def test_optimize_writes_recommended(monkeypatch):
    cfg = {"maxMemory": 4096, "autoMemory": False}
    monkeypatch.setattr(core, "system_memory_info",
                        lambda: {"total": 16 * 1024, "available": 12 * 1024,
                                 "used": 4096, "load": 25})
    monkeypatch.setattr(core, "save", lambda c=None: None)
    out = core.optimize_memory(cfg)
    assert out["recommended"] == 8192
    assert cfg["maxMemory"] == 8192
    assert cfg["autoMemory"] is True
