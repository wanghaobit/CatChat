import { create } from 'zustand'
import {
  ApiError,
  checkHealth,
  getWindowOrigin,
  http,
  setAuthToken,
  setUnauthorizedHandler,
} from '../api/http'
import { clearMediaUrlCache } from '../api/media'
import type { HealthResponse, UserProfile } from '../api/types'
import { useUiStore } from './uiStore'
import { useStickerStore } from './stickerStore'

const TOKEN_KEY = 'catchat.auth.token'
const USER_KEY = 'catchat.auth.user'

function readStoredToken(): string | null {
  try {
    return typeof localStorage !== 'undefined'
      ? localStorage.getItem(TOKEN_KEY)
      : null
  } catch {
    return null
  }
}

function readStoredUser(): UserProfile | null {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(USER_KEY) : null
    if (!raw) return null
    const parsed = JSON.parse(raw) as UserProfile
    return parsed && parsed.id ? parsed : null
  } catch {
    return null
  }
}

function persistAuth(token: string | null, user: UserProfile | null): void {
  try {
    if (typeof localStorage === 'undefined') return
    if (token) localStorage.setItem(TOKEN_KEY, token)
    else localStorage.removeItem(TOKEN_KEY)
    if (user) localStorage.setItem(USER_KEY, JSON.stringify(user))
    else localStorage.removeItem(USER_KEY)
  } catch {
    // storage best effort
  }
}

interface AuthState {
  token: string | null
  user: UserProfile | null
  initializing: boolean
  loading: boolean
  error: string | null
  hydrate: () => Promise<void>
  login: (username: string, password: string) => Promise<boolean>
  health: (baseUrl?: string) => Promise<HealthResponse>
  refreshMe: () => Promise<void>
  logout: (expired?: boolean) => void
  setUser: (user: UserProfile) => void
  clearError: () => void
}

const initialToken = readStoredToken()
setAuthToken(initialToken)

export const useAuthStore = create<AuthState>((set, get) => ({
  token: initialToken,
  user: readStoredUser(),
  initializing: Boolean(initialToken),
  loading: false,
  error: null,

  hydrate: async () => {
    const token = get().token
    if (!token) {
      set({ initializing: false, user: null })
      return
    }
    setAuthToken(token)
    set({ initializing: true })
    try {
      const response = await http.get<{ user: UserProfile }>('/api/me')
      persistAuth(token, response.user)
      set({ user: response.user, initializing: false })
    } catch (error) {
      if (error instanceof ApiError && error.statusCode === 401) {
        get().logout(true)
      }
      set({ initializing: false })
    }
  },

  login: async (username, password) => {
    if (get().loading) return false
    set({ loading: true, error: null })
    try {
      const response = await http.post<{ accessToken: string; user: UserProfile }>(
        '/api/auth/login',
        { username: username.trim(), password },
        { auth: false, skipUnauthorizedHandler: true },
      )
      setAuthToken(response.accessToken)
      persistAuth(response.accessToken, response.user)
      set({
        token: response.accessToken,
        user: response.user,
        loading: false,
        initializing: false,
        error: null,
      })
      return true
    } catch (error) {
      const message =
        error instanceof ApiError
          ? error.code === 'INVALID_CREDENTIALS'
            ? 'INVALID_CREDENTIALS'
            : error.message
          : 'network'
      set({ loading: false, error: message })
      return false
    }
  },

  health: async (baseUrl?: string) => checkHealth(baseUrl || getWindowOrigin()),

  refreshMe: async () => {
    try {
      const response = await http.get<{ user: UserProfile }>('/api/me')
      set({ user: response.user })
      persistAuth(get().token, response.user)
    } catch {
      // best effort
    }
  },

  logout: (expired = false) => {
    setAuthToken(null)
    persistAuth(null, null)
    clearMediaUrlCache()
    useStickerStore.getState().clear()
    useUiStore.getState().reset()
    set({ token: null, user: null, loading: false, initializing: false, error: null })
    if (expired) {
      useUiStore.getState().showToast('UNAUTHORIZED', 'error')
    }
  },

  setUser: (user) => {
    persistAuth(get().token, user)
    set({ user })
  },

  clearError: () => set({ error: null }),
}))

setUnauthorizedHandler(() => {
  const state = useAuthStore.getState()
  if (state.token) {
    state.logout(true)
  }
})
