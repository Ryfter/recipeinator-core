"""Size estimation helpers for Recipeinator share archives."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import zlib

SHARE_ZIP_LIMIT_BYTES = 20 * 1024 * 1024
SHARE_ZIP_LIMIT_MIB = 20
MAX_SHARE_ZIP_BYTES = SHARE_ZIP_LIMIT_BYTES
LIMIT_BYTES = SHARE_ZIP_LIMIT_BYTES

_BYTES_PER_MIB = 1024 * 1024


def _mib_suffix(limit_bytes: int) -> str:
    if limit_bytes % _BYTES_PER_MIB == 0:
        return f" ({limit_bytes // _BYTES_PER_MIB} MiB)"
    return ""


def over_limit_message(
    actual_size: int, limit_bytes: int = SHARE_ZIP_LIMIT_BYTES
) -> str:
    """Plain import/export message naming size, limit, and the remedy."""
    return (
        f"zip file exceeds maximum allowed size ({limit_bytes} bytes): "
        f"actual size is {actual_size} bytes "
        f"(limit {limit_bytes} bytes{_mib_suffix(limit_bytes)}); "
        "try exporting without pictures — export again without pictures "
        "to make it fit the limit"
    )


def format_size(size: int) -> str:
    if size >= _BYTES_PER_MIB:
        return f"{size} bytes ({size / _BYTES_PER_MIB:g} MiB)"
    return f"{size} bytes"


def is_over_limit(
    size_bytes: int, limit_bytes: int = SHARE_ZIP_LIMIT_BYTES
) -> bool:
    return size_bytes > limit_bytes


def size_warning(
    size_bytes: int, limit_bytes: int = SHARE_ZIP_LIMIT_BYTES
) -> str | None:
    if is_over_limit(size_bytes, limit_bytes):
        return over_limit_message(size_bytes, limit_bytes)
    return None


def estimate_zip_size(entries: Iterable[tuple[str, bytes]]) -> int:
    """Estimate the final DEFLATED zip size for *entries* before writing.

    Accounts for each local header, the compressed payload, the matching
    central-directory record, and the end-of-central-directory record.
    """
    total = 22  # end of central directory
    for name, data in entries:
        payload = data if isinstance(data, bytes) else bytes(data)
        name_len = len(name.encode("utf-8"))
        compressed_len = len(zlib.compress(payload))
        total += (30 + name_len + compressed_len) + (46 + name_len)
    return total


estimate_export_size = estimate_zip_size


def parse_include_pictures(value: object = None, *, default: bool = True) -> bool:
    """Parse a query/form ``include_pictures`` flag.

    ``include_pictures=0`` (also false/no/off) means exclude pictures;
    ``1``/true/yes/on means include them. Missing or unrecognised values
    fall back to *default*.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().casefold()
    if not text:
        return default
    if text in {"0", "false", "no", "off"}:
        return False
    if text in {"1", "true", "yes", "on"}:
        return True
    return default


resolve_include_pictures = parse_include_pictures


@dataclass(frozen=True)
class ExportReport:
    """Result of a share export, including its pre-write size estimate."""

    data: bytes
    estimated_size: int
    limit_bytes: int = SHARE_ZIP_LIMIT_BYTES
    include_pictures: bool = True

    @property
    def actual_size(self) -> int:
        return len(self.data)

    @property
    def actual_bytes(self) -> int:
        return len(self.data)

    @property
    def estimated_bytes(self) -> int:
        return self.estimated_size

    @property
    def size_bytes(self) -> int:
        return self.estimated_size

    @property
    def over_limit(self) -> bool:
        return self.estimated_size > self.limit_bytes

    @property
    def is_over_limit(self) -> bool:
        return self.over_limit

    @property
    def warning(self) -> str | None:
        if self.over_limit:
            return over_limit_message(self.estimated_size, self.limit_bytes)
        return None

    @property
    def message(self) -> str:
        return self.warning or ""


ShareExportReport = ExportReport
ExportOutcome = ExportReport


def export_result_context(report: ExportReport) -> dict[str, object]:
    """Template context for the web export result page."""
    return {
        "report": report,
        "over_limit": report.over_limit,
        "estimated_size": report.estimated_size,
        "size_bytes": report.actual_size,
        "actual_size": report.actual_size,
        "limit_bytes": report.limit_bytes,
        "include_pictures": report.include_pictures,
        "warning": report.warning,
    }


def without_pictures_url(path: str = "/export") -> str:
    separator = "&" if "?" in path else "?"
    return f"{path}{separator}include_pictures=0"
