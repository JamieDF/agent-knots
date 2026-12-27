import { useTheme } from '../theme/ThemeContext'

/** Lead agent avatar: the agent-knots knot logo in a rounded square. */
export function LeadMark({ size = 28, border }: { size?: number; border?: string }) {
  const { theme } = useTheme()
  return (
    <span
      aria-hidden="true"
      style={{
        width: size,
        height: size,
        flex: 'none',
        borderRadius: 'var(--r-sm)',
        background: 'var(--card2)',
        border: border ?? 'var(--bw) solid var(--line)',
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
      }}
    >
      <img
        src={theme === 'dark' ? '/logoDark.svg' : '/logo.svg'}
        alt=""
        style={{ width: Math.round(size * 0.72), height: 'auto', display: 'block' }}
      />
    </span>
  )
}
