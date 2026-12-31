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

# 移植部分依照 GNU AGPL v3，以下署名适用于这些部分。
# MaaEnd/MaaEnd · MaaEnd contributors · v3.6.0
# https://github.com/MaaEnd/MaaEnd/blob/ff1501dfaa2091b6b43c6a7e5e98c52a7bad836d/agent/go-service/pkg/gamesetting/regedit_windows.go
# https://github.com/MaaEnd/MaaEnd/blob/ff1501dfaa2091b6b43c6a7e5e98c52a7bad836d/LICENSE
# 2026-12-19  OpenAI Codex  将窗口模式和按程序 HDR 转换为 Python，增加逐项备份和恢复


# MaaEnd/MaaEnd · MaaEnd contributors · v3.8.0-beta.2（GNU AGPL v3）
# https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/LICENSE
# https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/agent/go-service/pkg/gamesetting/regedit_windows.go
# 2026-12-28  OpenAI Codex  按上游区服选择显示设置路径。

"""仅操作明确请求的显示项。记录在同一 Windows 用户下跨重启保留。"""

import json
import os
import sys
from pathlib import Path

from auto_mas_core.utils import file_lock

from .installation import LAUNCHERS, Channel

if sys.platform == "win32":
    import winreg

GAME = r"Software\Hypergryph\Endfield"
GLOBAL_GAME = r"Software\Gryphline\Endfield"
GPU = r"Software\Microsoft\DirectX\UserGpuPreferences"
FIELDS = {
    "video_resolution_width_h583690364": "width",
    "video_resolution_height_h2517654917": "height",
    "Screenmanager Resolution Width_h182942802": "width",
    "Screenmanager Resolution Height_h2627697771": "height",
    "Screenmanager Fullscreen mode_h3630240806": 3,
    "video_full_screen_h1998742411": 0,
}


def validate(expect):
    if expect is None:
        return {}
    if not isinstance(expect, dict) or expect.keys() - {"resolution", "auto_hdr"}:
        raise ValueError("不支持的鹰角显示设置")
    if "auto_hdr" in expect and expect["auto_hdr"] not in ("Enable", "Disable"):
        raise ValueError("无效的 HDR 设置")
    if "resolution" in expect:
        r = expect["resolution"]
        if (
            not isinstance(r, dict)
            or r.get("mode") != "Window"
            or not all(
                type(r.get(axis)) is int and 0 < r[axis] <= 16384
                for axis in ("width", "height")
            )
        ):
            raise ValueError("终末地窗口分辨率无效")
    return expect


def _read(key, name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            value, kind = winreg.QueryValueEx(k, name)
    except FileNotFoundError:
        return None
    if kind != (winreg.REG_SZ if key == GPU else winreg.REG_DWORD):
        raise ValueError("显示设置类型不匹配，未覆盖原值")
    return value


def _write(key, name, value):
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE
    ) as k:
        if value is None:
            winreg.DeleteValue(k, name)
        else:
            winreg.SetValueEx(
                k, name, 0, winreg.REG_SZ if key == GPU else winreg.REG_DWORD, value
            )


def _hdr(old, mode):
    parts = [
        item
        for item in (old or "").split(";")
        if item and item.partition("=")[0].strip().casefold() != "autohdrenable"
    ]
    parts.append("AutoHDREnable=" + ("2097" if mode == "Enable" else "2096"))
    return ";".join(parts) + ";"


class Display:
    def __init__(self, path, channel: Channel = "CN"):
        self.channel = channel
        self.game = (
            GLOBAL_GAME if LAUNCHERS[channel].setting_region == "Global" else GAME
        )
        self.exe = str(path.resolve())
        self.enabled = path.name.casefold() == "endfield.exe"
        self.record = (
            Path(os.environ["LOCALAPPDATA"])
            / "AUTO-MAS"
            / "hypergryph_launcher"
            / ("display-global.json" if self.game == GLOBAL_GAME else "display.json")
        )
        self.lock = None

    @property
    def region_pending(self):
        return self.enabled and self.record.exists()

    @property
    def pending(self):
        if not self.region_pending:
            return False
        try:
            backup = json.loads(self.record.read_text(encoding="utf8"))
            return Path(backup["path"]) == Path(self.exe)
        except FileNotFoundError:
            return False
        except (OSError, ValueError, KeyError, TypeError):
            # 损坏的备份不能被覆盖，保留原有错误提示。
            return True

    def _acquire(self):
        if self.lock is None:
            self.record.parent.mkdir(exist_ok=True, parents=True)
            handle = self.record.with_suffix(".lock").open("a+b")
            try:
                file_lock.acquire(handle)
            except OSError as e:
                handle.close()
                raise RuntimeError("终末地显示设置正在被使用") from e
            self.lock = handle

    def release(self):
        if self.lock:
            handle, self.lock = self.lock, None
            try:
                file_lock.release(handle)
            finally:
                handle.close()

    def apply(self, expect):
        if not self.enabled or not validate(expect):
            return
        self._acquire()
        if self.region_pending:
            self.restore()
        changes = []
        if "resolution" in expect:
            for name, source in FIELDS.items():
                value = (
                    source if isinstance(source, int) else expect["resolution"][source]
                )
                changes.append((self.game, name, _read(self.game, name), value))
        if "auto_hdr" in expect:
            old = _read(GPU, self.exe)
            changes.append((GPU, self.exe, old, _hdr(old, expect["auto_hdr"])))
        changes = [row for row in changes if row[2] != row[3]]
        if not changes:
            return
        tmp = self.record.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"path": self.exe, "changes": changes}), encoding="utf8"
        )
        tmp.replace(self.record)
        try:
            for key, name, old, new in changes:
                if _read(key, name) != old:
                    raise RuntimeError("写入前显示设置已改变")
                _write(key, name, new)
        except Exception:
            self.restore()
            raise

    def restore(self):
        if not self.region_pending:
            return
        self._acquire()
        backup = json.loads(self.record.read_text(encoding="utf8"))
        if Path(backup["path"]) != Path(self.exe):
            raise RuntimeError("另一套终末地安装仍有显示设置待恢复")
        conflict = False
        for key, name, old, new in reversed(backup["changes"]):
            if not (
                key == self.game and name in FIELDS or key == GPU and name == self.exe
            ):
                raise ValueError("显示设置备份与安装不匹配")
            current = _read(key, name)
            if current == old:
                continue
            if current != new:
                conflict = True
                continue
            _write(key, name, old)
        if conflict:
            raise RuntimeError("检测到外部改动，已保留冲突项和原始显示设置备份")
        self.record.unlink()
