// Small shared pieces: status chips, progress bars, confidence meters.
import type { DocStatus, ReviewStatus, Severity } from './api'

const DOC_STATUS: Record<DocStatus, [string, string]> = {
  queued: ['Queued', 'butter'],
  processing: ['Processing', 'sky'],
  processed: ['Processed', 'mint'],
  failed: ['Failed', 'rose'],
}

const REVIEW: Record<ReviewStatus, [string, string]> = {
  needs_review: ['Needs review', 'butter'],
  auto_approved: ['Passed checks', 'mint'],
  approved: ['Approved', 'mint'],
  rejected: ['Rejected', 'rose'],
}

const SEVERITY: Record<Severity, [string, string]> = {
  error: ['Error', 'rose'],
  warning: ['Check', 'butter'],
  info: ['Info', 'sky'],
}

export function DocChip({ status }: { status: DocStatus }) {
  const [label, tone] = DOC_STATUS[status]
  return <span className={`chip ${tone}`}>{label}</span>
}

export function ReviewChip({ status }: { status: ReviewStatus }) {
  const [label, tone] = REVIEW[status]
  return <span className={`chip ${tone}`}>{label}</span>
}

export function SeverityChip({ severity }: { severity: Severity }) {
  const [label, tone] = SEVERITY[severity]
  return <span className={`chip ${tone}`}>{label}</span>
}

export function Progress({ done, total, stage }: { done: number; total: number | null; stage: string | null }) {
  const pct = total ? Math.min(100, Math.round((done / total) * 100)) : null
  return (
    <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? undefined}
      aria-label={stage ? `${stage}` : 'progress'}>
      <div className="bar"><div className={pct === null ? 'fill indeterminate' : 'fill'} style={pct === null ? undefined : { width: `${pct}%` }} /></div>
      <span className="small">{stage || 'waiting'}{total ? ` · ${done}/${total}` : ''}</span>
    </div>
  )
}

export function Confidence({ value }: { value: number }) {
  const pct = Math.round(value * 100)
  const tone = value >= 0.85 ? 'mint' : value >= 0.6 ? 'butter' : 'rose'
  return (
    <span className="conf" title={`Confidence ${pct}%`}>
      <span className="meter"><span className={`fill ${tone}`} style={{ width: `${pct}%` }} /></span>
      <span className="small">{pct}%</span>
    </span>
  )
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="empty">{children}</div>
}

export function go(path: string) {
  window.location.hash = `/${path}`
}
