"""Fetch a web page safely and extract its schema.org Recipe."""

from __future__ import annotations

import dataclasses
import time
from dataclasses import dataclass
from typing import Any
from html.parser import HTMLParser
import ipaddress
import json
import re
import socket
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.measurements import normalize_ingredient
from recipeinator.instructions import group_method_instructions
from recipeinator.model import Ingredient, Recipe, slug_id
from recipeinator.parse.ingredients import parse_ingredient_line

try:
    from recipeinator.validate import validate_markdown
except Exception:
    try:
        from recipeinator.validation import validate_markdown
    except Exception:
        validate_markdown = None

__all__ = [
    "FetchError",
    "Page",
    "Result",
    "extract_recipe",
    "fetch_page",
    "import_url",
    "page_text",
    "MAX_PAGE_TEXT",
]

# The most visible page text kept for the no-markup fallback (shown, or handed to the reader computer).
MAX_PAGE_TEXT = 30_000
_MAX_SECONDS = 30.0
_MAX_BYTES = 3 * 1024 * 1024
_MAX_REDIRECTS = 5
_MAX_ITEMS = 200
_MAX_STORY_CHARS = 600
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_CGNAT_NETWORK = ipaddress.ip_network(((100 << 24) | (64 << 16), 10))
_CHARSET_RE = re.compile(r'charset\s*=\s*"?([^";\s]+)', re.IGNORECASE)


class FetchError(Exception):
    """A page could not be fetched safely."""


@dataclass(frozen=True)
class Page:
    url: str
    html: str


@dataclass(frozen=True)
class Result:
    ok: bool
    markdown: str
    title: str
    problems: tuple[str, ...] = ()
    # Set only when the page has no recipe markup: its visible text, title and final address, for the fallback.
    page_text: str = ""
    page_title: str = ""
    page_url: str = ""


def _split_url(raw):
    if not isinstance(raw, str):
        raise FetchError("Enter a web address.")
    text = raw.strip()
    if (
        not text
        or "\\" in text
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text)
    ):
        raise FetchError("Enter a web address.")
    try:
        parts = urlsplit(text)
    except ValueError:
        raise FetchError("That address is not valid.") from None
    if parts.scheme.casefold() not in ("http", "https"):
        raise FetchError("Only http and https addresses are allowed.")
    if "@" in parts.netloc:
        raise FetchError("That address cannot include login details.")
    try:
        port = parts.port
        host = parts.hostname
    except ValueError:
        raise FetchError("That address is not allowed.") from None
    if port not in (None, 80, 443):
        raise FetchError("That address is not allowed.")
    if not host or "%" in host:
        raise FetchError("That address is not valid.")
    return parts, host, port


def _logical_url(parts) -> str:
    return urlunsplit(
        (parts.scheme.casefold(), parts.netloc, parts.path, parts.query, "")
    )


_NAT64_NETWORK = ipaddress.ip_network("64:ff9b::/96")


