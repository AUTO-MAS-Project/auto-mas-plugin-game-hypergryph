"""只回放安装元数据，不依赖实际登录、桌面、盘符和文件签名。"""

import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from app.config import ConfigCollection
from auto_mas_core import TRIGGER_TICKET, Config, config_manager
from auto_mas_core.host.core import GameManager

from hypergryph_launcher import control, display, launcher, platforms
from hypergryph_launcher import installation as install
from hypergryph_launcher.plugin import check_added_game
from hypergryph_launcher.schema import EndfieldGame

END = "24dab91fe61d1e55938b25b74963cbc5"
ARK = "b77c220c33d1428bb253d87d88440297"


def touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


def record(body, thread=101):
    return f"[12-28 01:02:03.004] [info] [thread {thread}] {body}\n"


def project(game, uid):
    return record(
        f"csc PrintConfig item:strProjectName: {game}, strRegion: cn, strGameUUID: {uid}, strShopUrl:"
    )


def location(uid, path):
    return record(
        f"cgvm OnGameInstallPathChanged strGameUUId:{uid}, strGameInstallPath:{path}"
    )


def profile(tmp, entry, code, index=1, vendor="Hypergryph"):
    logs = tmp / "AppData/LocalLow" / vendor / f"{index:032x}" / "logs"
    logs.mkdir(parents=True)
    games = entry.parent / "1.7.4/Games.exe"
    (logs / "launcher.log").write_text(
        record(f"cca. config: app_code: {code}, channel:1, sub_channel:1")
        + record(
            f"cha. leave Startup strHgExeFullName:{games}, strCmd: --reason=0 , bRet:true"
        ),
        encoding="utf8",
    )
    return logs / "games.log"


@pytest.fixture
def registered(tmp_path, monkeypatch):
    entry = touch(tmp_path / "鹰角/Launcher.exe")
    monkeypatch.setattr(install, "registered_launchers", lambda: {entry: "CN"})
    monkeypatch.setattr(install, "verify", Mock())
    monkeypatch.setattr(control.tempfile, "tempdir", str(tmp_path))
    return entry, profile(tmp_path, entry, "abYeZZ16BPluCFyT")


