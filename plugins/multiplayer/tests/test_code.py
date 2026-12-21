"""联机码测试：编解码、校验、容错。"""

import pytest

from plugins.multiplayer import code as c


def test_roundtrip_unicode():
    payload = c.build_payload("192.168.1.9", 25565,
                              world={"folder": "家园", "name": "我的家园", "version": "1.20.1"},
                              provider="local", network_id="")
    token = c.encode_code(payload)
    assert token.startswith(c.PREFIX + "-")
    got = c.decode_code(token)
    assert got["h"] == "192.168.1.9"
    assert got["p"] == 25565
    assert got["w"] == "家园"
    assert got["n"] == "我的家园"
    assert got["mc"] == "1.20.1"
    assert got["x"] == "local"


def test_pretty_code_can_be_decoded():
    token = c.encode_code(c.build_payload("10.0.0.2", 25566))
    assert c.decode_code(c.pretty_code(token))["p"] == 25566


def test_whitespace_and_newline_tolerated():
    token = c.encode_code(c.build_payload("10.0.0.3", 25565))
    wrapped = "  " + token[:12] + "\n" + token[12:] + "  "
    assert c.is_valid_code(wrapped)


def test_wrong_crc_rejected():
    token = c.encode_code(c.build_payload("10.0.0.4", 25565))
    body, crc = token.rsplit(".", 1)
    bad = body + "." + ("0" if crc[0] != "0" else "1") + crc[1:]
    with pytest.raises(c.CodeError, match="校验失败"):
        c.decode_code(bad)


def test_bad_prefix_rejected():
    with pytest.raises(c.CodeError, match="格式不对"):
        c.decode_code("WRONG-abc-1234")


def test_bad_port_rejected():
    with pytest.raises(c.CodeError, match="1~65535"):
        c.build_payload("1.2.3.4", 70000)


def test_empty_host_rejected():
    with pytest.raises(c.CodeError, match="主机地址"):
        c.build_payload("  ", 25565)


def test_is_valid_code_false():
    assert c.is_valid_code("not-a-code") is False


def test_age_seconds_non_negative():
    payload = c.build_payload("1.2.3.4", 25565)
    assert c.age_seconds(payload) >= 0


# ---------------------------------------------------------------- 陶瓦官方房间码
ROOM = "U/YNZE-U61D-2206-HXRG"


def test_validate_official_room_code():
    assert c.validate_room_code(ROOM) == ROOM
    assert c.is_room_code(ROOM) is True


def test_room_code_lowercase_and_whitespace():
    assert c.validate_room_code("  u/ynze-u61d-2206-hxrg\n") == ROOM


def test_room_network_info():
    info = c.room_network_info(ROOM)
    assert info["network_name"] == "scaffolding-mc-YNZE-U61D"
    assert info["network_secret"] == "2206-HXRG"


def test_room_code_rejects_illegal_chars():
    with pytest.raises(c.CodeError, match="非法字符"):
        c.validate_room_code("U/IIII-IIII-IIII-IIII")


def test_room_code_rejects_wrong_shape():
    with pytest.raises(c.CodeError, match="格式应为"):
        c.validate_room_code("U/ABCD-EFGH")


def test_room_code_rejects_wrong_prefix():
    with pytest.raises(c.CodeError, match="U/"):
        c.validate_room_code("X/YNZE-U61D-2206-HXRG")


def test_is_room_code_false_for_kcl_code():
    token = c.encode_code(c.build_payload("1.2.3.4", 25565))
    assert c.is_room_code(token) is False


def test_unwrap_official_room():
    info = c.unwrap_code(ROOM)
    assert info["kind"] == "room"
    assert info["room"] == ROOM
    assert info["provider"] == "terracotta"
    assert info["mc"] == "" and info["world"] == ""
    assert info["payload"] is None


def test_unwrap_kcl_enhanced_code_roundtrip():
    payload = c.build_kcl_payload(
        ROOM, world={"folder": "家园", "name": "我的家园", "version": "1.20.1"},
        mc_version="1.20.1", url="127.0.0.1")
    token = c.encode_code(payload)
    info = c.unwrap_code(token)
    assert info["kind"] == "kcl"
    assert info["room"] == ROOM
    assert info["mc"] == "1.20.1"
    assert info["world"] == "我的家园"
    assert info["provider"] == "terracotta"
    assert info["payload"]["room"] == ROOM


def test_unwrap_unknown_code():
    with pytest.raises(c.CodeError, match="无法识别"):
        c.unwrap_code("hello")


def test_build_kcl_payload_requires_room():
    with pytest.raises(c.CodeError, match="房间码不能为空"):
        c.build_kcl_payload("")
