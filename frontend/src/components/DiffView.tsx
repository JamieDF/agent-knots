import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

export interface DiffViewProps {
  text?: string
  filename?: string
  mode?: 'unified' | 'split'
  fullFile?: boolean
  /** Soft-wrap long lines instead of horizontal scrolling/clipping. */
  wrapLines?: boolean
  /** Optional 1-indexed line range to highlight and scroll into view
   * (used by the guided Explain walkthrough). */
  highlightLines?: { start: number; end: number } | null
  /** When true (typically with a full-context git diff `-U999999`), unchanged
   * regions outside +/-3 lines of a change fold into clickable GitHub-style
   * "Expand N unchanged lines" bars unless `fullFile` is true. */
  expandable?: boolean
  /** Change this key when switching files/tasks to reset per-file expanded gaps. */
  resetKey?: string
  /** Label shown on the left ("Before") header in split view. */
  beforeLabel?: string
  /** Label shown on the right ("After") header in split view. */
  afterLabel?: string
}

interface DiffRow {
  kind: 'eq' | 'add' | 'del' | 'hunk' | 'meta'
  oldLine: number | null
  newLine: number | null
  text: string
}

type Segment =
  | { kind: 'rows'; rows: DiffRow[] }
  | {
      kind: 'gap'
      id: string
      count: number
      firstLine: number | null
      lastLine: number | null
      position: 'top' | 'middle' | 'bottom'
    }

const HEADER_RE = /^(diff --git|index |--- |\+\+\+ |(new|deleted) file mode |old mode |new mode |similarity index |rename (from|to) )/
const HUNK_RE = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/
const CONTEXT_LINES = 3

function parseUnifiedDiff(raw: string): { rows: DiffRow[]; binary: boolean } {
  const trimmed = raw.replace(/\n+$/, '')
  if (!trimmed) return { rows: [], binary: false }
  const lines = trimmed.split('\n')
  if (lines.some(l => l.startsWith('Binary files ') || l === 'GIT binary patch')) {
    return { rows: [], binary: true }
  }

  const rows: DiffRow[] = []
  let oldLn = 1
  let newLn = 1

  for (const line of lines) {
    if (HEADER_RE.test(line)) continue
    if (line.startsWith('@@')) {
      const m = HUNK_RE.exec(line)
      if (m) {
        oldLn = Number(m[1])
        newLn = Number(m[2])
      }
      rows.push({ kind: 'hunk', oldLine: null, newLine: null, text: line })
      continue
    }
    if (line.startsWith('\\ ')) {
      rows.push({ kind: 'meta', oldLine: null, newLine: null, text: line })
      continue
    }
    const ch = line[0]
    if (ch === '+') {
      rows.push({ kind: 'add', oldLine: null, newLine: newLn++, text: line.slice(1) })
    } else if (ch === '-') {
      rows.push({ kind: 'del', oldLine: oldLn++, newLine: null, text: line.slice(1) })
    } else if (ch === ' ') {
      rows.push({ kind: 'eq', oldLine: oldLn++, newLine: newLn++, text: line.slice(1) })
    } else {
      rows.push({ kind: 'eq', oldLine: oldLn++, newLine: newLn++, text: line })
    }
  }
  return { rows, binary: false }
}

function rowMatchesHighlight(r: DiffRow | null, hl?: { start: number; end: number } | null): boolean {
  if (!r || !hl) return false
  const ln = r.newLine ?? r.oldLine
  return ln !== null && ln >= hl.start && ln <= hl.end
}

