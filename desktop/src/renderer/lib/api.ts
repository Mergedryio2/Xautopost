export type TypingMode = 'simulate' | 'paste'

export type Operator = {
  id: number
  name: string
  avatar_color: string
  rotation_interval_seconds: number
  // 1 = sequential (legacy behavior). Up to 6 parallel posts per operator.
  parallel_posts: number
  // 'simulate' = type char-by-char (current, human-like). 'paste' = insert
  // the whole text instantly via a paste event.
  typing_mode: TypingMode
  created_at: string
  last_login_at: string | null
}

export type Health = { status: string; version: string }

export type XAccountOut = {
  id: number
  handle: string
  display_name: string | null
  status: string
  // 0 = unlimited (no daily ceiling).
  daily_limit: number
  default_prompt_id: number | null
  reply_prompt_id: number | null
  posting_enabled: boolean
  run_mode: 'post_only' | 'reply_only' | 'both'
  min_interval_seconds: number
  max_interval_seconds: number
  active_hours_start: number
  active_hours_end: number
  last_post_at: string | null
  reply_last_run_at: string | null
  last_scan_at: string | null
  scan_status: 'idle' | 'running' | 'error'
  scanned_tweet_count: number
  created_at: string
  // Live: true while the scheduler has Playwright actively driving X.
  // Populated server-side from in-memory tracker, not the database.
  is_posting: boolean
  // Live: true while the tweet scanner is actively scraping this account.
  // scan_progress = number of tweets collected so far in the in-flight scan.
  is_scanning: boolean
  scan_progress: number
}

export type XAccountUpdate = Partial<{
  default_prompt_id: number | null
  reply_prompt_id: number | null
  posting_enabled: boolean
  run_mode: 'post_only' | 'reply_only' | 'both'
  daily_limit: number
  min_interval_seconds: number
  max_interval_seconds: number
  active_hours_start: number
  active_hours_end: number
}>

export type PostLogOut = {
  id: number
  x_account_id: number | null
  timestamp: string
  content: string | null
  status: string
  detail: string | null
  tweet_url: string | null
}

export type LoginTaskStatus = 'waiting' | 'success' | 'failed' | 'canceled'

export type LoginStatusOut = {
  status: LoginTaskStatus
  handle: string | null
  account_id: number | null
  error: string | null
}

export type AiProvider = 'openai' | 'gemini'

export type ApiKeyOut = {
  id: number
  provider: AiProvider
  label: string | null
  created_at: string
}

export type PromptMode = 'ai' | 'manual' | 'reply'
export type ReplySource = 'ai' | 'manual'
export type ReplyTargetMode = 'single' | 'latest_n' | 'all'

export type PromptOut = {
  id: number
  name: string
  body: string
  mode: PromptMode
  decorate_emoji: boolean
  decorate_letters: boolean
  provider: AiProvider
  model: string
  fallback_text: string | null
  target_tweet_id: string | null
  reply_repeat_limit: number
  reply_source: ReplySource
  reply_target_mode: ReplyTargetMode
  reply_target_count: number
  target_tweet_url: string | null
  created_at: string
}

export type TweetOut = {
  id: number
  tweet_id: string
  url: string
  text_preview: string | null
  has_media: boolean
  is_reply: boolean
  is_retweet: boolean
  is_pinned: boolean
  posted_at: string | null
  scraped_at: string
  // When the row first entered the index (scan or link). Bangkok local.
  added_at: string | null
  deleted_at: string | null
  // 'scan' = found by the profile scraper; 'manual' = added by link.
  source: 'scan' | 'manual'
  // false = someone else's post (only possible via link).
  is_own: boolean
}

export type ScanStatusOut = {
  scan_status: 'idle' | 'running' | 'error'
  last_scan_at: string | null
  scanned_tweet_count: number
  scan_error: string | null
  running: boolean
  tweets_collected_so_far: number
}

export type TweetCountOut = {
  total: number
  live: number
  with_media: number
}

