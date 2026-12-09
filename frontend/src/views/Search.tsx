import { useState } from 'react'
import { api, type SearchHit } from '../api'
import { Empty } from '../ui'

const MODES: [string, string, string][] = [
  ['hybrid', 'Best of both', 'Exact words and meaning, merged'],
  ['keyword', 'Exact words', 'Full-text search over every page'],
  ['semantic', 'Meaning', 'Finds related wording, e.g. "laptop repairs" finds "notebook servicing"'],
]

// ts_headline marks matches with << >>; render them as <mark> without using HTML from the server.
function Snippet({ text }: { text: string }) {
  const parts = text.split(/(<<.*?>>)/g)
  return <>{parts.map((p, i) => p.startsWith('<<') ? <mark key={i}>{p.slice(2, -2)}</mark> : <span key={i}>{p}</span>)}</>
}

export function SearchView() {
  const [q, setQ] = useState('')
  const [mode, setMode] = useState('hybrid')
  const [hits, setHits] = useState<SearchHit[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function run(e?: React.FormEvent, m = mode) {
    e?.preventDefault()
    if (!q.trim()) return
    setBusy(true); setError(null)
    try { setHits((await api.search(q.trim(), m)).items) } catch (err) { setError((err as Error).message) } finally { setBusy(false) }
  }

  return (
    <div className="stack">
      <h1>Search documents</h1>
      <form className="searchbar" onSubmit={run} role="search">
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder='e.g. "toner cartridges from Apex" or INV-2026-1034' aria-label="Search" autoFocus />
        <button className="btn primary" disabled={busy}>{busy ? 'Searching…' : 'Search'}</button>
      </form>
      <div className="modes" role="radiogroup" aria-label="Search mode">
        {MODES.map(([v, label, hint]) => (
          <button key={v} role="radio" aria-checked={mode === v} className={`chip ${mode === v ? 'mint on' : ''}`} title={hint}
            onClick={() => { setMode(v); if (hits) run(undefined, v) }}>{label}</button>
        ))}
        <span className="small muted">{MODES.find((m) => m[0] === mode)?.[2]}</span>
      </div>
      {error && <p className="note rose">{error}</p>}
      {hits && (hits.length === 0 ? <Empty>Nothing found.</Empty> : (
        <ol className="hits">
          {hits.map((h, i) => (
            <li key={i}>
              <div className="row between">
                <a href={h.invoice_id ? `#/invoices/${h.invoice_id}` : `#/documents/${h.document_id}`}>
                  <b>{h.invoice_number ? `Invoice ${h.invoice_number}` : h.filename}</b>
                  {h.supplier_name && <span className="muted"> · {h.supplier_name}</span>}
                </a>
                <span className="small muted">
                  {h.filename}{h.page_no ? ` · page ${h.page_no}` : ''}
                  {h.matched_by && <span className="chip lilac">{h.matched_by === 'both' ? 'words + meaning' : h.matched_by === 'keyword' ? 'words' : 'meaning'}</span>}
                </span>
              </div>
              <p className="snippet"><Snippet text={h.snippet} /></p>
            </li>
          ))}
        </ol>
      ))}
    </div>
  )
}
