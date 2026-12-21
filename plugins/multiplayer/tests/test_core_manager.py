"""官方核心管理模块测试：假 HTTP 响应 + 临时目录，不联网、不拉起真实进程。"""

import hashlib
import io
import json
import os
import tarfile

import pytest

from plugins.multiplayer import core_manager as cm

EXE = "terracotta-0.4.2-windows-x86_64.exe"
ASSET = "terracotta-0.4.2-windows-x86_64-pkg.tar.gz"


def make_pkg(files):
    """构造一个真实的官方格式 .tar.gz（返回字节）。"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def pkg_raw():
    return make_pkg({EXE: b"MZ-fake-core", "helper.dll": b"fake-dll"})


class FakeResp:
    def __init__(self, body=b"", headers=None):
        self._body = body
        self._pos = 0
        self.headers = headers or {}

    def read(self, n=-1):
        if n is None or n < 0:
            out, self._pos = self._body[self._pos:], len(self._body)
            return out
        out = self._body[self._pos:self._pos + n]
        self._pos += len(out)
        return out

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture(autouse=True)
def allow_small_test_pkg(monkeypatch):
    """测试包只有几百字节，跳过真实发行包的 512KB 下限检查。"""
    monkeypatch.setattr(cm, "MIN_PACKAGE_BYTES", 0)


@pytest.fixture
def fake_release(monkeypatch):
    """把版本查询固定到 v0.4.2，并给出与测试包一致的 digest。"""
    raw = pkg_raw()
    sha = hashlib.sha256(raw).hexdigest()
    rel = {
        "tag_name": "v0.4.2",
        "published_at": "2026-02-09T14:22:33Z",
        "assets": [{"name": cm.asset_name("0.4.2"),
                    "size": len(raw), "digest": "sha256:" + sha}],
    }
    monkeypatch.setattr(cm, "fetch_latest", lambda *a, **k: rel)
    return {"raw": raw, "sha": sha, "release": rel}


# ---------------- 命名与目录 ----------------

def test_target_suffix_platforms():
    assert cm.target_suffix("win32", "AMD64") == "windows-x86_64-pkg.tar.gz"
    assert cm.target_suffix("win32", "ARM64") == "windows-arm64-pkg.tar.gz"
    assert cm.target_suffix("darwin", "arm64") == "macos-arm64-pkg.tar.gz"
    assert cm.target_suffix("linux", "x86_64") == "linux-x86_64-pkg.tar.gz"
    assert cm.target_suffix("linux", "loongarch64") == "linux-loongarch64-pkg.tar.gz"


def test_asset_and_exe_name():
    assert cm.asset_name("0.4.2", "win32", "AMD64") == ASSET
    assert cm.exe_name("0.4.2", "win32", "AMD64") == EXE
    assert cm.exe_name("0.4.2", "linux", "x86_64") == \
        "terracotta-0.4.2-linux-x86_64"


def test_data_dir_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv(cm.DIR_ENV, str(tmp_path / "x"))
    assert cm.data_dir() == str(tmp_path / "x")
    monkeypatch.delenv(cm.DIR_ENV)
    assert cm.data_dir().endswith(os.path.join("CuibingLauncher", "terracotta"))


def test_download_url_and_mirror_prefix():
    assert cm.download_url("", "v0.4.2", ASSET) == \
        "https://github.com/burningtnt/Terracotta/releases/download/v0.4.2/" + ASSET
    assert cm.download_url("https://gh-proxy.com/", "v0.4.2", ASSET).startswith(
        "https://gh-proxy.com/https://github.com/")


# ---------------- 版本查询 ----------------

def test_fetch_latest_ok(monkeypatch):
    calls = []

    def fake(url, timeout=8):
        calls.append(url)
        return FakeResp(json.dumps({"tag_name": "v0.4.2", "assets": []}).encode())

    monkeypatch.setattr(cm, "_urlopen", fake)
    assert cm.fetch_latest()["tag_name"] == "v0.4.2"
    assert calls == [cm.API_LATEST]


def test_fetch_latest_switches_mirror(monkeypatch):
    calls = []

    def fake(url, timeout=8):
        calls.append(url)
        if len(calls) == 1:
            raise OSError("直连失败")
        return FakeResp(b'{"tag_name":"v0.4.2"}')

    monkeypatch.setattr(cm, "_urlopen", fake)
    assert cm.fetch_latest()["tag_name"] == "v0.4.2"
    assert len(calls) == 2 and calls[1].startswith("https://gh-proxy.com/")


def test_fetch_latest_all_fail_uses_fallback(monkeypatch):
    monkeypatch.setattr(cm, "_urlopen",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    r = cm.fetch_latest()
    assert r["tag_name"] == cm.FALLBACK_TAG and r["fallback"] is True


def test_resolve_sha256_digest_first(fake_release):
    asset = {"digest": "sha256:" + "a" * 64}
    assert cm.resolve_sha256("v0.4.2", asset, "0.4.2") == "a" * 64


def test_resolve_sha256_known_fallback():
    key = "v0.4.2:" + cm.asset_name("0.4.2")
    assert cm.resolve_sha256("v0.4.2", None, "0.4.2") == \
        cm.KNOWN_SHA256.get(key, "")


def test_check_update(fake_release):
    u = cm.check_update()
    assert u["latest_tag"] == "v0.4.2" and u["current_tag"] == ""
    assert u["sha256"] == fake_release["sha"]
    assert u["asset"] == cm.asset_name("0.4.2")
    assert u["fallback"] is False and len(u["mirrors"]) == 3


# ---------------- 下载流 ----------------

def test_download_stream_ok(monkeypatch, tmp_path):
    body = b"x" * 1000
    monkeypatch.setattr(cm, "_urlopen", lambda *a, **k: FakeResp(
        body, {"Content-Length": str(len(body))}))
    dest = tmp_path / "d.bin"
    prog = []
    n = cm._download_stream("http://x", str(dest), "测试线路",
                            on_progress=lambda p: prog.append(p))
    assert n == len(body) and dest.read_bytes() == body
    assert prog[-1]["mirror"] == "测试线路" and prog[-1]["percent"] == 99


def test_download_stream_incomplete(monkeypatch, tmp_path):
    monkeypatch.setattr(cm, "_urlopen", lambda *a, **k: FakeResp(
        b"short", {"Content-Length": "1000"}))
    with pytest.raises(cm.CoreError, match="不完整"):
        cm._download_stream("http://x", str(tmp_path / "d.bin"), "m")


def test_download_stream_cancel(monkeypatch, tmp_path):
    monkeypatch.setattr(cm, "_urlopen", lambda *a, **k: FakeResp(b"x" * 100))
    with pytest.raises(cm.CoreError, match="已取消"):
        cm._download_stream("http://x", str(tmp_path / "d.bin"), "m",
                            cancel=lambda: True)


# ---------------- 校验与解压 ----------------

def test_unpack_writes_exe_and_manifest(fake_release):
    raw = fake_release["raw"]
    sha = fake_release["sha"]
    prog = []
    m = cm.unpack(raw, "v0.4.2", ASSET, sha,
                  on_progress=lambda p: prog.append(p))
    assert m["exe"] == EXE and m["sha256"] == sha
    assert os.path.isfile(os.path.join(cm.core_dir(), EXE))
    assert os.path.isfile(cm.manifest_path())
    assert cm.installed_exe() == os.path.join(cm.core_dir(), EXE)
    assert prog[-1]["phase"] == "done"


def test_unpack_rejects_bad_sha(fake_release):
    with pytest.raises(cm.CoreError, match="SHA-256"):
        cm.unpack(fake_release["raw"], "v0.4.2", ASSET, "0" * 64)


def test_unpack_rejects_corrupted(fake_release):
    with pytest.raises(cm.CoreError, match="解压失败"):
        cm.unpack(b"not-a-tar-gz-at-all", "v0.4.2", ASSET)


def test_unpack_rejects_empty(monkeypatch):
    raw = make_pkg({})
    monkeypatch.setattr(cm, "MIN_PACKAGE_BYTES", 0)
    with pytest.raises(cm.CoreError, match="内容为空"):
        cm.unpack(raw, "v0.4.2", ASSET)


def test_unpack_accepts_no_known_digest(fake_release):
    """API 读不到指纹时仍可安装，但哈希会如实写进 manifest。"""
    m = cm.unpack(fake_release["raw"], "v0.4.2", ASSET)
    assert m["sha256"] == fake_release["sha"]


def test_unpack_uses_basename_only(fake_release):
    """tar 里出现 ../ 也只会落到核心目录，不会穿越。"""
    raw = make_pkg({"../../evil.exe": b"x", EXE: b"MZ"})
    cm.unpack(raw, "v0.4.2", ASSET)
    assert os.path.isfile(os.path.join(cm.core_dir(), "evil.exe"))
    assert not os.path.exists(os.path.join(cm.core_dir(), "..", "..", "evil.exe"))


def test_unpack_cleans_old_core_files(fake_release):
    os.makedirs(cm.core_dir(), exist_ok=True)
    old = os.path.join(cm.core_dir(), "terracotta-0.4.1-old.exe")
    with open(old, "wb") as f:
        f.write(b"old")
    cm.unpack(fake_release["raw"], "v0.4.2", ASSET)
    assert not os.path.exists(old)


# ---------------- 安装流程 ----------------

def test_install_switches_mirror(monkeypatch, fake_release):
    calls = []

    def dl(url, dest, mirror, on_progress=None, cancel=None):
        calls.append((url, mirror))
        if len(calls) == 1:
            raise OSError("GitHub 直连失败")
        with open(dest, "wb") as f:
            f.write(fake_release["raw"])
        return len(fake_release["raw"])

    monkeypatch.setattr(cm, "_download_stream", dl)
    prog = []
    m = cm.install(on_progress=lambda p: prog.append(p))
    assert len(calls) == 2 and calls[1][1] == "gh-proxy 加速"
    assert m["exe"] == EXE and cm.installed_exe()
    assert any(p["phase"] == "verify" for p in prog)
    assert any(p["phase"] == "done" for p in prog)


def test_install_skips_when_installed(monkeypatch, fake_release):
    _install_once(monkeypatch, fake_release)
    monkeypatch.setattr(cm, "_download_stream",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("已安装不应再下载")))
    assert cm.install()["exe"] == EXE


def test_install_force_reinstalls(monkeypatch, fake_release):
    _install_once(monkeypatch, fake_release)
    hits = []
    monkeypatch.setattr(cm, "_download_stream", lambda *a, **k: hits.append(1))
    with pytest.raises(cm.CoreError, match="所有线路都不可用"):
        cm.install(force=True)
    assert hits


def test_install_all_mirrors_fail(monkeypatch, fake_release):
    monkeypatch.setattr(cm, "_download_stream",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(cm.CoreError, match="所有线路都不可用"):
        cm.install()


def test_install_cancel(monkeypatch, fake_release):
    with pytest.raises(cm.CoreError, match="已取消"):
        cm.install(cancel=lambda: True)


def test_install_respects_tag(monkeypatch, fake_release):
    urls = []

    def dl(url, dest, mirror, on_progress=None, cancel=None):
        urls.append(url)
        raise OSError("x")

    monkeypatch.setattr(cm, "_download_stream", dl)
    with pytest.raises(cm.CoreError, match="所有线路都不可用"):
        cm.install(tag="v0.4.1")
    assert urls and all("/v0.4.1/" in u for u in urls)
    assert all("terracotta-0.4.1-" in u for u in urls)


def _install_once(monkeypatch, fake_release):
    def dl(url, dest, mirror, on_progress=None, cancel=None):
        with open(dest, "wb") as f:
            f.write(fake_release["raw"])
        return len(fake_release["raw"])

    monkeypatch.setattr(cm, "_download_stream", dl)
    return cm.install()


def test_install_from_file(tmp_path, fake_release):
    p = tmp_path / ASSET
    p.write_bytes(fake_release["raw"])
    m = cm.install_from_file(str(p))
    assert m["tag"] == "v0.4.2" and m["exe"] == EXE
    assert cm.installed_exe()


def test_install_from_file_missing(tmp_path):
    with pytest.raises(cm.CoreError, match="不存在"):
        cm.install_from_file(str(tmp_path / "nope.tar.gz"))


def test_status_and_ensure_core(monkeypatch, fake_release):
    assert cm.status()["installed"] is False
    _install_once(monkeypatch, fake_release)
    s = cm.status()
    assert s["installed"] is True and s["tag"] == "v0.4.2"
    assert s["sha256"] == fake_release["sha"] and s["exe_size"] > 0
    assert cm.ensure_core() == s["exe"]


def test_ensure_core_installs_when_missing(monkeypatch, fake_release):
    calls = []

    def dl(url, dest, mirror, on_progress=None, cancel=None):
        calls.append(mirror)
        with open(dest, "wb") as f:
            f.write(fake_release["raw"])
        return len(fake_release["raw"])

    monkeypatch.setattr(cm, "_download_stream", dl)
    exe = cm.ensure_core()
    assert calls and exe == cm.installed_exe()
