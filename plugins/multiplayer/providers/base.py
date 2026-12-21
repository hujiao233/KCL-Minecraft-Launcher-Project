"""第三方联机 provider 的抽象层。

为什么要有这层：用户要求"哪怕直接接第三方联机也要做出个结构"。
把「怎么拿到这台机器在虚拟局域网里的 IP」抽象成统一接口，
以后任何人想接新的组网工具，只要新增一个文件并在 registry 注册，
不用碰本插件其它代码，更不用碰 KCL 本体。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..logger import log


@dataclass
class PeerInfo:
    """provider 握手结果。ok=False 时 detail 里是可直接展示的中文原因。"""

    provider: str
    address: str = ""
    network_id: str = ""
    detail: str = ""
    ok: bool = True


def run_cmd(cmd, timeout=15):
    """统一执行外部命令：capture_output + decode，符合守则第三条与第四条。

    返回 (returncode, stdout_text, stderr_text)，失败原因会写日志。
    """
    import subprocess
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        out = (p.stdout or b"").decode("utf-8", "ignore")
        err = (p.stderr or b"").decode("utf-8", "ignore")
        return p.returncode, out, err
    except FileNotFoundError as e:
        log("命令不存在: %s (%s)" % (" ".join(cmd), e))
        return 127, "", str(e)
    except subprocess.TimeoutExpired as e:
        log("命令超时: %s" % " ".join(cmd))
        return 124, "", str(e)
    except Exception as e:  # noqa: BLE001
        log("命令执行失败: %s (%s)" % (" ".join(cmd), e))
        return 1, "", str(e)


class MultiplayerProvider(ABC):
    """所有联机方式必须实现的接口。"""

    id = ""
    display_name = ""

    @abstractmethod
    def is_available(self):
        """本机是否具备使用条件（客户端已装/已登录）。"""

    @abstractmethod
    def ensure_ready(self, network_id=""):
        """确保本机已接入网络，返回 PeerInfo。

        network_id 对 ZeroTier 是网络 ID；对其它 provider 可忽略或作备注。
        """

    def join_by_code(self, payload):
        """客人按联机码加入；默认直接用码里的网络 ID 调 ensure_ready。"""
        return self.ensure_ready(str((payload or {}).get("r") or ""))

    def disconnect(self):
        """断开本机接入；默认无副作用，由需要清理的 provider 覆盖。"""
        return None

    def setup_hint(self):
        """给用户看的配置提示，available=False 时展示。"""
        return ""

    def describe(self):
        return {
            "id": self.id,
            "display_name": self.display_name,
            "available": bool(self.is_available()),
            "hint": self.setup_hint(),
        }
