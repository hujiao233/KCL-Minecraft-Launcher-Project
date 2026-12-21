"""provider 注册表。

新增联机方式不需要改任何现有文件：写好 provider 后调用 register() 即可。
这也是"不越界"的关键 —— 别人要扩展，只加自己的文件。
"""

from ..logger import log
from .base import MultiplayerProvider
from .local import LocalLanProvider
from .p2p import P2PProvider
from .tailscale import TailscaleProvider
from .zerotier import ZeroTierProvider

_PROVIDERS = {}
_BOOTSTRAPPING = True  # 导入时不要写用户日志，避免测试收集阶段产生副作用


def register(provider):
    """注册一个 provider（可用子类实例覆盖同 id 的内置实现）。"""
    if not isinstance(provider, MultiplayerProvider):
        raise TypeError("provider 必须继承 MultiplayerProvider")
    if not provider.id:
        raise ValueError("provider 必须有 id")
    _PROVIDERS[provider.id] = provider
    if not _BOOTSTRAPPING:
        log("注册联机 provider: %s" % provider.id)


def _bootstrap():
    global _BOOTSTRAPPING
    for cls in (LocalLanProvider, ZeroTierProvider, TailscaleProvider, P2PProvider):
        register(cls())
    _BOOTSTRAPPING = False


_bootstrap()


def get_provider(provider_id):
    pid = str(provider_id or "local")
    provider = _PROVIDERS.get(pid)
    if provider is None:
        raise KeyError("未知的联机方式: %s" % pid)
    return provider


def all_providers():
    """返回 id -> provider 的快照，避免外部直接改内部字典。"""
    return dict(_PROVIDERS)


def provider_summary():
    return [p.describe() for p in _PROVIDERS.values()]
