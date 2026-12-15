"""Render the VERA QT workbook in the supplied Daiken QT template layout.

The five reference workbooks in
``analysis_sources/Data Project/Data Project/output (QT)`` share one structure:

* ``QT`` — commercial cover: date, QT number, project, customer, spec bullets,
  a table with one row per door design (No / Door Type / Design / Door
  Description / DOOR SIZE / PRICE groups / SET PRICE / TOTAL Q'ty / TOTAL
  PRICE), terms and conditions, closing line and the signer block.  Every
  table value is an ``INDEX`` formula into ``BREAK DOWN`` so a quoted line can
  never drift from its breakdown.
* ``BREAK DOWN`` — one column per design (G, H, I, ...).  Fixed component
  blocks (DOOR 1, DOOR 2) with a component row per price element, then WAKU,
  MIKIRI, COVER (and KUSEN when a frame is quoted) sections, then SUB TOTAL,
  the quantity roll-up (SUB TOTAL × QUANTITY, applied once) and the grand
  TOTAL.
* ``Sheet1`` — the dimension worksheet feeding DESIGN / DIMENSION / QUANTITY
  through ``INDEX`` formulas.

The renderer rebuilds that layout from the project being exported.  It never
copies a source workbook, so no historical price, project code, customer or
formula from another quotation can leak into a new result.  Unknown prices stay
blank (never ``0``) and the historic QT files are a layout reference only.

Every formula the renderer writes also has its calculated value recorded;
:func:`inject_cached_values` stores those values next to the formulas so the
workbook reads correctly in viewers that do not recalculate while remaining a
real formula workbook in Excel/LibreOffice.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

SHEET_QT = "QT"
SHEET_BREAKDOWN = "BREAK DOWN"
SHEET_LAYOUT = "Sheet1"

# App-owned copy of the supplied DAIKEN / Dharma Indonesia letterhead artwork.
# The image is binary-copied unchanged from the supplied attachment, and the
# exporter inserts the whole artwork (no crop, no recolour) into QT's blank
# A3:B6 header slot beside Date of Quote / Project Name.
QT_LOGO_ASSET = "qt-daiken-dharma-indonesia.jpg"
QT_LOGO_ANCHOR = "A3"
QT_LOGO_MAX_WIDTH_PX = 150
QT_LOGO_MAX_HEIGHT_PX = 76

# Door elevation pictures for the QT "Design" column, one file per project and
# door code.  Lookup is strictly project-scoped (see :func:`door_image_entry`),
# so a picture can never be attached to another project or another door code.
QT_DOOR_IMAGE_FOLDER = "qt-door-images"
QT_DOOR_IMAGE_MANIFEST = "manifest.json"
QT_DOOR_IMAGE_MAX_WIDTH_PX = 120
QT_DOOR_IMAGE_MAX_HEIGHT_PX = 130
QT_DOOR_IMAGE_ROW_HEIGHT = 100     # points; a 120 px picture fits with margin

# Export revisions.  ``2`` is the template QT cover with the per-design
# BREAK DOWN column blocks; ``3`` keeps that cover and restores the first
# draft's component-table BREAK DOWN plus the door pictures.  ``1`` is the
# legacy flat workbook rendered by :mod:`pricing` itself.
REVISION_LEGACY = "1"
REVISION_TEMPLATE = "2"
REVISION_DRAFT_BREAKDOWN = "3"
REVISIONS = (REVISION_LEGACY, REVISION_TEMPLATE, REVISION_DRAFT_BREAKDOWN)
DEFAULT_REVISION = REVISION_DRAFT_BREAKDOWN

# Number formats copied from the reference QT workbooks.
IDR_FORMAT = '_-[$Rp-3809]* #,##0_-;\\-[$Rp-3809]* #,##0_-;_-[$Rp-3809]* "-"??_-;_-@_-'
QT_PRICE_FORMAT = '_(* #,##0_);_(* \\(#,##0\\);_(* "-"_);_(@_)'
QTY_FORMAT = "#,##0.###"

#: Sections of the BREAK DOWN sheet, in template order.
SECTION_ORDER = ("door1", "door2", "cover", "waku", "mikiri", "kusen")
SECTION_TITLES = {
    "door1": "DOOR 1",
    "door2": "DOOR 2",
    "cover": "COVER",
    "waku": "WAKU",
    "mikiri": "MIKIRI",
    "kusen": "KUSEN",
}
#: Sections whose amount is quoted in its own QT price column.
QT_GROUPS = (
    ("door1", "DOOR 1"),
    ("door2", "DOOR 2"),
    ("cover", "COVER"),
    ("waku", "WAKU"),
    ("mikiri", "MIKIRI"),
    ("kusen", "KUSEN"),
)

TERMS = (
    "- Ref : SPR-DIR-000-001-01",
    "- Payment : Down Payment 20%, Balance 80% within 120 days",
    "- Validity price : sesuai masa berlaku katalog yang dipakai",
    "- Price List is excluding ACCESSORIES, loco DDI factory, exclude VAT 11%",
    "- Interior Door Production accomplished within 60 days after Shop drawing "
    "dan Sales Contract",
    "- Extra Safety Packing at the applicable pallet rate for delivery by train, flight, "
    "LCL and Consolidate Truck",
    "- Any important question re. the price should be submitted within written "
    "to avoid missunderstanding by return",
)

_UNSAFE_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def sanitize_text(value: Any) -> str:
    """Neutralise spreadsheet formula injection and illegal control chars."""
    text = str(value)
    try:  # openpyxl exposes the exact character class it refuses to write
        from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

        text = ILLEGAL_CHARACTERS_RE.sub("", text)
    except Exception:  # pragma: no cover - defensive for older openpyxl
        text = "".join(ch for ch in text if ch >= " " or ch in "\t\n\r")
    if text.startswith(_UNSAFE_PREFIXES):
        return "'" + text
    return text


def _number(value: Any) -> float | int | None:
    """Return a finite JSON-friendly number, or ``None`` for unknown values."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        number = float(value)
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if abs(number - round(number)) < 1e-9:
        return int(round(number))
    return round(number, 4)


def _money(value: Any) -> int | float | None:
    number = _number(value)
    if number is None:
        return None
    return int(round(number))


def _format_number(value: Any) -> str:
    number = _number(value)
    if number is None:
        return ""
    if float(number).is_integer():
        return f"{int(number):,}".replace(",", ".")
    return f"{number:,}".replace(",", ".")


def _clean(value: Any, limit: int = 320) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r", " ").strip()
    if not text:
        return None
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return sanitize_text(text)


