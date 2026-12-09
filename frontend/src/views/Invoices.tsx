import { useEffect, useState } from 'react'
import { api, money, type InvoiceRow } from '../api'
import { Empty, ReviewChip, go } from '../ui'

const ISSUES: [string, string][] = [
  ['', 'Any issue'], ['total_mismatch', 'Total does not add up'], ['line_items_mismatch', 'Line items do not add up'],
  ['missing_field', 'Missing field'], ['low_confidence', 'Low confidence'], ['duplicate_invoice', 'Duplicate'],
  ['cross_check_mismatch', 'Differs from another file'], ['cross_verified', 'Matched another file'],
  ['ambiguous_date', 'Ambiguous date'], ['future_date', 'Future date'],
]

function initialFilters(): Record<string, string> {
  const q = window.location.hash.split('?')[1]
  return Object.fromEntries(new URLSearchParams(q || ''))
}

export function InvoicesView() {
  const [f, setF] = useState<Record<string, string>>(initialFilters)
  const [rows, setRows] = useState<InvoiceRow[]>([])
  const [total, setTotal] = useState(0)
  const [offset, setOffset] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const limit = 50

  useEffect(() => {
    const params: Record<string, string> = { limit: String(limit), offset: String(offset) }
    for (const [k, v] of Object.entries(f)) if (v) params[k] = v
    const t = setTimeout(() => {
      api.invoices(params).then((r) => { setRows(r.items); setTotal(r.total); setError(null) }).catch((e) => setError(e.message))
    }, 250)
    return () => clearTimeout(t)
  }, [f, offset])

  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => { setOffset(0); setF({ ...f, [k]: e.target.value }) }

  return (
    <div className="stack">
      <h1>Invoices</h1>
      <form className="filters" onSubmit={(e) => e.preventDefault()} aria-label="Filter invoices">
        <label className="wide">Keyword<input value={f.q || ''} onChange={set('q')} placeholder="Number, supplier, customer or item" /></label>
        <label>Supplier<input value={f.supplier || ''} onChange={set('supplier')} /></label>
        <label>Status
          <select value={f.review_status || ''} onChange={set('review_status')}>
            <option value="">All</option><option value="needs_review">Needs review</option>
            <option value="auto_approved">Passed checks</option><option value="approved">Approved</option><option value="rejected">Rejected</option>
          </select>
        </label>
        <label>Issue
          <select value={f.issue || ''} onChange={set('issue')}>{ISSUES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
        </label>
        <label>Currency<input value={f.currency || ''} onChange={set('currency')} maxLength={3} placeholder="USD" className="short" /></label>
        <label>From<input type="date" value={f.date_from || ''} onChange={set('date_from')} /></label>
        <label>To<input type="date" value={f.date_to || ''} onChange={set('date_to')} /></label>
        <label>Min total<input type="number" value={f.min_total || ''} onChange={set('min_total')} className="short" /></label>
        <label>Max total<input type="number" value={f.max_total || ''} onChange={set('max_total')} className="short" /></label>
        <label>Sort
          <select value={f.sort || 'newest'} onChange={set('sort')}>
            <option value="newest">Newest</option><option value="date">Invoice date</option><option value="total">Total</option>
            <option value="supplier">Supplier</option><option value="issues">Most issues</option>
          </select>
        </label>
        <button type="button" className="link" onClick={() => { setOffset(0); setF({}) }}>Clear</button>
      </form>
      {error && <p className="note rose">{error}</p>}
      <p className="small muted">{total} invoice(s)</p>
      {rows.length === 0 ? <Empty>No invoices match.</Empty> : (
        <table className="grid">
          <thead><tr><th>Invoice</th><th>Supplier</th><th>Customer</th><th>Date</th><th className="num">Total</th><th>Status</th><th className="num">Issues</th><th>File</th></tr></thead>
          <tbody>
            {rows.map((i) => (
              <tr key={i.id} className="clickable" onClick={() => go(`invoices/${i.id}`)}>
                <td><a href={`#/invoices/${i.id}`} onClick={(e) => e.stopPropagation()}>{i.invoice_number || <em>no number</em>}</a></td>
                <td>{i.supplier_name || '—'}</td>
                <td>{i.customer_name || '—'}</td>
                <td>{i.invoice_date || '—'}</td>
                <td className="num">{money(i.total, i.currency)}</td>
                <td><ReviewChip status={i.review_status} /></td>
                <td className="num">{i.error_count ? <span className="chip rose">{i.error_count}</span> : null} {i.warning_count ? <span className="chip butter">{i.warning_count}</span> : null}</td>
                <td className="small muted">{i.filename}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {total > limit && (
        <div className="row">
          <button className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>Previous</button>
          <span className="small">{offset + 1}–{Math.min(offset + limit, total)} of {total}</span>
          <button className="btn" disabled={offset + limit >= total} onClick={() => setOffset(offset + limit)}>Next</button>
        </div>
      )}
    </div>
  )
}
