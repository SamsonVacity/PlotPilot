const API_V1_ROOT = '/api/v1'

type QueryValue = string | number | boolean | null | undefined
type QueryParams = Record<string, QueryValue | QueryValue[]>

function encodeSegment(value: string | number | boolean): string {
  return encodeURIComponent(String(value))
}

function joinSegments(segments: Array<string | number | boolean>): string {
  return segments
    .filter(segment => String(segment).length > 0)
    .map(encodeSegment)
    .join('/')
}

function normalizeRelativePath(path: string): string {
  return path.startsWith('/') ? path : `/${path}`
}

/**
 * 仅用于 axios 实例 `apiClient`（其 baseURL 已包含 `/api/v1`）。
 * 返回不带 `/api/v1` 前缀的路径，例如 `/novels/1`。
 * 不要传给 `fetchJson / fetchOk / fetchUrl`。
 */
export function apiClientRelativePath(...segments: Array<string | number | boolean>): string {
  return normalizeRelativePath(joinSegments(segments))
}

/**
 * 仅用于 `fetchJson / fetchOk / fetchUrl`（要求以 `/` 开头的绝对路径）。
 * 返回自带 `/api/v1` 前缀的路径，例如 `/api/v1/novels/1`。
 * 不要传给 axios 实例 `apiClient`（会拼成 `/api/v1/api/v1/...`）。
 */
export function fetchRootPath(...segments: Array<string | number | boolean>): string {
  return `${API_V1_ROOT}${apiClientRelativePath(...segments)}`
}

export function withQuery(path: string, params: QueryParams = {}): string {
  const query = new URLSearchParams()
  for (const [key, raw] of Object.entries(params)) {
    const values = Array.isArray(raw) ? raw : [raw]
    for (const value of values) {
      if (value === null || value === undefined || value === '') continue
      query.append(key, String(value))
    }
  }
  const qs = query.toString()
  return qs ? `${path}?${qs}` : path
}

export const apiRoutes = {
  novels: {
    root: () => apiClientRelativePath('novels'),
    detail: (novelId: string) => apiClientRelativePath('novels', novelId),
    stage: (novelId: string) => apiClientRelativePath('novels', novelId, 'stage'),
    statistics: (novelId: string) => apiClientRelativePath('novels', novelId, 'statistics'),
    autoApproveModeClient: (novelId: string) => apiClientRelativePath('novels', novelId, 'auto-approve-mode'),
    chaptersClient: (novelId: string) => apiClientRelativePath('novels', novelId, 'chapters'),
    chapterStream: (novelId: string) => fetchRootPath('autopilot', novelId, 'chapter-stream'),
    exportNovel: (novelId: string) => apiClientRelativePath('export', 'novel', novelId),
    exportChapter: (chapterId: string) => apiClientRelativePath('export', 'chapter', chapterId),
  },
  autopilot: {
    root: (novelId: string) => fetchRootPath('autopilot', novelId),
    status: (novelId: string) => fetchRootPath('autopilot', novelId, 'status'),
    start: (novelId: string) => fetchRootPath('autopilot', novelId, 'start'),
    stop: (novelId: string) => fetchRootPath('autopilot', novelId, 'stop'),
    resume: (novelId: string) => fetchRootPath('autopilot', novelId, 'resume'),
    stream: (novelId: string, params?: QueryParams) =>
      withQuery(fetchRootPath('autopilot', novelId, 'stream'), params),
    logStream: (novelId: string) => fetchRootPath('autopilot', novelId, 'log-stream'),
    circuitBreaker: (novelId: string) => fetchRootPath('autopilot', novelId, 'circuit-breaker'),
    circuitBreakerReset: (novelId: string) => fetchRootPath('autopilot', novelId, 'circuit-breaker', 'reset'),
  },
  dag: {
    events: (novelId: string) => withQuery(fetchRootPath('dag', 'events'), { novel_id: novelId }),
  },
  monitor: {
    voiceDrift: (novelId: string) => fetchRootPath('novels', novelId, 'monitor', 'voice-drift'),
    tensionCurve: (novelId: string) => fetchRootPath('novels', novelId, 'monitor', 'tension-curve'),
  },
}
