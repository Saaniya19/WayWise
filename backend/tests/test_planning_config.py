import os
import subprocess
import sys

import pytest


SETTING_NAMES = (
    "PLANNING_TIMEOUT_SECONDS",
    "MAX_CONCURRENT_ROUTE_REQUESTS",
    "GOOGLE_REQUEST_TIMEOUT_SECONDS",
)


def load_settings(**overrides):
    env = {key: value for key, value in os.environ.items() if key not in SETTING_NAMES}
    env.update(overrides)
    return subprocess.run(
        [
            sys.executable,
            "-c",
            "from app import config; print(" + ", ".join(
                f"config.{name}" for name in SETTING_NAMES
            ) + ")",
        ],
        env=env,
        capture_output=True,
        text=True,
    )


def test_planning_setting_defaults():
    result = load_settings()
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "10.0 10 5.0"


def test_planning_setting_overrides():
    result = load_settings(
        PLANNING_TIMEOUT_SECONDS="8.5",
        MAX_CONCURRENT_ROUTE_REQUESTS="3",
        GOOGLE_REQUEST_TIMEOUT_SECONDS="2.5",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "8.5 3 2.5"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PLANNING_TIMEOUT_SECONDS", "0"),
        ("PLANNING_TIMEOUT_SECONDS", "nan"),
        ("GOOGLE_REQUEST_TIMEOUT_SECONDS", "-1"),
        ("GOOGLE_REQUEST_TIMEOUT_SECONDS", "inf"),
        ("MAX_CONCURRENT_ROUTE_REQUESTS", "0"),
        ("MAX_CONCURRENT_ROUTE_REQUESTS", "2.5"),
    ],
)
def test_invalid_planning_settings(name, value):
    result = load_settings(**{name: value})
    assert result.returncode != 0
    assert name in result.stderr
