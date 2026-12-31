"""Read-only account & sign-in status pre-check (`hoyo-cli status`)."""

from __future__ import annotations

from typing import Any

from .core import account, http, login, setting, t, tools
from .core.constants import (
    ACT_ID_CN_GENSHIN,
    ACT_ID_CN_HONKAI2,
    ACT_ID_CN_HONKAI3RD,
    ACT_ID_CN_HONKAI_SR,
    ACT_ID_CN_PLANET,
    ACT_ID_CN_TEARS_OF_THEMIS,
    ACT_ID_CN_ZZZ,
    API_BBS_TASKS_LIST,
    CN_GAME_LANG,
    MIHOYOBBS_APP_UA,
    MIHOYOBBS_VERSION,
    RetCode,
)

CN_STATUS_GAMES: tuple[tuple[str, str, str, str], ...] = (
    ("genshin", "hk4e_cn", "hk4e", ACT_ID_CN_GENSHIN),
    ("honkai_sr", "hkrpg_cn", "hkrpg", ACT_ID_CN_HONKAI_SR),
    ("zzz", "nap_cn", "zzz", ACT_ID_CN_ZZZ),
    ("planet", "hyg_cn", "hyg", ACT_ID_CN_PLANET),
    ("honkai3rd", "bh3_cn", "bh3", ACT_ID_CN_HONKAI3RD),
    ("tears_of_themis", "nxx_cn", "nxx", ACT_ID_CN_TEARS_OF_THEMIS),
    ("honkai2", "bh2_cn", "bh2", ACT_ID_CN_HONKAI2),
)


async def _cn_game_stat(
    act_id: str, host: str, region: str, uid: str, cookie: str, ua: str
) -> dict[str, Any]:
    hdr = {
        "User-Agent": ua or MIHOYOBBS_APP_UA,
        "x-rpc-app_version": MIHOYOBBS_VERSION,
        "x-rpc-client_type": "5",
        "x-rpc-signgame": host,
        "Origin": "https://act.mihoyo.com",
        "Referer": "https://act.mihoyo.com",
        "Cookie": cookie,
    }
    url = f"https://api-takumi.mihoyo.com/event/luna/{host}/info"
    r = await http.get(
        url,
        params={"act_id": act_id, "region": region, "uid": uid, "lang": CN_GAME_LANG},
        headers=hdr,
        use_cache=False,
    )
    d = await r.json()
    if not isinstance(d, dict) or d.get("retcode") != RetCode.OK:
        return {
            "ok": False,
            "retcode": d.get("retcode") if isinstance(d, dict) else None,
        }
    data = d.get("data") or {}
    return {
        "ok": True,
        "is_sign": bool(data.get("is_sign")),
        "days": int(data.get("total_sign_day") or 0),
        "missed": int(data.get("sign_cnt_missed") or 0),
    }


