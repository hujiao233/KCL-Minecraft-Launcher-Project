"""Terracotta | 陶瓦联机 官方核心管理器（插件自有新增文件）。

职责：
  1. 首次联网获取官方发行包（GitHub Releases + 加速镜像自动切换）；
  2. SHA-256 校验（优先用 GitHub API 的 digest，另有内置已知指纹兜底）；
  3. 用标准库解压 .tar.gz，落到插件自有目录并写 manifest.json；
  4. 支持从本地 .tar.gz 离线导入，全程可上报进度、可取消；
  5. 给 terracotta.ensure_running() 提供可执行文件，不再要求用户手填路径。

许可边界：只做「下载 / 校验 / 解压 / 启动 未修改的官方发行包」，
不打包、不链接、不修改官方二进制，仅通过官方本地 HTTP API 与之交互。
版权信息：Terracotta | 陶瓦联机 © Burning_TNT（AGPL-3.0-or-later + 附加例外）。
接入界面时须在明显处保留该版权标注。
"""

import hashlib
import io
import json
import os
import platform as plat_mod
import re
import sys
import tarfile
import tempfile
import time
import urllib.request

from .logger import log

REPO = "burningtnt/Terracotta"
GH = "https://github.com/" + REPO
API_LATEST = "https://api.github.com/repos/" + REPO + "/releases/latest"
FALLBACK_TAG = "v0.4.2"
USER_AGENT = "KCL-Multiplayer/0.3.0 (+https://github.com/burningtnt/Terracotta)"

DIR_ENV = "KCL_MP_CORE_DIR"       # 核心存放目录，可用环境变量/界面覆盖
MANIFEST = "manifest.json"
DEFAULT_TIMEOUT = 8
DOWNLOAD_TIMEOUT = 30
MIN_PACKAGE_BYTES = 512 * 1024    # 官方包约 8 MB，小于此值一定不完整
MAX_UNPACK_BYTES = 256 * 1024 * 1024
CHUNK = 64 * 1024

# prefix 直接拼在 github.com 原始下载地址前面
MIRRORS = (
    ("github", "GitHub 直连", ""),
    ("ghproxy", "gh-proxy 加速", "https://gh-proxy.com/"),
    ("ghfast", "ghfast 加速", "https://ghfast.top/"),
)

# 从官方 Releases API 的 asset.digest 抄录，供 API 读不到时校验兜底
KNOWN_SHA256 = {
    "v0.4.2:terracotta-0.4.2-windows-x86_64-pkg.tar.gz":
        "07ebe139e3ca5f74576e58b1a96efe59abdfbe148d3f1a49bfdca8b6f70745f0",
    "v0.4.2:terracotta-0.4.2-windows-arm64-pkg.tar.gz":
        "acfab0a87a02dedc6dab7c05303186c8907f56f815548b693fb3324358da7d14",
}


class CoreError(Exception):
    """官方核心获取/安装失败，消息可直接展示给用户。"""


def target_suffix(platform=None, machine=None):
    """官方发行包后缀，例如 windows-x86_64-pkg.tar.gz。"""
    p = platform or sys.platform
    a = str(machine or plat_mod.machine()).lower()
    arm = a in ("arm64", "aarch64", "armv8", "armv8l")
    if p == "win32":
        return "windows-arm64-pkg.tar.gz" if arm else "windows-x86_64-pkg.tar.gz"
    if p == "darwin":
        return "macos-arm64-pkg.tar.gz" if arm else "macos-x86_64-pkg.tar.gz"
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "arm64",
            "arm64": "arm64", "riscv64": "riscv64",
            "loongarch64": "loongarch64"}.get(a, "x86_64")
    return "linux-%s-pkg.tar.gz" % arch


def asset_name(version, platform=None, machine=None):
    """terracotta-0.4.2-windows-x86_64-pkg.tar.gz"""
    return "terracotta-%s-%s" % (version, target_suffix(platform, machine))


