"""无需启动真实客户端的安装、互斥、窗口与恢复回归。"""

import asyncio
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from app.config import ConfigAggregateError, ConfigCollection
from auto_mas_core import (
    TRIGGER_TICKET,
    Config,
    DeviceStatus,
    DeviceSubscribeError,
    config_manager,
)
from auto_mas_core import __version__ as sdk_version
from auto_mas_core.host.core import GameManager

from hypergryph_launcher import control, display, launcher
from hypergryph_launcher import installation as install
from hypergryph_launcher.plugin import Plugin, check_added_game
from hypergryph_launcher.schema import EndfieldGame


@pytest.fixture
def files(tmp_path, monkeypatch):
    # 让会话级启动锁只覆盖本用例的实例，不与其他测试进程或真实桌面争用。
    monkeypatch.setattr(control.tempfile, "tempdir", str(tmp_path))
    entry = tmp_path / "Launcher.exe"
    bundle = tmp_path / "1.2.3" / "Games.exe"
    path = tmp_path / "games" / "Endfield" / "Endfield.exe"
    for exe in [entry, bundle, path]:
        exe.parent.mkdir(exist_ok=True, parents=True)
        exe.touch()
    monkeypatch.setattr(install, "registered_launchers", lambda: {entry: "CN"})
    monkeypatch.setattr(install, "verify", Mock())
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    return entry, bundle, path


@pytest.fixture
def cn_install(files):
    entry, _, client = files
    return install.Installation(client, entry, "CN")


async def test_discover_registered_channels_and_stale_uninstall(
    tmp_path, monkeypatch, enabled_launcher
):
    # 三服同机。B 服卸载项指向旧目录，只剩协议里的新路径有效。
    roots = {}
    for channel in ("CN", "Bilibili", "Global"):
        folder = tmp_path / f"{channel} Launcher"
        roots[channel] = folder
        client = folder / "games" / "Endfield" / "Endfield.exe"
        client.parent.mkdir(parents=True)
        client.touch()
        (folder / "Launcher.exe").touch()
    uninstall = {
        "33a0a6296a20400d503c59ac0fd6341e": roots["CN"],
        "d957df99efbdf610162fd47c00ceaba7": tmp_path / "stale",
        "d9f71f86325c5b9733268efda40413c8": roots["Global"],
    }
    # 卸载项仍能找到旧启动器，但游戏已随协议登记迁到新目录。
    (tmp_path / "stale").mkdir()
    (tmp_path / "stale" / "Launcher.exe").touch()

    def open_key(root, path, _, flags):
        key = path.rsplit("\\", 1)[-1]
        if key not in uninstall or root != "machine" or flags != 3:
            raise FileNotFoundError
        return nullcontext(uninstall[key])

    def protocol(root, name):
        if name != r"hypergryphlauncher-RhAij5MdwvTWpQ8N\shell\open\command":
            raise FileNotFoundError
        return f'"{roots["Bilibili"] / "Launcher.exe"}" "%1"'

    monkeypatch.setattr(
        install,
        "winreg",
        NS(
            HKEY_LOCAL_MACHINE="machine",
            HKEY_CURRENT_USER="user",
            HKEY_CLASSES_ROOT="classes",
            KEY_READ=1,
            KEY_WOW64_32KEY=2,
            KEY_WOW64_64KEY=4,
            OpenKey=open_key,
            QueryValueEx=lambda key, _: (str(key), 1),
            QueryValue=protocol,
        ),
        raising=False,
    )
    monkeypatch.setattr(install, "verify", Mock())
    found = await control.search_installed()
    assert {
        game.info.channel: game.info.launcher_path.parent for game in found
    } == roots
    assert len({game.info.name for game in found}) == 3
    bili = next(game for game in found if game.info.channel == "Bilibili")
    # 旧版迁移接口没有渠道字段，不能把 B 服的路径交给它生成官服实例。
    assert install.resolve_installation(str(roots["Bilibili"])) is None
    # 导入时保留渠道，之后把同一安装改成共用窗口标题的 TapTap 也必须拒绝。
    games = ConfigCollection.build(EndfieldGame)
    await games.activate()
    games.connect(check_added_game, phase="runtime", kind="add")
    uid = games.add(
        EndfieldGame, payload=bili.model_dump(context={"audience": "persist"})
    )
    await games.commit()
    channel = next(
        hint
        for hint in games[uid]._get_ui_hints()["info"]
        if hint["field"] == "channel"
    )
    assert channel["component"] == "select" and channel["multiple"] is False
    assert {option["value"] for option in channel["options"]} == set(install.LAUNCHERS)
    with pytest.raises(ConfigAggregateError, match="渠道"):
        await games[uid].update(
            EndfieldGame.model_validate({"info": {"channel": "TapTap"}})
        )
    assert games[uid].info.channel == "Bilibili"
    uninstall["d957df99efbdf610162fd47c00ceaba7"] = roots["CN"]
    assert {game.info.channel for game in await control.search_installed()} == {
        "Global",
        "Bilibili",
    }


def test_search_only_same_install(files):
    entry, bundle, path = files
    assert install.launcher_entry(bundle) == entry
    assert install.resolve_installation(str(bundle)) == str(path)
    assert install.installation(path, bundle) == install.Installation(path, entry, "CN")
    other = path.parent.parent / "other" / path.name
    other.parent.mkdir()
    other.touch()
    assert install.resolve_installation(str(entry)) is None
    with pytest.raises(ValueError):
        install.installation(path, path)
    install.verify.side_effect = ValueError("签名不明")
    with pytest.raises(ValueError, match="签名"):
        install.installation(path)
    assert control._discover() == []


