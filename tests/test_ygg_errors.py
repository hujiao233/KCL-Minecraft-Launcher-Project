# -*- coding: utf-8 -*-
"""皮肤站报错的中文翻译：用户能照着做，而不是甩英文原文。"""
from core import friendly_ygg_error

SERVER = "https://littleskin.cn/api/yggdrasil"


def test_invalid_token_gets_relogin_guidance():
    """令牌被皮肤站作废时，要交代原因（被顶号/过期）并给出重登步骤。"""
    msg = friendly_ygg_error(SERVER, "Invalid access token, please re-login.")
    assert "重新登录" in msg
    assert "别的启动器" in msg          # 点出最常见的成因
    assert "Invalid access token" in msg  # 保留皮肤站原话方便对照


def test_no_profile_keeps_existing_guidance():
    """「没建角色」的老指引不能被新分支挡掉。"""
    msg = friendly_ygg_error(SERVER, "The access token has no profile assigned.")
    assert "角色管理" in msg


def test_unknown_error_passes_through():
    """认不出的报错原样透传，不瞎编。"""
    assert friendly_ygg_error(SERVER, "some unknown error") == "some unknown error"
    assert friendly_ygg_error(SERVER, "") == ""
    assert friendly_ygg_error(SERVER, None) == ""
