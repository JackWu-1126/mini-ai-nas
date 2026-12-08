import { useRef, useState, type FormEvent } from 'react'
import { search, thumbUrl, ApiError, type SearchResult } from './api'
import StatusBar from './StatusBar'
import PhotoDialog from './PhotoDialog'

export const MAX_QUERY_LENGTH = 200
const LOW_MATCH_HINT = '沒有很符合的照片，以下是最接近的'

type View =
  | { kind: 'idle' }
  | { kind: 'loading-model' }
  | { kind: 'results'; results: SearchResult[]; lowMatch: boolean }

export function barPercent(score: number, max: number): number {
  if (!(max > 0) || !(score > 0)) return 0
  return Math.min(100, (score / max) * 100)
}

export default function App() {
  const [query, setQuery] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [view, setView] = useState<View>({ kind: 'idle' })
  const [busy, setBusy] = useState(false)
  const [selected, setSelected] = useState<SearchResult | null>(null)
  const seq = useRef(0)

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    const q = query.trim()
    if (q === '') {
      setError('請輸入要找的內容')
      return
    }
    if ([...q].length > MAX_QUERY_LENGTH) {
      setError('搜尋文字不可超過 200 字')
      return
    }
    setError(null)
    const mine = ++seq.current
    setBusy(true)
    try {
      const res = await search(q)
      if (mine !== seq.current) return
      if (res.state === 'loading') setView({ kind: 'loading-model' })
      else setView({ kind: 'results', results: res.results, lowMatch: res.low_match })
    } catch (err) {
      if (mine !== seq.current) return
      setError(err instanceof ApiError ? err.message : '無法連到伺服器')
    } finally {
      if (mine === seq.current) setBusy(false)
    }
  }

  const max = view.kind === 'results' ? Math.max(0, ...view.results.map((r) => r.score)) : 0

  return (
    <main>
      <h1>相片搜尋</h1>
      <StatusBar />
      <form onSubmit={onSubmit} noValidate>
        <input
          type="search"
          aria-label="搜尋內容"
          placeholder="用一句話描述想找的照片，例如：海邊的夕陽"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <button type="submit" disabled={busy}>
          搜尋
        </button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {view.kind === 'loading-model' && <p className="notice">模型載入中，請稍後再試</p>}
      {view.kind === 'results' && (
        <section>
          {view.results.length === 0 ? (
            <p className="notice">沒有可顯示的照片（索引裡還沒有照片）</p>
          ) : (
            <>
              {view.lowMatch && <p className="notice low-match">{LOW_MATCH_HINT}</p>}
              <ul className="grid">
                {view.results.map((r) => (
                  <li key={r.id}>
                    <button type="button" className="thumb" onClick={() => setSelected(r)}>
                      <img src={thumbUrl(r.id, r.sha256)} alt={r.path} loading="lazy" />
                    </button>
                    <div className="score">
                      <span>{r.score.toFixed(4)}</span>
                      <div className="bar-track">
                        <div
                          className="bar"
                          data-testid="bar"
                          style={{ width: `${barPercent(r.score, max)}%` }}
                        />
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>
      )}
      {selected && <PhotoDialog photo={selected} onClose={() => setSelected(null)} />}
    </main>
  )
}
