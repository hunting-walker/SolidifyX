"""SolidifyX 运行期动态版本号与 Git 构建标识解析模块 (`version_info.py`)。

版本展示规则（遵循 SemVer 2.0 构建元数据规范）：
    - 精确匹配发布标签（`v<version>` 或 `<version>`）且工作区干净：`2.0.0`
    - 精确匹配发布标签但存在未提交/未跟踪改动：`2.0.0+dirty`
    - 非发布提交且工作区干净：`2.0.0+g<7位短哈希>`
    - 非发布提交且存在未提交/未跟踪改动：`2.0.0+g<7位短哈希>.dirty`
    - 尚无提交记录（unborn HEAD）的初始化仓库且存在未提交文件：`2.0.0+dirty`
"""

from __future__ import annotations

import functools
import importlib.metadata
import os
import subprocess
import sys
import tomllib
from typing import List, Optional

FALLBACK_VERSION = "2.0.0"


def _find_pyproject(start_dir: Optional[str]) -> Optional[str]:
    """向上最多回溯 6 层定位所属 `solidifyx` 仓库的 `pyproject.toml`。"""
    cur = os.path.abspath(start_dir or os.path.dirname(os.path.abspath(__file__)))
    for _ in range(6):
        cand = os.path.join(cur, "pyproject.toml")
        if os.path.isfile(cand):
            try:
                with open(cand, "rb") as f:
                    data = tomllib.load(f)
                if str(data.get("project", {}).get("name", "")).strip().lower() == "solidifyx":
                    return cand
            except Exception:
                pass
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def read_base_version(repo_dir: Optional[str] = None) -> str:
    """读取项目基础版本号（优先 `pyproject.toml`，回退包元数据与内置默认版本）。"""
    pyproj = _find_pyproject(repo_dir)
    if pyproj is not None:
        try:
            with open(pyproj, "rb") as f:
                data = tomllib.load(f)
            ver = str(data.get("project", {}).get("version", "")).strip()
            if ver:
                return ver
        except Exception:
            pass
    try:
        return importlib.metadata.version("solidifyx")
    except Exception:
        return FALLBACK_VERSION


def _find_git_root(start_dir: str) -> Optional[str]:
    """从起始目录向上查找最近的 `.git` 根目录（兼容工作树 `.git` 文件）。"""
    cur = os.path.abspath(start_dir)
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _run_git(args: List[str], cwd: str) -> Optional[subprocess.CompletedProcess[str]]:
    """带 1.5s 超时执行只读 git 查询；无 git 或超时均安全返回 `None`。"""
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.5,
            check=False,
        )
    except Exception:
        return None


def resolve_display_version(base_version: Optional[str] = None, repo_dir: Optional[str] = None) -> str:
    """结合发布标签、短哈希与工作区脏状态，解析最终展示版本号字符串。"""
    if repo_dir is None and getattr(sys, "frozen", False):
        frozen_txt = os.path.join(getattr(sys, "_MEIPASS", ""), "_frozen_version.txt")
        if os.path.isfile(frozen_txt):
            try:
                with open(frozen_txt, "r", encoding="utf-8") as f:
                    cached = f.read().strip()
                if cached:
                    return cached
            except Exception:
                pass

    base = (base_version or read_base_version(repo_dir)).strip() or FALLBACK_VERSION
    if repo_dir is None:
        pyproj = _find_pyproject(None)
        if pyproj is None:
            return base
        search_root = os.path.dirname(pyproj)
    else:
        search_root = repo_dir
    git_root = _find_git_root(search_root)
    if git_root is None:
        return base

    st_proc = _run_git(["status", "--porcelain"], git_root)
    if st_proc is None:
        return base
    is_dirty = st_proc.returncode == 0 and bool(st_proc.stdout.strip())

    rev_proc = _run_git(["rev-parse", "--short=7", "HEAD"], git_root)
    short_hash = rev_proc.stdout.strip() if (rev_proc is not None and rev_proc.returncode == 0) else ""

    is_release = False
    if short_hash:
        tag_proc = _run_git(["tag", "--points-at", "HEAD"], git_root)
        if tag_proc is not None and tag_proc.returncode == 0:
            tags = {line.strip() for line in tag_proc.stdout.splitlines() if line.strip()}
            is_release = bool(tags.intersection({base, f"v{base}", f"V{base}"}))

    meta: List[str] = []
    if short_hash and not is_release:
        meta.append(f"g{short_hash}")
    if is_dirty:
        meta.append("dirty")
    return f"{base}+{'.'.join(meta)}" if meta else base


@functools.lru_cache(maxsize=1)
def get_display_version() -> str:
    """返回当前 SolidifyX 运行期完整版本号字符串。"""
    return resolve_display_version()


def get_resource_root() -> str:
    """解析运行期只读资源根目录（兼容源码树、PyInstaller `--onefile` 与 `--onedir`）。"""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass and os.path.isdir(meipass):
            return os.path.abspath(meipass)
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        internal_dir = os.path.join(exe_dir, "_internal")
        if os.path.isdir(os.path.join(internal_dir, "templates")):
            return internal_dir
        return exe_dir
    return os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))


def get_app_title() -> str:
    """返回简洁主窗口标题：`SolidifyX <版本号>`。"""
    return f"SolidifyX {get_display_version()}"
