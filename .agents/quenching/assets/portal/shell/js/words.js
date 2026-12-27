// As palavras do portal no idioma da página. A frase em pt-BR fica no código e é a chave da entrada em inglês, em
// `/static/lang/en.json`: o mesmo catálogo do lado Python (`quenching/portal/words.py`). O servidor escreve o idioma no
// `<html lang>`, e ele vale até a página ser recarregada; em pt-BR nenhum catálogo é pedido.
const LANGUAGES = ["pt-BR", "en"];
const declared = globalThis.document && document.documentElement ? document.documentElement.lang : "";
export const LANGUAGE = LANGUAGES.includes(declared) ? declared : LANGUAGES[0];

// Um catálogo que não veio deixa a página em pt-BR, que é o que o código diz: melhor que nenhuma tela.
async function catalogue() {
  try {
    const reply = await fetch(`/static/lang/${LANGUAGE}.json`, { credentials: "same-origin" });
    if (reply.ok) return await reply.json();
    console.warn(`portal: the ${LANGUAGE} words did not load (${reply.status})`);
  } catch (error) {
    console.warn(`portal: the ${LANGUAGE} words did not load`, error);
  }
  return {};
}
const entries = LANGUAGE === LANGUAGES[0] ? {} : await catalogue();

const PLACE = /\{(\w+)\}/;
// A frase com os valores nos seus lugares: um texto, ou uma lista de partes quando algum valor é markup.
function fill(sentence, values) {
  if (!values) return sentence;
  const parts = sentence.split(PLACE).map((part, i) => (i % 2 ? (Object.hasOwn(values, part) ? values[part] ?? "" : `{${part}}`) : part));
  return parts.some((p) => typeof p === "object") ? parts.filter((p) => p !== "") : parts.join("");
}

// Uma frase do portal, com `values` nos lugares `{nome}`. O que vem depois de `@@` na chave nunca aparece: separa dois
// sentidos, ou dois números, que o pt-BR escreve igual e o inglês não ("Início@@start").
export const tr = (sentence, values) => fill(Object.hasOwn(entries, sentence) ? entries[sentence] : sentence.split("@@")[0], values);
// A ordem de uma lista que a pessoa lê: pelas letras em inglês; em pt-BR, a de sempre, pelo código de cada letra.
export const byText = (a, b) => (LANGUAGE === "en" ? a.localeCompare(b, "en") : a < b ? -1 : a > b ? 1 : 0);
// `one` quando `n` é 1, senão `many`, com `n` no seu lugar: os dois idiomas contam igual.
export const trn = (one, many, n, values) => tr(n === 1 ? one : many, { n, ...values });

// As palavras de uma extensão: `words("en", { "pt-BR": { "{n} tables": "{n} tabelas" } })` devolve a função que diz uma
// frase, escrita no primeiro idioma, no da página. Uma que falta sai como foi escrita, e só o console o diz: quem
// constrói a extensão lê, quem usa o portal não.
export function words(written, tables = {}) {
  const table = tables[LANGUAGE] || {};
  const told = new Set();
  return (sentence, values) => {
    if (LANGUAGE === written) return fill(sentence, values);
    const found = Object.hasOwn(table, sentence) ? table[sentence] : undefined;
    if (found === undefined && !told.has(sentence)) {
      told.add(sentence);
      console.warn(`portal: an extension has no ${LANGUAGE} words for: ${sentence}`);
    }
    return fill(found === undefined ? sentence : found, values);
  };
}
