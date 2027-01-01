/** API client for the agent-knots backend. */
import type { Appearance } from '../theme/appearance'
import { notifyWorkspacesChanged } from './workspace'

// ── fetch helpers ─────────────────────────────────────────────────────────────
// Every route below used to hand-roll its own error handling, and had
// drifted into three inconsistent variants: throw new Error(`HTTP
// ${status}`), throw new Error('') (no message at all — the UI's error
// boxes rendered blank), and `const err = await res.json(); throw new
// Error(err.detail)` (which itself throws a confusing JSON-parse error
// if the error body isn't valid JSON, instead of the real failure). A
// few mutating calls (setAutonomous, sendMessage, deleteAgent, etc.)
// didn't check res.ok at all, silently succeeding from the caller's
// perspective on a failed request. apiFetch() unifies all of that:
// always throws with the backend's `detail` message when present,
// falls back to a plain HTTP status, and never masks a real failure
// behind a secondary JSON-parse error.

export interface GateCheckResult {
  key: string
  label: string
  passed: boolean
  detail: string
  output: string
}

export interface GateEvaluation {
  stage_key: string
  stage_label: string
  target_status: string
  passed: boolean
  overridable: boolean
  message: string
  checks: GateCheckResult[]
}

export class ApiError extends Error {
  status: number
  gateFailure?: GateEvaluation

  constructor(message: string, status: number, gateFailure?: GateEvaluation) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.gateFailure = gateFailure
  }
}

async function apiFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  if (!res.ok) {
    const body = await res.json().catch(() => null)
    throw new ApiError(body?.detail || `HTTP ${res.status}`, res.status, body?.gate_failure)
  }
  if (init?.method && /^(POST|PUT|PATCH|DELETE)$/.test(init.method) && /^\/api\/(workspaces|playground)(\/|$)/.test(url)) {
    notifyWorkspacesChanged()
  }
  return res.json()
}

function jsonInit(method: string, body?: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) }
}

// ── types ───────────────────────────────────────────────────────────────────

export interface RequestUsage {
  turns: number; input_tokens: number; output_tokens: number; total_tokens: number
  cached_tokens: number; cache_write_tokens: number
  models: { provider: string; model: string; input_tokens: number; output_tokens: number; total_tokens: number; cached_tokens: number; cache_write_tokens: number }[]
}

/** A plan the lead proposed with propose_plan, waiting on your decision. */
export interface Plan {
  summary: string
  tasks: { title: string; instructions: string; acceptance_criteria: string[] }[]
}

export interface ContainerPortForward {
  container_port: number
  host_port: number
  url: string
}

export interface ContainerInfo {
  engine: string
  container_id: string
  container_name: string
  image: string
  network_mode: string
  container_ip: string
  preview_available: boolean
  ports: ContainerPortForward[]
}

export interface AgentInfo {
  id: string; name: string; mode: string; task_id: string | null; project_id: string | null
  tokens_used: number; cost_usd: number; running: boolean; error: string
  stop_reason?: string; request_usage?: RequestUsage
  model: string; started_at: number
  pending_question: { question: string; options: string[] | null; plan?: Plan | null } | null
  branch: string | null; advisory: boolean; role: string
  last_activity: string
  /** The session that spawned this one (a lead's subagent), if any. */
  parent_id?: string | null
  /** The provider profile it runs on ("primary" with none saved). */
  provider?: string
  runtime?: string
  container?: ContainerInfo | null
  task_title?: string; criteria_met?: number; criteria_total?: number
}

export interface ProviderInfo {
  name: string; model: string; base_url: string; key_set: boolean; is_default: boolean
  /** The environment variables' config, listed beside saved providers. */
  from_env?: boolean
}

/** Who runs what. Provider names and optional per-role model overrides; "" = inherit default. */
export interface Routing {
  lead: string
  lead_model?: string
  agents: string
  agent_model?: string
  offline: 'try' | 'fallback' | 'stop'
}

export interface IntegrationsInfo {
  phone_push: boolean
}

export interface SettingsResponse {
  configured: boolean
  agent: { default_model: string; api_key: string; base_url: string; default_mode: string }
  providers: ProviderInfo[]
  default_provider: string
  routing?: Routing
  integrations: IntegrationsInfo
  wastebin: { retention_days: number }
  // `root` is the configured override, "" when unset; `resolved_root`
  // is where clones actually land right now.
  workspaces: { root: string; resolved_root: string }
  // `gh_available` gates the pull-request option — offering it
  // without the CLI installed just fails at the point of use.
  finish: { action: string; when: string; gh_available: boolean; merged_cleanup: string }
}

export interface WastebinEntry {
  session_id: string; name: string; task_id: string | null; task_title: string; project_id: string | null
  branch: string | null; working_dir: string; is_auto_workdir: boolean
  role: string; advisory: boolean; model: string
  tokens_used: number; cost_usd: number; started_at: number; stopped_at: number
}

export interface TaskSummary {
  id: string; title: string; status: string; priority: string
  tags: string[]; project: string; assigned_to: string
  auto_dispatch?: boolean
  created_at: number; updated_at: number; created_by: string
  progress_count: number; steps_count: number; steps_done: number
  criteria_count: number; criteria_met_count: number; waiting_on_you: boolean
  blocked_by_deps: boolean
  /** The task this one is part of ("" for none). */
  parent?: string
  // Writer session's live state, joined in by /api/tasks so a board card
  // can show the same green/amber/red dot as Task Detail without a second
  // fetch per task. Empty/false when no writer is active.
  agent_name: string; agent_running: boolean; agent_error: string
}

export interface TaskDetail {
  id: string; title: string; description: string
  status: string; priority: string; tags: string[]; project: string
  review_gate: string; branch: string
  assigned_to: string; auto_dispatch?: boolean
  container_image?: string; container_network?: string
  created_at: number; updated_at: number; created_by: string
  acceptance_criteria: string[]; criteria_met: string[]; out_of_scope: string[]; dependencies: string[]
  /** Who marked each met criterion and when ("human" or "agent:<name>"). */
  criteria_met_by?: Record<string, { by: string; at: number }>
  parent?: { id: string; title: string } | null
  children?: { id: string; title: string; status: string }[]
  unmet_dependencies: { id: string; title: string }[]
  required_credentials: string[]
  steps: { id: string; title: string; status: string; notes: string; sub_steps: any[] }[]
  progress: {
    timestamp: number; status: string; entry: string
    actions_taken: string[]; resolution: string; next_step: string; caller: string
    blocker: { description: string; question: string; options: string[]; awaiting: string } | null
  }[]
  // Where this task's work ended up, "" while it's still only on its
  // branch. The state that used to be invisible.
  merged_into: string
  pull_request_url: string
  finish: TaskFinishState
}

/** What, if anything, is left to do with a task's branch. Resolved
 *  server-side so the button and the route can't disagree. */
export interface TaskFinishState {
  has_repo: boolean
  branch: string
  base?: string
  /** merge | pull_request | none — the workspace's configured action. */
  finish_action: string
  /** 0 means nothing to land: either merged already, or never had commits. */
  commits_ahead: number
}

// ── agents ──────────────────────────────────────────────────────────────────

export async function fetchAgents(): Promise<{ agents: AgentInfo[] }> {
  return apiFetch('/api/agents')
}

// ── lead ────────────────────────────────────────────────────────────────────

/** The lead for a workspace ('' = the global lead): the running one, a
 *  resumed one, or a new one. */
