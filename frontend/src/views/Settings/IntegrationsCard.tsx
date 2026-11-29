import { Card, SectionLabel } from '../../components/primitives'

/** Integrations. Phone push used to be listed here as "config only":
 * nothing was ever sent, so it's gone (agent-knots doesn't notify
 * outside the app). The GitHub toggle that sat here before promised a PR
 * on entering review and did nothing; that behaviour is real now, as a
 * per-workspace finish setting that fires on approve. */
export function IntegrationsCard() {
  return (
    <Card>
      <SectionLabel>Integrations</SectionLabel>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 0' }}>
        <div style={{ flex: 1 }}>
          <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)' }}>GitHub pull requests</div>
          <div style={{ fontSize: 11.5, color: 'var(--mut)' }}>
            Set per workspace under <a href="#workspaces" style={{ color: 'var(--acc)' }}>Workspaces</a> — choose
            whether finishing a task merges locally or opens a PR. Uses the <code style={{ fontFamily: 'var(--font-mono)' }}>gh</code> CLI.
          </div>
        </div>
      </div>
    </Card>
  )
}
