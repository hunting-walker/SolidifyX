"""标准 CLI 2.0 复杂合成算例生成器（支持 ASCII 与 Binary 双格式输出）。

功能职责：
    在接入真实 Materialise Magics 切片前，生成包含典型复杂几何拓扑特征的
    标准 CLI 2.0 测试构件，用于验证奇偶嵌套拓扑重建、串行剥壳轮廓、
    全局 Z 网格对齐与 8 列机器协议闭环：
        1. `complex_nested_part.cli`: 带 U 形深凹槽、内部方孔及“孔中岛”（3 层奇偶嵌套）的异形件；
        2. `complex_nested_part_bin.cli`: 与上述同几何的 Binary CLI 2.0 版本；
        3. `complex_nested_support.cli`: 位于底部的配套网格支撑 CLI（验证双文件全局 Z 对齐）。

物理单位：
    所有坐标单位为毫米（`$$UNITS/1.000000`）。
"""

from __future__ import annotations

import os
import struct
from typing import Dict, List, Sequence, Tuple


def _rect_ring(
    xmin: float, ymin: float, xmax: float, ymax: float, ccw: bool = True
) -> List[Tuple[float, float]]:
    """生成闭合矩形顶点序列（默认逆时针，最后一个点闭合回起点）。"""
    pts = [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)]
    if not ccw:
        pts.reverse()
    pts.append(pts[0])
    return pts


def _u_shape_outer_ring(overhang_dx: float = 0.0) -> List[Tuple[float, float]]:
    """生成带深 U 形凹槽的非凸外环轮廓（可随层号叠加悬垂外扩量）。"""
    pts = [
        (-8.0 - overhang_dx, -6.0),
        (8.0 + overhang_dx, -6.0),
        (8.0 + overhang_dx, 6.0),
        (3.0, 6.0),
        (3.0, 0.5),
        (-3.0, 0.5),
        (-3.0, 6.0),
        (-8.0 - overhang_dx, 6.0),
    ]
    pts.append(pts[0])
    return pts


def build_complex_nested_layers() -> Dict[float, List[Tuple[int, List[Tuple[float, float]]]]]:
    """构造 5 层复杂嵌套算例（故意反转部分 dir 标志以验证奇偶深度法鲁棒性）。

    返回：
        `{z_mm: [(dir_flag, ring_pts), ...]}`，其中第 3 层以上外环在 ±X 方向形成局部悬垂。
    """
    layers: Dict[float, List[Tuple[int, List[Tuple[float, float]]]]] = {}
    z_heights = [0.030, 0.060, 0.090, 0.120, 0.150]
    for idx, z_mm in enumerate(z_heights):
        overhang = 1.2 if idx >= 2 else 0.0
        # 故意将外环 dir=0（本应为 1），孔环 dir=1（本应为 0），验证算法不依赖 dir
        outer = (0, _u_shape_outer_ring(overhang_dx=overhang))
        hole = (1, _rect_ring(-6.5, -4.5, -1.5, -1.0, ccw=True))
        inner_island = (0, _rect_ring(-5.0, -3.5, -3.0, -2.0, ccw=False))
        # 右侧再加一个独立椭圆近似多边形岛屿（含小孔）
        right_outer = (1, _rect_ring(2.0, -4.5, 6.5, -1.0, ccw=True))
        right_hole = (0, _rect_ring(3.5, -3.5, 5.0, -2.0, ccw=False))
        layers[z_mm] = [outer, hole, inner_island, right_outer, right_hole]
    return layers


def write_ascii_cli(
    out_path: str,
    layers: Dict[float, List[Tuple[int, List[Tuple[float, float]]]]],
    units_mm: float = 1.0,
) -> str:
    """将层环数据写入标准 ASCII CLI 2.0 文件。"""
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    lines: List[str] = [
        "$$HEADERSTART",
        "$$ASCII",
        f"$$UNITS/{units_mm:.6f}",
        "$$VERSION/200",
        "$$LABEL/1,SolidifyX_Sample",
        f"$$LAYERS/{len(layers)}",
        "$$HEADEREND",
        "$$GEOMETRYSTART",
    ]
    for z_mm in sorted(layers.keys()):
        lines.append(f"$$LAYER/{z_mm / units_mm:.6f}")
        for poly_id, (direction, pts) in enumerate(layers[z_mm], start=1):
            coord_tokens: List[str] = []
            for x, y in pts:
                coord_tokens.append(f"{x / units_mm:.6f}")
                coord_tokens.append(f"{y / units_mm:.6f}")
            lines.append(
                f"$$POLYLINE/{poly_id},{direction},{len(pts)}," + ",".join(coord_tokens)
            )
    lines.append("$$GEOMETRYEND")
    with open(out_path, "w", encoding="ascii") as f:
        f.write("\n".join(lines) + "\n")
    return os.path.abspath(out_path)


