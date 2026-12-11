import asyncio
import json
import random
from typing import Any, cast

import aiohttp

from ...core import StokenError, http, log, login, setting, t, tools
from ...core.constants import (
    API_BBS_GAME_LIST,
    API_BBS_SIGN,
    API_BBS_TASKS_LIST,
    BBS_API_HOST,
    DELAY_BBS_RANGE,
    MIHOYOBBS_ACCEPT_LANGUAGE,
    MIHOYOBBS_APP_UA,
    MIHOYOBBS_CHANNEL,
    MIHOYOBBS_CLIENT_TYPE,
    MIHOYOBBS_POST_TYPES,
    MIHOYOBBS_SYS_VERSION,
    MIHOYOBBS_VERIFY_KEY,
    MIHOYOBBS_VERSION,
    MIHOYOBBS_X_REQUESTED_WITH,
    ORIGIN_MIHOYO_WEBSTATIC,
    REFERER_MIHOYO_APP,
    RetCode,
)
from ...core.models import TaskReport


async def wait() -> None:
    await asyncio.sleep(random.randint(*DELAY_BBS_RANGE))


async def fetch_bbs_game_list() -> dict[int, dict[str, str]]:
    """Fetch the live MiYoUShe community game list for syncing newly added forums."""
    try:
        req = await http.get(url=API_BBS_GAME_LIST, use_cache=True)
        data = await req.json()
        if data.get("retcode") != RetCode.OK:
            return {}
        items = (data.get("data") or {}).get("list") or []
        result: dict[int, dict[str, str]] = {}
        for item in items:
            raw_id = item.get("id")
            name = item.get("name")
            if raw_id is not None and name:
                gid = int(raw_id)
                result[gid] = {
                    "id": str(gid),
                    "name": str(name),
                    "en_name": str(item.get("en_name", "")),
                    "op_name": str(item.get("op_name", "")),
                }
        return result
    except Exception as e:
        log.debug(f"Failed to fetch live MiYoUShe game list: {e}")
        return {}


