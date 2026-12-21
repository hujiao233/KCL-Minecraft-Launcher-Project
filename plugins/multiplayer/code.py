"""联机码：同时支持「陶瓦官方房间码」和「KCL 增强码」。

两种码的分工：
  - 官方房间码 `U/NNNN-NNNN-SSSS-SSSS`：Terracotta | 陶瓦联机官方格式，
    直接发给用 HMCL / PCL CE / FCL 的朋友也能互通(见 internal-protocol.md)。
  - KCL 增强码 `KCLMP1-...`：在官方房间码之外再带上游戏版本与存档名，
    KCL 用户之间用它就能「自动启动游戏 + 自动打开存档 + 自动连入」。

联机码本身不是安全凭证，里面不放任何密钥；CRC32 只防手滑复制漏字符。
"""

import base64
import json
import time
import zlib

PREFIX = "KCLMP1"
CODE_ERROR = ValueError

_REQUIRED = ("h", "p")

# Scaffolding 协议: 0-9、A-H、J-N、P-Z 顺序映射到 [0,33]（排除 I 和 O）
ROOM_ALPHABET = "0123456789ABCDEFGHJKLMNPQRSTUVWXYZ"
ROOM_PREFIX = "U/"


class CodeError(CODE_ERROR):
    """联机码格式或校验错误，消息用中文，方便直接展示给用户。"""


def build_payload(host, port, world=None, provider="local", network_id="",
                  mc_version="", name="", room="", url="", **extra):
    """组装 payload；world 可以是 world.list_worlds() 的一条记录。

    陶瓦模式下 host / port 填本地映射地址，room 才是真正的房间码。
    """
    if not isinstance(host, str) or not host.strip():
        raise CodeError("主机地址不能为空")
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise CodeError("端口必须是数字")
    if not (1 <= port <= 65535):
        raise CodeError("端口必须在 1~65535 之间")
    payload = {
        "v": 1,
        "h": host.strip(),
        "p": port,
        "x": str(provider or "local"),
        "r": str(network_id or ""),
        "t": int(time.time()),
    }
    if isinstance(world, dict):
        payload["w"] = str(world.get("folder") or "")
        payload["n"] = str(world.get("name") or payload["w"])
        payload["mc"] = str(world.get("version") or mc_version or "")
    else:
        payload["w"] = ""
        payload["n"] = str(name or "")
        payload["mc"] = str(mc_version or "")
    if room:
        payload["room"] = str(room)
    if url:
        payload["url"] = str(url)
    payload.update(extra)
    return payload


def build_kcl_payload(room, world=None, url="127.0.0.1", mc_version="", name=""):
    """把陶瓦官方房间码包成 KCL 增强码，供全自动流程使用。"""
    if not room:
        raise CodeError("房间码不能为空")
    return build_payload("127.0.0.1", 25565, world=world, provider="terracotta",
                         mc_version=mc_version, name=name, room=room, url=url)


def normalize_code(code):
    """去掉空白与换行，方便用户从聊天软件整段复制。"""
    if not isinstance(code, str):
        raise CodeError("联机码必须是文本")
    return "".join(code.split())


def encode_code(payload):
    """payload -> KCLMP1-<base64url>.<crc32>。"""
    if not isinstance(payload, dict):
        raise CodeError("联机码内容必须是字典")
    for key in _REQUIRED:
        if key not in payload:
            raise CodeError("联机码缺少字段: %s" % key)
    # sort_keys 让同一份连接信息永远得到同一段码，便于人工比对。
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True,
                     ensure_ascii=False).encode("utf-8")
    body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    crc = zlib.crc32(body.encode("ascii")) & 0xFFFFFFFF
    # 用 "." 分隔校验位：base64url 的字母表里可能有 "-" 和 "_"，
    # 如果也用 "-" 分隔，body 里的横杠会被误当成分隔符。
    return "%s-%s.%08x" % (PREFIX, body, crc)


