import { test, expect } from '@playwright/test'
import {
  DEFAULT_PROVIDER_PRESET,
  PROVIDER_CATALOG,
  findProviderPreset,
  isLocalBaseUrl,
} from '../src/lib/providerPresets'

test('cloud providers appear in the exact requested order with Custom endpoint default', () => {
  const cloudIds = PROVIDER_CATALOG.filter(p => p.group === 'cloud').map(p => p.id)
  expect(cloudIds).toEqual([
    'openrouter',
    'openai',
    'anthropic',
    'gemini',
    'mistral',
    'deepseek',
    'minimax',
  ])
  expect(DEFAULT_PROVIDER_PRESET).toBe('custom')
})

test('matches known presets by URL origin', () => {
  expect(findProviderPreset('https://openrouter.ai/api/v1')).toBe('openrouter')
  expect(findProviderPreset('https://api.openai.com/v1')).toBe('openai')
  expect(findProviderPreset('https://api.anthropic.com/v1')).toBe('anthropic')
  expect(findProviderPreset('https://generativelanguage.googleapis.com/v1beta/openai')).toBe('gemini')
  expect(findProviderPreset('https://api.deepseek.com/v1')).toBe('deepseek')
  expect(findProviderPreset('https://api.deepseek.com/v1/')).toBe('deepseek')
  expect(findProviderPreset('http://localhost:11434/v1')).toBe('ollama')
  expect(findProviderPreset('http://localhost:1234/v1')).toBe('lmstudio')
  expect(findProviderPreset('https://api.mistral.ai/v1')).toBe('mistral')
  expect(findProviderPreset('https://api.mistral.ai/openai/v1')).toBe('mistral')
})

test('detects local loopback URLs', () => {
  expect(isLocalBaseUrl('http://localhost:11434/v1')).toBe(true)
  expect(isLocalBaseUrl('http://127.0.0.1:8000/v1')).toBe(true)
  expect(isLocalBaseUrl('https://api.deepseek.com/v1')).toBe(false)
  expect(isLocalBaseUrl('')).toBe(false)
})

test('does not use provider-name substrings or match lookalike hosts', () => {
  expect(findProviderPreset('https://api.deepseek.com.evil.example/v1')).toBeUndefined()
  expect(findProviderPreset('https://provider.example.com/v1')).toBeUndefined()
})

test('leaves empty and malformed URLs unmatched', () => {
  expect(findProviderPreset('')).toBeUndefined()
  expect(findProviderPreset('not a URL')).toBeUndefined()
})
