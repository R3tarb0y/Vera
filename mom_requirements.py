"""Requirements from the attached MOM review and Item quotation workbook.

Evidence (read from the user-supplied files, never invented):

* ``MOM-Review 1 Digitalisasi QT-9 Des2026.pdf`` page 1:
  - item 1: substrate dropdown Plywood/HMR/MDF plus a manual special option;
  - item 2: the nine standard core choices;
  - item 4: catalog choices must filter by the entered door size;
  - item 5: Master Admin reference data versus restricted Admin QT work.
* ``Item quotation.xlsx`` Sheet1:
  - B5 ``Daiken Premiere``, B6 ``Daiken Luxure``, B7 ``Daiken Luxure
    Diamond`` (three finishing/series choices);
  - B10 thickness/width/height, B11 finishing, B12 substrate, B13 core,
    B14 design (Grooveline/Glass/Louver), B15 edging are mandatory on the
    quotation.

The module deliberately keeps the *panel series* (Premiere/Luxure/Luxure
Diamond) separate from the *surface finishing* text (for example the AF value
``Daiken Sheet``).  It also refuses to turn a blank design/edging into
"plain"/"none": only an explicit choice is valid, and no price is produced
here.
"""

from __future__ import annotations

from typing import Any

import references

# XLSX Sheet1 B5:B7.  Internal values are the catalog's series names; the
# display labels keep the workbook spelling.
SERIES_OPTIONS = (
    ("Premiere", "Daiken Premiere"),
    ("Luxure", "Daiken Luxure"),
    ("Luxure Diamond", "Daiken Luxure Diamond"),
)
SERIES_LABELS = dict(SERIES_OPTIONS)

DESIGN_OPTIONS = (
    ("plain", "Plain / tanpa design khusus"),
    ("grooveline", "Grooveline"),
    ("glass", "Glass"),
    ("louver", "Louver"),
    ("mixed", "Kombinasi (grooveline/glass/louver)"),
)
DESIGN_TYPES = tuple(value for value, _label in DESIGN_OPTIONS)

EDGING_MATERIAL_OPTIONS = (
    ("PVC", "PVC"),
    ("ABS", "ABS"),
    ("Aluminium", "Aluminium"),
    ("none", "None (tanpa edging, eksplisit)"),
)
EDGING_TYPE_OPTIONS = (
    ("standard", "Standard"),
    ("custom", "Custom"),
    ("none", "None (tanpa edging, eksplisit)"),
)

MANDATORY_FIELDS = (
    ("thickness_mm", "Tebal pintu"),
    ("width_mm", "Lebar pintu"),
    ("height_mm", "Tinggi pintu"),
    ("panel_series", "Finishing / seri panel"),
    ("substrate", "Substrate"),
    ("core", "Core"),
    ("design_type", "Design pintu"),
    ("edging_material", "Edging — material"),
    ("edging_type", "Edging — tipe"),
)
MANDATORY_LABELS = dict(MANDATORY_FIELDS)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def canonical_series(value: Any, series_rows=None) -> str | None:
    """Return one of the series, or ``None``.

    Matching is token based so ``Daiken Luxure Diamond`` never collapses to
    ``Daiken Luxure``.  Surface finishing such as ``Daiken Sheet`` or
    ``OLEFIN`` is not a panel series and deliberately returns ``None``.
    ``series_rows`` (Master-managed active rows) narrows the list; ``None``
    keeps the built-in workbook series.
    """
    return references.resolve_series_db(value, series_rows)


def _af_series(item: dict) -> tuple[bool, Any]:
    af = item.get("af")
    if isinstance(af, dict):
        defaults = af.get("defaults")
        if isinstance(defaults, dict) and _text(defaults.get("series")):
            return True, defaults.get("series")
        if _text(af.get("series")):
            return True, af.get("series")
        evidence = af.get("field_evidence")
        if isinstance(evidence, dict):
            record = evidence.get("series")
            if isinstance(record, dict) and _text(record.get("excerpt")):
                return True, record.get("excerpt")
    source = item.get("source")
    if isinstance(source, dict) and _text(source.get("af_series")):
        return True, source.get("af_series")
    return False, None


