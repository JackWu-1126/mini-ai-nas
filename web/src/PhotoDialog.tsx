import { useEffect, useState } from 'react'
import { fullUrl, getPhoto, type PhotoDetail, type SearchResult } from './api'

const NOT_PROVIDED = '未提供'

function fileName(path: string): string {
  const parts = path.split(/[\\/]/)
  return parts[parts.length - 1] || path
}

function Linked({ text, href }: { text: string | null; href: string | null }) {
  if (!text) return <>{NOT_PROVIDED}</>
  if (!href) return <>{text}</>
  return (
    <a href={href} target="_blank" rel="noreferrer noopener">
      {text}
    </a>
  )
}

export default function PhotoDialog({ photo, onClose }: { photo: SearchResult; onClose: () => void }) {
  const [detail, setDetail] = useState<PhotoDetail | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let alive = true
    setDetail(null)
    setFailed(false)
    getPhoto(photo.id).then(
      (d) => alive && setDetail(d),
      () => alive && setFailed(true),
    )
    return () => {
      alive = false
    }
  }, [photo.id, photo.sha256])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  // 以伺服器最新的 sha256 為準；還沒回來時先用搜尋結果的。
  const sha = detail?.sha256 ?? photo.sha256
  const author = detail ? detail.author : photo.author
  const license = detail ? detail.license : photo.license

  return (
    <div className="dialog-backdrop">
      <div className="dialog" role="dialog" aria-modal="true" aria-label="大圖">
        <button type="button" className="close" onClick={onClose}>
          關閉
        </button>
        <img className="full" src={fullUrl(photo.id, sha)} alt={fileName(photo.path)} />
        <dl className="meta">
          <dt>檔名</dt>
          <dd>{fileName(photo.path)}</dd>
          <dt>作者</dt>
          <dd data-testid="author">
            <Linked text={author} href={detail?.author_profile_url ?? null} />
          </dd>
          <dt>授權</dt>
          <dd data-testid="license">
            <Linked text={license} href={detail?.license_url ?? null} />
          </dd>
          {detail?.source_url && (
            <>
              <dt>來源</dt>
              <dd>
                <a href={detail.source_url} target="_blank" rel="noreferrer noopener">
                  {detail.source_url}
                </a>
              </dd>
            </>
          )}
        </dl>
        {failed && <p className="error">讀取照片資訊失敗</p>}
      </div>
    </div>
  )
}
