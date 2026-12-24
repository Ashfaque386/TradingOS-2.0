// The AI model providers.
import { apiDelete, apiGet, apiPost, apiPut } from './client'

// ---- LLM provider credentials (write-only) + real test/discovery ----
export type LlmProviderName =
  | 'anthropic'
  | 'openai'
  | 'gemini'
  | 'deepseek'
  | 'ollama'
  | 'custom'
  | 'huggingface'
export const LLM_PROVIDERS: LlmProviderName[] = [
  'anthropic',
  'openai',
  'gemini',
  'deepseek',
  'huggingface',
  'ollama',
  'custom',
]
export const LLM_PROVIDER_LABELS: Record<LlmProviderName, string> = {
  anthropic: 'Anthropic',
  openai: 'OpenAI',
  gemini: 'Google Gemini',
  deepseek: 'DeepSeek',
  ollama: 'Ollama (local)',
  custom: 'Custom / Local',
  huggingface: 'Hugging Face',
}
export type LlmProviderStatus = {
  provider: string
  configured: boolean
  base_url: string | null
  in_fallback_order: boolean
  // What an agent's "auto" model resolves to here: the chosen one, else the
  // built-in default (null for Ollama/Custom/Hugging Face, which need one).
  default_model?: string | null
  builtin_default_model?: string | null
}
export type LlmProviderTestResult = {
  provider: string
  ok: boolean
  detail: string
  latency_ms: number | null
}
export type LlmProviderModel = { id: string; label: string | null }
export const listLlmProviderStatus = () =>
  apiGet<LlmProviderStatus[]>('/api/v1/settings/llm-providers')
export const writeLlmProviderCredentials = (provider: string, apiKey?: string, baseUrl?: string) =>
  apiPost<void>(`/api/v1/settings/llm-providers/${provider}`, {
    api_key: apiKey || null,
    base_url: baseUrl || null,
  })
// null clears the choice (falls back to the built-in default, if any).
export const setLlmProviderDefaultModel = (provider: string, model: string | null) =>
  apiPut<void>(`/api/v1/settings/llm-providers/${provider}/default-model`, { model })
export const deleteLlmProviderCredentials = (provider: string) =>
  apiDelete<void>(`/api/v1/settings/llm-providers/${provider}`)
export const testLlmProvider = (provider: string, model?: string) =>
  apiPost<LlmProviderTestResult>(
    `/api/v1/settings/llm-providers/${provider}/test${model ? `?model=${encodeURIComponent(model)}` : ''}`
  )
export const listLlmProviderModels = (provider: string) =>
  apiGet<{ provider: string; models: LlmProviderModel[] }>(
    `/api/v1/settings/llm-providers/${provider}/models`
  )
