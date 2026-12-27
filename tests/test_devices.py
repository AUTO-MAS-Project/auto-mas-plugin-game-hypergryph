"""无需启动真实客户端的安装、互斥、窗口与恢复回归。"""

import asyncio
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from app.config import ConfigAggregateError, ConfigCollection
from auto_mas_core import (
    TRIGGER_TICKET,
    DeviceStatus,
    DeviceSubscribeError,
    config_manager,
)

from hypergryph_launcher import control, display, launcher
from hypergryph_launcher import installation as install
from hypergryph_launcher.plugin import check_added_game
from hypergryph_launcher.schema import EndfieldGame


@pytest.fixture
def files(tmp_path, monkeypatch):
    entry = tmp_path / "Launcher.exe"
    bundle = tmp_path / "1.2.3" / "Games.exe"
    path = tmp_path / "games" / "Endfield" / "Endfield.exe"
    for exe in [entry, bundle, path]:
        exe.parent.mkdir(exist_ok=True, parents=True)
        exe.touch()
    monkeypatch.setattr(install, "registered_launchers", lambda: iter([entry, entry]))
    monkeypatch.setattr(install, "verify", Mock())
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    return entry, bundle, path


def test_search_only_same_install(files):
    entry, bundle, path = files
    assert install.launcher_entry(bundle) == entry
    assert install.resolve_installation(str(bundle)) == str(path)
    assert install.installation(path, bundle) == (path, entry)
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


def test_custom_client_dir_outside_launcher_games(files, monkeypatch, tmp_path):
    entry, bundle, _ = files
    custom = tmp_path / "custom_games" / "Endfield" / "Endfield.exe"
    custom.parent.mkdir(parents=True)
    custom.touch()

    # 单个已登记国服启动器时，允许自定义目录自动匹配或显式指定启动器。
    assert install.installation(custom) == (custom, entry)
    assert install.installation(custom, bundle) == (custom, entry)
    assert install.resolve_installation(str(custom)) == str(custom)
    assert install.resolve_installation(str(custom.parent)) == str(custom)

    # 未登记启动器仍必须被拒绝。
    unregistered = tmp_path / "unregistered" / "Launcher.exe"
    unregistered.parent.mkdir()
    unregistered.touch()
    with pytest.raises(ValueError, match="同一安装"):
        install.installation(custom, unregistered)

    # 多个已登记国服启动器时，自定义目录必须显式指定启动器，不能隐式猜测。
    second = tmp_path / "second" / "Launcher.exe"
    second.parent.mkdir()
    second.touch()
    monkeypatch.setattr(install, "registered_launchers", lambda: iter([entry, second]))
    with pytest.raises(ValueError, match="同一安装"):
        install.installation(custom)
    assert install.resolve_installation(str(custom)) is None
    assert install.installation(custom, second) == (custom, second)


@pytest.mark.parametrize("launched_other", [True, False])
async def test_custom_client_update_refused_and_open_verifies_target(
    files, monkeypatch, tmp_path, launched_other
):
    entry, _, _ = files
    client_a = tmp_path / "custom_a" / "Endfield.exe"
    client_b = tmp_path / "custom_b" / "Endfield.exe"
    for exe in (client_a, client_b):
        exe.parent.mkdir(parents=True)
        exe.touch()

    game = EndfieldGame.build(
        payload={"info": {"path": str(client_a), "launcher_path": str(entry)}}
    )
    await game.activate()
    ctrl = control.EndfieldControl(game)
    await ctrl.ensure_devices()
    uid = game.devices["client"].uid

    processes = []
    monkeypatch.setattr(
        control,
        "iter_scoped_process_info",
        lambda fields, *, current_session_only: processes,
    )
    drive = AsyncMock()
    monkeypatch.setattr(launcher, "drive", drive)

    # 自定义目录无法从启动器确认当前目标，只更新游戏必须拒绝而不是误报成功。
    with pytest.raises(RuntimeError, match="只更新游戏"):
        await ctrl.update_game(uid, ticket=TRIGGER_TICKET)
    drive.assert_not_awaited()

    launched_exe = client_b if launched_other else client_a

    async def fake_drive(launcher_exe, update, start, client):
        processes.append(
            (
                NS(pid=99),
                {"name": "Endfield.exe", "exe": str(launched_exe), "create_time": 12.5},
            )
        )

    monkeypatch.setattr(launcher, "drive", fake_drive)
    monkeypatch.setattr(control, "wait_process_window_ready", AsyncMock())

    if launched_other:
        # 启动器实际拉起 B 而配置选 A 时，进程路径核验必须报错拦截。
        with pytest.raises(RuntimeError, match="无法确认归属"):
            await ctrl.open(uid, ticket=TRIGGER_TICKET)
        assert game.devices["client"].info.status == DeviceStatus.OFFLINE
    else:
        # 启动器实际拉起正确 A 时，正常通过并标记在线。
        await ctrl.open(uid, ticket=TRIGGER_TICKET)
        assert game.devices["client"].info.status == DeviceStatus.ONLINE


async def test_changing_one_path_checks_the_saved_pair(files):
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
    monkeypatch.setattr(install, "registered_launchers", lambda: iter([entry, other]))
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