async def test_import_does_not_register_a_second_path_check(files, monkeypatch):
    # 分身只导入配置类，实际的路径校验由启用插件的宿主负责。
    entry, _, _ = files
    other = entry.parent / "other" / entry.name
    other.parent.mkdir()
    other.touch()
    game = EndfieldGame.build()
    await game.activate()
    check = AsyncMock()
    monkeypatch.setattr(EndfieldGame, "check_installation", check)
    plugin = Plugin()
    for _ in range(2):
        await game.update(
            EndfieldGame.model_validate({"info": {"launcher_path": str(entry)}})
        )
        check.assert_not_awaited()
        await plugin.on_enable()
        try:
            await game.update(
                EndfieldGame.model_validate({"info": {"launcher_path": str(other)}})
            )
            check.assert_awaited_once_with("launcher_path")
        finally:
            await plugin.on_disable()
        check.reset_mock()


async def test_changing_one_path_checks_the_saved_pair(files, enabled_launcher):
    entry, bundle, path = files
    game = EndfieldGame.build(
        payload={"info": {"path": str(path), "launcher_path": str(entry)}}
    )
    await game.activate()
    other = entry.parent / "other" / "Launcher.exe"
    other.parent.mkdir(exist_ok=True)
    other.touch()
    with pytest.raises(ConfigAggregateError, match="安装"):
        await game.update(
            EndfieldGame.model_validate({"info": {"launcher_path": str(other)}})
        )
    assert game.info.launcher_path == entry
    await game.update(
        EndfieldGame.model_validate({"info": {"launcher_path": str(bundle)}})
    )
    assert game.info.launcher_path == entry


@pytest.mark.asyncio
async def test_add_and_replace_installation(files, monkeypatch):
    entry, _, path = files
    other = entry.parent / "other" / entry.name
    client = other.parent / path.relative_to(entry.parent)
    client.parent.mkdir(parents=True)
    client.touch()
    other.touch()
    monkeypatch.setattr(
        install, "registered_launchers", lambda: {entry: "CN", other: "CN"}
    )
    games = ConfigCollection.build(EndfieldGame)
    await games.activate()
    games.connect(check_added_game, phase="runtime", kind="add")
    invalid = games.add(
        EndfieldGame, payload={"info": {"path": str(path), "launcher_path": str(other)}}
    )
    with pytest.raises(ConfigAggregateError, match="安装"):
        await games.commit()
    assert games.get(invalid) is None
    uid = games.add(
        EndfieldGame, payload={"info": {"path": str(path), "launcher_path": str(entry)}}
    )
    await games.commit()
    # 宿主保存游戏配置时会在同一事务内提交一组字段。
    async with config_manager.transaction():
        await games[uid].update(
            EndfieldGame.model_validate(
                {"info": {"path": str(client), "launcher_path": str(other)}}
            )
        )
    assert games[uid].info.path == client
    assert games[uid].info.launcher_path == other


def test_identity_checks_full_path_session_and_birth(files, monkeypatch):
    _, _, path = files
    info = {"name": path.name, "exe": str(path), "create_time": 12.3}
    entries = [(NS(pid=1), info)]

    def scan(fields, *, current_session_only):
        assert current_session_only
        return entries

    monkeypatch.setattr(control, "iter_scoped_process_info", scan)
    assert control.identify(path) == (1, 12.3)
    info["create_time"] = 18
    assert control.identify(path) != (1, 12.3)
    entries.append((NS(pid=2), info))
    with pytest.raises(RuntimeError):
        control.identify(path)
    entries.pop()
    info["exe"] = None
    with pytest.raises(RuntimeError):
        control.identify(path)


@pytest.mark.parametrize("mode", ["resolution", "hdr", "both", "conflict", "partial"])
def test_display_restores_only_requested_and_unmodified_values(
    files, monkeypatch, mode
):
    _, _, path = files
    state = {(display.GPU, str(path)): "GpuPreference=2;AutoHDREnable=2096;"}
    original = state.copy()
    monkeypatch.setattr(display, "_read", lambda key, name: state.get((key, name)))

    def write(key, name, value):
        if value is None:
            state.pop((key, name))
        elif mode == "partial" and len(state) > 1:
            raise OSError("failed")
        else:
            state[key, name] = value

    monkeypatch.setattr(display, "_write", write)
    owner = display.Display(path)
    expect = {}
    if mode != "hdr":
        expect["resolution"] = {"mode": "Window", "width": 1280, "height": 720}
    if mode != "resolution":
        expect["auto_hdr"] = "Enable"
    try:
        if mode == "partial":
            with pytest.raises(OSError):
                owner.apply(expect)
            assert state == original and not owner.pending
            return
        owner.apply(expect)
        if mode != "resolution":
            assert (
                state[display.GPU, str(path)] == "GpuPreference=2;AutoHDREnable=2097;"
            )
        if mode == "hdr":
            assert len(state) == 1
        if mode == "conflict":
            state[display.GPU, str(path)] = "GpuPreference=1;"
            with pytest.raises(RuntimeError):
                owner.restore()
            assert owner.pending
            assert state == {(display.GPU, str(path)): "GpuPreference=1;"}
        else:
            owner.restore()
            assert state == original and not owner.pending
    finally:
        owner.release()


