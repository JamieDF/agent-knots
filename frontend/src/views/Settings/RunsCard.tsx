import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Card, Toggle, inputStyle } from '../../components/primitives'
import { fetchRunSettings, fetchSettings, saveRunSettings, type ProviderInfo, type RunSettings } from '../../lib/api'
import { NumField, Setting, cardTitle, settingHint } from './shared'

/** Settings → Runs: how much an agent run sends its model, and how long
 * its commands may take. */
export function RunsCard() {
  const [s, setS] = useState<RunSettings | null>(null)
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    fetchRunSettings().then(setS).catch(e => setError(e instanceof Error ? e.message : 'Could not load'))
    fetchSettings().then(r => setProviders(r.providers)).catch(() => {})
  }, [])
  if (!s) return <Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card>
  const save = async (change: Parameters<typeof saveRunSettings>[0]) => {
    try { setS(await saveRunSettings(change)); setError('') } catch (e) { setError(e instanceof Error ? e.message : 'Could not save') }
  }
  const capOn = s.tool_output_chars > 0

  return (
    <>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13 }}>{error}</div>}
      <Card>
        <div style={{ ...cardTitle, marginBottom: 6 }}>Tool output</div>
        <div style={{ ...settingHint, marginBottom: 6 }}>
          A tool result stays in the conversation and is sent again with every later call, so one long test log is paid for many times over.
        </div>
        <Setting name="Cut long output" help={capOn
          ? `Output over ${s.tool_output_chars.toLocaleString()} characters (about ${Math.round(s.tool_output_chars / 4).toLocaleString()} tokens) keeps its start and end. The whole output is saved, and the agent can page through or search it.`
          : 'Off: every tool result goes into the conversation whole.'}>
          <Toggle checked={capOn} label="Cut long output" onChange={v => save({ tool_output_chars: v ? 8000 : 0 })} />
          {capOn && <NumField label="Characters kept" value={s.tool_output_chars} step={500} width={110} onSave={v => save({ tool_output_chars: v })} />}
        </Setting>
      </Card>
      <Card>
        <div style={{ ...cardTitle, marginBottom: 6 }}>Commands</div>
        <Setting name="Timeout" help="Seconds a command may run before it's stopped, so a hung command can't stall a run.">
          <NumField label="Timeout seconds" value={s.command_timeout_s} step={10} onSave={v => save({ command_timeout_s: v })} />
        </Setting>
        <Setting name="Longest an agent may ask for" help="For a command it knows is long, like a full test suite or a big build, an agent can ask for more time, up to this many seconds. Dev servers and watchers run in the background with no timeout.">
          <NumField label="Maximum seconds" value={s.command_timeout_max_s} step={60} onSave={v => save({ command_timeout_max_s: v })} />
        </Setting>
      </Card>
      <Card>
        <div style={{ ...cardTitle, marginBottom: 6 }}>Run limits</div>
        <div style={{ ...settingHint, marginBottom: 6 }}>Zero means no limit. Subagents share the lead's budget.</div>
        <Setting name="Model turns" help="Stop after this many model turns across the request.">
          <NumField label="Maximum turns" value={s.max_turns} width={120} onSave={v => save({ max_turns: v })} />
        </Setting>
        <Setting name="Total tokens" help="Input and output tokens across the lead, subagents, and SDK helper calls.">
          <NumField label="Maximum total tokens" value={s.max_total_tokens} step={1000} width={140} onSave={v => save({ max_total_tokens: v })} />
        </Setting>
        <Setting name="Output tokens" help="Generated tokens across the same request.">
          <NumField label="Maximum output tokens" value={s.max_output_tokens} step={1000} width={140} onSave={v => save({ max_output_tokens: v })} />
        </Setting>
      </Card>
      <Card>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 6 }}>
          <div style={{ ...cardTitle, flex: 1 }}>Compaction</div>
          <Toggle checked={s.compaction} label="Compact late" onChange={v => save({ compaction: v })} />
        </div>
        <div style={{ ...settingHint, marginBottom: 6 }}>
          When a conversation nears the model's context size, its older part is replaced by a summary. The first message (the brief or your request) and the newest messages stay word for word.
          {!s.compaction && ' Off: it only happens if the model says the conversation no longer fits.'}
          {' '}Each model's context size is in <Link to="/settings/models">Settings → Models</Link>.
        </div>
        <Setting name="Compact at" help="Percent of the model's context. Later is better: compacting early costs more and loses detail.">
          <NumField label="Compact at percent" value={s.compact_at_percent} step={5} width={80} onSave={v => save({ compact_at_percent: v })} />
          <span style={settingHint}>%</span>
        </Setting>
        <Setting name="Keep word for word" help="The newest messages, which are never summarised.">
          <NumField label="Recent messages kept" value={s.keep_recent_messages} width={80} onSave={v => save({ keep_recent_messages: v })} />
          <span style={settingHint}>messages</span>
        </Setting>
        <Setting name="Helper model" help="A smaller model can write compaction summaries, but its context must hold what it summarises, and a weak one may drop task detail the agent needs. Pick one that follows instructions well.">
          <select aria-label="Helper model" style={{ ...inputStyle, width: 'auto', minHeight: 40, maxWidth: '100%' }} value={s.compaction_provider} onChange={e => save({ compaction_provider: e.target.value })}>
            <option value="">The session's own model</option>
            {providers.map(p => <option key={p.name} value={p.name}>{p.name}{p.model ? ` · ${p.model}` : ''}</option>)}
          </select>
        </Setting>
      </Card>
    </>
  )
}
