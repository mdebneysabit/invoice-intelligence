import { useEffect, useState } from 'react'
import { api, apiKey, setApiKey } from './api'
import { DocumentsView } from './views/Documents'
import { DocumentPage } from './views/DocumentPage'
import { InvoicesView } from './views/Invoices'
import { InvoicePage } from './views/InvoicePage'
import { SearchView } from './views/Search'

// Tiny hash router: #/documents, #/documents/<id>, #/invoices, #/invoices/<id>, #/search
function useRoute(): string[] {
  const read = () => (window.location.hash.replace(/^#\/?/, '') || 'documents').split('?')[0].split('/')
  const [route, setRoute] = useState(read)
  useEffect(() => {
    const on = () => setRoute(read())
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return route
}

function ApiKeyBox({ onDone }: { onDone: () => void }) {
  const [key, setKey] = useState(apiKey())
  return (
    <form className="keybox" onSubmit={(e) => { e.preventDefault(); setApiKey(key.trim()); onDone() }}>
      <label>
        API key
        <input type="password" value={key} onChange={(e) => setKey(e.target.value)} placeholder="X-API-Key" autoComplete="off" />
      </label>
      <button type="submit" className="btn">Save</button>
    </form>
  )
}

export default function App() {
  const [section, id] = useRoute()
  const [health, setHealth] = useState<Awaited<ReturnType<typeof api.health>> | null>(null)
  const [down, setDown] = useState(false)
  const [needKey, setNeedKey] = useState(false)
  const [, setTick] = useState(0)

  useEffect(() => {
    api.health().then((h) => { setHealth(h); setDown(false) }).catch(() => setDown(true))
  }, [])
  useEffect(() => {
    if (health?.auth_required && !apiKey()) setNeedKey(true)
  }, [health])

  const tab = (name: string, label: string) => (
    <a href={`#/${name}`} className={section === name ? 'active' : ''} aria-current={section === name ? 'page' : undefined}>{label}</a>
  )

  return (
    <div className="app">
      <header className="top">
        <a className="brand" href="#/documents">
          <span className="mark" aria-hidden>▤</span> Document Intelligence
        </a>
        <nav>
          {tab('documents', 'Documents')}
          {tab('invoices', 'Invoices')}
          {tab('search', 'Search')}
        </nav>
        <div className="engine">
          {down ? <span className="chip rose">API not reachable</span> : health && (
            <span className="chip sky" title="How fields are extracted">Extraction: {health.extractor}</span>
          )}
          <button className="link" onClick={() => setNeedKey((v) => !v)}>API key</button>
        </div>
      </header>
      {health?.demo && (
        <div className="demo-banner" role="note">
          <b>Public demo.</b> Sample invoices are loaded so you can look around. Please don't upload confidential documents:
          anyone with the link can see them{health.demo.retention_hours ? `, and uploads are deleted after ${health.demo.retention_hours} hours` : ''}.
          Limits: {health.demo.max_file_mb} MB and {health.demo.max_pages} pages per file. Extraction here is rule-based (no AI calls).
        </div>
      )}
      {needKey && <ApiKeyBox onDone={() => { setNeedKey(false); setTick((t) => t + 1) }} />}
      <main>
        {section === 'documents' && !id && <DocumentsView />}
        {section === 'documents' && id && <DocumentPage id={id} />}
        {section === 'invoices' && !id && <InvoicesView />}
        {section === 'invoices' && id && <InvoicePage id={id} />}
        {section === 'search' && <SearchView />}
      </main>
    </div>
  )
}
