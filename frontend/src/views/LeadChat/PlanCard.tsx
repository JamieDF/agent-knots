import { useState } from 'react'
import { answerAgent, type Plan } from '../../lib/api'

type Decision = 'start' | 'create_only' | 'changes'

/** A plan the lead proposed (propose_plan). While it's waiting, you tick
 * the tasks you want and choose: start agents on them, only create the
 * tasks, or ask for changes with a note. Answered plans stay in the
 * thread, read-only. */
export function PlanCard({ plan, leadId, active }: { plan: Plan; leadId: string; active: boolean }) {
  const [picked, setPicked] = useState<boolean[]>(() => plan.tasks.map(() => true))
  const [note, setNote] = useState('')
  const [asking, setAsking] = useState(false)
  const [sent, setSent] = useState<Decision | null>(null)
  const [busy, setBusy] = useState(false)
  const live = active && !sent
  const count = picked.filter(Boolean).length

  const decide = async (decision: Decision) => {
    setBusy(true)
    try {
      const approved = picked.flatMap((on, i) => (on ? [i] : []))
      await answerAgent(leadId, JSON.stringify({ decision, approved, note }))
      setSent(decision)
    } finally {
      setBusy(false)
    }
  }

  const outcome = sent === 'start' ? `Approved: starting ${count} agent${count === 1 ? '' : 's'}.`
    : sent === 'create_only' ? `Approved: creating ${count} task${count === 1 ? '' : 's'}, nothing started.`
    : sent === 'changes' ? 'Sent back for changes.' : null

  return (
    <div role="group" aria-label="Plan awaiting approval"
      style={{ margin: '10px 0', border: `var(--bw) solid ${live ? 'var(--acc)' : 'var(--line2)'}`, borderRadius: 'var(--r)', background: 'var(--card)', overflow: 'hidden' }}>
      <div style={{ padding: '12px 14px', background: live ? 'var(--acc-soft)' : 'var(--card2)', display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <span style={{ fontSize: 11.5, fontWeight: 700, color: live ? 'var(--acc)' : 'var(--mut)', textTransform: 'uppercase', letterSpacing: '.05em' }}>
          {live ? 'Plan · waiting on you' : 'Plan'}
        </span>
        <span style={{ fontSize: 14, color: 'var(--ink)', flex: '1 1 240px' }}>{plan.summary}</span>
      </div>
      <div>
        {plan.tasks.map((t, i) => (
          <label key={i} style={{ display: 'flex', gap: 12, padding: '10px 14px', borderTop: 'var(--bw) solid var(--line)', cursor: live ? 'pointer' : 'default', alignItems: 'flex-start' }}>
            <input type="checkbox" checked={picked[i]} disabled={!live} aria-label={`Include: ${t.title}`}
              onChange={e => setPicked(p => p.map((v, k) => (k === i ? e.target.checked : v)))}
              style={{ width: 18, height: 18, marginTop: 2, flexShrink: 0 }} />
            <div style={{ minWidth: 0 }}>
              <div style={{ fontWeight: 600, fontSize: 13.5, color: 'var(--ink)' }}>{t.title}</div>
              {t.instructions && <div style={{ fontSize: 13, color: 'var(--ink2)', marginTop: 2 }}>{t.instructions}</div>}
              {t.acceptance_criteria.length > 0 && (
                <ul style={{ margin: '4px 0 0', paddingLeft: 18, fontSize: 12.5, color: 'var(--mut)' }}>
                  {t.acceptance_criteria.map((c, k) => <li key={k}>{c}</li>)}
                </ul>
              )}
            </div>
          </label>
        ))}
      </div>
      {live ? (
        <div style={{ padding: '12px 14px', borderTop: 'var(--bw) solid var(--line)', display: 'flex', flexDirection: 'column', gap: 10 }}>
          {asking && (
            <textarea aria-label="What should change" value={note} onChange={e => setNote(e.target.value)} rows={2} autoFocus
              placeholder="What should change?"
              style={{ width: '100%', padding: '8px 10px', borderRadius: 'var(--r-sm)', border: 'var(--bw) solid var(--line2)', background: 'var(--card2)', color: 'var(--ink)', fontSize: 13.5, fontFamily: 'inherit', resize: 'vertical' }} />
          )}
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {asking ? (
              <>
                <PlanButton primary disabled={busy || !note.trim()} onClick={() => decide('changes')}>Send changes</PlanButton>
                <PlanButton disabled={busy} onClick={() => setAsking(false)}>Back</PlanButton>
              </>
            ) : (
              <>
                <PlanButton primary disabled={busy || count === 0} onClick={() => decide('start')}>
                  Start {count} agent{count === 1 ? '' : 's'}
                </PlanButton>
                <PlanButton disabled={busy || count === 0} onClick={() => decide('create_only')}>Only create the tasks</PlanButton>
                <PlanButton ghost disabled={busy} onClick={() => setAsking(true)}>Ask for changes</PlanButton>
              </>
            )}
          </div>
        </div>
      ) : (
        <div style={{ padding: '8px 14px', borderTop: 'var(--bw) solid var(--line)', fontSize: 12.5, color: 'var(--mut)' }}>
          {outcome ?? 'Answered.'}
        </div>
      )}
    </div>
  )
}

function PlanButton({ primary, ghost, disabled, onClick, children }: {
  primary?: boolean; ghost?: boolean; disabled?: boolean; onClick: () => void; children: React.ReactNode
}) {
  return (
    <button onClick={onClick} disabled={disabled}
      style={{
        minHeight: 44, padding: '0 16px', borderRadius: 'var(--r-sm)', fontSize: 13.5, fontWeight: 600,
        background: primary ? 'var(--acc)' : ghost ? 'transparent' : 'var(--card2)',
        color: primary ? 'var(--acc-ink)' : 'var(--ink)',
        border: primary || ghost ? 'none' : 'var(--bw) solid var(--line2)',
        opacity: disabled ? 0.55 : 1, cursor: disabled ? 'not-allowed' : 'pointer',
      }}>
      {children}
    </button>
  )
}
