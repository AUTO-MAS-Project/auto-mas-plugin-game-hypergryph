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

from .installation import Channel, Installation, installation, launcher_entry


class EndfieldDevice(GameDeviceEntry):
    """一个配置目标的稳定设备身份，进程退出后仍保留。"""

    class Info(GameDeviceEntry.Info):
        index: Annotated[StrictStr, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="client", description="客户端设备编号"
        )

    info: Info = Field(default_factory=Info)  # pyright: ignore[reportIncompatibleVariableOverride]

    @virtual_field("ui.recovery_pending")
    def _get_recovery_pending(self) -> bool:
        return bool(
            self._game and self._game._game_control and self._control.recovery_pending
        )


class EndfieldGame(GameEntry):
    class Info(GameEntry.Info):
        type: Annotated[Literal["client"], ui(visibility=UiVisibility.HIDE)] = "client"
        channel: Annotated[Channel, ui(span=24)] = Field(
            default="CN", description="发行渠道"
        )
        # 移动客户端后，旧路径即使已消失也要保留游戏标识，供控制器重新识别。
        path: Annotated[
            Path | None,
            path_policy(
                kind="file", extensions=("exe",), blocked_dirs=STANDARD_BLOCKED_DIRS
            ),
            ui(span=24),
        ] = Field(default=None, description="游戏客户端")
        launcher_path: Annotated[ExecutablePath, ui(span=24)] = Field(
            default=None, description="鹰角启动器"
        )

        @field_validator("path")
        @classmethod
        def validate_client(cls, path):
            if path and path.name.lower() not in ("endfield.exe", "arknights.exe"):
                raise ValueError("请选择 Endfield.exe 或 Arknights.exe")
            return path

        @field_validator("launcher_path", mode="before")
        @classmethod
        def normalize_launcher(cls, path):
            if not path:
                return None
            return launcher_entry(Path(path))

    class Action(GameEntry.Action):
        update_game: Trigger = Field(default=None, description="只更新游戏")

    info: Info = Field(default_factory=Info)
    action: Annotated[Action, ui(visibility=lambda entry: entry._vis_actions())] = (
        Field(default_factory=Action)
    )
    devices: DualKeyCollection[EndfieldDevice] = collection(
        EndfieldDevice, collection_type=DualKeyCollection
    )

    async def check_installation(self) -> None:
        if self.info.path or self.info.launcher_path:
            target = await asyncio.to_thread(
                installation, self.info.path, self.info.launcher_path, self.info.channel
            )
            if target.launcher and not self.info.launcher_path:
                self.info.launcher_path = target.launcher
                await self.commit()

    async def save_location(self, target: Installation) -> None:
        """只修改原实例的路径，交给配置框架校验、通知和持久化。"""
        fields = {"path": target.client}
        if target.launcher and not self.info.launcher_path:
            fields["launcher_path"] = target.launcher
        change = type(self).model_validate({"info": fields})
        if change.info.path != target.client:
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
            and self.info.path
        ):
            await self._control.prepare_subscription()
        return await super().lock_s(cascade=cascade)

    @ui_visibility("action.update_game")
    def _update_visibility(self) -> UiVisibility:
        return (
            UiVisibility.HIDE
            if self.info.channel == "Steam" or "client" not in self.devices
            else self._vis_actions()
        )

    @trigger_field("action.update_game")
    async def update_game(self) -> None:
        if "client" not in self.devices:
            raise ValueError("游戏尚未安装")
        await self._control.update_game(
            self.devices["client"].uid, ticket=TRIGGER_TICKET
        )


@EndfieldGame.connect(phase="runtime", group="info")
async def check_path_change(sender, event):
    if (
        event.field in ("path", "launcher_path", "channel")
        and event.value != event.old_value
    ):
        await sender.check_installation()


GAME_TYPE_KEY = "hypergryph_launcher"