export type GenerateOut = {
  text: string
  provider: string
  model: string
  media_ids: number[]
}

export type MediaKind = 'image' | 'video'

export type MediaAssetOut = {
  id: number
  filename: string
  original_name: string | null
  mime_type: string
  kind: MediaKind
  size_bytes: number
  created_at: string
}

let baseUrl: string | null = null
let token: string | null = null

const OPERATOR_STORAGE_KEY = 'xautopost.currentOperatorId'

function readStoredOperatorId(): number | null {
  try {
    const raw = localStorage.getItem(OPERATOR_STORAGE_KEY)
    if (!raw) return null
    const n = Number(raw)
    return Number.isFinite(n) && n > 0 ? n : null
  } catch {
    return null
  }
}

let currentOperatorId: number | null = readStoredOperatorId()

export function setCurrentOperator(id: number | null) {
  currentOperatorId = id
  try {
    if (id === null) localStorage.removeItem(OPERATOR_STORAGE_KEY)
    else localStorage.setItem(OPERATOR_STORAGE_KEY, String(id))
  } catch {
    // storage unavailable — keep in-memory state only
  }
}

export function getCurrentOperatorId(): number | null {
  return currentOperatorId
}

export class NotLoggedInError extends Error {
  constructor() {
    super('not_logged_in')
    this.name = 'NotLoggedInError'
  }
}

async function ensureInit() {
  if (baseUrl && token) return
  const info = await window.api.getSidecarInfo()
  if (!info.port || !info.token) throw new Error('sidecar not ready')
  baseUrl = `http://127.0.0.1:${info.port}`
  token = info.token
}

