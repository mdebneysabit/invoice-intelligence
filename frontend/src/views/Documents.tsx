import { useCallback, useEffect, useRef, useState } from 'react'
import { api, bytes, seconds, upload, when, type DocumentRow } from '../api'
import { DocChip, Empty, Progress, go } from '../ui'

const ACCEPT = '.pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv'

function Stats() {
  const [s, setS] = useState<Awaited<ReturnType<typeof api.stats>> | null>(null)
  useEffect(() => {
    const load = () => api.stats().then(setS).catch(() => undefined)
    load()
    const t = setInterval(load, 4000)
    return () => clearInterval(t)
  }, [])
  if (!s) return null
  const inv = Object.values(s.invoices).reduce((a, b) => a + b, 0)
  const docs = Object.values(s.documents).reduce((a, b) => a + b, 0)
  return (
    <section className="stats" aria-label="Summary">
      <div className="stat mint"><b>{docs}</b><span>documents</span></div>
      <div className="stat sky"><b>{inv}</b><span>invoices extracted</span></div>
      <a className="stat butter" href="#/invoices?review_status=needs_review"><b>{s.invoices.needs_review || 0}</b><span>need review</span></a>
      <div className="stat rose"><b>{s.documents.failed || 0}</b><span>failed files</span></div>
      <div className="stat lilac"><b>{s.processing.avg_ms ? seconds(Math.round(s.processing.avg_ms)) : '—'}</b><span>average per file</span></div>
    </section>
  )
}

export function DocumentsView() {
  const [docs, setDocs] = useState<DocumentRow[]>([])
  const [total, setTotal] = useState(0)
  const [filter, setFilter] = useState('')
  const [drag, setDrag] = useState(false)
  const [busy, setBusy] = useState<number | null>(null)
  const [message, setMessage] = useState<{ tone: string; text: string } | null>(null)
  const input = useRef<HTMLInputElement>(null)

  const load = useCallback(() => {
    const params: Record<string, string> = { limit: '200' }
    if (filter) params.status = filter
    return api.documents(params).then((r) => { setDocs(r.items); setTotal(r.total) })
  }, [filter])

  useEffect(() => { load().catch((e) => setMessage({ tone: 'rose', text: e.message })) }, [load])
  // Poll while anything is waiting or running.
  const active = docs.some((d) => d.status === 'queued' || d.status === 'processing' || d.stage === 'indexing')
  useEffect(() => {
    if (!active) return
    const t = setInterval(() => load().catch(() => undefined), 1200)
    return () => clearInterval(t)
  }, [active, load])

  async function send(files: File[]) {
    if (!files.length) return
    setMessage(null)
    setBusy(0)
    try {
      const r = await upload(files, setBusy)
      const parts = [`${r.accepted.length} file(s) uploaded and queued.`]
      if (r.rejected.length) parts.push(`Not accepted: ${r.rejected.map((x) => `${x.filename} (${x.error})`).join('; ')}`)
      setMessage({ tone: r.rejected.length ? 'butter' : 'mint', text: parts.join(' ') })
      await load()
    } catch (e) {
      setMessage({ tone: 'rose', text: (e as Error).message })
    } finally {
      setBusy(null)
    }
  }

  const failed = docs.filter((d) => d.status === 'failed').length

  return (
    <div className="stack">
      <Stats />
      <section
        className={`drop ${drag ? 'over' : ''}`}
        onDragOver={(e) => { e.preventDefault(); setDrag(true) }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); send(Array.from(e.dataTransfer.files)) }}
      >
        <h1>Upload documents</h1>
        <p>Drop invoices, receipts, scans, photos or spreadsheets here, or{' '}
          <button className="link" onClick={() => input.current?.click()}>choose files</button>.
        </p>
        <p className="small muted">PDF, JPG, PNG, TIFF, XLSX, XLS and CSV · several at once · a PDF may hold many invoices</p>
        <input ref={input} type="file" multiple accept={ACCEPT} hidden
          onChange={(e) => { send(Array.from(e.target.files || [])); e.target.value = '' }} />
        {busy !== null && <div className="progress"><div className="bar"><div className="fill" style={{ width: `${busy}%` }} /></div><span className="small">Uploading {busy}%</span></div>}
        {message && <p className={`note ${message.tone}`} role="status">{message.text}</p>}
      </section>

      <section>
        <div className="row between">
          <h2>Documents <span className="muted">({total})</span></h2>
          <div className="row">
            <select value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter by status">
              <option value="">All statuses</option>
              <option value="queued">Queued</option>
              <option value="processing">Processing</option>
              <option value="processed">Processed</option>
              <option value="failed">Failed</option>
            </select>
            {failed > 0 && (
              <button className="btn" onClick={() => api.reprocessFailed().then(load)}>Retry {failed} failed</button>
            )}
          </div>
        </div>
        {docs.length === 0 ? <Empty>No documents yet. Upload some above.</Empty> : (
          <table className="grid">
            <thead>
              <tr><th>File</th><th>Status</th><th className="num">Pages</th><th className="num">Invoices</th><th className="num">To review</th><th className="num">Time</th><th>Uploaded</th></tr>
            </thead>
            <tbody>
              {docs.map((d) => (
                <tr key={d.id} className="clickable" onClick={() => go(`documents/${d.id}`)}>
                  <td>
                    <a href={`#/documents/${d.id}`} onClick={(e) => e.stopPropagation()}>{d.filename}</a>
                    <div className="small muted">{d.kind} · {bytes(d.size_bytes)}</div>
                  </td>
                  <td>
                    <DocChip status={d.status} />
                    {(d.status === 'processing' || d.status === 'queued') && <Progress done={d.pages_done} total={d.pages_total} stage={d.stage} />}
                    {d.status === 'failed' && <div className="small err">{d.error}</div>}
                    {d.status === 'processed' && d.stage === 'indexing' && <div className="small muted">indexing for search…</div>}
                  </td>
                  <td className="num">{d.pages_total ?? '—'}</td>
                  <td className="num">{d.status === 'processed' ? d.invoice_count : '—'}</td>
                  <td className="num">{d.review_count ? <span className="chip butter">{d.review_count}</span> : d.status === 'processed' ? '0' : '—'}</td>
                  <td className="num">{seconds(d.timings?.total_ms ?? null)}</td>
                  <td className="small">{when(d.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  )
}
