"""SolidifyX 测试公共配置：探测本地环回套接字可用性，防止无环回环境静默挂起。"""

from __future__ import annotations

import functools
import socket
from typing import Tuple

import pytest


@functools.lru_cache(maxsize=1)
def _check_local_loopback_available(timeout_s: float = 0.3) -> Tuple[bool, str]:
    """用带短超时的 `127.0.0.1` 临时套接字对探测本地环回是否可用。

    说明：
        在 Windows 上，CPython 创建 `asyncio` 事件循环时依赖 `socket._fallback_socketpair()`
        调用无超时的阻塞 `accept()`；当隔离环境禁止本地环回时，直接运行 `TestClient` 或
        `asyncio.run()` 会无限死等。此处在 setup 阶段快速探测并返回明确原因。
    """
    lsock: socket.socket | None = None
    csock: socket.socket | None = None
    ssock: socket.socket | None = None
    try:
        lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        lsock.bind(("127.0.0.1", 0))
        lsock.listen(1)
        lsock.settimeout(timeout_s)
        addr, port = lsock.getsockname()

        csock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        csock.setblocking(False)
        try:
            csock.connect((addr, port))
        except (BlockingIOError, InterruptedError):
            pass

        ssock, _ = lsock.accept()
        return True, ""
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        for sock in (ssock, csock, lsock):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


def pytest_runtest_setup(item: pytest.Item) -> None:
    """对标记为 `web` 的用例执行前置环回检查，不可用时快速失败而非静默卡死。"""
    if item.get_closest_marker("web") is None:
        return
    ok, detail = _check_local_loopback_available()
    if not ok:
        pytest.fail(
            f"当前运行环境禁止或阻断本地环回套接字 (127.0.0.1)，探测失败 ({detail})。\n"
            "请仅运行纯内核测试：`pytest -m \"not web\"`，\n"
            "或在允许本地环回的环境中运行 Web 测试：`pytest -m web`。",
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def _isolate_solidifyx_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离每个测试用例的 `SOLIDIFYX_HOME`，防止测试污染真实用户目录 `~/.solidifyx`。"""
    isolated = tmp_path_factory.mktemp("solidifyx_home")
    monkeypatch.setenv("SOLIDIFYX_HOME", str(isolated))
