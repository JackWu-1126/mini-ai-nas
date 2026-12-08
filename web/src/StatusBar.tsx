import { useEffect, useState } from 'react'
import { getStatus, type Status } from './api'

export const POLL_INTERVAL_MS = 3000

export default function StatusBar() {
  const [status, setStatus] = useState<Status | null>(null)

  useEffect(() => {
    let alive = true
    const tick = async () => {
      try {
        const s = await getStatus()
        if (alive) setStatus(s)
      } catch {
        // 下一輪再試
      }
    }
    void tick()
    const timer = setInterval(() => void tick(), POLL_INTERVAL_MS)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [])

  if (!status) return <p className="status">讀取狀態中…</p>
  return (
    <p className="status">
      <span>已索引 {status.indexed} 張</span>
      {status.pending > 0 && <span>　處理中（尚有 {status.pending} 張）</span>}
      {!status.model_ready && <span>　模型載入中</span>}
    </p>
  )
}
