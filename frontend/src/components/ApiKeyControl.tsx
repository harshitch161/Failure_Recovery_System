import { useEffect, useState } from 'react'
import { ApiError, api, apiKeyStore } from '../api/client'
import type { WhoAmI } from '../api/types'

/** Header control for the operator API key (needed for retry / cancel / analyze / feedback). */
export function ApiKeyControl() {
  const [who, setWho] = useState<WhoAmI | null>(null)
  const [open, setOpen] = useState(false)
  const [value, setValue] = useState('')
  const [error, setError] = useState<string | null>(null)

  const refresh = () => {
    api.whoami().then(setWho).catch((err: unknown) => {
      if (err instanceof ApiError && err.status === 401) {
        apiKeyStore.clear()
        setError('The stored key was rejected and has been cleared.')
        api.whoami().then(setWho).catch(() => setWho(null))
      } else {
        setWho(null)
      }
    })
  }
  useEffect(refresh, [])

  const save = async (event: React.FormEvent) => {
    event.preventDefault()
    setError(null)
    apiKeyStore.set(value.trim())
    try {
      const result = await api.whoami()
      setWho(result)
      setOpen(false)
      setValue('')
    } catch (err) {
      apiKeyStore.clear()
      setError(err instanceof ApiError ? err.message : 'Could not verify the key.')
    }
  }

  const label = !who ? 'Auth: unknown'
    : who.authenticated ? `Operator: ${who.actor_id}`
    : who.auth_required ? 'Read-only (no key)' : 'Local mode (no auth)'

  return (
    <div className="apikey">
      <button className={`btn btn-ghost ${who?.authenticated ? 'is-auth' : ''}`} onClick={() => setOpen((o) => !o)}>
        <span className={`dot ${who?.authenticated ? 'dot-ok' : who?.auth_required ? 'dot-warn' : 'dot-muted'}`} />
        {label}
      </button>
      {open && (
        <form className="apikey-pop" onSubmit={save}>
          <label htmlFor="apikey">Operator API key</label>
          <input id="apikey" type="password" autoComplete="off" value={value}
            onChange={(e) => setValue(e.target.value)} placeholder="Paste X-API-Key" />
          <p className="muted small">Kept in this tab only (sessionStorage). Required for retry, cancel, analyze and feedback when the server has keys configured.</p>
          {error && <p className="text-bad small" role="alert">{error}</p>}
          <div className="row gap">
            <button className="btn btn-primary btn-small" type="submit" disabled={!value.trim()}>Save</button>
            {who?.authenticated && (
              <button className="btn btn-small" type="button" onClick={() => { apiKeyStore.clear(); setOpen(false); refresh() }}>
                Sign out
              </button>
            )}
          </div>
        </form>
      )}
    </div>
  )
}
