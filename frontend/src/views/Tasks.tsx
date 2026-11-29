import { useNavigate, useSearchParams } from 'react-router-dom'
import DeskLayout from '../components/DeskLayout'
import Board from './tasks/Board'
import List from './tasks/List'

/** Tasks: the list (default, for finding things) or the board (for an
 * overview by stage). New tasks get their own page. */
function Tasks() {
  const [searchParams, setSearchParams] = useSearchParams()
  const view = searchParams.get('view') === 'board' ? 'board' : 'list'
  const navigate = useNavigate()

  const setView = (v: 'board' | 'list') => {
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.set('view', v)
      return next
    })
  }

  return (
    <DeskLayout scale={view === 'board' ? 'full' : 'normal'}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 16, flexWrap: 'wrap' }}>
        <h1 style={{ fontSize: 22, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)', marginRight: 'auto' }}>Tasks</h1>
        <div role="radiogroup" aria-label="View" style={{ display: 'flex', gap: 2, padding: 3, borderRadius: 'var(--r-sm)', background: 'var(--card2)' }}>
          {(['list', 'board'] as const).map(v => (
            <button
              key={v}
              role="radio"
              aria-checked={view === v}
              onClick={() => setView(v)}
              style={{
                minHeight: 34, padding: '0 14px', borderRadius: 'var(--r-xs)', fontSize: 12.5, fontWeight: 600,
                textTransform: 'capitalize',
                background: view === v ? 'var(--card)' : 'transparent',
                color: view === v ? 'var(--ink)' : 'var(--ink2)',
                boxShadow: view === v ? 'var(--shadow)' : undefined,
              }}
            >
              {v}
            </button>
          ))}
        </div>
        <button
          onClick={() => navigate('/tasks/new')}
          style={{ minHeight: 40, padding: '0 16px', borderRadius: 'var(--r-sm)', fontSize: 13, fontWeight: 600, background: 'var(--acc)', color: 'var(--acc-ink)' }}
        >
          + New task
        </button>
      </div>

      {view === 'board' ? <Board /> : <List />}
    </DeskLayout>
  )
}

export default Tasks
