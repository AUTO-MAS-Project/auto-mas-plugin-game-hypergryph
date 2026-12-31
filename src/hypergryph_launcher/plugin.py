"""游戏适配登记；具体控制器资源由配置信号与插件生命周期配对释放。"""

import sys
from functools import partial

from auto_mas_core import Config, GameAdapterPlugin, GameTypeDecl, config_manager
from auto_mas_core.adapters.game import game_control_created
from auto_mas_core.utils import get_logger

from .control import EndfieldControl, search_installed
from .installation import resolve_installation
from .schema import GAME_TYPE_KEY, EndfieldDevice, EndfieldGame, check_path_change

logger = get_logger("游戏适配")


async def check_added_game(_sender, event):
    if isinstance(event.entry, EndfieldGame):
        await event.entry.check_installation()


class Plugin(GameAdapterPlugin):
    game_type_key = GAME_TYPE_KEY
    decl = GameTypeDecl(
        game_class=EndfieldGame,
        device_class=EndfieldDevice,
        control_class=EndfieldControl,
        search=search_installed,
        resolve_installation=resolve_installation,
    )

    async def pre_enable(self):
        if sys.platform != "win32":
            raise RuntimeError("此游戏适配仅支持 Windows")

    async def on_enable(self):
        self._controls = {}

        # 配置信号需在回调上记录解订信息，绑定方法本身不能附加属性。
        self._remove_receiver = partial(self.remove_control)
        game_control_created.connect(self.prepare_created_control, weak=False)
        # 分身首次挂载设备时也会导入配置类。路径校验只随宿主启用插件登记一次。
        EndfieldGame.connect(check_path_change, phase="runtime", group="info")
        Config.GameConfig.connect(check_added_game, phase="runtime", kind="add")
        Config.GameConfig.connect(self._remove_receiver, phase="runtime", kind="remove")
        for entry in self.instances():
            if entry._game_control is not None:
                await self.prepare_created_control(entry, control=entry._control)

    async def prepare_created_control(self, sender, *, control):
        if not isinstance(sender, EndfieldGame):
            return
        previous = self._controls.get(sender.uid)
        if previous is control:
            return

        async def rollback():
            if previous is None:
                self._controls.pop(sender.uid, None)
            else:
                self._controls[sender.uid] = previous
            await control.close_resources()

        async def complete():
            if previous is not None:
                await previous.close_resources()
            if self._controls.get(sender.uid) is not control:
                return
            try:
                await control.refresh()
            except Exception:
                logger.exception("游戏暂不可用，保留配置")

        async with config_manager.transaction():
            self._controls[sender.uid] = control
            config_manager.on_rollback(rollback)
            config_manager.on_commit(complete)

    async def remove_control(self, _sender, event):
        if not isinstance(event.entry, EndfieldGame):
            return
        control = self._controls.get(event.uid)
        if control is None:
            return

        async def complete():
            if self._controls.get(event.uid) is control:
                self._controls.pop(event.uid)
            await control.close_resources()

        config_manager.on_commit(complete)

    async def on_disable(self):
        await self.on_teardown()

    async def on_fail_cleanup(self, during, lifecycle_context, exc):
        await self.on_teardown()

    async def on_teardown(self):
        game_control_created.disconnect(self.prepare_created_control)
        EndfieldGame.disconnect(check_path_change, phase="runtime", group="info")
        Config.GameConfig.disconnect(check_added_game, phase="runtime", kind="add")
        if hasattr(self, "_remove_receiver"):
            Config.GameConfig.disconnect(
                self._remove_receiver, phase="runtime", kind="remove"
            )
        controls = getattr(self, "_controls", {})
        self._controls = {}
        for control in controls.values():
            try:
                await control.close_resources()
            except Exception:
                logger.exception("安装资源清理失败")