def _is_public_address(ip) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return _is_public_address(mapped)
        if ip.sixtofour is not None and not _is_public_address(ip.sixtofour):
            return False
        if ip in _NAT64_NETWORK:  # a gateway turns these into IPv4 traffic, so judge the address inside
            return _is_public_address(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    if (
        ip.is_unspecified
        or ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
    ):
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK:
        return False
    return ip.is_global


def _wire_host(host: str) -> str:
    if host.isascii():
        return host
    try:
        return host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        return host


def _system_addresses(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(
            _wire_host(host),
            None,
            socket.AF_UNSPEC,
            socket.SOCK_STREAM,
        )
        addresses: list[str] = []
        for info in infos:
            try:
                text = str(info[4][0])
            except Exception:
                continue
            if text not in addresses:
                addresses.append(text)
        return addresses
    except Exception:
        raise FetchError("Could not find that site.") from None


def _address_objects(host: str, resolver):
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass

    labels = host.rstrip(".").split(".")

    def _numeric_label(label: str) -> bool:
        lowered = label.casefold()
        if lowered.startswith("0x"):
            body = lowered[2:]
            return bool(body) and all(
                char in "0123456789abcdef" for char in body
            )
        return bool(lowered) and all("0" <= char <= "9" for char in lowered)

    if ":" in host or "%" in host or (
        len(labels) <= 4 and all(_numeric_label(label) for label in labels)
    ):
        raise FetchError("That address is not allowed.")

    if resolver is None:
        raw = _system_addresses(host)
    else:
        try:
            raw = resolver(host)
        except Exception:
            raise FetchError("Could not find that site.") from None

    if raw is None:
        raise FetchError("Could not find that site.")
    if isinstance(
        raw,
        (str, bytes, ipaddress.IPv4Address, ipaddress.IPv6Address),
    ):
        raw = [raw]
    try:
        values = list(raw)
    except Exception:
        raise FetchError("Could not find that site.") from None

    addresses = []
    for value in values:
        if isinstance(value, bytes):
            try:
                text = value.decode("ascii")
            except UnicodeDecodeError:
                raise FetchError("Could not find that site.") from None
        else:
            text = str(value).strip()
        if text.startswith("[") and text.endswith("]"):
            text = text[1:-1]
        if "%" in text:
            raise FetchError("Could not find that site.")
        try:
            addresses.append(ipaddress.ip_address(text))
        except ValueError:
            raise FetchError("Could not find that site.") from None
    if not addresses:
        raise FetchError("Could not find that site.")
    return addresses


def _pinned_url(parts, address) -> str:
    host = f"[{address}]" if address.version == 6 else str(address)
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    return urlunsplit(
        (parts.scheme.casefold(), host, parts.path, parts.query, "")
    )


def _decode_body(body: bytes, headers: httpx.Headers) -> str:
    match = _CHARSET_RE.search(headers.get("content-type", ""))
    charset = match.group(1).strip().strip("\"'") if match else "utf-8"
    try:
        return body.decode(charset, errors="replace")
    except (LookupError, ValueError):
        return body.decode("utf-8", errors="replace")


def fetch_page(
    url: str,
    *,
    transport: httpx.BaseTransport | None = None,
    resolver=None,
) -> Page:
    """Fetch an HTML page, pinning validated IP addresses and limits."""
    current = url
    redirects = 0

    deadline = time.monotonic() + _MAX_SECONDS  # the per-read timeout alone lets a slow page hold on for ever
    while True:
        parts, host, _port = _split_url(current)
        if time.monotonic() > deadline:
            raise FetchError("That page took too long.")
        addresses = _address_objects(host, resolver)
        if any(not _is_public_address(address) for address in addresses):
            raise FetchError("That address is not allowed.")

        logical = _logical_url(parts)
        redirect_to: str | None = None

        try:
            wire_host = _wire_host(host)
            host_header = f"[{wire_host}]" if ":" in wire_host else wire_host
            with httpx.Client(
                transport=transport,
                trust_env=False,
                timeout=httpx.Timeout(10.0),
                follow_redirects=False,
            ) as client:
                with client.stream(
                    "GET",
                    _pinned_url(parts, addresses[0]),
                    headers={
                        "Host": host_header,
                        "User-Agent": "Recipeinator",
                    },
                    extensions={"sni_hostname": wire_host},
                ) as response:
                    if response.status_code in _REDIRECT_STATUSES:
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError("That page could not be read.")
                        if redirects >= _MAX_REDIRECTS:
                            raise FetchError(
                                "That page redirects too many times."
                            )
                        redirects += 1
                        redirect_to = urljoin(logical, location.strip())
                    elif not 200 <= response.status_code < 300:
                        raise FetchError("That page could not be read.")
                    else:
                        content_type = response.headers.get(
                            "content-type", ""
                        )
                        main_type = (
                            content_type.split(";", 1)[0].strip().casefold()
                        )
                        if main_type not in _HTML_TYPES:
                            raise FetchError(
                                "Only HTML pages can be imported."
                            )
                        body = bytearray()
                        try:
                            for chunk in response.iter_bytes():
                                if not chunk:
                                    continue
                                if time.monotonic() > deadline:
                                    raise FetchError("That page took too long.")
                                if len(body) + len(chunk) > _MAX_BYTES:
                                    raise FetchError("That page is too large.")
                                body.extend(chunk)
                        except RuntimeError:
                            if body:
                                raise FetchError(
                                    "That page could not be read."
                                ) from None
                            cached = response.read()
                            if len(cached) > _MAX_BYTES:
                                raise FetchError("That page is too large.")
                            body = bytearray(cached)
                        return Page(
                            logical,
                            _decode_body(bytes(body), response.headers),
                        )
        except FetchError:
            raise
        except httpx.HTTPError as exc:
            raise FetchError("That page could not be read.") from exc
        except Exception as exc:
            raise FetchError("That page could not be read.") from exc

        if redirect_to is None:
            raise FetchError("That page could not be read.")
        current = redirect_to


class _TextExtractor(HTMLParser):
    _SPACE_TAGS = frozenset(
        {
            "address",
            "article",
            "blockquote",
            "br",
            "div",
            "dl",
            "dt",
            "dd",
            "figcaption",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "li",
            "ol",
            "p",
            "pre",
            "section",
            "table",
            "td",
            "th",
            "tr",
            "ul",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs) -> None:
        tag = tag.casefold()
        if tag in ("script", "style"):
            self._skip += 1
            return
        if not self._skip and tag in self._SPACE_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag) -> None:
        tag = tag.casefold()
        if tag in ("script", "style"):
            if self._skip:
                self._skip -= 1
            return
        if not self._skip and tag in self._SPACE_TAGS:
            self.parts.append(" ")

    def handle_data(self, data) -> None:
        if not self._skip:
            self.parts.append(data)


def _clean_text(value) -> str:
    if value is None:
        return ""
    original = str(value)
    parser = _TextExtractor()
    try:
        parser.feed(original)
        parser.close()
    except Exception:
        return " ".join(re.sub(r"(?s)<[^>]*>", " ", original).split())
    return " ".join("".join(parser.parts).replace("\xa0", " ").split())


def _plain(value) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, dict):
        for key in ("text", "name", "@value", "value"):
            if key in value:
                result = _plain(value[key])
                if result:
                    return result
        return ""
    if isinstance(value, (list, tuple)):
        for item in value:
            result = _plain(item)
            if result:
                return result
        return ""
    return _clean_text(value)


class _VisibleTextExtractor(_TextExtractor):
    """The text a reader sees, a line per block, without scripts, menus, forms and footers; keeps the <title>."""

    _HIDDEN_TAGS = frozenset(
        {"script", "style", "noscript", "template", "svg", "nav", "footer", "aside", "form", "select",
         "button", "iframe", "head"}
    )
    _HIDDEN_ROLES = frozenset({"navigation", "contentinfo", "search", "menu", "menubar"})

    def __init__(self) -> None:
        super().__init__()
        self.title_parts: list[str] = []
        self._hidden: list[str] = []  # open tags of the element being skipped, innermost last
        self._in_title = False

    def handle_starttag(self, tag, attrs) -> None:
        tag = tag.casefold()
        if tag == "title":
            self._in_title = True
            return
        if self._hidden:
            if tag == self._hidden[0]:
                self._hidden.append(tag)
            return
        role = next((str(value or "").casefold() for name, value in attrs if name == "role"), "")
        if tag in self._HIDDEN_TAGS or role in self._HIDDEN_ROLES or any(name == "hidden" for name, _ in attrs):
            self._hidden.append(tag)
            return
        if tag in self._SPACE_TAGS:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs) -> None:
        if not self._hidden and tag.casefold() == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag) -> None:
        tag = tag.casefold()
        if tag == "title":
            self._in_title = False
            return
        if self._hidden:
            if tag == self._hidden[0]:
                self._hidden.pop()
            return
        if tag in self._SPACE_TAGS:
            self.parts.append("\n")

    def handle_data(self, data) -> None:
        if self._in_title:
            self.title_parts.append(data)
        elif not self._hidden:
            self.parts.append(data)


