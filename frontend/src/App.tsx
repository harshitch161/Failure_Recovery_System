import { NavLink, Route, Routes } from 'react-router-dom'
import { ApiKeyControl } from './components/ApiKeyControl'
import { HealthIndicator } from './components/HealthIndicator'
import { EmptyState } from './components/ui'
import { DashboardPage } from './pages/DashboardPage'
import { JobDetailPage } from './pages/JobDetailPage'
import { JobsPage } from './pages/JobsPage'
import { SubmitJobPage } from './pages/SubmitJobPage'

export default function App() {
  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark" aria-hidden>R</span>
          RescueAI
        </div>
        <nav className="nav">
          <NavLink to="/" end>Overview</NavLink>
          <NavLink to="/jobs">Jobs</NavLink>
          <NavLink to="/submit">Submit</NavLink>
        </nav>
        <div className="topbar-right">
          <HealthIndicator />
          <ApiKeyControl />
        </div>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/jobs" element={<JobsPage />} />
          <Route path="/jobs/:jobId" element={<JobDetailPage />} />
          <Route path="/submit" element={<SubmitJobPage />} />
          <Route path="*" element={<div className="page"><EmptyState title="Page not found" /></div>} />
        </Routes>
      </main>
    </div>
  )
}
