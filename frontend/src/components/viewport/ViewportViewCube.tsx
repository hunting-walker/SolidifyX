/**
 * 视口右上角 CSS 3D 姿态指示方块（ViewCube），通过 ref 接收相机四元数并支持点击切预设视角。
 */
import React, { useImperativeHandle, useRef } from "react";
import * as THREE from "three";
import type { CameraPreset } from "../../types";

export interface ViewCubeHandle {
  syncQuaternion: (q: THREE.Quaternion) => void;
}

interface ViewportViewCubeProps {
  onApplyPreset: (preset: CameraPreset) => void;
}

const AX_LEN = 22;
const CX = 34;
const CY = 34;

export const ViewportViewCube = React.forwardRef<ViewCubeHandle, ViewportViewCubeProps>(
  ({ onApplyPreset }, ref) => {
    const lineXRef = useRef<SVGLineElement | null>(null);
    const lineYRef = useRef<SVGLineElement | null>(null);
    const lineZRef = useRef<SVGLineElement | null>(null);
    const lblXRef = useRef<SVGCircleElement | null>(null);
    const lblYRef = useRef<SVGCircleElement | null>(null);
    const lblZRef = useRef<SVGCircleElement | null>(null);
    const txtXRef = useRef<SVGTextElement | null>(null);
    const txtYRef = useRef<SVGTextElement | null>(null);
    const txtZRef = useRef<SVGTextElement | null>(null);

    const invQRef = useRef(new THREE.Quaternion());
    const vxRef = useRef(new THREE.Vector3());
    const vyRef = useRef(new THREE.Vector3());
    const vzRef = useRef(new THREE.Vector3());

    useImperativeHandle(ref, () => ({
      syncQuaternion: (q: THREE.Quaternion) => {
        invQRef.current.copy(q).invert();
        const vx = vxRef.current.set(1, 0, 0).applyQuaternion(invQRef.current);
        const vy = vyRef.current.set(0, 1, 0).applyQuaternion(invQRef.current);
        const vz = vzRef.current.set(0, 0, 1).applyQuaternion(invQRef.current);

        const updateAxis = (
          v: THREE.Vector3,
          line: SVGLineElement | null,
          dot: SVGCircleElement | null,
          txt: SVGTextElement | null
        ) => {
          const sx = (CX + v.x * AX_LEN).toFixed(1);
          const sy = (CY - v.y * AX_LEN).toFixed(1);
          if (line) {
            line.setAttribute("x2", sx);
            line.setAttribute("y2", sy);
            line.setAttribute("opacity", v.z >= -0.05 ? "1" : "0.45");
          }
          if (dot) {
            dot.setAttribute("cx", sx);
            dot.setAttribute("cy", sy);
            dot.setAttribute("opacity", v.z >= -0.05 ? "1" : "0.55");
          }
          if (txt) {
            txt.setAttribute("x", sx);
            txt.setAttribute("y", String(Number(sy) + 3.2));
          }
        };

        updateAxis(vx, lineXRef.current, lblXRef.current, txtXRef.current);
        updateAxis(vy, lineYRef.current, lblYRef.current, txtYRef.current);
        updateAxis(vz, lineZRef.current, lblZRef.current, txtZRef.current);
      },
    }));

    return (
      <div
        className="viewport-viewcube"
        onPointerDown={(e) => e.stopPropagation()}
        onPointerUp={(e) => e.stopPropagation()}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="viewcube-card">
          <svg width={68} height={68} viewBox="0 0 68 68" style={{ display: "block" }}>
            <circle cx={CX} cy={CY} r={28} fill="rgba(255,255,255,0.025)" stroke="rgba(255,255,255,0.08)" strokeWidth={1} />
            <line ref={lineXRef} x1={CX} y1={CY} x2={CX + 18} y2={CY + 8} stroke="#ef4444" strokeWidth={2} />
            <line ref={lineYRef} x1={CX} y1={CY} x2={CX - 18} y2={CY + 8} stroke="#10b981" strokeWidth={2} />
            <line ref={lineZRef} x1={CX} y1={CY} x2={CX} y2={CY - 20} stroke="#22d3ee" strokeWidth={2} />
            <circle ref={lblXRef} cx={CX + 18} cy={CY + 8} r={7} fill="#ef4444" style={{ cursor: "pointer" }} onClick={() => onApplyPreset("right")} />
            <circle ref={lblYRef} cx={CX - 18} cy={CY + 8} r={7} fill="#10b981" style={{ cursor: "pointer" }} onClick={() => onApplyPreset("front")} />
            <circle ref={lblZRef} cx={CX} cy={CY - 20} r={7} fill="#22d3ee" style={{ cursor: "pointer" }} onClick={() => onApplyPreset("top")} />
            <text ref={txtXRef} x={CX + 18} y={CY + 11.2} fontSize={8.5} fontWeight={700} fill="#111214" textAnchor="middle" style={{ pointerEvents: "none" }}>
              X
            </text>
            <text ref={txtYRef} x={CX - 18} y={CY + 11.2} fontSize={8.5} fontWeight={700} fill="#111214" textAnchor="middle" style={{ pointerEvents: "none" }}>
              Y
            </text>
            <text ref={txtZRef} x={CX} y={CY - 16.8} fontSize={8.5} fontWeight={700} fill="#111214" textAnchor="middle" style={{ pointerEvents: "none" }}>
              Z
            </text>
          </svg>
          <div className="viewcube-presets">
            {(
              [
                ["iso", "ISO", "等轴测视图"],
                ["top", "顶", "顶视图"],
                ["front", "前", "前视图"],
                ["right", "右", "右视图"],
                ["fit", "适", "居中适应"],
              ] as [CameraPreset, string, string][]
            ).map(([preset, lbl, tip]) => (
              <button key={preset} type="button" title={tip} onClick={() => onApplyPreset(preset)}>
                {lbl}
              </button>
            ))}
          </div>
        </div>
      </div>
    );
  }
);
