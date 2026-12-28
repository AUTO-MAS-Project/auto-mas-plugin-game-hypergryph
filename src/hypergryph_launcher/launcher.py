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

# MaaEnd/MaaEnd · MaaEnd contributors · v3.8.0-beta.2（GNU AGPL v3）
# https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/LICENSE
# https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/agent/go-service/pretask/launchgamepc/launchurl_windows.go
# https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/assets/resource/pipeline/GameLauncher.json
# 2026-12-28  OpenAI Codex  移植平台链接分流、多语言识别及按渠道重绑窗口。Epic 委托桌面外壳打开。

"""鹰角启动器流程。绑定安装独立运行，不调用 MaaEnd 或控制游戏内登录。"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import time
from functools import partial
from pathlib import Path
from threading import Event

import cv2
from auto_mas_core.host import tools_error_screenshot as _tool_error_screenshot
from auto_mas_core.host import tools_ocr as _tool_ocr
from auto_mas_core.utils import get_logger
from PIL import Image

from .installation import Installation, LauncherInstallation
from .launcher_window import locate, selected_game

logger = get_logger("鹰角启动器")

_ACTION = (960, 520, 1280, 720)
_INSTALL_PHASES = (
    "正在下载",
    "正在下載",
    "下载中",
    "下載中",
    "暂停下载",
    "暫停下載",
    "解压中",
    "解壓中",
    "安装中",
    "安裝中",
    "校验中",
    "校驗中",
    "downloading",
    "unpacking",
    "installing",
    "verifying",
)
_PROGRESS = re.compile(r"\d+(?:\.\d+)?\s*(?:%|[KMGT]B)(?!\s*/\s*s)", re.IGNORECASE)


class _LaunchCancelled(Exception):
    pass


def _pause(seconds, stop):
    if stop.wait(seconds):
        raise _LaunchCancelled()


def _icon(frame, template):
    """在上游左栏区域匹配本机图标，排除圆角和选中边框。"""
    sidebar = frame[60:660, 20:120]
    best = 0.83
    box = None
    for size in (46, 40, 44, 48, 52):
        icon = cv2.resize(template, (size, size), interpolation=cv2.INTER_AREA)
        result = cv2.matchTemplate(sidebar, icon[5:-5, 5:-5], cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(result)
        if score > best:
            best = score
            box = (x + 20, y + 60, size - 10, size - 10)
    return box


def _yellow(frame):
    """只接受动作区内连通的黄色按钮底，排除零散高亮和新闻。"""
    mask = cv2.inRange(frame[520:, 960:], (0, 240, 240), (100, 255, 255))
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    for x, y, w, h, area in stats[1:]:
        if area >= 4000:
            return int(x) + 960, int(y) + 520, int(w), int(h)
    return None


def _text(items, *labels, within=None):
    for text, box in items:
        if text.strip().casefold() not in labels:
            continue
        if within is None:
            return box
        left, top, w, h = within
        x, y, width, height = box
        if left <= x + width / 2 <= left + w and top <= y + height / 2 <= top + h:
            return box
    return None


def _started(items):
    return (
        _text(items, "游戏中", "游戏运行中", "运行中", "遊戲中", "running") is not None
    )


def _progress(items):
    text = " ".join(label for label, _ in items)
    phase = next((s for s in _INSTALL_PHASES if s in text.casefold()), None)
    return phase, tuple(_PROGRESS.findall(text))


def _open_platform(install: Installation):
    url = install.profile.launch_url
    if install.channel == "Epic":
        # Epic 的 WebView2 需要桌面用户权限。交给 Explorer，避免继承 MAS 的提权。
        try:
            subprocess.Popen(
                [str(Path(os.environ["SystemRoot"]) / "explorer.exe"), url]
            )
            return
        except OSError:
            logger.warning("无法通过桌面外壳打开 Epic，改用系统协议处理程序")
    os.startfile(url)


def _launcher_home(frame):
    """只用已知的主界面状态确认没有更新提示，未知弹窗、黑屏和空白帧都不能算成功。"""
    actions = _tool_ocr.ocr_image(frame, _ACTION)
    button = _yellow(frame)
    return (
        _started(actions)
        or _progress(actions)[0]
        or (
            button
            and _text(
                actions,
                "开始游戏",
                "開始遊戲",
                "play",
                "更新游戏",
                "更新遊戲",
                "update game",
                "下载游戏",
                "下載遊戲",
                "获取游戏",
                "獲取遊戲",
                "安装游戏",
                "安裝遊戲",
                "download",
                "get game",
                "install",
                "update",
                within=button,
            )
        )
    )


def _drive(
    install: Installation | LauncherInstallation,
    update_only,
    start,
    client,
    stop,
    *,
    check_only=False,
    report=None,
):
    target = None
    frame = None
    icon = None
    started = time.monotonic()
    deadline = started + 300
    updating = awaiting_confirmation = launched = False
    patch_target = None
    selected = progress = None
    last_progress = started
    phase = "打开启动器"
    launcher_only = isinstance(install, LauncherInstallation)
    game = "明日方舟" if not launcher_only and install.game == "arknights" else "终末地"
    home_seen = False
    try:
        _pause(0, stop)
        path = install.launcher
        if path is None:
            # Steam 直接拉起客户端，仍经 start 应用显示设置并由控制器等待目标窗口。
            if update_only:
                raise RuntimeError("Steam 版请通过 Steam 更新游戏")
            if not client():
                start(partial(_open_platform, install))
            return
        if not launcher_only and not update_only and install.profile.launch_url:
            _open_platform(install)
        elif not locate(install):
            # 平台链接可能连带唤起游戏，维护时只复用平台已打开的启动器。
            if install.channel in ("TapTap", "Epic"):
                raise RuntimeError(f"请从 {install.channel} 打开启动器后再检查更新")
            _pause(0, stop)
            subprocess.Popen([str(path)], cwd=path.parent)
        while time.monotonic() < deadline:
            _pause(0, stop)
            if not launcher_only and client():
                if update_only:
                    raise RuntimeError("游戏正在运行，不能单独更新")
                return
            if updating and time.monotonic() - last_progress > 300:
                raise RuntimeError("游戏更新长时间未取得进展，请检查启动器")
            window = locate(install)
            if not window:
                target = frame = None
                _pause(1, stop)
                continue
            if window != target:
                if launched:
                    _pause(1, stop)
                    continue
                target = window
                frame = selected = None
                icon = target.wake(lambda t: _pause(t, stop))
                home_seen = False
                if report:
                    version = target.exe.parent.name
                    report(
                        phase="launcher",
                        version=version
                        if re.fullmatch(r"\d+(?:\.\d+)+", version)
                        else None,
                    )
                if not updating:
                    phase = "检查启动器" if launcher_only else f"确认{game}"
                    deadline = min(deadline, time.monotonic() + 120)
            try:
                frame = target.capture()
            except TimeoutError:
                if not launched:
                    raise
                # 游戏加载时启动器可能暂时不响应；已点过开始，继续等客户端进程。
                _pause(1, stop)
                continue
            if frame.max() <= 10:
                _pause(1, stop)
                continue
            if launched:
                # 只确认精确的显卡提示。不重复启动，不接受通用的“确定”。
                notices = _tool_ocr.ocr_image(frame, (320, 180, 960, 525))
                ignore = _text(
                    notices, "忽略并继续", "忽略並繼續", within=(360, 405, 320, 95)
                )
                if ignore and any(
                    ("驱动" in t and "显卡" in t) or ("驅動" in t and "顯卡" in t)
                    for t, _ in notices
                ):
                    target.click(frame, ignore, stop)
                    return
                if _text(
                    notices,
                    "系统提示",
                    "系統提示",
                    "系统通知",
                    "system notification",
                    "用户协议",
                    "使用者協議",
                    "用戶協議",
                    "user agreement",
                ):
                    raise RuntimeError("启动器提示需要人工处理")
                if _started(_tool_ocr.ocr_image(frame, _ACTION)):
                    return
                _pause(1, stop)
                continue

            notices = _tool_ocr.ocr_image(frame, (320, 170, 960, 530))
            if any(
                keyword in text.casefold()
                for text, _ in notices
                for keyword in (
                    "用户协议",
                    "隐私政策",
                    "使用者協議",
                    "用戶協議",
                    "隱私政策",
                    "user agreement",
                    "privacy policy",
                )
            ):
                raise RuntimeError("启动器协议需要人工确认")
            if target == patch_target:
                # 自更新已提交，旧窗口退出前不再操作它。
                _pause(1, stop)
                continue
            if _text(
                notices,
                "系统提示",
                "系統提示",
                "system notification",
                "systemnotification",
                "启动器版本更新",
                "启动器更新",
                "啟動器版本更新",
                "啟動器更新",
                "launcher update",
            ):
                update = _text(notices, "更新", "update", within=(620, 405, 240, 80))
                confirm = _text(
                    notices, "确认", "確認", "confirm", within=(640, 420, 220, 60)
                )
                if (
                    update
                    and patch_target is None
                    and not updating
                    and any(
                        "启动器" in t or "啟動器" in t or "launcher" in t.casefold()
                        for t, _ in notices
                    )
                ):
                    if check_only:
                        return "available"
                    if report:
                        report(phase="patching")
                    target.click(frame, update, stop)
                    phase = "启动器自更新"
                    deadline = time.monotonic() + 600
                    patch_target = target
                elif (
                    awaiting_confirmation
                    and confirm
                    and any(
                        term in t.casefold()
                        for t, _ in notices
                        for term in (
                            "所需空间",
                            "剩余空间",
                            "所需空間",
                            "剩餘空間",
                            "required space",
                            "available space",
                            "space required",
                        )
                    )
                ):
                    target.click(frame, confirm, stop)
                    awaiting_confirmation = False
                else:
                    raise RuntimeError("需要人工处理启动器提示")
                _pause(1, stop)
                continue

            if launcher_only:
                # 只检查启动器自己的提示，不选择游戏、不确认游戏补丁、不点击开始。
                visible = bool(_launcher_home(frame))
                if home_seen and visible:
                    return "updated" if patch_target else "no_prompt"
                home_seen = visible
                _pause(1, stop)
                continue
            tab = _icon(frame, icon)
            if not tab:
                if selected and not updating:
                    raise RuntimeError(f"无法确认选中的{game}，请重新检查启动器")
                _pause(1, stop)
                continue
            # 点击动画会放大图标，位置按中心判断。已选中时只复核，不再点击。
            x, y, width, height = tab
            center = (x + width / 2, y + height / 2)
            if selected is None:
                selected = center
                selection_frames = 3
                if not selected_game(frame, tab):
                    target.click(frame, tab, stop)
                _pause(0.6, stop)
                continue
            if any(abs(x - y) > 5 for x, y in zip(center, selected, strict=True)):
                raise RuntimeError(f"启动器游戏列表已改变，请重新确认{game}")
            if not selected_game(frame, tab):
                # 切页动画期间只复读，不重发点击。确认后若失去选中框立即停止。
                if selection_frames > 1:
                    selection_frames -= 1
                    _pause(0.6, stop)
                    continue
                raise RuntimeError(f"未能确认已选中{game}，请检查启动器")
            selection_frames = 0
            yellow = _yellow(frame)
            actions = _tool_ocr.ocr_image(frame, _ACTION)
            now = time.monotonic()
            if yellow and (
                button := _text(actions, "开始游戏", "開始遊戲", "play", within=yellow)
            ):
                if update_only:
                    logger.info("游戏更新完成" if updating else "游戏已是最新版本")
                    return "updated" if updating else "ready"
                _pause(0, stop)
                if client():
                    return
                phase = "开始游戏"
                start(partial(target.click, frame, button, stop, tab=tab))
                updating = False
                launched = True
                deadline = time.monotonic() + 300
                phase = "等待客户端启动反馈"
            elif (
                yellow
                and not updating
                and (
                    button := _text(
                        actions,
                        "更新游戏",
                        "更新遊戲",
                        "update game",
                        "update",
                        within=yellow,
                    )
                )
            ):
                phase = "更新游戏"
                target.click(frame, button, stop, tab=tab)
                if report:
                    report(phase="updating")
                updating = awaiting_confirmation = True
                last_progress = now
                deadline = now + 7200
            else:
                current = _progress(actions)
                if current[0]:
                    awaiting_confirmation = False
                    if not updating:
                        updating = True
                        deadline = now + 7200
                    if progress != current:
                        last_progress = now
                        progress = current
                        phase = current[0]
                        if report:
                            percent = next(
                                (value for value in current[1] if value.endswith("%")),
                                None,
                            )
                            report(phase=phase, percent=percent)
            _pause(1, stop)
        raise TimeoutError(f"{phase}超时，请检查 {install.channel} 启动器")
    except _LaunchCancelled:
        raise
    except Exception:
        logger.exception(f"{phase}失败，已用时 {time.monotonic() - started:.1f} 秒")
        if frame is not None:
            try:
                # 仅保存本轮目标窗口的操作区，排除桌面、个人头像和登录信息。
                _tool_error_screenshot.save_error_screenshot(
                    Image.fromarray(cv2.cvtColor(frame[520:, 960:], cv2.COLOR_BGR2RGB)),
                    "hypergryph",
                    "launcher-error",
                )
            except Exception:
                logger.exception("无法保存启动器错误截图")
        raise


async def drive(
    install: Installation | LauncherInstallation,
    update_only,
    start,
    client,
    *,
    check_only=False,
    report=None,
):
    stop = Event()
    options = {}
    if report:
        loop = asyncio.get_running_loop()

        def emit(**values):
            loop.call_soon_threadsafe(report, values)

        options["report"] = emit
    if check_only:
        options["check_only"] = True
    job = asyncio.create_task(
        asyncio.to_thread(_drive, install, update_only, start, client, stop, **options)
    )
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        stop.set()
        # 驱动线程响应停止后再交回控制权，重复取消也不让线程继续点击。
        finished = asyncio.gather(job, return_exceptions=True)
        while not finished.done():
            try:
                await asyncio.shield(finished)
            except asyncio.CancelledError:
                continue
        raise
