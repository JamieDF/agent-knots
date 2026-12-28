import { useEffect, useMemo, useState } from 'react'
import {
  createRoutine, fetchProviderModels, fetchSettings, updateRoutine, validateCronExpr,
  type ConfigurableTool, type CronValidation, type ProviderInfo, type ProviderModel,
  type RoutineInfo, type RoutinePayload, type Workspace,
} from '../../lib/api'
import { Badge, Chip, Dialog, Field, Seg, Toggle, inputStyle } from '../../components/primitives'

interface Props {
  open: boolean
  routine?: RoutineInfo | null
  initialTemplate?: Partial<RoutinePayload> | null
  defaultWorkspace?: string
  workspaces: Workspace[]
  tools: ConfigurableTool[]
  onClose: () => void
  onSaved: () => void
}

const CRON_PRESETS: { label: string; expr: string }[] = [
  { label: 'Every 15m', expr: '*/15 * * * *' },
  { label: 'Hourly', expr: '0 * * * *' },
  { label: 'Daily 9:00', expr: '0 9 * * *' },
  { label: 'Weekdays 9:00', expr: '0 9 * * 1-5' },
  { label: 'Mon 9:00', expr: '0 9 * * 1' },
]

function toLocalDatetimeValue(ts: number | null | undefined): string {
  const d = ts ? new Date(ts * 1000) : new Date(Date.now() + 3600_000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function fromLocalDatetimeValue(v: string): number | null {
  if (!v) return null
  const ms = new Date(v).getTime()
  return Number.isNaN(ms) ? null : ms / 1000
}

const WRITE_TOOL_NAMES = new Set(['editor', 'shell', 'editor_tool', 'shell_tool'])

export function RoutineDialog({
  open, routine, initialTemplate, defaultWorkspace = '', workspaces, tools, onClose, onSaved,
}: Props) {
  const isEdit = Boolean(routine)
  const src = routine ?? initialTemplate ?? {}

  const [name, setName] = useState(src.name ?? '')
  const [description, setDescription] = useState(src.description ?? '')
  const [projectId, setProjectId] = useState(src.project_id ?? defaultWorkspace)
  const [enabled, setEnabled] = useState(src.enabled ?? true)

  const [triggerKind, setTriggerKind] = useState<'cron' | 'once' | 'git_poll'>(src.trigger_kind ?? 'cron')
  const [cronExpr, setCronExpr] = useState(src.cron_expr ?? '0 9 * * 1-5')
  const [cronCheck, setCronCheck] = useState<CronValidation | null>(null)
  const [runAtStr, setRunAtStr] = useState(() => toLocalDatetimeValue(src.run_at))
  const [pollMinutes, setPollMinutes] = useState(String(src.poll_interval_minutes ?? 15))
  const [gitBranch, setGitBranch] = useState(src.git_branch ?? '')
  const [gitRemote, setGitRemote] = useState(src.git_remote ?? false)

  const [command, setCommand] = useState(src.command ?? '')
  const [commandTimeout, setCommandTimeout] = useState(String(src.command_timeout_s ?? 120))

  const [agentMode, setAgentMode] = useState<'none' | 'read_only' | 'worktree' | 'custom'>(src.agent_mode ?? 'read_only')
  const [allowedTools, setAllowedTools] = useState<string[]>(
    src.allowed_tools?.length ? src.allowed_tools : ['read_file', 'list_dir', 'git_log', 'git_diff', 'think'],
  )
  const [prompt, setPrompt] = useState(src.prompt ?? '')
  const [provider, setProvider] = useState(src.provider ?? '')
  const [model, setModel] = useState(src.model ?? '')
  const [delivery, setDelivery] = useState<'lead' | 'memory' | 'both' | 'log_only'>(src.delivery ?? 'lead')

  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    fetchSettings().then(s => setProviders(s.providers)).catch(() => {})
  }, [open])

  const effectiveProviderName = provider || providers.find(p => p.is_default)?.name || ''
  const [modelsForProvider, setModelsForProvider] = useState<{ provider: string; models: ProviderModel[] }>({ provider: '', models: [] })
  useEffect(() => {
    if (!open || !effectiveProviderName || effectiveProviderName === 'environment') return
    let cancelled = false
    fetchProviderModels(effectiveProviderName)
      .then(r => {
        if (!cancelled) {
          setModelsForProvider({
            provider: effectiveProviderName,
            models: [...r.models].sort((a, b) => a.id.localeCompare(b.id)),
          })
        }
      })
      .catch(() => {
        if (!cancelled) setModelsForProvider({ provider: effectiveProviderName, models: [] })
      })
    return () => { cancelled = true }
  }, [open, effectiveProviderName])
  const providerModels = modelsForProvider.provider === effectiveProviderName ? modelsForProvider.models : []

  // Live cron validation + next-run preview (immediate on open, debounced while typing).
  useEffect(() => {
    if (!open || triggerKind !== 'cron') return
    let cancelled = false
    const run = () => {
      validateCronExpr(cronExpr)
        .then(res => { if (!cancelled) setCronCheck(res) })
        .catch(() => { if (!cancelled) setCronCheck(null) })
    }
    const t = setTimeout(run, 150)
    return () => { cancelled = true; clearTimeout(t) }
  }, [open, triggerKind, cronExpr])

  const toolGroups = useMemo(() => {
    const map = new Map<string, ConfigurableTool[]>()
    for (const tool of tools) {
      const list = map.get(tool.group) ?? []
      list.push(tool)
      map.set(tool.group, list)
    }
    return Array.from(map.entries())
  }, [tools])

  const toggleTool = (toolName: string) => {
    setAllowedTools(prev => (prev.includes(toolName) ? prev.filter(x => x !== toolName) : [...prev, toolName]))
  }

  const customUsesWorktree = allowedTools.some(t => WRITE_TOOL_NAMES.has(t))

  const handleSave = async () => {
    setError('')
    setSaving(true)
    const payload: RoutinePayload & { name: string } = {
      name: name.trim(),
      description: description.trim(),
      project_id: projectId,
      enabled,
      trigger_kind: triggerKind,
      cron_expr: cronExpr.trim(),
      run_at: triggerKind === 'once' ? fromLocalDatetimeValue(runAtStr) : null,
      poll_interval_minutes: Math.max(1, Number(pollMinutes) || 15),
      git_branch: gitBranch.trim(),
      git_remote: gitRemote,
      command: command.trim(),
      command_timeout_s: Math.max(5, Number(commandTimeout) || 120),
      agent_mode: agentMode,
      allowed_tools: agentMode === 'custom' ? allowedTools : [],
      prompt: prompt.trim(),
      provider,
      model: model.trim(),
      delivery,
    }
    try {
      if (isEdit && routine) {
        await updateRoutine(routine.id, payload)
      } else {
        await createRoutine(payload)
      }
      onSaved()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} width={640}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 14 }}>
        <div style={{ fontSize: 16.5, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)' }}>
          {isEdit ? `Edit routine: ${routine?.name}` : 'New routine'}
        </div>
        <button type="button" onClick={onClose} aria-label="Close" style={{ fontSize: 14, color: 'var(--mut)', padding: '2px 6px' }}>✕</button>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 14, maxHeight: '68vh', overflowY: 'auto', paddingRight: 4 }}>
        {/* Basics */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
          <Field label="Name">
            <input aria-label="Routine name" value={name} onChange={e => setName(e.target.value)} placeholder="Daily repo digest" style={inputStyle} />
          </Field>
          <Field label="Workspace">
            <select aria-label="Routine workspace" value={projectId} onChange={e => setProjectId(e.target.value)} style={inputStyle}>
              <option value="">All workspaces (global)</option>
              {workspaces.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
            </select>
          </Field>
        </div>

        <Field label="Description (optional)">
          <input aria-label="Routine description" value={description} onChange={e => setDescription(e.target.value)} placeholder="Short summary of what this routine checks or produces" style={inputStyle} />
        </Field>

        {/* Trigger */}
        <div style={{ padding: 12, borderRadius: 'var(--r-sm)', background: 'var(--card2)', border: 'var(--bw) solid var(--line)', display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--mut)' }}>Trigger</span>
            <Seg
              label="Trigger kind"
              value={triggerKind}
              onChange={setTriggerKind}
              options={[
                { value: 'cron', label: 'Cron schedule' },
                { value: 'once', label: 'One-shot' },
                { value: 'git_poll', label: 'Git poll' },
              ]}
            />
          </div>

          {triggerKind === 'cron' && (
            <>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {CRON_PRESETS.map(p => (
                  <Chip key={p.expr} color={cronExpr.trim() === p.expr ? 'var(--acc)' : undefined} soft={cronExpr.trim() === p.expr} onClick={() => setCronExpr(p.expr)}>
                    {p.label}
                  </Chip>
                ))}
              </div>
              <Field label="5-field cron expression" hint="minute hour day-of-month month day-of-week (local time)">
                <input
                  aria-label="Cron expression"
                  value={cronExpr}
                  onChange={e => setCronExpr(e.target.value)}
                  placeholder="0 9 * * 1-5"
                  style={{ ...inputStyle, background: 'var(--card)', fontFamily: 'var(--font-mono)', fontSize: 13 }}
                />
              </Field>
              {cronCheck && (
                cronCheck.valid ? (
                  <div style={{ fontSize: 12, color: 'var(--ink2)' }}>
                    <strong>{cronCheck.label}</strong>
                    {cronCheck.next_runs.length > 0 && (
                      <span style={{ color: 'var(--mut)' }}>
                        {' '}· next: {new Date(cronCheck.next_runs[0] * 1000).toLocaleString()}
                      </span>
                    )}
                  </div>
                ) : (
                  <div style={{ fontSize: 12, color: 'var(--err)' }}>{cronCheck.error}</div>
                )
              )}
            </>
          )}

          {triggerKind === 'once' && (
            <Field label="Run at (local time)" hint="Fires once at this time, then disables itself automatically.">
              <input
                aria-label="Run at"
                type="datetime-local"
                value={runAtStr}
                onChange={e => setRunAtStr(e.target.value)}
                style={{ ...inputStyle, background: 'var(--card)' }}
              />
            </Field>
          )}

          {triggerKind === 'git_poll' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              {!projectId && (
                <div style={{ fontSize: 12, color: 'var(--warn-ink)', background: 'var(--warn-soft)', padding: '6px 10px', borderRadius: 'var(--r-sm)' }}>
                  Pick a workspace above so git-poll knows which repository to watch.
                </div>
              )}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 10 }}>
                <Field label="Check every (minutes)">
                  <input
                    aria-label="Poll interval minutes"
                    type="number"
                    min={1}
                    value={pollMinutes}
                    onChange={e => setPollMinutes(e.target.value)}
                    style={{ ...inputStyle, background: 'var(--card)' }}
                  />
                </Field>
                <Field label="Branch (optional)">
                  <input
                    aria-label="Git branch"
                    value={gitBranch}
                    onChange={e => setGitBranch(e.target.value)}
                    placeholder="default branch"
                    style={{ ...inputStyle, background: 'var(--card)', fontFamily: 'var(--font-mono)', fontSize: 12.5 }}
                  />
                </Field>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
                <span style={{ fontSize: 12.5, color: 'var(--ink2)' }}>Check remote <code style={{ fontFamily: 'var(--font-mono)' }}>origin</code> (via <code style={{ fontFamily: 'var(--font-mono)' }}>git ls-remote</code>) instead of local HEAD</span>
                <Toggle checked={gitRemote} onChange={setGitRemote} small label="Check remote origin" />
              </div>
            </div>
          )}
        </div>

        {/* Optional shell command step */}
        <div style={{ padding: 12, borderRadius: 'var(--r-sm)', background: 'var(--card2)', border: 'var(--bw) solid var(--line)', display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--mut)' }}>
            Shell command step (optional)
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 110px', gap: 10 }}>
            <Field label="Command" hint="Runs in the workspace folder before the agent step (or standalone if Agent is off).">
              <input
                aria-label="Shell command"
                value={command}
                onChange={e => setCommand(e.target.value)}
                placeholder="e.g. git log -n 10 --oneline  or  pytest -q"
                style={{ ...inputStyle, background: 'var(--card)', fontFamily: 'var(--font-mono)', fontSize: 12.5 }}
              />
            </Field>
            <Field label="Timeout (s)">
              <input
                aria-label="Command timeout"
                type="number"
                min={5}
                max={3600}
                value={commandTimeout}
                onChange={e => setCommandTimeout(e.target.value)}
                style={{ ...inputStyle, background: 'var(--card)' }}
              />
            </Field>
          </div>
        </div>

        {/* Agent step — fully adjustable config */}
        <div style={{ padding: 12, borderRadius: 'var(--r-sm)', background: 'var(--card2)', border: 'var(--bw) solid var(--line)', display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--mut)' }}>Agent step</span>
            <Seg
              label="Agent mode"
              value={agentMode}
              onChange={setAgentMode}
              options={[
                { value: 'none', label: 'Off' },
                { value: 'read_only', label: 'Read-only' },
                { value: 'worktree', label: 'Worktree' },
                { value: 'custom', label: 'Custom tools' },
              ]}
            />
          </div>

          <div style={{ fontSize: 12, color: 'var(--mut)' }}>
            {agentMode === 'none' && 'Command only — no LLM call; command output is delivered directly.'}
            {agentMode === 'read_only' && 'Advisory agent with read-only repo, task, memory, and knowledge tools. Never edits files or runs shell.'}
            {agentMode === 'worktree' && 'Full writer agent in its own isolated git worktree with editor & shell tools.'}
            {agentMode === 'custom' && (
              <>
                Pick exact tools below.{' '}
                {customUsesWorktree
                  ? <Badge tone="warn">Uses isolated git worktree</Badge>
                  : <Badge tone="ok">Read-only (no write tools)</Badge>}
              </>
            )}
          </div>

          {agentMode === 'custom' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: 10, borderRadius: 'var(--r-sm)', background: 'var(--card)', border: 'var(--bw) solid var(--line)' }}>
              {toolGroups.map(([groupName, items]) => (
                <div key={groupName}>
                  <div style={{ fontSize: 10.5, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--mut)', marginBottom: 4 }}>
                    {groupName}
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                    {items.map(t => {
                      const on = allowedTools.includes(t.name)
                      return (
                        <Chip key={t.name} color={on ? 'var(--acc)' : undefined} soft={on} onClick={() => toggleTool(t.name)}>
                          {on ? '✓ ' : ''}{t.label}
                        </Chip>
                      )
                    })}
                  </div>
                </div>
              ))}
            </div>
          )}

          {agentMode !== 'none' && (
            <>
              <Field label="Agent prompt">
                <textarea
                  aria-label="Agent prompt"
                  rows={3}
                  value={prompt}
                  onChange={e => setPrompt(e.target.value)}
                  placeholder="What should the agent inspect, summarize, or do when this routine fires?"
                  style={{ ...inputStyle, background: 'var(--card)', resize: 'vertical', fontFamily: 'inherit' }}
                />
              </Field>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 }}>
                <Field label="Provider override">
                  <select
                    aria-label="Routine provider"
                    value={provider}
                    onChange={e => { setProvider(e.target.value); setModel('') }}
                    style={{ ...inputStyle, background: 'var(--card)' }}
                  >
                    <option value="">Default provider</option>
                    {providers.map(p => (
                      <option key={p.name} value={p.name}>{p.name}{p.model ? ` · ${p.model}` : ''}</option>
                    ))}
                  </select>
                </Field>
                <Field label="Model override (optional)">
                  <input
                    aria-label="Routine model"
                    value={model}
                    onChange={e => setModel(e.target.value)}
                    list="routine-provider-models"
                    placeholder="Provider default"
                    style={{ ...inputStyle, background: 'var(--card)', fontFamily: 'var(--font-mono)', fontSize: 12.5 }}
                  />
                  <datalist id="routine-provider-models">
                    {providerModels.map(m => <option key={m.id} value={m.id} />)}
                  </datalist>
                </Field>
              </div>
            </>
          )}
        </div>

        {/* Delivery & enabled */}
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span style={{ fontSize: 10.5, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--mut)' }}>Deliver results to</span>
            <Seg
              label="Delivery target"
              value={delivery}
              onChange={setDelivery}
              options={[
                { value: 'lead', label: 'Lead chat' },
                { value: 'memory', label: 'Memory' },
                { value: 'both', label: 'Lead + Memory' },
                { value: 'log_only', label: 'Log only' },
              ]}
            />
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink)' }}>Enabled</span>
            <Toggle checked={enabled} onChange={setEnabled} small label="Routine enabled" />
          </div>
        </div>

      </div>

      {error && <div role="alert" style={{ fontSize: 12.5, color: 'var(--err)', marginTop: 10 }}>{error}</div>}

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 12, paddingTop: 12, borderTop: 'var(--bw) solid var(--line)' }}>
        <button type="button" onClick={onClose} className="btn-ghost btn-small">Cancel</button>
        <button
          type="button"
          className="btn-primary btn-small"
          onClick={handleSave}
          disabled={saving || !name.trim() || (triggerKind === 'cron' && cronCheck?.valid === false)}
        >
          {saving ? 'Saving…' : isEdit ? 'Save changes' : 'Create routine'}
        </button>
      </div>
    </Dialog>
  )
}
