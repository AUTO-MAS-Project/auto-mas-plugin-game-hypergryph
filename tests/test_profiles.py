"""配置定位与设备生命周期的隔离回归。不依赖真实登录、桌面、盘符和文件签名。"""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from app.config import ConfigCollection
from auto_mas_core import TRIGGER_TICKET, Config, config_manager
from auto_mas_core.host.core import GameManager

from hypergryph_launcher import control, display, launcher, locator, platforms
from hypergryph_launcher import installation as install
from hypergryph_launcher.plugin import check_added_game
from hypergryph_launcher.schema import EndfieldGame

END = "24dab91fe61d1e55938b25b74963cbc5"
ARK = "b77c220c33d1428bb253d87d88440297"
SITE_CN = "33a0a6296a20400d503c59ac0fd6341e"


def touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


class Sites:
    """可变的启动器配置站点集合，模拟启动器写入的安装位置。"""

    def __init__(self):
        self.items = {}          # launcher_id -> (site, reading)

    def put(self, launcher_id, vendor, games, entry=None):
        reg = "Gryphline" if vendor == "Gryphline" else "Hypergryph"
        site = locator.LauncherSite(launcher_id, vendor, reg, Path("cfg") / launcher_id)
        self.items[launcher_id] = (site, dict(games))
        self.entry = entry

    def set_games(self, launcher_id, games):
        site, _ = self.items[launcher_id]
        self.items[launcher_id] = (site, dict(games))

    def iter_sites(self):
        return [site for site, _ in self.items.values()]

    def read_site(self, site):
        games = self.items[site.launcher_id][1]
        return locator.SiteReading(site, "ok", dict(games))


@pytest.fixture
def sites(monkeypatch):
    box = Sites()
    monkeypatch.setattr(locator, "iter_sites", box.iter_sites)
    monkeypatch.setattr(locator, "read_site", box.read_site)
    monkeypatch.setattr(install, "iter_sites", box.iter_sites, raising=False)
    monkeypatch.setattr(install, "read_site", box.read_site, raising=False)
    monkeypatch.setattr(install, "site_channel", locator.site_channel, raising=False)
    return box


@pytest.fixture
def registered(tmp_path, monkeypatch, sites):
    entry = touch(tmp_path / "鹰角/Launcher.exe")
    monkeypatch.setattr(install, "registered_launchers", lambda: {entry: "CN"})
    monkeypatch.setattr(install, "verify", Mock())
    monkeypatch.setattr(control.tempfile, "tempdir", str(tmp_path))
    sites.put(SITE_CN, "Hypergryph", {}, entry)
    return entry


