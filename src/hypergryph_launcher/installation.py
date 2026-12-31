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

from .locator import (
    BILI_SITES,
    SiteReading,
    installation_root,
    iter_sites,
    read_site,
    site_channel,
)
from .platforms import epic_launchers, steam_clients
from .profiles import BILI_ARK, CLIENTS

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
    config_id: str | None = None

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
    """已确认原文件失效，且未找到可信的新位置。"""

    def __init__(self, launcher: Path | None, reason: str, *, client: Path):
        super().__init__(reason)
        self.launcher = launcher
        self.client = client


class Catalog:
    """搜索、刷新和手动添加共用相同的启动器和游戏归属判断。"""

    def __init__(
        self,
        launcher: Path | None = None,
        channel: Channel | None = None,
        config_id: str | None = None,
    ):
        self.entries = registered_launchers().copy()
        # B 服两款游戏共用渠道名，但每个启动器只负责一款游戏。
        self.bili_games = {
            p: "endfield" for p, ch in self.entries.items() if ch == "Bilibili"
        }
        if sys.platform == "win32":
            for entry in _protocol(f"hypergryphlauncher-{BILI_ARK}"):
                self.entries[entry] = None if entry in self.entries else "Bilibili"
                self.bili_games[entry] = "arknights"
        self.paths: dict[tuple[Path | None, str], Path | None] = {}
        self.readings: dict[Path, SiteReading] = {}
        self._unassigned: set[Path] = set()
        self._load_profiles(launcher, channel, config_id)
        steam = LAUNCHERS["Steam"].launch_url.rsplit("/", 1)[-1]
        locations = set(steam_clients(steam))
        # 唯一清单指向缺失文件时也要保留该位置，不能继续使用旧库残留。
        clients = {p.resolve() for p in locations if p.is_file()} or locations
        if clients:
            self.paths[None, "endfield"] = clients.pop() if len(clients) == 1 else None

    def _profile_entry(self, reading: SiteReading) -> Path | None:
        channel = site_channel(reading.site)
        bili_game = BILI_SITES.get(reading.site.launcher_id.casefold())
        # 匹配安装根时只看本启动器支持的游戏，不能把另一款的目录带过来。
        roots = {
            root
            for game, client in reading.games.items()
            if (not bili_game or game == bili_game)
            and (root := installation_root(client)) is not None
        }
        if len(roots) > 1:
            return None
        if roots:
            root = roots.pop()
            entry = root / "Launcher.exe"
            if channel is None:
                # 独立平台的来源只认平台登记或安装标记。
                channel = (
                    "TapTap" if (root / ".taptap").is_dir() else self.entries.get(entry)
                )
                if channel not in ("Epic", "TapTap"):
                    return None
            if entry in self.entries:
                if self.entries[entry] != channel or (
                    bili_game and self.bili_games.get(entry) != bili_game
                ):
                    # 保留冲突标记，后来的配置不能覆盖冲突。
                    self.entries[entry] = None
                    return None
            else:
                self.entries[entry] = channel
                if bili_game:
                    self.bili_games[entry] = bili_game
            return entry
        if not channel:
            return None
        # 外置目录没有 Launcher.exe，按独立协议与渠道共同收窄候选。
        matches = [
            p
            for p, ch in self.entries.items()
            if ch == channel and (not bili_game or self.bili_games.get(p) == bili_game)
        ]
        return matches[0] if len(matches) == 1 else None

    def _load_profiles(self, launcher, channel, config_id):
        for site in iter_sites():
            reading = read_site(site)
            entry = self._profile_entry(reading)
            if entry is None and site_channel(site):
                # 同渠道多个启动器与外置目录无法一一对应，禁止退回旧副本。
                bili_game = BILI_SITES.get(site.launcher_id.casefold())
                self._unassigned.update(
                    p
                    for p, ch in self.entries.items()
                    if ch == site_channel(site)
                    and (not bili_game or self.bili_games.get(p) == bili_game)
                )
            elif (
                entry is None
                and launcher
                and config_id
                and site.launcher_id.casefold() == config_id.casefold()
                and channel in ("TapTap", "Epic")
                and all(installation_root(p) is None for p in reading.games.values())
            ):
                # 已绑定的平台游戏搬到外置目录后，仍须有原启动器的平台证据。
                if channel == "TapTap" and (launcher.parent / ".taptap").is_dir():
                    self.entries.setdefault(launcher, "TapTap")
                if self.entries.get(launcher) == channel and launcher.is_file():
                    entry = launcher
            if entry is None or not self.entries.get(entry):
                continue
            if entry in self.readings:
                # 站点冲突时不可依赖目录枚举顺序选择其中一个。
                self.entries[entry] = None
                continue
            self.readings[entry] = reading
            for game in CLIENTS:
                if not self.supports(entry, game):
                    continue
                if game in reading.conflicts:
                    self.paths[entry, game] = None
                elif client := reading.games.get(game):
                    try:
                        self.paths[entry, game] = client.resolve()
                    except (OSError, ValueError):
                        self.paths[entry, game] = None

    def supports(self, entry: Path, game: str) -> bool:
        channel = self.entries.get(entry)
        if channel == "Bilibili":
            return self.bili_games.get(entry) == game
        if channel in ("TapTap", "Epic"):
            return game == "endfield"
        return channel in ("CN", "Global")

    def profile_id(self, launcher: Path | None) -> str | None:
        reading = self.readings.get(launcher) if launcher else None
        return reading.site.launcher_id if reading else None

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
        owner = _owner(path)
        launcher = (
            launcher_entry(launcher) if launcher else (owners[0] if owners else owner)
        )
        if (
            not launcher
            or (owner and owner != launcher)
            or (owners and owners != [launcher])
        ):
            raise ValueError("无法确认该客户端与鹰角启动器属于同一安装")
        detected = self.channel_for(launcher, channel)
        if not self.supports(launcher, game):
            raise ValueError("启动器登记与游戏不匹配，请选择对应的启动器")
        key = launcher, game
        if detected in ("TapTap", "Epic") and (
            self.paths.get(key) != path
            or list(self.entries.values()).count(detected) != 1
        ):
            raise ValueError(
                f"无法确认 {detected} 的游戏安装目录，请先从平台打开启动器再重新搜索"
            )
        reading = self.readings.get(launcher)
        if self.paths.get(key, path) != path or (
            key not in self.paths
            and (
                (reading and reading.unresolved)
                or self._other_registration(launcher, game)
            )
        ):
            raise ValueError("客户端与启动器记录的游戏安装目录不一致，请重新搜索")
        return Installation(path, launcher, detected, self.profile_id(launcher))

    def channel_for(self, launcher: Path, expected: Channel | None) -> Channel:
        if launcher in self._unassigned and launcher not in self.readings:
            raise ValueError("无法确定游戏安装位置对应的启动器，请检查安装登记")
        if launcher not in self.entries:
            raise ValueError("未找到该鹰角启动器的安装登记，请检查启动器路径和发行渠道")
        detected = self.entries[launcher]
        if detected is None:
            raise ValueError("同一鹰角启动器的安装登记冲突，请检查安装")
        if expected is not None and expected != detected:
            raise ValueError(f"启动器登记渠道为 {detected}，请检查发行渠道")
        return detected

    def candidates(self, entry: Path):
        for game, name in CLIENTS.items():
            if not self.supports(entry, game):
                continue
            key = entry, game
            if key in self.paths:
                path = self.paths[key]
                if path:
                    yield path
                continue
            # 兼容尚无配置输出的旧版安装。绝不以旧目录覆盖已知的配置。
            if (
                entry in self.readings
                or entry in self._unassigned
                or self._other_registration(entry, game)
            ):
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
    path: Path | None,
    launcher: Path | None = None,
    channel: Channel | None = None,
    config_id: str | None = None,
) -> Installation:
    target = Catalog(launcher, channel, config_id).check(path, launcher, channel)
    target.verify_files()
    return target


