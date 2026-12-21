"""存档扫描与「局域网开发中」标记。

只读对接 world.list_worlds()，不修改 world.py，也不改用户的存档内容 ——
只在存档目录里读写一个插件自己的 kcl_multiplayer.json 标记文件。
"""

import json
import os
import sys
import time

from .logger import log

MARKER = "kcl_multiplayer.json"


def kcl_root():
    """本文件在 <KCL>/plugins/multiplayer/，向上三层是 KCL 根目录。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def ensure_root_on_path():
    """让 `import world/core/game` 在独立 CLI 下也能找到本体。"""
    root = kcl_root()
    if root not in sys.path:
        sys.path.insert(0, root)


def _world_module():
    ensure_root_on_path()
    try:
        import world
        return world
    except Exception as e:  # noqa: BLE001
        log("加载 world 模块失败（只读对接）: %s" % e)
        return None


def list_worlds():
    """返回 world.list_worlds() 的结果；本体不可用时安全返回空列表。"""
    mod = _world_module()
    if mod is None:
        return []
    try:
        return mod.list_worlds() or []
    except Exception as e:  # noqa: BLE001
        log("扫描存档失败: %s" % e)
        return []


def marker_path(world_dir):
    return os.path.join(world_dir or "", MARKER)


def read_marker(world_dir):
    """读插件标记；文件不存在或损坏都当作没有标记，绝不因此崩溃。"""
    path = marker_path(world_dir)
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as e:  # noqa: BLE001
        log("读取存档标记失败 %s: %s" % (path, e))
        return {}


def mark_dev_world(world_dir, port=None):
    """把存档标记为「局域网开发中」，方便下次 @dev 一键开主机。"""
    data = read_marker(world_dir)
    data["lan_dev"] = True
    data["plugin"] = "kcl-multiplayer"
    data["updated"] = int(time.time())
    if port:
        data["port"] = int(port)
    path = marker_path(world_dir)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        log("标记开发中存档: %s" % path)
    except Exception as e:  # noqa: BLE001
        log("写入存档标记失败 %s: %s" % (path, e))
    return data


def unmark_dev_world(world_dir):
    """取消标记；只删插件自己的文件。"""
    path = marker_path(world_dir)
    try:
        if os.path.isfile(path):
            os.remove(path)
            log("取消开发中存档标记: %s" % path)
            return True
    except Exception as e:  # noqa: BLE001
        log("删除存档标记失败 %s: %s" % (path, e))
    return False


def is_dev_world(world):
    return bool(read_marker((world or {}).get("dir")).get("lan_dev"))


def dev_worlds():
    return [w for w in list_worlds() if is_dev_world(w)]


def pick_dev_world():
    """取最近玩过的开发中存档；没有就返回 None。"""
    ws = dev_worlds()
    if not ws:
        return None
    return max(ws, key=lambda w: w.get("lastPlayed") or 0)


def find_by_ref(ref):
    """ref 可以是：@dev、存档文件夹名、完整路径、显示名，或名字的一部分。"""
    worlds = list_worlds()
    if not ref or str(ref).strip() in ("@dev", "dev"):
        return pick_dev_world()
    target = str(ref).strip()
    norm = lambda p: os.path.normpath(os.path.abspath(str(p)))
    for w in worlds:
        folder = str(w.get("folder") or "")
        dir_path = str(w.get("dir") or "")
        name = str(w.get("name") or "")
        if folder == target or name == target:
            return w
        if dir_path and norm(dir_path) == norm(target):
            return w
    low = target.lower()
    hits = [w for w in worlds
            if low in str(w.get("name") or "").lower()
            or low in str(w.get("folder") or "").lower()]
    if not hits:
        return None
    if len(hits) > 1:
        log("存档引用 %s 匹配多个，取最近玩过的" % target)
    return max(hits, key=lambda w: w.get("lastPlayed") or 0)
