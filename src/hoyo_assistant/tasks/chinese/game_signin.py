import asyncio
import json
import random
from typing import Any, cast

from ...core import CookieError, account, geetest, http, log, login, setting, t, tools
from ...core.constants import (
    ACT_ID_CN_GENSHIN,
    ACT_ID_CN_HONKAI2,
    ACT_ID_CN_HONKAI3RD,
    ACT_ID_CN_HONKAI_SR,
    ACT_ID_CN_PLANET,
    ACT_ID_CN_TEARS_OF_THEMIS,
    ACT_ID_CN_ZZZ,
    CN_GAME_LANG,
    DELAY_REWARD_RETRY_SECONDS,
    DELAY_SIGN_RANGE,
    MIHOYOBBS_ACCEPT_LANGUAGE,
    MIHOYOBBS_CLIENT_TYPE,
    MIHOYOBBS_CLIENT_TYPE_WEB,
    MIHOYOBBS_VERSION,
    MIHOYOBBS_X_REQUESTED_WITH,
    ORIGIN_MIHOYO_ACT,
    ORIGIN_MIHOYO_WEBSTATIC,
    REF_BH2_SIGN,
    REF_BH3_SIGN,
    REF_GENSHIN_SIGN,
    REF_NXX_SIGN,
    RetCode,
)
from ...core.models import TaskReport


def is_captcha_solver_enabled() -> bool:
    """Return True when interactive browser Geetest is enabled and running on a TTY."""
    cfg = setting.config.get("captcha_solver") or {}
    if isinstance(cfg, dict):
        return str(cfg.get("mode", "skip")).lower() == "browser"
    return str(cfg).lower() == "browser"


