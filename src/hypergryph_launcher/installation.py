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

# AUTO-MAS Team 原实现  https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/blob/ac9a62ee8f6a42c8f477a7b66a855b01730e2e5d/src/auto_mas_maaend_adapter/tools/endfield_launcher.py
# 移植部分依照 GNU AGPL v3，以下署名适用于这些部分。
# MaaEnd/MaaEnd · MaaEnd contributors · v3.6.0
# https://github.com/MaaEnd/MaaEnd/blob/ff1501dfaa2091b6b43c6a7e5e98c52a7bad836d/agent/go-service/pretask/launchgamepc/launchgamepc.go
# https://github.com/MaaEnd/MaaEnd/blob/ff1501dfaa2091b6b43c6a7e5e98c52a7bad836d/LICENSE
# 2026-12-19  OpenAI Codex  移植国服安装登记发现，验证文件签名并限定同一安装


from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

if sys.platform == "win32":
    import winreg


def launcher_entry(path: Path) -> Path:
    path = path.resolve()
    if path.name.casefold() == "games.exe" and path.is_file():
        path = path.parent.parent / "Launcher.exe"
    if path.name.casefold() != "launcher.exe" or not path.is_file():
        raise ValueError("请选择鹰角启动器 Launcher.exe 或版本目录中的 Games.exe")
    return path


def registered_launchers():
    if sys.platform != "win32":
        return
    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\33a0a6296a20400d503c59ac0fd6341e"
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(root, uninstall, 0, winreg.KEY_READ | view) as key:
                    folder = winreg.QueryValueEx(key, "InstallLocation")[0]
                    if folder:
                        yield launcher_entry(Path(folder) / "Launcher.exe")
            except (OSError, ValueError):
                continue
    try:
        command = winreg.QueryValue(
            winreg.HKEY_CLASSES_ROOT,
            r"hypergryphlauncher-abYeZZ16BPluCFyT\shell\open\command",
        )
        match = re.match(
            r'^\s*"?(.+?\\Launcher\.exe)"?(?:\s|$)', command, re.IGNORECASE
        )
        if match:
            yield launcher_entry(Path(match[1]))
    except (OSError, ValueError):
        return


def verify(path: Path) -> None:
    shell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0"
    probe = subprocess.run(
        [
            str(shell / "powershell.exe"),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (
                "$ErrorActionPreference='Stop'; $s=Get-AuthenticodeSignature -LiteralPath $env:MAS_BINARY; "
                "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.GetNameInfo('SimpleName',$false) -ne 'Shanghai Hypergryph Network Technology Co., Ltd.') { exit 1 }"
            ),
        ],
        env={
            **os.environ,
            "MAS_BINARY": str(path),
            "PSModulePath": str(shell / "Modules"),
        },
        check=False,
        timeout=20,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if probe.returncode:
        raise ValueError(f"无法验证鹰角官方文件签名 {path.name}")


def installation_paths(
    path: Path | None, launcher: Path | None = None
) -> tuple[Path, Path]:
    if not path or path.name.casefold() != "endfield.exe" or not path.is_file():
        raise ValueError("请选择已安装的 Endfield.exe")
    path = path.resolve()
    roots = {p.parent for p in registered_launchers()}
    # 默认安装在 <启动器目录>\games 下时，优先按目录归属唯一绑定对应启动器；
    # 鹰角启动器也支持将客户端自定义安装到其他目录，此时允许关联已登记的国服启动器，
    # 未显式指定启动器时仅在系统存在唯一已登记启动器时自动匹配。
    owner = max(
        (root for root in roots if path.is_relative_to(root / "games")),
        key=lambda root: len(root.parts),
        default=None,
    )
    if launcher:
        launcher = launcher_entry(launcher)
        if launcher.parent not in roots or (
            owner is not None and launcher.parent != owner
        ):
            raise ValueError("无法确认该客户端与已登记的国服鹰角启动器属于同一安装")
        return path, launcher
    if owner is not None:
        return path, owner / "Launcher.exe"
    if len(roots) == 1:
        return path, next(iter(roots)) / "Launcher.exe"
    raise ValueError("无法确认该客户端与已登记的国服鹰角启动器属于同一安装")


def installation(path: Path | None, launcher: Path | None = None) -> tuple[Path, Path]:
    path, launcher = installation_paths(path, launcher)
    verify(launcher)
    verify(path)
    return path, launcher


def resolve_installation(raw: str) -> str | None:
    path = Path(raw.strip().strip('"')).resolve()
    try:
        entry = None
        if path.is_file() and path.name.casefold() in ("launcher.exe", "games.exe"):
            entry = launcher_entry(path)
            path = entry.parent
        if path.is_dir():
            matches = [
                item
                for item in (
                    path / "Endfield.exe",
                    *(path / "games").glob("*/Endfield.exe"),
                )
                if item.is_file()
            ]
            if len(matches) != 1:
                return None
            path = matches[0]
        return str(installation_paths(path, entry)[0])
    except (OSError, ValueError):
        return None
