import { test, expect } from '@playwright/test'
import { mkdtempSync, rmSync } from 'fs'
import { homedir, tmpdir } from 'os'
import { join } from 'path'
import { readFileSync } from 'fs'

const BASE = 'http://127.0.0.1:8090'

async function authPage(page: any) {
  const token = readFileSync(join(homedir(), '.agent-knots', 'cockpit.token'), 'utf-8').trim()
  await page.context().addCookies([{
    name: 'agent-knots-session',
    value: token,
    domain: '127.0.0.1',
    path: '/',
    httpOnly: true,
    sameSite: 'Strict',
  }])
}

test.describe('workflow stage gates & auto-pickup UI', () => {
  test.beforeEach(async ({ page }) => {
    await authPage(page)
  })

  test('stage gate blocks move with GateFailureDialog and Force move anyway overrides with audit note', async ({ page }) => {
    const repo = mkdtempSync(join(tmpdir(), 'ak-gate-pw-'))
    const wsId = 'gate-pw-ws'
    let wfId = ''
    let taskId = ''

    try {
      await page.request.post(`${BASE}/api/workspaces`, {
        data: { id: wsId, name: 'Gate PW WS', repository: repo, auto_assign: false, max_concurrent: 2 },
      })
      const wfRes = await page.request.post(`${BASE}/api/workflows`, {
        data: { name: 'Gate PW Flow' },
      })
      const wf = await wfRes.json()
      wfId = wf.id

      // Configure a failing test command gate on Review via the Workflows UI.
      await page.goto(`${BASE}/workflows/${wfId}`)
      await page.getByRole('tab', { name: /^Review/ }).click()
      await page.getByLabel('Test command to enter Review').fill('echo GATE_CHECK_BOOM && exit 1')
      await page.getByRole('checkbox', { name: 'Gate PW WS' }).check()
      await page.locator('button:text-is("Save")').click()
      await expect(page.locator('text=✓ Saved')).toBeVisible({ timeout: 5000 })

      // Create an in_progress task in that workspace.
      const taskRes = await page.request.post(`${BASE}/api/tasks`, {
        data: { title: 'Gated PW task', project: wsId, status: 'in_progress' },
      })
      const task = await taskRes.json()
      taskId = task.id

      // Attempt to move it to Review from Task Detail -> GateFailureDialog must appear.
      await page.goto(`${BASE}/tasks/${taskId}`)
      await page.locator('button:has-text("Move to")').click()
      await page.locator('button:has-text("Review")').last().click()

      const dialog = page.getByRole('dialog')
      await expect(dialog).toBeVisible({ timeout: 10000 })
      await expect(dialog.getByText('Blocked by Review stage gate')).toBeVisible()
      await expect(dialog.getByText('GATE_CHECK_BOOM', { exact: true })).toBeVisible()

      // Force move anyway -> succeeds and logs [gate override] in Activity.
      await dialog.getByRole('button', { name: 'Force move anyway' }).click()
      await expect(dialog).toBeHidden({ timeout: 10000 })

      const updated = await (await page.request.get(`${BASE}/api/tasks/${taskId}`)).json()
      expect(updated.status).toBe('review')
      expect(updated.progress.some((p: any) => String(p.entry).includes('[gate override]'))).toBe(true)
    } finally {
      if (taskId) await page.request.delete(`${BASE}/api/tasks/${taskId}`).catch(() => {})
      if (wfId) await page.request.delete(`${BASE}/api/workflows/${wfId}`).catch(() => {})
      await page.request.delete(`${BASE}/api/workspaces/${wsId}`).catch(() => {})
      rmSync(repo, { recursive: true, force: true })
    }
  })

  test('Good to go task toggle, Board badge, and workspace capacity controls persist', async ({ page }) => {
    const wsId = 'auto-pw-ws'
    let taskId = ''

    try {
      await page.request.post(`${BASE}/api/workspaces`, {
        data: { id: wsId, name: 'Auto PW WS', auto_assign: false, max_concurrent: 2 },
      })
      const taskRes = await page.request.post(`${BASE}/api/tasks`, {
        data: { title: 'Ready queue PW task', project: wsId, status: 'open', auto_dispatch: false },
      })
      taskId = (await taskRes.json()).id

      // Toggle Good to go in Task Detail.
      await page.goto(`${BASE}/tasks/${taskId}`)
      const toggleBtn = page.getByRole('button', { name: 'Manual start' })
      await expect(toggleBtn).toBeVisible({ timeout: 5000 })
      await toggleBtn.click()
      await expect(page.getByRole('button', { name: '⚡ Good to go' })).toBeVisible({ timeout: 5000 })

      // Verify green Good to go badge appears on the Kanban Board.
      await page.goto(`${BASE}/tasks?view=board&ws=${wsId}`)
      await expect(page.locator('text=Ready queue PW task')).toBeVisible({ timeout: 5000 })
      await expect(page.locator('text=⚡ Good to go')).toBeVisible({ timeout: 5000 })

      // Update Max concurrent agents inline on Workflows editor (keeping auto-pickup off so no agent spawns).
      await page.goto(`${BASE}/workflows/code-change`)
      const capInput = page.getByLabel('Max concurrent agents for Auto PW WS')
      await expect(capInput).toBeVisible({ timeout: 5000 })
      await capInput.fill('4')
      await page.waitForTimeout(400)

      const ws = await (await page.request.get(`${BASE}/api/workspaces/${wsId}`)).json()
      expect(ws.max_concurrent).toBe(4)

      // Verify Workspace settings dialog reflects the updated capacity and Auto-pick checkbox.
      await page.goto(`${BASE}/settings/workspaces`)
      await page.getByText('Auto PW WS').locator('..').locator('..').getByRole('button', { name: 'Settings' }).click()
      const dialog = page.getByRole('dialog')
      await expect(dialog.getByLabel('Auto-pick ready tasks')).toBeVisible()
      await expect(dialog.getByLabel('Max concurrent agents')).toHaveValue('4')
      await dialog.getByRole('button', { name: 'Cancel' }).click()
    } finally {
      if (taskId) await page.request.delete(`${BASE}/api/tasks/${taskId}`).catch(() => {})
      await page.request.delete(`${BASE}/api/workspaces/${wsId}`).catch(() => {})
    }
  })
})
