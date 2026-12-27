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
        <div style={{ ...cardTitle, marginBottom: 6 }}>Retries and caching</div>
        <Setting name="Maximum attempts" help="Includes the first request. Set 1 to disable retries.">
          <NumField label="Maximum attempts" value={s.retry_attempts} width={110} onSave={v => save({ retry_attempts: v })} />
        </Setting>
        <Setting name="Initial delay" help="Seconds before the first retry. Later delays grow exponentially.">
          <NumField label="Initial delay seconds" value={s.retry_initial_delay_s} step={0.5} width={130} onSave={v => save({ retry_initial_delay_s: v })} />
        </Setting>
        <Setting name="Maximum delay" help="The cap on one retry delay, in seconds.">
          <NumField label="Maximum delay seconds" value={s.retry_max_delay_s} step={5} width={130} onSave={v => save({ retry_max_delay_s: v })} />
        </Setting>
        <Setting name="Jitter" help="Random variation keeps concurrent agents from retrying together.">
          <select aria-label="Retry jitter" style={{ ...inputStyle, width: 'auto', minHeight: 40 }} value={s.retry_jitter} onChange={e => save({ retry_jitter: e.target.value })}>
            <option value="none">None</option>
            <option value="full">Full</option>
            <option value="equal">Equal</option>
            <option value="decorrelated">Decorrelated</option>
          </select>
        </Setting>
        <Setting name="Prompt caching" help="Reuse a stable prompt prefix where supported. Mistral ignores the retention selector; local servers may ignore or reject these fields.">
          <Toggle checked={s.prompt_cache} label="Prompt caching" onChange={v => save({ prompt_cache: v })} />
          {s.prompt_cache && <select aria-label="Prompt cache retention" style={{ ...inputStyle, width: 'auto', minHeight: 40 }} value={s.prompt_cache_retention} onChange={e => save({ prompt_cache_retention: e.target.value })}>
            <option value="">Provider default</option>
            <option value="in_memory">In memory</option>
            <option value="24h">24 hours</option>
          </select>}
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
        <Setting name="Helper model" help="Used for compaction summaries, and as the default support model for memory curation, task summaries, and knowledge summaries unless overridden there. Its context must hold what it summarises, so pick one that follows instructions well.">
          <select aria-label="Helper model" style={{ ...inputStyle, width: 'auto', minHeight: 40, maxWidth: '100%' }} value={s.compaction_provider} onChange={e => save({ compaction_provider: e.target.value })}>
            <option value="">The session's own model</option>
            {providers.map(p => <option key={p.name} value={p.name}>{p.name}{p.model ? ` · ${p.model}` : ''}</option>)}
          </select>
        </Setting>
      </Card>
      <Card>
        <div style={{ ...cardTitle, marginBottom: 6 }}>Optional experiments</div>
        <div style={{ ...settingHint, marginBottom: 6 }}>
          Off by default. Current compaction and provider selection stay unchanged unless you enable these.
        </div>
        <Setting name="Context offload and archive" help="Save large tool results and older context in a durable per-session archive, then truncate or summarize them. Uses the tool-output and compaction settings above.">
          <Toggle checked={s.context_offload} label="Context offload and archive" onChange={v => save({ context_offload: v })} />
        </Setting>
        <Setting name="Failover provider" help="Try one backup model after a primary failure. Both models need matching context windows. Direct structured-output calls stay on the primary; normal invocations can fail over. A partial answer can be followed by the backup's full answer.">
          <select aria-label="Failover provider" style={{ ...inputStyle, width: 'auto', minHeight: 40, maxWidth: '100%' }} value={s.failover_provider} onChange={e => save({ failover_provider: e.target.value })}>
            <option value="">Off</option>
            {providers.map(p => <option key={p.name} value={p.name}>{p.name}{p.model ? ` · ${p.model}` : ''}</option>)}
          </select>
        </Setting>
      </Card>
    </>
  )
}
