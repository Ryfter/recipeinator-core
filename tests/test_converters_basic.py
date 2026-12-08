from __future__ import annotations

import codecs
from pathlib import Path

import pytest
from docx import Document
from reportlab.pdfgen import canvas

from recipeinator.plugins.converters.markitdown_conv import MarkItDownConverter
from recipeinator.plugins.converters.text_plain import TextPlain, decode_text
from recipeinator.plugins.registry import discover


def test_text_plain_utf8_non_ascii_unchanged(tmp_path: Path) -> None:
    content = "Crème Brûlée — ½ cup sugar\nBake at 325°F.\n"
    path = tmp_path / "recipe.txt"
    path.write_bytes(content.encode("utf-8"))

    conv = TextPlain()
    assert conv.available() is True
    assert conv.convert(path) == content


def test_text_plain_utf8_bom_and_crlf(tmp_path: Path) -> None:
    path = tmp_path / "bom_crlf.txt"
    raw = codecs.BOM_UTF8 + "Line 1\r\nLine 2\rLine 3\r\n".encode("utf-8")
    path.write_bytes(raw)

    result = TextPlain().convert(path)
    assert not result.startswith("\ufeff")
    assert result == "Line 1\nLine 2\nLine 3\n"


def test_text_plain_cp1252_legacy_windows(tmp_path: Path) -> None:
    text = "Bake 20\u201325 min, \u00bd cup \u201ccream\u201d & chef\u2019s salt\r\n"
    path = tmp_path / "legacy.txt"
    path.write_bytes(text.encode("cp1252"))

    result = TextPlain().convert(path)
    assert result == "Bake 20\u201325 min, \u00bd cup \u201ccream\u201d & chef\u2019s salt\n"


def test_text_plain_utf16_bom(tmp_path: Path) -> None:
    text = "Sautéed onions — ½ tsp\r\nDone."
    path_le = tmp_path / "utf16le.txt"
    path_le.write_bytes(text.encode("utf-16"))

    path_be = tmp_path / "utf16be.txt"
    path_be.write_bytes(codecs.BOM_UTF16_BE + text.encode("utf-16-be"))

    conv = TextPlain()
    assert conv.convert(path_le) == "Sautéed onions — ½ tsp\nDone."
    assert conv.convert(path_be) == "Sautéed onions — ½ tsp\nDone."


def test_decode_text_preserves_whitespace_and_trailing_newline() -> None:
    assert decode_text(b"  indented  \n") == "  indented  \n"


def test_missing_file_raises_file_not_found(tmp_path: Path) -> None:
    missing_txt = tmp_path / "missing.txt"
    missing_docx = tmp_path / "missing.docx"

    with pytest.raises(FileNotFoundError):
        TextPlain().convert(missing_txt)

    with pytest.raises(FileNotFoundError) as exc_info:
        MarkItDownConverter().convert(missing_docx)
    assert str(missing_docx) in str(exc_info.value)


def test_markitdown_docx_headings_bullets_and_paragraph(tmp_path: Path) -> None:
    doc = Document()
    doc.add_heading("Ingredients", level=2)
    doc.add_paragraph("2 cups flour", style="List Bullet")
    doc.add_paragraph("1 tsp salt", style="List Bullet")
    doc.add_heading("Directions", level=2)
    doc.add_paragraph("Mix thoroughly and bake until golden.")

    path = tmp_path / "pancakes.docx"
    doc.save(str(path))

    conv = MarkItDownConverter()
    assert conv.available() is True
    output = conv.convert(path)
    lines = output.splitlines()

    assert "## Ingredients" in lines
    assert "* 2 cups flour" in lines
    assert "* 1 tsp salt" in lines
    assert "## Directions" in lines
    assert "Mix thoroughly and bake until golden." in lines