def resolve_series(item: dict, series_rows=None) -> dict:
    """Resolve the panel series and report where the value came from.

    Priority: the persisted ``panel_series`` field, a legacy top-level
    ``series`` value used by older tests/imports, the AF profile, then an
    unambiguous series name printed in the surface-finishing text.  The last
    fallback preserves legacy records without rewriting their finishing text
    and is labelled ``legacy_finishing`` so it is never mistaken for a
    confirmed AF/default value.  ``series_rows`` narrows accepted values to
    the Master-managed list.
    """
    if not isinstance(item, dict):
        return {"value": None, "source": "none", "raw": None}
    stored = _text(item.get("panel_series"))
    provenance = item.get("series_provenance")
    if stored:
        source = "manual"
        if isinstance(provenance, dict):
            stored_source = _text(provenance.get("source")).casefold()
            if stored_source in ("af", "manual", "legacy_finishing"):
                source = stored_source
        raw = _text(provenance.get("raw")) if isinstance(provenance, dict) else ""
        return {"value": canonical_series(stored, series_rows), "source": source,
                "raw": raw or stored}
    legacy = _text(item.get("series"))
    if legacy:
        return {"value": canonical_series(legacy, series_rows), "source": "manual", "raw": legacy}
    found, value = _af_series(item)
    if found:
        canonical = canonical_series(value, series_rows)
        if canonical:
            return {"value": canonical, "source": "af", "raw": _text(value)}
        return {"value": None, "source": "af", "raw": _text(value)}
    finishing = " ".join(
        _text(item.get(field)) for field in ("finishing", "description")
    )
    canonical = canonical_series(finishing, series_rows)
    if canonical:
        return {"value": canonical, "source": "legacy_finishing",
                "raw": _text(item.get("finishing"))}
    return {"value": None, "source": "none", "raw": _text(item.get("finishing"))}


def normalise_specs(value: Any, kind: str, materials=None) -> tuple[list[dict], list[str]]:
    """Validate stored glass/louver specs; never coerce missing geometry.

    ``materials`` is the Master-managed active material list for this kind
    (``None`` = built-in defaults, ``[]`` = none allowed).  A spec may name a
    material; an unknown name is rejected, never silently dropped.  Sentinel
    codes (``none``/``custom``/``manual``/``other``) and geometry-only specs
    stay accepted so existing records keep validating.
    """
    if value in (None, ""):
        return [], []
    if not isinstance(value, (list, tuple)):
        return [], [f"{kind}_specs_not_a_list"]
    allowed = None
    if materials is not None:
        allowed = {_text(entry.get("code") if isinstance(entry, dict) else entry).casefold()
                   for entry in (materials or [])}
        allowed.discard("")
    clean: list[dict] = []
    errors: list[str] = []
    for index, spec in enumerate(value):
        if not isinstance(spec, dict):
            errors.append(f"{kind}_spec_{index}_not_an_object")
            continue
        try:
            width = float(spec.get("width_mm"))
            height = float(spec.get("height_mm"))
            quantity = float(spec.get("quantity") or 1)
        except (TypeError, ValueError):
            errors.append(f"{kind}_spec_{index}_geometry_invalid")
            continue
        if width <= 0 or height <= 0 or quantity <= 0:
            errors.append(f"{kind}_spec_{index}_geometry_invalid")
            continue
        entry = {"width_mm": width, "height_mm": height, "quantity": quantity}
        material = _text(spec.get("material"))
        if material:
            if allowed is not None and material.casefold() not in allowed \
                    and material.casefold() not in ("none", "custom", "manual", "other"):
                errors.append(f"{kind}_spec_{index}_material_unknown")
                continue
            entry["material"] = material
        note = _text(spec.get("note"))
        if note:
            entry["note"] = note[:300]
        clean.append(entry)
    return clean, errors


def _item_specs(item: dict, kind: str, materials=None) -> tuple[list[dict], list[str]]:
    return normalise_specs(item.get(f"{kind}_specs"), kind, materials)


def design_area_m2(item: dict, kind: str) -> float | None:
    """Area in m² for glass/louver, or ``None`` when geometry is unusable."""
    specs, errors = _item_specs(item, kind)
    if errors or not specs:
        return None
    total = sum(spec["width_mm"] * spec["height_mm"] * spec["quantity"]
                for spec in specs) / 1_000_000
    return round(total, 4) if total > 0 else None


def design_quantity(item: dict, kind: str) -> float | None:
    """Catalog unit is ``m² as set``; quantity is the area, not a count."""
    return design_area_m2(item, kind)


def design_type(item: dict) -> str | None:
    value = _text(item.get("design_type")).casefold()
    return value if value in DESIGN_TYPES else None


def _vocab(vocabulary, kind):
    """Active managed rows for ``kind``; ``None`` keeps built-in defaults."""
    if isinstance(vocabulary, dict) and kind in vocabulary:
        return vocabulary.get(kind) or []
    return None