def _mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _seq(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _col(index: int) -> str:
    from openpyxl.utils import get_column_letter

    return get_column_letter(index)


def _plain_number(value: Any) -> str:
    """Plain integer/trimmed decimal text, as the samples' DIMENSION cells show."""
    number = _number(value)
    if number is None:
        return ""
    if float(number).is_integer():
        return str(int(number))
    return str(number).rstrip("0").rstrip(".")


def dimension_text(item: dict) -> str:
    """``40X720X2100`` / ``40X900X900X2350`` exactly like the reference files."""
    thickness = _plain_number(item.get("thickness_mm"))
    height = _plain_number(item.get("height_mm"))
    leaves = [value for value in _seq(item.get("leaf_widths_mm")) if _number(value)]
    if leaves:
        width = "X".join(_plain_number(value) for value in leaves)
    else:
        width = _plain_number(item.get("width_mm"))
    parts = [part for part in (thickness, width, height) if part]
    return "X".join(parts)


# ---------------------------------------------------------------------------
# Component classification (component -> BREAK DOWN row)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RowDef:
    key: str
    label: str


def _panel_size(component: dict) -> str | None:
    """Return the panel envelope label (``3x7`` …) for a panel component."""
    attributes = _mapping(component.get("attributes"))
    size = str(attributes.get("size") or "").strip().lower().replace(" ", "")
    if size in {"3x7", "3x8", "4x8"}:
        return size
    haystack = " ".join(
        str(part or "")
        for part in (
            component.get("catalog_id"),
            component.get("name"),
            attributes.get("size"),
            _mapping(attributes.get("dimensions_mm")).get("width_mm"),
            _mapping(attributes.get("dimensions_mm")).get("height_mm"),
        )
    ).lower()
    match = re.search(r"(3\s*x\s*7|3\s*x\s*8|4\s*x\s*8)", haystack)
    if match:
        return match.group(1).replace(" ", "")
    width = _number(_mapping(attributes.get("dimensions_mm")).get("width_mm"))
    height = _number(_mapping(attributes.get("dimensions_mm")).get("height_mm"))
    if width and height:
        if width >= 1200:
            return "4x8"
        if height >= 2400:
            return "3x8"
        return "3x7"
    return None


def _haystack(component: dict) -> str:
    attributes = _mapping(component.get("attributes"))
    return " ".join(
        str(part or "")
        for part in (
            component.get("catalog_id"),
            component.get("name"),
            component.get("role"),
            component.get("note"),
            attributes.get("category"),
            attributes.get("description"),
        )
    ).casefold()


def classify_component(component: Any) -> tuple[str, str | None]:
    """Return ``(section, row_key)`` for one component.

    ``section`` is one of :data:`SECTION_ORDER`; ``row_key`` is a canonical
    component row, or ``None`` when the component has no template row (the
    renderer then appends a dynamic row so nothing is dropped).
    """
    if not isinstance(component, dict):
        return "door1", None
    role = str(component.get("role") or "").strip().casefold()
    text = _haystack(component)
    leaf = str(
        component.get("leaf") or component.get("breakdown_block") or ""
    ).strip().casefold()

    if role == "cover":
        return "cover", "cover"
    if role == "waku":
        return "waku", "waku"
    if role == "mikiri":
        return "mikiri", "mikiri"
    if role == "frame":
        return "kusen", "kusen"

    section = "door2" if leaf in {"2", "door2", "leaf2", "daun-2"} else "door1"

    if role == "panel":
        size = _panel_size(component)
        return (section, f"panel_{size}") if size else (section, None)
    if role == "core":
        if "honeycomb" in text or "sarang" in text:
            return section, "core_honeycomb"
        if "wooden" in text:
            return section, "core_wood"
        if "composite" in text or "mix" in text:
            return section, "core_composite"
        return section, None
    if role == "grooving" or "groov" in text or "alur" in text:
        return section, "grooving"
    if role in {"finish", "finishing"}:
        if "type 2" in text:
            return section, "hpl_lam2"
        return section, "hpl"
    if role == "edging" or "edging" in text:
        return section, "edging"
    if "clear glass" in text or "glass" in text:
        return section, "glass"
    if "louver" in text:
        return section, "louver"
    if "kickplate" in text or "plintu" in text:
        return section, "kickplate"
    if "firedoor" in text or "fire door" in text:
        return section, "firedoor"
    if "meshiawase" in text:
        return section, "meshiawase"
    if "t-list" in text or "tlist" in text or "t list" in text:
        return section, "tlist"
    if "wooden core" in text:
        return section, "core_wood"
    if "honeycomb" in text:
        return section, "core_honeycomb"
    if "concealed door closer" in text or "door closer" in text:
        return section, "predrill_closer"
    if "flushbolt" in text or "flush bolt" in text:
        return section, "predrill_flushbolt"
    if "smartlock" in text or "smart lock" in text:
        return section, "predrill_smartlock"
    if "bottom grooving" in text or "bottom groove" in text:
        return section, "predrill_bottom"
    if "door viewer" in text or "viewer" in text:
        return section, "viewer"
    if "glue" in text or "lem" in text:
        return section, "glue"
    if "two tone" in text or "two direction" in text or "dua arah" in text:
        return section, "two_tone"
    if "plywood" in text and "panel" not in text:
        return section, "plywood"
    if re.search(r"mdf\s*\+?\s*4", text):
        return section, "mdf4"
    if re.search(r"mdf\s*\+?\s*6", text):
        return section, "mdf6"
    return section, None


def door_rows(labels: dict) -> list[RowDef]:
    """Canonical DOOR component rows, labels filled from the project data."""
    substrate = labels.get("substrate") or "Plywood"
    thickness = _format_number(labels.get("thickness_mm")) or "2,5"
    unit = f"{substrate} t {thickness}mm"
    glass = _format_number(labels.get("glass_thickness_mm"))
    edging = labels.get("edging_label")
    grooving_rate = labels.get("grooving_rate")
    louver = labels.get("louver_series")
    return [
        RowDef("panel_4x8", f"Door {unit} 4x8"),
        RowDef("panel_3x8", f"Door {unit} 3x8"),
        RowDef("panel_3x7", f"Door {unit} 3x7"),
        RowDef("hpl", "Add HPL"),
        RowDef("hpl_lam2", "Add HPL Laminate Type 2"),
        RowDef("glue", "Add Glue"),
        RowDef("viewer", "Door Viewer"),
        RowDef("two_tone", "Two Tone"),
        RowDef("core_wood", "Wooden Core"),
        RowDef("core_honeycomb", "Honeycomb Core"),
        RowDef("core_composite", "Composite mix core"),
        RowDef(
            "grooving",
            "Groovelines" + (
                f" @{_format_number(grooving_rate)}" if grooving_rate else ""
            ),
        ),
        RowDef("glass", "Clear Glass" + (f" t:{glass}mm" if glass else "")),
        RowDef("meshiawase", "Meshiawase"),
        RowDef("edging", f"Edging {edging}" if edging else "Edging"),
        RowDef("tlist", "T-List"),
        RowDef("louver", f"Louver {louver}" if louver else "Louver"),
        RowDef("plywood", "Add Plywood"),
        RowDef("mdf4", "Add MDF + 4mm"),
        RowDef("mdf6", "Add MDF + 6mm"),
        RowDef("kickplate", "SS Kickplate H: 300mm"),
        RowDef("firedoor", "Firedoor groove"),
        RowDef("predrill_bottom", "Predrilling Bottom Grooving"),
        RowDef("predrill_closer", "Predrilling Concealed Door Closer"),
        RowDef("predrill_flushbolt", "Predrilling Flushbolt"),
        RowDef("predrill_smartlock", "Predrilling Smartlock"),
    ]


# ---------------------------------------------------------------------------
# Export context
# ---------------------------------------------------------------------------

@dataclass
class ComponentLine:
    section: str
    row_key: str
    amount: Any
    quantity: Any
    unit_price: Any
    unit: str | None
    name: str | None
    approved: bool


@dataclass
class Design:
    index: int                 # 0-based design position
    column: int                # BREAK DOWN column (1-based)
    item: dict
    code: str | None
    description: str | None
    quantity: Any
    complete: bool
    unit_price: Any
    total_price: Any
    lines: list[ComponentLine]
    unknown_roles: list[str] = field(default_factory=list)
    status: str | None = None

    @property
    def letter(self) -> str:
        return _col(self.column)

    def lines_for(self, section: str) -> list[ComponentLine]:
        return [line for line in self.lines if line.section == section]

    def amount_for(self, section: str) -> Any:
        """Section amount: ``None`` when a component price is unknown.

        A section the design does not quote contributes ``0`` (nothing to charge),
        never ``None`` — otherwise one door without a cover would blank the whole
        project total.
        """
        lines = self.lines_for(section)
        if not lines:
            return 0
        amounts = [line.amount for line in lines]
        if any(amount is None for amount in amounts):
            return None
        return _money(sum(amounts))

    def has_section(self, section: str) -> bool:
        return bool(self.lines_for(section))


@dataclass
class Context:
    project: dict
    result: dict
    mode: str
    issued_on: date
    designs: list[Design]
    sections: list[str]
    groups: list[tuple[str, str]]
    row_defs: list[RowDef]
    dynamic_rows: list[str]
    unmapped_roles: list[str]
    formula_values: dict[str, dict[str, Any]] = field(default_factory=dict)
    revision: str = DEFAULT_REVISION

    @property
    def draft_breakdown(self) -> bool:
        """True when BREAK DOWN uses the first draft's component table."""
        return self.revision == REVISION_DRAFT_BREAKDOWN

    def label_value(self, key: str):
        """First non-empty value of ``key`` across the quoted items."""
        for design in self.designs:
            item = design.item
            if key == "glass_thickness_mm":
                for spec in _seq(item.get("glass_specs")):
                    spec = _mapping(spec)
                    thickness = _number(spec.get("thickness_mm") or spec.get("thickness"))
                    if thickness:
                        return thickness
                continue
            if key == "edging_label":
                material = str(item.get("edging_material") or "").strip()
                kind = str(item.get("edging_type") or "").strip()
                if kind and kind.casefold() not in {"none", "tidak ada"}:
                    match = re.search(r"(\d+(?:[.,]\d+)?)", f"{kind} {material}")
                    if match:
                        return f"{match.group(1)}mm"
                    return kind
                continue
            if key == "grooving_rate":
                for line in design.lines:
                    if line.row_key == "grooving" and line.unit_price:
                        return line.unit_price
                continue
            if key == "louver_series":
                for spec in _seq(item.get("louver_specs")):
                    series = _mapping(spec).get("series") or _mapping(spec).get("finishing")
                    if series:
                        return str(series)
                continue
            value = item.get(key)
            if value not in (None, "", []):
                return value
        return None


def _component_lines(design_item: dict, calculated: dict) -> tuple[list[ComponentLine], list[str]]:
    raw_components = _seq(design_item.get("components"))
    calculated_components = _seq(calculated.get("components"))
    lines: list[ComponentLine] = []
    unmapped: list[str] = []
    for index, calc in enumerate(calculated_components):
        raw = raw_components[index] if index < len(raw_components) else {}
        raw = raw if isinstance(raw, dict) else {}
        section, row_key = classify_component(raw)
        if row_key is None:
            role = str(raw.get("role") or "komponen")
            if role not in unmapped:
                unmapped.append(role)
        label = raw.get("name") or calc.get("name") or "Komponen"
        lines.append(
            ComponentLine(
                section=section,
                row_key=row_key or f"other::{sanitize_text(label)[:60]}",
                amount=calc.get("amount"),
                quantity=calc.get("quantity"),
                unit_price=calc.get("unit_price"),
                unit=raw.get("unit"),
                name=raw.get("name"),
                approved=calc.get("approved") is True,
            )
        )
    return lines, unmapped


def _quoted_items(project: dict) -> list[dict]:
    """Project items that belong in the quotation, in priced-result order.

    Uses :func:`pricing._quote_items` when available so ``QT`` and the priced
    result can never disagree about which rows are quoted (candidate and
    rejected items are excluded there, not here).
    """
    try:
        import pricing

        return [raw for raw in pricing._quote_items(project) if isinstance(raw, dict)]
    except Exception:
        return [raw for raw in _seq(project.get("items")) if isinstance(raw, dict)]


def build_context(
    project: dict,
    result: dict,
    *,
    mode: str = "draft",
    issued_on: date | None = None,
    revision: str = DEFAULT_REVISION,
) -> Context:
    """Collect everything the template sheets need from project + priced result."""
    if revision not in REVISIONS:
        raise ValueError(f"revisi QT tidak dikenal: {revision!r}")
    quoted_items = _quoted_items(project)
    designs: list[Design] = []
    for index, (item, calculated) in enumerate(
        zip(quoted_items, _seq(result.get("items")))
    ):
        lines, unmapped = _component_lines(item, calculated)
        designs.append(
            Design(
                index=index,
                column=7 + index,  # G, H, I, ...
                item=item,
                code=_clean(item.get("code"), 80),
                description=_clean(item.get("description"), 600),
                quantity=_number(item.get("quantity")),
                complete=calculated.get("unit_price") is not None,
                unit_price=calculated.get("unit_price"),
                total_price=calculated.get("total_price"),
                lines=lines,
                unknown_roles=unmapped,
                status=calculated.get("status"),
            )
        )

    labels = {
        key: _first_label(designs, key)
        for key in (
            "substrate",
            "thickness_mm",
            "glass_thickness_mm",
            "edging_label",
            "grooving_rate",
            "louver_series",
        )
    }
    row_defs = door_rows(labels)
    known_keys = {row.key for row in row_defs}

    dynamic_rows: list[str] = []
    unmapped_roles: list[str] = []
    for design in designs:
        for line in design.lines:
            if line.row_key.startswith("other::") and line.row_key not in dynamic_rows:
                dynamic_rows.append(line.row_key)
            if line.row_key.startswith("other::"):
                role = line.name or line.row_key.split("::", 1)[1]
                if role not in unmapped_roles:
                    unmapped_roles.append(role)
    unknown_keys = sorted(
        {line.row_key for design in designs for line in design.lines}
        - known_keys
        - set(dynamic_rows)
    )

    sections = [
        section
        for section in SECTION_ORDER
        if section == "door1" or any(design.has_section(section) for design in designs)
    ]
    groups = [(key, title) for key, title in QT_GROUPS if key in sections]

    context = Context(
        project=project,
        result=result,
        mode=mode,
        issued_on=issued_on or date.today(),
        designs=designs,
        sections=sections,
        groups=groups,
        row_defs=row_defs,
        dynamic_rows=dynamic_rows,
        unmapped_roles=unmapped_roles + unknown_keys,
        revision=revision,
    )
    return context


def _first_label(designs: list[Design], key: str):
    scratch = Context(project={}, result={}, mode="draft", issued_on=date.today(),
                      designs=designs, sections=[], groups=[], row_defs=[],
                      dynamic_rows=[], unmapped_roles=[])
    return scratch.label_value(key)


# ---------------------------------------------------------------------------
# Cell writer that records formula results
# ---------------------------------------------------------------------------

class _Writer:
    def __init__(self, worksheet, sheet_name: str, store: dict):
        self.ws = worksheet
        self.values = store.setdefault(sheet_name, {})

    def value(self, row: int, column: int, value: Any):
        cell = self.ws.cell(row=row, column=column)
        if value is None:
            return cell
        if isinstance(value, (date, datetime)):
            cell.value = value
            return cell
        if isinstance(value, str):
            if not value.strip():
                return cell
            cell.value = sanitize_text(value)
        else:
            number = _number(value)
            if number is None:
                return cell
            cell.value = number
        return cell

    def formula(self, row: int, column: int, formula: str, cached: Any):
        """Write ``formula``; remember ``cached`` as its calculated value.

        The formula is always written — even when the value is unknown — so the
        workbook keeps the template's formula structure.  ``cached=None`` simply
        leaves the result blank, which is how unknown prices stay empty rather
        than becoming ``0``.
        """
        cell = self.ws.cell(row=row, column=column)
        cell.value = formula
        if cached is None:
            return cell
        number = _number(cached)
        self.values[cell.coordinate] = (
            number if number is not None else sanitize_text(cached)
        )
        return cell


# ---------------------------------------------------------------------------
# Styles
# ---------------------------------------------------------------------------

def _styles():
    from openpyxl.styles import Alignment, Border, Font, PatternFill

    return {
        "Alignment": Alignment,
        "Border": Border,
        "Font": Font,
        "PatternFill": PatternFill,
        "thin": "D9D9D9",
        "draft_fill": PatternFill("solid", fgColor="FBE9E7"),
        "draft_font": "9C2C2C",
        "head_font": Font(name="Arial Narrow", size=12, bold=True),
        "body_font": Font(name="Arial Narrow", size=11),
        "big_price": Font(name="Arial Narrow", size=18, bold=True),
        "meta_font": Font(name="Calibri", size=12, bold=True),
        "note_font": Font(name="Calibri", size=10, italic=True),
        "label_font": Font(name="Calibri", size=14),
        "label_bold": Font(name="Calibri", size=14, bold=True),
        "price_font": Font(name="Calibri", size=18),
        "price_bold": Font(name="Calibri", size=18, bold=True),
    }


def _border(styles, **kwargs):
    from openpyxl.styles import Border, Side

    sides = {}
    for name in ("left", "right", "top", "bottom"):
        if kwargs.get(name):
            style = kwargs[name]
            sides[name] = Side(style=style, color="000000")
    return Border(**sides)


# ---------------------------------------------------------------------------
# Layout positions
# ---------------------------------------------------------------------------

def breakdown_positions(context: Context) -> dict:
    """Vertical geometry of the BREAK DOWN sheet (template-relative)."""
    rows = context.row_defs
    width = len(rows) + len(context.dynamic_rows)
    block1_start = 11
    block1_end = block1_start + width - 1
    total1 = block1_end + 1
    value1 = total1 + 1
    block2_start = value1 + 2
    block2_end = block2_start + width - 1
    total2 = block2_end + 1
    value2 = total2 + 1

    section_rows: dict[str, int] = {"door1": value1, "door2": value2}
    cursor = value2
    for section in ("waku", "mikiri", "cover", "kusen"):
        if section not in context.sections:
            continue
        cursor += 2
        section_rows[section] = cursor

    subtotal = cursor + 2
    return {
        "design_row": 6,
        "dimension_row": 7,
        "quantity_row": 8,
        "block1_start": block1_start,
        "block1_end": block1_end,
        "total1": total1,
        "value1": value1,
        "block2_start": block2_start,
        "block2_end": block2_end,
        "total2": total2,
        "value2": value2,
        "section_rows": section_rows,
        "section_labels": {
            section: row - 1
            for section, row in section_rows.items()
            if section not in {"door1", "door2"}
        },
        "subtotal": subtotal,
        "qty_row": subtotal + 1,
        "total_row": subtotal + 2,
    }


# ---------------------------------------------------------------------------
# BREAK DOWN sheet — first draft layout (component table)
# ---------------------------------------------------------------------------

#: Headings of the first draft BREAK DOWN, in the original order.
DRAFT_BREAKDOWN_HEADINGS = (
    "No",
    "Kode Item",
    "Deskripsi Item",
    "Komponen",
    "Qty Komponen",
    "Harga Satuan",
    "Jumlah",
    "Disetujui",
    "Catatan",
)
DRAFT_BREAKDOWN_WIDTHS = (6, 13, 30, 30, 13, 15, 16, 11, 44)
DRAFT_BREAKDOWN_NOTE = (
    "Rincian komponen per item. Hanya komponen dengan persetujuan eksplisit "
    "(boolean true) yang boleh menjadi harga final. Item kandidat/ditolak "
    "dikecualikan dari rincian dan total ini. Semua angka Jumlah dihitung "
    "dengan formula (Qty x Harga Satuan); baris item memuat qty item pada "
    "kolom Qty Komponen, dan sheet QT membaca angka dari sheet ini."
)


def draft_breakdown_positions(context: Context) -> dict:
    """Row geometry of the first draft BREAK DOWN (component table).

    Mirrors :func:`pricing._build_breakdown` row for row — band row per item,
    one row per component, ``Subtotal per unit``, ``Total item (qty x
    subtotal)``, a blank spacer, and one ``TOTAL PENAWARAN`` row at the end —
    while recording where every component row lands so the QT can read it.
    """
    header_row = 7
    row = header_row + 1
    items: list[dict] = []
    for design in context.designs:
        band = row
        row += 1
        sections: dict[str, list[int]] = {}
        first = row
        if not design.lines:
            row += 1
        for line in design.lines:
            sections.setdefault(line.section, []).append(row)
            row += 1
        last = max(first, row - 1)
        items.append(
            {
                "index": design.index,
                "band": band,
                "first": first,
                "last": last,
                "subtotal": row,
                "total": row + 1,
                "sections": sections,
            }
        )
        row += 3  # total row, blank spacer, next band
    return {
        "header_row": header_row,
        "items": items,
        "total_row": row + 1 if items else row,
        "last_column": len(DRAFT_BREAKDOWN_HEADINGS),
    }


def render_breakdown_draft(worksheet, context: Context) -> dict:
    """Write BREAK DOWN exactly like the first draft, but with live formulas.

    Every ``Jumlah`` cell is ``=Qty*Harga``, ``Subtotal per unit`` is
    ``=SUM(Jumlah…)``, ``Total item`` is ``=qty item * subtotal`` and
    ``TOTAL PENAWARAN`` adds the item totals — so changing a qty or a rate in
    Excel moves the whole sheet, and the QT (which reads these cells) follows.
    """
    from openpyxl.styles import Alignment, Font, PatternFill

    styles = _styles()
    writer = _Writer(worksheet, SHEET_BREAKDOWN, context.formula_values)
    worksheet.sheet_view.showGridLines = False
    positions = draft_breakdown_positions(context)
    last_column = positions["last_column"]

    head_fill = PatternFill("solid", fgColor="1F4D3A")
    band_fill = PatternFill("solid", fgColor="E2EFDA")
    total_fill = PatternFill("solid", fgColor="FFF2CC")

    worksheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_column)
    title = worksheet.cell(row=1, column=1,
                           value="DRAFT — BREAK DOWN HARGA (BELUM FINAL)")
    title.font = Font(name="Arial Narrow", size=14, bold=True, color="FFFFFF")
    title.fill = styles["draft_fill"]
    title.alignment = Alignment(horizontal="center", vertical="center")
    worksheet.row_dimensions[1].height = 26

    worksheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=last_column)
    note = worksheet.cell(row=2, column=1, value=DRAFT_BREAKDOWN_NOTE)
    note.font = Font(name="Calibri", size=9, italic=True, color="555555")
    note.alignment = Alignment(vertical="center", wrap_text=True)
    worksheet.row_dimensions[2].height = 40

    for row, label, value in (
        (4, "Proyek", context.project.get("name")),
        (5, "Pelanggan", context.project.get("customer")),
    ):
        writer.value(row, 1, label).font = Font(bold=True)
        writer.value(row, 2, value)

    for column, heading in enumerate(DRAFT_BREAKDOWN_HEADINGS, start=1):
        cell = worksheet.cell(row=positions["header_row"], column=column,
                              value=heading)
        cell.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center", vertical="center",
                                   wrap_text=True)
        cell.border = _border(styles, bottom="thin")
    worksheet.row_dimensions[positions["header_row"]].height = 30

    for design, item in zip(context.designs, positions["items"]):
        band = item["band"]
        for column in range(1, last_column + 1):
            worksheet.cell(row=band, column=column).fill = band_fill
        writer.value(band, 1, design.index + 1).font = Font(bold=True)
        writer.value(band, 2, design.code).font = Font(bold=True)
        writer.value(band, 3, design.description).font = Font(bold=True)
        status = worksheet.cell(
            row=band, column=4,
            value=f"Status: {_display_status(design.status)}",
        )
        status.font = Font(bold=True, color="1F4D3A")
        # Editable item quantity; the QT reads this cell for TOTAL Q'ty and the
        # item total below multiplies by it (no second, hard-coded qty).
        quantity = writer.value(band, 5, design.quantity)
        quantity.number_format = QTY_FORMAT
        writer.value(band, 6, "pcs").font = Font(italic=True, color="555555")

        if not design.lines:
            writer.value(item["first"], 4,
                         "Belum ada komponen harga yang dapat dihitung.")
        for offset, line in enumerate(design.lines):
            row = item["first"] + offset
            writer.value(row, 1, offset + 1)
            writer.value(row, 2, design.code)
            writer.value(row, 4, line.name or line.row_key.split("::", 1)[-1])
            qty_cell = writer.value(row, 5, line.quantity)
            qty_cell.number_format = QTY_FORMAT
            rate_cell = writer.value(row, 6, line.unit_price)
            rate_cell.number_format = IDR_FORMAT
            amount_cell = writer.formula(
                row, 7, f"=E{row}*F{row}",
                _money(line.quantity * line.unit_price)
                if line.quantity is not None and line.unit_price is not None
                else None,
            )
            amount_cell.number_format = IDR_FORMAT
            writer.value(row, 8, "Ya" if line.approved else "Tidak")
            if not line.approved:
                writer.value(row, 9, "Belum disetujui")
            for column in range(1, last_column + 1):
                worksheet.cell(row=row, column=column).border = _border(
                    styles, bottom="thin")

        subtotal_row = item["subtotal"]
        writer.value(subtotal_row, 4, "Subtotal per unit").font = Font(bold=True)
        subtotal = writer.formula(
            subtotal_row, 7,
            f"=SUM(G{item['first']}:G{item['last']})",
            design.unit_price if design.complete else None,
        )
        subtotal.font = Font(bold=True)
        subtotal.number_format = IDR_FORMAT

        total_row = item["total"]
        writer.value(total_row, 4, "Total item (qty x subtotal)")
        item_total = writer.formula(
            total_row, 7, f"=E{band}*G{subtotal_row}",
            design.total_price if design.complete and design.quantity else None,
        )
        item_total.number_format = IDR_FORMAT
        if not design.complete:
            writer.value(
                total_row, 9,
                "Harga belum lengkap — total dikosongkan (bukan Rp0).",
            ).alignment = Alignment(wrap_text=True, vertical="top")

    total_row = positions["total_row"]
    worksheet.merge_cells(start_row=total_row, start_column=1,
                          end_row=total_row, end_column=3)
    label = worksheet.cell(row=total_row, column=1,
                           value="TOTAL PENAWARAN (item dihitung)")
    label.font = Font(bold=True)
    label.alignment = Alignment(horizontal="right", vertical="center")
    complete_all = bool(context.designs) and all(
        design.complete for design in context.designs
    )
    formula = "=" + "+".join(f"G{item['total']}" for item in positions["items"])
    grand = writer.formula(
        total_row, 7, formula if positions["items"] else "=0",
        _money(context.result.get("total_price")) if complete_all else None,
    )
    grand.font = Font(bold=True, size=12)
    grand.number_format = IDR_FORMAT
    for column in range(1, last_column + 1):
        worksheet.cell(row=total_row, column=column).fill = total_fill

    for column, width in enumerate(DRAFT_BREAKDOWN_WIDTHS, start=1):
        worksheet.column_dimensions[_col(column)].width = width
    worksheet.freeze_panes = f"A{positions['header_row'] + 1}"
    worksheet.print_area = f"A1:{_col(last_column)}{total_row}"
    worksheet.page_setup.orientation = "landscape"
    worksheet.page_setup.paperSize = 9
    worksheet.page_setup.fitToWidth = 1
    worksheet.page_setup.fitToHeight = 0
    worksheet.sheet_properties.pageSetUpPr.fitToPage = True
    return positions


