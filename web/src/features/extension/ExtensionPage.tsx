import { Download } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { errorMessage } from '../../api/problem'
import { CopyValue } from '../../app/CopyValue'
import { useHelpTopic } from '../../app/help'
import { PageHead } from '../../app/PageHead'
import styles from '../connect/Connect.module.css'
import { DevicesList } from '../connect/DevicesList'
import { useCreatePairingCode } from '../connect/pairing'
import { PairingCode } from '../connect/PairingCode'

/**
 * The package of web/public/packages, built from extension/ by `npm --prefix web run pack:extension`;
 * a test of extension/ fails when it is older than that source.
 */
const PACKAGE_URL = '/packages/eclume-extension.zip'

/** Download the browser extension, load it by hand and connect it as a device is connected. */
export function ExtensionPage() {
  useHelpTopic('extensao')
  const { t } = useTranslation('connect')
  const pairing = useCreatePairingCode()

  return (
    <section className={styles.page}>
      <PageHead kicker={t('kicker')} title={t('extension.title')} />
      <p className={styles.lead}>{t('extension.lead')}</p>

      <h4>{t('extension.install')}</h4>
      <p>
        <a className="btn btn-primary" href={PACKAGE_URL} download>
          <Download size={14} aria-hidden />
          {t('extension.download')}
        </a>
      </p>
      <ol className="steps">
        <li>
          <strong>{t('extension.unzip')}</strong>
          <span className="text-muted">{t('extension.unzipText')}</span>
        </li>
        <li>
          <strong>{t('extension.developer')}</strong>
          <span className="text-muted">{t('extension.developerText')}</span>
        </li>
        <li>
          <strong>{t('extension.load')}</strong>
          <span className="text-muted">{t('extension.loadText')}</span>
        </li>
      </ol>

      <h4>{t('extension.connect')}</h4>
      <p>{t('extension.connectText')}</p>
      <CopyValue value={window.location.origin} />
      {pairing.data ? (
        <PairingCode
          key={pairing.data.code.id}
          pairing={pairing.data}
          onRegenerate={() => pairing.mutate()}
          regenerating={pairing.isPending}
        />
      ) : (
        <div>
          <button type="button" className="btn btn-secondary" onClick={() => pairing.mutate()} disabled={pairing.isPending}>
            {t('extension.generate')}
          </button>
        </div>
      )}
      {pairing.isError && (
        <p className="alert alert-error" role="alert">
          {errorMessage(pairing.error)}
        </p>
      )}
      <p>{t('extension.after')}</p>
      <p className="text-muted">
        <Link to="/ajuda/browser-extension">{t('extension.help')}</Link>
      </p>

      <DevicesList
        title={t('extension.devices')}
        platforms={['windows', 'macos', 'linux']}
        empty={t('extension.empty')}
        unpairMessage={t('extension.unpair')}
      />
    </section>
  )
}
