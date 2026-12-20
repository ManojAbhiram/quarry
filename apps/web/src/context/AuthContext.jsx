import { createContext, useContext, useState, useEffect, useCallback } from 'react'
import { api } from '../api'
import { STORAGE_KEYS } from '../config/constants'
import { hasSession, markSession, clearSession } from '../session'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null)
  const [expiresAt, setExpiresAt] = useState(null)
  // The session lives in HttpOnly cookies JavaScript cannot see; this hint only says whether to ask the server.
  const [loading, setLoading] = useState(() => hasSession())
  // Set when we could not confirm the session (server or network trouble). The session is kept; the UI offers a retry.
  const [bootError, setBootError] = useState(null)

  const forgetUser = useCallback(() => {
    setBootError(null)
    setExpiresAt(null)
    setUser(null)
  }, [])

  const logout = useCallback(() => {
    // Best effort: the server drops the session and clears the cookies. A failure must not block signing out here.
    if (hasSession()) api.logout().catch(() => {})
    clearSession()
    forgetUser()
  }, [forgetUser])

  const acceptUser = useCallback((u) => {
    const remaining = u.session_seconds_remaining
    setExpiresAt(Number.isFinite(remaining) ? Date.now() + remaining * 1000 : null)
    setUser(u)
  }, [])

  // Only a server answer of 401/403 means the session is invalid. Network or server trouble must not sign
  // the user out: keep the session and let them retry.
  const loadUser = useCallback(() => {
    setLoading(true)
    setBootError(null)
    return api.get('/users/me')
      .then(acceptUser)
      .catch((err) => {
        if (err?.status === 401 || err?.status === 403) logout()
        else setBootError(err)
      })
      .finally(() => setLoading(false))
  }, [acceptUser, logout])

  useEffect(() => {
    if (!hasSession()) {
      setLoading(false)
      return
    }
    loadUser()
  }, [loadUser])

  useEffect(() => {
    if (expiresAt === null) return
    // Background tabs may suspend timers. Recheck on return before showing the workspace.
    const expire = () => {
      if (Date.now() < expiresAt) return
      clearSession()
      forgetUser()
    }
    const timer = window.setTimeout(expire, Math.max(0, expiresAt - Date.now()))
    document.addEventListener('visibilitychange', expire)
    window.addEventListener('pageshow', expire)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', expire)
      window.removeEventListener('pageshow', expire)
    }
  }, [expiresAt, forgetUser])

  useEffect(() => {
    const onStorage = (event) => {
      if (event.key === STORAGE_KEYS.SESSION && !event.newValue) forgetUser()
    }
    window.addEventListener('storage', onStorage)
    window.addEventListener('auth:logout', logout)
    return () => {
      window.removeEventListener('storage', onStorage)
      window.removeEventListener('auth:logout', logout)
    }
  }, [forgetUser, logout])

  // The server already set the session cookies; only the user (and the non-secret hint) is kept client-side.
  const applyAuth = ({ user: u }) => {
    markSession()
    acceptUser(u)
  }

  const login = async (email, password) => {
    const data = await api.post('/auth/login', { email, password })
    applyAuth(data)
  }

  const register = async (email, password, name, orgName, orgDomain) => {
    const data = await api.post('/auth/register', { email, password, name, org_name: orgName, org_domain: orgDomain })
    applyAuth(data)
  }

  const updateUser = (updates) => setUser((prev) => prev && { ...prev, ...updates })

  return (
    <AuthContext.Provider value={{ user, loading, bootError, retry: loadUser, login, register, logout, updateUser, applyAuth }}>
      {children}
    </AuthContext.Provider>
  )
}

export const useAuth = () => useContext(AuthContext)
