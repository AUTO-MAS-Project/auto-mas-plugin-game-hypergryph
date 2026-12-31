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
from pathlib import Path
from typing import Literal

from .platforms import epic_launchers, steam_clients
from .locator import (CLIENTS as _LOCATOR_CLIENTS, installation_root, iter_sites, read_site, site_channel)
from .profiles import BILI_ARK, CLIENTS, local_path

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


def _owner(path: Path) -> Path | None:
    for folder in path.parents:
        if (
            folder.name.lower() == "games"
            and (folder.parent / "Launcher.exe").is_file()
        ):
            return launcher_entry(folder.parent / "Launcher.exe")
    return None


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
        steam = LAUNCHERS["Steam"].launch_url.rsplit("/", 1)[-1]
        clients = {p.resolve() for p in steam_clients(steam) if p.is_file()}
        if clients:
            self.paths[None, "endfield"] = clients.pop() if len(clients) == 1 else None

    def _load_profiles(self):
        # 渠道归属：配置目录名与卸载项键名一致（见 locator._SITE_CHANNELS）；
        # 其余站点（Epic / TapTap）由登记或已有实例的 channel 确定，不猜渠道。
        for site in iter_sites():
            reading = read_site(site)
            if reading.status != "ok":
                continue
            channel = site_channel(site)
            entry: Path | None = None
            # 以配置给出的游戏路径反推安装根，与已登记启动器比对
            for client in reading.games.values():
                root = installation_root(client)
                if root is None:
                    continue
                registered_entry = root / "Launcher.exe"
                if registered_entry in self.entries:
                    if channel is None:
                        channel = self.entries[registered_entry]
                    entry = registered_entry
                    break
                if channel in ("Bilibili", "TapTap") or (
                    channel is None and (root / ".taptap").is_dir()
                ):
                    # B 服明日方舟由独立协议登记（启动器目录可能不在 entries）；
                    # TapTap 平台安装根不在登记里，用平台标记发现。
                    if channel is None:
                        channel = "TapTap"
                    entry = registered_entry
                    break
                if channel in ("CN", "Global") and registered_entry.is_file():
                    entry = registered_entry
                    break
            if entry is None:
                # 安装根找不到 Launcher.exe（例如游戏被移到自定义目录）时，
                # 用唯一的同渠道登记对应到该配置。
                matches = [p for p, ch in self.entries.items() if ch and ch == channel]
                if len(matches) == 1:
                    entry = matches[0]
            if entry is None or channel is None:
                continue
            registered = self.entries.get(entry)
            if registered is not None and registered != channel:
                continue
            # 未登记也可能（如 B 服明日方舟由协议登记），使用配置里的渠道
            if registered is None:
                self.entries[entry] = channel
            if channel == "Bilibili" and entry not in self.bili_games:
                # 记录该 B 服安装对应的游戏，避免两款 B 服交叉绑定
                games = set(reading.games)
                if "arknights" in games and "endfield" not in games:
                    self.bili_games[entry] = "arknights"
                elif "endfield" in games:
                    self.bili_games[entry] = "endfield"
            for game, client in reading.games.items():
                if channel == "Bilibili" and game != self.bili_games.get(entry):
                    continue
                try:
                    client = client.resolve()
                except (OSError, ValueError):
                    client = None
                key = (entry, game)
                self.paths[key] = (
                    client if self.paths.get(key, client) == client else None
                )
    def missing_client(
        self, path: Path, launcher: Path | None, channel: Channel
    ) -> Installation:
        """仅在旧文件消失后定位同款游戏，不能用当前唯一的同渠道安装推断旧档归属。"""
        game = path.stem.lower()
        if launcher is None and channel != "Steam":
            launcher = _owner(path)
            if launcher is None:
                raise ValueError("无法确定原游戏的启动器，请重新选择启动器和客户端")
        if launcher and self.entries.get(launcher) != channel:
            raise ValueError("启动器登记渠道已改变，请检查安装")
        key = launcher, game
        current = self.paths.get(key)
        # 搜索可展示旧版默认目录候选，但不能据此覆盖现有实例。
        if not current:
            raise ValueError("启动器未确认该游戏的安装目录，请检查安装")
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
        if launcher and channel in ("TapTap", "Epic"):
            # 平台客户端管理的安装：渠道由实例选定，启动器目录独立于渠道登记。
            if not launcher.is_file():
                raise ValueError("请选择已安装的鹰角平台启动器 Launcher.exe")
        elif not launcher or (owner != launcher and (owner or owners)):
            raise ValueError("无法确认该客户端与鹰角启动器属于同一安装")
        if launcher in self.entries:
            detected = self.entries[launcher]
            if detected is None:
                raise ValueError("同一鹰角启动器登记了多个发行渠道，请检查安装")
            if channel is not None and channel != detected and channel not in ("TapTap", "Epic"):
                raise ValueError(f"启动器登记渠道为 {detected}，请检查发行渠道")
            channel = detected if channel not in ("TapTap", "Epic") else channel
        elif channel not in ("TapTap", "Epic"):
            raise ValueError("未找到该鹰角启动器的安装登记，请检查启动器路径和发行渠道")
        if channel == "Bilibili" and game != self.bili_games.get(launcher):
            raise ValueError("B 服安装登记与游戏不匹配，请选择对应的启动器")
        if channel in ("TapTap", "Epic"):
            if game != "endfield":
                raise ValueError("该渠道仅发行终末地客户端")
            # 平台客户端由独立安装根管理，游戏可被放到自定义位置。
            # 实例明确选定的渠道与启动器即可，路径由配置或用户选择给出。
            if self.paths.get((launcher, game), path) != path and (
                (launcher, game) not in self.paths
                and self._other_registration(launcher, game)
            ):
                raise ValueError("客户端与启动器记录的游戏安装目录不一致，请重新搜索")
            return Installation(path, launcher, channel)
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
    if not title:
        raise ValueError("该渠道没有可直接管理的鹰角启动器")
    if channel not in ("TapTap", "Epic"):
        if catalog.entries.get(launcher) != channel:
            raise ValueError("启动器与登记渠道不匹配，请检查安装")
    elif launcher not in catalog.entries and not launcher.is_file():
        raise ValueError("请选择已安装的鹰角平台启动器 Launcher.exe")
    verify(launcher, channel)
    if channel == "Bilibili" and catalog.bili_games.get(launcher) == "arknights":
        title = "明日方舟"
    return LauncherInstallation(launcher, channel, title)


