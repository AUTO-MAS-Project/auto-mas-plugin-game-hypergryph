"""国服终末地设备。借用客户端进程观察，关闭操作始终重新确认身份。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from auto_mas_core import (
    TRIGGER_TICKET,
    DeviceStatus,
    DeviceSubscribeError,
    GameControl,
    LockTicket,
)
from auto_mas_core.host.utils_common_process_manager import wait_process_window_ready
from auto_mas_core.host.utils_common_process_operations import iter_scoped_process_info
from auto_mas_core.utils import ProcessInfo, ProcessManager, file_lock

from .display import Display, validate
from .installation import installation, registered_launchers, resolve_installation
from .schema import EndfieldDevice, EndfieldGame


def identify(path):
    found = None
    for proc, info in iter_scoped_process_info(
        ["name", "exe", "create_time"], current_session_only=True
    ):
        if (info["name"] or "").casefold() != "endfield.exe":
            continue
        if (
            not info["exe"]
            or not info["create_time"]
            or Path(info["exe"]).resolve() != path
            or found
        ):
            raise RuntimeError("存在无法确认归属的终末地进程，已停止自动操作")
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


class EndfieldControl(GameControl[EndfieldGame, EndfieldDevice]):
    def __init__(self, config=None):
        super().__init__(config=config)
        self._operation = asyncio.Lock()
        self._held = None
        self._expect = {}
        self._target = None
        self._display = None
        self._late_until = 0.0

    @property
    def busy(self):
        return self._operation.locked()

    @property
    def recovery_pending(self):
        return bool(self._display and self._display.pending and not self._held)

    @property
    def path(self):
        if not self.config.info.path:
            raise ValueError("请先指定终末地客户端")
        return Path(self.config.info.path).resolve()

    async def ensure_devices(self):
        entry = self.config
        if "client" not in entry.devices:
            entry.devices.add(
                EndfieldDevice,
                payload={"info": {"index": "client", "name": entry.info.name}},
            )
            await entry.devices.commit()

    async def _sync(self):
        await self.ensure_devices()
        path = self.path
        if self._display is None or Path(self._display.exe) != path:
            self._display = Display(path)
        identity = await asyncio.to_thread(identify, path)
        device = self.config.devices["client"]
        status = DeviceStatus.ONLINE if identity else DeviceStatus.OFFLINE
        if status != device.info.status:
            device.info.status = status
            await device.commit()
        return identity

    async def refresh(self):
        async with self.operation_scope(self._operation):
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

    async def _on_device_subscribed(self, device_uid, expect):
        async with self.operation_scope(self._operation):
            self._expect = validate(expect)
            self._held = acquire(self.path)
            self._target = None

    async def _on_device_unsubscribed(self, device_uid):
        async with self.operation_scope(self._operation):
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

    async def close_resources(self):
        async with self.operation_scope(self._operation):
            self._release()

    @asynccontextmanager
    async def _access(self, uid, ticket, *, update=False):
        self.check_subscription(uid, ticket)
        async with self.operation_scope(self._operation):
            self.check_subscription(uid, ticket)
            if uid not in self.config.devices:
                raise KeyError("所选终末地设备已不存在")
            if update and (self.device_usage(uid) is not None or self._held):
                raise RuntimeError("托管正在使用，不能更新游戏")
            temporary = None if self._held else acquire(self.path)
            try:
                yield await self._sync()
            finally:
                if temporary:
                    temporary.close()

    def _late(self):
        return asyncio.get_running_loop().time() < self._late_until

    async def _launch(self, uid, ticket, *, update):
        async with self._access(uid, ticket, update=update) as identity:
            path, entry = await asyncio.to_thread(
                installation, self.path, self.config.info.launcher_path
            )
            if update and not path.is_relative_to(entry.parent / "games"):
                # 当前无法可靠核验鹰角启动器关联的游戏目录，
                # 只更新流程不启动客户端、无法通过进程路径复核，避免误报旧目录已更新。
                raise RuntimeError(
                    "自定义安装目录暂不支持只更新游戏，请通过鹰角启动器手动更新"
                )
            if identity and update:
                raise RuntimeError("请先关闭终末地，再执行更新")
            if not identity:
                if self._late():
                    raise RuntimeError("上次启动尚未确认，请等待客户端出现或清理后重试")
                if not update and self._display.pending:
                    try:
                        self._display.restore()
                    finally:
                        self._display.release()
                from . import launcher

                guard = acquire(entry)
                clicked = False

                def start(click):
                    nonlocal clicked
                    if ticket is not TRIGGER_TICKET:
                        self._display.apply(self._expect)
                    click()
                    clicked = True

                try:
                    await launcher.drive(entry, update, start, lambda: identify(path))
                    if update:
                        return
                    async with asyncio.timeout(300):
                        while not (identity := await self._sync()):
                            await asyncio.sleep(0.5)
                finally:
                    guard.close()
                    if clicked and not identity:
                        self._late_until = asyncio.get_running_loop().time() + 30
            self._late_until = 0
            if ticket is not TRIGGER_TICKET:
                self._target = identity
            await wait_process_window_ready(
                ProcessInfo(pid=identity[0], exe=str(path)), 300
            )
            if await self._sync() != identity:
                raise RuntimeError("等待窗口期间终末地客户端已改变")

    async def open(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._launch(device_uid, ticket, update=False)

    async def update_game(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._launch(device_uid, ticket, update=True)

    async def _client_action(self, uid, ticket, action):
        async with self._access(uid, ticket) as identity:
            if not identity:
                if action == "close":
                    if self._late():
                        raise RuntimeError("尚无法确认客户端已退出")
                    if not self._held:
                        try:
                            self._display.restore()
                        finally:
                            self._display.release()
                    return
                raise RuntimeError("终末地尚未启动")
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
                    raise RuntimeError("终末地进程已经改变")
                if action == "close":
                    try:
                        async with asyncio.timeout(60):
                            await proc.close()
                            # 主窗口可能先消失。只等原进程退出，不再发送关闭消息。
                            while (current := await self._sync()) is not None:
                                if current != identity:
                                    raise RuntimeError("终末地进程已经改变")
                                await asyncio.sleep(0.2)
                    except TimeoutError as exc:
                        raise RuntimeError("等待终末地退出超时") from exc
                    self._target = None
                    if not self._held:
                        try:
                            self._display.restore()
                        finally:
                            self._display.release()
                elif action == "maximize":
                    import win32con
                    import win32gui

                    hwnd = proc.main_hwnd
                    if not hwnd:
                        raise RuntimeError("终末地窗口不可用")
                    win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
                    if (
                        win32gui.GetWindowPlacement(hwnd)[1]
                        != win32con.SW_SHOWMAXIMIZED
                    ):
                        raise RuntimeError("无法最大化终末地窗口")
                elif not await getattr(proc, action + "_window")():
                    raise RuntimeError("终末地窗口操作失败")
            finally:
                await proc.clear()

    async def close(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._client_action(device_uid, ticket, "close")

    async def show(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._client_action(device_uid, ticket, "show")

    async def hide(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._client_action(device_uid, ticket, "hide")

    async def maximize(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._client_action(device_uid, ticket, "maximize")

    async def minimize(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        await self._client_action(device_uid, ticket, "minimize")


def _discover():
    result = []
    for entry in set(registered_launchers()):
        raw = resolve_installation(str(entry))
        if raw:
            try:
                path, launcher_path = installation(Path(raw), entry)
            except (OSError, ValueError):
                continue
            result.append(
                EndfieldGame(
                    info=EndfieldGame.Info(
                        name="明日方舟：终末地", path=path, launcher_path=launcher_path
                    )
                )
            )
    return result


async def search_installed() -> list[EndfieldGame]:
    return await asyncio.to_thread(_discover)
