"""Tests for built-in AI supplier plugins (PromptFile and OpenAICompat)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from recipeinator.plugins.ai import OpenAICompat, PromptFile
from recipeinator.plugins.base import AiSupplier, Converter, NeedsManualStep
from recipeinator.plugins.registry import Registry


def _ok_response(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"role": "assistant", "content": content}}]},
    )


def test_openai_compat_success_plain_prompt_and_auth():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _ok_response("  Hello recipe!\n")

    supplier = OpenAICompat(
        base_url="http://localhost:11434/v1",
        model="llama3",
        api_key="k",
        transport=httpx.MockTransport(handler),
    )

    reply = supplier.complete("Extract the recipe.")

    assert reply == "  Hello recipe!\n"
    assert len(captured) == 1
    req = captured[0]
    assert req.method == "POST"
    assert req.url.path.endswith("/chat/completions")
    assert str(req.url) == "http://localhost:11434/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer k"

    body = json.loads(req.content)
    assert body == {
        "model": "llama3",
        "messages": [{"role": "user", "content": "Extract the recipe."}],
    }
    assert isinstance(body["messages"][0]["content"], str)


@pytest.mark.parametrize("api_key", [None, ""])
def test_openai_compat_omits_auth_header_when_no_key(api_key: str | None):
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _ok_response("ok")

    supplier = OpenAICompat(
        base_url="http://localhost:11434/v1",
        model="llama3",
        api_key=api_key,
        transport=httpx.MockTransport(handler),
    )

    assert supplier.complete("hi") == "ok"
    assert "authorization" not in captured[0].headers


def test_openai_compat_gemini_trailing_slash_no_double_slash():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _ok_response("ok")

    supplier = OpenAICompat(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        model="gemini-2.5-flash",
        api_key="secret",
        transport=httpx.MockTransport(handler),
    )

    assert supplier.complete("hi") == "ok"
    url_str = str(captured[0].url)
    assert "//chat" not in url_str
    assert (
        url_str
        == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )


def test_openai_compat_images_encoded_in_order(tmp_path: Path):
    png_bytes = b"\x89PNG\r\n\x1a\nfake-png"
    jpg_bytes = b"\xff\xd8\xff\xe0fake-jpg"
    img1 = tmp_path / "photo.png"
    img2 = tmp_path / "SCAN.JPG"
    img1.write_bytes(png_bytes)
    img2.write_bytes(jpg_bytes)

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _ok_response("parsed")

    supplier = OpenAICompat(
        base_url="https://example.test/v1",
        model="vision-model",
        transport=httpx.MockTransport(handler),
    )

    assert supplier.complete("Read these", images=[img1, img2]) == "parsed"

    body = json.loads(captured[0].content)
    content = body["messages"][0]["content"]
    assert isinstance(content, list)
    assert content == [
        {"type": "text", "text": "Read these"},
        {
            "type": "image_url",
            "image_url": {
                "url": f"data:image/png;base64,{base64.b64encode(png_bytes).decode('ascii')}"
            },
        },
        {
            "type": "image_url",
            "image_url": {
                "url": f"data:image/jpeg;base64,{base64.b64encode(jpg_bytes).decode('ascii')}"
            },
        },
    ]


@pytest.mark.parametrize(
    ("filename", "expected_mime"),
    [
        ("a.jpeg", "image/jpeg"),
        ("b.HEIC", "image/heic"),
        ("c.webp", "image/webp"),
        ("d.gif", "image/gif"),
    ],
)
def test_openai_compat_supported_image_mime_types(
    tmp_path: Path, filename: str, expected_mime: str
):
    img = tmp_path / filename
    img.write_bytes(b"img-data")
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _ok_response("ok")

    supplier = OpenAICompat(
        base_url="https://example.test/v1",
        model="vision-model",
        transport=httpx.MockTransport(handler),
    )
    supplier.complete("hi", images=[img])

    content = json.loads(captured[0].content)["messages"][0]["content"]
    assert content[1]["image_url"]["url"].startswith(f"data:{expected_mime};base64,")


def test_openai_compat_unsupported_image_suffix_raises_before_http(tmp_path: Path):
    bad_img = tmp_path / "picture.bmp"
    bad_img.write_bytes(b"BM")
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return _ok_response("ok")

    supplier = OpenAICompat(
        base_url="https://example.test/v1",
        model="vision-model",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(ValueError):
        supplier.complete("hi", images=[bad_img])
    assert not called


def test_openai_compat_missing_image_propagates_oserror_before_http(tmp_path: Path):
    missing = tmp_path / "does-not-exist.png"
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return _ok_response("ok")

    supplier = OpenAICompat(
        base_url="https://example.test/v1",
        model="vision-model",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(OSError):
        supplier.complete("hi", images=[missing])
    assert not called


def test_openai_compat_http_500_raises_and_redacts_key():
    secret = "sk-super-secret-key-12345"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            500,
            text=f"server error echoing {secret} " + ("x" * 300),
        )

    supplier = OpenAICompat(
        base_url="https://example.test/v1",
        model="m",
        api_key=secret,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(RuntimeError) as exc_info:
        supplier.complete("hi")

    msg = str(exc_info.value)
    assert "500" in msg
    assert secret not in msg
    assert "***" in msg


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not-json"),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{}]}),
        httpx.Response(200, json={"choices": [{"message": {}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": 123}}]}),
        httpx.Response(200, json=["not-a-dict"]),
    ],
)
def test_openai_compat_malformed_responses_raise_runtime_error(
    response: httpx.Response,
):
    secret = "sk-never-leak-me"
    supplier = OpenAICompat(
        base_url="https://example.test/v1",
        model="m",
        api_key=secret,
        transport=httpx.MockTransport(lambda _req: response),
    )

    with pytest.raises(RuntimeError, match="malformed response") as exc_info:
        supplier.complete("hi")
    assert secret not in str(exc_info.value)


def test_openai_compat_network_error_chained_without_key():
    secret = "sk-top-secret-999"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed with {secret}", request=request)

    supplier = OpenAICompat(
        base_url="https://example.test/v1",
        model="m",
        api_key=secret,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(RuntimeError) as exc_info:
        supplier.complete("hi")

    msg = str(exc_info.value)
    assert "ConnectError" in msg
    assert secret not in msg
    assert isinstance(exc_info.value.__cause__, httpx.ConnectError)


def test_openai_compat_availability_and_repr():
    secret = "sk-private-token"
    empty = OpenAICompat(base_url="   ", model="m", api_key=secret)
    assert empty.available() is False
    with pytest.raises(RuntimeError):
        empty.complete("hi")

    ready = OpenAICompat(
        base_url="https://example.test/v1", model="gpt-4o", api_key=secret
    )
    assert ready.available() is True
    rendered = repr(ready)
    assert "https://example.test/v1" in rendered
    assert "gpt-4o" in rendered
    assert secret not in rendered


def test_prompt_file_sequential_numbering_and_second_instance(tmp_path: Path):
    out_dir = tmp_path / "new_output_dir"
    pf1 = PromptFile(out_dir)
    assert pf1.available() is True

    with pytest.raises(NeedsManualStep) as exc1:
        pf1.complete("First prompt\n")
    assert exc1.value.prompt_path == out_dir / "prompts" / "0001.md"
    assert exc1.value.prompt_path.read_text(encoding="utf-8") == "First prompt\n"
    assert "## Images" not in exc1.value.prompt_path.read_text(encoding="utf-8")

    with pytest.raises(NeedsManualStep) as exc2:
        pf1.complete("Second prompt")
    assert exc2.value.prompt_path == out_dir / "prompts" / "0002.md"
    assert exc2.value.prompt_path.read_text(encoding="utf-8") == "Second prompt"

    pf2 = PromptFile(out_dir)
    with pytest.raises(NeedsManualStep) as exc3:
        pf2.complete("Third prompt")
    assert exc3.value.prompt_path == out_dir / "prompts" / "0003.md"
    assert exc3.value.prompt_path.read_text(encoding="utf-8") == "Third prompt"


def test_prompt_file_respects_gaps_and_ignores_other_files(tmp_path: Path):
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir(parents=True)
    (prompts_dir / "0001.md").write_text("one", encoding="utf-8")
    (prompts_dir / "0003.md").write_text("three", encoding="utf-8")
    (prompts_dir / "README.md").write_text("readme", encoding="utf-8")
    (prompts_dir / "notes.txt").write_text("notes", encoding="utf-8")
    (prompts_dir / "099.md").write_text("short", encoding="utf-8")

    pf = PromptFile(tmp_path)
    with pytest.raises(NeedsManualStep) as exc:
        pf.complete("Fourth")

    assert exc.value.prompt_path == prompts_dir / "0004.md"
    assert (prompts_dir / "0001.md").read_text(encoding="utf-8") == "one"
    assert (prompts_dir / "0003.md").read_text(encoding="utf-8") == "three"
    assert (prompts_dir / "0004.md").read_text(encoding="utf-8") == "Fourth"


def test_prompt_file_lists_images_without_reading_them(tmp_path: Path):
    pf = PromptFile(tmp_path)
    img_a = Path("/nonexistent/dir/first.png")
    img_b = Path("relative/second.jpg")

    with pytest.raises(NeedsManualStep) as exc:
        pf.complete("Describe these images.\n\n", images=[img_a, img_b])

    text = exc.value.prompt_path.read_text(encoding="utf-8")
    assert text == (
        "Describe these images.\n\n"
        "## Images\n\n"
        f"- {img_a}\n"
        f"- {img_b}\n"
    )


def test_prompt_file_preserves_unresolved_relative_out_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    pf = PromptFile(Path("rel_out"))

    with pytest.raises(NeedsManualStep) as exc:
        pf.complete("hi")

    assert exc.value.prompt_path == Path("rel_out/prompts/0001.md")
    assert not exc.value.prompt_path.is_absolute()


def test_prompt_file_five_digit_rollover(tmp_path: Path):
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir(parents=True)
    (prompts_dir / "9999.md").write_text("nine-nine-nine-nine", encoding="utf-8")

    pf = PromptFile(tmp_path)
    with pytest.raises(NeedsManualStep) as exc1:
        pf.complete("ten-thousand")
    assert exc1.value.prompt_path == prompts_dir / "10000.md"

    with pytest.raises(NeedsManualStep) as exc2:
        pf.complete("ten-thousand-one")
    assert exc2.value.prompt_path == prompts_dir / "10001.md"


def test_protocol_compliance_and_registry_registration(tmp_path: Path):
    pf = PromptFile(tmp_path)
    oa = OpenAICompat(base_url="https://example.test/v1", model="m")

    for supplier in (pf, oa):
        assert isinstance(supplier, AiSupplier)
        assert not isinstance(supplier, Converter)

    registry = Registry()
    registry.register(pf)
    registry.register(oa)

    assert registry.ai("prompt_file") is pf
    assert registry.ai("openai_compat") is oa