export async function openLead(projectId: string, sessionId?: string): Promise<{ lead: AgentInfo; status: 'running' | 'resumed' | 'started' }> {
  return apiFetch('/api/lead', jsonInit('POST', { project_id: projectId || null, ...(sessionId ? { session_id: sessionId } : {}) }))
}
/** Start a fresh lead conversation, shelving the current one so it can be resumed later. */
export async function startNewLead(projectId: string): Promise<{ lead: AgentInfo; status: 'started' }> {
  return apiFetch('/api/lead/new', jsonInit('POST', { project_id: projectId || null }))
}
/** Switch to and resume any saved lead conversation by id. */
export async function resumeLead(id: string): Promise<{ lead: AgentInfo; status: 'running' | 'resumed' }> {
  return apiFetch(`/api/lead/${encodeURIComponent(id)}/resume`, jsonInit('POST', {}))
}
/** Permanently delete a saved lead conversation. */
export async function deleteLeadSession(id: string): Promise<void> {
  await apiFetch(`/api/lead/${encodeURIComponent(id)}`, { method: 'DELETE' })
}
export interface LeadSessionSummary {
  id: string
  name: string
  title: string
  project_id: string | null
  state: string
  running: boolean
  started_at: number
  updated_at: number
  tokens_used: number
  message_count: number
}
/** All lead conversations (current, paused, and previously ended) in a workspace scope. */
export async function fetchLeadSessions(projectId: string): Promise<{ sessions: LeadSessionSummary[] }> {
  const q = new URLSearchParams()
  if (projectId) q.set('project', projectId)
  const qs = q.toString()
  return apiFetch(`/api/leads/sessions${qs ? `?${qs}` : ''}`)
}
/** Talk to a lead. Queued (not overlapped) if it's mid-turn. */
export async function messageLead(id: string, message: string): Promise<{ status: 'sent' | 'queued' }> {
  return apiFetch(`/api/lead/${id}/message`, jsonInit('POST', { message }))
}
/** An ended session, from /api/agents/history (newest first). */
export interface AgentHistoryEntry extends AgentInfo {
  /** "stopped", or "interrupted" (agent-knots went down while it ran) */
  ended_reason: string
  stopped_at: number
}
export async function fetchAgentHistory(project = '', limit = 100): Promise<{ agents: AgentHistoryEntry[] }> {
  const q = new URLSearchParams({ limit: String(limit) })
  if (project) q.set('project', project)
  return apiFetch(`/api/agents/history?${q}`)
}

export async function fetchAgent(id: string): Promise<AgentInfo> {
  return apiFetch(`/api/agent/${id}`)
}
export async function setAutonomous(id: string, on: boolean): Promise<void> {
  await apiFetch(`/api/agent/${id}/autonomous`, jsonInit('POST', { on }))
}
export async function checkpointAgent(id: string, label: string): Promise<void> {
  await apiFetch(`/api/agent/${id}/checkpoint`, jsonInit('POST', { label }))
}
export async function revertAgent(id: string, label: string): Promise<void> {
  await apiFetch(`/api/agent/${id}/revert`, jsonInit('POST', { label }))
}
export async function interruptAgent(id: string): Promise<void> {
  await apiFetch(`/api/agent/${id}/interrupt`, { method: 'POST' })
}
export async function fetchAgentFile(id: string, path: string): Promise<{ path: string; content: string; truncated: boolean }> {
  return apiFetch(`/api/agent/${id}/file?path=${encodeURIComponent(path)}`)
}
export async function sendMessage(id: string, message: string): Promise<void> {
  await apiFetch(`/api/agent/${id}/send`, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ message }) })
}
export async function answerAgent(id: string, answer: string): Promise<void> {
  await apiFetch(`/api/agent/${id}/answer`, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ answer }) })
}
export interface PendingQuestion {
  agent_id: string; agent_name: string; task_id: string | null; question: string; options: string[] | null
}
export async function fetchPendingQuestions(): Promise<{ questions: PendingQuestion[] }> {
  return apiFetch('/api/agents/pending-questions')
}
export async function fetchAppearance(): Promise<Appearance> {
  return apiFetch('/api/settings/appearance')
}
export async function saveAppearance(change: Partial<Appearance>): Promise<Appearance> {
  return apiFetch('/api/settings/appearance', jsonInit('PUT', change))
}
export async function fetchSettings(): Promise<SettingsResponse> {
  return apiFetch('/api/settings')
}
export interface SaveSettings {
  provider_name?: string
  default_model: string
  api_key: string
  base_url: string
  default_mode: string
  wastebin_retention_days?: number
  workspaces_root?: string
  finish_action?: string
  finish_when?: string
  merged_cleanup?: string
}
export async function saveSettings(s: SaveSettings) {
  return apiFetch<any>('/api/settings', jsonInit('PUT', s))
}
export interface MergedCleanup {
  task_id: string; branch: string; base: string; evidence: string
  worktree_removed: string; branch_deleted: boolean; skipped_reason: string
}
/** Remove worktrees (and, per settings, branches) of tasks whose work is merged. */
export async function cleanupMergedWorktrees(): Promise<{ cleaned: MergedCleanup[] }> {
  return apiFetch('/api/tasks/cleanup-merged', jsonInit('POST', {}))
}
export async function createSession(body: { prompt: string; mode?: string; project_id?: string; task_id?: string }) {
  return apiFetch<any>('/api/sessions', jsonInit('POST', body))
}
export async function attachSession(
  id: string,
  body: { task_id?: string; create_title?: string; project_id?: string },
): Promise<{ agent: AgentInfo; task_id: string | null }> {
  return apiFetch(`/api/agent/${encodeURIComponent(id)}/attach`, jsonInit('POST', body))
}
export async function handoffSession(
  id: string,
  body: { project_id: string; task_id?: string; create_title?: string; mode?: string; prompt?: string },
): Promise<{ id: string; name: string; project_id: string | null; task_id: string | null; mode: string; running: boolean }> {
  return apiFetch(`/api/agent/${encodeURIComponent(id)}/handoff`, jsonInit('POST', body))
}

// ── tasks ───────────────────────────────────────────────────────────────────

export async function fetchTasks(params?: { status?: string; project?: string; limit?: number }): Promise<{ tasks: TaskSummary[] }> {
  const qs = new URLSearchParams()
  if (params?.status) qs.set('status', params.status)
  if (params?.project) qs.set('project', params.project)
  if (params?.limit) qs.set('limit', String(params.limit))
  return apiFetch('/api/tasks' + (qs.toString() ? '?' + qs.toString() : ''))
}

export async function fetchTask(id: string): Promise<TaskDetail> {
  return apiFetch(`/api/tasks/${id}`)
}

export async function fetchTaskAgents(id: string): Promise<{ agents: AgentInfo[] }> {
  return apiFetch(`/api/tasks/${id}/agents`)
}

export interface PastSession {
  id: string; name: string; role: string; advisory: boolean; model: string
  tokens_used: number; cost_usd: number; started_at: number; stopped_at: number
}

export async function fetchTaskHistory(id: string): Promise<{ sessions: PastSession[] }> {
  return apiFetch(`/api/tasks/${id}/history`)
}

export async function createTask(data: {
  title: string; description?: string; priority?: string; tags?: string[]
  acceptance_criteria?: string[]; review_gate?: string; project?: string
  dependencies?: string[]; out_of_scope?: string[]; steps?: string[]; status?: string; parent?: string
  required_credentials?: string[]; auto_dispatch?: boolean
  container_image?: string; container_network?: string
}): Promise<TaskDetail> {
  return apiFetch('/api/tasks', jsonInit('POST', data))
}

export async function updateTask(id: string, data: {
  status?: string; priority?: string; title?: string; description?: string; assign?: string
  tags?: string[]; acceptance_criteria?: string[]; steps?: string[]; review_gate?: string
  dependencies?: string[]; out_of_scope?: string[]; parent?: string
  required_credentials?: string[]; auto_dispatch?: boolean; force_gates?: boolean
  container_image?: string; container_network?: string
}): Promise<TaskDetail> {
  return apiFetch(`/api/tasks/${id}`, jsonInit('PATCH', data))
}

export async function checkTaskGates(id: string, status: string): Promise<GateEvaluation> {
  return apiFetch(`/api/tasks/${id}/gates?status=${encodeURIComponent(status)}`)
}

export async function toggleCriterion(id: string, criterion: string, met: boolean): Promise<TaskDetail> {
  return apiFetch(`/api/tasks/${id}/criteria/toggle`, jsonInit('POST', { criterion, met }))
}

export async function draftTask(title: string): Promise<{ description: string; acceptance_criteria: string[]; tags: string[]; steps: string[] }> {
  return apiFetch('/api/tasks/draft', jsonInit('POST', { title }))
}

export async function deleteTask(id: string): Promise<void> {
  await apiFetch(`/api/tasks/${id}`, { method: 'DELETE' })
}

// ── tools ───────────────────────────────────────────────────────────────────

export interface ToolInfo {
  name: string; description: string; builtin: boolean; enabled: boolean; created_at: number
}

export async function fetchTools(): Promise<{ tools: ToolInfo[] }> {
  return apiFetch('/api/tools')
}

export async function createTool(data: { name: string; description?: string; command: string; parameters?: {name:string,type:string,description:string}[] }) {
  return apiFetch<any>('/api/tools', jsonInit('POST', data))
}

