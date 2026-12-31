"""路径规范化工具。启动器配置解析见 ``locator`` / ``_config_reader``。"""

from __future__ import annotations

import os
import re
from pathlib import Path

CLIENTS = {"endfield": "Endfield.exe", "arknights": "Arknights.exe"}
BILI_ARK = "Ae1Pa3Oi2PRHpLAP"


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
