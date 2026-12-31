"""Game redemption code support.

- HoYoverse only provides an official web redemption endpoint for OS (global)
  servers. CN codes must be redeemed inside the game client, so for CN accounts
  we only surface the configured codes as a reminder in the report.
- OS accounts can redeem configured codes (and optionally codes aggregated from
  a public community source) via the official webExchangeCdkey endpoints.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from . import http, log

PUBLIC_OS_CODES_URL = "https://db.hashblen.com/codes"

# (api_base, game_biz, use_risk_post)
OS_REDEEM_ENDPOINTS: dict[str, tuple[str, str, bool]] = {
    "genshin": (
        "https://sg-hk4e-api.hoyoverse.com/common/apicdkey/api",
        "hk4e_global",
        False,
    ),
    "honkai_sr": (
        "https://sg-hkrpg-api.hoyoverse.com/common/apicdkey/api",
        "hkrpg_global",
        True,
    ),
    "zzz": (
        "https://public-operation-nap.hoyoverse.com/common/apicdkey/api",
        "nap_global",
        False,
    ),
    "planet": (
        "https://hyg-sdk-os.hoyoverse.com/common/apicdkey/api",
        "hyg_global",
        True,
    ),
}

# Codes that permanently failed for this account (already used / expired / invalid).
PERMANENT_RET_CODES = frozenset(
    {-2017, -2018, -2001, -2002, -2003, -2004, -2006, -2008}
)
RETRYABLE_RET_CODES = frozenset({-2016, -2014, -2021})


def normalize_codes(codes: list[Any] | None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in codes or []:
        if not isinstance(item, str):
            continue
        code = item.strip()
        if 4 <= len(code) <= 32 and code not in seen:
            seen.add(code)
            out.append(code)
    return out


async def fetch_public_os_codes() -> dict[str, list[str]]:
    """Fetch latest community-aggregated OS codes (best-effort, fails soft)."""
    try:
        resp = await http.get(PUBLIC_OS_CODES_URL, timeout=10, use_cache=False)
        if resp.status != 200:
            return {}
        data = await resp.json()
        if not isinstance(data, dict):
            return {}
        result: dict[str, list[str]] = {}
        for game in OS_REDEEM_ENDPOINTS:
            items = data.get(game) or []
            if isinstance(items, list):
                pairs: list[tuple[int, str]] = []
                for it in items:
                    if isinstance(it, dict) and it.get("code"):
                        pairs.append((int(it.get("added_at") or 0), str(it["code"])))
                pairs.sort(key=lambda x: x[0], reverse=True)
                result[game] = normalize_codes([c for _ts, c in pairs])[:10]
        return result
    except Exception as e:
        log.debug(f"拉取公开国际服兑换码失败：{e}")
        return {}


async def redeem_single_code(
    api_base: str,
    game_biz: str,
    use_risk_post: bool,
    uid: str,
    region: str,
    code: str,
    cookie: str,
    lang: str = "zh-cn",
) -> tuple[int, str]:
    params: dict[str, Any] = {
        "lang": lang,
        "game_biz": game_biz,
        "uid": uid,
        "region": region,
        "cdkey": code,
    }
    headers = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "x-rpc-app_version": "2.34.1",
        "x-rpc-client_type": "4",
        "x-rpc-language": lang,
        "Cookie": cookie,
        "Origin": "https://account.hoyoverse.com",
        "Referer": "https://account.hoyoverse.com/",
    }
    if use_risk_post:
        body = {
            **params,
            "platform": "4",
            "device_uuid": str(uuid.uuid4()).upper(),
        }
        resp = await http.post(
            f"{api_base}/webExchangeCdkeyRisk",
            json=body,
            headers=headers,
        )
    else:
        resp = await http.get(
            f"{api_base}/webExchangeCdkey",
            params=params,
            headers=headers,
            use_cache=False,
        )
    data = await resp.json()
    if not isinstance(data, dict):
        return -1, f"HTTP {resp.status}"
    inner = data.get("data") or {}
    if isinstance(inner, dict) and (inner.get("gee_test_param") or {}).get(
        "should_pop_verify"
    ):
        return -998, "风控需人机验证，请前往官网兑换页面手动输入"
    retcode = int(data.get("retcode", -1))
    msg = str(
        (inner.get("msg") if isinstance(inner, dict) else "")
        or data.get("message")
        or ""
    )
    return retcode, msg


async def redeem_os_game(
    game_key: str,
    uid: str,
    region: str,
    codes: list[str],
    cookie: str,
    lang: str = "zh-cn",
) -> dict[str, Any]:
    """Redeem codes for one OS character with rate-limit spacing."""
    api_base, game_biz, use_risk = OS_REDEEM_ENDPOINTS[game_key]
    redeemed: list[str] = []
    already: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    captcha_hit = False

    for idx, code in enumerate(codes):
        if idx > 0:
            # HoYoverse rejects rapid web redemptions (~5s spacing).
            await asyncio.sleep(5.5)
        retcode, msg = await redeem_single_code(
            api_base, game_biz, use_risk, uid, region, code, cookie, lang
        )
        if retcode in RETRYABLE_RET_CODES and retcode != -2014:
            await asyncio.sleep(6)
            retcode, msg = await redeem_single_code(
                api_base, game_biz, use_risk, uid, region, code, cookie, lang
            )
        if retcode == 0:
            redeemed.append(code)
        elif retcode in (-2017, -2018):
            already.append(code)
        elif retcode in PERMANENT_RET_CODES:
            skipped.append(code)
        elif retcode == -998:
            captcha_hit = True
            log.warning(f"国际服兑换码触发风控：{game_key} {msg}")
            break
        else:
            failed.append(f"{code}({retcode})")
            log.debug(f"国际服兑换码未成功 {game_key} {code}: retcode={retcode} {msg}")
    return {
        "redeemed": redeemed,
        "already": already,
        "skipped": skipped,
        "failed": failed,
        "captcha": captcha_hit,
    }


async def get_os_roles_by_cookie(
    game_biz: str, cookie: str, ua: str = ""
) -> list[tuple[str, str, str]]:
    """Fetch HoYoverse OS game roles using the binding API compatible with ltoken_v2."""
    resp = await http.get(
        "https://api-account-os.hoyolab.com/account/binding/api/getUserGameRolesByCookie",
        params={"game_biz": game_biz},
        headers={"Cookie": cookie, "User-Agent": ua or "Mozilla/5.0"},
        use_cache=False,
    )
    data = await resp.json()
    if not isinstance(data, dict) or data.get("retcode") != 0:
        return []
    out: list[tuple[str, str, str]] = []
    for it in (data.get("data") or {}).get("list") or []:
        out.append(
            (
                str(it.get("nickname") or ""),
                str(it.get("game_uid") or ""),
                str(it.get("region") or ""),
            )
        )
    return out
