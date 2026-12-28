#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of the
#   License, or (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

# AUTO-MAS Team 原实现  https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/blob/ac9a62ee8f6a42c8f477a7b66a855b01730e2e5d/src/auto_mas_maaend_adapter/tools/launcher_start.py
# 移植部分依照 GNU AGPL v3，以下署名适用于这些部分。
# MaaEnd/MaaEnd · MaaEnd contributors · v3.6.0
# https://github.com/MaaEnd/MaaEnd/blob/ff1501dfaa2091b6b43c6a7e5e98c52a7bad836d/agent/go-service/pretask/launchgamepc/launchgamepc.go
# https://github.com/MaaEnd/MaaEnd/blob/ff1501dfaa2091b6b43c6a7e5e98c52a7bad836d/LICENSE
# https://github.com/MaaEnd/MaaEnd/blob/ff1501dfaa2091b6b43c6a7e5e98c52a7bad836d/assets/resource/pipeline/GameLauncher.json
# 2026-12-19  OpenAI Codex  将上游唤醒、选择游戏、更新和启动流程移植为 Python，限定安装和会话，支持取消及只更新。

"""鹰角启动器的定向窗口读写。使用当前安装提供的图标，不随包分发游戏资源。"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from auto_mas_core.host import utils_common_game_window as window
from auto_mas_core.utils import get_logger
from PIL import Image

from .installation import Installation, verify

if sys.platform == "win32":
    import win32con
    import win32gui
    import win32process


# 上游 GameLauncher.json 按 720p 定义区域，点击时映射回同一窗口的客户区。
SIZE = (1280, 720)


def _executable(pid, entry):
    name = window.process_exe(pid)
    if not name:
        return None
    exe = Path(name).resolve()
    if exe == entry or (
        exe.name.casefold() in {"games.exe", "launcher.exe"}
        and exe.parent.parent == entry.parent
        and re.fullmatch(r"[0-9]+(?:[.][0-9]+)+", exe.parent.name)
    ):
        return exe
    return None


def locate(target: Installation):
    """标题按 MaaEnd 区分渠道。B 服和 TapTap 同名，还必须核实当前安装。"""
    entry = target.launcher
    if entry is None:
        return None
    matches = []

    def collect(hwnd, _):
        if (
            win32gui.IsWindowVisible(hwnd)
            and win32gui.GetWindowText(hwnd) == target.title
            and re.fullmatch(r"Qt\d+QWindowIcon", win32gui.GetClassName(hwnd))
        ):
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            exe = _executable(pid, entry)
            if exe:
                matches.append(Target(hwnd, pid, exe, target))
        return True

    win32gui.EnumWindows(collect, None)
    if len(matches) > 1:
        raise RuntimeError("当前安装存在多个鹰角启动器窗口，请先确认目标")
    return matches[0] if matches else None


def selected_game(frame, tab):
    """匹配图标四边的窄亮描边，避免把整块高亮或图标本身当成选中框。"""
    x, y, w, h = tab
    gray = cv2.cvtColor(
        frame[y - 16 : y + h + 16, x - 16 : x + w + 16], cv2.COLOR_BGR2GRAY
    )
    # 图标匹配已内缩 5px。从外侧往内检查描边及其与图标之间的暗间隙。
    for axis in (gray, gray.T):
        center = axis[:, 22:-22]
        for edge in (center[:10], center[-10:][::-1]):
            line = edge.mean(axis=1)
            # 国服 1.7.4 的暗态描边最弱处约比两侧高 56 级，缩放后仍须四边都有峰值。
            if line[3:8].max() - max(line[:3].mean(), line[8:10].min()) < 48:
                return False
    return True


@dataclass(frozen=True)
class Target:
    hwnd: int
    pid: int
    exe: Path
    installation: Installation

    def wake(self, pause):
        verify(self.exe, self.installation.channel)
        window.activate_window(self.hwnd, label="鹰角启动器", pause=pause)
        pause(5)  # 上游在首次绑定和自更新重绑后等待 Qt 完成首帧绘制。
        # 与当前窗口所属的启动器版本绑定，自更新后重新取图标。
        path = self.exe.parent / "res" / "icons" / f"{self.installation.game}.ico"
        if not path.is_file():
            raise RuntimeError("当前鹰角启动器缺少对应图标，无法安全选择游戏")
        with Image.open(path) as image:
            return cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)

    def request_close(self):
        """手动检查结束后只关最后确认的窗口，退出或驻留托盘交给启动器。"""
        try:
            if locate(self.installation) == self:
                win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)
        except (OSError, RuntimeError, win32gui.error):
            # 关闭是尽力而为的收尾，不影响已确认的游戏更新结果。
            get_logger("鹰角启动器").warning(
                "未能请求关闭鹰角启动器窗口", exc_info=True
            )

    def _capture(self):
        # 静态窗口重绘后，复用的 MFW FramePool 可能一直返回上一次缓存。
        # 每次独立取帧。点击只复用刚完成复核的控制器和原始尺寸。
        from maa.controller import Win32Controller
        from maa.define import MaaWin32InputMethodEnum, MaaWin32ScreencapMethodEnum

        controller = Win32Controller(
            hWnd=self.hwnd,
            screencap_method=MaaWin32ScreencapMethodEnum.FramePool,
            mouse_method=MaaWin32InputMethodEnum.SendMessage,
            keyboard_method=MaaWin32InputMethodEnum.SendMessage,
        )
        if not controller.set_screenshot_use_raw_size(enable=True):
            raise RuntimeError("无法设置 MFW 启动器截图尺寸")
        if not controller.post_connection().wait().succeeded:
            raise RuntimeError("MFW 无法连接鹰角启动器窗口")
        if not controller.post_screencap().wait().succeeded:
            raise TimeoutError("MFW 无法获取鹰角启动器画面")
        frame = controller.cached_image
        if frame is None or not frame.size:
            raise RuntimeError("鹰角启动器截图为空")
        scaled = cv2.resize(frame, SIZE, interpolation=cv2.INTER_AREA)
        return controller, scaled, frame.shape[:2]

    def capture(self):
        return self._capture()[1]

    def click(self, frame, box, stop, *, tab=None):
        """再次确认窗口和命中区域后定向发送，绝不操作桌面鼠标。"""
        if (
            stop.is_set()
            or locate(self.installation) != self
            or win32gui.IsIconic(self.hwnd)
        ):
            raise RuntimeError("鹰角启动器窗口已改变")
        x, y, w, h = box
        controller, current, (height, width) = self._capture()
        if tab is not None:
            tx, ty, tw, th = tab
            region = (slice(ty, ty + th), slice(tx, tx + tw))
            if (
                not selected_game(current, tab)
                or cv2.absdiff(current[region], frame[region]).mean() > 12
            ):
                raise RuntimeError("选中的游戏已改变，请重新确认游戏")
        # 拒绝在识别期间已改变的按钮或弹窗上执行旧操作。
        delta = cv2.absdiff(current[y : y + h, x : x + w], frame[y : y + h, x : x + w])
        if not delta.size or delta.mean() > 12:
            raise RuntimeError("启动器操作目标已改变，请重新确认")
        # 坐标取自刚复核的原始帧，避免 Windows 的 DPI 虚拟化导致偏移。
        point = (
            round((x + w / 2) * width / SIZE[0]),
            round((y + h / 2) * height / SIZE[1]),
        )
        if (
            stop.is_set()
            or locate(self.installation) != self
            or win32gui.IsIconic(self.hwnd)
        ):
            raise RuntimeError("操作已停止或启动器已更换窗口")
        if not controller.post_click(*point).wait().succeeded:
            raise RuntimeError("MFW 启动器点击失败")
