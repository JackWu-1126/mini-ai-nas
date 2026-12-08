import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, within, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from './App'

type Handler = (url: string, init?: RequestInit) => unknown
let handlers: Record<string, Handler>
let fetchMock: ReturnType<typeof vi.fn>

const STATUS = { indexed: 5, pending: 0, model_ready: true, device: 'cpu', embedded_since_start: 0 }

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function mkResults(n: number, base = 0.3) {
  return Array.from({ length: n }, (_, i) => ({
    id: i + 1,
    path: `dir/photo${i + 1}.jpg`,
    sha256: `sha${i + 1}`,
    score: Number((base - i * 0.01).toFixed(4)),
    author: null,
    license: null,
  }))
}

beforeEach(() => {
  handlers = {
    '/api/status': () => jsonResponse(STATUS),
    '/api/search': () => jsonResponse({ state: 'ok', results: [], low_match: false, threshold: 0.2 }),
  }
  fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const key = Object.keys(handlers).find((k) => url === k || url.startsWith(k + '?'))
    if (!key) return jsonResponse({ error: 'not found' }, 404)
    return handlers[key](url, init) as Response
  })
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const searchCalls = () => fetchMock.mock.calls.filter((c) => String(c[0]) === '/api/search')
const statusCalls = () => fetchMock.mock.calls.filter((c) => String(c[0]) === '/api/status')

async function doSearch(text: string) {
  const user = userEvent.setup()
  const box = screen.getByLabelText('搜尋內容')
  await user.clear(box)
  if (text) await user.click(box), await user.paste(text)
  await user.click(screen.getByRole('button', { name: '搜尋' }))
}

describe('AC-5 空查詢與過長查詢', () => {
  it('空白時不呼叫 fetch 搜尋，顯示請輸入要找的內容', async () => {
    render(<App />)
    await doSearch('   ')
    expect(await screen.findByText('請輸入要找的內容')).toBeTruthy()
    expect(searchCalls()).toHaveLength(0)
  })

  it('201 字不送出，200 字會送出', async () => {
    render(<App />)
    await doSearch('字'.repeat(201))
    expect(await screen.findByText('搜尋文字不可超過 200 字')).toBeTruthy()
    expect(searchCalls()).toHaveLength(0)
    await doSearch('字'.repeat(200))
    await waitFor(() => expect(searchCalls()).toHaveLength(1))
  })

  it('伺服器回 400 時顯示伺服器的錯誤訊息', async () => {
    handlers['/api/search'] = () => jsonResponse({ error: '搜尋文字不可超過 200 字' }, 400)
    render(<App />)
    await doSearch('貓')
    expect(await screen.findByText('搜尋文字不可超過 200 字')).toBeTruthy()
  })
})

describe('AC-17 結果格狀、分數、長條、大圖', () => {
  beforeEach(() => {
    handlers['/api/search'] = () =>
      jsonResponse({ state: 'ok', results: mkResults(20, 0.4), low_match: false, threshold: 0.2 })
  })

  it('顯示 20 張、分數文字，最高分長條 100%，其他依比例', async () => {
    render(<App />)
    await doSearch('貓')
    const bars = await screen.findAllByTestId('bar')
    expect(bars).toHaveLength(20)
    expect(screen.getAllByRole('img')).toHaveLength(20)
    expect(screen.getByText('0.4000')).toBeTruthy()
    expect(screen.getByText('0.3900')).toBeTruthy()
    expect((bars[0] as HTMLElement).style.width).toBe('100%')
    expect(parseFloat((bars[1] as HTMLElement).style.width)).toBeCloseTo((0.39 / 0.4) * 100, 5)
    expect(parseFloat((bars[19] as HTMLElement).style.width)).toBeCloseTo((0.21 / 0.4) * 100, 5)
    expect(screen.queryByText('沒有很符合的照片，以下是最接近的')).toBeNull()
  })

  it('點縮圖開大圖顯示檔名、作者、授權，關閉後回到結果', async () => {
    handlers['/api/photos/1'] = () =>
      jsonResponse({
        id: 1, path: 'dir/photo1.jpg', sha256: 'sha1', width: 10, height: 10,
        author: '王小明', author_profile_url: 'https://example.org/u', license: 'CC BY 2.0',
        license_url: 'https://example.org/l', source_url: null, title: null,
      })
    render(<App />)
    await doSearch('貓')
    const user = userEvent.setup()
    await user.click((await screen.findAllByRole('img'))[0])
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('photo1.jpg')).toBeTruthy()
    expect(await within(dialog).findByText('王小明')).toBeTruthy()
    expect(within(dialog).getByText('CC BY 2.0')).toBeTruthy()
    await user.click(within(dialog).getByRole('button', { name: '關閉' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getAllByTestId('bar')).toHaveLength(20)
  })
})

describe('AC-13 出處顯示', () => {
  it('author 與 license 是 null 時顯示「未提供」', async () => {
    handlers['/api/search'] = () =>
      jsonResponse({ state: 'ok', results: mkResults(1), low_match: false, threshold: 0.2 })
    handlers['/api/photos/1'] = () =>
      jsonResponse({
        id: 1, path: 'a.jpg', sha256: 'sha1', width: 1, height: 1, author: null,
        author_profile_url: null, license: null, license_url: null, source_url: null, title: null,
      })
    render(<App />)
    await doSearch('貓')
    const user = userEvent.setup()
    await user.click((await screen.findAllByRole('img'))[0])
    const dialog = await screen.findByRole('dialog')
    await waitFor(() => expect(handlers['/api/photos/1']).toBeDefined())
    expect(within(dialog).getByTestId('author').textContent).toBe('未提供')
    expect(within(dialog).getByTestId('license').textContent).toBe('未提供')
  })
})

describe('AC-18 快取網址帶 ?v=<sha256>', () => {
  it('縮圖與大圖 src 含 ?v=sha256，sha256 變了 src 跟著變', async () => {
    let sha = 'aaa111'
    handlers['/api/search'] = () =>
      jsonResponse({
        state: 'ok',
        results: [{ id: 7, path: 'x.jpg', sha256: sha, score: 0.3, author: null, license: null }],
        low_match: false,
        threshold: 0.2,
      })
    handlers['/api/photos/7'] = () =>
      jsonResponse({
        id: 7, path: 'x.jpg', sha256: sha, width: 1, height: 1, author: null,
        author_profile_url: null, license: null, license_url: null, source_url: null, title: null,
      })
    render(<App />)
    await doSearch('貓')
    const thumb = (await screen.findAllByRole('img'))[0]
    expect(thumb.getAttribute('src')).toBe('/api/photos/7/thumb?v=aaa111')
    const user = userEvent.setup()
    await user.click(thumb)
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('img').getAttribute('src')).toBe('/api/photos/7/full?v=aaa111')
    await user.click(within(dialog).getByRole('button', { name: '關閉' }))

    sha = 'bbb222'
    await doSearch('貓')
    await waitFor(() =>
      expect(screen.getAllByRole('img')[0].getAttribute('src')).toBe('/api/photos/7/thumb?v=bbb222'),
    )
  })
})