def _display_status(status: Any) -> str:
    """Human status word for the BREAK DOWN band row."""
    text = str(status or "").strip().casefold()
    return {
        "ok": "ok",
        "complete": "ok",
        "incomplete": "belum lengkap",
        "missing_price": "harga belum ada",
        "unknown": "belum diketahui",
    }.get(text, text or "belum diketahui")


# ---------------------------------------------------------------------------
# QT sheet
# ---------------------------------------------------------------------------

def logo_asset_path() -> Path:
    """Absolute path of the app-owned QT letterhead image."""
    return Path(__file__).resolve().parent / "static" / "assets" / QT_LOGO_ASSET


def add_header_logo(worksheet):
    """Insert the supplied DAIKEN/Dharma Indonesia artwork in the QT header.

    The image is anchored at ``A3`` (left of the Date of Quote / Project Name
    block), scaled proportionally to fit both the A:B column envelope and rows
    3:6, and never cropped or recoloured.  Raising when the app-owned asset is
    missing keeps a deployment from silently exporting an unbranded QT.
    """
    from openpyxl.drawing.image import Image as XLImage

    path = logo_asset_path()
    if not path.is_file():
        raise FileNotFoundError(f"QT logo asset tidak ditemukan: {path}")

    image = XLImage(str(path))
    native_width = float(image.width)
    native_height = float(image.height)
    if native_width <= 0 or native_height <= 0:
        raise ValueError(f"QT logo asset tidak memiliki dimensi valid: {path}")
    scale = min(
        QT_LOGO_MAX_WIDTH_PX / native_width,
        QT_LOGO_MAX_HEIGHT_PX / native_height,
    )
    image.width = max(1, int(round(native_width * scale)))
    image.height = max(1, int(round(native_height * scale)))
    worksheet.add_image(image, QT_LOGO_ANCHOR)
    return image


