"""蒲公英（PGY）接入口 —— 预留结构。

不同版本的蒲公英客户端命令行参数不统一，所以这里做成可配置：
用环境变量 KCL_MP_PGY_CLI 指定客户端可执行文件名（默认 pgyclient），
命令模板也集中成类属性，以后适配真实客户端只改这几行，不动别处。
默认不假装可用：没装客户端就返回 ok=False 并给出中文提示。
"""

import json
import os
import re
import shutil

from ..logger import log
from .base import MultiplayerProvider, PeerInfo, run_cmd


class P2PProvider(MultiplayerProvider):
    id = "p2p"
    display_name = "蒲公英（预留结构）"
    CLI_ENV = "KCL_MP_PGY_CLI"
    STATUS_ARGS = ["--json"]

    def cli(self):
        return os.environ.get(self.CLI_ENV) or "pgyclient"

    def is_available(self):
        return bool(shutil.which(self.cli()))

    def _parse(self, out):
        try:
            data = json.loads(out)
        except Exception:  # noqa: BLE001
            data = None
        if isinstance(data, dict):
            for key in ("ip", "virtual_ip", "address", "lan_ip"):
                val = data.get(key)
                if isinstance(val, str) and val.count(".") == 3:
                    return val
        # 文本兜底：从输出里找第一个非 127/169.254 的 IPv4
        for m in re.finditer(r"\b(\d+\.\d+\.\d+\.\d+)\b", out or ""):
            ip = m.group(1)
            if not ip.startswith(("127.", "169.254")) and ip != "0.0.0.0":
                return ip
        return None

    def ensure_ready(self, network_id=""):
        cli = self.cli()
        nid = str(network_id or "")
        if not self.is_available():
            return PeerInfo(self.id, network_id=nid,
                            detail="未找到蒲公英客户端，可通过环境变量 %s 指定" % self.CLI_ENV,
                            ok=False)
        rc, out, err = run_cmd([cli] + list(self.STATUS_ARGS), timeout=20)
        if rc != 0:
            return PeerInfo(self.id, network_id=nid,
                            detail="读取蒲公英状态失败: %s" % ((err or out).strip()[:200]),
                            ok=False)
        ip = self._parse(out)
        if not ip:
            return PeerInfo(self.id, network_id=nid,
                            detail="还没拿到蒲公英虚拟 IP，确认已组网", ok=False)
        log("蒲公英虚拟 IP: %s" % ip)
        return PeerInfo(self.id, ip, nid, "已接入蒲公英网络", True)

    def setup_hint(self):
        return "这是预留接入口：安装蒲公英客户端，并用 %s 指定其命令名。" % self.CLI_ENV