def _launcher_page():
    import numpy as np

    icon = np.random.default_rng(58).integers(0, 255, (46, 46, 3), dtype=np.uint8)
    frame = np.full((720, 1280, 3), 30, dtype=np.uint8)
    frame[294:352, 42:100] = 200
    frame[296:350, 44:98] = 30
    frame[300:346, 48:94] = icon
    frame[590:650, 980:1190] = (12, 250, 250)
    return icon, frame


def _unselected(frame):
    other = frame.copy()
    other[294:352, 42:100] = 30
    other[300:346, 48:94] = frame[300:346, 48:94]
    return other


@pytest.mark.parametrize("needs_update", [False, True, "en"])
def test_manual_update_stops_before_start(cn_install, monkeypatch, needs_update):
    icon, frame = _launcher_page()
    target = Mock(exe=cn_install.launcher)
    target.wake.return_value = icon
    target.capture.side_effect = [_unselected(frame)] + [frame] * 9
    monkeypatch.setattr(launcher, "locate", lambda p: target)
    monkeypatch.setattr(launcher, "_pause", lambda *args: None)
    labels = iter(
        (
            ["更新游戏", "正在下载 45%", "解压中", "安装中", "校验中"]
            if needs_update
            else []
        )
        + ["开始游戏"]
    )
    if needs_update == "en":
        labels = iter(["UpdateGame", "Downloading 45%", "Verifying", "Play"])
    button = (1040, 609, 70, 18)

    confirm = (650, 430, 70, 20)

    def recognize(_, roi):
        if needs_update and target.capture.call_count == 3:
            if needs_update == "en":
                return [
                    ("SystemNotification", confirm),
                    ("RequiredSpace", confirm),
                    ("Confirm", confirm),
                ]
            return [("系统提示", confirm), ("所需空间", confirm), ("确认", confirm)]
        return [(next(labels), button)] if roi == launcher._ACTION else []

    monkeypatch.setattr(launcher._tool_ocr, "ocr_image", recognize)
    start = Mock()
    stages = []
    result, window = launcher._drive(
        cn_install,
        True,
        start,
        lambda: None,
        Event(),
        report=lambda **values: stages.append(values),
    )
    assert result == ("updated" if needs_update else "ready")
    assert window is target
    if needs_update:
        assert stages[-1]["phase"] == "verifying"
        assert {"phase": "downloading", "percent": "45%"} in stages
    assert target.click.call_count == (3 if needs_update else 1)
    assert target.click.call_args_list[0].args[1] == launcher._icon(frame, icon)
    if needs_update:
        assert target.click.call_args_list[1].args[1] == button
        assert target.click.call_args_list[2].args[1] == confirm
    start.assert_not_called()


@pytest.mark.parametrize(
    "channel,play,running",
    [
        ("CN", "开始游戏", "游戏中"),
        ("Global", "PLAY", "Running"),
        ("Global", "開始遊戲", "遊戲中"),
    ],
)
def test_launch_matches_icon_and_yellow_button_before_click(
    files, monkeypatch, channel, play, running
):
    icon, frame = _launcher_page()
    target = Mock()
    target.wake.return_value = icon
    missing = frame.copy()
    missing[:, :120] = 0
    gray = frame.copy()
    gray[520:, 960:] = 125
    other = _unselected(frame)
    target.capture.side_effect = [missing, other, gray, frame, frame]
    monkeypatch.setattr(launcher, "locate", lambda path: target)
    monkeypatch.setattr(launcher, "_pause", lambda *args: None)
    button = (1040, 609, 70, 18)

    def ocr(im, roi):
        if roi != launcher._ACTION:
            return []
        return [(running if target.capture.call_count == 5 else play, button)]

    monkeypatch.setattr(launcher._tool_ocr, "ocr_image", ocr)
    start = Mock(side_effect=lambda click: click())
    launcher._drive(
        install.Installation(files[2], files[0], channel),
        False,
        start,
        lambda: None,
        Event(),
    )
    start.assert_called_once()
    assert [call.args[1] for call in target.click.call_args_list] == [
        launcher._icon(frame, icon),
        button,
    ]
    assert target.click.call_args_list[0].args[0] is other
    assert target.click.call_args_list[1].args[0] is frame


