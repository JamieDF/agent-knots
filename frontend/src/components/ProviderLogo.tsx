import { findProviderPreset } from '../lib/providerPresets'

interface Props {
  /** Preset id (e.g. "deepseek", "openai") or saved provider name. */
  provider?: string
  /** Optional base URL used to infer the preset logo for custom-named profiles. */
  baseUrl?: string
  size?: number
}

interface LogoStyle {
  bg: string
  fg: string
}

const BRAND_STYLES: Record<string, LogoStyle> = {
  openrouter: { bg: 'color-mix(in srgb, #6366f1 16%, var(--card))', fg: '#6366f1' },
  openai: { bg: 'color-mix(in srgb, #10a37f 16%, var(--card))', fg: '#10a37f' },
  anthropic: { bg: 'color-mix(in srgb, #d97757 18%, var(--card))', fg: '#d97757' },
  gemini: { bg: 'color-mix(in srgb, #4285f4 16%, var(--card))', fg: '#4285f4' },
  mistral: { bg: 'color-mix(in srgb, #f97316 18%, var(--card))', fg: '#f97316' },
  deepseek: { bg: 'color-mix(in srgb, #4d6bfe 16%, var(--card))', fg: '#4d6bfe' },
  minimax: { bg: 'color-mix(in srgb, #e11d48 16%, var(--card))', fg: '#e11d48' },
  ollama: { bg: 'color-mix(in srgb, var(--ok) 15%, var(--card))', fg: 'var(--ok)' },
  lmstudio: { bg: 'color-mix(in srgb, #8b5cf6 16%, var(--card))', fg: '#8b5cf6' },
  llamacpp: { bg: 'color-mix(in srgb, var(--ok) 15%, var(--card))', fg: 'var(--ok)' },
  custom: { bg: 'var(--card2)', fg: 'var(--ink2)' },
}

function resolveLogoKey(provider?: string, baseUrl?: string): string {
  const key = (provider || '').trim().toLowerCase()
  if (key && key in BRAND_STYLES) return key
  const byUrl = baseUrl ? findProviderPreset(baseUrl) : undefined
  if (byUrl && byUrl in BRAND_STYLES) return byUrl
  return 'custom'
}

