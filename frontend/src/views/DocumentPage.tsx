import { useCallback, useEffect, useState } from 'react'
import { api, bytes, money, seconds, when, type DocumentDetail } from '../api'
import { DocChip, Empty, Progress, ReviewChip, go } from '../ui'

export function DocumentPage({ id }: { id: string }) {
  const [doc, setDoc] = useState<DocumentDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [page, setPage] = useState<{ page_no: number; text: string; method: string; ocr_confidence: number | null } | null>(null)

  const load = useCallback(() => api.document(id).then(setDoc).catch((e) => setError(e.message)), [id])
  useEffect(() => { load() }, [load])
  const active = doc && (doc.status === 'queued' || doc.status === 'processing' || doc.stage === 'indexing')
  useEffect(() => {
    if (!active) return
    const t = setInterval(load, 1200)
    return () => clearInterval(t)
  }, [active, load])

  if (error) return <Empty>{error}</Empty>
  if (!doc) return <Empty>Loading…</Empty>

  async function openFile() {
    const url = await api.fileUrl(id)
    window.open(url, '_blank', 'noopener')
  }

  return (
    <div className="stack">
      <a href="#/documents" className="small">← All documents</a>
      <div className="row between">
        <div>
          <h1>{doc.filename}</h1>
          <p className="muted small">{doc.kind} · {bytes(doc.size_bytes)} · uploaded {when(doc.created_at)}</p>
        </div>
        <div className="row">
          <DocChip status={doc.status} />
          <button className="btn" onClick={openFile}>Open original</button>
          {doc.status !== 'processing' && (
            <button className="btn" onClick={() => {
              if (doc.invoices.length === 0 || confirm('Reprocessing reads the file again and replaces its extracted invoices, including manual corrections and review decisions. Continue?'))
                api.reprocess(id).then(load).catch((e) => setError(e.message))
            }}>Reprocess</button>
          )}
          <button className="btn quiet" onClick={() => {
            if (confirm(`Delete ${doc.filename} and its extracted data? This cannot be undone.`)) api.deleteDocument(id).then(() => go('documents'))
          }}>Delete</button>
        </div>
      </div>
      {active && doc.status !== 'processed' && <Progress done={doc.pages_done} total={doc.pages_total} stage={doc.stage} />}
      {doc.status === 'processed' && doc.stage === 'indexing' && <p className="note sky">Results are ready. Building the search index for this file…</p>}
      {doc.status === 'failed' && <p className="note rose">{doc.error}</p>}
      {doc.notes?.length > 0 && <ul className="note butter">{doc.notes.map((n) => <li key={n}>{n}</li>)}</ul>}

      <section>
        <h2>Invoices found <span className="muted">({doc.invoices.length})</span></h2>
        {doc.invoices.length === 0 ? <Empty>{doc.status === 'processed' ? 'No invoice was found in this file.' : 'Not processed yet.'}</Empty> : (
          <table className="grid">
            <thead><tr><th>Where</th><th>Invoice</th><th>Supplier</th><th>Date</th><th className="num">Total</th><th>Status</th><th className="num">Issues</th></tr></thead>
            <tbody>
              {doc.invoices.map((i) => (
                <tr key={i.id} className="clickable" onClick={() => go(`invoices/${i.id}`)}>
                  <td className="small">{i.sheet_name ? `Sheet ${i.sheet_name}` : i.page_from === i.page_to ? `Page ${i.page_from}` : `Pages ${i.page_from}–${i.page_to}`}</td>
                  <td><a href={`#/invoices/${i.id}`} onClick={(e) => e.stopPropagation()}>{i.invoice_number || <em>no number</em>}</a></td>
                  <td>{i.supplier_name || '—'}</td>
                  <td>{i.invoice_date || '—'}</td>
                  <td className="num">{money(i.total, i.currency)}</td>
                  <td><ReviewChip status={i.review_status} /></td>
                  <td className="num">{i.error_count ? <span className="chip rose">{i.error_count}</span> : null} {i.warning_count ? <span className="chip butter">{i.warning_count}</span> : null}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <div className="cols">
        <section>
          <h2>Pages</h2>
          {doc.pages.length === 0 ? <Empty>No pages.</Empty> : (
            <div className="pages">
              {doc.pages.map((p) => (
                <button key={p.page_no} className={`pagebtn ${p.method}`} onClick={() => api.page(id, p.page_no).then(setPage)}
                  title={p.error || `${p.method}${p.ocr_confidence ? `, OCR confidence ${p.ocr_confidence}%` : ''}`}>
                  <b>{p.sheet_name ? p.sheet_name : p.page_no}</b>
                  <span className="small">{p.method === 'text_layer' ? 'text' : p.method}{p.ocr_confidence ? ` ${Math.round(p.ocr_confidence)}%` : ''}</span>
                </button>
              ))}
            </div>
          )}
          {page && (
            <div className="pagetext">
              <div className="row between"><b>Page {page.page_no} · {page.method}{page.ocr_confidence ? ` · OCR confidence ${page.ocr_confidence}%` : ''}</b>
                <button className="link" onClick={() => setPage(null)}>Close</button></div>
              <pre>{page.text || '(no text)'}</pre>
            </div>
          )}
        </section>
        <section>
          <h2>Processing history</h2>
          <ol className="timeline">
            {doc.events.map((e, i) => (
              <li key={i} className={e.status}>
                <span className="small muted">{when(e.created_at)}</span>
                <b>{e.stage}</b> {e.status !== 'info' && <span className="small muted">{e.status}</span>}
                {e.duration_ms !== null && <span className="small muted"> · {seconds(e.duration_ms)}</span>}
                {e.message && <div className="small">{e.message}</div>}
              </li>
            ))}
          </ol>
        </section>
      </div>
    </div>
  )
}