export async function deleteTool(name: string): Promise<void> {
  await apiFetch(`/api/tools/${name}`, { method: 'DELETE' })
}

export async function toggleTool(name: string): Promise<{ enabled: boolean }> {
  return apiFetch(`/api/tools/${name}/toggle`, { method: 'POST' })
}

// ── workspaces ──────────────────────────────────────────────────────────────

export interface Workspace {
  id: string; name: string; description: string; repository: string; runtime: string; provider: string; tags: string[]
  container_image?: string; container_dockerfile?: string; container_network?: string
  container_memory?: string; container_cpus?: number; has_repo_dockerfile?: boolean
  // `repository` is the folder sessions work in either way. `managed`
  // means agent-knots cloned/created it under the workspaces root and
  // owns it — so it can't be repointed, and deleting the workspace
  // leaves it on disk unless you explicitly ask otherwise. `source` is
  // the URL or path a managed workspace was cloned from.
  source: string; managed: boolean
  // "" = inherit the global default.
  finish_action: string; finish_when: string
  auto_assign: boolean; max_concurrent: number; archived: boolean
  created_at: number
  default_branch?: string
  /** Added to every agent's prompt in this workspace. */
  custom_instructions?: string
  /** Whether agents read the repo's AGENTS.md (or CLAUDE.md). */
  read_repo_instructions?: boolean
}

export async function fetchWorkspaces(includeArchived = false): Promise<{ workspaces: Workspace[] }> {
  return apiFetch(`/api/workspaces${includeArchived ? '?include_archived=true' : ''}`)
}

export async function fetchWorkspace(id: string): Promise<Workspace> {
  return apiFetch(`/api/workspaces/${id}`)
}

/** `managed` defaults to false server-side so scripts and the CLI keep
 * their old behaviour; the dialog passes it explicitly, which is what
 * makes managed the default a *user* sees. With managed, `repository`
 * is the clone source and the real path comes back in the response. */
export async function createWorkspace(data: { id?: string; name: string; description?: string; repository?: string; managed?: boolean; init_git?: boolean; finish_action?: string; finish_when?: string; runtime?: string; container_image?: string; container_dockerfile?: string; container_network?: string; container_memory?: string; container_cpus?: number; provider?: string; tags?: string[]; auto_assign?: boolean; max_concurrent?: number; custom_instructions?: string; read_repo_instructions?: boolean }): Promise<{ status: string; id: string; repository: string; managed: boolean }> {
  return apiFetch('/api/workspaces', jsonInit('POST', data))
}

export async function updateWorkspace(id: string, data: { name?: string; description?: string; repository?: string; finish_action?: string; finish_when?: string; runtime?: string; container_image?: string; container_dockerfile?: string; container_network?: string; container_memory?: string; container_cpus?: number; provider?: string; tags?: string[]; auto_assign?: boolean; max_concurrent?: number; archived?: boolean; custom_instructions?: string; read_repo_instructions?: boolean }) {
  return apiFetch<any>(`/api/workspaces/${id}`, jsonInit('PATCH', data))
}

/** Removes the workspace record. A managed clone is left on disk
 * unless deleteFiles is passed — it may hold work that was never
 * pushed anywhere. */
export async function deleteWorkspace(id: string, deleteFiles = false): Promise<void> {
  await apiFetch(`/api/workspaces/${id}${deleteFiles ? '?delete_files=true' : ''}`, { method: 'DELETE' })
}

/** Merges the task's branch into the workspace's base branch. Only
 *  possible once the task is done — a paused review session still owns
 *  the repo, and a merge moves HEAD. */
export async function mergeTask(taskId: string): Promise<{ status: string; branch: string; into: string; commits: number; base_ahead_of_remote: number }> {
  return apiFetch(`/api/tasks/${taskId}/merge`, jsonInit('POST'))
}

/** Pushes the task's branch and opens a PR for it via the `gh` CLI. */
export async function openTaskPullRequest(taskId: string): Promise<{ status: string; branch: string; url: string }> {
  return apiFetch(`/api/tasks/${taskId}/pull-request`, jsonInit('POST'))
}

export async function pushWorkspaceBranch(id: string, branch: string): Promise<{ status: string; branch: string; remote: string }> {
  return apiFetch(`/api/workspaces/${id}/push`, jsonInit('POST', { branch }))
}

export async function dispatchWorkspaceQueue(id: string): Promise<{ dispatched: string[] }> {
  return apiFetch(`/api/workspaces/${id}/dispatch`, jsonInit('POST', {}))
}

// ── containers ──────────────────────────────────────────────────────────────

export interface ContainerImagePreset {
  id: string
  label: string
  description: string
}

export interface ManagedContainerImage {
  name: string
  id: string
  size: string
  created: string
}

export interface ContainerSettingsInfo {
  engine: string
  default_image: string
  network_mode: string
  memory_limit: string
  cpu_limit: number
  pids_limit: number
  auto_build_sandbox: boolean
}

export interface OrphanedContainerInfo {
  id: string
  name: string
  image: string
  status: string
  session_id: string
}

export interface ContainerStatusResponse {
  engine: { available: boolean; engine: string; version: string; error: string }
  default_runtime: string
  sandbox_image_tag: string
  settings: ContainerSettingsInfo
  presets: ContainerImagePreset[]
  network_modes: string[]
  images: ManagedContainerImage[]
  active_containers: (ContainerInfo & { session_id: string; session_name: string; project_id: string | null })[]
  orphaned_containers: OrphanedContainerInfo[]
}

export async function fetchContainerStatus(): Promise<ContainerStatusResponse> {
  return apiFetch('/api/containers/status')
}

export async function saveContainerSettings(data: Partial<ContainerSettingsInfo> & { default_runtime?: string }): Promise<{ status: string; default_runtime: string; settings: ContainerSettingsInfo }> {
  return apiFetch('/api/containers/settings', jsonInit('PUT', data))
}

export async function buildContainerImage(body?: { workspace_id?: string; force?: boolean }): Promise<{ image: string; built: boolean; duration_s: number; output: string }> {
  return apiFetch('/api/containers/build', jsonInit('POST', body ?? { force: true }))
}

export async function pruneContainerImages(): Promise<{ removed: string[] }> {
  return apiFetch('/api/containers/prune', jsonInit('POST', {}))
}

export async function cleanupOrphanedContainers(): Promise<{ removed: string[] }> {
  return apiFetch('/api/containers/cleanup', jsonInit('POST', {}))
}

export async function previewAgentPort(agentId: string, port: number): Promise<ContainerPortForward & { forwarded: boolean }> {
  return apiFetch(`/api/agent/${encodeURIComponent(agentId)}/preview-port`, jsonInit('POST', { port }))
}

// ── playground ──────────────────────────────────────────────────────────────
// The demo project: a real half-built app whose repo ships the tasks
// that built it, so a new install has something to look at.

export interface PlaygroundStatus {
  exists: boolean
  workspace_id: string
  /** Where it clones from — the default, or an override. */
  repo: string
  /** Local path, once it exists. */
  repository: string
  /** status -> count, e.g. {done: 7, review: 1, draft: 3} */
  task_counts: Record<string, number>
}

export async function fetchPlayground(): Promise<PlaygroundStatus> {
  return apiFetch('/api/playground')
}

/** Clones the demo repo and seeds its tasks. A real network clone, so
 * this can take a while. */
export async function createPlayground(): Promise<{ status: string; workspace_id: string; seeded_tasks: number; task_counts: Record<string, number> }> {
  return apiFetch('/api/playground', jsonInit('POST'))
}

/** Removes the workspace, its tasks and its folder. */
export async function resetPlayground(): Promise<{ status: string; removed_tasks: number }> {
  return apiFetch('/api/playground', { method: 'DELETE' })
}
export async function deleteAgent(id: string): Promise<void> {
  await apiFetch(`/api/agent/${id}`, { method: 'DELETE' })
}

// ── workflows: stages + roles ────────────────────────────────────────────────

export interface StageGatesInfo {
  require_criteria_met: boolean
  require_deps_done: boolean
  require_branch_up_to_date: boolean
  require_clean_worktree: boolean
  test_command: string
  test_timeout_s: number
}

export interface StageActionsInfo {
  notify_lead: boolean
  notify_message: string
  shell_command: string
  shell_timeout_s: number
  routine_id: string
}