def page_text(html: str, limit: int = MAX_PAGE_TEXT) -> tuple[str, str]:
    """(title, visible text) of a page: one line per block, blank runs squeezed, cut to limit characters."""
    if isinstance(html, (bytes, bytearray)):
        html = bytes(html).decode("utf-8", errors="replace")
    parser = _VisibleTextExtractor()
    try:
        parser.feed(str(html or ""))
        parser.close()
    except Exception:
        pass
    title = " ".join("".join(parser.title_parts).replace("\xa0", " ").split())
    lines: list[str] = []
    for raw in "".join(parser.parts).replace("\xa0", " ").splitlines():
        line = " ".join(raw.split())
        if line or (lines and lines[-1]):
            lines.append(line)
    text = "\n".join(lines).strip()
    return title[:300], text[:limit].rstrip()


class _ScriptExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[str] = []
        self._parts: list[str] | None = None

    def handle_starttag(self, tag, attrs) -> None:
        if tag.casefold() != "script" or self._parts is not None:
            return
        attr_map = {
            str(name).casefold(): (value or "") for name, value in attrs
        }
        type_value = attr_map.get("type", "").split(";", 1)[0].strip()
        if type_value.casefold() == "application/ld+json":
            self._parts = []

    def handle_data(self, data) -> None:
        if self._parts is not None:
            self._parts.append(data)

    def handle_endtag(self, tag) -> None:
        if tag.casefold() == "script" and self._parts is not None:
            self.scripts.append("".join(self._parts))
            self._parts = None

    def close(self) -> None:
        try:
            super().close()
        finally:
            if self._parts is not None:
                self.scripts.append("".join(self._parts))
                self._parts = None


