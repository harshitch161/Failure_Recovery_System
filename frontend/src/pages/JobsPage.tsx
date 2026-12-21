import { useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api } from '../api/client'
import { JOB_STATUSES, JOB_TYPES } from '../api/types'
import { JobTable } from '../components/JobTable'
import { EmptyState, ErrorNotice, Spinner } from '../components/ui'
import { humanize } from '../format'
import { useApi } from '../hooks/useApi'

const PAGE_SIZE = 20
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

export function JobsPage() {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const status = params.get('status') ?? ''
  const jobType = params.get('job_type') ?? ''
  const offset = Number(params.get('offset') ?? 0) || 0
  const [search, setSearch] = useState('')
  const [searchError, setSearchError] = useState<string | null>(null)

  const jobs = useApi(
    (signal) => api.listJobs({ status, job_type: jobType, limit: PAGE_SIZE, offset }, signal),
    [status, jobType, offset],
    5000,
  )

  const update = (changes: Record<string, string>) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(changes)) {
      if (v) next.set(k, v)
      else next.delete(k)
    }
    if (!('offset' in changes)) next.delete('offset') // a new filter starts at page 1
    setParams(next)
  }

  const onSearch = (event: React.FormEvent) => {
    event.preventDefault()
    const id = search.trim()
    if (!UUID_RE.test(id)) {
      setSearchError('Enter a full job ID (UUID).')
      return
    }
    setSearchError(null)
    navigate(`/jobs/${id}`)
  }

  const total = jobs.data?.total ?? 0
  const page = Math.floor(offset / PAGE_SIZE) + 1
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE))

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1>Jobs</h1>
          <p className="muted">Newest first. Refreshes every 5 s.</p>
        </div>
        <Link to="/submit" className="btn btn-primary">Submit job</Link>
      </div>

      <div className="toolbar">
        <label>
          <span>Status</span>
          <select aria-label="Status filter" value={status} onChange={(e) => update({ status: e.target.value })}>
            <option value="">All statuses</option>
            {JOB_STATUSES.map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
          </select>
        </label>
        <label>
          <span>Type</span>
          <select aria-label="Type filter" value={jobType} onChange={(e) => update({ job_type: e.target.value })}>
            <option value="">All types</option>
            {JOB_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
        </label>
        {(status || jobType) && (
          <button className="btn btn-ghost btn-small" onClick={() => setParams(new URLSearchParams())}>Clear filters</button>
        )}
        <form className="search" onSubmit={onSearch}>
          <input aria-label="Find job by ID" placeholder="Find job by ID…" value={search} onChange={(e) => setSearch(e.target.value)} />
          <button className="btn btn-small" type="submit">Go</button>
        </form>
      </div>
      {searchError && <p className="text-bad small" role="alert">{searchError}</p>}

      {jobs.error != null && <ErrorNotice error={jobs.error} onRetry={jobs.reload} />}
      {!jobs.data && !jobs.error && <Spinner />}
      {jobs.data && jobs.data.items.length === 0 && (
        <EmptyState title={status || jobType ? 'No jobs match these filters' : 'No jobs yet'}>
          {status || jobType ? 'Try clearing the filters.' : <Link to="/submit">Submit a demo job.</Link>}
        </EmptyState>
      )}
      {jobs.data && jobs.data.items.length > 0 && (
        <>
          <JobTable jobs={jobs.data.items} />
          <div className="pagination">
            <span className="muted">{total} job{total === 1 ? '' : 's'} · page {page} of {pages}</span>
            <div className="row gap">
              <button className="btn btn-small" disabled={offset === 0}
                onClick={() => update({ offset: String(Math.max(0, offset - PAGE_SIZE)) })}>← Previous</button>
              <button className="btn btn-small" disabled={offset + PAGE_SIZE >= total}
                onClick={() => update({ offset: String(offset + PAGE_SIZE) })}>Next →</button>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
