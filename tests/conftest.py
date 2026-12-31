"""所有用例仅在隔离的启动器配置和平台库中查找。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hypergryph_launcher import installation, platforms
from hypergryph_launcher.plugin import Plugin


@pytest.fixture
async def enabled_launcher():
    plugin = Plugin()
    await plugin.on_enable()
    try:
        yield plugin
    finally:
        await plugin.on_teardown()


@pytest.fixture(autouse=True)
def isolated_profiles(tmp_path, monkeypatch):
    for name in ("USERPROFILE", "PROGRAMDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(platforms, "_steam_roots", lambda: ())
    monkeypatch.setattr(platforms, "_epic_data", lambda: None)
    monkeypatch.setattr(
        installation,
        "winreg",
        SimpleNamespace(
            HKEY_LOCAL_MACHINE="machine",
            HKEY_CURRENT_USER="user",
            KEY_READ=1,
            KEY_WOW64_32KEY=2,
            KEY_WOW64_64KEY=4,
            OpenKey=Mock(side_effect=FileNotFoundError),
            HKEY_CLASSES_ROOT="classes",
            QueryValue=Mock(side_effect=FileNotFoundError),
        ),
        raising=False,
    )
