import { Navigate, useLocation, useNavigate, useParams } from 'react-router-dom'
import type { ReactNode } from 'react'
import DeskLayout from '../../components/DeskLayout'
import { AppearanceCard } from './AppearanceCard'
import { ContainersCard } from './ContainersCard'
import { IntegrationsCard } from './IntegrationsCard'
import { KnowledgeCard } from './KnowledgeCard'
import { MemoryCard } from './MemoryCard'
import { MetricsCard } from './MetricsCard'
import { ModelContextCard } from './ModelContextCard'
import { PlaygroundCard } from './PlaygroundCard'
import { PoliciesCard } from './PoliciesCard'
import { PromptsCard } from './PromptsCard'
import { ProvidersCard } from './ProvidersCard'
import { RunsCard } from './RunsCard'
import { ToolsCard } from './ToolsCard'
import { UsageCard } from './UsageCard'
import { VaultCard } from './VaultCard'
import { WastebinCard } from './WastebinCard'
import { WorkspacesCard } from './WorkspacesCard'

/** Settings, one page per topic. Nothing renders that doesn't work. */
const PAGES: { id: string; label: string; sub: string; body: () => ReactNode }[] = [
  { id: 'appearance', label: 'Appearance', sub: 'Theme, colours, font, light or dark, text size.', body: () => <AppearanceCard /> },
  { id: 'models', label: 'Models', sub: 'The model providers agents run on, and each model\'s context size.', body: () => <><ProvidersCard /><ModelContextCard /></> },
  { id: 'runs', label: 'Runs', sub: 'Tool output, command timeouts and compaction: how much a run sends its model.', body: () => <RunsCard /> },
  { id: 'containers', label: 'Containers', sub: 'Docker / Podman isolation, sandbox images, network policy and resource limits.', body: () => <ContainersCard /> },
  { id: 'prompts', label: 'Prompts', sub: 'What agents are told: your instructions, the built-in prompts, and a preview.', body: () => <PromptsCard /> },
  { id: 'memory', label: 'Memory', sub: 'Models, schedule, approval and hints. The memories themselves are on the Memory page.', body: () => <MemoryCard /> },
  { id: 'knowledge', label: 'Knowledge', sub: 'Hints, chunking, refresh and summaries. The knowledge bases themselves are on the Knowledge page.', body: () => <KnowledgeCard /> },
  { id: 'workspaces', label: 'Workspaces', sub: 'The folders and repos agents work in.', body: () => <><WorkspacesCard /><PlaygroundCard /></> },
  { id: 'tools', label: 'Tools', sub: 'What agents can use, the rules they follow, and how finished work lands.', body: () => <><ToolsCard /><PoliciesCard /><IntegrationsCard /></> },
  { id: 'vault', label: 'Vault', sub: 'Encrypted credentials agents can use without seeing.', body: () => <VaultCard /> },
  { id: 'system', label: 'System', sub: 'Run metrics, token use, and how long ended sessions are kept.', body: () => <><MetricsCard /><UsageCard /><WastebinCard /></> },
]

/** Section anchors from the old single-page Settings, so bookmarks and
 * links (/settings#vault, the /vault redirect) still land somewhere. */
const OLD_ANCHORS: Record<string, string> = {
  usage: 'system', accessibility: 'appearance', providers: 'models', tools: 'tools',
  policies: 'tools', integrations: 'tools', vault: 'vault', workspaces: 'workspaces',
  playground: 'workspaces', wastebin: 'system',
}

function SettingsPage() {
  const { page } = useParams<{ page?: string }>()
  const location = useLocation()
  const navigate = useNavigate()

  if (!page) {
    const old = OLD_ANCHORS[location.hash.replace(/^#/, '')]
    return <Navigate to={`/settings/${old ?? PAGES[0].id}`} replace />
  }
  const current = PAGES.find(p => p.id === page)
  if (!current) return <Navigate to={`/settings/${PAGES[0].id}`} replace />

  return (
    <DeskLayout scale="full">
      <div style={{ marginBottom: 16 }}>
        <h1 style={{ fontSize: 22, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' }}>{current.label}</h1>
        <div style={{ fontSize: 13, color: 'var(--mut)', marginTop: 2 }}>{current.sub}</div>
      </div>
      <div className="settings-layout">
        <nav aria-label="Settings" className="settings-nav">
          {PAGES.map(p => {
            const on = p.id === current.id
            return (
              <button
                key={p.id}
                aria-current={on ? 'page' : undefined}
                onClick={() => navigate(`/settings/${p.id}`)}
                style={{
                  minHeight: 44, textAlign: 'left', padding: '0 12px', borderRadius: 'var(--r-sm)',
                  fontSize: 13.5, fontWeight: on ? 600 : 500, whiteSpace: 'nowrap',
                  color: on ? 'var(--acc)' : 'var(--ink2)',
                  background: on ? 'var(--acc-soft)' : 'transparent',
                }}
              >
                {p.label}
              </button>
            )
          })}
        </nav>
        <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 16 }}>
          {current.body()}
        </div>
      </div>
    </DeskLayout>
  )
}

export default SettingsPage
