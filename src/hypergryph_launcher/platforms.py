"""平台发行版只读取对应游戏的安装清单，不执行清单中的命令。"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from .profiles import local_path

if sys.platform == "win32":
    import winreg


def _manifest(file: Path) -> str:
    with file.open("rb") as stream:
        return stream.read(2 << 20).decode("utf-8-sig")


def epic_launchers(app_name: str):
    base = os.environ.get("PROGRAMDATA")
    if not base:
        return
    manifests = Path(base) / "Epic/EpicGamesLauncher/Data/Manifests"
    for file in manifests.glob("*.item"):
        try:
            item = json.loads(_manifest(file))
            if (
                not isinstance(item, dict)
                or item.get("AppName") != app_name
                or item.get("bIsIncompleteInstall")
            ):
                continue
            root = local_path(str(item.get("InstallLocation", "")))
            if root:
                yield root / "Launcher.exe"
        except (OSError, ValueError, RecursionError):
            continue


def _steam_roots():
    if sys.platform != "win32":
        return
    for root, key, name in (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    ):
        try:
            with winreg.OpenKey(
                root, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_32KEY
            ) as handle:
                path = local_path(str(winreg.QueryValueEx(handle, name)[0]))
                if path:
                    yield path
        except (OSError, ValueError):
            continue


def steam_clients(app_id: str):
    libraries = set(_steam_roots())
    for root in tuple(libraries):
        try:
            data = _manifest(root / "steamapps/libraryfolders.vdf")
        except (OSError, ValueError):
            continue
        for raw in re.findall(r'"path"\s*"([^"]+)"', data, re.IGNORECASE):
            if folder := local_path(raw.replace("\\\\", "\\")):
                libraries.add(folder)
    for root in libraries:
        apps = root / "steamapps"
        try:
            data = _manifest(apps / f"appmanifest_{app_id}.acf")
            if not re.search(rf'"appid"\s*"{app_id}"', data, re.IGNORECASE):
                continue
            match = re.search(r'"installdir"\s*"([^"\\/:]+)"', data, re.IGNORECASE)
            if match and match[1] not in (".", ".."):
                yield apps / "common" / match[1] / "Endfield.exe"
        except (OSError, ValueError):
            continue
