import { Download } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Link, useSearchParams } from 'react-router'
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

/** The anchors of the two parts: the question of the lead leads to the one the reader needs. */
const CONNECT = 'extensao-ligar'
const INSTALL = 'extensao-instalar'

/**
 * Connect the browser extension as a device is connected, and load it by hand where the desktop app does not install it.
 * The app opens the page with `?origem=app`: connecting then comes first. The page cannot see the extension, so it asks.
 */
export function ExtensionPage() {
  useHelpTopic('extensao')
  const { t } = useTranslation('connect')
  const pairing = useCreatePairingCode()
  const [params] = useSearchParams()
  const fromApp = params.get('origem') === 'app'

  const install = (
    <>
      <h4 id={INSTALL}>{t(fromApp ? 'extension.installIfMissing' : 'extension.install')}</h4>
      <p>
        <a className={fromApp ? 'btn btn-secondary' : 'btn btn-primary'} href={PACKAGE_URL} download>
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
    </>
  )

  const connect = (
    <>
      <h4 id={CONNECT}>{t('extension.connect')}</h4>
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
    </>
  )

  return (
    <section className={styles.page}>
      <PageHead kicker={t('kicker')} title={t('extension.title')} />
      <p className={styles.lead}>{t('extension.lead')}</p>

      <p>
        {t(fromApp ? 'extension.haveItFromApp' : 'extension.haveIt')}{' '}
        <a href={`#${fromApp ? INSTALL : CONNECT}`}>{t(fromApp ? 'extension.toInstall' : 'extension.toConnect')}</a>
      </p>
      <p>
        {fromApp && `${t('extension.restart')} `}
        {t('extension.removedOrOff')}
      </p>

      {fromApp ? connect : install}
      {fromApp ? install : connect}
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