function buildSegments(
  rows: DiffRow[],
  expandable: boolean,
  fullFile: boolean,
  expandedGaps: Set<string>,
  highlightLines?: { start: number; end: number } | null,
): Segment[] {
  // Drop raw @@ hunk headers when we're folding full-context diffs cleanly
  // (we render our own interactive expand bars instead).
  const body = expandable ? rows.filter(r => r.kind !== 'hunk') : rows
  if (!expandable || fullFile) {
    return [{ kind: 'rows', rows: body }]
  }

  const hasChanges = body.some(r => r.kind === 'add' || r.kind === 'del')
  if (!hasChanges) {
    return [{ kind: 'rows', rows: body }]
  }

  const visible = new Array<boolean>(body.length).fill(false)
  for (let i = 0; i < body.length; i++) {
    if (body[i].kind !== 'eq' || rowMatchesHighlight(body[i], highlightLines)) {
      const start = Math.max(0, i - CONTEXT_LINES)
      const end = Math.min(body.length - 1, i + CONTEXT_LINES)
      for (let j = start; j <= end; j++) visible[j] = true
    }
  }

  const segments: Segment[] = []
  let i = 0
  let gapIdx = 0
  while (i < body.length) {
    if (visible[i]) {
      const chunk: DiffRow[] = []
      while (i < body.length && visible[i]) chunk.push(body[i++])
      segments.push({ kind: 'rows', rows: chunk })
    } else {
      const hidden: DiffRow[] = []
      while (i < body.length && !visible[i]) hidden.push(body[i++])
      const id = `gap-${gapIdx++}`
      if (expandedGaps.has(id) || hidden.length <= 2) {
        segments.push({ kind: 'rows', rows: hidden })
      } else {
        const position: 'top' | 'middle' | 'bottom' =
          segments.length === 0 ? 'top' : i >= body.length ? 'bottom' : 'middle'
        segments.push({
          kind: 'gap',
          id,
          count: hidden.length,
          firstLine: hidden[0].newLine ?? hidden[0].oldLine,
          lastLine: hidden[hidden.length - 1].newLine ?? hidden[hidden.length - 1].oldLine,
          position,
        })
      }
    }
  }
  return segments
}

interface SplitPair {
  kind: 'pair' | 'hunk' | 'meta'
  left: DiffRow | null
  right: DiffRow | null
  text?: string
}

function pairForSplit(rows: DiffRow[]): SplitPair[] {
  const out: SplitPair[] = []
  let i = 0
  while (i < rows.length) {
    const r = rows[i]
    if (r.kind === 'hunk' || r.kind === 'meta') {
      out.push({ kind: r.kind, left: null, right: null, text: r.text })
      i++
    } else if (r.kind === 'eq') {
      out.push({ kind: 'pair', left: r, right: r })
      i++
    } else {
      const dels: DiffRow[] = []
      const adds: DiffRow[] = []
      while (i < rows.length && rows[i].kind === 'del') dels.push(rows[i++])
      while (i < rows.length && rows[i].kind === 'add') adds.push(rows[i++])
      const maxLen = Math.max(dels.length, adds.length)
      for (let k = 0; k < maxLen; k++) {
        out.push({ kind: 'pair', left: dels[k] ?? null, right: adds[k] ?? null })
      }
    }
  }
  return out
}

// ── Lightweight XSS-safe syntax highlighting using Atelier theme tokens ──────

type Lang = 'py' | 'js' | 'json' | 'css' | 'sh' | 'yaml' | 'md' | 'go' | 'rust' | 'plain'

function detectLang(filename?: string): Lang {
  if (!filename) return 'plain'
  const ext = filename.split('.').pop()?.toLowerCase() ?? ''
  if (ext === 'py' || ext === 'pyi') return 'py'
  if (['ts', 'tsx', 'js', 'jsx', 'mjs', 'cjs'].includes(ext)) return 'js'
  if (ext === 'json') return 'json'
  if (ext === 'css' || ext === 'scss') return 'css'
  if (['sh', 'bash', 'zsh'].includes(ext)) return 'sh'
  if (ext === 'yml' || ext === 'yaml') return 'yaml'
  if (ext === 'md' || ext === 'mdx') return 'md'
  if (ext === 'go') return 'go'
  if (ext === 'rs') return 'rust'
  return 'plain'
}

