import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import DeskLayout from '../../components/DeskLayout'
import { Card, Field, inputStyle } from '../../components/primitives'
import { createKnowledgeBase, uploadKbFile, type KbAdditions, type KbAttachment } from '../../lib/api'
import { AttachmentsEditor, KIND_LABEL, SourceForm, UploadBox, hint, select, sourceText, useTargets, type SourceDraft } from './shared'

const sectionTitle: React.CSSProperties = { fontWeight: 600, fontSize: 15, color: 'var(--ink)', fontFamily: 'var(--font-head)', marginBottom: 4 }

/** New knowledge base: name it, add sources, choose where it applies.
 * Indexing starts on save. */
export function NewKb() {
  const navigate = useNavigate()
  const targets = useTargets()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [additions, setAdditions] = useState<KbAdditions>('hold')
  const [sources, setSources] = useState<SourceDraft[]>([])
  const [files, setFiles] = useState<File[]>([])
  const [attachments, setAttachments] = useState<KbAttachment[]>([])
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')

  const save = async () => {
    setError(''); setBusy('Creating…')
    try {
      const kb = await createKnowledgeBase({ name, description, agent_additions: additions, sources, attachments })
      for (const [i, f] of files.entries()) {
        setBusy(`Uploading ${i + 1} of ${files.length}…`)
        await uploadKbFile(kb.id, f)
      }
      navigate(`/knowledge/${encodeURIComponent(kb.id)}`)
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not create it'); setBusy('') }
  }

  return (
    <DeskLayout scale="wide">
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={hint}><Link to="/knowledge">Knowledge</Link> ›</div>
          <h1 className="page-title">New knowledge base</h1>
        </div>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 14, maxWidth: 860 }}>
        <Card>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <Field label="Name"><input value={name} onChange={e => setName(e.target.value)} placeholder="Team runbooks" style={{ ...inputStyle, minHeight: 40 }} /></Field>
            <Field label="Description" hint="Agents see this in list_kb, so say what's in it and when it helps.">
              <input value={description} onChange={e => setDescription(e.target.value)} placeholder="How we deploy, roll back and handle incidents" style={{ ...inputStyle, minHeight: 40 }} />
            </Field>
          </div>
        </Card>
        <Card>
          <div style={sectionTitle}>Sources</div>
          <div style={{ ...hint, marginBottom: 10 }}>Where the documents come from. Folders, repos and web pages are checked for changes on a schedule.</div>
          {sources.map((s, i) => (
            <div key={i} style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '6px 0', borderTop: 'var(--bw) solid var(--line)' }}>
              <span style={{ ...hint, width: 90, flex: 'none' }}>{KIND_LABEL[s.kind]}</span>
              <span style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere', fontSize: 13.5 }}>{sourceText(s, targets)}</span>
              <button className="btn-ghost btn-small" onClick={() => setSources(sources.filter((_, j) => j !== i))}>Remove</button>
            </div>
          ))}
          {files.map((f, i) => (
            <div key={`f${i}`} style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '6px 0', borderTop: 'var(--bw) solid var(--line)' }}>
              <span style={{ ...hint, width: 90, flex: 'none' }}>Upload</span>
              <span style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere', fontSize: 13.5 }}>{f.name}</span>
              <button className="btn-ghost btn-small" onClick={() => setFiles(files.filter((_, j) => j !== i))}>Remove</button>
            </div>
          ))}
          <div style={{ borderTop: 'var(--bw) solid var(--line)', paddingTop: 12, marginTop: 4, display: 'flex', flexDirection: 'column', gap: 12 }}>
            <SourceForm targets={targets} onAdd={s => setSources([...sources, s])} />
            <UploadBox onFiles={fs => setFiles([...files, ...fs])} />
          </div>
        </Card>
        <Card>
          <div style={sectionTitle}>Where it applies</div>
          <div style={{ ...hint, marginBottom: 10 }}>Agents only see a knowledge base where it's attached.</div>
          <AttachmentsEditor value={attachments} onChange={setAttachments} targets={targets} />
        </Card>
        <Card>
          <div style={sectionTitle}>Agent notes</div>
          <div style={{ ...hint, marginBottom: 10 }}>
            Agents can add reference notes with add_to_kb. They never change your documents.
          </div>
          <select aria-label="Agent additions" style={select} value={additions} onChange={e => setAdditions(e.target.value as KbAdditions)}>
            <option value="hold">Hold for my approval</option>
            <option value="use">Use straight away</option>
            <option value="off">Off</option>
          </select>
        </Card>
        {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13 }}>{error}</div>}
        <div style={{ display: 'flex', gap: 8 }}>
          <button className="btn-primary" disabled={!name.trim() || !!busy} onClick={save}>{busy || 'Create and index'}</button>
          <Link to="/knowledge" className="btn-ghost" style={{ textDecoration: 'none' }}>Cancel</Link>
        </div>
      </div>
    </DeskLayout>
  )
}