class GameCheckin:
    def __init__(
        self,
        game_id: str,
        game_mid: str,
        game_name: str,
        act_id: str,
        player_name: str = "Player",
    ) -> None:
        self.game_id = game_id
        self.game_mid = game_mid
        self.game_name = game_name
        self.act_id = act_id
        self.player_name = player_name
        self._luna_host = self.game_id.split("_")[0]
        self.rewards_api = f"https://api-takumi.mihoyo.com/event/luna/{self._luna_host}/home?lang={CN_GAME_LANG}"
        self.is_sign_api = f"https://api-takumi.mihoyo.com/event/luna/{self._luna_host}/info?lang={CN_GAME_LANG}"
        self.sign_api = (
            f"https://api-takumi.mihoyo.com/event/luna/{self._luna_host}/sign"
        )
        self.headers: dict[str, str] = {}
        self.profiles: list[Any] = []
        self.checkin_rewards: list[Any] = []
        self.set_headers()

    async def init(self) -> None:
        self.profiles = await account.get_account_list(self.game_id, self.headers)
        if len(self.profiles) != 0:
            self.checkin_rewards = await self.get_checkin_rewards()

    def _apply_game_headers(self) -> None:
        """Apply game-specific headers. Subclasses override this so cookie refreshes preserve them."""

    def set_headers(self) -> None:
        cn_cfg = setting.get_account()
        raw_cookie = str(cn_cfg.get("cookie", ""))
        web_cookie = login.get_cookie_token_v2_cookie()
        device_cfg = cn_cfg.get("device") or {}
        device_id = device_cfg.get("id") or (
            tools.get_device_id(raw_cookie) if raw_cookie else ""
        )
        self.headers = {
            "Accept": "application/json, text/plain, */*",
            "DS": tools.get_ds(web=True),
            "Origin": ORIGIN_MIHOYO_WEBSTATIC,
            "x-rpc-app_version": MIHOYOBBS_VERSION,
            "User-Agent": tools.resolve_user_agent(cn_cfg.get("user_agent", "")),
            "x-rpc-client_type": MIHOYOBBS_CLIENT_TYPE_WEB,
            "Referer": f"{REF_GENSHIN_SIGN}?act_id={self.act_id}",
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": MIHOYOBBS_ACCEPT_LANGUAGE,
            "X-Requested-With": MIHOYOBBS_X_REQUESTED_WITH,
            "Cookie": web_cookie,
            "x-rpc-device_id": device_id,
        }
        if device_cfg.get("fp"):
            self.headers["x-rpc-device_fp"] = device_cfg["fp"]
        self._apply_game_headers()

    def _format_reward(self, index: int) -> str:
        """Safely format reward at 0-based index without raising IndexError."""
        if 0 <= index < len(self.checkin_rewards):
            return tools.get_item(self.checkin_rewards[index])
        return t("games.cn.unknown_reward")

    def _get_black_list(self) -> list[str]:
        """Return configured blacklist UIDs for this game (top-level + custom game)."""
        cn_cfg = setting.get_account()
        black_list: list[str] = list(
            (cn_cfg.get("black_list") or {}).get(self.game_mid) or []
        )
        custom_cfg = (cn_cfg.get("custom_games") or {}).get(self.game_mid)
        if isinstance(custom_cfg, dict):
            for uid in custom_cfg.get("black_list") or []:
                if uid not in black_list:
                    black_list.append(uid)
        return black_list

    async def get_checkin_rewards(self) -> list[Any]:
        log.info(t("games.cn.getting_rewards", name=self.game_name))
        max_retry = 3
        for i in range(max_retry):
            try:
                response = await http.get(
                    self.rewards_api,
                    params={"act_id": self.act_id},
                    headers=self.headers,
                    use_cache=(i == 0),
                )
                data = await response.json()
                if data["retcode"] == RetCode.OK:
                    return cast(list[Any], data["data"]["awards"])
                log.warning(t("games.cn.getting_rewards_retry", retry=i + 1))
            except Exception as e:
                log.warning(t("games.cn.getting_rewards_error", error=e, retry=i + 1))
            await asyncio.sleep(DELAY_REWARD_RETRY_SECONDS)
        log.warning(t("games.cn.getting_rewards_fail"))
        return []

    async def is_sign(self, region: str, uid: str, update: bool = False) -> Any:
        req = await http.get(
            url=self.is_sign_api,
            params={"act_id": self.act_id, "region": region, "uid": uid},
            headers=self.headers,
            use_cache=False,
        )
        data = await req.json()
        if data["retcode"] != RetCode.OK:
            if not update and await login.update_cookie_token():
                self.set_headers()
                return await self.is_sign(region, uid, True)
            log.warning(t("games.cn.getting_info_fail"))
            log.debug(f"Response: {data}")
            raise CookieError(t("account.cookie_invalid"))
        return data["data"]

    async def check_in(
        self, profile: list[Any], *, challenge: str | None = None
    ) -> Any:
        payload_obj = {
            "act_id": self.act_id,
            "region": profile[2],
            "uid": profile[1],
        }
        body_str = json.dumps(payload_obj, separators=(",", ":"))
        header = self.headers.copy()
        header["Content-Type"] = "application/json"
        header["Origin"] = ORIGIN_MIHOYO_ACT
        header["Referer"] = "https://act.mihoyo.com"
        header["DS"] = tools.get_ds2("", body_str)
        header["x-rpc-client_type"] = MIHOYOBBS_CLIENT_TYPE
        if challenge:
            header["x-rpc-challenge"] = challenge
        result = await http.post(
            self.sign_api, headers=header, data=body_str.encode("utf-8")
        )
        if result.status == 429:
            log.warning(t("games.cn.rate_limit"))
        return result

    def _is_captcha_resp(self, data: dict[str, Any]) -> bool:
        retcode = data.get("retcode")
        raw_p = data.get("data")
        payload: dict[str, Any] = raw_p if isinstance(raw_p, dict) else {}
        return retcode == RetCode.CAPTCHA_TRIGGERED or (
            retcode == RetCode.OK and bool(payload.get("success"))
        )

    async def _resolve_challenge(
        self, profile: list[Any], data: dict[str, Any]
    ) -> str | None:
        """Attempt interactive Geetest (if enabled & TTY) for a captcha-blocked response."""
        if not is_captcha_solver_enabled():
            return None
        raw_p = data.get("data")
        payload: dict[str, Any] = raw_p if isinstance(raw_p, dict) else {}
        gt = str(payload.get("gt") or "")
        ch = str(payload.get("challenge") or "")
        if gt and ch and payload.get("is_risk"):
            return await geetest.solve_inline_luna_challenge(gt, ch)
        timeout = float(
            (setting.config.get("captcha_solver") or {}).get("timeout", 180)
        )
        return await geetest.solve_challenge(timeout=timeout)

    async def sign_account(self) -> TaskReport:
        return_data = f"{self.game_name}: "
        if not self.profiles:
            log.warning(t("games.cn.no_account", name=self.game_name))
            return_data += t("games.cn.no_account_msg", name=self.game_name)
            return TaskReport(return_data, had_error=False, had_success=True)
        black_list = self._get_black_list()
        had_error = False
        had_success = False
        had_captcha = False
        for profile in self.profiles:
            if profile[1] in black_list:
                log.info(t("games.cn.blacklisted", uid=profile[1]))
                continue
            log.info(t("games.cn.checkin_start", game=self.game_name, uid=profile[1]))
            await asyncio.sleep(random.randint(*DELAY_SIGN_RANGE))
            is_data = await self.is_sign(region=profile[2], uid=profile[1])
            if not isinstance(is_data, dict):
                log.warning(t("games.cn.getting_info_fail"))
                return_data += t("games.cn.sign_fail_account", uid=profile[1])
                had_error = True
                continue
            if is_data.get("first_bind", False):
                log.warning(
                    t("games.cn.first_bind", game=self.game_name, uid=profile[1])
                )
                had_success = True
                continue
            total_days = int(is_data.get("total_sign_day", 0))
            signed_days = total_days
            captcha_hit = False

            if is_data.get("is_sign", False):
                signed_ok = True
                reward_item = self._format_reward(max(signed_days - 1, 0))
                log.info(
                    t(
                        "games.cn.checkin_already",
                        game=self.game_name,
                        uid=profile[1],
                        reward=reward_item,
                    )
                )
            else:
                signed_ok = False
                await asyncio.sleep(random.randint(*DELAY_SIGN_RANGE))
                challenge: str | None = None
                for _attempt in range(2):
                    req = await self.check_in(profile, challenge=challenge)
                    challenge = None
                    if req is None or req.status == 429:
                        break
                    data = await req.json()
                    if not isinstance(data, dict):
                        break
                    retcode = data.get("retcode")
                    raw_p = data.get("data")
                    p: dict[str, Any] = raw_p if isinstance(raw_p, dict) else {}
                    if retcode == RetCode.OK and p.get("success") == 0:
                        signed_ok = True
                        signed_days = total_days + 1
                        reward_item = self._format_reward(max(signed_days - 1, 0))
                        log.info(
                            t(
                                "games.cn.checkin_success",
                                game=self.game_name,
                                uid=profile[1],
                                reward=reward_item,
                            )
                        )
                        break
                    if retcode == RetCode.ALREADY_SIGNED_IN:
                        signed_ok = True
                        signed_days = total_days
                        reward_item = self._format_reward(max(signed_days - 1, 0))
                        log.info(
                            t(
                                "games.cn.checkin_already",
                                game=self.game_name,
                                uid=profile[1],
                                reward=reward_item,
                            )
                        )
                        break
                    if self._is_captcha_resp(data):
                        captcha_hit = True
                        ch_token = await self._resolve_challenge(profile, data)
                        if ch_token:
                            challenge = ch_token
                            continue
                    else:
                        log.warning(
                            t(
                                "games.cn.checkin_fail",
                                game=self.game_name,
                                uid=profile[1],
                                reason=f"{data.get('message', '')}({retcode})",
                            )
                        )
                        had_error = True
                    break

            if signed_ok:
                reward_item_final = self._format_reward(max(signed_days - 1, 0))
                return_data += t(
                    "games.cn.sign_success_msg",
                    uid=profile[1],
                    days=signed_days,
                    reward=reward_item_final,
                )
                had_success = True
            elif captcha_hit:
                had_captcha = True
                log.warning(t("games.cn.captcha_trigger"))
                return_data += t("games.cn.sign_fail_captcha", uid=profile[1])
            else:
                return_data += t("games.cn.sign_fail_account", uid=profile[1])
                had_error = True

        if (setting.get_account() or {}).get("resign"):
            for profile in self.profiles:
                try:
                    done = await self.resign_missed_days(profile)
                    if done > 0:
                        return_data += "\n" + t("games.cn.resign_summary", count=done)
                        had_success = True
                except Exception as e:
                    log.debug(f"补签跳过：{e}")
        return TaskReport(
            return_data,
            had_error=had_error,
            had_success=had_success,
            had_captcha=had_captcha,
        )

    async def resign_missed_days(self, profile: tuple[str, str, str]) -> int:
        """Use available free/monthly resign chances for missed days (best effort)."""
        base = self.sign_api.rsplit("/", 1)[0]
        info_url = f"{base}/resign_info?lang={CN_GAME_LANG}"
        resign_url = f"{base}/resign"
        body_obj = {"act_id": self.act_id, "region": profile[2], "uid": profile[1]}
        body_str = json.dumps(body_obj, separators=(",", ":"))
        headers = self.headers.copy()
        headers["Content-Type"] = "application/json"
        headers["Origin"] = ORIGIN_MIHOYO_ACT
        headers["Referer"] = "https://act.mihoyo.com"
        headers["x-rpc-client_type"] = MIHOYOBBS_CLIENT_TYPE

        info_resp = await http.get(
            info_url, params=body_obj, headers=headers, use_cache=False
        )
        info_data = await info_resp.json()
        if not isinstance(info_data, dict) or info_data.get("retcode") != RetCode.OK:
            return 0
        info = info_data.get("data") or {}
        quality_left = int(info.get("quality_cnt") or 0)
        missed = int(info.get("sign_cnt_missed") or 0)
        count = min(quality_left, missed)
        done = 0
        for _ in range(count):
            await asyncio.sleep(random.randint(2, 4))
            h = dict(headers)
            h["DS"] = tools.get_ds2("", body_str)
            r = await http.post(resign_url, data=body_str.encode("utf-8"), headers=h)
            d = await r.json()
            if isinstance(d, dict) and d.get("retcode") == RetCode.OK:
                done += 1
                log.info(t("games.cn.resign_ok", game=self.game_name, uid=profile[1]))
            else:
                break
        return done