class ClientUnavailable(ValueError):
    """客户端文件不可用（不存在、非普通文件、校验失败）：设备应被清理。"""


def _file_problem(path: Path) -> str | None:
    """返回客户端不可用的原因；可用时返回 None。不启动游戏。"""
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return "游戏客户端不存在"
    except OSError as exc:
        return f"游戏客户端无法读取：{type(exc).__name__}"
    if not stat.S_ISREG(mode):
        return "游戏客户端路径不是普通文件"
    return None


def _launcher_root(launcher: Path | None) -> Path | None:
    if launcher is None:
        return None
    return launcher.parent if launcher.name.lower() == "launcher.exe" else launcher


def _site_for(channel: Channel, game: str, config_id: str | None, launcher: Path | None):
    """选出与实例对应的配置站点。读配置前完成，不猜渠道。"""
    sites = iter_sites()
    if config_id:
        for site in sites:
            if site.launcher_id.casefold() == config_id.casefold():
                return site
        return None
    root = _launcher_root(launcher)
    for site in sites:
        ch = site_channel(site)
        if ch == channel:
            if channel != "Bilibili":
                return site
            reading = read_site(site)
            if reading.status == "ok" and game in reading.games:
                return site
    if channel not in ("TapTap", "Epic"):
        return None
    # 平台渠道：用已登记的启动器安装根或平台标记匹配站点
    for site in sites:
        reading = read_site(site)
        if reading.status != "ok":
            continue
        for client in reading.games.values():
            found_root = installation_root(client)
            if found_root is not None and root is not None and found_root == root:
                return site
        if channel == "TapTap":
            for client in reading.games.values():
                for p in client.parents:
                    if (p / ".taptap").is_dir():
                        if root is None or p == root:
                            return site
                        break
    return None


def resolve_installed(
    launcher: Path | None,
    channel: Channel,
    game: str,
    config_id: str | None = None,
) -> Installation | None:
    """读取对应配置，返回该游戏的当前安装位置。

    - 配置可读且含该游戏：返回 Installation（路径即使文件缺失也返回，交给调用方判定）
    - 配置读不出：抛 ValueError（保留设备）
    - 没有对应配置/没有该游戏记录：返回 None
    """
    site = _site_for(channel, game, config_id, launcher)
    if site is None:
        return None
    reading = read_site(site)
    if reading.status != "ok":
        raise ValueError(f"启动器配置暂时无法读取：{reading.detail}")
    client = reading.games.get(game)
    if client is None:
        return None
    return Installation(client, launcher, channel, site.launcher_id)

def client_problem(path: Path) -> str | None:
    """客户端文件不可用的原因；可用时返回 None。只查文件，不启动游戏。"""
    return _file_problem(path)


def current_client(path: Path, launcher: Path | None, channel: Channel) -> Installation:
    """刷新/操作前核对客户端。文件层不可用抛 ClientUnavailable；
    启动器配置或归属无法确认时抛普通 ValueError（保留设备）。"""
    problem = _file_problem(path)
    if problem is not None:
        raise ClientUnavailable(problem)
    if not launcher and channel != "Steam":
        # 宿主旧档只保留客户端和渠道，首次能确认归属时补齐绑定。
        return installation(path, None, channel)
    verify(path, channel)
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
