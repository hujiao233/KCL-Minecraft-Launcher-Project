"""局域网开房 / 连线的动作规划与端口探测。

把「进存档、开局域网、连主机」拆成可测试的纯函数，
编排层只负责调用，不在这里碰 KCL 本体。
"""

import re
import socket
import time
from dataclasses import dataclass, field

from .logger import log


@dataclass
class LanPlan:
    """给编排层的一组启动附加参数 + 给用户看的操作步骤。"""

    mode: str
    extra_game_args: list = field(default_factory=list)
    steps: list = field(default_factory=list)
    note: str = ""


def version_tuple(v):
    """从 '1.20.1' / '1.21' 里取出 (1, 20)；取不到返回 (0, 0)。"""
    m = re.match(r"(\d+)\.(\d+)", str(v or ""))
    if not m:
        return (0, 0)
    return (int(m.group(1)), int(m.group(2)))


def supports_quickplay(v):
    """Quick Play 参数从 1.20 起才有；老版本要退化成手动步骤。"""
    return version_tuple(v) >= (1, 20)


def plan_host(world):
    """主机：自动启动并直接进存档，用户只需按 Esc 开一次局域网。

    陶瓦的 host-scanning 会扫描本机 MC 局域网端口，扫到后即 host-ok
    并给出官方房间码，所以这里不再自己探测端口生成码。
    """
    mc = (world or {}).get("version") or ""
    folder = str((world or {}).get("folder") or "")
    if supports_quickplay(mc):
        return LanPlan(
            mode="quickplay-singleplayer",
            extra_game_args=["--quickPlaySingleplayer", folder],
            steps=[
                "游戏会自动启动并直接进入存档「%s」"
                % ((world or {}).get("name") or folder),
                "在游戏里按 Esc → 对局域网开放 → 确定（端口保持默认）",
                "陶瓦 host-scanning 扫描到端口后，自动生成官方房间码",
            ],
        )
    return LanPlan(
        mode="manual",
        steps=[
            "启动后在主菜单选「单人游戏」→ 打开存档",
            "按 Esc → 对局域网开放 → 确定",
            "陶瓦扫描到端口后生成官方房间码",
        ],
        note="该版本不支持 Quick Play，需要手动进存档",
    )


def plan_guest(payload):
    """客人：优先用 --quickPlayMultiplayer 自动连；老版本给手动地址。"""
    host = str((payload or {}).get("h") or "")
    port = (payload or {}).get("p")
    target = "%s:%s" % (host, port)
    mc = str((payload or {}).get("mc") or "")
    if not mc or supports_quickplay(mc):
        note = "" if mc else "联机码未标注游戏版本，按 1.20+ 处理"
        return LanPlan(
            mode="quickplay-multiplayer",
            extra_game_args=["--quickPlayMultiplayer", target],
            steps=["游戏会自动启动并连入陶瓦本地映射地址 %s" % target],
            note=note,
        )
    return LanPlan(
        mode="manual",
        steps=["进入「多人游戏」→ 添加服务器 → 地址填 %s" % target],
        note="该版本不支持 Quick Play，需要手动输入地址",
    )


def probe_port(host, port, timeout=1.0):
    """探测主机端口是否有人在听。只是 TCP 握手，不开新服务。"""
    try:
        s = socket.create_connection((str(host), int(port)), timeout)
        s.close()
        return True
    except Exception as e:  # noqa: BLE001
        log("探测 %s:%s 失败: %s" % (host, port, e))
        return False


def discover_port(host, start=25565, span=12):
    """MC 局域网端口从 25565 起递增；扫描一小段即可覆盖绝大多数情况。"""
    for port in range(start, start + span):
        if probe_port(host, port, 0.4):
            return port
    return None


def wait_for_port(host, port=None, timeout=90, interval=1.5):
    """等用户点完「对局域网开放」。找到端口就返回，超时返回 None。"""
    log("等待局域网端口就绪 host=%s port=%s timeout=%s" % (host, port, timeout))
    end = time.time() + max(0, timeout)
    while time.time() < end:
        if port:
            got = probe_port(host, port, 1.0)
            if got:
                log("局域网端口已就绪: %s:%s" % (host, port))
                return int(port)
        else:
            found = discover_port(host)
            if found:
                log("发现局域网端口: %s:%s" % (host, found))
                return found
        time.sleep(interval)
    log("等待局域网端口超时: %s:%s" % (host, port))
    return None
