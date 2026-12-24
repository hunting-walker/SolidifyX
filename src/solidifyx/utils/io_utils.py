"""SolidifyX v2.0 共享安全路径校验、原子写盘与数值精度对齐工具模块。"""

from __future__ import annotations

import csv
import json
import math
import os
import tempfile
import time
from typing import Any, Optional, Sequence, Tuple


def _replace_with_retry(src: str, dst: str, retries: int = 5) -> None:
    """在 Windows 杀软/索引器瞬时占用目标文件时重试 `os.replace`。"""
    for attempt in range(retries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= retries:
                raise
            time.sleep(0.02 * (attempt + 1))

# Windows 保留设备名与非法路径字符集合（即使带扩展名如 CON.csv 也会在 Windows 下异常）
_WINDOWS_RESERVED_STEMS = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_INVALID_NAME_CHARS = set('\\/:*?"<>|\0')


def ceil_to_decimals(value: float, decimals: int) -> float:
    """将正值向上对齐到 `10 ** (-decimals)` 精度网格，防止序列化舍入向下跌破下限。"""
    dec = int(decimals)
    scale = 10.0 ** dec
    val = float(value)
    if not math.isfinite(val) or val <= 0.0:
        return 1.0 / scale
    steps = math.ceil(val * scale - 1e-12)
    return max(1, steps) / scale


def validate_project_name(name: str) -> str:
    """校验工程目录/文件名合法性，严禁目录穿越符、分隔符与 Windows 保留设备名。"""
    cleaned = str(name).strip()
    if not cleaned:
        raise ValueError("工程名称不能为空。")
    if cleaned in (".", "..") or ".." in cleaned.split("/") or ".." in cleaned.split("\\"):
        raise ValueError(f"工程名称不能包含相对路径跳转: '{name}'")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in _INVALID_NAME_CHARS for ch in cleaned):
        raise ValueError(f"工程名称包含非法路径字符: '{name}'")
    stem = cleaned.split(".", 1)[0].strip().upper()
    if stem in _WINDOWS_RESERVED_STEMS:
        raise ValueError(f"工程名称不能使用系统保留设备名: '{name}'")
    if cleaned.endswith(".") or cleaned.endswith(" "):
        raise ValueError(f"工程名称不能以点或空格结尾: '{name}'")
    return cleaned


def validate_local_path_safe(
    path: str,
    *,
    required_exts: Optional[Tuple[str, ...]] = None,
    allow_empty: bool = False,
) -> str:
    """校验本地文件路径安全性，拦截 UNC 网络路径、空字节、设备名及非期望扩展名。"""
    raw = str(path or "").strip()
    if not raw:
        if allow_empty:
            return ""
        raise ValueError("文件路径不能为空。")
    if "\0" in raw:
        raise ValueError("文件路径包含非法空字节。")
    slash_norm = raw.replace("/", "\\")
    if slash_norm.startswith("\\\\"):
        raise ValueError(f"出于本地安全策略，禁止访问 UNC/设备命名空间路径: '{raw}'")

    norm = os.path.normpath(raw)
    abs_p = os.path.abspath(norm)
    drive, tail = os.path.splitdrive(abs_p)
    if abs_p.startswith("\\\\") or drive.startswith("\\\\"):
        raise ValueError(f"出于本地安全策略，禁止访问 UNC/设备命名空间路径: '{raw}'")
    if os.name == "nt" and ":" in tail:
        raise ValueError(f"出于本地安全策略，禁止访问 NTFS 备用数据流路径: '{raw}'")

    # 拦截符号链接或目录联接把合法本地路径重定向到 UNC 或 NTFS 备用数据流
    real_p = os.path.realpath(abs_p)
    if real_p != abs_p:
        r_drive, r_tail = os.path.splitdrive(real_p)
        if real_p.startswith("\\\\") or r_drive.startswith("\\\\"):
            raise ValueError(f"出于本地安全策略，禁止通过符号链接/联接跳转至 UNC/设备路径: '{raw}'")
        if os.name == "nt" and ":" in r_tail:
            raise ValueError(f"出于本地安全策略，禁止通过符号链接/联接跳转至 NTFS 备用数据流路径: '{raw}'")

    for seg in tail.replace("/", "\\").split("\\"):
        if not seg or seg in (".", ".."):
            continue
        seg_stem = seg.split(".", 1)[0].strip().upper()
        if seg_stem in _WINDOWS_RESERVED_STEMS:
            raise ValueError(f"文件路径不能包含系统保留设备名: '{raw}'")

    base = os.path.basename(abs_p)
    if required_exts is not None:
        ext = os.path.splitext(base)[1].lower()
        allowed = tuple(e.lower() for e in required_exts)
        if ext not in allowed:
            raise ValueError(f"文件 '{base}' 扩展名无效，要求为 {allowed}。")

    return abs_p


def atomic_write_text(
    path: str,
    content: str,
    *,
    encoding: str = "utf-8",
    newline: Optional[str] = None,
) -> str:
    """通过同目录临时文件 + `os.replace` 原子写入文本文件，避免半截文件损坏。"""
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            newline=newline,
            dir=parent or ".",
            prefix=".tmp_sx_",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = tf.name
            tf.write(content)
            tf.flush()
        _replace_with_retry(tmp_path, abs_path)
        tmp_path = ""
        return abs_path
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def atomic_write_json(path: str, payload: Any, *, indent: int = 2) -> str:
    """原子化序列化并写入 UTF-8 JSON 文件。"""
    text = json.dumps(payload, indent=indent, ensure_ascii=False, allow_nan=False)
    return atomic_write_text(path, text, encoding="utf-8")


def atomic_write_csv_rows(
    path: str,
    rows: Sequence[Sequence[Any]],
    *,
    encoding: str = "utf-8-sig",
) -> str:
    """通过同目录临时文件 + `os.replace` 原子写入 CSV 行数据。"""
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            newline="",
            dir=parent or ".",
            prefix=".tmp_sx_",
            suffix=".csv",
            delete=False,
        ) as tf:
            tmp_path = tf.name
            csv.writer(tf).writerows(rows)
            tf.flush()
        _replace_with_retry(tmp_path, abs_path)
        tmp_path = ""
        return abs_path
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
