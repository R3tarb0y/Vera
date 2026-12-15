"""Extraction of the official Daiken *General Price List* into a priced catalog.

Owned by this module: the parser, the catalog shape, the review flags and the
deterministic matcher that turns extracted door specs into *priced proposals*.

A catalog entry never becomes an approved quotation component by itself: the
matcher (:func:`propose_components`) proposes components with their source
entry, section, unit and matching reason, always with ``approved: False``.  An
estimator adopts a proposal (which persists it as an unapproved component, see
:func:`entry_component`) and approves it explicitly afterwards.

Design rules that the tests enforce:

* every entry keeps its source page, section, row label and the *immutable*
  raw source text it was read from;
* prices are parsed from the document, never invented and never defaulted to a
  historical value;
* structural surprises (a table whose shape does not match the document) fail
  loudly instead of producing a plausible-looking wrong number;
* ambiguities in the source stay ambiguous: they are flagged ``needs_review``
  and their rate stays ``None`` when the document offers more than one
  candidate price for the same cell.

Text extraction prefers ``pdftotext -layout`` (keeps the table columns intact),
falls back to pypdf, and finally to OCR (pdftoppm + tesseract) for scanned
copies.  The method actually used is reported in ``catalog["method"]``.
"""

from __future__ import annotations

import hashlib
import math
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable, Sequence

import references
import mom_requirements

PRICELIST_MAX_BYTES = 8 * 1024 * 1024
PRICELIST_MAX_PAGES = 30
OCR_MAX_PAGES = 10
TEXT_COMMAND_TIMEOUT = 90.0
MIN_TEXT_CHARS = 400

CURRENCY = "IDR"

CATEGORY_LABELS = {
    "panel": "Panel pintu",
    "core_addon": "Konstruksi inti (tambahan)",
    "additional": "Pekerjaan tambahan",
    "wooden_thickness": "Tebal wooden core",
    "finish": "Finishing & warna",
    "waku": "Kusen (Waku)",
    "mikiri": "Architrave (Mikiri)",
    "cover": "Cover pintu geser",
}

CATEGORY_ORDER = tuple(CATEGORY_LABELS)

# Source sections we understand, keyed to the category they produce.
SECTION_CATEGORY = {
    "9.1": "panel",
    "9.2": "panel",
    "9.3": "core_addon",
    "9.4": "additional",
    "9.5": "wooden_thickness",
    "10": "waku",
    "11": "mikiri",
    "12": "cover",
}

SUBSTRATES = ("MDF", "HMR", "PLYWOOD")

_MONTHS = {
    "jan": 1, "january": 1, "januari": 1,
    "feb": 2, "february": 2, "februari": 2,
    "mar": 3, "march": 3, "maret": 3,
    "apr": 4, "april": 4,
    "may": 5, "mei": 5,
    "jun": 6, "june": 6, "juni": 6,
    "jul": 7, "july": 7, "juli": 7,
    "aug": 8, "august": 8, "agt": 8, "agustus": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "okt": 10, "october": 10, "oktober": 10,
    "nov": 11, "november": 11,
    "dec": 12, "des": 12, "december": 12, "desember": 12,
}

_AMOUNT = r"\d{1,3}(?:[.,]\d{3})+"
_SIZE_TOKEN = re.compile(r"\b(\d{1,2})\s*[xX×]\s*(\d)\b\s*[’'′°]?")
_THICKNESS = re.compile(r"\bt\s*(\d{2})\s*mm\b", re.IGNORECASE)
_HEADING = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,2})?)\.?(?:\s+|$)")
_DIMENSIONS = re.compile(
    r"\(\s*\*?\s*(\d{3,4})\s*[xX×]\s*(\d{3,4})\s*mm\s*\)"
)