def door_image_root() -> Path:
    """Directory holding the project-scoped door pictures and their manifest."""
    return Path(__file__).resolve().parent / "static" / "assets" / QT_DOOR_IMAGE_FOLDER


def door_image_manifest() -> dict:
    """Load the door picture manifest (``{"images": [...]}``)."""
    path = door_image_root() / QT_DOOR_IMAGE_MANIFEST
    if not path.is_file():
        return {"images": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"images": []}
    entries = payload.get("images") if isinstance(payload, dict) else None
    return {"images": [entry for entry in _seq(entries) if isinstance(entry, dict)]}


def door_image_entry(project: dict, code: Any) -> dict | None:
    """Return the manifest entry for ``code`` in ``project``, or ``None``.

    Matching is deliberately narrow — project id *and* project name *and* door
    code — so a picture can never leak from another project, and a picture of
    one door code is never used for a different code.  There is no generic or
    "first image" fallback: a project without a verified picture simply exports
    without one.
    """
    wanted_code = str(code or "").strip().casefold()
    project_id = str(project.get("id") or "").strip()
    project_name = str(project.get("name") or "").strip()
    if not wanted_code or not project_id:
        return None
    for entry in door_image_manifest()["images"]:
        if str(entry.get("project_id") or "").strip() != project_id:
            continue
        if str(entry.get("project_name") or "").strip() != project_name:
            continue
        if str(entry.get("code") or "").strip().casefold() != wanted_code:
            continue
        path = door_image_root() / str(entry.get("file") or "")
        if not path.is_file():
            continue
        expected = str(entry.get("sha256") or "").strip().lower()
        if expected:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest != expected:
                continue
        return {**entry, "path": path}
    return None