def decode_code(code):
    """校验并解开 KCL 增强码；任何异常都转成中文 CodeError。"""
    text = normalize_code(code)
    head = PREFIX + "-"
    if not text.startswith(head):
        raise CodeError("联机码格式不对，应以 %s 开头" % head)
    rest = text[len(head):]
    if rest.count(".") != 1:
        raise CodeError("联机码格式不对，缺少校验位")
    body, crc_text = rest.rsplit(".", 1)
    try:
        expect = int(crc_text, 16)
    except ValueError:
        raise CodeError("联机码校验位不合法")
    actual = zlib.crc32(body.encode("ascii")) & 0xFFFFFFFF
    if actual != expect:
        raise CodeError("联机码校验失败，可能复制时漏了字符")
    try:
        pad = "=" * (-len(body) % 4)
        raw = base64.urlsafe_b64decode(body + pad)
        payload = json.loads(raw.decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        raise CodeError("联机码内容无法解析: %s" % e)
    if not isinstance(payload, dict):
        raise CodeError("联机码内容格式错误")
    if int(payload.get("v") or 0) != 1:
        raise CodeError("联机码版本不受支持")
    if not isinstance(payload.get("h"), str) or not payload["h"].strip():
        raise CodeError("联机码缺少主机地址")
    try:
        port = int(payload.get("p"))
    except (TypeError, ValueError):
        raise CodeError("联机码端口不合法")
    if not (1 <= port <= 65535):
        raise CodeError("联机码端口超出范围")
    payload["p"] = port
    return payload


def is_valid_code(code):
    """只判断能不能解开，不抛异常。"""
    try:
        decode_code(code)
        return True
    except CodeError:
        return False


# ---------------------------------------------------------------- 陶瓦官方房间码
def validate_room_code(code):
    """校验 U/NNNN-NNNN-SSSS-SSSS，返回规范化后的码。

    协议约束: 16 个字符按 0-9 A-H J-N P-Z 映射到 [0,33]，
    依「小端序」读得的整型应能被 7 整除。
    """
    text = normalize_code(code).upper()
    if not text.startswith(ROOM_PREFIX):
        raise CodeError("陶瓦房间码应以 %s 开头" % ROOM_PREFIX)
    parts = text[len(ROOM_PREFIX):].split("-")
    if len(parts) != 4 or any(len(p) != 4 for p in parts):
        raise CodeError("陶瓦房间码格式应为 U/XXXX-XXXX-XXXX-XXXX")
    chars = "".join(parts)
    for ch in chars:
        if ch not in ROOM_ALPHABET:
            raise CodeError("陶瓦房间码含非法字符: %s" % ch)
    # 小端序: 第一个字符是最低位
    value = sum(ROOM_ALPHABET.index(ch) * (34 ** i) for i, ch in enumerate(chars))
    if value % 7 != 0:
        raise CodeError("陶瓦房间码校验不通过，可能复制时抄错字符")
    return ROOM_PREFIX + "-".join(parts)


def is_room_code(code):
    """本地预检，避免把明显错的码发给官方组件。"""
    try:
        validate_room_code(code)
        return True
    except CodeError:
        return False


def room_network_info(code):
    """按 Scaffolding 协议推导 EasyTier 网络名与密钥。"""
    text = validate_room_code(code)
    parts = text[len(ROOM_PREFIX):].split("-")
    return {
        "network_name": "scaffolding-mc-%s-%s" % (parts[0], parts[1]),
        "network_secret": "%s-%s" % (parts[2], parts[3]),
    }


def unwrap_code(code):
    """统一入口: 官方房间码或 KCL 增强码都解析成同一结构。"""
    text = normalize_code(code)
    if text.startswith(ROOM_PREFIX):
        room = validate_room_code(text)
        return {
            "kind": "room", "room": room, "mc": "", "world": "",
            "provider": "terracotta", "url": "", "payload": None,
        }
    if text.startswith(PREFIX + "-"):
        payload = decode_code(text)
        return {
            "kind": "kcl",
            "room": str(payload.get("room") or ""),
            "mc": str(payload.get("mc") or ""),
            "world": str(payload.get("n") or payload.get("w") or ""),
            "provider": str(payload.get("x") or "terracotta"),
            "url": str(payload.get("url") or ""),
            "host": str(payload.get("h") or ""),
            "port": payload.get("p"),
            "payload": payload,
        }
    raise CodeError("无法识别的联机码，应粘贴 U/... 房间码或 KCLMP1-... 增强码")


def pretty_code(code):
    """每 8 字符插一个空格，方便口头念；decode 会自动去空格。"""
    text = normalize_code(code)
    return " ".join(text[i:i + 8] for i in range(0, len(text), 8))


def age_seconds(payload):
    """联机码生成至今的秒数；不做强制过期，只用于界面提示。"""
    try:
        return max(0, int(time.time()) - int(payload.get("t") or 0))
    except (TypeError, ValueError):
        return 0
