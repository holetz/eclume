"""Agent files: text extraction from attachments, the limits and the generated files."""

from __future__ import annotations

import zipfile
from io import BytesIO
from uuid import UUID

import pytest
from docx import Document
from pypdf import PdfWriter
from pypdf.errors import LimitReachedError

from eclume_server import agent_files
from eclume_server.agent_files import (
    MAX_TEXT_CHARS,
    FileRejectedError,
    clean_name,
    extract_text,
    file_key,
    output_name,
    render_output,
)
from eclume_server.input_limits import NOT_IN_XML
from eclume_server_testing.api import OVERSIZED_CMAP, pdf_bytes


def _docx(*paragraphs: str) -> bytes:
    doc = Document()
    for paragraph in paragraphs:
        doc.add_paragraph(paragraph)
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Cliente"
    table.rows[0].cells[1].text = "Acme"
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def test_text_in_utf8_and_latin1():
    assert extract_text("notas.txt", "Ação combinada".encode()).text == "Ação combinada"
    assert extract_text("notas.TXT", "Ação combinada".encode("latin-1")).text == "Ação combinada"
    assert extract_text("bom.md", "﻿# Título\r\nlinha".encode()).text == "# Título\nlinha"


def test_csv_becomes_text_with_the_type():
    extracted = extract_text("vendas.csv", b"nome,valor\nA,1\n")
    assert extracted.text == "nome,valor\nA,1"
    assert extracted.media_type.startswith("text/csv")


def test_pdf_extracts_the_page_text():
    extracted = extract_text("ata.pdf", pdf_bytes("Prazo combinado: sexta"))
    assert "Prazo combinado: sexta" in extracted.text
    assert extracted.media_type == "application/pdf"


def test_pdf_keeps_the_accents():
    assert extract_text("ata.pdf", pdf_bytes("Ação não é exceção")).text == "Ação não é exceção"
    cmap = b"2 beginbfchar\n<41> <00C7>\n<42> <00E3>\nendbfchar\n"
    assert extract_text("ata.pdf", pdf_bytes("AB", cmap)).text == "Çã"


def test_a_pdf_with_a_broken_font_map_keeps_the_rest_of_its_text(monkeypatch: pytest.MonkeyPatch):
    cmap = b"3 beginbfchar\n<41> <D83D>\n<42> <0000>\n<43> <D83DDE00>\nendbfchar\n"
    data = pdf_bytes("xAAAAByC", cmap)
    assert extract_text("ata.pdf", data).text == "xy\U0001f600"
    # What is taken out does not count against the ceiling.
    monkeypatch.setattr(agent_files, "MAX_TEXT_CHARS", 3)
    writer = PdfWriter()
    for page in (data, pdf_bytes("z")):
        writer.append(BytesIO(page))
    buffer = BytesIO()
    writer.write(buffer)
    extracted = extract_text("ata.pdf", buffer.getvalue())
    assert (extracted.text, extracted.truncated) == ("xy\U0001f600", True)


def test_encrypted_pdf_is_refused():
    writer = PdfWriter(clone_from=BytesIO(pdf_bytes("segredo")))
    writer.encrypt("senha", algorithm="AES-256")
    buffer = BytesIO()
    writer.write(buffer)
    with pytest.raises(FileRejectedError, match="password-protected"):
        extract_text("ata.pdf", buffer.getvalue())


def test_pdf_with_an_oversized_cmap_is_refused():
    data = pdf_bytes("AAA", OVERSIZED_CMAP)
    assert len(data) < 10_000
    with pytest.raises(FileRejectedError) as refusal:
        extract_text("ata.pdf", data)
    assert isinstance(refusal.value.__cause__, LimitReachedError)


def test_docx_extracts_paragraphs_and_tables():
    text = extract_text("proposta.docx", _docx("Primeiro parágrafo", "Segundo")).text
    assert "Primeiro parágrafo\nSegundo" in text
    assert "Cliente | Acme" in text


def test_long_text_is_cut_at_the_ceiling():
    extracted = extract_text("grande.txt", b"a" * (MAX_TEXT_CHARS + 10))
    assert len(extracted.text) == MAX_TEXT_CHARS
    assert extracted.truncated


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("planilha.xlsx", b"PK\x03\x04"),
        ("foto.png", b"\x89PNG"),
        ("sem-extensao", b"texto"),
        ("falso.pdf", b"nao sou pdf"),
        ("falso.docx", b"nao sou zip"),
        ("binario.txt", b"\x00\x01\x02"),
    ],
)
def test_refuses_unlisted_type_or_mismatched_content(name: str, data: bytes):
    with pytest.raises(FileRejectedError):
        extract_text(name, data)


def test_docx_without_a_document_is_refused():
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("outro.xml", "<x/>")
    with pytest.raises(FileRejectedError):
        extract_text("vazio.docx", buffer.getvalue())


def test_names_without_a_path_and_with_the_format_extension():
    assert clean_name("../../etc/passwd") == "passwd"
    assert clean_name("") == "arquivo"
    assert clean_name("a\x00b\ud83dc.txt") == "a-b-c.txt"
    assert output_name("relatório.md", "md") == "relatório.md"
    assert output_name("tabela", "csv") == "tabela.csv"
    assert output_name("a/b:c", "txt") == "b-c.txt"


def test_generates_markdown_csv_and_docx():
    md = render_output("resumo", "md", "# Semana\n- item")
    assert (md.name, md.data) == ("resumo.md", b"# Semana\n- item")
    csv = render_output("dados", "csv", "a,b\n1,2")
    assert csv.media_type.startswith("text/csv")
    docx = render_output("relatorio", "docx", "# Título\n\nTexto **forte**.\n- um\n- dois")
    doc = Document(BytesIO(docx.data))
    assert [p.text for p in doc.paragraphs if p.text] == ["Título", "Texto forte.", "um", "dois"]


def test_a_docx_leaves_out_every_character_xml_refuses():
    refused = "".join(NOT_IN_XML.findall("".join(map(chr, range(0x110000)))))
    docx = render_output("ata", "docx", f"# Tí{refused}tulo\n\n- **for{refused}te**")
    assert [p.text for p in Document(BytesIO(docx.data)).paragraphs] == ["Título", "forte"]
    # Kept where it is no XML: the text of an attachment is stored.
    assert extract_text("a.txt", "a\ufffeb".encode()).text == "a\ufffeb"


def test_unlisted_format_is_refused():
    with pytest.raises(ValueError, match="xlsx"):
        render_output("x", "xlsx", "a")


def test_file_key_stays_under_the_owner():
    owner, session, file = (UUID(int=1), UUID(int=2), UUID(int=3))
    assert file_key(owner, session, file) == f"users/{owner}/agent/{session}/{file}"
