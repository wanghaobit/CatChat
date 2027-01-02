import { create } from 'zustand'
import { ApiError, http } from '../api/http'
import type { WorldUserView } from '../api/types'

interface WorldState {
  supported: boolean
  view: WorldUserView | null
  receivedAtPerfMs: number
  loading: boolean
  error: string | null
  loadWorld: () => Promise<void>
  applyWorldView: (view: WorldUserView | null | undefined) => void
  leaveWorld: () => Promise<boolean>
  setSupported: (supported: boolean) => void
  reset: () => void
}

function nowPerf(): number {
  return typeof performance !== 'undefined' ? performance.now() : Date.now()
}

export const useWorldStore = create<WorldState>((set) => ({
  supported: true,
  view: null,
  receivedAtPerfMs: 0,
  loading: false,
  error: null,

  loadWorld: async () => {
    set({ loading: true, error: null })
    try {
      const view = await http.get<WorldUserView>('/api/world/me')
      set({
        supported: true,
        view,
        receivedAtPerfMs: nowPerf(),
        loading: false,
        error: null,
      })
    } catch (error) {
      if (error instanceof ApiError && error.statusCode === 404) {
        set({
          supported: false,
          view: null,
          receivedAtPerfMs: nowPerf(),
          loading: false,
          error: null,
        })
        return
      }
      set({
        loading: false,
        error: error instanceof Error ? error.message : 'world_load_failed',
      })
    }
  },

  applyWorldView: (view) => {
    if (!view) return
    set({
      supported: true,
      view,
      receivedAtPerfMs: nowPerf(),
    })
  },

  leaveWorld: async () => {
    try {
      const updated = await http.put<WorldUserView | { view?: WorldUserView }>('/api/world/me', {
        action: 'leave',
      })
      const view =
        updated && typeof updated === 'object' && 'enabled' in updated
          ? (updated as WorldUserView)
          : (updated as { view?: WorldUserView })?.view
      if (view) {
        set({ view, receivedAtPerfMs: nowPerf() })
      } else {
        await useWorldStore.getState().loadWorld()
      }
      return true
    } catch {
      return false
    }
  },

  setSupported: (supported) => set({ supported }),
  reset: () =>
    set({
      supported: true,
      view: null,
      receivedAtPerfMs: 0,
      loading: false,
      error: null,
    }),
}))