def _vocab_codes(vocabulary, kind, fallback):
    return references._vocab_codes(vocabulary, kind, fallback)


def design_errors(item: dict, vocabulary=None) -> list[str]:
    """Return explicit geometry/design problems, never guessed defaults."""
    value = design_type(item)
    errors: list[str] = []
    if value not in DESIGN_TYPES:
        return ["design_type_unknown"]
    glass, glass_errors = _item_specs(item, "glass",
                                      _vocab(vocabulary, "glass"))
    louver, louver_errors = _item_specs(item, "louver",
                                        _vocab(vocabulary, "louver"))
    errors.extend(glass_errors)
    errors.extend(louver_errors)
    groove_lines = item.get("groove_lines")
    try:
        groove_lines = int(groove_lines) if groove_lines not in (None, "") else 0
    except (TypeError, ValueError):
        errors.append("groove_lines_invalid")
        groove_lines = 0
    if value == "plain":
        if not glass and not louver and groove_lines == 0:
            return errors
        errors.append("design_specs_present_for_plain")
    if value == "grooveline" and groove_lines <= 0:
        errors.append("groove_lines_required")
    if value == "glass" and not glass:
        errors.append("glass_specs_required")
    if value == "louver" and not louver:
        errors.append("louver_specs_required")
    if value == "mixed" and not (glass or louver or groove_lines > 0):
        errors.append("design_mixed_requires_specs")
    width = item.get("width_mm")
    height = item.get("height_mm")
    leaf_widths = item.get("leaf_widths_mm")
    leaf_width = None
    if isinstance(leaf_widths, (list, tuple)) and leaf_widths:
        try:
            leaf_width = max(float(entry) for entry in leaf_widths)
        except (TypeError, ValueError):
            leaf_width = None
    if leaf_width is None:
        try:
            leaf_width = float(width) if width not in (None, "") else None
        except (TypeError, ValueError):
            leaf_width = None
    try:
        height_value = float(height) if height not in (None, "") else None
    except (TypeError, ValueError):
        height_value = None
    for kind, specs in (("glass", glass), ("louver", louver)):
        for index, spec in enumerate(specs):
            if leaf_width is not None and spec["width_mm"] > leaf_width + 0.01:
                errors.append(f"{kind}_geometry_exceeds_leaf")
            if height_value is not None and spec["height_mm"] > height_value + 0.01:
                errors.append(f"{kind}_geometry_exceeds_leaf")
    return sorted(set(errors))


def edging_state(item: dict) -> dict:
    """Explicit edging material/type.  Blank is unknown, never ``none``."""
    material = _text(item.get("edging_material"))
    edge_type = _text(item.get("edging_type"))
    material_none = material.casefold() == "none"
    type_none = edge_type.casefold() == "none"
    # A deliberate "no edging" choice is type=none with no material.  An
    # explicit type=none plus a material is contradictory, and a material
    # named "none" without type=none is incomplete rather than silently free.
    no_edging = type_none and (not material or material_none)
    errors: list[str] = []
    if not material and not edge_type:
        explicit = False
    elif no_edging:
        explicit = True
    elif not material or not edge_type:
        explicit = True
        errors.append("edging_field_incomplete")
    else:
        explicit = True
    if material_none and not type_none:
        errors.append("edging_none_inconsistent")
    if type_none and material and not material_none:
        errors.append("edging_none_inconsistent")
    return {
        "material": material or None,
        "type": edge_type or None,
        "explicit": explicit,
        "none": no_edging,
        "invalid": bool(errors),
        "errors": sorted(set(errors)),
    }


