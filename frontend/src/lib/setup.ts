const KEY = 'agent-knots-setup-wizard-skipped'

export function isSetupWizardSkipped(): boolean {
  return localStorage.getItem(KEY) === '1'
}

export function skipSetupWizard(): void {
  localStorage.setItem(KEY, '1')
}

export function resetSetupWizardSkip(): void {
  localStorage.removeItem(KEY)
}