class Honkai2(GameCheckin):
    def __init__(self) -> None:
        super().__init__(
            "bh2_cn",
            "honkai2",
            t("games.names.honkai2"),
            ACT_ID_CN_HONKAI2,
            t("games.titles.honkai2"),
        )

    def _apply_game_headers(self) -> None:
        self._luna_host = "bh2"
        base = "https://api-takumi.mihoyo.com/event/luna/bh2"
        self.rewards_api = f"{base}/home?lang={CN_GAME_LANG}"
        self.is_sign_api = f"{base}/info?lang={CN_GAME_LANG}"
        self.sign_api = f"{base}/sign"
        self.headers["x-rpc-signgame"] = "bh2"
        self.headers["Referer"] = (
            f"{REF_BH2_SIGN}?bbs_auth_required"
            f"=true&act_id={ACT_ID_CN_HONKAI2}&bbs_presentation_style=fullscreen"
            "&utm_source=bbs&utm_medium=mys&utm_campaign=icon"
        )


class Honkai3rd(GameCheckin):
    def __init__(self) -> None:
        super().__init__(
            "bh3_cn",
            "honkai3rd",
            t("games.names.honkai3rd"),
            ACT_ID_CN_HONKAI3RD,
            t("games.titles.honkai3rd"),
        )

    def _apply_game_headers(self) -> None:
        base = "https://api-takumi.mihoyo.com/event/luna/bh3"
        self.rewards_api = f"{base}/home?lang={CN_GAME_LANG}"
        self.is_sign_api = f"{base}/info?lang={CN_GAME_LANG}"
        self.sign_api = f"{base}/sign"
        self.headers["Referer"] = (
            f"{REF_BH3_SIGN}?bbs_auth_required"
            f"=true&act_id={ACT_ID_CN_HONKAI3RD}&bbs_presentation_style=fullscreen"
            "&utm_source=bbs&utm_medium=mys&utm_campaign=icon"
        )
        self.headers["x-rpc-signgame"] = "bh3"


