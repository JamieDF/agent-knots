import { useCallback, useEffect, useState } from 'react'
import {
  buildContainerImage,
  cleanupOrphanedContainers,
  fetchContainerStatus,
  pruneContainerImages,
  saveContainerSettings,
  type ContainerStatusResponse,
} from '../../lib/api'
import { Badge, Card, Field, Spinner, inputStyle } from '../../components/primitives'

const NETWORK_OPTIONS: { value: string; label: string; desc: string }[] = [
  {
    value: 'isolated',
    label: 'Isolated (recommended)',
    desc: 'No outbound internet or LAN access, while localhost preview forwarding still works.',
  },
  {
    value: 'bridge',
    label: 'Online (bridge)',
    desc: 'Allows outbound internet for pip/uv/npm/cargo installs and localhost preview forwarding.',
  },
  {
    value: 'none',
    label: 'Air-gapped (none)',
    desc: 'No network interface at all — maximum lockdown; localhost preview disabled.',
  },
]

export function ContainersCard() {
  const [status, setStatus] = useState<ContainerStatusResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [building, setBuilding] = useState(false)
  const [pruning, setPruning] = useState(false)
  const [cleaningOrphans, setCleaningOrphans] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  const [defaultRuntime, setDefaultRuntime] = useState('inprocess')
  const [enginePref, setEnginePref] = useState('auto')
  const [defaultImage, setDefaultImage] = useState('')
  const [networkMode, setNetworkMode] = useState('isolated')
  const [memoryLimit, setMemoryLimit] = useState('2g')
  const [cpuLimit, setCpuLimit] = useState('2')
  const [pidsLimit, setPidsLimit] = useState('256')
  const [autoBuild, setAutoBuild] = useState(true)

  const load = useCallback(async () => {
    try {
      const data = await fetchContainerStatus()
      setStatus(data)
      setDefaultRuntime(data.default_runtime || 'inprocess')
      setEnginePref(data.settings.engine || 'auto')
      setDefaultImage(data.settings.default_image || '')
      setNetworkMode(data.settings.network_mode || 'isolated')
      setMemoryLimit(data.settings.memory_limit || '2g')
      setCpuLimit(String(data.settings.cpu_limit ?? 2))
      setPidsLimit(String(data.settings.pids_limit ?? 256))
      setAutoBuild(data.settings.auto_build_sandbox)
      setError('')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load container status')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const handleSave = async () => {
    setSaving(true); setError(''); setMessage('')
    try {
      await saveContainerSettings({
        default_runtime: defaultRuntime,
        engine: enginePref,
        default_image: defaultImage.trim(),
        network_mode: networkMode,
        memory_limit: memoryLimit.trim() || '2g',
        cpu_limit: Math.max(0.25, Number(cpuLimit) || 2),
        pids_limit: Math.max(16, Number(pidsLimit) || 256),
        auto_build_sandbox: autoBuild,
      })
      setMessage('Container settings saved.')
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save container settings')
    } finally {
      setSaving(false)
    }
  }

  const handleBuild = async () => {
    setBuilding(true); setError(''); setMessage('')
    try {
      const res = await buildContainerImage({ force: true })
      setMessage(`Built ${res.image} in ${res.duration_s}s.`)
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Image build failed')
    } finally {
      setBuilding(false)
    }
  }

  const handlePrune = async () => {
    setPruning(true); setError(''); setMessage('')
    try {
      const res = await pruneContainerImages()
      setMessage(res.removed.length ? `Removed ${res.removed.length} unused image(s).` : 'No unused agent-knots images to prune.')
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Prune failed')
    } finally {
      setPruning(false)
    }
  }

  const handleCleanupOrphans = async () => {
    setCleaningOrphans(true); setError(''); setMessage('')
    try {
      const res = await cleanupOrphanedContainers()
      setMessage(res.removed.length ? `Removed ${res.removed.length} orphaned container(s).` : 'No orphaned containers found.')
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Cleanup failed')
    } finally {
      setCleaningOrphans(false)
    }
  }

  if (loading) {
    return <Card style={{ display: 'flex', justifyContent: 'center', padding: 36 }}><Spinner /></Card>
  }

  const eng = status?.engine
  const presets = status?.presets ?? []
  const presetIds = new Set(presets.map(p => p.id))
  const selectPresetValue = presetIds.has(defaultImage) ? defaultImage : '__custom__'

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
          <div>
            <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--ink)' }}>Container engine</div>
            <div style={{ fontSize: 12.5, color: 'var(--mut)', marginTop: 2 }}>
              Confines agent shell commands, custom tools, and Agent Thread terminals inside a per-session Docker or Podman container while API keys and state stay on the host.
            </div>
          </div>
          {eng?.available ? (
            <Badge tone="ok">● {eng.engine} {eng.version}</Badge>
          ) : (
            <Badge tone="warn">Not detected</Badge>
          )}
        </div>

        {!eng?.available && (
          <div style={{ fontSize: 12.5, color: 'var(--warn-ink)', background: 'var(--warn-soft)', padding: '9px 12px', borderRadius: 'var(--r-sm)' }}>
            {eng?.error || 'Install and start Docker or Podman to use the container runtime.'}
          </div>
        )}

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
          <Field label="Default runtime" hint="Workspaces can override this individually.">
            <select
              aria-label="Default runtime"
              value={defaultRuntime}
              onChange={e => setDefaultRuntime(e.target.value)}
              style={inputStyle}
            >
              <option value="inprocess">In-process (host shell)</option>
              <option value="container" disabled={!eng?.available}>
                Container ({eng?.available ? eng.engine : 'Docker/Podman required'})
              </option>
            </select>
          </Field>
          <Field label="Preferred engine">
            <select
              aria-label="Preferred engine"
              value={enginePref}
              onChange={e => setEnginePref(e.target.value)}
              style={inputStyle}
            >
              <option value="auto">Auto-detect (Docker, then Podman)</option>
              <option value="docker">Docker</option>
              <option value="podman">Podman</option>
            </select>
          </Field>
        </div>

        <Field
          label="Default sandbox image"
          hint={`Built-in sandbox tag: ${status?.sandbox_image_tag ?? 'agent-knots-sandbox'} (rebuilds automatically when updated). Workspaces with .agent-knots/Dockerfile build their own image automatically.`}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <select
              aria-label="Default image preset"
              value={selectPresetValue}
              onChange={e => {
                const v = e.target.value
                if (v !== '__custom__') setDefaultImage(v)
              }}
              style={inputStyle}
            >
              {presets.map(p => (
                <option key={p.id || 'default'} value={p.id}>{p.label}</option>
              ))}
              <option value="__custom__">Custom image tag…</option>
            </select>
            {selectPresetValue === '__custom__' && (
              <input
                aria-label="Custom default image"
                value={defaultImage}
                onChange={e => setDefaultImage(e.target.value)}
                placeholder="e.g. my-org/dev-image:latest"
                style={{ ...inputStyle, fontFamily: 'var(--font-mono)', fontSize: 12.5 }}
              />
            )}
          </div>
        </Field>

        <Field label="Default network policy">
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {NETWORK_OPTIONS.map(opt => {
              const active = networkMode === opt.value
              return (
                <label
                  key={opt.value}
                  style={{
                    display: 'flex', gap: 10, alignItems: 'flex-start', padding: '8px 10px',
                    borderRadius: 'var(--r-sm)', cursor: 'pointer',
                    background: active ? 'var(--acc-soft)' : 'var(--card2)',
                    border: `var(--bw) solid ${active ? 'var(--acc)' : 'var(--line)'}`,
                  }}
                >
                  <input
                    type="radio"
                    name="container-network-mode"
                    checked={active}
                    onChange={() => setNetworkMode(opt.value)}
                    style={{ marginTop: 3, accentColor: 'var(--acc)' }}
                  />
                  <span>
                    <strong style={{ display: 'block', fontSize: 13, color: 'var(--ink)' }}>{opt.label}</strong>
                    <span style={{ display: 'block', fontSize: 11.5, color: 'var(--mut)' }}>{opt.desc}</span>
                  </span>
                </label>
              )
            })}
          </div>
        </Field>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 10 }}>
          <Field label="Memory cap" hint="e.g. 2g, 4g, 512m">
            <input aria-label="Memory cap" value={memoryLimit} onChange={e => setMemoryLimit(e.target.value)} style={{ ...inputStyle, fontFamily: 'var(--font-mono)' }} />
          </Field>
          <Field label="CPU cores" hint="e.g. 2, 4">
            <input aria-label="CPU cores" type="number" step="0.5" min="0.5" max="64" value={cpuLimit} onChange={e => setCpuLimit(e.target.value)} style={{ ...inputStyle, fontFamily: 'var(--font-mono)' }} />
          </Field>
          <Field label="Max processes" hint="PIDs limit">
            <input aria-label="Max processes" type="number" min="16" max="8192" value={pidsLimit} onChange={e => setPidsLimit(e.target.value)} style={{ ...inputStyle, fontFamily: 'var(--font-mono)' }} />
          </Field>
        </div>

        <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, color: 'var(--ink2)', cursor: 'pointer' }}>
          <input type="checkbox" checked={autoBuild} onChange={e => setAutoBuild(e.target.checked)} style={{ accentColor: 'var(--acc)' }} />
          <span>Automatically build the default sandbox image on first container session</span>
        </label>

        {error && <div role="alert" style={{ fontSize: 12.5, color: 'var(--err)' }}>{error}</div>}
        {message && <div role="status" style={{ fontSize: 12.5, color: 'var(--ok)' }}>{message}</div>}

        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <button type="button" className="btn-primary btn-small" onClick={handleSave} disabled={saving}>
            {saving ? 'Saving…' : 'Save container settings'}
          </button>
          <button type="button" className="btn-secondary btn-small" onClick={handleBuild} disabled={building || !eng?.available}>
            {building ? 'Building sandbox…' : 'Rebuild default sandbox image'}
          </button>
          <button type="button" className="btn-ghost btn-small" onClick={handlePrune} disabled={pruning || !eng?.available}>
            {pruning ? 'Pruning…' : 'Prune unused images'}
          </button>
          <button type="button" className="btn-ghost btn-small" onClick={handleCleanupOrphans} disabled={cleaningOrphans || !eng?.available}>
            {cleaningOrphans ? 'Cleaning…' : `Clean up orphans${status?.orphaned_containers?.length ? ` (${status.orphaned_containers.length})` : ''}`}
          </button>
        </div>
      </Card>

      {(status?.active_containers?.length || status?.orphaned_containers?.length) ? (
        <Card style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--ink)' }}>Managed containers</div>
            <span style={{ fontSize: 12, color: 'var(--mut)', fontFamily: 'var(--font-mono)' }}>
              {status.active_containers.length} session · {status.orphaned_containers.length} orphaned
            </span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {status.active_containers.map(ct => (
              <div key={ct.session_id} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '7px 10px', borderRadius: 'var(--r-sm)', background: 'var(--card2)', fontSize: 12.5 }}>
                <Badge tone="ok">{ct.container_id ? 'running' : 'suspended'}</Badge>
                <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--ink)' }}>{ct.session_name}</span>
                <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--mut)', fontSize: 11.5, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{ct.image}</span>
                <span style={{ color: 'var(--mut)', fontSize: 11.5 }}>{ct.network_mode}</span>
              </div>
            ))}
            {status.orphaned_containers.map(ct => (
              <div key={ct.id || ct.name} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '7px 10px', borderRadius: 'var(--r-sm)', background: 'var(--warn-soft)', fontSize: 12.5 }}>
                <Badge tone="warn">orphan</Badge>
                <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--ink)' }}>{ct.name || ct.id}</span>
                <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--mut)', fontSize: 11.5, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{ct.image}</span>
                <span style={{ color: 'var(--mut)', fontSize: 11.5 }}>{ct.status}</span>
              </div>
            ))}
          </div>
        </Card>
      ) : null}

      <Card style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
          <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--ink)' }}>Cached sandbox images</div>
          <span style={{ fontSize: 12, color: 'var(--mut)', fontFamily: 'var(--font-mono)' }}>
            {status?.images.length ?? 0} cached · {status?.active_containers.length ?? 0} running
          </span>
        </div>
        {!status?.images.length ? (
          <div style={{ fontSize: 12.5, color: 'var(--mut)' }}>
            No cached <code style={{ fontFamily: 'var(--font-mono)' }}>agent-knots-*</code> images yet. Click <strong>Rebuild default sandbox image</strong> above or start a container session to build on demand.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {status.images.map(img => (
              <div key={`${img.name}-${img.id}`} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '7px 10px', borderRadius: 'var(--r-sm)', background: 'var(--card2)', fontSize: 12.5 }}>
                <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--ink)', flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{img.name}</span>
                <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--mut)', fontSize: 11.5 }}>{img.size}</span>
                <span style={{ color: 'var(--mut)', fontSize: 11.5 }}>{img.created}</span>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  )
}
