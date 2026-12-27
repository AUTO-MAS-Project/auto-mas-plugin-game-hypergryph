#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of the
#   License, or (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

# AUTO-MAS Team 原实现  https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/blob/ac9a62ee8f6a42c8f477a7b66a855b01730e2e5d/src/auto_mas_maaend_adapter/tools/endfield_launcher.py
# 移植部分依照 GNU AGPL v3，以下署名适用于这些部分。
# MaaEnd/MaaEnd · MaaEnd contributors · v3.6.0
# https://github.com/MaaEnd/MaaEnd/blob/ff1501dfaa2091b6b43c6a7e5e98c52a7bad836d/agent/go-service/pretask/launchgamepc/launchgamepc.go
# https://github.com/MaaEnd/MaaEnd/blob/ff1501dfaa2091b6b43c6a7e5e98c52a7bad836d/LICENSE
# 2026-12-19  OpenAI Codex  移植国服安装登记发现，验证文件签名并限定同一安装
# MaaEnd/MaaEnd · MaaEnd contributors · v3.8.0-beta.2（GNU AGPL v3）
# https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/LICENSE
# https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/agent/go-service/pretask/launchgamepc/launchgamepc.go
# https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/agent/go-service/pkg/gamesetting/regedit_windows.go
# 2026-12-28  OpenAI Codex  移植各发行渠道的安装登记、启动入口、窗口标题和设置区域。

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

if sys.platform == "win32":
    import winreg


Channel = Literal["CN", "Global", "Bilibili", "TapTap", "Steam", "Epic"]


@dataclass(frozen=True)
class LauncherInfo:
    title: str | None
    setting_region: Literal["CN", "Global"]
    uninstall_key: str = ""
    protocol_key: str = ""
    launch_url: str = ""


# 对齐 MaaEnd LaunchGamePCRegion。平台链接固定，不从用户配置拼接命令。
LAUNCHERS: dict[Channel, LauncherInfo] = {
    "CN": LauncherInfo(
        "鹰角启动器",
        "CN",
        uninstall_key="33a0a6296a20400d503c59ac0fd6341e",
        protocol_key="hypergryphlauncher-abYeZZ16BPluCFyT",
    ),
    "Global": LauncherInfo(
        "GRYPHLINK",
        "Global",
        uninstall_key="d9f71f86325c5b9733268efda40413c8",
        protocol_key="gryphlinklauncher-TiaytKBUIEdoEwRT",
    ),
    "Bilibili": LauncherInfo(
        "明日方舟：终末地",
        "CN",
        uninstall_key="d957df99efbdf610162fd47c00ceaba7",
        protocol_key="hypergryphlauncher-RhAij5MdwvTWpQ8N",
    ),
    "TapTap": LauncherInfo(
        "明日方舟：终末地",
        "CN",
        launch_url="taptap://taptap.com/app?app_id=232326&auto_launch=true",
    ),
    "Steam": LauncherInfo(
        None,
        "Global",
        launch_url="steam://rungameid/4732690",
    ),
    "Epic": LauncherInfo(
        "Arknights: Endfield",
        "Global",
        launch_url=(
            "com.epicgames.launcher://apps/14d53b5d3fcb4526a69d59f35c9dd28f"
            "%3A6838c695288a4fcea4486285edebcfdf%3Abcd55b0d87c245dd867f5b1bd496f1df"
            "?action=launch&silent=true"
        ),
    ),
}


@dataclass(frozen=True)
class Installation:
    client: Path
    launcher: Path | None
    channel: Channel

    @property
    def profile(self) -> LauncherInfo:
        return LAUNCHERS[self.channel]

    def verify_files(self) -> None:
        if self.launcher:
            verify(self.launcher, self.channel)
        verify(self.client, self.channel)


def launcher_entry(path: Path) -> Path:
    path = path.resolve()
    if path.name.casefold() == "games.exe" and path.is_file():
        path = path.parent.parent / "Launcher.exe"
    if path.name.casefold() != "launcher.exe" or not path.is_file():
        raise ValueError("请选择鹰角启动器 Launcher.exe 或版本目录中的 Games.exe")
    return path


def _find_launchers(info: LauncherInfo) -> Iterator[Path]:
    """先查卸载项，再查协议。旧目录可能仍保留启动器却已没有客户端。"""
    uninstall = (
        rf"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{info.uninstall_key}"
    )
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(root, uninstall, 0, winreg.KEY_READ | view) as key:
                    folder = winreg.QueryValueEx(key, "InstallLocation")[0]
                    if folder:
                        yield launcher_entry(Path(folder) / "Launcher.exe")
            except (OSError, ValueError):
                continue
    try:
        command = winreg.QueryValue(
            winreg.HKEY_CLASSES_ROOT, rf"{info.protocol_key}\shell\open\command"
        ).strip()
        # 只解析程序本身，绝不运行协议注册项中的参数。
        match = re.match(
            r'^(?:"([^"]+)"|([^"]+?\\Launcher\.exe))(?:\s|$)', command, re.IGNORECASE
        )
        if match:
            exe = Path(match[1] or match[2])
            if exe.is_absolute() and exe.name.casefold() == "launcher.exe":
                yield launcher_entry(exe)
    except (OSError, ValueError):
        pass


