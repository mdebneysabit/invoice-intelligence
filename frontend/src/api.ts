// Thin client for the REST API. The optional API key is kept in this browser only.

export type Severity = 'error' | 'warning' | 'info'
export type ReviewStatus = 'needs_review' | 'auto_approved' | 'approved' | 'rejected'
export type DocStatus = 'queued' | 'processing' | 'processed' | 'failed'

export interface DocumentRow {
  id: string
  filename: string
  kind: string
  size_bytes: number
  status: DocStatus
  stage: string | null
  pages_total: number | null
  pages_done: number
  error: string | null
  notes: string[]
  timings: Record<string, number | null>
  created_at: string
  processed_at: string | null
  invoice_count: number
  review_count: number
  error_count: number
}

export interface InvoiceRow {
  id: string
  document_id: string
  filename: string
  seq: number
  page_from: number | null
  page_to: number | null
  sheet_name: string | null
  invoice_number: string | null
  invoice_date: string | null
  supplier_name: string | null
  customer_name: string | null
  subtotal: string | null
  tax: string | null
  total: string | null
  currency: string | null
  review_status: ReviewStatus
  error_count: number
  warning_count: number
  extractor: string
}

export interface DocumentDetail extends DocumentRow {
  pages: { page_no: number; method: string; ocr_confidence: number | null; sheet_name: string | null; error: string | null; chars: number }[]
  invoices: InvoiceRow[]
  events: { stage: string; status: string; message: string | null; duration_ms: number | null; job_id: number | null; created_at: string }[]
  jobs: { id: number; status: string; attempts: number; max_attempts: number; last_error: string | null }[]
}

export interface FieldInfo {
  value: string | null
  confidence: number
  evidence: string | null
  source: string | null
  note: string | null
}

export interface LineItem {
  description: string | null
  quantity: string | null
  unit_price: string | null
  amount: string | null
  evidence?: string | null
}

export interface Issue {
  code: string
  severity: Severity
  field: string | null
  message: string
  details: Record<string, unknown> | null
}

export interface InvoiceDetail {
  id: string
  document_id: string
  filename: string
  page_from: number | null
  page_to: number | null
  sheet_name: string | null
  review_status: ReviewStatus
  extractor: string
  ocr_confidence: number | null
  invoice: Record<string, unknown> & { line_items: LineItem[] }
  fields: Record<string, FieldInfo>
  notes: string[]
  issues: Issue[]
  corrections: { field: string; old_value: unknown; new_value: unknown; reason: string | null; corrected_by: string | null; created_at: string }[]
}

export interface SearchHit {
  document_id: string
  filename: string
  page_no: number | null
  invoice_id: string | null
  invoice_number: string | null
  supplier_name: string | null
  score: number
  snippet: string
  matched_by?: string
}

export const FIELD_LABELS: Record<string, string> = {
  invoice_number: 'Invoice number',
  invoice_date: 'Invoice date',
  supplier_name: 'Supplier',
  customer_name: 'Customer',
  subtotal: 'Subtotal',
  tax: 'Tax',
  total: 'Total',
  currency: 'Currency',
}

export function apiKey(): string {
  return localStorage.getItem('apiKey') || ''
}

export function setApiKey(key: string) {
  if (key) localStorage.setItem('apiKey', key)
  else localStorage.removeItem('apiKey')
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (apiKey()) headers.set('X-API-Key', apiKey())
  if (init.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  const res = await fetch(path, { ...init, headers })
  const text = await res.text()
  const data = text ? JSON.parse(text) : null
  if (!res.ok) {
    const detail = data?.detail
    const msg = typeof detail === 'string' ? detail : Array.isArray(detail) ? detail.map((d: { msg: string }) => d.msg).join('; ') : res.statusText
    throw new ApiError(res.status, msg || `Request failed (${res.status})`)
  }
  return data as T
}

export const api = {
  health: () => request<{ ok: boolean; extractor: string; auth_required: boolean; queue: { queued: number; running: number }; demo: { retention_hours: number; max_file_mb: number; max_pages: number } | null }>('/api/health'),
  stats: () => request<{ documents: Record<string, number>; invoices: Record<string, number>; issues: { code: string; severity: Severity; n: number }[]; processing: { n: number; avg_ms: number | null; pages: number | null } }>('/api/stats'),
  documents: (params: Record<string, string> = {}) => request<{ total: number; items: DocumentRow[] }>(`/api/documents?${new URLSearchParams(params)}`),
  document: (id: string) => request<DocumentDetail>(`/api/documents/${id}`),
  page: (id: string, n: number) => request<{ page_no: number; text: string; method: string; ocr_confidence: number | null }>(`/api/documents/${id}/pages/${n}`),
  reprocess: (id: string) => request<{ job_id: number }>(`/api/documents/${id}/reprocess`, { method: 'POST' }),
  reprocessFailed: () => request<{ requeued: number }>('/api/jobs/reprocess-failed', { method: 'POST' }),
  deleteDocument: (id: string) => request<{ deleted: string }>(`/api/documents/${id}`, { method: 'DELETE' }),
  invoices: (params: Record<string, string>) => request<{ total: number; items: InvoiceRow[] }>(`/api/invoices?${new URLSearchParams(params)}`),
  invoice: (id: string) => request<InvoiceDetail>(`/api/invoices/${id}`),
  correct: (id: string, body: { fields: Record<string, string | null>; line_items?: LineItem[]; reason?: string }) =>
    request<InvoiceDetail>(`/api/invoices/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  review: (id: string, status: ReviewStatus, reason?: string) =>
    request<InvoiceDetail>(`/api/invoices/${id}/review`, { method: 'POST', body: JSON.stringify({ status, reason }) }),
  search: (q: string, mode: string) => request<{ items: SearchHit[] }>(`/api/search?${new URLSearchParams({ q, mode })}`),
  fileUrl: async (id: string) => {
    const res = await fetch(`/api/documents/${id}/file`, { headers: apiKey() ? { 'X-API-Key': apiKey() } : {} })
    if (!res.ok) throw new ApiError(res.status, 'Could not open the file')
    return URL.createObjectURL(await res.blob())
  },
}

// Upload with a progress callback (fetch can't report upload progress).
export function upload(files: File[], onProgress: (pct: number) => void): Promise<{ accepted: { id: string; filename: string }[]; rejected: { filename: string; error: string }[] }> {
  return new Promise((resolve, reject) => {
    const form = new FormData()
    files.forEach((f) => form.append('files', f))
    const xhr = new XMLHttpRequest()
    xhr.open('POST', '/api/documents')
    if (apiKey()) xhr.setRequestHeader('X-API-Key', apiKey())
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((e.loaded / e.total) * 100))
    xhr.onload = () => {
      let data: { detail?: string; accepted?: unknown[]; rejected?: { filename: string; error: string }[] } = {}
      try { data = JSON.parse(xhr.responseText) } catch { /* not JSON */ }
      if (xhr.status === 202 || (xhr.status === 400 && data.rejected)) resolve(data as never)
      else reject(new ApiError(xhr.status, data.detail || `Upload failed (${xhr.status})`))
    }
    xhr.onerror = () => reject(new ApiError(0, 'Network error: is the API running?'))
    xhr.send(form)
  })
}

// ---------- formatting ----------

export function money(v: string | null | undefined, currency?: string | null): string {
  if (v === null || v === undefined || v === '') return '—'
  const n = Number(v)
  if (Number.isNaN(n)) return String(v)
  const s = n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  return currency ? `${currency} ${s}` : s
}

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

export function when(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  return d.toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

export function seconds(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—'
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`
}
