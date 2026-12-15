"""Canonical substrate and core vocabulary for the LINTEL quotation flow.

The catalog prices four different honeycomb/particle/wood cores separately.
A drawing that merely says "Honeycomb" must therefore never be auto-priced as
one of them.  Normalization is explicit, lossless and reversible: the raw
imported text is always returned beside the canonical value.
"""

from __future__ import annotations

import re
import unicodedata

SUBSTRATES = ("Plywood", "HMR", "MDF")

# Section 13 of the 2027 price list allows door leaves from T35 to T55 mm;
# the printed panel tables (9.1/9.2) only price t40.  A value outside this
# range is not a panel thickness at all - in the legacy rows the
# opening width (850/920/750/1200) had been copied into the thickness cell.
DOOR_THICKNESS_MIN_MM = 35.0
DOOR_THICKNESS_MAX_MM = 55.0


def door_thickness_in_range(value) -> bool:
    """True only for a plausible catalogue door thickness (T35-T55 mm)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return DOOR_THICKNESS_MIN_MM <= number <= DOOR_THICKNESS_MAX_MM

CORES = (
    "Hollow Core",
    "Composite Mix Core",
    "PB Core",
    "Paper Honeycomb",
    "MDF Honeycomb",
    "Wooden Core",
    "Rockwool",
    "Wooden Core + Rubber Soundproof",
    "PB Core + Rubber Soundproof",
)

# Order matters: the more specific composite rows are tested before their base
# rows, otherwise "Wooden Core + Rubber Soundproof" would collapse to Wooden
# Core and lose a distinct catalog price.
_CORE_ALIASES = (
    ("Wooden Core + Rubber Soundproof", (
        "WOODEN CORE RUBBER SOUNDPROOF", "WOODEN CORE RUBBER",
        "WOODEN RUBBER SOUNDPROOF", "WOOD RUBBER SOUNDPROOF",
        "WOODEN CORE SOUNDPROOF",
    )),
    ("PB Core + Rubber Soundproof", (
        "PB CORE RUBBER SOUNDPROOF", "PB CORE RUBBER", "PB RUBBER SOUNDPROOF",
        "PB RUBBER", "PB CORE SOUNDPROOF",
        "PARTICLE BOARD RUBBER SOUNDPROOF", "PARTICLEBOARD RUBBER SOUNDPROOF",
        "PARTICLE BOARD SOUNDPROOF",
    )),
    ("Paper Honeycomb", (
        "PAPER HONEYCOMB", "PAPER HONEY COMB", "PAPER HONEYCOMB CORE",
        "PAPER HONEYCOMB CORE PAPER", "PAPER HC",
    )),
    ("MDF Honeycomb", (
        "MDF HONEYCOMB", "MDF HONEY COMB", "MDF HONEYCOMB CORE", "MDF HC",
    )),
    ("Composite Mix Core", (
        "COMPOSITE MIX CORE", "COMPOSITE MIX", "COMPOSITE CORE",
        "COMPOSITE",
    )),
    ("Hollow Core", (
        "HOLLOW CORE", "HOLLOWCORE", "HOLLOW CORE CORE", "HOLLOW",
    )),
    ("PB Core", (
        "PB CORE", "PB", "PARTICLE BOARD", "PARTICLEBOARD", "PARTICLE BOARD CORE",
    )),
    ("Wooden Core", (
        "WOODEN CORE", "WOOD CORE", "SOLID WOOD CORE", "WOODEN",
    )),
    ("Rockwool", (
        "ROCKWOOL", "ROCK WOOL", "ROCKWOOL CORE", "MINERAL WOOL",
    )),
)

_SUBSTRATE_ALIASES = (
    ("Plywood", ("PLYWOOD", "PLY WOOD", "KAYU LAPIS", "PLY")),
    ("HMR", ("HMR", "HIGH MOISTURE RESISTANT")),
    ("MDF", ("MDF", "MEDIUM DENSITY FIBERBOARD", "MEDIUM DENSITY FIBREBOARD")),
)


def _key(value) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).upper()
    text = re.sub(r"[^A-Z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _match(value, aliases):
    key = _key(value)
    if not key:
        return None
    padded = f" {key} "
    for canonical, candidates in aliases:
        for candidate in candidates:
            if f" {candidate} " in padded:
                return canonical
    return None


def _result(raw, normalized, unknown_state="unrecognized"):
    text = "" if raw is None else str(raw).strip()
    if not text:
        state = "empty"
    elif normalized:
        state = "canonical"
    else:
        state = unknown_state
    return {"raw": text, "normalized": normalized, "state": state}


def normalize_core(raw):
    """Return ``{raw, normalized, state}`` for a core description.

    ``normalized`` is None for generic "Honeycomb" and for genuinely custom
    cores.  Callers must keep ``raw`` visible and must not price a None value
    against a guessed §9.3 row.
    """
    return _result(raw, _match(raw, _CORE_ALIASES))


def normalize_substrate(raw):
    return _result(raw, _match(raw, _SUBSTRATE_ALIASES), unknown_state="manual")


def normalize_materials(core=None, substrate=None):
    return {
        "core": normalize_core(core),
        "substrate": normalize_substrate(substrate),
    }


# A catalogue panel is 910 mm (3x7/3x8) or 1210 mm (4x8) wide.  Anything wider
# than this cannot be one leaf of an affordable class: the leaf split must be
# recorded before a panel class can be chosen.
SINGLE_LEAF_MAX_MM = 1050.0
LEAF_UNITS = ("DAUN", "LEAF", "LEAVES", "LEAFS")
# Opening minus recorded leaf widths may differ by the frame reveal, so a small
# gap is not a contradiction.  A larger gap means the leaf list is incomplete or
# describes another opening - never a reason to split the opening by guesswork.
LEAF_SPAN_TOLERANCE_RATIO = 0.03
LEAF_SPAN_TOLERANCE_MIN_MM = 10.0


def _millimetres(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:  # NaN or non-positive
        return None
    return number


def leaf_geometry(item) -> dict:
    """Return the per-leaf geometry of one door opening.

    One component quantity is *per leaf*, while the catalogue panel class is
    chosen from the **widest leaf**, not from the opening width.  A 1200 mm
    opening served by 400 + 800 mm leaves therefore needs a 3x7 panel twice, and
    it must never be compared with the opening as if it were a single 1200 mm
    leaf.

    ``state`` is one of:

    ``single_leaf`` / ``multi_leaf``
        the leaf width is known (``leaf_width_mm``) and consistent with the
        opening; ``leaf_count`` is the number of panels per opening;
    ``leaf_split_missing``
        the opening is wider than one leaf but no leaf split was recorded - the
        split is never invented;
    ``leaf_span_mismatch``
        the recorded leaves do not add up to the opening (more than the frame
        tolerance), so neither the class nor the count can be trusted;
    ``opening_missing``
        there is no usable opening width.
    """

    item = item if isinstance(item, dict) else {}
    opening = _millimetres(item.get("width_mm"))
    unit = str(item.get("quantity_unit") or "").strip().upper()
    raw_widths = item.get("leaf_widths_mm")
    widths = raw_widths if isinstance(raw_widths, (list, tuple)) else []
    leaves = [value for value in (_millimetres(entry) for entry in widths) if value]

    result = {
        "opening_width_mm": opening,
        "unit_counts_leaves": unit in LEAF_UNITS,
        "leaves": leaves,
        "leaf_count": None,
        "leaf_width_mm": None,
        "span_mm": None,
        "state": "opening_missing",
        "note": "Lebar bukaan belum terbaca; kelas panel belum dapat dipilih.",
    }
    if leaves:
        widest = max(leaves)
        result.update({
            "leaf_count": len(leaves),
            "leaf_width_mm": widest,
            "span_mm": sum(leaves),
            "state": "multi_leaf" if len(leaves) > 1 else "single_leaf",
            "note": "Lebar per daun %s mm (%d daun)."
                    % (_format_mm(widest), len(leaves)),
        })
        if opening is not None:
            tolerance = max(LEAF_SPAN_TOLERANCE_MIN_MM, opening * LEAF_SPAN_TOLERANCE_RATIO)
            span = sum(leaves)
            if abs(span - opening) > tolerance:
                result.update({
                    "leaf_count": None,
                    "leaf_width_mm": None,
                    "state": "leaf_span_mismatch",
                    "note": (
                        "Jumlah lebar daun %s mm tidak sama dengan lebar bukaan %s mm; "
                        "kelas panel belum dapat dipilih dan bukaan tidak dibagi otomatis."
                        % (_format_mm(span), _format_mm(opening))
                    ),
                })
        return result
    if opening is None:
        return result
    if unit in LEAF_UNITS:
        result.update({
            "leaf_count": 1,
            "leaf_width_mm": opening,
            "span_mm": opening,
            "state": "single_leaf",
            "note": "Satuan daun: lebar %s mm adalah satu daun." % _format_mm(opening),
        })
        return result
    if opening <= SINGLE_LEAF_MAX_MM:
        result.update({
            "leaf_count": 1,
            "leaf_width_mm": opening,
            "span_mm": opening,
            "state": "single_leaf",
            "note": "Bukaan %s mm masih satu daun." % _format_mm(opening),
        })
        return result
    result.update({
        "state": "leaf_split_missing",
        "note": (
            "Bukaan %s mm lebih lebar dari satu daun, tetapi pembagian daun belum "
            "tercatat; bukaan tidak dibagi otomatis." % _format_mm(opening)
        ),
    })
    return result


def _format_mm(value) -> str:
    if value is None:
        return "?"
    if float(value) == int(float(value)):
        return f"{int(float(value)):,}".replace(",", ".")
    return f"{value:,.1f}".replace(",", ".")


def core_options():
    return [{"value": value, "label": value} for value in CORES]


def substrate_options():
    return [{"value": value, "label": value} for value in SUBSTRATES]


# -- Master-managed vocabulary + mandatory rules ---------------------------
# The server passes the *active* ``master_references`` rows (Master Admin
# maintained) as ``vocabulary``: ``{kind: [{"code", "label", "data"}, ...]}``.
# ``None`` anywhere means "use the built-in defaults", which preserves the
# historical behaviour exactly.  An explicit empty list is a deliberate
# Master choice and is honoured.
GLASS_MATERIALS = ("Clear Glass", "Frosted Glass", "Mirror Glass", "Bronze Glass")
LOUVER_MATERIALS = ("Aluminium Louver", "Wooden Louver", "PVC Louver")

REFERENCE_KINDS = (
    "substrate", "core", "frame_type", "frame_joint",
    "glass", "louver", "series", "design", "edging_material", "edging_type",
)

# Fields a Master may toggle required/optional for final-QT validation.
# Width/height/thickness/quantity stay always-required: they are geometry and
# price integrity, not estimator preference.
CONFIGURABLE_RULE_FIELDS = (
    "panel_series", "substrate", "core", "design_type",
    "edging_material", "edging_type",
)
ALWAYS_REQUIRED_FIELDS = ("thickness_mm", "width_mm", "height_mm", "quantity")


def default_rules() -> list[dict]:
    """Rule rows seeded into ``master_rules``: today every MOM field required."""
    return [
        {"field": "thickness_mm", "required": True, "configurable": False},
        {"field": "width_mm", "required": True, "configurable": False},
        {"field": "height_mm", "required": True, "configurable": False},
        {"field": "quantity", "required": True, "configurable": False},
        *({"field": field, "required": True, "configurable": True}
          for field in CONFIGURABLE_RULE_FIELDS),
    ]


def _vocab_codes(vocabulary, kind, fallback):
    if isinstance(vocabulary, dict) and kind in vocabulary:
        codes = []
        for entry in vocabulary.get(kind) or []:
            if isinstance(entry, dict):
                code = entry.get("code")
            else:
                code = entry
            code = str(code or "").strip()
            if code and code not in codes:
                codes.append(code)
        return codes
    return list(fallback)


def _resolve_material(raw, rows, aliases):
    """Match ``raw`` against managed rows first, then the built-in aliases.

    Managed rows win over the built-in alias table.  A deactivated row is
    simply absent from ``rows`` (the caller passes active rows only), so a
    raw value that used to resolve through that row's code can still match
    a built-in alias pointing at the same canonical code.  That only
    *normalizes* the estimator's typed/stored text for display and gating;
    it never adds a reference row back, never changes the options lists,
    and the final-QT blocker for a managed kind is decided by membership
    in the active managed rows (see ``mom_requirements``, which treats a
    normalized value outside the active list as unresolved).
    """
    key = _key(raw)
    if not key:
        return None
    if isinstance(rows, (list, tuple)):
        for entry in rows:
            if not isinstance(entry, dict):
                continue
            code = str(entry.get("code") or "").strip()
            if not code:
                continue
            candidates = [code]
            data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
            for alias in data.get("aliases") or []:
                candidates.append(str(alias))
            for candidate in candidates:
                candidate_key = _key(candidate)
                if candidate_key and candidate_key == key:
                    return code
                if candidate_key and f" {candidate_key} " in f" {key} ":
                    return code
    return _match(raw, aliases)


def normalize_core_managed(raw, rows):
    return _result(raw, _resolve_material(raw, rows, _CORE_ALIASES))


def normalize_substrate_managed(raw, rows):
    return _result(raw, _resolve_material(raw, rows, _SUBSTRATE_ALIASES),
                   unknown_state="manual")


def resolve_series_db(value, rows):
    """Canonical series code for ``value`` under the managed series list.

    ``rows`` None means the three built-in series (token matching kept, so
    ``Daiken Luxure Diamond`` never collapses to ``Daiken Luxure``).  With
    managed rows, an exact code/label match wins first; token matching then
    applies only within the managed codes.
    """
    text = str(value or "").strip()
    if not text or "olefin" in text.casefold():
        return None
    if rows is None:
        lowered = text.casefold()
        if "luxure" in lowered and "diamond" in lowered:
            return "Luxure Diamond"
        if "luxure" in lowered:
            return "Luxure"
        if "premiere" in lowered:
            return "Premiere"
        return None
    key = _key(text)
    entries = [e for e in (rows or []) if isinstance(e, dict)]
    for entry in entries:
        code = str(entry.get("code") or "").strip()
        label = str(entry.get("label") or code).strip()
        if key in (_key(code), _key(label)):
            return code or None
    lowered = text.casefold()
    matches = []
    for entry in entries:
        code = str(entry.get("code") or "").strip()
        if code and code.casefold() in lowered:
            matches.append(code)
    if not matches:
        return None
    matches.sort(key=len, reverse=True)
    return matches[0]


def default_vocabulary() -> dict:
    return {
        "substrate": [{"code": code, "label": code, "data": {}}
                      for code in SUBSTRATES],
        "core": [{"code": code, "label": code, "data": {}}
                 for code in CORES],
        "frame_type": [],
        "frame_joint": [],
        "glass": [{"code": code, "label": code, "data": {}}
                  for code in GLASS_MATERIALS],
        "louver": [{"code": code, "label": code, "data": {}}
                   for code in LOUVER_MATERIALS],
        "series": [],
        "design": [],
        "edging_material": [],
        "edging_type": [],
    }


def default_references():
    """Rows seeded into ``master_references`` on a fresh database."""
    rows = []
    for position, code in enumerate(SUBSTRATES):
        rows.append({
            "kind": "substrate", "code": code, "label": code,
            "position": position, "data": {},
        })
    for position, code in enumerate(CORES):
        rows.append({
            "kind": "core", "code": code, "label": code,
            "position": position, "data": {},
        })
    rows.extend([
        {"kind": "frame_type", "code": "waku", "label": "WAKU", "position": 0, "data": {}},
        {"kind": "frame_type", "code": "adumanis", "label": "Adu manis", "position": 1, "data": {}},
        {"kind": "frame_type", "code": "tanpa_kusen", "label": "Tanpa kusen", "position": 2, "data": {}},
        {"kind": "frame_joint", "code": "Adu manis", "label": "Adu manis", "position": 0, "data": {}},
        {"kind": "frame_joint", "code": "Demountable", "label": "Demountable", "position": 1, "data": {}},
    ])
    rows.extend(
        {"kind": "glass", "code": code, "label": code, "position": position, "data": {}}
        for position, code in enumerate(GLASS_MATERIALS)
    )
    rows.extend(
        {"kind": "louver", "code": code, "label": code, "position": position, "data": {}}
        for position, code in enumerate(LOUVER_MATERIALS)
    )
    rows.extend([
        {"kind": "series", "code": "Premiere", "label": "Daiken Premiere",
         "position": 0, "data": {}},
        {"kind": "series", "code": "Luxure", "label": "Daiken Luxure",
         "position": 1, "data": {}},
        {"kind": "series", "code": "Luxure Diamond", "label": "Daiken Luxure Diamond",
         "position": 2, "data": {}},
        {"kind": "design", "code": "plain", "label": "Plain / tanpa design khusus",
         "position": 0, "data": {}},
        {"kind": "design", "code": "grooveline", "label": "Grooveline",
         "position": 1, "data": {}},
        {"kind": "design", "code": "glass", "label": "Glass",
         "position": 2, "data": {}},
        {"kind": "design", "code": "louver", "label": "Louver",
         "position": 3, "data": {}},
        {"kind": "design", "code": "mixed", "label": "Kombinasi (grooveline/glass/louver)",
         "position": 4, "data": {}},
        {"kind": "edging_material", "code": "PVC", "label": "PVC",
         "position": 0, "data": {}},
        {"kind": "edging_material", "code": "ABS", "label": "ABS",
         "position": 1, "data": {}},
        {"kind": "edging_material", "code": "Aluminium", "label": "Aluminium",
         "position": 2, "data": {}},
        {"kind": "edging_material", "code": "none", "label": "None (tanpa edging, eksplisit)",
         "position": 3, "data": {}},
        {"kind": "edging_type", "code": "standard", "label": "Standard",
         "position": 0, "data": {}},
        {"kind": "edging_type", "code": "custom", "label": "Custom",
         "position": 1, "data": {}},
        {"kind": "edging_type", "code": "none", "label": "None (tanpa edging, eksplisit)",
         "position": 2, "data": {}},
    ])
    return rows
