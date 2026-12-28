"""鹰角启动器游戏配置与设备配置。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Literal

from auto_mas_core import (
    STANDARD_BLOCKED_DIRS,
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
    trigger_field,
    ui,
    ui_visibility,
    virtual_field,
)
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

    class Action(GameEntry.Action):
        check_update: Trigger = Field(default=None, description="检查启动器更新")
        update: Trigger = Field(default=None, description="更新启动器")
        update_game: Trigger = Field(default=None, description="只更新终末地")
        update_arknights: Trigger = Field(default=None, description="只更新明日方舟")

    info: Info = Field(default_factory=Info)
    action: Annotated[Action, ui(visibility=lambda entry: entry._vis_actions())] = (
        Field(default_factory=Action)
    )
    devices: DualKeyCollection[EndfieldDevice] = collection(
        EndfieldDevice, collection_type=DualKeyCollection
    )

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
                    installation, path, launcher, info.channel
                )
                launcher = target.launcher
        if launcher and not (info.path or info.arknights_path):
            await asyncio.to_thread(check_launcher, launcher, info.channel)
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
                await self.update(change)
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
            "available": "orange",
            "failed": "red",
            "cancelled": "gray",
        }.get(key, "green")
        return TagItem(
            text=f"plugins.hypergryph_launcher.panel.maintenance.{key}", color=color
        )

    @ui_visibility("action.check_update")
    def _launcher_visibility(self) -> UiVisibility:
        if not self.info.launcher_path or self.info.channel == "Steam":
            return UiVisibility.HIDE
        return self._vis_actions()

    @ui_visibility("action.update")
    def _launcher_update_visibility(self) -> UiVisibility:
        return self._launcher_visibility()

    @trigger_field("action.check_update")
    async def check_update(self) -> None:
        await self._control.maintenance("check_update")

    @trigger_field("action.update")
    async def update_launcher(self) -> None:
        await self._control.maintenance("update")

    @ui_visibility("action.update_game")
    def _update_visibility(self) -> UiVisibility:
        return (
            UiVisibility.HIDE
            if self.info.channel == "Steam" or "client" not in self.devices
            else self._vis_actions()
        )

    @trigger_field("action.update_game")
    async def update_game(self) -> None:
        await self._control.maintenance("update_game")

    @ui_visibility("action.update_arknights")
    def _arknights_update_visibility(self) -> UiVisibility:
        return self._vis_actions() if "arknights" in self.devices else UiVisibility.HIDE

    @trigger_field("action.update_arknights")
    async def update_arknights(self) -> None:
        await self._control.maintenance("update_arknights")


@EndfieldGame.connect(phase="runtime", group="info")
async def check_path_change(sender, event):
    if (
        event.field in ("path", "arknights_path", "launcher_path", "channel")
        and event.value != event.old_value
    ):
        await sender.check_installation(event.field)
        for index, field in CLIENT_FIELDS.items():
            if event.field == field and index in sender.devices:
                device = sender.devices[index]
                previous = None if event.value else event.old_value
                if device.info.previous_path != previous:
                    device.info.previous_path = previous
                    await device.commit()


GAME_TYPE_KEY = "hypergryph_launcher"
