/** Which model provider runs something: the default provider in green,
 * any other in the accent colour, as in the design lab. */
export function ProviderChip({ name, model, isDefault }: { name: string; model?: string; isDefault: boolean }) {
  return (
    <span title={model ? `${name} · ${model}` : name}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 5, maxWidth: '100%', minWidth: 0,
        fontSize: 12, fontWeight: 600, padding: '3px 9px', borderRadius: 'var(--r-sm)', whiteSpace: 'nowrap',
        background: isDefault ? 'var(--ok-soft)' : 'var(--acc-soft)', color: isDefault ? 'var(--ok)' : 'var(--acc)',
      }}>
      <span aria-hidden="true">◆</span>
      <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{name}{model ? ` · ${model}` : ''}</span>
    </span>
  )
}
