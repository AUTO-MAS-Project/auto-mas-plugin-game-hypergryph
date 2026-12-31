"""配置定位与设备生命周期的隔离回归。不依赖真实登录、桌面、盘符和文件签名。"""

import json
from pathlib import Path
from types import SimpleNamespace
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

SITE_CN = "33a0a6296a20400d503c59ac0fd6341e"


def touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


class Sites:
    """可变的启动器配置站点集合，模拟启动器写入的安装位置。"""

    def __init__(self):
        self.items = {}  # launcher_id -> (site, clients)

    def put(self, launcher_id, vendor, games):
        reg = "Gryphline" if vendor == "Gryphline" else "Hypergryph"
        site = locator.LauncherSite(launcher_id, vendor, reg, Path("cfg") / launcher_id)
        self.items[launcher_id] = (site, dict(games))

    def set_games(self, launcher_id, games):
        site, _ = self.items[launcher_id]
        self.items[launcher_id] = (site, dict(games))

    def iter_sites(self):
        return [site for site, _ in self.items.values()]

    def fields(self, config_dir, *, guid):
        # 在外部配置读取边界提供目录。保留字段筛选、客户端识别、归属和设备更新。
        games = self.items[config_dir.name][1]
        return {
            "fields": {
                f"game_install_path_{i:032x}": {"text": str(path.parent)}
                for i, path in enumerate(games.values())
            }
        }


@pytest.fixture
def sites(monkeypatch):
    box = Sites()
    monkeypatch.setattr(install, "iter_sites", box.iter_sites)
    monkeypatch.setattr(locator, "_reg_guid", lambda site: "0" * 36)
    monkeypatch.setattr(locator.reader, "read_and_parse", box.fields)
    return box


@pytest.fixture
def registered(tmp_path, monkeypatch, sites):
    entry = touch(tmp_path / "鹰角/Launcher.exe")
    monkeypatch.setattr(install, "registered_launchers", lambda: {entry: "CN"})
    monkeypatch.setattr(install, "verify", Mock())
    monkeypatch.setattr(control.tempfile, "tempdir", str(tmp_path))
    sites.put(SITE_CN, "Hypergryph", {})
    return entry


async def test_two_games_custom_paths_override_existing_copy_and_follow_move(
    registered, tmp_path, monkeypatch, sites
):
    entry = registered
    old = touch(entry.parent / "games/stale/Endfield.exe")
    client = touch(tmp_path / "其他磁盘/可以, 自定义/Endfield.exe")
    ark = touch(tmp_path / "Endfield备份/Arknights/Arknights.exe")
    sites.set_games(SITE_CN, {"endfield": client, "arknights": ark})
    (found,) = await control.search_installed()
    assert found.info.name == "鹰角启动器（官服）"
    assert found.info.launcher_path == entry
    assert found.info.path == client != old and found.info.arknights_path == ark
    # 旧位置已不存在，刷新时应跟随配置的新位置。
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
    game = EndfieldGame.build(payload={"info": {"launcher_path": str(entry)}})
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


async def test_unreadable_config_keeps_device_and_reports(
    registered, tmp_path, monkeypatch, sites
):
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

    monkeypatch.setattr(
        locator.reader, "read_and_parse", Mock(side_effect=OSError("locked"))
    )
    with pytest.raises(ValueError):
        await ctrl.refresh()
    assert uid in game.devices and game.info.path == end


