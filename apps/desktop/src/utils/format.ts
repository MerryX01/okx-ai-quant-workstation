export function num(v: any): number | null {
  if (v === null || v === undefined || v === '') return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

export function fmtNum(v: any, digits = 2): string {
  const n = num(v)
  if (n === null) return '—'
  return n.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

export function fmtPrice(v: any): string {
  const n = num(v)
  if (n === null) return '—'
  const abs = Math.abs(n)
  const d = abs >= 1000 ? 2 : abs >= 1 ? 4 : abs >= 0.01 ? 6 : 8
  return n.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d })
}

export function fmtPct(v: any, digits = 2, signed = true): string {
  const n = num(v)
  if (n === null) return '—'
  const s = signed && n > 0 ? '+' : ''
  return `${s}${n.toFixed(digits)}%`
}

export function fmtCompact(v: any): string {
  const n = num(v)
  if (n === null) return '—'
  const a = Math.abs(n)
  if (a >= 1e12) return (n / 1e12).toFixed(2) + 'T'
  if (a >= 1e9) return (n / 1e9).toFixed(2) + 'B'
  if (a >= 1e6) return (n / 1e6).toFixed(2) + 'M'
  if (a >= 1e3) return (n / 1e3).toFixed(2) + 'K'
  return n.toFixed(2)
}

export function fmtTime(v: any): string {
  if (!v) return '—'
  const d = new Date(typeof v === 'number' ? v : v)
  if (Number.isNaN(d.getTime())) return String(v)
  const p = (x: number) => String(x).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

export function fmtTimeShort(v: any): string {
  if (!v) return '—'
  const d = new Date(typeof v === 'number' ? v : v)
  if (Number.isNaN(d.getTime())) return String(v)
  const p = (x: number) => String(x).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export function pnlClass(v: any): string {
  const n = num(v)
  if (n === null || n === 0) return 'flat'
  return n > 0 ? 'up' : 'down'
}

export function titleCase(s: any): string {
  if (s === null || s === undefined) return '—'
  return String(s).replace(/_/g, ' ')
}