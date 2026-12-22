# -*- coding: utf-8 -*-
"""联机插件 → 启动器本体的 HTTP 桥接层。

设计边界（issue #2 多人协作规范）：
  * 本文件属于 plugins/multiplayer/ 的新增条目，不复制、不修改本体任何模块；
  * 用 Flask Blueprint 暴露 /api/mp/*，由 server.py 末尾一行 register_blueprint 挂载；
  * 插件不存在 / 导入失败时本体完全不受影响（server.py 的 try/except 直接跳过）；
  * 所有耗时动作（装核心 / 开房 / 加入）都放后台线程，前端轮询 /api/mp/job，
    不阻塞本地服务的其它接口；关键步骤照例写 [KCL-MP] 日志。

许可边界：核心只在运行时下载、不随插件分发；本模块只走官方 HTTP API，
不打包 / 不链接 / 不修改官方二进制。界面明显处须保留版权标注：
Terracotta | 陶瓦联机 © Burning_TNT
"""
from __future__ import annotations

import os
import threading
import time

from flask import Blueprint, jsonify, request

from . import code as code_mod
from . import core_manager as cm
from . import orchestrator
from . import terracotta as tc
from . import world_select
from .logger import log

bp = Blueprint("kcl_mp", __name__, url_prefix="/api/mp")

COPYRIGHT = "Terracotta | 陶瓦联机 © Burning_TNT"
NOTICE = ("本功能由 Terracotta | 陶瓦联机官方组件提供（基于 EasyTier 去中心化组网）。"
          "官方二进制不随 KCL 分发，首次使用需联网下载约 8 MB。")

_LOCK = threading.Lock()
_CANCEL = threading.Event()
_JOB = {
    "kind": "", "state": "idle", "message": "", "progress": {},
    "events": [], "result": None, "error": "",
    "started": 0, "finished": 0,
}


def _ok(data=None, **extra):
    out = {"ok": True, "data": data}
    out.update(extra)
    return jsonify(out)


def _err(msg, code=400):
    return jsonify({"ok": False, "msg": str(msg)}), code


def _snapshot():
    with _LOCK:
        d = dict(_JOB)
        d["events"] = list(_JOB["events"])
        d["progress"] = dict(_JOB["progress"])
        return d


def _set(**kw):
    with _LOCK:
        _JOB.update(kw)


def _event(info):
    """陶瓦状态机 / 安装进度回调：只记最近 40 条，避免无限增长。"""
    try:
        with _LOCK:
            _JOB["events"].append({"t": time.strftime("%H:%M:%S"),
                                   "info": dict(info or {})})
            if len(_JOB["events"]) > 40:
                del _JOB["events"][:-40]
    except Exception as e:  # noqa: BLE001
        log("联机进度事件记录失败(忽略): %s" % e)


def _on_progress(info):
    _event(info)
    _set(progress=dict(info or {}),
         message=str((info or {}).get("message") or (info or {}).get("phase") or ""))


def _start(kind, fn):
    """同一时间只跑一个联机任务；失败也写明原因，绝不静默。"""
    with _LOCK:
        if _JOB["state"] == "running":
            return _err("已有联机任务在进行中：%s，请等它结束" % _JOB["kind"])
        _JOB.update({
            "kind": kind, "state": "running", "message": "正在准备…",
            "progress": {}, "events": [], "result": None, "error": "",
            "started": time.time(), "finished": 0,
        })
    _CANCEL.clear()
    log("界面发起联机任务: %s" % kind)

    def _run():
        try:
            res = fn()
            res = res if isinstance(res, dict) else {"ok": True, "data": res}
            ok = bool(res.get("ok", True))
            _event({"phase": "done" if ok else "failed",
                    "message": res.get("msg") or ("已完成" if ok else "失败")})
            _set(state="done" if ok else "failed",
                 result=res, error="" if ok else str(res.get("msg") or "任务失败"),
                 message="已完成" if ok else str(res.get("msg") or "任务失败"),
                 finished=time.time())
            log("联机任务 %s 结束: %s" % (kind, "成功" if ok else res.get("msg")))
        except Exception as e:  # noqa: BLE001
            # 插件自己的中文异常直接给用户看，不带 CoreError: 这种技术前缀
            known = (cm.CoreError, tc.TerracottaError, code_mod.CodeError)
            msg = str(e) if isinstance(e, known) else "%s: %s" % (type(e).__name__, e)
            log("联机任务 %s 异常: %s" % (kind, msg))
            _event({"phase": "failed", "message": msg})
            _set(state="failed", error=msg, message=msg, finished=time.time())

    threading.Thread(target=_run, name="kcl-mp-" + kind, daemon=True).start()
    return _ok({"kind": kind, "state": "running"})