def _collect_type_names(value, names: set[str]) -> None:
    if value is None:
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_type_names(item, names)
        return
    if isinstance(value, dict):
        for key in ("@id", "@value", "@type"):
            if key in value:
                _collect_type_names(value[key], names)
        return
    text = str(value).strip().rstrip("/")
    text = re.split(r"[:/#]", text)[-1].strip().casefold()
    if text:
        names.add(text)


def _type_names(value: dict) -> set[str]:
    names: set[str] = set()
    _collect_type_names(value.get("@type"), names)
    return names


def _recipe_candidates(value):
    if isinstance(value, dict):
        if "recipe" in _type_names(value):
            yield value
        graph = value.get("@graph")
        if graph is not None:
            yield from _recipe_candidates(graph)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _recipe_candidates(item)


def _pieces_from_tags(text: str, open_pattern: str, close_pattern: str) -> list[str]:
    matches = list(re.finditer(open_pattern, text, re.IGNORECASE))
    pieces: list[str] = []
    for index, match in enumerate(matches):
        stop = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        segment = text[match.end() : stop]
        closing = re.search(close_pattern, segment, re.IGNORECASE)
        if closing:
            segment = segment[: closing.start()]
        piece = _clean_text(segment)
        if piece:
            pieces.append(piece)
    return pieces


def _format_safe(text: str) -> str:
    """Neutralise characters that are structure in the recipe Markdown format."""
    return re.sub(r"^[#>\s]+", "", str(text).replace("|", "/")).strip()


def _text_pieces(text: str) -> list[str]:
    lowered = text.casefold()
    if "<li" in lowered:
        pieces = _pieces_from_tags(text, r"<li\b[^>]*>", r"</li\s*>")
        if pieces:
            return pieces
    if "<p" in lowered:
        pieces = _pieces_from_tags(text, r"<p\b[^>]*>", r"</p\s*>")
        if pieces:
            return pieces
    if "<div" in lowered:
        pieces = _pieces_from_tags(text, r"<div\b[^>]*>", r"</div\s*>")
        if pieces:
            return pieces
    if re.search(r"<br\b", text, re.IGNORECASE):
        pieces = [_clean_text(piece) for piece in re.split(r"(?is)<br\b[^>]*>", text)]
        pieces = [piece for piece in pieces if piece]
        if len(pieces) > 1:
            return pieces
    if "\n" in text:
        # A break before a lowercase word, mid-sentence, is wrapping rather than a new item.
        text = re.sub(r"(?<![.!?:\s])[ \t\r]*\n[ \t\r]*(?=[a-z])", " ", text)
        lines = [_clean_text(line) for line in text.splitlines()]
        lines = [line for line in lines if line]
        if len(lines) > 1:
            return lines
    cleaned = _clean_text(text)
    return [cleaned] if cleaned else []


def _ingredient_from_line(line: str) -> Ingredient | None:
    cleaned = _format_safe(_clean_text(line))
    if not cleaned:
        return None
    try:
        parsed = parse_ingredient_line(cleaned)
    except Exception:
        return normalize_ingredient(
            Ingredient(None, None, cleaned, None),
            allow_case_t=True,
            source_text=cleaned,
        )
    name = _clean_text(parsed.name)
    if not name:
        return normalize_ingredient(
            Ingredient(None, None, cleaned, None),
            allow_case_t=True,
            source_text=cleaned,
        )
    return normalize_ingredient(
        Ingredient(
            amount=_clean_text(parsed.amount) or None,
            unit=_clean_text(parsed.unit) or None,
            name=name,
            preparation=_clean_text(parsed.preparation) or None,
        ),
        allow_case_t=True,
        source_text=cleaned,
    )


