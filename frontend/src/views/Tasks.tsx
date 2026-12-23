import { useNavigate, useSearchParams } from 'react-router-dom'
import DeskLayout from '../components/DeskLayout'
import { Seg } from '../components/primitives'
import { useTaskList } from '../lib/useTaskList'
import Board from './tasks/Board'
import List from './tasks/List'

const FINISHED = new Set(['done', 'abandoned'])

/** Tasks: the list (default, for finding things) or the board (for an
 * overview by stage). New tasks get their own page. */
function Tasks() {
  const [searchParams, setSearchParams] = useSearchParams()
  const view = searchParams.get('view') === 'board' ? 'board' : 'list'
  const navigate = useNavigate()
  const { tasks, loading } = useTaskList()

  const setView = (v: 'board' | 'list') => {
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.set('view', v)
      return next
    })
  }

  const active = tasks.filter(t => !FINISHED.has(t.status)).length
  const waiting = tasks.filter(t => t.waiting_on_you).length

  return (
    <DeskLayout scale="full" fill={view === 'board'}>
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <h1 className="page-title">Tasks</h1>
          <div className="page-sub">
            {loading ? ' ' : `${tasks.length} task${tasks.length === 1 ? '' : 's'} · ${active} active · ${waiting} waiting on you`}
          </div>
        </div>
        <Seg label="View" value={view} onChange={setView} options={[{ value: 'board', label: 'Board' }, { value: 'list', label: 'List' }]} />
        <button className="btn-primary" onClick={() => navigate('/tasks/new')}>＋ New task</button>
      </div>

      {view === 'board' ? <Board /> : <List />}
    </DeskLayout>
  )
}

export default Tasks