def door_images(context: Context) -> dict[int, dict]:
    """Map design index -> verified picture entry for the QT Design column."""
    images: dict[int, dict] = {}
    for design in context.designs:
        entry = door_image_entry(context.project, design.code)
        if entry is not None:
            images[design.index] = entry
    return images


def add_door_images(worksheet, context: Context, design_rows: list[int]) -> list[dict]:
    """Embed each design's door elevation in column C of its QT row.

    Pictures are scaled proportionally into
    :data:`QT_DOOR_IMAGE_MAX_WIDTH_PX` × :data:`QT_DOOR_IMAGE_MAX_HEIGHT_PX`
    and anchored to the top-left of the design cell; the row is then tall
    enough to show the whole picture inside the printed area.
    """
    from openpyxl.drawing.image import Image as XLImage

    used: list[dict] = []
    for design, row in zip(context.designs, design_rows):
        entry = door_image_entry(context.project, design.code)
        if entry is None:
            continue
        image = XLImage(str(entry["path"]))
        native_width = float(image.width or 0)
        native_height = float(image.height or 0)
        if native_width <= 0 or native_height <= 0:
            continue
        scale = min(
            QT_DOOR_IMAGE_MAX_WIDTH_PX / native_width,
            QT_DOOR_IMAGE_MAX_HEIGHT_PX / native_height,
        )
        image.width = max(1, int(round(native_width * scale)))
        image.height = max(1, int(round(native_height * scale)))
        worksheet.add_image(image, f"C{row}")
        worksheet.row_dimensions[row].height = max(
            QT_DOOR_IMAGE_ROW_HEIGHT, worksheet.row_dimensions[row].height or 0
        )
        used.append({**entry, "row": row, "width_px": image.width,
                     "height_px": image.height})
    return used


def append_image_provenance(worksheet, context: Context) -> int:
    """Append the door picture audit block to the DATA sheet.

    Records code, file, checksum, source document and anchor for every picture
    that went into the QT, so a reader can re-derive the image from its source.
    Returns the last row written (0 when there was nothing to record).
    """
    images = door_images(context)
    if not images:
        return 0
    start = max(1, worksheet.max_row) + 2
    title = worksheet.cell(
        row=start, column=1, value="GAMBAR PINTU (SUMBER)"
    )
    title.font = _styles()["Font"](bold=True)
    headers = ["Kode", "File", "SHA256", "Sumber Dokumen", "Anchor / Crop", "Catatan"]
    for column, text in enumerate(headers, start=1):
        cell = worksheet.cell(row=start + 1, column=column,
                              value=sanitize_text(text))
        cell.font = _styles()["Font"](bold=True)
    row = start + 2
    for index in sorted(images):
        entry = images[index]
        values = [
            entry.get("code"),
            entry.get("file"),
            entry.get("sha256"),
            entry.get("source_document"),
            entry.get("source_anchor"),
            entry.get("source_note"),
        ]
        for column, value in enumerate(values, start=1):
            if value in (None, ""):
                continue
            worksheet.cell(row=row, column=column, value=sanitize_text(value))
        row += 1
    return row - 1