class TearsOfThemis(GameCheckin):
    def __init__(self) -> None:
        super().__init__(
            "nxx_cn",
            "tears_of_themis",
            t("games.names.tears_of_themis"),
            ACT_ID_CN_TEARS_OF_THEMIS,
            t("games.titles.tears_of_themis"),
        )

    def _apply_game_headers(self) -> None:
        self.headers["Referer"] = (
            f"{REF_NXX_SIGN}?bbs_auth_required=true&bbs_presentation_style=fullscreen&act_id={ACT_ID_CN_TEARS_OF_THEMIS}"
        )
        self.headers["x-rpc-signgame"] = "nxx"


class Genshin(GameCheckin):
    def __init__(self) -> None:
        super().__init__(
            "hk4e_cn",
            "genshin",
            t("games.names.genshin"),
            ACT_ID_CN_GENSHIN,
            t("games.titles.genshin"),
        )

    def _apply_game_headers(self) -> None:
        self.headers["Origin"] = ORIGIN_MIHOYO_ACT
        self.headers["x-rpc-signgame"] = "hk4e"


class Honkaisr(GameCheckin):
    def __init__(self) -> None:
        super().__init__(
            "hkrpg_cn",
            "honkai_sr",
            t("games.names.honkai_sr"),
            ACT_ID_CN_HONKAI_SR,
            t("games.titles.honkai_sr"),
        )

    def _apply_game_headers(self) -> None:
        self.headers["Origin"] = ORIGIN_MIHOYO_ACT
        self.headers["x-rpc-signgame"] = "hkrpg"


