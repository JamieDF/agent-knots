import type { GateEvaluation } from '../lib/api'
import { Badge, Dialog } from './primitives'

interface Props {
  open: boolean
  taskTitle?: string
  evaluation: GateEvaluation | null
  forcing?: boolean
  onCancel: () => void
  onForce: () => void
}

/** Modal shown to a human when moving a task fails one or more configured
 * workflow stage entry gates, offering an explicit "Force move anyway" override. */
export default function GateFailureDialog({
  open, taskTitle, evaluation, forcing = false, onCancel, onForce,
}: Props) {
  if (!evaluation) return null
  const failedCount = evaluation.checks.filter(c => !c.passed).length

  return (
    <Dialog open={open} onClose={onCancel} width={540}>
      <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 10, marginBottom: 6 }}>
        <div>
          <div style={{ fontSize: 15.5, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' }}>
            Blocked by {evaluation.stage_label} stage gate{failedCount === 1 ? '' : 's'}
          </div>
          {taskTitle && (
            <div style={{ fontSize: 12.5, color: 'var(--mut)', marginTop: 2 }}>
              {taskTitle} → {evaluation.stage_label}
            </div>
          )}
        </div>
        <button
          type="button"
          aria-label="Close"
          onClick={onCancel}
          style={{ background: 'transparent', border: 'none', color: 'var(--mut)', fontSize: 14, cursor: 'pointer', padding: '2px 6px' }}
        >
          ✕
        </button>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 8, margin: '12px 0 14px', maxHeight: '52vh', overflowY: 'auto' }}>
        {evaluation.checks.map(chk => (
          <div
            key={`${chk.key}-${chk.label}`}
            style={{
              padding: 10,
              borderRadius: 'var(--r-sm)',
              border: `1px solid ${chk.passed ? 'var(--line)' : 'color-mix(in srgb, var(--err) 40%, var(--line))'}`,
              background: chk.passed ? 'var(--card2)' : 'color-mix(in srgb, var(--err) 7%, var(--card))',
              display: 'flex',
              flexDirection: 'column',
              gap: 4,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <Badge tone={chk.passed ? 'ok' : 'err'}>{chk.passed ? '✓ passed' : '✕ failed'}</Badge>
              <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)' }}>{chk.label}</span>
            </div>
            {chk.detail && (
              <div style={{ fontSize: 12, color: chk.passed ? 'var(--mut)' : 'var(--ink2)', paddingLeft: 2 }}>
                {chk.detail}
              </div>
            )}
            {!chk.passed && chk.output && (
              <pre style={{
                margin: '4px 0 0',
                padding: '8px 10px',
                borderRadius: 'var(--r-sm)',
                background: 'var(--card)',
                border: '1px solid var(--line)',
                fontFamily: 'var(--font-mono)',
                fontSize: 11.5,
                lineHeight: 1.5,
                color: 'var(--ink)',
                whiteSpace: 'pre-wrap',
                overflowWrap: 'anywhere',
                maxHeight: 180,
                overflowY: 'auto',
              }}>
                {chk.output}
              </pre>
            )}
          </div>
        ))}
      </div>

      <div style={{ fontSize: 12, color: 'var(--mut)', lineHeight: 1.5, marginBottom: 14 }}>
        Agents cannot bypass stage gates. As a human, you can force this move anyway — an override note will be logged to the task's progress history.
      </div>

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
        <button type="button" className="btn-secondary btn-small" onClick={onCancel} disabled={forcing}>
          Cancel
        </button>
        {evaluation.overridable && (
          <button
            type="button"
            className="btn-primary btn-small"
            style={{ background: 'var(--warn-ink)', borderColor: 'var(--warn-ink)' }}
            onClick={onForce}
            disabled={forcing}
          >
            {forcing ? 'Forcing move…' : 'Force move anyway'}
          </button>
        )}
      </div>
    </Dialog>
  )
}
