/**
 * 监控大盘 API
 */

import { apiRoutes } from './endpoints'
import { fetchJson, type FetchJsonOptions } from './http'

export interface TensionPoint {
  chapter: number
  tension: number
  title: string
  evaluated?: boolean
}

export interface TensionCurveStats {
  avg_tension: number
  max_tension: number
  min_tension: number
  variance: number
  is_flat: boolean
  evaluated_count: number
  unevaluated_count: number
  consecutive_low: number
}

export interface TensionCurveResponse {
  novel_id: string
  points: TensionPoint[]
  stats: TensionCurveStats | null
}

export interface VoiceDriftReport {
  novel_id: string
  scores: Array<{
    chapter_number: number
    similarity_score: number
    avg_sentence_length: number
    sentence_count: number
    computed_at: string
  }>
  drift_alert: boolean
  alert_threshold: number
  alert_consecutive: number
}

export const monitorApi = {
  getTensionCurve(novelId: string, options?: FetchJsonOptions): Promise<TensionCurveResponse> {
    return fetchJson<TensionCurveResponse>(apiRoutes.monitor.tensionCurve(novelId), options)
  },

  getVoiceDrift(novelId: string): Promise<VoiceDriftReport> {
    return fetchJson<VoiceDriftReport>(apiRoutes.monitor.voiceDrift(novelId))
  },
}