def render_qt(worksheet, context: Context) -> dict:
    styles = _styles()
    Alignment = styles["Alignment"]
    bd = f"'{SHEET_BREAKDOWN}'!"
    writer = _Writer(worksheet, SHEET_QT, context.formula_values)
    worksheet.sheet_view.showGridLines = False
    draft = context.draft_breakdown
    positions = (
        draft_breakdown_positions(context) if draft else breakdown_positions(context)
    )
    draft_items = {item["index"]: item for item in positions.get("items", [])}

    groups = context.groups
    n_groups = len(groups)
    group_cols = list(range(6, 6 + n_groups))
    set_col = 6 + n_groups
    qty_col = set_col + 1
    total_col = qty_col + 1
    last_col = total_col
    span = _col(context.designs[-1].column if context.designs else 7)

    def index(row: int, column: int, source_row: int, cached: Any, number: int):
        """``=INDEX('BREAK DOWN'!$G$r:$H$r,ROW(A n))`` exactly as the samples."""
        return writer.formula(
            row, column,
            f"=INDEX({bd}$G${source_row}:${span}${source_row},ROW(A{number}))",
            cached,
        )

    # -- title band ------------------------------------------------------
    worksheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_col)
    title = (
        "PENAWARAN HARGA"
        if context.mode == "final"
        else "DRAFT — PENAWARAN HARGA (BELUM FINAL)"
    )
    cell = worksheet.cell(row=1, column=1, value=title)
    cell.font = styles["Font"](name="Arial Narrow", size=12, bold=True,
                               color=styles["draft_font"])
    cell.fill = styles["draft_fill"]
    cell.alignment = Alignment(horizontal="left", vertical="center")
    if context.mode != "final":
        worksheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=last_col)
        note = worksheet.cell(
            row=2,
            column=1,
            value=(
                "Dokumen ini belum final: QT final diblokir sampai data wajib dan "
                "persetujuan komersial lengkap. Nilai kosong berarti belum diketahui, "
                "bukan Rp0."
            ),
        )
        note.font = styles["Font"](name="Calibri", size=9, italic=True,
                                   color=styles["draft_font"])
        note.alignment = Alignment(horizontal="left", vertical="center")

    # -- supplied letterhead logo ---------------------------------------
    # Blank A3:B6 slot beside the date/project block: the artwork sits inside
    # the existing print area and does not move any template cell coordinate.
    add_header_logo(worksheet)

    # -- letterhead ------------------------------------------------------
    for row, label, value in (
        (3, "Date of Quote", context.issued_on),
        (4, "QT Number", context.project.get("qt_number")),
        (5, "Project Name ", context.project.get("name")),
        (6, "Care Taker Project", context.project.get("care_taker")),
    ):
        label_cell = worksheet.cell(row=row, column=3, value=label)
        label_cell.font = styles["meta_font"]
        value_cell = writer.value(row, 4, value)
        value_cell.font = styles["Font"](name="Calibri", size=12)
        if isinstance(value, date):
            value_cell.number_format = "dd mmmm yyyy"

    writer.value(8, 2, "To").font = styles["meta_font"]
    writer.value(8, 3, context.project.get("customer")).font = styles["Font"](
        name="Calibri", size=12)
    writer.value(9, 2, "Attn ").font = styles["meta_font"]
    writer.value(9, 3, context.project.get("attn") or context.project.get("contact")).font = (
        styles["Font"](name="Calibri", size=12)
    )

    # -- specification bullets ------------------------------------------
    bullets = _specification_bullets(context)
    row = 11
    for bullet in bullets:
        worksheet.merge_cells(start_row=row, start_column=2, end_row=row,
                              end_column=last_col)
        writer.value(row, 2, bullet).font = styles["Font"](name="Calibri", size=11)
        row += 1
    note_row = 12 + len(bullets)
    worksheet.merge_cells(start_row=note_row, start_column=2, end_row=note_row,
                          end_column=last_col)
    writer.value(
        note_row, 2, "Predrilling Standart Lockset and 3 Hinges (Inclusive)"
    ).font = styles["Font"](name="Calibri", size=11, bold=True)

    # -- table header ----------------------------------------------------
    header_row = note_row + 1
    second_row = header_row + 1
    head_font = styles["head_font"]
    for column, text in (
        (1, "No"),
        (2, "Door Type"),
        (3, "Design"),
        (4, "Door Description"),
        (5, "DOOR SIZE (mm)"),
    ):
        worksheet.merge_cells(start_row=header_row, start_column=column,
                              end_row=second_row, end_column=column)
        cell = worksheet.cell(row=header_row, column=column, value=text)
        cell.font = head_font
        cell.alignment = Alignment(horizontal="center", vertical="center",
                                   wrap_text=True)
        cell.border = _border(styles, left="double", right="double",
                              top="double", bottom="double")
    if n_groups:
        worksheet.merge_cells(start_row=header_row, start_column=group_cols[0],
                              end_row=header_row, end_column=group_cols[-1])
        price = worksheet.cell(row=header_row, column=group_cols[0], value="PRICE")
        price.font = head_font
        price.alignment = Alignment(horizontal="center", vertical="center")
        for column in group_cols:
            worksheet.cell(row=header_row, column=column).border = _border(
                styles, left="double", right="double", top="double")
        for column, (_key, title_text) in zip(group_cols, groups):
            cell = worksheet.cell(row=second_row, column=column, value=title_text)
            cell.font = head_font
            cell.alignment = Alignment(horizontal="center", vertical="center",
                                       wrap_text=True)
            cell.border = _border(styles, left="double", right="double",
                                  bottom="double")
    for column, text in ((set_col, "SET PRICE"), (qty_col, "TOTAL Q'ty"),
                         (total_col, "TOTAL PRICE")):
        worksheet.merge_cells(start_row=header_row, start_column=column,
                              end_row=second_row, end_column=column)
        cell = worksheet.cell(row=header_row, column=column, value=text)
        cell.font = head_font
        cell.alignment = Alignment(horizontal="center", vertical="center",
                                   wrap_text=True)
        cell.border = _border(styles, left="double", right="double",
                              top="double", bottom="double")

    # -- design rows -----------------------------------------------------
    data_start = second_row + 1
    body_font = styles["body_font"]
    design_rows: list[int] = []
    for design in context.designs:
        row = data_start + design.index
        design_rows.append(row)
        cell = writer.value(row, 1, design.index + 1)
        cell.font = body_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = _border(styles, left="thin", bottom="thin")

        if draft:
            code_formula = f"={bd}B{draft_items[design.index]['band']}"
        else:
            code_formula = (
                f"=INDEX({bd}$G${positions['design_row']}:${span}"
                f"${positions['design_row']},ROW(A{design.index + 1}))"
            )
        writer.formula(row, 2, code_formula, design.code).font = body_font

        description = writer.value(row, 4, design.description)
        description.font = body_font
        description.alignment = Alignment(vertical="center", wrap_text=True)

        if draft:
            last_layout_row = len(context.designs) + 1
            dimension_formula = (
                f"=INDEX({SHEET_LAYOUT}!$M$2:$M${last_layout_row},"
                f"ROW(A{design.index + 1}))"
            )
        else:
            dimension_formula = (
                f"=INDEX({bd}$G${positions['dimension_row']}:${span}"
                f"${positions['dimension_row']},ROW(A{design.index + 1}))"
            )
        writer.formula(
            row, 5, dimension_formula, dimension_text(design.item),
        ).font = styles["Font"](name="Arial Narrow", size=14, bold=True)
        worksheet.cell(row=row, column=5).alignment = Alignment(
            horizontal="center", vertical="center")

        for column, (section, _title) in zip(group_cols, groups):
            if draft:
                rows_here = draft_items[design.index]["sections"].get(section) or []
                if rows_here:
                    formula = "=" + "+".join(f"{bd}G{source}" for source in rows_here)
                    cached = design.amount_for(section)
                else:
                    formula = '="-"'
                    cached = "-"
            else:
                source_row = positions["section_rows"][section]
                formula = (
                    f"=INDEX({bd}$G${source_row}:${span}${source_row},"
                    f"ROW(A{design.index + 1}))"
                )
                cached = (
                    design.amount_for(section) if design.has_section(section) else None
                )
            cell = writer.formula(row, column, formula, cached)
            cell.font = styles["big_price"]
            cell.number_format = QT_PRICE_FORMAT
            cell.alignment = Alignment(horizontal="center", vertical="center",
                                       wrap_text=True)

        if group_cols:
            set_cell = writer.formula(
                row, set_col,
                f"=SUM({_col(group_cols[0])}{row}:{_col(group_cols[-1])}{row})",
                design.unit_price if design.complete else None,
            )
            set_cell.font = styles["big_price"]
            set_cell.number_format = QT_PRICE_FORMAT
            set_cell.alignment = Alignment(horizontal="center", vertical="center")

        if draft:
            qty_formula = f"={bd}E{draft_items[design.index]['band']}"
        else:
            qty_formula = (
                f"=INDEX({bd}$G${positions['quantity_row']}:${span}"
                f"${positions['quantity_row']},ROW(A{design.index + 1}))"
            )
        qty_cell = writer.formula(row, qty_col, qty_formula, design.quantity)
        qty_cell.number_format = QTY_FORMAT
        qty_cell.font = styles["Font"](name="Arial Narrow", size=14, bold=True)
        qty_cell.alignment = Alignment(horizontal="center", vertical="center")

        total_cell = writer.formula(
            row, total_col,
            f"={_col(set_col)}{row}*{_col(qty_col)}{row}",
            design.total_price if design.complete and design.quantity else None,
        )
        total_cell.font = styles["Font"](name="Arial Narrow", size=14, bold=True)
        total_cell.number_format = QT_PRICE_FORMAT
        total_cell.alignment = Alignment(horizontal="center", vertical="center")

        for column in range(1, last_col + 1):
            worksheet.cell(row=row, column=column).border = _border(
                styles, bottom="thin")
        worksheet.row_dimensions[row].height = 42

    if not context.designs:
        row = data_start
        worksheet.merge_cells(start_row=row, start_column=1, end_row=row,
                              end_column=last_col)
        writer.value(
            row, 1, "Proyek belum memiliki item untuk ditawarkan."
        ).font = body_font
        design_rows = [row]

    # -- door elevations (project-scoped, column C) ----------------------
    if draft:
        add_door_images(worksheet, context, design_rows)

    # -- totals ----------------------------------------------------------
    totals_row = max(design_rows) + 1
    worksheet.merge_cells(start_row=totals_row, start_column=1,
                          end_row=totals_row, end_column=qty_col - 1)
    label = worksheet.cell(row=totals_row, column=1, value="TOTAL")
    label.font = styles["Font"](name="Arial Narrow", size=12, bold=True)
    label.alignment = Alignment(horizontal="right", vertical="center")
    quantities = [d.quantity for d in context.designs if d.quantity is not None]
    writer.formula(
        totals_row, qty_col,
        f"=SUM({_col(qty_col)}{design_rows[0]}:{_col(qty_col)}{design_rows[-1]})",
        sum(quantities) if quantities else None,
    ).font = styles["Font"](name="Arial Narrow", size=12, bold=True)
    complete = bool(context.designs) and all(d.complete for d in context.designs)
    grand_total = _money(context.result.get("total_price")) if complete else None
    total_cell = writer.formula(
        totals_row, total_col,
        f"=SUM({_col(total_col)}{design_rows[0]}:{_col(total_col)}{design_rows[-1]})",
        grand_total,
    )
    total_cell.font = styles["Font"](name="Arial Narrow", size=14, bold=True)
    total_cell.number_format = QT_PRICE_FORMAT
    for column in range(1, last_col + 1):
        worksheet.cell(row=totals_row, column=column).border = _border(
            styles, top="double", bottom="double")

    # -- terms, closing, signer -----------------------------------------
    terms_row = totals_row + 2
    worksheet.cell(row=terms_row, column=1, value="Terms and Conditions:").font = (
        styles["meta_font"]
    )
    for offset, text in enumerate(TERMS, start=1):
        writer.value(terms_row + offset, 1, text).font = styles["Font"](
            name="Calibri", size=11)
    closing_row = terms_row + 9
    writer.value(closing_row, 1,
                 "Kindly receive our quotation attractive for you").font = styles["Font"](
        name="Calibri", size=11)
    yours_row = closing_row + 1
    writer.value(yours_row, 1, "Yours truly").font = styles["Font"](
        name="Calibri", size=11)
    name_row = yours_row + 5
    signer = context.project.get("care_taker") or context.project.get("signer")
    writer.value(name_row, 1, signer).font = styles["Font"](
        name="Arial Narrow", size=11, bold=True)
    writer.value(name_row + 1, 1, "SALES COORDINATOR").font = styles["Font"](
        name="Arial Narrow", size=11)

    bottom = name_row + 1
    if context.mode != "final":
        blocked_row = name_row + 3
        writer.value(
            blocked_row, 1,
            "STATUS: DRAFT — QT final diblokir. " + _blocker_summary(context),
        ).font = styles["Font"](name="Calibri", size=9, italic=True,
                                color=styles["draft_font"])
        bottom = blocked_row

    design_width = 20 if draft and door_images(context) else 12
    widths = [6, 16, design_width, 46, 22] + [18] * n_groups + [16, 10, 18]
    for index, width in enumerate(widths, start=1):
        worksheet.column_dimensions[_col(index)].width = width
    worksheet.freeze_panes = f"A{data_start}"
    worksheet.print_area = f"A1:{_col(last_col)}{bottom}"
    worksheet.page_setup.orientation = "landscape"
    worksheet.page_setup.paperSize = 9
    worksheet.page_setup.fitToWidth = 1
    worksheet.page_setup.fitToHeight = 0
    worksheet.sheet_properties.pageSetUpPr.fitToPage = True

    return {
        "header_row": header_row,
        "data_start": data_start,
        "totals_row": totals_row,
        "terms_row": terms_row,
        "name_row": name_row,
        "last_column": last_col,
        "group_columns": {key: column for column, (key, _t) in zip(group_cols, groups)},
        "set_col": set_col,
        "qty_col": qty_col,
        "total_col": total_col,
    }


