"""Test configuration and fixtures (unified v3 schema)."""

import webbrowser
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from loguru import logger

from hoyo_assistant.core import loghelper
from hoyo_assistant.core.constants import EnvVar


@pytest.fixture(autouse=True)
def isolate_test_logs(tmp_path, monkeypatch):
    """Keep test logs out of the repo's real logs/ directory and restore clean handlers."""
    repo_logs = (Path.cwd() / "logs").resolve()
    test_log_dir = tmp_path / "test_logs"
    monkeypatch.setenv(EnvVar.LOG_DIR, str(test_log_dir))

    real_setup = loghelper.setup_logger

    def _safe_setup(
        log_level: str = "INFO",
        log_dir: str | None = None,
        console_enable: bool | None = None,
        file_enable: bool | None = None,
    ) -> None:
        target_dir = Path(log_dir).resolve() if log_dir else test_log_dir
        if target_dir == repo_logs:
            log_dir = str(test_log_dir)
            file_enable = True if file_enable is None else file_enable
        real_setup(
            log_level=log_level,
            log_dir=log_dir,
            console_enable=console_enable,
            file_enable=file_enable,
        )

    monkeypatch.setattr(loghelper, "setup_logger", _safe_setup)
    # Hard block real side effects during tests: never open browser windows,
    # never send Telegram photos, never run real Geetest polling loops.
    monkeypatch.setattr(webbrowser, "open", lambda *a, **kw: False)
    from hoyo_assistant.core import push as push_mod

    monkeypatch.setattr(push_mod, "send_telegram_photo", AsyncMock(return_value=False))
    try:
        yield
    finally:
        # Close any handlers opened during the test so file locks are released.
        logger.remove()
        real_setup("INFO", file_enable=False)


@pytest.fixture
def mock_cn_account():
    """Provide a minimal CN peer account dict for testing."""
    return {
        "name": "CN-1",
        "enable": True,
        "region": "cn",
        "push": None,
        "cookie": "",
        "user_agent": "TestUA",
        "device": {
            "name": "TestDevice",
            "model": "TestModel",
            "id": "test-device-id",
            "fp": "",
        },
        "bbs": {
            "enable": False,
            "forums": [],
        },
        "games": [],
        "black_list": {},
        "custom_games": {},
        "cloud": {
            "genshin": "",
            "zzz": "",
        },
    }


@pytest.fixture
def mock_os_account():
    """Provide a minimal OS peer account dict for testing."""
    return {
        "name": "OS-1",
        "enable": True,
        "region": "os",
        "push": None,
        "cookie": "",
        "user_agent": "",
        "lang": "en-us",
        "games": [],
        "custom_games": {},
        "cloud": {
            "genshin": "",
            "zzz": "",
        },
    }


@pytest.fixture
def mock_root_config(mock_cn_account, mock_os_account):
    """Provide a minimal unified v3 root config dict."""
    return {
        "enable": True,
        "push": {
            "enable": False,
            "error_only": False,
            "merge": True,
            "block_keys": [],
            "default": ["tg_main"],
            "targets": {
                "tg_main": {
                    "type": "telegram",
                    "api_url": "api.telegram.org",
                    "bot_token": "",
                    "chat_id": "",
                }
            },
        },
        "accounts": [deepcopy(mock_cn_account), deepcopy(mock_os_account)],
    }
