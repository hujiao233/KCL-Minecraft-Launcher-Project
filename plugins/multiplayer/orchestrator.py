"""联机流程编排：自动启动游戏 + 自动打开存档 + 陶瓦开房/加入。

只做编排，不实现任何 KCL 本体能力；对本体一律只读调用：
world.list_worlds()、core.load()、game.precheck/check_ready/build_command()。
启动游戏用 Popen 自己拉起，不修改 game.py，也不注册成"受管理实例"
（那属于 game.py 负责人的文件，越界）。

联机通道只走 Terracotta | 陶瓦联机官方组件：本模块通过官方本地 HTTP API
与「未修改的官方程序」交互，不打包 / 不链接 / 不修改官方二进制
（AGPL-3.0-or-later 附加例外）。providers/ 作为扩展结构保留，
但不再是主流程依赖。
"""

import os
import subprocess

from .logger import log
from . import code as code_mod
from . import core_manager as core_man
from . import lan, world_select
from . import terracotta as tc

PLUGIN_VERSION = "0.3.0"


def _redact(argv):
    """启动命令里有 accessToken，日志必须脱敏后再写。"""
    out = []
    hide_next = False
    for arg in argv:
        text = str(arg)
        if hide_next:
            out.append("<已隐藏>")
            hide_next = False
            continue
        if text == "--accessToken":
            out.append(text)
            hide_next = True
            continue
        if text.startswith("--accessToken="):
            out.append("--accessToken=<已隐藏>")
            continue
        out.append(text)
    return out


def resolve_version(world, vid=None):
    """推断开房该用哪个已安装版本。

    优先级：显式 vid → 存档自带版本 → 存档目录所属版本 → 用户当前选中版本
    → 已安装列表第一个。绝不能在存档版本为空时就取 installed[0]，因为
    list_installed() 按目录名排序，"1.21.4" 会排在中文整合包前面，导致
    明明选的是 26.3 / 整合包存档，却启动了英文原版 1.21.4（无字体包）。
    """
    if vid:
        return str(vid)
    world = world or {}
    v = world.get("version")
    if v:
        return str(v)

    world_select.ensure_root_on_path()
    # 存档放在 <versions>/<某版本>/saves/<存档> 下时，往上找哪一级目录里
    # 有同名的 <目录>.json，那一级就是它所属的版本目录。这比 installed[0]
    # 可靠：整合包存档都在自己的版本目录里。
    d = str(world.get("dir") or "")
    if d:
        try:
            cur = os.path.normpath(os.path.abspath(d))
            for _ in range(4):  # 最多往上找 4 级，避免跑偏到磁盘根
                cur = os.path.dirname(cur)
                if not cur or cur == os.path.dirname(cur):
                    break
                name = os.path.basename(cur)
                if name and os.path.isfile(os.path.join(cur, name + ".json")):
                    log("从存档目录推断版本: %s" % name)
                    return name
        except Exception as e:  # noqa: BLE001
            log("从存档目录推断版本失败: %s" % e)

    # 存档版本读不到时，用启动器里用户当前选中的版本，而不是列表第一个。
    try:
        import core
        cfg = core.load()
        last = str((cfg.get("lastVersion") or "")).strip()
        if last:
            log("存档未记录版本，沿用当前选中版本: %s" % last)
            return last
    except Exception as e:  # noqa: BLE001
        log("读取当前选中版本失败: %s" % e)

    try:
        import version as version_mod
        installed = version_mod.list_installed() or []
        if installed:
            return str(installed[0].get("id") or "")
    except Exception as e:  # noqa: BLE001
        log("读取已安装版本失败: %s" % e)
    return ""