const KEYWORDS: Record<Lang, Set<string>> = {
  py: new Set(['from', 'import', 'def', 'async', 'await', 'class', 'return', 'if', 'elif', 'else', 'for', 'in', 'while', 'try', 'except', 'finally', 'with', 'as', 'pass', 'break', 'continue', 'raise', 'assert', 'yield', 'lambda', 'not', 'and', 'or', 'is', 'None', 'True', 'False', 'global', 'nonlocal']),
  js: new Set(['import', 'export', 'from', 'default', 'function', 'const', 'let', 'var', 'return', 'if', 'else', 'for', 'of', 'in', 'while', 'switch', 'case', 'break', 'continue', 'try', 'catch', 'finally', 'throw', 'new', 'async', 'await', 'class', 'extends', 'interface', 'type', 'enum', 'true', 'false', 'null', 'undefined', 'typeof', 'void']),
  go: new Set(['package', 'import', 'func', 'return', 'if', 'else', 'for', 'range', 'switch', 'case', 'default', 'type', 'struct', 'interface', 'map', 'chan', 'go', 'defer', 'var', 'const', 'true', 'false', 'nil', 'err']),
  rust: new Set(['fn', 'let', 'mut', 'pub', 'use', 'mod', 'struct', 'enum', 'impl', 'trait', 'for', 'in', 'while', 'loop', 'if', 'else', 'match', 'return', 'async', 'await', 'where', 'true', 'false', 'Some', 'None', 'Ok', 'Err', 'self', 'Self']),
  sh: new Set(['if', 'then', 'else', 'elif', 'fi', 'for', 'do', 'done', 'while', 'case', 'esac', 'in', 'function', 'export', 'local', 'return', 'exit', 'true', 'false']),
  json: new Set(['true', 'false', 'null']),
  yaml: new Set(['true', 'false', 'null', 'yes', 'no']),
  css: new Set(['import', 'media', 'keyframes', 'from', 'to', 'important']),
  md: new Set(),
  plain: new Set(),
}

const TOKEN_RE = /("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g

function commentIndex(line: string, lang: Lang): number {
  const marker = lang === 'py' || lang === 'sh' || lang === 'yaml'
    ? '#'
    : lang === 'js' || lang === 'go' || lang === 'rust'
      ? '//'
      : ''
  if (!marker) return -1
  let quote: string | null = null
  for (let i = 0; i < line.length; i++) {
    const ch = line[i]
    if (quote) {
      if (ch === '\\') { i++; continue }
      if (ch === quote) quote = null
    } else {
      if (ch === '"' || ch === "'" || ch === '`') quote = ch
      else if (line.startsWith(marker, i)) return i
    }
  }
  return -1
}

function highlightCode(line: string, lang: Lang): ReactNode {
  if (!line) return ' '
  if (lang === 'plain') return line
  if (lang === 'md') {
    if (/^#{1,6}\s/.test(line)) return <span style={{ color: 'var(--acc)', fontWeight: 700 }}>{line}</span>
    return line
  }

  const cIdx = commentIndex(line, lang)
  const codePart = cIdx >= 0 ? line.slice(0, cIdx) : line
  const commentPart = cIdx >= 0 ? line.slice(cIdx) : ''
  const kwSet = KEYWORDS[lang]

  const out: ReactNode[] = []
  let last = 0
  let key = 0
  TOKEN_RE.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = TOKEN_RE.exec(codePart)) !== null) {
    if (m.index > last) out.push(codePart.slice(last, m.index))
    const tok = m[0]
    const first = tok[0]
    if (first === '"' || first === "'" || first === '`') {
      out.push(<span key={key++} style={{ color: 'var(--ok)' }}>{tok}</span>)
    } else if (first >= '0' && first <= '9') {
      out.push(<span key={key++} style={{ color: 'var(--warn-ink, var(--warn))' }}>{tok}</span>)
    } else if (kwSet.has(tok)) {
      out.push(<span key={key++} style={{ color: 'var(--acc)', fontWeight: 600 }}>{tok}</span>)
    } else {
      out.push(tok)
    }
    last = m.index + tok.length
  }
  if (last < codePart.length) out.push(codePart.slice(last))
  if (commentPart) {
    out.push(<span key={key++} style={{ color: 'var(--mut)', fontStyle: 'italic' }}>{commentPart}</span>)
  }
  return out.length ? out : ' '
}

// ── Styles ───────────────────────────────────────────────────────────────────

const ADD_BG = 'color-mix(in srgb, var(--ok) 13%, var(--card))'
const ADD_GUTTER_BG = 'color-mix(in srgb, var(--ok) 20%, var(--card))'
const DEL_BG = 'color-mix(in srgb, var(--err) 13%, var(--card))'
const DEL_GUTTER_BG = 'color-mix(in srgb, var(--err) 20%, var(--card))'
const EMPTY_BG = 'color-mix(in srgb, var(--mut) 7%, var(--card))'
const EXPAND_BG = 'color-mix(in srgb, var(--acc) 9%, var(--card2))'
const HL_BG = 'color-mix(in srgb, var(--acc) 17%, var(--card))'
const HL_GUTTER_BG = 'color-mix(in srgb, var(--acc) 26%, var(--card))'

