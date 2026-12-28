"""读取鹰角启动器在 LocalLow 下输出的配置记录。只保留安装对应关系。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

CLIENTS = {"endfield": "Endfield.exe", "arknights": "Arknights.exe"}
BILI_ARK = "Ae1Pa3Oi2PRHpLAP"
_UUID = r"([0-9a-fA-F]{32})"
# 仅接受启动器自身的结构化记录，不在任意一行中找路径。日志可能含其他用户信息。
_LINE = re.compile(
    rb"(?m)^\[[\d :.\/-]+\] \[info\] \[thread (\d+)\] "
    rb"((?:csc PrintConfig item:|clgu (?:enter|leave) ReadGameConfig |clgu leave UninstallGame |"
    rb"cgvm OnGameInstallPathChanged |cgv OnGameInstallPathChanged |cg OnGameInstallPathChanged, |"
    rb"cg OnGamePathSettingDlg_GamePathChanged, |cgv enter _TryUseOldDefGamePathForTaptapIfNeed, )"
    rb"[^\r\n]{0,8192})\r?\n"
)
_PROJECT = re.compile(r"strProjectName: *(\w+), .*?strGameUUID: *" + _UUID)
_CHANGE = re.compile(
    r"(?:strGameUUId|m_strUUID): *" + _UUID + r",? strGameInstallPath: *(.*)"
)
_MOVE = re.compile(
    r"m_strUUID: *" + _UUID + r", strOldGamePath:.*?, strNewGamePath: *(.*)"
)
_READ = re.compile(r"strEntry: *(\w+\.exe), .*?strGameUUID: *" + _UUID, re.IGNORECASE)
_UNINSTALL = re.compile(
    r"clgu leave UninstallGame strGameInstallPath: *(.*?), strLauncherTempDir:.*, bCancelUninstall:false$"
)


def local_path(raw: str) -> Path | None:
    """任何文件检查前排除网络、设备、相对路径与附加数据流。"""
    path = Path(raw)
    if (
        not path.is_absolute()
        or ".." in path.parts
        or "\0" in raw
        or (
            os.name == "nt"
            and (not re.match(r"^[a-zA-Z]:[\\/]", raw) or ":" in raw[2:])
        )
    ):
        return None
    return path


@dataclass(frozen=True)
class Profile:
    logs: Path
    code: str
    launcher: Path | None


def _tail(path: Path, size: int) -> bytes:
    with path.open("rb") as stream:
        stream.seek(max(0, os.fstat(stream.fileno()).st_size - size))
        return stream.read(size)


@lru_cache(maxsize=32)
def _profile(logs: Path, stamp: int, size: int) -> Profile | None:
    data = _tail(logs / "launcher.log", 2 << 20)
    codes = re.findall(rb"\] cca\. config: app_code: *(\w+),", data)
    starts = re.findall(
        rb"\] cha\. leave Startup strHgExeFullName: *([^\r\n]+?), strCmd:", data
    )
    entry = None
    if starts:
        games = local_path(starts[-1].decode())
        if (
            not games
            or games.name.lower() != "games.exe"
            or not re.fullmatch(r"\d+(?:\.\d+)+", games.parent.name)
        ):
            return None
        entry = games.parent.parent / "Launcher.exe"
    return Profile(logs, codes[-1].decode() if codes else "", entry)


def profiles():
    home = os.environ.get("USERPROFILE")
    if not home:
        return
    low = Path(home) / "AppData/LocalLow"
    for vendor in ("Hypergryph", "GRYPHLINK", "Gryphline"):
        for logs in (low / vendor).glob("*/logs"):
            if not re.fullmatch(_UUID, logs.parent.name):
                continue
            try:
                if not (logs / "launcher.log").exists():
                    yield Profile(logs, "", None)
                    continue
                stat = (logs / "launcher.log").stat()
                profile = _profile(logs, stat.st_mtime_ns, stat.st_size)
                if profile:
                    yield profile
            except (OSError, ValueError):
                continue


@lru_cache(maxsize=48)
def _records(file: Path, stamp: int, size: int):
    projects = {}
    changes = {}
    reads = {}
    last_folder = {}
    uninstalled = {}
    pending = {}
    taptap = False
    # 1.7.x 的单个文件约 20 MB。只缓存解析结果，不缓存日志内容。
    for match in _LINE.finditer(_tail(file, 24 << 20)):
        thread = match[1]
        line = match[2].decode(errors="replace")
        if line.startswith("csc "):
            if project := _PROJECT.search(line):
                projects[project[2].lower()] = project[1].lower()
        elif line.startswith("clgu enter "):
            pending[thread] = line.partition("strGameInstallPath:")[2].strip()
        elif line.startswith("clgu leave UninstallGame "):
            # 卸载回调只给目录。必须能和本次记录中同一游戏的安装位置对应。
            if done := _UNINSTALL.fullmatch(line):
                folder = local_path(done[1])
                for uid, previous in last_folder.items():
                    if folder and previous == folder:
                        changes[uid] = ""
                        uninstalled[uid] = folder
        elif line.startswith("clgu leave "):
            # 同一线程的本次读取成功并返回已知的程序名，才能作为目录依据。
            raw = pending.pop(thread, "")
            result = _READ.search(line)
            if not result or "bParseUninstallInfo:false" not in line:
                continue
            game = result[1][:-4].lower()
            uid = result[2].lower()
            if game in CLIENTS:
                projects.setdefault(uid, game)
                if raw:
                    reads[uid] = (game, raw)
                    # 同一日志中卸载后重新安装，可能只有新位置的成功读取，没有变更通知。
                    if changes.get(uid) == "":
                        changes.pop(uid)
                    if uid not in changes:
                        last_folder[uid] = local_path(raw)
                        uninstalled.pop(uid, None)
        elif line.startswith("cgv enter "):
            taptap = "bCn_Taptap:true" in line
        elif change := (
            _MOVE if line.startswith("cg OnGamePathSettingDlg") else _CHANGE
        ).search(line):
            uid, raw = change[1].lower(), change[2]
            changes[uid] = raw
            if raw:
                last_folder[uid] = local_path(raw)
                uninstalled.pop(uid, None)
    return projects, changes, reads, taptap, uninstalled


def game_paths(
    profile: Profile, *, single: bool = False
) -> tuple[dict[str, Path | None], bool, dict[str, Path]]:
    """变更通知优先于读取探测。空值也生效，不能复活已移走的旧副本。"""
    projects = {}
    changes = {}
    reads = {}
    uninstalled = {}
    taptap = False
    for i in range(11):
        file = profile.logs / (f"games.{i}.log" if i else "games.log")
        try:
            stat = file.stat()
            names, moves, found, tap, deleted = _records(
                file, stat.st_mtime_ns, stat.st_size
            )
        except OSError:
            continue
        taptap |= tap
        for uid, game in names.items():
            projects.setdefault(uid, game)
        # 同一文件中的变更比探测可靠。更早的轮转文件不能覆盖本次成功读取的配置。
        for uid, raw in moves.items():
            if uid not in reads and uid not in changes:
                changes[uid] = raw
                if uid in deleted:
                    uninstalled[uid] = deleted[uid]
        for uid, value in found.items():
            if uid not in changes:
                reads.setdefault(uid, value)
        # 新记录足以确定游戏时无需读取更老的轮转文件。
        known = {projects.get(uid) for uid in changes.keys() | reads.keys()}
        if len(known & CLIENTS.keys()) >= (1 if single else len(CLIENTS)):
            break

    result = {}
    removed = {}
    for uid, game in projects.items():
        if game not in CLIENTS:
            continue
        if uid in changes:
            raw = changes[uid]
        elif uid in reads and reads[uid][0] == game:
            raw = reads[uid][1]
        else:
            continue
        folder = local_path(raw) if "\ufffd" not in raw else None
        client = folder / CLIENTS[game] if folder else None
        # 只有未取消且能对应到原目录的卸载才清理设备。空路径也可能发生在移动中。
        if uid in uninstalled and game not in result:
            removed[game] = uninstalled[uid]
        else:
            removed.pop(game, None)
        result[game] = client if result.get(game, client) == client else None
    return result, taptap, removed