def _launch_with_args(vid, extra_game_args, account_name=""):
    """用本体只读能力组装命令，附加 Quick Play 参数后自行启动。"""
    world_select.ensure_root_on_path()
    try:
        import core
        import game
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "msg": "无法加载 KCL 本体模块: %s" % e}

    cfg = core.load()
    pre = game.precheck(vid, cfg)
    if not pre.get("ok"):
        return {"ok": False, "msg": pre.get("msg", "启动前检查未通过")}
    ready = game.check_ready(vid, cfg)
    if ready.get("broken"):
        return {"ok": False, "msg": ready.get("msg", "版本文件损坏"), "needInstall": True}
    if not ready.get("ready"):
        return {"ok": False, "msg": "游戏文件不完整：" + "、".join(
            (ready.get("missing") or [])[:6]), "needInstall": True}

    account = None
    for acc in (cfg.get("accounts") or []):
        if acc.get("name") == account_name:
            account = acc
            break
    if account is None:
        account = core.get_active(cfg)
    if account is None:
        return {"ok": False, "msg": "还没有账户，请先在启动器里创建或登录"}

    try:
        argv, cwd, meta = game.build_command(vid, account, cfg, {})
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "msg": str(e)}

    extra = [str(a) for a in (extra_game_args or [])]
    if extra:
        # 本体把游戏参数放在主类名之后；插在那里最稳，不动本体任何代码。
        main_class = meta.get("mainClass")
        try:
            idx = list(argv).index(main_class) + 1
        except (ValueError, TypeError):
            idx = len(argv)
        argv = argv[:idx] + extra + argv[idx:]

    safe = _redact(argv)
    log("准备启动(已脱敏): %s" % " ".join(safe))
    try:
        proc = subprocess.Popen(argv, cwd=cwd,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001
        log("启动游戏失败: %s" % e)
        return {"ok": False, "msg": "启动失败: %s" % e}
    log("游戏已启动 pid=%s version=%s extra=%s" % (proc.pid, vid, extra))
    return {"ok": True, "pid": proc.pid, "argv": safe, "meta": meta,
            "version": vid, "extra": extra}


def _split_target(url, default_port=25565):
    """把陶瓦 guest-ok 给的本地映射地址拆成 (host, port)。

    官方可能给 "127.0.0.1:34567"，也可能只给 IP；统一成 Quick Play 参数。
    """
    text = str(url or "").strip()
    if not text:
        return "127.0.0.1", default_port
    text = text.split("://", 1)[-1].rstrip("/")
    if ":" in text:
        host, _, port_text = text.rpartition(":")
        try:
            return host or "127.0.0.1", int(port_text)
        except ValueError:
            return text, default_port
    return text, default_port


def terracotta_status():
    """只读检查官方核心安装/配置与运行状态，不拉起进程、不发网络请求。"""
    path = tc.component_path()
    core = core_man.status()
    return {
        "env": tc.COMPONENT_ENV,
        "component_configured": bool(path),
        "component_path": path,
        "component_exists": bool(path) and os.path.isfile(path),
        "auto_install": True,
        "core": core,
        "effective_exe": path or core["exe"],
        "running_port": tc.read_lock_port(tc.plugin_tmp())
                        or tc.read_lock_port(),
        "can_stop": tc.active_client_is_owned(),
    }


def start_host(world_ref="@dev", account_name="", vid=None,
               room_timeout=tc.ROOM_WAIT_TIMEOUT, on_state=None,
               player="", public_nodes=None):
    """房主：自动启动游戏并直接进存档 → 陶瓦开房 → 出两种联机码。

    room_code 是陶瓦官方房间码 U/...，可直接发给用 HMCL / PCL CE / FCL 的朋友；
    code 是 KCL 增强码 KCLMP1-...，KCL 之间用可自动带游戏版本与存档名。

    on_state(state_dict) 可选回调，把陶瓦状态机的中间状态实时报到界面。
    """
    world = world_select.find_by_ref(world_ref)
    if not world:
        return {"ok": False, "msg": "没找到存档，用 worlds 子命令看看有哪些"}
    vid = resolve_version(world, vid)
    if not vid:
        return {"ok": False, "msg": "无法确定游戏版本，请用 --vid 指定"}

    # 1) 自动启动游戏并直接进存档（--quickPlaySingleplayer）
    plan = lan.plan_host(world)
    launched = _launch_with_args(vid, plan.extra_game_args, account_name)
    if not launched.get("ok"):
        return dict(launched, steps=plan.steps)
    log("游戏已启动并直接进入存档「%s」，等待对局域网开放"
        % (world.get("name") or ""))

    # 2) 陶瓦开房：host-scanning 会扫描本机 MC 局域网端口
    client = None
    try:
        client = tc.ensure_running()
        # 只重置本插件自己拉起的实例，绝不干扰别人（如 HMCL）正在用的房间。
        if client.owned:
            client.reset()
        client.start_host(player=player, public_nodes=public_nodes)
        room = client.wait_host_room(timeout=room_timeout, on_state=on_state)
    except tc.TerracottaError as e:
        return {"ok": False, "msg": str(e), "steps": plan.steps,
                "pid": launched.get("pid"), "note": plan.note}

    # 3) 生成两种联机码
    payload = code_mod.build_kcl_payload(
        room, world=world, url="127.0.0.1", mc_version=vid)
    token = code_mod.encode_code(payload)
    world_select.mark_dev_world(world.get("dir"))
    log("陶瓦房间已就绪 room=%s，已生成官方房间码与 KCL 增强码" % room)
    return {
        "ok": True,
        "room_code": room,
        "code": token,
        "pretty_code": code_mod.pretty_code(token),
        "payload": payload,
        "network": code_mod.room_network_info(room),
        "world": world.get("name"),
        "version": vid,
        "pid": launched.get("pid"),
        "terracotta_port": client.port,
        "steps": plan.steps,
        "note": ("官方房间码发给用 HMCL / PCL CE / FCL 的朋友；"
                 "KCL 增强码发给同样用 KCL 的朋友，可自动带游戏版本与存档名。"),
    }


def start_guest(code, account_name="", vid=None,
                room_timeout=tc.ROOM_WAIT_TIMEOUT, on_state=None,
                player="", public_nodes=None):
    """客人：解析官方房间码 / KCL 增强码 → 陶瓦加入 → 自动启动游戏并连入。

    游戏版本优先取命令行 --vid，其次取 KCL 增强码里的 mc 字段，
    最后回退到本体已安装版本列表第一条。
    """
    try:
        info = code_mod.unwrap_code(code)
    except code_mod.CodeError as e:
        return {"ok": False, "msg": str(e)}

    room = info["room"]
    if not room:
        return {"ok": False, "msg": "KCL 增强码里没有陶瓦房间码（room 字段为空）"}
    if not code_mod.is_room_code(room):
        return {"ok": False, "msg": "增强码里的陶瓦房间码无效：%s" % room}

    vid = vid or info.get("mc") or ""
    if not vid:
        vid = resolve_version(None, None)
    if not vid:
        return {"ok": False, "msg": "无法确定游戏版本，请用 --vid 指定"}

    # 陶瓦加入 → guest-ok 给出客人本地映射地址
    client = None
    try:
        client = tc.ensure_running()
        if client.owned:
            client.reset()
        client.join(room, player=player, public_nodes=public_nodes)
        url = client.wait_guest_url(timeout=room_timeout, on_state=on_state)
    except tc.TerracottaError as e:
        return {"ok": False, "msg": str(e)}

    # 用陶瓦给的本地地址自动启动游戏并连入（--quickPlayMultiplayer）
    host, port = _split_target(url)
    plan = lan.plan_guest({"h": host, "p": port, "mc": vid})
    launched = _launch_with_args(vid, plan.extra_game_args, account_name)
    if not launched.get("ok"):
        return dict(launched, room=room, steps=plan.steps, note=plan.note)
    log("客人已按房间码 %s 连入 %s:%s（版本 %s）" % (room, host, port, vid))
    return {
        "ok": True,
        "room": room,
        "kind": info["kind"],
        "url": url,
        "address": host,
        "port": port,
        "version": vid,
        "world": info.get("world") or "",
        "pid": launched.get("pid"),
        "terracotta_port": client.port,
        "steps": plan.steps,
        "note": plan.note or "游戏已自动启动并连入陶瓦房间",
    }


def status():
    """给界面/排障用的一行概览，不触发任何网络探测、不拉起组件。"""
    return {
        "plugin": "kcl-multiplayer",
        "version": PLUGIN_VERSION,
        "channel": "Terracotta | 陶瓦联机（官方本地 HTTP API）",
        "terracotta": terracotta_status(),
        "dev_worlds": [w.get("name") for w in world_select.dev_worlds()],
    }
