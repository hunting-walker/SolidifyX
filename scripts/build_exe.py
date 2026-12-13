"""SolidifyX v2.0 Windows 单文件可执行程序（PyInstaller）一键构建脚本。

功能职责：
    使用当前虚拟环境内的 `pyinstaller` 将 `solidifyx` 主入口、标准 CSV 模板及
    构建完成的 React + Three.js Web 工作台 (`frontend/dist`) 打包为独立可执行程序
    （无参数或 `web`/`gui`/`edit` 自动启动本地 FastAPI + Web 工作台，带命令行参数则进入自动化编译/审计/Benchmark）。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from typing import List


def build_pyinstaller_cmd(
    repo_root: str,
    windowed: bool = False,
    onefile: bool = True,
    name: str = "SolidifyX_v2",
) -> List[str]:
    """组装带有完整隐藏依赖与数据目录的 PyInstaller 命令行列表。"""
    entry_script = os.path.join(repo_root, "src", "solidifyx", "__main__.py")
    templates_dir = os.path.join(repo_root, "templates")
    frontend_dist_dir = os.path.join(repo_root, "frontend", "dist")
    dist_dir = os.path.join(repo_root, "dist")
    build_dir = os.path.join(repo_root, "build", "pyinstaller")

    cmd: List[str] = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--name",
        name,
        "--distpath",
        dist_dir,
        "--workpath",
        build_dir,
        "--specpath",
        build_dir,
        "--paths",
        os.path.join(repo_root, "src"),
        "--exclude-module",
        "tkinter",
        "--hidden-import",
        "matplotlib.backends.backend_agg",
        "--collect-submodules",
        "shapely",
        "--collect-submodules",
        "scipy",
        "--collect-submodules",
        "fastapi",
        "--collect-submodules",
        "uvicorn",
        "--collect-submodules",
        "solidifyx",
    ]
    if os.path.isdir(templates_dir):
        cmd.extend(["--add-data", f"{templates_dir}{os.pathsep}templates"])
    if os.path.isdir(frontend_dist_dir):
        cmd.extend(["--add-data", f"{frontend_dist_dir}{os.pathsep}frontend/dist"])
    frozen_ver_file = os.path.join(build_dir, "_frozen_version.txt")
    if os.path.isfile(frozen_ver_file):
        cmd.extend(["--add-data", f"{frozen_ver_file}{os.pathsep}."])
    if onefile:
        cmd.append("--onefile")
    if windowed:
        cmd.append("--windowed")
    cmd.append(entry_script)
    return cmd


def main(argv: List[str] | None = None) -> int:
    """构建脚本 CLI 主入口，支持 `--dry-run` 校对打包命令。"""
    parser = argparse.ArgumentParser(description="Build SolidifyX v2.0 standalone Windows EXE")
    parser.add_argument("--dry-run", action="store_true", help="仅打印并校验 PyInstaller 命令，不执行打包")
    parser.add_argument("--skip-frontend", action="store_true", help="跳过自动重建前端，直接打包已有 frontend/dist")
    parser.add_argument("--windowed", action="store_true", help="构建无控制台纯桌面 GUI EXE")
    parser.add_argument("--onedir", action="store_true", help="使用 onedir 目录形式替代单文件 onefile")
    parser.add_argument("--name", default="SolidifyX_v2", help="产物名称（默认 SolidifyX_v2）")
    args = parser.parse_args(argv)

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    tpl_csv = os.path.join(repo_root, "templates", "SolidifyX_v2.0_Template.csv")
    frontend_dist_index = os.path.join(repo_root, "frontend", "dist", "index.html")
    if not args.dry_run:
        if not os.path.isfile(tpl_csv):
            raise FileNotFoundError(f"缺少标准模板 CSV: {tpl_csv}")
        frontend_dir = os.path.join(repo_root, "frontend")
        if not args.skip_frontend and os.path.isdir(frontend_dir):
            tsc_js = os.path.join(frontend_dir, "node_modules", "typescript", "bin", "tsc")
            vite_js = os.path.join(frontend_dir, "node_modules", "vite", "bin", "vite.js")
            if os.path.isfile(vite_js):
                if os.path.isfile(tsc_js):
                    subprocess.run(["node", tsc_js, "--noEmit", "-p", os.path.join(frontend_dir, "tsconfig.json")], check=True)
                subprocess.run(["node", vite_js, "build", frontend_dir], check=True)
            else:
                pnpm_cmd = shutil.which("pnpm") or shutil.which("pnpm.cmd")
                if not pnpm_cmd:
                    raise FileNotFoundError("未找到 vite.js 或 pnpm，无法构建 frontend/dist。")
                subprocess.run([pnpm_cmd, "--dir", frontend_dir, "build"], check=True)
        if not os.path.isfile(frontend_dist_index):
            raise FileNotFoundError(f"缺少前端构建产物: {frontend_dist_index}（请先构建 frontend/dist 或移除 --skip-frontend）")

        sys.path.insert(0, os.path.join(repo_root, "src"))
        from solidifyx.version_info import resolve_display_version

        build_dir = os.path.join(repo_root, "build", "pyinstaller")
        os.makedirs(build_dir, exist_ok=True)
        with open(os.path.join(build_dir, "_frozen_version.txt"), "w", encoding="utf-8") as vf:
            vf.write(resolve_display_version(repo_dir=repo_root) + "\n")
    cmd = build_pyinstaller_cmd(
        repo_root=repo_root,
        windowed=args.windowed,
        onefile=not args.onedir,
        name=args.name,
    )
    print("PyInstaller Command:")
    print(" ".join(cmd))
    if args.dry_run:
        return 0
    return subprocess.run(cmd, cwd=repo_root, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
