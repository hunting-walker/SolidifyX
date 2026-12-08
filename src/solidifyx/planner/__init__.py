"""SolidifyX v2.0 路径规划器子包。

包含轮廓偏置与接缝分散（`contour`）、任意多边形线扫与棋盘格/单调分解（`hatch_line`）、
矩形/蜂窝点熔裁切（`hatch_spot`）、薄壁中轴与点熔补填（`thin_wall`）、
逆风 TSP 与逐向量热调控（`optimizer`）及单层总装编排（`adaptive_layer`）。
"""

from .contour import (
    extract_contours_and_infill_domain,
    plan_rect_bottom_support_layer,
    plan_rect_contour_layer,
)
from .hatch_line import (
    partition_into_merged_islands,
    plan_partitioned_line_hatch,
    plan_polygon_line_hatch,
    plan_rect_line_hatch,
)
from .hatch_spiral import (
    build_interlace_pass_order,
    discretize_vectors_to_spots,
    plan_polygon_spiral_hatch,
    plan_rect_spiral_hatch,
)
from .hatch_spot import plan_polygon_spot_hatch
from .optimizer import (
    apply_short_vector_and_thermal_control,
    compute_total_jump_distance_mm,
    optimize_scan_path,
)
from .thin_wall import plan_thin_wall_zone

__all__ = [
    "extract_contours_and_infill_domain",
    "plan_rect_bottom_support_layer",
    "plan_rect_contour_layer",
    "partition_into_merged_islands",
    "plan_partitioned_line_hatch",
    "plan_polygon_line_hatch",
    "plan_rect_line_hatch",
    "build_interlace_pass_order",
    "discretize_vectors_to_spots",
    "plan_polygon_spiral_hatch",
    "plan_rect_spiral_hatch",
    "plan_polygon_spot_hatch",
    "plan_thin_wall_zone",
    "optimize_scan_path",
    "apply_short_vector_and_thermal_control",
    "compute_total_jump_distance_mm",
]
