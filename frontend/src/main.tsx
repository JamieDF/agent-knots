import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Routes, Route, Navigate, useParams } from 'react-router-dom'
import App from './App'
import Agents from './views/Agents'
import LeadChat from './views/LeadChat'
import AgentThread from './views/AgentThread'
import Tasks from './views/Tasks'
import TaskDetail from './views/TaskDetail'
import TaskForm from './views/tasks/TaskForm'
import Review from './views/Review'
import Workflows from './views/Workflows'
import RoutinesPage from './views/Routines'
import MemoryPage from './views/Memory'
import KnowledgePage from './views/Knowledge'
import SettingsPage from './views/Settings'
import './index.css'
import { applyAppearance, cachedAppearance, resolveMode } from './theme/appearance'

// Paint with the last-seen appearance before React mounts, so there's no
// flash of the default theme on load.
{
  const a = cachedAppearance()
  applyAppearance(a, resolveMode(a.mode, window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? false))
}

// AgentThread keeps events/agent/task/etc. as local state fetched per
// session id — navigating from one thread straight to another (e.g.
// starting a new session while already viewing one) hits the same
// route element, so React doesn't remount it and the previous
// session's stale messages/state sit there until new data trickles
// in, looking like the new session "didn't open". Keying by :id
// forces a clean remount whenever it changes.
function AgentThreadRoute() {
  const { id } = useParams<{ id: string }>()
  return <AgentThread key={id} />
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route element={<App />}>
          {/* Conversation-first: the lead is home. The old Dashboard
              (workspace overview + live agents) is the Agents screen. */}
          <Route index element={<LeadChat />} />
          <Route path="agents" element={<Agents />} />
          <Route path="agent/:id" element={<AgentThreadRoute />} />
          {/* /board merged into the Tasks screen's Board tab —
              redirect so old bookmarks/links still land somewhere real. */}
          <Route path="board" element={<Navigate to="/tasks?view=board" replace />} />
          <Route path="tasks" element={<Tasks />} />
          <Route path="tasks/new" element={<TaskForm />} />
          <Route path="tasks/:id" element={<TaskDetail />} />
          <Route path="tasks/:id/edit" element={<TaskForm />} />
          <Route path="review" element={<Review />} />
          <Route path="review/:id" element={<Review />} />
          <Route path="workflows" element={<Workflows />} />
          <Route path="workflows/:id" element={<Workflows />} />
          <Route path="routines" element={<RoutinesPage />} />
          <Route path="memory" element={<MemoryPage />} />
          <Route path="memory/:id" element={<MemoryPage />} />
          <Route path="knowledge" element={<KnowledgePage />} />
          <Route path="knowledge/:kb" element={<KnowledgePage />} />
          <Route path="knowledge/:kb/doc/:d" element={<KnowledgePage />} />
          <Route path="knowledge/:kb/chunk/:n" element={<KnowledgePage />} />
          {/* Vault folded into a Settings section (jump-to via the side
              nav's #vault anchor) instead of its own top-nav screen. */}
          <Route path="vault" element={<Navigate to="/settings/vault" replace />} />
          {/* ToolManager.tsx was a confirmed exact duplicate of Settings'
              own Tools section (same API, same functionality, never
              linked from the topbar nav) — deleted rather than kept as
              a second implementation of the same screen. */}
          <Route path="tools" element={<Navigate to="/settings/tools" replace />} />
          <Route path="settings" element={<SettingsPage />} />
          <Route path="settings/:page" element={<SettingsPage />} />
        </Route>
      </Routes>
    </BrowserRouter>
  </StrictMode>,
)
