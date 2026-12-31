"""Interactive Geetest v3/v4 browser solver for MiYoUShe risk verification (1034).

When a request hits ``retcode=1034`` (or Luna ``is_risk``), ``solve_challenge``
opens a small local page in the user's default browser with the official Geetest
JS widget. After the user slides manually, the result is posted back to a
loopback-only HTTP server and verified with MiYoUShe ``verifyVerification``
to obtain the ``x-rpc-challenge`` token used to retry the original request.
"""

from __future__ import annotations

import asyncio
import json
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

from . import http, log, login, t
from .constants import (
    API_BBS_CREATE_VERIFICATION,
    API_BBS_VERIFY_VERIFICATION,
    MIHOYOBBS_APP_UA,
    MIHOYOBBS_SALT_K2,
    MIHOYOBBS_VERIFY_KEY,
    MIHOYOBBS_VERSION,
    RetCode,
)
from .tools import format_cookie, get_ds1_with_salt, get_ds_with_salt, parse_cookie

_PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>hoyo-assistant 人机验证</title>
  <style>
    body { font-family: system-ui, sans-serif; max-width: 520px; margin: 40px auto; padding: 0 16px; color: #222; }
    h2 { margin-bottom: 8px; } p { color: #555; }
    #status { margin-top: 16px; font-weight: bold; }
  </style>
  <script src="https://static.geetest.com/static/js/gt.0.4.9.js"></script>
  <script src="https://static.geetest.com/v4/gt4.js"></script>
</head>
<body>
  <h2>米游社人机验证</h2>
  <p>请完成下方滑块/点选验证，完成后本页面会自动通知 hoyo-assistant 继续签到。</p>
  <div id="verify"></div>
  <div id="status">正在加载验证组件…</div>
  <script>
    const initData = __INIT_JSON__;
    const statusEl = document.getElementById('status');
    function report(payload) {
      return fetch('/result', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload) });
    }
    if (initData.use_v4) {
      initGeetest4({
        captchaId: initData.gt,
        riskType: initData.risk_type || '',
        product: 'bind',
        lang: 'zho',
        https: true
      }, function(captcha) {
        captcha.appendTo('#verify');
        captcha.onSuccess(async function() {
          const val = captcha.getValidate();
          await report({ use_v4: true, result: val });
          statusEl.textContent = '验证已提交，可以关闭本页面。';
        });
      });
    } else {
      initGeetest({
        gt: initData.gt,
        challenge: initData.challenge,
        offline: false,
        new_captcha: true,
        product: 'popup',
        https: true,
        api_server: 'api.geetest.com',
        lang: 'zh-cn'
      }, function(captcha) {
        captcha.appendTo('#verify');
        captcha.onSuccess(async function() {
          const val = captcha.getValidate();
          await report({ use_v4: false, result: val });
          statusEl.textContent = '验证已提交，可以关闭本页面。';
          setTimeout(() => window.close(), 1500);
        });
      });
    }
  </script>