def _ingredient_from_item(item) -> Ingredient | None:
    if isinstance(item, dict) and any(
        key in item for key in ("amount", "quantity", "unit", "unitText", "unitCode")
    ):
        name = _plain(item.get("name"))
        if not name:
            name = _plain(item.get("text"))
        if name:
            amount_value = item.get("amount")
            if amount_value is None:
                amount_value = item.get("quantity")
            unit_value = item.get("unit")
            if unit_value is None:
                unit_value = item.get("unitText", item.get("unitCode"))
            preparation_value = item.get("preparation")
            if preparation_value is None:
                preparation_value = item.get("prep")
            amount_text = _plain(amount_value) or None
            unit_text = _plain(unit_value) or None
            source_text = " ".join(
                part for part in (amount_text, unit_text, name) if part
            )
            return normalize_ingredient(
                Ingredient(
                    amount=amount_text,
                    unit=unit_text,
                    name=name,
                    preparation=_plain(preparation_value) or None,
                ),
                allow_case_t=True,
                source_text=source_text,
            )
    return _ingredient_from_line(_plain(item))


def _raw_items(value) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        return _text_pieces(value)
    if isinstance(value, (list, tuple)):
        items: list = []
        for item in value:
            if isinstance(item, str):
                items.extend(_text_pieces(item))
            elif isinstance(item, (list, tuple)):
                items.extend(_raw_items(item))
            else:
                items.append(item)
        return items
    if isinstance(value, dict) and "itemListElement" in value:
        return _raw_items(value.get("itemListElement"))
    return [value]


def _extract_ingredients(value) -> list[Ingredient]:
    ingredients: list[Ingredient] = []
    for item in _raw_items(value):
        if len(ingredients) >= _MAX_ITEMS:
            break
        ingredient = _ingredient_from_item(item)
        if ingredient is not None:
            ingredients.append(ingredient)
    return ingredients


_STEP_PREFIX_RE = re.compile(r"^(?:\d+\s*[.)]\s+|[-*•·]\s+)")


def _append_step(steps: list[str], text) -> bool:
    cleaned = _STEP_PREFIX_RE.sub("", _clean_text(text)).strip()
    if cleaned and len(steps) < _MAX_ITEMS:
        steps.append(cleaned)
        return True
    return False


def _add_instruction_text(text: str, steps: list[str]) -> None:
    for piece in _text_pieces(text):
        if len(steps) >= _MAX_ITEMS:
            return
        _append_step(steps, piece)


def _collect_instructions(value, steps: list[str], groups: dict[int, str]) -> None:
    if value is None or len(steps) >= _MAX_ITEMS:
        return
    if isinstance(value, str):
        _add_instruction_text(value, steps)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_instructions(item, steps, groups)
            if len(steps) >= _MAX_ITEMS:
                return
        return
    if isinstance(value, dict):
        elements = value.get("itemListElement")
        if elements is not None:
            start = len(steps)
            _collect_instructions(elements, steps, groups)
            types = _type_names(value)
            if len(steps) > start and ("howtosection" in types or not types):
                label = _plain(value.get("name")).rstrip(":").strip()
                if label and not label.startswith("#"):
                    groups.setdefault(start, label)
            return

        for key in ("text", "name"):
            if key not in value:
                continue
            candidate = value[key]
            if isinstance(candidate, (str, list, tuple)):
                before = len(steps)
                _collect_instructions(candidate, steps, groups)
                if len(steps) > before:
                    return
            elif candidate is not None:
                if _append_step(steps, _plain(candidate)):
                    return
        return

    _append_step(steps, _plain(value))


