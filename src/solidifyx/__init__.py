"""SolidifyX v2.0 面向湖大（HNU）PBF-LB 金属增材制造系统的路径规划与机器文件编译包。"""

from .cli import main
from .models import AuditReport, GlobalConfig, PartConfig, ScanVector
from .version_info import get_app_title, get_display_version

__all__ = [
    "main",
    "AuditReport",
    "GlobalConfig",
    "PartConfig",
    "ScanVector",
    "get_app_title",
    "get_display_version",
]
__version__ = "2.0.0"