async def test_remove_refused_while_device_in_use(
    registered, tmp_path, monkeypatch, sites
):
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
    sites.put("cd5f2928d31d2a8b61a2cc1dc895e9d2", "Hypergryph", {"arknights": ark})
    sites.put("d957df99efbdf610162fd47c00ceaba7", "Hypergryph", {"endfield": end})
    found = await control.search_installed()
    ark_game = next(g for g in found if g.info.arknights_path == ark)
    end_game = next(g for g in found if g.info.path == end)
    assert ark_game.info.channel == "Bilibili" and end_game.info.channel == "Bilibili"
    assert ark_game.info.launcher_path == bili_ark
    assert end_game.info.launcher_path == bili_end
    # 两款 B 服都在本机时，只填启动器刷新也不能尝试挂载另一款。
    for entry, index in ((bili_end, "client"), (bili_ark, "arknights")):
        game = EndfieldGame.build(
            payload={"info": {"launcher_path": str(entry), "channel": "Bilibili"}}
        )
        await game.activate()
        await control.EndfieldControl(game).refresh()
        assert [d.info.index for d in game.devices.values()] == [index]

    # 模拟将两款游戏都移出启动器安装根，两个独立协议仍能确定归属。
    monkeypatch.setattr(install, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(install, "_protocol", lambda protocol: iter([bili_ark]))
    end.unlink()
    ark.unlink()
    end = touch(tmp_path / "自定义一/Endfield.exe")
    ark = touch(tmp_path / "自定义二/Arknights.exe")
    sites.set_games("cd5f2928d31d2a8b61a2cc1dc895e9d2", {"arknights": ark})
    sites.set_games("d957df99efbdf610162fd47c00ceaba7", {"endfield": end})
    found = await control.search_installed()
    assert {
        g.info.launcher_path: (g.info.path, g.info.arknights_path) for g in found
    } == {
        bili_end: (end, None),
        bili_ark: (None, ark),
    }


async def test_platform_manifests_only_accept_endfield(tmp_path, monkeypatch):
    monkeypatch.setattr(platforms, "_epic_data", lambda: tmp_path)
    epic = touch(tmp_path / "Epic/EpicGamesLauncher/Data/Manifests/a.item")
    root = tmp_path / "Other/Launcher"
    epic.write_text(
        json.dumps({"AppName": "endfield", "InstallLocation": str(root)}),
        encoding="utf8",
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
    acf.write_text(
        '"AppState" { "appid" "4732690" "installdir" "custom name" }', encoding="utf8"
    )
    client = touch(library / "steamapps/common/custom name/Endfield.exe")
    old = touch(tmp_path / "old/Endfield.exe")
    monkeypatch.setattr(platforms, "_steam_roots", lambda: (tmp_path,))
    monkeypatch.setattr(install, "registered_launchers", dict)
    monkeypatch.setattr(install, "verify", Mock())
    assert control._discover()[0].info.path == client
    with pytest.raises(ValueError, match="Steam"):
        install.installation(old, None, "Steam")
    assert install.installation(client, None, "Steam").client == client
    # Steam 库移动可能留下旧副本，运行中的客户端退出前不能移交设备。
    game = EndfieldGame.build(payload={"info": {"channel": "Steam", "path": str(old)}})
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.ensure_devices()
    uid = game.devices["client"].uid
    monkeypatch.setattr(control, "identify", lambda p: (45, 1.0) if p == old else None)
    with pytest.raises(RuntimeError, match="仍在运行"):
        await ctrl.refresh()
    assert game.info.path == old
    monkeypatch.setattr(control, "identify", lambda p: None)
    client.write_bytes(b"broken")

    def check_signature(path, channel):
        if path == client:
            raise install.InvalidSignature("新目录的文件不可用")

    install.verify.side_effect = check_signature
    await ctrl.refresh()
    assert uid not in game.devices and old.is_file() and client.is_file()
    install.verify.side_effect = None
    client.write_bytes(b"reinstalled")
    await ctrl.refresh()
    assert (
        old.is_file() and game.info.path == client and game.devices["client"].uid == uid
    )
    acf.write_text('"appid" "999" "installdir" "custom name"', encoding="utf8")
    assert control._discover() == []
    with pytest.raises(ValueError, match="Steam"):
        await ctrl.refresh()
    assert uid in game.devices


@pytest.mark.parametrize("problem", ["both", "empty", "duplicates", "registration"])
async def test_uncertain_install_never_promotes_legacy_copy(
    registered, tmp_path, monkeypatch, sites, problem
):
    """即使只剩唯一旧版副本，也不能代替无法确认归属的安装记录。"""
    old = touch(registered.parent / "games/old/Endfield.exe")
    folder = tmp_path / "Endfield"
    end = folder / "Endfield.exe"
    if problem != "empty":
        touch(end)
    games = {"endfield": end}
    if problem == "both":
        touch(folder / "Arknights.exe")
    elif problem == "duplicates":
        games["second"] = touch(tmp_path / "Endfield2/Endfield.exe")
    elif problem == "registration":
        end = touch(registered.parent / "Endfield/Endfield.exe")
        games = {"endfield": end}
        monkeypatch.setattr(install, "registered_launchers", lambda: {registered: None})
    sites.set_games(SITE_CN, games)
    assert not await control.search_installed()
    with pytest.raises(ValueError):
        install.installation(old, registered, "CN")


@pytest.fixture
async def game_collection(monkeypatch):
    games = ConfigCollection.build(EndfieldGame)
    await games.activate()
    monkeypatch.setattr(Config, "GameConfig", games)
    return games


@pytest.mark.parametrize("missing", ["endfield", "arknights"])
async def test_unavailable_sibling_cannot_block_healthy_subscription(
    registered, tmp_path, sites, monkeypatch, game_collection, enabled_launcher, missing
):
    paths = {
        "endfield": touch(tmp_path / "一/Endfield.exe"),
        "arknights": touch(tmp_path / "二/Arknights.exe"),
    }
    sites.set_games(SITE_CN, paths)
    monkeypatch.setattr(control, "identify", lambda _: None)
    games = game_collection
    uid = games.add(EndfieldGame, payload={"info": {"launcher_path": str(registered)}})
    await games.commit()
    game = games[uid]
    ctrl = GameManager.create_control(
        config=game, control_class=control.EndfieldControl
    )
    await ctrl.refresh()
    good_index, bad_index = (
        ("client", "arknights") if missing == "arknights" else ("arknights", "client")
    )
    good, bad = game.devices[good_index].uid, game.devices[bad_index].uid
    paths[missing].unlink()
    # 配置仍有记录，原设备等待修复，正常设备必须能订阅。
    with pytest.raises(ValueError):
        await ctrl.refresh()
    assert bad in game.devices
    handle, ticket = await GameManager.subscribe(
        uid, subscriber_id=uuid4(), kind="client"
    )
    try:
        device = await handle.subscribe_device(ticket, good, "只运行完好的游戏")
        assert device.device_uid == good
    finally:
        await GameManager.unsubscribe(ticket)
    assert not game.is_locked and ctrl.device_usage(good) is None
    touch(paths[missing])
    await ctrl.refresh()
    assert game.devices[bad_index].uid == bad


async def test_unavailable_cache_does_not_remove_bound_device(
    registered, tmp_path, sites, monkeypatch
):
    client = touch(tmp_path / "移走前/Endfield.exe")
    sites.set_games(SITE_CN, {"endfield": client})
    game = EndfieldGame.build(payload={"info": {"launcher_path": str(registered)}})
    await game.activate()
    ctrl = control.EndfieldControl(game)
    monkeypatch.setattr(control, "identify", lambda _: None)
    await ctrl.refresh()
    uid = game.devices["client"].uid
    client.unlink()
    sites.items.clear()
    touch(registered.parent / "games/stale/Endfield.exe")
    with pytest.raises(ValueError):
        await ctrl.refresh()
    assert game.devices["client"].uid == uid and game.info.path == client


@pytest.mark.parametrize("channel", ["TapTap", "Epic"])
def test_platform_must_confirm_launcher_and_client(
    registered, tmp_path, sites, monkeypatch, channel
):
    client = touch(registered.parent / "games/Endfield/Endfield.exe")
    sites.set_games(SITE_CN, {"endfield": client})
    with pytest.raises(ValueError, match="渠道"):
        install.installation(client, registered, channel)
    with pytest.raises(ValueError, match="渠道"):
        install.check_launcher(registered, channel)
    platform = touch(tmp_path / "平台/Launcher.exe")
    exe = touch(platform.parent / "games/专用/Endfield.exe")
    entries = {registered: "CN", platform: channel}
    monkeypatch.setattr(install, "registered_launchers", lambda: entries)
    sites.put("a" * 32, "Hypergryph", {"endfield": exe})
    assert install.installation(exe, platform, channel).client == exe
    with pytest.raises(ValueError):
        install.installation(client, platform, channel)
    other = touch(tmp_path / "旧版/Endfield.exe")
    with pytest.raises(ValueError, match=channel):
        install.installation(other, platform, channel)


def test_offline_volume_or_missing_metadata_never_adopts_residual(
    registered, tmp_path, sites, monkeypatch
):
    original = tmp_path / "原盘/Endfield.exe"
    touch(registered.parent / "games/stale/Endfield.exe")
    with pytest.raises(ValueError, match="未确认"):
        install.current_client(original, registered, "CN")
    moved = touch(tmp_path / "迁移目标/Endfield.exe")
    sites.set_games(SITE_CN, {"endfield": moved})
    with pytest.raises(ValueError, match="原游戏的启动器"):
        install.current_client(original, None, "CN")
    is_dir = Path.is_dir
    monkeypatch.setattr(
        Path, "is_dir", lambda p: False if p == Path(original.anchor) else is_dir(p)
    )
    assert install.current_client(original, registered, "CN").client == moved
    sites.set_games(SITE_CN, {})
    with pytest.raises(ValueError, match="磁盘不可用"):
        install.current_client(original, registered, "CN")


@pytest.mark.parametrize("channel", ["TapTap", "Epic"])
async def test_platform_binding_follows_only_its_own_site(
    tmp_path, sites, monkeypatch, game_collection, enabled_launcher, channel
):
    launcher = touch(tmp_path / "平台/Launcher.exe")
    local = touch(launcher.parent / "games/一/Endfield.exe")
    remote = touch(tmp_path / "外置/二/Endfield.exe")
    entries = {}
    if channel == "TapTap":
        (launcher.parent / ".taptap").mkdir()
    else:
        entries[launcher] = "Epic"
    monkeypatch.setattr(install, "registered_launchers", lambda: entries)
    monkeypatch.setattr(install, "verify", Mock())
    monkeypatch.setattr(control, "identify", lambda _: None)
    monkeypatch.setattr(control.tempfile, "tempdir", str(tmp_path))
    site = "f" * 32
    sites.put(site, "Hypergryph", {"endfield": local})
    (found,) = await control.search_installed()
    assert found.info.config_id == site and found.info.channel == channel
    uid = game_collection.add(
        EndfieldGame, payload=found.model_dump(context={"audience": "persist"})
    )
    await game_collection.commit()
    game = game_collection[uid]
    ctrl = GameManager.create_control(
        config=game, control_class=control.EndfieldControl
    )
    await ctrl.refresh()
    device_uid = game.devices["client"].uid
    sites.set_games(site, {"endfield": remote})
    # 首次搜索不能猜，已绑定设备仍能沿用该平台确认过的配置。
    assert list(install.discover_installations()) == []
    await ctrl.refresh()
    assert game.info.path == remote and game.devices["client"].uid == device_uid
    await game.check_installation()
    with pytest.raises(ValueError):
        install.installation(remote, launcher, channel, "a" * 32)
    entries[launcher] = "CN"
    with pytest.raises(ValueError):
        await ctrl.refresh()
    assert game.info.path == remote and device_uid in game.devices


async def test_external_folder_ambiguous_launchers_do_not_fall_back(
    registered, tmp_path, sites, monkeypatch
):
    entry = touch(tmp_path / "第二个启动器/Launcher.exe")
    monkeypatch.setattr(
        install, "registered_launchers", lambda: {registered: "CN", entry: "CN"}
    )
    old = touch(registered.parent / "games/stale/Endfield.exe")
    current = touch(tmp_path / "外置/Endfield.exe")
    sites.set_games(SITE_CN, {"endfield": current})
    assert not await control.search_installed()
    with pytest.raises(ValueError):
        install.current_client(old, registered, "CN", SITE_CN)


async def test_invalid_signature_skips_one_client_only(
    registered, tmp_path, sites, monkeypatch
):
    end = touch(tmp_path / "一/Endfield.exe")
    ark = touch(tmp_path / "二/Arknights.exe")
    sites.set_games(SITE_CN, {"endfield": end, "arknights": ark})

    def verify(path, channel):
        if path == ark:
            raise install.InvalidSignature("签名不符")

    monkeypatch.setattr(install, "verify", verify)
    (game,) = await control.search_installed()
    assert game.info.path == end and game.info.arknights_path is None
    monkeypatch.setattr(control, "identify", lambda _: None)
    game = EndfieldGame.build(payload={"info": {"launcher_path": str(registered)}})
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.refresh()
    assert "client" in game.devices and "arknights" not in game.devices


@pytest.fixture
def two_clients(registered, tmp_path, sites):
    end = touch(tmp_path / "盘一/Endfield.exe")
    ark = touch(tmp_path / "盘二/Arknights.exe")
    sites.set_games(SITE_CN, {"endfield": end, "arknights": ark})
    return registered, end, ark


async def test_clear_both_paths_and_resolve_by_launcher_without_rebinding(
    two_clients, game_collection, enabled_launcher, monkeypatch
):
    entry, end, ark = two_clients
    monkeypatch.setattr(control, "identify", lambda _: None)
    games = game_collection
    empty = {"path": None, "arknights_path": None}
    uid = games.add(
        EndfieldGame, payload={"info": {"launcher_path": str(entry), **empty}}
    )
    await games.commit()
    game = games[uid]
    ctrl = GameManager.create_control(
        config=game, control_class=control.EndfieldControl
    )
    await ctrl.refresh()
    client, other = game.devices["client"].uid, game.devices["arknights"].uid
    assert game.info.path == end and game.info.arknights_path == ark

    await GameManager.update(uid, {"info": empty})
    assert game.info.path is None and game.info.arknights_path is None
    drive = AsyncMock(return_value=("ready", Mock()))
    monkeypatch.setattr(launcher, "drive", drive)
    await game.devices["arknights"].update_game()
    assert drive.await_args.args[0].client == game.info.arknights_path == ark
    assert game.info.path is None
    _, ticket = await GameManager.subscribe(uid, subscriber_id=uuid4())
    try:
        assert game.info.path == end
        await ctrl.subscribe_device(ticket, client, "终末地")
    finally:
        await GameManager.unsubscribe(ticket)
    await GameManager.update(uid, {"info": {"path": "", "arknights_path": ""}})
    assert game.info.path is None and game.info.arknights_path is None
    await ctrl.refresh()
    assert game.info.path == end and game.info.arknights_path == ark
    assert (
        game.devices["client"].uid == client and game.devices["arknights"].uid == other
    )


async def test_clear_before_refresh_preserves_uninstall_evidence_across_restart(
    two_clients, tmp_path, monkeypatch, sites, enabled_launcher
):
    entry, end, ark = two_clients
    monkeypatch.setattr(control, "identify", lambda _: None)
    # 插件的启停都应作用在同一个原始集合上，测试内临时换入重载前后的根。
    with monkeypatch.context() as roots:
        file = tmp_path / "games.yaml"
        games = ConfigCollection.build([EndfieldGame], file=file)
        roots.setattr(Config, "GameConfig", games)
        await games.activate()
        uid = games.add(EndfieldGame, payload={"info": {"launcher_path": str(entry)}})
        await games.commit()
        game = games[uid]
        ctrl = GameManager.create_control(
            config=game, control_class=control.EndfieldControl
        )
        await ctrl.refresh()
        client, other = game.devices["client"].uid, game.devices["arknights"].uid
        ark.unlink()
        sites.set_games(SITE_CN, {"endfield": end})
        await GameManager.update(uid, {"info": {"path": None, "arknights_path": None}})
        await config_manager.flush()
        config_manager.unregister_root(games)

        restored = ConfigCollection.build([EndfieldGame], file=file)
        roots.setattr(Config, "GameConfig", restored)
        try:
            await restored.activate()
            game = restored[uid]
            assert not game.info.path and not game.info.arknights_path
            assert game.devices[other].info.previous_path == ark
            await control.EndfieldControl(game).refresh()
            assert other not in game.devices and game.devices["client"].uid == client
            assert (
                game.info.path == end
                and game.devices[client].info.previous_path is None
            )
        finally:
            config_manager.unregister_root(restored)


async def test_both_paths_blank_first_device_failure_does_not_hide_second(
    two_clients, monkeypatch
):
    entry, end, ark = two_clients

    def identify(path):
        if path == end:
            raise RuntimeError("另一渠道正在运行")

    monkeypatch.setattr(control, "identify", identify)
    game = EndfieldGame.build(payload={"info": {"launcher_path": str(entry)}})
    await game.activate()
    with pytest.raises(RuntimeError, match="另一渠道"):
        await control.EndfieldControl(game).refresh()
    assert game.info.arknights_path == ark and "arknights" in game.devices


async def test_legacy_client_refresh_discovers_sibling_or_removes_uninstalled(
    registered, tmp_path, monkeypatch, sites
):
    entry = registered
    end = touch(entry.parent / "games/original/Endfield.exe")
    ark = touch(tmp_path / "外置/Arknights.exe")
    sites.set_games(SITE_CN, {"endfield": end, "arknights": ark})
    monkeypatch.setattr(control, "identify", lambda _: None)
    for removed in (False, True):
        game = EndfieldGame.build(payload={"info": {"path": str(end)}})
        await game.activate()
        ctrl = control.EndfieldControl(game)
        await ctrl.ensure_devices()
        uid = game.devices["client"].uid
        if removed:
            end.unlink()
            sites.set_games(SITE_CN, {"arknights": ark})
        await ctrl.refresh()
        if removed:
            assert uid not in game.devices
        else:
            assert game.devices["client"].uid == uid
        assert game.info.launcher_path == entry
        assert game.info.arknights_path == ark and "arknights" in game.devices


async def test_shared_launcher_cannot_reassign_another_installation_before_snapshot(
    registered, tmp_path, monkeypatch, sites
):
    from app.config import ConfigAggregateError

    entry = registered
    sites.items.clear()
    old = touch(tmp_path / "旧目录/Endfield.exe")
    other = touch(tmp_path / "另一套/Endfield.exe")
    ark = touch(entry.parent / "方舟/Arknights.exe")
    second = touch(tmp_path / "另一个启动器/Launcher.exe")
    monkeypatch.setattr(
        install, "registered_launchers", lambda: {entry: "CN", second: "CN"}
    )
    monkeypatch.setattr(control, "identify", lambda _: None)
    games = ConfigCollection.build([EndfieldGame])
    monkeypatch.setattr(Config, "GameConfig", games)
    await games.activate()
    games.connect(check_added_game, phase="runtime", kind="add")
    uid = games.add(
        EndfieldGame,
        payload={
            "info": {
                "launcher_path": str(entry),
                "path": str(old),
                "arknights_path": str(ark),
            }
        },
    )
    await games.commit()
    game = games[uid]
    ctrl = GameManager.create_control(
        config=game, control_class=control.EndfieldControl
    )
    await ctrl.refresh()
    games.add(
        EndfieldGame,
        payload={"info": {"launcher_path": str(second), "arknights_path": str(ark)}},
    )
    with pytest.raises(ConfigAggregateError, match="明日方舟客户端已由"):
        await games.commit()
    games.add(
        EndfieldGame,
        payload={"info": {"launcher_path": str(second), "path": str(other)}},
    )
    await games.commit()
    old.unlink()
    sites.put(SITE_CN, "Hypergryph", {"endfield": other, "arknights": ark})
    with pytest.raises(ValueError, match="其他游戏实例"):
        await GameManager.reserve_remote_client(
            uid, game.devices["client"].uid, subscriber_id=uuid4(), usage="桌面分身"
        )
    assert not game.is_locked and game.info.path == old


async def test_arknights_never_uses_endfield_settings_or_launch(
    registered, tmp_path, monkeypatch, sites
):
    entry = registered
    ark = touch(tmp_path / "custom/Arknights.exe")
    sites.set_games(SITE_CN, {"arknights": ark})
    state = display.Display(ark)
    touch(state.record)
    state.apply({"resolution": (1280, 720)})
    state.restore()
    assert state.record.is_file() and not state.pending
    game = EndfieldGame.build(
        payload={"info": {"arknights_path": str(ark), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.ensure_devices()
    monkeypatch.setattr(
        control,
        "iter_scoped_process_info",
        lambda *a, **k: [(None, {"name": "Endfield.exe"})],
    )
    assert control.identify(ark) is None
    drive = AsyncMock(side_effect=RuntimeError("确认走明日方舟启动器"))
    monkeypatch.setattr(launcher, "drive", drive)
    with pytest.raises(RuntimeError, match="确认走明日方舟启动器"):
        await ctrl.open(game.devices["arknights"].uid, ticket=TRIGGER_TICKET)
    assert drive.await_args.args[0].client == ark


async def test_offline_other_channel_does_not_claim_region_backup(
    registered, tmp_path, monkeypatch
):
    entry = registered
    cn = touch(entry.parent / "games/a/Endfield.exe")
    bili = touch(tmp_path / "bili/Launcher.exe")
    other = touch(bili.parent / "games/b/Endfield.exe")
    monkeypatch.setattr(
        install, "registered_launchers", lambda: {entry: "CN", bili: "Bilibili"}
    )
    monkeypatch.setattr(control, "identify", lambda path: None)
    owner = display.Display(cn)
    touch(owner.record).write_text(
        json.dumps({"path": str(cn), "changes": []}), encoding="utf8"
    )
    game = EndfieldGame.build(
        payload={
            "info": {
                "channel": "Bilibili",
                "path": str(other),
                "launcher_path": str(bili),
            }
        }
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.refresh()
    assert not ctrl.recovery_pending and owner.pending
    try:
        with pytest.raises(RuntimeError, match="另一套"):
            ctrl._clients["client"]._display.apply({"auto_hdr": "Enable"})
    finally:
        await ctrl.close_resources()
    assert owner.pending
    try:
        owner.restore()
    finally:
        owner.release()
    assert not owner.pending


async def test_cleared_path_cannot_be_restored_from_residual_file(
    two_clients, sites, monkeypatch, game_collection, enabled_launcher
):
    entry, end, ark = two_clients
    monkeypatch.setattr(control, "identify", lambda _: None)
    uid = game_collection.add(
        EndfieldGame, payload={"info": {"launcher_path": str(entry)}}
    )
    await game_collection.commit()
    game = game_collection[uid]
    ctrl = GameManager.create_control(
        config=game, control_class=control.EndfieldControl
    )
    await ctrl.refresh()
    await GameManager.update(uid, {"info": {"path": None}})
    assert game.devices["client"].info.previous_path == end
    sites.set_games(SITE_CN, {"arknights": ark})
    drive = AsyncMock(return_value=("ready", Mock()))
    monkeypatch.setattr(launcher, "drive", drive)
    with pytest.raises(ValueError, match="未确认"):
        await game.devices["client"].update_game()
    drive.assert_not_awaited()
    assert game.info.path is None and end.is_file()