def _yield_text(value) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    if isinstance(value, (list, tuple)):
        for item in value:
            result = _yield_text(item)
            if result:
                return result
        return ""
    if isinstance(value, dict):
        amount = value.get("value")
        if amount is None:
            amount = value.get("amount")
        base = _yield_text(amount)
        unit = _plain(
            value.get("unitText") or value.get("unit") or value.get("unitCode")
        )
        if base:
            return f"{base} {unit}".strip()
        # The unit line above can swallow a zero value from a plain
        # ``or`` chain only when the amount itself is explicitly handled;
        # fall through to textual forms for other dictionary shapes.
        for key in ("@value", "text", "name"):
            result = _yield_text(value.get(key))
            if result:
                return result
        return ""
    return _plain(value)


_DURATION_RE = re.compile(
    r"^P"
    r"(?:(?P<weeks>\d+(?:[.,]\d+)?)W)?"
    r"(?:(?P<days>\d+(?:[.,]\d+)?)D)?"
    r"(?:T"
    r"(?:(?P<hours>\d+(?:[.,]\d+)?)H)?"
    r"(?:(?P<minutes>\d+(?:[.,]\d+)?)M)?"
    r"(?:(?P<seconds>\d+(?:[.,]\d+)?)S)?"
    r")?$",
    re.IGNORECASE,
)


def _duration_text(value) -> str:
    text = _plain(value)
    if not text:
        return ""
    compact = re.sub(r"\s+", "", text)
    match = _DURATION_RE.match(compact)
    if match is None:
        return text
    if not any(match.group(name) for name in ("weeks", "days", "hours", "minutes", "seconds")):
        return text

    def number(name: str) -> float:
        raw = match.group(name)
        return float(raw.replace(",", ".")) if raw else 0.0

    total = int(
        round(
            number("weeks") * 7 * 24 * 3600
            + number("days") * 24 * 3600
            + number("hours") * 3600
            + number("minutes") * 60
            + number("seconds")
        )
    )
    if total <= 0:
        return "0 minutes"

    days, remainder = divmod(total, 24 * 3600)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts: list[str] = []
    for amount, singular, plural in (
        (days, "day", "days"),
        (hours, "hour", "hours"),
        (minutes, "minute", "minutes"),
        (seconds, "second", "seconds"),
    ):
        if amount:
            parts.append(f"{amount} {singular if amount == 1 else plural}")
    return " ".join(parts)


def _build_recipe(data: dict, url: str) -> Recipe | None:
    title = _format_safe(_plain(data.get("name")))
    if not title:
        title = _format_safe(_plain(data.get("headline")))
    if not title:
        return None

    info: dict[str, str] = {"Capture type": "Web page"}
    source = " ".join(str(url or "").split())
    if source:
        info["Source"] = source
        info["Source relation"] = "Based on"

    servings = _yield_text(data.get("recipeYield"))
    if servings:
        info["Servings"] = servings
    for field, key in (
        ("Prep time", "prepTime"),
        ("Cook time", "cookTime"),
        ("Total time", "totalTime"),
    ):
        readable = _duration_text(data.get(key))
        if readable:
            info[field] = readable

    ingredients = _extract_ingredients(
        data.get("recipeIngredient") or data.get("ingredients")
    )
    steps: list[str] = []
    groups: dict[int, str] = {}
    _collect_instructions(data.get("recipeInstructions"), steps, groups)
    steps, groups = group_method_instructions(steps, groups)
    instructions = steps[:_MAX_ITEMS]
    groups = {
        index: label
        for index, label in groups.items()
        if index < len(instructions)
    }

    story = _format_safe(_plain(data.get("description"))[:_MAX_STORY_CHARS]) or None

    return Recipe(
        title=title,
        recipe_id=slug_id(title, set()),
        info=info,
        ingredients=ingredients,
        instructions=instructions,
        story=story,
        instruction_groups=groups,
    )


