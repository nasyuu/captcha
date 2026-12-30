"""配置模块单元测试。"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings, load_settings


def _clear_app_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "APP_HOST",
        "APP_PORT",
        "LOG_LEVEL",
        "MAX_IMAGE_SIZE",
        "MAX_IMAGE_PIXELS",
        "REQUEST_TIMEOUT",
        "MAX_PENDING_REQUESTS",
        "ENABLE_WEB_UI",
        "ENABLE_DOCS",
    ):
        monkeypatch.delenv(key, raising=False)


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_app_env(monkeypatch)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.APP_HOST == "127.0.0.1"
    assert settings.APP_PORT == 8000
    assert settings.LOG_LEVEL == "INFO"
    assert settings.MAX_IMAGE_SIZE == 4194304
    assert settings.MAX_IMAGE_PIXELS == 4000000
    assert settings.REQUEST_TIMEOUT == 3.0
    assert settings.MAX_PENDING_REQUESTS == 10
    assert settings.ENABLE_WEB_UI is True
    assert settings.ENABLE_DOCS is True


def test_env_file_overrides_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_app_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "APP_HOST=0.0.0.0",
                "APP_PORT=9001",
                "LOG_LEVEL=debug",
                "MAX_IMAGE_SIZE=1048576",
                "MAX_IMAGE_PIXELS=1000000",
                "REQUEST_TIMEOUT=5.5",
                "MAX_PENDING_REQUESTS=0",
                "ENABLE_WEB_UI=false",
                "ENABLE_DOCS=false",
            ]
        ),
        encoding="utf-8",
    )

    settings = load_settings(env_file=env_file)
    assert settings.APP_HOST == "0.0.0.0"
    assert settings.APP_PORT == 9001
    assert settings.LOG_LEVEL == "DEBUG"
    assert settings.MAX_IMAGE_SIZE == 1048576
    assert settings.MAX_IMAGE_PIXELS == 1000000
    assert settings.REQUEST_TIMEOUT == 5.5
    assert settings.MAX_PENDING_REQUESTS == 0
    assert settings.ENABLE_WEB_UI is False
    assert settings.ENABLE_DOCS is False


def test_process_env_overrides_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_app_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text("APP_PORT=9001\nLOG_LEVEL=WARNING\nENABLE_WEB_UI=false\n", encoding="utf-8")

    monkeypatch.setenv("APP_PORT", "8080")
    monkeypatch.setenv("LOG_LEVEL", "error")
    monkeypatch.setenv("ENABLE_WEB_UI", "true")

    settings = load_settings(env_file=env_file)
    assert settings.APP_PORT == 8080
    assert settings.LOG_LEVEL == "ERROR"
    assert settings.ENABLE_WEB_UI is True


@pytest.mark.parametrize("level", ["debug", "Info", "WARNING", "error", "CRITICAL"])
def test_log_level_normalized_uppercase(monkeypatch: pytest.MonkeyPatch, level: str) -> None:
    _clear_app_env(monkeypatch)
    settings = Settings(_env_file=None, LOG_LEVEL=level)  # type: ignore[call-arg]
    assert settings.LOG_LEVEL == level.upper()


@pytest.mark.parametrize(
    ("kwargs", "field_name"),
    [
        ({"APP_PORT": 0}, "APP_PORT"),
        ({"APP_PORT": 65536}, "APP_PORT"),
        ({"LOG_LEVEL": "TRACE"}, "LOG_LEVEL"),
        ({"MAX_IMAGE_SIZE": 0}, "MAX_IMAGE_SIZE"),
        ({"MAX_IMAGE_SIZE": -1}, "MAX_IMAGE_SIZE"),
        ({"MAX_IMAGE_PIXELS": 0}, "MAX_IMAGE_PIXELS"),
        ({"MAX_IMAGE_PIXELS": -10}, "MAX_IMAGE_PIXELS"),
        ({"REQUEST_TIMEOUT": 0}, "REQUEST_TIMEOUT"),
        ({"REQUEST_TIMEOUT": -0.5}, "REQUEST_TIMEOUT"),
        ({"MAX_PENDING_REQUESTS": -1}, "MAX_PENDING_REQUESTS"),
        ({"APP_HOST": ""}, "APP_HOST"),
    ],
)
def test_invalid_settings_report_field_name(
    monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, object], field_name: str
) -> None:
    _clear_app_env(monkeypatch)
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, **kwargs)  # type: ignore[arg-type]
    assert field_name in str(exc_info.value)