const gutterCellStyle: React.CSSProperties = {
  width: 44,
  minWidth: 44,
  padding: '0 8px',
  textAlign: 'right',
  userSelect: 'none',
  fontSize: 11.5,
  borderRight: '1px solid var(--line)',
  verticalAlign: 'top',
}

const signCellStyle: React.CSSProperties = {
  width: 22,
  minWidth: 22,
  textAlign: 'center',
  userSelect: 'none',
  fontSize: 12,
  verticalAlign: 'top',
}

const codeCellStyle: React.CSSProperties = {
  padding: '0 10px',
  whiteSpace: 'pre',
  verticalAlign: 'top',
  color: 'var(--ink)',
}

/** Unified or Split (side-by-side) diff viewer with line numbers, syntax
 * highlighting, and GitHub-style inline context expansion. Shared by Review
 * and the agent page's Diff tab. */
function DiffView({
  text,
  filename,
  mode = 'unified',
  fullFile = false,
  wrapLines = false,
  highlightLines = null,
  expandable = false,
  resetKey = '',
  beforeLabel = 'Before',
  afterLabel,
}: DiffViewProps) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const [expandedState, setExpandedState] = useState<{ key: string; ids: Set<string> }>({
    key: resetKey,
    ids: new Set(),
  })

  const expandedGaps = useMemo(
    () => (expandedState.key === resetKey ? expandedState.ids : new Set<string>()),
    [expandedState, resetKey],
  )

  const expandGap = (id: string) => {
    setExpandedState(prev => {
      const next = new Set(prev.key === resetKey ? prev.ids : [])
      next.add(id)
      return { key: resetKey, ids: next }
    })
  }

  const collapseGaps = () => {
    setExpandedState({ key: resetKey, ids: new Set() })
  }

  const lang = useMemo(() => detectLang(filename), [filename])
  const parsed = useMemo(() => (text === undefined ? null : parseUnifiedDiff(text)), [text])
  const segments = useMemo(
    () => (parsed ? buildSegments(parsed.rows, expandable, fullFile, expandedGaps, highlightLines) : []),
    [parsed, expandable, fullFile, expandedGaps, highlightLines],
  )

  // Scroll smoothly to the first highlighted line when a walkthrough step is selected.
  const hlStart = highlightLines?.start ?? null
  const hlEnd = highlightLines?.end ?? null
  useEffect(() => {
    if (hlStart === null) return
    const first = containerRef.current?.querySelector('[data-diff-hl="true"]')
    if (first && typeof first.scrollIntoView === 'function') {
      first.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
  }, [hlStart, hlEnd, resetKey, text])

  if (text === undefined) {
    return <div style={{ fontSize: 12.5, color: 'var(--mut)', padding: '12px 2px' }}>Loading the diff…</div>
  }
  if (parsed?.binary) {
    return (
      <div style={{ fontSize: 12.5, color: 'var(--mut)', padding: 14, border: '1px solid var(--line)', borderRadius: 'var(--r-sm)', background: 'var(--card2)' }}>
        Binary file changed — text diff unavailable.
      </div>
    )
  }
  if (!parsed || parsed.rows.length === 0) {
    return (
      <div style={{ fontSize: 12.5, color: 'var(--mut)', padding: 14, border: '1px solid var(--line)', borderRadius: 'var(--r-sm)', background: 'var(--card2)' }}>
        No diff lines to display.
      </div>
    )
  }

  const renderExpandRow = (seg: Extract<Segment, { kind: 'gap' }>, colSpan: number) => {
    const icon = seg.position === 'top' ? '▴' : seg.position === 'bottom' ? '▾' : '⇕'
    const range = seg.firstLine !== null && seg.lastLine !== null
      ? ` (lines ${seg.firstLine}–${seg.lastLine})`
      : ''
    return (
      <tr key={seg.id} style={{ background: EXPAND_BG, borderTop: '1px solid var(--line)', borderBottom: '1px solid var(--line)' }}>
        <td colSpan={colSpan} style={{ padding: 0 }}>
          <button
            type="button"
            onClick={() => expandGap(seg.id)}
            style={{
              width: '100%',
              display: 'flex',
              alignItems: 'center',
              gap: 10,
              padding: '5px 12px',
              fontSize: 12,
              fontFamily: 'var(--font-sans, inherit)',
              fontWeight: 500,
              color: 'var(--acc)',
              background: 'transparent',
              border: 'none',
              cursor: 'pointer',
              textAlign: 'left',
            }}
          >
            <span style={{ position: 'sticky', left: 12, display: 'inline-flex', alignItems: 'center', gap: 10, whiteSpace: 'nowrap' }}>
              <span>{icon} Expand {seg.count} unchanged line{seg.count === 1 ? '' : 's'}{range}</span>
              <span style={{ fontSize: 11.5, color: 'var(--mut)', fontWeight: 400 }}>· Show context</span>
            </span>
          </button>
        </td>
      </tr>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      {expandable && !fullFile && expandedGaps.size > 0 && (
        <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
          <button
            type="button"
            onClick={collapseGaps}
            style={{ fontSize: 11.5, color: 'var(--acc)', background: 'transparent', border: 'none', cursor: 'pointer', padding: '2px 4px' }}
          >
            Collapse expanded context
          </button>
        </div>
      )}

      <div ref={containerRef} style={{
        border: '1px solid var(--line)',
        borderRadius: 'var(--r-sm)',
        overflow: 'auto',
        background: 'var(--card)',
        fontFamily: 'var(--font-mono)',
        fontSize: 12,
        lineHeight: 1.6,
      }}>
        {mode === 'unified' ? (
          <table style={{ width: '100%', borderCollapse: 'collapse', minWidth: wrapLines ? 0 : 'fit-content', tableLayout: wrapLines ? 'fixed' : 'auto' }}>
            {wrapLines && (
              <colgroup>
                <col style={{ width: 44 }} />
                <col style={{ width: 44 }} />
                <col style={{ width: 22 }} />
                <col />
              </colgroup>
            )}
            <tbody>
              {segments.map((seg, sIdx) => {
                if (seg.kind === 'gap') return renderExpandRow(seg, 4)
                return (
                  <Fragment key={`seg-${sIdx}`}>
                    {seg.rows.map((r, rIdx) => {
                      if (r.kind === 'hunk' || r.kind === 'meta') {
                        return (
                          <tr key={`${sIdx}-${rIdx}`} style={{ background: 'var(--card2)' }}>
                            <td colSpan={4} style={{ padding: '2px 12px', color: 'var(--mut)', fontSize: 11.5, whiteSpace: 'pre' }}>{r.text}</td>
                          </tr>
                        )
                      }
                      const hl = rowMatchesHighlight(r, highlightLines)
                      const rowBg = hl ? HL_BG : r.kind === 'add' ? ADD_BG : r.kind === 'del' ? DEL_BG : 'transparent'
                      const gutBg = hl ? HL_GUTTER_BG : r.kind === 'add' ? ADD_GUTTER_BG : r.kind === 'del' ? DEL_GUTTER_BG : 'transparent'
                      const gutColor = hl ? 'var(--acc)' : r.kind === 'add' ? 'var(--ok)' : r.kind === 'del' ? 'var(--err)' : 'var(--mut)'
                      const sign = r.kind === 'add' ? '+' : r.kind === 'del' ? '−' : ' '
                      return (
                        <tr
                          key={`${sIdx}-${rIdx}`}
                          data-diff-hl={hl ? 'true' : undefined}
                          style={{ background: rowBg, boxShadow: hl ? 'inset 3px 0 0 var(--acc)' : undefined }}
                        >
                          <td style={{ ...gutterCellStyle, background: gutBg, color: gutColor }}>{r.oldLine ?? ''}</td>
                          <td style={{ ...gutterCellStyle, background: gutBg, color: gutColor }}>{r.newLine ?? ''}</td>
                          <td aria-hidden="true" style={{ ...signCellStyle, background: gutBg, color: gutColor }}>{sign}</td>
                          <td style={wrapLines ? { ...codeCellStyle, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } : codeCellStyle}>
                            {highlightCode(r.text, lang)}
                          </td>
                        </tr>
                      )
                    })}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        ) : (
          <table style={{ width: '100%', borderCollapse: 'collapse', tableLayout: 'fixed', minWidth: wrapLines ? 520 : 680 }}>
            <colgroup>
              <col style={{ width: 42 }} />
              <col style={{ width: 18 }} />
              <col style={{ width: 'calc(50% - 60px)' }} />
              <col style={{ width: 42 }} />
              <col style={{ width: 18 }} />
              <col style={{ width: 'calc(50% - 60px)' }} />
            </colgroup>
            <thead>
              <tr style={{ background: 'var(--card2)', borderBottom: '1px solid var(--line)', fontSize: 11.5, fontFamily: 'var(--font-sans, inherit)', color: 'var(--mut)' }}>
                <th colSpan={3} style={{ textAlign: 'left', padding: '5px 10px', fontWeight: 600, borderRight: '1px solid var(--line)' }}>
                  {beforeLabel}
                </th>
                <th colSpan={3} style={{ textAlign: 'left', padding: '5px 10px', fontWeight: 600 }}>
                  {afterLabel ?? (filename ? `After (${filename})` : 'After')}
                </th>
              </tr>
            </thead>
            <tbody>
              {segments.map((seg, sIdx) => {
                if (seg.kind === 'gap') return renderExpandRow(seg, 6)
                const pairs = pairForSplit(seg.rows)
                return (
                  <Fragment key={`sseg-${sIdx}`}>
                    {pairs.map((p, pIdx) => {
                      if (p.kind === 'hunk' || p.kind === 'meta') {
                        return (
                          <tr key={`${sIdx}-${pIdx}`} style={{ background: 'var(--card2)' }}>
                            <td colSpan={6} style={{ padding: '2px 12px', color: 'var(--mut)', fontSize: 11.5, whiteSpace: 'pre' }}>{p.text}</td>
                          </tr>
                        )
                      }
                      const L = p.left
                      const R = p.right
                      const lHl = rowMatchesHighlight(L, highlightLines)
                      const rHl = rowMatchesHighlight(R, highlightLines)
                      const anyHl = lHl || rHl
                      const lBg = !L ? EMPTY_BG : lHl ? HL_BG : L.kind === 'del' ? DEL_BG : 'transparent'
                      const lGutBg = !L ? EMPTY_BG : lHl ? HL_GUTTER_BG : L.kind === 'del' ? DEL_GUTTER_BG : 'transparent'
                      const lGutColor = lHl ? 'var(--acc)' : L?.kind === 'del' ? 'var(--err)' : 'var(--mut)'
                      const rBg = !R ? EMPTY_BG : rHl ? HL_BG : R.kind === 'add' ? ADD_BG : 'transparent'
                      const rGutBg = !R ? EMPTY_BG : rHl ? HL_GUTTER_BG : R.kind === 'add' ? ADD_GUTTER_BG : 'transparent'
                      const rGutColor = rHl ? 'var(--acc)' : R?.kind === 'add' ? 'var(--ok)' : 'var(--mut)'
                      const splitCodeBase: React.CSSProperties = wrapLines
                        ? { ...codeCellStyle, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }
                        : { ...codeCellStyle, overflow: 'hidden', textOverflow: 'ellipsis' }
                      return (
                        <tr
                          key={`${sIdx}-${pIdx}`}
                          data-diff-hl={anyHl ? 'true' : undefined}
                          style={{ boxShadow: anyHl ? 'inset 3px 0 0 var(--acc)' : undefined }}
                        >
                          <td style={{ ...gutterCellStyle, width: 42, minWidth: 42, background: lGutBg, color: lGutColor }}>{L?.oldLine ?? ''}</td>
                          <td aria-hidden="true" style={{ ...signCellStyle, width: 18, minWidth: 18, background: lGutBg, color: lGutColor }}>{L?.kind === 'del' ? '−' : ''}</td>
                          <td style={{ ...splitCodeBase, background: lBg, borderRight: '1px solid var(--line)' }}>
                            {L ? highlightCode(L.text, lang) : ''}
                          </td>
                          <td style={{ ...gutterCellStyle, width: 42, minWidth: 42, background: rGutBg, color: rGutColor }}>{R?.newLine ?? ''}</td>
                          <td aria-hidden="true" style={{ ...signCellStyle, width: 18, minWidth: 18, background: rGutBg, color: rGutColor }}>{R?.kind === 'add' ? '+' : ''}</td>
                          <td style={{ ...splitCodeBase, background: rBg }}>
                            {R ? highlightCode(R.text, lang) : ''}
                          </td>
                        </tr>
                      )
                    })}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  )
}

export default DiffView
