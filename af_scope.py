"""AF Product Summary and quotation-scope extraction.

The Application Form (AF) is a metadata document: it normally has no door
code + size pairs, so the door parser correctly returns zero candidates.  The
AF still states the standard product summary that applies to the paired
drawing (series, core, finishing, scope/substrate, exclusions and any
code-specific exceptions).  This module reads that section with page and
bounding-box evidence and merges it into drawing candidates without touching
dimensions, quantities or leaf interpretation.

Contract for the extraction/integration layer
---------------------------------------------
1. Call :func:`extract_af_profile` once per AF document.
2. Call :func:`apply_af_defaults` with the drawing candidates of the paired
   project.  It returns new candidates; the input list is not mutated.
3. Optionally call :func:`attach_drawing_evidence` with the original drawing
   PDF to add real page/bbox evidence and ``source_dimensions`` to every
   candidate whose code + size can be found verbatim.
4. Pass the resulting candidates to the existing ``_candidate_to_item`` path.
   AF provenance travels in ``source``/``evidence`` scalar extras, so the
   current SQLite/API schema persists it without a migration.

Rules:
* AF metadata never overrides a value already present on the drawing.
  Differences are reported as conflicts.
* A blank SPECIAL REQUEST is recorded as blank (not as "none", not as an
  exception).  No code-specific override is invented from it.
* The AF does not state a panel substrate for a legacy project; the module must leave
  ``substrate`` null and report the gap.  ``Honeycomb core`` is not MDF, HMR
  or Plywood.
* Opening dimensions from the drawing stay in ``source_dimensions`` and are
  never converted into leaf width, production height or thickness.
"""

from __future__ import annotations

import os
import re
from typing import Any, Iterable

__all__ = [
    "extract_af_profile",
    "inspect_af_document",
    "extract_af_scope",
    "af_defaults_for_code",
    "apply_af_defaults",
    "attach_drawing_evidence",
    "canonical_code",
    "SUMMARY_FIELDS",
]

MAX_AF_PAGES = 3
MAX_FILE_BYTES = 25 * 1024 * 1024
SUMMARY_FIELDS = ("series", "core", "substrate", "finishing", "scope")