@pytest.fixture
async def managed_clients(files, monkeypatch):
    from hypergryph_launcher import launcher_window as windows

    entry, _, client = files
    second = entry.parent / "bili" / entry.name
    other = second.parent / client.relative_to(entry.parent)
    other.parent.mkdir(parents=True)
    second.touch()
    other.touch()
    monkeypatch.setattr(
        install, "registered_launchers", lambda: {entry: "CN", second: "Bilibili"}
    )
    monkeypatch.setattr(windows, "locate", lambda *args, **kwargs: None)
    state = NS(identity=None, settings={})
    monkeypatch.setattr(control, "identify", lambda _: state.identity)
    monkeypatch.setattr(control, "wait_process_window_ready", AsyncMock())
    monkeypatch.setattr(
        display, "_read", lambda key, name: state.settings.get((key, name))
    )
    monkeypatch.setattr(
        display,
        "_write",
        lambda key, name, value: state.settings.__setitem__((key, name), value),
    )
    monkeypatch.setattr(control, "_game_window", lambda *a, **kw: 1)
    monkeypatch.setattr(
        control, "_request_close", lambda *_: setattr(state, "identity", None)
    )
    games = ConfigCollection.build(EndfieldGame)
    await games.activate()
    monkeypatch.setattr(Config, "GameConfig", games)
    handles = []
    subscriber = uuid4()
    # 模拟两个独立宿主共用桌面，验证进程与显示设置的互斥，不绕过单个宿主的串行锁。
    managers = []
    try:
        for channel, path in (("CN", client), ("Bilibili", other)):
            uid = games.add(
                EndfieldGame,
                payload={
                    "info": {
                        "path": str(path),
                        "channel": channel,
                        "concurrent_execution": True,
                    }
                },
            )
            await games.commit()
            game = games[uid]
            ctrl = GameManager.create_control(
                config=game, control_class=control.EndfieldControl
            )
            await ctrl.ensure_devices()
            assert game.info.concurrent_execution is False
            assert not any(
                hint["field"] == "concurrent_execution"
                for hint in game._get_ui_hints()["info"]
            )
            manager = type(GameManager)()
            _, ticket = await manager.subscribe(uid, subscriber_id=subscriber)
            managers.append((manager, ticket))
            handles.append(
                await ctrl.subscribe_device(
                    ticket,
                    game.devices["client"].uid,
                    "托管切换",
                    expect={
                        "resolution": {"mode": "Window", "width": 1280, "height": 720}
                    },
                )
            )
        yield state, *handles
    finally:
        state.identity = None
        for manager, ticket in reversed(managers):
            await manager.unsubscribe(ticket)


