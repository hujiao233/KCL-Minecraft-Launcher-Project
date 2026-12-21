"""ZeroTier 接入口。

读取本机 zerotier-cli 的状态，把虚拟 IP 交给联机码。
联机码里的 r 字段带网络 ID，客人输入后自动 join 同一网络。
"""

import json
import re
import shutil

from ..logger import log
from .base import MultiplayerProvider, PeerInfo, run_cmd


class ZeroTierProvider(MultiplayerProvider):
    id = "zerotier"
    display_name = "ZeroTier"

    def is_available(self):
        return bool(shutil.which("zerotier-cli"))

    def _parse_json(self, out):
        try:
            nets = json.loads(out)
        except Exception as e:  # noqa: BLE001
            log("zerotier listnetworks 不是 JSON，改用文本解析: %s" % e)
            return None
        if not isinstance(nets, list):
            return None
        for net in nets:
            if not isinstance(net, dict):
                continue
            status = str(net.get("status") or "")
            if status and status.lower() != "ok":
                continue
            for addr in (net.get("assignedAddresses") or []):
                ip = str(addr).split("/")[0]
                if ip and not ip.startswith("169.254") and ip != "0.0.0.0":
                    return ip
        return None

    def _parse_text(self, out):
        # 兼容老版本输出：200 listnetworks <id> <name> <mac> <status> ...
        for line in (out or "").splitlines():
            parts = line.split()
            if len(parts) >= 6 and parts[0] == "200" and parts[4].lower() == "ok":
                for tok in parts[6:]:
                    ip = tok.split("/")[0]
                    if re.match(r"^\d+\.\d+\.\d+\.\d+$", ip) and not ip.startswith("169.254"):
                        return ip
        return None

    def ensure_ready(self, network_id=""):
        if not self.is_available():
            return PeerInfo(self.id, network_id=str(network_id or ""),
                            detail="未安装 zerotier-cli", ok=False)
        nid = str(network_id or "").strip()
        if nid and not re.fullmatch(r"[0-9a-fA-F]{16}", nid):
            return PeerInfo(self.id, network_id=nid,
                            detail="ZeroTier 网络 ID 应为 16 位十六进制字符", ok=False)
        if nid:
            log("加入 ZeroTier 网络: %s" % nid)
            rc, out, err = run_cmd(["zerotier-cli", "join", nid], timeout=20)
            if rc != 0:
                return PeerInfo(self.id, network_id=nid,
                                detail="加入网络失败: %s" % ((err or out).strip()[:200]),
                                ok=False)
        rc, out, err = run_cmd(["zerotier-cli", "listnetworks", "-j"], timeout=20)
        if rc != 0:
            rc, out, err = run_cmd(["zerotier-cli", "listnetworks"], timeout=20)
        if rc != 0:
            return PeerInfo(self.id, network_id=nid,
                            detail="读取网络状态失败: %s" % ((err or out).strip()[:200]),
                            ok=False)
        ip = self._parse_json(out) or self._parse_text(out)
        if not ip:
            return PeerInfo(self.id, network_id=nid,
                            detail="还没拿到虚拟 IP，确认网络已批准本机加入", ok=False)
        log("ZeroTier 虚拟 IP: %s" % ip)
        return PeerInfo(self.id, ip, nid, "已接入 ZeroTier", True)

    def setup_hint(self):
        return "安装 ZeroTier 客户端，加入或创建一个网络，把 16 位网络 ID 填进联机码。"
