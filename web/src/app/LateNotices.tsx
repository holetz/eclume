import { useTranslation } from 'react-i18next'
import { useLocation } from 'react-router'
import { dismissLateNotice, useLateNotices } from './lateNotice'
import { useRouteOnShow } from './lateWrites'

/** What a save that failed after its form was gone has to say, from wherever the person is. */
export function LateNotices() {
  const { t } = useTranslation('shell')
  const notices = useLateNotices()
  useRouteOnShow(useLocation().pathname)
  return notices.map((notice) => (
    <p key={notice.id} className="alert alert-error" role="alert">
      {notice.message}{' '}
      <button type="button" className="btn btn-ghost btn-sm" onClick={() => dismissLateNotice(notice.id)}>
        {t('late.dismiss')}
      </button>
    </p>
  ))
}
