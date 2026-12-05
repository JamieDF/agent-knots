import { useEffect, useState } from 'react'
import { Dialog, inputStyle } from '../../components/primitives'

// The delete-"✕" and small accent-text ("+ Add X", "Lock") button
// styles were copy-pasted 6x/5x across this file's section cards —
// AgentThread.tsx already extracted an equivalent pillBtn() helper for
// the same problem, this file never got the same treatment.
export const deleteBtnStyle: React.CSSProperties = { color: 'var(--err)', fontSize: 14 }
export function accentTextBtnStyle(extra?: React.CSSProperties): React.CSSProperties {
  return { fontSize: 12, fontWeight: 600, color: 'var(--acc)', ...extra }
}

// AddProviderDialog/CustomToolDialog/AddCredentialDialog were three
// near-identical "title + Field stack + error + Cancel/Save footer"
// dialogs, differing only in their fields and one preset-chips row
// (AddProviderDialog only, passed via headerExtra). Each dialog still
// owns its own field state and save logic — only the wrapper chrome
// (title, error slot, footer buttons, saving/disabled states) is shared.
export function FormDialog({
  open, onClose, title, width = 440, headerExtra, children,
  onSave, saveDisabled, saving, error, saveLabel = 'Add', savingLabel = 'Adding…',
}: {
  open: boolean
  onClose: () => void
  title: string
  width?: number
  headerExtra?: React.ReactNode
  children: React.ReactNode
  onSave: () => void
  saveDisabled?: boolean
  saving: boolean
  error: string
  saveLabel?: string
  savingLabel?: string
}) {
  return (
    <Dialog open={open} onClose={onClose} width={width}>
      <div style={{ fontSize: 16, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', marginBottom: 14 }}>{title}</div>
      {headerExtra}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        {children}
        {error && <div style={{ fontSize: 11.5, color: 'var(--err)' }}>{error}</div>}
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 4 }}>
          <button onClick={onClose} style={{ padding: '7px 14px', borderRadius: 'var(--r-sm)', fontSize: 13, fontWeight: 600, color: 'var(--ink2)', background: 'var(--card2)' }}>Cancel</button>
          <button onClick={onSave} disabled={saving || saveDisabled} style={{ padding: '7px 14px', borderRadius: 'var(--r-sm)', fontSize: 13, fontWeight: 600, background: 'var(--acc)', color: 'var(--acc-ink)', opacity: saving || saveDisabled ? 0.6 : 1 }}>
            {saving ? savingLabel : saveLabel}
          </button>
        </div>
      </div>
    </Dialog>
  )
}

const settingRow: React.CSSProperties = { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 16px', padding: '10px 0', borderTop: 'var(--bw) solid var(--line)' }
export const settingHint: React.CSSProperties = { fontSize: 12.5, color: 'var(--mut)' }
export const cardTitle: React.CSSProperties = { fontWeight: 600, fontSize: 16, color: 'var(--ink)', fontFamily: 'var(--font-head)' }

/** One labelled setting: name and help on the left, controls on the right. */
export function Setting({ name, help, children }: { name: string; help?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div style={settingRow}>
      <div style={{ flex: '1 1 240px', minWidth: 0 }}>
        <div style={{ fontWeight: 600, fontSize: 13.5, color: 'var(--ink)' }}>{name}</div>
        {help && <div style={settingHint}>{help}</div>}
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>{children}</div>
    </div>
  )
}

/** A number that saves when you leave the field. */
export function NumField({ label, value, step = 1, width = 100, placeholder, onSave }: {
  label: string; value: number | ''; step?: number; width?: number; placeholder?: string; onSave: (v: number) => void
}) {
  const [v, setV] = useState(String(value))
  useEffect(() => setV(String(value)), [value])
  return <input type="number" aria-label={label} step={step} value={v} placeholder={placeholder}
    style={{ ...inputStyle, width, minHeight: 40 }} onChange={e => setV(e.target.value)}
    onBlur={() => { const n = v.trim() === '' ? 0 : Number(v); if (!Number.isNaN(n) && n !== value) onSave(n) }} />
}
