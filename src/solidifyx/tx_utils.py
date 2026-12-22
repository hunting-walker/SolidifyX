"""多文件原子事务回滚保护工具（仅标准库，零 GUI / 零渲染依赖）。"""

from __future__ import annotations

import os
import shutil
import tempfile
from typing import Optional


class FileRollbackGuard:
    """记录多文件变更前快照；未显式 commit() 或发生异常时自动原子回滚。"""

    def __init__(self, label: str = "tx") -> None:
        self._label = label
        self._backup_dir: Optional[str] = None
        self._backups: list[tuple[str, str]] = []
        self._backed_up_keys: set[str] = set()
        self._created: list[str] = []
        self._created_keys: set[str] = set()
        self._committed = False
        self._rolled_back = False

    def _norm_key(self, path: str) -> str:
        return os.path.normcase(os.path.abspath(path))

    def _ensure_backup_dir(self) -> str:
        if self._backup_dir is None:
            self._backup_dir = tempfile.mkdtemp(prefix=f"solidifyx_{self._label}_")
        return self._backup_dir

    def backup(self, path: str) -> str:
        """在覆写或创建 `path` 前登记回滚点；同一路径仅首次登记生效。"""
        abs_path = os.path.abspath(path)
        key = self._norm_key(abs_path)
        if key in self._backed_up_keys or key in self._created_keys:
            return abs_path
        if os.path.exists(abs_path):
            bdir = self._ensure_backup_dir()
            bak_path = os.path.join(bdir, f"bak_{len(self._backups)}")
            shutil.copy2(abs_path, bak_path)
            self._backups.append((abs_path, bak_path))
            self._backed_up_keys.add(key)
        else:
            self._created.append(abs_path)
            self._created_keys.add(key)
        return abs_path

    def commit(self) -> None:
        """提交事务并清理临时备份目录。"""
        self._committed = True
        self._cleanup()

    def rollback(self) -> None:
        """按逆序恢复已备份文件并删除本次新建文件。"""
        if self._committed or self._rolled_back:
            return
        self._rolled_back = True
        for orig_path, bak_path in reversed(self._backups):
            if not os.path.exists(bak_path):
                continue
            parent = os.path.dirname(orig_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix=".rb_", dir=parent or None)
            os.close(fd)
            try:
                shutil.copy2(bak_path, tmp_path)
                os.replace(tmp_path, orig_path)
            except Exception:
                if os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                raise
        for created_path in reversed(self._created):
            if os.path.isfile(created_path) or os.path.islink(created_path):
                try:
                    os.unlink(created_path)
                except OSError:
                    pass
        self._cleanup()

    def _cleanup(self) -> None:
        if self._backup_dir and os.path.isdir(self._backup_dir):
            shutil.rmtree(self._backup_dir, ignore_errors=True)
        self._backup_dir = None

    def __enter__(self) -> "FileRollbackGuard":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if not self._committed:
            self.rollback()
