# -*- coding: utf-8 -*-
"""
脆冰启动器 - 本地 API 服务
前端通过 HTTP 调用这些接口，后端负责文件操作、下载、启动进程。
"""
from __future__ import annotations

import ctypes
import html
import mimetypes
import os
import re
import shutil
import socket
import sys
import threading
import time
import traceback
from typing import Any, Dict, List, Optional

import requests
from flask import Flask, jsonify, make_response, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

import game
import core
import mods
import version as vmod
import world

ROOT = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(ROOT, "ui")

app = Flask(__name__, static_folder=None)


@app.after_request
def _allow_web_end(resp):
    """允许「启动器网页端.html」这种直接用浏览器打开的页面跨域调用本机接口。"""
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Uid, X-Secret"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
    return resp


def ok(data: Any = None, **extra):
    payload = {"ok": True, "data": data}
    payload.update(extra)
    return jsonify(payload)


def err(msg: str, code: int = 400, **extra):
    payload = {"ok": False, "msg": msg}
    payload.update(extra)
    return jsonify(payload), code


# ------------------------------------------------------------------
# /api/* 一律返回 JSON：否则前端拿到 HTML / 500 页面时会显示"响应解析失败"
# ------------------------------------------------------------------

@app.errorhandler(HTTPException)
def _on_http_error(e):
    path = request.path or "/"
    if path.startswith("/api/"):
        return err("接口 %s 不可用（HTTP %s %s）" % (path, e.code, e.name),
                   code=e.code or 500)
    return e


@app.errorhandler(Exception)
def _on_error(e):
    traceback.print_exc()
    try:
        sys.stderr.flush()
    except Exception:
        pass
    path = request.path or "/"
    if path.startswith("/api/"):
        return err("接口 %s 报错：%s: %s" % (path, type(e).__name__, e), code=500)
    return err("内部错误：%s" % e, code=500)


# ==================================================================
# 自检与自动补齐
# ==================================================================

# 启动器本体必须具备的文件（相对 CL 目录）
LAUNCHER_FILES = [
    "main.py", "core.py", "version.py", "game.py", "server.py", "mods.py",
    "world.py", "auth.py",
    "ui/index.html", "ui/assets/cuibing.png", "ui/assets/cuibing.ico",
    # 下载界面用的方块 / 加载器贴图（ui/assets/blocks），漏了界面图标会空
    "ui/assets/blocks/Grass.png", "ui/assets/blocks/Anvil.png",
    "ui/assets/blocks/NeoForge.png", "ui/assets/blocks/Fabric.png",
    "ui/assets/blocks/Quilt.png", "ui/assets/hujiao233.png",
    "mod_manager.py",
    "plugins/__init__.py",
    "plugins/multiplayer/__init__.py",
    "plugins/multiplayer/bridge.py",
    "plugins/multiplayer/cli.py",
    "plugins/multiplayer/code.py",
    "plugins/multiplayer/core_manager.py",
    "plugins/multiplayer/lan.py",
    "plugins/multiplayer/logger.py",
    "plugins/multiplayer/orchestrator.py",
    "plugins/multiplayer/providers/__init__.py",
    "plugins/multiplayer/providers/base.py",
    "plugins/multiplayer/providers/local.py",
    "plugins/multiplayer/providers/p2p.py",
    "plugins/multiplayer/providers/registry.py",
    "plugins/multiplayer/providers/tailscale.py",
    "plugins/multiplayer/providers/zerotier.py",
    "plugins/multiplayer/terracotta.py",
    "plugins/multiplayer/world_select.py",
]

# 需要逐个校验包完整性的内容目录
CONTENT_DIRS = ["mods", "resourcepacks", "shaderpacks"]
QUARANTINE = "_损坏文件"

_sc_lock = threading.Lock()
_selfcheck: Dict[str, Any] = {
    "running": False,
    "done": False,
    "progress": "",
    "startedAt": 0.0,
    "finishedAt": 0.0,
    "report": None,
}


def selfcheck_state() -> Dict[str, Any]:
    with _sc_lock:
        return dict(_selfcheck)


def _sc_progress(text: str):
    with _sc_lock:
        _selfcheck["progress"] = text


def _bad_archives(d: str) -> List[str]:
    """扫描目录，返回损坏 / 空 的 zip、jar 文件名列表。"""
    import zipfile
    out: List[str] = []
    if not os.path.isdir(d):
        return out
    for root, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if not x.startswith("_")]
        for fn in files:
            if not fn.lower().endswith((".jar", ".zip")):
                continue
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, d)
            try:
                if os.path.getsize(p) == 0:
                    out.append(rel)
                    continue
                with zipfile.ZipFile(p) as z:
                    z.namelist()
            except Exception:  # noqa: BLE001
                out.append(rel)
    return out


def run_selfcheck(auto_repair: bool = True, check_content: bool = True) -> Dict[str, Any]:
    """
    全面体检：
      1. 启动器本体文件
      2. 配置文件
      3. Java 运行时
      4. 每个已安装版本的 jar / 运行库 / natives / 资源（缺失自动补下载）
      5. 每个版本的 mods、资源包、光影包（逐个校验包完整性，损坏的隔离）
      6. authlib-injector
    """
    with _sc_lock:
        if _selfcheck["running"]:
            return dict(_selfcheck)
        _selfcheck.update(running=True, done=False, progress="准备中…",
                          startedAt=time.time(), finishedAt=0.0)

    t0 = time.time()
    rep: Dict[str, Any] = {
        "ok": True, "messages": [], "launcher": {}, "config": {}, "java": {},
        "versions": [], "content": {}, "repaired": 0, "quarantined": [],
        "elapsed": 0.0, "autoRepair": auto_repair,
    }
    try:
        # ---------- 1. 启动器本体 ----------
        _sc_progress("检查启动器文件…")
        miss_files = []
        for f in LAUNCHER_FILES:
            p = os.path.join(ROOT, f)
            if not os.path.isfile(p) or os.path.getsize(p) == 0:
                miss_files.append(f)
        rep["launcher"] = {"ok": not miss_files, "missing": miss_files,
                           "total": len(LAUNCHER_FILES)}
        if miss_files:
            rep["ok"] = False
            rep["messages"].append(f"启动器缺少 {len(miss_files)} 个文件，请用引导器重新补齐")
        _log("自检：启动器文件 %d/%d" % (len(LAUNCHER_FILES) - len(miss_files), len(LAUNCHER_FILES)))

        # ---------- 2. 配置 ----------
        _sc_progress("检查配置…")
        try:
            cfg = core.load()
            rep["config"] = {"ok": True, "path": core.CONFIG_PATH}
        except Exception as e:  # noqa: BLE001
            try:
                bak = core.CONFIG_PATH + ".bak"
                if os.path.isfile(core.CONFIG_PATH):
                    shutil.copy2(core.CONFIG_PATH, bak)
                os.remove(core.CONFIG_PATH)
            except Exception:
                pass
            cfg = core.load()
            rep["config"] = {"ok": False, "path": core.CONFIG_PATH, "msg": f"配置损坏已重建（{e}）"}
            rep["messages"].append("配置文件损坏，已重建为默认设置")

        # ---------- 3. Java ----------
        _sc_progress("检查 Java…")
        try:
            jl = core.list_java()
            ji = core.resolve_java(cfg.get("javaPath") or "")
            rep["java"] = {"ok": bool(ji), "count": len(jl),
                           "path": (ji or {}).get("path", ""),
                           "version": (ji or {}).get("version", "")}
            if not ji:
                rep["ok"] = False
                rep["messages"].append("未检测到 Java，无法启动游戏")
        except Exception as e:  # noqa: BLE001
            rep["java"] = {"ok": False, "msg": str(e)}

        # ---------- 4. 已安装版本 ----------
        try:
            installed = vmod.list_installed()
        except Exception as e:  # noqa: BLE001
            installed = []
            rep["messages"].append(f"版本扫描失败：{e}")

        for i, v in enumerate(installed):
            vid = v["id"]
            _sc_progress(f"检查版本 {vid}（{i + 1}/{len(installed)}）…")
            entry = {"id": vid, "missing": [], "warnings": [], "repaired": 0, "ok": True}
            try:
                missing, warns = game.missing_files(vid, cfg, check_assets=True)
                entry["missing"] = missing[:20]
                entry["warnings"] = warns
                # 只有真正缺运行时文件 / 资源对象才需要联网补齐；
                # 「资源索引缺失」多见于远古版本，镜像无此文件，强补只会空等超时。
                need_assets = any(w.startswith("资源文件缺失") for w in warns)
                if missing:
                    entry["ok"] = False
                if missing or need_assets:
                    if auto_repair:
                        _sc_progress(f"补齐 {vid}（{len(missing)} 个文件）…")
                        task = core.tasks.create("repair", f"自动补齐 {vid}", vid)
                        try:
                            vmod.install_version(vid, task, with_assets=need_assets)
                        except Exception as e:  # noqa: BLE001
                            task.error = str(e)
                            task.state = core.TaskState.FAILED
                        m2, w2 = game.missing_files(vid, cfg, check_assets=True)
                        entry["repaired"] = max(0, len(missing) - len(m2))
                        entry["missing"] = m2[:20]
                        entry["warnings"] = w2
                        entry["ok"] = not m2
                        rep["repaired"] += entry["repaired"]
                        if entry["ok"]:
                            rep["messages"].append(f"{vid} 已补齐 {entry['repaired']} 个文件")
                        else:
                            rep["ok"] = False
                            rep["messages"].append(f"{vid} 仍有 {len(m2)} 个文件缺失")
                    else:
                        rep["ok"] = False
            except Exception as e:  # noqa: BLE001
                entry["ok"] = False
                entry["warnings"].append(f"检查失败：{e}")
                rep["ok"] = False
            rep["versions"].append(entry)

        # ---------- 5. 内容文件（mod / 资源包 / 光影）----------
        if check_content:
            _sc_progress("检查模组与资源包…")
            dirs_seen = set()
            bad_all: Dict[str, List[str]] = {}
            for v in installed:
                gd = core.effective_game_dir(v["id"], cfg)
                for sub in CONTENT_DIRS:
                    d = os.path.join(gd, sub)
                    key = os.path.normcase(d)
                    if key in dirs_seen or not os.path.isdir(d):
                        continue
                    dirs_seen.add(key)
                    bad = _bad_archives(d)
                    if bad:
                        bad_all[d] = bad
            # 全局游戏目录（未隔离时 mods 在这里）
            for sub in CONTENT_DIRS:
                d = os.path.join(core.game_dir(cfg), sub)
                key = os.path.normcase(d)
                if key in dirs_seen or not os.path.isdir(d):
                    continue
                dirs_seen.add(key)
                bad = _bad_archives(d)
                if bad:
                    bad_all[d] = bad

            for d, bad in bad_all.items():
                moved = []
                for rel in bad:
                    src = os.path.join(d, rel)
                    dst = os.path.join(d, QUARANTINE, rel.replace("\\", "_").replace("/", "_"))
                    try:
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        if os.path.isfile(dst):
                            os.remove(dst)
                        shutil.move(src, dst)
                        moved.append(rel)
                    except Exception:  # noqa: BLE001
                        pass
                rep["quarantined"].extend([os.path.join(d, m) for m in moved])
                if moved:
                    rep["messages"].append(f"{os.path.basename(d)}：{len(moved)} 个损坏文件已移入 {QUARANTINE}")

            total_bad = sum(len(v) for v in bad_all.values())
            rep["content"] = {"checked": len(dirs_seen), "broken": total_bad,
                              "quarantined": len(rep["quarantined"]),
                              "detail": {k: v[:20] for k, v in bad_all.items()}}

        # ---------- 6. authlib-injector ----------
        try:
            p = core.authlib_injector_path()
            if os.path.isfile(p):
                import zipfile
                try:
                    with zipfile.ZipFile(p) as z:
                        z.namelist()
                    rep["authlib"] = {"ok": True, "path": p}
                except Exception:  # noqa: BLE001
                    os.remove(p)
                    rep["authlib"] = {"ok": False, "path": p, "msg": "已删除损坏文件"}
                    rep["messages"].append("authlib-injector 损坏已清除，登录时会自动重新下载")
            else:
                rep["authlib"] = {"ok": True, "path": "", "msg": "未安装（用到外置登录时才需要）"}
        except Exception as e:  # noqa: BLE001
            rep["authlib"] = {"ok": False, "msg": str(e)}

    except Exception as e:  # noqa: BLE001
        rep["ok"] = False
        rep["messages"].append(f"自检异常：{e}")
    finally:
        rep["elapsed"] = round(time.time() - t0, 1)
        with _sc_lock:
            _selfcheck.update(running=False, done=True, progress="完成",
                              finishedAt=time.time(), report=rep)
        try:
            _save_report(rep)
        except Exception:
            pass
    return rep


