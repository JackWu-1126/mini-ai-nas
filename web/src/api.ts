export interface SearchResult {
  id: number
  path: string
  sha256: string
  score: number
  author: string | null
  license: string | null
}

export type SearchResponse =
  | { state: 'loading'; message: string; results: [] }
  | { state: 'ok'; results: SearchResult[]; low_match: boolean; threshold: number }

export interface Status {
  indexed: number
  pending: number
  model_ready: boolean
  device: 'cuda' | 'cpu' | null
  embedded_since_start: number
}

export interface PhotoDetail {
  id: number
  path: string
  sha256: string
  width: number
  height: number
  author: string | null
  author_profile_url: string | null
  license: string | null
  license_url: string | null
  source_url: string | null
  title: string | null
}

export class ApiError extends Error {}

async function errorMessage(res: Response): Promise<string> {
  try {
    const body = await res.json()
    if (body && typeof body.error === 'string') return body.error
  } catch {
    // ignore
  }
  return `伺服器錯誤（${res.status}）`
}

export async function search(q: string): Promise<SearchResponse> {
  const res = await fetch('/api/search', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ q }),
  })
  if (!res.ok) throw new ApiError(await errorMessage(res))
  return (await res.json()) as SearchResponse
}

export async function getStatus(): Promise<Status> {
  const res = await fetch('/api/status')
  if (!res.ok) throw new ApiError(await errorMessage(res))
  return (await res.json()) as Status
}

export async function getPhoto(id: number): Promise<PhotoDetail> {
  const res = await fetch(`/api/photos/${id}`)
  if (!res.ok) throw new ApiError(await errorMessage(res))
  return (await res.json()) as PhotoDetail
}

// 照片 ID 是路徑，換內容時 ID 不變，所以網址一律帶 ?v=<sha256>，避免瀏覽器用舊快取。
export function thumbUrl(id: number, sha256: string): string {
  return `/api/photos/${id}/thumb?v=${encodeURIComponent(sha256)}`
}

export function fullUrl(id: number, sha256: string): string {
  return `/api/photos/${id}/full?v=${encodeURIComponent(sha256)}`
}
