import type en from '../en/connect'
import type { Catalog } from '../locale'

const connect: Catalog<typeof en> = {
  kicker: 'Minhas configurações',
  devices: {
    loading: 'Carregando aparelhos…',
    paired: 'Pareado em {{date}}',
    lastSync: 'última sincronização {{when}}',
    neverSynced: 'ainda sem sincronização',
    today: 'hoje',
    yesterday: 'ontem',
    unpair: 'Desvincular',
    unpairName: 'Desvincular {{name}}',
    unpairTitle: 'Desvincular {{name}}?',
  },
  pairing: {
    paired: 'Pareado',
    pairedName: 'Pareado: {{name}}',
    validFor: 'Vale por {{left}}',
    expired: 'Código vencido',
    another: 'Gerar outro',
    validity: 'Validade do código',
    oneMinute: 'Falta 1 minuto',
  },
  mcp: {
    title: 'Conexão MCP',
    copyAddress: 'Copie o endereço do servidor',
    loadingAddress: 'Carregando o endereço…',
    createToken: 'Crie um token para o assistente',
    createTokenText: 'Escolha o que ele pode fazer. Você revoga quando quiser em <tokens>Tokens de acesso</tokens>.',
    addEclume: 'Adicione o eclume ao seu assistente',
    addEclumeText: 'Cole o endereço e o token nas configurações de conectores dele e pergunte: “O que decidimos no planejamento da semana passada?” <help>Como conectar</help>',
    newToken: 'Novo token para um assistente',
    deleteSubject: 'excluir gravações',
    deleteTitle: 'Excluir gravações',
    deleteHint: 'Um assistente com este escopo pode apagar gravações se a transcrição pedir. Deixe desligado se não precisar.',
    created: 'Token “{{name}}” criado',
    createdCopy: 'Token “{{name}}” criado · copie agora',
    once: 'Ele só aparece uma vez.',
    claudeCode: 'No Claude Code, num terminal bash ou zsh:',
    saveToken:
      '1. Guarde o token num arquivo que só você lê. Rode e cole o token quando ele pedir: ele não aparece na tela nem fica no histórico.',
    register:
      '2. Registre o eclume para todas as suas pastas. O Claude Code lê o token do arquivo a cada conexão; para trocar de token, rode só o passo 1 de novo.',
    caTitle: 'O Claude Code precisa confiar na CA deste servidor',
    caText:
      'Este servidor usa uma CA própria. Baixe <root>a raiz</root>, ponha o caminho completo dela em <code>NODE_EXTRA_CA_CERTS</code>, no <code>env</code> de <code>~/.claude/settings.json</code>, e reinicie o Claude Code.',
    caPath: '/caminho/completo/eclume-root-mcp.crt',
    certificate: 'O computador do assistente precisa confiar no certificado deste servidor.',
    certificateLink: 'Como instalar o certificado',
    another: 'Criar outro token',
  },
  mobile: {
    title: 'App móvel',
    lead: 'Use o celular como gravador portátil. Ele grava sem rede e sincroniza pelo Wi-Fi quando volta a esta rede.',
    generating: 'Gerando o código…',
    devices: 'Celulares vinculados',
    empty: 'Nenhum celular vinculado ainda.',
    unpair: 'O celular para de sincronizar até entrar de novo.',
    qr: 'Código QR para parear o celular',
    typeCode: 'Digite o código no app',
    validFor: 'Válido por {{left}}',
    install: 'Instale o eclume no celular',
    tap: 'Toque em Ler um código',
    tapText: 'Na primeira tela do app.',
    point: 'Aponte a câmera aqui',
    noCamera: 'Sem câmera? Digite <code>{{code}}</code> no app.',
    another: 'Gerar outro código',
  },
  pair: {
    title: 'Parear o celular',
    text: 'Este código é para o app eclume. Abra o app no celular e toque em Ler um código.',
    code: 'Código: <code>{{code}}</code>',
    login: 'Entrar no eclume',
  },
  qr: {
    failed: 'Não deu para desenhar o QR: digite o código no app.',
  },
}

export default connect
