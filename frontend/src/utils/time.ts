/**
 * 服务端时间解析统一入口（P2 时区统一）。
 *
 * 后端存储层约定为 UTC naive 字符串（如 "2026-12-18T03:04:05"），
 * 历史接口也可能返回无时区后缀的 ISO 字符串。浏览器 `new Date("...")`
 * 会把无时区字符串按本地时间解析（东八区显示偏 8 小时），
 * 这里统一按 UTC 解释；带时区后缀（Z / +08:00）的字符串保持原语义。
 */

/** 解析服务端返回的时间值（无时区字符串按 UTC 解释） */
export function parseServerDate(value: string | number | Date | null | undefined): Date {
  if (value instanceof Date) return value
  if (typeof value === 'number') return new Date(value)
  if (typeof value !== 'string') return new Date(NaN)

  const text = value.trim()
  if (!text) return new Date(NaN)

  // 纯日期（YYYY-MM-DD）保持浏览器默认的本地零点语义（无时间部分）
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return new Date(text)

  const hasZone = /(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(text)
  const iso = text.includes(' ') && !text.includes('T') ? text.replace(' ', 'T') : text
  return new Date(hasZone ? iso : `${iso}Z`)
}

/** 格式化服务端时间为本地化字符串；无效时间返回 fallback */
export function formatServerDate(
  value: string | number | Date | null | undefined,
  locale = 'zh-CN',
  options?: Intl.DateTimeFormatOptions,
  fallback = '—',
): string {
  const date = parseServerDate(value)
  if (Number.isNaN(date.getTime())) return fallback
  return date.toLocaleString(locale, options)
}