class Mihoyobbs:
    def __init__(self) -> None:
        self.today_get_coins = 0
        self.today_have_get_coins = 0
        self.have_coins = 0
        cn_cfg = setting.get_account()
        self.bbs_config = cn_cfg["bbs"]
        self._unknown_forum_ids: list[int] = []
        tmp_list: list[dict[str, Any]] = []
        for i in self.bbs_config["forums"]:
            val = MIHOYOBBS_POST_TYPES.get(i)
            if val is not None:
                tmp_list.append(cast(dict[str, Any], val))
            else:
                self._unknown_forum_ids.append(int(i))
        self.bbs_list: list[dict[str, Any]] = tmp_list
        cookie = cn_cfg.get("cookie", "")
        device_cfg = cn_cfg.get("device") or {}
        device_id = device_cfg.get("id") or (
            tools.get_device_id(cookie) if cookie else ""
        )
        self.headers = {
            "DS": tools.get_ds(web=False),
            "cookie": login.get_stoken_cookie(),
            "x-rpc-client_type": MIHOYOBBS_CLIENT_TYPE,
            "x-rpc-app_version": MIHOYOBBS_VERSION,
            "x-rpc-sys_version": MIHOYOBBS_SYS_VERSION,
            "x-rpc-channel": MIHOYOBBS_CHANNEL,
            "x-rpc-device_id": device_id,
            "x-rpc-device_name": device_cfg.get("name", ""),
            "x-rpc-device_model": device_cfg.get("model", ""),
            "x-rpc-h265_supported": "1",
            "Referer": REFERER_MIHOYO_APP,
            "x-rpc-verify_key": MIHOYOBBS_VERIFY_KEY,
            "x-rpc-csm_source": "discussion",
            "Content-Type": "application/json; charset=UTF-8",
            "Host": BBS_API_HOST,
            "Connection": "Keep-Alive",
            "Accept-Encoding": "gzip",
            "User-Agent": MIHOYOBBS_APP_UA,
        }
        self.task_header = {
            "Accept": "application/json, text/plain, */*",
            "Origin": ORIGIN_MIHOYO_WEBSTATIC,
            "User-Agent": tools.resolve_user_agent(cn_cfg.get("user_agent", "")),
            "Referer": ORIGIN_MIHOYO_WEBSTATIC,
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": MIHOYOBBS_ACCEPT_LANGUAGE,
            "X-Requested-With": MIHOYOBBS_X_REQUESTED_WITH,
            "Cookie": login.get_web_cookie(),
        }
        if device_cfg.get("fp"):
            self.headers["x-rpc-device_fp"] = device_cfg["fp"]
        self.task_do = {
            "sign": False,
        }
        self._sign_error = False
        self._sign_captcha = False
        self._sign_captcha_all = False
        self._tasks_error = False

    async def sync_unknown_forums(self) -> None:
        """Resolve forum IDs not in the built-in table via the live MiYoUShe game list."""
        if not self._unknown_forum_ids:
            return
        remote_games = await fetch_bbs_game_list()
        if not remote_games:
            return
        for gid in self._unknown_forum_ids:
            forum = remote_games.get(gid)
            if forum is not None:
                self.bbs_list.append(forum)
                log.info(t("mihoyobbs.forum_synced", forum=forum["name"], gid=gid))
        self._unknown_forum_ids.clear()

    async def init(self) -> None:
        await self.sync_unknown_forums()
        await self._safe_get_tasks_list()

    async def _safe_get_tasks_list(self) -> bool:
        """Fetch the task list, degrading to ``False`` on transient failures.

        The task list only decides whether community check-in is still pending, so a
        timeout or server error here must not abort the whole community task: check-in
        uses an independent endpoint and is still worth attempting.
        """
        try:
            await self.get_tasks_list()
        except (TimeoutError, aiohttp.ClientError) as e:
            self._tasks_error = True
            log.warning(t("mihoyobbs.get_tasks_degraded", error=type(e).__name__))
            return False
        except StokenError:
            # Credentials are unusable; the caller decides whether to re-login.
            raise
        except Exception as e:
            self._tasks_error = True
            log.warning(t("mihoyobbs.get_tasks_degraded", error=type(e).__name__))
            return False
        return True

    async def get_tasks_list(self, update: bool = False) -> None:
        log.info(t("mihoyobbs.get_tasks"))
        req = await http.get(
            url=API_BBS_TASKS_LIST,
            params={"point_sn": "myb"},
            headers=self.task_header,
            use_cache=False,
        )
        data = await req.json()
        retcode = data.get("retcode", -1) if isinstance(data, dict) else -1
        message = str(data.get("message") or "") if isinstance(data, dict) else ""
        if retcode == RetCode.UNAUTHORIZED or "err" in message.lower():
            if not update and await login.update_cookie_token():
                self.task_header["Cookie"] = login.get_web_cookie()
                return await self.get_tasks_list(True)
            log.error(t("mihoyobbs.get_tasks_fail"))
            if retcode == RetCode.UNAUTHORIZED:
                await setting.clear_stoken()
                raise StokenError(t("account.stoken_error"))
            raise RuntimeError(
                message or f"MiYoUShe task list error (retcode={retcode})"
            )
        if retcode != RetCode.OK or not isinstance(data.get("data"), dict):
            raise RuntimeError(
                message or f"MiYoUShe task list failed (retcode={retcode})"
            )
        self.today_get_coins = data["data"]["can_get_points"]
        self.today_have_get_coins = data["data"]["already_received_points"]
        self.have_coins = data["data"]["total_points"]

        # 58 represents check-in
        tasks = {
            58: {"attr": "sign", "done": "is_get_award"},
        }
        missions = data["data"].get("states") or []
        if self.today_get_coins == 0:
            self.task_do["sign"] = True
        else:
            for task in tasks:
                mission_state = next(
                    (x for x in missions if x["mission_id"] == task), None
                )
                if mission_state is None:
                    continue
                do = tasks[task]
                if mission_state[do["done"]]:
                    self.task_do[do["attr"]] = True

        if data["data"]["can_get_points"] != 0:
            if len(missions) == 0:
                log.info(t("mihoyobbs.coins_today", coins=self.today_get_coins))
            else:
                new_day = missions[0]["mission_id"] >= 62
                if new_day:
                    log.info(t("mihoyobbs.coins_new_day", coins=self.today_get_coins))
                else:
                    log.info(t("mihoyobbs.coins_remain", coins=self.today_get_coins))

    async def signing(self) -> None:
        if self.task_do["sign"]:
            log.info(t("mihoyobbs.task_done"))
            return
        log.info(t("mihoyobbs.signing"))
        self._sign_error = False
        self._sign_captcha = False
        self._sign_captcha_all = False
        if not self.bbs_list:
            return
        captcha_count = 0
        success_count = 0
        header = self.headers.copy()
        for forum in self.bbs_list:
            forum_failed = False
            for _retry_count in range(2):
                post_data = json.dumps({"gids": forum["id"]}).replace(" ", "")
                header["DS"] = tools.get_ds2("", post_data)
                req = await http.post(url=API_BBS_SIGN, data=post_data, headers=header)
                log.debug(await req.text())
                data = await req.json()
                message = str(data.get("message") or "")
                if data["retcode"] == RetCode.CAPTCHA_TRIGGERED:
                    log.warning(t("mihoyobbs.sign_captcha"))
                    self._sign_captcha = True
                    captcha_count += 1
                    await wait()
                    forum_failed = False
                    break
                elif "err" not in message and data["retcode"] == RetCode.OK:
                    log.info(
                        t(
                            "mihoyobbs.sign_success",
                            forum=forum["name"],
                            message=message or "OK",
                        )
                    )
                    success_count += 1
                    await wait()
                    forum_failed = False
                    break
                elif data["retcode"] == RetCode.UNAUTHORIZED:
                    log.error(t("mihoyobbs.sign_cookie_expired"))
                    await setting.clear_stoken()
                    raise StokenError(t("account.stoken_error"))
                else:
                    log.error(t("mihoyobbs.sign_unknown_error", error=await req.text()))
                    forum_failed = True
            if forum_failed:
                self._sign_error = True
        self._sign_captcha_all = (
            success_count == 0
            and not self._sign_error
            and captcha_count == len(self.bbs_list)
        )

    async def run_task(self) -> TaskReport:
        await self.init()
        return_data = "米游社: "
        if self.task_do["sign"]:
            summary = t(
                "mihoyobbs.summary_done",
                got=self.today_have_get_coins,
                total=self.have_coins,
            )
            log.info(summary)
            return TaskReport(return_data + summary, had_error=False, had_success=True)

        # Without a task list the coin counters stay at 0; check-in still needs one pass.
        coins_pending = self.today_get_coins != 0 or self._tasks_error
        i = 0
        while self.bbs_list and coins_pending and i < 2:
            if i > 0:
                await wait()
            if self.bbs_config["enable"]:
                await self.signing()
            if self._sign_captcha_all:
                break
            if not await self._safe_get_tasks_list():
                break
            coins_pending = self.today_get_coins != 0
            i += 1

        if self._tasks_error:
            summary = t("mihoyobbs.summary_degraded")
        else:
            summary = t(
                "mihoyobbs.summary_remain",
                got=self.today_have_get_coins,
                can_get=self.today_get_coins,
                total=self.have_coins,
            )
        log.info(summary)
        if not self._sign_captcha_all:
            await wait()
        # A degraded task list means coin totals are unknown, so report it as a partial
        # failure instead of claiming success.
        return TaskReport(
            return_data + summary,
            had_error=self._sign_error or self._tasks_error,
            had_success=not self._sign_error,
            had_captcha=self._sign_captcha,
        )
