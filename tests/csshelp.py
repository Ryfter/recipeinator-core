from pathlib import Path
import re

STATIC = Path(__file__).resolve().parents[1] / "src" / "recipeinator" / "web" / "static"
TEMPLATES = STATIC.parent / "templates"


def base_html() -> str:
    return (TEMPLATES / "base.html").read_text(encoding="utf-8")


def css_text() -> str:
    """app.css + theme.css + any <style> blocks left in base.html, concatenated in cascade order."""
    parts = [
        (STATIC / "app.css").read_text(encoding="utf-8"),
        (STATIC / "theme.css").read_text(encoding="utf-8"),
    ]
    parts += re.findall(r"<style>(.*?)</style>", base_html(), re.S)
    return "\n".join(parts)
