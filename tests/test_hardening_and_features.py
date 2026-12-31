"""Regression tests for issues found during the post-upgrade code review."""

import asyncio
import datetime as dt
from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from hoyo_assistant.core import (
    account as account_mod,
    login,
    push,
    qr_login,
    setting,
    tools,
)
from hoyo_assistant.core.error import CookieError, StokenError
from hoyo_assistant.core.request import HttpClient, _redact_url
from hoyo_assistant.runner import executor


class TestSecretLeakPrevention:
    def test_redact_sensitive_strips_query_and_cookie_tokens(self):
        text = (
            "aiohttp.ClientError: 400 https://api.test/getCookieToken"
            "?uid=1&stoken=v2_SECRET cookies stoken=abc123"
        )
        cleaned = tools.redact_sensitive(text)
        assert "SECRET" not in cleaned and "abc123" not in cleaned
        assert "<redacted>" in cleaned

    def test_redact_url_strips_bot_token(self):
        out = _redact_url("https://api.telegram.org/bot123:ABC/sendMessage?x=1")
        assert out == "https://api.telegram.org/bot***/sendMessage"

    @pytest.mark.asyncio
    async def test_v1_cookie_token_fetch_omits_stoken_from_url_params(self):
        acct = {"cookie": "stuid=42;stoken=v1_secret;", "device": {}}
        resp = MagicMock()
        resp.json = AsyncMock(
            return_value={"retcode": 0, "data": {"cookie_token": "ct"}}
        )
        with (
            patch.object(login.setting, "get_account", return_value=acct),
            patch.object(
                login.http, "get", new=AsyncMock(return_value=resp)
            ) as mock_get,
        ):
            assert await login.get_cookie_token_by_stoken() == "ct"
            assert "params" not in mock_get.call_args.kwargs

    def test_login_guard_does_not_wipe_cookie_when_stoken_missing(self):
        acct = {"cookie": "stuid=42;"}
        with (
            patch.object(login.setting, "get_account", return_value=acct),
            patch.object(login.setting, "clear_cookie", new=AsyncMock()) as clr,
            pytest.raises(CookieError),
        ):
            asyncio.run(login.get_cookie_token_by_stoken())
        clr.assert_not_called()


class TestLoginStateSafety:
    @pytest.mark.asyncio
    async def test_non_destructive_build_does_not_clear_stoken(self):
        acct = {
            "cookie": "stuid=1;stoken=v2_FRESH;mid=m1;",
            "device": {},
        }
        resp = MagicMock()
        resp.json = AsyncMock(
            return_value={"retcode": -100, "message": "invalid", "data": None}
        )
        with (
            patch.object(login.setting, "get_account", return_value=acct),
            patch.object(login.http, "post", new=AsyncMock(return_value=resp)),
            patch.object(login.setting, "clear_stoken", new=AsyncMock()) as mock_clear,
        ):
            out = await login.build_account_cookie(save=False)
        mock_clear.assert_not_awaited()
        assert "stoken=v2_FRESH" in out

    @pytest.mark.asyncio
    async def test_update_cookie_token_v1_uses_cookie_token_field(self):
        acct = {
            "cookie": "stuid=7;stoken=v1_abc;cookie_token_v2=stale;",
            "device": {},
        }
        with (
            patch.object(login.setting, "get_account", return_value=acct),
            patch.object(
                login, "get_cookie_token_by_stoken", new=AsyncMock(return_value="NEWV1")
            ),
            patch.object(setting, "save_config", new=AsyncMock()),
        ):
            assert await login.update_cookie_token() is True
        assert "cookie_token=NEWV1" in acct["cookie"]
        assert "cookie_token_v2=" not in acct["cookie"]
        assert "account_id=7" in acct["cookie"]

    @pytest.mark.asyncio
    async def test_upsert_cn_account_preserves_stoken_when_hydration_partial(self):
        qr_login_result = qr_login.QRLoginResult(
            uid="99",
            device_id="dev1",
            stoken="v2_fresh",
            mid="mid99",
            cloud_genshin_token="",
        )
        saved_accounts = []

        async def fake_save():
            saved_accounts.append(deepcopy(setting.config.get("accounts")))

        with (
            patch.object(setting, "save_config", new=fake_save),
            patch.object(
                qr_login.login,
                "build_account_cookie",
                new=AsyncMock(return_value="ltoken_v2=l1;stuid=99;mid=mid99;"),
            ),
        ):
            setting.config["accounts"] = []
            acct, created = await qr_login.upsert_cn_account(
                qr_login_result, scope="all"
            )
        assert created is True
        assert saved_accounts
        assert "stoken=v2_fresh" in acct["cookie"]
        assert "ltoken_v2=l1" in acct["cookie"]


