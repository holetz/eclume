import { useTranslation } from 'react-i18next'
import { useContext, useId, useLayoutEffect, type ReactNode } from 'react'
import { LocalLeaveGuard } from './LeaveGuardHost'
import { LeaveGuardContext, type LeaveOptions } from './leaveGuardContext'

/**
 * Leave guard of a form with unsaved changes: closing or reloading the tab fires the browser's warning, and going to
 * another app route asks for confirmation. Changing only the search or the `#` of the same route (the recording's
 * `?t=`, the selection in the URL) asks nothing. Inside the `LeaveGuardHost` the page asks once for all its guards and
 * the host renders the dialog (React Router keeps one blocker at a time); without one the hook returns the dialog.
 */
export function useLeaveGuard(dirty: boolean, custom?: LeaveOptions): ReactNode {
  const { t } = useTranslation('shell')
  const options = custom ?? { title: t('leave.title'), message: t('leave.message') }
  const registry = useContext(LeaveGuardContext)
  const id = useId()
  useLayoutEffect(() => {
    registry?.set(id, { dirty, options })
  })
  useLayoutEffect(() => () => registry?.remove(id), [registry, id])
  return registry ? null : <LocalLeaveGuard dirty={dirty} options={options} />
}
