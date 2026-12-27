// A tela "Sobre": o projeto que o portal serve e o quenching que o roda (porte de bricksmith screens/about.js).
import { html, useResource, ResourceView, Page, tr } from "/static/js/kit.js";

export default function Sobre({ panel, tick }) {
  const info = useResource(`/api/panels/${encodeURIComponent(panel.id)}/info`, tick);
  return html`<${Page} crumbs=${[{ text: tr("Suporte") }, { text: tr("Sobre") }]} title=${tr("Sobre")}><section class="card" data-test="sobre">
    <${ResourceView} resource=${info}>${(data) => html`<dl class="facts">
      <dt>${tr("Projeto")}</dt><dd data-test="project">${data.project}</dd>
      ${data.path ? html`<dt>${tr("Caminho")}</dt><dd><code>${data.path}</code></dd>` : null}
      <dt>${tr("Store de specs")}</dt><dd data-test="backend">${data.backend || tr("não aberto")}</dd>
      <dt>${tr("Escritas")}</dt><dd>${data.readOnly ? tr("desligadas (só leitura)") : tr("ligadas")}</dd>
      <dt>${tr("quenching")}</dt><dd data-test="version">${data.version}</dd>
      <dt>${tr("Python")}</dt><dd>${data.python}</dd>
    </dl>`}<//>
  </section><//>`;
}