export interface StageInfo {
  key: string; label: string; statuses: string[]; enabled: boolean; required: boolean
  gates?: StageGatesInfo
  on_enter?: StageActionsInfo
}

/** The stages of the workflow this workspace uses ("" = the default workflow). */
export async function fetchStages(project = ''): Promise<{ stages: StageInfo[]; workflow: string }> {
  return apiFetch(`/api/stages${project ? `?project=${encodeURIComponent(project)}` : ''}`)
}

export async function toggleStage(key: string, enabled: boolean): Promise<{ stages: StageInfo[] }> {
  return apiFetch(`/api/stages/${key}/toggle`, jsonInit('POST', { enabled }))
}

export interface RoleInfo {
  key: string; name: string; icon: string; description: string
  model: string; provider: string; trigger: string; prompt: string; tools: string[]; enabled: boolean
  advisory: boolean
}

export interface WorkflowInfo {
  id: string; name: string; description: string; is_default: boolean
  stages: StageInfo[]; roles: RoleInfo[]; used_by: string[]
}

export async function fetchWorkflows(): Promise<{ workflows: WorkflowInfo[] }> {
  return apiFetch('/api/workflows')
}
export async function fetchWorkflow(id: string): Promise<WorkflowInfo> {
  return apiFetch(`/api/workflows/${encodeURIComponent(id)}`)
}
export async function createWorkflow(name: string, copyFrom = ''): Promise<WorkflowInfo> {
  return apiFetch('/api/workflows', jsonInit('POST', { name, copy_from: copyFrom }))
}
export async function saveWorkflow(id: string, w: { name: string; description: string; stages: StageInfo[]; roles: RoleInfo[] }): Promise<WorkflowInfo> {
  return apiFetch(`/api/workflows/${encodeURIComponent(id)}`, jsonInit('PUT', w))
}
export async function deleteWorkflow(id: string): Promise<void> {
  await apiFetch(`/api/workflows/${encodeURIComponent(id)}`, { method: 'DELETE' })
}
export async function assignWorkflow(id: string, workspaces: string[]): Promise<WorkflowInfo> {
  return apiFetch(`/api/workflows/${encodeURIComponent(id)}/workspaces`, jsonInit('PUT', { workspaces }))
}

export async function fetchRoles(): Promise<{ roles: RoleInfo[] }> {
  return apiFetch('/api/roles')
}

export async function updateRole(key: string, data: { model?: string; provider?: string; trigger?: string; prompt?: string; enabled?: boolean }): Promise<RoleInfo> {
  return apiFetch(`/api/roles/${key}`, jsonInit('PATCH', data))
}

// ── review ───────────────────────────────────────────────────────────────────
// Task-keyed: one task in review, with its own file diffs and its own
// approve/reject flow. Reject is a real "send it back" action — it
// moves the task to in_progress and resumes its (usually still paused,
// not stopped — see task/lifecycle.py) session with the feedback.

export interface ReviewTask {
  id: string; title: string; priority: string
  project: string; project_name: string
  branch: string; session_id: string | null; session_name: string
  session_running: boolean; session_error: string
  // false when the workspace isn't a git repo at all. Distinct from
  // file_count === 0, which means a git workspace with nothing pending:
  // there, the file controls apply and everything is already actioned;
  // here, the review is of the task itself.
  has_repo: boolean
  file_count: number; added: number; deleted: number
  has_uncommitted?: boolean
  criteria_total?: number
  criteria_met?: number
  updated_at?: number
  last_progress?: string
  last_author?: string
}

export interface ReviewDiff {
  file: string; added: number; deleted: number
  /** Already committed on the task's branch: approving it commits nothing. */
  committed?: boolean
}

export async function fetchReviewTasks(): Promise<{ tasks: ReviewTask[] }> {
  return apiFetch('/api/review/tasks')
}

export async function fetchReviewDiffs(taskId: string): Promise<{ has_repo: boolean; branch: string | null; diffs: ReviewDiff[] }> {
  return apiFetch(`/api/review/diffs?task_id=${encodeURIComponent(taskId)}`)
}

export async function fetchReviewDiffText(taskId: string, file: string, full = false): Promise<{ diff: string }> {
  const qs = new URLSearchParams({ task_id: taskId, file })
  if (full) qs.set('full', 'true')
  return apiFetch(`/api/review/diff?${qs.toString()}`)
}

export async function approveReview(
  taskId: string, file?: string, keepOpen = false,
): Promise<{ status: string; task_status?: string; done_error?: string }> {
  return apiFetch('/api/review/approve', jsonInit('POST', { task_id: taskId, file, keep_open: keepOpen }))
}

export async function rejectReview(
  taskId: string, reason: string, approvedFiles: string[], file?: string,
): Promise<{ status: string; task_status: string; session_id: string }> {
  return apiFetch('/api/review/reject', jsonInit('POST', {
    task_id: taskId, file, reason, approved_files: approvedFiles,
  }))
}

/** Reject outright: stop the agent, delete its branch and worktree, and
 * abandon the task. */
export async function discardReview(
  taskId: string, reason = '',
): Promise<{ status: string; task_status: string; branch: string; branch_deleted: boolean }> {
  return apiFetch('/api/review/discard', jsonInit('POST', { task_id: taskId, reason }))
}

export interface ReviewExplainStep {
  title: string
  file: string
  start_line: number | null
  end_line: number | null
  explanation: string
}

export interface ReviewExplainCheck {
  title: string
  detail: string
  file: string
  suggestion: string
}

export interface ReviewWalkthrough {
  overview: string
  steps: ReviewExplainStep[]
  checks: ReviewExplainCheck[]
  model: string
  cached: boolean
}

export interface ReviewAskResponse {
  answer: string
  suggested_change_request: string
  model: string
}

export async function explainReview(taskId: string, refresh = false): Promise<ReviewWalkthrough> {
  return apiFetch('/api/review/explain', jsonInit('POST', { task_id: taskId, refresh }))
}

export async function askReviewExplain(
  taskId: string,
  question: string,
  file = '',
  history: { q: string; a: string }[] = [],
): Promise<ReviewAskResponse> {
  return apiFetch('/api/review/explain/ask', jsonInit('POST', { task_id: taskId, question, file, history }))
}

// ── wastebin ────────────────────────────────────────────────────────────────

export async function fetchWastebin(): Promise<{ entries: WastebinEntry[] }> {
  return apiFetch('/api/wastebin')
}
export async function deleteWastebinEntry(sessionId: string): Promise<void> {
  await apiFetch(`/api/wastebin/${sessionId}`, { method: 'DELETE' })
}

// ── providers + integrations ─────────────────────────────────────────────────

export async function addProvider(data: { name: string; model?: string; api_key?: string; base_url?: string }): Promise<{ providers: ProviderInfo[] }> {
  return apiFetch('/api/settings/providers', jsonInit('POST', data))
}

export async function deleteProvider(name: string): Promise<{ providers: ProviderInfo[] }> {
  return apiFetch(`/api/settings/providers/${encodeURIComponent(name)}`, { method: 'DELETE' })
}

export async function setDefaultProvider(name: string): Promise<void> {
  await apiFetch(`/api/settings/providers/${encodeURIComponent(name)}/default`, { method: 'POST' })
}

export interface ProviderModel {
  id: string; owned_by?: string
}

export async function fetchProviderModels(name: string): Promise<{ models: ProviderModel[] }> {
  return apiFetch(`/api/settings/providers/${encodeURIComponent(name)}/models`)
}

export type ProbeProviderModelsResult =
  | { ok: true; models: ProviderModel[]; latency_ms: number }
  | { ok: false; status: number; detail: string; canManualFallback: boolean }

export async function probeProviderModels(data: {
  base_url: string
  api_key: string
  provider_name?: string
}): Promise<ProbeProviderModelsResult> {
  const res = await fetch('/api/settings/providers/models', jsonInit('POST', data))
  const body = await res.json().catch(() => null)
  if (res.ok) {
    return {
      ok: true,
      models: Array.isArray(body?.models) ? body.models : [],
      latency_ms: typeof body?.latency_ms === 'number' ? body.latency_ms : 0,
    }
  }
  return {
    ok: false,
    status: res.status,
    detail: body?.detail || `HTTP ${res.status}`,
    canManualFallback: res.status === 422 || res.status === 404 || res.status === 405 || res.status === 501,
  }
}

