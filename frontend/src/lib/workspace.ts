/** Workspace context — persisted to localStorage for the active workspace. */

const KEY = 'agent-knots-active-workspace'
export const WORKSPACES_CHANGED_EVENT = 'agent-knots:workspaces-changed'

export function notifyWorkspacesChanged(): void {
  window.dispatchEvent(new Event(WORKSPACES_CHANGED_EVENT))
}

export function getActiveWorkspace(): string {
  return localStorage.getItem(KEY) || ''
}

export function setActiveWorkspace(id: string): void {
  localStorage.setItem(KEY, id)
}
