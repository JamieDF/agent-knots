import type { CSSProperties, ReactNode } from 'react'
import { Card } from '../../components/primitives'
import { useTheme } from '../../theme/ThemeContext'
import {
  CONTENT_WIDTHS, DIRECTIONS, FONTS, PALETTES, TEXT_SIZES, THEMES, onFill, shadeOn,
  type ContentWidthKey, type FontKey, type ModeKey, type PaletteKey, type ThemeKey,
} from '../../theme/appearance'

const TEXT_SIZE_LABELS: Record<number, string> = {
  0.875: 'Small', 1: 'Default', 1.125: 'Large', 1.25: 'Larger', 1.375: 'Largest',
}

const selected: CSSProperties = { outline: '3px solid var(--acc)', outlineOffset: 2 }

/** Settings → Appearance. Theme (shape and type), colours, font,
 * light/dark, text size and width: any combination, applied live. */
export function AppearanceCard() {
  const { appearance: a, setAppearance, theme: mode } = useTheme()

  const summary = [
    THEMES[a.theme].label, PALETTES[a.palette].label,
    a.font === 'theme' ? 'theme font' : FONTS[a.font].label,
    a.mode === 'system' ? `system (${mode})` : a.mode,
  ].join(' · ')

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <Card style={{ boxShadow: 'none', display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--acc)', background: 'var(--acc-soft)', padding: '2px 8px', borderRadius: 99 }}>live</span>
        <span style={{ flex: 1, minWidth: 200, fontSize: 13, color: 'var(--ink2)' }}>Changes apply straight away, everywhere in the app.</span>
        <span data-testid="appearance-summary" style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)' }}>{summary}</span>
      </Card>

      <Group title="Quick picks" sub="A theme and colours that go together. Mix your own below.">
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 10, width: '100%' }}>
          {DIRECTIONS.map(d => (
            <QuickPick key={d.key} label={d.label} blurb={d.blurb} theme={d.theme} palette={d.palette} mode={mode}
              on={a.theme === d.theme && a.palette === d.palette}
              onClick={() => setAppearance({ theme: d.theme, palette: d.palette })} />
          ))}
        </div>
      </Group>

      <Group title="Theme" sub="Shape and type: corners, borders, shadows, headings. No colour.">
        {(Object.keys(THEMES) as ThemeKey[]).map(k => {
          const th = THEMES[k]
          return (
            <ChoiceButton key={k} on={a.theme === k} onClick={() => setAppearance({ theme: k })} label={`Theme: ${th.label}`}
              style={{ borderRadius: th.r, border: `${th.bw}px solid var(--line2)`, boxShadow: th.motif === 'hard' ? `${th.off}px ${th.off}px 0 var(--ink)` : 'none' }}>
              <span style={{ fontFamily: th.head, fontWeight: th.headW, fontSize: 15 }}>{th.label}</span>
              <span style={{ fontFamily: th.sans, fontSize: 12, color: 'var(--mut)' }}>{th.blurb}</span>
            </ChoiceButton>
          )
        })}
      </Group>

      <Group title="Colours" sub="Works with any theme. Every colour pair is checked for contrast.">
        {(Object.keys(PALETTES) as PaletteKey[]).map(k => {
          const p = PALETTES[k][mode]
          return (
            <ChoiceButton key={k} on={a.palette === k} onClick={() => setAppearance({ palette: k })} label={`Colours: ${PALETTES[k].label}`}
              style={{ background: p.surf, color: onFill(p.surf, [p.outline, p.ink, '#ffffff', '#12100d']), border: `1px solid ${p.line}`, borderRadius: 10 }}>
              <span style={{ fontWeight: 600, fontSize: 15 }}>{PALETTES[k].label}</span>
              <span aria-hidden="true" style={{ display: 'inline-flex', gap: 4 }}>
                {[p.bg, p.accent, p.success, p.warn, p.danger].map((c, i) => (
                  <span key={i} style={{ width: 14, height: 14, borderRadius: '50%', background: c, border: `1px solid ${p.line}` }} />
                ))}
              </span>
            </ChoiceButton>
          )
        })}
      </Group>

      <Group title="Font" sub="Replaces the theme's text font. Code stays monospace.">
        {(Object.keys(FONTS) as FontKey[]).map(k => (
          <ChoiceButton key={k} on={a.font === k} onClick={() => setAppearance({ font: k })} label={`Font: ${FONTS[k].label}`}
            style={{ minHeight: 52, fontFamily: FONTS[k].face ?? THEMES[a.theme].sans, fontSize: 15 }}>
            {FONTS[k].label}
          </ChoiceButton>
        ))}
      </Group>

      <Group title="Light or dark">
        <Segmented<ModeKey>
          value={a.mode} onChange={m => setAppearance({ mode: m })} label="Light or dark"
          options={[['light', 'Light'], ['dark', 'Dark'], ['system', 'Match system']]} />
      </Group>

      <Group title="Text size" sub="Scales the whole app, layout included.">
        <Segmented<string>
          value={String(a.text_size)} onChange={v => setAppearance({ text_size: Number(v) })} label="Text size"
          options={TEXT_SIZES.map(s => [String(s), TEXT_SIZE_LABELS[s]] as [string, string])} />
      </Group>

      <Group title="Content width" sub="How wide pages are on a big screen.">
        <Segmented<ContentWidthKey>
          value={a.content_width} onChange={w => setAppearance({ content_width: w })} label="Content width"
          options={(Object.keys(CONTENT_WIDTHS) as ContentWidthKey[]).map(k => [k, CONTENT_WIDTHS[k].label] as [ContentWidthKey, string])} />
      </Group>

      <div style={{ fontSize: 12, color: 'var(--mut)' }}>
        Saved to your settings, so it follows you to other devices. "Match system" follows each device's own light or dark setting.
      </div>
    </div>
  )
}

