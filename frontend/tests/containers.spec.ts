import { test, expect } from '@playwright/test'
import { readFileSync } from 'fs'
import { homedir } from 'os'
import { join } from 'path'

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

test.describe('container runtime UI', () => {
  test.beforeEach(async ({ page }) => {
    await authPage(page)
  })

  test('Settings → Containers renders engine status, saves settings, and restores defaults', async ({ page }) => {
    const before = await (await page.request.get(`${BASE}/api/containers/status`)).json()
    try {
      await page.goto(`${BASE}/settings/containers`)
      await expect(page.getByRole('heading', { name: 'Containers' })).toBeVisible({ timeout: 5000 })
      await expect(page.getByText('Container engine')).toBeVisible()
      await expect(page.getByLabel('Default runtime')).toBeVisible()
      await expect(page.getByLabel('Memory cap')).toBeVisible()

      await page.getByLabel('Memory cap').fill('3g')
      await page.getByRole('button', { name: 'Save container settings' }).click()
      await expect(page.getByText('Container settings saved.')).toBeVisible({ timeout: 5000 })

      const after = await (await page.request.get(`${BASE}/api/containers/status`)).json()
      expect(after.settings.memory_limit).toBe('3g')
    } finally {
      await page.request.put(`${BASE}/api/containers/settings`, {
        data: {
          default_runtime: before.default_runtime,
          ...before.settings,
        },
      })
    }
  })

  test('Workspace dialog saves Container runtime, overrides, and shows Configure with Lead', async ({ page }) => {
    const wsId = 'ct-pw-ws'
    await page.request.post(`${BASE}/api/workspaces`, {
      data: { id: wsId, name: 'Container PW WS' },
    })
    try {
      await page.goto(`${BASE}/settings/workspaces`)
      await page.getByText('Container PW WS').locator('..').locator('..').getByRole('button', { name: 'Settings' }).click()

      const dialog = page.getByRole('dialog')
      await expect(dialog).toBeVisible({ timeout: 5000 })
      await dialog.getByLabel('Runtime').selectOption('container')
      await dialog.getByLabel('Container image').fill('node:22-bookworm')
      await dialog.getByLabel('Container network').selectOption('isolated')
      await dialog.getByLabel('Container memory').fill('4g')
      await expect(dialog.getByRole('button', { name: /Configure with Lead/ })).toBeVisible()

      await dialog.getByRole('button', { name: 'Save' }).click()
      await expect(dialog).toBeHidden({ timeout: 5000 })

      const ws = await (await page.request.get(`${BASE}/api/workspaces/${wsId}`)).json()
      expect(ws.runtime).toBe('container')
      expect(ws.container_image).toBe('node:22-bookworm')
      expect(ws.container_network).toBe('isolated')
      expect(ws.container_memory).toBe('4g')
    } finally {
      await page.request.delete(`${BASE}/api/workspaces/${wsId}`).catch(() => {})
    }
  })
})