// Endpoints handled WITHOUT the get_current_operator dependency on the backend.
// Everything else requires X-Operator-Id and we refuse to call it without one.
function isPublicPath(path: string, method: string): boolean {
  if (path === '/health' || path === '/version') return true
  if (path === '/operators' && (method === 'GET' || method === 'POST')) return true
  if (path === '/operators/login' && method === 'POST') return true
  // Password recovery — no active session needed.
  if (/^\/operators\/\d+\/reset-passphrase$/.test(path) && method === 'POST') return true
  return false
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  await ensureInit()
  const method = (init.method || 'GET').toUpperCase()
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Authorization: `Bearer ${token}`,
    ...((init.headers as Record<string, string> | undefined) ?? {}),
  }
  if (!isPublicPath(path, method)) {
    if (currentOperatorId === null) {
      // Don't fire a broken request that would 401 with a confusing message.
      throw new NotLoggedInError()
    }
    headers['X-Operator-Id'] = String(currentOperatorId)
  }
  const res = await fetch(`${baseUrl}${path}`, { ...init, headers })
  if (!res.ok) {
    let detail: string
    try {
      const body = (await res.json()) as {
        detail?:
          | string
          | Array<{ msg?: string; loc?: unknown[]; type?: string }>
      }
      const d = body.detail
      if (typeof d === 'string') {
        detail = d
      } else if (Array.isArray(d)) {
        // FastAPI / Pydantic validation errors
        detail = d
          .map((e) => {
            const msg = e.msg ?? 'invalid'
            const field = Array.isArray(e.loc)
              ? String(e.loc[e.loc.length - 1])
              : ''
            return field ? `${field}: ${msg}` : msg
          })
          .join(' · ')
      } else {
        detail = `HTTP ${res.status}`
      }
    } catch {
      detail = `HTTP ${res.status}`
    }
    throw new Error(detail)
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

export const api = {
  health: () => request<Health>('/health'),

  listOperators: () => request<Operator[]>('/operators'),
  createOperator: (data: {
    name: string
    passphrase: string
    avatar_color?: string
  }) =>
    request<Operator>('/operators', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  loginOperator: (data: { name: string; passphrase: string }) =>
    request<Operator>('/operators/login', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateOperator: (
    id: number,
    data: Partial<{
      rotation_interval_seconds: number
      parallel_posts: number
      avatar_color: string
      typing_mode: TypingMode
    }>,
  ) =>
    request<Operator>(`/operators/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  // Reset passphrase using Developer Reset Key (no active session needed).
  // The reset_key is baked into the backend build via XAUTOPOST_RESET_KEY env var.
  resetPassphrase: (id: number, data: { reset_key: string; new_passphrase: string }) =>
    request<void>(`/operators/${id}/reset-passphrase`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  // Change passphrase when the user knows their current one (used from Settings).
  changePassphrase: (id: number, data: { old_passphrase: string; new_passphrase: string }) =>
    request<void>(`/operators/${id}/change-passphrase`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  listAccounts: () => request<XAccountOut[]>('/accounts'),
  updateAccount: (id: number, data: XAccountUpdate) =>
    request<XAccountOut>(`/accounts/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteAccount: (id: number) =>
    request<{ ok: boolean }>(`/accounts/${id}`, { method: 'DELETE' }),
  startLogin: () =>
    request<{ task_id: string }>('/accounts/login', {
      method: 'POST',
      body: JSON.stringify({ proxy_id: null }),
    }),
  loginStatus: (taskId: string) =>
    request<LoginStatusOut>(`/accounts/login/${taskId}`),
  cancelLogin: (taskId: string) =>
    request<{ ok: boolean }>(`/accounts/login/${taskId}`, { method: 'DELETE' }),
  testPost: (accountId: number, content: string, mediaIds: number[] = []) =>
    request<{ ok: boolean; error: string | null }>(
      `/accounts/${accountId}/test-post`,
      {
        method: 'POST',
        body: JSON.stringify({ content, media_ids: mediaIds }),
      },
    ),

  listApiKeys: () => request<ApiKeyOut[]>('/api-keys'),
  createApiKey: (data: { provider: AiProvider; label?: string; key: string }) =>
    request<ApiKeyOut>('/api-keys', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  deleteApiKey: (id: number) =>
    request<{ ok: boolean }>(`/api-keys/${id}`, { method: 'DELETE' }),

  listPrompts: () => request<PromptOut[]>('/prompts'),
  createPrompt: (data: {
    name: string
    body: string
    mode?: PromptMode
    decorate_emoji?: boolean
    decorate_letters?: boolean
    provider?: AiProvider
    model?: string
    fallback_text?: string
    target_tweet_id?: string | null
    reply_repeat_limit?: number
    reply_source?: ReplySource
    reply_target_mode?: ReplyTargetMode
    reply_target_count?: number
    target_tweet_url?: string | null
  }) =>
    request<PromptOut>('/prompts', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updatePrompt: (
    id: number,
    data: Partial<{
      name: string
      body: string
      mode: PromptMode
      decorate_emoji: boolean
      decorate_letters: boolean
      provider: AiProvider
      model: string
      fallback_text: string | null
      target_tweet_id: string | null
      reply_repeat_limit: number
      reply_source: ReplySource
      reply_target_mode: ReplyTargetMode
      reply_target_count: number
      target_tweet_url: string | null
    }>,
  ) =>
    request<PromptOut>(`/prompts/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deletePrompt: (id: number) =>
    request<{ ok: boolean }>(`/prompts/${id}`, { method: 'DELETE' }),
  generatePrompt: (id: number) =>
    request<GenerateOut>(`/prompts/${id}/generate`, { method: 'POST' }),

  listMedia: () => request<MediaAssetOut[]>('/media'),
  uploadMedia: async (file: File): Promise<MediaAssetOut> => {
    // Don't go through `request` — multipart needs a FormData body and the
    // browser-set Content-Type with boundary, not application/json.
    await ensureInit()
    if (currentOperatorId === null) throw new NotLoggedInError()
    const form = new FormData()
    form.append('file', file)
    const res = await fetch(`${baseUrl}/media`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        'X-Operator-Id': String(currentOperatorId),
      },
      body: form,
    })
    if (!res.ok) {
      let detail = `HTTP ${res.status}`
      try {
        const body = (await res.json()) as { detail?: string }
        if (typeof body.detail === 'string') detail = body.detail
      } catch {
        // body wasn't JSON — keep the status fallback
      }
      throw new Error(detail)
    }
    return (await res.json()) as MediaAssetOut
  },
  deleteMedia: (id: number) =>
    request<{ ok: boolean }>(`/media/${id}`, { method: 'DELETE' }),
  // Returns an object URL for the file, with both auth headers attached.
  // Caller MUST URL.revokeObjectURL() when done to release the blob.
  mediaObjectUrl: async (id: number): Promise<string> => {
    await ensureInit()
    if (currentOperatorId === null) throw new NotLoggedInError()
    const res = await fetch(`${baseUrl}/media/${id}/file`, {
      headers: {
        Authorization: `Bearer ${token}`,
        'X-Operator-Id': String(currentOperatorId),
      },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const blob = await res.blob()
    return URL.createObjectURL(blob)
  },

  // Tweet index — list, search, scan trigger, scan status. Backend caps the
  // returned list at 200 per call; the UI paginates by passing offset.
  listTweets: (
    accountId: number,
    params?: {
      q?: string
      has_media?: boolean
      is_own?: boolean
      source?: 'scan' | 'manual'
      sort?: 'posted' | 'added'
      include_deleted?: boolean
      limit?: number
      offset?: number
    },
  ) => {
    const search = new URLSearchParams()
    if (params?.q) search.set('q', params.q)
    if (params?.has_media !== undefined)
      search.set('has_media', String(params.has_media))
    if (params?.is_own !== undefined) search.set('is_own', String(params.is_own))
    if (params?.source) search.set('source', params.source)
    if (params?.sort) search.set('sort', params.sort)
    if (params?.include_deleted) search.set('include_deleted', 'true')
    if (params?.limit) search.set('limit', String(params.limit))
    if (params?.offset) search.set('offset', String(params.offset))
    const qs = search.toString()
    return request<TweetOut[]>(
      `/accounts/${accountId}/tweets${qs ? `?${qs}` : ''}`,
    )
  },
  tweetCounts: (accountId: number) =>
    request<TweetCountOut>(`/accounts/${accountId}/tweets/count`),
  // Add one post by pasted link (own or someone else's). is_own omitted =
  // backend decides from the post author.
  addTweetByLink: (accountId: number, data: { link: string; is_own?: boolean }) =>
    request<TweetOut>(`/accounts/${accountId}/tweets/by-link`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  // Only link-added rows can be removed; scanned rows belong to the scanner.
  deleteTweet: (accountId: number, tweetId: string) =>
    request<void>(`/accounts/${accountId}/tweets/${tweetId}`, {
      method: 'DELETE',
    }),
  scanTweets: (accountId: number) =>
    request<ScanStatusOut>(`/accounts/${accountId}/tweets/scan`, {
      method: 'POST',
    }),
  scanStatus: (accountId: number) =>
    request<ScanStatusOut>(`/accounts/${accountId}/tweets/scan`),
  cancelScan: (accountId: number) =>
    request<void>(`/accounts/${accountId}/tweets/scan/cancel`, {
      method: 'POST',
    }),

  listLogs: (params?: {
    account_id?: number
    status?: string
    limit?: number
  }) => {
    const search = new URLSearchParams()
    if (params?.account_id !== undefined)
      search.set('account_id', String(params.account_id))
    if (params?.status) search.set('status', params.status)
    if (params?.limit) search.set('limit', String(params.limit))
    const qs = search.toString()
    return request<PostLogOut[]>(`/logs${qs ? `?${qs}` : ''}`)
  },
  clearLogs: () => request<{ ok: boolean; deleted: number }>('/logs/clear', { method: 'POST' }),
}