</body>
</html>
"""


class _ResultServer:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.result: dict[str, Any] | None = None
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                body = _PAGE_TEMPLATE.replace(
                    "__INIT_JSON__", json.dumps(outer.payload)
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                if self.path != "/result":
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0"))
                try:
                    outer.result = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    outer.result = {}
                resp = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self.server.server_address[1])

    def start(self) -> None:
        t = Thread(target=self.server.serve_forever, daemon=True)
        t.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _bbs_app_headers(body_str: str, *, is_get_query: str = "") -> dict[str, str]:
    acct = login.setting.get_account()
    fields = parse_cookie(str(acct.get("cookie", "")))
    uid = fields.get("stuid") or login.get_uid() or ""
    stoken = fields.get("stoken") or login.get_stoken() or ""
    mid = fields.get("mid") or login.get_mid() or ""
    ck_fields: dict[str, str] = {"stuid": uid, "stoken": stoken}
    if mid:
        ck_fields["mid"] = mid
    device = acct.get("device") or {}
    device_id = device.get("id") or ""
    headers: dict[str, str] = {
        "User-Agent": MIHOYOBBS_APP_UA,
        "x-rpc-app_version": MIHOYOBBS_VERSION,
        "x-rpc-client_type": "2",
        "x-rpc-verify_key": MIHOYOBBS_VERIFY_KEY,
        "x-rpc-device_id": device_id,
        "Referer": "https://app.mihoyo.com",
        "Content-Type": "application/json",
        "Cookie": format_cookie(ck_fields),
    }
    if body_str:
        headers["DS"] = get_ds_with_salt(MIHOYOBBS_SALT_K2, body=body_str)
    else:
        headers["DS"] = (
            get_ds_with_salt(MIHOYOBBS_SALT_K2, query=is_get_query)
            if is_get_query
            else get_ds1_with_salt(MIHOYOBBS_SALT_K2)
        )
    if device.get("fp"):
        headers["x-rpc-device_fp"] = str(device["fp"])
    return headers


async def _run_browser_session(
    payload: dict[str, Any], timeout: float
) -> dict[str, Any] | None:
    """Start local loopback page, open browser and wait for user verification POST."""
    server = _ResultServer(payload)
    server.start()
    url = f"http://127.0.0.1:{server.port}/"
    try:
        log.info(t("geetest.open_browser", url=url))
        webbrowser.open(url)
        deadline = asyncio.get_running_loop().time() + timeout
        while server.result is None:
            if asyncio.get_running_loop().time() > deadline:
                log.warning(t("geetest.timeout"))
                return None
            await asyncio.sleep(0.5)
        return server.result
    finally:
        server.stop()


async def solve_challenge(timeout: float = 180.0) -> str | None:
    """Run interactive browser Geetest verification and return ``x-rpc-challenge``.

    Returns ``None`` when the user times out, closes the server or verification fails.
    """
    create_q = "is_high=true"
    headers = _bbs_app_headers("", is_get_query=create_q)
    resp = await http.get(
        API_BBS_CREATE_VERIFICATION,
        params={"is_high": "true"},
        headers=headers,
        use_cache=False,
    )
    data = await resp.json()
    if data.get("retcode") != RetCode.OK or not isinstance(data.get("data"), dict):
        log.warning(f"创建极验验证失败：retcode={data.get('retcode')}")
        return None

    info = data["data"]
    gt = str(info.get("gt") or "")
    challenge = str(info.get("challenge") or "")
    if not gt:
        return None

    res = await _run_browser_session(
        {
            "gt": gt,
            "challenge": challenge,
            "use_v4": bool(info.get("use_v4", False)),
            "risk_type": str(info.get("risk_type") or ""),
        },
        timeout,
    )
    if not res:
        return None
    solved = res.get("result")
    if res.get("use_v4") and isinstance(solved, dict):
        body_str = json.dumps(solved, separators=(",", ":"))
    elif isinstance(solved, dict):
        v = str(solved.get("geetest_validate") or "")
        if not v:
            return None
        body_str = json.dumps(
            {
                "geetest_challenge": solved.get("geetest_challenge") or challenge,
                "geetest_validate": v,
                "geetest_seccode": f"{v}|jordan",
            },
            separators=(",", ":"),
        )
    else:
        return None

    v_headers = _bbs_app_headers(body_str)
    v_resp = await http.post(
        API_BBS_VERIFY_VERIFICATION, data=body_str.encode("utf-8"), headers=v_headers
    )
    v_data = await v_resp.json()
    if v_data.get("retcode") != RetCode.OK:
        log.warning(
            f"极验服务端校验未通过：retcode={v_data.get('retcode')} {v_data.get('message')}"
        )
        return None
    verified_challenge = str((v_data.get("data") or {}).get("challenge") or "")
    if verified_challenge:
        log.info(t("geetest.verified"))
    return verified_challenge or None


async def solve_inline_luna_challenge(
    gt: str, challenge: str, timeout: float = 180.0
) -> str | None:
    """Run browser Geetest for Luna ``is_risk`` challenge (returns geetest validate)."""
    res = await _run_browser_session(
        {"gt": gt, "challenge": challenge, "use_v4": False, "risk_type": ""}, timeout
    )
    if not res:
        return None
    solved = res.get("result")
    if isinstance(solved, dict) and solved.get("geetest_validate"):
        return str(solved["geetest_validate"])
    return None
