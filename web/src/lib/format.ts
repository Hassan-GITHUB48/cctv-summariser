/** 75.4 -> "01:15" (timecodes in the console are mm:ss; videos here are short clips). */
export function mmss(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
}

/** "01:15–01:22", or a single timecode when start and end round to the same second. */
export function timeRange(start: number, end: number): string {
  return mmss(start) === mmss(end) ? mmss(start) : `${mmss(start)}–${mmss(end)}`
}

/** "2026-11-16T23:59:20" -> "23:59:20". Read from the string, never via Date, so no time-zone shift. */
export function clockTime(iso: string): string {
  return iso.slice(11, 19)
}

/**
 * Incident time for display: "23:55:02–23:55:06 (00:02–00:06)" when clock times are known,
 * otherwise the video offsets alone.
 */
export function incidentTime(inc: { start_s: number; end_s: number; wall_start: string | null; wall_end: string | null }): string {
  const video = timeRange(inc.start_s, inc.end_s)
  if (!inc.wall_start || !inc.wall_end) return video
  const a = clockTime(inc.wall_start)
  const b = clockTime(inc.wall_end)
  return `${a === b ? a : `${a}–${b}`} (${video})`
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** Camera-local recording start "2026-11-16T23:58:40" -> "16 Nov 2026, 23:58:40" (no conversion). */
export function formatRecorded(iso: string): string {
  const [y, m, d] = iso.slice(0, 10).split('-').map(Number)
  return `${d} ${MONTHS[m - 1]} ${y}, ${clockTime(iso)}`
}

/** A UTC timestamp in the viewer's local time with the zone, e.g. "17 Nov 2026, 10:00:00 GMT". */
export function formatLocalWithZone(iso: string, timeZone?: string): string {
  return new Intl.DateTimeFormat('en-GB', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
    timeZoneName: 'short',
    timeZone,
  }).format(new Date(iso))
}

export function relativeTime(iso: string, now: Date = new Date()): string {
  const diff = (now.getTime() - new Date(iso).getTime()) / 1000
  if (diff < 60) return 'just now'
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`
  if (diff < 86400) return `${Math.floor(diff / 3600)} h ago`
  return new Date(iso).toLocaleDateString()
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}
