"""Automatic redemption-code discovery, expiry filtering and dedup store.

Codes are discovered from public aggregators that continuously crawl and verify
code validity (no manual config entry needed):
  - Primary: hoyo-codes.seria.moe (server-side verified ``status == "OK"`` + rewards)
  - Fallback: db.hashblen.com raw aggregation

A local state file (``logs/redeem_state.json``) tracks seen codes and per-account
redemption outcomes so:
  - codes never get re-tried indefinitely on accounts that already used them;
  - only newly discovered codes are highlighted/pushed (no repeated spam);
  - expired codes disappear from subsequent batches.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

from . import http, log

PRIMARY_CODES_URL = "https://hoyo-codes.seria.moe/codes"
PUBLIC_OS_CODES_URL = "https://db.hashblen.com/codes"
STATE_PATH_ENV = "HOYO_ASSISTANT_REDEEM_STATE"

GAME_TO_SERIA_KEY: dict[str, str] = {
    "genshin": "genshin",
    "honkai_sr": "hkrpg",
    "zzz": "nap",
    "planet": "hyg",
}

OS_REDEEM_ENDPOINTS: dict[str, tuple[str, str]] = {
    "genshin": ("https://public-operation-hk4e.hoyoverse.com", "hk4e_global"),
    "honkai_sr": ("https://public-operation-hkrpg.hoyoverse.com", "hkrpg_global"),
    "zzz": ("https://public-operation-nap.hoyoverse.com", "nap_global"),
    "planet": ("https://public-operation-hyg.hoyoverse.com", "hyg_global"),
}

# Codes that permanently failed for this account (already used / expired / invalid).
PERMANENT_RET_CODES = frozenset(
    {-2017, -2018, -2001, -2002, -2003, -2004, -2006, -2008}
)

OFFICIAL_REDEEM_URLS: dict[str, str] = {
    "genshin": "https://genshin.hoyoverse.com/gift",
    "honkai_sr": "https://hsr.hoyoverse.com/gift",
    "zzz": "https://zenless.hoyoverse.com/redemption",
    "planet": "https://planet.hoyoverse.com",
}


def _state_file_path() -> Path:
    env = os.environ.get(STATE_PATH_ENV, "").strip()
    if env:
        return Path(env)
    return Path("logs") / "redeem_state.json"


def load_state() -> dict[str, Any]:
    p = _state_file_path()
    try:
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {
                    "seen": dict(raw.get("seen") or {}),
                    "account_codes": dict(raw.get("account_codes") or {}),
                    "ts": raw.get("ts", {}),
                }
    except Exception as e:
        log.debug(f"读取兑换码状态失败，忽略：{e}")
    return {"seen": {}, "account_codes": {}, "ts": {}}


def save_state(state: dict[str, Any]) -> None:
    p = _state_file_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, p)
    except Exception as e:
        log.debug(f"保存兑换码状态失败（忽略）：{e}")


def normalize_codes(codes: list[Any] | None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in codes or []:
        if not isinstance(item, str):
            continue
        code = item.strip().upper()
        if 4 <= len(code) <= 32 and code.isalnum() and code not in seen:
            seen.add(code)
            out.append(code)
    return out


async def fetch_verified_codes() -> dict[str, list[dict[str, str]]]:
    """Fetch verified codes from primary + fallback public sources.

    Returns ``{game_key: [{"code": ..., "rewards": ...}, ...]}`` deduplicated per game.
    """
    result: dict[str, list[dict[str, str]]] = {k: [] for k in GAME_TO_SERIA_KEY}
    seen_per_game: dict[str, set[str]] = {k: set() for k in GAME_TO_SERIA_KEY}

    async def _get_json(url: str, params: dict[str, Any] | None = None) -> Any:
        try:
            r = await http.get(url, params=params, use_cache=False, timeout=12)
            if r is None or r.status != 200:
                return None
            return await r.json()
        except Exception as e:
            log.debug(f"拉取兑换码源失败 {url}: {e}")
            return None

    # 1) Primary: server-verified codes with status=="OK" and reward description
    for game_key, seria_key in GAME_TO_SERIA_KEY.items():
        payload = await _get_json(PRIMARY_CODES_URL, {"game": seria_key})
        items = payload.get("codes") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            continue
        for entry in items:
            if not isinstance(entry, dict) or entry.get("status") != "OK":
                continue
            for code in normalize_codes([entry.get("code")]):
                if code in seen_per_game[game_key]:
                    continue
                seen_per_game[game_key].add(code)
                result[game_key].append(
                    {"code": code, "rewards": str(entry.get("rewards") or "").strip()}
                )

    # 2) Fallback: hashblen aggregation fills in any missing codes
    hb = await _get_json(PUBLIC_OS_CODES_URL)
    if isinstance(hb, dict):
        key_alias = {
            "genshin": "genshin",
            "honkai_sr": "hsr",
            "zzz": "zzz",
            "planet": "hyg",
        }
        for game_key, hb_key in key_alias.items():
            codes = normalize_codes(hb.get(hb_key))
            for code in codes:
                if code not in seen_per_game[game_key]:
                    seen_per_game[game_key].add(code)
                    result[game_key].append({"code": code, "rewards": ""})

    # Cap per-game batch to newest 15 so a fresh fallback source can't stall runs
    return {k: v[:15] for k, v in result.items()}


def find_new_codes(
    fetched: dict[str, list[dict[str, str]]], state: dict[str, Any]
) -> dict[str, list[dict[str, str]]]:
    """Filter ``fetched`` to codes never seen before, and record them in ``state``.

    On the very first run (empty ``state['seen']``), establishes a baseline and
    returns nothing so we don't spam all historical evergreen codes at once.
    """
    now = int(time.time())
    seen = state.setdefault("seen", {})
    is_first_baseline = not seen
    fresh: dict[str, list[dict[str, str]]] = {}
    for game_key, items in fetched.items():
        for entry in items:
            code = entry["code"]
            if is_first_baseline:
                seen[code] = now
                continue
            if code not in seen:
                seen[code] = now
                fresh.setdefault(game_key, []).append(entry)
    save_state(state)
    return fresh


def is_account_code_done(state: dict[str, Any], account_name: str, code: str) -> bool:
    done = (state.get("account_codes") or {}).get(account_name) or {}
    return code in done


def mark_account_code_done(
    state: dict[str, Any], account_name: str, code: str, outcome: str
) -> None:
    acc_map = state.setdefault("account_codes", {}).setdefault(account_name, {})
    acc_map[code] = outcome


async def redeem_single_code(
    game_key: str,
    uid: str,
    region: str,
    code: str,
    cookie: str,
    lang: str = "en",
) -> tuple[int, str]:
    endpoint = OS_REDEEM_ENDPOINTS.get(game_key)
    if not endpoint:
        return -1, "unsupported game"
    api_base, game_biz = endpoint
    params: dict[str, Any] = {
        "lang": lang,
        "game_biz": game_biz,
        "uid": str(uid),
        "region": region,
        "cdkey": code,
    }
    headers = {
        "Cookie": cookie,
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "x-rpc-client_type": "4",
        "x-rpc-app_version": "2.34.1",
        "x-rpc-language": lang,
    }
    try:
        r = await http.get(
            f"{api_base}/common/apicdkey/api/webExchangeCdkey",
            params=params,
            headers=headers,
            use_cache=False,
            timeout=12,
        )
        if r is None:
            return -1, "network error"
        data = await r.json()
        if not isinstance(data, dict):
            return -1, "invalid response"
        ret = int(data.get("retcode") or -1)
        msg = str((data.get("data") or {}).get("msg") or data.get("message") or "")
        return ret, msg
    except Exception as e:
        return -1, str(e)


async def redeem_os_game(
    game_key: str,
    uid: str,
    region: str,
    codes: list[str],
    cookie: str,
    lang: str = "en",
) -> dict[str, Any]:
    """Redeem codes for one OS character with rate-limit spacing."""
    out: dict[str, Any] = {"redeemed": [], "already": [], "skipped": [], "errors": {}}
    for idx, code in enumerate(normalize_codes(codes)):
        if idx > 0:
            await asyncio.sleep(5.5)  # HoYoverse web API enforces rate limit
        retcode, msg = await redeem_single_code(
            game_key, uid, region, code, cookie, lang
        )
        low = msg.lower()
        if retcode == 0:
            out["redeemed"].append(code)
        elif retcode == -1071:
            # Session cookie missing/invalid: stop trying remaining codes on this account
            out["errors"]["session_missing"] = code
            break
        elif retcode in PERMANENT_RET_CODES or "already" in low or "expired" in low:
            if "already" in low or retcode in (-2017, -2018):
                out["already"].append(code)
            else:
                out["skipped"].append(code)
        else:
            out["errors"][code] = f"{retcode}:{msg[:40]}"
    return out


async def get_os_roles_by_cookie(
    game_biz: str, cookie: str, ua: str = ""
) -> list[tuple[str, str, str]]:
    """Fetch HoYoverse OS game roles using the binding API compatible with ltoken_v2."""
    url = "https://api-account-os.hoyolab.com/account/binding/api/getUserGameRolesByCookie"
    headers = {
        "Cookie": cookie,
        "User-Agent": ua or "Mozilla/5.0",
        "x-rpc-client_type": "5",
    }
    try:
        r = await http.get(
            url,
            params={"game_biz": game_biz},
            headers=headers,
            use_cache=False,
            timeout=10,
        )
        if r is None or r.status != 200:
            return []
        data = await r.json()
        if not isinstance(data, dict) or data.get("retcode") != 0:
            return []
        items = (data.get("data") or {}).get("list") or []
    except Exception as e:
        log.debug(f"国际服角色查询失败: {e}")
        return []
    out: list[tuple[str, str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        uid = str(item.get("game_uid") or "")
        reg = str(item.get("region") or "")
        nick = str(item.get("nickname") or uid)
        if uid and reg:
            out.append((nick, uid, reg))
    return out