function LogoGlyph({ id, size }: { id: string; size: number }) {
  const s = Math.round(size * 0.62)
  switch (id) {
    case 'openrouter':
      // Forking route arrows
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="5" cy="12" r="2.2" fill="currentColor" stroke="none" />
          <path d="M7 12h4c2 0 3-5 6-5h2" />
          <path d="M7 12h4c2 0 3 5 6 5h2" />
          <path d="M16.5 4.5 19.5 7l-3 2.5" />
          <path d="M16.5 14.5 19.5 17l-3 2.5" />
        </svg>
      )
    case 'openai':
      // Interlocking geometric rosette
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
          <path d="M12 3.2a4.4 4.4 0 0 1 4.1 2.8 4.4 4.4 0 0 1 4.1 5.6 4.4 4.4 0 0 1-2.1 5.9 4.4 4.4 0 0 1-6.1 3.3 4.4 4.4 0 0 1-4.1-2.8 4.4 4.4 0 0 1-4.1-5.6 4.4 4.4 0 0 1 2.1-5.9A4.4 4.4 0 0 1 12 3.2Z" />
          <polygon points="12,8.3 15.2,10.2 15.2,13.8 12,15.7 8.8,13.8 8.8,10.2" />
        </svg>
      )
    case 'anthropic':
      // Bold slanted A + slash
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="currentColor">
          <path d="M14.1 4.5h2.7l5 15h-2.8l-1-3.2h-4.6l-1 3.2H9.6l4.5-15Zm1.4 3.7-1.6 5.4h3.2l-1.6-5.4Z" />
          <path d="M7.3 4.5h2.7l5 15h-2.8l-5-15Z" opacity="0.72" />
        </svg>
      )
    case 'gemini':
      // Four-point sparkle star
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="currentColor">
          <path d="M12 2.5c1.1 5.2 4.3 8.4 9.5 9.5-5.2 1.1-8.4 4.3-9.5 9.5-1.1-5.2-4.3-8.4-9.5-9.5 5.2-1.1 8.4-4.3 9.5-9.5Z" />
        </svg>
      )
    case 'mistral':
      // Iconic pixel-block M mosaic
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="currentColor">
          <rect x="3" y="4" width="3.5" height="3.2" />
          <rect x="17.5" y="4" width="3.5" height="3.2" />
          <rect x="3" y="7.2" width="7" height="3.2" />
          <rect x="14" y="7.2" width="7" height="3.2" />
          <rect x="3" y="10.4" width="18" height="3.2" />
          <rect x="3" y="13.6" width="3.5" height="3.2" />
          <rect x="10.25" y="13.6" width="3.5" height="3.2" />
          <rect x="17.5" y="13.6" width="3.5" height="3.2" />
          <rect x="2" y="16.8" width="5.5" height="3.2" />
          <rect x="16.5" y="16.8" width="5.5" height="3.2" />
        </svg>
      )
    case 'deepseek':
      // Stylized whale silhouette
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="currentColor">
          <path d="M19.8 7.5c-1.1 1.6-2.4 2.2-3.4 2.3-.7-2.2-2.9-3.8-5.7-3.8-4 0-7.2 2.8-7.2 6.8 0 3.7 3 6.2 7.5 6.2 4.5 0 7.5-2.3 8.7-6.3.4-1.4 1.3-2.5 2-3.1-.7-.2-1.5-.9-1.9-2.1Zm-10.3 4.3a1.2 1.2 0 1 1 0-2.4 1.2 1.2 0 0 1 0 2.4Z" />
        </svg>
      )
    case 'minimax':
      // Layered wave-M monogram
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round">
          <path d="M3.5 17.5V7.5l4.2 5.8 4.3-5.8 4.3 5.8 4.2-5.8v10" />
        </svg>
      )
    case 'ollama':
      // Minimal llama head
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M8.5 9V4.5a1.2 1.2 0 0 1 2.4 0V8h2.2V4.5a1.2 1.2 0 0 1 2.4 0V9c1.8.8 3 2.6 3 4.8 0 3.2-2.6 5.7-6.5 5.7S5.5 17 5.5 13.8c0-2.2 1.2-4 3-4.8Z" />
          <circle cx="9.8" cy="13.2" r="0.9" fill="currentColor" stroke="none" />
          <circle cx="14.2" cy="13.2" r="0.9" fill="currentColor" stroke="none" />
        </svg>
      )
    case 'lmstudio':
      // Cube / studio terminal
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <rect x="3.5" y="4.5" width="17" height="15" rx="3" />
          <path d="m8 10 3 2.5L8 15" />
          <path d="M13 15h3.5" />
        </svg>
      )
    case 'llamacpp':
      // Local server / chip
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <rect x="6" y="6" width="12" height="12" rx="2" />
          <rect x="9.5" y="9.5" width="5" height="5" rx="0.8" />
          <path d="M9 3v3M15 3v3M9 18v3M15 18v3M3 9h3M3 15h3M18 9h3M18 15h3" />
        </svg>
      )
    default:
      // Custom endpoint plug / globe
      return (
        <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="12" cy="12" r="8.5" />
          <path d="M3.8 12h16.4" />
          <path d="M12 3.5a12.5 12.5 0 0 1 0 17 12.5 12.5 0 0 1 0-17Z" />
        </svg>
      )
  }
}

export function ProviderLogo({ provider, baseUrl, size = 30 }: Props) {
  const key = resolveLogoKey(provider, baseUrl)
  const tone = BRAND_STYLES[key] ?? BRAND_STYLES.custom
  return (
    <span
      aria-hidden="true"
      style={{
        width: size,
        height: size,
        borderRadius: 'var(--r-sm)',
        background: tone.bg,
        color: tone.fg,
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        flexShrink: 0,
      }}
    >
      <LogoGlyph id={key} size={size} />
    </span>
  )
}
