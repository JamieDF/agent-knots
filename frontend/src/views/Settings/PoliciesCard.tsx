import { useCallback, useEffect, useState } from 'react'
import { Card, SectionLabel, Toggle } from '../../components/primitives'
import { fetchPolicies, updatePolicy, type PolicyInfo } from '../../lib/api'

/** Only policies that are actually enforced are shown. Unenforced ones
 * used to be listed with a "not enforced" chip, which made the page
 * promise protections that didn't exist. The spend cap is hidden too:
 * it runs on a flat placeholder cost estimate, and cost isn't shown
 * anywhere else any more. */
const HIDDEN = new Set(['spend_cap'])

export function PoliciesCard() {
  const [policies, setPolicies] = useState<PolicyInfo[]>([])
  const load = useCallback(() => { fetchPolicies().then(d => setPolicies(d.policies)).catch(() => {}) }, [])
  useEffect(() => { load() }, [load])

  const shown = policies.filter(p => p.enforced && !HIDDEN.has(p.key))

  return (
    <Card>
      <SectionLabel>Policies</SectionLabel>
      <div style={{ fontSize: 11.5, color: 'var(--mut)', margin: '4px 0 10px' }}>
        Rules every agent follows. They apply to running agents straight away.
      </div>
      {shown.map(p => (
        <div key={p.key} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 0', borderBottom: 'var(--bw) solid var(--line)' }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)' }}>{p.label}</div>
            <div style={{ fontSize: 11.5, color: 'var(--mut)' }}>{p.description}</div>
          </div>
          <Toggle checked={p.enabled} onChange={async checked => { await updatePolicy(p.key, { enabled: checked }); load() }} />
        </div>
      ))}
    </Card>
  )
}
