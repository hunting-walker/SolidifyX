/**
 * 右侧抽屉输入解析辅助函数（将可选文本安全解析为有限浮点数并附带中文报错）。
 */
export function parseOptionalFinite(
  raw: string,
  label: string,
  opts?: { min?: number; positive?: boolean }
): { ok: true; value: number | null } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (trimmed === "") return { ok: true, value: null };
  const n = Number(trimmed);
  if (!Number.isFinite(n)) return { ok: false, error: `${label} 必须是合法数字` };
  if (opts?.positive && n <= 0) return { ok: false, error: `${label} 必须大于 0` };
  if (opts?.min !== undefined && n < opts.min) return { ok: false, error: `${label} 不能小于 ${opts.min}` };
  return { ok: true, value: n };
}
