/* Appearance: themes (shape + type, no colour), palettes (colour, no
 * shape) and fonts, any combination of the three. Ported from the design
 * lab (notes/design-lab, PALETTES / THEMES / FONTS / DIRECTIONS); the
 * values are the lab's, so diff against it before "fixing" a colour.
 *
 * Text colours are computed against the background they actually sit
 * on, never authored, so no combination can make text unreadable. */

export type ThemeKey = 'atelier' | 'console' | 'workshop' | 'editorial'
export type PaletteKey = 'violet' | 'terminal' | 'paper' | 'tide'
export type FontKey = 'theme' | 'inter' | 'plex' | 'atkinson' | 'system'
export type ModeKey = 'system' | 'light' | 'dark'
export type ContentWidthKey = 'compact' | 'comfortable' | 'wide'

export interface Appearance {
  theme: ThemeKey
  palette: PaletteKey
  font: FontKey
  mode: ModeKey
  text_size: number
  content_width: ContentWidthKey
}

export const DEFAULT_APPEARANCE: Appearance = {
  theme: 'atelier', palette: 'violet', font: 'theme', mode: 'system',
  text_size: 1, content_width: 'comfortable',
}

interface PaletteColours {
  bg: string; surf: string; surf2: string; ink: string; mut: string
  accent: string; accentSoft: string; line: string; outline: string
  success: string; warn: string; danger: string; shadow: string
}

export const PALETTES: Record<PaletteKey, { label: string; light: PaletteColours; dark: PaletteColours }> = {
  violet: {
    label: 'Violet',
    light: { bg: '#eceef2', surf: '#ffffff', surf2: '#f3f4f7', ink: '#23262b', mut: '#6b717c', accent: '#6c5ce7', accentSoft: '#efecfd', line: '#dcdfe5', outline: '#23262b', success: '#1f9d62', warn: '#c7860f', danger: '#d64545', shadow: 'rgba(30,35,50,.10)' },
    dark: { bg: '#13141a', surf: '#1b1d25', surf2: '#23262f', ink: '#eceef4', mut: '#9a9fad', accent: '#9d90ff', accentSoft: '#2a2650', line: '#2f323d', outline: '#f4f5fa', success: '#45c486', warn: '#e3aa45', danger: '#f06a5f', shadow: 'rgba(0,0,0,.45)' },
  },
  terminal: {
    label: 'Terminal',
    light: { bg: '#f2f3f1', surf: '#ffffff', surf2: '#eceeea', ink: '#151916', mut: '#5d665f', accent: '#16804a', accentSoft: '#dff0e5', line: '#d6dbd5', outline: '#151916', success: '#16804a', warn: '#a8700f', danger: '#c0392b', shadow: 'rgba(10,20,10,.06)' },
    dark: { bg: '#0c0e0d', surf: '#121614', surf2: '#191e1b', ink: '#d8e3db', mut: '#879489', accent: '#4ade80', accentSoft: '#15301f', line: '#253029', outline: '#e6f1e9', success: '#4ade80', warn: '#e0b040', danger: '#f26b5b', shadow: 'rgba(0,0,0,.5)' },
  },
  paper: {
    label: 'Paper',
    light: { bg: '#f3eee4', surf: '#fffcf6', surf2: '#efe7d8', ink: '#231d16', mut: '#6d6152', accent: '#c4501d', accentSoft: '#f7e1d2', line: '#ddd2bf', outline: '#231d16', success: '#4c7a36', warn: '#a97a0c', danger: '#b2342a', shadow: 'rgba(35,29,22,.10)' },
    dark: { bg: '#191510', surf: '#221d17', surf2: '#2c261e', ink: '#f2e9db', mut: '#ab9d89', accent: '#f0895a', accentSoft: '#3d281c', line: '#3b3228', outline: '#fbf3e6', success: '#8fbf6a', warn: '#e3b94f', danger: '#f07a6a', shadow: 'rgba(0,0,0,.5)' },
  },
  tide: {
    label: 'Tide',
    light: { bg: '#edf2f2', surf: '#ffffff', surf2: '#e6eeee', ink: '#132326', mut: '#56686b', accent: '#0e7680', accentSoft: '#d9eeee', line: '#d2dfdf', outline: '#132326', success: '#2f8a5a', warn: '#a7720e', danger: '#bf3d3d', shadow: 'rgba(10,35,38,.08)' },
    dark: { bg: '#0d1617', surf: '#142123', surf2: '#1b2b2d', ink: '#dcebec', mut: '#8ea4a6', accent: '#55c8d1', accentSoft: '#143436', line: '#233739', outline: '#eaf6f6', success: '#5cc98e', warn: '#e2b04a', danger: '#f07b72', shadow: 'rgba(0,0,0,.5)' },
  },
}