async def test_two_games_custom_paths_override_existing_copy_and_follow_move(
    registered, tmp_path, monkeypatch
):
    entry, log = registered
    old = touch(entry.parent / "games/stale/Endfield.exe")
    client = touch(tmp_path / "其他磁盘/可以, 自定义/Endfield.exe")
    ark = touch(tmp_path / "任意目录/Arknights.exe")
    log.with_name("games.1.log").write_text(
        project("endfield", END)
        + project("arknights", ARK)
        + location(END, old.parent)
        + location(ARK, ark.parent),
        encoding="utf8",
    )
    log.write_text(location(END, client.parent), encoding="utf8")
    (found,) = await control.search_installed()
    assert found.info.name == "鹰角启动器（官服）"
    assert found.info.launcher_path == entry
    assert found.info.path == client and found.info.arknights_path == ark
    assert install.resolve_installation(str(entry)) == str(client)
    assert install.resolve_installation(str(ark)) is None
    assert install.installation(ark, entry, "CN").client == ark
    with pytest.raises(ValueError, match="安装目录"):
        install.installation(old, entry, "CN")
    # 移动后重启宿主，保留原游戏和渠道，客户端文件本身已不在保存路径。
    client.unlink()
    moved = touch(tmp_path / "第三个目录/Endfield.exe")
    with log.open("a", encoding="utf8") as out:
        out.write(
            record(
                f"cg OnGamePathSettingDlg_GamePathChanged, m_strUUID:{END}, strOldGamePath:{client.parent}, strNewGamePath:{moved.parent}"
            )
        )
    game = EndfieldGame.build(
        payload={"info": {"path": str(client), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    monkeypatch.setattr(control, "identify", Mock(return_value=None))
    await ctrl.refresh()
    assert game.info.path == moved
    control.identify.assert_any_call(moved)
    assert game.devices["client"].info.name == "明日方舟：终末地"
    assert game.devices["arknights"].info.name == "明日方舟"
    assert game.info.arknights_path == ark
    uid = game.devices["client"].uid
    await ctrl._on_device_subscribed(uid, {})
    try:
        with log.open("a", encoding="utf8") as out:
            out.write(location(END, old.parent))
        await ctrl.refresh()
        assert game.info.path == moved
    finally:
        await ctrl._on_device_unsubscribed(uid)
    # 原文件仍在时不重定位。启动前的安装归属校验仍拒绝已知错配。
    await ctrl.refresh()
    assert game.info.path == moved
    with pytest.raises(ValueError, match="安装目录"):
        install.installation(moved, entry, "CN")


async def test_legacy_client_refresh_discovers_sibling_or_removes_uninstalled(
    registered, tmp_path, monkeypatch
):
    entry, log = registered
    end = touch(entry.parent / "games/original/Endfield.exe")
    ark = touch(tmp_path / "外置/Arknights.exe")
    history = (
        project("endfield", END)
        + location(END, end.parent)
        + project("arknights", ARK)
        + location(ARK, ark.parent)
    )
    log.write_text(history, encoding="utf8")
    monkeypatch.setattr(control, "identify", lambda _: None)
    for removed in (False, True):
        game = EndfieldGame.build(payload={"info": {"path": str(end)}})
        await game.activate()
        ctrl = control.EndfieldControl(game)
        await ctrl.ensure_devices()
        uid = game.devices["client"].uid
        if removed:
            end.unlink()
            log.write_text(
                history
                + record(
                    f"clgu leave UninstallGame strGameInstallPath:{end.parent}, strLauncherTempDir:temp, bCancelUninstall:false"
                ),
                encoding="utf8",
            )
        await ctrl.refresh()
        if removed:
            assert uid not in game.devices
        else:
            assert game.devices["client"].uid == uid
        assert game.info.launcher_path == entry
        assert game.info.arknights_path == ark and "arknights" in game.devices


async def test_one_launcher_tracks_devices_independently(
    registered, tmp_path, monkeypatch
):
    """从只选启动器到两款游戏共存，再卸载其中一款，终末地订阅始终可用。"""
    entry, log = registered
    end = touch(tmp_path / "盘一/Endfield.exe")
    ark = touch(tmp_path / "盘二/Arknights.exe")
    history = project("endfield", END) + location(END, end.parent)
    log.write_text(history, encoding="utf8")
    games = ConfigCollection.build([EndfieldGame], file=tmp_path / "games.yaml")
    monkeypatch.setattr(Config, "GameConfig", games)
    await games.activate()
    games.connect(check_added_game, phase="runtime", kind="add")
    uid = games.add(EndfieldGame, payload={"info": {"launcher_path": str(entry)}})
    await games.commit()
    game = games[uid]
    ctrl = GameManager.create_control(
        config=game, control_class=control.EndfieldControl
    )
    monkeypatch.setattr(control, "identify", lambda p: (45, 1.0) if p == end else None)
    for form in (EndfieldGame(), game):
        fields = {h["field"]: h for h in form._get_ui_hints()["info"]}
        assert (
            fields["path"]["format"] == fields["arknights_path"]["format"] == "optional"
        )
    await ctrl.refresh()
    device = game.devices["client"].uid
    history += project("arknights", ARK) + location(ARK, ark.parent)
    log.write_text(history, encoding="utf8")
    assert await control.search_installed() == []
    await ctrl.refresh()
    other = game.devices["arknights"].uid
    assert other != device and len(game.devices) == 2
    assert game.devices[device].info.status == control.DeviceStatus.ONLINE
    assert game.devices[other].info.status == control.DeviceStatus.OFFLINE
    drive = AsyncMock(return_value=("ready", Mock()))
    monkeypatch.setattr(launcher, "drive", drive)
    await game.devices["arknights"].update_game()
    assert drive.await_args.args[0].client == ark and drive.await_args.args[1] is True
    assert ctrl.maintenance_snapshot["update"]["device"] == "arknights"

    _, ticket = await GameManager.subscribe(uid, subscriber_id=uuid4())
    try:
        handle = await ctrl.subscribe_device(ticket, device, "终末地")
        second = await ctrl.subscribe_device(ticket, other, "明日方舟")
        drive.side_effect = RuntimeError("确认走明日方舟启动器")
        with pytest.raises(RuntimeError, match="确认走明日方舟启动器"):
            await second.open()
        await second.release()
        assert ctrl.device_usage(device) == "终末地"
        assert ctrl.device_usage(other) is None
        with pytest.raises(control.DeviceSubscribeError):
            control.acquire(end)
        await handle.release()
    finally:
        await GameManager.unsubscribe(ticket)

    ark.unlink()
    log.write_text(
        history
        + record(
            f"clgu leave UninstallGame strGameInstallPath:{ark.parent}, strLauncherTempDir:temp, bCancelUninstall:false"
        ),
        encoding="utf8",
    )
    await ctrl.refresh()
    assert other not in game.devices and game.devices["client"].uid == device
    _, ticket = await GameManager.subscribe(uid, subscriber_id=uuid4())
    try:
        await ctrl.subscribe_device(ticket, device, "仍可托管")
    finally:
        await GameManager.unsubscribe(ticket)


@pytest.fixture
def two_clients(registered, tmp_path):
    entry, log = registered
    end = touch(tmp_path / "盘一/Endfield.exe")
    ark = touch(tmp_path / "盘二/Arknights.exe")
    log.write_text(
        project("endfield", END)
        + location(END, end.parent)
        + project("arknights", ARK)
        + location(ARK, ark.parent),
        encoding="utf8",
    )
    return entry, log, end, ark


async def test_clear_both_paths_and_resolve_by_launcher_without_rebinding(
    two_clients, tmp_path, monkeypatch
):
    entry, _, end, ark = two_clients
    monkeypatch.setattr(control, "identify", lambda _: None)
    games = ConfigCollection.build([EndfieldGame], file=tmp_path / "games.yaml")
    monkeypatch.setattr(Config, "GameConfig", games)
    await games.activate()
    games.connect(check_added_game, phase="runtime", kind="add")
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
    two_clients, tmp_path, monkeypatch
):
    entry, log, end, ark = two_clients
    monkeypatch.setattr(control, "identify", lambda _: None)
    file = tmp_path / "games.yaml"
    games = ConfigCollection.build([EndfieldGame], file=file)
    monkeypatch.setattr(Config, "GameConfig", games)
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
    log.write_text(
        log.read_text(encoding="utf8")
        + record(
            f"clgu leave UninstallGame strGameInstallPath:{ark.parent}, strLauncherTempDir:temp, bCancelUninstall:false"
        ),
        encoding="utf8",
    )
    await GameManager.update(uid, {"info": {"path": None, "arknights_path": None}})
    await config_manager.flush()
    config_manager.unregister_root(games)

    restored = ConfigCollection.build([EndfieldGame], file=file)
    monkeypatch.setattr(Config, "GameConfig", restored)
    try:
        await restored.activate()
        game = restored[uid]
        assert not game.info.path and not game.info.arknights_path
        assert game.devices[other].info.previous_path == ark
        await control.EndfieldControl(game).refresh()
        assert other not in game.devices and game.devices["client"].uid == client
        assert game.info.path == end and game.devices[client].info.previous_path is None
    finally:
        config_manager.unregister_root(restored)


async def test_refresh_preserves_referenced_device_and_surfaces_rejection(
    two_clients, monkeypatch
):
    from app.config import ConfigAggregateError
    from app.config.errors import ReportableError

    entry, log, end, ark = two_clients
    monkeypatch.setattr(control, "identify", lambda _: None)
    game = EndfieldGame.build(payload={"info": {"launcher_path": str(entry)}})
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.refresh()
    original = game.devices["arknights"]
    end.unlink()
    ark.unlink()
    with log.open("a", encoding="utf8") as stream:
        stream.write(
            record(
                f"clgu leave UninstallGame strGameInstallPath:{ark.parent}, strLauncherTempDir:temp, bCancelUninstall:false"
            )
        )

    async def reject(sender, event):
        if event.uid == original.uid:
            raise ReportableError("设备仍被托管引用，请先解除绑定")

    game.devices.connect(reject, kind="remove")
    try:
        with pytest.raises(ConfigAggregateError, match="设备仍被托管引用"):
            await ctrl.refresh()
        assert game.devices["arknights"] is original
        assert "client" in game.devices
    finally:
        game.devices.disconnect(reject, kind="remove")
    end.touch()
    await ctrl.refresh()
    assert "arknights" not in game.devices and "client" in game.devices


async def test_both_paths_blank_first_device_failure_does_not_hide_second(
    two_clients, monkeypatch
):
    entry, _, end, ark = two_clients

    def identify(path):
        if path == end:
            raise RuntimeError("另一渠道正在运行")

    monkeypatch.setattr(control, "identify", identify)
    game = EndfieldGame.build(payload={"info": {"launcher_path": str(entry)}})
    await game.activate()
    with pytest.raises(RuntimeError, match="另一渠道"):
        await control.EndfieldControl(game).refresh()
    assert game.info.arknights_path == ark and "arknights" in game.devices


async def test_shared_launcher_cannot_reassign_another_installation_before_snapshot(
    registered, tmp_path, monkeypatch
):
    from app.config import ConfigAggregateError

    entry, log = registered
    old = touch(tmp_path / "旧目录/Endfield.exe")
    other = touch(tmp_path / "另一套/Endfield.exe")
    ark = touch(tmp_path / "方舟/Arknights.exe")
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
    log.write_text(
        project("endfield", END) + location(END, other.parent), encoding="utf8"
    )
    with pytest.raises(ValueError, match="其他游戏实例"):
        await GameManager.reserve_remote_client(
            uid, game.devices["client"].uid, subscriber_id=uuid4(), usage="桌面分身"
        )
    assert not game.is_locked and game.info.path == old


def test_game_config_pairs_threads_and_ignores_non_games(registered, tmp_path):
    entry, log = registered
    ark = touch(tmp_path / "异地/Arknights.exe")
    other = touch(tmp_path / "无关/Arknights.exe")
    log.write_text(
        record(f"clgu enter ReadGameConfig strGameInstallPath:{ark.parent}", 30)
        + record(f"clgu enter ReadGameConfig strGameInstallPath:{other.parent}", 31)
        + record(
            f"clgu leave ReadGameConfig bParseUninstallInfo:false, strGameVer:79.0, strEntry:Arknights.exe, strRegion:cn, strGameUUID:{ARK}, strUninstallPath:",
            30,
        )
        + record(
            f"clgu leave ReadGameConfig bParseUninstallInfo:false, strEntry:POPUCOM.exe, strRegion:cn, strGameUUID:{END}, strUninstallPath:",
            31,
        )
        + record(
            f"clgu leave ReadGameConfig bParseUninstallInfo:false, strEntry:Arknights.exe, strRegion:cn, strGameUUID:{ARK}, strUninstallPath:",
            31,
        ),
        encoding="utf8",
    )
    assert list(install.discover_installations()) == [
        install.Installation(ark, entry, "CN")
    ]
    assert install.installation(ark).launcher == entry


@pytest.mark.parametrize(
    "bad", ["", "relative", r"\\server\share", r"\\?\C:\device", "missing"]
)
def test_invalid_or_cleared_location_never_selects_residual(registered, bad):
    entry, log = registered
    old = touch(entry.parent / "games/old/Endfield.exe")
    log.write_text(
        project("endfield", END)
        + location(END, old.parent)
        + location(END, old.parent / "missing" if bad == "missing" else bad),
        encoding="utf8",
    )
    assert list(install.discover_installations()) == []
    with pytest.raises(ValueError):
        install.installation(old, entry, "CN")


@pytest.mark.parametrize("action", ["refresh", "update", "subscribe"])
async def test_missing_client_repaired_in_place_and_persisted(
    registered, tmp_path, monkeypatch, action
):
    entry, log = registered
    old = touch(tmp_path / "旧位置/Endfield.exe")
    new = touch(tmp_path / "自定义目录/Endfield.exe")
    log.write_text(
        project("endfield", END) + location(END, old.parent), encoding="utf8"
    )
    config_file = tmp_path / "games.yaml"
    games = ConfigCollection.build([EndfieldGame], file=config_file)
    monkeypatch.setattr(Config, "GameConfig", games)
    await games.activate()
    uid = games.add(
        EndfieldGame, payload={"info": {"path": str(old), "launcher_path": str(entry)}}
    )
    await games.commit()
    game = games[uid]
    ctrl = GameManager.create_control(
        config=game, control_class=control.EndfieldControl
    )
    monkeypatch.setattr(control, "identify", Mock(return_value=None))
    await ctrl.refresh()
    device = game.devices["client"].uid
    old.unlink()
    with log.open("a", encoding="utf8") as out:
        out.write(location(END, new.parent))
    try:
        if action == "refresh":
            await ctrl.refresh()
        elif action == "update":
            drive = AsyncMock(return_value=("ready", Mock()))
            monkeypatch.setattr(launcher, "drive", drive)
            await ctrl.update_game(device, ticket=TRIGGER_TICKET)
            assert drive.await_args.args[0].client == new
        else:
            reserved, ticket = await GameManager.reserve_remote_client(
                uid, device, subscriber_id=uuid4(), usage="test"
            )
            try:
                assert reserved.info.path == new and reserved.is_locked
            finally:
                await GameManager.unsubscribe(ticket)
        assert game.info.path == new and game.devices["client"].uid == device
        await config_manager.flush()
    finally:
        config_manager.unregister_root(games)
    restored = ConfigCollection.build([EndfieldGame], file=config_file)
    try:
        await restored.activate()
        assert restored[uid].info.path == new
        assert restored[uid].devices["client"].uid == device
    finally:
        config_manager.unregister_root(restored)


@pytest.mark.parametrize("manual_add", [True, False])
async def test_external_path_only_binds_launcher_before_move(
    registered, tmp_path, monkeypatch, manual_add
):
    entry, log = registered
    client = touch(tmp_path / "原位置/Endfield.exe")
    new = touch(tmp_path / "改目录/Endfield.exe")
    log.write_text(
        project("endfield", END) + location(END, client.parent), encoding="utf8"
    )
    games = ConfigCollection.build([EndfieldGame])
    monkeypatch.setattr(Config, "GameConfig", games)
    await games.activate()
    if manual_add:
        games.connect(check_added_game, phase="runtime", kind="add")
    uid = games.add(EndfieldGame, payload={"info": {"path": str(client)}})
    await games.commit()
    game = games[uid]
    if manual_add:
        assert game.info.launcher_path == entry
    ctrl = control.EndfieldControl(game)
    monkeypatch.setattr(control, "identify", lambda path: None)
    await ctrl.refresh()
    assert game.info.launcher_path == entry
    client.unlink()
    another = touch(tmp_path / "other/Launcher.exe")
    different = touch(tmp_path / "另一套游戏/Endfield.exe")
    other_log = profile(tmp_path, another, "abYeZZ16BPluCFyT", 2)
    other_log.write_text(
        project("endfield", END) + location(END, different.parent), encoding="utf8"
    )
    monkeypatch.setattr(
        install, "registered_launchers", lambda: {entry: "CN", another: "CN"}
    )
    with log.open("a", encoding="utf8") as out:
        out.write(location(END, new.parent))
    await ctrl.refresh()
    assert game.info.path == new and game.info.launcher_path == entry


async def test_refresh_removes_only_confirmed_uninstall_and_can_rediscover(
    registered, tmp_path, monkeypatch
):
    entry, log = registered
    client = touch(tmp_path / "自定义目录/Arknights.exe")
    history = project("arknights", ARK) + location(ARK, client.parent)
    log.write_text(history, encoding="utf8")
    game = EndfieldGame.build(
        payload={"info": {"arknights_path": str(client), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    monkeypatch.setattr(control, "identify", Mock(return_value=None))
    await ctrl.refresh()
    uid = game.devices["arknights"].uid
    client.unlink()
    for update in [
        location(ARK, "relative"),
        location(ARK, ""),
        record(
            f"clgu leave UninstallGame strGameInstallPath:{client.parent}, strLauncherTempDir:temp, bCancelUninstall:true"
        ),
    ]:
        log.write_text(history + update, encoding="utf8")
        with pytest.raises(ValueError):
            await ctrl.refresh()
        assert game.devices["arknights"].uid == uid
    log.write_text(
        history
        + record(
            f"clgu leave UninstallGame strGameInstallPath:{client.parent}, strLauncherTempDir:temp, bCancelUninstall:false"
        ),
        encoding="utf8",
    )
    await ctrl.refresh()
    await ctrl.refresh()
    assert "arknights" not in game.devices and game.info.arknights_path == client
    new = touch(tmp_path / "重新安装/Arknights.exe")
    # 卸载后重装不一定再发位置变化通知，后续成功读取的配置必须能撤销删除判定。
    with log.open("a", encoding="utf8") as out:
        out.write(record(f"clgu enter ReadGameConfig strGameInstallPath:{new.parent}"))
        out.write(
            record(
                f"clgu leave ReadGameConfig bParseUninstallInfo:false, strEntry:Arknights.exe, strRegion:cn, strGameUUID:{ARK}, strUninstallPath:"
            )
        )
    await ctrl.refresh()
    assert game.info.arknights_path == new
    assert game.devices["arknights"].uid == uid

    # 相同游戏在原目录卸载的历史，不能删除新目录暂时缺文件的设备。
    new.unlink()
    log.write_text(
        history
        + record(
            f"clgu leave UninstallGame strGameInstallPath:{client.parent}, strLauncherTempDir:temp, bCancelUninstall:false"
        ),
        encoding="utf8",
    )
    with pytest.raises(ValueError):
        await ctrl.refresh()
    assert game.info.arknights_path == new and game.devices["arknights"].uid == uid


def test_offline_volume_or_missing_metadata_never_adopts_residual(
    registered, tmp_path, monkeypatch
):
    entry, log = registered
    original = tmp_path / "新盘/Endfield.exe"
    stale = touch(entry.parent / "games/stale/Endfield.exe")
    with pytest.raises(ValueError, match="未确认"):
        install.current_client(original, entry, "CN")
    log.write_text(
        project("endfield", END) + location(END, stale.parent), encoding="utf8"
    )
    # 外置目录消失且旧档从未绑定启动器，不能交给本机现存的另一套官服。
    with pytest.raises(ValueError, match="原游戏的启动器"):
        install.current_client(original, None, "CN")
    is_dir = Path.is_dir
    monkeypatch.setattr(
        Path, "is_dir", lambda p: False if p == Path(original.anchor) else is_dir(p)
    )
    with pytest.raises(ValueError, match="磁盘不可用"):
        install.current_client(original, entry, "CN")


async def test_bili_launchers_global_and_platforms_separate(tmp_path, monkeypatch):
    expected = {}
    entries = {}
    for index, (channel, code, game, name) in enumerate(
        (
            ("Bilibili", "Ae1Pa3Oi2PRHpLAP", "arknights", "Arknights.exe"),
            ("Bilibili", "RhAij5MdwvTWpQ8N", "endfield", "Endfield.exe"),
            ("Global", "TiaytKBUIEdoEwRT", "endfield", "Endfield.exe"),
            ("TapTap", "platform", "endfield", "Endfield.exe"),
            ("Epic", "platform", "endfield", "Endfield.exe"),
        ),
        1,
    ):
        launcher = touch(tmp_path / f"launcher-{index}/Launcher.exe")
        client = touch(tmp_path / f"分区-{index}" / name)
        if game == "arknights":
            ark_launcher = launcher
        elif channel != "TapTap":
            entries[launcher] = channel
        vendor = "GRYPHLINK" if channel in {"Global", "Epic"} else "Hypergryph"
        log = profile(tmp_path, launcher, code, index, vendor)
        uid = f"{index + 1:032x}"
        log.write_text(
            project(game, uid)
            + location(uid, client.parent)
            + (
                record(
                    f"cgv enter _TryUseOldDefGamePathForTaptapIfNeed, m_strUUID:{uid}, bCn_Taptap:true, strGameInstallPath:{client.parent}"
                )
                if channel == "TapTap"
                else ""
            ),
            encoding="utf8",
        )
        expected[client] = (channel, launcher)
    monkeypatch.setattr(install, "registered_launchers", entries.copy)
    install.winreg.QueryValue.side_effect = lambda root, key: (
        f'"{ark_launcher}" "%1"' if "Ae1Pa3Oi2PRHpLAP" in key else ""
    )
    monkeypatch.setattr(install, "verify", Mock())
    games = await control.search_installed()
    assert {
        (g.info.path or g.info.arknights_path): (g.info.channel, g.info.launcher_path)
        for g in games
    } == expected
    ark, end = list(expected)[:2]
    assert install.installation(ark).title == "明日方舟"
    with pytest.raises(ValueError, match="安装"):
        install.installation(ark, expected[end][1], "Bilibili")
    assert install.resolve_installation(str(ark)) is None


def test_bili_protocols_bind_their_own_game_even_without_logs(tmp_path, monkeypatch):
    ak = touch(tmp_path / "bili-ak/Launcher.exe")
    end = touch(tmp_path / "bili-end/Launcher.exe")
    arknights = touch(tmp_path / "other/Arknights.exe")
    endfield = touch(tmp_path / "custom/Endfield.exe")

    def command(root, key):
        if "Ae1Pa3Oi2PRHpLAP" in key:
            return f'"{ak}" "%1"'
        if "RhAij5MdwvTWpQ8N" in key:
            return f'"{end}" "%1"'
        raise FileNotFoundError

    install.winreg.QueryValue.side_effect = command
    monkeypatch.setattr(install, "verify", Mock())
    assert install.installation(arknights, ak, "Bilibili").launcher == ak
    assert install.installation(endfield, end, "Bilibili").launcher == end
    for client, wrong in ((arknights, end), (endfield, ak)):
        with pytest.raises(ValueError, match="安装登记"):
            install.installation(client, wrong, "Bilibili")
        touch(wrong.parent / "games/stale" / client.name)
    assert not list(install.discover_installations())


async def test_arknights_never_uses_endfield_settings_or_launch(
    registered, tmp_path, monkeypatch
):
    entry, log = registered
    ark = touch(tmp_path / "custom/Arknights.exe")
    log.write_text(
        project("arknights", ARK) + location(ARK, ark.parent), encoding="utf8"
    )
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


def test_platform_manifests_only_accept_endfield(tmp_path, monkeypatch):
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
        "launchExecutable": "not-used.exe",
        "dir": str(latest),
    }
    rows = [
        {"version": 1, "entries": 0},
        dict(entry, dir=str(tmp_path / "old")),
        entry,
        dict(entry, installationId="removed"),
        dict(entry, installationId="removed", complete=False),
        dict(entry, installationId="other", itemId="other"),
        dict(entry, installationId="partial", complete="false"),
    ]
    manifest.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf8")
    assert launchers("endfield") == [latest / "Launcher.exe", root / "Launcher.exe"]
    assert not list(platforms.epic_launchers("other", "item", "missing"))
    library = tmp_path / "Custom library"
    vdf = touch(tmp_path / "steamapps/libraryfolders.vdf")
    vdf.write_text('"1" { "path" ' + json.dumps(str(library)) + " }", encoding="utf8")
    acf = touch(library / "steamapps/appmanifest_4732690.acf")
    acf.write_text(
        '"AppState" { "appid" "4732690" "installdir" "custom name" }', encoding="utf8"
    )
    client = touch(library / "steamapps/common/custom name/Endfield.exe")
    monkeypatch.setattr(platforms, "_steam_roots", lambda: (tmp_path,))
    monkeypatch.setattr(install, "registered_launchers", dict)
    monkeypatch.setattr(install, "verify", Mock())
    assert control._discover()[0].info.path == client
    old = touch(tmp_path / "old/Endfield.exe")
    with pytest.raises(ValueError, match="Steam"):
        install.installation(old, None, "Steam")
    assert install.installation(client, None, "Steam").client == client
    acf.write_text('"appid" "999" "installdir" "custom name"', encoding="utf8")
    assert control._discover() == []
    with pytest.raises(ValueError, match="Steam"):
        install.installation(client, None, "Steam")


@pytest.mark.parametrize("channel", ["Epic", "TapTap"])
def test_platform_must_confirm_launcher_and_client(tmp_path, monkeypatch, channel):
    entry = touch(tmp_path / "live/Launcher.exe")
    stale = touch(tmp_path / "stale/Launcher.exe")
    client = touch(tmp_path / "current game/Endfield.exe")
    old = touch(entry.parent / "games/old/Endfield.exe")
    monkeypatch.setattr(install, "registered_launchers", lambda: {entry: channel})
    monkeypatch.setattr(install, "verify", Mock())
    with pytest.raises(ValueError, match=channel):
        install.installation(client, entry, channel)
    log = profile(tmp_path, entry, "platform")
    log.write_text(
        project("endfield", END) + location(END, client.parent), encoding="utf8"
    )
    assert install.installation(client, entry, channel).client == client
    with pytest.raises(ValueError):
        install.installation(client, stale, channel)
    with pytest.raises(ValueError):
        install.installation(old, entry, channel)


async def test_offline_other_channel_does_not_claim_region_backup(
    registered, tmp_path, monkeypatch
):
    entry, _ = registered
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