def write_binary_cli(
    out_path: str,
    layers: Dict[float, List[Tuple[int, List[Tuple[float, float]]]]],
    units_mm: float = 1.0,
) -> str:
    """将层环数据写入标准 Binary CLI 2.0 文件（CI=127 层 + CI=130 float32 折线）。"""
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    header = "\n".join(
        [
            "$$HEADERSTART",
            "$$BINARY",
            f"$$UNITS/{units_mm:.6f}",
            "$$VERSION/200",
            "$$LABEL/1,SolidifyX_Binary_Sample",
            f"$$LAYERS/{len(layers)}",
            "$$HEADEREND",
        ]
    ).encode("ascii") + b"\n"

    chunks: List[bytes] = [header]
    for z_mm in sorted(layers.keys()):
        chunks.append(struct.pack("<Hf", 127, float(z_mm / units_mm)))
        for poly_id, (direction, pts) in enumerate(layers[z_mm], start=1):
            chunks.append(struct.pack("<Hiii", 130, poly_id, direction, len(pts)))
            flat_coords: List[float] = []
            for x, y in pts:
                flat_coords.extend((float(x / units_mm), float(y / units_mm)))
            chunks.append(struct.pack(f"<{len(flat_coords)}f", *flat_coords))

    with open(out_path, "wb") as f:
        f.write(b"".join(chunks))
    return os.path.abspath(out_path)


def generate_default_samples(target_dir: str) -> Dict[str, str]:
    """生成 Milestone 1 默认全套合成 CLI 算例文件。"""
    os.makedirs(target_dir, exist_ok=True)
    layers = build_complex_nested_layers()
    ascii_path = write_ascii_cli(os.path.join(target_dir, "complex_nested_part.cli"), layers)
    bin_path = write_binary_cli(os.path.join(target_dir, "complex_nested_part_bin.cli"), layers)

    # 配套底部 2 层支撑（z=0.010 与 0.020，测试多文件联合全局 Z 对齐）
    support_layers: Dict[float, List[Tuple[int, List[Tuple[float, float]]]]] = {
        0.010: [
            (2, [(-7.5, -5.5), (7.5, -5.5)]),
            (2, [(-7.5, 0.0), (7.5, 0.0)]),
            (2, [(0.0, -5.5), (0.0, 5.5)]),
        ],
        0.020: [
            (2, [(-7.5, -5.5), (7.5, -5.5)]),
            (2, [(-7.5, 0.0), (7.5, 0.0)]),
            (2, [(0.0, -5.5), (0.0, 5.5)]),
        ],
    }
    sup_path = write_ascii_cli(
        os.path.join(target_dir, "complex_nested_support.cli"), support_layers
    )

    arch1_path = write_ascii_cli(
        os.path.join(target_dir, "archetype1_planar_topology.cli"),
        build_archetype1_planar_topology(),
    )
    arch2_layers, arch2_sup_layers = build_archetype2_overhang_bracket()
    arch2_path = write_ascii_cli(
        os.path.join(target_dir, "archetype2_overhang_bracket.cli"),
        arch2_layers,
    )
    arch2_sup_path = write_ascii_cli(
        os.path.join(target_dir, "archetype2_support.cli"),
        arch2_sup_layers,
    )
    arch3_path = write_ascii_cli(
        os.path.join(target_dir, "archetype3_multi_island_lattice.cli"),
        build_archetype3_multi_island_lattice(),
    )

    return {
        "ascii": ascii_path,
        "binary": bin_path,
        "support": sup_path,
        "archetype1": arch1_path,
        "archetype2": arch2_path,
        "archetype2_support": arch2_sup_path,
        "archetype3": arch3_path,
    }


