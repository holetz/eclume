// Números como a pessoa os escreve no idioma da página, sem adivinhar. Em pt-BR o ponto separa milhares (de três em três)
// e a vírgula é o decimal: `1.500` é mil e quinhentos; `1.5` não é número. Em inglês é o contrário: `1,500.25`. O
// servidor lê pela mesma regra (`panels/okrs.py`), no idioma que a página manda.
import { LANGUAGE, tr } from "/static/js/words.js";

const [TYPED, GROUPS, DECIMAL] = LANGUAGE === "en" ? [/^-?(?:[1-9]\d{0,2}(?:,\d{3})+|\d+)(?:\.\d+)?$/, /,/g, "."]
  : [/^-?(?:[1-9]\d{0,2}(?:\.\d{3})+|\d+)(?:,\d+)?$/, /\./g, ","];

export function parseNumber(text) {
  const typed = String(text).trim();
  return TYPED.test(typed) ? Number(typed.replace(GROUPS, "").replace(DECIMAL, ".")) : null;
}

// Como o número vai para um campo ou para a tela: o decimal do idioma e sem separador de milhar, que assim se lê de um só
// jeito e volta igual.
export function formatNumber(value) {
  if (value === null || value === undefined) return "";
  return typeof value === "number" ? value.toLocaleString(LANGUAGE, { useGrouping: false, maximumFractionDigits: 20 }) : String(value);
}

// O que dizer ao lado do campo antes de gravar; null com o campo vazio.
export function understood(text) {
  if (!String(text).trim()) return null;
  const value = parseNumber(text);
  return value === null ? { invalid: true, text: tr("não é um número: use vírgula para decimais, como em 1.500,25") }
    : { invalid: false, text: tr("entendido como {number}", { number: formatNumber(value) }) };
}

// Por que um resultado de medida com valor não tem barra.
export function whyNoBar({ baseline, target, combine }) {
  const missing = (value) => value === null || value === undefined;
  if (missing(target)) return tr("falta a meta");
  if (missing(baseline)) return combine === "sum" ? tr("a meta é zero e não há linha de base") : tr("falta a linha de base");
  return tr("a meta é igual à linha de base");
}
