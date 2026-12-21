import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { JobsPage } from '../pages/JobsPage'
import { mockApi, summary } from './mockApi'

function renderPage(path = '/jobs') {
  return render(<MemoryRouter initialEntries={[path]}><JobsPage /></MemoryRouter>)
}

describe('JobsPage', () => {
  it('renders jobs from the API', async () => {
    mockApi({ 'GET /jobs': { body: { items: [summary(), summary({ id: '99999999-2222-3333-4444-555555555555', status: 'SUCCEEDED' })], total: 2, limit: 20, offset: 0 } } })
    renderPage()
    expect(await screen.findByText('11111111')).toBeInTheDocument()
    expect(screen.getByText('99999999')).toBeInTheDocument()
    expect(screen.getAllByTestId('status-badge').map((b) => b.textContent)).toEqual(['Dead letter', 'Succeeded'])
    expect(screen.getByText(/2 jobs · page 1 of 1/)).toBeInTheDocument()
  })

  it('sends the status filter to the API', async () => {
    const calls = mockApi({ 'GET /jobs': { body: { items: [summary()], total: 1, limit: 20, offset: 0 } } })
    renderPage()
    await screen.findByText('11111111')
    await userEvent.selectOptions(screen.getByLabelText('Status filter'), 'FAILED')
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get('status') === 'FAILED')).toBe(true))
  })

  it('paginates with offset', async () => {
    const calls = mockApi({ 'GET /jobs': (url) => ({ body: { items: [summary()], total: 45, limit: 20, offset: Number(url.searchParams.get('offset') ?? 0) } }) })
    renderPage()
    await screen.findByText(/page 1 of 3/)
    await userEvent.click(screen.getByRole('button', { name: /Next/ }))
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get('offset') === '20')).toBe(true))
    expect(await screen.findByText(/page 2 of 3/)).toBeInTheDocument()
  })

  it('shows an empty state for filters with no matches', async () => {
    mockApi({ 'GET /jobs': { body: { items: [], total: 0, limit: 20, offset: 0 } } })
    renderPage('/jobs?status=CANCELLED')
    expect(await screen.findByText('No jobs match these filters')).toBeInTheDocument()
  })

  it('shows API failures with the correlation id', async () => {
    mockApi({ 'GET /jobs': { status: 503, body: { error: { code: 'service_unavailable', message: 'The service is temporarily unavailable.', correlation_id: 'corr-9' } } } })
    renderPage()
    expect(await screen.findByRole('alert')).toHaveTextContent('Error 503')
    expect(screen.getByText('corr-9')).toBeInTheDocument()
  })

  it('validates the job-id search box', async () => {
    mockApi({ 'GET /jobs': { body: { items: [], total: 0, limit: 20, offset: 0 } } })
    renderPage()
    await userEvent.type(screen.getByLabelText('Find job by ID'), 'not-a-uuid')
    await userEvent.click(screen.getByRole('button', { name: 'Go' }))
    expect(await screen.findByText('Enter a full job ID (UUID).')).toBeInTheDocument()
  })
})