def mandatory_blockers(item: dict, rules=None, vocabulary=None) -> list[dict]:
    """Fields the attached workbook marks mandatory on the *quotation*.

    These do not gate a partial estimate; they gate final QT generation.
    ``rules`` is the Master-managed ``{field: required}`` map (``None`` =
    every MOM field required, the historical default).  An explicitly
    optional field leaves only *invalid* values blocking: a blank optional
    field produces no blocker, but an unresolvable core/series or inconsistent
    edging still does.  Optional ``design_type`` with no value skips design
    detail checks; a chosen design is still checked.
    """
    if not isinstance(item, dict):
        return []
    rules = rules if isinstance(rules, dict) else {}
    vocabulary = vocabulary if isinstance(vocabulary, dict) else None
    series_rows = _vocab(vocabulary, "series") if vocabulary else None

    def is_required(field: str) -> bool:
        if field in references.ALWAYS_REQUIRED_FIELDS:
            return True
        value = rules.get(field)
        return True if value is None else bool(value)

    blockers: list[dict] = []
    edging = edging_state(item)
    for field, label in MANDATORY_FIELDS:
        value = item.get(field)
        blank = value is None or (isinstance(value, str) and not value.strip())
        required = is_required(field)
        if field == "panel_series":
            resolved = resolve_series(item, series_rows)
            if resolved["value"] is None:
                if required or not blank:
                    blockers.append({
                        "item_id": item.get("id"), "field": field, "label": label,
                        "code": "series_unknown",
                        "message": "Finishing/seri panel belum salah satu dari "
                                   "Daiken Premiere, Daiken Luxure, Daiken Luxure Diamond.",
                    })
            continue
        if field == "core":
            core_rows = _vocab(vocabulary, "core") if vocabulary else None
            normalized = references.normalize_core_managed(value, core_rows)
            canonical = normalized["normalized"]
            if core_rows is not None and canonical is not None:
                # Explicit Master list: a core resolving only through the
                # built-in aliases to a deactivated/removed code is not
                # accepted for final QT.  Membership in the active managed
                # rows decides, never the built-in fallback.
                active_codes = {
                    _text(entry.get("code") if isinstance(entry, dict) else entry).casefold()
                    for entry in (core_rows or [])
                }
                if canonical.casefold() not in active_codes:
                    canonical = None
            if not canonical:
                if required or not blank:
                    blockers.append({
                        "item_id": item.get("id"), "field": field, "label": label,
                        "code": "core_unresolved",
                        "message": "Core harus salah satu dari 9 konstruksi resmi; "
                                   "%r belum dapat dipetakan." % (value or "kosong"),
                    })
            continue
        if field == "edging_material" and edging["none"]:
            continue
        if blank and required:
            blockers.append({
                "item_id": item.get("id"), "field": field, "label": label,
                "code": "mandatory_field_missing",
                "message": "%s wajib diisi sebelum QT final." % label,
            })
    design = design_errors(item, vocabulary)
    if is_required("design_type") or _text(item.get("design_type")):
        if design and design != ["design_type_unknown"]:
            field = "design_type"
            if design == ["groove_lines_required"]:
                field = "groove_lines"
            elif design == ["glass_specs_required"]:
                field = "glass_specs"
            elif design == ["louver_specs_required"]:
                field = "louver_specs"
            blockers.append({
                "item_id": item.get("id"), "field": field,
                "label": MANDATORY_LABELS["design_type"],
                "code": "design_incomplete",
                "message": "Design pintu belum lengkap: %s." % ", ".join(design),
            })
    if edging["invalid"]:
        blockers.append({
            "item_id": item.get("id"), "field": "edging_material",
            "label": MANDATORY_LABELS["edging_material"],
            "code": "edging_invalid",
            "message": "Edging tidak konsisten: %s." % ", ".join(edging["errors"]),
        })
    return blockers


QUOTE_EXCLUDED_STATUSES = ("candidate", "rejected", "excluded")

# One estimator decision can cover several mandatory columns.  Edging material
# and edging type are one decision ("Edging"), not two, and design details all
# belong to one design decision.  The board and the final-QT gate group by this
# key so two doors missing the same two edging fields read as *one* decision
# with codes P4/P5 instead of "4 items incomplete".
DECISION_GROUPS = {
    "edging_material": ("edging", "Edging", 10),
    "edging_type": ("edging", "Edging", 10),
    "panel_series": ("series", "Finishing / seri panel", 20),
    "core": ("core", "Core", 30),
    "design_type": ("design", "Design pintu", 40),
    "groove_lines": ("design", "Design pintu", 40),
    "glass_specs": ("design", "Design pintu", 40),
    "louver_specs": ("design", "Design pintu", 40),
}


def _decision_meta(field: str) -> tuple[str, str, int]:
    if field in DECISION_GROUPS:
        return DECISION_GROUPS[field]
    return (field or "other", MANDATORY_LABELS.get(field, field or "Lainnya"), 90)