@pytest.mark.parametrize("needs_update", [False, True])
def test_manual_update_stops_before_start(files, monkeypatch, needs_update):
    entry, _, _ = files
    icon, frame = _launcher_page()
    target = Mock()
    target.wake.return_value = icon
    target.capture.side_effect = [_unselected(frame)] + [frame] * 9
    monkeypatch.setattr(launcher, "locate", lambda p: target)
    monkeypatch.setattr(launcher, "_pause", lambda *args: None)
    labels = iter(
        (["更新游戏", "正在下载", "解压中", "安装中", "校验中"] if needs_update else [])
        + ["开始游戏"]
    )
    button = (1040, 609, 70, 18)

    confirm = (650, 430, 70, 20)

    def recognize(_, roi):
        if needs_update and target.capture.call_count == 3:
            return [("系统提示", confirm), ("所需空间", confirm), ("确认", confirm)]
        return [(next(labels), button)] if roi == launcher._ACTION else []

    monkeypatch.setattr(launcher._tool_ocr, "ocr_image", recognize)
    start = Mock()
    launcher._drive(entry, True, start, lambda: None, Event())
    assert target.click.call_count == (3 if needs_update else 1)
    assert target.click.call_args_list[0].args[1] == launcher._icon(frame, icon)
    if needs_update:
        assert target.click.call_args_list[1].args[1] == button
        assert target.click.call_args_list[2].args[1] == confirm
    start.assert_not_called()


def test_launch_matches_icon_and_yellow_button_before_click(files, monkeypatch):
    entry, _, _ = files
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
        return [("游戏中" if target.capture.call_count == 5 else "开始游戏", button)]

    monkeypatch.setattr(launcher._tool_ocr, "ocr_image", ocr)
    start = Mock(side_effect=lambda click: click())
    launcher._drive(entry, False, start, lambda: None, Event())
    start.assert_called_once()
    assert [call.args[1] for call in target.click.call_args_list] == [
        launcher._icon(frame, icon),
        button,
    ]
    assert target.click.call_args_list[0].args[0] is other
    assert target.click.call_args_list[1].args[0] is frame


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
    ctrl._display.apply({"auto_hdr": "Enable"})
    ctrl._display.release()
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
    drive = AsyncMock()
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
    assert drive.await_args.args[1] is True and game.devices["client"].uid == uid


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
def test_refuse_unsafe_or_stalled_update(files, monkeypatch, issue):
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
        launcher._drive(files[0], True, start, lambda: None, Event())
    target.click.assert_called_once()
    start.assert_not_called()


def test_rebind_after_launcher_update(files, monkeypatch):
    icon, frame = _launcher_page()
    old, new = Mock(), Mock()
    for target in (old, new):
        target.wake.return_value = icon
        target.capture.return_value = frame
    new.capture.side_effect = [_unselected(frame), frame]
    windows = iter([old, old, None, new, new])
    monkeypatch.setattr(launcher, "locate", lambda _: next(windows))
    monkeypatch.setattr(launcher, "_pause", lambda *args: None)
    patch = (680, 429, 40, 24)

    def ocr(_, roi):
        if not new.capture.called:
            return [("系统提示", patch), ("请更新启动器", patch), ("更新", patch)]
        return [("开始游戏", (1040, 609, 70, 18))] if roi == launcher._ACTION else []

    monkeypatch.setattr(launcher._tool_ocr, "ocr_image", ocr)
    start = Mock()
    launcher._drive(files[0], True, start, lambda: None, Event())
    old.click.assert_called_once()
    assert old.click.call_args.args[1] == patch
    new.wake.assert_called_once()
    new.click.assert_called_once()
    assert new.click.call_args.args[1] == launcher._icon(frame, icon)
    start.assert_not_called()


def test_capture_hung_launcher_aborts(monkeypatch):
    import subprocess

    from hypergryph_launcher import launcher_window as windows

    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    run = Mock(side_effect=subprocess.TimeoutExpired("capture", 3))
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(TimeoutError, match="截图超时"):
        windows._capture(1, 27, 640, 400)
    assert run.call_args.kwargs["timeout"] == 3
    assert run.call_args.args[0][-4:] == ["1", "27", "640", "400"]
    run.side_effect = None
    run.return_value = NS(returncode=0, stdout=b"short")
    with pytest.raises(RuntimeError, match="无法读取"):
        windows._capture(1, 27, 640, 400)


def test_selection_waits_for_border_without_clicking_again(files, monkeypatch):
    entry, _, _ = files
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
        entry, True, lambda _: pytest.fail("不能启动"), lambda: None, Event()
    )
    target.click.assert_called_once()


@pytest.mark.parametrize("moved", [False, True])
def test_already_selected_rechecks_without_click(files, monkeypatch, moved):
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
            launcher._drive(files[0], True, start, lambda: None, Event())
    else:
        launcher._drive(files[0], True, start, lambda: None, Event())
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
    proc = NS(
        search_process=AsyncMock(),
        is_running=AsyncMock(return_value=True),
        close=AsyncMock(),
        clear=AsyncMock(),
    )
    monkeypatch.setattr(control, "ProcessManager", lambda: proc)
    after_close = iter((original, successor))
    monkeypatch.setattr(
        control,
        "identify",
        lambda _: next(after_close) if proc.close.await_count else original,
    )
    if successor:
        with pytest.raises(RuntimeError, match="进程已经改变"):
            await ctrl.close(device.uid, ticket=TRIGGER_TICKET)
        assert device.info.status == DeviceStatus.ONLINE
    else:
        await ctrl.close(device.uid, ticket=TRIGGER_TICKET)
        assert device.info.status == DeviceStatus.OFFLINE
    proc.close.assert_awaited_once()
    proc.clear.assert_awaited_once()
    assert not ctrl.busy


def test_capture_timeout_after_start_still_waits_for_client(monkeypatch, tmp_path):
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

    launcher._drive(tmp_path / "Launcher.exe", False, start, client, Event())

    start.assert_called_once()
    assert target.capture.call_count == 3