describe('AC-20 模型載入中', () => {
  it('搜尋回 state=loading 時顯示「模型載入中」', async () => {
    handlers['/api/search'] = () => jsonResponse({ state: 'loading', message: '模型載入中', results: [] })
    render(<App />)
    await doSearch('貓')
    expect(await screen.findByText(/模型載入中，請稍後再試/)).toBeTruthy()
    expect(screen.queryByTestId('bar')).toBeNull()
  })

  it('狀態 model_ready=false 時顯示「模型載入中」', async () => {
    handlers['/api/status'] = () => jsonResponse({ ...STATUS, model_ready: false })
    render(<App />)
    expect(await screen.findByText(/模型載入中/)).toBeTruthy()
  })
})

describe('AC-22 低分提示', () => {
  it('low_match 時顯示提示，且仍顯示結果', async () => {
    handlers['/api/search'] = () =>
      jsonResponse({ state: 'ok', results: mkResults(3, 0.1), low_match: true, threshold: 0.2 })
    render(<App />)
    await doSearch('飛機')
    expect(await screen.findByText('沒有很符合的照片，以下是最接近的')).toBeTruthy()
    expect(screen.getAllByTestId('bar')).toHaveLength(3)
  })
})

describe('AC-14 狀態輪詢', () => {
  it('每 3 秒呼叫 /api/status，顯示已索引與處理中，數字更新不重新整理', async () => {
    vi.useFakeTimers()
    let status = { ...STATUS, indexed: 5, pending: 2 }
    handlers['/api/status'] = () => jsonResponse(status)
    render(<App />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(statusCalls()).toHaveLength(1)
    expect(screen.getByText('已索引 5 張')).toBeTruthy()
    expect(screen.getByText(/處理中/)).toBeTruthy()

    status = { ...STATUS, indexed: 7, pending: 0 }
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2900)
    })
    expect(statusCalls()).toHaveLength(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    expect(statusCalls()).toHaveLength(2)
    expect(screen.getByText('已索引 7 張')).toBeTruthy()
    expect(screen.queryByText(/處理中/)).toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })
    expect(statusCalls()).toHaveLength(3)
  })
})

describe('補充規則', () => {
  it('字數以 Unicode 字元計：200 個 emoji 可送出，201 個不行', async () => {
    render(<App />)
    await doSearch('😀'.repeat(201))
    expect(await screen.findByText('搜尋文字不可超過 200 字')).toBeTruthy()
    expect(searchCalls()).toHaveLength(0)
    await doSearch('😀'.repeat(200))
    await waitFor(() => expect(searchCalls()).toHaveLength(1))
  })

  it('大圖網址用詳情 API 回傳的最新 sha256', async () => {
    handlers['/api/search'] = () =>
      jsonResponse({ state: 'ok', results: mkResults(1), low_match: false, threshold: 0.2 })
    handlers['/api/photos/1'] = () =>
      jsonResponse({
        id: 1, path: 'a.jpg', sha256: 'newsha', width: 1, height: 1, author: null,
        author_profile_url: null, license: null, license_url: null, source_url: null, title: null,
      })
    render(<App />)
    await doSearch('貓')
    const user = userEvent.setup()
    await user.click((await screen.findAllByRole('img'))[0])
    const dialog = await screen.findByRole('dialog')
    await waitFor(() =>
      expect(within(dialog).getByRole('img').getAttribute('src')).toBe('/api/photos/1/full?v=newsha'),
    )
  })

  it('連不到伺服器（fetch reject）時顯示「無法連到伺服器」', async () => {
    handlers['/api/search'] = () => {
      throw new TypeError('Failed to fetch')
    }
    render(<App />)
    await doSearch('貓')
    expect(await screen.findByText('無法連到伺服器')).toBeTruthy()
  })
})