_SERIES_RE = re.compile(r"daiken\s*(premiere|signature|classic|essential)", re.I)
_CODE_TOKEN_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{1,2}\.?\s?\d+(?:-\d+)?['\u2019]?)(?![A-Z0-9])")
_SECTION_END_RE = re.compile(r"target\s+quantity|design\s+by\s+drawing", re.I)


def canonical_code(value: Any) -> str:
    """Normalise a door code for comparison (``P.1`` -> ``P1``, ``D9'`` stays).

    A prime is a distinct type on the schedule (D9 vs D9'), so it is preserved;
    curly and straight primes compare equal.
    """
    text = str(value or "").strip().upper().replace("\u2019", "'").replace("`", "'")
    return re.sub(r"[^A-Z0-9']", "", text)


def _clean(value: Any, limit: int = 500) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text[:limit] or None


def _bbox(words: Iterable[dict]) -> str | None:
    words = [word for word in words if word.get("text")]
    if not words:
        return None
    x0 = min(float(word["x0"]) for word in words)
    top = min(float(word["top"]) for word in words)
    x1 = max(float(word["x1"]) for word in words)
    bottom = max(float(word["bottom"]) for word in words)
    return "%.1f,%.1f,%.1f,%.1f" % (x0, top, x1, bottom)


def _bbox_string(bbox: Any) -> str | None:
    """Format a pdfplumber bbox tuple as the app's ``x0,top,x1,bottom`` string."""
    if not bbox:
        return None
    try:
        x0, top, x1, bottom = (float(value) for value in bbox)
    except (TypeError, ValueError):
        return None
    return "%.1f,%.1f,%.1f,%.1f" % (x0, top, x1, bottom)


def _evidence(page: int, section: str, excerpt: str, bbox: str | None,
              column: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "page": page,
        "section": section,
        "excerpt": _clean(excerpt, 500),
    }
    if bbox:
        data["bbox"] = bbox
    if column:
        data["column"] = column
    return data


def _group_lines(words: list[dict]) -> list[list[dict]]:
    """Group words into visual lines without trusting PDF text order."""
    rows: list[list[dict]] = []
    for word in sorted(words, key=lambda item: (round(float(item["top"]), 1),
                                                 float(item["x0"]))):
        top = float(word["top"])
        placed = False
        for row in rows:
            if abs(float(row[0]["top"]) - top) <= 2.2:
                row.append(word)
                placed = True
                break
        if not placed:
            rows.append([word])
    for row in rows:
        row.sort(key=lambda item: float(item["x0"]))
    rows.sort(key=lambda row: (float(row[0]["top"]), float(row[0]["x0"])))
    return rows


def _split_bullets(text: str) -> list[str]:
    text = _clean(text) or ""
    text = re.sub(r"^[-•]\s*", "", text).strip()
    if not text:
        return []
    parts = re.split(r"\s+-(?=\S)", text)
    return [part.strip(" -") for part in parts if part.strip(" -")]


def _token_list(codes_text: str) -> list[str]:
    codes: list[str] = []
    for match in _CODE_TOKEN_RE.finditer(codes_text):
        code = canonical_code(match.group(1))
        if code and code not in codes:
            codes.append(code)
    return codes


def _parse_code_rule(bullet: str) -> tuple[list[str], dict[str, Any], str | None]:
    """Parse ``... D1 = FULL CORE & PW`` into codes + explicit fields."""
    if "=" not in bullet:
        return [], {}, None
    left, right = bullet.split("=", 1)
    codes = []
    # Codes sit at the end of the left side; collect every code token but do
    # not treat words such as "HMR" or "PW" as codes (they need a digit).
    for match in _CODE_TOKEN_RE.finditer(left):
        code = canonical_code(match.group(1))
        if code and code not in codes:
            codes.append(code)
    if not codes:
        return [], {}, None

    fields: dict[str, Any] = {}
    value_text = _clean(right) or ""
    upper = value_text.upper()
    if "FULL" in upper and "CORE" in upper:
        fields["core"] = "FullCore"
    elif "HONEYCOMB" in upper:
        fields["core"] = "Honeycomb core"
    elif "HOLLOW" in upper:
        fields["core"] = "Hollow Core"
    for substrate in ("PLYWOOD", "MDF", "HMR", "PARTICLE", "BLOCKBOARD"):
        if re.search(r"\b%s\b" % substrate, upper):
            fields["substrate"] = substrate
    # "FULL CORE & PW" is the AF's short form for a plywood substrate.
    if re.search(r"\bPW\b", upper):
        fields["substrate"] = "PLYWOOD"
    if "PVC" in upper:
        fields["finishing"] = "PVC Sheet"
    if "PREMIERE" in upper:
        fields["finishing"] = "Daiken Premiere"
    return codes, fields, value_text


def _looks_like_code_rule(bullet: str) -> bool:
    return "=" in bullet and bool(_CODE_TOKEN_RE.search(bullet.split("=", 1)[0]))


_HEADER_FRAGMENTS = {
    "STANDARD DDI", "STANDARD", "DDI", "SPECIAL REQUEST", "SPECIAL",
    "REQUEST", "PRODUCT SUMMARY", "TARGET QUANTITY DESIGN BY DRAWING",
}


def _is_header_fragment(text: str) -> bool:
    """True for column headings / rulers that are not product information."""
    cleaned = re.sub(r"^[-•]\s*", "", _clean(text) or "").strip()
    if not cleaned:
        return True
    if cleaned.upper() in _HEADER_FRAGMENTS:
        return True
    if re.fullmatch(r"[+\-/=…\.\s]*Design\s*0*", cleaned, re.I):
        return True
    return False


def _parse_bullet(bullet: str, page: int, section: str, bbox: str | None,
                  column: str) -> dict[str, Any]:
    """Turn one bullet into explicit fields plus notes/exclusions."""
    result: dict[str, Any] = {"fields": {}, "notes": [], "exclusions": {},
                              "raw": bullet}
    text = _clean(bullet) or ""
    lower = text.casefold()
    evidence = _evidence(page, section, text, bbox, column)

    if _looks_like_code_rule(text):
        codes, fields, value_text = _parse_code_rule(text)
        result["code_rules"] = {"codes": codes, "fields": fields,
                                "raw": text, "evidence": evidence}
        # A code rule is not a global default; only notes outside the "=" part
        # may still be relevant.  Do not read core/substrate globally here.
        return result

    # Scope and exclusions ------------------------------------------------
    if "daun" in lower and "pintu" in lower:
        if "only" in lower:
            result["fields"]["scope"] = "Daun Pintu Only"
            result["fields"]["frame_included"] = False
        else:
            result["fields"]["scope"] = "Daun Pintu + Kusen"
            result["fields"]["frame_included"] = True
        frame = re.search(r"kusen\s+(alum\w+|aluminium)", text, re.I)
        if frame:
            result["fields"]["frame_material"] = "Aluminium"

    # Exclusions may live in the STANDARD column or in SPECIAL REQUEST; they
    # apply to specific door types regardless of which column names them.
    if re.search(r"tidak\s+include|tidak\s+termasuk|dikecualikan|exclude",
                 text, re.I):
        excluded_codes = []
        match = re.search(
            r"tipe\s+([A-Z0-9][A-Z0-9,'\-\s]*?)\s*"
            r"(?:bouven|kaca|tidak\s+include|tidak\s+termasuk|dikecualikan)",
            text,
            re.I,
        )
        if match:
            excluded_codes = _token_list(match.group(1))
        if excluded_codes:
            result["exclusions"]["codes"] = excluded_codes
        components = []
        if re.search(r"bouven", text, re.I):
            components.append("Bouven")
        if re.search(r"\bkaca\b", text, re.I):
            components.append("Kaca")
        if components:
            result["exclusions"]["components"] = components
        if excluded_codes or components:
            result["exclusions"]["raw"] = text
            result["exclusions"]["evidence"] = evidence

    # Core ----------------------------------------------------------------
    core = None
    if re.search(r"hollow\s*core", lower):
        core = "Hollow Core"
    elif re.search(r"full\s*core", lower) and re.search(r"honeycomb", lower):
        core = "FullCore & Honeycomb"
    elif re.search(r"full\s*core", lower):
        core = "FullCore"
    elif re.search(r"honeycomb", lower):
        core = "Honeycomb core"
    if core:
        result["fields"]["core"] = core

    # Substrate -----------------------------------------------------------
    substrate_match = re.search(r"substrate\s+(.+)", text, re.I)
    if substrate_match:
        tail = substrate_match.group(1)
        found = [
            token for token in ("Plywood", "MDF", "HMR", "Particle", "Blockboard")
            if re.search(r"\b%s\b" % token, tail, re.I)
        ]
        if len(found) == 1:
            result["fields"]["substrate"] = found[0]
        elif found:
            result["fields"]["substrate_options"] = found
            result["notes"].append("Substrat AF menyebut beberapa pilihan: %s."
                                   % ", ".join(found))

    # Finishing / series --------------------------------------------------
    if re.search(r"finishing\s+daiken\s+sheet", text, re.I):
        result["fields"]["finishing"] = "Daiken Sheet"
    elif re.search(r"\bfin\s+pvc\s+sheet\b", text, re.I):
        result["fields"]["finishing"] = "PVC Sheet"
    elif re.search(r"\bfin\s+daiken\s+premiere\b", text, re.I):
        result["fields"]["finishing"] = "Daiken Premiere"
    series = _SERIES_RE.search(text)
    if series:
        result["fields"]["series"] = "Daiken " + series.group(1).title()

    # Notes are preserved verbatim; they are never turned into dimensions.
    if re.search(r"\btinggi\b|\bheight\b", lower) and re.search(r"\d", text):
        result["notes"].append(text)
    if re.search(r"\bt\s*:\s*\d|\bmin\s*\d", lower):
        result["notes"].append(text)
    if not result["fields"] and not result["notes"] and not result["exclusions"]:
        result["notes"].append(text)
    return result


def _af_pages(path: str, max_pages: int):
    """Yield ``(page_no, page, words, lines, width, height)`` via pdfplumber."""
    import pdfplumber  # local import keeps the module importable without it

    with pdfplumber.open(path) as pdf:
        for index, page in enumerate(pdf.pages[:max_pages], start=1):
            words = [
                {
                    "text": word.get("text") or "",
                    "x0": word.get("x0") or 0.0,
                    "x1": word.get("x1") or 0.0,
                    "top": word.get("top") or 0.0,
                    "bottom": word.get("bottom") or 0.0,
                }
                for word in page.extract_words()
            ]
            lines = page.extract_text_lines() or []
            yield index, page, words, lines, float(page.width), float(page.height)


def _find_header(words: list[dict]) -> tuple[float, float, str | None] | None:
    standards = [word for word in words if word["text"].strip().upper() == "STANDARD"]
    specials = [word for word in words if word["text"].strip().upper() == "SPECIAL"]
    if not standards or not specials:
        return None
    standard = min(standards, key=lambda word: float(word["top"]))
    special = min(
        (word for word in specials if abs(float(word["top"]) - float(standard["top"])) <= 12),
        key=lambda word: float(word["x0"]),
        default=None,
    )
    if special is None:
        return None
    return float(standard["top"]), float(special["x0"]), _bbox(
        [word for word in words if abs(float(word["top"]) - float(standard["top"])) <= 3]
    )


def _section_bounds(lines: list[dict], header_top: float) -> tuple[float, float, str | None]:
    bottom = float("inf")
    for line in lines:
        text = str(line.get("text") or "")
        top = float(line.get("top") or 0)
        if top > header_top + 2 and _SECTION_END_RE.search(text):
            bottom = min(bottom, top)
    if bottom == float("inf"):
        # Fall back to a bounded region; AF forms are one page and the product
        # summary is near the top.  Never scan the whole page as bullets.
        bottom = header_top + 90
    section_bbox = None
    section_lines = [
        line for line in lines
        if header_top - 2 <= float(line.get("top") or 0) <= bottom
    ]
    if section_lines:
        x0 = min(float(line["x0"]) for line in section_lines)
        x1 = max(float(line["x1"]) for line in section_lines)
        section_bbox = "%.1f,%.1f,%.1f,%.1f" % (
            x0, header_top, x1, max(float(line["bottom"]) for line in section_lines)
        )
    return header_top, bottom, section_bbox


def _set_field(fields: dict[str, Any], name: str, value: Any, evidence: dict) -> None:
    if value is None:
        return
    fields.setdefault(name, {"values": [], "evidence": []})
    if value not in fields[name]["values"]:
        fields[name]["values"].append(value)
    fields[name]["evidence"].append(evidence)


def _cell_line_boxes(words: list[dict], cell_bbox) -> list[tuple[str, str]]:
    """Return ``(text, bbox)`` for each visual line inside a table cell."""
    if not cell_bbox:
        return []
    x0, top, x1, bottom = (float(value) for value in cell_bbox)
    inside = [
        word for word in words
        if float(word["x0"]) >= x0 - 1.5 and float(word["x1"]) <= x1 + 1.5
        and float(word["top"]) >= top - 1.5 and float(word["bottom"]) <= bottom + 1.5
    ]
    return [
        (" ".join(word["text"] for word in row), _bbox(row))
        for row in _group_lines(inside)
        if any(word["text"].strip() for word in row)
    ]


def _table_summary(page) -> dict[str, Any] | None:
    """Find the Product Summary row and its STANDARD/SPECIAL cells.

    The AF table has a real STANDARD DDI column and a real SPECIAL REQUEST
    column.  Reading them as cells (not as one wide text line) is what keeps a
    blank SPECIAL REQUEST blank and prevents body text that overflows the
    standard column from being misread as a special request.
    """
    try:
        tables = page.find_tables()
    except Exception:
        return None
    for table in tables:
        try:
            grid = table.extract()
        except Exception:
            continue
        if not grid:
            continue
        for row_index, row in enumerate(grid):
            if not any(cell and "Product Summary" in cell for cell in row):
                continue
            standard_col = special_col = None
            header_index = None
            for other in range(max(0, row_index - 6), min(len(grid), row_index + 6)):
                for column, cell in enumerate(grid[other]):
                    upper = (cell or "").upper()
                    if "STANDARD" in upper and standard_col is None:
                        standard_col, header_index = column, other
                    if "SPECIAL" in upper and special_col is None:
                        special_col = column
            if standard_col is None or special_col is None:
                continue
            cells = table.rows[row_index].cells if row_index < len(table.rows) else []
            standard_bbox = cells[standard_col] if standard_col < len(cells) else None
            special_bbox = cells[special_col] if special_col < len(cells) else None
            standard_text = row[standard_col] if standard_col < len(row) else None
            special_text = ""
            special_value_col = special_col
            # Merged table cells often leave the header column empty and put
            # the value in the next cell.  Pick the first non-empty cell to the
            # right of the standard column; a blank column stays blank.
            for column in range(standard_col + 1, len(row)):
                cell = row[column]
                if cell and cell.strip() and column != special_col:
                    special_text, special_value_col = cell, column
                    break
                if cell and cell.strip() and column == special_col:
                    special_text, special_value_col = cell, column
                    break
            special_bbox = (cells[special_value_col]
                            if special_value_col < len(cells) else None)
            if not (standard_text or "").strip():
                # Merged cells can shift the value; use the widest bullet cell.
                candidates = [
                    (column, cell) for column, cell in enumerate(row)
                    if cell and "\n" in cell and cell.strip().startswith("-")
                ]
                if candidates:
                    standard_col, standard_text = candidates[0]
                    standard_bbox = cells[standard_col] if standard_col < len(cells) else None
            if not (standard_text or "").strip():
                continue
            header_cells = (table.rows[header_index].cells
                            if header_index is not None and header_index < len(table.rows)
                            else [])
            header_bbox = None
            header_parts = [cell for cell in header_cells if cell]
            if header_parts:
                header_bbox = "%.1f,%.1f,%.1f,%.1f" % (
                    min(float(part[0]) for part in header_parts),
                    min(float(part[1]) for part in header_parts),
                    max(float(part[2]) for part in header_parts),
                    max(float(part[3]) for part in header_parts),
                )
            return {
                "standard": standard_text or "",
                "special": special_text or "",
                "standard_bbox": standard_bbox,
                "special_bbox": special_bbox,
                "header_bbox": header_bbox,
                "table_bbox": getattr(table, "bbox", None),
            }
    return None


def extract_af_profile(path: str, *, max_pages: int = MAX_AF_PAGES) -> dict[str, Any]:
    """Read the AF Product Summary with page/section/bbox evidence.

    Returns a dict; ``status`` is ``parsed`` when at least one product-summary
    field was read, ``partial`` when only notes/exclusions were read, and
    ``unreadable`` when the AF has no usable text layer.  The function never
    invents values and never converts a drawing opening into a leaf size.
    """
    source = os.path.abspath(os.fspath(path))
    file_name = os.path.basename(source)
    profile: dict[str, Any] = {
        "file": file_name,
        "path": source,
        "pages": 0,
        "method": "pdf_text",
        "status": "unreadable",
        "section": None,
        "columns": {},
        "fields": {},
        "globals": {field: None for field in SUMMARY_FIELDS},
        "special_request": {"present": False, "items": [], "evidence": None},
        "target_quantity": None,
        "code_rules": {},
        "exclusions": {"codes": [], "components": [], "reason": None,
                       "evidence": None},
        "notes": [],
        "warnings": [],
    }
    if not os.path.isfile(source):
        profile["warnings"].append("Berkas AF tidak ditemukan: %s" % source)
        return profile
    if os.path.getsize(source) == 0 or os.path.getsize(source) > MAX_FILE_BYTES:
        profile["warnings"].append("Ukuran berkas AF tidak valid.")
        return profile
    if os.path.splitext(source)[1].lower() != ".pdf":
        profile["warnings"].append("AF harus berupa PDF; berkas ini bukan PDF.")
        return profile

    field_evidence: dict[str, list[dict]] = {field: [] for field in SUMMARY_FIELDS}
    bullets_by_section: list[dict[str, Any]] = []
    try:
        pages = list(_af_pages(source, max_pages))
    except Exception as exc:  # pdfplumber/PDF failure is an honest unreadable
        profile["warnings"].append("AF tidak dapat dibaca: %s: %s"
                                   % (exc.__class__.__name__, exc))
        return profile

    profile["pages"] = len(pages)
    for page_no, page, words, lines, _width, _height in pages:
        if not words:
            continue
        table = _table_summary(page)
        if table:
            standard_lines = table["standard"].splitlines()
            standard_boxes = _cell_line_boxes(words, table["standard_bbox"])
            for index, raw in enumerate(standard_lines):
                text = _clean(raw)
                if not text or _is_header_fragment(text):
                    continue
                bbox = (standard_boxes[index][1]
                        if index < len(standard_boxes) else None)
                bullets_by_section.append({
                    "text": text,
                    "page": page_no,
                    "bbox": bbox or _bbox_string(table["standard_bbox"]),
                    "column": "standard",
                    "special": False,
                })
            special_lines = table["special"].splitlines()
            special_boxes = _cell_line_boxes(words, table["special_bbox"])
            for index, raw in enumerate(special_lines):
                text = _clean(raw)
                if not text or _is_header_fragment(text):
                    continue
                bbox = (special_boxes[index][1]
                        if index < len(special_boxes) else None)
                bbox = bbox or _bbox_string(table["special_bbox"])
                profile["special_request"]["items"].append({
                    "text": text, "page": page_no, "bbox": bbox,
                })
                profile["special_request"]["evidence"] = _evidence(
                    page_no, "Product Summary / SPECIAL REQUEST", text,
                    bbox, "special",
                )
                # Special-request text can still carry explicit code rules or
                # exclusions (legacy projects); parse it for those, never for
                # global defaults.
                bullets_by_section.append({
                    "text": text, "page": page_no, "bbox": bbox,
                    "column": "special", "special": True,
                })
            profile["section"] = {
                "label": "Product Summary",
                "page": page_no,
                "bbox": _bbox_string(table["table_bbox"]),
            }
            profile["columns"] = {
                "standard": {"bbox": _bbox_string(table["standard_bbox"]),
                             "source": "table_cell"},
                "special": {"bbox": _bbox_string(table["special_bbox"]),
                            "source": "table_cell"},
            }
            continue

        header = _find_header(words)
        if header is None:
            continue
        header_top, special_x, header_bbox = header
        top, bottom, section_bbox = _section_bounds(lines, header_top)
        profile["section"] = {
            "label": "Product Summary",
            "page": page_no,
            "bbox": section_bbox,
        }
        profile["columns"] = {
            "standard": {"x_max": special_x - 4, "bbox": header_bbox},
            "special": {"x_min": special_x - 2, "bbox": header_bbox},
        }
        for line in lines:
            line_top = float(line.get("top") or 0)
            if not (top + 2 < line_top < bottom - 0.5):
                continue
            if _SECTION_END_RE.search(str(line.get("text") or "")):
                continue
            line_words = [
                word for word in words
                if abs(float(word["top"]) - line_top) <= 3
                and float(word["x0"]) >= 95
            ]
            standard = [word for word in line_words if float(word["x0"]) < special_x - 4]
            special = [word for word in line_words if float(word["x0"]) >= special_x - 2]
            if standard:
                text = " ".join(word["text"] for word in standard)
                for bullet in _split_bullets(text):
                    if _is_header_fragment(bullet):
                        continue
                    bullets_by_section.append({
                        "text": bullet,
                        "page": page_no,
                        "bbox": _bbox(standard),
                        "column": "standard",
                        "special": False,
                    })
            if special:
                # Words in the SPECIAL REQUEST column are preserved as AF
                # special-request text, not as standard defaults.  A blank
                # column produces no items and stays honestly blank.
                text = _clean(" ".join(word["text"] for word in special)) or ""
                if text and not _is_header_fragment(text):
                    profile["special_request"]["items"].append({
                        "text": text,
                        "page": page_no,
                        "bbox": _bbox(special),
                    })
                    profile["special_request"]["evidence"] = _evidence(
                        page_no, "Product Summary / SPECIAL REQUEST", text,
                        _bbox(special), "special",
                    )

    profile["special_request"]["present"] = bool(profile["special_request"]["items"])

    section_label = "Product Summary / STANDARD DDI"
    for bullet in bullets_by_section:
        parsed = _parse_bullet(
            bullet["text"], bullet["page"], section_label,
            bullet["bbox"], bullet["column"],
        )
        evidence = _evidence(
            bullet["page"], section_label, bullet["text"],
            bullet["bbox"], bullet["column"],
        )
        for name, value in parsed["fields"].items():
            if bullet.get("special"):
                # SPECIAL REQUEST never becomes a global default.
                break
            if name == "frame_included":
                continue
            if name == "frame_material":
                continue
            if name == "substrate_options":
                profile["globals"]["substrate"] = None
                profile["warnings"].append(
                    "AF menyebut beberapa substrat (%s). Ini pilihan, bukan "
                    "default tunggal; substrat per tipe pintu harus dipilih "
                    "eksplisit." % ", ".join(value)
                )
                continue
            _set_field(profile["fields"], name, value, evidence)
        if parsed.get("code_rules"):
            rule = parsed["code_rules"]
            for code in rule["codes"]:
                existing = profile["code_rules"].setdefault(code, {})
                existing.update(rule["fields"])
                existing["raw"] = rule["raw"]
                existing["evidence"] = rule["evidence"]
        excluded = parsed.get("exclusions") or {}
        if excluded:
            for code in excluded.get("codes") or []:
                if code not in profile["exclusions"]["codes"]:
                    profile["exclusions"]["codes"].append(code)
            for component in excluded.get("components") or []:
                if component not in profile["exclusions"]["components"]:
                    profile["exclusions"]["components"].append(component)
            profile["exclusions"]["reason"] = excluded.get("raw")
            profile["exclusions"]["evidence"] = excluded.get("evidence")
        profile["notes"].extend(parsed.get("notes") or [])

    # Collapse field evidence into one value only when it is unambiguous.
    for field, record in profile["fields"].items():
        values = record.get("values") or []
        unique = []
        for value in values:
            if value not in unique:
                unique.append(value)
        record["value"] = unique[0] if len(unique) == 1 else None
        if len(unique) > 1:
            record["ambiguous"] = True
            profile["warnings"].append(
                "AF menyebut beberapa nilai %s (%s); nilai tidak diterapkan "
                "otomatis." % (field, ", ".join(map(str, unique)))
            )
        if len(unique) == 1:
            profile["globals"][field] = unique[0]

    # The special-request column being blank is a fact worth stating, not an
    # exception to apply.
    if not profile["special_request"]["present"] and profile["section"]:
        profile["warnings"].append(
            "SPECIAL REQUEST pada AF kosong; tidak ada pengecualian khusus "
            "yang dapat diterapkan."
        )

    # Explicit legacy gap: core is stated but panel substrate is not.
    if profile["globals"].get("core") and not profile["globals"].get("substrate"):
        profile["warnings"].append(
            "AF menyebut core %s tetapi tidak menyebut substrat panel "
            "(MDF/HMR/Plywood); substrat dibiarkan kosong, bukan ditebak."
            % profile["globals"]["core"]
        )
    if profile["globals"].get("scope") and not profile["globals"].get("finishing"):
        profile["warnings"].append(
            "AF tidak menyebut finishing; field finishing dibiarkan kosong."
        )

    # Target quantity is metadata; it is never copied into item quantities.
    for page_no, _page, words, pages_lines, _width, _height in pages:
        label = None
        for index, word in enumerate(words):
            if word["text"].strip().lower() != "target":
                continue
            if index + 1 >= len(words) \
                    or words[index + 1]["text"].strip().lower() != "quantity":
                continue
            label = word
            break
        if label is None:
            continue
        # ``extract_words`` is not in reading order: the value may sit far away
        # in the word list.  Look for a number next to a unit token that is
        # vertically near the label instead of trusting list adjacency.
        label_top = float(label["top"])
        best = None
        for index, word in enumerate(words):
            if index + 1 >= len(words):
                continue
            number = re.fullmatch(r"\d{1,5}", word["text"].strip())
            if not number:
                continue
            unit = re.fullmatch(r"(SET|PCS|UNIT|DAUN|LEAF)(\(S\))?\.?",
                                words[index + 1]["text"].strip(), re.I)
            if not unit:
                continue
            distance = abs(float(word["top"]) - label_top)
            if distance > 40:
                continue
            if best is None or distance < best[0]:
                best = (distance, word, words[index + 1])
        if best is None:
            continue
        _distance, number, unit_word = best
        unit = re.sub(r"\(S\)", "", unit_word["text"].strip().upper())
        unit = re.sub(r"[^A-Z]", "", unit)
        profile["target_quantity"] = {
            "value": float(number["text"]),
            "unit": unit,
            "raw": _clean("%s %s %s" % (label["text"], number["text"],
                                        unit_word["text"]), 120),
            "page": page_no,
            "bbox": "%.1f,%.1f,%.1f,%.1f" % (
                float(label["x0"]), float(label["top"]),
                float(unit_word["x1"]), float(unit_word["bottom"]),
            ),
            "note": "Target Quantity AF hanya metadata; kuantitas item tetap dari gambar.",
        }
        break

    has_fields = any(profile["globals"].get(field) for field in SUMMARY_FIELDS)
    has_metadata = bool(profile["code_rules"] or profile["exclusions"]["codes"]
                        or profile["notes"])
    profile["status"] = "parsed" if has_fields else ("partial" if has_metadata else "unreadable")
    profile["evidence"] = _evidence(
        profile["section"]["page"] if profile["section"] else 1,
        "Product Summary",
        " | ".join(bullet["text"] for bullet in bullets_by_section),
        profile["section"]["bbox"] if profile["section"] else None,
    )
    return profile


def _rule_for(profile: dict[str, Any], code: str) -> dict[str, Any] | None:
    rules = profile.get("code_rules") or {}
    if code in rules:
        return rules[code]
    canonical = canonical_code(code)
    for key, rule in rules.items():
        if canonical_code(key) == canonical:
            return rule
    return None


def _is_excluded(profile: dict[str, Any], code: str) -> tuple[bool, str | None]:
    exclusions = profile.get("exclusions") or {}
    codes = {canonical_code(item) for item in exclusions.get("codes") or []}
    if canonical_code(code) in codes:
        components = ", ".join(exclusions.get("components") or [])
        reason = exclusions.get("reason") or "tipe ini di luar lingkup AF"
        if components:
            reason = "%s (komponen dikecualikan: %s)" % (reason, components)
        return True, reason
    return False, None


def _merge_value(candidate: dict[str, Any], field: str, value: Any,
                 evidence: dict[str, Any], report: dict[str, Any]) -> bool:
    if value is None:
        return False
    current = candidate.get(field)
    if current in (None, "", []):
        candidate[field] = value
        fields = candidate.setdefault("evidence", {}).setdefault("fields", {})
        fields[field] = "%s (AF hlm.%s)" % (
            evidence.get("excerpt") or value, evidence.get("page") or "?"
        )
        return True
    if str(current).strip().casefold() != str(value).strip().casefold():
        report["conflicts"].append({
            "code": candidate.get("code"),
            "field": field,
            "drawing_value": current,
            "af_value": value,
            "message": "Nilai %s pada gambar (%s) berbeda dengan AF (%s); nilai gambar dipertahankan."
                       % (field, current, value),
            "af_evidence": evidence,
        })
    return False


def apply_af_defaults(candidates: list[dict], profile: dict[str, Any], *,
                      af_file: str | None = None,
                      drawing_evidence: dict[str, dict] | None = None) -> tuple[list[dict], dict]:
    """Merge AF Product Summary values into drawing candidates.

    Returns ``(new_candidates, report)``.  Only empty candidate fields are
    filled.  Dimensions, quantities and leaf widths are never changed.
    """
    import copy

    merged = copy.deepcopy(candidates)
    report: dict[str, Any] = {
        "af_file": af_file or profile.get("file"),
        "status": profile.get("status"),
        "applied": 0,
        "excluded": [],
        "conflicts": [],
        "missing": [],
        "items": [],
        "warnings": list(profile.get("warnings") or []),
    }
    globals_ = profile.get("globals") or {}
    has_code_rules = bool(profile.get("code_rules"))
    section = profile.get("section") or {}
    section_label = "Product Summary / STANDARD DDI"
    af_evidence = profile.get("evidence") or {}

    def field_evidence(field: str) -> dict[str, Any]:
        record = (profile.get("fields") or {}).get(field) or {}
        entries = record.get("evidence") or []
        return entries[0] if entries else af_evidence

    for candidate in merged:
        if not isinstance(candidate, dict):
            continue
        code = candidate.get("code")
        item_report = {
            "code": code,
            "applied": [],
            "conflicts": [],
            "excluded": False,
            "exclusion_reason": None,
        }
        excluded, reason = _is_excluded(profile, code or "")
        rule = _rule_for(profile, code or "")
        values: dict[str, Any] = {}
        # Global values are only safe when unambiguous (profile.globals does
        # that).  With code rules present, core/substrate/finishing defaults
        # are applied per code; a global single value still applies.
        for field in SUMMARY_FIELDS:
            value = globals_.get(field)
            if value is not None:
                values[field] = value
        if rule:
            for field, value in rule.items():
                if field in SUMMARY_FIELDS:
                    values[field] = value

        if excluded:
            item_report["excluded"] = True
            item_report["exclusion_reason"] = reason
            report["excluded"].append({"code": code, "reason": reason})
            candidate.setdefault("source", {})
            candidate["source"]["af_scope_status"] = "excluded"
            candidate["source"]["af_scope_reason"] = _clean(reason, 300)
            candidate["source"]["af_file"] = _clean(report["af_file"], 300)
            candidate["source"]["af_page"] = section.get("page")
            candidate["source"]["af_section"] = section_label
            candidate.setdefault("evidence", {})
            candidate["evidence"]["af_scope_status"] = "excluded"
            candidate["evidence"]["af_scope_reason"] = _clean(reason, 300)

        for field in SUMMARY_FIELDS:
            value = values.get(field)
            if value is None or field == "series":
                continue
            evidence = (rule or {}).get("evidence") if rule and field in (rule or {}) else None
            evidence = evidence or field_evidence(field)
            if _merge_value(candidate, field, value, evidence, report):
                item_report["applied"].append(field)
        # Series has no item column; keep it in provenance and append it to
        # the description so catalog family matching can see the real series.
        series = values.get("series")
        if series:
            description = candidate.get("description")
            if description and series.casefold() not in str(description).casefold():
                candidate["description"] = "%s · %s" % (description, series)
                item_report["applied"].append("description")
            candidate.setdefault("source", {})["af_series"] = _clean(series, 120)

        # Provenance is scalar-only on purpose: the current DB/API boundary
        # keeps flat source/evidence extras, not nested objects.
        if item_report["applied"] or excluded:
            source = candidate.setdefault("source", {})
            source["af_file"] = _clean(report["af_file"], 300)
            source["af_page"] = section.get("page")
            source["af_section"] = section_label
            source["af_excerpt"] = _clean(af_evidence.get("excerpt"), 500)
            source["af_fields"] = ",".join(item_report["applied"]) or "scope"
            if rule:
                source["af_rule"] = _clean(rule.get("raw"), 300)
            evidence = candidate.setdefault("evidence", {})
            evidence.setdefault("fields", {})
            evidence["af_file"] = _clean(report["af_file"], 300)
            evidence["af_page"] = section.get("page")
            evidence["af_section"] = section_label
            evidence["af_excerpt"] = _clean(af_evidence.get("excerpt"), 500)

        # Preserve source dimensions separately from production dimensions.
        if candidate.get("width_mm") is not None or candidate.get("height_mm") is not None:
            dimensions = candidate.setdefault("source_dimensions", {})
            for key in ("quantity", "width_mm", "height_mm", "thickness_mm"):
                if candidate.get(key) is not None and dimensions.get(key) is None:
                    dimensions[key] = candidate.get(key)
            drawing = (drawing_evidence or {}).get(canonical_code(code)) or {}
            source = dimensions.setdefault("source", {})
            base_source = candidate.get("source") or {}
            source.setdefault("file", base_source.get("file"))
            source.setdefault("page", base_source.get("page") or drawing.get("page"))
            source.setdefault("kind", "drawing")
            if drawing.get("bbox"):
                source["bbox"] = drawing["bbox"]
                candidate.setdefault("evidence", {})["bbox"] = drawing["bbox"]

        if not item_report["applied"] and not excluded:
            report["missing"].append({
                "code": code,
                "reason": "AF tidak memiliki nilai yang dapat diterapkan untuk tipe ini.",
            })
        report["items"].append(item_report)
        if item_report["applied"]:
            report["applied"] += 1

    # Keep a compact conflict list on each item too.
    conflicts_by_code: dict[str, list] = {}
    for conflict in report["conflicts"]:
        conflicts_by_code.setdefault(canonical_code(conflict["code"]), []).append(conflict)
    for item_report in report["items"]:
        item_report["conflicts"] = conflicts_by_code.get(
            canonical_code(item_report["code"]), []
        )
    if has_code_rules:
        report["warnings"].append(
            "AF memiliki aturan per kode; tipe tanpa aturan eksplisit tidak "
            "menerima core/substrat/finishing dari kode lain."
        )
    return merged, report


def attach_drawing_evidence(candidates: list[dict], drawing_path: str) -> tuple[list[dict], dict]:
    """Add real page/bbox evidence and source dimensions from the drawing PDF.

    The match is deliberately strict: the candidate code and both dimension
    numbers must appear in the same visual block.  Door tables often place two
    types on one PDF text line, so blocks are split at ``Tipe Pintu`` /
    ``Door Type`` markers instead of using the whole line bbox.  No OCR and no
    geometry interpretation is performed here.
    """
    import copy

    enriched = copy.deepcopy(candidates)
    report = {"file": os.path.basename(str(drawing_path)), "matched": 0,
              "unmatched": [], "pages": 0}
    try:
        pages = list(_af_pages(str(drawing_path), 50))
    except Exception as exc:
        report["error"] = "%s: %s" % (exc.__class__.__name__, exc)
        return enriched, report
    report["pages"] = len(pages)

    def blocks(row: list[dict]) -> list[list[dict]]:
        starts = []
        for index, word in enumerate(row):
            text = word["text"].strip().casefold()
            if text in ("tipe", "type"):
                starts.append(index)
            elif text == "door" and index + 1 < len(row) \
                    and row[index + 1]["text"].strip().casefold() == "type":
                starts.append(index)
        if not starts:
            return [row]
        if starts[0] > 0:
            starts = [0] + starts
        result = []
        for position, start in enumerate(starts):
            end = starts[position + 1] if position + 1 < len(starts) else len(row)
            result.append(row[start:end])
        return result

    for page_no, _page, words, pages_lines, _width, _height in pages:
        rows: list[list[dict]] = []
        for word in sorted(words, key=lambda item: (round(float(item["top"]), 1),
                                                     float(item["x0"]))):
            top = float(word["top"])
            for row in rows:
                if abs(float(row[0]["top"]) - top) <= 2.2:
                    row.append(word)
                    break
            else:
                rows.append([word])
        for row in rows:
            row.sort(key=lambda item: float(item["x0"]))
        for candidate in enriched:
            if not isinstance(candidate, dict) or candidate.get("_geometry_done"):
                continue
            code = canonical_code(candidate.get("code"))
            if not code:
                continue
            width = candidate.get("width_mm")
            height = candidate.get("height_mm")
            for row in rows:
                for block in blocks(row):
                    text = " ".join(word["text"] for word in block)
                    if code not in canonical_code(text):
                        continue
                    if width is not None and str(int(width)) not in text:
                        continue
                    if height is not None and str(int(height)) not in text:
                        continue
                    bbox = _bbox(block)
                    if bbox is None:
                        continue
                    evidence = candidate.setdefault("evidence", {})
                    evidence["page"] = page_no
                    evidence["bbox"] = bbox
                    evidence["excerpt"] = _clean(text, 500)
                    dimensions = candidate.setdefault("source_dimensions", {})
                    for key in ("quantity", "width_mm", "height_mm", "thickness_mm"):
                        if candidate.get(key) is not None and dimensions.get(key) is None:
                            dimensions[key] = candidate.get(key)
                    source = dimensions.setdefault("source", {})
                    source.setdefault("file", report["file"])
                    source["page"] = page_no
                    source["kind"] = "drawing"
                    source["bbox"] = bbox
                    candidate["_geometry_done"] = True
                    report["matched"] += 1
                    break
                if candidate.get("_geometry_done"):
                    break
    for candidate in enriched:
        candidate.pop("_geometry_done", None)
        if not (candidate.get("source_dimensions") or {}).get("source", {}).get("bbox"):
            report["unmatched"].append(candidate.get("code"))
    return enriched, report


# ---------------------------------------------------------------------------
# Server contract adapters
#
# ``server.py`` probes an optional AF module for ``extract_af_scope`` and then
# uses ``inspect_af_document`` for the structured PDF read.  These adapters keep
# the richer native profile above and emit the exact scope keys the server and
# the existing review/issue code already understand (drawing_schedule schema).
# No server or extraction module needs to change.
# ---------------------------------------------------------------------------

def _server_core(value: Any) -> Any:
    """Keep the historical Data Pintu spelling for the plain Honeycomb core."""
    if isinstance(value, str) and value.strip().casefold() == "honeycomb core":
        return "Honeycomb"
    return value


def _server_special_request(profile: dict[str, Any]) -> str:
    block = profile.get("special_request") or {}
    items = [str(item.get("text")) for item in block.get("items") or []
             if isinstance(item, dict) and item.get("text")]
    return "; ".join(items) if items else "blank"


def _height_overrides(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse explicit AF notes such as 'P2 ... tinggi 3000 ... menjadi 2950'."""
    overrides: list[dict[str, Any]] = []
    seen: set[str] = set()
    blocks = [profile.get("special_request") or {}] + [
        {"items": [{"text": note, "page": None, "bbox": None}]}
        for note in profile.get("notes") or []
    ]
    for block in blocks:
        for item in block.get("items") or []:
            text = str(item.get("text") or "")
            match = re.search(
                r"\bP\s*\.?\s*(\d{1,2})\b[^.\n]{0,80}?"
                r"(?:tinggi|height)\s*[:=]?\s*(\d{3,4})\b[^.\n]{0,60}?"
                r"(?:menjadi|to)\s*(\d{3,4})\b",
                text, re.I,
            )
            if not match:
                continue
            code = "P" + match.group(1)
            if code in seen:
                continue
            seen.add(code)
            overrides.append({
                "code": code,
                "source_height_mm": int(match.group(2)),
                "height_mm": int(match.group(3)),
                "page": item.get("page") or (profile.get("evidence") or {}).get("page"),
                "bbox": item.get("bbox"),
                "note": _clean(text, 500),
                "applies_to": "review_only",
                "note_text": "Override tinggi dari AF hanya metadata review; "
                             "height_mm item tidak diubah.",
            })
    return overrides


def _scope_coverage(profile: dict[str, Any]) -> str:
    exclusions = profile.get("exclusions") or {}
    if exclusions.get("codes") or exclusions.get("components"):
        return "exclusions_present"
    if profile.get("code_rules"):
        return "code_groups"
    if profile.get("globals", {}).get("scope") or profile.get("globals", {}).get("core"):
        return "all_doors_default"
    return "unknown"


def _field_evidence(profile: dict[str, Any]) -> dict[str, Any]:
    output = {}
    for field, block in (profile.get("fields") or {}).items():
        evidence = (block or {}).get("evidence") or []
        if evidence:
            output[field] = evidence[0]
    return output


def af_scope_from_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Map the native profile onto the server's AF scope contract."""
    globals_ = dict(profile.get("globals") or {})
    globals_["core"] = _server_core(globals_.get("core"))
    target = profile.get("target_quantity") or {}
    quantity = target.get("value")
    if isinstance(quantity, float) and quantity.is_integer():
        quantity = int(quantity)
    section = profile.get("section") or {}
    evidence = profile.get("evidence") or {}
    exclusions = profile.get("exclusions") or {}
    page = section.get("page") or evidence.get("page")
    section_label = section.get("label") or evidence.get("section") or "Product Summary"
    field_evidence = _field_evidence(profile)
    return {
        "available": bool(profile.get("fields")),
        "source_file": profile.get("file"),
        "frame": globals_.get("scope"),
        "frame_mode": "af_product_summary",
        "core": globals_.get("core"),
        "core_label": (profile.get("globals") or {}).get("core"),
        "substrate": globals_.get("substrate"),
        "series": globals_.get("series"),
        "finishing": globals_.get("finishing"),
        "quantity": quantity,
        "quantity_unit": target.get("unit"),
        "quantity_basis": "af_application_field" if quantity is not None else None,
        "target_quantity": target or None,
        "excluded_codes": [canonical_code(code) for code in exclusions.get("codes") or []],
        "excluded_features": list(exclusions.get("components") or []),
        "exclusion_reason": exclusions.get("reason"),
        "code_rules": profile.get("code_rules") or {},
        "height_overrides": _height_overrides(profile),
        "special_request": _server_special_request(profile),
        "special_request_items": list((profile.get("special_request") or {}).get("items") or []),
        "coverage": _scope_coverage(profile),
        "mapping": "unknown_until_review",
        "clauses": [note for note in profile.get("notes") or []],
        "caveats": list(profile.get("warnings") or []),
        "page": page,
        "section": section_label,
        "section_bbox": section.get("bbox") or evidence.get("bbox"),
        "columns": profile.get("columns") or {},
        "field_evidence": field_evidence,
        "evidence": {
            "page": page,
            "section": section_label,
            "excerpt": evidence.get("excerpt"),
            "bbox": section.get("bbox") or evidence.get("bbox"),
        } if page else None,
        "status": profile.get("status"),
        "pages": profile.get("pages"),
        "method": profile.get("method"),
        "globals": globals_,
        "warnings": list(profile.get("warnings") or []),
    }


def inspect_af_document(path: str, *, max_pages: int = MAX_AF_PAGES) -> dict[str, Any]:
    """Structured PDF read used by the server's AF capture path."""
    profile = extract_af_profile(path, max_pages=max_pages)
    scope = af_scope_from_profile(profile)
    if not scope.get("available"):
        return {"available": False, "scope": {}, "pages": profile.get("pages"),
                "method": profile.get("method"), "text_chars": profile.get("text_chars")}
    scope["source_path"] = str(path)
    return {
        "available": bool(scope.get("available")),
        "scope": scope,
        "pages": profile.get("pages"),
        "method": profile.get("method"),
        "text_chars": profile.get("text_chars"),
    }


def extract_af_scope(text: str, source_name: str | None = None,
                     *, path: str | None = None) -> dict[str, Any]:
    """Text fallback contract.

    The table geometry is only available from the PDF, so the text route stays
    deliberately empty: the server calls ``inspect_af_document`` first and this
    function must not overwrite a richer structured read with guesses.
    """
    return {}


def _defaults_for_code(scope: dict[str, Any], code: str) -> dict[str, Any]:
    canonical = canonical_code(code)
    excluded_codes = {canonical_code(item) for item in scope.get("excluded_codes") or []}
    if canonical in excluded_codes:
        reason = scope.get("exclusion_reason") or "tipe ini di luar lingkup AF"
        features = ", ".join(scope.get("excluded_features") or [])
        if features:
            reason = "%s (komponen dikecualikan: %s)" % (reason, features)
        return {"applicability": "excluded", "defaults": {}, "evidence": reason}

    rule = None
    for key, candidate in (scope.get("code_rules") or {}).items():
        if canonical_code(key) == canonical:
            rule = candidate
            break
    globals_ = scope.get("globals") if isinstance(scope.get("globals"), dict) else {}
    has_code_rules = bool(scope.get("code_rules"))

    # A window is not a door leaf: the AF's "Daun Pintu Only" scope cannot
    # supply its core/finish.  Name it explicitly instead of marking it
    # applicable with door defaults.
    if has_code_rules and re.match(r"^W\d", canonical):
        return {
            "applicability": "not_applicable",
            "defaults": {},
            "evidence": ("Kode %s adalah tipe jendela; AF hanya mengatur daun "
                         "pintu, jadi core/substrat pintu tidak dipakai." % canonical),
        }

    # When the AF's *only* global material statement is a combined summary
    # ("FullCore & Honeycomb"), it is two constructions, not one priceable
    # default.  An unnamed code must stay unmapped instead of inheriting it.
    global_core = _server_core(scope.get("core") or globals_.get("core"))
    combined_global = bool(global_core) and "&" in str(global_core)
    if rule is None and combined_global:
        return {
            "applicability": "unknown",
            "defaults": {},
            "evidence": ("Kode %s tidak disebut dalam klausa grup material AF; "
                         "core dan substrat tidak diisi, bukan ditebak dari "
                         "ringkasan global." % canonical),
        }

    defaults: dict[str, Any] = {}
    # Series is a source fact separate from finishing (e.g. an AF can state
    # series "Daiken Premiere" while finishing is "Daiken Sheet").  It belongs
    # in the per-code defaults so the catalog matcher can use it, and a
    # code-specific rule must win over the global series.
    for field in ("series", "core", "substrate", "finishing", "scope"):
        value = (rule or {}).get(field)
        if not value:
            value = scope.get(field)
        if not value and field == "series":
            value = globals_.get("series")
        if field == "scope" and not value:
            value = scope.get("frame")
        if field == "core":
            value = _server_core(value)
        if value:
            defaults[field] = value
    if not defaults:
        return {"applicability": "unknown", "defaults": {}, "evidence": None}
    field_evidence = scope.get("field_evidence") or {}
    core_evidence = ((rule or {}).get("evidence") or field_evidence.get("core")
                     or field_evidence.get("series")
                     or scope.get("evidence") or {})
    excerpt = core_evidence.get("excerpt") or ", ".join(
        "%s=%s" % (key, value) for key, value in defaults.items())
    page = core_evidence.get("page") or scope.get("page")
    section = core_evidence.get("section") or scope.get("section")
    evidence = excerpt
    if page:
        evidence = "%s (AF hlm.%s%s)" % (
            excerpt, page, " · %s" % section if section else "")
    return {"applicability": "applicable", "defaults": defaults,
            "evidence": evidence, "rule": (rule or {}).get("raw")}


def af_defaults_for_code(scope: dict[str, Any], code: str) -> dict[str, Any]:
    """Server contract: per-code applicability + defaults, no invented data."""
    return _defaults_for_code(scope or {}, code)