def test_markitdown_docx_table(tmp_path: Path) -> None:
    doc = Document()
    table = doc.add_table(rows=3, cols=3)
    rows_data = [
        ("Amount", "Unit", "Ingredient"),
        ("2", "cups", "flour"),
        ("1", "tsp", "salt"),
    ]
    for r_idx, row_vals in enumerate(rows_data):
        for c_idx, val in enumerate(row_vals):
            table.cell(r_idx, c_idx).text = val

    path = tmp_path / "table.docx"
    doc.save(str(path))

    output = MarkItDownConverter().convert(path)
    lines = output.splitlines()

    assert "| 2 | cups | flour |" in lines
    assert "| 1 | tsp | salt |" in lines


def test_markitdown_pdf_reportlab(tmp_path: Path) -> None:
    path = tmp_path / "pancakes.pdf"
    c = canvas.Canvas(str(path))
    c.drawString(72, 750, "Pancakes")
    c.drawString(72, 720, "Flour 2 cups")
    c.showPage()
    c.save()

    output = MarkItDownConverter().convert(path)
    assert "Flour 2 cups" in output


def test_markitdown_html_and_uppercase_extension(tmp_path: Path) -> None:
    html_path = tmp_path / "recipe.html"
    html_path.write_text(
        "<html><body><h2>Ingredients</h2><ul><li>2 cups flour</li></ul></body></html>",
        encoding="utf-8",
    )
    conv = MarkItDownConverter()
    html_lines = conv.convert(html_path).splitlines()
    assert "## Ingredients" in html_lines
    assert "* 2 cups flour" in html_lines

    doc = Document()
    doc.add_paragraph("Upper extension works.")
    upper_path = tmp_path / "RECIPE.DOCX"
    doc.save(str(upper_path))
    assert "Upper extension works." in conv.convert(upper_path)


def test_markitdown_zero_byte_docx_raises_runtime_error(tmp_path: Path) -> None:
    path = tmp_path / "empty_recipe.docx"
    path.write_bytes(b"")

    with pytest.raises(RuntimeError) as exc_info:
        MarkItDownConverter().convert(path)

    assert "empty_recipe.docx" in str(exc_info.value)
    assert exc_info.value.__cause__ is not None


def test_markitdown_truncated_pdf_raises_runtime_error(tmp_path: Path) -> None:
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog")

    with pytest.raises(RuntimeError) as exc_info:
        MarkItDownConverter().convert(path)

    assert "broken.pdf" in str(exc_info.value)
    assert exc_info.value.__cause__ is not None


def test_markitdown_unavailable_and_lazy_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    sample = tmp_path / "sample.html"
    sample.write_text("<p>Hi</p>", encoding="utf-8")

    conv = MarkItDownConverter()
    monkeypatch.setitem(sys.modules, "markitdown", None)
    assert conv.available() is False
    with pytest.raises(RuntimeError, match="markitdown is not installed"):
        conv.convert(sample)


def test_markitdown_reuses_single_instance(tmp_path: Path) -> None:
    html1 = tmp_path / "a.html"
    html2 = tmp_path / "b.html"
    html1.write_text("<p>One</p>", encoding="utf-8")
    html2.write_text("<p>Two</p>", encoding="utf-8")

    conv = MarkItDownConverter()
    assert conv._md is None
    assert "One" in conv.convert(html1)
    first_instance = conv._md
    assert first_instance is not None
    assert "Two" in conv.convert(html2)
    assert conv._md is first_instance


def test_discover_registers_builtin_converters() -> None:
    reg = discover()
    assert [c.name for c in reg.converters_for(".TXT")] == ["text_plain"]
    assert [c.name for c in reg.converters_for(".md")] == ["text_plain"]
    assert [c.name for c in reg.converters_for(".docx")] == ["markitdown"]
    assert [c.name for c in reg.converters_for(".pdf")] == ["markitdown"]
    assert [c.name for c in reg.converters_for(".html")] == ["markitdown"]
    assert [c.name for c in reg.converters_for(".htm")] == ["markitdown"]
    assert reg.converters_for(".pptx") == []
