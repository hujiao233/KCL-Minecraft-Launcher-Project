# -*- coding: utf-8 -*-
"""本地模组管理：列出 / 图标 / 启用 / 禁用 / 删除 / 从本地文件安装。

只做「版本卡 → 模组管理」这一件事，不碰资源广场、不联网、不改其它模块。
磁盘上的禁用方式与主流启动器一致：xxx.jar → xxx.jar.disabled（游戏不会加载）。

模组元数据与图标从 jar 内读取：
  · fabric.mod.json / quilt.mod.json
  · META-INF/neoforge.mods.toml / META-INF/mods.toml
  · mcmod.info（1.12 及更早）
读不到就退化成文件名，图标退化成内置占位，绝不让坏包把界面拖崩。
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import core
import mods

MOD_EXTS = (".jar", ".zip", ".litemod")
DISABLED_EXT = ".disabled"
_META_CACHE: Dict[str, Tuple[Any, Dict[str, Any]]] = {}
_ICON_LIMIT = 512 * 1024  # 图标最多 512KB，避免把超大图片塞进 JSON


def _cfg() -> Dict[str, Any]:
    return core.load()


def mods_dir(vid: str, cfg: Optional[Dict[str, Any]] = None) -> str:
    return mods.install_dir("mod", vid, cfg or _cfg())


def _split_disabled(name: str) -> Tuple[str, bool]:
    if (name or "").lower().endswith(DISABLED_EXT):
        return name[:-len(DISABLED_EXT)], True
    return name, False


def _is_mod_file(name: str) -> bool:
    low = name.lower()
    if low.endswith(DISABLED_EXT):
        low = low[:-len(DISABLED_EXT)]
    return low.endswith(MOD_EXTS)


def _safe_key() -> Any:
    return None


def _read_meta(path: str) -> Dict[str, Any]:
    """从 jar 读 name/version/modId/loader/desc/icon，失败返回空字段，不抛异常。"""
    try:
        st = os.stat(path)
        key = (path, st.st_size, int(st.st_mtime))
        hit = _META_CACHE.get(path)
        if hit and hit[0] == key:
            return dict(hit[1])
    except OSError:
        return {}

    meta: Dict[str, Any] = {"name": "", "version": "", "modId": "", "loader": "",
                            "desc": "", "icon": ""}
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            icon_path = ""

            if "fabric.mod.json" in names or "quilt.mod.json" in names:
                fn = "fabric.mod.json" if "fabric.mod.json" in names else "quilt.mod.json"
                j = json.loads(z.read(fn).decode("utf-8", "ignore"))
                if "quilt_loader" in j:
                    q = j.get("quilt_loader") or {}
                    md = q.get("metadata") or {}
                    meta["name"] = md.get("name") or q.get("id") or ""
                    meta["version"] = q.get("version") or ""
                    meta["modId"] = q.get("id") or ""
                    icon_path = str(md.get("icon") or "")
                    meta["loader"] = "quilt"
                else:
                    meta["name"] = str(j.get("name") or j.get("id") or "")
                    meta["modId"] = str(j.get("id") or "")
                    meta["version"] = str(j.get("version") or "")
                    meta["desc"] = str(j.get("description") or "")
                    icon = j.get("icon")
                    if isinstance(icon, dict):
                        icon_path = str(icon.get("svg") or icon.get("png") or "")
                    elif isinstance(icon, str):
                        icon_path = icon
                    meta["loader"] = "fabric"
                if icon_path:
                    icon_path = icon_path.lstrip("/")

            elif "META-INF/neoforge.mods.toml" in names or "META-INF/mods.toml" in names:
                fn = "META-INF/neoforge.mods.toml" if "META-INF/neoforge.mods.toml" in names \
                    else "META-INF/mods.toml"
                txt = z.read(fn).decode("utf-8", "ignore")

                def grab(k: str) -> str:
                    m = re.search(r'(?m)^\s*%s\s*=\s*[\'"]([^\'"]+)[\'"]' % k, txt)
                    return m.group(1) if m else ""

                meta["modId"] = grab("modId")
                meta["version"] = grab("version")
                meta["name"] = grab("displayName") or meta["modId"]
                meta["desc"] = grab("description")
                icon_path = grab("logoFile")
                meta["loader"] = "neoforge" if "neoforge" in txt.lower() else "forge"

            elif "mcmod.info" in names:
                txt = z.read("mcmod.info").decode("utf-8", "ignore")
                m = re.search(r'"name"\s*:\s*"([^"]+)"', txt)
                v = re.search(r'"version"\s*:\s*"([^"]+)"', txt)
                i = re.search(r'"logoFile"\s*:\s*"([^"]+)"', txt)
                meta["name"] = m.group(1) if m else ""
                meta["version"] = v.group(1) if v else ""
                icon_path = i.group(1) if i else ""
                meta["loader"] = "forge"

            # 读图标 -> data URI
            if icon_path:
                candidates = [icon_path, "icon.png", "logo.png",
                              "META-INF/" + icon_path.lstrip("/")]
                for cand in candidates:
                    cand = cand.replace("\\", "/").lstrip("/")
                    real = next((n for n in names if n.lower() == cand.lower()), None)
                    if not real:
                        continue
                    try:
                        raw = z.read(real)
                    except Exception:  # noqa: BLE001
                        continue
                    if len(raw) > _ICON_LIMIT:
                        break
                    ext = os.path.splitext(real)[1].lower()
                    mime = {".png": "image/png", ".jpg": "image/jpeg",
                            ".jpeg": "image/jpeg", ".gif": "image/gif",
                            ".svg": "image/svg+xml"}.get(ext)
                    if not mime:
                        break
                    meta["icon"] = "data:%s;base64,%s" % (
                        mime, base64.b64encode(raw).decode("ascii"))
                    break
    except Exception:  # noqa: BLE001 - 坏包/加密包一律降级
        pass

    _META_CACHE[path] = (key, dict(meta))
    return meta


def list_mods(vid: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = cfg or _cfg()
    d = mods_dir(vid, cfg)
    items: List[Dict[str, Any]] = []
    try:
        iso = bool(core.is_isolated(vid, cfg))
    except Exception:  # noqa: BLE001
        iso = False
    try:
        names = sorted(os.listdir(d), key=lambda x: x.lower())
    except OSError as e:
        return {"ok": False, "msg": "读取模组目录失败：%s" % e, "dir": d,
                "isolated": iso, "items": [], "enabled": 0}
    for f in names:
        p = os.path.join(d, f)
        if not os.path.isfile(p) or not _is_mod_file(f):
            continue
        base, disabled = _split_disabled(f)
        meta = _read_meta(p)
        try:
            st = os.stat(p)
            size, size_text = st.st_size, _fmt_size(st.st_size)
            mtime = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
        except OSError:
            size, size_text, mtime = 0, "-", ""
        items.append({
            "file": f,
            "base": base,
            "name": meta.get("name") or os.path.splitext(base)[0],
            "fileName": os.path.splitext(base)[0],
            "version": meta.get("version") or "",
            "modId": meta.get("modId") or "",
            "loader": meta.get("loader") or "",
            "desc": meta.get("desc") or "",
            "icon": meta.get("icon") or "",
            "size": size,
            "sizeText": size_text,
            "mtime": mtime,
            "enabled": not disabled,
        })
    return {"ok": True, "dir": d, "isolated": iso, "items": items,
            "enabled": sum(1 for i in items if i["enabled"])}


def _fmt_size(n: int) -> str:
    step = 1024.0
    for unit in ("B", "KB", "MB", "GB"):
        if n < step or unit == "GB":
            return ("%.0f %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= step
    return "%.1f GB" % n


def _resolve(vid: str, file: str) -> Tuple[str, str, Optional[Dict[str, Any]]]:
    """返回 (目录, 真实文件名, 错误)；阻止 ../ 路径穿越。"""
    cfg = _cfg()
    d = mods_dir(vid, cfg)
    name = os.path.basename(str(file or "").replace("\\", "/"))
    if not name or name in (".", ".."):
        return d, "", {"ok": False, "msg": "文件名不合法"}
    p = os.path.normpath(os.path.join(d, name))
    if not p.startswith(os.path.normpath(d) + os.sep):
        return d, "", {"ok": False, "msg": "文件名不合法"}
    return d, name, None


def set_enabled(vid: str, file: str, enabled: bool) -> Dict[str, Any]:
    d, name, e = _resolve(vid, file)
    if e:
        return e
    src = os.path.join(d, name)
    base, currently_disabled = _split_disabled(name)
    if currently_disabled == (not enabled):
        return {"ok": True, "changed": False, "file": name, "enabled": bool(enabled)}
    dst_name = base + (DISABLED_EXT if not enabled else "")
    dst = os.path.join(d, dst_name)
    if not os.path.exists(src):
        return {"ok": False, "msg": "文件不存在：" + name}
    if os.path.exists(dst):
        return {"ok": False, "msg": "目标文件名已存在：" + dst_name}
    try:
        os.rename(src, dst)
    except OSError as ex:
        return {"ok": False, "msg": "操作失败：%s" % ex}
    return {"ok": True, "changed": True, "file": dst_name, "enabled": bool(enabled)}


def delete(vid: str, file: str) -> Dict[str, Any]:
    d, name, e = _resolve(vid, file)
    if e:
        return e
    p = os.path.join(d, name)
    if not os.path.exists(p):
        return {"ok": False, "msg": "文件不存在：" + name}
    try:
        os.remove(p)
    except OSError as ex:
        return {"ok": False, "msg": "删除失败：%s" % ex}
    return {"ok": True, "file": name}


def bulk(vid: str, files: List[str], action: str,
         enabled: Optional[bool] = None) -> Dict[str, Any]:
    ok, fail = [], []
    for f in files or []:
        if action == "delete":
            r = delete(vid, f)
        else:
            r = set_enabled(vid, f, bool(enabled))
        (ok if r.get("ok") else fail).append(f)
    return {"ok": bool(ok), "done": ok, "failed": fail}


def install_upload(vid: str, filename: str, data: bytes) -> Dict[str, Any]:
    """从用户选择的文件安装模组（不联网、不访问资源广场）。"""
    name = os.path.basename(str(filename or "").replace("\\", "/"))
    if not name:
        return {"ok": False, "msg": "文件名不能为空"}
    if not name.lower().endswith(MOD_EXTS):
        return {"ok": False, "msg": "只支持 %s 文件" % " / ".join(MOD_EXTS)}
    if len(data) < 64:
        return {"ok": False, "msg": "文件过小，可能不是有效模组"}
    d = mods_dir(vid)
    dest = os.path.join(d, name)
    if os.path.exists(dest):
        stem, ext = os.path.splitext(name)
        dest = os.path.join(d, "%s-%d%s" % (stem, int(time.time()), ext))
        name = os.path.basename(dest)
    tmp = dest + ".cbtmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    except OSError as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return {"ok": False, "msg": "安装失败：%s" % e}
    _META_CACHE.pop(dest, None)
    return {"ok": True, "file": name, "size": len(data), "dir": d}
