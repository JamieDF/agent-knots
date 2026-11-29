import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { fetchAppearance, saveAppearance } from '../lib/api'
import {
  applyAppearance, cacheAppearance, cachedAppearance, resolveMode, type Appearance,
} from './appearance'

interface ThemeContextValue {
  /** The mode actually showing (system resolved). */
  theme: 'light' | 'dark'
  /** Flip between light and dark (an explicit choice, not system). */
  toggleTheme: () => void
  appearance: Appearance
  setAppearance: (change: Partial<Appearance>) => void
}

const ThemeContext = createContext<ThemeContextValue | null>(null)

const darkQuery = () => window.matchMedia?.('(prefers-color-scheme: dark)')

/** Appearance (theme, palette, font, light/dark, text size, width).
 * Saved in the server's settings so it follows you between devices,
 * cached locally so the first paint already looks right. */
export function ThemeProvider({ children }: { children: ReactNode }) {
  const [appearance, setLocal] = useState<Appearance>(cachedAppearance)
  const [prefersDark, setPrefersDark] = useState(() => darkQuery()?.matches ?? false)
  const theme = resolveMode(appearance.mode, prefersDark)

  useEffect(() => {
    const q = darkQuery()
    if (!q) return
    const on = (e: MediaQueryListEvent) => setPrefersDark(e.matches)
    q.addEventListener('change', on)
    return () => q.removeEventListener('change', on)
  }, [])

  // The server's copy wins once it arrives.
  useEffect(() => {
    fetchAppearance()
      .then(a => { setLocal(a); cacheAppearance(a) })
      .catch(() => { /* not logged in yet, or offline: keep the cache */ })
  }, [])

  useEffect(() => { applyAppearance(appearance, theme) }, [appearance, theme])

  const setAppearance = useCallback((change: Partial<Appearance>) => {
    setLocal(prev => {
      const next = { ...prev, ...change }
      cacheAppearance(next)
      return next
    })
    saveAppearance(change).catch(() => {})
  }, [])

  const toggleTheme = () => setAppearance({ mode: theme === 'dark' ? 'light' : 'dark' })

  return (
    <ThemeContext.Provider value={{ theme, toggleTheme, appearance, setAppearance }}>
      {children}
    </ThemeContext.Provider>
  )
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext)
  if (!ctx) throw new Error('useTheme must be used within a ThemeProvider')
  return ctx
}
