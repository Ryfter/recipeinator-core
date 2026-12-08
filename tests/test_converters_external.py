from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from docx import Document

from recipeinator.plugins.converters import image_ocr, libreoffice_doc
from recipeinator.plugins.converters.image_ocr import ImageOcr
from recipeinator.plugins.converters.libreoffice_doc import LibreOfficeDoc
from recipeinator.plugins.registry import discover


def _write_recipe_txt(dest: Path) -> None:
    content = "PLUM CRUMBLE\tAlice Example\r\n6 med. plums\t1/2 c. flour\r\n"
    dest.write_bytes(b"\xef\xbb\xbf" + content.encode("utf-8"))


def test_libreoffice_doc_converts_and_builds_expected_argv(tmp_path: Path) -> None:
    src = tmp_path / "old.doc"
    src.write_bytes(b"\xd0\xcf\x11\xe0fake-legacy-doc-bytes")

    recorded: list[list[str]] = []
    seen_outdirs: list[Path] = []

    def fake_run(argv: list[str]) -> None:
        recorded.append(argv)
        outdir = Path(argv[argv.index("--outdir") + 1])
        seen_outdirs.append(outdir)
        out_txt = outdir / f"{Path(argv[-1]).stem}.txt"
        _write_recipe_txt(out_txt)

    text = LibreOfficeDoc(run=fake_run).convert(src)

    assert text == "PLUM CRUMBLE\tAlice Example\n6 med. plums\t1/2 c. flour\n"
    assert not text.startswith("\ufeff")

    assert len(recorded) == 1
    argv = recorded[0]
    assert argv[1].startswith("-env:UserInstallation=file://")
    assert "--headless" in argv
    assert "--convert-to" in argv
    assert argv[argv.index("--convert-to") + 1] == "txt:Text (encoded):UTF8"
    assert "--outdir" in argv
    assert argv[-1] == str(src)

    # Output dir was in system temp (not next to src) and cleaned up afterwards.
    outdir = seen_outdirs[0]
    assert outdir.parent != src.parent
    assert not outdir.exists()


def test_libreoffice_doc_uppercase_and_spaces_in_filename(tmp_path: Path) -> None:
    src = tmp_path / "GRANDMA CAKE.DOC"
    src.write_bytes(b"legacy doc content")

    recorded: list[list[str]] = []

    def fake_run(argv: list[str]) -> None:
        recorded.append(argv)
        outdir = Path(argv[argv.index("--outdir") + 1])
        out_txt = outdir / f"{Path(argv[-1]).stem}.txt"
        _write_recipe_txt(out_txt)

    text = LibreOfficeDoc(run=fake_run).convert(src)
    assert text == "PLUM CRUMBLE\tAlice Example\n6 med. plums\t1/2 c. flour\n"
    assert recorded[0][recorded[0].index("--convert-to") + 1] == "txt:Text (encoded):UTF8"
    assert recorded[0][-1] == str(src)


def test_libreoffice_doc_runner_error_raises_runtime_error(tmp_path: Path) -> None:
    src = tmp_path / "broken.doc"
    src.write_bytes(b"bad")

    def failing_run(argv: list[str]) -> None:
        raise subprocess.CalledProcessError(1, argv)

    with pytest.raises(RuntimeError) as exc_info:
        LibreOfficeDoc(run=failing_run).convert(src)

    assert "libreoffice" in str(exc_info.value).lower()
    assert src.name in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, subprocess.CalledProcessError)


def test_libreoffice_doc_missing_output_raises_runtime_error(tmp_path: Path) -> None:
    src = tmp_path / "silent.doc"
    src.write_bytes(b"doc bytes")

    def noop_run(argv: list[str]) -> None:
        return None

    with pytest.raises(RuntimeError) as exc_info:
        LibreOfficeDoc(run=noop_run).convert(src)

    assert "silent.doc" in str(exc_info.value)


def test_image_ocr_converts_and_cleans_text(tmp_path: Path) -> None:
    src = tmp_path / "card.png"
    src.write_bytes(b"fake png")

    assert ImageOcr(run=lambda argv: "Flour 2 cups\n").convert(src) == "Flour 2 cups\n"

    recorded: list[list[str]] = []

    def fake_run(argv: list[str]) -> str:
        recorded.append(argv)
        return "  Line 1\r\nLine 2\rLine 3\f\r\n\f"

    result = ImageOcr(run=fake_run).convert(src)
    assert result == "  Line 1\nLine 2\nLine 3\n"
    assert len(recorded) == 1
    assert recorded[0][1:] == [str(src), "stdout"]


