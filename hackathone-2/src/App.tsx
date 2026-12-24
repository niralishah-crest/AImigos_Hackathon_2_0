import { useEffect, useState } from 'react'
import { api } from './api/client'
import type { Overview } from './types/api'
import { TopBar } from './components/TopBar'
import { useHashRoute } from './lib/useHashRoute'
import { AskPage } from './pages/AskPage'
import { RunsPage } from './pages/RunsPage'
import { SourcesPage } from './pages/SourcesPage'
import './styles/app.css'

export default function App() {
  const route = useHashRoute()
  const [overview, setOverview] = useState<Overview | null>(null)

  useEffect(() => {
    api.overview().then(setOverview, () => setOverview(null))
  }, [])

  return (
    <div className="app">
      <TopBar route={route} overview={overview} />
      {/* Ask stays mounted so the conversation survives tab switches */}
      <div className="app__view" hidden={route !== 'ask'}>
        <AskPage overview={overview} />
      </div>
      {route === 'sources' && (
        <div className="app__view app__view--scroll">
          <SourcesPage />
        </div>
      )}
      {route === 'runs' && (
        <div className="app__view">
          <RunsPage />
        </div>
      )}
    </div>
  )
}
