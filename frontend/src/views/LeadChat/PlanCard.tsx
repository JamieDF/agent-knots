import { useState } from 'react'
import { answerAgent, type ModelHealth, type Plan } from '../../lib/api'
import { ProviderChip } from '../../components/ProviderChip'

type Decision = 'start' | 'create_only' | 'changes'

/** A plan the lead proposed (propose_plan). While it's waiting, you tick
 * the tasks you want, pick which provider runs each one, and choose:
 * start agents on them, only create the tasks, or ask for changes with a
 * note. Answered plans stay in the thread, read-only. */
export function PlanCard({ plan, leadId, active, providers }: {
  plan: Plan; leadId: string; active: boolean; providers: ModelHealth[]
}) {
  const [picked, setPicked] = useState<boolean[]>(() => plan.tasks.map(() => true))
  const [chosen, setChosen] = useState<Record<number, string>>({})
  const [changing, setChanging] = useState<number | null>(null)
  const [openCriteria, setOpenCriteria] = useState<Set<number>>(new Set())
  const [note, setNote] = useState('')
  const [asking, setAsking] = useState(false)
  const [sent, setSent] = useState<Decision | null>(null)
  const [busy, setBusy] = useState(false)
  const live = active && !sent
  const count = picked.filter(Boolean).length
  const fallback = providers.find(p => p.is_default) ?? providers[0]
  const providerFor = (i: number) => providers.find(p => p.name === chosen[i]) ?? fallback

  const decide = async (decision: Decision) => {
    setBusy(true)
    try {
      const approved = picked.flatMap((on, i) => (on ? [i] : []))
      // Only send picks that differ from the default: the lead passes
      // these to spawn_agent, and an empty one means "the usual".
      const picks = Object.fromEntries(Object.entries(chosen).filter(([, name]) => name && name !== fallback?.name))
      await answerAgent(leadId, JSON.stringify({ decision, approved, note, providers: picks }))
      setSent(decision)
    } finally {
      setBusy(false)
    }
  }

  const outcome = sent === 'start' ? `Approved: starting ${count} agent${count === 1 ? '' : 's'}.`
    : sent === 'create_only' ? `Approved: creating ${count} task${count === 1 ? '' : 's'}, nothing started.`
    : sent === 'changes' ? 'Sent back for changes.' : null

  // "Sessions survive a restart: three tasks…" → title, then the rest.
  const cut = plan.summary.search(/[:.]\s/)
  const title = cut > 0 && cut < 90 ? plan.summary.slice(0, cut) : plan.summary
  const sub = cut > 0 && cut < 90 ? plan.summary.slice(cut + 1).trim() : ''

  return (
    <div role="group" aria-label="Plan awaiting approval"
      style={{ margin: '10px 0', border: `var(--bw) solid ${live ? 'var(--line2)' : 'var(--line)'}`, borderRadius: 'var(--r)', background: 'var(--card)', boxShadow: live ? 'var(--shadow)' : undefined, padding: '14px 16px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span className="section-label" style={{ flex: 1 }}>Plan</span>
        {live
          ? <span style={{ fontSize: 11.5, fontWeight: 600, padding: '2px 8px', borderRadius: 'var(--r-sm)', background: 'var(--warn-soft)', color: 'var(--warn-ink)' }}>awaiting you</span>
          : <span style={{ fontSize: 11.5, color: 'var(--mut)' }}>answered</span>}
      </div>
      <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink)', marginTop: 4, fontFamily: 'var(--font-head)' }}>{title}</div>
      {sub && <div style={{ fontSize: 13, color: 'var(--ink2)', marginTop: 4 }}>{sub}</div>}

      <div style={{ marginTop: 10 }}>
        {plan.tasks.map((t, i) => {
          const prov = providerFor(i)
          const crit = t.acceptance_criteria.length
          const showCrit = openCriteria.has(i)
          return (
            <div key={i} style={{ display: 'flex', flexWrap: 'wrap', gap: 10, padding: '10px 0', borderTop: 'var(--bw) solid var(--line)', alignItems: 'flex-start', opacity: picked[i] ? 1 : 0.55 }}>
              <input type="checkbox" checked={picked[i]} disabled={!live} aria-label={`Include: ${t.title}`}
                onChange={e => setPicked(p => p.map((v, k) => (k === i ? e.target.checked : v)))}
                style={{ width: 18, height: 18, marginTop: 2, flexShrink: 0, accentColor: 'var(--acc)' }} />
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)', marginTop: 2, flexShrink: 0 }}>#{i + 1}</span>
              <div style={{ flex: '1 1 200px', minWidth: 0 }}>
                <div style={{ fontSize: 14, color: 'var(--ink)', fontWeight: 500 }}>{t.title}</div>
                {t.instructions && <div style={{ fontSize: 12.5, color: 'var(--ink2)', marginTop: 2 }}>{t.instructions}</div>}
                <button type="button" onClick={() => setOpenCriteria(s => { const n = new Set(s); if (n.has(i)) n.delete(i); else n.add(i); return n })}
                  disabled={!crit} aria-expanded={showCrit}
                  style={{ fontSize: 12, color: 'var(--mut)', marginTop: 2, padding: 0, background: 'none', cursor: crit ? 'pointer' : 'default' }}>
                  {crit} acceptance criteri{crit === 1 ? 'on' : 'a'} · own branch{crit ? (showCrit ? ' ▾' : ' ▸') : ''}
                </button>
                {showCrit && (
                  <ul style={{ margin: '4px 0 0', paddingLeft: 18, fontSize: 12.5, color: 'var(--ink2)' }}>
                    {t.acceptance_criteria.map((c, k) => <li key={k}>{c}</li>)}
                  </ul>
                )}
              </div>
              {prov && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', justifyContent: 'flex-end', marginLeft: 'auto' }}>
                  {changing === i && live ? (
                    <select aria-label={`Provider for ${t.title}`} autoFocus value={prov.name}
                      onChange={e => { setChosen(c => ({ ...c, [i]: e.target.value })); setChanging(null) }}
                      onBlur={() => setChanging(null)}
                      style={{ minHeight: 36, fontSize: 12.5, borderRadius: 'var(--r-sm)', border: 'var(--bw) solid var(--line2)', background: 'var(--card2)', color: 'var(--ink)', padding: '0 8px' }}>
                      {providers.map(p => <option key={p.name} value={p.name}>{p.name} · {p.model}</option>)}
                    </select>
                  ) : (
                    <ProviderChip name={prov.name} model={prov.model} isDefault={prov.is_default} />
                  )}
                  {live && providers.length > 1 && changing !== i && (
                    <button type="button" onClick={() => setChanging(i)} style={{ minHeight: 36, padding: '0 6px', fontSize: 13, fontWeight: 600, color: 'var(--acc)' }}>Change</button>
                  )}
                </div>
              )}
            </div>
          )
        })}
      </div>

      {live ? (
        <div style={{ paddingTop: 12, borderTop: 'var(--bw) solid var(--line)', display: 'flex', flexDirection: 'column', gap: 10 }}>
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
                  Approve · start {count} agent{count === 1 ? '' : 's'}
                </PlanButton>
                <PlanButton disabled={busy} onClick={() => setAsking(true)}>Ask for changes</PlanButton>
                <PlanButton ghost disabled={busy || count === 0} onClick={() => decide('create_only')}>Only create the tasks</PlanButton>
              </>
            )}
          </div>
        </div>
      ) : (
        <div style={{ paddingTop: 8, borderTop: 'var(--bw) solid var(--line)', fontSize: 12.5, color: 'var(--mut)' }}>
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
        color: primary ? 'var(--acc-ink)' : ghost ? 'var(--acc)' : 'var(--ink)',
        border: primary || ghost ? 'none' : 'var(--bw) solid var(--line2)',
        opacity: disabled ? 0.55 : 1, cursor: disabled ? 'not-allowed' : 'pointer',
      }}>
      {children}
    </button>
  )
}
