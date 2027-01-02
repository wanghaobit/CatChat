import { useUiStore } from '../../stores/uiStore'
import { AdminBotConfigModal } from './AdminBotConfigModal'
import { AdminGlobalLlmModal } from './AdminGlobalLlmModal'

export function AdminPlaceholderModals() {
  const showGlobalAdmin = useUiStore((state) => state.showGlobalAdmin)
  const showBotAdminFor = useUiStore((state) => state.showBotAdminFor)
  const setShowGlobalAdmin = useUiStore((state) => state.setShowGlobalAdmin)
  const setShowBotAdminFor = useUiStore((state) => state.setShowBotAdminFor)
  return (
    <>
      <AdminGlobalLlmModal
        open={showGlobalAdmin}
        onClose={() => setShowGlobalAdmin(false)}
      />
      <AdminBotConfigModal
        open={Boolean(showBotAdminFor)}
        botId={showBotAdminFor}
        onClose={() => setShowBotAdminFor(null)}
      />
    </>
  )
}
