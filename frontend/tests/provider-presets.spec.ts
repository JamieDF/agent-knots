import { test, expect } from '@playwright/test'
import { findProviderPreset } from '../src/lib/providerPresets'

test('matches known presets by URL origin', () => {
  expect(findProviderPreset('https://api.deepseek.com/v1')).toBe('deepseek')
  expect(findProviderPreset('https://api.deepseek.com/v1/')).toBe('deepseek')
  expect(findProviderPreset('http://localhost:11434/v1')).toBe('ollama')
  expect(findProviderPreset('https://api.mistral.ai/v1')).toBe('mistral')
  expect(findProviderPreset('https://api.mistral.ai/openai/v1')).toBe('mistral')
})

test('does not use provider-name substrings or match lookalike hosts', () => {
  expect(findProviderPreset('https://api.deepseek.com.evil.example/v1')).toBeUndefined()
  expect(findProviderPreset('https://provider.example.com/v1')).toBeUndefined()
})

test('leaves empty and malformed URLs unmatched', () => {
  expect(findProviderPreset('')).toBeUndefined()
  expect(findProviderPreset('not a URL')).toBeUndefined()
})
