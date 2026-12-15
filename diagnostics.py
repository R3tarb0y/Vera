"""Field-level diagnostics for Daiken pricing blockers.

The pricing engine is intentionally strict: an item is only priced when every
component is explicit and approved.  That strictness is correct, but a blank
"blocked" total hides *why* each item is blocked and what single piece of data
would unlock it.  This module turns the live review payload into that answer.

Design rules
------------
* Read-only.  Nothing here writes to the database or approves a component.
* One root cause per field occurrence, from the fixed vocabulary below.  A
  generic "OCR failed" is never used when the source itself does not contain
  the value.
* Partial prices are shown separately as ``estimated_subtotal`` and are never
  called a quotation total.
* Completion defaults are explicit, item-scoped and require review/approval.
  A group default is only emitted when the source text names the exact value.

Public API
----------
``build_project_diagnostics(project, review, catalog_entries=None)``
    Return a JSON-safe diagnostic document for one project review.

``CAUSES`` / ``CAUSE_LABELS``
    The classification vocabulary used by the audit and the API.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

import references

try:  # pragma: no cover - import shape depends on how the server loads us
    import pricing as pricing_engine
except Exception:  # pragma: no cover
    pricing_engine = None

CAUSES = (
    "source_available_not_propagated",
    "extraction_failed",
    "absent_source",
    "catalog_rule_missing",
    "probable_field_mapping",
    "invalid_value",
    "approval_only",
    "date_unknown",
    "document_not_read",
    "date_invalid",
)

CAUSE_LABELS = {
    "source_available_not_propagated": "Ada di sumber, belum diteruskan ke item",
    "extraction_failed": "Gagal diekstrak dari sumber",
    "document_not_read": "Dokumen belum terbaca",
    "absent_source": "Tidak ada di sumber",
    "catalog_rule_missing": "Aturan/harga katalog belum mencakup",
    "probable_field_mapping": "Kemungkinan salah pemetaan field",
    "invalid_value": "Nilai di luar rentang katalog",
    "approval_only": "Perlu keputusan/approval, bukan data baru",
    "date_unknown": "Tanggal PO belum diketahui",
    "date_invalid": "Tanggal PO di luar masa berlaku katalog",
}

# Only these item fields have a real, validated PATCH/write path.  The frame,
# mikiri, cover and groove columns are persisted by ``_validate_item`` since
# the MOM review flow landed, so diagnostics may offer them as editable.
PERSISTED_ITEM_FIELDS = (
    "width_mm", "height_mm", "thickness_mm",
    "substrate", "core", "finishing", "scope",
    "frame_type", "frame_profile", "frame_thickness_mm", "frame_wall_mm",
    "frame_joint", "frame_scope", "mikiri_wall_mm", "mikiri_sides",
    "cover_length_mm", "cover_sides", "groove_lines",
    "panel_series", "design_type", "glass_specs", "louver_specs",
    "edging_material", "edging_type",
)
EDITABLE_FIELDS = {
    "item": PERSISTED_ITEM_FIELDS,
    "project": ("po_date",),
}

# A cause either stops the calculation itself, or only stops the final
# commercial decision after a complete price already exists.
FINAL_APPROVAL_CAUSES = frozenset({"approval_only"})

FIELD_LABELS = {
    "width_mm": "Lebar bukaan (mm)",
    "height_mm": "Tinggi bukaan (mm)",
    "thickness_mm": "Tebal pintu (mm)",
    "leaf_widths_mm": "Lebar daun sumber (mm)",
    "substrate": "Substrat panel",
    "core": "Konstruksi inti",
    "finishing": "Finishing",
    "scope": "Lingkup",
    "frame_type": "Jenis kusen",
    "kusen_spec": "Spesifikasi kusen (profil + dinding)",
    "frame_profile": "Profil kusen",
    "frame_thickness_mm": "Tebal kusen (mm)",
    "frame_wall_mm": "Tebal dinding kusen (mm)",
    "frame_joint": "Sambungan kusen",
    "frame_scope": "Lingkup kusen",
    "mikiri_wall_mm": "Tebal dinding mikiri (mm)",
    "mikiri_sides": "Sisi mikiri",
    "cover_length_mm": "Panjang cover (mm)",
    "cover_sides": "Sisi cover",
    "groove_lines": "Jumlah alur",
    "panel_series": "Finishing / seri panel",
    "design_type": "Design pintu",
    "glass_specs": "Glass — geometri",
    "louver_specs": "Louver — geometri",
    "edging_material": "Edging — material",
    "edging_type": "Edging — tipe",
    "wall_mm": "Tebal dinding (mm)",
    "quantity": "Jumlah",
    "quantity_unit": "Satuan jumlah",
    "po_date": "Tanggal PO",
    "af_quantity": "Jumlah acuan AF",
    "items": "Item proyek",
    "documents": "Dokumen sumber",
    "louver": "Louver/ventilasi",
}

PANEL_FIELDS = ("width_mm", "height_mm", "thickness_mm", "leaf_widths_mm", "substrate")
CORE_FIELDS = ("core",)
FRAME_FIELDS = ("frame_type", "frame_thickness_mm", "frame_wall_mm")

FIELD_INPUTS = {
    "width_mm": {"type": "number", "unit": "mm", "step": 1},
    "height_mm": {"type": "number", "unit": "mm", "step": 1},
    "thickness_mm": {"type": "number", "unit": "mm", "step": 1},
    "leaf_widths_mm": {"type": "readonly", "unit": "mm"},
    "substrate": {"type": "select", "options": ["MDF", "HMR", "Plywood"]},
    "core": {
        "type": "select",
        "options": [
            "Hollow Core",
            "Composite Mix Core",
            "PB Core",
            "Paper Honeycomb",
            "MDF Honeycomb",
            "Wooden Core",
            "Rockwool",
            "Wooden Core + Rubber Soundproof",
            "PB Core + Rubber Soundproof",
        ],
    },
    "frame_type": {
        "type": "select",
        "options": ["waku", "adumanis", "tanpa_kusen"],
    },
    "kusen_spec": {
        "type": "group",
        "fields": [
            {"field": "frame_type", "label": "Jenis kusen",
             "input": {"type": "select", "options": ["waku", "adumanis", "tanpa_kusen"]}},
            {"field": "frame_thickness_mm", "label": "Profil",
             "input": {"type": "select", "options": [25, 36], "unit": "mm"}},
            {"field": "frame_wall_mm", "label": "Dinding",
             "input": {"type": "select", "options": [90, 120, 150], "unit": "mm"}},
        ],
    },
    "frame_profile": {"type": "text"},
    "frame_thickness_mm": {"type": "select", "options": [25, 36]},
    "frame_wall_mm": {"type": "number", "unit": "mm", "step": 1},
    "frame_joint": {"type": "text"},
    "frame_scope": {"type": "select", "options": ["include", "exclude", "unknown"]},
    "mikiri_wall_mm": {"type": "select", "options": [150, 180, 210]},
    "mikiri_sides": {"type": "select", "options": ["1 sisi", "2 sisi"]},
    "cover_length_mm": {"type": "select", "options": [1499, 2000, 2400]},
    "cover_sides": {"type": "select", "options": ["1 sisi", "2 sisi"]},
    "groove_lines": {"type": "number", "step": 1},
    "panel_series": {"type": "select", "options": ["Premiere", "Luxure", "Luxure Diamond"]},
    "design_type": {"type": "select", "options": ["plain", "grooveline", "glass", "louver", "mixed"]},
    "glass_specs": {"type": "spec_list", "unit": "mm"},
    "louver_specs": {"type": "spec_list", "unit": "mm"},
    "edging_material": {"type": "select", "options": ["PVC", "ABS", "Aluminium", "none"]},
    "edging_type": {"type": "select", "options": ["standard", "custom", "none"]},
    "wall_mm": {"type": "number", "unit": "mm", "step": 1},
    "po_date": {"type": "date", "format": "YYYY-MM-DD"},
    "louver": {"type": "number", "unit": "m2"},
}

EXTRA_DATA = {
    "width_mm": "Masukkan lebar bukaan per tipe pintu (mm). Untuk bukaan >1050 mm, sertakan juga lebar tiap daun.",
    "height_mm": "Masukkan tinggi bukaan per tipe pintu (mm). Katalog panel 2027 hanya sampai H2430; H>2430 perlu rate oversize tertulis.",
    "thickness_mm": "Masukkan tebal aktual pintu (mm). Tabel panel 9.1/9.2 hanya t40; tebal lain perlu rate tertulis dari supplier.",
    "leaf_widths_mm": "Lebar daun sumber dipertahankan apa adanya dari sumber; tidak diisi manual di sini. Bukaan >1050 mm tidak boleh dipecah otomatis.",
    "substrate": "Pilih substrat panel per tipe pintu: MDF, HMR atau PLYWOOD. Jangan memakai satu default untuk semua tipe bila AF menyebut beberapa pilihan.",
    "core": "Pilih konstruksi inti sesuai katalog 9.3: Paper Honeycomb, MDF Honeycomb, PB Core, Wooden Core, Rockwool, atau varian komposit. Ringkasan gabungan seperti 'FullCore & Honeycomb' harus dipetakan ke satu konstruksi per tipe.",
    "frame_type": "Pilih jenis kusen: waku, adumanis atau tanpa_kusen. Bagian 10 memakai kode dan harga berbeda.",
    "kusen_spec": "Satu tindakan untuk tiga field kusen: jenis (waku/adumanis), profil 25/36 mm, dan tebal dinding W90/W120/W150. Tidak wajib bila lingkup kusen memang tidak termasuk.",
    "frame_thickness_mm": "Tentukan tebal kusen 25 mm atau 36 mm.",
    "frame_wall_mm": "Ukur tebal dinding untuk memilih kode kusen W90/W120/W150.",
    "mikiri_wall_mm": "Pilih tebal dinding mikiri 150, 180 atau 210 mm.",
    "mikiri_sides": "Pilih 1 sisi atau 2 sisi sesuai gambar.",
    "cover_length_mm": "Pilih panjang cover 1499, 2000 atau 2400 mm.",
    "cover_sides": "Pilih 1 sisi atau 2 sisi sesuai gambar.",
    "groove_lines": "Isi jumlah alur bila gambar mencantumkannya.",
    "panel_series": "Pilih Daiken Premiere, Daiken Luxure, atau Daiken Luxure Diamond sesuai Item quotation B5:B7. Jangan menyalin teks finishing permukaan.",
    "design_type": "Pilih Plain secara eksplisit bila tanpa design khusus. Kosong berarti belum diketahui, bukan plain.",
    "glass_specs": "Isi lebar x tinggi x jumlah per pane. Katalog 9.4 dihargai per m² as set; tanpa geometri tidak ada harga.",
    "louver_specs": "Isi lebar x tinggi x jumlah per pane. Katalog 9.4 dihargai per m² as set; tanpa geometri tidak ada harga.",
    "edging_material": "Pilih material edging eksplisit. Katalog 2027 belum memuat baris harga edging.",
    "edging_type": "Pilih None hanya bila memang tanpa edging; kosong tidak pernah dianggap None.",
    "po_date": "Isi tanggal PO (YYYY-MM-DD). Katalog 2027 valid menurut tanggal PO 1 Jan - 31 Des 2027.",
    "louver": "Masukkan luas louver (m2) per daun. Katalog 9.4 memakai the catalog louver rate/m2; tidak ada role otomatis untuk louver.",
    "af_quantity": "Rekonsiliasi jumlah AF dengan jumlah item. Jangan menyamakan SET dan UNIT tanpa alokasi per tipe.",
}


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _positive(value: Any) -> float | None:
    number = _safe_float(value)
    return number if number is not None and number > 0 else None


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"))


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _code(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper().replace("’", "'")


def _item_value(item: dict, field: str) -> Any:
    reading = item.get("reading") if isinstance(item.get("reading"), dict) else {}
    values = reading.get("values") if isinstance(reading.get("values"), dict) else {}
    if field in values:
        return values.get(field)
    return item.get(field)


def _blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    if isinstance(value, (list, tuple, dict)) and not value:
        return True
    return False


def _af(item: dict) -> dict:
    return item.get("af") if isinstance(item.get("af"), dict) else {}


def _has_af(item: dict) -> bool:
    """AF is optional supplementary evidence; an empty ``af`` object is absent.

    A bare ``{}`` (the item default) must not be described as an AF source nor
    produce AF evidence rows, otherwise a project without AF looks like one
    whose AF failed to name a value.
    """
    af = _af(item)
    if not af:
        return False
    return bool(
        af.get("source_file")
        or af.get("document_id")
        or af.get("applicability")
        or af.get("defaults")
        or af.get("field_evidence")
        or af.get("evidence")
    )


def _evidence(kind: str, source_file: Any, page: Any, excerpt: Any = None,
              bbox: Any = None, note: Any = None) -> dict:
    value = {
        "kind": kind,
        "source_file": source_file,
        "page": page,
        "excerpt": excerpt,
        "bbox": bbox,
    }
    if note:
        value["note"] = note
    return value


def _af_evidence(item: dict, field: str | None = None,
                 excerpt: str | None = None) -> dict:
    if not _has_af(item):
        # No AF on this item: do not emit a phantom AF evidence row.
        return {}
    af = _af(item)
    field_evidence = af.get("field_evidence") if isinstance(af.get("field_evidence"), dict) else {}
    source = field_evidence.get(field) if field else None
    source = source if isinstance(source, dict) else {}
    evidence = af.get("evidence") if isinstance(af.get("evidence"), dict) else {}
    return _evidence(
        "af",
        af.get("source_file"),
        source.get("page") or af.get("page") or evidence.get("page"),
        excerpt or source.get("excerpt") or af.get("evidence") or evidence.get("excerpt"),
        source.get("bbox") or evidence.get("bbox"),
        source.get("section") or af.get("section"),
    )


def _drawing_evidence(item: dict) -> dict:
    evidence = item.get("evidence") if isinstance(item.get("evidence"), dict) else {}
    dimensions = item.get("source_dimensions") if isinstance(item.get("source_dimensions"), dict) else {}
    source = dimensions.get("source") if isinstance(dimensions.get("source"), dict) else {}
    return _evidence(
        "drawing",
        evidence.get("file") or source.get("file") or (item.get("source") or {}).get("file"),
        evidence.get("page") or source.get("page") or (item.get("source") or {}).get("page"),
        evidence.get("excerpt") or dimensions.get("dimension_title") or dimensions.get("dimension_note"),
        evidence.get("bbox") or source.get("bbox"),
        dimensions.get("dimension_note"),
    )


def _drawing_document(review: dict) -> dict:
    for document in review.get("documents") or []:
        if isinstance(document, dict) and str(document.get("role") or "") == "drawing":
            return document
    return {}


def _af_document(review: dict) -> dict:
    for document in review.get("documents") or []:
        if isinstance(document, dict) and str(document.get("role") or "") == "af":
            return document
    return {}


def _document_unreadable(review: dict) -> list[dict]:
    found = []
    for document in review.get("documents") or []:
        if not isinstance(document, dict):
            continue
        reading = document.get("reading") if isinstance(document.get("reading"), dict) else {}
        if reading.get("status") in ("unreadable", "error"):
            found.append({
                "document_id": document.get("id"),
                "name": document.get("name"),
                "status": reading.get("status"),
                "warnings": list(reading.get("warnings") or document.get("extraction_warnings") or []),
            })
    return found


def _document_pending(review: dict) -> list[dict]:
    """Documents whose reading status is unknown or not run yet.

    An unknown OCR state is *belum terbaca* — it is not evidence that the
    value is absent from the source, so it must not be labelled
    ``absent_source``.
    """
    found = []
    for document in review.get("documents") or []:
        if not isinstance(document, dict):
            continue
        reading = document.get("reading") if isinstance(document.get("reading"), dict) else {}
        status = reading.get("status")
        if status in ("ok", "partial", "unreadable", "error"):
            continue
        found.append({
            "document_id": document.get("id"),
            "name": document.get("name"),
            "status": status or "belum_terbaca",
            "warnings": list(reading.get("warnings") or document.get("extraction_warnings") or []),
        })
    return found


def _is_af_excluded(item: dict) -> bool:
    af = _af(item)
    return str(af.get("applicability") or "").strip().casefold() == "excluded"


def _special_mapping(item: dict) -> dict[str, dict]:
    """Parse ``D1 = FULL CORE & PW; D8,... = HONEYCOMB & MDF``."""
    af = _af(item)
    special = af.get("special_request")
    if not isinstance(special, str) or not special.strip() or special.strip().casefold() == "blank":
        return {}
    mapping: dict[str, dict] = {}
    for segment in re.split(r"[;\n]+", special):
        if "=" not in segment:
            continue
        left, right = segment.split("=", 1)
        right_upper = right.upper()
        value: dict[str, Any] = {"raw": segment.strip()}
        if "PW" in right_upper or "PLYWOOD" in right_upper:
            value["substrate"] = "PLYWOOD"
        elif "HMR" in right_upper:
            value["substrate"] = "HMR"
        elif "MDF" in right_upper:
            value["substrate"] = "MDF"
        if "HONEYCOMB" in right_upper:
            value["core"] = "Honeycomb"
        if "FULL CORE" in right_upper or "FULLCORE" in right_upper:
            value["core"] = "FullCore" if "HONEYCOMB" not in right_upper else "FullCore & Honeycomb"
        for raw_code in re.findall(r"([A-Z]{1,3}\.?\d+'?)", left.upper()):
            mapping[_code(raw_code)] = value
    return mapping


def _mapping_for(item: dict) -> dict:
    return _special_mapping(item).get(_code(item.get("code")), {})


def _frame_requested(item: dict) -> bool:
    if str(item.get("frame_scope") or "").strip().casefold() == "exclude":
        return False
    if not _blank(item.get("frame_type")):
        return True
    text = " ".join(str(item.get(field) or "") for field in ("scope", "description")).casefold()
    return any(token in text for token in ("kusen", "frame", "waku"))


def _including_reference(estimate: dict) -> float | None:
    """Estimated subtotal plus reference-only rows (e.g. oversize panel).

    ``estimated_total_subtotal`` deliberately sums only applicable components;
    a component priced but not applicable stays visible in the reference
    subtotal.  Diagnostics reports their sum as "including unverified".
    """
    total = None
    for key in ("estimated_total_subtotal", "reference_total_subtotal"):
        value = estimate.get(key)
        if value is None:
            continue
        total = (total or 0.0) + float(value)
    return total


def _panel_entry_facts(catalog_entries: Iterable[dict] | None) -> dict:
    panels: dict[str, dict] = {}
    max_width = 0
    max_height = 0
    max_label = None
    for entry in catalog_entries or []:
        if not isinstance(entry, dict) or entry.get("category") != "panel":
            continue
        attributes = entry.get("attributes") if isinstance(entry.get("attributes"), dict) else {}
        dimensions = attributes.get("dimensions_mm") if isinstance(attributes.get("dimensions_mm"), dict) else {}
        width = _positive(dimensions.get("width_mm"))
        height = _positive(dimensions.get("height_mm"))
        if width is None or height is None:
            continue
        panels[str(entry.get("id"))] = {
            "id": entry.get("id"),
            "label": entry.get("label"),
            "width_mm": width,
            "height_mm": height,
            "rate": entry.get("rate"),
            "section": entry.get("section"),
            "page": entry.get("page"),
            "series": attributes.get("series"),
            "substrate": attributes.get("substrate"),
            "thickness_mm": attributes.get("thickness_mm"),
        }
        if width > max_width:
            max_width = width
        if height > max_height:
            max_height = height
        if width >= max_width and height >= max_height:
            max_label = entry.get("label")
    core = {}
    louver = None
    for entry in catalog_entries or []:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label") or "").upper()
        if entry.get("category") == "core_addon":
            if "PAPER" in label:
                core["paper"] = entry
            elif "MDF" in label:
                core["mdf"] = entry
            elif "PARTICLE" in label:
                core["particle"] = entry
            elif "WOODEN" in label:
                core["wooden"] = entry
        if entry.get("category") == "additional" and "LOUVER" in label:
            louver = entry
    return {
        "panels": panels,
        "max_width_mm": max_width or None,
        "max_height_mm": max_height or None,
        "max_label": max_label,
        "core": core,
        "louver": louver,
    }


def _core_addon_rates(facts: dict) -> dict:
    output = {}
    for key, entry in (facts.get("core") or {}).items():
        output[key] = {
            "entry_id": entry.get("id"),
            "label": entry.get("label"),
            "rate": entry.get("rate"),
            "unit": entry.get("unit"),
            "section": entry.get("section"),
            "page": entry.get("page"),
        }
    return output


def _thickness_min_from_af(item: dict) -> float | None:
    af = _af(item)
    texts = []
    for key in ("special_request", "evidence"):
        value = af.get(key)
        if isinstance(value, str):
            texts.append(value)
    for clause in af.get("clauses") or []:
        texts.append(str(clause))
    for text in texts:
        match = re.search(r"\bT\s*Pintu\s*(?:min\.?|minimum)?\s*(\d{2,3})\s*mm", text, re.I)
        if match:
            return float(match.group(1))
        match = re.search(r"\bT\s*[:=]\s*(\d{2,3})\s*mm", text, re.I)
        if match:
            return float(match.group(1))
    return None


def _gap(field: str, cause: str, *, role: str | None = None, code: str | None = None,
         message: str | None = None, why: str | None = None,
         evidence: list[dict] | None = None, extra_data: str | None = None,
         current: Any = None, suggested: Any = None,
         requires_approval: bool | None = None,
         catalog_reference: dict | None = None,
         scope: str = "item", group: str | None = None,
         stage: str | None = None) -> dict:
    if cause not in CAUSES:
        cause = "approval_only"
    reason = why or message or CAUSE_LABELS[cause]
    editable = field in EDITABLE_FIELDS.get(scope, ())
    stage = stage or ("final_approval" if cause in FINAL_APPROVAL_CAUSES else "calculation")
    return {
        "field": field,
        "group": group or None,
        "label": FIELD_LABELS.get(field, field),
        "cause": cause,
        "cause_label": CAUSE_LABELS[cause],
        "stage": stage,
        "scope": scope,
        "editable": editable,
        "action": (
            "Isi/koreksi field ini lalu hitung ulang otomatis." if editable else
            "Perlu keputusan estimator atau tatapan komponen katalog; bukan field item yang tersimpan."
        ),
        "role": role,
        "code": code,
        "message": message or reason,
        "why": reason,
        "evidence": [entry for entry in (evidence or []) if entry],
        "extra_data": extra_data or EXTRA_DATA.get(field),
        "current_value": current,
        "suggested_value": suggested,
        "requires_approval": bool(requires_approval) if requires_approval is not None else cause in (
            "approval_only", "source_available_not_propagated"
        ),
        "input": FIELD_INPUTS.get(field),
        "catalog_reference": catalog_reference,
    }


def _af_blank_caveat(item: dict, needle: str) -> str | None:
    af = _af(item)
    for text in list(af.get("caveats") or []) + list(af.get("warnings") or []):
        if needle.casefold() in str(text).casefold():
            return str(text)
    return None


def _drawing_evidence_for_missing(review: dict, item: dict) -> list[dict]:
    evidence = [_drawing_evidence(item)]
    drawing = _drawing_document(review)
    if drawing:
        evidence.append(_evidence(
            "drawing_document",
            drawing.get("name"),
            drawing.get("pages"),
            "; ".join((drawing.get("extraction_warnings") or [])[:2]) or None,
            note="Pembacaan dokumen gambar: %s" % (drawing.get("reading", {}).get("status")
                                                   or "tidak diketahui"),
        ))
    return evidence


def _missing_field_gap(item: dict, review: dict, field: str,
                       facts: dict) -> dict | None:
    value = _item_value(item, field)
    mapping = _mapping_for(item)
    has_af = _has_af(item)
    af_and_drawing = "AF dan gambar" if has_af else "Gambar"
    af_or_drawing = "AF atau gambar" if has_af else "Gambar"
    if field == "width_mm" or field == "height_mm":
        dimensions = item.get("source_dimensions") if isinstance(item.get("source_dimensions"), dict) else {}
        if not _blank(dimensions.get(field)):
            return _gap(
                field, "source_available_not_propagated", role="panel",
                why="Ukuran ada di source_dimensions tetapi field item kosong.",
                evidence=[_drawing_evidence(item)],
                current=value, suggested=dimensions.get(field),
            )
        unreadable = _document_unreadable(review)
        pending = _document_pending(review)
        if unreadable:
            cause = "extraction_failed"
            why = "Dokumen gambar tidak terbaca, sehingga ukuran belum bisa diambil."
            evidence = _drawing_evidence_for_missing(review, item)
        elif pending:
            cause = "document_not_read"
            why = (
                "Dokumen gambar belum terbaca (status: %s), sehingga ukuran belum bisa "
                "dinilai ada atau tidak di sumber. Ini bukan 'tidak ada sumber'."
                % ", ".join(str(entry["status"]) for entry in pending[:2])
            )
            evidence = _drawing_evidence_for_missing(review, item) + [
                _evidence("document", entry["name"], None,
                          (entry.get("warnings") or [None])[0],
                          note="Status pembacaan: %s" % entry["status"])
                for entry in pending
            ]
        else:
            cause = "absent_source"
            why = (
                "Jadwal gambar hanya memuat kode dan jumlah; tidak ada pasangan lebar x tinggi "
                "per tipe yang dapat dibaca dari lapisan teks gambar."
            )
            evidence = _drawing_evidence_for_missing(review, item)
        return _gap(
            field, cause, role="panel", why=why,
            evidence=evidence,
            current=value,
        )
    if field == "thickness_mm":
        minimum = _thickness_min_from_af(item)
        caveat = _af_blank_caveat(item, "substrat") or _af_blank_caveat(item, "tebal")
        why = "%s tidak menulis tebal pintu; katalog panel 9.1/9.2 hanya memuat t40." % af_and_drawing
        if minimum is not None:
            why = (
                "AF hanya menulis tebal minimum %g mm, bukan tebal aktual; katalog panel "
                "9.1/9.2 tidak memuat baris t%g." % (minimum, minimum)
            )
        return _gap(
            field, "absent_source", role="panel", why=why,
            evidence=[_af_evidence(item), _drawing_evidence(item)],
            current=value,
            catalog_reference={"section": "9.1/9.2", "thickness_mm": 40,
                               "note": "Hanya t40; T35-T55 bagian 13 lewat permintaan tertulis."},
        )
    if field == "leaf_widths_mm":
        return _gap(
            field, "approval_only", role="panel",
            why="Lebar daun sumber hanya ditampilkan; koreksi geometri daun harus mengikuti sumber, bukan input manual.",
            evidence=[_drawing_evidence(item)],
            suggested=value, requires_approval=True,
            catalog_reference={"single_leaf_max_mm": 1050},
        )
    if field == "substrate":
        if mapping.get("substrate"):
            return _gap(
                field, "source_available_not_propagated", role="panel",
                why="AF menyebut substrat untuk kode ini, tetapi nilainya belum diteruskan ke item.",
                evidence=[_af_evidence(item, excerpt=mapping.get("raw"))],
                suggested=mapping.get("substrate"), requires_approval=True,
            )
        defaults = _af(item).get("defaults") if isinstance(_af(item).get("defaults"), dict) else {}
        if defaults.get("substrate") and not value:
            return _gap(
                field, "source_available_not_propagated", role="panel",
                why="AF memiliki substrate default tetapi item belum menerimanya.",
                evidence=[_af_evidence(item, field="substrate")],
                suggested=defaults.get("substrate"), requires_approval=True,
            )
        caveat = _af_blank_caveat(item, "substrat")
        if caveat:
            why = caveat
        elif has_af:
            why = "AF tidak menyebut substrat panel (MDF/HMR/PLYWOOD); nilai tidak boleh ditebak."
        else:
            why = ("Gambar kerja tidak menyebut substrat panel (MDF/HMR/PLYWOOD); "
                   "nilai tidak boleh ditebak.")
        return _gap(
            field, "absent_source", role="panel",
            why=why,
            evidence=[_af_evidence(item), _drawing_evidence(item)],
            current=value,
        )
    if field == "core":
        if mapping.get("core"):
            return _gap(
                field, "source_available_not_propagated", role="core",
                why="AF special request menyebut konstruksi inti untuk kode ini, tetapi item belum menerimanya.",
                evidence=[_af_evidence(item, excerpt=mapping.get("raw"))],
                suggested=mapping.get("core"), requires_approval=True,
            )
        text = str(value or "").casefold()
        if "fullcore" in text and "honeycomb" in text:
            return _gap(
                field, "catalog_rule_missing", role="core",
                why="'FullCore & Honeycomb' adalah dua konstruksi; bagian 9.3 tidak punya satu baris harga gabungan.",
                evidence=[_af_evidence(item)],
                catalog_reference={"section": "9.3", "rates": _core_addon_rates(facts)},
            )
        if "honeycomb" in text:
            return _gap(
                field, "approval_only", role="core",
                why="Core hanya menyebut 'Honeycomb'; bagian 9.3 memisahkan PAPER-Honeycomb and MDF-Honeycomb at their catalog rates.",
                evidence=[_af_evidence(item)],
                catalog_reference={"section": "9.3", "rates": _core_addon_rates(facts)},
            )
        return _gap(
            field, "absent_source", role="core",
            why=("Konstruksi inti tidak tertulis di AF maupun gambar." if has_af
                 else "Konstruksi inti belum diisi dan tidak tertulis di gambar kerja."),
            evidence=[_af_evidence(item), _drawing_evidence(item)],
            current=value,
        )
    if field == "frame_type":
        return _gap(
            field, "absent_source", role="frame", group="kusen_spec",
            stage="final_approval", requires_approval=True,
            why="Lingkup menyebut kusen, tetapi jenis swing/sliding tidak tertulis di AF atau gambar.",
            evidence=[_af_evidence(item, field="scope"), _drawing_evidence(item)],
        )
    if field == "frame_thickness_mm":
        return _gap(
            field, "absent_source", role="frame", group="kusen_spec",
            stage="final_approval", requires_approval=True,
            why="%s tidak menulis tebal kusen 25/36 mm." % af_or_drawing,
            evidence=[_af_evidence(item), _drawing_evidence(item)],
        )
    if field == "frame_wall_mm":
        return _gap(
            field, "absent_source", role="frame", group="kusen_spec",
            stage="final_approval", requires_approval=True,
            why="%s tidak menulis tebal dinding untuk kode W90/W120/W150." % af_or_drawing,
            evidence=[_af_evidence(item), _drawing_evidence(item)],
        )
    if field == "mikiri_wall_mm":
        return _gap(
            field, "absent_source", role="mikiri",
            why="%s tidak menulis tebal dinding mikiri 150/180/210 mm." % af_or_drawing,
            evidence=[_af_evidence(item), _drawing_evidence(item)],
        )
    if field == "cover_length_mm":
        return _gap(
            field, "absent_source", role="cover",
            why="Panjang cover 1499/2000/2400 mm tidak tertulis di AF atau gambar.",
            evidence=[_af_evidence(item), _drawing_evidence(item)],
        )
    if field == "louver":
        return _gap(
            field, "catalog_rule_missing",
            why="Louver terlihat di gambar tetapi luasnya tidak dinyatakan; belum ada role/proposal louver otomatis.",
            evidence=[_drawing_evidence(item)],
            catalog_reference={"section": "9.4", "entry": facts.get("louver")},
        )
    return None


def _blocker_cause(item: dict, field: str, code: str) -> tuple[str, str | None]:
    mapping = _mapping_for(item)
    if code == "leaf_vs_opening":
        if _positive(_item_value(item, "width_mm")) is None:
            return "absent_source", "Lebar bukaan belum ada, sehingga jumlah/lebar daun tidak dapat ditentukan."
        return "approval_only", "Jumlah/lebar daun belum eksplisit; ini keputusan konfigurasi, bukan data katalog."
    if code in ("size_out_of_table", "thickness_not_in_table",
                "substrate_unsupported", "no_catalog_entry", "entry_needs_review",
                "rate_unresolved", "entry_not_extracted"):
        return "catalog_rule_missing", None
    if code == "thickness_probable_field_mapping":
        return "probable_field_mapping", None
    if code == "validity":
        return "date_unknown", None
    if code == "missing_spec" and field == "substrate":
        if mapping.get("substrate"):
            return "source_available_not_propagated", "AF menyebut substrat kode ini; item belum menerimanya."
        return "absent_source", None
    if code == "missing_spec" and field == "thickness_mm":
        return "absent_source", None
    if code in ("frame_spec_missing", "frame_wall_unknown"):
        return "absent_source", None
    if code == "core_honeycomb_type_unknown":
        return "approval_only", None
    if code == "core_composite_not_in_table":
        return "approval_only", "AF menulis ringkasan 'FullCore & Honeycomb'; kode ini perlu dipetakan ke satu konstruksi per tipe."
    if code in ("missing_dimensions", "missing_quantity"):
        return "absent_source", None
    if code == "series_unknown":
        return "absent_source", None
    return "approval_only", None


def _thickness_issue(item: dict) -> dict | None:
    """Classify an implausible door thickness without rewriting it.

    The legacy rows stored the opening width (850/920/750/1200 mm) in
    ``thickness_mm``.  That is a field-mapping/data-edit symptom, not an
    oversize panel request, and it must never be silently replaced by 40 mm.
    """
    thickness = _positive(_item_value(item, "thickness_mm"))
    if thickness is None or references.door_thickness_in_range(thickness):
        return None
    width = _positive(_item_value(item, "width_mm"))
    leaves = _item_value(item, "leaf_widths_mm")
    leaf_values = [value for value in (
        _positive(entry) for entry in leaves
    ) if value] if isinstance(leaves, list) else []
    matches = []
    if width is not None and abs(thickness - width) < 0.01:
        matches.append("lebar bukaan")
    if any(abs(thickness - leaf) < 0.01 for leaf in leaf_values):
        matches.append("lebar daun")
    return {"value": thickness, "matches": matches}


def _blocker_gap(item: dict, review: dict, role: str, blocker: dict, facts: dict,
                 proposal: dict | None = None) -> dict | None:
    field = blocker.get("field")
    if not field:
        field = {
            "panel": "width_mm", "core": "core", "frame": "frame_type",
            "finish": "finishing", "mikiri": "mikiri_wall_mm",
            "cover": "cover_length_mm", "grooving": "leaf_widths_mm",
        }.get(role)
    if not field:
        return None
    code = blocker.get("code") or "unknown"
    cause, why = _blocker_cause(item, field, code)
    if code == "validity":
        validity = proposal.get("validity") if isinstance(proposal, dict) else {}
        if isinstance(validity, dict) and validity.get("status") == "not_applicable":
            cause = "date_invalid"
            why = "Tanggal PO berada di luar masa berlaku katalog; pilih PO dalam periode atau minta rate lain."
            field = "po_date"
    if field == "substrate" and cause == "source_available_not_propagated":
        suggested = _mapping_for(item).get("substrate")
    else:
        suggested = None
    reference = None
    if code == "size_out_of_table":
        width = _positive(_item_value(item, "width_mm"))
        height = _positive(_item_value(item, "height_mm"))
        if facts.get("max_height_mm") and height and height > facts["max_height_mm"]:
            field = "height_mm"
        elif facts.get("max_width_mm") and width and width > facts["max_width_mm"]:
            field = "width_mm"
        reference = {
            "max_width_mm": facts.get("max_width_mm"),
            "max_height_mm": facts.get("max_height_mm"),
            "max_label": facts.get("max_label"),
        }
    if code in ("thickness_not_in_table", "core_composite_not_in_table",
                "core_honeycomb_type_unknown"):
        reference = {"section": "9.1/9.2/9.3", "rates": _core_addon_rates(facts)}
    issue = _thickness_issue(item)
    if issue and role == "panel" and code in (
            "thickness_not_in_table", "size_out_of_table", "no_catalog_entry",
            "thickness_probable_field_mapping"):
        # ``_rule_gaps`` owns the single thickness diagnosis (field-mapping
        # when the value matches a width, out-of-range otherwise).  Emitting a
        # second blocker row here would double-count the same field.
        return None
    return _gap(
        field, cause, role=role, code=code,
        group="kusen_spec" if role == "frame" and field in FRAME_FIELDS else None,
        message=blocker.get("message"), why=why or blocker.get("message"),
        evidence=[_af_evidence(item), _drawing_evidence(item)],
        current=_item_value(item, field), suggested=suggested,
        catalog_reference=reference,
    )


def _rule_gaps(item: dict, facts: dict) -> list[dict]:
    gaps = []
    width = _positive(_item_value(item, "width_mm"))
    height = _positive(_item_value(item, "height_mm"))
    if height and facts.get("max_height_mm") and height > facts["max_height_mm"]:
        gaps.append(_gap(
            "height_mm", "catalog_rule_missing", role="panel",
            code="size_out_of_table",
            message="Tinggi %.0f mm melebihi panel katalog terbesar %.0f mm; tidak ada rate oversize di tabel." % (
                height, facts["max_height_mm"]),
            why="Bagian 13 mengizinkan sampai H2950 mm hanya melalui permintaan tertulis; harga tabel tidak tersedia.",
            evidence=[_drawing_evidence(item)],
            current=height,
            extra_data=(
                "Konfirmasi tebal dan ukuran produksi lalu minta rate tertulis. Bagian 13 "
                "menyebut maksimum pintu swing W1300 × H2950 mm dengan T&C; "
                "bagian 14 mensyaratkan permintaan dan konfirmasi tertulis. "
                "Katalog 2027 tidak memberikan formula atau persentase oversize."
            ),
            catalog_reference={"max_width_mm": facts.get("max_width_mm"),
                               "max_height_mm": facts.get("max_height_mm"),
                               "max_label": facts.get("max_label"),
                               "special_size_reference": "Bagian 13: swing maksimum W1300 × H2950 mm (T&C); bagian 14: permintaan dan konfirmasi tertulis; tarif khusus belum tersedia"},
        ))
    elif width and facts.get("max_width_mm") and width > facts["max_width_mm"]:
        gaps.append(_gap(
            "width_mm", "catalog_rule_missing", role="panel",
            code="size_out_of_table",
            message="Lebar %.0f mm melebihi panel katalog terbesar %.0f mm; tidak ada rate oversize di tabel." % (
                width, facts["max_width_mm"]),
            evidence=[_drawing_evidence(item)],
            current=width,
            catalog_reference={"max_width_mm": facts.get("max_width_mm"),
                               "max_height_mm": facts.get("max_height_mm")},
        ))
    thickness = _positive(_item_value(item, "thickness_mm"))
    issue = _thickness_issue(item)
    if issue and issue["matches"]:
        gaps.append(_gap(
            "thickness_mm", "probable_field_mapping", role="panel",
            code="thickness_probable_field_mapping",
            message=(
                "Tebal pintu tercatat %.0f mm, sama dengan %s; nilai ini di luar "
                "rentang katalog T35–T55 mm dan tampak sebagai salah pemetaan field."
                % (issue["value"], " dan ".join(issue["matches"]))
            ),
            why=(
                "Periksa ulang pemetaan kolom tebal pada item ini. Jangan mengganti ke 40 mm "
                "atau memakai tarif oversize tanpa bukti dari gambar/AF; koreksi hanya boleh "
                "dari nilai yang tercatat di sumber."
            ),
            evidence=[_drawing_evidence(item)],
            current=issue["value"],
            extra_data=(
                "Rentang katalog T35–T55 mm; t40 adalah satu-satunya rate panel tercetak. "
                "Koreksi manual harus disertai bukti sumber dan tercatat di audit."
            ),
            catalog_reference={"section": "13", "allowed_range_mm": [
                references.DOOR_THICKNESS_MIN_MM, references.DOOR_THICKNESS_MAX_MM]},
        ))
    elif issue:
        gaps.append(_gap(
            "thickness_mm", "invalid_value", role="panel",
            code="thickness_out_of_range",
            message=(
                "Tebal pintu %.0f mm di luar rentang katalog T35–T55 mm; tidak ada "
                "tarif panel T35–T55 yang boleh dipakai tanpa rate tertulis."
                % issue["value"]
            ),
            why=(
                "Nilai tebal di luar rentang katalog yang diakui dan tidak cocok dengan "
                "lebar bukaan/daun, sehingga bukan bukti salah pemetaan. Jangan mengganti "
                "ke 40 mm; koreksi hanya boleh dari nilai yang tercatat di sumber."
            ),
            evidence=[_drawing_evidence(item)],
            current=issue["value"],
            extra_data=(
                "Rentang katalog T35–T55 mm; t40 adalah satu-satunya rate panel tercetak. "
                "Nilai di luar rentang memerlukan konfirmasi sumber dan rate tertulis."
            ),
            catalog_reference={"section": "13", "allowed_range_mm": [
                references.DOOR_THICKNESS_MIN_MM, references.DOOR_THICKNESS_MAX_MM]},
        ))
    elif thickness and abs(thickness - 40) > 0.01:
        gaps.append(_gap(
            "thickness_mm", "catalog_rule_missing", role="panel",
            code="thickness_not_in_table",
            message="Tebal %.0f mm tidak ada di tabel panel t40; bagian 13 hanya mengizinkan lewat permintaan tertulis." % thickness,
            evidence=[_drawing_evidence(item)],
            current=thickness,
            extra_data=(
                "Konfirmasi tebal aktual (the AF hanya menulis minimum 42 mm). Tabel 9.1/9.2 "
                "hanya t40; bagian 13 T35-T55 memerlukan rate tertulis, jangan memakai t40."
            ),
            catalog_reference={"section": "9.1/9.2/13", "thickness_mm": 40},
        ))
    return gaps


def _dedupe_gaps(gaps: list[dict]) -> list[dict]:
    output = []
    by_key: dict[tuple, dict] = {}
    for gap in gaps:
        key = (gap.get("field"), gap.get("cause"))
        existing = by_key.get(key)
        if existing is None:
            gap["roles"] = [gap["role"]] if gap.get("role") else []
            by_key[key] = gap
            output.append(gap)
            continue
        role = gap.get("role")
        if role and role not in existing["roles"]:
            existing["roles"].append(role)
        if not existing.get("message") and gap.get("message"):
            existing["message"] = gap["message"]
    return output


def _panel_entry(component: dict, facts: dict) -> dict | None:
    catalog_id = component.get("catalog_id")
    if catalog_id:
        return (facts.get("panels") or {}).get(str(catalog_id))
    role = component.get("role")
    if role == "panel":
        for entry in (facts.get("panels") or {}).values():
            if component.get("name") and entry.get("label") and entry["label"] in component["name"]:
                return entry
    return None


def _estimate_item(item: dict, proposals: list[dict], facts: dict, *,
                   project: dict | None = None,
                   entries: list[dict] | None = None) -> dict:
    if pricing_engine is None or not hasattr(pricing_engine, "estimate_item"):
        return {"status": "unavailable", "notes": ["Modul pricing tidak tersedia."]}
    merged = []
    for component in item.get("components") or []:
        if isinstance(component, dict):
            merged.append(dict(component))
    for proposal in proposals:
        component = proposal.get("proposed_component") if isinstance(proposal, dict) else None
        if isinstance(component, dict):
            merged.append(dict(component))
    try:
        estimate = pricing_engine.estimate_item(
            item, merged, project=project or {}, catalog_entries=entries or [],
        )
    except TypeError:  # older pricing module without the keyword contract
        estimate = pricing_engine.estimate_item(item, merged)

    role_rows = list(estimate.get("by_role") or [])
    known_roles = {
        row.get("role") for row in role_rows
        if isinstance(row, dict) and row.get("role") and row.get("included")
    }
    unknown_roles = [role for role in estimate.get("unknown_roles") or []]
    for proposal in proposals:
        if not isinstance(proposal, dict) or proposal.get("proposed_component"):
            continue
        role = str(proposal.get("role") or "").strip().casefold()
        if not role or role in known_roles:
            continue
        if str(proposal.get("status") or "").strip().casefold() == "included":
            # The panel row already prices this construction (Hollow Core is
            # printed in every 9.1/9.2 rate).  It is neither a missing rate nor
            # an extra charge: keep one zero-cost "included" row with the reason.
            role_rows.append({
                "role": role,
                "role_label": proposal.get("role_label") or (
                    pricing_engine.role_label(role)
                    if pricing_engine is not None and hasattr(pricing_engine, "role_label")
                    else role
                ),
                "kind": (
                    pricing_engine.role_kind(role)
                    if pricing_engine is not None and hasattr(pricing_engine, "role_kind")
                    else "other"
                ),
                "status": "included",
                "unit_price": None,
                "quantity": None,
                "amount": None,
                "included": False,
                "included_in_panel": True,
                "reference_amount": None,
                "catalog_id": None,
                "catalog_label": proposal.get("label"),
                "source": "catalog",
                "reason": "included_in_panel",
                "note": proposal.get("reason") or (
                    "Konstruksi inti sudah termasuk harga panel."
                ),
                "item_id": item.get("id"),
                "item_code": item.get("code"),
            })
            continue
        details = proposal.get("blocker_details") or []
        detail = details[0] if details and isinstance(details[0], dict) else {}
        reason = detail.get("message") or (
            (proposal.get("blockers") or [None])[0]
        ) or "Rate belum pasti"
        label = proposal.get("role_label") or (
            pricing_engine.role_label(role)
            if hasattr(pricing_engine, "role_label") else role
        )
        role_rows.append({
            "role": role,
            "role_label": label,
            "kind": proposal.get("kind") or (
                pricing_engine.role_kind(role)
                if hasattr(pricing_engine, "role_kind") else "other"
            ),
            "status": "unknown",
            "unit_price": None,
            "quantity": None,
            "amount": None,
            "included": False,
            "reference_amount": None,
            "catalog_id": None,
            "catalog_label": proposal.get("catalog_label"),
            "source": "catalog",
            "reason": "missing_price",
            "note": reason,
            "item_id": item.get("id"),
            "item_code": item.get("code"),
        })
        if role not in unknown_roles:
            unknown_roles.append(role)
    for row in role_rows:
        row.setdefault("item_id", item.get("id"))
        row.setdefault("item_code", item.get("code"))
    estimate["by_role"] = role_rows
    estimate["unknown_roles"] = unknown_roles

    quantity = _positive(item.get("quantity")) or 0
    warnings = list(estimate.get("validity_warnings") or [])
    for component in estimate.get("components") or []:
        reason = component.get("excluded_reason")
        entry = _panel_entry(component, facts)
        if reason == "panel_too_small" and entry:
            geometry = references.leaf_geometry(item)
            leaf = geometry.get("leaf_width_mm") or _positive(_item_value(item, "width_mm"))
            height = _positive(_item_value(item, "height_mm"))
            warnings.append(
                "Komponen panel %s hanya %gx%g mm, lebih kecil dari daun %gx%g mm."
                % (entry.get("label"), entry["width_mm"], entry["height_mm"],
                   leaf or 0, height or 0)
            )
        elif reason in ("leaf_split_missing", "leaf_span_mismatch") and component.get("note"):
            warnings.append(component["note"])
        elif reason in ("substrate_unknown", "thickness_not_in_table") and component.get("note"):
            warnings.append(component["note"])
        elif reason == "date_invalid" and component.get("note"):
            warnings.append(component["note"])
    if estimate.get("quantity_missing"):
        warnings.append("Jumlah item belum valid: harga satuan tampil, total baris belum dihitung.")
    verified_unit = estimate.get("verified_unit_subtotal")
    verified_total = estimate.get("verified_total_subtotal")
    if verified_unit is None and estimate.get("reference_unit_subtotal") is not None and quantity:
        warnings.append("Harga katalog yang ada hanya acuan; belum masuk subtotal diketahui.")
    estimate["verified_unit_subtotal"] = verified_unit
    estimate["verified_total_subtotal"] = verified_total
    estimate["estimate_warnings"] = warnings
    return estimate


def estimate_item_for_review(item: dict, components: list[dict],
                             catalog_entries: Iterable[dict] | None,
                             project: dict | None = None) -> dict:
    """Estimate a review item without counting components that cannot fit.

    The review path passes the already-merged component plan.  Keeping the
    panel-size/validity validation shared with ``pricing.estimate_item`` means
    the API never shows an oversize door as if a smaller panel had priced it.
    The raw sum remains available under
    ``estimated_subtotal_including_unverified`` for transparency.
    """
    facts = _panel_entry_facts(catalog_entries)
    clone = dict(item)
    clone["components"] = []
    proposals = [{"proposed_component": component}
                 for component in components or [] if isinstance(component, dict)]
    return _estimate_item(clone, proposals, facts, project=project,
                          entries=list(catalog_entries or []))


def _as_float(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value)


def _item_diagnostics(item: dict, review: dict, project: dict, facts: dict,
                      po_date: Any, entries: list[dict] | None = None) -> dict:
    proposals = item.get("catalog_proposals") if isinstance(item.get("catalog_proposals"), list) else []
    gaps: list[dict] = []
    for field in ("width_mm", "height_mm", "thickness_mm", "leaf_widths_mm",
                  "substrate", "core"):
        value = _item_value(item, field)
        needs = _blank(value)
        if field == "leaf_widths_mm":
            width = _positive(_item_value(item, "width_mm"))
            needs = not value and width is not None and width > 1050
        if field == "width_mm" or field == "height_mm" or field == "thickness_mm":
            needs = _blank(value)
        if needs:
            gap = _missing_field_gap(item, review, field, facts)
            if gap:
                gaps.append(gap)
    if _frame_requested(item):
        for field in FRAME_FIELDS:
            if _blank(_item_value(item, field)):
                gap = _missing_field_gap(item, review, field, facts)
                if gap:
                    gaps.append(gap)
    mapping = _mapping_for(item)
    for field in ("substrate", "core"):
        value = _item_value(item, field)
        mapped = mapping.get(field)
        if mapped and str(value or "").strip().casefold() != str(mapped).strip().casefold():
            gaps.append(_gap(
                field, "source_available_not_propagated",
                role="panel" if field == "substrate" else "core",
                why="AF special request menyebut %s untuk kode ini, tetapi field item berisi %r."
                    % (mapped, value),
                evidence=[_af_evidence(item, excerpt=mapping.get("raw"))],
                current=value, suggested=mapped, requires_approval=True,
            ))
    core_text = str(_item_value(item, "core") or "").strip().casefold()
    if core_text and "fullcore" in core_text and "honeycomb" in core_text:
        if mapping.get("core") == "Honeycomb":
            why = (
                "AF memetakan kode ini ke HONEYCOMB, tetapi item masih berisi ringkasan proyek "
                "'FullCore & Honeycomb'. Pilih PAPER-Honeycomb atau MDF-Honeycomb."
            )
        else:
            why = (
                "AF hanya menulis ringkasan proyek 'Full Core & Honeycomb'; kode ini tidak masuk "
                "grup inti pada special request. Tentukan inti per tipe pintu."
            )
        gaps.append(_gap(
            "core", "approval_only", role="core", why=why,
            evidence=[_af_evidence(item)],
            current=_item_value(item, "core"),
            catalog_reference={"section": "9.3", "rates": _core_addon_rates(facts)},
        ))
    elif "honeycomb" in core_text and "paper" not in core_text and "mdf" not in core_text:
        gaps.append(_gap(
            "core", "approval_only", role="core",
            why="Core hanya menyebut 'Honeycomb'; bagian 9.3 memisahkan PAPER-Honeycomb and MDF-Honeycomb at their catalog rates.",
            evidence=[_af_evidence(item)],
            current=_item_value(item, "core"),
            catalog_reference={"section": "9.3", "rates": _core_addon_rates(facts)},
        ))
    elif "fullcore" in core_text:
        gaps.append(_gap(
            "core", "catalog_rule_missing", role="core",
            why="'FullCore' tidak punya baris nama yang sama di bagian 9.3; Wooden Core at the catalog add-on rate "
                "perlu konfirmasi padanan, bukan diasumsikan otomatis.",
            evidence=[_af_evidence(item)],
            current=_item_value(item, "core"),
            catalog_reference={"section": "9.3", "rates": _core_addon_rates(facts)},
        ))
    for proposal in proposals:
        if not isinstance(proposal, dict):
            continue
        role = proposal.get("role") or "unknown"
        for blocker in proposal.get("blocker_details") or []:
            if not isinstance(blocker, dict):
                continue
            gap = _blocker_gap(item, review, role, blocker, facts, proposal)
            if gap:
                gaps.append(gap)
    gaps.extend(_rule_gaps(item, facts))
    gaps = _dedupe_gaps(gaps)
    status = "candidate" if str(item.get("status") or "").casefold() == "candidate" else str(item.get("status") or "unknown")
    final = item.get("pricing_review") if isinstance(item.get("pricing_review"), dict) else {}
    estimate = _estimate_item(item, proposals, facts, project=project, entries=entries)
    gates = []
    if status == "candidate":
        gates.append({
            "gate": "item_confirmation",
            "stage": "final_approval",
            "cause": "approval_only",
            "message": "Item masih kandidat. Konfirmasi item setelah review bacaan; ini bukan approval komersial.",
        })
    if item.get("components") or any(isinstance(proposal.get("proposed_component"), dict) for proposal in proposals):
        gates.append({
            "gate": "component_approval",
            "stage": "final_approval",
            "cause": "approval_only",
            "message": "Setiap komponen harga harus disetujui eksplisit sebelum calculate_item dapat menghasilkan total.",
        })
    if _blank(po_date):
        gates.append({
            "gate": "catalog_validity",
            "stage": "calculation",
            "cause": "date_unknown",
            "message": "Tanggal PO belum diisi; validitas katalog 2027 belum dapat dikonfirmasi.",
        })
    # Roles that still have no verified rate are reported as roles, never as
    # a zero-price component or as a completed quotation.
    missing_roles: list[str] = []
    for gap in gaps:
        role = gap.get("role")
        if role and role not in missing_roles and gap.get("cause") not in ("approval_only",):
            missing_roles.append(role)
    for proposal in proposals:
        if not isinstance(proposal, dict) or proposal.get("proposed_component"):
            continue
        if str(proposal.get("status") or "").strip().casefold() == "included":
            continue
        role = proposal.get("role")
        if role and role not in missing_roles:
            missing_roles.append(role)
    # Every unresolved role must stay visible as a null row, even when the
    # catalog matcher produced no proposal at all for it.
    rows = [row for row in estimate.get("by_role") or [] if isinstance(row, dict)]
    covered_roles = {row.get("role") for row in rows if row.get("role")}
    for role in missing_roles:
        if role in covered_roles:
            continue
        rows.append({
            "role": role,
            "role_label": (
                pricing_engine.role_label(role)
                if pricing_engine is not None and hasattr(pricing_engine, "role_label")
                else role
            ),
            "kind": (
                pricing_engine.role_kind(role)
                if pricing_engine is not None and hasattr(pricing_engine, "role_kind")
                else "other"
            ),
            "status": "unknown",
            "unit_price": None,
            "quantity": None,
            "amount": None,
            "included": False,
            "reference_amount": None,
            "catalog_id": None,
            "source": None,
            "reason": "missing_price",
            "note": "Rate belum tersedia; tambahkan setelah spesifikasi jelas.",
            "item_id": item.get("id"),
            "item_code": item.get("code"),
        })
    estimate["by_role"] = rows
    unknown = [role for role in estimate.get("unknown_roles") or []]
    for role in missing_roles:
        if role not in unknown:
            unknown.append(role)
    estimate["unknown_roles"] = unknown
    estimate["coverage"] = (
        "complete" if (
            estimate.get("verified_unit_subtotal") is not None
            and not unknown and not estimate.get("quantity_missing")
        ) else "partial" if estimate.get("verified_unit_subtotal") is not None else "none"
    )
    return {
        "item_id": item.get("id"),
        "code": item.get("code"),
        "description": item.get("description"),
        "quantity": item.get("quantity"),
        "quantity_unit": item.get("quantity_unit"),
        "status": status,
        "pricing_status": final.get("status"),
        "final_price": final.get("total_price"),
        "final_blockers": list(final.get("blockers") or []),
        "estimated_subtotal": estimate.get("verified_total_subtotal"),
        "estimated_subtotal_including_unverified": _including_reference(estimate),
        "estimated_unit_subtotal": estimate.get("verified_unit_subtotal"),
        "known_unit_subtotal": estimate.get("verified_unit_subtotal"),
        "known_subtotal": estimate.get("verified_total_subtotal"),
        "reference_unit_subtotal": estimate.get("reference_unit_subtotal"),
        "reference_subtotal": estimate.get("reference_total_subtotal"),
        "coverage": estimate.get("coverage"),
        "unknown_roles": estimate.get("unknown_roles") or [],
        "by_role": estimate.get("by_role") or [],
        "validity_status": estimate.get("validity_status"),
        "conditional": bool(estimate.get("conditional")),
        "quantity_missing": bool(estimate.get("quantity_missing")),
        "estimated_components": estimate.get("components") or [],
        "estimate_warnings": estimate.get("estimate_warnings") or [],
        "fields": gaps,
        "field_count": len(gaps),
        "calculation_blockers": sum(
            1 for gap in gaps if gap.get("stage") == "calculation"
        ),
        "final_approval_only": sum(
            1 for gap in gaps if gap.get("stage") == "final_approval"
        ),
        "missing_roles": missing_roles,
        "causes": sorted({gap["cause"] for gap in gaps}),
        "gates": gates,
    }


def _project_field_group(field: dict, items: list[dict]) -> dict:
    cause = field.get("cause") or "approval_only"
    count = field.get("count")
    try:
        count = max(1, int(count))
    except (TypeError, ValueError):
        count = len(items) if items else 1
    advisory = bool(field.get("advisory"))
    stage = field.get("stage") or (
        "final_approval" if cause in FINAL_APPROVAL_CAUSES else "calculation"
    )
    affected = [
        {
            "item_id": item.get("item_id"),
            "code": item.get("code"),
            "cause": cause,
            "role": None,
            "code_detail": None,
            "current_value": field.get("current_value"),
            "suggested_value": field.get("suggested_value"),
        }
        for item in items
    ]
    return {
        "field": field.get("field"),
        "label": field.get("label"),
        "stage": stage,
        "advisory": advisory,
        "scope": "project",
        "editable": field.get("field") in EDITABLE_FIELDS["project"],
        "action": field.get("action") or (
            "Isi tanggal PO lalu hitung ulang otomatis." if field.get("field") == "po_date"
            else "Perlu review dokumen sumber; tidak ada angka yang boleh ditebak."
        ),
        "count": count,
        "affected_items": affected,
        "causes": {cause: count},
        "primary_cause": cause,
        "cause_labels": {cause: CAUSE_LABELS.get(cause, cause)},
        "roles": [],
        "evidence": list(field.get("evidence") or []),
        "input": field.get("input"),
        "extra_data": field.get("extra_data"),
        "catalog_references": [field["catalog_reference"]] if field.get("catalog_reference") else [],
        "requires_approval": bool(field.get("requires_approval")),
        "message": field.get("message"),
        "why": field.get("why"),
    }


def _aggregate_fields(items: list[dict]) -> list[dict]:
    groups: dict[str, dict] = {}
    for item in items:
        for gap in item.get("fields") or []:
            field = gap.get("field")
            if not field:
                continue
            key = gap.get("group") or field
            group = groups.setdefault(key, {
                "field": key,
                "fields": [],
                "label": (
                    FIELD_LABELS.get(key, key) if gap.get("group")
                    else gap.get("label") or FIELD_LABELS.get(field, field)
                ),
                "stage": gap.get("stage") or "calculation",
                "scope": gap.get("scope") or "item",
                "editable": bool(gap.get("editable")),
                "action": gap.get("action"),
                "count": 0,
                "affected_items": [],
                "causes": {},
                "roles": [],
                "evidence": [],
                "input": (
                    FIELD_INPUTS.get(key) if gap.get("group")
                    else gap.get("input") or FIELD_INPUTS.get(field)
                ),
                "extra_data": (
                    EXTRA_DATA.get(key) if gap.get("group")
                    else gap.get("extra_data") or EXTRA_DATA.get(field)
                ),
                "catalog_references": [],
                "requires_approval": False,
                "messages": {},
                "_items": set(),
            })
            if field not in group["fields"]:
                group["fields"].append(field)
            item_id = item.get("item_id")
            cause = gap.get("cause") or "approval_only"
            if item_id not in group["_items"]:
                group["_items"].add(item_id)
                group["count"] += 1
                group["causes"][cause] = group["causes"].get(cause, 0) + 1
                group["affected_items"].append({
                    "item_id": item_id,
                    "code": item.get("code"),
                    "cause": cause,
                    "stage": gap.get("stage"),
                    "role": gap.get("role"),
                    "code_detail": gap.get("code"),
                    "current_value": gap.get("current_value"),
                    "suggested_value": gap.get("suggested_value"),
                    "message": gap.get("message"),
                    "why": gap.get("why"),
                    "evidence": list(gap.get("evidence") or [])[:4],
                    "action": gap.get("action"),
                    "editable": bool(gap.get("editable")),
                    "catalog_reference": gap.get("catalog_reference"),
                })
            if group["stage"] != "final_approval" and gap.get("stage") == "calculation":
                group["stage"] = "calculation"
            if gap.get("stage") == "advisory":
                group["stage"] = "advisory"
            group["editable"] = group["editable"] or bool(gap.get("editable"))
            group["messages"].setdefault(cause, {
                "message": gap.get("message"),
                "why": gap.get("why"),
            })
            if gap.get("role") and gap["role"] not in group["roles"]:
                group["roles"].append(gap["role"])
            for role in gap.get("roles") or []:
                if role and role not in group["roles"]:
                    group["roles"].append(role)
            for evidence in gap.get("evidence") or []:
                if evidence not in group["evidence"]:
                    group["evidence"].append(evidence)
            reference = gap.get("catalog_reference")
            if reference and reference not in group["catalog_references"]:
                group["catalog_references"].append(reference)
            if gap.get("suggested_value") is not None:
                group.setdefault("suggestions", [])
                suggestion = {
                    "item_id": item.get("item_id"),
                    "code": item.get("code"),
                    "value": gap.get("suggested_value"),
                    "cause": gap.get("cause"),
                    "requires_approval": gap.get("requires_approval", True),
                    "evidence": gap.get("evidence") or [],
                }
                if suggestion not in group["suggestions"]:
                    group["suggestions"].append(suggestion)
            group["requires_approval"] = group["requires_approval"] or bool(gap.get("requires_approval"))
    output = []
    for group in groups.values():
        causes = group["causes"]
        group["primary_cause"] = max(causes, key=causes.get) if causes else "approval_only"
        group["cause_labels"] = {cause: CAUSE_LABELS.get(cause, cause) for cause in causes}
        primary_message = group["messages"].get(group["primary_cause"], {})
        group["message"] = primary_message.get("message")
        group["why"] = primary_message.get("why")
        group.pop("messages", None)
        group.pop("_items", None)
        group["advisory"] = group.get("stage") == "advisory"
        group["evidence"] = group["evidence"][:8]
        group["catalog_references"] = group["catalog_references"][:6]
        output.append(group)
    output.sort(key=lambda entry: (CAUSES.index(entry["primary_cause"])
                                   if entry["primary_cause"] in CAUSES else 99,
                                   entry["field"]))
    return output


def _drawing_quantity_sum(items: list[dict]) -> float:
    """Count each door code once; window codes never enter a door total.

    Duplicate candidate rows for the same normalised code (P1 == P.1) come from
    re-uploaded drawings.  They must not inflate the AF reconciliation number.
    """
    totals: dict[str, float] = {}
    uncoded = 0.0
    for item in items:
        try:
            quantity = float(item.get("quantity") or 0)
        except (TypeError, ValueError):
            quantity = 0.0
        code = _code(item.get("code"))
        if code.startswith("W"):
            continue
        if not code:
            uncoded += quantity
            continue
        totals[code] = max(totals.get(code, 0.0), quantity)
    return sum(totals.values()) + uncoded


def _project_quantity_gap(project: dict, items: list[dict]) -> dict | None:
    """One project-level advisory for AF target vs project field vs item sum.

    AF is optional supplementary evidence.  A quantity difference is an
    allocation/reconciliation note only: it never becomes a per-item blocker,
    never a conflict count, and never blocks review or QT export.
    """
    if not items:
        return None
    source = _positive(project.get("af_source_quantity"))
    project_value = _positive(project.get("af_quantity"))
    if source is None and project_value is None:
        return None
    target = source if source is not None else project_value
    item_sum = _drawing_quantity_sum(items)
    source_matches = source is None or (project_value is not None
                                        and abs(project_value - source) < 0.001)
    if source_matches and abs(item_sum - target) < 0.001:
        return None
    field_propagated = source is None or (
        project_value is not None and abs(project_value - source) < 0.001
    )
    cause = "approval_only" if field_propagated else "source_available_not_propagated"
    unit_note = ""
    source_unit = str(project.get("af_source_quantity_unit") or "").strip()
    project_unit = str(project.get("af_quantity_unit") or "").strip()
    if source is not None and source_unit and project_unit \
            and source_unit.casefold() != project_unit.casefold():
        unit_note = " Satuan berbeda (%s vs %s), jadi selisih angka bukan konflik jumlah." % (
            source_unit, project_unit)
    if source is not None and not field_propagated:
        why = (
            "Jumlah acuan AF belum diteruskan ke field proyek. Ini masalah alokasi/rekonsiliasi, "
            "bukan harga; keputusan boleh menyusul tanpa memblokir estimasi, review, atau QT."
        )
    else:
        why = (
            "Jumlah AF, field proyek, dan jumlah item belum sama. Ini advisory alokasi tingkat "
            "proyek: boleh diselesaikan belakangan dan tidak mengubah harga komponen atau QT final."
        )
    if source is None:
        message = "Jumlah AF proyek %g %s; jumlah item %g.%s" % (
            project_value, project_unit, item_sum, unit_note)
    else:
        message = "AF target %g %s; field proyek %s; jumlah item %g.%s" % (
            source, source_unit,
            project_value if project_value is not None else "kosong", item_sum, unit_note)
    return {
        "field": "af_quantity",
        "label": FIELD_LABELS["af_quantity"],
        "cause": cause,
        "cause_label": CAUSE_LABELS[cause],
        "stage": "advisory",
        "advisory": True,
        "scope": "project",
        "count": 1,
        "message": message,
        "why": why,
        "evidence": [],
        "extra_data": EXTRA_DATA["af_quantity"],
        "current_value": {
            "project": project_value,
            "item_sum": item_sum,
            "source": source,
        },
        "suggested_value": None,
        "requires_approval": False,
        "input": None,
        "catalog_reference": None,
    }


def _project_fields(project: dict, review: dict, items: list[dict], po_date: Any,
                    facts: dict, *, invalid_po_date: bool = False) -> list[dict]:
    fields = []
    if invalid_po_date:
        fields.append({
            "field": "po_date",
            "label": FIELD_LABELS["po_date"],
            "cause": "date_invalid",
            "cause_label": CAUSE_LABELS["date_invalid"],
            "message": "Tanggal PO %s berada di luar masa berlaku katalog 2027; rate katalog tidak diterapkan." % po_date,
            "why": "Tanggal PO diketahui tetapi tidak valid untuk katalog yang dipakai. Ubah tanggal PO bila memang PO 2027, atau minta rate lain.",
            "evidence": [{
                "kind": "catalog",
                "source_file": "General Price List 2027.pdf",
                "page": 1,
                "excerpt": "Validity by issuing PO date: January 1st - December 31st 2027",
            }],
            "extra_data": EXTRA_DATA["po_date"],
            "current_value": po_date,
            "suggested_value": None,
            "requires_approval": True,
            "input": FIELD_INPUTS["po_date"],
            "catalog_reference": {"valid_from": "2027-01-01", "valid_to": "2027-12-31"},
        })
    elif _blank(po_date):
        fields.append({
            "field": "po_date",
            "label": FIELD_LABELS["po_date"],
            "cause": "date_unknown",
            "cause_label": CAUSE_LABELS["date_unknown"],
            "message": "Tanggal PO proyek belum diisi; katalog 2027 valid menurut tanggal PO 1 Jan - 31 Des 2027.",
            "why": "Harga 2027 tidak bisa dinilai valid/tidak valid tanpa tanggal PO.",
            "evidence": [{
                "kind": "catalog",
                "source_file": "General Price List 2027.pdf",
                "page": 1,
                "excerpt": "Validity by issuing PO date: January 1st - December 31st 2027",
            }],
            "extra_data": EXTRA_DATA["po_date"],
            "current_value": None,
            "suggested_value": None,
            "requires_approval": False,
            "input": FIELD_INPUTS["po_date"],
            "catalog_reference": {"valid_from": "2027-01-01", "valid_to": "2027-12-31"},
        })
    quantity = _project_quantity_gap(project, items)
    if quantity:
        fields.append(quantity)
    if not items:
        documents = _document_unreadable(review)
        pending = _document_pending(review)
        cause = "extraction_failed" if documents else (
            "document_not_read" if pending else "absent_source"
        )
        if cause == "extraction_failed":
            message = "Belum ada item; sebagian dokumen gagal dibaca sehingga jadwal pintu tidak dapat diekstrak."
            why = "Pembacaan dokumen gagal pada sumber yang dilampirkan. Ini bukan masalah harga."
        elif cause == "document_not_read":
            message = "Belum ada item; dokumen masih belum terbaca sehingga jadwal pintu belum dapat diekstrak."
            why = "Status ekstraksi belum diketahui; jangan menyimpulkan bahwa sumber tidak memuat jadwal pintu."
        else:
            message = "Belum ada item; dokumen yang terbaca tidak memuat jadwal kode + ukuran."
            if _af_document(review):
                why = (
                    "Sumber yang dilampirkan hanya ringkasan AF/gambar detail tanpa tabel pintu "
                    "berisi kode dan ukuran, sehingga tidak ada item yang bisa dibentuk."
                )
            else:
                why = (
                    "Dokumen yang dilampirkan tidak memuat tabel pintu berisi kode dan ukuran, "
                    "sehingga tidak ada item yang bisa dibentuk. AF tidak wajib untuk mulai; "
                    "lampirkan gambar kerja atau isi item manual."
                )
        fields.append({
            "field": "items",
            "label": FIELD_LABELS["items"],
            "cause": cause,
            "cause_label": CAUSE_LABELS[cause],
            "message": message,
            "why": why,
            "evidence": (
                [_evidence("document", document.get("name"), None,
                           (document.get("warnings") or [None])[0])
                 for document in (documents + pending)]
                or [_evidence("drawing_document",
                              (_drawing_document(review) or {}).get("name"),
                              (_drawing_document(review) or {}).get("pages"),
                              note="Dokumen terbaca tetapi tanpa jadwal pintu")]
            ),
            "extra_data": "Lampirkan gambar dengan jadwal pintu yang memuat kode + ukuran, atau isi item manual; tandai dokumen yang sudah diperiksa.",
            "current_value": 0,
            "suggested_value": None,
            "requires_approval": False,
            "input": None,
            "catalog_reference": None,
        })
    unreadable = _document_unreadable(review)
    pending = _document_pending(review)
    if unreadable or pending:
        if unreadable:
            cause = "extraction_failed"
            message = "%d dokumen gagal dibaca/diekstrak." % len(unreadable)
        else:
            cause = "document_not_read"
            message = "%d dokumen belum terbaca; status ekstraksi belum diketahui." % len(pending)
        fields.append({
            "field": "documents",
            "label": FIELD_LABELS["documents"],
            "cause": cause,
            "cause_label": CAUSE_LABELS[cause],
            "message": message,
            "why": "Dokumen sumber menghalangi review dan pembacaan item; belum terbaca tidak berarti tidak ada sumber.",
            "evidence": [
                _evidence("document", document.get("name"), None,
                          (document.get("warnings") or [None])[0], note=document.get("status"))
                for document in (unreadable + pending)
            ],
            "extra_data": "Lampirkan sumber yang lebih jelas, jalankan ekstraksi, atau tandai sudah diperiksa manual dengan catatan.",
            "current_value": unreadable,
            "suggested_value": None,
            "requires_approval": False,
            "input": None,
            "catalog_reference": None,
        })
    return fields


def _counts(items: list[dict], fields: list[dict], review: dict,
            excluded_items: list[dict] | None = None) -> dict:
    unpriced = [item for item in items if not (
        item.get("pricing_status") == "ok" and item.get("final_price") is not None
    )]
    with_estimate = [item for item in items if item.get("estimated_subtotal") is not None]
    by_cause: dict[str, int] = {}
    field_counts: dict[str, int] = {}
    calculation_groups: set[tuple] = set()
    approval_groups: set[tuple] = set()
    calculation_instances = 0
    approval_instances = 0
    calculation_items = 0
    approval_items = 0
    advisory_groups: set[tuple] = set()
    for item in items:
        item_calc = 0
        item_approval = 0
        for gap in item.get("fields") or []:
            cause = gap.get("cause") or "approval_only"
            by_cause[cause] = by_cause.get(cause, 0) + 1
            stage = gap.get("stage") or ("final_approval" if cause in FINAL_APPROVAL_CAUSES else "calculation")
            group_key = (gap.get("group") or gap.get("field"), cause)
            if stage == "advisory":
                advisory_groups.add(group_key)
                continue
            if stage == "final_approval":
                approval_groups.add(group_key)
                approval_instances += 1
                item_approval += 1
            else:
                calculation_groups.add(group_key)
                calculation_instances += 1
                item_calc += 1
            field = gap.get("field")
            if field:
                field_counts[field] = field_counts.get(field, 0) + 1
        if item_calc:
            calculation_items += 1
        for gate in item.get("gates") or []:
            if gate.get("stage") == "final_approval":
                approval_groups.add(("gate:" + str(gate.get("gate")), "approval_only"))
                approval_instances += 1
                item_approval += 1
        if item_approval:
            approval_items += 1
    completeness = review.get("completeness") if isinstance(review.get("completeness"), dict) else {}
    return {
        "items": len(items),
        "unpriced_items": len(unpriced),
        "priced_items": len(items) - len(unpriced),
        "excluded_items": len(excluded_items or []),
        "items_with_estimate": len(with_estimate),
        "candidate_items": sum(1 for item in items if item.get("status") == "candidate"),
        "calculation_blockers": len(calculation_groups),
        "calculation_instances": calculation_instances,
        "final_approval_only": len(approval_groups),
        "approval_instances": approval_instances,
        "advisory": len(advisory_groups),
        "calculation_items": calculation_items,
        "approval_items": approval_items,
        "by_cause": by_cause,
        "by_field": field_counts,
        "review_percent": completeness.get("percent"),
        "critical_missing": completeness.get("critical_missing"),
        "advisory_missing": completeness.get("advisory_missing"),
    }


def _completion_form(items: list[dict], fields: list[dict], project: dict,
                     po_date: Any) -> dict:
    current_by_item: dict[tuple[Any, str], Any] = {}
    for item in items:
        for gap in item.get("fields") or []:
            current_by_item[(item.get("item_id"), gap.get("field"))] = gap.get("current_value")
    defaults = []
    seen = set()
    for group in fields:
        for suggestion in group.get("suggestions") or []:
            key = (group.get("field"), suggestion.get("item_id"), str(suggestion.get("value")))
            if key in seen:
                continue
            seen.add(key)
            field = group.get("field")
            current = current_by_item.get((suggestion.get("item_id"), field))
            defaults.append({
                "field": field,
                "label": group.get("label"),
                "value": suggestion.get("value"),
                "current_value": current,
                "editable": field in EDITABLE_FIELDS["item"],
                "scope": {"type": "item", "item_ids": [suggestion.get("item_id")]},
                "item_code": suggestion.get("code"),
                "cause": suggestion.get("cause"),
                "evidence": suggestion.get("evidence") or [],
                "requires_approval": True,
                "apply": "manual_review",
            })
    # Group defaults only when every affected item has the same source-backed
    # value AND the item field is actually blank.  An estimator value is never
    # replaced by a bulk default.
    grouped: dict[tuple[str, str], list[dict]] = {}
    for default in defaults:
        if _blank(default.get("current_value")) is False:
            continue
        key = (default["field"], str(default["value"]))
        grouped.setdefault(key, []).append(default)
    group_defaults = []
    for (field, value), entries in grouped.items():
        if len(entries) < 2:
            continue
        if any(entry["cause"] != "source_available_not_propagated" for entry in entries):
            continue
        if any(entry.get("editable") is False for entry in entries):
            continue
        group_defaults.append({
            "field": field,
            "label": entries[0]["label"],
            "value": entries[0]["value"],
            "editable": True,
            "scope": {"type": "items", "item_ids": [entry["scope"]["item_ids"][0] for entry in entries]},
            "item_codes": [entry["item_code"] for entry in entries],
            "cause": "source_available_not_propagated",
            "requires_approval": True,
            "apply": "bulk_manual_review",
            "evidence": entries[0]["evidence"],
        })
    editable_fields = [
        {
            "field": field,
            "label": FIELD_LABELS.get(field, field),
            "scope": "item",
            "editable": True,
            "input": FIELD_INPUTS.get(field) or {"type": "text"},
            "extra_data": EXTRA_DATA.get(field),
        }
        for field in PERSISTED_ITEM_FIELDS
    ]
    editable_fields.append({
        "field": "po_date",
        "label": FIELD_LABELS["po_date"],
        "scope": "project",
        "editable": True,
        "input": FIELD_INPUTS["po_date"],
        "extra_data": EXTRA_DATA["po_date"],
    })
    return {
        "project_id": project.get("id"),
        "expected_po_date": {
            "field": "po_date",
            "current": po_date,
            "required": True,
            "reason": "Katalog 2027 valid menurut tanggal PO; belum ada nilai default yang aman.",
            "input": FIELD_INPUTS["po_date"],
        },
        "editable_fields": editable_fields,
        "defaults": defaults,
        "bulk_defaults": group_defaults,
        "fields": [
            {
                "field": group.get("field"),
                "label": group.get("label"),
                "primary_cause": group.get("primary_cause"),
                "count": group.get("count"),
                "input": group.get("input"),
                "extra_data": group.get("extra_data"),
                "affected_item_ids": [entry.get("item_id") for entry in group.get("affected_items") or []],
                "requires_approval": group.get("requires_approval"),
            }
            for group in fields
        ],
        "notes": [
            "Default di sini hanya usulan dari teks sumber; tidak ada yang ditulis otomatis.",
            "Konfirmasi item, approval komponen, penerimaan review dan approval komersial adalah gate terpisah.",
        ],
    }


def build_project_diagnostics(project: dict, review: dict,
                              catalog_entries: Iterable[dict] | None = None,
                              *, generated_at: str | None = None) -> dict:
    """Build the per-field, per-item blocker audit for one project."""
    project = project if isinstance(project, dict) else {}
    review = review if isinstance(review, dict) else {}
    all_items = [item for item in review.get("items") or [] if isinstance(item, dict)]
    # AF-excluded types stay visible in Data Pintu, but they never contribute
    # a price.  Warning about their missing fields would be a phantom blocker.
    excluded_items = [item for item in all_items if _is_af_excluded(item)]
    items = [item for item in all_items if not _is_af_excluded(item)]
    facts = _panel_entry_facts(catalog_entries)
    po_date = project.get("po_date")
    item_diags = [_item_diagnostics(item, review, project, facts, po_date,
                                    list(catalog_entries or []))
                  for item in items]
    invalid_po = any(
        gap.get("cause") == "date_invalid"
        for item in item_diags for gap in item.get("fields") or []
    )
    fields = _aggregate_fields(item_diags)
    fields.extend(_project_field_group(field, item_diags)
                  for field in _project_fields(project, review, items, po_date, facts,
                                               invalid_po_date=invalid_po))
    if not items and excluded_items:
        # Only AF-excluded rows: nothing may be priced, so field warnings would
        # be phantom blockers.  The excluded list carries the explanation.
        fields = []
    fields.sort(key=lambda entry: (CAUSES.index(entry["primary_cause"])
                                   if entry.get("primary_cause") in CAUSES else 99,
                                   entry.get("field") or ""))
    estimated_total = None
    including_unverified_total = None
    reference_total = None
    estimate_rows = []
    missing_roles: list[str] = []
    unknown_roles: list[str] = []
    quantity_missing_items = 0
    by_role: dict[str, dict] = {}

    def _add_role(row: dict, item: dict) -> None:
        role = str(row.get("role") or "other")
        aggregate = by_role.get(role)
        if aggregate is None:
            aggregate = {
                "role": role,
                "role_label": row.get("role_label") or role,
                "kind": row.get("kind") or "other",
                "status": "unknown",
                "unit_price": row.get("unit_price"),
                "amount": None,
                "known_amount": None,
                "has_known_amount": False,
                "priced_items": 0,
                "reference_amount": None,
                "included": False,
                "items": [],
                "notes": [],
            }
            by_role[role] = aggregate
        else:
            first = aggregate.get("unit_price")
            current = row.get("unit_price")
            if first is not None and current is not None and first != current:
                aggregate["unit_price"] = None
        code = item.get("code") or item.get("id")
        if code and code not in aggregate["items"]:
            aggregate["items"].append(code)
        quantity = _positive(item.get("quantity"))
        row_amount = row.get("amount")
        line_amount = (
            _as_float(_money(Decimal(str(row_amount)) * Decimal(str(quantity))))
            if row_amount is not None and quantity else row_amount
        )
        if row.get("included"):
            aggregate["included"] = True
            aggregate["status"] = "included"
            aggregate["amount"] = (aggregate["amount"] or 0.0) + (line_amount or 0.0)
            aggregate["priced_items"] += 1
        elif row.get("status") == "included":
            # Already inside the panel rate: no amount, no zero-price component.
            if not aggregate["included"]:
                aggregate["status"] = "included"
                aggregate["included_in_panel"] = True
            note = row.get("note")
            if note and note not in aggregate["notes"]:
                aggregate["notes"].append(note)
        elif row.get("status") == "reference":
            aggregate["reference_amount"] = (
                (aggregate["reference_amount"] or 0.0) + (line_amount or 0.0)
            )
            if not aggregate["included"]:
                aggregate["status"] = "reference"
        elif row.get("note") and row["note"] not in aggregate["notes"]:
            aggregate["notes"].append(row["note"])

    for item in item_diags:
        if item.get("estimated_subtotal") is not None:
            estimate_rows.append(item)
            estimated_total = (estimated_total or 0) + float(item["estimated_subtotal"])
        if item.get("estimated_subtotal_including_unverified") is not None:
            including_unverified_total = (
                (including_unverified_total or 0)
                + float(item["estimated_subtotal_including_unverified"])
            )
        if item.get("reference_subtotal") is not None:
            reference_total = (reference_total or 0) + float(item["reference_subtotal"])
        if item.get("quantity_missing"):
            quantity_missing_items += 1
        for role in item.get("missing_roles") or []:
            if role not in missing_roles:
                missing_roles.append(role)
        for role in item.get("unknown_roles") or []:
            if role not in unknown_roles:
                unknown_roles.append(role)
        for row in item.get("by_role") or []:
            if isinstance(row, dict):
                _add_role(row, item)
    for role_entry in by_role.values():
        amount = role_entry.get("amount")
        role_entry["known_amount"] = amount
        role_entry["has_known_amount"] = amount is not None
        if amount is not None and role_entry.get("unit_price") is None:
            role_entry["amount_note"] = (
                "Jumlah diketahui dari %d item berharga; unit price campuran/belum seragam."
                % role_entry.get("priced_items", 0)
            )
    partial_roles = [
        role for role in unknown_roles
        if role in by_role and by_role[role].get("included")
    ]
    unknown_roles = [role for role in unknown_roles if role not in partial_roles]
    for role in partial_roles:
        by_role[role]["status"] = "partial"
        by_role[role]["partial"] = True
        note = "Sebagian item sudah berharga; sebagian lain belum punya rate."
        if note not in by_role[role]["notes"]:
            by_role[role]["notes"].append(note)
    counts = _counts(item_diags, fields, review, excluded_items)
    counts["advisory"] = sum(1 for field in fields if field.get("stage") == "advisory")
    unestimated_items = sum(
        1 for item in item_diags if item.get("estimated_subtotal") is None
    )
    quote_total = (review.get("totals") or {}).get("quote_total")
    item_validity = {
        str(item.get("validity_status") or "").strip().casefold()
        for item in item_diags
    }
    if "invalid" in item_validity:
        validity_status = "invalid"
        validity_warnings = [
            "Tanggal PO di luar masa berlaku katalog; tidak ada estimasi valid."
        ]
    elif _blank(po_date):
        validity_status = "unconfirmed"
        validity_warnings = [
            "Tanggal PO belum diisi; subtotal diketahui bersifat kondisional."
        ]
    elif invalid_po:
        validity_status = "invalid"
        validity_warnings = [
            "Tanggal PO di luar masa berlaku katalog; tidak ada estimasi valid."
        ]
    else:
        validity_status = "valid"
        validity_warnings = []
    if validity_status != "valid":
        verified_subtotal = None
    else:
        verified_subtotal = estimated_total
    coverage = (
        "complete" if (
            estimated_total is not None and unestimated_items == 0
            and not unknown_roles and not partial_roles and quantity_missing_items == 0
        ) else "partial" if estimated_total is not None else "none"
    )
    base_entries = [
        entry for entry in by_role.values()
        if entry.get("kind") == "base" and entry.get("included")
    ]
    addon_entries = [
        entry for entry in by_role.values()
        if entry.get("kind") == "addon" and entry.get("included")
    ]
    base_missing = any(
        entry.get("kind") == "base" and entry.get("status") in {"unknown", "partial"}
        for entry in by_role.values()
    )
    addon_missing = any(
        entry.get("kind") == "addon" and entry.get("status") in {"unknown", "partial"}
        for entry in by_role.values()
    )
    base_subtotal = sum(
        (entry.get("amount") or 0.0) for entry in base_entries
    ) if base_entries else (None if base_missing else 0.0)
    addon_subtotal = sum(
        (entry.get("amount") or 0.0) for entry in addon_entries
    ) if addon_entries else (None if addon_missing else 0.0)
    totals = {
        "status": "estimated" if estimated_total is not None else "none",
        "coverage": coverage,
        "status_label": (
            "Lengkap" if coverage == "complete"
            else "Parsial" if coverage == "partial" else "Belum ada"
        ),
        "partial": estimated_total is not None and coverage != "complete",
        "quote_total": quote_total,
        "quote_ready": quote_total is not None and counts["unpriced_items"] == 0,
        "estimated_subtotal": estimated_total,
        "known_subtotal": estimated_total,
        "verified_subtotal": verified_subtotal,
        "reference_subtotal": reference_total,
        "estimated_subtotal_including_unverified": including_unverified_total,
        "base_subtotal": base_subtotal,
        "addon_subtotal": addon_subtotal,
        "estimated_items": len(estimate_rows),
        "missing_roles": missing_roles,
        "unknown_roles": unknown_roles,
        "partial_roles": partial_roles,
        "by_role": list(by_role.values()),
        "unpriced_items": counts["unpriced_items"],
        "unestimated_items": unestimated_items,
        "quantity_missing_items": quantity_missing_items,
        "conditional": validity_status == "unconfirmed",
        "validity_status": validity_status,
        "validity_warnings": validity_warnings,
        "note": (
            "known_subtotal hanya menjumlahkan komponen yang punya harga dan lolos "
            "validasi ukuran/katalog; peran yang belum diketahui tetap kosong (bukan 0) "
            "dan ditambahkan kemudian. Ini bukan quote_total."
        ),
        "pricing_totals": review.get("totals") or {},
    }
    gates = [
        {"gate": "source_completion", "stage": "calculation", "required": True,
         "message": "Lengkapi field yang tercantum; ini hanya data, belum approval."},
        {"gate": "item_confirmation", "stage": "final_approval", "required": True,
         "message": "Item kandidat harus dikonfirmasi estimator setelah review bacaan."},
        {"gate": "component_approval", "stage": "final_approval", "required": True,
         "message": "Setiap komponen harga harus disetujui eksplisit; calculate_item menolak komponen unapproved."},
        {"gate": "review_acceptance", "stage": "final_approval", "required": True,
         "message": "Penerimaan review terpisah dari pricing; menerima review tidak mengapprove harga."},
        {"gate": "commercial_approval", "stage": "final_approval", "required": True,
         "message": "Approval komersial final tetap memerlukan total lengkap dan keputusan estimator."},
    ]
    summary = {
        "status": (
            "ready" if counts["calculation_blockers"] == 0 and totals["quote_ready"]
            else "partial" if estimated_total is not None or counts["priced_items"]
            else "blocked"
        ),
        "calculation_blockers": counts["calculation_blockers"],
        "calculation_instances": counts["calculation_instances"],
        "calculation_items": counts["calculation_items"],
        "final_approval_only": counts["final_approval_only"],
        "approval_instances": counts["approval_instances"],
        "advisory": counts.get("advisory", 0),
        "approval_items": counts["approval_items"],
        "estimated_subtotal": estimated_total,
        "known_subtotal": estimated_total,
        "verified_subtotal": verified_subtotal,
        "reference_subtotal": reference_total,
        "coverage": coverage,
        "status_label": totals["status_label"],
        "estimated_items": len(estimate_rows),
        "missing_roles": missing_roles,
        "unknown_roles": unknown_roles,
        "partial_roles": partial_roles,
        "unpriced_items": counts["unpriced_items"],
        "unestimated_items": unestimated_items,
        "quantity_missing_items": quantity_missing_items,
        "quote_ready": totals["quote_ready"],
        "excluded_items": len(excluded_items),
        "headline": (
            "Subtotal diketahui Rp %s: estimasi %s; total QT belum final."
            % (f"{estimated_total:,.0f}".replace(",", "."), totals["status_label"].lower())
            if estimated_total is not None else
            ("Harga acuan tersedia Rp %s, tetapi belum dapat dijumlahkan untuk spesifikasi ini."
             % f"{reference_total:,.0f}".replace(",", ".")
             if reference_total is not None else
             "Harga belum dapat dihitung: %d kelompok field pada %d item menghambat perhitungan."
             % (counts["calculation_blockers"], counts["calculation_items"])
             if counts["calculation_blockers"] else
             "Tidak ada penghambat data; sisanya keputusan approval.")
        ),
    }
    return {
        "project_id": project.get("id"),
        "project_name": project.get("name"),
        "generated_at": generated_at or _now(),
        "causes": list(CAUSES),
        "summary": summary,
        "counts": counts,
        "totals": totals,
        "fields": fields,
        "items": item_diags,
        "excluded_items": [
            {"item_id": item.get("id"), "code": item.get("code"),
             "reason": (_af(item).get("evidence") or "Dikecualikan oleh lingkup AF")}
            for item in excluded_items
        ],
        "completion_form": _completion_form(item_diags, fields, project, po_date),
        "gates": gates,
        "catalog": {
            "max_panel_width_mm": facts.get("max_width_mm"),
            "max_panel_height_mm": facts.get("max_height_mm"),
            "max_panel_label": facts.get("max_label"),
            "core_rates": _core_addon_rates(facts),
            "louver": facts.get("louver"),
        },
        "disclaimer": (
            "Diagnostik ini read-only. estimated_subtotal bukan total penawaran; "
            "tidak ada komponen yang di-approve otomatis."
        ),
    }