export async function updateProvider(name: string, data: { model?: string; base_url?: string; api_key?: string }): Promise<void> {
  await apiFetch(`/api/settings/providers/${encodeURIComponent(name)}`, jsonInit('PATCH', data))
}

export async function copyEnvProvider(name: string): Promise<{ providers: ProviderInfo[] }> {
  return apiFetch('/api/settings/providers/environment/copy', jsonInit('POST', { name }))
}

export async function saveRouting(data: Partial<Routing>): Promise<{ routing: Routing }> {
  return apiFetch('/api/settings/routing', jsonInit('PUT', data))
}

export async function saveIntegrations(data: { phone_push?: boolean }): Promise<void> {
  await apiFetch('/api/integrations', jsonInit('PUT', data))
}

// ── usage ────────────────────────────────────────────────────────────────────

export interface UsageSummary {
  today: { tokens: number; cost_usd: number }
  month: { tokens: number; cost_usd: number }
  by_provider: { provider: string; tokens: number; cost_usd: number }[]
  top_tasks: { task_id: string; tokens: number }[]
}

export async function fetchUsage(): Promise<UsageSummary> {
  return apiFetch('/api/usage')
}

// ── policies ─────────────────────────────────────────────────────────────────

export interface PolicyInfo {
  key: string; label: string; description: string; enabled: boolean; value: string; enforced: boolean
}

export async function fetchPolicies(): Promise<{ policies: PolicyInfo[] }> {
  return apiFetch('/api/policies')
}

export async function updatePolicy(key: string, data: { enabled?: boolean; value?: string }): Promise<PolicyInfo> {
  return apiFetch(`/api/policies/${key}`, jsonInit('PATCH', data))
}

// ── MCP servers ──────────────────────────────────────────────────────────────

export interface McpServerInfo {
  name: string; url: string; enabled: boolean; tool_count: number; created_at: number
}

export async function fetchMcpServers(): Promise<{ servers: McpServerInfo[] }> {
  return apiFetch('/api/mcp')
}

export async function fetchMcpServer(name: string): Promise<McpServerInfo> {
  return apiFetch(`/api/mcp/${encodeURIComponent(name)}`)
}

export async function addMcpServer(data: { name: string; url?: string }): Promise<{ servers: McpServerInfo[] }> {
  return apiFetch('/api/mcp', jsonInit('POST', data))
}

export async function toggleMcpServer(name: string, enabled: boolean): Promise<McpServerInfo> {
  return apiFetch(`/api/mcp/${encodeURIComponent(name)}/toggle`, jsonInit('POST', { enabled }))
}

export async function deleteMcpServer(name: string): Promise<void> {
  await apiFetch(`/api/mcp/${encodeURIComponent(name)}`, { method: 'DELETE' })
}

// ── vault ────────────────────────────────────────────────────────────────────

export interface CredentialInfo {
  id: string; description: string; tags: string[]
  created_at: number; last_used: number; uses_total: number
  templates: { name: string; description: string; env: Record<string, string>; file_path: string | null; stdin: boolean; command_wrapper: string | null }[]
}

export interface AuditEntryInfo {
  timestamp: number; credential: string; template: string; command: string
  caller: string; success: boolean; error: string
}

export async function fetchVaultStatus(): Promise<{ lock_state: 'locked' | 'unlocked' | 'uninitialized' }> {
  return apiFetch('/api/vault/status')
}

export async function unlockVault(passphrase: string): Promise<{ lock_state: string }> {
  return apiFetch('/api/vault/unlock', jsonInit('POST', { passphrase }))
}

export async function lockVault(): Promise<void> {
  await apiFetch('/api/vault/lock', { method: 'POST' })
}

export async function fetchCredentials(): Promise<{ credentials: CredentialInfo[] }> {
  return apiFetch('/api/vault/credentials')
}

export async function addCredential(data: { id: string; description?: string; tags?: string[]; value: string }): Promise<void> {
  await apiFetch('/api/vault/credentials', jsonInit('POST', data))
}