def check_launcher(
    launcher: Path, channel: Channel, config_id: str | None = None
) -> LauncherInstallation:
    catalog = Catalog(launcher, channel, config_id)
    title = LAUNCHERS[channel].title
    if not title:
        raise ValueError("该渠道没有可直接管理的鹰角启动器")
    catalog.channel_for(launcher, channel)
    verify(launcher, channel)
    if channel == "Bilibili" and catalog.bili_games.get(launcher) == "arknights":
        title = "明日方舟"
    return LauncherInstallation(launcher, channel, title)


def resolve_installed(
    launcher: Path | None,
    channel: Channel,
    game: str,
    config_id: str | None = None,
    *,
    catalog: Catalog | None = None,
) -> Installation | None:
    """按实际绑定的启动器找当前位置，不能用搜索时的旧目录兜底迁移。"""
    catalog = catalog or Catalog(launcher, channel, config_id)
    key = launcher, game
    if channel == "Steam":
        if launcher or game != "endfield":
            raise ValueError("Steam 版只支持独立的终末地客户端")
        if key not in catalog.paths:
            raise ValueError("未找到可用的 Steam 安装清单，请检查游戏库")
    elif launcher:
        catalog.channel_for(launcher, channel)
        if not catalog.supports(launcher, game):
            return None
        reading = catalog.readings.get(launcher)
        if (
            config_id
            and (catalog.profile_id(launcher) or "").casefold() != config_id.casefold()
        ):
            raise ValueError("启动器配置暂时无法确认，已保留设备")
        if reading and reading.status != "ok":
            raise ValueError(f"启动器配置暂时无法读取：{reading.detail}")
        if reading and reading.unresolved and key not in catalog.paths:
            raise ValueError("存在无法识别的安装目录，请检查客户端文件")
    path = catalog.paths.get(key)
    if path is None:
        if key in catalog.paths:
            raise ValueError("同一游戏有多个安装位置，请确认后重试")
        return None
    return Installation(path, launcher, channel, catalog.profile_id(launcher))


def current_client(
    path: Path,
    launcher: Path | None,
    channel: Channel,
    config_id: str | None = None,
    *,
    catalog: Catalog | None = None,
) -> Installation:
    """先找可信的新位置，再检查原文件。旧盘离线不能挡住已确认的迁移。"""
    catalog = catalog or Catalog(launcher, channel, config_id)
    game = path.stem.casefold()
    if not launcher and channel != "Steam":
        # 旧档只保存客户端。旧目录不在了，不能凭唯一的同渠道启动器猜归属。
        launcher = _owner(path)
        if not launcher:
            if not path.is_file():
                raise ValueError("无法确定原游戏的启动器，请重新选择启动器和客户端")
            target = catalog.check(path, None, channel)
            target.verify_files()
            return target
    target = resolve_installed(launcher, channel, game, config_id, catalog=catalog)
    current = target.client if target else path
    if not usable_client(current, channel):
        if not current.anchor or not Path(current.anchor).is_dir():
            raise ValueError("原游戏磁盘不可用，请检查安装")
        raise ClientUnavailable(
            launcher, "启动器未确认可用的游戏客户端，请检查安装", client=current
        )
    return catalog.check(current, launcher, channel)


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
