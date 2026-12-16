// The page of `helpDrawerHarness.html`: what `main.tsx` does for the drawer (the touched-field watcher) and the drawer
// next to a text area. The test makes the drawer's body chunk fail by aborting its request.
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router'
import { startI18n } from '../i18n'
import { watchChunkReload } from './chunkReload'
import { HelpDrawer } from './HelpDrawer'

watchChunkReload()
void startI18n('pt-BR').then(() => {
  createRoot(document.getElementById('root')!).render(
    <MemoryRouter>
      <textarea aria-label="Composer" />
      <HelpDrawer pageKey={null} onClose={() => {}} />
    </MemoryRouter>,
  )
})
