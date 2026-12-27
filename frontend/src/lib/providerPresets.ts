/** Shared provider presets for the Setup Wizard, Settings' "+ Add
 * provider" dialog, and provider logos.
 *
 * Bare model ids only — every preset routes through
 * strands.models.openai.OpenAIModel (see session/manager.py), which
 * sends model_id as-is with no "provider/" prefix stripping (except
 * gateways like OpenRouter that natively expect "vendor/model"). */

export type ProviderGroup = 'cloud' | 'local' | 'custom'

export interface ProviderPreset {
  id: string
  label: string
  group: ProviderGroup
  description: string
  base_url: string
  model: string
  needsKey: boolean
  badge?: string
  keyPlaceholder?: string
}

export const DEFAULT_PROVIDER_PRESET = 'custom'

/** Ordered catalog shown in the Setup Wizard and "+ Add provider".
 * Cloud order is intentional: OpenRouter, OpenAI, Anthropic, Gemini,
 * Mistral, DeepSeek, MiniMax. */
export const PROVIDER_CATALOG: ProviderPreset[] = [
  // Cloud
  {
    id: 'openrouter',
    label: 'OpenRouter',
    group: 'cloud',
    description: 'One key for 300+ models',
    base_url: 'https://openrouter.ai/api/v1',
    model: 'anthropic/claude-sonnet-4',
    needsKey: true,
    keyPlaceholder: 'sk-or-...',
  },
  {
    id: 'openai',
    label: 'OpenAI',
    group: 'cloud',
    description: 'GPT-4.1, o3 & o4-mini',
    base_url: 'https://api.openai.com/v1',
    model: 'gpt-4.1-mini',
    needsKey: true,
    keyPlaceholder: 'sk-...',
  },
  {
    id: 'anthropic',
    label: 'Anthropic',
    group: 'cloud',
    description: 'Claude Sonnet & Opus',
    base_url: 'https://api.anthropic.com/v1',
    model: 'claude-sonnet-4-20250514',
    needsKey: true,
    keyPlaceholder: 'sk-ant-...',
  },
  {
    id: 'gemini',
    label: 'Gemini',
    group: 'cloud',
    description: 'Google Gemini models',
    base_url: 'https://generativelanguage.googleapis.com/v1beta/openai',
    model: 'gemini-2.5-flash',
    needsKey: true,
    keyPlaceholder: 'AIza...',
  },
  {
    id: 'mistral',
    label: 'Mistral',
    group: 'cloud',
    description: 'Mistral, Devstral & Codestral',
    base_url: 'https://api.mistral.ai/openai/v1',
    model: 'mistral-5-flash',
    needsKey: true,
    keyPlaceholder: 'sk-...',
  },
  {
    id: 'deepseek',
    label: 'DeepSeek',
    group: 'cloud',
    description: 'Fast coding & reasoning',
    base_url: 'https://api.deepseek.com/v1',
    model: 'deepseek-chat',
    needsKey: true,
    keyPlaceholder: 'sk-...',
  },
  {
    id: 'minimax',
    label: 'MiniMax',
    group: 'cloud',
    description: 'MiniMax M2.7 models',
    base_url: 'https://api.minimax.io/v1',
    model: 'minimax-m2.7',
    needsKey: true,
    keyPlaceholder: 'sk-...',
  },
  // Local
  {
    id: 'ollama',
    label: 'Ollama',
    group: 'local',
    description: 'Local server · port 11434',
    base_url: 'http://localhost:11434/v1',
    model: 'llama3',
    needsKey: false,
    badge: 'Local',
    keyPlaceholder: 'Optional for local server',
  },
  {
    id: 'lmstudio',
    label: 'LM Studio',
    group: 'local',
    description: 'Local server · port 1234',
    base_url: 'http://localhost:1234/v1',
    model: '',
    needsKey: false,
    badge: 'Local',
    keyPlaceholder: 'Optional for local server',
  },
  {
    id: 'llamacpp',
    label: 'llama.cpp / vLLM',
    group: 'local',
    description: 'Local OpenAI-compatible server',
    base_url: 'http://localhost:8000/v1',
    model: '',
    needsKey: false,
    badge: 'Local',
    keyPlaceholder: 'Optional for local server',
  },
  // Custom
  {
    id: 'custom',
    label: 'Custom endpoint',
    group: 'custom',
    description: 'Any OpenAI-compatible gateway or proxy',
    base_url: '',
    model: '',
    needsKey: true,
    keyPlaceholder: 'sk-...',
  },
]

export const PROVIDER_PRESETS: Record<string, { model: string; base_url: string }> = Object.fromEntries(
  PROVIDER_CATALOG.map(p => [p.id, { model: p.model, base_url: p.base_url }]),
)

export function getProviderPreset(id: string): ProviderPreset | undefined {
  return PROVIDER_CATALOG.find(p => p.id === id)
}

function urlOrigin(value: string): string | null {
  try { return new URL(value).origin } catch { return null }
}

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '::1', '0.0.0.0', '[::1]'])

export function isLocalBaseUrl(value: string): boolean {
  if (!value) return false
  try {
    return LOCAL_HOSTS.has(new URL(value).hostname.toLowerCase())
  } catch {
    return false
  }
}

/** Return the preset whose endpoint has the same origin as the saved URL. */
export function findProviderPreset(baseUrl: string): string | undefined {
  const origin = urlOrigin(baseUrl)
  if (!origin) return undefined
  return PROVIDER_CATALOG.find(preset => (
    preset.id !== 'custom' && preset.base_url && urlOrigin(preset.base_url) === origin
  ))?.id
}