def qt_decisions(blockers: Any) -> list[dict]:
    """Group repeated mandatory blockers into distinct decisions.

    ``blockers`` is the flat output of :func:`final_qt_blockers`.  The grouped
    result never hides a blocker: every source row is counted in
    ``gap_count`` and every door code is listed once in ``codes``.
    """
    groups: dict[str, dict] = {}
    if not isinstance(blockers, (list, tuple)):
        return []
    for blocker in blockers:
        if not isinstance(blocker, dict):
            continue
        field = _text(blocker.get("field"))
        key, label, rank = _decision_meta(field)
        entry = groups.get(key)
        if entry is None:
            entry = {
                "key": key,
                "group_label": label,
                "rank": rank,
                "fields": [],
                "labels": [],
                "codes": [],
                "item_ids": [],
                "messages": [],
                "gap_count": 0,
            }
            groups[key] = entry
        if field and field not in entry["fields"]:
            entry["fields"].append(field)
        field_label = _text(blocker.get("label"))
        if field_label and field_label not in entry["labels"]:
            entry["labels"].append(field_label)
        code = _text(blocker.get("item_code"))
        if code and code not in entry["codes"]:
            entry["codes"].append(code)
        item_id = _text(blocker.get("item_id"))
        if item_id and item_id not in entry["item_ids"]:
            entry["item_ids"].append(item_id)
        message = _text(blocker.get("message"))
        if message and message not in entry["messages"]:
            entry["messages"].append(message)
        entry["gap_count"] += 1
    decisions = sorted(groups.values(), key=lambda entry: entry["rank"])
    for entry in decisions:
        entry.pop("rank", None)
        codes = ", ".join(entry["codes"]) or "item terkait"
        entry["codes_text"] = codes
        entry["action"] = "Lengkapi %s untuk %s." % (entry["group_label"].lower(), codes)
        entry["summary"] = "%s · %s" % (entry["group_label"], codes)
    return decisions


def qt_summary(items: Any, blockers: Any, rules=None) -> dict:
    """Counts for the final-QT gate, independent from reading completeness."""
    quote_items = [
        item for item in (items or [])
        if isinstance(item, dict)
        and _text(item.get("status")).casefold() not in QUOTE_EXCLUDED_STATUSES
    ]
    rows = [row for row in (blockers or []) if isinstance(row, dict)]
    missing_pairs = {
        (_text(row.get("item_id")), _text(row.get("field")))
        for row in rows
        if row.get("code") in ("mandatory_field_missing", "series_unknown", "core_unresolved")
        and row.get("field") in MANDATORY_LABELS
    }
    required_count = 0
    for field, _label in MANDATORY_FIELDS:
        if field in references.ALWAYS_REQUIRED_FIELDS:
            required_count += 1
        elif isinstance(rules, dict) and field in rules:
            required_count += 1 if rules.get(field) else 0
        else:
            required_count += 1
    total = len(quote_items) * required_count
    blocked_items = {
        _text(row.get("item_id")) for row in rows if _text(row.get("item_id"))
    }
    return {
        "items": len(quote_items),
        "blocked_items": len(blocked_items),
        "decisions": len(qt_decisions(rows)),
        "field_gaps": len(rows),
        "field_coverage": {
            "per_item": required_count,
            "total": total,
            "present": max(0, total - len(missing_pairs)),
        },
    }


def final_qt_blockers(items: Any, rules=None, vocabulary=None) -> list[dict]:
    """Mandatory-field blockers for items that would enter the final QT."""
    rows: list[dict] = []
    if not isinstance(items, (list, tuple)):
        return rows
    for item in items:
        if not isinstance(item, dict):
            continue
        status = _text(item.get("status")).casefold()
        if status in QUOTE_EXCLUDED_STATUSES:
            continue
        for blocker in mandatory_blockers(item, rules, vocabulary):
            rows.append({**blocker, "item_id": item.get("id"),
                         "item_code": item.get("code")})
    return rows


def options(vocabulary=None) -> dict:
    """Dropdown values exposed to the editor/completion UI.

    With Master-managed ``vocabulary`` the lists come from the active
    reference rows (an empty list stays empty); without it the built-in
    workbook lists are returned unchanged.
    """
    def pairs(kind, fallback):
        if isinstance(vocabulary, dict) and kind in vocabulary:
            result = []
            for entry in vocabulary.get(kind) or []:
                if isinstance(entry, dict):
                    code = _text(entry.get("code"))
                    label = _text(entry.get("label")) or code
                else:
                    code = label = _text(entry)
                if code:
                    result.append({"value": code, "label": label})
            return result
        return [{"value": value, "label": label} for value, label in fallback]

    return {
        "series": pairs("series", SERIES_OPTIONS),
        "design": pairs("design", DESIGN_OPTIONS),
        "edging_material": pairs("edging_material", EDGING_MATERIAL_OPTIONS),
        "edging_type": pairs("edging_type", EDGING_TYPE_OPTIONS),
        "glass": pairs("glass", tuple((c, c) for c in references.GLASS_MATERIALS)),
        "louver": pairs("louver", tuple((c, c) for c in references.LOUVER_MATERIALS)),
    }