def build_archetype1_planar_topology() -> Dict[float, List[Tuple[int, List[Tuple[float, float]]]]]:
    """算例 1（复杂平面拓扑件）：带深 U 槽、孔中岛、0.26 mm 薄肋与 24° 锐角的异形截面。"""
    outer = [
        (-8.0, -6.0),
        (8.0, -6.0),
        (8.0, -3.13),
        (11.5, -3.13),
        (11.5, -2.87),
        (8.0, -2.87),
        (8.0, 6.0),
        (3.0, 6.0),
        (3.0, 0.5),
        (-3.0, 0.5),
        (-3.0, 6.0),
        (-8.0, 6.0),
        (-8.0, 0.90),
        (-12.5, -0.05),
        (-8.0, -1.00),
        (-8.0, -6.0),
    ]
    hole = _rect_ring(-6.5, -4.5, -1.5, -1.0, ccw=False)
    inner_island = _rect_ring(-5.0, -3.5, -3.0, -2.0, ccw=True)
    right_hole = _rect_ring(2.5, -4.5, 6.0, -1.5, ccw=False)

    layers: Dict[float, List[Tuple[int, List[Tuple[float, float]]]]] = {}
    for idx in range(5):
        z_mm = round((idx + 1) * 0.030, 6)
        layers[z_mm] = [(1, outer), (0, hole), (1, inner_island), (0, right_hole)]
    return layers


def build_archetype2_overhang_bracket() -> Tuple[
    Dict[float, List[Tuple[int, List[Tuple[float, float]]]]],
    Dict[float, List[Tuple[int, List[Tuple[float, float]]]]],
]:
    """算例 2（三维悬垂支架件 + 配套支撑）：含 75° 陡斜壁、缓倾悬垂翼与顶部退台 Up-skin。"""
    layers: Dict[float, List[Tuple[int, List[Tuple[float, float]]]]] = {}
    sup_layers: Dict[float, List[Tuple[int, List[Tuple[float, float]]]]] = {}

    for idx in range(6):
        z_mm = round((idx + 1) * 0.030, 6)
        # 左侧 75° 自支撑陡壁（每层仅外移 0.008 mm < 45° 容差 0.030 mm），不应误判为 Down-skin
        x_left = -5.0 - idx * 0.008
        # 右侧自第 3 层起以每层 0.35 mm 显著外挑，形成典型悬垂下表面 Down-skin
        x_right = 5.0 if idx < 2 else (5.0 + (idx - 1) * 0.35)
        # 第 5~6 层顶部 y_top 由 5.0 内收至 2.0，在第 4 层形成大面积 Up-skin 台阶
        y_top = 5.0 if idx < 4 else 2.0
        layers[z_mm] = [(1, _rect_ring(x_left, -5.0, x_right, y_top, ccw=True))]

    # 在第 1~2 层右侧外侧预设网格支撑，验证跨文件支撑协同
    for idx in range(2):
        z_mm = round((idx + 1) * 0.030, 6)
        sup_layers[z_mm] = [
            (2, [(5.2, -4.5), (6.4, -4.5)]),
            (2, [(5.2, 0.0), (6.4, 0.0)]),
            (2, [(5.2, 4.5), (6.4, 4.5)]),
        ]
    return layers, sup_layers


def build_archetype3_multi_island_lattice() -> Dict[float, List[Tuple[int, List[Tuple[float, float]]]]]:
    """算例 3（3×3 多孤岛多孔阵列件）：验证逆风向 TSP 排序与多岛空跳优化性能。"""
    centers = [-8.0, 0.0, 8.0]
    layers: Dict[float, List[Tuple[int, List[Tuple[float, float]]]]] = {}
    for idx in range(3):
        z_mm = round((idx + 1) * 0.030, 6)
        rings: List[Tuple[int, List[Tuple[float, float]]]] = []
        for cy in centers:
            for cx in centers:
                rings.append((1, _rect_ring(cx - 2.0, cy - 2.0, cx + 2.0, cy + 2.0, ccw=True)))
                rings.append((0, _rect_ring(cx - 0.7, cy - 0.7, cx + 0.7, cy + 0.7, ccw=False)))
        layers[z_mm] = rings
    return layers


if __name__ == "__main__":
    pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sample_dir = os.path.join(pkg_root, "templates", "samples")
    out = generate_default_samples(sample_dir)
    for k, v in out.items():
        print(f"Generated {k}: {v}")