@pytest.mark.parametrize(
    "first_exit", ["close", "offline", "cancel", "not_created", "nonzero"]
)
async def test_same_region_handoff_before_parent_unsubscribe(
    managed_clients, first_exit, monkeypatch
):
    state, parent, other = managed_clients
    ready = asyncio.Event()

    async def drive(target, update_only, start, client):
        assert not update_only
        if target.channel == "CN" and first_exit == "not_created":
            raise FileNotFoundError("Launcher.exe")
        if target.channel == "CN" and first_exit == "nonzero":
            raise RuntimeError("启动器失败")
        start(lambda: setattr(state, "identity", (42, 100.0)))
        if target.channel == "CN" and first_exit == "cancel":
            ready.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(launcher, "drive", drive)
    if first_exit == "cancel":
        task = asyncio.create_task(parent.open())
        await asyncio.wait_for(ready.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    elif first_exit == "not_created":
        with pytest.raises(FileNotFoundError):
            await parent.open()
    elif first_exit == "nonzero":
        monkeypatch.setattr(control, "_LATE_SECONDS", 0)
        with pytest.raises(RuntimeError, match="启动器失败"):
            await parent.open()
    else:
        await parent.open()
        if first_exit == "offline":
            state.identity = None
    await parent.close()
    assert state.identity is None
    assert all(value is None for value in state.settings.values())
    # 托管仍持有父设备票，但另一安装应能接手同一区域的设置。
    await other.open()
    assert state.identity and 1280 in state.settings.values()
    await other.close()
    assert all(value is None for value in state.settings.values())


async def test_platform_and_play_only_prepare_display_once(
    managed_clients, monkeypatch
):
    state, parent, _ = managed_clients
    apply = Mock(side_effect=display.Display.apply)
    monkeypatch.setattr(
        display.Display, "apply", lambda self, settings: apply(self, settings)
    )

    async def drive(target, update_only, start, client):
        start(lambda: None)
        start(lambda: setattr(state, "identity", (42, 100.0)))

    monkeypatch.setattr(launcher, "drive", drive)
    await parent.open()
    apply.assert_called_once()
    await parent.close()
    assert all(value is None for value in state.settings.values())


async def test_device_update_requires_own_subscription(managed_clients, monkeypatch):
    state, parent, other = managed_clients
    update = parent.control.update_game
    window = Mock()
    drive = AsyncMock(return_value=("updated", window))
    monkeypatch.setattr(launcher, "drive", drive)
    with pytest.raises(DeviceSubscribeError):
        await update(parent.device_uid, ticket=other.ticket)
    with pytest.raises(RuntimeError, match="托管正在使用"):
        await update(parent.device_uid, ticket=TRIGGER_TICKET)
    state.identity = (123, 1.5)
    assert await update(parent.device_uid, ticket=parent.ticket) == "running"
    drive.assert_not_awaited()
    state.identity = None
    assert await update(parent.device_uid, ticket=parent.ticket) == "updated"
    window.request_close.assert_not_called()
    actual = drive.await_args.args[0]
    assert actual.client == parent.control.config.info.path
    assert actual.channel == "CN"
    assert drive.await_args.args[1:3] == (True, None)


async def test_rejected_click_and_external_exit_restore_display(files, monkeypatch):
    entry, _, path = files
    game = EndfieldGame.build(
        payload={"info": {"path": str(path), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.ensure_devices()
    uid = game.devices["client"].uid
    monkeypatch.setattr(control, "identify", lambda _: None)

    async def denied(entry, update, start, client):
        start(Mock(side_effect=RuntimeError("窗口已改变")))

    monkeypatch.setattr(launcher, "drive", denied)
    with pytest.raises(RuntimeError, match="窗口已改变"):
        await ctrl.open(uid, ticket=TRIGGER_TICKET)
    await ctrl.close(uid, ticket=TRIGGER_TICKET)
    state = {}
    monkeypatch.setattr(display, "_read", lambda key, name: state.get((key, name)))

    def write(key, name, value):
        if value is None:
            state.pop((key, name))
        else:
            state[key, name] = value

    monkeypatch.setattr(display, "_write", write)
    ctrl._clients["client"]._display.apply({"auto_hdr": "Enable"})
    ctrl._clients["client"]._display.release()
    monkeypatch.setattr(control, "identify", lambda _: (42, 123))
    await ctrl.refresh()
    assert state and ctrl.recovery_pending
    monkeypatch.setattr(control, "identify", lambda _: None)
    with control.acquire(path):
        await ctrl.refresh()
        assert state and ctrl.recovery_pending
    await ctrl.refresh()
    assert not state and not ctrl.recovery_pending


async def test_update_only_rejects_running_and_locked_install(files, monkeypatch):
    entry, _, path = files
    game = EndfieldGame.build(
        payload={"info": {"path": str(path), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.ensure_devices()
    uid = game.devices["client"].uid
    monkeypatch.setattr(control, "identify", lambda _: (42, 1))
    window = Mock()
    drive = AsyncMock(return_value=("ready", window))
    monkeypatch.setattr(launcher, "drive", drive)
    await ctrl.refresh()
    assert game.devices["client"].info.status == DeviceStatus.ONLINE
    with pytest.raises(RuntimeError, match="请先关闭"):
        await ctrl.update_game(uid, ticket=TRIGGER_TICKET)
    monkeypatch.setattr(control, "identify", lambda _: None)
    with control.acquire(path), pytest.raises(DeviceSubscribeError):
        await ctrl.update_game(uid, ticket=TRIGGER_TICKET)
    drive.assert_not_awaited()
    await ctrl.update_game(uid, ticket=TRIGGER_TICKET)
    window.request_close.assert_called_once_with()
    assert drive.await_args.args[1] is True and game.devices["client"].uid == uid


@pytest.mark.parametrize(
    "failure", [(42, 1), asyncio.CancelledError(), OSError("进程查询失败")]
)
async def test_no_close_when_final_client_check_fails(files, monkeypatch, failure):
    entry, _, path = files
    game = EndfieldGame.build(
        payload={"info": {"path": str(path), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.ensure_devices()
    window = Mock()
    monkeypatch.setattr(launcher, "drive", AsyncMock(return_value=("updated", window)))
    monkeypatch.setattr(
        ctrl._clients["client"], "_sync", AsyncMock(side_effect=[None, failure])
    )
    error = type(failure) if isinstance(failure, BaseException) else RuntimeError
    with pytest.raises(error):
        await ctrl.update_game(game.devices["client"].uid, ticket=TRIGGER_TICKET)
    window.request_close.assert_not_called()


async def test_update_recovers_launcher_and_keeps_result_for_legacy_install(
    files, monkeypatch
):
    entry, _, path = files
    game = EndfieldGame.build(payload={"info": {"path": str(path)}})
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.ensure_devices()
    assert game.info.launcher_path is None
    monkeypatch.setattr(control, "identify", lambda _: None)
    monkeypatch.setattr(launcher, "drive", AsyncMock(return_value=("ready", Mock())))
    await ctrl.update_game(game.devices["client"].uid, ticket=TRIGGER_TICKET)
    snapshot = ctrl.maintenance_snapshot
    assert game.info.launcher_path == entry
    assert snapshot["update"]["result"] == "ready"


async def test_cancel_waits_for_driver(monkeypatch):
    entered, finished = Event(), Event()

    def drive(*args):
        entered.set()
        assert args[-1].wait(3)
        finished.set()

    monkeypatch.setattr(launcher, "_drive", drive)
    job = asyncio.create_task(launcher.drive(None, True, None, None))
    assert await asyncio.to_thread(entered.wait, 2)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert finished.is_set()


@pytest.mark.parametrize("issue", ["switched", "agreement", "stalled"])
def test_refuse_unsafe_or_stalled_update(cn_install, monkeypatch, issue):
    icon, frame = _launcher_page()
    second = frame.copy()
    if issue == "switched":
        # 图标和黄色按钮仍在原位，只有选中框消失。
        second[294:352, 42:100] = 30
        second[300:346, 48:94] = icon
    target = Mock()
    target.wake.return_value = icon
    target.capture.side_effect = [_unselected(frame), second, second, second]
    monkeypatch.setattr(launcher, "locate", lambda _: target)
    elapsed = 0

    def advance(seconds, stop):
        nonlocal elapsed
        if seconds == 1:
            elapsed += 151

    monkeypatch.setattr(launcher, "_pause", advance)
    monkeypatch.setattr(launcher, "time", NS(monotonic=lambda: elapsed))
    monkeypatch.setattr(
        launcher._tool_error_screenshot, "save_error_screenshot", Mock()
    )
    button = (1040, 609, 70, 18)

    def ocr(_, roi):
        if roi == launcher._ACTION:
            if issue == "stalled":
                return [(f"正在下载 1% {elapsed} MB/s", button)]
            return [("更新游戏", button)]
        if target.capture.call_count > 1 and issue == "agreement":
            return [
                ("系统提示", button),
                ("启动器用户协议", button),
                ("更新", (680, 429, 40, 24)),
            ]
        return []

    monkeypatch.setattr(launcher._tool_ocr, "ocr_image", ocr)
    start = Mock()
    reason = {"switched": "选中终末地", "agreement": "协议", "stalled": "未取得进展"}
    with pytest.raises(RuntimeError, match=reason[issue]):
        launcher._drive(cn_install, True, start, lambda: None, Event())
    target.request_close.assert_not_called()
    target.click.assert_called_once()
    start.assert_not_called()


async def test_maintenance_progress_and_cancel_release_launcher(files, monkeypatch):
    entry, _, path = files
    game = EndfieldGame.build(
        payload={"info": {"launcher_path": str(entry), "path": str(path)}}
    )
    await game.activate()
    ctrl = GameManager.create_control(
        config=game, control_class=control.EndfieldControl
    )
    await ctrl.ensure_devices()
    monkeypatch.setattr(control, "identify", lambda _: None)
    started = asyncio.Event()

    async def drive(target, update_only, start, client, *, report):
        assert target.client == path and update_only and start is None
        report({"phase": "downloading", "percent": "45%"})
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(launcher, "drive", drive)
    task = asyncio.create_task(game.devices["client"].update_game())
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        assert game.compute_tag().text == "45%"
        assert ctrl.maintenance_snapshot["progress"]["percent"] == "45%"
        with pytest.raises(RuntimeError, match="正在使用"):
            await game.devices["client"].update_game()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not ctrl.busy and ctrl.maintenance_snapshot["progress"] == {}
    assert ctrl.maintenance_snapshot["update"]["state"] == "cancelled"
    with control.acquire(path), control.acquire(entry):
        assert game.compute_tag().text.endswith(".cancelled")


def test_rebind_after_launcher_update(cn_install, monkeypatch):
    icon, frame = _launcher_page()
    old, new = Mock(), Mock()
    for target in (old, new):
        target.wake.return_value = icon
        target.capture.return_value = frame
    new.capture.side_effect = [_unselected(frame), frame]
    old.capture.side_effect = [frame, TimeoutError("旧窗口正在退出")]
    windows = iter([old, old, old, None, new, new])
    monkeypatch.setattr(launcher, "locate", lambda _: next(windows))
    monkeypatch.setattr(launcher, "_pause", lambda *args: None)
    patch = (680, 429, 40, 24)

    def ocr(_, roi):
        if not new.capture.called:
            return [("系统提示", patch), ("请更新启动器", patch), ("更新", patch)]
        return [("开始游戏", (1040, 609, 70, 18))] if roi == launcher._ACTION else []

    monkeypatch.setattr(launcher._tool_ocr, "ocr_image", ocr)
    start = Mock()
    result, window = launcher._drive(cn_install, True, start, lambda: None, Event())
    assert result == "ready" and window is new
    old.capture.assert_called_once()
    old.click.assert_called_once()
    assert old.click.call_args.args[1] == patch
    new.wake.assert_called_once()
    new.click.assert_called_once()
    assert new.click.call_args.args[1] == launcher._icon(frame, icon)
    start.assert_not_called()


def test_invalid_ocr_percent_only_reports_the_phase():
    assert launcher._progress([("Downloading", None), ("145%", None)]) == (
        "downloading",
        (),
    )
    assert launcher._progress([("正在下载 100%", None)]) == ("downloading", ("100%",))


def test_close_only_the_confirmed_launcher_window(cn_install, monkeypatch):
    from hypergryph_launcher import launcher_window as windows

    target = windows.Target(17, 42, cn_install.launcher, cn_install)
    other = windows.Target(17, 43, cn_install.launcher, cn_install)
    post = Mock()
    monkeypatch.setattr(windows, "win32con", NS(WM_CLOSE=16), raising=False)
    monkeypatch.setattr(
        windows, "win32gui", NS(PostMessage=post, error=OSError), raising=False
    )
    monkeypatch.setattr(
        windows,
        "locate",
        Mock(side_effect=[other, None, RuntimeError("多个窗口"), target]),
    )
    for _ in range(3):
        target.request_close()
    post.assert_not_called()
    target.request_close()
    post.assert_called_once_with(17, 16, 0, 0)


def test_mfw_click_bound_to_rechecked_window(cn_install, monkeypatch):
    import numpy as np
    from maa import controller as sdk

    from hypergryph_launcher import launcher_window as windows

    target = windows.Target(17, 42, cn_install.launcher, cn_install)

    # 同一 FramePool 即使在窗口重绘后也可能持续返回第一次截图。
    first, confirmed, changed = Mock(), Mock(), Mock()
    first.cached_image = confirmed.cached_image = np.zeros(
        (1080, 1920, 3), dtype=np.uint8
    )
    changed.cached_image = np.full_like(first.cached_image, 255)
    monkeypatch.setattr(
        sdk, "Win32Controller", Mock(side_effect=[first, confirmed, changed])
    )
    monkeypatch.setattr(windows, "locate", lambda _: target)
    monkeypatch.setattr(
        windows, "win32gui", NS(IsIconic=lambda _: False), raising=False
    )
    frame = target.capture()
    target.click(frame, (1000, 600, 120, 60), Event())
    first.post_click.assert_not_called()
    confirmed.post_click.assert_called_once_with(1590, 945)
    with pytest.raises(RuntimeError, match="目标已改变"):
        target.click(frame, (1000, 600, 120, 60), Event())
    changed.post_click.assert_not_called()


def test_selection_waits_for_border_without_clicking_again(cn_install, monkeypatch):
    icon, frame = _launcher_page()
    tab = launcher._icon(frame, icon)
    highlighted = frame.copy()
    highlighted[294:352, 42:100] = 170
    highlighted[300:346, 48:94] = icon
    assert not launcher.selected_game(highlighted, tab)
    target = Mock()
    target.wake.return_value = icon
    target.capture.side_effect = [_unselected(frame), highlighted, frame]
    x, y, b, h = tab
    expanded = (x - 3, y - 3, b + 6, h + 6)
    monkeypatch.setattr(
        launcher, "_icon", lambda image, _: expanded if image is highlighted else tab
    )
    monkeypatch.setattr(launcher, "locate", lambda _: target)
    monkeypatch.setattr(launcher, "_pause", lambda *_: None)
    monkeypatch.setattr(
        launcher._tool_ocr,
        "ocr_image",
        lambda frame, roi: (
            [("开始游戏", (1040, 609, 70, 18))] if roi == launcher._ACTION else []
        ),
    )
    launcher._drive(
        cn_install, True, lambda _: pytest.fail("不能启动"), lambda: None, Event()
    )
    target.click.assert_called_once()


@pytest.mark.parametrize("moved", [False, True])
def test_already_selected_rechecks_without_click(cn_install, monkeypatch, moved):
    import numpy as np

    icon, frame = _launcher_page()
    target = Mock()
    target.wake.return_value = icon
    target.capture.side_effect = [frame, np.roll(frame, 70, axis=0) if moved else frame]
    monkeypatch.setattr(launcher, "locate", lambda _: target)
    monkeypatch.setattr(launcher, "_pause", lambda *_: None)
    monkeypatch.setattr(
        launcher._tool_error_screenshot, "save_error_screenshot", Mock()
    )
    monkeypatch.setattr(
        launcher._tool_ocr,
        "ocr_image",
        lambda frame, roi: (
            [("开始游戏", (1040, 609, 70, 18))] if roi == launcher._ACTION else []
        ),
    )
    start = Mock()
    if moved:
        with pytest.raises(RuntimeError, match="列表已改变"):
            launcher._drive(cn_install, True, start, lambda: None, Event())
    else:
        launcher._drive(cn_install, True, start, lambda: None, Event())
    assert target.capture.call_count == 2
    start.assert_not_called()
    target.click.assert_not_called()


def test_selected_game_needs_all_four_edges_in_dim_theme():
    icon, frame = _launcher_page()
    tab = launcher._icon(frame, icon)
    frame[294:352, 42:100] = 30
    frame[300:346, 48:94] = icon
    for side in (
        frame[294:296, 42:100],
        frame[350:352, 42:100],
        frame[294:352, 42:44],
        frame[294:352, 98:100],
    ):
        assert not launcher.selected_game(frame, tab)
        side[:] = 84
    assert launcher.selected_game(frame, tab)


@pytest.mark.parametrize("successor", [None, (42, 200)])
async def test_close_waits_for_exit_without_closing_successor(
    files, monkeypatch, successor
):
    entry, _, path = files
    game = EndfieldGame.build(
        payload={"info": {"path": str(path), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.ensure_devices()
    device = game.devices["client"]
    original = (42, 100)
    # 窗口先消失，原进程还在退出。即使 PID 被复用，也不能接管新进程。
    close = Mock()
    monkeypatch.setattr(control, "_request_close", close)
    after_close = iter((original, successor))
    monkeypatch.setattr(
        control, "identify", lambda _: next(after_close) if close.called else original
    )
    if successor:
        with pytest.raises(RuntimeError, match="进程已经改变"):
            await ctrl.close(device.uid, ticket=TRIGGER_TICKET)
        assert device.info.status == DeviceStatus.ONLINE
    else:
        await ctrl.close(device.uid, ticket=TRIGGER_TICKET)
        assert device.info.status == DeviceStatus.OFFLINE
    close.assert_called_once_with(path, original)
    assert not ctrl.busy


def test_capture_timeout_after_start_still_waits_for_client(monkeypatch, cn_install):
    frame = Mock()
    frame.max.return_value = 255
    target = Mock()
    target.capture.side_effect = [frame, frame, TimeoutError("截图超时")]
    monkeypatch.setattr(launcher, "locate", lambda path: target)
    monkeypatch.setattr(launcher, "_pause", lambda seconds, stop: None)
    monkeypatch.setattr(launcher, "_icon", lambda frame, icon: (20, 60, 30, 30))
    monkeypatch.setattr(launcher, "selected_game", lambda frame, tab: True)
    monkeypatch.setattr(launcher, "_yellow", lambda frame: (960, 520, 200, 80))
    monkeypatch.setattr(
        launcher._tool_ocr,
        "ocr_image",
        lambda frame, box: [("开始游戏", (1000, 540, 80, 30))],
    )
    start = Mock()
    client = Mock(side_effect=[False, False, False, False, True])

    launcher._drive(cn_install, False, start, client, Event())

    start.assert_called_once()
    assert target.capture.call_count == 3


def test_channel_window_must_match_installation_and_title(files, monkeypatch):
    from hypergryph_launcher import launcher_window as windows

    entry, bundle, path = files
    titles = {
        1: "明日方舟：终末地",
        2: "明日方舟：终末地",
        3: "鹰角启动器",
        4: "GRYPHLINK",
    }
    monkeypatch.setattr(
        windows,
        "win32gui",
        NS(
            EnumWindows=lambda visit, arg: [visit(hwnd, arg) for hwnd in titles],
            IsWindowVisible=lambda _: True,
            GetWindowText=titles.get,
            GetClassName=lambda _: "Qt6QWindowIcon",
        ),
        raising=False,
    )
    monkeypatch.setattr(
        windows,
        "win32process",
        NS(GetWindowThreadProcessId=lambda hwnd: (0, hwnd)),
        raising=False,
    )
    monkeypatch.setattr(
        windows.window,
        "process_exe",
        lambda pid: str(
            bundle if pid != 1 else entry.parent / "other" / "Launcher.exe"
        ),
    )
    for channel, hwnd in [("Bilibili", 2), ("TapTap", 2), ("Global", 4), ("CN", 3)]:
        assert windows.locate(install.Installation(path, entry, channel)).hwnd == hwnd
    assert windows.locate(install.Installation(path, entry, "Epic")) is None


@pytest.mark.parametrize("channel", ["TapTap", "Epic"])
def test_game_update_only_reuses_open_platform_launcher(files, monkeypatch, channel):
    entry, _, path = files
    target = install.Installation(path, entry, channel)
    open_game = Mock(side_effect=AssertionError("维护时不得调用游戏启动链接"))
    monkeypatch.setattr(launcher, "_open_platform", open_game)
    monkeypatch.setattr(launcher, "locate", lambda _: None)
    with pytest.raises(RuntimeError, match=channel):
        launcher._drive(target, True, None, lambda: None, Event())
    icon, frame = _launcher_page()
    window = Mock()
    window.wake.return_value = icon
    window.capture.return_value = frame
    monkeypatch.setattr(launcher, "locate", lambda _: window)
    monkeypatch.setattr(launcher, "_pause", lambda *_: None)
    monkeypatch.setattr(
        launcher._tool_ocr,
        "ocr_image",
        lambda _, roi: (
            [("开始游戏", (1040, 609, 70, 18))] if roi == launcher._ACTION else []
        ),
    )
    assert launcher._drive(target, True, None, lambda: None, Event()) == (
        "ready",
        window,
    )
    window.request_close.assert_not_called()
    open_game.assert_not_called()


@pytest.mark.parametrize("channel", ["TapTap", "Steam", "Epic"])
def test_platform_launch_never_executes_the_launcher_directly(
    files, monkeypatch, channel
):
    entry, _, path = files
    # 安装清单的校验在 test_profiles 中覆盖。此处只验证平台入口的调用方式。
    target = install.Installation(path, None if channel == "Steam" else entry, channel)
    opened = []
    monkeypatch.setattr(launcher.os, "startfile", opened.append, raising=False)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda argv: opened.append(argv))
    monkeypatch.setattr(launcher, "locate", lambda _: None)
    started = Mock(side_effect=lambda open_game: open_game())
    launcher._drive(target, False, started, lambda: bool(opened), Event())
    started.assert_called_once()
    if channel == "Steam":
        assert opened == ["steam://rungameid/4732690"]
        with pytest.raises(RuntimeError, match="Steam"):
            launcher._drive(target, True, started, lambda: False, Event())
        assert len(opened) == 1
    elif channel == "TapTap":
        assert opened == ["taptap://taptap.com/app?app_id=232326&auto_launch=true"]
    else:
        assert len(opened) == 1 and opened[0][0].endswith("explorer.exe")
        assert opened[0][1].startswith("com.epicgames.launcher://apps/14d53b5d")


def test_display_region_isolated_between_cn_and_global(files, monkeypatch):
    _, _, path = files
    values = {}
    monkeypatch.setattr(display, "_read", lambda key, name: values.get((key, name)))
    monkeypatch.setattr(
        display,
        "_write",
        lambda key, name, value: values.__setitem__((key, name), value),
    )
    cn = display.Display(path, "Bilibili")
    global_game = display.Display(path, "Epic")
    expect = {"resolution": {"mode": "Window", "width": 1280, "height": 720}}
    try:
        cn.apply(expect)
        assert {key for key, _ in values} == {r"Software\Hypergryph\Endfield"}
        assert not global_game.pending
        global_game.apply(expect)
        global_game.restore()
        assert {key for (key, _), value in values.items() if value is not None} == {
            r"Software\Hypergryph\Endfield"
        }
        assert cn.pending
        cn.restore()
        assert all(value is None for value in values.values())
    finally:
        cn.release()
        global_game.release()


async def test_manual_updates_available_on_supported_hosts(files, monkeypatch):
    entry, _, client = files
    ark = client.with_name("Arknights.exe")
    ark.touch()
    game = EndfieldGame.build(
        payload={
            "info": {
                "launcher_path": str(entry),
                "path": str(client),
                "arknights_path": str(ark),
            }
        }
    )
    await game.activate()
    ctrl = GameManager.create_control(
        config=game, control_class=control.EndfieldControl
    )
    await ctrl.ensure_devices()
    update = AsyncMock()
    monkeypatch.setattr(ctrl, "update_game", update)
    legacy = sdk_version.startswith(("5.10.0b4", "5.10.0b5"))
    available = {hint["field"] for hint in game._get_ui_hints()["action"]}
    for index, field in (("client", "update_game"), ("arknights", "update_arknights")):
        assert (field in available) == legacy
        device = game.devices[index]
        if legacy:
            await getattr(game, field)()
        else:
            assert any(
                hint["field"] == "update_game"
                for hint in device._get_ui_hints()["action"]
            )
            await device.update_game()
        update.assert_awaited_once_with(device.uid, ticket=TRIGGER_TICKET)
        update.reset_mock()
    monkeypatch.setattr(ctrl, "can_update_game", lambda _: False)
    assert not any(
        hint["field"].startswith("update_") for hint in game._get_ui_hints()["action"]
    )