class ZZZ(GameCheckin):
    def __init__(self) -> None:
        super().__init__(
            "nap_cn", "zzz", t("games.names.zzz"), ACT_ID_CN_ZZZ, t("games.titles.zzz")
        )
        base = "https://act-nap-api.mihoyo.com/event/luna/zzz"
        self.rewards_api = f"{base}/home?lang={CN_GAME_LANG}"
        self.is_sign_api = f"{base}/info?lang={CN_GAME_LANG}"
        self.sign_api = f"{base}/sign"

    def _apply_game_headers(self) -> None:
        self.headers["Origin"] = ORIGIN_MIHOYO_ACT
        self.headers["X-Rpc-Signgame"] = "zzz"


class Planet(GameCheckin):
    def __init__(self) -> None:
        super().__init__(
            "hyg_cn",
            "planet",
            t("games.names.planet"),
            ACT_ID_CN_PLANET,
            t("games.titles.planet"),
        )

    def _apply_game_headers(self) -> None:
        self.headers["Origin"] = ORIGIN_MIHOYO_ACT
        self.headers["X-Rpc-Signgame"] = "hyg"
        self.headers["Referer"] = (
            f"{ORIGIN_MIHOYO_ACT}/planet/community/signin/index.html"
            f"?act_id={ACT_ID_CN_PLANET}"
        )


