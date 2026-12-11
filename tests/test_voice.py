"""Tests for hands-free voice commands in cook mode."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app

NODE = shutil.which("node")
SCRIPT_RE = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.DOTALL | re.IGNORECASE)

NEXT_PHRASES = [
    "next",
    "next step",
    "go next",
    "go to the next step",
    "okay next",
    "ok next",
    "continue",
    "go on",
    "forward",
    "next one",
]
BACK_PHRASES = [
    "back",
    "go back",
    "previous",
    "previous step",
    "last step",
    "go to the previous step",
    "step back",
]
REPEAT_PHRASES = [
    "repeat",
    "repeat that",
    "again",
    "say again",
    "say that again",
    "read it",
    "read that",
    "read it again",
    "read step",
]
TIMER_PHRASES = [
    "start timer",
    "start the timer",
    "timer",
    "set timer",
    "start a timer",
]
STOP_TIMER_PHRASES = [
    "stop timer",
    "stop the timer",
    "pause timer",
    "pause the timer",
    "cancel timer",
]

CASES = []
for _phrase in NEXT_PHRASES:
    CASES.append((_phrase, "next"))
for _phrase in BACK_PHRASES:
    CASES.append((_phrase, "back"))
for _phrase in REPEAT_PHRASES:
    CASES.append((_phrase, "repeat"))
for _phrase in TIMER_PHRASES:
    CASES.append((_phrase, "timer"))
for _phrase in STOP_TIMER_PHRASES:
    CASES.append((_phrase, "stop-timer"))

CASES.extend(
    [
        ("hey next", "next"),
        ("please next", "next"),
        ("okay next please", "next"),
        ("hey back please", "back"),
        ("please previous step", "back"),
        ("okay repeat please", "repeat"),
        ("hey start timer", "timer"),
        ("please timer", "timer"),
        ("okay stop timer", "stop-timer"),
        ("please pause the timer", "stop-timer"),
        ("timer please", "timer"),
        ("stop timer please", "stop-timer"),
        ("please go to the next step please", "next"),
        ("okay go to the previous step please", "back"),
        ("NEXT", "next"),
        ("Next step!", "next"),
        ("  next   step  ", "next"),
        ("Go back.", "back"),
        ("Repeat that?", "repeat"),
        ("START TIMER", "timer"),
        ("Stop the timer!", "stop-timer"),
        ("Next, please.", "next"),
        ("", None),
        ("   ", None),
        ("step", None),
        ("stop", None),
        ("go", None),
        ("the next pot", None),
        ("I need the next one now", None),
        ("feedback", None),
        ("backwards", None),
        ("please", None),
        ("okay", None),
        ("start", None),
        ("pause", None),
        ("one two three four five", None),
        ("please tell me the next step", None),
        ("next step now please tell me", None),
        ("okay okay next", None),
        ("next please please", None),
        ("timer please now", None),
        ("next please now", None),
        (None, None),
        (42, None),
        (True, None),
        (3.5, None),
    ]
)


def _voice_js_path() -> Path:
    candidates = []
    try:
        import recipeinator.web as web_module

        web_file = getattr(web_module, "__file__", None)
        if web_file:
            candidates.append(
                Path(web_file).resolve().parent / "static" / "voice-commands.js"
            )
    except Exception:
        pass
    candidates.append(
        Path(__file__).resolve().parents[1]
        / "src"
        / "recipeinator"
        / "web"
        / "static"
        / "voice-commands.js"
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[-1]


def _match_command(value):
    path = _voice_js_path()
    script = (
        "const { matchCommand } = require("
        + json.dumps(str(path))
        + ");"
        + "const fs = require('fs');"
        + "const input = JSON.parse(fs.readFileSync(0, 'utf8'));"
        + "process.stdout.write(JSON.stringify(matchCommand(input)));"
    )
    out = subprocess.run(
        [NODE, "-e", script],
        input=json.dumps(value),
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert out.returncode == 0, out.stderr[:400]
    return json.loads(out.stdout) if out.stdout else None


def _client(tmp_path, *, instructions=None):
    db = tmp_path / "voice.db"
    if instructions is None:
        instructions = ["Mix well.", "Bake for 20 minutes.", "Serve warm."]
    recipe = Recipe(
        title="Voice Soup",
        recipe_id="voice-one",
        info={"Category": "Dinner", "Servings": "4"},
        ingredients=[
            Ingredient(amount="1", unit="cup", name="flour", preparation=None)
        ],
        instructions=instructions,
    )
    with open_store(db) as store:
        assert store.add_markdown(render_markdown(recipe)) == []
    return TestClient(create_app(db))


@pytest.mark.skipif(NODE is None, reason="node is not installed")
@pytest.mark.parametrize("text,expected", CASES)
def test_match_command_table_via_node(text, expected):
    assert _match_command(text) == expected


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_stop_timer_wins_over_timer_and_feedback_is_null():
    assert _match_command("stop timer") == "stop-timer"
    assert _match_command("stop the timer") == "stop-timer"
    assert _match_command("timer") == "timer"
    assert _match_command("feedback") is None


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_voice_commands_js_parses_with_node():
    out = subprocess.run(
        [NODE, "--check", str(_voice_js_path())],
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert out.returncode == 0, out.stderr[:400]


def test_voice_commands_js_is_served_with_javascript_content_type(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/static/voice-commands.js")
    assert resp.status_code == 200
    content_type = resp.headers.get("content-type", "").lower()
    assert "javascript" in content_type
    assert "matchCommand" in resp.text


def test_cook_page_voice_controls_and_note(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/recipes/voice-one/cook")
    assert resp.status_code == 200
    text = resp.text
    # The link carries a version stamp so browsers fetch the new file after an update.
    tag = '<script src="/static/voice-commands.js?v='
    assert tag in text
    assert text.index(tag) < text.index("showStep")
    assert '<button type="button" id="cook-voice"' in text
    assert "Hands-free: off" in text
    assert 'id="cook-voice-status"' in text
    assert '<p id="cook-voice-status"' in text
    assert 'aria-live="polite"' in text
    note = (
        "Say: next, back, repeat, start timer. Voice uses your browser's "
        "speech service; some browsers send the audio to their maker."
    )
    assert note in text
    assert "min-height: 48px" in text
    assert ".cook-voice" in text
    for element_id in ["cook-prev", "cook-next", "cook-step-counter", "cook-steps"]:
        assert f'id="{element_id}"' in text
    assert ">Previous</button>" in text
    assert ">Next</button>" in text
    assert "PageDown" in text
    assert "PageUp" in text
    assert "ArrowRight" in text
    assert "ArrowLeft" in text


def test_cook_page_voice_button_is_not_auto_started(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/recipes/voice-one/cook")
    assert resp.status_code == 200
    match = re.search(r'<button[^>]*\bid="cook-voice"[^>]*>', resp.text)
    assert match is not None
    tag = match.group(0)
    assert 'type="button"' in tag
    assert "onclick" not in tag.lower()
    assert 'getElementById("cook-voice").click' not in resp.text
    assert "voiceButton.click" not in resp.text
    assert "Hands-free: off" in resp.text


def test_cook_page_voice_script_features(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/recipes/voice-one/cook")
    assert resp.status_code == 200
    text = resp.text
    assert "window.SpeechRecognition" in text
    assert "webkitSpeechRecognition" in text
    assert "window.isSecureContext === false" in text
    assert "Voice is not supported in this browser." in text
    assert "Voice needs a secure (https) address." in text
    assert "Hands-free: on (listening)" in text
    assert 'setAttribute("aria-pressed", "true")' in text
    assert "continuous = true" in text
    assert "interimResults = false" in text
    assert 'document.documentElement.lang || "en-US"' in text
    assert "recognition.onresult" in text
    assert "recognition.onend" in text
    assert "recognition.start()" in text
    assert "pagehide" in text
    assert "matchCommand" in text
    assert 'Heard: "' in text
    assert "speechSynthesis" in text


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_cook_page_inline_scripts_parse(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/recipes/voice-one/cook")
    assert resp.status_code == 200
    scripts = [script for script in SCRIPT_RE.findall(resp.text) if script.strip()]
    assert scripts
    for i, script in enumerate(scripts):
        out = subprocess.run(
            [NODE, "--check", "--input-type=commonjs", "-"],
            input=script,
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert out.returncode == 0, f"inline script #{i}: {out.stderr[:400]}"
