"""独立命令行入口：不接界面也能完整跑通陶瓦联机流程。

在 KCL 根目录：py -3 -m plugins.multiplayer.cli --help
"""

import argparse
import json
import os
import sys

from . import code as code_mod
from . import core_manager as core_man
from . import orchestrator, world_select
from . import terracotta as tc
from .providers import registry


def _reconfigure_stdout():
    """Windows 控制台默认 cp1252，中文输出会直接炸。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _print(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _set_component(args):
    """命令行 --terracotta-path 等价于环境变量 KCL_TERRACOTTA_PATH。"""
    path = getattr(args, "terracotta_path", "") or ""
    if path:
        os.environ[tc.COMPONENT_ENV] = path


def _add_channel_args(p):
    p.add_argument("--terracotta-path", default="",
                   help="陶瓦官方组件路径（等同环境变量 %s）" % tc.COMPONENT_ENV)
    p.add_argument("--public-node", action="append", default=[],
                   help="自定义 EasyTier 公共节点，可重复指定")
    p.add_argument("--player", default="", help="游戏内玩家名（可选）")
    p.add_argument("--room-timeout", type=int, default=tc.ROOM_WAIT_TIMEOUT,
                   help="等待陶瓦房间就绪的秒数，默认 %d" % tc.ROOM_WAIT_TIMEOUT)


def build_parser():
    p = argparse.ArgumentParser(prog="plugins.multiplayer",
                                description="KCL 联机插件 · 陶瓦直连")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("status", help="插件概览与陶瓦组件状态（只读）")
    sub.add_parser("providers", help="列出保留的扩展 provider 结构")
    sub.add_parser("worlds", help="列出存档（只读调用 world.list_worlds）")
    sub.add_parser("dev-worlds", help="列出标记为局域网开发中的存档")

    hp = sub.add_parser(
        "host", help="自动启动游戏并进存档，陶瓦开房，出两种联机码")
    hp.add_argument("world", nargs="?", default="@dev", help="存档引用，默认 @dev")
    hp.add_argument("--account", default="", help="账户名，留空用当前账户")
    hp.add_argument("--vid", default="", help="版本 id，留空自动判断")
    _add_channel_args(hp)

    gp = sub.add_parser("guest", help="按 U/... 官方房间码或 KCLMP1-... 增强码加入")
    gp.add_argument("code", help="陶瓦房间码 U/... 或 KCL 增强码 KCLMP1-...")
    gp.add_argument("--account", default="", help="账户名，留空用当前账户")
    gp.add_argument("--vid", default="", help="版本 id，留空按联机码判断")
    _add_channel_args(gp)

    cp = sub.add_parser("core", help="官方核心：状态 / 自动安装 / 离线导入 / 检查更新")
    cp.add_argument("--install", action="store_true", help="自动下载并安装官方核心")
    cp.add_argument("--import", dest="import_file", default="",
                    help="从本地官方 .tar.gz 离线导入（不联网）")
    cp.add_argument("--check", action="store_true", help="只读检查官方最新版本")
    cp.add_argument("--force", action="store_true", help="忽略已安装，强制重装")
    cp.add_argument("--tag", default="", help="指定 release tag，如 v0.4.2")

    pr = sub.add_parser("probe", help="检查陶瓦官方组件能否启动（排障用）")
    pr.add_argument("--terracotta-path", default="",
                    help="陶瓦官方组件路径（等同环境变量 %s）" % tc.COMPONENT_ENV)
    pr.add_argument("--close", action="store_true",
                    help="检查完优雅关闭本插件自己拉起的组件")
    pr.add_argument("--no-auto", action="store_true",
                    help="不自动安装核心，仅检查已配置/已安装的核心")

    dp = sub.add_parser("decode", help="查看官方房间码或 KCL 增强码内容")
    dp.add_argument("code")

    ep = sub.add_parser("encode", help="把陶瓦官方房间码包成 KCL 增强码")
    ep.add_argument("--room", required=True, help="陶瓦官方房间码 U/XXXX-XXXX-XXXX-XXXX")
    ep.add_argument("--world", default="", help="存档显示名")
    ep.add_argument("--folder", default="", help="存档文件夹名")
    ep.add_argument("--mc", default="", help="游戏版本，如 1.20.1")
    ep.add_argument("--url", default="127.0.0.1", help="备用直连地址（仅备注）")
    return p


def main(argv=None):
    _reconfigure_stdout()
    args = build_parser().parse_args(argv)
    cmd = args.cmd

    if cmd == "status":
        _print(orchestrator.status())
    elif cmd == "providers":
        _print(registry.provider_summary())
    elif cmd == "worlds":
        _print(world_select.list_worlds())
    elif cmd == "dev-worlds":
        _print(world_select.dev_worlds())
    elif cmd == "host":
        _set_component(args)
        _print(orchestrator.start_host(
            world_ref=args.world, account_name=args.account,
            vid=args.vid or None, room_timeout=args.room_timeout,
            player=args.player, public_nodes=args.public_node or None))
    elif cmd == "guest":
        _set_component(args)
        _print(orchestrator.start_guest(
            code=args.code, account_name=args.account, vid=args.vid or None,
            room_timeout=args.room_timeout, player=args.player,
            public_nodes=args.public_node or None))
    elif cmd == "core":
        def prog(info):
            print("[core] %-9s %3s%%  %s" % (
                info.get("phase", ""), info.get("percent", 0),
                info.get("message", "")))
        try:
            if args.check:
                _print(core_man.check_update())
            elif args.import_file:
                _print(core_man.install_from_file(args.import_file,
                                                  on_progress=prog))
            elif args.install or args.force:
                _print(core_man.install(tag=args.tag or None,
                                        force=args.force, on_progress=prog))
            else:
                _print(core_man.status())
        except core_man.CoreError as e:
            _print({"ok": False, "msg": str(e),
                    "hint": "可用 core --install 自动安装，或 core --import 离线导入"})
    elif cmd == "probe":
        _set_component(args)
        try:
            client = tc.ensure_running(auto_install=not args.no_auto)
            meta = client.meta()
            result = {"ok": True, "port": client.port,
                      "owned": client.owned, "meta": meta}
            if args.close and client.owned:
                client.shutdown()
                result["closed"] = True
            _print(result)
        except tc.TerracottaError as e:
            _print({"ok": False, "msg": str(e), "env": tc.COMPONENT_ENV,
                    "hint": "可用 core --install 自动安装官方核心，或配置 KCL_TERRACOTTA_PATH"})
    elif cmd == "decode":
        try:
            info = code_mod.unwrap_code(args.code)
            out = {
                "ok": True, "kind": info["kind"], "room": info["room"],
                "mc": info["mc"], "world": info["world"],
                "provider": info["provider"], "url": info["url"],
            }
            if info["payload"]:
                out["payload"] = info["payload"]
                out["age_seconds"] = code_mod.age_seconds(info["payload"])
            if info["room"] and code_mod.is_room_code(info["room"]):
                out["network"] = code_mod.room_network_info(info["room"])
            _print(out)
        except code_mod.CodeError as e:
            _print({"ok": False, "msg": str(e)})
    elif cmd == "encode":
        try:
            room = code_mod.validate_room_code(args.room)
        except code_mod.CodeError as e:
            _print({"ok": False, "msg": str(e)})
            return 0
        world = None
        if args.folder:
            world = {"folder": args.folder,
                     "name": args.world or args.folder,
                     "version": args.mc}
        payload = code_mod.build_kcl_payload(
            room, world=world, url=args.url,
            mc_version=args.mc, name=args.world)
        token = code_mod.encode_code(payload)
        _print({"ok": True, "room_code": room, "code": token,
                "pretty_code": code_mod.pretty_code(token),
                "payload": payload})
    else:
        build_parser().print_help()
    return 0


if __name__ == "__main__":
    main()