def exe_name(version, platform=None, machine=None):
    """解压后主程序名，例如 terracotta-0.4.2-windows-x86_64.exe。"""
    base = "terracotta-%s-%s" % (
        version, target_suffix(platform, machine).replace("-pkg.tar.gz", ""))
    return base + ".exe" if (platform or sys.platform) == "win32" else base


def data_dir():
    """插件自有数据目录；默认 %APPDATA%/CuibingLauncher/terracotta。"""
    override = os.environ.get(DIR_ENV, "").strip()
    if override:
        return override
    base = os.environ.get("APPDATA", "").strip() \
        or os.path.join(tempfile.gettempdir(), "CuibingLauncher")
    return os.path.join(base, "CuibingLauncher", "terracotta")


def core_dir():
    return os.path.join(data_dir(), "core")


def manifest_path():
    return os.path.join(core_dir(), MANIFEST)


def read_manifest():
    try:
        with open(manifest_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:  # noqa: BLE001
        return None


def installed_exe():
    """已安装且文件确实存在时返回绝对路径，否则 None。"""
    d = read_manifest()
    exe = str((d or {}).get("exe") or "")
    if not exe:
        return None
    path = os.path.join(core_dir(), os.path.basename(exe))
    return path if os.path.isfile(path) else None


def _emit(cb, info):
    if cb:
        try:
            cb(info)
        except Exception as e:  # noqa: BLE001
            log("核心进度回调异常(忽略): %s" % e)


def _urlopen(url, timeout=DEFAULT_TIMEOUT):
    """可被测试替换的网络入口。公网请求沿用系统代理配置。"""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def fetch_latest(timeout=DEFAULT_TIMEOUT):
    """读取官方最新 Release；接口全挂时退回内置兜底版本，不让流程静默失败。"""
    urls = [API_LATEST] + [m[2] + API_LATEST for m in MIRRORS if m[2]]
    last = ""
    for url in urls:
        try:
            with _urlopen(url, timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            if isinstance(data, dict) and data.get("tag_name"):
                log("陶瓦核心最新版本 %s（%s）" % (data["tag_name"], url))
                return data
            last = "返回内容缺少 tag_name"
        except Exception as e:  # noqa: BLE001
            last = str(e)
            log("读取陶瓦核心版本失败(%s): %s" % (url, e))
    log("陶瓦核心版本接口不可用，改用内置兜底 %s；最后错误: %s"
        % (FALLBACK_TAG, last))
    return {"tag_name": FALLBACK_TAG, "assets": [], "fallback": True,
            "error": last}


def _asset_of(release, name):
    for a in release.get("assets") or []:
        if isinstance(a, dict) and str(a.get("name") or "") == name:
            return a
    return None


def resolve_sha256(tag, asset=None, version=None):
    """优先用 API 的 sha256: digest；没有则用内置已知指纹；再没有返回空串。"""
    if asset:
        m = re.match(r"^sha256:([0-9a-fA-F]{64})$",
                     str(asset.get("digest") or ""))
        if m:
            return m.group(1).lower()
    v = version or str(tag).lstrip("v")
    return KNOWN_SHA256.get("%s:%s" % (tag, asset_name(v)), "")


def check_update():
    """只读：拿当前安装版本与官方最新版本对比。"""
    release = fetch_latest()
    tag = str(release.get("tag_name") or FALLBACK_TAG)
    version = tag.lstrip("v")
    name = asset_name(version)
    asset = _asset_of(release, name)
    cur = read_manifest() or {}
    return {
        "current_tag": cur.get("tag", ""),
        "latest_tag": tag,
        "has_update": bool(cur.get("tag")) and cur.get("tag") != tag,
        "asset": name,
        "size": (asset or {}).get("size", 0),
        "sha256": resolve_sha256(tag, asset, version),
        "published_at": release.get("published_at", ""),
        "fallback": bool(release.get("fallback")),
        "mirrors": [m[1] for m in MIRRORS],
        "dir": core_dir(),
    }


def download_url(mirror_prefix, tag, name):
    return "%s%s/releases/download/%s/%s" % (mirror_prefix, GH, tag, name)


def _download_stream(url, dest, mirror="", on_progress=None, cancel=None):
    """分块下载到 dest，返回字节数；Content-Length 不符视为不完整。"""
    total, received = 0, 0
    with _urlopen(url, DOWNLOAD_TIMEOUT) as resp:
        try:
            total = int(resp.headers.get("Content-Length") or 0)
        except (TypeError, ValueError, AttributeError):
            total = 0
        with open(dest, "wb") as out:
            while True:
                if cancel and cancel():
                    raise CoreError("下载已取消")
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                received += len(chunk)
                _emit(on_progress, {
                    "phase": "download", "mirror": mirror,
                    "received": received, "total": total,
                    "percent": min(99, received * 100 // total) if total else 0,
                    "message": "正在从 %s 下载陶瓦官方核心…" % mirror,
                })
    if total and received < total:
        raise CoreError("连接中断，下载不完整（%d/%d 字节）" % (received, total))
    return received


def unpack(raw, tag, asset, expected_sha256="", on_progress=None):
    """校验 + 解压官方 .tar.gz，落盘并写 manifest.json。"""
    _emit(on_progress, {"phase": "verify", "percent": 100,
                        "message": "正在校验安装包…"})
    sha = hashlib.sha256(raw).hexdigest()
    if expected_sha256 and sha != expected_sha256.lower():
        raise CoreError("陶瓦核心 SHA-256 校验不通过，文件可能被篡改或损坏"
                        "（期望 %s，实际 %s）" % (expected_sha256, sha))
    if len(raw) < MIN_PACKAGE_BYTES:
        raise CoreError("安装包体积异常（%d 字节），可能下载不完整" % len(raw))

    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
            members = [m for m in tf.getmembers() if m.isfile()]
            if not members:
                raise CoreError("安装包内容为空")
            if sum(m.size for m in members) > MAX_UNPACK_BYTES:
                raise CoreError("安装包解压后体积异常，已放弃")
            dest_dir = core_dir()
            os.makedirs(dest_dir, exist_ok=True)
            # 只清本插件自己装的旧核心文件，绝不碰用户其它目录
            for old in os.listdir(dest_dir):
                if re.search(r"\.(exe|dll|so|dylib)$", old, re.I) \
                        or old.lower().startswith("terracotta-"):
                    _remove(os.path.join(dest_dir, old))
            main_exe, total = "", 0
            for m in members:
                name = os.path.basename(m.name)  # 只用 basename，杜绝路径穿越
                if not name or name == ".DS_Store":
                    continue
                src = tf.extractfile(m)
                if src is None:
                    continue
                data = src.read()
                total += len(data)
                dest = os.path.join(dest_dir, name)
                with open(dest, "wb") as f:
                    f.write(data)
                if sys.platform != "win32":
                    try:
                        os.chmod(dest, 0o755)
                    except OSError:
                        pass
                if re.match(r"^terracotta", name, re.I) \
                        and not re.search(r"\.(dll|so|dylib)$", name, re.I):
                    main_exe = name
    except CoreError:
        raise
    except Exception as e:  # noqa: BLE001
        raise CoreError("安装包解压失败，文件可能已损坏: %s" % e)

    if not main_exe:
        raise CoreError("安装包中未找到陶瓦核心可执行文件")
    version = str(tag).lstrip("v") or "unknown"
    manifest = {
        "version": version, "tag": tag, "asset": asset, "exe": main_exe,
        "sha256": sha, "bytes": len(raw), "unpacked_bytes": total,
        "installedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    with open(manifest_path(), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    log("陶瓦核心安装完成 %s（%s, %d 字节, sha256=%s）"
        % (tag, main_exe, len(raw), sha))
    _emit(on_progress, {"phase": "done", "percent": 100,
                        "message": "陶瓦核心已就绪"})
    return manifest


def install(tag=None, on_progress=None, cancel=None, force=False):
    """下载并安装官方核心；多镜像依次尝试，可上报进度、可取消。"""
    if not force:
        exe = installed_exe()
        if exe:
            log("陶瓦核心已安装，直接使用 %s" % exe)
            return read_manifest()

    release = fetch_latest()
    resolved = str(tag or release.get("tag_name") or FALLBACK_TAG)
    version = resolved.lstrip("v")
    name = asset_name(version)
    digest = resolve_sha256(resolved, _asset_of(release, name), version)
    if digest:
        log("陶瓦核心 %s 将按 SHA-256 %s 校验" % (name, digest))
    else:
        log("陶瓦核心 %s 没有可用指纹，仅做体积与解压校验" % name)

    dest_dir = core_dir()
    os.makedirs(dest_dir, exist_ok=True)
    tmp = os.path.join(dest_dir, ".download-%s.tar.gz" % version)
    raw, last = None, ""
    for index, (_mid, mname, prefix) in enumerate(MIRRORS):
        if cancel and cancel():
            raise CoreError("下载已取消")
        url = download_url(prefix, resolved, name)
        log("开始下载陶瓦核心（%s）: %s" % (mname, url))
        _emit(on_progress, {
            "phase": "download", "mirror": mname, "received": 0,
            "total": 0, "percent": 0, "message": "正在从 %s 下载核心…" % mname,
        })
        try:
            _remove(tmp)
            _download_stream(url, tmp, mname, on_progress, cancel)
            with open(tmp, "rb") as f:
                raw = f.read()
            _remove(tmp)
            break
        except Exception as e:  # noqa: BLE001
            if cancel and cancel():
                raise CoreError("下载已取消")
            last = str(e)
            log("镜像 %s 下载失败: %s" % (mname, e))
            if index + 1 < len(MIRRORS):
                _emit(on_progress, {
                    "phase": "download", "mirror": MIRRORS[index + 1][1],
                    "received": 0, "total": 0, "percent": 0,
                    "message": "%s 不可用，正在切换线路…" % mname,
                })
    _remove(tmp)
    if raw is None:
        raise CoreError("陶瓦核心下载失败，所有线路都不可用（最后错误: %s）。"
                        "可手动下载官方发行包后用 core import 离线导入。" % last)

    return unpack(raw, resolved, name, digest, on_progress)


def install_from_file(path, on_progress=None):
    """离线导入本地官方 .tar.gz，不联网、不校验内置指纹（哈希会写进 manifest）。"""
    if not os.path.isfile(path):
        raise CoreError("本地安装包不存在: %s" % path)
    name = os.path.basename(path)
    m = re.search(r"terracotta-([0-9][0-9A-Za-z.\-]*?)-(windows|macos|linux)",
                  name, re.I)
    tag = "v" + m.group(1) if m else "local-%d" % int(time.time())
    log("从本地文件离线导入陶瓦核心: %s（识别为 %s）" % (path, tag))
    with open(path, "rb") as f:
        raw = f.read()
    return unpack(raw, tag, name, "", on_progress)


def status():
    """只读：安装状态与数据目录，供 CLI / 界面展示。"""
    d = read_manifest() or {}
    exe = installed_exe()
    size = 0
    if exe:
        try:
            size = os.path.getsize(exe)
        except OSError:
            pass
    return {
        "installed": bool(exe), "exe": exe or "",
        "version": d.get("version", ""), "tag": d.get("tag", ""),
        "sha256": d.get("sha256", ""), "bytes": d.get("bytes", 0),
        "exe_size": size, "installed_at": d.get("installedAt", ""),
        "dir": core_dir(), "env": DIR_ENV,
        "mirrors": [m[1] for m in MIRRORS],
    }


def ensure_core(on_progress=None, cancel=None, force=False):
    """给联机流程用：已装就返回路径，没装就自动安装；失败抛中文原因。"""
    exe = installed_exe()
    if exe and not force:
        return exe
    install(on_progress=on_progress, cancel=cancel, force=force)
    exe = installed_exe()
    if not exe:
        raise CoreError("陶瓦核心安装后仍找不到可执行文件，详见启动器日志")
    return exe
