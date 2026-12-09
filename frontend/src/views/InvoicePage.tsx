import { useEffect, useState } from 'react'
import { api, FIELD_LABELS, money, when, type InvoiceDetail, type LineItem } from '../api'
import { Confidence, Empty, ReviewChip, SeverityChip } from '../ui'

const SOURCE: Record<string, string> = { rules: 'rules', llm: 'AI', table: 'spreadsheet', manual: 'corrected' }

function show(v: unknown): string {
  if (v === null || v === undefined || v === '') return '—'
  if (Array.isArray(v)) return `${v.length} line item(s)`
  return String(v)
}

export function InvoicePage({ id }: { id: string }) {
  const [inv, setInv] = useState<InvoiceDetail | null>(null)
  const [edits, setEdits] = useState<Record<string, string>>({})
  const [items, setItems] = useState<LineItem[] | null>(null)
  const [reason, setReason] = useState('')
  const [msg, setMsg] = useState<{ tone: string; text: string } | null>(null)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    api.invoice(id).then((d) => { setInv(d); setEdits({}); setItems(null) }).catch((e) => setMsg({ tone: 'rose', text: e.message }))
  }, [id])

  if (!inv) return msg ? <Empty>{msg.text}</Empty> : <Empty>Loading…</Empty>

  const changed = Object.keys(edits).filter((k) => (edits[k] ?? '') !== (inv.fields[k].value ?? ''))
  const dirty = changed.length > 0 || items !== null

  async function save() {
    if (!inv) return
    setSaving(true); setMsg(null)
    try {
      const fields = Object.fromEntries(changed.map((k) => [k, edits[k] === '' ? null : edits[k]]))
      const d = await api.correct(inv.id, { fields, line_items: items ?? undefined, reason: reason || undefined })
      setInv(d); setEdits({}); setItems(null); setReason('')
      setMsg({ tone: 'mint', text: `Saved. Checks were run again: ${d.issues.filter((i) => i.severity !== 'info').length} issue(s) left.` })
    } catch (e) {
      setMsg({ tone: 'rose', text: (e as Error).message })
    } finally {
      setSaving(false)
    }
  }

  async function review(status: 'approved' | 'rejected' | 'needs_review') {
    if (!inv) return
    try {
      setInv(await api.review(inv.id, status, reason || undefined))
      setMsg({ tone: 'mint', text: status === 'approved' ? 'Approved.' : status === 'rejected' ? 'Rejected.' : 'Sent back to review.' })
    } catch (e) { setMsg({ tone: 'rose', text: (e as Error).message }) }
  }

  const lines = items ?? inv.invoice.line_items
  const issuesFor = (field: string) => inv.issues.filter((i) => i.field === field && i.severity !== 'info')
  const where = inv.sheet_name ? `sheet ${inv.sheet_name}` : inv.page_from === inv.page_to ? `page ${inv.page_from}` : `pages ${inv.page_from}–${inv.page_to}`

  return (
    <div className="stack">
      <a href={`#/documents/${inv.document_id}`} className="small">← {inv.filename}</a>
      <div className="row between">
        <div>
          <h1>Invoice {inv.invoice.invoice_number ? String(inv.invoice.invoice_number) : <em>without number</em>}</h1>
          <p className="muted small">From {inv.filename}, {where} · extracted by {inv.extractor === 'llm+rules' ? 'AI + rules' : inv.extractor}
            {inv.ocr_confidence ? ` · OCR confidence ${inv.ocr_confidence}%` : ''}</p>
        </div>
        <div className="row">
          <ReviewChip status={inv.review_status} />
          <button className="btn primary" onClick={() => review('approved')} disabled={dirty}>Approve</button>
          <button className="btn" onClick={() => review('rejected')} disabled={dirty}>Reject</button>
          {(inv.review_status === 'approved' || inv.review_status === 'rejected') && <button className="link" onClick={() => review('needs_review')}>Undo</button>}
        </div>
      </div>
      {msg && <p className={`note ${msg.tone}`} role="status">{msg.text}</p>}

      <section>
        <h2>Checks</h2>
        {inv.issues.length === 0 ? <p className="note mint">All checks passed.</p> : (
          <ul className="issues">
            {inv.issues.map((i, n) => (
              <li key={n} className={i.severity}>
                <SeverityChip severity={i.severity} /> {i.message}
                {typeof i.details?.other_invoice_id === 'string' && <> <a href={`#/invoices/${i.details.other_invoice_id}`}>Open the other one</a></>}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section>
        <h2>Fields</h2>
        <p className="small muted">Each value shows the text it was read from. Edit a value to correct it; checks run again when you save.</p>
        <table className="grid fields">
          <thead><tr><th>Field</th><th>Value</th><th>Confidence</th><th>Read from</th></tr></thead>
          <tbody>
            {Object.keys(FIELD_LABELS).map((k) => {
              const f = inv.fields[k]
              const value = edits[k] ?? f.value ?? ''
              const bad = issuesFor(k)
              return (
                <tr key={k} className={bad.some((b) => b.severity === 'error') ? 'has-error' : bad.length ? 'has-warning' : ''}>
                  <th scope="row">{FIELD_LABELS[k]}</th>
                  <td>
                    <input aria-label={FIELD_LABELS[k]} value={value} onChange={(e) => setEdits({ ...edits, [k]: e.target.value })}
                      placeholder="not found" className={changed.includes(k) ? 'edited' : ''}
                      type={k === 'invoice_date' ? 'date' : 'text'} inputMode={['subtotal', 'tax', 'total'].includes(k) ? 'decimal' : undefined} />
                  </td>
                  <td>{f.value !== null ? <Confidence value={f.confidence} /> : <span className="small muted">—</span>}
                    {f.source && <span className="chip lilac">{SOURCE[f.source] || f.source}</span>}</td>
                  <td className="small">
                    {f.evidence ? <q className="evidence">{f.evidence}</q> : <span className="muted">—</span>}
                    {f.note && <div className="muted">{f.note}</div>}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </section>

      <section>
        <div className="row between">
          <h2>Line items <span className="muted">({lines.length})</span></h2>
          {items === null
            ? <button className="btn" onClick={() => setItems(inv.invoice.line_items.map((l) => ({ ...l })))}>Edit line items</button>
            : <button className="btn" onClick={() => setItems([...items, { description: '', quantity: '', unit_price: '', amount: '' }])}>Add line</button>}
        </div>
        {lines.length === 0 ? <Empty>No line items were found.</Empty> : (
          <table className="grid">
            <thead><tr><th>Description</th><th className="num">Qty</th><th className="num">Unit price</th><th className="num">Amount</th>{items && <th />}</tr></thead>
            <tbody>
              {lines.map((l, n) => items ? (
                <tr key={n}>
                  {(['description', 'quantity', 'unit_price', 'amount'] as const).map((c) => (
                    <td key={c} className={c === 'description' ? '' : 'num'}>
                      <input aria-label={`${c} line ${n + 1}`} value={l[c] ?? ''} onChange={(e) => {
                        const next = [...items]; next[n] = { ...next[n], [c]: e.target.value }; setItems(next)
                      }} />
                    </td>
                  ))}
                  <td><button className="link" onClick={() => setItems(items.filter((_, i) => i !== n))}>Remove</button></td>
                </tr>
              ) : (
                <tr key={n} title={l.evidence || undefined}>
                  <td>{l.description || '—'}</td>
                  <td className="num">{l.quantity !== null ? Number(l.quantity).toLocaleString() : '—'}</td>
                  <td className="num">{money(l.unit_price)}</td>
                  <td className="num">{money(l.amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {dirty && (
        <section className="savebar">
          <label className="wide">Reason (optional)<input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. checked against the paper copy" /></label>
          <button className="btn primary" onClick={save} disabled={saving}>{saving ? 'Saving…' : `Save ${changed.length + (items ? 1 : 0)} change(s)`}</button>
          <button className="link" onClick={() => { setEdits({}); setItems(null) }}>Discard</button>
        </section>
      )}

      {inv.notes.length > 0 && (
        <section>
          <h2>Extraction notes</h2>
          <ul className="small">{inv.notes.map((n) => <li key={n}>{n}</li>)}</ul>
        </section>
      )}

      <section>
        <h2>Change history</h2>
        {inv.corrections.length === 0 ? <p className="small muted">No manual changes yet.</p> : (
          <table className="grid">
            <thead><tr><th>When</th><th>Field</th><th>Before</th><th>After</th><th>Reason</th></tr></thead>
            <tbody>
              {inv.corrections.map((c, n) => (
                <tr key={n}><td className="small">{when(c.created_at)}</td><td>{FIELD_LABELS[c.field] || c.field.replace('_', ' ')}</td>
                  <td>{show(c.old_value)}</td><td>{show(c.new_value)}</td><td className="small">{c.reason || ''}</td></tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  )
}
