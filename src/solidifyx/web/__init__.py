"""SolidifyX v2.0 本地 Web 工作台后端包（FastAPI + SSE + 离线静态前端托管）。"""

from .app import create_app, run_web_server

__all__ = ["create_app", "run_web_server"]
