"""Tailscale 接入口。

不把 auth key 写进联机码（那是密钥，守则禁止提交/传播）。
双方事先登录同一个 tailnet，本 provider 只负责读出自己的 Tailscale IP。
"""

import json
import shutil

from ..logger import log
from .base import MultiplayerProvider, PeerInfo, run_cmd


class TailscaleProvider(MultiplayerProvider):
    id = "tailscale"
    display_name = "Tailscale"

    def is_available(self):
        return bool(shutil.which("tailscale"))

    def ensure_ready(self, network_id=""):
        if not self.is_available():
            return PeerInfo(self.id, network_id=str(network_id or ""),
                            detail="未安装 tailscale 命令行工具", ok=False)
        rc, out, err = run_cmd(["tailscale", "status", "--json"], timeout=20)
        if rc != 0:
            return PeerInfo(self.id, network_id=str(network_id or ""),
                            detail="读取 Tailscale 状态失败，请先运行 tailscale up 登录: %s"
                                   % ((err or out).strip()[:200]), ok=False)
        try:
            data = json.loads(out)
            ips = ((data.get("Self") or {}).get("TailscaleIPs") or [])
        except Exception as e:  # noqa: BLE001
            log("解析 tailscale 状态失败: %s" % e)
            return PeerInfo(self.id, detail="Tailscale 状态解析失败", ok=False)
        ip = ""
        for candidate in ips:
            if ":" not in str(candidate) and str(candidate) != "0.0.0.0":
                ip = str(candidate)
                break
        if not ip:
            return PeerInfo(self.id, detail="本机还没有 Tailscale IPv4 地址", ok=False)
        log("Tailscale 地址: %s" % ip)
        return PeerInfo(self.id, ip, str(network_id or ""),
                        "已登录 tailnet（联机码不含密钥）", True)

    def setup_hint(self):
        return "安装 Tailscale 并登录，确保双方在同一 tailnet；联机码里不会带任何密钥。"