def _log(msg: str):
    try:
        os.makedirs(core.LOGS_DIR, exist_ok=True)
        with open(os.path.join(core.LOGS_DIR, "selfcheck.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg + "\n")
    except Exception:
        pass


def _save_report(rep: Dict[str, Any]):
    os.makedirs(core.ROOT_DIR, exist_ok=True)
    with open(os.path.join(core.ROOT_DIR, "selfcheck.json"), "w", encoding="utf-8") as f:
        import json
        json.dump(rep, f, ensure_ascii=False, indent=1)


def start_selfcheck_async(auto_repair: bool = True) -> bool:
    """后台线程跑体检，立即返回。"""
    with _sc_lock:
        if _selfcheck["running"]:
            return False

    def _run():
        try:
            run_selfcheck(auto_repair=auto_repair)
        except Exception as e:  # noqa: BLE001
            _log(f"自检线程异常：{e}")

    threading.Thread(target=_run, daemon=True).start()
    return True


# ---------------- 系统与配置 ----------------

def total_memory_mb() -> int:
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        return int(stat.ullTotalPhys / 1024 / 1024)
    except Exception:
        return 8192


@app.get("/api/hello")
def api_hello():
    cfg = core.load()
    mi = core.system_memory_info()
    return ok({
        "app": core.APP_NAME,
        "version": core.APP_VERSION,
        "gameDir": cfg.get("gameDir"),
        "totalMemory": mi["total"],
        "availableMemory": mi["available"],
        "memoryLoad": mi["load"],
        "platform": sys.platform,
        "source": vmod.get_source(cfg).get("name"),
    })


@app.get("/api/config")
def api_get_config():
    cfg = core.load()
    _mi = core.system_memory_info()
    cfg["_totalMemory"] = _mi["total"]
    cfg["_memory"] = _mi
    cfg["appVersion"] = core.APP_VERSION
    cfg["rootDir"] = core.ROOT_DIR
    cfg["_sources"] = [{"id": k, "name": v["name"]} for k, v in vmod.SOURCES.items()]
    cfg["_resourceSources"] = [{"id": "auto", "name": "自动选择（推荐）"}] + [
        {"id": k, "name": v["name"]} for k, v in mods.SOURCES.items()
    ]
    cfg["_cats"] = [{"id": k, "name": v} for k, v in vmod.CATS.items()]
    cfg["_kinds"] = [{"id": k, "name": v["name"]} for k, v in mods.KINDS.items()]
    return ok(cfg)


@app.post("/api/config")
def api_set_config():
    patch = request.get_json(force=True, silent=True) or {}
    allowed = {"gameDir", "gameDirSelected", "javaPath", "maxMemory", "windowWidth", "windowHeight",
               "fullscreen", "downloadSource", "maxDownloadThreads", "closeAfterLaunch",
               "jvmArgs", "lastVersion", "activeAccount",
               "isolateVersion", "authSource", "authServer", "authServerName",
               "authRegister", "authLabel", "uiScale",
               "authInjector", "resourceSource", "resourceMirror", "curseforgeKey",
               "language", "syncGameLang", "themePreset", "themeAccent",
               "titleAlign", "themePresets", "themeDark",
               "autoMemory", "autoServer", "updateCheck", "updateUrl", "autoUpdate",
               "offlineMode", "siteUrl", "uiLayout"}
    clean = {k: v for k, v in patch.items() if k in allowed}
    if "maxMemory" in clean:
        try:
            clean["maxMemory"] = max(512, int(clean["maxMemory"]))
        except Exception:
            clean.pop("maxMemory")
    if "gameDir" in clean and clean["gameDir"]:
        clean["gameDirSelected"] = True
    cfg = core.update(clean)
    if clean.get("gameDir"):
        try:
            os.makedirs(clean["gameDir"], exist_ok=True)
        except Exception:
            pass
    return ok(cfg)


# ---------------- 账户 ----------------

def _skin_ver(path: str) -> int:
    """皮肤文件的修改时间，前端用它做缓存失效：换皮肤后头像立刻跟着变。"""
    try:
        return int(os.path.getmtime(path))
    except Exception:
        return 0


@app.get("/api/accounts")
def api_accounts():
    cfg = core.load()
    accounts = cfg.get("accounts") or []
    for a in accounts:
        a["skinVer"] = _skin_ver(a.get("skinFile") or "")
    return ok({
        "accounts": accounts,
        "active": core.get_active(cfg),
        "activeName": (core.get_active(cfg) or {}).get("name", ""),
    })


@app.post("/api/accounts")
def api_add_account():
    body = request.get_json(force=True, silent=True) or {}
    r = core.add_account((body.get("name") or "").strip())
    if not r["ok"]:
        return err(r["msg"])
    return ok(r["account"])


@app.put("/api/accounts/<path:name>")
def api_rename_account(name):
    body = request.get_json(force=True, silent=True) or {}
    r = core.rename_account(name, (body.get("name") or "").strip())
    if not r["ok"]:
        return err(r["msg"])
    return ok(r["account"])


@app.delete("/api/accounts/<path:name>")
def api_del_account(name):
    r = core.remove_account(name)
    if not r["ok"]:
        return err(r["msg"])
    return ok(True)


@app.post("/api/accounts/active")
def api_active_account():
    body = request.get_json(force=True, silent=True) or {}
    name = (body.get("name") or "").strip()
    if not core.find_account(name):
        return err(f"用户 {name} 不存在")
    core.update({"activeAccount": name})
    return ok({"activeName": name})


# ---------------- 登录（微软正版 / LittleSkin 第三方） ----------------

@app.post("/api/auth/ms/device")
def api_auth_ms_device():
    """申请微软设备码：用户打开验证网址输入代码。"""
    import auth
    r = auth.ms_device_code()
    if not r.get("ok"):
        return err(r.get("msg", "获取设备码失败"))
    return ok({k: r[k] for k in ("deviceCode", "userCode", "verifyUrl", "interval", "expireIn")})


@app.post("/api/auth/ms/poll")
def api_auth_ms_poll():
    """轮询微软登录结果，成功即写入账户。"""
    import auth
    body = request.get_json(force=True, silent=True) or {}
    code = (body.get("deviceCode") or "").strip()
    if not code:
        return err("缺少 deviceCode")
    r = auth.ms_device_poll(code)
    if r.get("pending"):
        return jsonify({"ok": False, "pending": True, "msg": r.get("msg", "等待确认")})
    if not r.get("ok"):
        return err(r.get("msg", "登录失败"))
    acc = r["account"]
    if not acc.get("name"):
        return err("未取到玩家名")
    auth.add_logged_in(acc)
    return ok(acc)


@app.post("/api/auth/ygg/login")
def api_auth_ygg_login():
    """第三方（Yggdrasil / authlib-injector）皮肤站账号密码登录。

    认证服务器必填，例如 https://littleskin.cn/api/yggdrasil
    可选：注册链接（登录框里给个去注册的入口）、登录方式名称（按钮与标题上显示）。
    """
    import auth
    body = request.get_json(force=True, silent=True) or {}
    user = (body.get("username") or "").strip()
    pwd = (body.get("password") or "")
    server = (body.get("server") or "").strip()
    label = (body.get("label") or "").strip()
    register = (body.get("register") or "").strip()

    if not server:
        return err("请填写认证服务器地址（例如 https://littleskin.cn/api/yggdrasil）")
    if not re.match(r"^https?://[^\s]+$", server):
        return err("认证服务器地址要写成完整网址，以 http:// 或 https:// 开头")
    if not user or not pwd:
        return err("请填写账号（邮箱或用户名）和密码")

    server = server.rstrip("/")
    r = auth.ygg_authenticate(server, user, pwd)
    if not r.get("ok"):
        return err(r.get("msg", "登录失败"))

    acc = r["account"]
    if label:
        acc["serverName"] = label
    if register:
        acc["registerUrl"] = register
    auth.add_logged_in(acc)

    # 记住这次填的内容，下次打开登录框直接带上
    try:
        cfg = core.load()
        cfg["authServer"] = server
        cfg["authServerName"] = label or cfg.get("authServerName") or ""
        cfg["authRegister"] = register or cfg.get("authRegister") or ""
        cfg["authLabel"] = label or cfg.get("authLabel") or ""
        core.save(cfg)
    except Exception:
        pass
    return ok(acc)


# ---------------- Java ----------------

@app.get("/api/java")
def api_java_list():
    lst = core.list_java()
    cfg = core.load()
    bundled = core.scan_bundled_java()
    for b in bundled:
        if all(b.get("path") != x.get("path") for x in lst):
            lst.append(b)
    mc = request.args.get("mc", "")
    req, pick = None, None
    if mc:
        # 只挑选、不触发下载，界面上展示"当前会自动用哪个 Java"
        pick, req = core.select_java(mc, None, cfg, allow_download=False)
    return ok({"java": lst, "current": cfg.get("javaPath", ""),
               "bundled": len(bundled),
               "pick": pick or (core.auto_pick_java(mc) if mc else None),
               "need": core.recommended_major(mc) if mc else 0,
               "req": req})


@app.post("/api/java/scan")
def api_java_scan():
    lst = core.list_java(force=True)
    return ok({"java": lst})


@app.get("/api/java/check")
def api_java_check():
    vid = request.args.get("version", "")
    p = request.args.get("path", "")
    ji = core.resolve_java(p)
    if not ji:
        return err("未检测到 Java")
    chk = core.check_java_for_version(ji, vid)
    req = core.java_requirement(vid) if vid else None
    if req:
        fit = core.java_in_range(ji, req)
        chk["inRange"] = fit
        if not fit:
            chk["level"] = "warn" if chk.get("level") == "ok" else chk.get("level")
            chk["msg"] = (chk.get("msg") or "") + (
                "（该版本要求 Java %s，当前 Java %s）"
                % (game._req_text(req), ji.get("major")))
    return ok({"java": ji, "check": chk, "req": req})


# ---------------- 版本 ----------------

@app.get("/api/versions/installed")
def api_installed():
    return ok(vmod.list_installed())


@app.get("/api/versions/online")
def api_online():
    refresh = request.args.get("refresh") in ("1", "true")
    cat = request.args.get("cat", "all")
    q = request.args.get("q", "").strip()
    try:
        lst = vmod.list_online_versions(force=refresh, cat=cat, query=q)
        counts = vmod.online_counts()
    except Exception as e:  # noqa: BLE001
        return err(f"版本列表获取失败：{e}")
    installed = {v["id"] for v in vmod.list_installed()}
    for v in lst:
        v["installed"] = v["id"] in installed
    return ok({"list": lst, "counts": counts})


@app.get("/api/versions/counts")
def api_version_counts():
    try:
        return ok(vmod.online_counts())
    except Exception as e:  # noqa: BLE001
        return err(str(e))


@app.post("/api/versions/install")
def api_install():
    body = request.get_json(force=True, silent=True) or {}
    vid = (body.get("id") or "").strip()
    if not vid:
        return err("缺少版本 ID")
    with_assets = bool(body.get("assets", True))
    loader = (body.get("loader") or "").strip()
    loader_version = (body.get("loaderVersion") or "").strip()
    isolate = body.get("isolate", None)      # True/False/None(跟随主设置)

    # 版本隔离：下载时就记进版本设置
    if isolate is not None:
        core.set_version_settings(vid, {"isolate": bool(isolate)})
    elif loader:
        # 带加载器时新版本 id 还未知，装完再补
        pass

    def _worker(task):
        try:
            vmod.install_version(vid, task, with_assets)
            final_id = vid
            if loader and loader_version and task.state != core.TaskState.FAILED:
                task.message = f"安装 {loader} {loader_version} …"
                final_id = vmod.install_loader(loader, vid, loader_version, task)
                if isolate is not None:
                    core.set_version_settings(final_id, {"isolate": bool(isolate)})
            task.target = final_id
        except Exception as e:  # noqa: BLE001
            task.state = core.TaskState.FAILED
            task.error = str(e)

    title = f"安装 {vid}" + (f" + {loader} {loader_version}" if loader else "")
    task = core.tasks.create("install", title, vid)
    core.tasks.start(task, _worker)
    return ok(task.to_dict())


# ---------------- 模组加载器 ----------------

@app.get("/api/loaders")
def api_loaders():
    mc = request.args.get("mc", "").strip()
    if not mc:
        return err("缺少 MC 版本")
    only = request.args.get("only", "").strip()
    try:
        return ok(vmod.list_loaders(mc, only))
    except Exception as e:  # noqa: BLE001
        return err(f"加载器列表获取失败：{e}")


@app.post("/api/versions/<path:vid>/loader")
def api_install_loader(vid):
    body = request.get_json(force=True, silent=True) or {}
    loader = (body.get("loader") or "").strip()
    loader_version = (body.get("loaderVersion") or "").strip()
    if not loader or not loader_version:
        return err("缺少加载器信息")

    def _worker(task):
        try:
            new_id = vmod.install_loader(loader, vid, loader_version, task)
            task.target = new_id
            task.title = f"安装 {loader} {loader_version}"
        except Exception as e:  # noqa: BLE001
            task.state = core.TaskState.FAILED
            task.error = str(e)

    task = core.tasks.create("loader", f"安装 {loader} {loader_version}", vid)
    core.tasks.start(task, _worker)
    return ok(task.to_dict())


# ---------------- 服务端下载 ----------------

@app.post("/api/versions/<path:vid>/server")
def api_install_server(vid):
    def _worker(task):
        try:
            d = vmod.install_server(vid, task)
            task.message = "服务端已就绪：" + d
        except Exception as e:  # noqa: BLE001
            task.state = core.TaskState.FAILED
            task.error = str(e)

    task = core.tasks.create("server", f"下载 {vid} 服务端", vid)
    core.tasks.start(task, _worker)
    return ok(task.to_dict())


# ---------------- 版本独立设置 ----------------

@app.get("/api/versions/<path:vid>/settings")
def api_get_version_settings(vid):
    st = core.version_settings(vid)
    st["isolateInfo"] = core.resolve_isolate(vid)
    st["gameDirEff"] = core.effective_game_dir(vid)
    st["modCount"] = count_dir_mods(st["gameDirEff"])
    return ok(st)


def count_dir_mods(game_dir: str) -> int:
    """数一下游戏目录里的模组文件数量（用于界面提示）。"""
    d = os.path.join(game_dir or "", "mods")
    try:
        if not os.path.isdir(d):
            return 0
        return len([f for f in os.listdir(d)
                    if f.lower().endswith((".jar", ".zip", ".litemod"))])
    except Exception:  # noqa: BLE001
        return 0


@app.put("/api/versions/<path:vid>/settings")
def api_set_version_settings(vid):
    body = request.get_json(force=True, silent=True) or {}
    patch = body.get("settings") or body
    try:
        return ok(core.set_version_settings(vid, patch))
    except Exception as e:  # noqa: BLE001
        return err(str(e))


@app.delete("/api/versions/<path:vid>/settings")
def api_clear_version_settings(vid):
    return ok(core.clear_version_settings(vid))


@app.delete("/api/versions/<path:vid>")
def api_delete_version(vid):
    if _busy_version(vid):
        return err("该版本正在安装中，无法删除")
    vmod.delete_version(vid)
    return ok(True)


def _busy_version(vid: str) -> bool:
    for t in core.tasks.all():
        if t["target"] == vid and t["state"] in ("pending", "running"):
            return True
    return False


@app.get("/api/versions/<path:vid>/status")
def api_version_status(vid):
    st = game.check_ready(vid)
    return ok(st)


@app.post("/api/versions/refresh")
def api_refresh_manifest():
    try:
        vmod.fetch_manifest(force=True)
        return ok(True)
    except Exception as e:  # noqa: BLE001
        return err(str(e))


# ---------------- 资源平台（Mod / 资源包 / 整合包） ----------------

@app.get("/api/resources/search")
def api_resource_search():
    q = request.args.get("q", "").strip()   # 允许为空：空关键词 = 浏览热门资源
    kind = request.args.get("kind", "mod")
    src = request.args.get("source", "")
    mc = request.args.get("mc", "")
    loader = request.args.get("loader", "")
    sort = request.args.get("sort", "downloads")
    order = request.args.get("order", "desc")
    try:
        # 没有关键词 = 浏览全部资源，多给一些条数
        lim = 60 if not q else 24
        r = mods.search(q, kind, src, mc, loader, sort=sort, order=order, limit=lim)
    except Exception as e:  # noqa: BLE001
        return err(f"搜索失败：{e}")
    before = len(r.get("results") or [])
    r["results"] = mods.filter_cheats(r.get("results") or [])
    r["blocked"] = before - len(r["results"])
    return ok(r)


@app.get("/api/resources/versions")
def api_resource_versions():
    pid = request.args.get("id", "").strip()
    src = request.args.get("source", "modrinth")
    mc = request.args.get("mc", "")
    loader = request.args.get("loader", "")
    if not pid:
        return err("缺少项目 ID")
    try:
        return ok(mods.project_versions(src, pid, mc, loader))
    except Exception as e:  # noqa: BLE001
        return err(f"版本列表获取失败：{e}")


@app.get("/api/resources/targets")
def api_resource_targets():
    """可安装目标：已安装的版本，附 MC 版本、加载器、是否隔离、落地目录。"""
    cfg = core.load()
    out = []
    for v in vmod.list_installed():
        try:
            info = mods.target_info(v["id"], cfg)
        except Exception:  # noqa: BLE001
            info = {"id": v["id"], "mc": v["id"], "loader": "", "isolate": False, "dir": ""}
        info["type"] = v.get("type", "")
        info["hasJar"] = bool(v.get("hasJar"))
        out.append(info)
    return ok({
        "targets": out,
        "current": (cfg.get("lastVersion") or (out[0]["id"] if out else "")),
        "isolateGlobal": bool(cfg.get("isolateVersion", False)),
    })


@app.post("/api/resources/compat")
def api_resource_compat():
    """
    安装前的兼容性检查。
    入参：{version, kind, mc:[...], loaders:[...], name, fileName}
    """
    body = request.get_json(force=True, silent=True) or {}
    vid = (body.get("version") or "").strip()
    kind = (body.get("kind") or "mod").strip()
    if not vid:
        return err("请先选择要安装到的游戏版本")
    meta = {
        "mc": body.get("mc") or [],
        "loaders": body.get("loaders") or [],
        "name": body.get("name") or "",
        "fileName": body.get("fileName") or "",
    }
    try:
        r = mods.check_compat(kind, vid, meta)
    except Exception as e:  # noqa: BLE001
        return err(f"兼容性检查失败：{e}")
    # 目标目录（给用户确认装到哪）
    try:
        r["installDir"] = mods.install_dir(kind, vid)
    except Exception:  # noqa: BLE001
        r["installDir"] = ""
    return ok(r)


@app.post("/api/resources/install")
def api_resource_install():
    body = request.get_json(force=True, silent=True) or {}
    vid = (body.get("version") or "").strip()      # 目标版本（含加载器）
    kind = (body.get("kind") or "mod").strip()
    url = (body.get("url") or "").strip()
    name = (body.get("fileName") or body.get("name") or "").strip()
    force = bool(body.get("force"))                # 用户已确认不兼容仍要下载
    if not vid:
        return err("请先选择要安装到的游戏版本")
    if not url:
        return err("缺少下载地址")

    # 外挂 / 作弊内容直接拒绝
    cheat = mods.check_cheat(body.get("name") or "", "", name)
    if cheat.get("blocked"):
        return err(cheat.get("reason") or "拒绝下载外挂类内容", code=403)

    # 兜底：未确认过的不兼容资源拒绝静默安装，交由前端弹窗二次确认
    meta = {
        "mc": body.get("mc") or [],
        "loaders": body.get("loaders") or [],
        "name": body.get("name") or "",
        "fileName": name,
    }
    if not force and (meta["mc"] or meta["loaders"]):
        try:
            c = mods.check_compat(kind, vid, meta)
            if c.get("level") == "bad":
                return err("内容不兼容，需要确认后才会下载", code=409, compat=c)
        except Exception:  # noqa: BLE001
            pass

    if kind == "modpack":
        def _worker(task):
            try:
                r = mods.install_modpack(url, vid, task)
                task.message = f"整合包安装完成，共 {r['count']} 个文件"
            except Exception as e:  # noqa: BLE001
                task.state = core.TaskState.FAILED
                task.error = str(e)

        task = core.tasks.create("modpack", f"安装整合包到 {vid}", vid)
        core.tasks.start(task, _worker)
        return ok(task.to_dict())

    try:
        r = mods.install_file(kind, vid, url, name)
        r["forced"] = force
        return ok(r)
    except Exception as e:  # noqa: BLE001
        return err(f"安装失败：{e}")


# ---------------- 登录（离线 / 自定义登录源） ----------------

@app.post("/api/auth/login")
def api_auth_login():
    body = request.get_json(force=True, silent=True) or {}
    server = (body.get("server") or "").strip()
    user = (body.get("username") or "").strip()
    pwd = body.get("password") or ""
    if not server:
        return err("请先填写登录源地址，例如 https://littleskin.cn/api/yggdrasil")
    if not user or not pwd:
        return err("请填写邮箱（或用户名）与密码")
    r = core.ygg_authenticate(server, user, pwd)
    if not r.get("ok"):
        return err(r.get("msg", "登录失败"))
    core.add_ygg_account(r["name"], r["uuid"], r["accessToken"],
                         r.get("clientToken", ""), server,
                         (body.get("serverName") or server))
    return ok({"name": r["name"], "uuid": r["uuid"], "profiles": r.get("profiles", [])})


@app.post("/api/auth/refresh")
def api_auth_refresh():
    body = request.get_json(force=True, silent=True) or {}
    name = (body.get("name") or "").strip()
    cfg = core.load()
    acc = core.find_account(name, cfg)
    if not acc or acc.get("type") != "yggdrasil":
        return err("该账户不是外置登录账户")
    r = core.ygg_refresh(acc.get("server", ""), acc.get("accessToken", ""),
                         acc.get("clientToken", ""),
                         selected_profile={"id": acc.get("uuid", ""),
                                           "name": acc.get("name", "")})
    if not r.get("ok"):
        return err(r.get("msg", "刷新失败"))
    core.add_ygg_account(r.get("name") or acc["name"], r.get("uuid") or acc["uuid"],
                         r["accessToken"], r.get("clientToken", ""),
                         acc.get("server", ""), acc.get("serverName", ""))
    return ok({"name": r.get("name") or acc["name"]})


@app.post("/api/auth/logout")
def api_auth_logout():
    body = request.get_json(force=True, silent=True) or {}
    name = (body.get("name") or "").strip()
    cfg = core.load()
    acc = core.find_account(name, cfg)
    if acc and acc.get("type") == "yggdrasil":
        try:
            requests.post(core.ygg_url(acc.get("server", ""), "authserver/invalidate"),
                          json={"accessToken": acc.get("accessToken"),
                                "clientToken": acc.get("clientToken")},
                          timeout=(6, 12))
        except Exception:
            pass
    return ok(core.remove_account(name))


# ---------------- 自检与自动补齐 ----------------

@app.get("/api/selfcheck")
def api_selfcheck():
    st = selfcheck_state()
    return ok(st)


@app.post("/api/selfcheck/run")
def api_selfcheck_run():
    body = request.get_json(force=True, silent=True) or {}
    auto = body.get("repair", True) is not False
    if not start_selfcheck_async(auto_repair=bool(auto)):
        return err("体检正在运行中，请稍候")
    return ok({"started": True})


@app.post("/api/crash/analyze")
def api_crash_analyze():
    body = request.get_json(force=True, silent=True) or {}
    text = body.get("text") or ""
    return ok(game.analyze_crash(text))


@app.post("/api/cleanup")
def api_cleanup():
    """清理日志 / 下载残留 / 崩溃报告，释放磁盘空间。"""
    body = request.get_json(force=True, silent=True) or {}
    targets = body.get("targets") or ["logs"]
    cfg = core.load()
    removed = 0
    freed = 0
    details: List[str] = []

    def _clear(d: str, label: str):
        nonlocal removed, freed
        if not os.path.isdir(d):
            return
        for name in os.listdir(d):
            p = os.path.join(d, name)
            try:
                if os.path.isfile(p):
                    sz = os.path.getsize(p)
                    os.remove(p)
                    removed += 1
                    freed += sz
                elif os.path.isdir(p):
                    sz = _dir_size(p)
                    shutil.rmtree(p, ignore_errors=True)
                    removed += 1
                    freed += sz
            except Exception:  # noqa: BLE001
                pass
        details.append(f"{label}：{d}")

    def _dir_size(d: str) -> int:
        total = 0
        for dp, _dn, fn in os.walk(d):
            for f in fn:
                try:
                    total += os.path.getsize(os.path.join(dp, f))
                except Exception:  # noqa: BLE001
                    pass
        return total

    if "logs" in targets:
        _clear(core.LOGS_DIR, "启动器日志")
    if "crash" in targets:
        _clear(os.path.join(core.game_dir(cfg), "crash-reports"), "崩溃报告")
    if "temp" in targets:
        for root in (core.libraries_dir(cfg), core.versions_dir(cfg),
                     core.assets_dir(cfg), core.game_dir(cfg)):
            if not os.path.isdir(root):
                continue
            for dp, _dn, fn in os.walk(root):
                for f in fn:
                    if f.endswith(".cbtmp") or f.endswith(".part"):
                        try:
                            sz = os.path.getsize(os.path.join(dp, f))
                            os.remove(os.path.join(dp, f))
                            removed += 1
                            freed += sz
                        except Exception:  # noqa: BLE001
                            pass
    if "cache" in targets:
        # 删除 0 字节的库文件（不完整下载），之后会自动重新补齐
        for root in (core.libraries_dir(cfg), core.assets_dir(cfg)):
            if not os.path.isdir(root):
                continue
            for dp, _dn, fn in os.walk(root):
                for f in fn:
                    p = os.path.join(dp, f)
                    try:
                        if os.path.isfile(p) and os.path.getsize(p) == 0:
                            os.remove(p)
                            removed += 1
                    except Exception:  # noqa: BLE001
                        pass

    _log_cleanup("清理：" + ",".join(targets) + f" 释放 {freed / 1024 / 1024:.1f} MB")
    return ok({"removed": removed, "freed": freed,
               "freedText": f"{freed / 1024 / 1024:.1f} MB", "details": details})


def _log_cleanup(msg: str):
    try:
        os.makedirs(core.LOGS_DIR, exist_ok=True)
        with open(os.path.join(core.LOGS_DIR, "cleanup.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg + "\n")
    except Exception:
        pass


# ==================================================================
# 更新检查（完全非强制，拿不到就当没有）
# ==================================================================

_update_lock = threading.Lock()
_update_cache: Dict[str, Any] = {
    "checkedAt": 0.0,
    "hasUpdate": False,
    "remote": None,
    "error": None,
}


def _vkey(v: str) -> tuple:
    """版本号 → 可比较元组。末尾字母后缀当补丁号：a=1、b=2…，无后缀为 0。
    这样 1.3.2a > 1.3.2，紧急补丁能触发更新。"""
    s = str(v or "0").strip().lower()
    tail = ""
    i = len(s) - 1
    while i >= 0 and "a" <= s[i] <= "z":
        tail = s[i] + tail
        i -= 1
    nums = []
    for part in s[: i + 1].split("."):
        num = ""
        for ch in part:
            if ch.isdigit():
                num += ch
            else:
                break
        nums.append(int(num) if num else 0)
    while len(nums) < 3:
        nums.append(0)
    patch = sum(ord(c) - 96 for c in tail)  # a=1, b=2 …
    return tuple(nums[:4]) + (patch,)


def fetch_update(force: bool = False) -> Dict[str, Any]:
    """
    尝试从远端拿更新信息。任何异常都吞掉——
    启动器不依赖服务器运行，拿不到就是没更新。
    """
    with _update_lock:
        now = time.time()
        if not force and _update_cache.get("checkedAt") and now - _update_cache["checkedAt"] < 600:
            return dict(_update_cache)

        cfg = core.load()
        url = (cfg.get("updateUrl") or "").strip()
        result: Dict[str, Any] = {
            "checked": False,
            "hasUpdate": False,
            "current": core.APP_VERSION,
            "latest": core.APP_VERSION,
            "notes": "",
            "url": "",
            "fileCount": 0,
            "force": False,
            "error": None,
            "checkedAt": now,
        }

        if not cfg.get("updateCheck", True):
            result["error"] = "已关闭更新检查"
            _update_cache.update(result)
            return dict(result)
        if cfg.get("offlineMode"):
            result["error"] = "已关闭与外界连接"
            _update_cache.update(result)
            return dict(result)
        if not url:
            result["error"] = "未配置更新地址"
            _update_cache.update(result)
            return dict(result)

        try:
            s = requests.Session()
            s.headers.update({"User-Agent": "CuibingLauncher/" + core.APP_VERSION,
                              "Connection": "close"})
            r = s.get(url, timeout=8)
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, dict):
                raise ValueError("bad payload")

            latest = str(data.get("version") or core.APP_VERSION)
            files = data.get("files") or {}
            if not isinstance(files, dict):
                files = {}
            force = bool(data.get("force"))
            # 条件强制：清单可用 forceIfCurrent 指定「仅当前版本命中这些版本时才强制」。
            # 例：1.3.3a 只对当前是 1.3.3 的启动器强制，1.3.2a 及更早不强制、可不更新。
            # 没有该字段时保持旧行为（纯 force 全局强制），兼容老更新清单。
            force_if = data.get("forceIfCurrent")
            conditional = force_if is not None
            if conditional:
                if isinstance(force_if, str):
                    force_if = [force_if]
                if isinstance(force_if, (list, tuple)):
                    force = str(core.APP_VERSION) in [str(x) for x in force_if]
            newer = _vkey(latest) > _vkey(core.APP_VERSION)
            if conditional and not newer:
                # 条件清单：当前版本已 >= 目标版本，别因为 files 非空反复提示更新。
                has_update = False
            else:
                # 强制补丁只在版本确实更新时触发；已是该版本的用户不被反复强制。
                has_update = newer if force else (newer or bool(files))

            result.update({
                "checked": True,
                "hasUpdate": has_update,
                "latest": latest,
                "notes": str(data.get("notes") or ""),
                "url": str(data.get("url") or ""),
                "fileCount": len(files),
                "force": force,
                "error": None,
            })
            _update_cache.update(result)
            _update_cache["remote"] = data
            try:
                core.update({"lastUpdate": {"latest": latest, "at": now}})
            except Exception:
                pass
            return dict(result)
        except Exception as exc:  # noqa: BLE001
            result["error"] = str(exc)[:120]
            _update_cache.update(result)
            return dict(result)


@app.get("/api/update/check")
def api_update_check():
    force = request.args.get("force") in ("1", "true", "yes")
    return ok(fetch_update(force))


# 更新日志（新版本发版时往列表头部追加一条）
CHANGELOG: List[Dict[str, Any]] = [
    {
        "version": "1.3.3a",
        "date": "2026-12-22",
        "title": "联机开房修复（紧急补丁）",
        "items": [
            "修复选存档开房却启动英文原版 1.21.4 的问题：版本优先按存档所属目录 / 当前选中版本识别，不再误取已安装列表第一个",
            "联机页新增「结束房间进程」按钮，可手动关闭 KCL 拉起的陶瓦房间进程（不影响别人开的房间）",
            "本次仅对当前版本为 1.3.3 的启动器强制更新；更早版本不强制、可不更新",
        ],
    },
    {
        "version": "1.3.3",
        "date": "2026-12-20",
        "title": "联机直连陶瓦 + 版本模组管理",
        "items": [
            "新增「联机」页：直连陶瓦官方核心，可自动安装核心、开房 / 输入房间码加入，支持自动启动游戏并直接进入存档或连入服务器",
            "每个版本卡新增「模组管理」：列出模组图标和真实名称，支持启用、禁用、删除以及从本地文件安装模组",
            "修复弹窗图层：底部提示条和普通弹窗不再被窗口边缘或引导浮层挡住；首页头像改成圆角方形",
            "保留 1.3.2a 的启动失败进度条修复与内存推荐调整；本次为非强制更新",
        ],
    },
    {
        "version": "1.3.2a",
        "date": "2026-12-20",
        "title": "紧急修复：启动失败不再假装在进入游戏",
        "items": [
            "修复：账号令牌失效、文件缺失等启动失败时，进度条不再继续走到「正在进入游戏…」误导你——现在会立刻停下并显示真正的错误原因",
            "内存自动分配调高：原来 16G 内存只给游戏 4G，偏保守容易卡；现在按约物理内存一半推荐（16G→8G、32G→16G），并加了地板保护——开个浏览器不再把游戏内存砍半，只有系统真的快满（占用 90%+）才让步。上限同步提到 32G",
            "这是一次强制更新：检测到后会自动下载并应用，重启启动器即可生效；更新前照旧自动备份，失败自动回滚",
        ],
    },
    {
        "version": "1.3.2",
        "date": "2026-12-06",
        "title": "界面焕新：向 PCL 风格看齐",
        "items": [
            "整个界面向 PCL 风格靠拢：侧边栏改成宽栏文字菜单，点哪个页面哪个高亮成胶囊，窗口太窄时自动收成图标栏",
            "主页：启动游戏按钮变成大胶囊，头像改成圆形",
            "版本页：已安装 / 下载版本 / 下载任务的切换改成 PCL 式分段选择器；已安装版本改成一行一个，信息在左、按钮在右，选中的版本蓝色描边",
            "资源中心：模组 / 资源包 / 光影 / 整合包的分类也改成同款分段选择器；资源结果一行一个，安装按钮固定在右侧，找起来不用再来回扫",
            "设置页：从双列卡片改成单列从上往下读，设置项名字看得更清楚",
            "版本列表支持自定义图标：在版本文件夹里放一张 icon.png（jpg / gif / webp 也行），该版本就会显示这张图，和 PCL 一样；没放的话继续显示草方块",
            "主页改版：原来的内容缩到左边 2/5，右边新增「Minecraft 更新公告板」——自动从中文 Minecraft Wiki 拉取最新的正式版更新和 wiki 最近更改，每 10 分钟刷新，也能手动刷新；点条目直达 wiki 原文",
            "公告板按 PCL CE 风格重做：分段标签切换「版本更新 / wiki 动态」，紧凑卡片列表带草方块图标和编辑摘要，一眼看清更新内容",
            "新增自动更新：设置里开启后，启动时发现新版会自动下载并应用（沿用更新前的自动备份与失败回滚），完成后提示重启生效；同一版本不会重复更新",
            "其余功能不变，只是界面更好看了",
        ],
    },
    {
        "version": "1.3.1",
        "date": "2026-11-15",
        "title": "「找服务器」暂时下线",
        "items": [
            "「找服务器」栏暂时下线：侧边栏入口还在，点开就是这段说明",
            "因外部原因论坛网站关闭，导致该功能暂时无法使用",
            "PS：是某个开发者手滑将网站删了",
        ],
    },
    {
        "version": "1.3.0",
        "date": "2026-11-14",
        "title": "存档管理上线，下载不再怕网络劫持",
        "items": [
            "地图页新增存档管理（参考 PCL CE）：存档卡片列表显示图标、版本、上次游玩时间、"
            "真实占用大小、硬核/作弊标记",
            "每个存档可以一键备份（打包 zip 到 _存档备份）、打开所在文件夹、"
            "改名（改 level.dat，游戏内同样生效，改前留备份并解析校验）、删除（弹确认，"
            "且只允许删游戏目录 saves 里的有效存档）",
            "修好开着加速器（Steamcommunity302 / Watt Toolkit 一类）时 Java 自动安装失败的问题："
            "Mojang 运行时清单优先走 bmclapi 镜像，Adoptium 兜底改用清华镜像直链，"
            "不再依赖会被劫持证书的 github.com 和 piston-meta.mojang.com；"
            "安装失败时保留具体原因，不再只显示「自动补齐 Java 失败」",
            "修好外置登录多角色账号报「访问令牌未绑定角色，请在刷新时指定角色」："
            "刷新令牌时自动带上已选角色，角色重建或改名后 UUID 会跟着更新",
            "皮肤站的报错改为给出能照着做的指引（例如先到皮肤站创建角色再登录），不再只甩英文原文",
            "使用说明补充与 PCL 共用同一个 .minecraft 的步骤与注意事项",
        ],
    },
    {
        "version": "1.2.3",
        "date": "2026-10-30",
        "title": "游戏目录跟着启动器走，版本库也补全了",
        "items": [
            "游戏文件改放在启动器旁边的 .minecraft：启动器在桌面，游戏文件就在「桌面\\.minecraft」，"
            "整个文件夹拷到 U 盘带走也能直接玩，不用再到 AppData 里翻",
            "新增「搬迁旧文件」：先列出老目录里能搬什么、一共多大，确认后逐个搬到新目录；"
            "同名文件一律跳过、绝不覆盖，每个目录确认搬完整了才会从老目录删掉，中途出错的那一项原样留着",
            "没手动指定过游戏目录的老用户会自动切到新位置；自己在设置里选过目录的，永远以你选的为准",
            "启动器装在 Program Files 这类只读位置时，自动退回原来的 %APPDATA%\\.minecraft，"
            "不会因为建不出目录而崩溃",
            "游戏目录仍叫 .minecraft：目录名是 .minecraft 时，启动会把 appdata 指到它的上一层"
            "（也就是启动器所在文件夹），认 %appdata%\\.minecraft 的老版本与 Mod 才能继续找到东西",
            "「愚人节」页签不再是空的：以前 2026 年的 26w14a 被年份规则挡在门外，这个页签一个都列不出来；"
            "现在按 Mojang 每年发布的玩笑版本逐个认，1.RV-Pre1、15w14a、24w14potato、25w14craftmine 等 9 个都在里面",
            "快照从几乎看不到变成 470 个：13w（1.6 时代）起的快照都能选了，以前只认新格式那一种命名",
            "新增「远古」页签：1.13 之前的 Alpha / Beta 共 61 个版本，最早能选到 2009 年的 rd-132211",
            "老版本装完不再是没贴图没声音：1.6 及更早的版本资源是按文件名放的，安装时会展开成游戏能认的目录",
            "修好了 Java 版本推荐：以前 rd-132211、15w14a 这类会被误判成需要最新的 Java，"
            "现在按版本正确推荐，老版本会正确用上 Java 8",
            "下载界面整个重做了：点「下载安装」不再是弹一个小窗，而是进到一个专门的界面——"
            "顶部是版本号和草方块图标；加载器一行一个，直接写着「可以添加」还是「该版本暂不可用」；"
            "点一下就展开版本列表，每项标着稳定 / 测试版，选好再点「开始下载」",
            "加载器有了各自的图标：原版是草方块、Forge 是铁砧、NeoForge 是狐狸、Fabric 是布料、"
            "Quilt 是方格布，不再是干巴巴的一行字",
        ],
    },
    {
        "version": "1.2.2",
        "date": "2026-10-27",
        "title": "更新后告诉你这次改了什么",
        "items": [
            "修复精简版第一次启动就装不上依赖库：便携版 Python 缺少 distutils，给 pip 打底的脚本一跑就崩，"
            "依赖库一个都装不上，第一次打开直接报「No module named 'requests'」就退出了；"
            "现在改成直接下载 pip 的 wheel 解压安装，装不上会自动换镜像重试并把原因写进日志，"
            "实在装不上会明确提示检查网络，不再默默启动然后崩溃",
            "完整版第一次真正内置了运行环境（以前打出来的其实还是精简版，一样要联网补齐）",
            "新增「本次更新」提示：软件升级后第一次打开会自动弹出一个窗口，列出这一版具体改了哪些东西，"
            "看完点「知道了」就关掉了，之后再打开不会再出现，平时用起来也不会被打扰",
            "更新说明改成跟着版本号走：每个版本的改动都挂在自己的版本号下面，"
            "不会再出现版本号和说明对不上的情况，装了新版打开就能看到这一版改了什么",
            "网站服务端瘦身：把一个 2165 行的大文件按功能拆成几个小模块，"
            "拆之前和拆之后逐个接口比对过，行为完全一致",
            "补了自动化检查：点赞数不会算成负数、别人的建议不会被不相干的人看到、"
            "服务器联系方式只有加入后才可见这类容易出错的地方，以后每次改动都会自动验一遍",
            "安装包改到 Releases 页面下载，仓库不再塞二进制文件（这一下瘦了约 11 MB）",
        ],
    },
    {
        "version": "1.2.1",
        "date": "2026-10-26",
        "title": "修复「启动不带模组」",
        "items": [
            "修复从 PCL / HMCL 迁过来的版本启动时读不到自己的模组：这类版本的 mod、存档、配置都放在 "
            "versions/<版本名>/ 下面，而启动器默认用主目录，导致游戏里一个模组都没有",
            "版本隔离改为自动识别：没手动设置过隔离的版本，只要它的版本目录里已经有 mod / 存档 / 配置，"
            "就自动按隔离处理，读回它自己的模组（手动设置过则永远听你的）",
            "启动前新增检查：模组目录里有东西、但版本本身没有 Forge / Fabric / NeoForge 加载器时，"
            "直接提示「这些模组不会生效，请安装对应加载器」，不再让人对着空模组列表发呆",
            "启动日志新增版本隔离判定原因与模组数量；界面启动信息里也显示本次实际读取了多少个模组",
            "版本设置弹窗会说明当前隔离是怎么判定的（自动识别 / 手动设置 / 跟随主设置）以及该目录下有多少模组",
            "新增「启动源码.bat」：本机没有 Python 时自动准备便携环境、装依赖并启动，方便直接拿源码改",
        ],
    },
    {
        "version": "1.2.0",
        "date": "2026-10-25",
        "title": "实时内存优化",
        "items": [
            "内存改成「实时自动」：每次点启动的那一刻，按机器此刻真正可用的内存重新计算，"
            "并给系统留出 1~4 GB 不可占用的余量，后台程序多的时候会自动少给，不再把系统挤爆",
            "新增「一键内存优化」：主页启动条和设置页各有一个按钮，按当前可用内存算出最优值直接写入，"
            "并弹出说明（总量 / 此刻可用 / 占用率 / 系统预留 / 为什么是这个值）",
            "设置页新增「实时状态」：显示物理内存、此刻可用、占用率与建议值，每 15 秒自动刷新，也能手动刷新",
            "启动日志新增内存状态行：启动前可用多少、占用百分之多少、这次实际分配多少，排障更直观",
            "内存值按档位收拢（2G 以下 256 MB 一档，8G 以下 512 MB 一档，再多 1G 一档），不再出现奇怪的数字",
            "使用指南「Java 与内存」补充实时分配、一键优化、以及「为什么我设的值没生效」三条说明",
        ],
    },
    {
        "version": "1.1.1",
        "date": "2026-10-25",
        "title": "启动链路重构（借鉴 PCL）",
        "items": [
            "重写 Java 选择：不再给每个版本定死一个推荐版本，而是算出「版本区间」，"
            "按区间挑选、挑不到就自动下载（架构参考 PCL 的 ModJava / ModLaunch）",
            "Java 需求会综合 MC 版本、版本 JSON 里 Mojang 声明的要求，"
            "以及 Forge / NeoForge / Fabric / OptiFine / LiteLoader 的上下限约束",
            "新增 Mojang 官方 Java 运行时下载源（与 PCL 同源，带国内镜像），"
            "并移除两个实测返回 404 的失效镜像地址",
            "启动改用 java.exe 而不是 javaw.exe，日志与崩溃分析恢复可用",
            "JVM 参数去重：重复的 -Xmx / -cp / -Dfile.encoding 等会被正确覆盖而不是让 JVM 报错",
            "按 Java 版本自动选择 GC（Java 21+ 分代 ZGC，15~20 ZGC，其余 G1GC）",
            "编码参数按 Java 版本切换（Java 18+ 用 -Dfile.encoding=COMPAT，19 前后 stdout 属性名不同）",
            "启动前预检查：游戏路径含 ! 或 ; 直接拦下（会破坏 classpath）",
            "natives 路径非 ASCII 或过长时自动换到纯 ASCII 目录，中文/超长路径不再卡启动",
            "启动时把 Java 的 bin 加入 PATH，并正确设置 appdata，老版本与 Mod 更容易找到东西",
            "缺失少量文件时先自动补齐再启动（PCL 的「补全文件」步骤），而不是直接拒绝",
            "启动日志新增基础参数 / 登录参数区块，并等待游戏窗口出现来判定是否崩溃",
            "侧栏新增「找服务器」：连上脆冰网站就能按关键词 / 类型 / MC 版本 / mod 筛服务器，一键申请加入",
            "开发空间可以选择发到你加入的私人空间，还能勾选「同时发到开发空间」",
            "Java 补齐升级为「补齐全部」：一次装好 MC 1.13 ~ 26.1+ 需要的 Java 8 / 17 / 21 / 25",
            "使用指南新增「找服务器 / 开发空间 / Java 组件与自定义参数」三组，每组都带分步演示",
            "新增「压缩启动器.exe」精简版：本体很小，首次运行自动补全运行环境并自我增长",
            "清理代码中注释里残留的默认管理员口令",
        ],
    },
    {
        "version": "1.1.0",
        "date": "2026-10-25",
        "title": "正式发布启动器",
        "items": [
            "KCL 启动器正式发布（v1.1.0）",
            "移除界面不透明度功能（用处不大且存在显示问题）",
            "新增「开发」页：连接脆冰网站的开发空间，可以看动态、点赞、评论、发帖",
            "开发者头像更新：shiyixianjunawa 真实头像上墙",
            "设置新增「关闭与外界连接」：关闭后启动器照常使用，但不访问网站端数据（KCL 服务器不连接，其余资源下载不受影响）",
            "脆冰网站服务端：管理员后台 + 社区 / 合作 / 建议 / 资源（KCL玩家开发）/ MC 服务器宣传 / 开发空间",
            "管理员口令哈希存储，登录后同一设备 1 天内免重输",
        ],
    },
    {
        "version": "1.0.2",
        "date": "2026-10-24",
        "title": "指南「我要试试」分段演示",
        "items": [
            "每个指南分类后面都有自己的「我要试试」，点它只演示这一部分",
            "顶部按钮是「我要试试（全部）」，按指南顺序从头到尾走一遍",
            "引导气泡上会显示当前属于哪一个部分，以及第几步 / 共几步",
            "第一次打开指南页会弹出提示，告诉你点「我要试试」可以跟着走",
            "演示完会自动回到指南页，中途退出也会回去",
            "修复：头像不跟随皮肤变化（现在读真实皮肤画脸，换皮肤立刻更新）",
            "修复：版本清单某个镜像挂掉时整个列表拿不到（改为多源自动回退）",
            "修复：任务栏图标显示成 Python 图标（现在统一为脆冰图标）",
            "修复：确认/输入弹窗改为内置主题化弹窗，不再弹系统原生框",
            "修复：点「启动游戏」报错 TypeError（后端参数冲突）",
            "修复：外置登录账户启动时后端变量未定义导致启动失败",
        ],
    },
    {
        "version": "1.0",
        "date": "2026-10-24",
        "title": "KCL 首个正式版",
        "items": [
            "品牌升级为 KCL 启动器（KC studio 制作），换上脆冰图标与开场动画",
            "EXE 内置 Python 运行环境：双击即用，不依赖系统 Python，也不需要联网",
            "修复无边框窗口不能拖动、不能拉伸的问题（顶栏拖动 + 四边四角拉伸）",
            "资源中心：不输关键词也能浏览全部资源，可按下载量 / 更新时间 / 支持版本排序",
            "新增正版登录（微软设备码）与 LittleSkin 第三方登录",
            "存档地图：SeedMap、结构查询、史莱姆区块、实时地图与标点规划",
            "Java 自动补齐与自动选择，可自定义启动参数",
            "外挂 / 作弊类模组与数据包自动拦截",
            "皮肤：LittleSkin 公开皮肤库 + 正版玩家皮肤（手动刷新，不轮询）",
            "检查更新与更新日志：只有你点按钮才联网，绝不强制更新",
        ],
    },
]


@app.get("/api/changelog")
def api_changelog():
    return ok({"current": core.APP_VERSION, "logs": CHANGELOG})


@app.post("/api/changelog/seen")
def api_changelog_seen():
    """记录「这个版本的更新说明已经看过了」，下次启动不再自动弹出。

    存在配置里而不是浏览器 localStorage：pywebview 每次用的本地端口可能变化，
    localStorage 会跟着失效，导致同一次更新反复弹窗。
    """
    body = request.get_json(force=True, silent=True) or {}
    ver = str(body.get("version") or "").strip() or core.APP_VERSION
    cfg = core.update({"changelogSeenVersion": ver})
    return ok({"seen": cfg.get("changelogSeenVersion", "")})


@app.get("/api/update/info")
def api_update_info():
    cfg = core.load()
    return ok({"current": core.APP_VERSION,
               "updateUrl": cfg.get("updateUrl", ""),
               "updateCheck": cfg.get("updateCheck", True),
               "autoUpdate": bool(cfg.get("autoUpdate")),
               "lastAutoUpdate": cfg.get("lastAutoUpdate", {}),
               "lastUpdate": cfg.get("lastUpdate", {}),
               "cache": {k: v for k, v in _update_cache.items() if k != "remote"}})


def _apply_update_files(remote: Dict[str, Any]) -> Dict[str, Any]:
    """
    把远端 files 映射里的文件逐个下载覆盖到 CL 目录。
    覆盖前先备份到 _备份/<时间戳>/，失败自动回滚。
    成功返回结果 dict，失败抛异常（由调用方决定怎么呈现）。
    """
    files = remote.get("files") or {}
    if not isinstance(files, dict) or not files:
        raise ValueError("更新包里没有可更新的文件")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_root = os.path.join(ROOT, "_备份", stamp)
    written: List[str] = []
    try:
        for rel, src in files.items():
            rel = str(rel).replace("\\", "/").lstrip("/")
            if rel.startswith("..") or "/../" in rel:
                continue
            dst = os.path.join(ROOT, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.isfile(dst):
                b = os.path.join(backup_root, rel)
                os.makedirs(os.path.dirname(b), exist_ok=True)
                shutil.copy2(dst, b)
            s = requests.Session()
            s.headers.update({"Connection": "close"})
            with s.get(str(src), stream=True, timeout=30) as resp:
                resp.raise_for_status()
                tmp = dst + ".cbtmp"
                with open(tmp, "wb") as f:
                    for chunk in resp.iter_content(65536):
                        if chunk:
                            f.write(chunk)
                os.replace(tmp, dst)
            written.append(rel)
    except Exception as exc:  # noqa: BLE001
        for rel in reversed(written):
            try:
                b = os.path.join(backup_root, rel)
                if os.path.isfile(b):
                    shutil.copy2(b, os.path.join(ROOT, rel))
            except Exception:
                pass
        raise RuntimeError("更新失败，已回滚：" + str(exc)[:120]) from exc

    return {"updated": written, "backup": backup_root,
            "count": len(written), "latest": remote.get("version", "")}


def _current_remote() -> Optional[Dict[str, Any]]:
    with _update_lock:
        remote = _update_cache.get("remote")
    if not remote:
        fetch_update(True)
        with _update_lock:
            remote = _update_cache.get("remote")
    return remote


@app.post("/api/update/apply")
def api_update_apply():
    remote = _current_remote()
    if not remote:
        return err("暂时拿不到更新信息")
    try:
        return ok(_apply_update_files(remote))
    except Exception as exc:  # noqa: BLE001
        return err(str(exc))


@app.post("/api/update/auto")
def api_update_auto():
    """自动更新：用户开启开关、或清单标记 force（强制补丁）时，静默下载并应用。
    应用后记录版本以免重复更新；离线时无法下载，仍跳过。"""
    cfg = core.load()
    if cfg.get("offlineMode"):
        return ok({"applied": False, "reason": "offline"})
    if not cfg.get("updateCheck", True):
        return ok({"applied": False, "reason": "checkDisabled"})

    info = fetch_update(False)
    force = bool(info.get("force"))
    if not force and not cfg.get("autoUpdate"):
        return ok({"applied": False, "reason": "disabled"})
    if info.get("error") or not info.get("hasUpdate"):
        return ok({"applied": False, "reason": info.get("error") or "noUpdate"})

    latest = str(info.get("latest") or "")
    last = (cfg.get("lastAutoUpdate") or {}).get("version")
    if latest and latest == last:
        return ok({"applied": False, "reason": "already", "latest": latest})

    remote = _current_remote()
    if not remote:
        return ok({"applied": False, "reason": "noPackage", "latest": latest})
    try:
        result = _apply_update_files(remote)
    except Exception as exc:  # noqa: BLE001
        return ok({"applied": False, "reason": str(exc), "latest": latest})

    try:
        core.update({"lastAutoUpdate": {"version": latest, "at": time.time(),
                                        "count": result["count"]}})
    except Exception:
        pass
    result.update({"applied": True, "reason": "updated", "latest": latest,
                   "force": force, "needRestart": True})
    return ok(result)


# ---------------- 任务 ----------------

@app.get("/api/tasks")
def api_tasks():
    return ok(core.tasks.all())


@app.get("/api/tasks/<task_id>")
def api_task(task_id):
    t = core.tasks.get(task_id)
    if not t:
        return err("任务不存在", 404)
    return ok(t.to_dict())


@app.post("/api/tasks/<task_id>/cancel")
def api_task_cancel(task_id):
    t = core.tasks.get(task_id)
    if not t:
        return err("任务不存在", 404)
    t.cancel()
    return ok(True)


@app.delete("/api/tasks/<task_id>")
def api_task_remove(task_id):
    t = core.tasks.get(task_id)
    if not t:
        return err("任务不存在", 404)
    if t.state in (core.TaskState.PENDING, core.TaskState.RUNNING):
        t.cancel()
    t.state = core.TaskState.CANCELLED
    if task_id in core.tasks._tasks:  # noqa: SLF001
        core.tasks._tasks.pop(task_id, None)  # noqa: SLF001
    return ok(True)


# ---------------- 启动 ----------------

@app.post("/api/launch")
def api_launch():
    body = request.get_json(force=True, silent=True) or {}
    vid = (body.get("version") or body.get("id") or "").strip()
    if not vid:
        return err("未指定版本")
    opts = {
        "width": body.get("width"),
        "height": body.get("height"),
        "fullscreen": body.get("fullscreen"),
        "maxMemory": body.get("maxMemory"),
        "javaPath": body.get("javaPath"),
        "jvmArgs": body.get("jvmArgs"),
    }
    try:
        r = game.launch(vid, (body.get("account") or "").strip(), None, opts)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        return err("启动过程出错：%s: %s" % (type(e).__name__, e), code=500)
    if not r.get("ok"):
        extra = {k: v for k, v in r.items() if k not in ("ok", "msg")}
        return err(str(r.get("msg") or "启动失败"), **extra)
    return ok(r)


@app.get("/api/launch/status")
def api_launch_status():
    gp = game.current_process()
    if not gp:
        return ok({"running": False})
    d = gp.to_dict()
    d["running"] = gp.alive
    return ok(d)


@app.post("/api/launch/stop")
def api_launch_stop():
    r = game.stop_game()
    if not r["ok"]:
        return err(r["msg"])
    return ok(True)


# ---------------- 老游戏目录迁移 ----------------

@app.get("/api/game/migrate/plan")
def api_migrate_plan():
    """先看一眼：老目录里有哪些东西能搬、一共多大、目标里是不是已经有了。"""
    src = request.args.get("from", "").strip() or core.FALLBACK_GAME_DIR
    dst = request.args.get("to", "").strip() or core.game_dir()
    return ok(core.migrate_plan(src, dst))


@app.post("/api/game/migrate")
def api_migrate():
    """把老游戏目录的内容搬到当前游戏目录（后台任务，带进度）。

    body: {from?, to?, move?}  move=true 时搬成功的项会从老目录删掉（默认只复制）。
    """
    body = request.get_json(force=True, silent=True) or {}
    src = (body.get("from") or "").strip() or core.FALLBACK_GAME_DIR
    dst = (body.get("to") or "").strip() or core.game_dir()
    move = bool(body.get("move"))

    plan = core.migrate_plan(src, dst)
    if not plan.get("ok"):
        return err(plan.get("msg", "无法迁移"))

    def _worker(task):
        task.total = plan["total"]
        last = [0.0]

        def _prog(name, path, done, total):
            task.done = done
            task.current_file = path
            now = time.time()
            if now - last[0] > 0.3:
                last[0] = now
                task.message = f"搬运 {name}：{done / 1048576:.1f} / {total / 1048576:.1f} MB"
            if task.cancelled:
                raise Exception("已取消")

        r = core.migrate_game_dir(src, dst, move=move, on_progress=_prog)
        task.message = r.get("msg", "完成")
        task.result = r         # 结果挂在任务上，前端读 /api/tasks/<id> 拿得到
        if not r.get("ok"):
            task.state = core.TaskState.FAILED
            task.error = r.get("msg", "迁移未全部完成")

    task = core.tasks.create("migrate", "迁移游戏文件", dst)
    core.tasks.start(task, _worker)
    return ok(task.to_dict())


@app.get("/api/pick/dir")
def api_pick_dir():
    """弹出系统目录选择框（Windows 原生 filedialog）。"""
    try:
        import tkinter  # noqa: F401
        from tkinter import filedialog
        cfg = core.load()
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(initialdir=core.game_dir(cfg), title="选择游戏目录")
        try:
            root.destroy()
        except Exception:
            pass
        if path:
            return ok(path)
        return err("已取消")
    except Exception as e:  # noqa: BLE001
        return err(f"无法打开选择框，请手动填写路径（{e}）")


@app.post("/api/open/folder")
def api_open_folder():
    body = request.get_json(force=True, silent=True) or {}
    kind = body.get("kind", "game")
    cfg = core.load()
    mapping = {
        "game": core.game_dir(cfg),
        "versions": core.versions_dir(cfg),
        "mods": os.path.join(core.game_dir(cfg), "mods"),
        "saves": os.path.join(core.game_dir(cfg), "saves"),
        "logs": core.LOGS_DIR,
        "app": core.ROOT_DIR,
    }
    path = mapping.get(kind)
    if not path:
        return err("未知目录")
    os.makedirs(path, exist_ok=True)
    try:
        os.startfile(path)  # noqa: S606 - Windows 专有
    except Exception as e:  # noqa: BLE001
        return err(str(e))
    return ok(path)


# ---------------- 主页公告板：中文 Minecraft Wiki 更新信息 ----------------

WIKI_BASE = "https://zh.minecraft.wiki"
_WIKI_TITLE = "Java版版本记录"
_wiki_cache: Dict[str, Any] = {"fetchedAt": 0.0, "data": None, "error": None}
_wiki_lock = threading.Lock()


def _wiki_url(title: str) -> str:
    """wiki 页面链接：空格转下划线，保留中文。"""
    from urllib.parse import quote
    return WIKI_BASE + "/w/" + quote(str(title or "").replace(" ", "_"))


def parse_version_history(raw: str, limit: int = 5) -> List[Dict[str, str]]:
    """从 Java版版本记录 的 wikitext 里提取最近的正式版更新。

    每个版本行都含 [[Java版版本概览/…]]，按表格行拆开后取：
    更新代号、版本号、发布日期，以及指向该版本词条的链接。
    """
    out: List[Dict[str, str]] = []
    for block in re.split(r"\n\|-", raw or ""):
        if "Java版版本概览/" not in block:
            continue
        cells = [c.strip() for c in re.split(r"\n\|", block) if c.strip()]
        if not cells:
            continue
        name = re.sub(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", r"\1", cells[0])
        name = re.sub(r"<br\s*/?>.*", "", name)
        name = html.unescape(re.sub(r'rowspan\s*=\s*"?\d+"?\s*\|?', "", name)).strip()
        version = ""
        for cell in cells:
            m = re.search(r"\[\[Java版([\d.]+)(?:\|[^\]]*)?\]\]", cell)
            if m:
                version = m.group(1)
                break
        dates = re.findall(r"\d{4}年\d{1,2}月\d{1,2}日", " ".join(cells))
        if version and dates:
            out.append({
                "name": name or version,
                "version": version,
                "date": dates[-1],
                "url": _wiki_url("Java版" + version),
            })
        if len(out) >= limit:
            break
    return out


def parse_recent_changes(items: List[Dict[str, Any]], limit: int = 8) -> List[Dict[str, str]]:
    """把 wiki 的最近更改整理成公告条目：版本页优先，其余主命名空间条目兜底。"""
    def clean(s: Any) -> str:
        t = str(s or "")
        t = re.sub(r"\{\{[^{}]*\}\}", "", t)          # 模板标记
        t = re.sub(r"/\*.*?\*/", "", t)               # 段落标记
        t = re.sub(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", r"\1", t)  # 链接
        return html.unescape(t).strip()

    ranked = []
    for it in items or []:
        title = str(it.get("title") or "")
        if not title or ":" in title:
            continue
        is_ver = bool(re.match(r"^(Java版|基岩版)\d", title))
        comment = clean(it.get("comment"))
        ranked.append((0 if is_ver else 1, {
            "title": title,
            "comment": comment[:120],
            "user": clean(it.get("user")),
            "time": str(it.get("timestamp") or "").replace("T", " ").replace("Z", ""),
            "url": _wiki_url(title),
        }))
    ranked.sort(key=lambda x: x[0])
    return [x[1] for x in ranked[:limit]]


def fetch_wiki_news(force: bool = False) -> Dict[str, Any]:
    """拉取 wiki 更新信息。任何异常都吞掉：拿不到就显示降级提示，不影响启动器。"""
    with _wiki_lock:
        now = time.time()
        ttl = 600  # 10 分钟缓存，前端再定时刷新
        if not force and _wiki_cache.get("data") and now - _wiki_cache["fetchedAt"] < ttl:
            return dict(_wiki_cache)

        cfg = core.load()
        result: Dict[str, Any] = {
            "fetchedAt": now, "updates": [], "recent": [], "source": WIKI_BASE, "error": None,
        }
        if cfg.get("offlineMode"):
            result["error"] = "已关闭与外界连接"
            _wiki_cache.update(result)
            return dict(result)

        try:
            # 注意：浏览器 UA 会被 wiki 的 Anubis 反爬拦成 "Please wait"；curl UA 可正常访问。
            s = requests.Session()
            s.headers.update({"User-Agent": "curl/8.0", "Accept": "*/*"})
            api_url = (WIKI_BASE + "/api.php?action=query&list=recentchanges"
                       "&rcnamespace=0&rclimit=30&rcprop=title%7Ctimestamp%7Ccomment%7Cuser&format=json")
            j = s.get(api_url, timeout=15).json()
            changes = (j.get("query") or {}).get("recentchanges") or []
            result["recent"] = parse_recent_changes(changes)
            raw = s.get(WIKI_BASE + "/w/" + requests.utils.quote(_WIKI_TITLE) + "?action=raw", timeout=15).text
            result["updates"] = parse_version_history(raw)
        except Exception as e:  # noqa: BLE001
            result["error"] = "暂时无法连接中文 Minecraft Wiki：" + str(e)[:120]

        _wiki_cache.update(result)
        return dict(result)


@app.get("/api/wiki/news")
def api_wiki_news():
    force = request.args.get("force") == "1"
    return ok(fetch_wiki_news(force))


# ---------------- 版本图标（PCL 风格：版本目录里的 icon.png 等） ----------------

@app.get("/api/version/icon/<path:vid>")
def api_version_icon(vid: str):
    """取版本目录里的自定义图标；没有就 404，前端回退到草方块。

    参照 PCL：版本文件夹里放 icon.png（也认 jpg / jpeg / gif / webp）即作为该版本图标。
    version id 只允许单层名字，杜绝 ../ 穿越到别的目录读文件。
    """
    if not vid or "/" in vid or "\\" in vid or ".." in vid or vid.startswith("."):
        return "", 404
    cfg = core.load()
    vdir = core.version_dir(vid, cfg)
    for name in ("icon.png", "icon.jpg", "icon.jpeg", "icon.gif", "icon.webp"):
        path = os.path.join(vdir, name)
        if os.path.isfile(path):
            mime = mimetypes.guess_type(path)[0] or "image/png"
            resp = make_response(send_file(path, mimetype=mime))
            resp.headers["Cache-Control"] = "no-cache"
            return resp
    return "", 404


# ---------------- 静态资源 ----------------

@app.route("/")
def index():
    return send_from_directory(UI_DIR, "index.html")


@app.route("/<path:p>")
def static_files(p):
    # 写错的 /api 请求不能回 HTML 页面（前端会显示"响应解析失败"）
    if p == "api" or p.startswith("api/"):
        return err("接口不存在：/%s" % p, code=404)
    full = os.path.join(UI_DIR, p)
    if os.path.isfile(full):
        return send_from_directory(UI_DIR, p)
    return send_from_directory(UI_DIR, "index.html")


def find_free_port(start: int = 18920, tries: int = 40) -> int:
    for i in range(tries):
        port = start + i
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("找不到可用端口")


def start_server(port: int = 0) -> Dict[str, Any]:
    """启动 Flask（后台线程），返回 {"port": ...}"""
    port = port or find_free_port()
    threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=port, debug=False,
                               threaded=True, use_reloader=False),
        daemon=True,
    ).start()
    return {"port": port, "url": f"http://127.0.0.1:{port}"}


# ==================================================================
# 地图：SeedMap / 实时地图 / 标点规划 / 服务器
# ==================================================================

@app.get("/api/worlds")
def api_worlds():
    try:
        return ok({"worlds": world.list_worlds()})
    except Exception as e:  # noqa: BLE001
        return err("读取存档失败：" + str(e))


@app.get("/api/world/map")
def api_world_map():
    """实时地图：渲染已生成的区块。"""
    d = request.args.get("dir", "").strip()
    if not d or not os.path.isdir(d):
        return err("存档目录不存在")
    dim = request.args.get("dim", "overworld")
    try:
        cx = float(request.args.get("cx", 0))
        cz = float(request.args.get("cz", 0))
        span = max(64, min(4096, int(request.args.get("span", 512))))
        tile = max(64, min(768, int(request.args.get("tile", 320))))
    except Exception:
        return err("参数不正确")
    if request.args.get("clear"):
        world.clear_cache()
    try:
        r = world.render_map(d, dim, (cx, cz), span, tile)
    except Exception as e:  # noqa: BLE001
        return err("渲染失败：" + str(e))
    return ok(r) if r.get("ok") else err(r.get("msg", "渲染失败"))


@app.get("/api/world/structures")
def api_world_structures():
    """结构位置：优先读存档真实数据，没有就按 seed 推测。"""
    d = request.args.get("dir", "").strip()
    if not d or not os.path.isdir(d):
        return err("存档目录不存在")
    dim = request.args.get("dim", "overworld")
    try:
        cx = float(request.args.get("cx", 0))
        cz = float(request.args.get("cz", 0))
        span = max(128, min(8192, int(request.args.get("span", 1024))))
    except Exception:
        return err("参数不正确")
    x0, x1 = cx - span / 2.0, cx + span / 2.0
    z0, z1 = cz - span / 2.0, cz + span / 2.0

    seed = None
    try:
        lvl = os.path.join(d, "level.dat")
        if os.path.isfile(lvl):
            seed = world._extract_seed(world.read_level_dat(lvl))
    except Exception:
        seed = None
    if request.args.get("seed"):
        try:
            seed = int(request.args["seed"])
        except Exception:
            pass

    real = world.scan_structures(d, dim)
    guessed = []
    if seed is not None:
        have = set((s["id"], s["x"] // 16, s["z"] // 16) for s in real)
        for g in world.guess_structures(seed, x0, z0, x1, z1):
            if (g["id"], g["x"] // 16, g["z"] // 16) in have:
                continue
            guessed.append(g)
    slimes = world.slime_chunks(seed, x0, z0, x1, z1) if seed is not None else []
    return ok({"seed": seed, "structures": real + guessed,
               "realCount": len(real), "guessCount": len(guessed),
               "slime": slimes, "bounds": {"x0": x0, "z0": z0, "x1": x1, "z1": z1}})


# ---------------- 存档管理（参考 PCL CE 的存档管理） ----------------

@app.get("/api/world/icon")
def api_world_icon():
    """存档图标（玩家在游戏里设置过图标才有 icon.png）。"""
    d = request.args.get("dir", "").strip()
    if d and os.path.isfile(os.path.join(d, "icon.png")):
        return send_from_directory(d, "icon.png", mimetype="image/png")
    return err("没有图标", 404)


@app.post("/api/world/backup")
def api_world_backup():
    """把存档打包成 zip，放到存档目录旁的 _存档备份 里。"""
    body = request.get_json(force=True, silent=True) or {}
    r = world.backup_world((body.get("dir") or "").strip())
    return ok(r) if r.get("ok") else err(r.get("msg", "备份失败"))


@app.get("/api/world/backups")
def api_world_backups():
    d = request.args.get("dir", "").strip()
    if not d:
        return err("缺少存档目录")
    return ok({"backups": world.list_backups(d)})


@app.post("/api/world/delete")
def api_world_delete():
    """删除存档。UI 先弹确认；服务端只允许删已知 saves 目录内的有效存档。"""
    body = request.get_json(force=True, silent=True) or {}
    r = world.delete_world((body.get("dir") or "").strip())
    return ok(r) if r.get("ok") else err(r.get("msg", "删除失败"))


@app.post("/api/world/rename")
def api_world_rename():
    """改存档显示名（level.dat 的 LevelName，游戏内同样生效）。"""
    body = request.get_json(force=True, silent=True) or {}
    r = world.rename_world((body.get("dir") or "").strip(), body.get("name") or "")
    return ok(r) if r.get("ok") else err(r.get("msg", "改名失败"))


@app.post("/api/world/open")
def api_world_open():
    """在资源管理器里打开存档文件夹。"""
    body = request.get_json(force=True, silent=True) or {}
    d = (body.get("dir") or "").strip()
    d2, e = world._validate_save(d)
    if e:
        return err(e)
    try:
        os.startfile(d2)      # noqa: S606 - 仅本地资源管理器
    except Exception as ex:   # noqa: BLE001
        return err("打开失败：" + str(ex))
    return ok({"path": d2})


@app.get("/api/world/marks")
def api_world_marks_get():
    d = request.args.get("dir", "").strip()
    if not d:
        return err("缺少存档目录")
    return ok(world.load_marks(d))


@app.post("/api/world/marks")
def api_world_marks_save():
    body = request.get_json(force=True, silent=True) or {}
    d = (body.get("dir") or "").strip()
    if not d:
        return err("缺少存档目录")
    try:
        return ok(world.save_marks(d, body))
    except Exception as e:  # noqa: BLE001
        return err("保存失败：" + str(e))


@app.post("/api/server/ping")
def api_server_ping():
    body = request.get_json(force=True, silent=True) or {}
    addr = (body.get("address") or "").strip()
    if not addr:
        return err("请填写服务器地址")
    try:
        r = _ping_server(addr, int(body.get("port") or 25565))
    except Exception as e:  # noqa: BLE001
        return err("探测失败：" + str(e))
    r["note"] = ("服务器的区块数据只有在真正登录并接收区块包时才能拿到，"
                 "启动器不会自动登录他人服务器；这里提供的是服务器状态与"
                 "按 seed 推算的地图，需要实时地图请对本地存档使用。")
    return ok(r) if r.get("ok") else err(r.get("msg", "探测失败"))


def _ping_server(host: str, port: int = 25565, timeout: float = 4.0):
    """Server List Ping（1.7+ 协议）。"""
    import json as _json
    import struct as _st

    def _vi(v: int) -> bytes:
        out = b""
        while True:
            b = v & 0x7F
            v >>= 7
            out += bytes([b | (0x80 if v else 0)])
            if not v:
                return out

    def _uvi(s) -> int:
        r, n = 0, 0
        while True:
            b = s.recv(1)
            if not b:
                raise IOError("连接已关闭")
            b = b[0]
            r |= (b & 0x7F) << (7 * n)
            n += 1
            if n > 5:
                raise IOError("varint 过长")
            if not (b & 0x80):
                return r

    try:
        ip = socket.gethostbyname(host)
    except Exception:
        ip = host
    payload = _vi(0) + _vi(765) + _vi(len(host)) + host.encode("utf-8")
    payload += _st.pack(">H", port) + _vi(1)
    s = socket.create_connection((ip, port), timeout=timeout)
    try:
        s.sendall(_vi(len(payload)) + payload)
        s.sendall(_vi(1) + b"\x00")
        _uvi(s)
        _uvi(s)
        n = _uvi(s)
        buf = b""
        while len(buf) < n:
            c = s.recv(n - len(buf))
            if not c:
                break
            buf += c
        data = _json.loads(buf.decode("utf-8", errors="replace"))
        desc = data.get("description")
        motd = desc.get("text", "") if isinstance(desc, dict) else str(desc or "")
        return {"ok": True,
                "version": (data.get("version") or {}).get("name", ""),
                "protocol": (data.get("version") or {}).get("protocol", 0),
                "players": (data.get("players") or {}).get("online", 0),
                "max": (data.get("players") or {}).get("max", 0),
                "motd": motd, "host": host, "port": port,
                "hasIcon": bool(data.get("favicon"))}
    finally:
        try:
            s.close()
        except Exception:
            pass


# ==================================================================
# 皮肤
# ==================================================================

@app.get("/api/skin/sources")
def api_skin_sources():
    return ok({"sources": [{"id": k, "name": v["name"]}
                           for k, v in core.SKIN_SOURCES.items()]})


@app.get("/api/skin/query")
def api_skin_query():
    """按玩家名查询皮肤（手动触发，不轮询）。"""
    player = request.args.get("player", "").strip()
    source = request.args.get("source", "auto")
    if not player:
        return err("请填写玩家名")
    uid = None
    if re.fullmatch(r"[0-9a-fA-F]{32}", player.replace("-", "")):
        uid = player.replace("-", "")
    if uid is None:
        uid = core.fetch_uuid(player, source)
    if not uid:
        return err("没有找到这个玩家，检查名字或换个皮肤源")
    prof = core.fetch_profile(uid, source)
    if not prof:
        return err("取不到「%s」的皮肤信息（网络不通或该源没有数据）" % player)
    local = core.download_skin(prof.get("skin", ""), player)
    cape = core.download_skin(prof.get("cape", ""), player + "-cape")
    return ok({"name": prof.get("name") or player, "uuid": prof.get("uuid") or uid,
               "skinUrl": prof.get("skin", ""), "capeUrl": prof.get("cape", ""),
               "model": prof.get("model", "classic"), "source": prof.get("source", ""),
               "skinFile": local, "capeFile": cape,
               "skinVer": _skin_ver(local or ""),
               "fetchedAt": time.strftime("%Y-%m-%d %H:%M:%S")})


@app.get("/api/skin/file")
def api_skin_file():
    p = request.args.get("path", "").strip()
    if not p or not os.path.isfile(p):
        return err("皮肤文件不存在")
    d, n = os.path.split(os.path.abspath(p))
    resp = make_response(send_from_directory(d, n))
    # 换皮肤后文件名不变、内容变了，必须禁缓存，否则头像还是旧的
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp


@app.post("/api/accounts/skin/sync")
def api_account_skin_sync():
    """用账户自己的 UUID 拉一次皮肤（手动点按钮才访问，不轮询），存进账户供头像使用。"""
    body = request.get_json(force=True, silent=True) or {}
    name = (body.get("name") or "").strip()
    cfg = core.load()
    acc = core.find_account(name, cfg)
    if not acc:
        return err("账户不存在：" + name)
    uid = (acc.get("uuid") or "").replace("-", "")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", uid):
        return err("这个账户没有 UUID，取不到正版皮肤")
    src = "littleskin" if acc.get("type") == "yggdrasil" else "mojang"
    prof = core.fetch_profile(uid, src) or core.fetch_profile(uid, "auto")
    if not prof:
        return err("取不到皮肤信息（网络不通或该源没有数据）")
    who = acc.get("name") or "skin"
    local = core.download_skin(prof.get("skin", ""), who)
    if not local:
        return err("皮肤下载失败")
    acc["skinFile"] = local
    acc["capeFile"] = core.download_skin(prof.get("cape", ""), who + "-cape") or ""
    acc["skinModel"] = prof.get("model", "classic")
    core.save(cfg)
    return ok({"account": acc, "skinVer": _skin_ver(local)})


@app.get("/api/skin/list")
def api_skin_list():
    d = core.skin_dir()
    out = []
    if os.path.isdir(d):
        for n in sorted(os.listdir(d)):
            if n.lower().endswith(".png"):
                out.append({"name": n, "path": os.path.join(d, n)})
    return ok({"skins": out})


@app.post("/api/skin/apply")
def api_skin_apply():
    """把皮肤挂到某个离线账户上。"""
    body = request.get_json(force=True, silent=True) or {}
    name = (body.get("account") or "").strip()
    if not name:
        return err("缺少账户名")
    cfg = core.load()
    hit = None
    for a in cfg.get("accounts") or []:
        if a.get("name") == name:
            hit = a
            break
    if not hit:
        return err("账户不存在：" + name)
    hit["skinFile"] = (body.get("skinFile") or "").strip()
    hit["capeFile"] = (body.get("capeFile") or "").strip()
    hit["skinModel"] = (body.get("model") or "classic").strip()
    core.save(cfg)
    return ok({"account": hit, "skinVer": _skin_ver(hit.get("skinFile") or "")})


# ==================================================================
# Java 自动补齐
# ==================================================================

@app.get("/api/java/list")
def api_java_full():
    lst = core.list_java(bool(request.args.get("force")))
    bundled = core.scan_bundled_java()
    for b in bundled:
        if all(b.get("path") != x.get("path") for x in lst):
            lst.append(b)
    mc = request.args.get("mc", "")
    return ok({"java": lst, "bundled": len(bundled),
               "pick": core.auto_pick_java(mc) if mc else None,
               "need": core.recommended_major(mc) if mc else 0})


@app.post("/api/java/ensure")
def api_java_ensure():
    """确保有指定主版本的 Java，没有就自动下载。"""
    body = request.get_json(force=True, silent=True) or {}
    try:
        major = int(body.get("major") or 0)
    except Exception:
        return err("请指定 Java 版本")
    if not (8 <= major <= 30):
        return err("只支持自动补齐 Java 8 ~ 30（常用：8 / 17 / 21 / 25）")
    force = bool(body.get("force"))

    def _worker(task):
        info = core.ensure_java(major, task, force=force)
        if info:
            task.message = "Java %s 已就绪" % info.get("major")
        else:
            task.state = core.TaskState.FAILED
            task.error = task.error or "自动补齐 Java 失败"

    task = core.tasks.create("java", "自动补齐 Java %d" % major, "")
    core.tasks.start(task, _worker)
    return ok(task.to_dict())


@app.get("/api/java/plan")
def api_java_plan():
    """「补齐全部」的计划：MC 1.13 ~ 26.1+ 需要哪些 Java，各自装没装。"""
    return ok({"plan": core.java_fill_plan(), "have": core.java_have_majors(),
               "dir": core.java_install_dir()})


@app.post("/api/java/fill")
def api_java_fill():
    """一次补齐多个 Java（默认补齐全部缺失的：8 / 17 / 21 / 25）。"""
    body = request.get_json(force=True, silent=True) or {}
    majors = body.get("majors")
    if majors is not None and not isinstance(majors, list):
        return err("majors 需要是数组")
    force = bool(body.get("force"))

    def _worker(task):
        res = core.fill_java_all(majors, task, force=force)
        if not res["ok"] and res["failed"]:
            task.state = core.TaskState.FAILED
            task.error = "Java " + "、".join(str(m) for m in res["failed"]) + " 补齐失败"
        elif res["ok"]:
            task.message = "已补齐 Java " + "、".join(str(m) for m in res["ok"])
        else:
            task.message = "这些 Java 都已经装好了"

    task = core.tasks.create("java", "补齐全部 Java（8 / 17 / 21 / 25）", "")
    core.tasks.start(task, _worker)
    return ok(task.to_dict())


# ---------------------------------------------------------------- 内存
@app.get("/api/memory/info")
def api_memory_info():
    """实时内存体检：总量 / 此刻可用 / 占用率 / 建议值 / 原因说明。"""
    vid = (request.args.get("version") or "").strip()
    return ok(core.memory_advice(None, vid))


@app.post("/api/memory/optimize")
def api_memory_optimize():
    """一键内存优化：按此刻真实可用内存算出最优值，直接写进配置。"""
    body = request.get_json(force=True, silent=True) or {}
    vid = str(body.get("version") or "").strip()
    fix_args = bool(body.get("fixArgs"))
    before = core.memory_advice(None, vid)
    adv = core.optimize_memory(None, vid, fix_args=fix_args)
    adv["before"] = int(before.get("current") or 0)
    _cfg = core.load()
    _vs = (_cfg.get("versionSettings") or {}).get(vid) or {}
    adv["jvmArgs"] = str(_vs.get("jvmArgs") if _vs.get("jvmArgs") is not None
                         else _cfg.get("jvmArgs") or "")
    return ok(adv)


# ---------------------------------------------------------------- 本地模组管理
# 版本卡「模组管理」用：列出 / 图标 / 启停 / 删除 / 从本地文件安装。
# 只做文件操作，不联网、不改资源广场；mod_manager 缺失时不影响本体。
try:
    import mod_manager as _mm

    @app.get("/api/mods/local")
    def api_mods_local():
        vid = (request.args.get("vid") or "").strip()
        if not vid:
            return err("请指定版本")
        return ok(_mm.list_mods(vid))

    @app.post("/api/mods/toggle")
    def api_mods_toggle():
        body = request.get_json(force=True, silent=True) or {}
        vid = str(body.get("vid") or "").strip()
        f = str(body.get("file") or "").strip()
        if not vid or not f:
            return err("缺少参数")
        r = _mm.set_enabled(vid, f, bool(body.get("enabled")))
        return ok(r) if r.get("ok") else err(r.get("msg") or "操作失败")

    @app.post("/api/mods/delete")
    def api_mods_delete():
        body = request.get_json(force=True, silent=True) or {}
        vid = str(body.get("vid") or "").strip()
        f = str(body.get("file") or "").strip()
        if not vid or not f:
            return err("缺少参数")
        r = _mm.delete(vid, f)
        return ok(r) if r.get("ok") else err(r.get("msg") or "删除失败")

    @app.post("/api/mods/bulk")
    def api_mods_bulk():
        body = request.get_json(force=True, silent=True) or {}
        vid = str(body.get("vid") or "").strip()
        files = [str(x) for x in (body.get("files") or []) if str(x).strip()]
        action = str(body.get("action") or "")
        if not vid or not files or action not in ("enable", "disable", "delete"):
            return err("缺少参数或操作类型不合法")
        return ok(_mm.bulk(vid, files, action, body.get("enabled")))

    @app.post("/api/mods/install-file")
    def api_mods_install_file():
        """从用户选择的文件安装 mod（multipart/form-data，不联网）。"""
        vid = str(request.form.get("vid") or "").strip()
        fu = request.files.get("file")
        if not vid:
            return err("请指定版本")
        if not fu or not fu.filename:
            return err("请选择要安装的模组文件")
        data = fu.read()
        r = _mm.install_upload(vid, fu.filename, data)
        return ok(r) if r.get("ok") else err(r.get("msg") or "安装失败")

    @app.post("/api/mods/open")
    def api_mods_open():
        body = request.get_json(force=True, silent=True) or {}
        vid = str(body.get("vid") or "").strip()
        if not vid:
            return err("请指定版本")
        d = _mm.mods_dir(vid)
        os.makedirs(d, exist_ok=True)
        try:
            os.startfile(d)  # noqa: S606 - Windows 专有
        except Exception as e:  # noqa: BLE001
            return err(str(e))
        return ok({"dir": d})

except Exception as _mm_e:  # noqa: BLE001
    print("[KCL] mod_manager 未加载（不影响本体）: %s" % _mm_e)


# ---------------------------------------------------------------- 可选插件
# 联机插件（plugins/multiplayer）自带 Blueprint，插件不存在或导入失败时
# 完全不影响启动器本体：这里只做一次挂载尝试，其余逻辑都在插件目录内。
try:
    from plugins.multiplayer import bridge as _mp_bridge
    app.register_blueprint(_mp_bridge.bp)
except Exception as _mp_e:  # noqa: BLE001
    print("[KCL] 联机插件未加载（不影响本体）: %s" % _mp_e)