def registered_launchers() -> dict[Path, Channel | None]:
    if sys.platform != "win32":
        return {}
    result: dict[Path, Channel | None] = {}
    for channel, info in LAUNCHERS.items():
        if info.launch_url:
            continue
        for entry in dict.fromkeys(_find_launchers(info)):
            # 冲突项不能按任意一个渠道导入，也不能让它影响其他独立安装。
            result[entry] = None if entry in result else channel
    return result


def verify(path: Path, channel: Channel) -> None:
    publisher = (
        "GRYPH FRONTIER PTE. LTD."
        if LAUNCHERS[channel].setting_region == "Global"
        else "Shanghai Hypergryph Network Technology Co., Ltd."
    )
    shell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0"
    probe = subprocess.run(
        [
            str(shell / "powershell.exe"),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (
                "$ErrorActionPreference='Stop'; $s=Get-AuthenticodeSignature -LiteralPath $env:MAS_BINARY; "
                "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.GetNameInfo('SimpleName',$false) -ne $env:MAS_PUBLISHER) { exit 1 }"
            ),
        ],
        env={
            **os.environ,
            "MAS_BINARY": str(path),
            "MAS_PUBLISHER": publisher,
            "PSModulePath": str(shell / "Modules"),
        },
        check=False,
        timeout=20,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if probe.returncode:
        raise ValueError(f"无法验证鹰角官方文件签名 {path.name}")


def _installation_paths(
    path: Path | None,
    launcher: Path | None,
    channel: Channel | None,
    registered: dict[Path, Channel | None],
) -> Installation:
    if not path or path.name.casefold() != "endfield.exe" or not path.is_file():
        raise ValueError("请选择已安装的 Endfield.exe")
    path = path.resolve()
    # 平台启动不使用注册表里的官启。仍核对所属目录，不能用同名窗口接管别的安装。
    if channel == "Steam":
        if launcher or any(path.is_relative_to(p.parent / "games") for p in registered):
            raise ValueError("Steam 版应选择独立客户端，无需指定鹰角启动器")
        return Installation(path, None, channel)
    if launcher:
        launcher = launcher_entry(launcher)
    else:
        for folder in path.parents:
            if (
                folder.name.casefold() == "games"
                and (folder.parent / "Launcher.exe").is_file()
            ):
                launcher = launcher_entry(folder.parent / "Launcher.exe")
                break
    if not launcher or not path.is_relative_to(launcher.parent / "games"):
        raise ValueError("无法确认该客户端与鹰角启动器属于同一安装")
    if launcher in registered:
        detected = registered[launcher]
        if detected is None:
            raise ValueError("同一鹰角启动器登记了多个发行渠道，请检查安装")
        if channel is not None and channel != detected:
            raise ValueError(f"启动器登记渠道为 {detected}，请检查发行渠道")
        return Installation(path, launcher, detected)
    if channel in ("TapTap", "Epic"):
        return Installation(path, launcher, channel)
    raise ValueError("未找到该鹰角启动器的安装登记，请检查启动器路径和发行渠道")


def installation(
    path: Path | None, launcher: Path | None = None, channel: Channel | None = None
) -> Installation:
    target = _installation_paths(path, launcher, channel, registered_launchers())
    target.verify_files()
    return target


def _resolve_installation(
    path: Path, registered: dict[Path, Channel | None]
) -> Installation | None:
    try:
        entry = None
        if path.is_file() and path.name.casefold() in ("launcher.exe", "games.exe"):
            entry = launcher_entry(path)
            path = entry.parent
        if path.is_dir():
            matches = [
                item
                for item in (
                    path / "Endfield.exe",
                    *(path / "games").glob("*/Endfield.exe"),
                )
                if item.is_file()
            ]
            if len(matches) != 1:
                return None
            path = matches[0]
        return _installation_paths(path, entry, None, registered)
    except (OSError, ValueError):
        return None


def resolve_installation(raw: str) -> str | None:
    """宿主旧档迁移只接收路径且固定写入 CN，不能让其他渠道被迁成官服。"""
    path = Path(raw.strip().strip('"')).resolve()
    target = _resolve_installation(path, registered_launchers())
    return str(target.client) if target and target.channel == "CN" else None


def discover_installations() -> Iterator[Installation]:
    """每次搜索使用同一份登记，跳过归属不明或签名无效的候选。"""
    registered = registered_launchers()
    for entry in registered:
        target = _resolve_installation(entry, registered)
        if target:
            try:
                target.verify_files()
            except (OSError, ValueError, subprocess.TimeoutExpired):
                continue
            yield target
