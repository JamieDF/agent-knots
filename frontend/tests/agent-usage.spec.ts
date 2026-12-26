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

for (const running of [false, true]) {
  test(`agent page renders empty request usage while ${running ? 'running' : 'idle'}`, async ({ page }) => {
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    await authPage(page)
    await page.route('**/api/agent/usage-test', async route => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'usage-test',
          name: 'Usage test',
          mode: 'assistant',
          task_id: null,
          project_id: null,
          tokens_used: 0,
          cost_usd: 0,
          stop_reason: '',
          request_usage: {},
          running,
          error: '',
          model: 'fake/model',
          started_at: 1000,
          pending_question: null,
          branch: null,
          advisory: false,
          role: '',
          last_activity: '',
          parent_id: null,
          provider: 'primary',
        }),
      })
    })
    await page.route('**/api/agent/usage-test/events', async route => {
      await route.fulfill({ status: 200, contentType: 'text/event-stream', body: ': connected\n\n' })
    })
    await page.route('**/api/models/health', async route => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{"models":[]}' })
    })

    await page.goto(`${BASE}/agent/usage-test`)

    await expect(page.locator('.thread-head')).toBeVisible()
    await expect(page.locator('.thread-title').getByText('Usage test', { exact: true })).toBeVisible()
    await expect(page.getByText('No task', { exact: true })).toBeVisible()
    expect(errors).toEqual([])
  })
}
