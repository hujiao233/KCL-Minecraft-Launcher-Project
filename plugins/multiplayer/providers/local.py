"""本地局域网 provider：零依赖的默认方案。

用 UDP connect  trick 拿本机出口网卡的 LAN IP —— 这一步不真正发包，
只是让系统选一条路由，因此不需要外网、也不需要配置服务器地址。
同 WiFi 下另一台机器直接用这个 IP 联机。
"""

import socket

from ..logger import log
from .base import MultiplayerProvider, PeerInfo


class LocalLanProvider(MultiplayerProvider):
    id = "local"
    display_name = "本地局域网（无需第三方）"

    def is_available(self):
        return True

    def lan_ip(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))  # 只选路由，不发送任何数据
            return s.getsockname()[0]
        except Exception as e:  # noqa: BLE001
            log("探测局域网 IP 失败，回退到 127.0.0.1: %s" % e)
            return "127.0.0.1"
        finally:
            s.close()

    def ensure_ready(self, network_id=""):
        ip = self.lan_ip()
        log("本地局域网地址: %s" % ip)
        return PeerInfo(self.id, ip, str(network_id or ""),
                        "同一 WiFi/路由器下可直接连接", True)

    def setup_hint(self):
        return "确认双方连的是同一个路由器/WiFi；不同网络请选 ZeroTier 或 Tailscale。"
