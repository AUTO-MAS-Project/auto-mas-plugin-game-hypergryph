"""鹰角游戏设备。借用客户端进程观察，关闭操作始终重新确认身份。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
import tempfile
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
from auto_mas_core.host.utils_common_process_manager import wait_process_window_ready
from auto_mas_core.host.utils_common_process_operations import iter_scoped_process_info
from auto_mas_core.services import wait_until_settled
from auto_mas_core.utils import ProcessInfo, file_lock

from .display import Display, validate
from .installation import (
    Catalog,
    ClientUnavailable,
    Installation,
    check_launcher,
    current_client,
    discover_installations,
    installation,
    client_problem,
    resolve_installed,
)
from .schema import CLIENT_FIELDS, CLIENT_TITLES, EndfieldDevice, EndfieldGame

if sys.platform == "win32":
    import win32con
    import win32gui
    import win32process
    import win32ts
else:
    win32ts = None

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
        if not info["exe"] or not info["create_time"]:
            raise RuntimeError("存在无法确认归属的游戏进程，已停止自动操作")
        if Path(info["exe"]).resolve() != path:
            continue
        if found:
            raise RuntimeError("同一安装有多个游戏进程，已停止自动操作")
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


def _game_window(path, identity, *, visible=False):
    """从 Unity 主窗口取得 PID，排除启动器和同进程的辅助窗口。隐藏的游戏也可关闭。"""
    matches = []

    def collect(hwnd, _):
        if (
            win32gui.GetClassName(hwnd) == "UnityWndClass"
            and win32process.GetWindowThreadProcessId(hwnd)[1] == identity[0]
            and (not visible or win32gui.IsWindowVisible(hwnd))
        ):
            matches.append(hwnd)
        return True

    win32gui.EnumWindows(collect, None)
    if len(matches) != 1 or identify(path) != identity:
        raise RuntimeError("无法唯一确认游戏主窗口和进程归属")
    return matches[0]


def _request_close(path, identity):
    hwnd = _game_window(path, identity)
    if win32process.GetWindowThreadProcessId(hwnd)[1] != identity[0]:
        raise RuntimeError("游戏窗口已经改变")
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)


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

    def can_update_game(self, device_uid: UUID) -> bool:
        """仅声明不触发启动游戏的更新方式。平台冷启动留给 open。"""
        from .launcher_window import locate

        client = self._client(device_uid)
        info = self.config.info
        if info.channel == "Steam":
            return False
        if info.channel in ("TapTap", "Epic"):
            if (
                sys.platform != "win32"
                or not client.saved_path
                or not info.launcher_path
            ):
                return False
            target = Installation(client.path, info.launcher_path, info.channel)
            try:
                return locate(target) is not None
            except (RuntimeError, OSError, win32gui.error):
                # 窗口有歧义或正在销毁时不能对外声明支持独立更新。
                return False
        return True

    async def update_game(self, device_uid: UUID, *, ticket: LockTicket) -> str:
        """设备专有更新服务。仅未发起操作的渠道可返回 unsupported。"""
        self.check_subscription(device_uid, ticket)
        if self.busy:
            raise RuntimeError("鹰角启动器正在使用，请稍后重试")
        if not self.can_update_game(device_uid):
            if ticket is TRIGGER_TICKET:
                raise ValueError("该设备当前不支持独立更新")
            return "unsupported"
        client = self._client(device_uid)
        async with client._access(device_uid, ticket, update=True) as identity:
            if identity:
                if ticket is not TRIGGER_TICKET:
                    # 允许前轮策略保留的客户端进入 open，仍由 open 复核主窗口。
                    return "running"
                raise RuntimeError("请先关闭游戏，再执行更新")
            if client._late():
                raise RuntimeError("上次启动尚未确认，暂时不能更新")
            from . import launcher

            info = self.config.info
            target = await asyncio.to_thread(
                installation, client.path, info.launcher_path, info.channel
            )

            self._maintenance_source = (target.launcher, target.channel)
            update = {"device": client.index, "state": "running"}
            self._maintenance = {"update": update, "progress": {"phase": "starting"}}
            config_manager.runtime_committed(self.config)
            try:
                with _startup_guard(target):
                    result, window = await launcher.drive(
                        target,
                        True,
                        None,
                        lambda: identify(target.client),
                        report=self._report_progress,
                    )
                    if await client._sync():
                        raise RuntimeError("更新期间游戏已启动")
                    if result not in ("ready", "updated"):
                        raise RuntimeError("无法确认游戏更新完成")
                    if ticket is TRIGGER_TICKET:
                        window.request_close()
                update.update(state="succeeded", result=result)
                return result
            except asyncio.CancelledError:
                update["state"] = "cancelled"
                raise
            except Exception:
                update["state"] = "failed"
                raise
            finally:
                self._maintenance["progress"] = {}
                config_manager.runtime_committed(self.config)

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

        def discover(entry, channel, games):
            found = []
            for game in games:
                target = resolve_installed(entry, channel, game)
                if target is not None:
                    target.verify_files()
                    found.append(target)
            return found

        return await asyncio.to_thread(
            discover, info.launcher_path, info.channel, set(missing)
        )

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
        await self._client(device_uid)._launch(device_uid, ticket)

    async def close(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(device_uid, ticket)
        await self._client(device_uid)._client_action(device_uid, ticket, "close")

    async def show(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(device_uid, ticket)
        await self._client(device_uid)._client_action(device_uid, ticket, "show")

    async def hide(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(device_uid, ticket)
        await self._client(device_uid)._client_action(device_uid, ticket, "hide")

    async def maximize(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(device_uid, ticket)
        await self._client(device_uid)._client_action(device_uid, ticket, "maximize")

    async def minimize(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(device_uid, ticket)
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
            candidate = target
            if candidate is None and info.launcher_path and info.channel != "Steam":
                # 主动重读启动器配置：旧文件存在也跟随最新位置。
                candidate = await asyncio.to_thread(
                    resolve_installed,
                    info.launcher_path,
                    info.channel,
                    self.game,
                    getattr(info, "config_id", None),
                )
                if candidate is None and path is not None:
                    # 配置没有该游戏记录：旧文件还在就保留，否则不可用
                    if await asyncio.to_thread(client_problem, path) is not None:
                        raise ClientUnavailable("启动器未记录该游戏，且原客户端不存在")
                    candidate = Installation(path, info.launcher_path, info.channel,
                                             getattr(info, "config_id", None))
            if candidate is None and path is not None:
                if not info.launcher_path and info.channel != "Steam":
                    # 宿主旧档只保留客户端与渠道：首次确认所属安装并补齐绑定
                    candidate = await asyncio.to_thread(
                        current_client, path, None, info.channel
                    )
                else:
                    problem = await asyncio.to_thread(client_problem, path)
                    if problem is not None:
                        raise ClientUnavailable(problem)
                    candidate = Installation(path, info.launcher_path, info.channel,
                                             getattr(info, "config_id", None))
            if candidate is None:
                found = await self.owner._installed({self.game})
                if not found:
                    raise ValueError(
                        f"启动器未确认{CLIENT_TITLES[self.index]}的安装目录"
                    )
                candidate = found[0]
            problem = await asyncio.to_thread(client_problem, candidate.client)
            if problem is not None:
                raise ClientUnavailable(problem)
        except ClientUnavailable:
            raise
        except (OSError, ValueError, subprocess.TimeoutExpired):
            # 另一台设备的路径暂不可读，可以等订阅具体设备时复查。
            # 已识别到新位置后的归属冲突必须在下发分身快照之前拦截。
            if defer_missing:
                return
            raise
        current = candidate.client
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
        if (current != path or candidate.launcher != info.launcher_path
                or candidate.config_id != getattr(info, "config_id", None)):
            # 只允许接管已通过配置校验的目标。锁前未能写回的路径不能在分身绕过校验。
            if self.config.is_locked:
                raise ValueError("设备安装位置已变更，当前托管结束后请重试")
            await self.config.save_location(candidate)
        self._resolved = current
    async def check_uninstall(self):
        """客户端文件不可用时，按当前实际位置核对并清理；配置读不出不清理。"""
        info = self.config.info
        path = self.saved_path or self.previous_path
        if not path:
            return
        found = None
        if info.launcher_path and info.channel != "Steam":
            try:
                found = await asyncio.to_thread(
                    resolve_installed, info.launcher_path, info.channel, self.game, getattr(info, 'config_id', None)
                )
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                # 配置读不出：保留设备，把读取失败告知用户
                raise ValueError("启动器配置读取出错，已保留设备") from exc
        if found is not None:
            await self._resolve(target=found)
            return
        problem = await asyncio.to_thread(client_problem, path)
        if problem is None:
            return
        await self._remove_uninstalled(reason=problem)

    async def _remove_uninstalled(self, launcher=None, *, reason=""):
        entry = self.config
        if self.index not in entry.devices:
            return
        # 保护条件：有引用、被锁、已订阅、启动过渡期都拒绝删除并报错
        if entry.is_locked or self._held or self._late():
            raise ValueError("设备正被使用，无法移除，请在释放后重试")
        device = entry.devices[self.index]
        if self.owner.device_usage(device.uid) is not None or device.is_locked:
            raise ValueError("设备正被其他托管占用，无法移除")
        path = self.saved_path or self.previous_path
        if path:
            guard = acquire(path)
        else:
            guard = None
        try:
            if path and await asyncio.to_thread(identify, path):
                raise ValueError("游戏仍在运行，无法移除设备")
            old = Display(path, entry.info.channel) if path else None
            if old is not None and old.pending:
                try:
                    old.restore()
                finally:
                    old.release()
            async with config_manager.transaction():
                entry.devices.remove(device.uid)
                await entry.devices.commit()
                if not entry.info.launcher_path and launcher:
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
            if guard is not None:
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
        except ClientUnavailable:
            await self.check_uninstall()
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
        async with self.owner.operation_scope(self.owner._operation):
            self.owner.check_subscription(uid, ticket)
            if uid not in self.config.devices:
                raise KeyError("所选游戏设备已不存在")
            if (
                update
                and ticket is TRIGGER_TICKET
                and (self.owner.device_usage(uid) is not None or self._held)
            ):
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

    async def _drive_launcher(self, target, *, apply_display):
        from . import launcher

        submitted = False
        identity = None

        def start(action):
            nonlocal submitted
            # 平台协议和专用窗口的 Play 属于同一次启动，保留最初的显示设置备份。
            if apply_display and not submitted:
                self._display.apply(self._expect)
            action()
            submitted = True

        try:
            await launcher.drive(target, False, start, lambda: identify(target.client))
            async with asyncio.timeout(300):
                while not (identity := await self._sync()):
                    await asyncio.sleep(0.5)
            return identity
        except (Exception, asyncio.CancelledError):
            if submitted:
                await wait_until_settled(
                    asyncio.create_task(self._settle_start(apply_display))
                )
            else:
                self._client_exited()
            raise

    async def _settle_start(self, managed):
        # 启动已提交但等待被取消，先确认迟到进程，供账号收尾决定是否关闭。
        self._late_until = asyncio.get_running_loop().time() + _LATE_SECONDS
        while True:
            identity = await self._sync()
            if identity:
                self._late_until = 0
                if managed:
                    self._target = identity
                return
            if not self._late():
                self._client_exited()
                return
            await asyncio.sleep(0.5)

    async def _launch(self, uid, ticket):
        async with self._access(uid, ticket) as identity:
            if not identity:
                if self._late():
                    raise RuntimeError("上次启动尚未确认，请等待客户端出现或清理后重试")
                info = self.config.info
                target = await asyncio.to_thread(
                    installation, self.path, info.launcher_path, info.channel
                )
                with _startup_guard(target):
                    identity = await self._sync()
                    if not identity:
                        if self._display.region_pending:
                            try:
                                self._display.restore()
                            finally:
                                self._display.release()
                        identity = await self._drive_launcher(
                            target, apply_display=ticket is not TRIGGER_TICKET
                        )
            self._late_until = 0
            if ticket is not TRIGGER_TICKET:
                self._target = identity
            await wait_process_window_ready(
                ProcessInfo(pid=identity[0], exe=str(self.path)), 300
            )
            await asyncio.to_thread(_game_window, self.path, identity, visible=True)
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
            if action == "close":
                await asyncio.to_thread(_request_close, self.path, identity)
                try:
                    async with asyncio.timeout(60):
                        # 只对原进程发一次关闭请求，窗口消失后继续等进程退出。
                        while (current := await self._sync()) is not None:
                            if current != identity:
                                raise RuntimeError("游戏进程已经改变")
                            await asyncio.sleep(0.2)
                except TimeoutError as exc:
                    raise RuntimeError("等待游戏退出超时") from exc
                self._client_exited()
                return
            hwnd = await asyncio.to_thread(_game_window, self.path, identity)
            commands = {
                "show": win32con.SW_RESTORE,
                "hide": win32con.SW_HIDE,
                "minimize": win32con.SW_MINIMIZE,
                "maximize": win32con.SW_MAXIMIZE,
            }
            win32gui.ShowWindow(hwnd, commands[action])
            if (
                action == "maximize"
                and win32gui.GetWindowPlacement(hwnd)[1] != win32con.SW_SHOWMAXIMIZED
            ):
                raise RuntimeError("无法最大化游戏窗口")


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
