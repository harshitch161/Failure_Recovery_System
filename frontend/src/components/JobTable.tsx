import { Link } from 'react-router-dom'
import type { JobSummary } from '../api/types'
import { formatDuration, relativeTime, shortId } from '../format'
import { StatusBadge } from './ui'

export function JobTable({ jobs }: { jobs: JobSummary[] }) {
  return (
    <div className="table-wrap">
      <table className="table">
        <thead>
          <tr>
            <th>Job</th>
            <th>Type</th>
            <th>Status</th>
            <th className="num">Attempts</th>
            <th>Created</th>
            <th className="num">Duration</th>
          </tr>
        </thead>
        <tbody>
          {jobs.map((job) => (
            <tr key={job.id}>
              <td><Link className="mono" to={`/jobs/${job.id}`}>{shortId(job.id)}</Link></td>
              <td><code>{job.job_type}</code></td>
              <td><StatusBadge status={job.status} /></td>
              <td className="num">{job.attempt_count}/{job.max_attempts}</td>
              <td title={job.created_at}>{relativeTime(job.created_at)}</td>
              <td className="num">{formatDuration(job.duration_ms)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