export async function deleteCredential(id: string): Promise<void> {
  await apiFetch(`/api/vault/credentials/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export async function fetchAuditLog(limit = 50): Promise<{ entries: AuditEntryInfo[] }> {
  return apiFetch(`/api/vault/audit?limit=${limit}`)
}

// ── filesystem browse (workspace folder picker) ──────────────────────────────

export interface FsEntry {
  name: string; path: string; is_git: boolean
}

export async function fetchFsBrowse(path?: string): Promise<{ path: string; parent: string | null; entries: FsEntry[] }> {
  const qs = path ? `?path=${encodeURIComponent(path)}` : ''
  return apiFetch(`/api/fs/browse${qs}`)
}

export async function fetchGitInfo(path: string): Promise<{ is_git: boolean; github_url: string | null }> {
  return apiFetch(`/api/fs/git-info?path=${encodeURIComponent(path)}`)
}

export interface ModelHealth {
  name: string; host: string; model: string; is_default: boolean
  state: 'online' | 'offline' | 'key rejected' | 'error'
  latency_ms: number
}

/** Each configured model provider and whether it answered just now.
 * The server caches the probe for 30s. */
export async function fetchModelHealth(refresh = false): Promise<{ models: ModelHealth[] }> {
  return apiFetch(`/api/models/health${refresh ? '?refresh=true' : ''}`)
}

// ── prompts ──────────────────────────────────────────────────────────────────

/** A built-in prompt (the lead's, or a mode's), with any edit applied. */
export interface BuiltinPrompt {
  key: string; label: string; description: string
  default: string; text: string; edited: boolean
}

export interface PromptSettings { custom_instructions: string; builtins: BuiltinPrompt[] }

/** One named part of an assembled system prompt. `source` says where it
 * came from: built-in, edited, settings, workspace, a file name,
 * session, generated, or example. */
export interface PromptLayer { key: string; label: string; text: string; source: string }

export type PromptKind = 'lead' | 'agent' | 'assistant' | 'reviewer' | 'security'

export async function fetchPrompts(): Promise<PromptSettings> {
  return apiFetch('/api/prompts')
}

/** overrides: key -> new text, or null to reset to the default. */
export async function savePrompts(data: { custom_instructions?: string; overrides?: Record<string, string | null> }): Promise<PromptSettings> {
  return apiFetch('/api/prompts', jsonInit('PUT', data))
}

export async function previewPrompt(kind: PromptKind, workspace = '', workflowRole = ''): Promise<{ layers: PromptLayer[] }> {
  const q = new URLSearchParams({ kind, workspace, workflow_role: workflowRole })
  return apiFetch(`/api/prompts/preview?${q}`)
}

export async function fetchAgentPrompt(id: string): Promise<{ layers: PromptLayer[] }> {
  return apiFetch(`/api/agent/${encodeURIComponent(id)}/prompt`)
}

/** One saved state of a prompt. how: edit, reset, restore, or
 * "saved:<name>" when a named save was put to use. */
export interface PromptVersion { id: string; text: string; saved_at: number; how: string }

/** A prompt's text kept under a name, to switch back to later. */
export interface SavedPrompt { id: string; key: string; label: string; name: string; text: string; saved_at: number }

export async function fetchPromptHistory(key: string): Promise<{ versions: PromptVersion[] }> {
  return apiFetch(`/api/prompts/history?key=${encodeURIComponent(key)}`)
}

export async function restorePromptVersion(key: string, versionId: string): Promise<PromptSettings> {
  return apiFetch('/api/prompts/restore', jsonInit('POST', { key, version_id: versionId }))
}

export async function fetchSavedPrompts(): Promise<{ saved: SavedPrompt[] }> {
  return apiFetch('/api/prompts/saved')
}

export async function savePromptAs(key: string, name: string, text?: string): Promise<SavedPrompt> {
  return apiFetch('/api/prompts/saved', jsonInit('POST', { key, name, text }))
}

export async function deleteSavedPrompt(id: string): Promise<void> {
  await apiFetch(`/api/prompts/saved/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export async function applySavedPrompt(id: string): Promise<PromptSettings> {
  return apiFetch(`/api/prompts/saved/${encodeURIComponent(id)}/use`, jsonInit('POST'))
}

// ── memory ──────────────────────────────────────────────────────────────────

export type MemoryKind = 'preference' | 'fact' | 'howto' | 'lesson'
export type MemoryState = 'active' | 'held' | 'conflict' | 'superseded' | 'archived'

/** A memory: a one-line hint, a short summary and key points. state says
 * whether agents get it; approved is separate (most are in use before
 * anyone approves them). scope '' = everywhere, else a workspace id. */
export interface Memory {
  id: string; seq: number; hint: string; summary: string; points: string[]
  kind: MemoryKind; scope: string; state: MemoryState; approved: boolean; pinned: boolean
  confidence: number; evidence: number; hinted: number; opened: number
  last_used: number | null; created_at: number; updated_at: number; valid_from: number
  superseded_at: number | null; superseded_by: string | null; reason: string
  embed_model: string; has_embedding: boolean; in_use: boolean
  /** Where it was first seen; only when listed with origin=true. */
  origin?: MemorySource | null
}

export interface MemoryHit {
  memory: Memory; score: number; relevance: number
  keyword_rank: number | null; meaning_rank: number | null
  similarity: number | null; rerank: number | null; graph_rank: number | null
}

export interface MemorySource {
  id: number; kind: 'first' | 'support' | 'echo'; ts: number; who: string
  session_id: string; session_name: string; task_id: string; project_id: string
  label: string; quote: string
}

export interface MemoryVersion {
  id: number; ts: number; how: string; hint: string; summary: string
  points: string[]; kind: MemoryKind; scope: string
}

export interface MemoryDetail {
  memory: Memory; sources: MemorySource[]; source_count: number; versions: MemoryVersion[]
  uses: { session_id: string; session_name: string; ts: number; hinted: number; opened: number }[]
  superseded_by: Memory | null
  conflicts: (MemoryConflict & { other: Memory })[]
  about: MemoryEntity[]
}

export interface MemoryEntity { id: string; name: string; type: string; created_at: number; last_seen: number; mentions: number }
export interface MemoryEdge { id: number; src: string; rel: string; dst: string; memory_id: string; valid_from: number; valid_until: number | null; contested: boolean }

export async function fetchMemoryGraph(center = ''): Promise<{ nodes: MemoryEntity[]; edges: MemoryEdge[]; total: number; center: string }> {
  return apiFetch(`/api/memory/graph${center ? `?center=${encodeURIComponent(center)}` : ''}`)
}

export async function fetchMemoryEntity(id: string): Promise<{
  entity: MemoryEntity; aliases: string[]; memories: Memory[]
  relations: (MemoryEdge & { src_name: string; dst_name: string })[]
}> {
  return apiFetch(`/api/memory/entities/${encodeURIComponent(id)}`)
}

export async function mergeMemoryEntity(id: string, into: string): Promise<{ entity: MemoryEntity }> {
  return apiFetch(`/api/memory/entities/${encodeURIComponent(id)}/merge`, jsonInit('POST', { into }))
}

export async function renameMemoryEntity(id: string, name: string): Promise<{ entity: MemoryEntity }> {
  return apiFetch(`/api/memory/entities/${encodeURIComponent(id)}/rename`, jsonInit('POST', { name }))
}

export interface MemoryConflict {
  id: number; old_id: string; new_id: string; opened_at: number; needed: number
  seen: { session_id: string; day: string }[]; days_seen: number; state: string; outcome: string
}

export interface MemoryStats {
  total: number; in_use: number; unapproved: number; held: number; conflicts: number; archived: number
  open_conflicts: number
  last_30_days: { hinted: number; opened: number }
}

export interface MemoryEndpoint {
  api: string; url: string; model: string; has_key: boolean; allow_private: boolean
}

export interface MemorySettings {
  enabled: boolean
  embeddings: MemoryEndpoint; reranker: MemoryEndpoint; rerank_cap_tokens: number
  curator: { enabled: boolean; provider: string; every_hours: number }
  approval: Record<'curator' | 'remember' | 'task_summary', 'use' | 'hold'>
  hints: { limit: number; cutoff: number; rerank_cutoff: number; inline_strong: boolean; inline_above: number }
  upkeep: { tidy_enabled: boolean; tidy_hour: number; review_enabled: boolean; review_weekday: number; review_hour: number }
}

export interface MemoryListParams {
  q?: string; kind?: string; workspace?: string; state?: string; approved?: string; sort?: string; limit?: number; origin?: boolean
}

export async function fetchMemories(p: MemoryListParams = {}): Promise<{ items: Memory[]; total: number }> {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== '') q.set(k, String(v))
  return apiFetch(`/api/memory?${q}`)
}

export async function searchMemories(p: MemoryListParams & { q: string }): Promise<{ mode: string; note: string; cutoff: number; hits: MemoryHit[] }> {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== '') q.set(k, String(v))
  return apiFetch(`/api/memory?${q}`)
}

export async function fetchMemory(id: string): Promise<MemoryDetail> {
  return apiFetch(`/api/memory/${encodeURIComponent(id)}`)
}

export async function fetchMemoryStats(): Promise<MemoryStats> {
  return apiFetch('/api/memory/stats')
}

export async function addMemory(m: { hint: string; summary?: string; points?: string[]; kind?: string; scope?: string }): Promise<{ memory: Memory; outcome: string }> {
  return apiFetch('/api/memory', jsonInit('POST', m))
}

export async function editMemory(id: string, m: Partial<Pick<Memory, 'hint' | 'summary' | 'points' | 'kind' | 'scope'>>): Promise<{ memory: Memory }> {
  return apiFetch(`/api/memory/${encodeURIComponent(id)}`, jsonInit('PUT', m))
}