def _problem_texts(value, depth: int = 0) -> tuple[str, ...]:
    if depth > 6 or value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if isinstance(value, bool):
        return () if value else ("That recipe is not valid.",)
    if isinstance(value, (int, float)):
        return ()
    if isinstance(value, dict):
        for key in ("message", "problem", "detail", "description", "error", "text", "msg"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return (candidate.strip(),)
        texts: list[str] = []
        for item in value.values():
            texts.extend(_problem_texts(item, depth + 1))
        if texts:
            return tuple(texts)
        for key in ("code", "name", "type"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return (candidate.strip(),)
        return ()
    if isinstance(value, (list, tuple, set, frozenset)):
        texts = []
        for item in value:
            texts.extend(_problem_texts(item, depth + 1))
        return tuple(texts)

    for attr in ("problems", "issues", "errors", "messages"):
        try:
            nested = getattr(value, attr, None)
        except Exception:
            nested = None
        if nested is not None:
            texts = _problem_texts(nested, depth + 1)
            if texts:
                return texts
    for attr in ("message", "problem", "detail", "description", "error", "msg"):
        try:
            candidate = getattr(value, attr, None)
        except Exception:
            candidate = None
        if isinstance(candidate, str) and candidate.strip():
            return (candidate.strip(),)
    try:
        candidate = getattr(value, "code", None)
    except Exception:
        candidate = None
    if isinstance(candidate, str) and candidate.strip():
        return (candidate.strip(),)
    for attr in ("ok", "is_valid", "valid"):
        try:
            flag = getattr(value, attr, None)
        except Exception:
            flag = None
        if isinstance(flag, bool):
            return () if flag else ("That recipe is not valid.",)

    try:
        items = list(value)
    except Exception:
        items = None
    if items is not None:
        texts = []
        for item in items:
            texts.extend(_problem_texts(item, depth + 1))
        if texts:
            return tuple(texts)
    try:
        text = str(value).strip()
    except Exception:
        return ("That recipe is not valid.",)
    return (text,) if text else ()


def _validation_problems(markdown: str) -> tuple[str, ...]:
    if validate_markdown is None:
        try:
            parse_markdown(markdown)
        except Exception:
            return ("That recipe could not be read.",)
        return ()
    try:
        raw = validate_markdown(markdown)
    except Exception:
        try:
            raw = validate_markdown(parse_markdown(markdown))
        except Exception:
            return ("That recipe is not valid.",)
    return _problem_texts(raw)


def extract_recipe(html: str, url: str) -> Recipe | None:
    """Extract the first schema.org Recipe from a page, if there is one."""
    if isinstance(html, (bytes, bytearray)):
        html = bytes(html).decode("utf-8", errors="replace")
    if not isinstance(html, str):
        html = str(html)
    if not html.strip():
        return None

    parser = _ScriptExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        if not parser.scripts:
            return None

    for script in parser.scripts:
        text = script.strip()
        if text.startswith("<!--"):
            text = text[4:].strip()
        if text.endswith("-->"):
            text = text[:-3].strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except Exception:
            continue
        for candidate in _recipe_candidates(data):
            try:
                recipe = _build_recipe(candidate, url)
            except Exception:
                continue
            if recipe is not None:
                return recipe
    return None


def import_url(
    url: str,
    *,
    transport: httpx.BaseTransport | None = None,
    resolver=None,
) -> Result:
    """Fetch, extract, render, and validate a recipe. Never raises."""
    try:
        page = fetch_page(url, transport=transport, resolver=resolver)
    except FetchError as exc:
        return Result(
            False, "", "", (str(exc) or "That page could not be read.",)
        )
    except Exception:
        return Result(False, "", "", ("That page could not be read.",))

    try:
        recipe = extract_recipe(page.html, page.url)
    except Exception:
        recipe = None
    if recipe is None:
        try:
            title, text = page_text(page.html)
        except Exception:
            title, text = "", ""
        return Result(
            False, "", "", ("No recipe was found on that page.",),
            page_text=text, page_title=title, page_url=page.url,
        )

    try:
        markdown = render_markdown(recipe)
    except Exception:
        return Result(
            False, "", recipe.title, ("That recipe could not be imported.",)
        )

    try:
        problems = _validation_problems(markdown)
    except Exception:
        problems = ("That recipe is not valid.",)
    if validate_markdown is None and not problems:
        extra: list[str] = []
        if not recipe.ingredients:
            extra.append("No ingredients were found on that page.")
        if not recipe.instructions:
            extra.append("No instructions were found on that page.")
        problems = tuple(extra)
    if problems:
        return Result(False, "", recipe.title, problems)
    return Result(True, markdown, recipe.title, ())


# Helpers shared with the web page and the agent operation (saving an import).
_ID_LINE_RE = re.compile(
    r"^(?P<prefix>[ \t]*(?:[-*+]\s*)?(?:recipe[\s_-]*id|identifier|id)\s*[:=][ \t]*[\"']?)"
    r"(?P<value>[A-Za-z0-9][A-Za-z0-9_-]*)",
    re.IGNORECASE | re.MULTILINE,
)
_TABLE_ID_RE = re.compile(
    r"^(?P<prefix>\|[ \t]*(?:recipe[\s_-]*id|identifier|id)[ \t]*\|[ \t]*[\"']?)"
    r"(?P<value>[A-Za-z0-9][A-Za-z0-9_-]*)",
    re.IGNORECASE | re.MULTILINE,
)


def _parsed_markdown(markdown: str):
    try:
        return parse_markdown(markdown)
    except Exception:
        return None


def rename_markdown(markdown: str, new_id: str) -> str:
    for pattern in (_ID_LINE_RE, _TABLE_ID_RE):
        match = pattern.search(markdown)
        if match:
            return markdown[: match.start("value")] + new_id + markdown[match.end("value") :]
    recipe = _parsed_markdown(markdown)
    if recipe is None:
        return markdown
    try:
        changed = dataclasses.replace(recipe, recipe_id=new_id)
    except Exception:
        try:
            import copy

            changed = copy.copy(recipe)
            changed.recipe_id = new_id
        except Exception:
            return markdown
    try:
        return render_markdown(changed)
    except Exception:
        return markdown


def _id_in_items(items: Any, recipe_id: str) -> bool:
    if items is None:
        return False
    if isinstance(items, dict):
        if recipe_id in items:
            return True
        return _id_in_items(list(items.values()), recipe_id)
    if isinstance(items, (str, bytes)):
        return str(items) == recipe_id
    try:
        iterator = iter(items)
    except Exception:
        return False
    for item in iterator:
        if item == recipe_id:
            return True
        if isinstance(item, dict):
            for key in ("recipe_id", "id", "slug"):
                if str(item.get(key, "")) == recipe_id:
                    return True
        elif isinstance(item, (list, tuple)):
            if item and str(item[0]) == recipe_id:
                return True
        else:
            for attr in ("recipe_id", "id", "slug"):
                candidate = getattr(item, attr, None)
                if isinstance(candidate, str) and candidate == recipe_id:
                    return True
    return False


def store_has_id(store: Any, recipe_id: str) -> bool:
    if not recipe_id:
        return False
    conn = (
        getattr(store, "_conn", None)
        or getattr(store, "conn", None)
        or getattr(store, "_connection", None)
    )
    if conn is not None:
        try:
            tables = []
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%recipe%'"
            ):
                try:
                    tables.append(str(row[0]))
                except Exception:
                    continue
            checked = False
            for table in tables:
                cols = []
                for row in conn.execute(f'PRAGMA table_info("{table}")'):
                    try:
                        cols.append(str(row[1]))
                    except Exception:
                        continue
                id_cols = [
                    col
                    for col in cols
                    if col.casefold()
                    in {"id", "recipe_id", "recipeid", "recipe_slug", "slug", "key", "uid"}
                ]
                checked = checked or bool(id_cols)
                for col in id_cols:
                    found = conn.execute(
                        f'SELECT 1 FROM "{table}" WHERE "{col}"=? LIMIT 1',
                        (recipe_id,),
                    ).fetchone()
                    if found:
                        return True
            if checked:
                return False
        except Exception:
            pass
    for name in ("get_recipe", "find_recipe", "recipe_by_id", "get", "find", "lookup_recipe"):
        method = getattr(store, name, None)
        if not callable(method):
            continue
        try:
            result = method(recipe_id)
        except Exception:
            continue
        if result is not None:
            return True
    for name in ("list_recipes", "all_recipes", "get_recipes", "list", "all"):
        method = getattr(store, name, None)
        if not callable(method):
            continue
        try:
            items = method()
        except Exception:
            continue
        if _id_in_items(items, recipe_id):
            return True
    for attr in ("recipes", "_recipes", "by_id", "_by_id"):
        value = getattr(store, attr, None)
        if isinstance(value, dict) and recipe_id in value:
            return True
        if isinstance(value, (list, tuple, set, frozenset)) and _id_in_items(value, recipe_id):
            return True
    return False


def next_available_id(store: Any, recipe_id: str) -> str:
    candidate = recipe_id
    number = 2
    while store_has_id(store, candidate):
        candidate = f"{recipe_id}-{number}"
        number += 1
    return candidate
