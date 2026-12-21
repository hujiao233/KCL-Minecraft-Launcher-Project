"""联机 provider 包。

对外只暴露 registry；具体实现按需 import，避免加载时探测外部命令。
"""

from .base import MultiplayerProvider, PeerInfo
from .registry import all_providers, get_provider, provider_summary, register

__all__ = [
    "MultiplayerProvider", "PeerInfo",
    "get_provider", "all_providers", "provider_summary", "register",
]