async def test_two_games_custom_paths_override_existing_copy_and_follow_move(
    registered, tmp_path, monkeypatch, sites
):
    entry = registered
    old = touch(entry.parent / "games/stale/Endfield.exe")
    client = touch(tmp_path / "其他磁盘/可以, 自定义/Endfield.exe")
    ark = touch(tmp_path / "任意目录/Arknights.exe")
    sites.set_games(SITE_CN, {"endfield": client, "arknights": ark})
    (found,) = await control.search_installed()
    assert found.info.name == "鹰角启动器（官服）"
    assert found.info.launcher_path == entry
    assert found.info.path == client and found.info.arknights_path == ark
    # 移动：旧目录文件仍在，刷新仍应跟随配置的新位置
    client.unlink()
    moved = touch(tmp_path / "第三个目录/Endfield.exe")
    sites.set_games(SITE_CN, {"endfield": moved, "arknights": ark})
    game = EndfieldGame.build(
        payload={"info": {"path": str(client), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    monkeypatch.setattr(control, "identify", Mock(return_value=None))
    await ctrl.refresh()
    assert game.info.path == moved
    assert game.info.config_id == SITE_CN
    assert game.devices["client"].info.name == "明日方舟：终末地"
    assert game.devices["arknights"].info.name == "明日方舟"
    assert game.info.arknights_path == ark


async def test_old_copy_still_on_disk_still_follows_new_position(
    registered, tmp_path, monkeypatch, sites
):
    entry = registered
    old = touch(tmp_path / "旧目录/Endfield.exe")
    new = touch(tmp_path / "新目录/Endfield.exe")
    sites.set_games(SITE_CN, {"endfield": old})
    game = EndfieldGame.build(
        payload={"info": {"path": str(old), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    monkeypatch.setattr(control, "identify", Mock(return_value=None))
    await ctrl.refresh()
    assert game.info.path == old
    sites.set_games(SITE_CN, {"endfield": new})
    await ctrl.refresh()
    assert old.is_file()
    assert game.info.path == new


async def test_file_gone_removes_device_and_keeps_launcher(
    registered, tmp_path, monkeypatch, sites
):
    entry = registered
    end = touch(tmp_path / "盘一/Endfield.exe")
    ark = touch(tmp_path / "盘二/Arknights.exe")
    sites.set_games(SITE_CN, {"endfield": end, "arknights": ark})
    game = EndfieldGame.build(
        payload={"info": {"launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    monkeypatch.setattr(control, "identify", Mock(return_value=None))
    await ctrl.refresh()
    assert game.info.path == end and game.info.arknights_path == ark
    uid = game.devices["client"].uid
    end.unlink()
    sites.set_games(SITE_CN, {"arknights": ark})
    await ctrl.refresh()
    assert uid not in game.devices
    assert game.info.launcher_path == entry
    assert game.info.arknights_path == ark and "arknights" in game.devices


async def test_unreadable_config_keeps_device_and_reports(registered, tmp_path, monkeypatch, sites):
    entry = registered
    end = touch(tmp_path / "盘一/Endfield.exe")
    sites.set_games(SITE_CN, {"endfield": end})
    game = EndfieldGame.build(
        payload={"info": {"path": str(end), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    monkeypatch.setattr(control, "identify", Mock(return_value=None))
    await ctrl.refresh()
    uid = game.devices["client"].uid
    end.unlink()

    def broken(site):
        return locator.SiteReading(site, "unreadable", detail="locked")

    monkeypatch.setattr(locator, "read_site", broken)
    monkeypatch.setattr(install, "read_site", broken, raising=False)
    with pytest.raises(ValueError):
        await ctrl.refresh()
    assert uid in game.devices and game.info.path == end


async def test_remove_refused_while_device_in_use(registered, tmp_path, monkeypatch, sites):
    entry = registered
    end = touch(tmp_path / "盘一/Endfield.exe")
    sites.set_games(SITE_CN, {"endfield": end})
    game = EndfieldGame.build(
        payload={"info": {"path": str(end), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    monkeypatch.setattr(control, "identify", Mock(return_value=None))
    await ctrl.refresh()
    uid = game.devices["client"].uid
    c = ctrl._clients["client"]
    c._held = object()
    end.unlink()
    with pytest.raises(ValueError):
        await c._remove_uninstalled()
    c._held = None
    assert uid in game.devices


async def test_reinstall_restores_same_uid(registered, tmp_path, monkeypatch, sites):
    entry = registered
    end = touch(tmp_path / "盘一/Endfield.exe")
    sites.set_games(SITE_CN, {"endfield": end})
    game = EndfieldGame.build(
        payload={"info": {"path": str(end), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    monkeypatch.setattr(control, "identify", Mock(return_value=None))
    await ctrl.refresh()
    uid = game.devices["client"].uid
    end.unlink()
    sites.set_games(SITE_CN, {})
    await ctrl.refresh()
    assert uid not in game.devices
    new = touch(tmp_path / "重装/Endfield.exe")
    sites.set_games(SITE_CN, {"endfield": new})
    await ctrl.refresh()
    assert game.info.path == new
    assert game.devices["client"].uid == uid


async def test_bili_launchers_separate_games(tmp_path, monkeypatch, sites):
    bili_ark = touch(tmp_path / "bili-ark/Launcher.exe")
    bili_end = touch(tmp_path / "bili-end/Launcher.exe")
    ark = touch(tmp_path / "bili-ark/games/ark/Arknights.exe")
    end = touch(tmp_path / "bili-end/games/end/Endfield.exe")
    monkeypatch.setattr(install, "registered_launchers", lambda: {bili_end: "Bilibili"})
    monkeypatch.setattr(install, "_protocol", lambda protocol: iter(()))
    monkeypatch.setattr(install, "verify", Mock())
    sites.put("cd5f2928d31d2a8b61a2cc1dc895e9d2", "Hypergryph", {"arknights": ark}, bili_ark)
    sites.put("d957df99efbdf610162fd47c00ceaba7", "Hypergryph", {"endfield": end}, bili_end)
    found = await control.search_installed()
    ark_game = next(g for g in found if g.info.arknights_path == ark)
    end_game = next(g for g in found if g.info.path == end)
    assert ark_game.info.channel == "Bilibili" and end_game.info.channel == "Bilibili"
    assert ark_game.info.launcher_path == bili_ark
    assert end_game.info.launcher_path == bili_end


def test_platform_manifests_only_accept_endfield(tmp_path, monkeypatch):
    monkeypatch.setattr(platforms, "_epic_data", lambda: tmp_path)
    epic = touch(tmp_path / "Epic/EpicGamesLauncher/Data/Manifests/a.item")
    root = tmp_path / "Other/Launcher"
    epic.write_text(
        json.dumps({"AppName": "endfield", "InstallLocation": str(root)}), encoding="utf8"
    )

    def launchers(name):
        return list(platforms.epic_launchers("namespace", "item", name))

    assert launchers("endfield") == [root / "Launcher.exe"]
    assert not launchers("another")
    manifest = tmp_path / "installations.jsonl"
    latest = tmp_path / "Epic library"
    entry = {
        "installationId": "game",
        "platform": "Windows",
        "complete": True,
        "namespace": "namespace",
        "itemId": "item",
        "artifactId": "endfield",
        "dir": str(latest),
    }
    rows = [
        dict(entry, dir=str(tmp_path / "old")),
        entry,
        dict(entry, installationId="removed", complete=False),
    ]
    manifest.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf8")
    assert launchers("endfield") == [latest / "Launcher.exe", root / "Launcher.exe"]
    library = tmp_path / "Custom library"
    vdf = touch(tmp_path / "steamapps/libraryfolders.vdf")
    vdf.write_text('"1" { "path" ' + json.dumps(str(library)) + " }", encoding="utf8")
    acf = touch(library / "steamapps/appmanifest_4732690.acf")
    acf.write_text('"AppState" { "appid" "4732690" "installdir" "custom name" }', encoding="utf8")
    client = touch(library / "steamapps/common/custom name/Endfield.exe")
    old = touch(tmp_path / "old/Endfield.exe")
    monkeypatch.setattr(platforms, "_steam_roots", lambda: (tmp_path,))
    monkeypatch.setattr(install, "registered_launchers", dict)
    monkeypatch.setattr(install, "verify", Mock())
    assert control._discover()[0].info.path == client
    with pytest.raises(ValueError, match="Steam"):
        install.installation(old, None, "Steam")
    assert install.installation(client, None, "Steam").client == client
    acf.write_text('"appid" "999" "installdir" "custom name"', encoding="utf8")
    assert control._discover() == []