class CustomCNGameCheckin(GameCheckin):
    """Configurable CN game check-in for newly launched titles (e.g., Petit Planet / HNA)."""

    def __init__(self, game_mid: str, spec: dict[str, Any]) -> None:
        self._origin = str(spec.get("origin") or ORIGIN_MIHOYO_ACT)
        self._referer = str(spec.get("referer") or "")
        self._signgame = str(spec.get("signgame") or "")
        super().__init__(
            game_id=str(spec["game_biz"]),
            game_mid=game_mid,
            game_name=str(spec.get("name") or game_mid),
            act_id=str(spec["act_id"]),
            player_name=str(spec.get("player_name") or t("games.titles.honkai2")),
        )
        api_base = str(spec.get("api_base") or "").rstrip("/")
        if api_base:
            self.rewards_api = f"{api_base}/home?lang={CN_GAME_LANG}"
            self.is_sign_api = f"{api_base}/info?lang={CN_GAME_LANG}"
            self.sign_api = f"{api_base}/sign"
        else:
            host = self._luna_host
            self.rewards_api = f"https://api-takumi.mihoyo.com/event/luna/{host}/home?lang={CN_GAME_LANG}"
            self.is_sign_api = f"https://api-takumi.mihoyo.com/event/luna/{host}/info?lang={CN_GAME_LANG}"
            self.sign_api = f"https://api-takumi.mihoyo.com/event/luna/{host}/sign"

    def _apply_game_headers(self) -> None:
        if self._origin:
            self.headers["Origin"] = self._origin
        if self._referer:
            self.headers["Referer"] = self._referer
        if self._signgame:
            self.headers["x-rpc-signgame"] = self._signgame


async def checkin_game(
    game_name: str, game_module: type, game_print_name: str = ""
) -> TaskReport:
    enabled_games = setting.get_account().get("games") or []
    if game_name in enabled_games:
        await asyncio.sleep(random.randint(*DELAY_SIGN_RANGE))
        if game_print_name == "":
            game_print_name = game_name
        instance = game_module()
        await instance.init()
        res = await instance.sign_account()
        return TaskReport(
            f"\n\n{res}",
            had_error=getattr(res, "had_error", False),
            had_success=getattr(res, "had_success", bool(res)),
            had_captcha=getattr(res, "had_captcha", False),
        )
    return TaskReport("", had_error=False, had_success=False)


async def run_task() -> TaskReport:
    games = [
        ("honkai2", Honkai2, "games.names.honkai2"),
        ("honkai3rd", Honkai3rd, "games.names.honkai3rd"),
        ("tears_of_themis", TearsOfThemis, "games.names.tears_of_themis"),
        ("genshin", Genshin, "games.names.genshin"),
        ("honkai_sr", Honkaisr, "games.names.honkai_sr"),
        ("zzz", ZZZ, "games.names.zzz"),
        ("planet", Planet, "games.names.planet"),
    ]
    return_data = ""
    had_error = False
    had_success = False
    had_captcha = False

    for game_name, game_module, name_key in games:
        try:
            part = await checkin_game(game_name, game_module, t(name_key))
        except Exception as e:
            log.warning(t("games.cn.task_error", error=e))
            had_error = True
            part = TaskReport(
                f"\n\n{t(name_key)}: {t('games.cn.task_error', error=e)}",
                had_error=True,
                had_success=False,
            )
        return_data += part
        if getattr(part, "had_error", False):
            had_error = True
        if getattr(part, "had_success", bool(part)):
            had_success = True
        if getattr(part, "had_captcha", False):
            had_captcha = True

    custom_games = setting.get_account().get("custom_games") or {}
    for game_mid, spec in custom_games.items():
        if (
            isinstance(spec, dict)
            and spec.get("enable", True)
            and spec.get("game_biz")
            and spec.get("act_id")
        ):
            display_name = str(spec.get("name") or game_mid)
            try:
                await asyncio.sleep(random.randint(*DELAY_SIGN_RANGE))
                instance = CustomCNGameCheckin(game_mid, spec)
                await instance.init()
                res = await instance.sign_account()
            except Exception as e:
                log.warning(t("games.cn.task_error", error=e))
                had_error = True
                return_data += (
                    f"\n\n{display_name}: {t('games.cn.task_error', error=e)}"
                )
                continue
            return_data += f"\n\n{res}"
            if getattr(res, "had_error", False):
                had_error = True
            if getattr(res, "had_success", bool(res)):
                had_success = True
            if getattr(res, "had_captcha", False):
                had_captcha = True

    return TaskReport(
        return_data,
        had_error=had_error,
        had_success=had_success,
        had_captcha=had_captcha,
    )
