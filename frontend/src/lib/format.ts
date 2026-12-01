/** Shared display-formatting helpers.
 *
 * timeAgo() was independently reimplemented in TaskDetail.tsx (as
 * `rel`), NotificationBell.tsx, and Settings.tsx — found in a
 * full-codebase review. priorityColors.ts/statusColors.ts already went
 * through this exact consolidation; this is the one that got missed.
 */

/** Relative time like "3m ago" / "2h ago" / "5d ago", from a Unix
 * timestamp in seconds (matches the backend's time.time() convention).
 * Pass emptyLabel to return it for a falsy timestamp (0/undefined)
 * instead of computing "just now" for it — useful for "hasn't happened
 * yet" fields. */
export function timeAgo(ts: number, emptyLabel?: string): string {
  if (!ts && emptyLabel !== undefined) return emptyLabel
  const s = Date.now() / 1000 - ts
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

/** A filesystem path short enough to read: the home directory becomes
 * "~", and anything deeper than three segments keeps its first segment
 * and last one ("~/…/agent-knots"). Show the full path as a tooltip
 * (title) wherever this is used. Raw absolute paths used to overflow
 * their cards on the Agents screen and in Settings. */
export function shortPath(path: string): string {
  if (!path) return path
  const p = path.replace(/^\/(home|Users)\/[^/]+(?=\/|$)/, '~').replace(/^\/root(?=\/|$)/, '~')
  const absolute = p.startsWith('/')
  const segs = p.split('/').filter(Boolean)
  if (segs.length <= 3) return p
  return `${absolute ? '/' : ''}${segs[0]}/…/${segs[segs.length - 1]}`
}

/** Who made a task, in words. created_by is "user", "lead", or
 * "agent:<name>". */
export function createdByLabel(createdBy: string): string {
  if (!createdBy || createdBy === 'user') return 'you'
  if (createdBy === 'lead') return 'the lead'
  return createdBy.replace(/^agent:/, '')
}

/** The short form of a task ID: its 4-character random part, so
 * T-2026-12-01-100434-cee4-recipes reads as "cee4". IDs that don't
 * follow that shape fall back to their last 4 characters. */
export function shortTaskId(id: string): string {
  const m = /^T-\d{4}-\d{2}-\d{2}-\d{6}-([0-9a-z]+)/i.exec(id)
  return m ? m[1] : id.slice(-4)
}