# ---------------------------------------------------------------- 只读状态
@bp.get("/status")
def mp_status():
    """只读：不联网、不拉起进程。"""
    try:
        st = orchestrator.status()
    except Exception as e:  # noqa: BLE001
        return _err("读取联机状态失败：%s" % e, 500)
    t = st.get("terracotta") or {}
    return _ok(dict(st, copyright=COPYRIGHT, notice=NOTICE,
                    official_repo="https://github.com/burningtnt/Terracotta",
                    component_env=tc.COMPONENT_ENV,
                    core_dir_env=cm.DIR_ENV,
                    running_port=t.get("running_port"),
                    effective_exe=t.get("effective_exe", "")))


@bp.get("/worlds")
def mp_worlds():
    try:
        return _ok({"list": world_select.list_worlds(),
                    "dev": world_select.dev_worlds()})
    except Exception as e:  # noqa: BLE001
        return _err("读取存档列表失败：%s" % e, 500)


@bp.get("/core/check")
def mp_core_check():
    """检查官方最新版本（会访问一次 GitHub API，仅用户点按钮时调）。"""
    try:
        return _ok(cm.check_update())
    except Exception as e:  # noqa: BLE001
        return _err("检查更新失败：%s" % e, 502)


@bp.post("/decode")
def mp_decode():
    body = request.get_json(force=True, silent=True) or {}
    text = (body.get("code") or "").strip()
    if not text:
        return _err("请先粘贴联机码")
    try:
        info = code_mod.unwrap_code(text)
        out = dict(info)
        out["payload"] = info.get("payload") or None
        if info.get("room"):
            out["network"] = code_mod.room_network_info(info["room"])
        if info.get("kind") == "room":
            out["pretty_code"] = code_mod.pretty_code(info["room"])
        return _ok(out)
    except code_mod.CodeError as e:
        return _err(str(e))
    except Exception as e:  # noqa: BLE001
        return _err("解析失败：%s" % e, 500)


@bp.get("/log")
def mp_log():
    """只读：把启动器日志里 [KCL-MP] 的最近若干行给界面看，方便排障。"""
    path = os.environ.get("KCL_MP_LOG", "").strip()
    if not path:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        path = os.path.join(root, "启动器日志.txt")
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            lines = [x.rstrip() for x in f if "[KCL-MP]" in x]
        return _ok({"path": path, "lines": lines[-60:]})
    except OSError:
        return _ok({"path": path, "lines": []})


# ---------------------------------------------------------------- 任务
@bp.get("/job")
def mp_job():
    return _ok(_snapshot())


@bp.post("/core/install")
def mp_core_install():
    body = request.get_json(force=True, silent=True) or {}
    force = bool(body.get("force"))

    def _work():
        exe = cm.ensure_core(on_progress=_on_progress,
                             cancel=_CANCEL.is_set, force=force)
        return {"ok": True, "exe": exe, "status": cm.status()}

    return _start("core-install" if not force else "core-reinstall", _work)


@bp.post("/core/import")
def mp_core_import():
    body = request.get_json(force=True, silent=True) or {}
    path = (body.get("path") or "").strip()
    if not path:
        return _err("请填写本地官方 .tar.gz 安装包路径")

    def _work():
        manifest = cm.install_from_file(path, on_progress=_on_progress)
        return {"ok": True, "manifest": manifest, "status": cm.status()}

    return _start("core-import", _work)


@bp.post("/cancel")
def mp_cancel():
    """只取消下载/安装类任务；已在开房或已启动的游戏不会被杀掉。"""
    with _LOCK:
        kind, state = _JOB["kind"], _JOB["state"]
    if state != "running" or not kind.startswith("core-"):
        return _err("当前没有可取消的安装任务")
    _CANCEL.set()
    _set(message="正在取消…")
    log("界面请求取消联机安装任务")
    return _ok({"cancel": True})


@bp.post("/stop")
def mp_stop():
    """结束本插件自己拉起的陶瓦核心进程（房主 / 客人都适用）。

    只关 KCL 拉起的实例，不误杀 HMCL / PCL CE 等别人开的房间。
    """
    try:
        ok, msg = tc.stop_active()
    except Exception as e:  # noqa: BLE001
        return _err("结束房间进程失败：%s" % e, 500)
    if not ok:
        return _err(msg)
    log("界面请求结束联机房间进程: %s" % msg)
    return _ok({"stopped": True, "message": msg})


@bp.post("/host")
def mp_host():
    body = request.get_json(force=True, silent=True) or {}
    world_ref = (body.get("world") or "@dev").strip() or "@dev"
    account = (body.get("account") or "").strip()
    vid = (body.get("vid") or "").strip() or None

    def _work():
        return orchestrator.start_host(world_ref, account_name=account, vid=vid,
                                       on_state=_event)

    return _start("host", _work)


@bp.post("/guest")
def mp_guest():
    body = request.get_json(force=True, silent=True) or {}
    code = (body.get("code") or "").strip()
    if not code:
        return _err("请先粘贴陶瓦房间码或 KCL 增强码")
    account = (body.get("account") or "").strip()
    vid = (body.get("vid") or "").strip() or None

    def _work():
        return orchestrator.start_guest(code, account_name=account, vid=vid,
                                        on_state=_event)

    return _start("guest", _work)
