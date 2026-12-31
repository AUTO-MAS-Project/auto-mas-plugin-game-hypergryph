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
import stat
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from .platforms import epic_launchers, steam_clients
from .profiles import BILI_ARK, CLIENTS, game_paths, profiles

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
class LauncherInstallation:
    """独立维护启动器时不需要选择或安装游戏。"""

    launcher: Path
    channel: Channel
    title: str


@dataclass(frozen=True)
class Installation:
    client: Path
    launcher: Path | None
    channel: Channel

    @property
    def profile(self) -> LauncherInfo:
        return LAUNCHERS[self.channel]

    @property
    def game(self) -> str:
        return self.client.stem.lower()

    @property
    def title(self) -> str | None:
        if self.channel == "Bilibili" and self.game == "arknights":
            return "明日方舟"
        return self.profile.title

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
    yield from _protocol(info.protocol_key)


def _protocol(protocol: str) -> Iterator[Path]:
    try:
        command = winreg.QueryValue(
            winreg.HKEY_CLASSES_ROOT, rf"{protocol}\shell\open\command"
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
    """终末地各渠道的登记，包括与明日方舟共用的官服启动器。"""
    if sys.platform != "win32":
        return {}
    result: dict[Path, Channel | None] = {}
    for channel, info in LAUNCHERS.items():
        if info.launch_url:
            continue
        for entry in dict.fromkeys(_find_launchers(info)):
            # 冲突项不能按任意一个渠道导入，也不能让它影响其他独立安装。
            result[entry] = None if entry in result else channel
    epic = LAUNCHERS["Epic"].launch_url.split("?")[0].rsplit("/", 1)[-1]
    for path in epic_launchers(*epic.split("%3A")):
        try:
            entry = launcher_entry(path)
            result[entry] = (
                None if entry in result and result[entry] != "Epic" else "Epic"
            )
        except (OSError, ValueError):
            continue
    return result


class InvalidSignature(ValueError):
    """文件签名或发行者不符，区别于签名检查本身未能完成。"""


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
                "if ($null -eq $s) { exit 1 }; "
                "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.GetNameInfo('SimpleName',$false) -ne $env:MAS_PUBLISHER) { exit 2 }"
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
    if probe.returncode == 2:
        raise InvalidSignature(f"鹰角官方文件签名不匹配 {path.name}")
    if probe.returncode:
        raise ValueError(f"无法验证鹰角官方文件签名 {path.name}")


@lru_cache(maxsize=64)
def _refresh_signature(path: Path, channel: Channel, stamp: tuple[int, ...]) -> bool:
    # 游戏页会连续刷新。仅复用同一文件的展示结果，启动和更新仍须独立校验。
    try:
        verify(path, channel)
    except InvalidSignature:
        return False
    return True


def usable_client(path: Path, channel: Channel) -> bool:
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    return _refresh_signature(
        path,
        channel,
        (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns),
    )


def _owner(path: Path) -> Path | None:
    for folder in path.parents:
        if (
            folder.name.lower() == "games"
            and (folder.parent / "Launcher.exe").is_file()
        ):
            return launcher_entry(folder.parent / "Launcher.exe")
    return None


class ClientUnavailable(ValueError):
    """旧文件无法使用，也没有可以接管的新客户端。"""

    def __init__(self, launcher: Path | None, reason: str):
        super().__init__(reason)
        self.launcher = launcher


def _steam_client() -> Path | None:
    app = LAUNCHERS["Steam"].launch_url.rsplit("/", 1)[-1]
    clients = {p.resolve() for p in steam_clients(app) if p.is_file()}
    return clients.pop() if len(clients) == 1 else None


class Catalog:
    """一次识别使用同一份登记和配置。绑定键为启动器与游戏，不能只按渠道匹配。"""

    def __init__(self):
        self.entries = registered_launchers().copy()
        # B 服的两款游戏使用独立协议。即使日志已清理也不能把它们交叉绑定。
        self.bili_games = {
            p: "endfield" for p, ch in self.entries.items() if ch == "Bilibili"
        }
        if sys.platform == "win32":
            for entry in _protocol(f"hypergryphlauncher-{BILI_ARK}"):
                self.entries[entry] = None if entry in self.entries else "Bilibili"
                self.bili_games[entry] = "arknights"
        self.paths: dict[tuple[Path | None, str], Path | None] = {}
        self._load_profiles()
        if client := _steam_client():
            self.paths[None, "endfield"] = client

    def _load_profiles(self):
        for profile in profiles():
            folder_id = profile.logs.parent.name.lower()
            channel = next(
                (
                    ch
                    for ch, info in LAUNCHERS.items()
                    if info.protocol_key
                    and (
                        info.protocol_key.endswith("-" + profile.code)
                        if profile.code
                        else info.uninstall_key == folder_id
                    )
                ),
                None,
            )
            if profile.code == BILI_ARK:
                channel = "Bilibili"
            entry = profile.launcher
            if entry is None:
                # 没有启动路径时，只能用唯一的同渠道登记对应到该配置。
                matches = [p for p, ch in self.entries.items() if ch and ch == channel]
                if channel == "Bilibili":
                    game = "arknights" if profile.code == BILI_ARK else "endfield"
                    matches = [p for p in matches if self.bili_games[p] == game]
                if len(matches) != 1:
                    continue
                entry = matches[0]
            try:
                entry = launcher_entry(entry)
            except (OSError, ValueError):
                continue
            paths, tap = game_paths(profile, single=channel != "CN")
            if tap:
                channel = "TapTap"
                self.entries.setdefault(entry, channel)
            registered = self.entries.get(entry)
            if not registered:
                continue
            if channel and channel != registered:
                self.entries[entry] = None
                continue
            for game, client in paths.items():
                if registered == "Bilibili" and game != self.bili_games[entry]:
                    continue
                key = (entry, game)
                if client:
                    try:
                        client = client.resolve()
                    except (OSError, ValueError):
                        client = None
                self.paths[key] = (
                    client if self.paths.get(key, client) == client else None
                )

    def missing_client(
        self, path: Path, launcher: Path | None, channel: Channel
    ) -> Installation:
        """原客户端不可用时只接受同一启动器、同一游戏的有效替代。"""
        game = path.stem.lower()
        if launcher is None and channel != "Steam":
            launcher = _owner(path)
            if launcher is None:
                raise ClientUnavailable(
                    None, "无法确定原游戏的启动器，请重新选择启动器和客户端"
                )
        if launcher and self.entries.get(launcher) != channel:
            raise ClientUnavailable(None, "启动器登记渠道已改变，请检查安装")
        current = self.paths.get((launcher, game))
        # 搜索可展示旧版默认目录候选，但不能据此覆盖现有实例。
        if not current or current == path or not usable_client(current, channel):
            raise ClientUnavailable(
                launcher, "启动器未确认可用的游戏客户端，请检查安装"
            )
        return self.check(current, launcher, channel)

    def _other_registration(self, launcher: Path, game: str) -> bool:
        channel = self.entries.get(launcher)
        return bool(channel) and any(
            entry
            and entry != launcher
            and key == game
            and client
            and self.entries.get(entry) == channel
            for (entry, key), client in self.paths.items()
        )

    def check(
        self, path: Path | None, launcher: Path | None, channel: Channel | None
    ) -> Installation:
        if (
            not path
            or path.name.lower() not in ("endfield.exe", "arknights.exe")
            or not path.is_file()
        ):
            raise ValueError("请选择已安装的 Endfield.exe 或 Arknights.exe")
        path = path.resolve()
        game = path.stem.lower()
        if game not in CLIENTS or path.suffix.lower() != ".exe":
            raise ValueError("客户端文件名不正确")
        owners = [
            entry
            for (entry, key), client in self.paths.items()
            if key == game and client == path
        ]
        if len(owners) > 1:
            raise ValueError("多个启动器配置指向同一客户端，请检查安装")
        if channel == "Steam":
            if (
                game != "endfield"
                or launcher
                or (owners and owners != [None])
                or _owner(path) in self.entries
            ):
                raise ValueError("Steam 版应选择独立客户端，无需指定鹰角启动器")
            if self.paths.get((None, game)) != path:
                raise ValueError(
                    "无法匹配 Steam 库中的安装目录，请在 Steam 确认安装后重新搜索"
                )
            return Installation(path, None, channel)
        owner = owners[0] if owners else _owner(path)
        launcher = launcher_entry(launcher) if launcher else owner
        if not launcher or (owner != launcher and (owner or owners)):
            raise ValueError("无法确认该客户端与鹰角启动器属于同一安装")
        if launcher in self.entries:
            detected = self.entries[launcher]
            if detected is None:
                raise ValueError("同一鹰角启动器登记了多个发行渠道，请检查安装")
            if channel is not None and channel != detected:
                raise ValueError(f"启动器登记渠道为 {detected}，请检查发行渠道")
            channel = detected
        else:
            raise ValueError("未找到该鹰角启动器的安装登记，请检查启动器路径和发行渠道")
        if channel == "Bilibili" and game != self.bili_games[launcher]:
            raise ValueError("B 服安装登记与游戏不匹配，请选择对应的启动器")
        if channel in ("TapTap", "Epic") and (
            game != "endfield"
            or self.paths.get((launcher, game)) != path
            or list(self.entries.values()).count(channel) != 1
        ):
            raise ValueError(
                f"无法确认 {channel} 的游戏安装目录，请先从平台打开启动器再重新搜索"
            )
        if self.paths.get((launcher, game), path) != path or (
            (launcher, game) not in self.paths
            and self._other_registration(launcher, game)
        ):
            raise ValueError("客户端与启动器记录的游戏安装目录不一致，请重新搜索")
        return Installation(path, launcher, channel)

    def candidates(self, entry: Path):
        for game, name in CLIENTS.items():
            key = entry, game
            if key in self.paths:
                path = self.paths[key]
                if path:
                    yield path
                continue
            # 兼容尚无配置输出的旧版安装。绝不以旧目录覆盖已知的配置。
            if self._other_registration(entry, game):
                continue
            matches = [
                p for p in (entry.parent / "games").glob(f"*/{name}") if p.is_file()
            ]
            if len(matches) == 1:
                yield matches[0]

    def installed(self, entry: Path | None, channel: Channel, *, missing=None):
        """同一启动器可提供多款游戏。单款未安装或校验失败不影响其他设备。"""
        candidates = (
            self.candidates(entry) if entry else [self.paths.get((None, "endfield"))]
        )
        for path in candidates:
            if not path or (missing is not None and path.stem.lower() not in missing):
                continue
            try:
                target = self.check(path, entry, channel)
                target.verify_files()
            except (OSError, ValueError, subprocess.TimeoutExpired):
                continue
            yield target


def installation(
    path: Path | None, launcher: Path | None = None, channel: Channel | None = None
) -> Installation:
    target = Catalog().check(path, launcher, channel)
    target.verify_files()
    return target


def check_launcher(launcher: Path, channel: Channel) -> LauncherInstallation:
    catalog = Catalog()
    title = LAUNCHERS[channel].title
    if not title or catalog.entries.get(launcher) != channel:
        raise ValueError("启动器与登记渠道不匹配，请检查安装")
    verify(launcher, channel)
    if channel == "Bilibili" and catalog.bili_games[launcher] == "arknights":
        title = "明日方舟"
    return LauncherInstallation(launcher, channel, title)


def current_client(path: Path, launcher: Path | None, channel: Channel) -> Installation:
    if channel == "Steam" and not launcher:
        # Steam 按应用 ID 启动，库已移动时旧副本即使仍在也不是平台的启动目标。
        current = _steam_client()
        if current and current != path:
            return installation(current, None, channel)
    if not usable_client(path, channel):
        if not path.anchor or not Path(path.anchor).is_dir():
            raise ClientUnavailable(launcher, "原游戏磁盘不可用，请检查安装")
        target = Catalog().missing_client(path, launcher, channel)
        target.verify_files()
        return target
    if not launcher and channel != "Steam":
        # 宿主旧档只保留客户端和渠道，首次能确认归属时补齐绑定。
        return installation(path, None, channel)
    return Installation(path, launcher, channel)


def resolve_installation(raw: str) -> str | None:
    """宿主旧档迁移只接收路径且固定写入 CN 终末地。"""
    try:
        catalog = Catalog()
        path = Path(raw.strip().strip('"')).resolve()
        if path.is_dir() and (path / "Endfield.exe").is_file():
            path /= "Endfield.exe"
        if path.name.lower() == "endfield.exe":
            target = catalog.check(path, None, "CN")
        else:
            entry = launcher_entry(path / "Launcher.exe" if path.is_dir() else path)
            client = next(
                (
                    p
                    for p in catalog.candidates(entry)
                    if p.name.lower() == "endfield.exe"
                ),
                None,
            )
            target = catalog.check(client, entry, "CN")
        return str(target.client)
    except (OSError, ValueError):
        return None


def discover_installations() -> Iterator[Installation]:
    """每次搜索使用同一份登记，跳过归属不明或签名无效的候选。"""
    catalog = Catalog()
    for entry, channel in [*catalog.entries.items(), (None, "Steam")]:
        if not channel:
            continue
        yield from catalog.installed(entry, channel)