function Group({ title, sub, children }: { title: string; sub?: string; children: ReactNode }) {
  return (
    <Card style={{ padding: 16 }}>
      <div style={{ fontSize: 15, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' }}>{title}</div>
      {sub
        ? <div style={{ fontSize: 13, color: 'var(--mut)', margin: '2px 0 12px' }}>{sub}</div>
        : <div style={{ height: 12 }} />}
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>{children}</div>
    </Card>
  )
}

function ChoiceButton({ on, onClick, label, style, children }: {
  on: boolean; onClick: () => void; label: string; style?: CSSProperties; children: ReactNode
}) {
  return (
    <button
      type="button" aria-pressed={on} aria-label={label} onClick={onClick}
      style={{
        minHeight: 64, minWidth: 120, padding: '8px 14px', display: 'flex', flexDirection: 'column',
        alignItems: 'flex-start', justifyContent: 'center', gap: 4, textAlign: 'left',
        background: 'var(--card)', color: 'var(--ink)', border: 'var(--bw) solid var(--line2)', borderRadius: 'var(--r-sm)',
        ...style, ...(on ? selected : {}),
      }}
    >
      {children}
    </button>
  )
}

function QuickPick({ label, blurb, theme, palette, mode, on, onClick }: {
  label: string; blurb: string; theme: ThemeKey; palette: PaletteKey; mode: 'light' | 'dark'; on: boolean; onClick: () => void
}) {
  const th = THEMES[theme], p = PALETTES[palette][mode]
  const edge = `${th.bw}px solid ${th.motif === 'hard' ? p.outline : p.line}`
  const small = Math.min(th.r, 8)
  const ink = onFill(p.bg, [p.outline, p.ink, '#ffffff', '#12100d'])
  return (
    <button type="button" aria-pressed={on} aria-label={`Quick pick: ${label}`} onClick={onClick}
      style={{
        padding: 10, display: 'flex', flexDirection: 'column', gap: 8, textAlign: 'left', minWidth: 0,
        background: p.bg, border: edge, borderRadius: th.r, ...(on ? selected : {}),
      }}>
      <span aria-hidden="true" style={{ display: 'flex', gap: 6, height: 64, width: '100%' }}>
        <span style={{ width: '28%', background: p.surf, borderRadius: small, border: edge }} />
        <span style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 5, justifyContent: 'center' }}>
          <span style={{ height: 14, width: '70%', background: p.accentSoft, borderRadius: 4, alignSelf: 'flex-end' }} />
          <span style={{ height: 22, background: p.surf, borderRadius: small, border: edge, boxShadow: th.motif === 'hard' ? `2px 2px 0 ${p.outline}` : 'none' }} />
          <span style={{ height: 12, width: '34%', background: p.accent, borderRadius: 4 }} />
        </span>
      </span>
      <span style={{ fontFamily: th.head, fontWeight: 700, color: ink, fontSize: 14 }}>{label}</span>
      <span style={{ fontFamily: th.sans, fontSize: 12, color: shadeOn(p.mut, p.bg) }}>{blurb}</span>
    </button>
  )
}

function Segmented<T extends string>({ value, onChange, options, label }: {
  value: T; onChange: (v: T) => void; options: [T, string][]; label: string
}) {
  return (
    <div role="radiogroup" aria-label={label} style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap' }}>
      {options.map(([v, text]) => {
        const on = v === value
        return (
          <button key={v} type="button" role="radio" aria-checked={on} onClick={() => onChange(v)}
            style={{
              minHeight: 44, padding: '0 14px', borderRadius: 'var(--r-sm)', fontWeight: 600, fontSize: 13,
              background: on ? 'var(--acc)' : 'var(--card2)', color: on ? 'var(--acc-ink)' : 'var(--ink)',
              border: `var(--bw) solid ${on ? 'var(--acc)' : 'var(--line2)'}`,
            }}>
            {text}
          </button>
        )
      })}
    </div>
  )
}
