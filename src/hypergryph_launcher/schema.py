"""鹰角启动器游戏配置与设备配置。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Literal

from auto_mas_core import (
    STANDARD_BLOCKED_DIRS,
    TRIGGER_TICKET,
    DualKeyCollection,
    ExecutablePath,
    GameDeviceEntry,
    GameEntry,
    LockTicket,
    TagItem,
    Trigger,
    UiVisibility,
    collection,
    config_manager,
    path_policy,
    trigger,
    trigger_field,
    ui,
    ui_visibility,
    virtual_field,
)
from auto_mas_core import __version__ as sdk_version
from auto_mas_core.host.core import GameManager
from pydantic import Field, StrictStr, field_validator

from .installation import (
    Channel,
    Installation,
    check_launcher,
    installation,
    launcher_entry,
)

# 宿主升级旧 MaaEnd 配置时用 client 绑定终末地。编号与设备 UUID 一起保留。
CLIENT_FIELDS = {"client": "path", "arknights": "arknights_path"}
CLIENT_TITLES = {"client": "明日方舟：终末地", "arknights": "明日方舟"}
ClientExecutable = Annotated[
    Path | None,
    path_policy(kind="file", extensions=("exe",), blocked_dirs=STANDARD_BLOCKED_DIRS),
]
ClientPath = Annotated[ClientExecutable, ui(span=24, format="optional")]


class EndfieldDevice(GameDeviceEntry):
    """一个配置目标的稳定设备身份，进程退出后仍保留。"""

    class Info(GameDeviceEntry.Info):
        index: Annotated[StrictStr, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="client", description="客户端设备编号"
        )
        # 清空后仅供核对卸载记录和恢复原显示设置，不能拿来启动游戏。
        previous_path: Annotated[ClientExecutable, ui(visibility=UiVisibility.HIDE)] = (
            None
        )

    info: Info = Field(default_factory=Info)  # pyright: ignore[reportIncompatibleVariableOverride]

    class Action(GameDeviceEntry.Action):
        # 自更新、长补丁和就绪检查各有自己的超时，不能被普通操作的 15 分钟上限截断。
        open: Trigger = trigger(timeout=9000, description="启动")
        update_game: Trigger = trigger(timeout=8400, description="更新游戏")

    action: Annotated[Action, ui(visibility=lambda entry: entry._vis_actions())] = (
        Field(default_factory=Action)
    )

    @ui_visibility("action.update_game")
    def _update_visibility(self) -> UiVisibility:
        game = self._game
        if (
            not game
            or game._game_control is None
            or not self._control.can_update_game(self.uid)
        ):
            return UiVisibility.HIDE
        if self._control.device_usage(self.uid) is not None:
            return UiVisibility.DISABLE
        return self._vis_actions()

    @trigger_field("action.update_game")
    async def update_game(self) -> None:
        await self._control.update_game(self.uid, ticket=TRIGGER_TICKET)

    @virtual_field("ui.recovery_pending")
    def _get_recovery_pending(self) -> bool:
        return bool(
            self.info.index == "client"
            and self._game
            and self._game._game_control
            and self._control.recovery_pending
        )


class EndfieldGame(GameEntry):
    class Info(GameEntry.Info):
        concurrent_execution: Annotated[bool, ui(visibility=UiVisibility.HIDE)] = False

        @field_validator("concurrent_execution", mode="before")
        @classmethod
        def force_serial(cls, value):
            # 包括旧配置、导入和分身快照，游戏与启动器共用桌面资源。
            return False

        type: Annotated[Literal["client"], ui(visibility=UiVisibility.HIDE)] = "client"
        channel: Annotated[Channel, ui(span=24)] = Field(
            default="CN", description="发行渠道"
        )
        launcher_path: Annotated[ExecutablePath, ui(span=24)] = Field(
            default=None, description="鹰角启动器"
        )
        # 分开记录路径。保留原字段供宿主升级、分身快照和旧版 MaaEnd 使用。
        path: ClientPath = Field(default=None, description="终末地客户端")
        arknights_path: ClientPath = Field(default=None, description="明日方舟客户端")
        # 确定的启动器配置目录标识（32 位十六进制），用于再次刷新时读取同一份配置。
        config_id: Annotated[str | None, ui(visibility=UiVisibility.HIDE)] = Field(
            default=None, description="启动器配置标识"
        )

        @field_validator("path")
        @classmethod
        def validate_client(cls, path):
            if path and path.name.lower() != "endfield.exe":
                raise ValueError("请选择终末地客户端 Endfield.exe")
            return path

        @field_validator("arknights_path")
        @classmethod
        def validate_arknights(cls, path):
            if path and path.name.lower() != "arknights.exe":
                raise ValueError("请选择明日方舟客户端 Arknights.exe")
            return path

        @field_validator("launcher_path", mode="before")
        @classmethod
        def normalize_launcher(cls, path):
            if not path:
                return None
            return launcher_entry(Path(path))

    info: Info = Field(default_factory=Info)
    devices: DualKeyCollection[EndfieldDevice] = collection(
        EndfieldDevice, collection_type=DualKeyCollection
    )

    # 已发行 b4/b5 的设备菜单只渲染固定动作。提高最低宿主版本后移除这两个转发入口。
    if sdk_version.partition(".dev")[0] in {"5.10.0b4", "5.10.0b5"}:

        class Action(GameEntry.Action):
            update_game: Trigger = trigger(timeout=8400, description="更新终末地")
            update_arknights: Trigger = trigger(
                timeout=8400, description="更新明日方舟"
            )

        action: Annotated[Action, ui(visibility=lambda entry: entry._vis_actions())] = (
            Field(default_factory=Action)
        )

        @ui_visibility("action.update_game")
        def _legacy_endfield(self) -> UiVisibility:
            device = self.devices.get("client")
            return device._update_visibility() if device else UiVisibility.HIDE

        @ui_visibility("action.update_arknights")
        def _legacy_arknights(self) -> UiVisibility:
            device = self.devices.get("arknights")
            return device._update_visibility() if device else UiVisibility.HIDE

        @trigger_field("action.update_game")
        async def update_game(self) -> None:
            await self.devices["client"].update_game()

        @trigger_field("action.update_arknights")
        async def update_arknights(self) -> None:
            await self.devices["arknights"].update_game()

    async def check_installation(self, changed=None) -> None:
        # 暂存值只对提交任务可见。先在本任务取值再在线程里检查安装。
        info = self.info
        launcher = info.launcher_path
        if not (launcher or info.path or info.arknights_path):
            raise ValueError("请选择鹰角启动器或已安装的游戏客户端")
        for field in CLIENT_FIELDS.values():
            if changed in CLIENT_FIELDS.values() and changed != field:
                continue
            path = getattr(info, field)
            if path:
                target = await asyncio.to_thread(
                    installation, path, launcher, info.channel, info.config_id
                )
                launcher = target.launcher
        if launcher and not (info.path or info.arknights_path):
            await asyncio.to_thread(
                check_launcher, launcher, info.channel, info.config_id
            )
        if self.parent is not None:
            for other in self.parent.values():
                if not isinstance(other, EndfieldGame) or other.uid == self.uid:
                    continue
                if launcher and other.info.launcher_path == launcher:
                    raise ValueError("该启动器已添加，请在已有实例中刷新设备")
                if (
                    info.arknights_path
                    and other.info.arknights_path == info.arknights_path
                ):
                    raise ValueError("明日方舟客户端已由其他启动器实例使用")
        if launcher and not self.info.launcher_path:
            self.info.launcher_path = launcher
            await self.commit()

    async def save_location(self, target: Installation) -> None:
        """只修改原实例的路径，交给配置框架校验、通知和持久化。"""
        field = "arknights_path" if target.game == "arknights" else "path"
        fields = {field: target.client}
        if target.launcher and not self.info.launcher_path:
            fields["launcher_path"] = target.launcher
        if target.config_id and target.config_id != self.info.config_id:
            fields["config_id"] = target.config_id
        change = type(self).model_validate({"info": fields})
        if getattr(change.info, field) != target.client:
            raise ValueError("新游戏目录不符合路径要求")
        ticket = await self.try_lock_x(cascade=False)
        if ticket is None:
            raise ValueError("游戏配置正在使用，无法更新安装目录")
        try:
            async with config_manager.transaction():
                if self.parent is not None and GameManager.existing_installation(
                    change, exclude=self.uid
                ):
                    raise ValueError("新目录已由其他游戏实例使用")
                await self.update(change, check_visibility=False)
        finally:
            await self.unlock(ticket)

    async def lock_s(self, *, cascade: bool = True) -> LockTicket:
        # 宿主订阅使用非级联只读锁，分身拿到的是加锁后的快照。路径修复必须早于两者。
        if (
            not cascade
            and not self.is_locked
            and self._game_control is not None
            and self.devices
        ):
            await self._control.prepare_subscription()
        return await super().lock_s(cascade=cascade)

    @virtual_field("ui.tag")
    def compute_tag(self) -> TagItem | None:
        if self._game_control is None:
            return None
        snapshot = self._control.maintenance_snapshot
        if not snapshot:
            return None
        update = snapshot["update"]
        state = update["state"]
        if state == "running" and (percent := snapshot["progress"].get("percent")):
            return TagItem(text=percent, color="blue")
        key = update.get("result") or state
        color = {
            "running": "blue",
            "failed": "red",
            "cancelled": "gray",
        }.get(key, "green")
        return TagItem(
            text=f"plugins.hypergryph_launcher.panel.maintenance.{key}", color=color
        )


async def check_path_change(sender, event):
    if (
        event.field in ("path", "arknights_path", "launcher_path", "channel")
        and event.value != event.old_value
    ):
        if (
            event.field == "channel"
            and event.old_value is not None
            and event.value != event.old_value
        ):
            # 渠道与已确认的安装/配置绑定，已创建的实例不能换渠道。
            raise ValueError("发行渠道已确定，不能直接更改；请重新添加游戏")
        await sender.check_installation(event.field)
        for index, field in CLIENT_FIELDS.items():
            if event.field == field and index in sender.devices:
                device = sender.devices[index]
                previous = None if event.value else event.old_value
                if device.info.previous_path != previous:
                    device.info.previous_path = previous
                    await device.commit()


GAME_TYPE_KEY = "hypergryph_launcher"
