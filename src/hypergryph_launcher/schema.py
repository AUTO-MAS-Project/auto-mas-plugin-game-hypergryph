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
    Trigger,
    UiVisibility,
    collection,
    path_policy,
    trigger_field,
    ui,
    ui_visibility,
    virtual_field,
)
from pydantic import Field, StrictStr, field_validator

from .installation import Channel, installation, launcher_entry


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
            await asyncio.to_thread(
                installation, self.info.path, self.info.launcher_path, self.info.channel
            )

    @ui_visibility("action.update_game")
    def _update_visibility(self) -> UiVisibility:
        return (
            UiVisibility.HIDE if self.info.channel == "Steam" else self._vis_actions()
        )

    @trigger_field("action.update_game")
    async def update_game(self) -> None:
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