export async function deleteMemory(id: string): Promise<void> {
  await apiFetch(`/api/memory/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export async function memoryAction(id: string, action: 'approve' | 'archive' | 'unarchive'): Promise<{ memory: Memory }> {
  return apiFetch(`/api/memory/${encodeURIComponent(id)}/${action}`, jsonInit('POST'))
}

export async function pinMemory(id: string, pinned: boolean): Promise<{ memory: Memory }> {
  return apiFetch(`/api/memory/${encodeURIComponent(id)}/pin`, jsonInit('POST', { pinned }))
}

export async function restoreMemoryVersion(id: string, versionId: number): Promise<{ memory: Memory }> {
  return apiFetch(`/api/memory/${encodeURIComponent(id)}/restore`, jsonInit('POST', { version_id: versionId }))
}

export async function fetchMemorySettings(): Promise<MemorySettings> {
  return apiFetch('/api/memory/settings')
}

/** api_key: undefined/null keeps the stored key for the same origin; '' clears it. */
export type MemoryEndpointIn = {
  api: string; url: string; model: string; api_key?: string | null; allow_private: boolean
}

export async function saveMemorySettings(change: Partial<Omit<MemorySettings, 'embeddings' | 'reranker'>> & { embeddings?: MemoryEndpointIn; reranker?: MemoryEndpointIn }): Promise<MemorySettings> {
  return apiFetch('/api/memory/settings', jsonInit('PUT', change))
}

export async function testMemoryEndpoint(job: 'embeddings' | 'reranker', endpoint: MemoryEndpointIn): Promise<{ ok: boolean; ms: number; detail: string }> {
  return apiFetch('/api/memory/test', jsonInit('POST', { job, endpoint }))
}

export async function reembedMemories(): Promise<{ embedded: number }> {
  return apiFetch('/api/memory/reembed', jsonInit('POST'))
}

export interface CuratorStatus {
  unread: number; unread_scheduled: number; last_pass: number | null; next_pass: number | null; model: string
  last_tidy: number | null; last_review: number | null
  progress: { running: boolean; kind: string; total: number; done: number; current: string; error: string; started_at: number }
}

export async function fetchCuratorStatus(): Promise<CuratorStatus> {
  return apiFetch('/api/memory/curator')
}

/** Read now: every unread session, oldest first. */
export async function runCurator(): Promise<CuratorStatus & { started: boolean }> {
  return apiFetch('/api/memory/curator/run', jsonInit('POST', { backfill: true }))
}

export async function stopCurator(): Promise<{ stopping: boolean }> {
  return apiFetch('/api/memory/curator/stop', jsonInit('POST'))
}

export async function testCuratorModel(provider: string): Promise<{ ok: boolean; ms: number; detail: string }> {
  return apiFetch('/api/memory/curator/test', jsonInit('POST', { provider }))
}

export async function approveAllMemories(): Promise<{ approved: number }> {
  return apiFetch('/api/memory/approve-all', jsonInit('POST'))
}

export async function mergeMemory(id: string, into: string): Promise<{ memory: Memory }> {
  return apiFetch(`/api/memory/${encodeURIComponent(id)}/merge`, jsonInit('POST', { into }))
}

export interface ConflictItem {
  conflict: MemoryConflict; old: Memory; new: Memory
  new_source: MemorySource | null
}

export async function fetchMemoryConflicts(): Promise<{ conflicts: ConflictItem[] }> {
  return apiFetch('/api/memory/conflicts')
}

export async function settleMemoryConflict(id: number, outcome: 'keep_old' | 'take_new' | 'both'): Promise<void> {
  await apiFetch(`/api/memory/conflicts/${id}/settle`, jsonInit('POST', { outcome }))
}

export interface MemoryActivity {
  id: number; ts: number; kind: string; title: string; detail: string; can_undo: boolean; undone_at: number | null
  items: { memory_id: string; hint: string; outcome: string; why?: string; other_id?: string; session?: string; session_id?: string }[]
}

export async function fetchMemoryActivity(): Promise<{
  activity: MemoryActivity[]; last_30_days: { hinted: number; opened: number }
  per_memory: { memory: Memory; hinted: number; opened: number }[]
}> {
  return apiFetch('/api/memory/activity')
}

export async function runMemoryTidy(): Promise<{ detail: string }> {
  return apiFetch('/api/memory/tidy/run', jsonInit('POST'))
}

export async function runPromptReview(): Promise<{ detail: string }> {
  return apiFetch('/api/memory/review/run', jsonInit('POST'))
}

export interface PromptSuggestion {
  id: string; target: string; label: string; before: string; after: string
  memory_ids: string[]; reason: string; created_at: number; memories: Memory[]
}

export async function fetchPromptSuggestions(): Promise<{ suggestions: PromptSuggestion[] }> {
  return apiFetch('/api/memory/suggestions')
}

/** text: your edited version, if you changed it first. */
export async function acceptPromptSuggestion(id: string, text?: string): Promise<void> {
  await apiFetch(`/api/memory/suggestions/${encodeURIComponent(id)}/accept`, jsonInit('POST', { text: text ?? null }))
}

export async function dismissPromptSuggestion(id: string): Promise<void> {
  await apiFetch(`/api/memory/suggestions/${encodeURIComponent(id)}/dismiss`, jsonInit('POST'))
}

export interface MemoryMap {
  points: { id: string; x: number; y: number; kind: MemoryKind; scope: string; state: MemoryState; hint: string }[]
  likely_duplicates: [string, string][]
  without_vectors: number
}

export async function fetchMemoryMap(): Promise<MemoryMap> {
  return apiFetch('/api/memory/map')
}

export const MEMORY_EXPORT_URL = '/api/memory/export'

export async function importMemories(data: unknown): Promise<{ added: number; skipped: number }> {
  return apiFetch('/api/memory/import', jsonInit('POST', data))
}

export async function undoMemoryActivity(id: number): Promise<void> {
  await apiFetch(`/api/memory/activity/${id}/undo`, jsonInit('POST'))
}

// ── knowledge bases ─────────────────────────────────────────────────────────

export type KbSourceKind = 'folder' | 'repo_path' | 'url' | 'upload'
export type KbTarget = 'everywhere' | 'workspace' | 'role' | 'workspace_role' | 'lead'
export type KbAdditions = 'off' | 'hold' | 'use'

export interface KbSource {
  id: string; kb_id: string; kind: KbSourceKind | 'agent'; location: string
  options: Record<string, unknown>; created_at: number; checked_at: number | null; error: string
}
export interface KbAttachment { kb_id?: string; target: KbTarget; workspace: string; role: string; mode: 'hints' | 'search'; id?: number }
export interface KbCounts { documents: number; held: number; chunks: number; unembedded: number; unsummarised: number }
export interface KbStatus { state: 'idle' | 'queued' | 'indexing'; phase?: string; done?: number; total?: number; current?: string }
export interface KbActivity { id: number; ts: number; kind: string; title: string; detail: string }

/** A knowledge base: documents the user brought in for agents. */
export interface KnowledgeBase {
  id: string; name: string; description: string; enabled: boolean; agent_additions: KbAdditions
  created_at: number; updated_at: number; indexed_at: number | null
  counts: KbCounts; sources: KbSource[]; attachments: KbAttachment[]; status: KbStatus
  uses_30d: Record<string, number>; activity?: KbActivity[]
}

export interface KbDocument {
  id: string; kb_id: string; source_id: string; path: string; title: string; summary: string
  modified_at: number | null; indexed_at: number; state: 'active' | 'held' | 'rejected'
  author: string; session_id: string; task_id: string; project_id: string; about: string; reason: string
  chunks: number; hinted: number; opened: number; source_kind?: string
  kb_name?: string; text?: string
}
export interface KbChunk { id: string; kb_id: string; document_id: string; position: number; heading: string; text: string; tokens: number; has_embedding: boolean }
export interface KbHit {
  chunk: KbChunk; document: KbDocument; kb_name: string; ref: string; relevance: number
  keyword_rank: number | null; meaning_rank: number | null; similarity: number | null; rerank: number | null
}
export interface KnowledgeSettings {
  enabled: boolean; chunk_tokens: number; overlap_tokens: number; max_file_mb: number
  summaries: boolean; summary_provider: string; refresh_hours: number; max_pages: number
  hints: { limit: number; cutoff: number; rerank_cutoff: number }
  max_additions: number; max_addition_tokens: number
}

const kbUrl = (kb: string, rest = '') => `/api/knowledge/${encodeURIComponent(kb)}${rest}`
/** "team/d3" -> "d3", "team#41" -> "41": the part routes take. */
export const kbLocal = (id: string) => id.includes('#') ? id.split('#')[1] : id.split('/').slice(1).join('/')

export async function fetchKnowledgeBases(): Promise<{ knowledge_bases: KnowledgeBase[]; unapproved: number }> {
  return apiFetch('/api/knowledge')
}
export async function fetchKnowledgeBase(id: string): Promise<KnowledgeBase> {
  return apiFetch(kbUrl(id))
}
export async function createKnowledgeBase(kb: {
  name: string; description: string; agent_additions: KbAdditions
  sources: { kind: KbSourceKind; location: string; options?: Record<string, unknown> }[]; attachments: KbAttachment[]
}): Promise<KnowledgeBase> {
  return apiFetch('/api/knowledge', jsonInit('POST', kb))
}
export async function updateKnowledgeBase(id: string, change: Partial<Pick<KnowledgeBase, 'name' | 'description' | 'enabled' | 'agent_additions'>>): Promise<KnowledgeBase> {
  return apiFetch(kbUrl(id), jsonInit('PUT', change))
}
export async function deleteKnowledgeBase(id: string): Promise<void> {
  await apiFetch(kbUrl(id), { method: 'DELETE' })
}
export async function indexKnowledgeBase(id: string): Promise<KbStatus> {
  return apiFetch(kbUrl(id, '/index'), jsonInit('POST'))
}
export async function fetchKbStatus(id: string): Promise<KbStatus & { counts: KbCounts }> {
  return apiFetch(kbUrl(id, '/status'))
}
export async function addKbSource(id: string, s: { kind: KbSourceKind; location: string; options?: Record<string, unknown> }): Promise<KbSource> {
  return apiFetch(kbUrl(id, '/sources'), jsonInit('POST', s))
}
export async function deleteKbSource(sourceId: string): Promise<void> {
  const [kb, sid] = sourceId.split('/')
  await apiFetch(kbUrl(kb, `/sources/${encodeURIComponent(sid)}`), { method: 'DELETE' })
}
export async function saveKbAttachments(id: string, items: KbAttachment[]): Promise<KbAttachment[]> {
  return apiFetch(kbUrl(id, '/attachments'), jsonInit('PUT', items))
}
export async function uploadKbFile(id: string, file: File): Promise<{ name: string; bytes: number }> {
  return apiFetch(kbUrl(id, `/upload?name=${encodeURIComponent(file.name)}`), {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
  })
}
export async function fetchKbDocuments(id: string, p: { state?: string; q?: string; limit?: number; offset?: number } = {}): Promise<{ documents: KbDocument[]; total: number }> {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== '') q.set(k, String(v))
  return apiFetch(kbUrl(id, `/documents?${q}`))
}
export async function fetchKbDocument(docId: string): Promise<KbDocument & { where: string; chunks: KbChunk[]; notes: KbDocument[]; text: string }> {
  const kb = docId.split('/')[0]
  return apiFetch(kbUrl(kb, `/documents/${encodeURIComponent(kbLocal(docId))}`))
}
export async function deleteKbDocument(docId: string): Promise<void> {
  await apiFetch(kbUrl(docId.split('/')[0], `/documents/${encodeURIComponent(kbLocal(docId))}`), { method: 'DELETE' })
}
export async function addKbNote(id: string, note: { title: string; text: string; about?: string }): Promise<KbDocument> {
  return apiFetch(kbUrl(id, '/notes'), jsonInit('POST', note))
}
export async function editKbNote(docId: string, change: { title?: string; text?: string }): Promise<KbDocument> {
  return apiFetch(kbUrl(docId.split('/')[0], `/documents/${encodeURIComponent(kbLocal(docId))}`), jsonInit('PUT', change))
}
/** Fired after a note is approved or rejected, so the nav count updates now. */
export const KB_REVIEWED = 'agent-knots:kb-reviewed'
export async function reviewKbNote(docId: string, action: 'approve' | 'reject', reason = ''): Promise<KbDocument> {
  const doc: KbDocument = await apiFetch(kbUrl(docId.split('/')[0], `/documents/${encodeURIComponent(kbLocal(docId))}/${action}`), jsonInit('POST', { reason }))
  window.dispatchEvent(new Event(KB_REVIEWED))
  return doc
}
export async function fetchKbUnapproved(): Promise<{ documents: KbDocument[]; total: number }> {
  return apiFetch('/api/knowledge/unapproved')
}
export async function fetchKbChunk(chunkId: string, around = 1): Promise<{ chunk: KbChunk; document: KbDocument | null; where: string; as_agent_sees: string }> {
  const kb = chunkId.split('#')[0]
  return apiFetch(kbUrl(kb, `/chunks/${encodeURIComponent(kbLocal(chunkId))}?around=${around}`))
}
export async function searchKnowledgeBase(id: string, q: string): Promise<{ hits: KbHit[]; below_cutoff: KbHit[]; mode: string; cutoff: number; note: string }> {
  return apiFetch(kbUrl(id, `/search?q=${encodeURIComponent(q)}`))
}
export async function fetchKbTargets(): Promise<{ workspaces: { id: string; name: string }[]; roles: { key: string; name: string }[] }> {
  return apiFetch('/api/knowledge/targets')
}
export async function fetchKnowledgeSettings(): Promise<KnowledgeSettings> {
  return apiFetch('/api/knowledge/settings')
}
export async function saveKnowledgeSettings(values: Partial<Omit<KnowledgeSettings, 'hints'>> & { hints?: Partial<KnowledgeSettings['hints']> }): Promise<KnowledgeSettings> {
  return apiFetch('/api/knowledge/settings', jsonInit('PUT', { values }))
}
export async function testKnowledgeSummaries(provider = ''): Promise<{ ok: boolean; ms: number; detail: string }> {
  return apiFetch('/api/knowledge/settings/test-summary', jsonInit('POST', { provider }))
}

// ── runs: tool output, command timeout, compaction, models, metrics ─────

export interface ModelInfo { context_tokens: number; input_price: number; output_price: number; cached_price: number }
export interface RunSettings {
  tool_output_chars: number
  command_timeout_s: number; command_timeout_max_s: number
  compaction: boolean; compact_at_percent: number; keep_recent_messages: number; compaction_provider: string
  context_offload: boolean; failover_provider: string
  max_turns: number; max_total_tokens: number; max_output_tokens: number
  retry_attempts: number; retry_initial_delay_s: number; retry_max_delay_s: number; retry_jitter: string
  prompt_cache: boolean; prompt_cache_retention: string
  default_context_tokens: number
  models: Record<string, ModelInfo>
}
export interface RunModel extends ModelInfo {
  model: string; label: string; providers: string[]
  reported_tokens: number; effective_tokens: number; source: 'set' | 'reported' | 'default'
}
export interface MetricsGroup {
  key: string; calls: number; failed: number; sessions: number
  input_tokens: number; output_tokens: number; cached_tokens: number; max_input_tokens: number
  model_ms: number; compactions: number; cost_usd: number
  tool_calls: number; tool_ms: number; tool_output_chars: number; tool_cuts: number
}
export interface MetricsSummary {
  since: number; group: string; groups: MetricsGroup[]; total: Partial<MetricsGroup>
  tools: { tool: string; calls: number; ms: number; output_chars: number; cuts: number }[]
}

export async function fetchRunSettings(): Promise<RunSettings> {
  return apiFetch('/api/runs/settings')
}
export async function saveRunSettings(values: Partial<Omit<RunSettings, 'models'>> & { models?: Record<string, Partial<ModelInfo> | null> }): Promise<RunSettings> {
  return apiFetch('/api/runs/settings', jsonInit('PUT', { values }))
}
export async function fetchRunModels(): Promise<{ models: RunModel[]; default_context_tokens: number }> {
  return apiFetch('/api/runs/models')
}
export async function fetchMetrics(days: number, group: 'role' | 'model' | 'session' = 'role', sessionId = ''): Promise<MetricsSummary> {
  const q = new URLSearchParams({ days: String(days), group })
  if (sessionId) q.set('session_id', sessionId)
  return apiFetch(`/api/metrics?${q}`)
}

// ── routines (scheduler) ────────────────────────────────────────────────────

export interface ConfigurableTool {
  name: string
  group: string
  label: string
}

export interface RoutineRunInfo {
  id: string
  routine_id: string
  started_at: number
  finished_at: number | null
  status: 'running' | 'ok' | 'error' | 'skipped' | string
  trigger_reason: string
  command_output: string
  command_exit_code: number | null
  summary: string
  output: string
  session_id: string
  delivered_to: string[]
  error: string
}

export interface RoutineInfo {
  id: string
  name: string
  description: string
  project_id: string
  enabled: boolean
  trigger_kind: 'cron' | 'once' | 'git_poll'
  cron_expr: string
  run_at: number | null
  poll_interval_minutes: number
  git_branch: string
  git_remote: boolean
  command: string
  command_timeout_s: number
  agent_mode: 'none' | 'read_only' | 'worktree' | 'custom'
  allowed_tools: string[]
  prompt: string
  provider: string
  model: string
  delivery: 'lead' | 'memory' | 'both' | 'log_only'
  last_run_at: number | null
  next_run_at: number | null
  last_status: string
  last_git_sha: string
  created_at: number
  updated_at: number
  trigger_label: string
  running: boolean
  recent_runs?: RoutineRunInfo[]
}

export type RoutinePayload = Partial<Omit<RoutineInfo, 'id' | 'created_at' | 'updated_at' | 'trigger_label' | 'running' | 'recent_runs' | 'last_run_at' | 'next_run_at' | 'last_status' | 'last_git_sha'>>

export interface CronValidation {
  valid: boolean
  normalized?: string
  label?: string
  error?: string
  next_runs: number[]
}

export async function fetchRoutines(project = ''): Promise<{ routines: RoutineInfo[]; tools: ConfigurableTool[] }> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : ''
  return apiFetch(`/api/routines${qs}`)
}

export async function createRoutine(data: RoutinePayload & { name: string }): Promise<RoutineInfo> {
  return apiFetch('/api/routines', jsonInit('POST', data))
}

export async function updateRoutine(id: string, data: RoutinePayload): Promise<RoutineInfo> {
  return apiFetch(`/api/routines/${encodeURIComponent(id)}`, jsonInit('PATCH', data))
}

export async function deleteRoutine(id: string): Promise<void> {
  await apiFetch(`/api/routines/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export async function runRoutineNow(id: string): Promise<{ run: RoutineRunInfo; routine: RoutineInfo | null }> {
  return apiFetch(`/api/routines/${encodeURIComponent(id)}/run`, jsonInit('POST', {}))
}

export async function fetchRoutineRuns(id: string, limit = 30): Promise<{ runs: RoutineRunInfo[] }> {
  return apiFetch(`/api/routines/${encodeURIComponent(id)}/runs?limit=${limit}`)
}

export async function validateCronExpr(expr: string): Promise<CronValidation> {
  return apiFetch('/api/routines/validate-cron', jsonInit('POST', { expr }))
}
