"""鹰角系启动器配置定位层。

只读 LocalLow 下各启动器的配置目录，解析游戏安装位置。
不依赖日志、临时文件、平台数据库或进程状态。

渠道由游戏实例的 ``channel`` 字段决定，本模块只负责路径与站点归属。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import _config_reader as reader
from .profiles import CLIENTS, local_path

_LAUNCHER_ID = re.compile(r"[0-9a-fA-F]{32}")
_PATH_FIELD = re.compile(r"game_install_path_([0-9a-fA-F]{32})")

_VENDORS = (
    ("Hypergryph", "Hypergryph"),
    ("Gryphline", "GRYPHLINK"),
)

# 卸载项键名与配置目录名一致，用于确定站点的渠道。
# Epic 与 TapTap 不在其中，分别核对平台清单和安装标记。
BILI_SITES = {
    "d957df99efbdf610162fd47c00ceaba7": "endfield",
    "cd5f2928d31d2a8b61a2cc1dc895e9d2": "arknights",
}
_SITE_CHANNELS = {
    "33a0a6296a20400d503c59ac0fd6341e": "CN",
    **dict.fromkeys(BILI_SITES, "Bilibili"),
    "d9f71f86325c5b9733268efda40413c8": "Global",
}


@dataclass(frozen=True)
class LauncherSite:
    """一个启动器的配置目录。launcher_id 同时是注册表子键名。"""

    launcher_id: str
    vendor: str
    reg_vendor: str
    config_dir: Path


@dataclass(frozen=True)
class SiteReading:
    """一次配置读取的结果。status 区分可读与不可读。"""

    site: LauncherSite
    status: str  # "ok" | "unreadable"
    games: dict[str, Path] = field(default_factory=dict)
    detail: str = ""
    # 有安装字段但无法唯一识别时，不得把未识别的位置当作空配置。
    unresolved: bool = False
    conflicts: frozenset[str] = frozenset()


def _reg_guid(site: LauncherSite) -> str | None:
    """按子键名读取 REG_GUID；只读当前用户注册表。"""
    try:
        import winreg
    except ImportError:
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            rf"Software\{site.reg_vendor}\Launcher\{site.launcher_id}",
            0,
            winreg.KEY_READ,
        ) as key:
            value, value_type = winreg.QueryValueEx(key, "REG_GUID")
    except OSError:
        return None
    if value_type == winreg.REG_SZ and isinstance(value, str) and len(value) == 36:
        return value
    return None


def iter_sites() -> list[LauncherSite]:
    """枚举 LocalLow 下有 config 的启动器目录。"""
    home = os.environ.get("USERPROFILE")
    if not home:
        return []
    low = Path(home) / "AppData/LocalLow"
    sites: list[LauncherSite] = []
    for vendor, reg_vendor in _VENDORS:
        base = low / vendor
        try:
            children = list(base.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or not _LAUNCHER_ID.fullmatch(child.name):
                continue
            config_dir = child / "config"
            if not (config_dir / "config_cache").is_file():
                continue
            sites.append(
                LauncherSite(
                    launcher_id=child.name,
                    vendor=vendor,
                    reg_vendor=reg_vendor,
                    config_dir=config_dir,
                )
            )
    return sites


def read_site(site: LauncherSite) -> SiteReading:
    """只核对安装目录首层的客户端，目录名和字段后缀都不表示游戏身份。"""
    guid = _reg_guid(site)
    if guid is None:
        return SiteReading(site, "unreadable", detail="找不到该启动器的 REG_GUID")
    try:
        fields = reader.read_and_parse(site.config_dir, guid=guid)["fields"]
    except (reader.ConfigError, OSError, ValueError, KeyError, TypeError) as exc:
        return SiteReading(site, "unreadable", detail=str(exc))

    if not isinstance(fields, dict):
        return SiteReading(site, "unreadable", detail="启动器配置字段格式不正确")
    games: dict[str, Path] = {}
    conflicts: set[str] = set()
    unresolved = False
    for name, item in fields.items():
        if not isinstance(name, str) or not _PATH_FIELD.fullmatch(name):
            continue
        text = item.get("text") if isinstance(item, dict) else None
        folder = local_path(text) if isinstance(text, str) else None
        if folder is None:
            unresolved = True
            continue
        try:
            matches = [
                (game, folder / exe)
                for game, exe in CLIENTS.items()
                if (folder / exe).is_file()
            ]
        except OSError:
            unresolved = True
            continue
        if len(matches) != 1:
            # 同目录双客户端也不能凭枚举次序选择。其他明确的目录仍可独立使用。
            unresolved = True
            continue
        game, path = matches[0]
        if game in games and games[game] != path:
            conflicts.add(game)
        games[game] = path
    for game in conflicts:
        del games[game]
    return SiteReading(
        site, "ok", games, unresolved=unresolved, conflicts=frozenset(conflicts)
    )


def read_sites() -> list[SiteReading]:
    """读取当前所有带配置的启动器站点。"""
    return [read_site(site) for site in iter_sites()]


def installation_root(client: Path) -> Path | None:
    """从游戏客户端路径向上找到含 Launcher.exe 的安装根。

    默认布局为 ``<root>\\games\\<name>\\<exe>``，也兼容用户把客户端放在
    安装根下任意子目录的情形。
    """
    for folder in client.parents:
        if (folder / "Launcher.exe").is_file():
            return folder
    return None


def site_channel(site: LauncherSite) -> str | None:
    """按配置目录名确定启动器渠道；未知站点返回 None。"""
    return _SITE_CHANNELS.get(site.launcher_id.casefold())
