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
#
#   MMKV 配置格式与只读解析思路来自 Tencent/MMKV（GNU AGPL v3）：
#   https://github.com/Tencent/MMKV/blob/master/Core/MMKV_IO.cpp
#   以及由维护者提供的通用解析器源码：只读、仅消费配置数据。
#   2026-12-31  OpenAI Codex  将解析器以独立模块形式纳入插件；
#   AES-128-CFB128 改用 core 已提供的 pycryptodome，去除外部 cryptography 依赖。
"""MMKV encrypted-config offline reader.

Public, read-only parser for an encrypted MMKV config_cache pair.
It reads config_cache + config_cache.crc, validates CRC32, decrypts with
AES-128-CFB128, and decodes the MMKV record stream.

The default output is a redacted aggregate summary.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
import zlib
from pathlib import Path

try:
    from Crypto.Cipher import AES
except ImportError as exc:  # pragma: no cover - core 随附 pycryptodome
    raise SystemExit("需要 core 提供的 pycryptodome") from exc

SALT = "*B59C326D-A124-413B-AABC-0D98D8B41966*"
DEFAULT_CONFIG_DIR = Path(os.environ.get("USERPROFILE", str(Path.home()))) / (
    r"AppData\LocalLow\Hypergryph\33a0a6296a20400d503c59ac0fd6341e\config"
)
REG_BASE = r"Software\Hypergryph\Launcher"
FIXED32_SIZE = 4
KEY_SIZE = 16
ITEM_SIZE_HOLDER_SIZE = 4
KEY_LIMIT = 65531


class ConfigError(Exception):
    """Readable failure for metadata, CRC, decryption, or record decoding."""


def read_reg_guid_from_winreg() -> str:
    """Read REG_GUID from HKCU\\Software\\Hypergryph\\Launcher\\<subkey> (read-only)."""
    import winreg

    found: list[str] = []
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, REG_BASE, 0, winreg.KEY_READ
        ) as root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                sub = winreg.EnumKey(root, i)
                try:
                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        REG_BASE + "\\" + sub,
                        0,
                        winreg.KEY_READ,
                    ) as key:
                        value, value_type = winreg.QueryValueEx(key, "REG_GUID")
                except FileNotFoundError:
                    continue
                if (
                    value_type == winreg.REG_SZ
                    and isinstance(value, str)
                    and len(value) == 36
                ):
                    found.append(value)
    except FileNotFoundError as exc:
        raise ConfigError("找不到注册表中的启动器配置项") from exc
    if len(found) != 1:
        raise ConfigError(f"REG_GUID 候选数量不正确：{len(found)}")
    return found[0]


def read_reg_guid_from_file(path: str | os.PathLike[str]) -> str:
    """Read a single 36-character GUID from a UTF-8 file."""
    try:
        guid = Path(path).read_text(encoding="utf-8-sig").strip()
    except OSError as exc:
        raise ConfigError("无法读取 REG_GUID 文件") from exc
    if len(guid) != 36:
        raise ConfigError("REG_GUID 文件内容长度应为 36")
    return guid


def derive_aes128_key(reg_guid: str) -> bytes:
    """Return the 16-byte AES-128 key derived from REG_GUID."""
    if not isinstance(reg_guid, str) or len(reg_guid) != 36:
        raise ConfigError("REG_GUID 应为 36 字符字符串")
    digest_hex = hashlib.md5((reg_guid + SALT).encode("utf-8")).hexdigest()
    return digest_hex.upper().encode("ascii")[:KEY_SIZE]


def read_metadata(meta: bytes) -> dict:
    """Parse the fixed MMKVMetaInfo fields used by this reader."""
    if len(meta) < 32:
        raise ConfigError("config_cache.crc 长度不足 32 字节")
    crc, version, sequence = struct.unpack_from("<III", meta, 0)
    return {
        "crc32": crc,
        "version": version,
        "sequence": sequence,
        "iv": meta[12:28],
        "actual_size": struct.unpack_from("<I", meta, 28)[0],
    }


def parse_metadata_file(path: Path) -> dict:
    try:
        return read_metadata(path.read_bytes())
    except OSError as exc:
        raise ConfigError("无法读取 config_cache.crc") from exc


def decrypt_payload(data: bytes, meta: dict, key: bytes) -> bytes:
    """Validate sizes and decrypt config_cache[4 : 4+actual_size] as one CFB stream."""
    if len(key) != KEY_SIZE:
        raise ConfigError("AES-128 密钥长度必须为 16 字节")
    if len(data) < FIXED32_SIZE:
        raise ConfigError("config_cache 文件太短")
    header_actual = struct.unpack_from("<I", data, 0)[0]
    actual = meta["actual_size"]
    if header_actual != actual:
        raise ConfigError("actualSize 与数据文件头不一致")
    if actual == 0:
        return b""
    if actual > len(data) - FIXED32_SIZE:
        raise ConfigError("actualSize 超出数据文件范围")
    payload = data[FIXED32_SIZE : FIXED32_SIZE + actual]
    if (zlib.crc32(payload) & 0xFFFFFFFF) != meta["crc32"]:
        raise ConfigError("CRC32 校验失败")
    iv = meta["iv"] if meta["version"] >= 2 else key
    if len(iv) != KEY_SIZE:
        raise ConfigError("IV 长度必须为 16 字节")
    # pycryptodome 的 CFB 默认即 128 位整段反馈，与启动器使用的 AES-128-CFB128 一致。
    return AES.new(key, AES.MODE_CFB, iv=iv, segment_size=128).decrypt(payload)


def read_varint32(data: bytes, position: int) -> tuple[int, int, int]:
    """Read one protobuf-style varint32; return (value, new_position, bytes_used)."""
    result = 0
    shift = 0
    start = position
    for _ in range(5):
        if position >= len(data):
            raise ConfigError("varint32 截断")
        byte = data[position]
        position += 1
        result |= (byte & 0x7F) << shift
        if byte < 0x80:
            return result, position, position - start
        shift += 7
    raise ConfigError("varint32 格式非法")


def parse_records(plain: bytes) -> tuple[list[tuple[bytes, bytes]], dict]:
    """Decode [ItemSizeHolder][key/value records ...] and return records + layout info."""
    if not plain:
        return [], {"item_size_holder": 0, "bytes_consumed": 0}
    if len(plain) < ITEM_SIZE_HOLDER_SIZE:
        raise ConfigError("解密结果不足 4 字节")
    item_size_holder = struct.unpack_from("<I", plain, 0)[0]
    position = ITEM_SIZE_HOLDER_SIZE
    records: list[tuple[bytes, bytes]] = []
    size = len(plain)
    while position < size:
        key_len, position, _ = read_varint32(plain, position)
        if key_len > size - position:
            raise ConfigError("key 长度超出剩余数据")
        key = plain[position : position + key_len]
        position += key_len
        if not key:
            continue
        value_len, position, _ = read_varint32(plain, position)
        if value_len > size - position:
            raise ConfigError("value 长度超出剩余数据")
        value = plain[position : position + value_len]
        position += value_len
        records.append((key, value))
    return records, {"item_size_holder": item_size_holder, "bytes_consumed": position}


def fold_records(records: list[tuple[bytes, bytes]]) -> dict[bytes, bytes]:
    """Apply MMKV map semantics: later values override; zero-length value deletes."""
    effective: dict[bytes, bytes] = {}
    for key, value in records:
        if not key:
            continue
        if len(value) == 0:
            effective.pop(key, None)
        else:
            effective[key] = value
    return effective


def decode_mmkv_string(value: bytes) -> str | None:
    """Decode an MMKV string value (outer varint length + UTF-8 or UTF-16LE text)."""
    if value == b"\x00":
        return ""
    try:
        length, position, _ = read_varint32(value, 0)
    except ConfigError:
        return None
    if position + length != len(value):
        return None
    payload = value[position : position + length]
    # ASCII/UTF-8 first: even-length ASCII data can look like UTF-16LE after byte swapping.
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is not None and all(ch.isprintable() or ch in "\r\n\t" for ch in text):
        return text
    if len(payload) >= 2 and len(payload) % 2 == 0:
        try:
            text = payload.decode("utf-16le")
        except UnicodeDecodeError:
            return None
        text = text.removesuffix("\x00")
        if all(ch.isprintable() or ch in "\r\n\t" for ch in text):
            return text
    return None


def read_and_parse(
    config_dir: str | os.PathLike[str] | None = None, *, guid: str | None = None
) -> dict:
    """Read a config directory and return decrypted state."""
    config_path = Path(config_dir) if config_dir is not None else DEFAULT_CONFIG_DIR
    data_path = config_path / "config_cache"
    meta_path = config_path / "config_cache.crc"
    if guid is None:
        guid = read_reg_guid_from_winreg()
    try:
        data = data_path.read_bytes()
        meta_bytes = meta_path.read_bytes()
    except OSError as exc:
        raise ConfigError("无法读取 config_cache 或 config_cache.crc") from exc
    meta = read_metadata(meta_bytes)
    key = derive_aes128_key(guid)
    plain = decrypt_payload(data, meta, key)
    if not plain:
        raise ConfigError("解密结果为空")
    records, info = parse_records(plain)
    effective = fold_records(records)
    fields: dict[str, dict] = {}
    for key_name, value in effective.items():
        text = decode_mmkv_string(value)
        fields[key_name.decode("utf-8", "replace")] = {
            "raw": value,
            "text": text,
            "wire_len": len(value),
        }
    return {
        "data": data,
        "meta": meta,
        "plain": plain,
        "records": records,
        "info": info,
        "effective": effective,
        "fields": fields,
    }


def summarize(state: dict) -> dict:
    """Return a redacted summary safe to print or log."""
    fields = state["fields"]
    path_fields = []
    for name, item in fields.items():
        if (
            name.startswith("game_install_path_")
            and len(name) == len("game_install_path_") + 32
        ):
            text = item["text"]
            path_fields.append(
                {
                    "key_suffix_len": 32,
                    "is_string": text is not None,
                    "text_len": len(text) if text else 0,
                    "drive_path": bool(
                        text
                        and len(text) > 2
                        and text[1] == ":"
                        and ("\\" in text or "/" in text)
                    ),
                }
            )
    counts: dict[bytes, int] = {}
    for record_key, _ in state["records"]:
        counts[record_key] = counts.get(record_key, 0) + 1
    dl = fields.get("downloaded_game_list")
    dl_text = dl["text"] if dl else None
    last = fields.get("lastest_open_game_uuid")
    return {
        "ok": True,
        "config_version": state["meta"]["version"],
        "actual_size": state["meta"]["actual_size"],
        "crc32_valid": True,
        "decrypt_parse_valid": True,
        "record_count": len(state["records"]),
        "unique_key_count": len(state["effective"]),
        "duplicate_key_count": sum(1 for value in counts.values() if value > 1),
        "string_value_count": sum(
            1 for item in fields.values() if item["text"] is not None
        ),
        "binary_value_count": sum(
            1 for item in fields.values() if item["text"] is None
        ),
        "has_downloaded_game_list": dl is not None,
        "downloaded_game_list_items": len(dl_text.split(",")) if dl_text else 0,
        "game_install_path_count": len(path_fields),
        "game_install_path_summary": path_fields,
        "has_lastest_open_game_uuid": last is not None,
        "lastest_open_game_uuid_is_32hex": bool(
            last
            and last["text"]
            and len(last["text"]) == 32
            and all(c in "0123456789abcdef" for c in last["text"])
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="只读解析 MMKV 加密配置：AES-128-CFB128 + MMKV 记录流"
    )
    parser.add_argument("--config-dir", type=Path, default=DEFAULT_CONFIG_DIR)
    parser.add_argument("--reg-guid-file", help="包含 REG_GUID 的 UTF-8 文件")
    parser.add_argument("--reg-guid", help="36 字符 REG_GUID；避免在共享终端直接传入")
    parser.add_argument("--check", action="store_true", help="输出脱敏摘要（默认）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出脱敏摘要")
    parser.add_argument(
        "--reveal-values",
        action="store_true",
        help="输出解析后的真实字段值（含本地路径）",
    )
    parser.add_argument(
        "--dump", action="store_true", help="输出解密明文流的十六进制（含全部数据）"
    )
    args = parser.parse_args(argv)
    try:
        guid = args.reg_guid
        if guid is None:
            guid = (
                read_reg_guid_from_file(args.reg_guid_file)
                if args.reg_guid_file
                else read_reg_guid_from_winreg()
            )
        state = read_and_parse(args.config_dir, guid=guid)
        summary = summarize(state)
        if args.dump:
            print(state["plain"].hex())
        elif args.reveal_values:
            for name, item in sorted(state["fields"].items()):
                value = item["text"] if item["text"] is not None else item["raw"].hex()
                print(f"{name}\t{value}")
        else:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    except ConfigError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    except OSError as exc:
        print(
            json.dumps(
                {"ok": False, "error": "读取失败：" + type(exc).__name__},
                ensure_ascii=False,
            )
        )
        return 3


if __name__ == "__main__":
    sys.exit(main())
