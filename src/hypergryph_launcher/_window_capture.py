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

"""在独立进程中读取一帧启动器图像。此进程不发送输入、不启动游戏。"""

import ctypes
import sys
from contextlib import contextmanager

if sys.platform == "win32":
    import win32gui
    import win32process


@contextmanager
def physical_pixels():
    # 窗口截图取物理像素，客户区与消息坐标也必须在相同的 DPI 上下文中读取。
    switch = ctypes.windll.user32.SetThreadDpiAwarenessContext
    switch.argtypes = [ctypes.c_void_p]
    switch.restype = ctypes.c_void_p
    previous = switch(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    if not previous:
        raise ctypes.WinError()
    try:
        yield
    finally:
        switch(previous)


@physical_pixels()
def capture(hwnd: int, pid: int, width: int, height: int):
    if win32process.GetWindowThreadProcessId(hwnd)[1] != pid or win32gui.GetClientRect(
        hwnd
    ) != (0, 0, width, height):
        raise RuntimeError("截图前窗口已改变")
    dc = win32gui.GetDC(hwnd)
    try:
        memory = win32gui.CreateCompatibleDC(dc)
        try:
            bitmap = win32gui.CreateCompatibleBitmap(dc, width, height)
            try:
                old = win32gui.SelectObject(memory, bitmap)
                try:
                    if not ctypes.windll.user32.PrintWindow(
                        ctypes.c_void_p(hwnd), ctypes.c_void_p(memory), 3
                    ):
                        raise RuntimeError("无法读取启动器客户区")
                finally:
                    win32gui.SelectObject(memory, old)
                size = width * height * 4
                buf = ctypes.create_string_buffer(size)
                if (
                    ctypes.windll.gdi32.GetBitmapBits(
                        ctypes.c_void_p(int(bitmap)), size, buf
                    )
                    != size
                ):
                    raise RuntimeError("启动器图像不完整")
                return buf.raw
            finally:
                win32gui.DeleteObject(bitmap)
        finally:
            win32gui.DeleteDC(memory)
    finally:
        win32gui.ReleaseDC(hwnd, dc)


if __name__ == "__main__":
    sys.stdout.buffer.write(capture(*map(int, sys.argv[1:])))