def test_image_ocr_runner_error_raises_runtime_error(tmp_path: Path) -> None:
    src = tmp_path / "scan.jpg"
    src.write_bytes(b"fake jpg")

    def failing_run(argv: list[str]) -> str:
        raise subprocess.CalledProcessError(1, argv)

    with pytest.raises(RuntimeError) as exc_info:
        ImageOcr(run=failing_run).convert(src)

    assert "tesseract" in str(exc_info.value).lower()
    assert src.name in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, subprocess.CalledProcessError)


@pytest.mark.parametrize("raw_output", ["", "   \n\t\r\n\f  ", "\f\f"])
def test_image_ocr_empty_or_whitespace_raises_runtime_error(
    tmp_path: Path, raw_output: str
) -> None:
    src = tmp_path / "blank.png"
    src.write_bytes(b"fake png")

    with pytest.raises(RuntimeError) as exc_info:
        ImageOcr(run=lambda argv: raw_output).convert(src)

    assert "blank.png" in str(exc_info.value)


def test_missing_input_raises_file_not_found_without_calling_runner(
    tmp_path: Path,
) -> None:
    called = False

    def unexpected_doc_run(argv: list[str]) -> None:
        nonlocal called
        called = True

    def unexpected_ocr_run(argv: list[str]) -> str:
        nonlocal called
        called = True
        return "unreachable"

    missing_doc = tmp_path / "missing.doc"
    with pytest.raises(FileNotFoundError) as doc_exc:
        LibreOfficeDoc(run=unexpected_doc_run).convert(missing_doc)
    assert str(missing_doc) in str(doc_exc.value)
    assert called is False

    missing_img = tmp_path / "missing.png"
    with pytest.raises(FileNotFoundError) as img_exc:
        ImageOcr(run=unexpected_ocr_run).convert(missing_img)
    assert str(missing_img) in str(img_exc.value)
    assert called is False


def test_availability_and_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(libreoffice_doc, "FALLBACK_PATHS", ())
    monkeypatch.setattr(image_ocr, "FALLBACK_PATHS", ())
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    assert LibreOfficeDoc().available() is False
    assert ImageOcr().available() is False

    reg_unavailable = discover()
    assert reg_unavailable.converters_for(".doc") == []
    assert reg_unavailable.converters_for(".png") == []

    fake_bin = str(tmp_path / "fake-tool")
    monkeypatch.setattr(shutil, "which", lambda _name: fake_bin)

    assert LibreOfficeDoc().available() is True
    assert ImageOcr().available() is True

    reg_available = discover()
    assert [c.name for c in reg_available.converters_for(".doc")] == [
        "libreoffice_doc"
    ]
    assert [c.name for c in reg_available.converters_for(".png")] == ["image_ocr"]
    assert [c.name for c in reg_available.converters_for(".HEIC")] == ["image_ocr"]


def test_fallback_paths_used_when_which_returns_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    fake_soffice = tmp_path / "soffice"
    fake_soffice.write_text("stub", encoding="utf-8")
    fake_tesseract = tmp_path / "tesseract"
    fake_tesseract.write_text("stub", encoding="utf-8")

    monkeypatch.setattr(libreoffice_doc, "FALLBACK_PATHS", (fake_soffice,))
    monkeypatch.setattr(image_ocr, "FALLBACK_PATHS", (fake_tesseract,))

    assert libreoffice_doc.find_soffice() == str(fake_soffice)
    assert image_ocr.find_tesseract() == str(fake_tesseract)
    assert LibreOfficeDoc().available() is True
    assert ImageOcr().available() is True


@pytest.mark.skipif(not LibreOfficeDoc().available(), reason="soffice missing")
def test_libreoffice_doc_smoke_real_soffice(tmp_path: Path) -> None:
    docx_path = tmp_path / "smoke.docx"
    doc = Document()
    doc.add_paragraph("Secret pancake batter recipe")
    doc.save(str(docx_path))

    doc_path = tmp_path / "smoke.doc"
    docx_path.rename(doc_path)

    output = LibreOfficeDoc().convert(doc_path)
    assert "Secret pancake batter recipe" in output
