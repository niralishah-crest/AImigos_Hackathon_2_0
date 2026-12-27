const nf = new Intl.NumberFormat('en-US')

export const fmtInt = (n: number) => nf.format(n)

export const fmtCount = (n: number, one: string) => `${fmtInt(n)} ${one}${n === 1 ? '' : 's'}`

export function fmtCost(usd: number) {
  if (usd === 0) return '$0'
  if (usd < 0.01) return `$${usd.toFixed(4)}`
  if (usd < 0.1) return `$${usd.toFixed(3)}`
  return `$${usd.toFixed(2)}`
}

export function fmtDuration(ms: number) {
  if (ms < 1000) return `${ms} ms`
  const s = ms / 1000
  if (s < 60) return `${s.toFixed(1)} s`
  const m = Math.floor(s / 60)
  const rest = Math.round(s % 60)
  if (m < 60) return rest ? `${m} min ${rest} s` : `${m} min`
  return `${Math.floor(m / 60)} h ${m % 60} min`
}

const dtf = new Intl.DateTimeFormat('en-GB', {
  day: 'numeric',
  month: 'short',
  hour: '2-digit',
  minute: '2-digit',
})

export const fmtDateTime = (iso: string) => dtf.format(new Date(iso))

const monthDay = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
const monthOnly = new Intl.DateTimeFormat('en-GB', { month: 'short', year: 'numeric' })

/** Accepts yyyy, yyyy-mm or yyyy-mm-dd */
export function fmtPartialDate(d: string) {
  const parts = d.split('-')
  if (parts.length === 1) return d
  const date = new Date(Date.UTC(+parts[0], +parts[1] - 1, +(parts[2] ?? 1)))
  return parts.length === 2 ? monthOnly.format(date) : monthDay.format(date)
}

export function relativeTime(iso: string, now = Date.now()) {
  const diff = Math.round((now - new Date(iso).getTime()) / 60000)
  if (diff < 1) return 'just now'
  if (diff < 60) return `${diff} min ago`
  const h = Math.round(diff / 60)
  if (h < 24) return `${h} h ago`
  return fmtDateTime(iso)
}

export function plural(n: number, one: string, many = `${one}s`) {
  return `${fmtInt(n)} ${n === 1 ? one : many}`
}
