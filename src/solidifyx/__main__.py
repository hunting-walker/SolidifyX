"""支持 `python -m solidifyx` 直接启动 SolidifyX v2.0 CLI 或桌面 GUI 工作台。"""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