def _specification_bullets(context: Context) -> list[str]:
    bullets: list[str] = []
    substrate = context.label_value("substrate")
    finishing = context.label_value("finishing")
    core = context.label_value("core")
    thickness = _format_number(context.label_value("thickness_mm"))
    if substrate or finishing:
        parts = []
        if substrate:
            parts.append(str(substrate))
        if thickness:
            parts.append(f"t:{thickness}mm")
        text = " ".join(parts)
        if finishing:
            text += f" Fin. {finishing}"
        bullets.append(f"- {text} (Color: TBA)")
    if core:
        bullets.append(f"- {core} core")
    profile = context.project.get("frame_profile") or context.label_value("frame_profile")
    if profile:
        bullets.append(f"- Jamb {profile}")
    return bullets


def _blocker_summary(context: Context) -> str:
    blockers = _seq(context.result.get("blockers"))
    if not blockers:
        return "Tidak ada blocker harga pada data ini."
    text = "; ".join(str(entry) for entry in blockers[:4])
    if len(blockers) > 4:
        text += f"; dan {len(blockers) - 4} blocker lain"
    return text


# ---------------------------------------------------------------------------
# BREAK DOWN sheet
# ---------------------------------------------------------------------------

def render_breakdown(worksheet, context: Context) -> dict:
    styles = _styles()
    Alignment = styles["Alignment"]
    writer = _Writer(worksheet, SHEET_BREAKDOWN, context.formula_values)
    worksheet.sheet_view.showGridLines = False
    positions = breakdown_positions(context)
    rows = context.row_defs
    designs = context.designs
    last_col = designs[-1].column if designs else 7
    last_letter = _col(last_col)
    label_font = styles["label_font"]

    for offset, design in enumerate(designs, start=1):
        writer.value(5, design.column, offset).alignment = Alignment(
            horizontal="center")
    for row, text in ((6, "DESIGN"), (7, "DIMENSION"), (8, "QUANTITY")):
        cell = worksheet.cell(row=row, column=6, value=text)
        cell.font = label_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = _border(styles, left="thin", bottom="thin")

    layout_last = len(designs) + 1 if designs else 1
    for design in designs:
        for row, source, cached in (
            (6, "B", design.code),
            (7, "M", dimension_text(design.item)),
            (8, "C", design.quantity),
        ):
            cell = writer.formula(
                row, design.column,
                f"=INDEX({SHEET_LAYOUT}!${source}$2:${source}${layout_last},"
                f"COLUMN({_col(design.column - 6)}1))",
                cached,
            )
            cell.font = label_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
            if row == 8:
                cell.number_format = QTY_FORMAT
            cell.border = _border(styles, left="thin", bottom="thin")

    def write_block(start_row: int, total_row: int, value_row: int, section: str) -> None:
        for offset, row_def in enumerate(rows):
            row = start_row + offset
            cell = worksheet.cell(row=row, column=6, value=row_def.label)
            cell.font = label_font
            cell.alignment = Alignment(horizontal="left", vertical="center")
            cell.border = _border(styles, left="thin", bottom="thin")
            for design in designs:
                amount = _row_amount(design, section, row_def.key)
                if amount is None:
                    continue
                value_cell = writer.value(row, design.column, amount)
                value_cell.number_format = IDR_FORMAT
                value_cell.font = styles["price_font"]
                value_cell.border = _border(styles, left="thin", bottom="thin")
        for offset, key in enumerate(context.dynamic_rows):
            row = start_row + len(rows) + offset
            label = key.split("::", 1)[1] if "::" in key else key
            cell = worksheet.cell(row=row, column=6, value=sanitize_text(label))
            cell.font = label_font
            cell.alignment = Alignment(horizontal="left", vertical="center")
            for design in designs:
                amount = _row_amount(design, section, key)
                if amount is None:
                    continue
                value_cell = writer.value(row, design.column, amount)
                value_cell.number_format = IDR_FORMAT
                value_cell.font = styles["price_font"]

        total_label = worksheet.cell(
            row=total_row, column=6, value=f"TOTAL {SECTION_TITLES[section]}")
        total_label.font = styles["label_bold"]
        total_label.alignment = Alignment(horizontal="left", vertical="center")
        total_label.border = _border(styles, left="thin", top="thin", bottom="double")
        for design in designs:
            section_lines = design.lines_for(section)
            cached = design.amount_for(section)
            if cached is None and not section_lines:
                cached = 0
            cell = writer.formula(
                total_row, design.column,
                f"=SUM({_col(design.column)}{start_row}:"
                f"{_col(design.column)}{start_row + len(rows) + len(context.dynamic_rows) - 1})",
                cached,
            )
            cell.number_format = IDR_FORMAT
            cell.font = styles["price_bold"]
            cell.border = _border(styles, left="thin", top="thin", bottom="double")
            mirror = writer.formula(
                value_row, design.column, f"={_col(design.column)}{total_row}",
                design.amount_for(section),
            )
            mirror.number_format = IDR_FORMAT
            mirror.font = styles["price_font"]

    write_block(positions["block1_start"], positions["total1"],
                positions["value1"], "door1")
    write_block(positions["block2_start"], positions["total2"],
                positions["value2"], "door2")

    for section, label_row in positions["section_labels"].items():
        amount_row = positions["section_rows"][section]
        label = worksheet.cell(row=label_row, column=6,
                               value=SECTION_TITLES[section])
        label.font = styles["label_bold"]
        label.alignment = Alignment(horizontal="left", vertical="center")
        label.border = _border(styles, left="thin", bottom="thin")
        for design in designs:
            amount = design.amount_for(section)
            if not design.has_section(section):
                continue
            cell = writer.value(label_row, design.column, amount)
            cell.number_format = IDR_FORMAT
            cell.font = styles["price_font"]
            mirror = writer.formula(
                amount_row, design.column, f"={_col(design.column)}{label_row}",
                amount,
            )
            mirror.number_format = IDR_FORMAT
            mirror.font = styles["price_font"]

    subtotal_row = positions["subtotal"]
    qty_row = positions["qty_row"]
    total_row = positions["total_row"]
    for row, text in ((subtotal_row, "SUB TOTAL"), (total_row, "TOTAL")):
        cell = worksheet.cell(row=row, column=6, value=text)
        cell.font = styles["label_bold"] if text == "TOTAL" else label_font
        cell.alignment = Alignment(horizontal="left", vertical="center")
        cell.border = _border(styles, left="thin", top="thin", bottom="double")

    for design in designs:
        letter = _col(design.column)
        units = [design.amount_for(section) for section in context.sections]
        complete = design.complete and all(unit is not None for unit in units)
        if not complete:
            worksheet.cell(row=subtotal_row, column=design.column).border = _border(
                styles, left="thin", bottom="double")
            continue
        unit_total = _money(sum(units))
        parts = [f"{letter}{positions['total1']}", f"{letter}{positions['total2']}"]
        for section in context.sections:
            if section in ("door1", "door2"):
                continue
            parts.append(f"{letter}{positions['section_labels'][section]}")
        formula = "+".join(parts)
        cell = writer.formula(subtotal_row, design.column, f"={formula}", unit_total)
        cell.number_format = IDR_FORMAT
        cell.font = styles["price_bold"]
        cell.border = _border(styles, left="thin", bottom="double")
        multiplied = _money(unit_total * design.quantity) if design.quantity else None
        cell = writer.formula(
            qty_row, design.column, f"={letter}8*{letter}{subtotal_row}", multiplied)
        cell.number_format = IDR_FORMAT
        cell.font = styles["price_font"]
        cell.border = _border(styles, left="thin", bottom="double")

    complete_all = bool(designs) and all(design.complete for design in designs)
    if complete_all:
        cell = writer.formula(
            total_row, 7, f"=SUM(G{qty_row}:{last_letter}{qty_row})",
            _money(context.result.get("total_price")),
        )
        cell.number_format = IDR_FORMAT
        cell.font = styles["price_bold"]
        cell.border = _border(styles, left="thin", top="thin", bottom="double")
        bottom = total_row
    else:
        note_row = total_row + 2
        writer.value(
            note_row, 6,
            "SUB TOTAL/TOTAL dikosongkan karena ada desain yang belum lengkap "
            "atau belum berharga (bukan Rp0). Rincian ada di sheet DATA.",
        ).font = styles["note_font"]
        bottom = note_row

    worksheet.column_dimensions["B"].width = 13
    worksheet.column_dimensions["F"].width = 62
    for design in designs:
        worksheet.column_dimensions[_col(design.column)].width = 22
    worksheet.print_area = f"E5:{last_letter}{bottom}"
    worksheet.page_setup.orientation = "landscape"
    worksheet.page_setup.paperSize = 9
    worksheet.page_setup.fitToWidth = 1
    worksheet.page_setup.fitToHeight = 0
    worksheet.sheet_properties.pageSetUpPr.fitToPage = True
    return positions


