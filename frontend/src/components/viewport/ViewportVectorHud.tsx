/**
 * 单条选中轨迹的浮动详情 HUD（展示局部/全局坐标、长度、功率、速度/驻留及前后等待时间）。
 */
import React from "react";
import type { PickedVectorInfo } from "../../types";
import { ZONE_META } from "../../types";
import { IconClose } from "../Icons";

interface ViewportVectorHudProps {
  pickedVec: PickedVectorInfo;
  onClose: () => void;
}

export const ViewportVectorHud: React.FC<ViewportVectorHudProps> = ({ pickedVec, onClose }) => {
  const angleDeg = !pickedVec.is_spot
    ? (Math.atan2(pickedVec.y2 - pickedVec.y1, pickedVec.x2 - pickedVec.x1) * 180) / Math.PI
    : 0;

  return (
    <div
      className="hud-card"
      onPointerDown={(ev) => ev.stopPropagation()}
      onPointerUp={(ev) => ev.stopPropagation()}
      onClick={(ev) => ev.stopPropagation()}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <strong>
          轨迹 #{pickedVec.vec_id} · {ZONE_META[pickedVec.zone]?.label || pickedVec.zone}
          {pickedVec.enabled === false ? " [已禁用]" : ""}
        </strong>
        <button
          className="btn icon-btn"
          aria-label="关闭轨迹详情"
          onClick={(ev) => {
            ev.stopPropagation();
            onClose();
          }}
        >
          <IconClose size={13} />
        </button>
      </div>
      <div className="hud-grid">
        <span className="hud-k">零件/层号</span>
        <span>
          Part {pickedVec.part_id} / L{pickedVec.layer_num} (Z={pickedVec.z_mm.toFixed(3)} mm)
        </span>
        <span className="hud-k">执行序/类型</span>
        <span>
          #{pickedVec.exec_order} · {pickedVec.is_spot ? "定点点熔" : "线性扫描"}
        </span>
        <span className="hud-k">激光功率</span>
        <span>{pickedVec.power_w.toFixed(2)} W</span>
        <span className="hud-k">{pickedVec.is_spot ? "驻留时间" : "扫描速度"}</span>
        <span>
          {pickedVec.is_spot
            ? `${(pickedVec.speed_or_dwell * 1000).toFixed(3)} ms`
            : `${pickedVec.speed_or_dwell.toFixed(1)} mm/s`}
        </span>
        <span className="hud-k">{pickedVec.is_spot ? "单点能量" : "线能量密度"}</span>
        <span>
          {pickedVec.is_spot
            ? `${(pickedVec.power_w * pickedVec.speed_or_dwell * 1000).toFixed(3)} mJ`
            : `${(pickedVec.power_w / Math.max(pickedVec.speed_or_dwell, 1e-6)).toFixed(4)} J/mm`}
        </span>
        <span className="hud-k">长度 / 区块</span>
        <span>
          {pickedVec.length_mm.toFixed(3)} mm · 岛 #{pickedVec.island_id} · 第 {pickedVec.round_id} 轮
        </span>
        {!pickedVec.is_spot && (
          <>
            <span className="hud-k">扫描方向</span>
            <span>
              {angleDeg.toFixed(1)}° · <span style={{ color: "#10b981" }}>●起</span> →{" "}
              <span style={{ color: "#f97316" }}>▲终</span>
              {pickedVec.reverse_dir ? " [已翻转]" : ""}
            </span>
          </>
        )}
        <span className="hud-k">前后等待</span>
        <span>
          {pickedVec.before_wait_s.toFixed(4)}s / {pickedVec.after_wait_s.toFixed(4)}s
        </span>
        <span className="hud-k">
          <span style={{ color: "#10b981" }}>●</span> 局部起点
        </span>
        <span>
          ({pickedVec.x1.toFixed(3)}, {pickedVec.y1.toFixed(3)})
        </span>
        <span className="hud-k">
          <span style={{ color: "#f97316" }}>▲</span> 局部终点
        </span>
        <span>
          ({pickedVec.x2.toFixed(3)}, {pickedVec.y2.toFixed(3)})
        </span>
      </div>
    </div>
  );
};
