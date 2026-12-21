"""遵循 KCL 开发守则的日志工具。

守则第四条要求：exe 是无控制台打包的，关键步骤必须写进日志，
否则出问题用户看不到任何原因。这里把日志路径做成可注入的，
测试时改到临时目录，运行时默认写回程序目录的 启动器日志.txt。
"""

import os
import sys
import time

_ENV_LOG = "KCL_MP_LOG"


def default_log_path():
    """返回默认日志文件路径；允许用环境变量覆盖（测试用）。"""
    override = os.environ.get(_ENV_LOG)
    if override:
        return os.path.abspath(override)
    # 本文件位于 <KCL>/plugins/multiplayer/logger.py，向上三层即 KCL 根目录。
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(root, "启动器日志.txt")


def log(msg, path=None):
    """追加一条带时间戳的日志；失败时退回 stderr，不静默吞掉。"""
    line = "[%s][KCL-MP] %s" % (time.strftime("%H:%M:%S"), msg)
    target = path or default_log_path()
    try:
        parent = os.path.dirname(os.path.abspath(target))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:  # noqa: BLE001
        # 日志本身失败不能中断功能，但必须留下痕迹，符合守则"不许静默继续"。
        try:
            sys.stderr.write(line + " <日志写入失败: %s>\n" % e)
        except Exception:  # noqa: BLE001
            pass
    return line