def _row_amount(design: Design, section: str, key: str) -> Any:
    amounts = [
        line.amount for line in design.lines_for(section) if line.row_key == key
    ]
    if not amounts:
        return None
    if any(amount is None for amount in amounts):
        return None
    return _money(sum(amounts))


# ---------------------------------------------------------------------------
# Sheet1 (dimension worksheet)
# ---------------------------------------------------------------------------

def render_layout_sheet(worksheet, context: Context) -> None:
    writer = _Writer(worksheet, SHEET_LAYOUT, context.formula_values)
    for design in context.designs:
        row = design.index + 2
        item = design.item
        widths = [value for value in _seq(item.get("leaf_widths_mm")) if _number(value)]
        writer.value(row, 1, design.index + 1)
        writer.value(row, 2, design.code)
        writer.value(row, 3, design.quantity)
        writer.value(row, 5, item.get("thickness_mm"))
        writer.value(row, 6, "X")
        if widths:
            writer.value(row, 7, widths[0])
            if len(widths) > 1:
                writer.value(row, 8, "X")
                writer.value(row, 9, widths[1])
            writer.value(row, 10, "X")
        else:
            writer.value(row, 7, item.get("width_mm"))
            writer.value(row, 10, "X")
        writer.value(row, 11, item.get("height_mm"))
        pieces = [
            f"{_col(column)}{row}"
            for column in (5, 6, 7, 8, 9, 10, 11)
            if worksheet.cell(row=row, column=column).value is not None
        ]
        writer.formula(row, 13, "=" + "&".join(pieces), dimension_text(item))
    if context.designs:
        last = len(context.designs) + 1
        writer.formula(4, 3, f"=SUM(C2:C{last})",
                       sum(d.quantity for d in context.designs if d.quantity))
    for column in range(1, 13):
        worksheet.column_dimensions[_col(column)].width = 9
    worksheet.column_dimensions["M"].width = 22


# ---------------------------------------------------------------------------
# Cached values (formula results stored next to the formulas)
# ---------------------------------------------------------------------------

_CELL_RE = re.compile(
    r'<c r="(?P<ref>[A-Z]+[0-9]+)"(?P<attrs>[^>]*)>'
    r'(?P<inner><f[^>]*>.*?</f>)(?:<v>.*?</v>)?</c>',
    re.DOTALL,
)


def inject_cached_values(path: str | Path, values: dict[str, dict[str, Any]],
                         order: list[str] | None = None) -> None:
    """Store computed values next to the formulas written by this module.

    ``values`` maps sheet title -> ``{coordinate: value}``.  openpyxl cannot
    write a cached result for a formula cell, so the saved package is updated
    in place: each matching ``<c>`` element keeps its ``<f>`` and gains a
    ``<v>`` (with ``t="str"`` for text results).  Formula and value therefore
    agree in any reader, including ones that do not recalculate.

    ``order`` is the workbook's sheet order (``workbook.sheetnames``).  It is
    required for correctness when the caller varies which sheet is rendered
    first; without it the mapping falls back to ``values`` insertion order.
    """
    from xml.sax.saxutils import escape

    path = Path(path)
    if not values:
        return
    titles = list(order or values)
    with zipfile.ZipFile(path) as archive:
        entries = [(info, archive.read(info.filename)) for info in archive.infolist()]
    names = [info.filename for info, _ in entries]
    rewritten: list[tuple[zipfile.ZipInfo, bytes]] = []
    for info, data in entries:
        match = re.fullmatch(r"xl/worksheets/sheet(\d+)\.xml", info.filename)
        if not match:
            rewritten.append((info, data))
            continue
        index = int(match.group(1)) - 1
        if index < 0 or index >= len(titles):
            rewritten.append((info, data))
            continue
        if titles[index] not in values:
            rewritten.append((info, data))
            continue
        sheet_values = values[titles[index]]
        text = data.decode("utf-8")

        def replace(cell_match):
            ref = cell_match.group("ref")
            if ref not in sheet_values:
                return cell_match.group(0)
            value = sheet_values[ref]
            attrs = re.sub(r'\s+t="[^"]*"', "", cell_match.group("attrs"))
            inner = cell_match.group("inner")
            if isinstance(value, str):
                attrs += ' t="str"'
                rendered = f"<v>{escape(value)}</v>"
            else:
                rendered = f"<v>{value}</v>"
            return f'<c r="{ref}"{attrs}>{inner}{rendered}</c>'

        text = _CELL_RE.sub(replace, text)
        # openpyxl leaves an empty <v></v> on formula cells without a cached
        # result; Excel and LibreOffice read that as an empty value, which is
        # what we want, but keep the package canonical by dropping it.
        text = re.sub(r"(<f[^>]*>.*?</f>)<v></v>", r"\1", text, flags=re.DOTALL)
        rewritten.append((info, text.encode("utf-8")))

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for info, data in rewritten:
            archive.writestr(info, data)


def _sheet(workbook, title: str, *, first: bool = False):
    if title in workbook.sheetnames:
        return workbook[title]
    if first and workbook.worksheets and workbook.worksheets[0].title in {
        "Sheet"
    }:
        workbook.worksheets[0].title = title
        return workbook[title]
    return workbook.create_sheet(title)


def render_workbook(workbook, project: dict, result: dict, *,
                    mode: str = "draft", issued_on: date | None = None,
                    revision: str = DEFAULT_REVISION) -> Context:
    """Fill the template sheets (QT, BREAK DOWN, Sheet1) of ``workbook``.

    Other sheets (``DATA``) are left untouched; the caller renders them.
    ``revision`` selects the BREAK DOWN model: ``3`` (default) is the first
    draft component table that the QT reads cell by cell, ``2`` is the
    per-design column-block template.
    """
    context = build_context(project, result, mode=mode, issued_on=issued_on,
                            revision=revision)
    render_qt(_sheet(workbook, SHEET_QT, first=True), context)
    if context.draft_breakdown:
        render_breakdown_draft(_sheet(workbook, SHEET_BREAKDOWN), context)
    else:
        render_breakdown(_sheet(workbook, SHEET_BREAKDOWN), context)
    render_layout_sheet(_sheet(workbook, SHEET_LAYOUT), context)
    return context


def save_with_values(workbook, destination: Any, values: dict) -> Any:
    """Save ``workbook`` and store cached formula results in the same file."""
    import os
    import tempfile
    from pathlib import Path

    order = list(workbook.sheetnames)
    if hasattr(destination, "write"):
        with tempfile.TemporaryDirectory() as folder:
            temporary = Path(folder) / "qt.xlsx"
            workbook.save(str(temporary))
            inject_cached_values(str(temporary), values, order)
            destination.write(temporary.read_bytes())
        return destination

    path = Path(destination)
    if str(path.parent) not in ("", "."):
        path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent or ".")
    )
    os.close(descriptor)
    try:
        workbook.save(temporary)
        inject_cached_values(temporary, values, order)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return str(path)


def export(project: dict, result: dict, destination: Any, *,
           mode: str = "draft", issued_on: date | None = None,
           revision: str = DEFAULT_REVISION) -> Context:
    """Render QT + BREAK DOWN + Sheet1 into a new workbook and save it.

    :func:`pricing.export_workbook` is the supported entry point; it adds the
    ``DATA`` provenance sheet and applies the export gates before calling here.
    """
    from openpyxl import Workbook

    workbook = Workbook()
    context = render_workbook(workbook, project, result, mode=mode,
                              issued_on=issued_on, revision=revision)
    save_with_values(workbook, destination, context.formula_values)
    return context