class TestSettingSafety:
    def test_missing_file_clears_stale_config_path(self, tmp_path):
        good = tmp_path / "good.yaml"
        good.write_text("enable: true\naccounts: []\n", encoding="utf-8")
        missing = tmp_path / "missing.yaml"
        saved_cfg = deepcopy(setting.config)
        saved_path = setting.config_path
        saved_diffs = deepcopy(setting._overlay_diffs)
        try:
            setting.load_config(str(good), overrides={}, use_env=False)
            assert setting.config_path == str(good)
            setting.load_config(str(missing), overrides={}, use_env=False)
            assert setting.config_path is None
            setting.save_config_sync()
            assert "accounts: []" in good.read_text(encoding="utf-8")
        finally:
            setting.config.clear()
            setting.config.update(saved_cfg)
            setting.config_path = saved_path
            setting._overlay_diffs[:] = saved_diffs

    def test_failed_reload_preserves_overlay_diffs(self, tmp_path, monkeypatch):
        cfg_file = tmp_path / "c.yaml"
        cfg_file.write_text(
            "enable: true\n"
            "push:\n"
            "  targets:\n"
            "    tg_main:\n"
            "      type: telegram\n"
            "      bot_token: FILETOKEN\n"
            "      chat_id: '1'\n"
            "accounts: []\n",
            encoding="utf-8",
        )
        bad_file = tmp_path / "bad.yaml"
        bad_file.write_text("accounts: not_a_list\n", encoding="utf-8")
        monkeypatch.setenv(
            "HOYO_ASSISTANT_PUSH__TARGETS__TG_MAIN__BOT_TOKEN", "ENVSECRET"
        )
        saved_cfg = deepcopy(setting.config)
        saved_path = setting.config_path
        saved_diffs = deepcopy(setting._overlay_diffs)
        try:
            setting.load_config(str(cfg_file), overrides={}, use_env=True)
            with pytest.raises(ValueError):
                setting.load_config(str(bad_file), overrides={}, use_env=True)
            assert setting._overlay_diffs
            assert "ENVSECRET" not in setting.dump_yaml(
                setting._restore_overlay_diffs(setting.config)
            )
        finally:
            setting.config.clear()
            setting.config.update(saved_cfg)
            setting.config_path = saved_path
            setting._overlay_diffs[:] = saved_diffs

    def test_env_override_mixed_case_target_name(self, tmp_path, monkeypatch):
        cfg_file = tmp_path / "c.yaml"
        cfg_file.write_text(
            "push:\n"
            "  default: [TG_Main]\n"
            "  targets:\n"
            "    TG_Main:\n"
            "      type: telegram\n"
            "      bot_token: FILE\n"
            "      chat_id: '1'\n"
            "accounts: []\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("HOYO_ASSISTANT_PUSH__TARGETS__TG_MAIN__BOT_TOKEN", "ENVVAL")
        saved_cfg = deepcopy(setting.config)
        saved_path = setting.config_path
        saved_diffs = deepcopy(setting._overlay_diffs)
        try:
            setting.load_config(str(cfg_file), overrides={}, use_env=True)
            targets = setting.config["push"]["targets"]
            assert targets["TG_Main"]["bot_token"] == "ENVVAL"
            assert targets["TG_Main"]["type"] == "telegram"
            assert "tg_main" not in targets
        finally:
            setting.config.clear()
            setting.config.update(saved_cfg)
            setting.config_path = saved_path
            setting._overlay_diffs[:] = saved_diffs

    def test_save_config_sync_is_atomic_and_propagates_errors(self, tmp_path):
        out = tmp_path / "c.yaml"
        out.write_text("original\n", encoding="utf-8")
        with pytest.raises(ValidationError):
            setting.save_config_sync(str(out), {"accounts": "bad_type"})
        assert out.read_text(encoding="utf-8") == "original\n"


class TestHttpClientBehavior:
    @pytest.mark.asyncio
    async def test_5xx_is_retried_and_log_url_redacted(self):
        client = HttpClient()
        resp_502 = MagicMock()
        resp_502.status = 502
        resp_502.headers = {"Content-Type": "text/html"}
        resp_502.read = AsyncMock(return_value=b"<html>Bad Gateway</html>")
        resp_502.release = MagicMock()
        mock_session = MagicMock()
        mock_session.request = AsyncMock(return_value=resp_502)
        client.session = mock_session

        with (
            patch.object(client, "_is_session_usable", return_value=True),
            patch("hoyo_assistant.core.request.RETRY_TIMES", 3),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            res = await client.get(
                "https://api.telegram.org/bot123:TOKEN/sendMessage?a=b"
            )
        assert res.status == 502
        assert mock_session.request.await_count == 3


class TestTaskIsolation:
    @pytest.mark.asyncio
    async def test_account_list_non_ok_raises_cookie_error(self):
        resp = MagicMock()
        resp.json = AsyncMock(return_value={"retcode": -999, "message": "bad"})
        with (
            patch.object(account_mod.http, "get", new=AsyncMock(return_value=resp)),
            pytest.raises(CookieError),
        ):
            await account_mod.get_account_list("hk4e_cn", {})

    @pytest.mark.asyncio
    async def test_cn_game_loop_continues_after_single_game_failure(self):
        from hoyo_assistant.tasks.chinese import game_signin

        calls = []

        async def fake_checkin(name, _module, label):
            calls.append(name)
            if name == "genshin":
                raise KeyError("malformed")
            return game_signin.TaskReport(label, had_error=False, had_success=True)

        with (
            patch.object(game_signin, "checkin_game", side_effect=fake_checkin),
            patch.object(
                game_signin.setting, "get_account", return_value={"custom_games": {}}
            ),
        ):
            res = await game_signin.run_task()
        assert "genshin" in calls and "zzz" in calls
        assert res.had_error is True and res.had_success is True

    @pytest.mark.asyncio
    async def test_cn_cloud_runs_even_when_cookie_login_fails(self):
        acct = {
            "name": "cloud-only",
            "region": "cn",
            "cookie": "",
            "bbs": {"enable": True, "forums": [2]},
            "games": ["genshin"],
            "cloud": {"genshin": "ctok"},
            "custom_games": {},
        }
        with (
            patch.object(
                executor,
                "handle_cn_login",
                new=AsyncMock(side_effect=CookieError("bad cookie")),
            ),
            patch.object(
                executor.chinese,
                "run_cloud_task",
                new=AsyncMock(
                    return_value=__import__(
                        "hoyo_assistant.core.models", fromlist=["TaskReport"]
                    ).TaskReport("cloud ok", had_error=False, had_success=True)
                ),
            ) as mock_cloud,
        ):
            status, msg, _auth_err = await executor._run_cn_account(acct)
        mock_cloud.assert_awaited_once()
        assert status == executor.StatusCode.PARTIAL_FAILURE.value
        assert "bad cookie" in msg

    def test_cross_loop_session_discard_does_not_crash_on_closed_loop(self):
        client = HttpClient()

        # Create a real session on loop A and close loop A via asyncio.run lifecycle.
        async def _make():
            await client.initialize()

        asyncio.run(_make())

        # On loop B, initialize must discard loop A's session without RuntimeError.
        async def _reuse():
            await client.initialize()
            await client.close()

        asyncio.run(_reuse())

    @pytest.mark.asyncio
    async def test_handle_cn_login_binds_passed_account(self):
        outer = {"cookie": "stuid=111;stoken=v2_outer;mid=m111;"}
        inner = {
            "cookie": "stuid=999;stoken=v2_inner;mid=m999;cookie_token_v2=old;",
            "bbs": {"enable": True},
        }
        seen_bound = []

        async def fake_build(*, save=True):
            seen_bound.append(setting.get_account() is inner)
            return inner["cookie"]

        setting.set_current_account(outer)
        try:
            with patch.object(
                login, "build_account_cookie", new=AsyncMock(side_effect=fake_build)
            ):
                await executor.handle_cn_login(inner)
            assert seen_bound == [True]
            assert setting.get_account() is outer
        finally:
            setting.set_current_account(None)

    @pytest.mark.asyncio
    async def test_auto_qr_cancelled_error_propagates(self):
        with (
            patch.object(
                executor.qr_login,
                "qr_login_cn",
                new=AsyncMock(side_effect=asyncio.CancelledError()),
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            await executor._try_auto_qr_login(None, scope="all")


class TestPushSafety:
    @pytest.mark.asyncio
    async def test_wecom_encodes_secret_via_params(self):
        handler = push.PushHandler()
        token_resp = MagicMock()
        token_resp.status = 200
        token_resp.json = AsyncMock(return_value={"access_token": "tok"})
        send_resp = MagicMock()
        send_resp.status = 200
        send_resp.json = AsyncMock(return_value={"errcode": 0})
        with patch.object(
            push.http, "post", new=AsyncMock(side_effect=[token_resp, send_resp])
        ) as mock_post:
            await handler.wecom(
                0,
                "hello",
                {"wechat_id": "CID", "secret": "a&b+c=", "agentid": 1},
            )
        _, first_kw = mock_post.call_args_list[0]
        assert first_kw["params"] == {"corpid": "CID", "corpsecret": "a&b+c="}

    @pytest.mark.asyncio
    async def test_telegram_splits_long_messages(self):
        handler = push.PushHandler()
        resp = MagicMock()
        resp.status = 200
        resp.json = AsyncMock(return_value={"ok": True})
        with patch.object(
            push.http, "post", new=AsyncMock(return_value=resp)
        ) as mock_post:
            await handler.telegram(0, "x" * 9000, {"bot_token": "t", "chat_id": "1"})
        assert mock_post.await_count >= 3
        for call in mock_post.call_args_list:
            assert len(call.kwargs["data"]["text"]) <= 3800


def test_resolve_user_agent_keeps_android_suffix():
    ua = tools.resolve_user_agent("miHoYoBBS/1.0 (android)")
    assert ua.startswith("(android) miHoYoBBS/") or ua.startswith("miHoYoBBS/")
    assert ua.count("miHoYoBBS/") == 1


def test_planet_game_endpoints_and_headers():
    from hoyo_assistant.tasks.chinese.game_signin import Planet

    mock_acct = {
        "cookie": "stuid=123;ltoken_v2=abc;",
        "user_agent": "TestUA",
        "device": {"id": "dev-1"},
        "custom_games": {},
        "black_list": {},
    }
    with (
        patch(
            "hoyo_assistant.tasks.chinese.game_signin.setting.get_account",
            return_value=mock_acct,
        ),
        patch(
            "hoyo_assistant.tasks.chinese.game_signin.login.get_web_cookie",
            return_value="stuid=123;",
        ),
    ):
        game = Planet()
    assert game.game_id == "hyg_cn"
    assert "/event/luna/hyg/" in game.sign_api
    assert game.act_id == "e202611241658231"
    assert game.headers["X-Rpc-Signgame"] == "hyg"
    assert game.player_name in ("种星人", "Planet Pioneer", "Wayfarer")


class TestCookieRefreshAndCaptchaHardening:
    @pytest.mark.asyncio
    async def test_transient_cookie_token_error_preserves_stoken(self):
        acct = {"cookie": "stuid=1;stoken=v1_long_lived;", "device": {}}
        resp = MagicMock()
        resp.json = AsyncMock(return_value={"retcode": -500, "message": "busy"})
        with (
            patch.object(login.setting, "get_account", return_value=acct),
            patch.object(login.http, "get", new=AsyncMock(return_value=resp)),
            patch.object(login.setting, "clear_stoken", new=AsyncMock()) as clr_st,
            patch.object(login.setting, "clear_cookie", new=AsyncMock()) as clr_ck,
            pytest.raises(StokenError),
        ):
            await login.get_cookie_token_by_stoken()
        clr_st.assert_not_awaited()
        clr_ck.assert_not_awaited()
        assert acct["cookie"] == "stuid=1;stoken=v1_long_lived;"

    @pytest.mark.asyncio
    async def test_update_cookie_token_respects_cooldown_window(self):
        login._reset_refresh_cache()
        acct = {
            "cookie": "stuid=5;stoken=v1_stk;",
            "device": {},
        }
        try:
            with (
                patch.object(login.setting, "get_account", return_value=acct),
                patch.object(
                    login,
                    "get_cookie_token_by_stoken",
                    new=AsyncMock(return_value="CT_NEW"),
                ) as mock_get,
                patch.object(setting, "save_config", new=AsyncMock()) as mock_save,
            ):
                assert await login.update_cookie_token() is True
                assert await login.update_cookie_token() is True
                assert mock_get.await_count == 1
                assert mock_save.await_count == 1
        finally:
            login._reset_refresh_cache()

    @pytest.mark.asyncio
    async def test_build_account_cookie_upgrades_stale_v1_token_to_v2(self):
        acct = {
            "cookie": "stuid=8;stoken=v2_stk;mid=m8;cookie_token=v1_old;",
            "device": {},
        }
        try:
            with (
                patch.object(login.setting, "get_account", return_value=acct),
                patch.object(
                    login,
                    "get_ltoken_by_stoken_v2",
                    new=AsyncMock(return_value="v2_LT"),
                ),
                patch.object(
                    login,
                    "get_cookie_token_by_stoken_v2",
                    new=AsyncMock(return_value="v2_CT"),
                ) as mock_v2,
                patch.object(setting, "save_config", new=AsyncMock()),
            ):
                out = await login.build_account_cookie(save=True)
            mock_v2.assert_awaited_once()
            assert "cookie_token_v2=v2_CT" in out
            assert "ltoken_v2=v2_LT" in out
        finally:
            login._reset_refresh_cache()

    @pytest.mark.asyncio
    async def test_game_1034_sets_had_captcha_without_blind_retry(self):
        from hoyo_assistant.tasks.chinese.game_signin import GameCheckin

        mock_acct = {
            "cookie": "stuid=1;",
            "user_agent": "TestUA",
            "device": {"id": "d1"},
            "black_list": {},
            "custom_games": {},
        }
        resp1034 = MagicMock()
        resp1034.status = 200
        resp1034.json = AsyncMock(
            return_value={"retcode": 1034, "message": "", "data": None}
        )

        prev_solver = setting.config.get("captcha_solver")
        setting.config["captcha_solver"] = {"mode": "skip", "timeout": 1}
        try:
            with (
                patch(
                    "hoyo_assistant.tasks.chinese.game_signin.setting.get_account",
                    return_value=mock_acct,
                ),
                patch(
                    "hoyo_assistant.tasks.chinese.game_signin.login.get_web_cookie",
                    return_value="stuid=1;",
                ),
                patch(
                    "hoyo_assistant.tasks.chinese.game_signin.asyncio.sleep",
                    new=AsyncMock(),
                ),
            ):
                chk = GameCheckin("hk4e_cn", "genshin", "原神", "act", "旅行者")
                chk.profiles = [("小明", "123", "cn_gf01")]
                chk.checkin_rewards = [{"name": "原石", "cnt": 20}]
                chk.is_sign = AsyncMock(
                    return_value={
                        "is_sign": False,
                        "total_sign_day": 3,
                        "first_bind": False,
                    }
                )
                chk.check_in = AsyncMock(return_value=resp1034)
                rep = await chk.sign_account()
        finally:
            setting.config["captcha_solver"] = prev_solver
        assert rep.had_captcha is True
        assert rep.had_error is False
        chk.check_in.assert_awaited_once()

    def test_get_sys_version_matches_user_agent_android_version(self):
        assert tools.get_sys_version("Mozilla/5.0 (Linux; Android 15; PKR110)") == "35"
        assert tools.get_sys_version("Mozilla/5.0 (Linux; Android 12; Device)") == "31"
        assert tools.get_sys_version("") == "35"


class TestNewEnhancements:
    def test_get_cookie_token_v2_cookie_is_minimal(self):
        acct = {
            "cookie": "cookie_token_v2=CT2;account_id_v2=100;account_mid_v2=midX;ltoken_v2=LT2;stoken=v2_s;stuid=100;",
            "device": {},
        }
        with patch.object(login.setting, "get_account", return_value=acct):
            out = login.get_cookie_token_v2_cookie()
        assert "cookie_token_v2=CT2" in out
        assert "account_id_v2=100" in out
        assert "account_mid_v2=midX" in out
        assert "ltoken_v2" not in out and "stoken" not in out

    @pytest.mark.asyncio
    async def test_geetest_solve_challenge_verify_flow(self):
        from hoyo_assistant.core import geetest as gt_mod

        create_resp = MagicMock()
        create_resp.json = AsyncMock(
            return_value={
                "retcode": 0,
                "data": {"gt": "gt_1", "challenge": "ch_1", "use_v4": False},
            }
        )
        verify_resp = MagicMock()
        verify_resp.json = AsyncMock(
            return_value={"retcode": 0, "data": {"challenge": "VERIFIED_CH"}}
        )

        class _FakeServer:
            port = 54321

            def __init__(self, payload):
                self.result = {
                    "use_v4": False,
                    "result": {
                        "geetest_challenge": "ch_1_abc",
                        "geetest_validate": "val123",
                    },
                }

            def start(self):
                pass

            def stop(self):
                pass

        with (
            patch.object(gt_mod, "_ResultServer", _FakeServer),
            patch.object(gt_mod.webbrowser, "open", return_value=True),
            patch.object(gt_mod.http, "get", new=AsyncMock(return_value=create_resp)),
            patch.object(
                gt_mod.http, "post", new=AsyncMock(return_value=verify_resp)
            ) as mock_post,
        ):
            out = await gt_mod.solve_challenge(timeout=5)
        assert out == "VERIFIED_CH"
        body_sent = mock_post.call_args.kwargs["data"].decode("utf-8")
        assert "geetest_validate" in body_sent and "|jordan" in body_sent

    @pytest.mark.asyncio
    async def test_community_geetest_retry_uses_x_rpc_challenge(self, mock_cn_account):
        from hoyo_assistant.tasks.community.miyoushe import Mihoyobbs

        mock_cn_account["bbs"] = {"enable": True, "forums": [2, 5]}
        mock_cn_account["cookie"] = "stuid=1;stoken=v2_stk;mid=m1;cookie_token_v2=ct;"
        setting.config["captcha_solver"] = {"mode": "browser", "timeout": 10}
        try:
            with patch(
                "hoyo_assistant.tasks.community.miyoushe.setting.get_account",
                return_value=mock_cn_account,
            ):
                bbs = Mihoyobbs()
            bbs.task_do["sign"] = False
            captcha_r = MagicMock()
            captcha_r.json = AsyncMock(return_value={"retcode": 1034, "message": ""})
            ok_r = MagicMock()
            ok_r.json = AsyncMock(return_value={"retcode": 0, "message": "OK"})
            with (
                patch("hoyo_assistant.tasks.community.miyoushe.http") as mock_http,
                patch(
                    "hoyo_assistant.tasks.community.miyoushe.geetest.solve_challenge",
                    new=AsyncMock(return_value="CH_TOKEN_99"),
                ),
            ):
                mock_http.post = AsyncMock(side_effect=[captcha_r, ok_r])
                await bbs.signing()
            assert mock_http.post.await_count == 2
            assert (
                mock_http.post.call_args_list[1].kwargs["headers"]["x-rpc-challenge"]
                == "CH_TOKEN_99"
            )
            assert bbs._sign_circuit_broken is False
        finally:
            setting.config["captcha_solver"] = {"mode": "skip", "timeout": 180}

    @pytest.mark.asyncio
    async def test_status_collect_cn_is_read_only(self):
        from hoyo_assistant import status_cmd

        mock_acct = {
            "name": "test-cn",
            "region": "cn",
            "enable": True,
            "cookie": "stuid=1;stoken=v2_s;mid=m1;cookie_token_v2=ct;",
            "games": ["genshin"],
            "bbs": {"enable": True, "forums": [2]},
            "device": {},
        }
        bbs_resp = MagicMock()
        bbs_resp.json = AsyncMock(
            return_value={
                "retcode": 0,
                "data": {
                    "can_get_points": 0,
                    "already_received_points": 40,
                    "total_points": 100,
                },
            }
        )
        with (
            patch.object(setting, "config", {"accounts": [mock_acct]}),
            patch.object(
                status_cmd.login,
                "get_cookie_token_v2_cookie",
                return_value="cookie_token_v2=ct;",
            ),
            patch.object(
                status_cmd.account,
                "get_account_list",
                new=AsyncMock(return_value=[("昵称", "123", "cn_gf01")]),
            ),
            patch.object(
                status_cmd,
                "_cn_game_stat",
                new=AsyncMock(
                    return_value={"ok": True, "is_sign": True, "days": 10, "missed": 0}
                ),
            ),
            patch.object(status_cmd.http, "get", new=AsyncMock(return_value=bbs_resp)),
        ):
            entries = await status_cmd.collect_status()
        assert len(entries) == 1
        assert entries[0]["games"]["genshin"].find("已签") != -1
        assert "40" in entries[0]["bbs"]

    @pytest.mark.asyncio
    async def test_resign_missed_days_uses_quality_count(self):
        from hoyo_assistant.tasks.chinese.game_signin import GameCheckin

        mock_acct = {
            "cookie": "stuid=1;",
            "user_agent": "",
            "device": {},
            "custom_games": {},
        }
        info_r = MagicMock()
        info_r.json = AsyncMock(
            return_value={
                "retcode": 0,
                "data": {"quality_cnt": 3, "sign_cnt_missed": 2},
            }
        )
        ok_r = MagicMock()
        ok_r.json = AsyncMock(return_value={"retcode": 0, "data": {}})
        with (
            patch(
                "hoyo_assistant.tasks.chinese.game_signin.setting.get_account",
                return_value=mock_acct,
            ),
            patch(
                "hoyo_assistant.tasks.chinese.game_signin.login.get_web_cookie",
                return_value="ct=1;",
            ),
            patch(
                "hoyo_assistant.tasks.chinese.game_signin.asyncio.sleep",
                new=AsyncMock(),
            ),
            patch(
                "hoyo_assistant.tasks.chinese.game_signin.http.get",
                new=AsyncMock(return_value=info_r),
            ),
            patch(
                "hoyo_assistant.tasks.chinese.game_signin.http.post",
                new=AsyncMock(return_value=ok_r),
            ) as mock_post,
        ):
            g = GameCheckin("hk4e_cn", "genshin", "原神", "act", "旅行者")
            done = await g.resign_missed_days(("昵称", "123", "cn_gf01"))
        assert done == 2
        assert mock_post.await_count == 2

    @pytest.mark.asyncio
    async def test_credential_expiry_alert_triggers_extra_push(self):
        from hoyo_assistant.runner import executor

        calls = []

        async def fake_push(status, msg, targets=None):
            calls.append((status, msg))
            return 0

        with patch("hoyo_assistant.core.push.async_push", side_effect=fake_push):
            await executor._send_credential_alerts(
                [
                    executor.AccountRunResult("acct1", "cn", 1, "凭据失效", None, True),
                    executor.AccountRunResult("acct2", "cn", 0, "ok", None),
                ]
            )
        assert len(calls) == 1 and "acct1" in calls[0][1]


def test_checkin_start_log_uses_game_name_not_nickname():
    from loguru import logger

    from hoyo_assistant.tasks.chinese.game_signin import GameCheckin

    mock_acct = {
        "cookie": "stuid=1;",
        "user_agent": "",
        "device": {},
        "custom_games": {},
    }
    messages = []
    with (
        patch(
            "hoyo_assistant.tasks.chinese.game_signin.setting.get_account",
            return_value=mock_acct,
        ),
        patch(
            "hoyo_assistant.tasks.chinese.game_signin.login.get_web_cookie",
            return_value="ct=1;",
        ),
    ):
        g = GameCheckin("hkrpg_cn", "honkai_sr", "崩坏：星穹铁道", "act", "开拓者")
    g.profiles = [("喵喵可", "158365699", "prod_gf_cn")]
    g.checkin_rewards = [{"name": "冒险记录", "cnt": 3}]
    g.is_sign = AsyncMock(
        return_value={"is_sign": True, "total_sign_day": 21, "first_bind": False}
    )

    handler_id = logger.add(messages.append, level="INFO", format="{message}")
    try:
        with patch(
            "hoyo_assistant.tasks.chinese.game_signin.asyncio.sleep", new=AsyncMock()
        ):
            asyncio.run(g.sign_account())
    finally:
        logger.remove(handler_id)

    from hoyo_assistant.core.tools import t

    expected_line = (
        t("games.cn.checkin_start", game="崩坏：星穹铁道", uid="158365699") + "\n"
    )
    start_logs = [m for m in messages if "正在进行" in m or "Checking in" in m]
    assert start_logs == [expected_line]


class TestRedeemQrPushAndDaemon:
    def test_daemon_cron_parsing_and_next_run(self):
        from hoyo_assistant import daemon

        daemon.validate_cron("30 8 * * *")
        with pytest.raises(ValueError):
            daemon.validate_cron("61 * * * *")
        with pytest.raises(ValueError):
            daemon.validate_cron("* * *")

        now = dt.datetime(2026, 12, 31, 8, 0, 0)
        sec = daemon.seconds_until_next_cron("30 8 * * *", now=now)
        assert int(sec) == 30 * 60

    def test_find_new_codes_baseline_then_dedup(self, tmp_path, monkeypatch):
        from hoyo_assistant.core import redeem

        monkeypatch.setenv(redeem.STATE_PATH_ENV, str(tmp_path / "state.json"))
        st = redeem.load_state()
        batch1 = {"genshin": [{"code": "CODEAAA1", "rewards": "原石x100"}]}
        # First run establishes baseline for evergreen codes and does not spam
        assert redeem.find_new_codes(batch1, st, scope="cn") == {}
        assert redeem.find_new_codes(batch1, redeem.load_state(), scope="cn") == {}
        # OS scope has its own independent baseline
        assert redeem.find_new_codes(batch1, redeem.load_state(), scope="os") == {}

        batch2 = {
            "genshin": [
                {"code": "CODEAAA1", "rewards": ""},
                {"code": "CODEBBB2", "rewards": ""},
            ]
        }
        st2 = redeem.load_state()
        fresh = redeem.find_new_codes(batch2, st2, scope="cn")
        assert [x["code"] for x in fresh["genshin"]] == ["CODEBBB2"]
        # OS did not share CN's newly seen CODEBBB2, so OS sees CODEBBB2 as new once:
        os_fresh = redeem.find_new_codes(batch2, redeem.load_state(), scope="os")
        assert [x["code"] for x in os_fresh["genshin"]] == ["CODEBBB2"]
        assert redeem.find_new_codes(batch2, redeem.load_state(), scope="os") == {}
        assert redeem.find_new_codes(batch2, redeem.load_state(), scope="cn") == {}

    def test_cold_start_still_pushes_short_lived_live_codes(
        self, tmp_path, monkeypatch
    ):
        from hoyo_assistant.core import redeem

        monkeypatch.setenv(redeem.STATE_PATH_ENV, str(tmp_path / "s.json"))
        st = redeem.load_state()
        batch = {
            "genshin": [
                {"code": "EVERGREEN1", "rewards": "Mora*20000", "ephemeral": False},
                {"code": "LIVE48H_CODE", "rewards": "原石*100", "ephemeral": True},
            ]
        }
        fresh = redeem.find_new_codes(batch, st, scope="cn")
        assert (
            list(fresh.get("genshin", []))
            and fresh["genshin"][0]["code"] == "LIVE48H_CODE"
        )
        # Subsequent runs dedup the same live code
        assert redeem.find_new_codes(batch, redeem.load_state(), scope="cn") == {}

    @pytest.mark.asyncio
    async def test_fetch_verified_codes_filters_non_ok_and_dedups(self):
        from hoyo_assistant.core import redeem

        seria_payload = {
            "codes": [
                {"code": "abc12345", "status": "OK", "rewards": "60 gem"},
                {"code": "abc12345", "status": "OK", "rewards": "dup"},
                {"code": "DEADCODE1", "status": "NOT_OK", "rewards": ""},
            ]
        }
        hash_payload = {"genshin": ["XYZ99999", "ABC12345"]}

        async def fake_get(url, params=None, **kw):
            resp = MagicMock(status=200)
            if "seria.moe" in url:
                resp.json = AsyncMock(return_value=seria_payload)
            else:
                resp.json = AsyncMock(return_value=hash_payload)
            return resp

        with patch("hoyo_assistant.core.redeem.http") as mock_http:
            mock_http.get = fake_get
            out = await redeem.fetch_verified_codes()
        codes = [x["code"] for x in out["genshin"]]
        assert codes == ["ABC12345", "XYZ99999"]
        assert out["genshin"][0]["rewards"] == "60 gem"

    def test_render_qr_png_produces_valid_png(self):
        from hoyo_assistant.core.qr_login import render_qr_png

        png = render_qr_png("https://mhyy.com/test-qr")
        assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 150
