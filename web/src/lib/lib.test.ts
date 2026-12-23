import { describe, expect, it } from 'vitest'
import type { JobStatus, Report } from '../api'
import { orderedLabels } from './classes'
import { clockTime, formatLocalWithZone, formatRecorded, incidentTime, mmss, relativeTime, timeRange } from './format'
import { reportToMarkdown } from './markdown'
import { severityStyle } from './severity'
import { markersByLabel, ticks } from './timeline'

describe('format', () => {
  it('formats timecodes', () => {
    expect(mmss(0)).toBe('00:00')
    expect(mmss(75.9)).toBe('01:15')
    expect(timeRange(18, 18.4)).toBe('00:18')
    expect(timeRange(40.9, 48.9)).toBe('00:40–00:48')
  })
  it('formats incident times with clock time first when known', () => {
    const base = { start_s: 2, end_s: 6, wall_start: null, wall_end: null }
    expect(incidentTime(base)).toBe('00:02–00:06')
    expect(incidentTime({ ...base, wall_start: '2026-11-16T23:55:02', wall_end: '2026-11-16T23:55:06' })).toBe(
      '23:55:02–23:55:06 (00:02–00:06)',
    )
    expect(incidentTime({ start_s: 18, end_s: 18, wall_start: '2026-11-16T23:58:58', wall_end: '2026-11-16T23:58:58' })).toBe(
      '23:58:58 (00:18)',
    )
    expect(clockTime('2026-11-17T00:00:04')).toBe('00:00:04') // across midnight
  })
  it('shows the recording start as camera time, without time-zone conversion', () => {
    expect(formatRecorded('2026-11-16T23:58:40')).toBe('16 Nov 2026, 23:58:40')
  })
  it('shows generated time in a local time zone with its name', () => {
    expect(formatLocalWithZone('2026-11-17T10:00:00+00:00', 'Europe/London')).toBe('17 Nov 2026, 10:00:00 GMT')
    expect(formatLocalWithZone('2026-07-01T10:00:00Z', 'Europe/London')).toBe('1 Jul 2026, 11:00:00 BST')
  })
  it('formats relative time', () => {
    const now = new Date('2026-11-17T12:00:00Z')
    expect(relativeTime('2026-11-17T11:59:30Z', now)).toBe('just now')
    expect(relativeTime('2026-11-17T11:45:00Z', now)).toBe('15 min ago')
  })
})

describe('classes', () => {
  it('keeps canonical order regardless of input order', () => {
    expect(orderedLabels(['bicycle', 'person', 'dog', 'car'])).toEqual(['person', 'car', 'bicycle', 'dog'])
  })
})

describe('severity', () => {
  it('maps every level to a label', () => {
    expect([1, 2, 3, 4, 5].map((s) => severityStyle(s).label)).toEqual(['Low', 'Low', 'Medium', 'High', 'Critical'])
  })
})

describe('reportToMarkdown', () => {
  const job = {
    job_id: 'abc',
    source: 'clip.mp4',
    recording_start: '2026-11-16T23:58:40',
    meta: { duration_s: 53.9, width: 768, height: 432, fps: 12 },
  } as JobStatus
  const report: Report = {
    job_id: 'abc', model: 'claude-sonnet-5-5', summary: 'Quiet night.', created_at: '2026-11-17T10:00:00Z',
    incidents: [
      { incident_id: 'I2', start_s: 40, end_s: 48, wall_start: '2026-11-16T23:59:20', wall_end: '2026-11-16T23:59:28', severity: 3, after_hours: true, labels: ['person'], title: 'Late', description: 'B', recommended_action: 'Review', candidate_ids: ['C2'] },
      { incident_id: 'I1', start_s: 2, end_s: 6, wall_start: '2026-11-16T23:58:42', wall_end: '2026-11-16T23:58:46', severity: 1, after_hours: false, labels: ['car'], title: 'Early', description: 'A', recommended_action: 'None', candidate_ids: ['C1'] },
    ],
  }
  it('renders incidents in time order with severity labels', () => {
    const md = reportToMarkdown(job, report, [{ label: 'person' }, { label: 'person' }] as never, 'Europe/London')
    expect(md).toContain('# Incident report: clip.mp4')
    expect(md).toContain('**Detections:** person 2')
    expect(md.indexOf('Early')).toBeLessThan(md.indexOf('Late'))
    expect(md).toContain('**Recorded:** 16 Nov 2026, 23:58:40 (camera time)')
    expect(md).toContain('**Generated:** 17 Nov 2026, 10:00:00 GMT by claude-sonnet-5-5')
    expect(md).toContain('### [23:59:20–23:59:28 (00:40–00:48)] Late')
    expect(md).toContain('**Severity:** 3/5 (Medium) · After hours')
    expect(md).toContain('**Severity:** 1/5 (Low)  ')
  })
})

describe('timeline', () => {
  it('picks a nice tick step', () => {
    expect(ticks(53.9)).toEqual([0, 10, 20, 30, 40, 50])
    expect(ticks(12)).toEqual([0, 2, 4, 6, 8, 10, 12])
    expect(ticks(0)).toEqual([0])
  })
  it('groups detections into one marker per label per frame', () => {
    const ev = (t: number, label: string, confidence: number) => ({ timestamp_s: t, label, confidence }) as never
    const lanes = markersByLabel([ev(2, 'person', 0.5), ev(2, 'person', 0.9), ev(4, 'person', 0.7), ev(2, 'car', 0.8)])
    expect(lanes.get('person')).toEqual([
      { label: 'person', timestamp_s: 2, count: 2, maxConfidence: 0.9 },
      { label: 'person', timestamp_s: 4, count: 1, maxConfidence: 0.7 },
    ])
    expect(lanes.get('car')?.length).toBe(1)
  })
})