class PricelistError(Exception):
    """A pricelist could not be read safely or did not match the document."""

    def __init__(self, message: str, code: str = "pricelist_invalid", details: Any = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details


# ---------------------------------------------------------------------------
# Text extraction (digital text first, OCR only as a fallback)
# ---------------------------------------------------------------------------

def read_pdf_pages(path: str | Path, *, force_ocr: bool = False) -> tuple[str, list[str], list[str]]:
    """Return ``(method, page_texts, warnings)`` for one PDF.

    Only the three bounded strategies below are used; no network, no shell
    interpolation (arguments are passed as a list).
    """
    source = Path(path)
    if not source.is_file():
        raise PricelistError("Berkas PDF tidak ditemukan.", "pricelist_missing")
    size = source.stat().st_size
    if size <= 0:
        raise PricelistError("Berkas PDF kosong.", "pricelist_empty")
    if size > PRICELIST_MAX_BYTES:
        raise PricelistError(
            "Berkas PDF melebihi batas ukuran.",
            "pricelist_too_large",
            {"max_bytes": PRICELIST_MAX_BYTES, "received": size},
        )

    warnings: list[str] = []
    if not force_ocr:
        text = _pdftotext(source)
        if _text_is_usable(text):
            return "pdftotext-layout", _split_pages(text), warnings
        warnings.append(
            "Lapisan teks PDF tipis/tidak terbaca; mencoba pembaca teks pypdf."
        )
        text = _pypdf_text(source)
        if _text_is_usable(text):
            return "pypdf", _split_pages(text), warnings

    warnings.append(
        "Tidak ada lapisan teks yang memadai; memakai OCR (pdftoppm + tesseract)."
    )
    text = _ocr_text(source)
    if not _text_is_usable(text):
        raise PricelistError(
            "Teks PDF tidak dapat dibaca, termasuk lewat OCR. "
            "Gunakan PDF digital atau pindai ulang dengan resolusi lebih tinggi.",
            "pricelist_unreadable",
        )
    return "ocr", _split_pages(text), warnings


def _text_is_usable(text: str) -> bool:
    if not text:
        return False
    stripped = re.sub(r"\s+", "", text)
    return len(stripped) >= MIN_TEXT_CHARS and "MDF" in text.upper()


def _split_pages(text: str) -> list[str]:
    pages = [page for page in text.split("\f")]
    if pages and not pages[-1].strip():
        pages.pop()
    return pages or [text]


MAX_COMMAND_OUTPUT_BYTES = 2 * 1024 * 1024


def _bounded_text_command(args) -> str:
    """Drain output incrementally; never capture unbounded parser stdout."""
    import selectors
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        output = bytearray()
        deadline = time.monotonic() + TEXT_COMMAND_TIMEOUT
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Parser deadline exceeded')
                    if not selector.select(min(.1, max(.001, deadline-time.monotonic()))):
                        continue
                    chunk = process.stdout.read1(65536)
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > MAX_COMMAND_OUTPUT_BYTES:
                        raise ValueError('Parser output exceeded byte budget')
            process.wait(timeout=max(.001, deadline-time.monotonic()))
            return output.decode('utf-8', 'replace') if process.returncode == 0 else ''
        except BaseException:
            process.kill()
            process.wait()
            raise


def _pdftotext(source: Path) -> str:
    binary = shutil.which("pdftotext")
    if not binary:
        return ""
    try:
        return _bounded_text_command(
            [binary, "-layout", "-enc", "UTF-8", "-l", str(PRICELIST_MAX_PAGES), str(source), "-"]
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""


def _pypdf_text(source: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - pypdf ships with the workspace
        return ""
    try:
        reader = PdfReader(str(source), strict=False)
        if getattr(reader, "is_encrypted", False):
            try:
                reader.decrypt("")
            except Exception:
                return ""
        pages = []
        for page in reader.pages[:PRICELIST_MAX_PAGES]:
            try:
                pages.append(page.extract_text() or "")
            except Exception:
                pages.append("")
        return "\f".join(pages)
    except Exception:
        return ""


def _ocr_text(source: Path) -> str:
    pdftoppm = shutil.which("pdftoppm")
    tesseract = shutil.which("tesseract")
    if not pdftoppm or not tesseract:
        return ""
    pages: list[str] = []
    with tempfile.TemporaryDirectory(prefix="daiken-ocr-") as directory:
        prefix = Path(directory) / "page"
        try:
            subprocess.run(
                [pdftoppm, "-png", "-r", "200", "-scale-to", "3500", "-f", "1", "-l", str(OCR_MAX_PAGES),
                 str(source), str(prefix)],
                capture_output=True,
                timeout=TEXT_COMMAND_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        for image in sorted(Path(directory).glob("page-*.png")):
            try:
                text = _bounded_text_command(
                    [tesseract, str(image), "stdout", "-l", "eng", "--psm", "4"]
                )
            except (OSError, subprocess.SubprocessError, ValueError):
                continue
            if text:
                pages.append(text)
    return "\f".join(pages)


# ---------------------------------------------------------------------------
# Small parsers
# ---------------------------------------------------------------------------

def _amount(text: str) -> int:
    """Parse ``1.###.###`` style rupiah into an int, rejecting anything else."""
    candidate = text.strip()
    if not re.fullmatch(_AMOUNT, candidate):
        raise PricelistError(
            f"Nilai rupiah tidak dikenali: {text!r}.", "pricelist_bad_amount"
        )
    digits = re.sub(r"[.,]", "", candidate)
    return int(digits)


def _slug(text: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").upper()
    return re.sub(r"-{2,}", "-", slug)


def _clean_label(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip(" .;:")


def _size_label(width: int, height: int) -> str:
    return f"{width}x{height}"


def _parse_date(text: str) -> str | None:
    """Parse ``Okt 21st, 2026`` / ``January 1st 2027`` into ISO ``date``."""
    match = re.search(
        r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?\s*,?\s*(\d{4})", text
    )
    if not match:
        return None
    month = _MONTHS.get(match.group(1).strip().lower())
    if not month:
        return None
    day, year = int(match.group(2)), int(match.group(3))
    if not 1 <= day <= 31:
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _entry(
    *,
    entry_id: str,
    category: str,
    section: str,
    page: int,
    label: str,
    description: str,
    rates: Sequence[int],
    unit: str | None,
    raw_text: str,
    row: str,
    attributes: dict | None = None,
    needs_review: bool = False,
    review_note: str | None = None,
) -> dict:
    if not rates:
        raise PricelistError(
            f"Entri {entry_id} tidak memiliki harga hasil ekstraksi.",
            "pricelist_missing_rate",
        )
    cleaned = []
    for rate in rates:
        if isinstance(rate, bool) or not isinstance(rate, int):
            raise PricelistError(
                f"Harga entri {entry_id} bukan bilangan bulat.", "pricelist_bad_rate"
            )
        if rate < 0:
            raise PricelistError(
                f"Harga entri {entry_id} negatif.", "pricelist_bad_rate"
            )
        cleaned.append(rate)
    single = cleaned[0] if len(cleaned) == 1 else None
    return {
        "id": entry_id,
        "category": category,
        "category_label": CATEGORY_LABELS[category],
        "section": section,
        "page": page,
        "label": _clean_label(label),
        "description": _clean_label(description),
        "unit": unit,
        "currency": CURRENCY,
        "rate": single,
        "rates": cleaned,
        "status": "unresolved" if single is None else "extracted",
        "needs_review": bool(needs_review),
        "review_note": review_note,
        "attributes": attributes or {},
        "raw_text": raw_text,
        "source": {
            "page": page,
            "section": section,
            "row": _clean_label(row),
            "table": CATEGORY_LABELS[category],
        },
    }


# ---------------------------------------------------------------------------
# Page parsing
# ---------------------------------------------------------------------------

def parse_pages(
    pages: Sequence[str],
    *,
    source_name: str | None = None,
    method: str = "pdftotext-layout",
) -> dict:
    """Parse the Daiken price list pages into catalog entries + notes."""
    if not pages:
        raise PricelistError("PDF tidak memiliki halaman.", "pricelist_empty")

    entries: list[dict] = []
    notes: list[dict] = []
    warnings: list[str] = []

    state: dict[str, Any] = {
        "section": None,
        "panel": None,
        "wooden": None,
        "waku": None,
        "mikiri": None,
        "cover": None,
        "series": None,
        "panel_thickness": None,
        "panel_header_index": -1,
    }

    for page_index, page_text in enumerate(pages, start=1):
        if page_index > PRICELIST_MAX_PAGES:
            warnings.append(
                f"Hanya {PRICELIST_MAX_PAGES} halaman pertama yang diproses."
            )
            break
        lines = page_text.splitlines()
        for line_index, raw_line in enumerate(lines):
            line = raw_line.rstrip()
            stripped = line.strip()
            if not stripped:
                continue
            try:
                _consume_line(
                    stripped, line, page_index, line_index, lines,
                    state, entries, notes, warnings,
                )
            except PricelistError as exc:
                exc.details = {"page": page_index, "line": stripped[:200], **(exc.details or {})}
                raise

    if not entries:
        raise PricelistError(
            "Tidak ada tabel harga yang dikenali pada PDF ini.",
            "pricelist_no_entries",
        )

    entries = _finalise_entries(entries, source_name)
    catalog = {
        "title": "STANDARD PRICE GUIDANCE 2027",
        "issuer": "PT. DAIKEN DHARMA INDONESIA",
        "ref": "Pricing Formula",
        "issue_date": None,
        "valid_from": None,
        "valid_to": None,
        "page_count": len(pages),
        "method": method,
        "pages": [
            {"page": index, "text": text}
            for index, text in enumerate(pages[:PRICELIST_MAX_PAGES], start=1)
        ],
        "raw_sha256": _pages_sha256(pages),
        "entries": entries,
        "notes": notes,
        "warnings": warnings,
        "policy": {
            "currency": CURRENCY,
            "auto_surcharge": False,
            "applies_to_historical": False,
            "requires_explicit_selection": True,
            "component_approval_separate": True,
        },
        "counts": _counts(entries),
    }
    _apply_header_metadata(catalog, pages, warnings)
    _add_document_notes(catalog, entries)
    catalog["counts"] = _counts(entries)
    validate_catalog(catalog)
    return catalog


def _consume_line(
    stripped: str,
    raw_line: str,
    page: int,
    line_index: int,
    lines: list[str],
    state: dict,
    entries: list[dict],
    notes: list[dict],
    warnings: list[str],
) -> None:
    heading = _HEADING.match(stripped)
    if heading:
        section = heading.group(1)
        if section in SECTION_CATEGORY or section in {"9", "13", "14"}:
            state["section"] = section
            if section == "9.1":
                state["series"] = "Premiere"
                state["panel"] = None
            elif section == "9.2":
                state["series"] = "Luxure Diamond"
                state["panel"] = None
            elif section not in ("9.1", "9.2"):
                state["panel"] = None

    section = state["section"]

    # --- 9.1 / 9.2 door panel tables -------------------------------------
    if section in ("9.1", "9.2"):
        thickness = _THICKNESS.search(stripped)
        if thickness:
            state["panel_thickness"] = int(thickness.group(1))
        sizes = _SIZE_TOKEN.findall(stripped)
        if len(sizes) >= 2 and state["panel"] is None:
            columns = [f"{int(w)}x{int(h)}" for w, h in sizes]
            dimensions = _dimension_columns(lines, line_index, len(columns))
            thickness = state["panel_thickness"] or _table_thickness(lines, line_index)
            state["panel"] = {
                "columns": columns,
                "dimensions": dimensions,
                "series": state["series"],
                "section": section,
                "page": page,
                "thickness": thickness,
                "description": _series_description(state["series"], section),
                "header": stripped,
            }
            return

        substrate = re.match(r"^(MDF|HMR|PLYWOOD)\s+(.+)$", stripped)
        if substrate and state["panel"]:
            group = state["panel"]
            amounts = re.findall(_AMOUNT, substrate.group(2))
            if len(amounts) != len(group["columns"]):
                raise PricelistError(
                    f"Baris {substrate.group(1)} memiliki {len(amounts)} harga, "
                    f"tabel mengharapkan {len(group['columns'])}.",
                    "pricelist_shape_mismatch",
                )
            dimension = group["dimensions"]
            for index, (size, amount) in enumerate(zip(group["columns"], amounts)):
                dims = dimension[index] if index < len(dimension) else None
                width, height = (dims if dims else (None, None))
                label = f"{group['series']} · {substrate.group(1)} · {size}"
                if width and height:
                    label += f" ({width}x{height} mm)"
                if group["thickness"]:
                    label += f" · t{group['thickness']}mm"
                entry_id = _slug(
                    f"KAT-2027-PANEL-{group['series']}-{substrate.group(1)}-{size}"
                )
                entries.append(_entry(
                    entry_id=entry_id,
                    category="panel",
                    section=group["section"],
                    page=page,
                    label=label,
                    description=group["description"],
                    rates=[_amount(amount)],
                    unit="panel",
                    raw_text=raw_line,
                    row=substrate.group(1),
                    attributes={
                        "series": group["series"],
                        "substrate": substrate.group(1),
                        "size": size,
                        "dimensions_mm": (
                            {"width_mm": width, "height_mm": height} if dims else None
                        ),
                        "thickness_mm": group["thickness"],
                    },
                ))
            return

    # --- 9.3 alternative construction / 9.4 additional --------------------
    if section in ("9.3", "9.4"):
        row = re.match(
            r"^(?P<letter>[a-k])\.\s+(?P<label>.+?)\s+Plus\s+Rp\s*"
            r"(?P<first>[\d.]+)(?:\s*&\s*(?P<second>[\d.]+))?\s*/\s*(?P<unit>.+)$",
            stripped,
        )
        if row:
            category = "core_addon" if section == "9.3" else "additional"
            rates_text = [row.group("first")]
            if row.group("second"):
                rates_text.append(row.group("second"))
            rates = [_amount(value) for value in rates_text]
            label = _clean_label(row.group("label"))
            unit = _clean_label(row.group("unit")).lower()
            needs_review = False
            review_note = None
            if len(rates) > 1:
                needs_review = True
                review_note = (
                    "PDF mencantumkan dua harga (" + " & ".join(
                        f"Rp {value:,}".replace(",", ".") for value in rates
                    ) + f") tanpa memetakan mana untuk Fullcore dan mana untuk "
                    "Hollowcore/HC. Pemetaan belum diputuskan; pilih manual."
                )
            entry_id = _slug(f"KAT-2027-{category}-{label}")
            entries.append(_entry(
                entry_id=entry_id,
                category=category,
                section=section,
                page=page,
                label=label,
                description=label,
                rates=rates,
                unit=unit or None,
                raw_text=raw_line,
                row=label,
                attributes={
                    "letter": row.group("letter"),
                    "unit_text": unit,
                    "rate_count": len(rates),
                },
                needs_review=needs_review,
                review_note=review_note,
            ))
            return

    # --- 9.5 wooden core thickness table ----------------------------------
    if section == "9.5":
        if "HEIGHT" in stripped.upper() and "WIDTH" in stripped.upper():
            state["wooden"] = {"labels": _wooden_labels(lines, line_index), "page": page}
            return
        wooden = re.match(
            rf"^T(?P<thickness>\d{{2}})\s*mm\s+Rp\s*(?P<a>{_AMOUNT})\s+Rp\s*(?P<b>{_AMOUNT})$",
            stripped,
        )
        if wooden and state["wooden"]:
            thickness = int(wooden.group("thickness"))
            labels = state["wooden"]["labels"]
            for index, key in enumerate(("base", "oversize")):
                rates = [_amount(wooden.group("a") if index == 0 else wooden.group("b"))]
                condition = labels[index] if index < len(labels) else (
                    "H ≤ 2400 x W ≤ 1200" if index == 0 else "H > 2400 x W > 1200"
                )
                entry_id = _slug(f"KAT-2027-WOOD-T{thickness}-{key}")
                entries.append(_entry(
                    entry_id=entry_id,
                    category="wooden_thickness",
                    section="9.5",
                    page=page,
                    label=f"Wooden core t{thickness}mm · {condition}",
                    description="Tebal wooden core per kondisi tinggi x lebar",
                    rates=rates,
                    unit="door",
                    raw_text=raw_line,
                    row=f"T{thickness} mm",
                    attributes={
                        "thickness_mm": thickness,
                        "condition": condition,
                        "condition_key": key,
                    },
                    needs_review=(key == "oversize"),
                    review_note=(
                        "Header hanya menulis 'H > 2400 mm x W >1200 mm'. Belum jelas "
                        "apakah kedua dimensi harus melebihi batas atau cukup salah "
                        "satu; kombinasi satu dimensi melebihi belum dipetakan."
                        if key == "oversize" else None
                    ),
                ))
            return

        finish = re.match(
            rf"^(?P<label>[A-Za-z][^R]{{2,80}}?)\s+Rp\s*(?P<amount>{_AMOUNT})\s*/\s*(?P<unit>.+)$",
            stripped,
        )
        if finish and any(
            token in finish.group("label").upper()
            for token in ("OLEFIN", "NEW GRAIN", "NEW COLOR")
        ):
            label = _clean_label(finish.group("label"))
            unit = _clean_label(finish.group("unit")).lower()
            entry_id = _slug(f"KAT-2027-FINISH-{label}")
            entries.append(_entry(
                entry_id=entry_id,
                category="finish",
                section="9.5",
                page=page,
                label=label,
                description=label,
                rates=[_amount(finish.group("amount"))],
                unit=unit,
                raw_text=raw_line,
                row=label,
                attributes={"unit_text": _clean_label(finish.group("unit"))},
            ))
            return

    # --- 10 Waku ----------------------------------------------------------
    if section == "10":
        header = re.match(r"^Waku\s*\((Swing|Sliding)\s+Type\)", stripped, re.IGNORECASE)
        if header:
            columns = _waku_columns(stripped)
            if len(columns) < 2:
                raise PricelistError(
                    "Header Waku tidak memuat dua kolom ketebalan.",
                    "pricelist_shape_mismatch",
                )
            state["waku"] = {
                "type": "swing" if header.group(1).lower() == "swing" else "sliding",
                "columns": columns,
                "page": page,
                "header": stripped,
            }
            return
        waku_row = re.match(r"^(W\d{2,3}(?:\s*&\s*W\d{2,3})?)\s+(.+)$", stripped)
        if waku_row and state["waku"]:
            group = state["waku"]
            amounts = re.findall(_AMOUNT, waku_row.group(2))
            if len(amounts) != len(group["columns"]):
                raise PricelistError(
                    f"Baris Waku {waku_row.group(1)} memiliki {len(amounts)} harga, "
                    f"tabel mengharapkan {len(group['columns'])}.",
                    "pricelist_shape_mismatch",
                )
            swing = group["type"] == "swing"
            for column, amount in zip(group["columns"], amounts):
                thickness = column["thickness_mm"]
                entry_id = _slug(
                    f"KAT-2027-WAKU-{group['type'].upper()}-{waku_row.group(1)}-T{thickness}"
                )
                entries.append(_entry(
                    entry_id=entry_id,
                    category="waku",
                    section="10",
                    page=page,
                    label=(
                        f"Waku {group['type']} {waku_row.group(1)} · "
                        f"T{thickness} (3x7 & 3x8)"
                    ),
                    description=f"Frame (Waku) {group['type']}",
                    rates=[_amount(amount)],
                    unit="set",
                    raw_text=raw_line,
                    row=waku_row.group(1),
                    attributes={
                        "frame_type": group["type"],
                        "code": waku_row.group(1),
                        "thickness_mm": thickness,
                        "sizes": ["3x7", "3x8"],
                    },
                    needs_review=swing,
                    review_note=(
                        "Catatan PDF '*frame for double leaf door price 1,2' belum "
                        "jelas: harga untuk pintu dua daun atau pengali 1,2? "
                        "Perlu konfirmasi sebelum dipakai."
                        if swing else None
                    ),
                ))
            return

    # --- 11 Mikiri --------------------------------------------------------
    if section == "11":
        header = re.match(r"^Mikiri\b.*T\s*9\s*mm", stripped, re.IGNORECASE)
        if header:
            sides = re.findall(r"\(\s*(\d)\s*sides?\s*\)", stripped, re.IGNORECASE)
            state["mikiri"] = {
                "columns": [f"{value} sisi" for value in sides] or ["2 sisi", "1 sisi"],
                "page": page,
            }
            return
        mikiri_row = re.match(r"^Wall\s+(?P<wall>\d{2,3})\s*mm\s+(?P<rest>.+)$", stripped)
        if mikiri_row and state["mikiri"]:
            group = state["mikiri"]
            amounts = re.findall(_AMOUNT, mikiri_row.group("rest"))
            if len(amounts) != len(group["columns"]):
                raise PricelistError(
                    f"Baris Mikiri Wall {mikiri_row.group('wall')} memiliki "
                    f"{len(amounts)} harga, tabel mengharapkan {len(group['columns'])}.",
                    "pricelist_shape_mismatch",
                )
            wall = int(mikiri_row.group("wall"))
            for column, amount in zip(group["columns"], amounts):
                sides = column.split()[0]
                entry_id = _slug(f"KAT-2027-MIKIRI-{wall}-{sides}S")
                entries.append(_entry(
                    entry_id=entry_id,
                    category="mikiri",
                    section="11",
                    page=page,
                    label=f"Mikiri wall {wall}mm · T9mm ({column})",
                    description="Architrave (Mikiri)",
                    rates=[_amount(amount)],
                    unit=None,
                    raw_text=raw_line,
                    row=f"Wall {wall}mm",
                    attributes={
                        "wall_mm": wall,
                        "thickness_mm": 9,
                        "sides": f"{sides} sisi",
                    },
                ))
            return

    # --- 12 Cover ---------------------------------------------------------
    if section == "12":
        if re.match(r"^Cover Box\b", stripped, re.IGNORECASE):
            profile = re.search(r"H\s*\d+\s*x\s*\d+\s*mm", stripped, re.IGNORECASE)
            state["cover"] = {
                "page": page,
                "profile": profile.group(0) if profile else "H 100 x 200mm",
                "header": stripped,
            }
            return
        cover_row = re.match(
            rf"^L\s*(?P<length>\d{{3,4}})\s*mm\s+(?P<amount>{_AMOUNT})\s*(?P<note>.*)$",
            stripped,
        )
        if cover_row and state["cover"]:
            group = state["cover"]
            length = int(cover_row.group("length"))
            note_text = _clean_label(cover_row.group("note"))
            lower = note_text.lower()
            if "1 side" in lower:
                variant, sides = "1 sisi", "1"
            elif "2 side" in lower:
                variant, sides = "2 sisi", "2"
            else:
                variant, sides = "tanpa keterangan", "0"
            entry_id = _slug(f"KAT-2027-COVER-{length}-{sides}S-{group['profile']}")
            entries.append(_entry(
                entry_id=entry_id,
                category="cover",
                section="12",
                page=page,
                label=(
                    f"Cover box L {length}mm · {group['profile']} · "
                    f"{variant} laminasi"
                ),
                description="Cover (Sliding Door)",
                rates=[_amount(cover_row.group("amount"))],
                unit=None,
                raw_text=raw_line,
                row=f"L {length}mm",
                attributes={
                    "length_mm": length,
                    "profile": group["profile"],
                    "lamination": variant,
                    "lamination_note": note_text or None,
                },
            ))
            return


def _dimension_columns(lines: list[str], index: int, expected: int) -> list[tuple[int, int]]:
    for offset in range(0, 5):
        if index + offset >= len(lines):
            break
        matches = _DIMENSIONS.findall(lines[index + offset])
        if len(matches) >= expected:
            return [(int(width), int(height)) for width, height in matches[:expected]]
    return []


def _table_thickness(lines: list[str], index: int) -> int | None:
    for offset in range(0, 5):
        if index + offset >= len(lines):
            break
        match = _THICKNESS.search(lines[index + offset])
        if match:
            return int(match.group(1))
    return None


def _wooden_labels(lines: list[str], index: int) -> list[str]:
    for offset in range(0, 4):
        if index + offset >= len(lines):
            break
        line = lines[index + offset]
        if "H" not in line or "2400" not in line:
            continue
        labels = re.findall(
            rf"H\s*(?:≤|<=|<|s|S)\s*2400\s*mm[^H]*?(?:H\s*>\s*2400\s*mm[^H]*)?",
            line,
        )
        cleaned = [_clean_label(label) for label in labels if label.strip()]
        if len(cleaned) >= 2:
            return cleaned[:2]
        # Split on the second "H >" marker when the regex merged the labels.
        parts = re.split(r"\s{2,}", line.strip())
        if len(parts) >= 2:
            return [_clean_label(part) for part in parts if part][-2:]
    return []


def _waku_columns(header: str) -> list[dict]:
    columns = []
    for match in re.finditer(
        r"T\s*(\d{2})\s*x\s*3\s*x\s*7\s*&\s*3\s*x\s*8", header, re.IGNORECASE
    ):
        columns.append({
            "label": _clean_label(match.group(0)),
            "thickness_mm": int(match.group(1)),
        })
    if len(columns) >= 2:
        return columns
    parts = [part for part in re.split(r"\s{2,}", header.strip()) if part]
    for part in parts[1:]:
        match = re.search(r"T\s*(\d{2})", part, re.IGNORECASE)
        if match:
            columns.append({
                "label": _clean_label(part),
                "thickness_mm": int(match.group(1)),
            })
    return columns


def _series_description(series: str | None, section: str) -> str:
    if series == "Premiere":
        return "Hollow Core Finish Daiken Premiere 00 Design"
    if series == "Luxure Diamond":
        return "Hollow Core Finish Daiken Luxure Diamond 00 Design"
    return f"Door panel section {section}"


def _finalise_entries(entries: list[dict], source_name: str | None) -> list[dict]:
    seen: set[str] = set()
    for position, entry in enumerate(entries, start=1):
        entry_id = entry["id"]
        if entry_id in seen:
            raise PricelistError(
                f"ID katalog ganda: {entry_id}.", "pricelist_duplicate_id"
            )
        seen.add(entry_id)
        entry["position"] = position
        if source_name:
            entry["source"]["file"] = source_name
        entry["source"]["line"] = entry["raw_text"].strip()[:400]
    return entries


def _pages_sha256(pages: Sequence[str]) -> str:
    digest = hashlib.sha256()
    for page in pages:
        digest.update(page.encode("utf-8", "replace"))
        digest.update(b"\f")
    return digest.hexdigest()


def _counts(entries: Sequence[dict]) -> dict:
    by_category = {category: 0 for category in CATEGORY_ORDER}
    for entry in entries:
        by_category[entry["category"]] = by_category.get(entry["category"], 0) + 1
    resolved = [entry for entry in entries if entry["rate"] is not None]
    return {
        "entries": len(entries),
        "priced_entries": len(resolved),
        "priced_alternatives": sum(len(entry["rates"]) for entry in entries),
        "unresolved_entries": len(entries) - len(resolved),
        "needs_review": sum(1 for entry in entries if entry["needs_review"]),
        "by_category": by_category,
    }


def _apply_header_metadata(catalog: dict, pages: Sequence[str], warnings: list[str]) -> None:
    page_one = pages[0] if pages else ""
    lines = [line.strip() for line in page_one.splitlines() if line.strip()]
    if lines:
        title = lines[0].strip()
        if title and not re.match(r"^\d", title):
            catalog["title"] = title[:200]
    date_match = re.search(r"Date\s*:\s*(.+)", page_one)
    if date_match:
        catalog["issue_date"] = _parse_date(date_match.group(1))
    validity = re.search(r"Price validity[^\n]*", page_one)
    if validity:
        dates = re.findall(
            r"(?:January|February|March|April|May|June|July|August|September|"
            r"October|November|December)\s+\d{1,2}(?:st|nd|rd|th)?\s*,?\s*\d{4}",
            validity.group(0),
        )
        if len(dates) >= 2:
            catalog["valid_from"] = _parse_date(dates[0])
            catalog["valid_to"] = _parse_date(dates[1])
    if not catalog["valid_from"] or not catalog["valid_to"]:
        warnings.append("Rentang berlaku tidak terbaca dari PDF; isi manual saat review.")
    if not catalog["issue_date"]:
        warnings.append("Tanggal terbit tidak terbaca dari PDF; isi manual saat review.")


def _entries_by_id(entries: Sequence[dict]) -> dict[str, dict]:
    return {entry["id"]: entry for entry in entries}


def _add_document_notes(catalog: dict, entries: Sequence[dict]) -> None:
    notes = list(catalog["notes"])
    index = _entries_by_id(entries)

    def find(predicate):
        return [entry for entry in entries if predicate(entry)]

    panels = find(lambda entry: entry["category"] == "panel")
    if len(panels) != 18:
        raise PricelistError(
            "Struktur tabel panel tidak sesuai: mengharapkan 18 harga "
            f"(2 seri x 3 substrat x 3 ukuran), ditemukan {len(panels)}.",
            "pricelist_shape_mismatch",
            {"panel_entries": len(panels)},
        )

    hmr = index.get("KAT-2027-PANEL-PREMIERE-HMR-3X7") or index.get("KAT-2027-PANEL-PREMIERE-HMR-3x7")
    if hmr:
        notes.append({
            "code": "hmr_3x7_discrepancy",
            "severity": "info",
            "message": (
                f"HMR 3x7 resmi 2027 = Rp {hmr['rate']:,}".replace(",", ".")
                + " (PDF hlm. 1). Historical values in source notes and "
                "a template value differ; nilai historis tidak ditimpa "
                "dan tidak dipakai sebagai harga berlaku."
            ),
            "entries": [hmr["id"]],
        })

    wooden_core = next(
        (entry for entry in entries
         if entry["category"] == "core_addon" and "WOODEN-CORE" in entry["id"]),
        None,
    )
    wooden_t40 = index.get("KAT-2027-WOOD-T40-BASE")
    if wooden_core and wooden_t40 and wooden_core["rate"] == wooden_t40["rate"]:
        wooden_core["attributes"]["overlaps"] = [wooden_t40["id"]]
        wooden_t40["attributes"]["overlaps"] = [wooden_core["id"]]
        notes.append({
            "code": "wooden_core_overlap",
            "severity": "warning",
            "message": (
                f"Wooden core 9.3d (Rp {wooden_core['rate']:,}) dan 9.5 T40 "
                f"(H ≤ 2400 x W ≤ 1200, Rp {wooden_t40['rate']:,}) adalah harga "
                "yang sama. Jangan menjumlahkan keduanya sebagai dua komponen."
            ).replace(",", "."),
            "entries": [wooden_core["id"], wooden_t40["id"]],
        })

    notes.append({
        "code": "no_oversize_percentage",
        "severity": "info",
        "message": (
            "PDF tidak memuat faktor 20% oversize maupun persentase kenaikan tebal. "
            "Tidak ada surcharge otomatis yang dibuat; ukuran di luar tabel harus "
            "dihitung manual dan disetujui estimator."
        ),
        "entries": [],
    })

    missing_units = [
        entry["id"] for entry in entries
        if not entry.get("unit") and entry["category"] in ("mikiri", "cover")
    ]
    if missing_units:
        notes.append({
            "code": "unit_not_stated",
            "severity": "info",
            "message": (
                "Tabel Mikiri dan Cover tidak mencantumkan satuan harga. Satuan "
                "dibiarkan kosong (tidak dikarang) sampai estimator mengonfirmasi."
            ),
            "entries": missing_units,
        })

    notes.append({
        "code": "validity_by_po_date",
        "severity": "info",
        "message": (
            "Harga berlaku menurut tanggal PO 1 Januari 2027 – 31 Desember 2027. "
            "Tidak diterapkan otomatis ke penawaran 2026 yang sudah terbit."
        ),
        "entries": [],
    })

    ambiguous = find(lambda entry: entry["status"] == "unresolved")
    for entry in ambiguous:
        notes.append({
            "code": "unresolved_price",
            "severity": "warning",
            "message": f"{entry['label']}: harga belum ditetapkan ({entry['review_note']}).",
            "entries": [entry["id"]],
        })

    catalog["notes"] = notes


def validate_catalog(catalog: dict) -> None:
    """Re-check a catalog before it is persisted or returned."""
    entries = catalog.get("entries")
    if not isinstance(entries, list) or not entries:
        raise PricelistError("Katalog tidak memiliki entri.", "pricelist_empty")
    ids = set()
    for entry in entries:
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not entry_id:
            raise PricelistError("Entri tanpa ID internal.", "pricelist_invalid_entry")
        if entry_id in ids:
            raise PricelistError(f"ID katalog ganda: {entry_id}.", "pricelist_duplicate_id")
        ids.add(entry_id)
        if entry.get("category") not in CATEGORY_LABELS:
            raise PricelistError(
                f"Kategori entri {entry_id} tidak dikenal.", "pricelist_invalid_entry"
            )
        rates = entry.get("rates")
        if not isinstance(rates, list) or not rates:
            raise PricelistError(
                f"Entri {entry_id} tanpa harga.", "pricelist_missing_rate"
            )
        for rate in rates:
            if isinstance(rate, bool) or not isinstance(rate, int) or rate < 0:
                raise PricelistError(
                    f"Harga entri {entry_id} tidak valid.", "pricelist_bad_rate"
                )
        if entry.get("rate") is not None and entry["rate"] not in rates:
            raise PricelistError(
                f"Harga utama entri {entry_id} tidak ada pada daftar harga.",
                "pricelist_bad_rate",
            )
        if not isinstance(entry.get("page"), int) or entry["page"] < 1:
            raise PricelistError(
                f"Entri {entry_id} kehilangan nomor halaman sumber.",
                "pricelist_invalid_entry",
            )
        if not entry.get("raw_text"):
            raise PricelistError(
                f"Entri {entry_id} kehilangan teks sumber mentah.",
                "pricelist_invalid_entry",
            )
        source = entry.get("source")
        if not isinstance(source, dict) or not source.get("section"):
            raise PricelistError(
                f"Entri {entry_id} kehilangan rujukan bagian.",
                "pricelist_invalid_entry",
            )
    expected = _counts(entries)
    if catalog.get("counts") != expected:
        catalog["counts"] = expected


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------

def extract_pricelist(
    path: str | Path,
    *,
    source_name: str | None = None,
    force_ocr: bool = False,
) -> dict:
    """Read a PDF and return the parsed catalog (no persistence here)."""
    method, pages, warnings = read_pdf_pages(path, force_ocr=force_ocr)
    catalog = parse_pages(pages, source_name=source_name, method=method)
    catalog["warnings"] = list(catalog.get("warnings", [])) + warnings
    return catalog


def entry_component(
    entry: dict, quantity: float | int = 1, *, rate: int | None = None
) -> dict:
    """Build an *unapproved* pricing component from a catalog entry.

    The estimator still has to select it and approve it; nothing is applied
    globally or automatically.  The internal catalog ID is embedded in the
    component name because the pricing contract only keeps name/quantity/
    unit_price/amount/approved.  ``rate`` is only needed for entries whose PDF
    row prints two prices (the estimator picks one explicitly).
    """
    if not isinstance(entry, dict):
        raise PricelistError("Entri katalog tidak valid.", "pricelist_invalid_entry")
    rates = [value for value in (entry.get("rates") or []) if value is not None]
    if rate is None:
        rate = entry.get("rate")
    if rate is None:
        raise PricelistError(
            "Entri ini belum memiliki satu harga pasti; pilih salah satu harga "
            "secara manual.",
            "pricelist_unresolved",
        )
    try:
        rate = int(rate)
    except (TypeError, ValueError) as exc:
        raise PricelistError(
            "Harga pilihan bukan angka yang valid.", "pricelist_invalid_rate"
        ) from exc
    if rate < 0 or (rates and rate not in rates):
        raise PricelistError(
            "Harga pilihan tidak ada pada entri katalog ini.",
            "pricelist_invalid_rate",
        )
    if not isinstance(quantity, (int, float)) or isinstance(quantity, bool) \
            or not math.isfinite(float(quantity)) or float(quantity) <= 0:
        raise PricelistError(
            "Jumlah komponen harus lebih dari 0.", "pricelist_invalid_quantity"
        )
    unit = entry.get("unit") or "unit"
    name = f"{entry['label']} [{entry['id']}] · Rp {rate:,}/{unit}".replace(",", ".")
    return {
        "name": name[:200],
        "quantity": quantity,
        "unit_price": rate,
        "amount": None,
        "approved": False,
    }


# ---------------------------------------------------------------------------
# Automatic catalog matching (proposals, never approvals)
# ---------------------------------------------------------------------------
#
# The extracted door specs are compared with the stored catalog.  A match is
# only ever a *proposal*: it carries the catalog rate and the reason it matched,
# it is priced, and it stays unapproved until an estimator adopts + approves it.
# Nothing in this section writes to the database.

PROPOSAL_STATUSES = ("proposed", "ambiguous", "blocked", "invalid", "included")

ROLE_LABELS = {
    "panel": "Panel pintu",
    "core": "Konstruksi inti",
    "finish": "Finishing",
    "frame": "Kusen (Waku)",
    "mikiri": "Architrave (Mikiri)",
    "cover": "Cover pintu geser",
    "grooving": "Alur (grooving)",
    "glass": "Kaca (Glass)",
    "louver": "Louver",
    "edging": "Edging",
}

# Only the casting of names that the source PDF prints in section 9.1/9.2.
SERIES_ALIASES = (
    ("luxure diamond", "Luxure Diamond"),
    ("luxure", "Luxure"),
    ("premiere", "Premiere"),
)

PANEL_SUBSTRATES = ("MDF", "HMR", "PLYWOOD")

# A single-leaf opening is narrower than this; wider openings need an explicit
# leaf split before a per-leaf panel quantity is safe.  The geometry itself lives
# in :mod:`references` so the estimator and the matcher cannot drift apart.
SINGLE_LEAF_MAX_MM = references.SINGLE_LEAF_MAX_MM

LEAF_UNITS = references.LEAF_UNITS


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            number = float(text.replace(".", "").replace(",", ".")) \
                if re.search(r"\d[.,]\d{3}\b", text) else float(text)
        else:
            number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _side_count(value: Any) -> int | None:
    """Read 1/2 from ``2``, ``"2"``, ``"2 sisi"`` or ``"satu sisi"``."""
    number = _number(value)
    if number is not None:
        return int(number)
    text = str(value or "").strip().casefold()
    match = re.search(r"\b([12])\b\s*sisi", text)
    if match:
        return int(match.group(1))
    if "dua" in text or "both" in text:
        return 2
    if "satu" in text or "one" in text:
        return 1
    return None


def _integer(value: Any) -> int | None:
    number = _number(value)
    if number is None or number <= 0:
        return None
    return int(round(number))


def _entry_list(catalog: Any) -> list[dict]:
    if catalog is None:
        return []
    if isinstance(catalog, dict):
        for key in ("entries", "pricelist_entries"):
            if isinstance(catalog.get(key), list):
                return [entry for entry in catalog[key] if isinstance(entry, dict)]
        return []
    if isinstance(catalog, (list, tuple)):
        return [entry for entry in catalog if isinstance(entry, dict)]
    return []


def _attributes(entry: dict) -> dict:
    attributes = entry.get("attributes")
    return attributes if isinstance(attributes, dict) else {}


def _entry_pricelist(entry: dict) -> dict:
    pricelist = entry.get("pricelist")
    if isinstance(pricelist, dict):
        return {
            "id": pricelist.get("id"),
            "title": pricelist.get("title"),
            "issue_date": pricelist.get("issue_date"),
            "valid_from": pricelist.get("valid_from"),
            "valid_to": pricelist.get("valid_to"),
            "status": pricelist.get("status"),
            "source_file": pricelist.get("source_file"),
        }
    return {
        "id": entry.get("pricelist_id"),
        "title": entry.get("pricelist_title"),
        "issue_date": entry.get("issue_date"),
        "valid_from": entry.get("valid_from"),
        "valid_to": entry.get("valid_to"),
        "status": entry.get("pricelist_status"),
        "source_file": entry.get("source_file"),
    }


def normalize_substrate(value: Any) -> str | None:
    text = str(value or "").upper()
    for token in PANEL_SUBSTRATES:
        if token in text:
            return token
    return None


def _series_name(value: Any) -> str | None:
    """Return the one catalog series named by an explicit AF value."""
    text = str(value or "").casefold()
    if "olefin" in text:
        return None
    if "luxure" in text and "diamond" in text:
        return "Luxure Diamond"
    if "luxure" in text:
        return "Luxure"
    if "premiere" in text:
        return "Premiere"
    return None


def _explicit_series(item: dict) -> tuple[bool, Any]:
    """Find the item's explicit series, which is distinct from finishing.

    The AF records ``series`` as its own product-summary field (for example
    ``Daiken Premiere``) while ``finishing`` may say ``Daiken Sheet``.  Older
    captures kept only the field evidence, so its excerpt is used as source
    text when no structured defaults value was stored.
    """
    if item.get("series"):
        return True, item.get("series")
    af = item.get("af")
    if isinstance(af, dict):
        defaults = af.get("defaults")
        if isinstance(defaults, dict) and defaults.get("series"):
            return True, defaults.get("series")
        if af.get("series"):
            return True, af.get("series")
        evidence = af.get("field_evidence")
        if isinstance(evidence, dict):
            record = evidence.get("series")
            if isinstance(record, dict) and record.get("excerpt"):
                return True, record.get("excerpt")
    source = item.get("source")
    if isinstance(source, dict) and source.get("af_series"):
        return True, source.get("af_series")
    return False, None


def normalize_series(item: dict) -> str | None:
    """Panel series from the stored field, AF evidence, then legacy text.

    ``finishing`` is a separate surface-finish field (``Daiken Sheet``); it is
    only used as a labelled legacy fallback when no series was ever stored.
    """
    if not isinstance(item, dict):
        return None
    return mom_requirements.resolve_series(item)["value"]


def _entry_series(entry: dict) -> str | None:
    series = _attributes(entry).get("series")
    return str(series).strip() or None if series else None


def _rates(entry: dict) -> list[float]:
    rates = entry.get("rates")
    if isinstance(rates, str):
        try:
            rates = json.loads(rates)
        except ValueError:
            rates = []
    if not isinstance(rates, (list, tuple)):
        rates = []
    cleaned = []
    for value in rates:
        number = _number(value)
        if number is not None:
            cleaned.append(number)
    if not cleaned:
        single = _number(entry.get("rate"))
        if single is not None:
            cleaned = [single]
    return cleaned


def _validity(pricelist: dict, project: dict | None, today: str | None) -> dict:
    """Validity of a 2027 catalog rate, judged by the *PO issue date*.

    The price guidance states validity by PO date (1 Jan – 31 Dec 2027).  A
    quotation prepared in 2026 for a 2027 PO is legitimate, so an unknown PO
    date is ``unconfirmed`` (the estimator must fill it before approval), while
    a PO date outside the window makes the rate inapplicable.
    """
    valid_from = pricelist.get("valid_from")
    valid_to = pricelist.get("valid_to")
    po_date = (project or {}).get("po_date") if isinstance(project, dict) else None
    po_date = str(po_date).strip() if po_date else None
    result = {
        "basis": "po_date",
        "po_date": po_date,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "status": "unconfirmed",
        "message": "",
    }
    if not valid_from or not valid_to:
        result["message"] = (
            "Masa berlaku katalog tidak tercatat; validitas harus dikonfirmasi estimator."
        )
        return result
    if not po_date:
        result["message"] = (
            "Harga berlaku menurut tanggal PO %s s.d. %s; tanggal PO proyek belum diisi."
            % (valid_from, valid_to)
        )
        return result
    if valid_from <= po_date <= valid_to:
        result["status"] = "applies"
        result["message"] = "Tanggal PO %s berada dalam masa berlaku %s s.d. %s." % (
            po_date, valid_from, valid_to,
        )
        return result
    result["status"] = "not_applicable"
    result["message"] = (
        "Tanggal PO %s di luar masa berlaku %s s.d. %s; harga 2027 tidak diterapkan."
        % (po_date, valid_from, valid_to)
    )
    return result


def _blocker(code: str, message: str, field: str | None = None) -> dict:
    return {"code": code, "message": message, "field": field}


def _component_name(role: str, entry: dict, rate: int) -> str:
    unit = entry.get("unit") or "unit"
    label = f"{ROLE_LABELS.get(role, role)}: {entry.get('label')}"
    return f"{label} [{entry.get('id')}] · Rp{rate:,}/{unit}".replace(",", ".")[:200]


def _proposal(role: str, *, status: str, reasons: list[str] | None = None,
              blocker_details: list[dict] | None = None, entry: dict | None = None,
              validity: dict | None = None, quantity: float | None = None,
              quantity_basis: str | None = None,
              quantity_note: str | None = None,
              candidates: list[dict] | None = None) -> dict:
    reasons = [reason for reason in (reasons or []) if reason]
    blocker_details = blocker_details or []
    entry = entry or {}
    pricelist = _entry_pricelist(entry) if entry else {}
    rate = _integer(entry.get("rate")) if entry else None
    rates = _rates(entry) if entry else []
    component = None
    if status == "proposed" and entry and rate is not None and quantity:
        validity = validity or {}
        component = {
            "name": _component_name(role, entry, rate),
            "quantity": quantity,
            "unit_price": rate,
            "amount": None,
            "approved": False,
            "proposed": True,
            "source": "catalog",
            "role": role,
            "catalog_id": entry.get("id"),
            "pricelist_id": pricelist.get("id"),
            "unit": entry.get("unit"),
            "section": entry.get("section"),
            "note": reasons[0] if reasons else None,
            "validity": {
                "status": validity.get("status"),
                "basis": validity.get("basis"),
                "po_date": validity.get("po_date"),
                "valid_from": validity.get("valid_from"),
                "valid_to": validity.get("valid_to"),
            },
        }
    return {
        "role": role,
        "role_label": ROLE_LABELS.get(role, role.title()),
        "status": status if status in PROPOSAL_STATUSES else "blocked",
        "entry_id": entry.get("id") if entry else None,
        "category": entry.get("category") if entry else None,
        "section": entry.get("section") if entry else None,
        "page": entry.get("page") if entry else None,
        "label": entry.get("label") if entry else None,
        "unit": entry.get("unit") if entry else None,
        "rate": rate,
        "rates": rates,
        "pricelist": pricelist,
        "source": {
            "pricelist_id": pricelist.get("id"),
            "pricelist_title": pricelist.get("title"),
            "entry_id": entry.get("id") if entry else None,
            "section": entry.get("section") if entry else None,
            "page": entry.get("page") if entry else None,
            "label": entry.get("label") if entry else None,
            "unit": entry.get("unit") if entry else None,
            "file": pricelist.get("source_file"),
        },
        "validity": validity or {},
        "reason": " ".join(reasons) if reasons else (
            blocker_details[0]["message"] if blocker_details else ""
        ),
        "reasons": reasons,
        "blockers": [detail["message"] for detail in blocker_details],
        "blocker_details": blocker_details,
        "candidates": candidates or [],
        "quantity_basis": quantity_basis,
        "quantity_note": quantity_note,
        "proposed_quantity": quantity,
        "proposed_component": component,
        "applied": False,
        "requires_manual_approval": True,
    }


def _opening_quantity(item: dict) -> float | None:
    quantity = _number(item.get("quantity"))
    if quantity is None or quantity <= 0:
        return None
    return quantity


def _leaf_split(item: dict) -> tuple[int | None, float | None, str | None]:
    """Return (leaf count, widest leaf, blocker code) for an opening.

    One shared per-leaf geometry (:func:`references.leaf_geometry`) drives both
    the matcher here and the estimator in :mod:`pricing`.  A wide opening is
    never divided into invented leaves: a missing split or leaves that do not add
    up to the opening stays blocked.
    """
    geometry = references.leaf_geometry(item)
    state = geometry.get("state")
    if state in ("single_leaf", "multi_leaf"):
        return geometry.get("leaf_count"), geometry.get("leaf_width_mm"), None
    if state == "leaf_span_mismatch":
        return None, None, "leaf_span_mismatch"
    return None, geometry.get("opening_width_mm"), "leaf_vs_opening"


def _leaf_blocker_note(item: dict, code: str) -> str:
    """Explain an unresolved leaf split with the shared geometry wording."""

    note = references.leaf_geometry(item).get("note")
    if note:
        return note
    return (
        "Jumlah daun per unit belum eksplisit; jumlah panel per unit tidak "
        "boleh ditebak. Isi lebar daun (leaf_widths_mm) atau ubah satuan ke DAUN."
    )


def _quantity_for_role(item: dict, role: str) -> tuple[float | None, str | None, str | None, list[dict]]:
    """Return (quantity per item unit, basis, note, blocker_details).

    ``pricing.calculate_item`` multiplies every component amount by the item
    quantity, so a component quantity must stay *per unit* (per door leaf, per
    set).  Using the opening quantity here would multiply the price twice.
    """
    blockers: list[dict] = []
    if _opening_quantity(item) is None:
        blockers.append(_blocker(
            "missing_quantity",
            "Jumlah item belum terbaca; komponen tidak dapat dihitung.",
            "quantity",
        ))
        return None, None, None, blockers
    unit = str(item.get("quantity_unit") or "").strip().upper()

    if role in ("glass", "louver"):
        # Catalog 9.4 is m² "as set": quantity is the actual pane area,
        # never a leaf count and never an assumed 1 m².
        area = mom_requirements.design_area_m2(item, role)
        if area is None:
            blockers.append(_blocker(
                f"{role}_specs_required",
                "Ukuran kaca/louver belum lengkap; harga m² tidak dapat dihitung "
                "tanpa lebar, tinggi dan jumlah daun jendela.",
                f"{role}_specs",
            ))
            return None, None, None, blockers
        note = "%g m² per unit" % area
        return area, "m2/unit", note, blockers

    if role in ("core", "finish"):
        # Catalog unit is "/door": one price per door leaf of the opening.
        leaves, _width, code = _leaf_split(item)
        if code:
            blockers.append(_blocker(code, _leaf_blocker_note(item, code), "leaf_widths_mm"))
            return None, None, None, blockers
        leaves = leaves or 1
        note = f"{leaves} daun per unit" if leaves > 1 else "1 pintu per unit"
        return float(leaves), "daun/unit", note, blockers

    if role in ("panel", "grooving"):
        leaves, _width, code = _leaf_split(item)
        if code:
            blockers.append(_blocker(code, _leaf_blocker_note(item, code), "leaf_widths_mm"))
            return None, None, None, blockers
        leaves = leaves or 1
        if role == "grooving":
            return 1.0, "garis/unit", "1 pintu per unit", blockers
        note = f"{leaves} daun per unit" if leaves > 1 else "1 daun per unit"
        return float(leaves), "daun/unit", note, blockers

    if role in ("frame", "mikiri", "cover"):
        return 1.0, "set/unit", "1 set per unit", blockers

    return 1.0, unit.lower() or None, None, blockers


def _entry_dimensions(entry: dict) -> tuple[float | None, float | None]:
    """Read a catalog panel's physical size without inventing one.

    Imported entries store either ``attributes.dimensions_mm`` or flat
    ``width_mm``/``height_mm``; the label is the last resort and is only
    accepted when it prints an explicit ``910x2130`` pair.
    """
    attributes = _attributes(entry)
    dimensions = attributes.get("dimensions_mm")
    width = height = None
    if isinstance(dimensions, dict):
        width = _number(dimensions.get("width_mm"))
        height = _number(dimensions.get("height_mm"))
    if width is None:
        width = _number(attributes.get("width_mm"))
    if height is None:
        height = _number(attributes.get("height_mm"))
    if width is None or height is None:
        match = re.search(
            r"(\d{3,4})\s*(?:mm)?\s*[x×]\s*(\d{3,4})\s*(?:mm)?",
            str(entry.get("label") or ""), re.IGNORECASE,
        )
        if match:
            width = width if width is not None else float(match.group(1))
            height = height if height is not None else float(match.group(2))
    return width, height


def _panel_requirements(item: dict) -> dict:
    geometry = references.leaf_geometry(item)
    return {
        "width_mm": geometry.get("leaf_width_mm"),
        "height_mm": _number(item.get("height_mm")),
        "thickness_mm": _number(item.get("thickness_mm")),
        "leaf_count": geometry.get("leaf_count"),
        "quantity_basis": "per daun",
        "opening_width_mm": geometry.get("opening_width_mm"),
        "leaf_state": geometry.get("state"),
        "leaf_note": geometry.get("note"),
    }


CORE_ENTRY_KEYS = {
    "Hollow Core": "hollow",
    "Composite Mix Core": "composite",
    "PB Core": "pb",
    "Paper Honeycomb": "paper",
    "MDF Honeycomb": "mdf",
    "Wooden Core": "wooden",
    "Rockwool": "rockwool",
    "Wooden Core + Rubber Soundproof": "wooden_rubber",
    "PB Core + Rubber Soundproof": "pb_rubber",
}


def _entry_core_key(entry: dict) -> str | None:
    label = re.sub(r"[^A-Z0-9]+", " ", str(entry.get("label") or "").upper())
    soundproof = "RUBBER" in label or "SOUNDPROOF" in label or "SOUND PROOF" in label
    if soundproof:
        if "PB" in label or "PARTICLE" in label or "PARTIKEL" in label:
            return "pb_rubber"
        if "WOODEN" in label or "WOOD" in label or "KAYU" in label:
            return "wooden_rubber"
        return None
    if "PAPER" in label and "HONEYCOMB" in label:
        return "paper"
    if "MDF" in label and "HONEYCOMB" in label:
        return "mdf"
    if "PARTICLE" in label or "PARTIKEL" in label or re.search(r"\bPB\b", label):
        return "pb"
    if "WOODEN" in label or "KAYU" in label:
        return "wooden"
    if "ROCKWOOL" in label or "ROCK WOOL" in label:
        return "rockwool"
    if "COMPOSITE" in label:
        return "composite"
    if "HOLLOW" in label:
        return "hollow"
    return None


_GLASS_THICKNESS_MIN_MM = 3.0
_GLASS_THICKNESS_MAX_MM = 12.0


def _entry_glass_thickness_mm(entry: dict) -> float | None:
    """Glass thickness stated by a catalog row (attribute or label)."""
    number = _number(_attributes(entry).get("thickness_mm"))
    if number is not None:
        return number
    match = re.search(
        r"(?:glass|kaca)\s*(\d+(?:[.,]\d+)?)\s*mm",
        str(entry.get("label") or ""), re.I,
    )
    if not match:
        return None
    return _number(match.group(1).replace(",", "."))


def _explicit_glass_thickness_mm(item: dict) -> float | None:
    """Glass thickness explicitly named by the item/source, never assumed.

    The 2027 catalog only prints "Glass 5mm with 2 cassette frames"; a door
    whose AF/description asks for 6 mm must not silently receive the 5 mm
    rate.  Geometry-only specs (width x height) carry no thickness and stay
    eligible for the printed row.
    """
    specs = item.get("glass_specs")
    if isinstance(specs, (list, tuple)):
        for spec in specs:
            if not isinstance(spec, dict):
                continue
            number = _number(spec.get("thickness_mm"))
            if number is not None:
                return number
    texts = [item.get("description"), item.get("scope"), item.get("finishing")]
    if isinstance(specs, (list, tuple)):
        texts.extend(spec.get("note") for spec in specs if isinstance(spec, dict))
    for text in texts:
        value = str(text or "")
        if not value:
            continue
        patterns = (
            r"(?:glass|kaca)\b[^\d]{0,24}(\d+(?:[.,]\d+)?)\s*mm\b",
            r"(?:glass|kaca)\b[^\d]{0,24}(\d+(?:[.,]\d+)?)\s*x\s*\d",
        )
        for pattern in patterns:
            match = re.search(pattern, value, re.I)
            if not match:
                continue
            number = _number(match.group(1).replace(",", "."))
            if number is not None and (
                    _GLASS_THICKNESS_MIN_MM <= number <= _GLASS_THICKNESS_MAX_MM):
                return number
    return None


def entry_eligibility(item: dict, entry: dict, role: str | None = None) -> dict:
    """One shared, explainable eligibility decision for a catalog row.

    The catalog picker and the proposal engine both call this function; the UI
    is never the authority.  Missing specs are ``missing_dimensions`` (never
    silently selectable), out-of-envelope rows are ``overrange`` and are never
    replaced by a smaller or larger pricing class.
    """
    category = str((entry or {}).get("category") or "")
    role = (role or {"core_addon": "core", "waku": "frame", "mikiri": "mikiri",
                     "cover": "cover", "finish": "finish"}.get(category, category))

    if role == "core":
        normalized = references.normalize_core(item.get("core"))
        requirements = {
            "core": normalized["normalized"] or normalized["raw"],
            "leaf_count": _panel_requirements(item)["leaf_count"],
            "quantity_basis": "per daun",
        }
        if not normalized["raw"]:
            return {"eligible": False, "state": "core_missing",
                    "reason": "Konstruksi inti pintu belum diisi.",
                    "required": requirements, "role": role}
        if not normalized["normalized"]:
            return {"eligible": False, "state": "core_unrecognized",
                    "reason": "Core %r tidak dikenali sebagai salah satu dari 9 "
                              "konstruksi inti; harga tidak boleh ditebak."
                              % normalized["raw"],
                    "required": requirements, "role": role}
        wanted = CORE_ENTRY_KEYS.get(normalized["normalized"])
        if _entry_core_key(entry) != wanted:
            return {"eligible": False, "state": "not_candidate",
                    "reason": "Baris katalog %r bukan konstruksi inti %s."
                              % (entry.get("label"), normalized["normalized"]),
                    "required": requirements, "role": role}
        return {"eligible": True, "state": "eligible", "reason": "",
                "required": requirements, "role": role}

    if role in ("glass", "louver"):
        specs, spec_errors = mom_requirements.normalise_specs(
            item.get(f"{role}_specs"), role)
        design = mom_requirements.design_type(item)
        requirements = {"design_type": design, "pane_count": len(specs),
                        "quantity_basis": "m2 as set"}
        if design is None:
            return {"eligible": False, "state": "design_missing",
                    "reason": "Design pintu belum dipilih; geometri %s tidak dapat "
                              "dihargai." % role, "required": requirements,
                    "role": role}
        if spec_errors or not specs:
            return {"eligible": False, "state": "missing_dimensions",
                    "reason": "Geometri %s (lebar x tinggi x jumlah) belum lengkap; "
                              "katalog 9.4 dihargai per m2 as set." % role,
                    "required": requirements, "role": role}
        area = mom_requirements.design_area_m2(item, role)
        if area is None:
            return {"eligible": False, "state": "missing_dimensions",
                    "reason": "Luas %s tidak dapat dihitung." % role,
                    "required": requirements, "role": role}
        requirements["area_m2"] = area
        if role == "glass":
            wanted = _explicit_glass_thickness_mm(item)
            if wanted is not None:
                entry_thickness = _entry_glass_thickness_mm(entry)
                requirements["glass_thickness_mm"] = wanted
                requirements["entry_thickness_mm"] = entry_thickness
                if entry_thickness is None or abs(entry_thickness - wanted) > 0.01:
                    return {
                        "eligible": False, "state": "thickness_mismatch",
                        "reason": (
                            "Kaca %.0f mm tidak sesuai baris katalog %r (%s mm); "
                            "tarif katalog tidak boleh dipakai tanpa rate tertulis."
                            % (wanted, entry.get("label"),
                               ("%.0f" % entry_thickness)
                               if entry_thickness is not None else "tanpa tebal")
                        ),
                        "required": requirements, "role": role,
                    }
        return {"eligible": True, "state": "eligible", "reason": "",
                "required": requirements, "role": role}

    if role == "edging":
        state = mom_requirements.edging_state(item)
        requirements = {"edging_material": state["material"],
                        "edging_type": state["type"]}
        if not state["explicit"]:
            return {"eligible": False, "state": "edging_missing",
                    "reason": "Edging belum dipilih eksplisit.", "required": requirements,
                    "role": role}
        if state["invalid"]:
            return {"eligible": False, "state": "edging_invalid",
                    "reason": "Edging tidak konsisten: %s." % ", ".join(state["errors"]),
                    "required": requirements, "role": role}
        if state["none"]:
            return {"eligible": False, "state": "not_applicable",
                    "reason": "Item memilih tanpa edging; tidak ada harga edging.",
                    "required": requirements, "role": role}
        return {"eligible": True, "state": "eligible", "reason": "",
                "required": requirements, "role": role}

    if role != "panel":
        return {"eligible": True, "state": "eligible", "reason": "",
                "required": {}, "role": role}

    requirements = _panel_requirements(item)
    substrate = normalize_substrate(item.get("substrate"))
    series = normalize_series(item)
    if category != "panel":
        return {"eligible": False, "state": "not_candidate",
                "reason": "Baris %r bukan panel pintu." % entry.get("label"),
                "required": requirements, "role": role}
    entry_substrate = normalize_substrate(
        _attributes(entry).get("substrate") or entry.get("label"))
    if substrate is None or entry_substrate != substrate:
        return {"eligible": False, "state": "not_candidate",
                "reason": "Panel %r bukan substrat %s." % (
                    entry.get("label"), substrate or item.get("substrate") or "-"),
                "required": requirements, "role": role}
    if series is None or (_entry_series(entry) or "").casefold() != series.casefold():
        return {"eligible": False, "state": "not_candidate",
                "reason": "Panel %r bukan seri %s." % (
                    entry.get("label"), series or "-"),
                "required": requirements, "role": role}
    if requirements["opening_width_mm"] is None or requirements["height_mm"] is None:
        return {"eligible": False, "state": "missing_dimensions",
                "reason": "Dimensi pintu (lebar/tinggi) belum lengkap; panel tidak "
                          "boleh dipilih sebelum ukuran diisi.",
                "required": requirements, "role": role}
    if requirements.get("leaf_state") == "leaf_span_mismatch":
        return {"eligible": False, "state": "leaf_span_mismatch",
                "reason": requirements.get("leaf_note") or (
                    "Jumlah lebar daun tidak sama dengan lebar bukaan."
                ),
                "required": requirements, "role": role}
    if requirements["width_mm"] is None:
        return {"eligible": False, "state": "missing_dimensions",
                "reason": "Lebar daun belum eksplisit; panel tidak boleh dipilih.",
                "required": requirements, "role": role}
    entry_width, entry_height = _entry_dimensions(entry)
    if entry_width is None or entry_height is None:
        return {"eligible": False, "state": "missing_dimensions",
                "reason": "Entri panel %r tidak memuat ukuran katalog." % entry.get("label"),
                "required": requirements, "role": role}
    entry_thickness = _number(_attributes(entry).get("thickness_mm"))
    if (requirements["thickness_mm"] is None or entry_thickness is None
            or abs(requirements["thickness_mm"] - entry_thickness) > 0.01):
        return {"eligible": False, "state": "thickness_mismatch",
                "reason": "Tebal pintu %s mm tidak cocok dengan kelas panel %s mm." % (
                    ("%.0f" % requirements["thickness_mm"])
                    if requirements["thickness_mm"] is not None else "-",
                    ("%.0f" % entry_thickness) if entry_thickness is not None else "-"),
                "required": requirements, "role": role}
    if entry_width + 0.01 < requirements["width_mm"] \
            or entry_height + 0.01 < requirements["height_mm"]:
        return {"eligible": False, "state": "overrange",
                "reason": "Pintu %.0fx%.0f mm melebihi panel %s (%.0fx%.0f mm); "
                          "tidak ada panel pengganti otomatis."
                          % (requirements["width_mm"], requirements["height_mm"],
                             entry.get("label"), entry_width, entry_height),
                "required": requirements, "role": role,
                "entry_dimensions": {"width_mm": entry_width, "height_mm": entry_height}}
    return {"eligible": True, "state": "eligible", "reason": "",
            "required": requirements, "role": role,
            "entry_dimensions": {"width_mm": entry_width, "height_mm": entry_height}}


def _panel_role(item: dict, entries: list[dict], project: dict | None,
                today: str | None) -> dict:
    substrate = normalize_substrate(item.get("substrate"))
    series = normalize_series(item)
    quantity, basis, note, blockers = _quantity_for_role(item, "panel")
    required = _panel_requirements(item)

    if not item.get("substrate"):
        blockers.append(_blocker(
            "missing_spec",
            "Substrat panel belum terbaca (MDF/HMR/PLYWOOD); padanan panel katalog "
            "tidak boleh ditebak. Lengkapi field substrate.",
            "substrate",
        ))
    elif substrate is None:
        blockers.append(_blocker(
            "substrate_unsupported",
            "Substrat %r tidak ada pada tabel panel 9.1/9.2 (hanya MDF, HMR, PLYWOOD)."
            % item.get("substrate"),
            "substrate",
        ))
    if series is None:
        blockers.append(_blocker(
            "series_unknown",
            "Seri/finishing panel belum eksplisit; katalog 9.1 (Premiere) dan 9.2 "
            "(Luxure Diamond) tidak dapat dipilih tanpa nama seri.",
            "finishing",
        ))
    if required["thickness_mm"] is None:
        blockers.append(_blocker(
            "missing_spec",
            "Tebal pintu belum terbaca; tabel panel hanya memuat t40 mm sehingga "
            "padanan tidak boleh diasumsikan. Lengkapi field thickness_mm.",
            "thickness_mm",
        ))
    elif not references.door_thickness_in_range(required["thickness_mm"]):
        blockers.append(_blocker(
            "thickness_probable_field_mapping",
            "Tebal %.0f mm di luar rentang pintu T35–T55 mm; kemungkinan kolom tebal "
            "berisi lebar bukaan/daun. Periksa pemetaan field, bukan tarif oversize."
            % required["thickness_mm"],
            "thickness_mm",
        ))
    elif abs(required["thickness_mm"] - 40) > 0.01:
        blockers.append(_blocker(
            "thickness_not_in_table",
            "Tebal %.0f mm di luar tabel panel t40 mm; bagian 13 menyebut rentang "
            "T35–T55 mm dan harus ditawarkan melalui permintaan tertulis."
            % required["thickness_mm"],
            "thickness_mm",
        ))
    if required["opening_width_mm"] is None or required["height_mm"] is None:
        blockers.append(_blocker(
            "missing_dimensions",
            "Ukuran pintu (lebar/tinggi) belum lengkap; kelas ukuran panel tidak dapat dipilih.",
            "width_mm" if required["opening_width_mm"] is None else "height_mm",
        ))
    if blockers:
        return _proposal("panel", status="blocked", blocker_details=blockers,
                         validity={"basis": "po_date"})

    candidates = [
        entry for entry in entries
        if entry.get("category") == "panel"
        and normalize_substrate(_attributes(entry).get("substrate")
                                or entry.get("label")) == substrate
        and (_entry_series(entry) or "").casefold() == series.casefold()
    ]
    if not candidates:
        if series == "Luxure":
            return _proposal("panel", status="blocked", blocker_details=[_blocker(
                "series_luxure_not_in_catalog",
                "Katalog 2027 hanya mencetak tabel panel 9.1 Premiere dan 9.2 "
                "Luxure Diamond; tidak ada baris panel Daiken Luxure. Pilih seri "
                "yang tercetak atau siapkan penawaran tertulis.",
                "panel_series",
            )])
        return _proposal("panel", status="blocked", blocker_details=[_blocker(
            "no_catalog_entry",
            "Katalog 2027 tidak memuat panel %s · %s." % (series, substrate),
            "panel_series",
        )])

    decisions = [(entry, entry_eligibility(item, entry, "panel")) for entry in candidates]
    eligible = [entry for entry, decision in decisions if decision["eligible"]]
    if not eligible:
        missing = next(
            (row[1] for row in decisions if row[1]["state"] == "missing_dimensions"), None
        )
        if missing is not None:
            return _proposal("panel", status="blocked", blocker_details=[_blocker(
                missing["state"], missing["reason"], "width_mm",
            )])
        thickness_bad = next(
            (row[1] for row in decisions if row[1]["state"] == "thickness_mismatch"), None
        )
        overrange = [row for row in decisions if row[1]["state"] == "overrange"]
        if overrange and thickness_bad is None:
            checked = []
            max_width = max_height = None
            for entry, decision in overrange:
                width = decision.get("entry_dimensions", {}).get("width_mm")
                height = decision.get("entry_dimensions", {}).get("height_mm")
                label = str(entry.get("label") or entry.get("id") or "")
                short = label.split("·")[-1].strip() if "·" in label else label
                checked.append("%s (%sx%s mm)" % (
                    short, ("%.0f" % width) if width else "?", ("%.0f" % height) if height else "?"))
                if width is not None and (max_width is None or width > max_width):
                    max_width = width
                if height is not None and (max_height is None or height > max_height):
                    max_height = height
                    max_label = short
            required = overrange[0][1].get("required", {})
            field = "height_mm"
            if max_height is not None and required.get("height_mm") is not None:
                field = "height_mm" if required["height_mm"] > max_height else "width_mm"
            message = (
                "Pintu %.0fx%.0f mm melebihi semua kelas panel %s · %s yang diperiksa: %s. "
                "Envelope terbesar %.0fx%.0f mm; tidak ada faktor oversize otomatis."
                % (
                    required.get("width_mm") or 0, required.get("height_mm") or 0,
                    series, substrate or "-", ", ".join(checked),
                    max_width or 0, max_height or 0,
                )
            )
            return _proposal("panel", status="blocked", blocker_details=[_blocker(
                "size_out_of_table", message, field,
            )])
        if thickness_bad is not None:
            return _proposal("panel", status="blocked", blocker_details=[_blocker(
                thickness_bad["state"], thickness_bad["reason"], "thickness_mm",
            )])
        decision = decisions[0][1]
        code = "size_out_of_table" if decision["state"] == "overrange" else decision["state"]
        return _proposal("panel", status="blocked", blocker_details=[_blocker(
            code, decision["reason"],
            "width_mm" if decision["state"] == "overrange" else None,
        )])

    sized = []
    for entry in eligible:
        width, height = _entry_dimensions(entry)
        sized.append((entry, width, height))
    sized.sort(key=lambda row: (row[1] * row[2], row[1], row[2], row[0].get("id") or ""))
    entry, entry_width, entry_height = sized[0]
    same = [row for row in sized if row[1] == entry_width and row[2] == entry_height]
    if len(same) > 1:
        return _proposal(
            "panel", status="ambiguous",
            candidates=[
                {"entry_id": row[0].get("id"), "label": row[0].get("label"),
                 "rate": row[0].get("rate")}
                for row in same
            ],
            blocker_details=[_blocker(
                "duplicate_catalog_rows",
                "Beberapa entri katalog memakai ukuran yang sama; pilih satu secara manual.",
            )],
        )
    rate = _integer(entry.get("rate"))
    rates = _rates(entry)
    if rate is None or len(rates) != 1:
        return _proposal("panel", status="blocked", entry=entry, blocker_details=[_blocker(
            "rate_unresolved",
            "Entri katalog %s tidak memiliki satu harga pasti; pilih harga manual."
            % entry.get("id"),
        )])
    if entry.get("needs_review") or str(entry.get("status") or "").lower() not in (
            "extracted", "reviewed"):
        return _proposal("panel", status="blocked", entry=entry, blocker_details=[_blocker(
            "entry_needs_review",
            "Entri katalog %s masih perlu ditinjau sebelum dipakai." % entry.get("id"),
        )])
    validity = _validity(_entry_pricelist(entry), project, today)
    if validity["status"] == "not_applicable":
        return _proposal("panel", status="invalid", entry=entry, validity=validity,
                         blocker_details=[_blocker("validity", validity["message"])])

    reasons = [
        "Panel %s · %s · %s (%dx%d mm) t40 mm cocok dengan pintu %.0fx%.0f mm "
        "(kelas terkecil yang memuat ukuran pintu)."
        % (series, substrate, (_attributes(entry).get("size") or "").lower(),
           entry_width, entry_height, required["width_mm"], required["height_mm"]),
        "Harga katalog %s bagian %s, satuan %s." % (
            _entry_pricelist(entry).get("title") or "katalog",
            entry.get("section") or "-", entry.get("unit") or "-"),
    ]
    if quantity and basis == "daun":
        reasons.append("Jumlah panel = %s (per daun)." % note)
    return _proposal("panel", status="proposed", entry=entry, validity=validity,
                     reasons=reasons, quantity=quantity, quantity_basis=basis,
                     quantity_note=note)


ROLE_SPEC_FIELDS = {
    "panel": ("width_mm", "height_mm", "thickness_mm", "leaf_widths_mm",
              "substrate", "finishing"),
    "core": ("core",),
    "finish": ("finishing",),
    "frame": ("frame_type", "frame_profile", "frame_thickness_mm",
              "frame_wall_mm", "frame_joint", "frame_scope"),
    "mikiri": ("mikiri_wall_mm", "mikiri_sides"),
    "cover": ("cover_length_mm", "cover_sides"),
    "grooving": ("width_mm", "height_mm", "leaf_widths_mm", "groove_lines"),
}


def role_spec_digest(item: dict, role: str) -> str | None:
    """Stable digest of the item fields that select one role's catalog row.

    Saving a component together with this digest lets a later MOM edit tell a
    genuinely stale automatic component (spec digest changed) from a catalogue
    row that merely disappeared (same digest, no fresh proposal).
    """
    fields = ROLE_SPEC_FIELDS.get(str(role or "").casefold())
    if not fields or not isinstance(item, dict):
        return None
    payload = []
    for field in fields:
        value = item.get(field)
        if isinstance(value, (list, tuple)):
            value = tuple(value)
        elif isinstance(value, str):
            value = re.sub(r"\s+", " ", value).strip().casefold()
        payload.append((field, value))
    return hashlib.sha256(repr(tuple(payload)).encode("utf-8")).hexdigest()


def propose_components(item: dict, catalog: Any, *, project: dict | None = None,
                       today: str | None = None) -> list[dict]:
    """Propose catalog price components for one extracted door item.

    Returns one proposal per role (panel, core, finish, frame, grooving) with
    ``status`` ``proposed`` / ``ambiguous`` / ``blocked`` / ``invalid``.  A
    ``proposed`` proposal carries ``proposed_component`` (unapproved, priced
    from the catalog) and the entry/section/source that justify it.  Missing or
    ambiguous specs produce ``blocker_details`` instead of a rate.
    """
    if not isinstance(item, dict):
        return []
    entries = _entry_list(catalog)
    panel = _panel_role(item, entries, project, today)
    proposals = [panel]
    proposals.extend(additional_role_proposals(item, entries, project, today,
                                               panel_proposal=panel))
    for proposal in proposals:
        if isinstance(proposal, dict):
            proposal["spec_digest"] = role_spec_digest(item, proposal.get("role"))
    return proposals


def _select(entries: list[dict], category: str, *, all_tokens: tuple = (),
            any_tokens: tuple = (), predicate=None) -> list[dict]:
    selected = []
    for entry in entries:
        if entry.get("category") != category:
            continue
        label = str(entry.get("label") or "").upper()
        if all_tokens and not all(token in label for token in all_tokens):
            continue
        if any_tokens and not any(token in label for token in any_tokens):
            continue
        if predicate is not None and not predicate(entry):
            continue
        selected.append(entry)
    return selected


def _candidate(entry: dict) -> dict:
    return {
        "entry_id": entry.get("id"),
        "label": entry.get("label"),
        "rate": _integer(entry.get("rate")),
        "unit": entry.get("unit"),
        "section": entry.get("section"),
    }


def _entry_usable(entry: dict) -> tuple[bool, str | None]:
    """A proposal may only quote a single, already extracted rate."""
    if str(entry.get("status") or "").lower() not in ("extracted", "reviewed"):
        return False, "entry_not_extracted"
    rates = _rates(entry)
    if _integer(entry.get("rate")) is None or len(rates) != 1:
        return False, "rate_unresolved"
    return True, None


def _finish_role(item: dict, entries: list[dict], project: dict | None,
                 today: str | None) -> dict | None:
    text = " ".join(
        str(item.get(field) or "") for field in ("finishing", "description")
    ).casefold()
    if "olefin" not in text:
        return None

    options = _select(entries, "finish", all_tokens=("OLEFIN",))
    if not options:
        return _proposal("finish", status="blocked", blocker_details=[_blocker(
            "no_catalog_entry",
            "Katalog 2027 tidak memuat baris finishing Daiken Luxure (OLEFIN).",
            "finishing",
        )])
    entry = options[0]
    usable, code = _entry_usable(entry)
    if not usable:
        return _proposal("finish", status="blocked", entry=entry,
                         blocker_details=[_blocker(code, _unusable_message(entry, code))])
    quantity, basis, note, blockers = _quantity_for_role(item, "finish")
    if blockers:
        return _proposal("finish", status="blocked", entry=entry,
                         blocker_details=blockers)
    validity = _validity(_entry_pricelist(entry), project, today)
    if validity["status"] == "not_applicable":
        return _proposal("finish", status="invalid", entry=entry, validity=validity,
                         blocker_details=[_blocker("validity", validity["message"])])
    return _proposal(
        "finish", status="proposed", entry=entry, validity=validity,
        reasons=[
            "Finishing OLEFIN disebut eksplisit pada item; harga katalog %s "
            "bagian %s per %s." % (
                _entry_pricelist(entry).get("title") or "katalog",
                entry.get("section") or "-", entry.get("unit") or "-"),
            "Jumlah finishing = %s." % note,
        ],
        quantity=quantity, quantity_basis=basis, quantity_note=note,
    )


def _unusable_message(entry: dict, code: str | None) -> str:
    if code == "entry_not_extracted":
        return ("Entri katalog %s belum selesai diekstrak; harga belum dipakai."
                % entry.get("id"))
    return ("Entri katalog %s tidak memiliki satu harga pasti; pilih harga manual."
            % entry.get("id"))


def _entry_includes_hollow_core(entry: dict | None) -> bool:
    """True when the printed panel row already includes the Hollow Core.

    Sections 9.1/9.2 print ``Hollow Core Finish Daiken <series> 00 Design`` for
    every panel row, so the Hollow Core is part of the panel rate and §9.3 has no
    Hollow Core add-on.  The description decides when the entry carries one; the
    section is only a fallback for rows imported without it.
    """

    if not isinstance(entry, dict):
        return False
    if str(entry.get("category") or "").strip().casefold() != "panel":
        return False
    description = " ".join(
        str(entry.get(field) or "")
        for field in ("description", "series_description", "core_description")
    ).strip()
    text = re.sub(r"[^a-z0-9 ]+", " ", description.casefold())
    if text.strip():
        return "hollow core" in text
    return str(entry.get("section") or "").strip() in ("9.1", "9.2")


def _attached_panel_entry(item: dict, entries: list[dict],
                          panel_proposal: dict | None = None) -> dict | None:
    """The panel row this item already uses (stored component or proposal)."""

    index = {
        str(entry.get("id")): entry
        for entry in entries
        if isinstance(entry, dict) and entry.get("id")
    }
    identifiers: list[str] = []
    stored = item.get("components")
    for component in stored if isinstance(stored, list) else []:
        if not isinstance(component, dict):
            continue
        if str(component.get("role") or "").strip().casefold() != "panel":
            continue
        if component.get("catalog_id"):
            identifiers.append(str(component.get("catalog_id")))
    proposals = [panel_proposal]
    stored_proposals = item.get("catalog_proposals")
    if isinstance(stored_proposals, list):
        proposals.extend(stored_proposals)
    for proposal in proposals:
        if not isinstance(proposal, dict):
            continue
        if str(proposal.get("role") or "").strip().casefold() != "panel":
            continue
        component = proposal.get("proposed_component")
        if isinstance(component, dict) and component.get("catalog_id"):
            identifiers.append(str(component.get("catalog_id")))
        elif proposal.get("entry_id"):
            identifiers.append(str(proposal.get("entry_id")))
    for identifier in identifiers:
        entry = index.get(identifier)
        if entry is not None:
            return entry
    return None


def _core_role(item: dict, entries: list[dict], project: dict | None,
               today: str | None, panel_proposal: dict | None = None) -> dict:
    raw = str(item.get("core") or "").strip()
    normalized = references.normalize_core(raw)
    text = re.sub(r"[^a-z0-9 ]+", " ", raw.casefold())
    options = [entry for entry in entries if entry.get("category") == "core_addon"]

    full_core = "fullcore" in text or "full core" in text
    honeycomb = "honeycomb" in text
    if full_core and honeycomb:
        return _proposal(
            "core", status="ambiguous",
            candidates=[_candidate(entry) for entry in options],
            blocker_details=[_blocker(
                "core_composite_not_in_table",
                "Konstruksi 'FullCore & Honeycomb' tidak punya satu baris harga pada "
                "bagian 9.3; pilih padanan katalog secara manual agar inti tidak "
                "dihitung dua kali.",
                "core",
            )],
        )
    if full_core and not honeycomb:
        # "Full Core" is the AF's solid-core wording.  The 2027 table has no
        # "Full Core" row and the term is *not* identical to "Wooden Core"
        # (seed issue D1: "Istilah full core dan wooden core tidak identik").
        # Offer the candidate rows but never attach a tariff silently; the raw
        # text stays visible and the estimator picks the real construction.
        return _proposal(
            "core", status="ambiguous",
            candidates=[_candidate(entry) for entry in options],
            blocker_details=[_blocker(
                "core_unknown_type",
                "Konstruksi 'Full Core' bukan nama baris bagian 9.3 dan tidak identik "
                "dengan Wooden Core; pilih padanan katalog secara manual agar harga "
                "inti tidak ditebak.",
                "core",
            )],
        )
    if not raw:
        return _proposal("core", status="blocked", blocker_details=[_blocker(
            "core_missing",
            "Konstruksi inti pintu belum terbaca; bagian 9.3 memisahkan Paper-Honeycomb, "
            "MDF-Honeycomb, Particle Board dan Wooden Core dengan harga berbeda.",
            "core",
        )])
    if not normalized["normalized"]:
        if honeycomb:
            ambiguous = [
                entry for entry in options
                if _entry_core_key(entry) in ("paper", "mdf")
            ]
            return _proposal(
                "core", status="ambiguous",
                candidates=[_candidate(entry) for entry in ambiguous],
                blocker_details=[_blocker(
                    "core_honeycomb_type_unknown",
                    "Core 'Honeycomb' belum menyebut bahan: Paper-Honeycomb at the catalog rate/door "
                    "atau MDF-Honeycomb at the catalog rate/door. Lengkapi field core.",
                    "core",
                )],
            )
        return _proposal(
            "core", status="ambiguous",
            candidates=[_candidate(entry) for entry in options],
            blocker_details=[_blocker(
                "core_unknown_type",
                "Konstruksi inti %r tidak dikenali pada bagian 9.3; pilih baris katalog "
                "secara manual." % raw,
                "core",
            )],
        )

    wanted = CORE_ENTRY_KEYS.get(normalized["normalized"])
    if wanted == "hollow":
        panel_entry = _attached_panel_entry(item, entries, panel_proposal)
        if panel_entry is not None and _entry_includes_hollow_core(panel_entry):
            section = str(panel_entry.get("section") or "").strip() or "-"
            return _proposal(
                "core", status="included",
                reasons=[
                    "Konstruksi inti Hollow Core sudah termasuk harga panel bagian "
                    "%s '%s'; tidak ada tarif core tambahan yang boleh dijumlahkan."
                    % (section, panel_entry.get("label") or panel_entry.get("id")),
                ],
            )
        # The catalog *does* price Hollow Core - inside every 9.1/9.2 panel row.
        # It is never a separate rate, so it is never a separate missing price
        # either; without a chosen panel row its value simply comes with the
        # panel that still has to be priced.
        return _proposal(
            "core", status="included",
            reasons=[
                "Hollow Core tidak menambah harga terpisah; nilainya mengikuti baris "
                "panel bagian 9.1/9.2, yang untuk kode ini belum dipilih.",
            ],
        )
    candidates = [
        entry for entry in options if _entry_core_key(entry) == wanted
    ]
    if not candidates:
        return _proposal("core", status="blocked", blocker_details=[_blocker(
            "no_catalog_entry",
            "Katalog 2027 tidak memuat baris konstruksi inti untuk %s."
            % normalized["normalized"],
            "core",
        )])
    entry = candidates[0]
    usable, code = _entry_usable(entry)
    if not usable:
        return _proposal("core", status="blocked", entry=entry,
                         blocker_details=[_blocker(code, _unusable_message(entry, code))])
    quantity, basis, note, blockers = _quantity_for_role(item, "core")
    if blockers:
        return _proposal("core", status="blocked", entry=entry, blocker_details=blockers)
    validity = _validity(_entry_pricelist(entry), project, today)
    if validity["status"] == "not_applicable":
        return _proposal("core", status="invalid", entry=entry, validity=validity,
                         blocker_details=[_blocker("validity", validity["message"])])
    return _proposal(
        "core", status="proposed", entry=entry, validity=validity,
        reasons=[
            "Konstruksi inti %s cocok dengan baris 9.3 '%s' (%s/door)."
            % (normalized["normalized"], entry.get("label"),
               entry.get("unit") or "door"),
            "Jumlah inti = %s." % note,
        ],
        quantity=quantity, quantity_basis=basis, quantity_note=note,
    )


def _frame_requested(item: dict) -> bool:
    frame_type = str(item.get("frame_type") or "").strip().casefold()
    if "tanpa" in frame_type:
        return False
    if str(item.get("frame_scope") or "").strip().casefold() == "exclude":
        return False
    if frame_type or item.get("frame_profile") or item.get("frame_thickness_mm") is not None:
        return True
    text = " ".join(
        str(item.get(field) or "") for field in ("scope", "description")
    ).casefold()
    return any(token in text for token in ("kusen", "frame", "waku"))


def _frame_profile_geometry(text: str) -> tuple[str | None, float | None, float | None]:
    raw = str(text or "").upper()
    family = None
    for token in ("ADU MANIS", "WAKU", "SWING", "SLIDING"):
        if token in raw:
            family = token
            break
    if family is None and raw.strip():
        family = raw.strip().split()[0]
    numbers = [float(value) for value in re.findall(r"\d+(?:[.,]\d+)?", raw)]
    width = wall = None
    match = re.search(r"(\d{2,3})\s*[xX]\s*(\d{2,4})", raw)
    if match:
        width, wall = float(match.group(1)), float(match.group(2))
    elif len(numbers) >= 2:
        width, wall = numbers[0], numbers[1]
    return family, width, wall


def _frame_item_geometry(item: dict) -> dict:
    family, profile_width, profile_wall = _frame_profile_geometry(
        item.get("frame_profile") or "")
    frame_type = str(item.get("frame_type") or "").strip().casefold()
    if not family and frame_type:
        family = frame_type.upper()
    width = _number(item.get("frame_thickness_mm"))
    wall = _number(item.get("frame_wall_mm"))
    if wall is None:
        wall = _number(item.get("wall_mm"))
    return {
        "type": frame_type,
        "family": family,
        "width_mm": width if width is not None else profile_width,
        "wall_mm": wall if wall is not None else profile_wall,
        "joint": str(item.get("frame_joint") or "").strip().casefold() or None,
    }


def _frame_entry_geometry(entry: dict) -> dict:
    attributes = _attributes(entry)
    profile = attributes.get("profile")
    family = str(profile or attributes.get("frame_type") or "").strip().upper()
    if not family:
        family = str(entry.get("label") or "").strip().upper().split(" ")[0]
    if profile or attributes.get("width_mm") is not None:
        width = _number(attributes.get("width_mm"))
    else:
        width = _number(attributes.get("thickness_mm"))
    walls = set()
    wall = _number(attributes.get("wall_mm"))
    if wall is not None:
        walls.add(wall)
    for source in (attributes.get("code"), entry.get("label")):
        for value in re.findall(r"W\s*(\d{2,4})", str(source or "").upper()):
            walls.add(float(value))
    return {
        "family": family,
        "width_mm": width,
        "walls": walls,
        "joint": str(attributes.get("joint") or "").strip().casefold() or None,
    }


def _frame_role(item: dict, entries: list[dict], project: dict | None,
                today: str | None) -> dict | None:
    if not _frame_requested(item):
        return None
    text = " ".join(
        str(item.get(field) or "") for field in ("scope", "description")
    ).casefold()
    geometry = _frame_item_geometry(item)
    frame_type = geometry["type"]
    if not frame_type:
        if "sliding" in text or "geser" in text:
            frame_type = "sliding"
        elif "swing" in text or "ayun" in text:
            frame_type = "swing"
        geometry["type"] = frame_type
        if not geometry["family"]:
            geometry["family"] = frame_type.upper() or None
    thickness = geometry["width_mm"]
    wall = geometry["wall_mm"]

    blockers = []
    if not frame_type:
        blockers.append(_blocker(
            "frame_spec_missing",
            "Jenis kusen (waku/adumanis/swing/sliding) belum terbaca; tabel bagian 10 "
            "memakai kode dan harga berbeda.",
            "frame_type",
        ))
    if thickness is None:
        blockers.append(_blocker(
            "frame_spec_missing",
            "Tebal/profil kusen (25 atau 36 mm) belum terbaca; harga waku berbeda "
            "per tebal.",
            "frame_thickness_mm",
        ))
    if blockers:
        return _proposal("frame", status="blocked", blocker_details=blockers)

    wanted_families = set()
    if frame_type in ("waku", "adumanis", "adu manis"):
        if frame_type.startswith("adu"):
            wanted_families = {"ADU MANIS", "ADU"}
        else:
            wanted_families = {"WAKU", "SWING", "SLIDING"}
    else:
        wanted_families = {frame_type.upper()}

    candidates = []
    for entry in entries:
        if entry.get("category") != "waku":
            continue
        entry_geometry = _frame_entry_geometry(entry)
        if entry_geometry["family"] not in wanted_families:
            continue
        if entry_geometry["width_mm"] is not None \
                and abs(entry_geometry["width_mm"] - thickness) > 0.01:
            continue
        if wall is not None and entry_geometry["walls"] \
                and wall not in entry_geometry["walls"]:
            continue
        if geometry["joint"] and entry_geometry["joint"] \
                and geometry["joint"] != entry_geometry["joint"]:
            continue
        candidates.append(entry)
    if not candidates:
        return _proposal("frame", status="blocked", blocker_details=[_blocker(
            "no_catalog_entry",
            "Katalog 2027 tidak memuat kusen %s tebal %.0f mm%s."
            % (frame_type, thickness,
               "" if wall is None else " untuk dinding %.0f mm" % wall),
            "frame_type",
        )])
    if wall is None:
        return _proposal(
            "frame", status="ambiguous",
            candidates=[_candidate(entry) for entry in candidates],
            blocker_details=[_blocker(
                "frame_wall_unknown",
                "Kode kusen (W90/W120/W150) bergantung pada tebal dinding; isi "
                "frame_wall_mm atau pilih baris katalog secara manual.",
                "frame_wall_mm",
            )],
        )
    entry = candidates[0]
    usable, code = _entry_usable(entry)
    if not usable:
        return _proposal("frame", status="blocked", entry=entry,
                         blocker_details=[_blocker(code, _unusable_message(entry, code))])
    quantity, basis, note, blockers = _quantity_for_role(item, "frame")
    if blockers:
        return _proposal("frame", status="blocked", entry=entry, blocker_details=blockers)
    validity = _validity(_entry_pricelist(entry), project, today)
    if validity["status"] == "not_applicable":
        return _proposal("frame", status="invalid", entry=entry, validity=validity,
                         blocker_details=[_blocker("validity", validity["message"])])
    reasons = [
        "Kusen %s · profil %.0f x %.0f mm%s cocok dengan baris bagian 10 '%s' "
        "(set per pintu)." % (
            frame_type, thickness, wall,
            " · " + item.get("frame_joint") if item.get("frame_joint") else "",
            entry.get("label")),
    ]
    if entry.get("needs_review"):
        reasons.append(
            "Entri katalog ditandai perlu ditinjau (satuan tidak tercetak); "
            "konfirmasi satuan set sebelum approval."
        )
    return _proposal("frame", status="proposed", entry=entry, validity=validity,
                     reasons=reasons, quantity=quantity, quantity_basis=basis,
                     quantity_note=note)


def _mikiri_role(item: dict, entries: list[dict], project: dict | None,
                 today: str | None) -> dict | None:
    text = " ".join(
        str(item.get(field) or "") for field in ("scope", "description")
    ).casefold()
    if "mikiri" not in text and not (
            item.get("mikiri_wall_mm") is not None
            or item.get("mikiri_sides") not in (None, "")):
        return None
    wall = _number(item.get("mikiri_wall_mm") if item.get("mikiri_wall_mm") is not None
                   else item.get("wall_mm"))
    sides = _side_count(item.get("mikiri_sides"))
    blockers = []
    if wall is None:
        blockers.append(_blocker(
            "mikiri_spec_missing",
            "Tebal dinding untuk mikiri belum terbaca; tabel bagian 11 berisi 150, "
            "180 dan 210 mm dengan harga berbeda.",
            "mikiri_wall_mm",
        ))
    if sides is None:
        blockers.append(_blocker(
            "mikiri_spec_missing",
            "Jumlah sisi mikiri (1 atau 2 sisi) belum terbaca; harga 1 sisi dan "
            "2 sisi berbeda.",
            "mikiri_sides",
        ))
    if blockers:
        return _proposal("mikiri", status="blocked", blocker_details=blockers)

    wanted_sides = "2 sisi" if int(sides) >= 2 else "1 sisi"
    candidates = _select(
        entries, "mikiri",
        predicate=lambda entry: _number(_attributes(entry).get("wall_mm")) == wall
        and str(_attributes(entry).get("sides") or "").casefold() == wanted_sides,
    )
    if not candidates:
        return _proposal("mikiri", status="blocked", blocker_details=[_blocker(
            "no_catalog_entry",
            "Katalog 2027 tidak memuat mikiri %s mm · %s."
            % ("%.0f" % wall, wanted_sides),
            "mikiri_wall_mm",
        )])
    entry = candidates[0]
    usable, code = _entry_usable(entry)
    if not usable:
        return _proposal("mikiri", status="blocked", entry=entry,
                         blocker_details=[_blocker(code, _unusable_message(entry, code))])
    quantity, basis, note, blockers = _quantity_for_role(item, "mikiri")
    if blockers:
        return _proposal("mikiri", status="blocked", entry=entry, blocker_details=blockers)
    validity = _validity(_entry_pricelist(entry), project, today)
    if validity["status"] == "not_applicable":
        return _proposal("mikiri", status="invalid", entry=entry, validity=validity,
                         blocker_details=[_blocker("validity", validity["message"])])
    reasons = [
        "Mikiri %.0f mm · %s cocok dengan bagian 11 '%s'."
        % (wall, wanted_sides, entry.get("label")),
    ]
    if not entry.get("unit"):
        reasons.append(
            "Tabel bagian 11 tidak mencetak satuan; kuantitas dihitung per set pintu."
        )
    return _proposal("mikiri", status="proposed", entry=entry, validity=validity,
                     reasons=reasons, quantity=quantity, quantity_basis=basis,
                     quantity_note=note)


def _cover_role(item: dict, entries: list[dict], project: dict | None,
                today: str | None) -> dict | None:
    text = " ".join(
        str(item.get(field) or "") for field in ("scope", "description")
    ).casefold()
    if "cover" not in text and not (
            item.get("cover_length_mm") is not None
            or item.get("cover_sides") not in (None, "")):
        return None
    length = _number(item.get("cover_length_mm"))
    if length is None:
        return _proposal("cover", status="blocked", blocker_details=[_blocker(
            "cover_spec_missing",
            "Panjang cover belum terbaca; tabel bagian 12 memakai panjang 1499, 2000 "
            "dan 2400 mm dengan harga berbeda.",
            "cover_length_mm",
        )])
    sides = _side_count(item.get("cover_sides")) or 2
    wanted_sides = "2 sisi" if int(sides) >= 2 else "1 sisi"
    wanted_count = 2 if int(sides) >= 2 else 1

    def cover_sides_match(entry: dict) -> bool:
        attributes = _attributes(entry)
        for field in ("sides", "lamination", "lamination_note"):
            count = _side_count(attributes.get(field))
            if count is not None:
                return count == wanted_count
        return False

    candidates = _select(entries, "cover", predicate=cover_sides_match)
    fitting = [
        entry for entry in candidates
        if (_number(_attributes(entry).get("length_mm")) or 0) >= length
    ]
    if not fitting:
        return _proposal("cover", status="blocked", blocker_details=[_blocker(
            "cover_length_out_of_table",
            "Cover %.0f mm melebihi panjang tabel bagian 12 (maks 2400 mm)." % length,
            "cover_length_mm",
        )])
    fitting.sort(key=lambda entry: _number(_attributes(entry).get("length_mm")) or 0)
    entry = fitting[0]
    usable, code = _entry_usable(entry)
    if not usable:
        return _proposal("cover", status="blocked", entry=entry,
                         blocker_details=[_blocker(code, _unusable_message(entry, code))])
    quantity, basis, note, blockers = _quantity_for_role(item, "cover")
    if blockers:
        return _proposal("cover", status="blocked", entry=entry, blocker_details=blockers)
    validity = _validity(_entry_pricelist(entry), project, today)
    if validity["status"] == "not_applicable":
        return _proposal("cover", status="invalid", entry=entry, validity=validity,
                         blocker_details=[_blocker("validity", validity["message"])])
    entry_length = _number(_attributes(entry).get("length_mm"))
    reasons = [
        "Cover %.0f mm (%s) dipetakan ke baris bagian 12 terdekat yang memuat, "
        "%.0f mm." % (length, wanted_sides, entry_length or 0),
    ]
    if entry_length and entry_length != length:
        reasons.append(
            "Panjang dipotong dari profil %.0f mm; bukan penambahan harga."
            % entry_length
        )
    return _proposal("cover", status="proposed", entry=entry, validity=validity,
                     reasons=reasons, quantity=quantity, quantity_basis=basis,
                     quantity_note=note)


def _design_role(item: dict, entries: list[dict], project: dict | None,
                 today: str | None, kind: str) -> dict | None:
    """Price the explicit glass/louver design at its real m² geometry."""
    design = mom_requirements.design_type(item)
    specs, _errors = mom_requirements.normalise_specs(
        item.get(f"{kind}_specs"), kind)
    if design != kind and not (design == "mixed" and specs):
        return None
    if design == kind and not specs:
        return _proposal(kind, status="blocked", blocker_details=[_blocker(
            f"{kind}_specs_required",
            "Design %s dipilih tetapi ukuran/jumlah belum diisi; katalog 10.%s "
            "dihargai per m² as set." % (kind, "c" if kind == "glass" else "d"),
            f"{kind}_specs",
        )])
    geometry = [error for error in mom_requirements.design_errors(item)
                if error.startswith(kind)]
    if geometry:
        return _proposal(kind, status="blocked", blocker_details=[_blocker(
            "design_geometry_invalid",
            "Geometri %s melebihi daun pintu atau tidak valid; harga tidak dihitung. "
            "Periksa lebar/tinggi dan jumlah." % kind,
            f"{kind}_specs",
        )])
    options = _select(entries, "additional", all_tokens=(kind.upper(),))
    if not options:
        return _proposal(kind, status="blocked", blocker_details=[_blocker(
            "no_catalog_entry",
            "Katalog 2027 tidak memuat baris %s; harga tidak boleh dibuat." % kind,
            f"{kind}_specs",
        )])
    if kind == "glass":
        wanted = _explicit_glass_thickness_mm(item)
        if wanted is not None:
            fitting = [
                entry for entry in options
                if _entry_glass_thickness_mm(entry) is not None
                and abs(_entry_glass_thickness_mm(entry) - wanted) <= 0.01
            ]
            if not fitting:
                printed = sorted({
                    _entry_glass_thickness_mm(entry) for entry in options
                    if _entry_glass_thickness_mm(entry) is not None
                })
                printed_text = ", ".join("%.0f mm" % value for value in printed) or "-"
                return _proposal(kind, status="blocked", blocker_details=[_blocker(
                    "glass_thickness_not_in_catalog",
                    "Spesifikasi kaca %.0f mm tidak ada pada katalog 2027; baris 9.4 "
                    "hanya memuat kaca %s. Terbitkan rate %.0f mm atau konfirmasi "
                    "pemakaian kaca katalog secara eksplisit."
                    % (wanted, printed_text, wanted),
                    f"{kind}_specs",
                )])
            options = fitting
    entry = options[0]
    usable, code = _entry_usable(entry)
    if not usable:
        return _proposal(kind, status="blocked", entry=entry,
                         blocker_details=[_blocker(code, _unusable_message(entry, code))])
    quantity, basis, note, blockers = _quantity_for_role(item, kind)
    if blockers:
        return _proposal(kind, status="blocked", entry=entry,
                         blocker_details=blockers)
    validity = _validity(_entry_pricelist(entry), project, today)
    if validity["status"] == "not_applicable":
        return _proposal(kind, status="invalid", entry=entry, validity=validity,
                         blocker_details=[_blocker("validity", validity["message"])])
    return _proposal(
        kind, status="proposed", entry=entry, validity=validity,
        reasons=[
            "Design %s dihitung dari geometri eksplisit %s; katalog bagian %s "
            "per %s." % (kind, note, entry.get("section") or "-",
                         entry.get("unit") or "-"),
        ],
        quantity=quantity, quantity_basis=basis, quantity_note=note,
    )


def _edging_role(item: dict, entries: list[dict], project: dict | None,
                 today: str | None) -> dict | None:
    """Edging is mandatory, but the 2027 catalog has no edging price row."""
    state = mom_requirements.edging_state(item)
    if not state["explicit"]:
        return _proposal("edging", status="blocked", blocker_details=[_blocker(
            "edging_missing",
            "Edging belum dipilih. Isi material dan tipe, atau pilih None secara "
            "eksplisit; kosong tidak dianggap tanpa edging.",
            "edging_material",
        )])
    if state["invalid"]:
        return _proposal("edging", status="blocked", blocker_details=[_blocker(
            "edging_invalid",
            "Pilihan edging tidak konsisten: %s." % ", ".join(state["errors"]),
            "edging_material",
        )])
    if state["none"]:
        return None
    options = _select(entries, "edging")
    if not options:
        return _proposal("edging", status="blocked", blocker_details=[_blocker(
            "no_catalog_entry",
            "Katalog 2027 (63 entri) tidak memuat baris harga edging untuk %s / %s; "
            "harga tidak dihitung dan harus dikonfirmasi." % (
                state["material"], state["type"]),
            "edging_material",
        )])
    entry = options[0]
    usable, code = _entry_usable(entry)
    if not usable:
        return _proposal("edging", status="blocked", entry=entry,
                         blocker_details=[_blocker(code, _unusable_message(entry, code))])
    quantity, basis, note, blockers = _quantity_for_role(item, "edging")
    if blockers:
        return _proposal("edging", status="blocked", entry=entry,
                         blocker_details=blockers)
    validity = _validity(_entry_pricelist(entry), project, today)
    return _proposal(
        "edging", status="proposed", entry=entry, validity=validity,
        reasons=["Edging %s / %s mengikuti baris katalog bagian %s." % (
            state["material"], state["type"], entry.get("section") or "-")],
        quantity=quantity, quantity_basis=basis, quantity_note=note,
    )


def _grooving_role(item: dict, entries: list[dict], project: dict | None,
                   today: str | None) -> dict | None:
    text = " ".join(
        str(item.get(field) or "") for field in ("description", "scope", "finishing")
    ).casefold()
    named = "groov" in text or "alur" in text
    match = re.search(r"(\d+)\s*(?:x\s*)?(?:groove|alur)", text)
    lines = int(match.group(1)) if match else None
    structured = _number(item.get("groove_lines"))
    if structured is not None:
        lines = int(structured)
        named = lines > 0
        if lines <= 0:
            return None
    mandatory = 0
    if lines is None and not named and normalize_series(item) == "Luxure Diamond":
        width = _number(item.get("width_mm")) or 0
        height = _number(item.get("height_mm")) or 0
        if width > 1210:
            mandatory += 1
        if height > 2400:
            mandatory += 1
    if lines is None and not mandatory and not named:
        return None
    if lines is None and mandatory:
        lines = mandatory
    options = _select(entries, "additional", all_tokens=("GROOV",))
    if not options:
        return _proposal("grooving", status="blocked", blocker_details=[_blocker(
            "no_catalog_entry",
            "Katalog 2027 tidak memuat baris grooving bagian 9.4.",
        )])
    if lines is None:
        return _proposal(
            "grooving", status="ambiguous",
            candidates=[_candidate(entry) for entry in options],
            blocker_details=[_blocker(
                "grooving_count_unknown",
                "Grooving wajib menurut catatan seri (W>1210 mm / H>2400 mm) tetapi "
                "jumlah garis belum eksplisit; isi jumlah garis per pintu.",
                "description",
            )],
        )
    quantity, basis, note, blockers = _quantity_for_role(item, "grooving")
    if blockers:
        return _proposal("grooving", status="blocked", blocker_details=blockers)
    entry = options[0]
    usable, code = _entry_usable(entry)
    if not usable:
        return _proposal("grooving", status="blocked", entry=entry,
                         blocker_details=[_blocker(code, _unusable_message(entry, code))])
    validity = _validity(_entry_pricelist(entry), project, today)
    if validity["status"] == "not_applicable":
        return _proposal("grooving", status="invalid", entry=entry, validity=validity,
                         blocker_details=[_blocker("validity", validity["message"])])
    total = (quantity or 0) * lines
    return _proposal(
        "grooving", status="proposed", entry=entry, validity=validity,
        reasons=[
            "%d garis grooving per pintu dibaca dari deskripsi item; harga bagian 9.4 "
            "per line." % lines,
            "Jumlah grooving = %s × %d garis = %g line." % (note or "-", lines, total),
        ],
        quantity=total, quantity_basis="line", quantity_note=note,
    )


def additional_role_proposals(item: dict, entries: list[dict],
                              project: dict | None = None,
                              today: str | None = None,
                              panel_proposal: dict | None = None) -> list[dict]:
    """Propose the non-panel components the catalog can price deterministically.

    Missing or ambiguous specs yield a blocked/ambiguous proposal with an
    actionable ``blocker_details`` entry — never a guessed rate or a production
    conversion the price guidance does not print.  ``panel_proposal`` lets the
    core role see which panel row the item uses: the 9.1/9.2 rates already
    include the Hollow Core.
    """
    proposals = []
    for builder in (_core_role, _finish_role, _frame_role, _mikiri_role,
                    _cover_role, _grooving_role, _edging_role):
        if builder is _core_role:
            result = builder(item, entries, project, today,
                             panel_proposal=panel_proposal)
        else:
            result = builder(item, entries, project, today)
        if result is not None:
            proposals.append(result)
    for kind in ("glass", "louver"):
        result = _design_role(item, entries, project, today, kind)
        if result is not None:
            proposals.append(result)
    return proposals


def _is_automatic_component(component: dict) -> bool:
    """True for a component this app adopted from its own proposal.

    ``origin`` is written by ``apply_catalog_proposals``.  Rows created before
    that marker existed are recognised by ``source=catalog`` plus a catalog id
    and no explicit picker validation stamp; a component the estimator picked
    by hand carries ``selection_validated_at`` and therefore stays manual.
    """
    if component.get("origin") == "auto_proposal":
        return True
    return bool(
        component.get("source") == "catalog"
        and component.get("catalog_id")
        and not component.get("selection_validated_at")
    )


def _keep_automatic_on_block(proposal: dict | None) -> bool:
    """Keep the cached unit price when only quantity/date blocks the proposal.

    A missing item quantity or an out-of-period PO date changes the extension
    or validity of a price, not which component the specification selects.
    Erasing the adopted unit price in that situation would hide a known price;
    the estimator must still see the unit estimate with an explicit warning.
    """
    if not isinstance(proposal, dict):
        return False
    codes = {
        str(blocker.get("code"))
        for blocker in proposal.get("blocker_details") or []
        if isinstance(blocker, dict) and blocker.get("code")
    }
    return bool(codes) and codes <= {
        "missing_quantity", "validity",
        # A catalogue row can disappear or be quarantined without the item
        # specification changing.  Keep the known price visible as reference
        # instead of silently deleting the estimator's component.
        "no_catalog_entry", "entry_needs_review", "rate_unresolved",
        "entry_not_extracted",
    }


def merge_components(stored: Any, proposals: list[dict]) -> tuple[list[dict], dict]:
    """Combine stored components with fresh automatic proposals.

    A manual stored component still wins over the automatic proposal for the
    same role or catalog entry: that is the estimator's override and its audit
    trail stays intact.  An **automatic** stored component, however, is only a
    cache of the last proposal.  After a MOM edit (frame thickness, wall, core,
    finishing, ...) it is stale and must be replaced by the fresh proposal or
    removed when the new proposal is blocked/ambiguous.  Keeping it would price
    the old specification while the screen shows the new one.
    """
    components: list[dict] = []
    if isinstance(stored, (list, tuple)):
        for entry in stored:
            if isinstance(entry, dict):
                component = dict(entry)
                component.pop("proposed", None)
                components.append(component)
    overrides: dict[str, dict] = {}
    proposals = [proposal for proposal in (proposals or []) if isinstance(proposal, dict)]
    proposed_by_role = {
        proposal.get("role"): proposal
        for proposal in proposals
        if proposal.get("status") == "proposed"
    }
    proposal_by_role = {proposal.get("role"): proposal for proposal in proposals}
    # Drop cached automatic components that no longer match the current
    # proposal.  A blocked/ambiguous proposal also removes the stale cache,
    # except when only quantity/validity blocks it (see _keep_automatic_on_block).
    fresh: list[dict] = []
    for component in components:
        if not _is_automatic_component(component):
            fresh.append(component)
            continue
        role = component.get("role")
        proposal = proposed_by_role.get(role)
        candidate = proposal.get("proposed_component") if proposal else None
        same = (
            isinstance(candidate, dict)
            and candidate.get("catalog_id") == component.get("catalog_id")
            and candidate.get("unit_price") == component.get("unit_price")
            and candidate.get("quantity") == component.get("quantity")
        )
        if same or (candidate is None and (
                (
                    component.get("spec_digest")
                    and proposal_by_role.get(role, {}).get("spec_digest")
                    and component.get("spec_digest")
                    == proposal_by_role[role].get("spec_digest")
                )
                or (
                    not component.get("spec_digest")
                    and _keep_automatic_on_block(proposal_by_role.get(role))
                )
        )):
            fresh.append(component)
        else:
            for stale_proposal in proposals:
                if stale_proposal.get("role") == role:
                    stale_proposal["stale_replaced"] = True
                    stale_proposal["stale_component"] = component.get("catalog_id") \
                        or component.get("name")
                    break
    components = fresh

    for proposal in proposals:
        if proposal.get("status") != "proposed":
            continue
        component = proposal.get("proposed_component")
        if not isinstance(component, dict):
            continue
        role = proposal.get("role")
        catalog_id = component.get("catalog_id")
        conflict = next(
            (
                existing for existing in components
                if existing.get("role") == role
                or (catalog_id and existing.get("catalog_id") == catalog_id)
            ),
            None,
        )
        if conflict is not None:
            proposal["overridden"] = True
            proposal["override_component"] = conflict.get("name")
            overrides[role] = conflict
            continue
        applied = dict(component)
        applied.setdefault("origin", "auto_proposal")
        applied.setdefault("spec_digest", proposal.get("spec_digest"))
        components.append(applied)
    return components, overrides


def reconcile_components(stored: Any, proposals: list[dict]) -> tuple[list[dict], list[dict]]:
    """Refresh only automatic components already persisted on an item.

    This is the save-path counterpart of :func:`merge_components`: it never
    adopts a brand-new proposal (commercial acceptance stays explicit), but it
    replaces or removes a cached automatic component whose specification no
    longer matches the freshly generated proposal.  Manual components are
    untouched.
    """
    components: list[dict] = []
    if isinstance(stored, (list, tuple)):
        for entry in stored:
            if isinstance(entry, dict):
                component = dict(entry)
                component.pop("proposed", None)
                components.append(component)
    proposals = [proposal for proposal in (proposals or []) if isinstance(proposal, dict)]
    proposed_by_role = {
        proposal.get("role"): proposal
        for proposal in proposals
        if proposal.get("status") == "proposed"
    }
    proposal_by_role = {proposal.get("role"): proposal for proposal in proposals}
    result: list[dict] = []
    changes: list[dict] = []
    for component in components:
        if not _is_automatic_component(component):
            result.append(component)
            continue
        role = component.get("role")
        proposal = proposed_by_role.get(role)
        candidate = proposal.get("proposed_component") if proposal else None
        same = (
            isinstance(candidate, dict)
            and candidate.get("catalog_id") == component.get("catalog_id")
            and candidate.get("unit_price") == component.get("unit_price")
            and candidate.get("quantity") == component.get("quantity")
        )
        if same or (candidate is None and (
                (
                    component.get("spec_digest")
                    and proposal_by_role.get(role, {}).get("spec_digest")
                    and component.get("spec_digest")
                    == proposal_by_role[role].get("spec_digest")
                )
                or (
                    not component.get("spec_digest")
                    and _keep_automatic_on_block(proposal_by_role.get(role))
                )
        )):
            result.append(component)
            continue
        previous = component.get("catalog_id") or component.get("name")
        if isinstance(candidate, dict):
            replacement = dict(candidate)
            replacement["origin"] = "auto_proposal"
            replacement.setdefault("source", "catalog")
            replacement["approved"] = False
            replacement["spec_digest"] = proposal.get("spec_digest")
            result.append(replacement)
            changes.append({"role": role, "action": "replaced",
                            "previous": previous,
                            "catalog_id": replacement.get("catalog_id")})
        else:
            changes.append({"role": role, "action": "removed",
                            "previous": previous})
    return result, changes


def proposal_counts(proposals: list[dict]) -> dict:
    counts = {status: 0 for status in PROPOSAL_STATUSES}
    for proposal in proposals or []:
        status = proposal.get("status")
        if status in counts:
            counts[status] += 1
    counts["total"] = len(proposals or [])
    return counts


def summary(catalog: dict) -> dict:
    """Small JSON-safe summary of a stored catalog."""
    return {
        "id": catalog.get("id"),
        "title": catalog.get("title"),
        "issuer": catalog.get("issuer"),
        "issue_date": catalog.get("issue_date"),
        "valid_from": catalog.get("valid_from"),
        "valid_to": catalog.get("valid_to"),
        "status": catalog.get("status"),
        "method": catalog.get("method"),
        "page_count": catalog.get("page_count"),
        "source_file": catalog.get("source_file"),
        "raw_sha256": catalog.get("raw_sha256"),
        "counts": catalog.get("counts"),
        "notes": catalog.get("notes", []),
        "warnings": catalog.get("warnings", []),
        "created_at": catalog.get("created_at"),
        "updated_at": catalog.get("updated_at"),
    }