async def collect_status(
    account_filter: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Query read-only status for enabled accounts (never triggers a sign-in)."""
    from .runner.executor import _matches_filter, _resolve_account_label

    all_accts = [
        a for a in (setting.config.get("accounts") or []) if isinstance(a, dict)
    ]
    tokens = {x.strip().lower() for x in (account_filter or []) if x.strip()}
    out: list[dict[str, Any]] = []

    async with http:
        for idx, acct in enumerate(all_accts):
            if tokens and not _matches_filter(acct, idx, tokens):
                continue
            label = _resolve_account_label(acct, idx)
            region = str(acct.get("region", ""))
            enabled = bool(acct.get("enable", True))
            entry: dict[str, Any] = {
                "label": label,
                "name": acct.get("name") or label,
                "region": region,
                "enabled": enabled,
                "games": {},
                "errors": [],
            }
            if not enabled or not str(acct.get("cookie", "")).strip():
                if not str(acct.get("cookie", "")).strip():
                    entry["errors"].append("cookie 未配置")
                out.append(entry)
                continue

            http.clear_cookies()
            http.clear_cache(include_public=False)
            prev = setting._current_account
            setting.set_current_account(acct)
            try:
                if region == "cn":
                    ct_cookie = login.get_cookie_token_v2_cookie()
                    ua = tools.resolve_user_agent(str(acct.get("user_agent") or ""))
                    # BBS task state
                    th = {
                        "User-Agent": ua,
                        "Cookie": ct_cookie,
                        "Origin": "https://webstatic.mihoyo.com",
                        "Referer": "https://webstatic.mihoyo.com",
                    }
                    tr = await http.get(
                        API_BBS_TASKS_LIST,
                        params={"point_sn": "myb"},
                        headers=th,
                        use_cache=False,
                    )
                    td = await tr.json()
                    if isinstance(td, dict) and td.get("retcode") == RetCode.OK:
                        d = td.get("data") or {}
                        remain_pts = int(d.get("can_get_points") or 0)
                        got_pts = int(d.get("already_received_points") or 0)
                        bbs_state = (
                            "已签"
                            if remain_pts == 0
                            else f"未签(还能领 {remain_pts} 米游币)"
                        )
                        entry["bbs"] = (
                            f"{bbs_state}（今日已领 {got_pts}，总额 {d.get('total_points', 0)}）"
                        )
                    else:
                        rc = td.get("retcode") if isinstance(td, dict) else -1
                        entry["bbs"] = f"查询失败 (retcode={rc})"
                        if rc == RetCode.UNAUTHORIZED:
                            entry["errors"].append("CookieToken 已过期或无效")

                    enabled_games = set(acct.get("games") or [])
                    role_hdr = {
                        "User-Agent": ua,
                        "Cookie": ct_cookie,
                        "x-rpc-client_type": "5",
                    }
                    for gkey, gbiz, host, act_id in CN_STATUS_GAMES:
                        if gkey not in enabled_games:
                            continue
                        roles = await account.get_account_list(gbiz, dict(role_hdr))
                        gname = account.get_game_name(gbiz)
                        if not roles:
                            entry["games"][gkey] = f"{gname}: 未绑定游戏角色"
                            continue
                        role_strs = []
                        for _nick, guid, greg in roles:
                            st = await _cn_game_stat(
                                act_id, host, greg, guid, ct_cookie, ua
                            )
                            if st.get("ok"):
                                flag = "已签" if st["is_sign"] else "未签"
                                extra = (
                                    f"，漏签 {st['missed']} 天" if st["missed"] else ""
                                )
                                role_strs.append(
                                    f"{guid} {flag}(累计 {st['days']} 天{extra})"
                                )
                            else:
                                role_strs.append(
                                    f"{guid} 查询失败(retcode={st.get('retcode')})"
                                )
                        entry["games"][gkey] = f"{gname}: " + "；".join(role_strs)
                else:
                    os_ck = str(acct.get("cookie") or "")
                    os_games = set(acct.get("games") or [])
                    from .tasks.overseas.game_signin import OS_GAMES

                    os_meta = {k: t(name_key) for k, _b, _a, name_key in OS_GAMES}
                    os_map = {k: (b, a) for k, b, a, _nk in OS_GAMES}
                    from .core.constants import API_OS_REFERER, OS_ACT_ID_TO_SIGNGAME

                    lang = str(acct.get("lang") or "zh-cn")
                    ua = str(acct.get("user_agent") or MIHOYOBBS_APP_UA)
                    for cfg_key, (base, act_id) in os_map.items():
                        if cfg_key not in os_games:
                            continue
                        url = f"{base.rstrip('/')}/info?lang={lang}&act_id={act_id}"
                        os_hdr = {
                            "Cookie": os_ck,
                            "User-Agent": ua,
                            "Origin": API_OS_REFERER.rstrip("/"),
                            "Referer": API_OS_REFERER,
                        }
                        sg = OS_ACT_ID_TO_SIGNGAME.get(act_id)
                        if sg:
                            os_hdr["x-rpc-signgame"] = sg
                        r = await http.get(url, headers=os_hdr, use_cache=False)
                        d = await r.json()
                        gtitle = os_meta.get(cfg_key, cfg_key)
                        if isinstance(d, dict) and d.get("retcode") == RetCode.OK:
                            dd = d.get("data") or {}
                            flag = "已签" if dd.get("is_sign") else "未签"
                            entry["games"][cfg_key] = (
                                f"{gtitle}: {flag}(累计 {dd.get('total_sign_day', 0)} 天)"
                            )
                        else:
                            entry["games"][cfg_key] = (
                                f"{gtitle}: 查询失败(retcode={d.get('retcode') if isinstance(d, dict) else -1})"
                            )
            except Exception as e:
                entry["errors"].append(tools.redact_sensitive(str(e)))
            finally:
                setting.set_current_account(prev)
            out.append(entry)
    return out