type Motif = 'soft' | 'flat' | 'hard' | 'rule'

interface ThemeShape {
  label: string; blurb: string
  sans: string; head: string; mono: string
  fs: number; r: number; rSm: number; bw: number; motif: Motif; off: number; headW: number
}

export const THEMES: Record<ThemeKey, ThemeShape> = {
  atelier: { label: 'Atelier', blurb: 'soft cards, rounded', sans: "'DM Sans', system-ui, sans-serif", head: "'DM Sans', system-ui, sans-serif", mono: "'DM Mono', ui-monospace, monospace", fs: 14, r: 14, rSm: 8, bw: 1, motif: 'soft', off: 0, headW: 600 },
  console: { label: 'Console', blurb: 'flat, dense, mono', sans: "'IBM Plex Sans', system-ui, sans-serif", head: "'JetBrains Mono', ui-monospace, monospace", mono: "'JetBrains Mono', ui-monospace, monospace", fs: 13, r: 4, rSm: 3, bw: 1, motif: 'flat', off: 0, headW: 500 },
  workshop: { label: 'Workshop', blurb: 'outlines, hard shadow', sans: "'Space Grotesk', system-ui, sans-serif", head: "'Space Grotesk', system-ui, sans-serif", mono: "'JetBrains Mono', ui-monospace, monospace", fs: 14, r: 8, rSm: 6, bw: 2, motif: 'hard', off: 3, headW: 700 },
  editorial: { label: 'Editorial', blurb: 'serif headings, calm', sans: "'Inter', system-ui, sans-serif", head: "'Fraunces', Georgia, serif", mono: "'JetBrains Mono', ui-monospace, monospace", fs: 14, r: 10, rSm: 6, bw: 1, motif: 'rule', off: 0, headW: 600 },
}

export const FONTS: Record<FontKey, { label: string; face?: string }> = {
  theme: { label: 'Theme default' },
  inter: { label: 'Inter', face: "'Inter', system-ui, sans-serif" },
  plex: { label: 'IBM Plex Sans', face: "'IBM Plex Sans', system-ui, sans-serif" },
  atkinson: { label: 'Atkinson Hyperlegible', face: "'Atkinson Hyperlegible', system-ui, sans-serif" },
  system: { label: 'System font', face: '-apple-system, system-ui, sans-serif' },
}

/** Quick picks: a theme and palette that go together. */
export const DIRECTIONS: { key: string; label: string; blurb: string; theme: ThemeKey; palette: PaletteKey }[] = [
  { key: 'a', label: 'Atelier', blurb: "Today's look, restructured", theme: 'atelier', palette: 'violet' },
  { key: 'b', label: 'Console', blurb: 'Dense, terminal-adjacent', theme: 'console', palette: 'terminal' },
  { key: 'c', label: 'Workshop', blurb: 'Bold outlines, warm', theme: 'workshop', palette: 'paper' },
  { key: 'd', label: 'Tide', blurb: 'Calm, editorial headings', theme: 'editorial', palette: 'tide' },
]

export const TEXT_SIZES = [0.875, 1, 1.125, 1.25, 1.375] as const

export const CONTENT_WIDTHS: Record<ContentWidthKey, { label: string; value: string }> = {
  compact: { label: 'Compact', value: 'min(820px, calc(100vw - 40px))' },
  comfortable: { label: 'Comfortable', value: 'min(1000px, calc(100vw - 40px))' },
  wide: { label: 'Wide', value: 'min(1200px, calc(100vw - 40px))' },
}

/* ── contrast helpers (same maths as the lab) ─────────────────────── */

type RGB = [number, number, number]

function rgb(hex: string): RGB {
  let s = hex.replace('#', '')
  if (s.length === 3) s = s.split('').map(c => c + c).join('')
  return [parseInt(s.slice(0, 2), 16), parseInt(s.slice(2, 4), 16), parseInt(s.slice(4, 6), 16)]
}

function toHex(c: number[]): string {
  return '#' + c.map(v => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, '0')).join('')
}

function channel(c: number): number {
  const v = c / 255
  return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4)
}

export function luminance(hex: string): number {
  const [r, g, b] = rgb(hex)
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
}

export function contrast(a: string, b: string): number {
  const la = luminance(a), lb = luminance(b)
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}

export function mix(a: string, b: string, w: number): string {
  const x = rgb(a), y = rgb(b)
  return toHex(x.map((v, i) => v + (y[i] - v) * w))
}

/** The colour, darkened or lightened just enough to reach `target`
 * contrast against `ground`. */
export function shadeOn(colour: string, ground: string, target = 4.7): string {
  if (contrast(colour, ground) >= target) return colour
  const toward = luminance(ground) > 0.4 ? '#000000' : '#ffffff'
  let best = colour
  for (let w = 0.02; w <= 1.0001; w += 0.02) {
    const cand = mix(colour, toward, w)
    if (contrast(cand, ground) > contrast(best, ground)) best = cand
    if (contrast(cand, ground) >= target) return cand
  }
  return best
}

