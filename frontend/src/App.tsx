import { useEffect, useState } from 'react'
import { Outlet } from 'react-router-dom'
import Shell from './components/Shell'
import { ThemeProvider } from './theme/ThemeContext'
import { WorkspaceProvider } from './lib/workspaceContext'
import { fetchAgents, type AgentInfo } from './lib/api'
import './App.css'

function App() {
  const [agents, setAgents] = useState<AgentInfo[]>([])

  useEffect(() => {
    let mounted = true
    const poll = async () => {
      try {
        const data = await fetchAgents()
        if (mounted) setAgents(data.agents)
      } catch { /* ignore */ }
    }
    poll()
    const interval = setInterval(poll, 3000)
    return () => { mounted = false; clearInterval(interval) }
  }, [])

  return (
    <ThemeProvider>
      <WorkspaceProvider>
        <Shell agents={agents}>
          <Outlet />
        </Shell>
      </WorkspaceProvider>
    </ThemeProvider>
  )
}

export default App
