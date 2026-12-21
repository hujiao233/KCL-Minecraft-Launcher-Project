"""存档选择与标记测试（用假 world 模块，不读真实存档）。"""

from plugins.multiplayer import world_select as ws


def test_list_worlds_readonly(fake_world):
    names = [w["name"] for w in ws.list_worlds()]
    assert names == ["测试存档甲", "开发中存档"]


def test_find_by_folder_path_and_name(fake_world):
    assert ws.find_by_ref("world_alpha")["name"] == "测试存档甲"
    assert ws.find_by_ref("D:/mc/saves/world_alpha")["name"] == "测试存档甲"
    assert ws.find_by_ref("开发中")["folder"] == "world_beta"
    assert ws.find_by_ref("不存在的存档") is None


def test_mark_and_unmark_dev_world(tmp_path):
    d = tmp_path / "world"
    d.mkdir()
    assert ws.is_dev_world({"dir": str(d)}) is False
    ws.mark_dev_world(str(d), 25565)
    assert ws.is_dev_world({"dir": str(d)}) is True
    assert ws.read_marker(str(d))["port"] == 25565
    ws.unmark_dev_world(str(d))
    assert ws.is_dev_world({"dir": str(d)}) is False


def test_dev_worlds_and_pick(tmp_path, monkeypatch, fake_world):
    d = tmp_path / "w"
    d.mkdir()
    ws.mark_dev_world(str(d))
    monkeypatch.setattr(ws, "list_worlds", lambda: [
        {"name": "X", "folder": "w", "dir": str(d), "lastPlayed": 1}])
    assert len(ws.dev_worlds()) == 1
    assert ws.pick_dev_world()["name"] == "X"


def test_broken_marker_treated_as_empty(tmp_path):
    d = tmp_path / "w"
    d.mkdir()
    (d / ws.MARKER).write_text("{not json", encoding="utf-8")
    assert ws.read_marker(str(d)) == {}
