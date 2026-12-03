"""共享 fixtures。

appdata 隔离（R8）：config.app_data_dir / ensure_global_config 会读写
真实 %APPDATA%（Windows）或 ~/.research-assistant（其它平台）。凡涉及
全局配置的测试必须挂 ``isolated_appdata``，避免污染（或读取）用户真实
配置。
"""

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_appdata(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """把「应用数据目录」重定向到独立临时目录（默认对全套件生效，防止读写真实配置）。"""
    fake = tmp_path_factory.mktemp("ra_appdata")
    if os.name == "nt":
        monkeypatch.setenv("APPDATA", str(fake))
    else:
        monkeypatch.setenv("HOME", str(fake))
    return fake
