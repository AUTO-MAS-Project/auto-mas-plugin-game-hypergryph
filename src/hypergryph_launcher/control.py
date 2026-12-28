"""鹰角游戏设备。借用客户端进程观察，关闭操作始终重新确认身份。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import ExitStack, asynccontextmanager, contextmanager
from pathlib import Path
from uuid import UUID

from auto_mas_core import (
    TRIGGER_TICKET,
    Config,
    DeviceStatus,
    DeviceSubscribeError,
    GameControl,
    LockTicket,
    config_manager,
)
from auto_mas_core.host.config import ConfigAggregateError
from auto_mas_core.host.core import Plugin
from auto_mas_core.host.utils_common_process_manager import wait_process_window_ready
from auto_mas_core.host.utils_common_process_operations import iter_scoped_process_info
from auto_mas_core.services import wait_until_settled
from auto_mas_core.utils import ProcessInfo, ProcessManager, file_lock

from .display import Display, validate
from .installation import (
    Catalog,
    GameUninstalled,
    check_launcher,
    current_client,
    discover_installations,
    installation,
)
from .schema import CLIENT_FIELDS, CLIENT_TITLES, EndfieldDevice, EndfieldGame

if sys.platform == "win32":
    import win32ts
else:
    win32ts = None

PrepareLaunch = Callable[[str, Path | None], Callable[[], Awaitable[None]]]
_LATE_SECONDS = 30
_CLIENT_ERRORS = (
    ConfigAggregateError,
    OSError,
    ValueError,
    RuntimeError,
    DeviceSubscribeError,
    subprocess.TimeoutExpired,
)


def identify(path):
    found = None
    for proc, info in iter_scoped_process_info(
        ["name", "exe", "create_time"], current_session_only=True
    ):
        if (info["name"] or "").casefold() != path.name.casefold():
            continue
        if (
            not info["exe"]
            or not info["create_time"]
            or Path(info["exe"]).resolve() != path
            or found
        ):
            raise RuntimeError("存在无法确认归属的游戏进程，已停止自动操作")
        found = (proc.pid, info["create_time"])
    return found


def acquire(path):
    # 与通用 Win 进程插件使用同一安装排他锁。
    digest = hashlib.sha256(
        os.path.normcase(str(path.resolve())).encode("utf8")
    ).hexdigest()
    directory = Path(tempfile.gettempdir()) / "AUTO-MAS" / "win-process-locks"
    directory.mkdir(parents=True, exist_ok=True)
    handle = (directory / digest).open("a+b")
    try:
        file_lock.acquire(handle)
    except OSError as error:
        handle.close()
        raise DeviceSubscribeError("该安装已被其他托管或进程占用") from error
    return handle


def _only_other_sessions_running() -> bool:
    """只确认上游是否被别的会话误导。绝不借用或操作其他会话的进程。"""
    if win32ts is None:
        return False

    current = win32ts.ProcessIdToSessionId(os.getpid())
    sessions = {
        session
        for session, _, name, _ in win32ts.WTSEnumerateProcesses(
            win32ts.WTS_CURRENT_SERVER_HANDLE, 1, 0
        )
        if (name or "").casefold() == "endfield.exe"
    }
    return bool(sessions) and current not in sessions


@contextmanager
def _startup_guard(target):
    # 不同安装也会争用同一会话的同名窗口。只串行化启动阶段，不占用其他分身。
    session = None
    if win32ts is not None:
        session = win32ts.ProcessIdToSessionId(os.getpid())
    with ExitStack() as locks:
        directory = Path(tempfile.gettempdir()) / "AUTO-MAS"
        locks.enter_context(acquire(directory / f"{target.game}-start-{session}"))
        if target.launcher:
            locks.enter_context(acquire(target.launcher))
        yield


async def _run_external(target, launch, window):
    from . import launcher_window

    if not target.launcher:
        await launch()
        return
    # 平台链接可能唤起另一套安装。在上游等待启动器窗口稳定期间就要阻止误操作。
    task = asyncio.ensure_future(launch())
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.5)
            window = await asyncio.to_thread(
                launcher_window.check_external_launch, target, window
            )
        await task
    finally:
        if not task.done():
            task.cancel()
        await wait_until_settled(asyncio.gather(task, return_exceptions=True))


class EndfieldControl(GameControl[EndfieldGame, EndfieldDevice]):
    """一个渠道的启动器共用操作锁，每款游戏独立持有订阅、进程和恢复状态。"""

    def __init__(self, config=None):
        super().__init__(config=config)
        self._operation = asyncio.Lock()
        self._clients = {key: _Client(self, key) for key in CLIENT_FIELDS}
        self._maintenance = {}
        self._maintenance_source = None

    @property
    def busy(self):
        return self._operation.locked()

    @property
    def maintenance_snapshot(self) -> dict:
        if not self._maintenance:
            return {}
        info = self.config.info
        if self._maintenance_source != (info.launcher_path, info.channel):
            return {}
        return {key: value.copy() for key, value in self._maintenance.items()}

    def _report_progress(self, values):
        # OCR 线程只提交识别出的阶段和数值，状态写入和 UI 通知留在宿主事件循环。
        if "version" in values:
            self._maintenance["update"]["launcherVersion"] = values.pop("version")
        self._maintenance["progress"] = values
        config_manager.runtime_committed(self.config)

    async def maintenance(self, action: str) -> dict:
        """检查和更新当前启动器，或只更新指定游戏。所有动作共用设备的操作锁。"""
        if action == "status":
            return self.maintenance_snapshot
        index = {"update_game": "client", "update_arknights": "arknights"}.get(action)
        if not index and action not in ("check_update", "update"):
            raise ValueError("未知鹰角启动器维护操作")
        if self.busy:
            raise RuntimeError("鹰角启动器正在使用，请稍后重试")
        info = self.config.info
        if info.channel == "Steam":
            raise ValueError("Steam 版请通过 Steam 更新游戏")
        if index and index not in self.config.devices:
            raise ValueError(f"{CLIENT_TITLES[index]}尚未安装")
        self._maintenance_source = (info.launcher_path, info.channel)
        update = {"action": action, "state": "running", "updateAvailable": None}
        self._maintenance = {"update": update, "progress": {"phase": "starting"}}
        try:
            if index:
                uid = self.config.devices[index].uid
                result = await self._clients[index]._launch(
                    uid, TRIGGER_TICKET, update=True
                )
            else:
                result = await self._maintain_launcher(
                    check_only=action == "check_update"
                )
            update["state"] = "succeeded"
            update["result"] = result
            update["updateAvailable"] = result == "available"
        except asyncio.CancelledError:
            update["state"] = "cancelled"
            raise
        except Exception:
            update["state"] = "failed"
            raise
        finally:
            self._maintenance["progress"] = {}
            config_manager.runtime_committed(self.config)
        return self.maintenance_snapshot

    async def _maintain_launcher(self, *, check_only):
        from . import launcher

        async with self.operation_scope(self._operation):
            info = self.config.info
            if not info.launcher_path:
                raise ValueError("请先选择鹰角启动器")
            if self.config.is_locked or any(
                client._held or client._late() for client in self._clients.values()
            ):
                raise RuntimeError("托管正在使用启动器，请稍后重试")
            with acquire(info.launcher_path):
                target = await asyncio.to_thread(
                    check_launcher, info.launcher_path, info.channel
                )
                return await launcher.drive(
                    target,
                    True,
                    None,
                    None,
                    check_only=check_only,
                    report=self._report_progress,
                )

    @property
    def recovery_pending(self):
        return self._clients["client"].recovery_pending

    def _client(self, uid):
        if uid not in self.config.devices:
            raise KeyError("所选游戏设备已不存在")
        return self._clients[self.config.devices[uid].info.index]

    async def ensure_devices(self):
        for client in self._clients.values():
            if client.saved_path:
                await client.ensure_device()

    async def prepare_subscription(self):
        # 宿主此时只持有游戏 ID。分身快照前尽量修复两条路径，具体设备在订阅时再校验。
        async with self.operation_scope(self._operation):
            for client in self._clients.values():
                if client.index not in self.config.devices:
                    continue
                await client._resolve(defer_missing=len(self.config.devices) > 1)

    async def _installed(self, missing):
        info = self.config.info
        if not info.launcher_path:
            return []

        def discover(entry, channel):
            return list(Catalog().installed(entry, channel, missing=missing))

        return await asyncio.to_thread(discover, info.launcher_path, info.channel)

    async def _discover_devices(self, errors):
        info = self.config.info
        if self.config.is_locked or not info.launcher_path:
            return
        missing = set()
        if not info.path:
            missing.add("endfield")
        if not info.arknights_path and info.channel not in ("TapTap", "Epic"):
            missing.add("arknights")
        if not missing:
            return

        found = {target.game: target for target in await self._installed(missing)}
        for client in self._clients.values():
            if client.game not in missing:
                continue
            try:
                if target := found.get(client.game):
                    await client.refresh(target=target)
                elif client.previous_path:
                    await client.check_uninstall()
            except _CLIENT_ERRORS as exc:
                errors.append(exc)

    async def refresh(self):
        async with self.operation_scope(self._operation):
            # 先处理已有路径的移动和卸载；旧档可在此补齐启动器，再枚举新安装的游戏。
            errors = []
            for client in self._clients.values():
                if not client.saved_path:
                    continue
                try:
                    await client.refresh()
                except _CLIENT_ERRORS as exc:
                    errors.append(exc)
            await self._discover_devices(errors)
            if errors:
                raise errors[0]

    async def _on_device_subscribed(self, device_uid, expect):
        async with self.operation_scope(self._operation):
            await self._client(device_uid).subscribe(expect)

    async def _on_device_unsubscribed(self, device_uid):
        async with self.operation_scope(self._operation):
            await self._client(device_uid).unsubscribe()

    async def close_resources(self):
        async with self.operation_scope(self._operation):
            for client in self._clients.values():
                client._release()

    async def open(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(device_uid, ticket)
        client = self._client(device_uid)
        prepare = None
        if client.index == "client" and ticket is not TRIGGER_TICKET:
            # 手动启动和其他专项没有本次 MaaEnd 预任务，走启动器自己的启动流程。
            provider = Plugin.services.get("maaend.v1.pc_launch")
            if provider is not None:
                prepare = provider(device_uid, ticket)
        await client._launch(device_uid, ticket, update=False, prepare=prepare)

    async def close(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._client(device_uid)._client_action(device_uid, ticket, "close")

    async def show(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._client(device_uid)._client_action(device_uid, ticket, "show")

    async def hide(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._client(device_uid)._client_action(device_uid, ticket, "hide")

    async def maximize(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._client(device_uid)._client_action(device_uid, ticket, "maximize")

    async def minimize(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._client(device_uid)._client_action(device_uid, ticket, "minimize")


class _Client:
    def __init__(self, owner: EndfieldControl, index: str):
        self.owner = owner
        self.index = index
        self._held = None
        self._expect = {}
        self._target = None
        self._display = None
        self._late_until = 0.0
        self._resolved = None

    @property
    def config(self):
        return self.owner.config

    @property
    def saved_path(self):
        return getattr(self.config.info, CLIENT_FIELDS[self.index])

    @property
    def game(self):
        return "endfield" if self.index == "client" else "arknights"

    @property
    def previous_path(self):
        device = self.config.devices.get(self.index)
        return device.info.previous_path if device else None

    @property
    def recovery_pending(self):
        return bool(self._display and self._display.pending and not self._held)

    @property
    def path(self):
        if not self.saved_path:
            raise ValueError("请先指定游戏客户端")
        if self._resolved:
            return self._resolved
        return Path(self.saved_path).resolve()

    async def _resolve(self, *, target=None, defer_missing=False):
        # 同一张设备票或迟到启动期间保持客户端身份，直到释放设备。
        if self._held or self._late():
            return
        info = self.config.info
        path = Path(self.saved_path).resolve() if self.saved_path else None
        try:
            if path:
                target = await asyncio.to_thread(
                    current_client, path, info.launcher_path, info.channel
                )
            elif target is None:
                # 清空路径表示恢复自动识别。操作已有设备时也只找同一启动器下的同一款游戏。
                found = await self.owner._installed({self.game})
                if not found:
                    raise ValueError(
                        f"启动器未确认{CLIENT_TITLES[self.index]}的安装目录"
                    )
                target = found[0]
        except (OSError, ValueError, subprocess.TimeoutExpired):
            # 另一台设备的路径暂不可读，可以等订阅具体设备时复查。
            # 已识别到新位置后的归属冲突必须在下发分身快照之前拦截。
            if defer_missing:
                return
            raise
        current = target.client
        previous = self._resolved or path or self.previous_path
        if previous and previous != current:
            old = Display(previous, info.channel)
            if old.pending:
                guard = acquire(previous)
                try:
                    if await asyncio.to_thread(identify, previous):
                        raise RuntimeError("原目录的游戏仍在运行，请先退出再刷新")
                    old.restore()
                finally:
                    old.release()
                    guard.close()
        if current != path or target.launcher != info.launcher_path:
            # 只允许接管已通过配置校验的目标。锁前未能写回的路径不能在分身绕过校验。
            if self.config.is_locked:
                raise ValueError("设备安装位置已变更，当前托管结束后请重试")
            await self.config.save_location(target)
        self._resolved = current

    async def check_uninstall(self):
        # 清空路径后没有安装候选，仍按原位置核对明确卸载记录。旧路径不作为启动候选。
        info = self.config.info
        try:
            await asyncio.to_thread(
                current_client, self.previous_path, info.launcher_path, info.channel
            )
        except GameUninstalled as exc:
            await self._remove_uninstalled(exc.launcher)

    async def _remove_uninstalled(self, launcher):
        entry = self.config
        if (
            self.index not in entry.devices
            or entry.is_locked
            or self._held
            or self._late()
        ):
            return
        device = entry.devices[self.index]
        if self.owner.device_usage(device.uid) is not None or device.is_locked:
            return
        path = self.saved_path or self.previous_path
        if not path:
            return
        guard = acquire(path)
        try:
            if path.is_file() or await asyncio.to_thread(identify, path):
                return
            old = Display(path, entry.info.channel)
            if old.pending:
                try:
                    old.restore()
                finally:
                    old.release()
            async with config_manager.transaction():
                entry.devices.remove(device.uid)
                await entry.devices.commit()
                if not entry.info.launcher_path:
                    # 仅有旧版默认客户端路径的配置，卸载后仍可管理同一启动器的另一款游戏。
                    await entry.update(
                        EndfieldGame.model_validate(
                            {
                                "info": {
                                    CLIENT_FIELDS[self.index]: None,
                                    "launcher_path": launcher,
                                }
                            }
                        )
                    )
            self._resolved = self._display = self._target = None
        finally:
            guard.close()

    async def ensure_device(self):
        devices = self.config.devices
        title = CLIENT_TITLES[self.index]
        if self.index not in devices:
            devices.add(
                EndfieldDevice,
                payload={"info": {"index": self.index, "name": title}},
            )
            await devices.commit()
        elif devices[self.index].info.name != title:
            device = devices[self.index]
            device.info.name = title
            await device.commit()

    async def _sync(self):
        path = self.path
        await self.ensure_device()
        channel = self.config.info.channel
        if (
            self._display is None
            or Path(self._display.exe) != path
            or self._display.channel != channel
        ):
            self._display = Display(path, channel)
        identity = await asyncio.to_thread(identify, path)
        device = self.config.devices[self.index]
        status = DeviceStatus.ONLINE if identity else DeviceStatus.OFFLINE
        if status != device.info.status:
            device.info.status = status
            await device.commit()
        return identity

    async def refresh(self, *, target=None):
        try:
            await self._resolve(target=target)
        except GameUninstalled as exc:
            await self._remove_uninstalled(exc.launcher)
            return
        if (
            await self._sync()
            or self._held
            or self._late()
            or not self._display.pending
        ):
            return
        # 保留的客户端可能由用户退出。先排除其他控制器接管，再复核进程。
        try:
            guard = acquire(self.path)
        except DeviceSubscribeError:
            return
        try:
            if not await self._sync():
                self._display.restore()
        finally:
            self._display.release()
            guard.close()

    async def subscribe(self, expect):
        await self._resolve()
        self._expect = validate(expect)
        self._held = acquire(self.path)
        self._target = None

    async def unsubscribe(self):
        if not self._held:
            return
        try:
            if not await self._sync() and self._display.lock and not self._late():
                self._display.restore()
        finally:
            self._release()

    def _release(self):
        if self._display:
            self._display.release()
        if self._held:
            self._held.close()
            self._held = None
        self._expect = {}
        self._target = None

    @asynccontextmanager
    async def _access(self, uid, ticket, *, update=False):
        self.owner.check_subscription(uid, ticket)
        async with self.owner.operation_scope(self.owner._operation):
            self.owner.check_subscription(uid, ticket)
            if uid not in self.config.devices:
                raise KeyError("所选游戏设备已不存在")
            if update and (self.owner.device_usage(uid) is not None or self._held):
                raise RuntimeError("托管正在使用，不能更新游戏")
            await self._resolve()
            temporary = None if self._held else acquire(self.path)
            try:
                yield await self._sync()
            finally:
                if temporary:
                    temporary.close()

    def _late(self):
        return asyncio.get_running_loop().time() < self._late_until

    def _client_exited(self):
        self._target = None
        self._late_until = 0
        # 父设备票覆盖整轮托管。客户端退出后即归还本次持有的区域显示设置。
        if self._display.lock or (not self._held and self._display.pending):
            try:
                self._display.restore()
            finally:
                self._display.release()

    async def _settle_external(self, ticket):
        # 已运行的启动器可能在上游失败或被取消后才拉起游戏。持锁复核，供调用方决定关闭或保留。
        self._late_until = asyncio.get_running_loop().time() + _LATE_SECONDS
        while True:
            identity = await self._sync()
            if identity:
                self._late_until = 0
                if ticket is not TRIGGER_TICKET:
                    self._target = identity
                return
            if not self._late():
                self._client_exited()
                return
            await asyncio.sleep(0.5)

    async def _drive_launcher(self, target, *, apply_display):
        from . import launcher

        clicked = False
        identity = None

        def start(click):
            nonlocal clicked
            if apply_display:
                self._display.apply(self._expect)
            click()
            clicked = True

        try:
            await launcher.drive(target, False, start, lambda: identify(target.client))
            async with asyncio.timeout(300):
                while not (identity := await self._sync()):
                    await asyncio.sleep(0.5)
            return identity
        finally:
            if clicked and not identity:
                self._late_until = asyncio.get_running_loop().time() + _LATE_SECONDS

    async def _launch_external(self, target, ticket, prepare):
        from . import launcher_window

        # 先校验上游选项和已有窗口，准备失败不改显示设置，也不进入启动等待。
        launch = await asyncio.to_thread(prepare, target.channel, target.launcher)
        window = await asyncio.to_thread(launcher_window.check_external_launch, target)
        if ticket is not TRIGGER_TICKET:
            self._display.apply(self._expect)
        try:
            await _run_external(target, launch, window)
            # 原生预任务返回成功时已经等过游戏窗口，不能接管其他会话。
            identity = await self._sync()
            if not identity and await asyncio.to_thread(_only_other_sessions_running):
                # 上游检查同名进程时未区分会话。仅在确认跳过启动时用本机驱动补启。
                return await self._sync() or await self._drive_launcher(
                    target, apply_display=False
                )
            if not identity:
                raise RuntimeError("当前会话未找到所选终末地客户端")
            return identity
        except (FileNotFoundError, PermissionError):
            self._client_exited()
            raise
        except (Exception, asyncio.CancelledError) as error:
            try:
                await wait_until_settled(asyncio.gather(self._settle_external(ticket)))
            except (OSError, RuntimeError, ValueError) as cleanup_error:
                error.add_note(f"复核终末地启动状态失败: {cleanup_error}")
            raise

    async def _launch(
        self, uid, ticket, *, update, prepare: PrepareLaunch | None = None
    ):
        async with self._access(uid, ticket, update=update) as identity:
            target = await asyncio.to_thread(
                installation,
                self.path,
                self.config.info.launcher_path,
                self.config.info.channel,
            )
            path = target.client
            if update:
                # 旧配置可能在本次定位时才补齐启动器路径。
                self.owner._maintenance_source = (target.launcher, target.channel)
            if prepare is not None and target.game != "endfield":
                raise ValueError("MaaEnd 仅支持终末地客户端")
            if identity and update:
                raise RuntimeError("请先关闭游戏，再执行更新")
            if not identity:
                if self._late():
                    raise RuntimeError("上次启动尚未确认，请等待客户端出现或清理后重试")
                with _startup_guard(target):
                    identity = await self._sync()
                    if identity and update:
                        raise RuntimeError("请先关闭游戏，再执行更新")
                    if not identity:
                        if not update and self._display.region_pending:
                            try:
                                self._display.restore()
                            finally:
                                self._display.release()
                        if prepare is None:
                            if update:
                                from . import launcher

                                return await launcher.drive(
                                    target,
                                    True,
                                    None,
                                    lambda: identify(target.client),
                                    report=self.owner._report_progress,
                                )
                            identity = await self._drive_launcher(
                                target, apply_display=ticket is not TRIGGER_TICKET
                            )
                        else:
                            identity = await self._launch_external(
                                target, ticket, prepare
                            )
            self._late_until = 0
            if ticket is not TRIGGER_TICKET:
                self._target = identity
            await wait_process_window_ready(
                ProcessInfo(pid=identity[0], exe=str(path)), 300
            )
            if await self._sync() != identity:
                raise RuntimeError("等待窗口期间游戏客户端已改变")

    async def _client_action(self, uid, ticket, action):
        async with self._access(uid, ticket) as identity:
            if not identity:
                if action == "close":
                    if self._late():
                        raise RuntimeError("尚无法确认客户端已退出")
                    self._client_exited()
                    return
                raise RuntimeError("游戏尚未启动")
            if ticket is not TRIGGER_TICKET and self._target != identity:
                raise RuntimeError("当前进程不是本次接管的客户端")
            proc = ProcessManager()
            try:
                await proc.search_process(
                    ProcessInfo(pid=identity[0], exe=str(self.path)),
                    timeout_seconds=1,
                    owned=False,
                )
                if not await proc.is_running() or await self._sync() != identity:
                    raise RuntimeError("游戏进程已经改变")
                if action == "close":
                    try:
                        async with asyncio.timeout(60):
                            await proc.close()
                            # 主窗口可能先消失。只等原进程退出，不再发送关闭消息。
                            while (current := await self._sync()) is not None:
                                if current != identity:
                                    raise RuntimeError("游戏进程已经改变")
                                await asyncio.sleep(0.2)
                    except TimeoutError as exc:
                        raise RuntimeError("等待游戏退出超时") from exc
                    self._client_exited()
                elif action == "maximize":
                    import win32con
                    import win32gui

                    hwnd = proc.main_hwnd
                    if not hwnd:
                        raise RuntimeError("游戏窗口不可用")
                    win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
                    if (
                        win32gui.GetWindowPlacement(hwnd)[1]
                        != win32con.SW_SHOWMAXIMIZED
                    ):
                        raise RuntimeError("无法最大化游戏窗口")
                elif not await getattr(proc, action + "_window")():
                    raise RuntimeError("游戏窗口操作失败")
            finally:
                await proc.clear()


def _discover():
    groups = {}
    for target in discover_installations():
        key = (target.launcher or target.client, target.channel)
        if key not in groups:
            label = {"CN": "官服", "Bilibili": "B服", "Global": "国际服"}.get(
                target.channel, target.channel
            )
            name = f"鹰角启动器（{label}）" if target.launcher else "终末地（Steam）"
            if target.channel == "Bilibili":
                title = "明日方舟" if target.game == "arknights" else "终末地"
                name = f"{title}（B服）"
            groups[key] = {
                "name": name,
                "launcher_path": target.launcher,
                "channel": target.channel,
            }
        field = "arknights_path" if target.game == "arknights" else "path"
        groups[key][field] = target.client
    return [EndfieldGame(info=EndfieldGame.Info(**info)) for info in groups.values()]


async def search_installed() -> list[EndfieldGame]:
    found = await asyncio.to_thread(_discover)
    # 宿主仅比较 info.path；同一启动器后装的另一款游戏应由刷新补为设备。
    installed = {
        game.info.launcher_path
        for game in Config.GameConfig.values()
        if isinstance(game, EndfieldGame) and game.info.launcher_path
    }
    return [game for game in found if game.info.launcher_path not in installed]
