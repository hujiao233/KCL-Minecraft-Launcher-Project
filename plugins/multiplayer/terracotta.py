"""Terracotta | 陶瓦联机 官方组件客户端。

依据官方文档 sites/docs/http-api.md(v0.4.2)与 sites/docs/internal-protocol.md:
  - 官方组件以 `terracotta --hmcl <file>` 启动, HTTP 端口以 {"port": N} 写入该文件
    (先写 <file>.tmp 再改名, 保证读到的永远是完整内容)。
  - HTTP 只监听 127.0.0.1, 无鉴权、无 CORS, 必须由启动器进程在后端调用。
  - 所有接口均为 GET; /state 是状态机, 每次变化 index 单调递增。
  - 房主调用 /state/scanning 开房, 加入方调用 /state/guesting 加入。

官方二进制由 core_manager 在首次使用时下载/校验/解压到插件自有目录,
用户也可用 KCL_TERRACOTTA_PATH 显式指定自备的核心, 显式配置优先。

许可声明(AGPL-3.0-or-later 例外):本模块**不打包、不链接、不修改**官方二进制,
仅通过官方提供的 HTTP 进程间通信接口与未修改的官方程序交互。按上游要求,
使用本插件的界面明显处须标识 "Terracotta | 陶瓦联机 © Burning_TNT" 版权信息。
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

from . import core_manager as core_man
from .logger import log

COMPONENT_ENV = "KCL_TERRACOTTA_PATH"
DEFAULT_TIMEOUT = 5
POLL_INTERVAL = 0.5
PORT_WAIT_TIMEOUT = 12   # 官方 --hmcl 主进程最长等 8 秒, 这里留余量
ROOM_WAIT_TIMEOUT = 180  # 打洞 / 扫描 MC 端口可能较慢

# 本插件自己拉起的实例登记在这里，供界面「结束房间」主动停止。
# 只登记 owned=True 的实例，绝不碰 HMCL / PCL CE 等别人开的陶瓦。
_ACTIVE_CLIENT = None

HOST_OK = "host-ok"
GUEST_OK = "guest-ok"
EXCEPTION = "exception"


class TerracottaError(Exception):
    """陶瓦组件不可用或调用失败, 消息可直接展示给用户。"""


def component_path():
    """用户显式配置的核心路径, 优先级高于插件自动安装的核心。"""
    return os.environ.get(COMPONENT_ENV, "").strip()


def plugin_tmp():
    """本插件专用的 TEMP 目录。

    官方核心用全局互斥锁保证同一时间只有一个主实例(HMCL 的集成也依赖它)。
    把子进程的 TMP/TEMP/TMPDIR 指到这里, 就能拿到独立主实例、日志也落在
    插件自己的目录里, 不会退化成 secondary mode, 也不干扰 HMCL 开的陶瓦。
    """
    d = os.path.join(core_man.data_dir(), "tmp")
    os.makedirs(d, exist_ok=True)
    return d


def launch_modes():
    """官方「把端口写进文件」的启动模式。

    官方 http-api.md(v0.4.2) 记录的是 --hmcl；Windows 下 --hmcl 是引导模式
    (fork 出真正的工作进程)。同版本的集成实践用 --hmcl2 直接作为工作进程,
    且不会触发无参启动时的 open::that() 浏览器行为。因此 Windows 先试
    --hmcl2、失败自动回退 --hmcl；其它平台沿用官方文档的 --hmcl。
    """
    return ("--hmcl2", "--hmcl") if sys.platform == "win32" else ("--hmcl",)


def _http_get(port, path, params=None, timeout=DEFAULT_TIMEOUT):
    """GET 本机回环接口; 显式绕开系统代理, 否则 127.0.0.1 会被 HTTP_PROXY 劫持。"""
    url = "http://127.0.0.1:%d%s" % (int(port), path)
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(url, headers={
        "User-Agent": "KCL-Multiplayer/0.3.0 (+Terracotta integration)",
    })
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "ignore")
    except Exception as e:  # noqa: BLE001
        raise TerracottaError("请求 %s 失败: %s" % (path, e))


def _json_get(port, path, params=None, timeout=DEFAULT_TIMEOUT):
    status, text = _http_get(port, path, params, timeout)
    if status < 200 or status >= 300:
        raise TerracottaError("%s 返回 HTTP %d" % (path, status))
    try:
        return json.loads(text)
    except Exception as e:  # noqa: BLE001
        raise TerracottaError("%s 返回的不是 JSON: %s" % (path, e))


def read_lock_port(base=None):
    """已有实例会写 2 字节大端端口到 terracotta.lock; 有则复用, 不重复拉起进程。

    base 省略时查系统临时目录(HMCL / PCL CE 等开的实例)；
    传入插件 TEMP 目录时可查本插件自己拉起的实例。
    """
    base = os.path.join(base or tempfile.gettempdir(), "terracotta")
    path = os.path.join(base, "terracotta.lock")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            raw = f.read(2)
        if len(raw) != 2:
            return None
        return int.from_bytes(raw, "big")
    except Exception as e:  # noqa: BLE001
        log("读取 terracotta.lock 失败: %s" % e)
        return None


class TerracottaClient:
    """与一个正在运行的官方组件对话。"""

    def __init__(self, port, owned=False, process=None, workdir=""):
        self.port = int(port)
        self.owned = owned          # 是否由本插件拉起(决定要不要负责退出)
        self.process = process
        self.workdir = workdir
        self._max_index = -1

    def meta(self):
        return _json_get(self.port, "/meta")

    def state(self):
        """返回 (是否新状态, 状态 dict); 用 index 去重, 忽略陈旧响应。"""
        data = _json_get(self.port, "/state", timeout=DEFAULT_TIMEOUT)
        index = int(data.get("index") or 0)
        fresh = index > self._max_index
        if fresh:
            self._max_index = index
        return fresh, data

    def reset(self):
        """回到待机, 便于下次开房/加入。"""
        _http_get(self.port, "/state/ide")
        self._max_index = -1
        log("陶瓦状态已重置为 waiting")

    def start_host(self, player="", room=None, public_nodes=None):
        """房主开房。room 省略时由官方自动生成。"""
        params = {}
        if room:
            params["room"] = room
        if player:
            params["player"] = player
        if public_nodes:
            params["public_nodes"] = list(public_nodes)
        _http_get(self.port, "/state/scanning", params)
        log("已请求陶瓦开房(房主)")

    def join(self, room, player="", public_nodes=None):
        """加入方按房间码加入; 格式错或状态不对时官方返回 400。"""
        params = {"room": room}
        if player:
            params["player"] = player
        if public_nodes:
            params["public_nodes"] = list(public_nodes)
        try:
            _http_get(self.port, "/state/guesting", params)
        except TerracottaError as e:
            raise TerracottaError("加入房间失败, 检查房间码是否正确: %s" % e)
        log("已请求陶瓦加入房间 %s" % room)

    def wait_for(self, target_states, timeout=ROOM_WAIT_TIMEOUT, on_state=None):
        """轮询状态机直到进入目标状态; 遇到 exception 立刻抛出中文原因。

        on_state(state_dict) 可选回调, 用于把中间状态实时报到界面。
        """
        end = time.time() + max(0, timeout)
        last = ""
        while time.time() < end:
            fresh, data = self.state()
            name = str(data.get("state") or "")
            if fresh and name != last:
                log("陶瓦状态: %s" % name)
                last = name
            if fresh and on_state:
                on_state(data)
            if name in target_states:
                return data
            if name == EXCEPTION:
                raise TerracottaError(_exception_msg(data))
            time.sleep(POLL_INTERVAL)
        raise TerracottaError("等待陶瓦状态超时(最后状态: %s)" % (last or "未知"))

    def wait_host_room(self, timeout=ROOM_WAIT_TIMEOUT, on_state=None):
        data = self.wait_for((HOST_OK,), timeout, on_state)
        room = str(data.get("room") or "")
        if not room:
            raise TerracottaError("陶瓦已进入 host-ok 但没给房间码")
        return room

    def wait_guest_url(self, timeout=ROOM_WAIT_TIMEOUT, on_state=None):
        data = self.wait_for((GUEST_OK,), timeout, on_state)
        return str(data.get("url") or "127.0.0.1")

    def shutdown(self):
        """优雅退出官方组件; 只对本插件拉起的实例生效, 不误杀别人开的。

        先请求官方 /panic?peaceful=true；若进程仍没退出，再 terminate 兜底，
        保证界面「结束房间」真的能关掉进程。
        """
        if not self.owned:
            log("陶瓦由其它程序启动, 不主动关闭")
            return
        try:
            _http_get(self.port, "/panic", {"peaceful": "true"})
            log("已请求陶瓦优雅退出")
        except TerracottaError as e:
            log("关闭陶瓦失败(可能已退出): %s" % e)
        # /panic 是异步的，给一点时间；没退就强制结束本插件拉起的子进程。
        proc = getattr(self, "process", None)
        if proc is not None:
            try:
                proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                _safe_kill(proc)
                log("陶瓦未响应优雅退出，已强制结束进程 pid=%s" % getattr(proc, "pid", "?"))
        _forget_active(self)


EXCEPTION_MESSAGES = {
    0: "无法连接房主(房间已关闭或网络不稳定)",
    1: "与房主的连接中断",
    2: "加入方 EasyTier 崩溃",
    3: "房主 EasyTier 崩溃",
    4: "房主端 Minecraft 服务器失联(房主退出存档, 房间自动关闭)",
    5: "脚手架协议错误(请向陶瓦开发者反馈)",
}


def _exception_msg(data):
    code = data.get("type")
    try:
        code = int(code)
    except (TypeError, ValueError):
        code = -1
    return "陶瓦异常: %s" % EXCEPTION_MESSAGES.get(code, "未知错误(type=%s)" % code)


def _spawn(exe, mode, portfile, log_file):
    """按官方集成模式拉起核心; TMP/TEMP 隔离到插件目录。"""
    env = os.environ.copy()
    tmp = plugin_tmp()
    env["TMP"] = env["TEMP"] = env["TMPDIR"] = tmp
    with open(log_file, "w", encoding="utf-8") as lf:
        return subprocess.Popen(
            [exe, mode, portfile],
            stdout=lf, stderr=subprocess.STDOUT,
            cwd=os.path.dirname(os.path.abspath(exe)),
            env=env,
        )


def _wait_port(proc, portfile, timeout, log_file):
    end = time.time() + max(0, timeout)
    while time.time() < end:
        if os.path.isfile(portfile):
            try:
                with open(portfile, "r", encoding="utf-8") as f:
                    return int(json.load(f)["port"])
            except Exception as e:  # noqa: BLE001
                log("端口文件还没写完, 继续等: %s" % e)
        if proc.poll() is not None:
            raise TerracottaError("陶瓦组件提前退出(返回码 %s), 详情见 %s"
                                  % (proc.returncode, log_file))
        time.sleep(0.2)
    raise TerracottaError("等待陶瓦端口文件超时, 详情见 %s" % log_file)


def _safe_kill(proc):
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001
        pass


def _remember_active(client):
    """登记本插件拉起的实例，供界面主动停止。"""
    global _ACTIVE_CLIENT
    if client is not None and getattr(client, "owned", False):
        _ACTIVE_CLIENT = client
        log("登记可停止的陶瓦实例 port=%s" % client.port)


def _forget_active(client):
    """实例退出时清掉登记，避免界面停止的是一个已死实例。"""
    global _ACTIVE_CLIENT
    if _ACTIVE_CLIENT is client:
        _ACTIVE_CLIENT = None


def active_client_is_owned():
    """是否有本插件拉起、可由界面结束的陶瓦实例。"""
    return _ACTIVE_CLIENT is not None and getattr(_ACTIVE_CLIENT, "owned", False)


def has_stoppable_room():
    """是否有 KCL 自己开的、当前可结束的房间进程。

    内存里本插件拉起的实例，或插件 TEMP 目录 lock 指向且还能 /meta 的实例都算。
    系统全局 lock（HMCL / PCL CE 等别人开的）不算，绝不把它显示成可停止。
    """
    if _ACTIVE_CLIENT is not None:
        return True
    port = read_lock_port(plugin_tmp())
    if not port:
        return False
    try:
        TerracottaClient(port).meta()
        return True
    except TerracottaError:
        return False


def stop_active():
    """供界面「结束房间」调用：停掉 KCL 自己拉起的陶瓦进程。

    内存里本插件拉起的实例优先；界面重启过、或复用了上次残留实例时，
    退而用插件 TEMP 目录的 lock 找到进程。系统全局 lock（HMCL / PCL CE
    等别人开的）绝不动。返回 (ok, msg)。
    """
    global _ACTIVE_CLIENT
    client = _ACTIVE_CLIENT
    from_plugin_lock = False
    if client is None:
        port = read_lock_port(plugin_tmp())
        if not port:
            return True, "当前没有正在运行的联机房间进程"
        client = TerracottaClient(port, owned=True)
        from_plugin_lock = True
    if not from_plugin_lock and not getattr(client, "owned", False):
        return False, "当前房间由其它程序启动，不能在 KCL 里结束"
    port = client.port
    client.shutdown()
    if _ACTIVE_CLIENT is client:
        _ACTIVE_CLIENT = None
    log("界面已结束联机房间进程 port=%s" % port)
    return True, "已结束联机房间进程"


def _launch(exe, timeout):
    """逐个尝试官方集成模式, 任一成功即返回 client; 全失败汇总中文原因。"""
    errors = []
    for mode in launch_modes():
        workdir = tempfile.mkdtemp(prefix="kcl-tc-", dir=plugin_tmp())
        portfile = os.path.join(workdir, "port.json")
        log_file = os.path.join(workdir, "terracotta.log")
        log("拉起陶瓦组件: %s %s %s" % (exe, mode, portfile))
        proc = None
        try:
            proc = _spawn(exe, mode, portfile, log_file)
            port = _wait_port(proc, portfile, timeout, log_file)
        except Exception as e:  # noqa: BLE001
            if proc is not None:
                _safe_kill(proc)
            errors.append("%s: %s" % (mode, e))
            log("陶瓦 %s 启动失败, 尝试下一个模式: %s" % (mode, e))
            continue
        client = TerracottaClient(port, owned=True, process=proc, workdir=workdir)
        try:
            info = client.meta()
        except TerracottaError as e:
            errors.append("%s: /meta 不可用(%s)" % (mode, e))
            client.shutdown()
            continue
        log("陶瓦已就绪 port=%d version=%s mode=%s"
            % (port, info.get("version", "?"), mode))
        _remember_active(client)
        return client
    raise TerracottaError("陶瓦官方核心启动失败: %s"
                          % "；".join(errors or ["无可用启动模式"]))


def _reuse(port, where):
    try:
        client = TerracottaClient(port)
        client.meta()
        log("复用已运行的陶瓦实例 port=%d（%s）" % (port, where))
        return client
    except TerracottaError as e:
        log("已有陶瓦锁文件但连不上(%s), 改为重新拉起: %s" % (where, e))
        return None


def ensure_running(timeout=PORT_WAIT_TIMEOUT, auto_install=True,
                   on_progress=None, cancel=None):
    """拿到可用陶瓦实例: 复用已有 → 自动获取官方核心 → 按官方模式拉起。"""
    # 1) 先复用: 插件自己拉起的实例, 或 HMCL / PCL CE 开的实例
    for port, where in (
        (read_lock_port(plugin_tmp()), "插件实例"),
        (read_lock_port(), "系统实例"),
    ):
        if port:
            client = _reuse(port, where)
            if client:
                return client

    # 2) 显式配置优先, 没配置就自动安装官方核心
    exe = component_path()
    if exe:
        if not os.path.isfile(exe):
            raise TerracottaError("陶瓦组件文件不存在: %s" % exe)
    elif auto_install:
        try:
            exe = core_man.ensure_core(on_progress=on_progress, cancel=cancel)
        except core_man.CoreError as e:
            raise TerracottaError("陶瓦官方核心不可用: %s" % e)
        log("已自动获取陶瓦官方核心: %s" % exe)
    else:
        raise TerracottaError(
            "还没配置陶瓦组件, 且已关闭自动获取。请下载官方发行包并把路径设到 %s, "
            "或用 core install 自动安装" % COMPONENT_ENV)

    # 3) 按官方集成参数拉起
    return _launch(exe, timeout)