/** Whichever candidate reads best on this background. */
export function onFill(bg: string, candidates: string[]): string {
  return candidates.reduce((best, c) => (contrast(bg, c) > contrast(bg, best) ? c : best), candidates[0])
}

/* ── tokens ──────────────────────────────────────────────────────── */

export function resolveMode(mode: ModeKey, prefersDark: boolean): 'light' | 'dark' {
  return mode === 'system' ? (prefersDark ? 'dark' : 'light') : mode
}

/** Every CSS variable the app reads, for one appearance. */
export function tokensFor(a: Appearance, mode: 'light' | 'dark'): Record<string, string> {
  const p = PALETTES[a.palette][mode]
  const t = THEMES[a.theme]
  // Text sits on cards, raised cards and the page; colour it for the
  // hardest of the three so it passes on all of them.
  const grounds = [p.surf, p.surf2, p.bg]
  const textOn = (c: string, target = 4.7) =>
    grounds.reduce((col, g) => shadeOn(col, g, target), c)
  const softOf = (c: string) => mix(c, p.surf, 0.84)
  const shadow = {
    soft: [`0 6px 20px ${p.shadow}`, `0 16px 44px ${p.shadow}`],
    flat: ['none', `0 8px 24px ${p.shadow}`],
    hard: [`${t.off}px ${t.off}px 0 ${p.outline}`, `${t.off + 2}px ${t.off + 2}px 0 ${p.outline}`],
    rule: ['none', `0 12px 32px ${p.shadow}`],
  }[t.motif]
  // Accent text also sits on the soft accent fill (selected nav items).
  const accent = shadeOn(textOn(p.accent, 4.5), p.accentSoft, 4.5)
  return {
    '--bg': p.bg,
    '--dot': mix(p.line, p.bg, 0.3),
    '--card': p.surf,
    '--card2': p.surf2,
    '--line': mix(p.line, p.surf, 0.45),
    // Workshop's look is the dark outline on everything.
    '--line2': t.motif === 'hard' ? p.outline : p.line,
    '--ink': textOn(p.ink, 7),
    '--ink2': textOn(mix(p.ink, p.mut, 0.45), 6),
    '--mut': textOn(p.mut),
    '--mut2': textOn(mix(p.mut, p.surf, 0.3), 3),
    '--acc': accent,
    '--acc-soft': p.accentSoft,
    '--acc-ink': onFill(accent, [p.outline, p.ink, '#ffffff', '#12100d']),
    '--ok': textOn(p.success, 4.5),
    '--ok-soft': softOf(p.success),
    '--warn': p.warn,
    '--warn-ink': textOn(p.warn),
    '--warn-soft': softOf(p.warn),
    '--err': textOn(p.danger, 4.5),
    '--mono-bg': mix(p.surf2, p.bg, 0.3),
    '--shadow': shadow[0],
    '--shadow-lg': shadow[1],
    '--font': FONTS[a.font].face ?? t.sans,
    '--font-head': a.font === 'theme' ? t.head : (FONTS[a.font].face ?? t.head),
    '--font-mono': t.mono,
    '--head-weight': String(t.headW),
    '--fs': `${t.fs}px`,
    '--r': `${t.r}px`,
    '--r-sm': `${t.rSm}px`,
    '--r-xs': `${Math.min(t.rSm, 4)}px`,
    '--bw': `${t.bw}px`,
    '--content-width': CONTENT_WIDTHS[a.content_width].value,
  }
}

const CACHE_KEY = 'agent-knots-appearance'

/** The last appearance this browser saw, for painting before the API
 * answers. Never the source of truth: that's the server's settings. */
export function cachedAppearance(): Appearance {
  try {
    const raw = localStorage.getItem(CACHE_KEY)
    if (raw) return { ...DEFAULT_APPEARANCE, ...JSON.parse(raw) }
  } catch { /* private mode, bad JSON: fall through */ }
  return DEFAULT_APPEARANCE
}

export function cacheAppearance(a: Appearance): void {
  try { localStorage.setItem(CACHE_KEY, JSON.stringify(a)) } catch { /* ignore */ }
}

/** Apply an appearance to the document. Safe to call before React. */
export function applyAppearance(a: Appearance, mode: 'light' | 'dark'): void {
  const root = document.documentElement
  for (const [k, v] of Object.entries(tokensFor(a, mode))) root.style.setProperty(k, v)
  root.style.colorScheme = mode
  document.body.dataset.theme = mode
  const app = document.getElementById('root')
  if (app) app.style.setProperty('zoom', String(a.text_size))
}
