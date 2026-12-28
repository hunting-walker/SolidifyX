"""支持 `python -m solidifyx` 直接启动 SolidifyX v2.0 CLI 或桌面 GUI 工作台。"""

import multiprocessing
import sys

from solidifyx.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
