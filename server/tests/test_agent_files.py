"""Agent files: text extraction from attachments, the limits and the generated files."""

from __future__ import annotations

import zipfile
import zlib
from io import BytesIO
from uuid import UUID

import pytest
from docx import Document
from pypdf import PdfWriter
from pypdf.errors import LimitReachedError

from eclume_server.agent_files import (
    MAX_TEXT_CHARS,
    FileRejectedError,
    clean_name,
    extract_text,
    file_key,
    output_name,
    render_output,
)


def _pdf(text: str, to_unicode: bytes = b"") -> bytes:
    """A minimal one-page PDF with `text` in Helvetica (WinAnsi), with a /ToUnicode CMap when given."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("cp1252")
    cmap = zlib.compress(to_unicode)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding"
        + (b" /ToUnicode 6 0 R >>" if to_unicode else b" >>"),
        b"<< /Filter /FlateDecode /Length " + str(len(cmap)).encode() + b" >>\nstream\n" + cmap + b"\nendstream",
    ]
    out = BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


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
    extracted = extract_text("ata.pdf", _pdf("Prazo combinado: sexta"))
    assert "Prazo combinado: sexta" in extracted.text
    assert extracted.media_type == "application/pdf"


def test_pdf_keeps_the_accents():
    assert extract_text("ata.pdf", _pdf("Ação não é exceção")).text == "Ação não é exceção"
    cmap = b"2 beginbfchar\n<41> <00C7>\n<42> <00E3>\nendbfchar\n"
    assert extract_text("ata.pdf", _pdf("AB", cmap)).text == "Çã"


def test_encrypted_pdf_is_refused():
    writer = PdfWriter(clone_from=BytesIO(_pdf("segredo")))
    writer.encrypt("senha", algorithm="AES-256")
    buffer = BytesIO()
    writer.write(buffer)
    with pytest.raises(FileRejectedError, match="password-protected"):
        extract_text("ata.pdf", buffer.getvalue())


def test_pdf_with_an_oversized_cmap_is_refused():
    # CVE-2026-150312: a few KB that expand to 300 thousand CMap entries (1.2 MB), three times pypdf's limit.
    cmap = b"1 beginbfrange\n<0000> <ffff> [" + b"<41>" * 300_000 + b"]\nendbfrange\n"
    data = _pdf("AAA", cmap)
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


def test_unlisted_format_is_refused():
    with pytest.raises(ValueError, match="xlsx"):
        render_output("x", "xlsx", "a")


def test_file_key_stays_under_the_owner():
    owner, session, file = (UUID(int=1), UUID(int=2), UUID(int=3))
    assert file_key(owner, session, file) == f"users/{owner}/agent/{session}/{file}"
