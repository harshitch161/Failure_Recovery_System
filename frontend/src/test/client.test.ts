import { describe, expect, it } from 'vitest'
import { ApiError, api, apiKeyStore } from '../api/client'
import { mockApi } from './mockApi'

describe('api client', () => {
  it('parses the error envelope into ApiError', async () => {
    mockApi({
      'POST /jobs/x/retry': { status: 409, body: { error: { code: 'invalid_state', message: 'Only FAILED jobs', correlation_id: 'c-1' } } },
    })
    const error = await api.retry('x', {}).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 409, code: 'invalid_state', message: 'Only FAILED jobs', correlationId: 'c-1' })
  })

  it('sends the stored API key and drops empty query params', async () => {
    const calls = mockApi({ 'GET /jobs': { body: { items: [], total: 0, limit: 20, offset: 0 } } })
    apiKeyStore.set('secret-key-1234567890')
    await api.listJobs({ status: 'FAILED', job_type: '', limit: 20, offset: 0 })
    expect(calls[0].url.search).toBe('?status=FAILED&limit=20&offset=0')
    expect((calls[0].init.headers as Record<string, string>)['X-API-Key']).toBe('secret-key-1234567890')
  })

  it('reports network failures clearly', async () => {
    globalThis.fetch = (() => Promise.reject(new TypeError('Failed to fetch'))) as typeof fetch
    await expect(api.health()).rejects.toMatchObject({ code: 'network_error' })
  })
})
