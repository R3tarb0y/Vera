"""Pricing engine for Daiken quotations.

The module is deliberately conservative:

* Historical prices are audit data only.  They are never read by
  :func:`calculate_item` or :func:`calculate_project`.
* A price is calculated only when the item quantity is positive and every
  price component is explicitly approved with a boolean ``true``.
* Money arithmetic uses :class:`~decimal.Decimal` and rounds half-up to two
  decimal places.  Binaries floats are never used for accumulation.

Public API
----------
``calculate_item(item, rules=None) -> dict``
    Calculate one item.  Returns exactly ``status``, ``unit_price``,
    ``total_price``, ``components`` and ``blockers``.  ``status`` is ``"ok"``
    when the item can be priced (positive quantity, at least one component,
    every component explicitly approved and priced).  Otherwise it is
    ``"blocked"`` and both money totals are ``None`` so a partial price can
    never be mistaken for a final price.

    Each entry in ``components`` is ``{name, quantity, unit_price, amount,
    approved}``.  ``amount`` is the explicit component amount when supplied,
    otherwise ``quantity * unit_price``.  Missing component quantity means one
    unit.  Unknown values are ``None``, never zero.

``calculate_project(project, rules=None) -> dict``
    Aggregate every item using :func:`calculate_item`.  Returns ``status``,
    ``unit_price`` (sum of item unit prices), ``total_price`` (sum of item
    totals), ``items`` (per-item results with ``id``/``code``/``description``),
    ``components`` (flattened current components), ``blockers`` and
    ``approvable``.  ``approvable`` is true only when the project has at least
    one item and every item is ``"ok"``.  Totals are ``None`` when any item is
    blocked.  Issue/resolution gating is the server's approval responsibility,
    not this pricing module's.

``export_workbook(project, destination, rules=None) -> str | file-like``
    Write a draft XLSX with ``QT``, ``BREAK DOWN`` and ``DATA`` sheets.  The
    same ``rules`` payload is threaded into :func:`calculate_project` so the
    workbook totals always equal ``calculate_project(project, rules)``.
    ``candidate``/``rejected``/unknown item statuses are excluded from quoted
    rows and totals (matching the API); they are kept only in a clearly marked
    audit section of ``DATA``.  ``DATA`` also exports ``quantity_unit``,
    ``source_dimensions`` and ``evidence`` provenance, formula-neutralised like
    every other cell.

Item status contract
--------------------
``normalize_item_status(value)`` returns the canonical status (casefolded,
stripped) from :data:`ITEM_STATUSES`, or ``None`` when the value is unknown.
``is_quoted_item(item)`` uses it: ``candidate``/``rejected`` and any unknown or
malformed status are not quoted; a missing status still counts as quoted.

Rule schema accepted by ``rules``
---------------------------------
Rules are optional and additive; they never overwrite item components and
never contain implicit percentages.  Accepted forms::

    [{"code": "P4", "name": "Harga dasar", "quantity": 1,
      "unit_price": 1000000, "approved": true}]

    {"components": [{"name": "Ongkos kirim", "unit_price": 50000,
                     "approved": true}]}

    {"catalog": [{"code": "P4", "components": [...]}]}

``code``/``item_code``/``applies_to`` select an item code; ``"*"``, ``""``,
``"all"``, ``"semua"`` or omission apply globally.  Only entries with an
explicit ``unit_price`` or ``amount`` become components.  Metadata rules that
use ``value``/``type``/``formula`` are ignored rather than guessed at.

A record that carries its own ``status`` is rule-shaped and contributes only
when that status is ``approved`` (casefolded); draft, unknown or non-string
statuses are ignored even if a child component says ``approved: true``.  A
standalone component entry without a rule status keeps the explicit
``approved: true`` contract.  Approval of a rule never approves its
components: each applied component still needs its own boolean ``approved``
before any price is calculated.
"""

from __future__ import annotations

import math
import os
import tempfile
from datetime import date as _date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

try:  # Shared vocabulary/geometry; stdlib-only, so no import cycle.
    import references as _references
except Exception:  # pragma: no cover - pricing stays importable on its own
    _references = None

MONEY_QUANTUM = Decimal("0.01")
STATUS_OK = "ok"
STATUS_BLOCKED = "blocked"

# Item statuses are a closed vocabulary.  Anything outside it is unknown data
# and must never be quoted: a typo such as ``confirmd`` would otherwise be
# treated as a confirmed item and priced.
ITEM_STATUSES = frozenset({"draft", "confirmed", "candidate", "rejected"})
QUOTED_ITEM_STATUSES = frozenset({"draft", "confirmed"})
EXCLUDED_ITEM_STATUSES = frozenset({"candidate", "rejected"})

# Rule records carry their own approval status.  Only ``approved`` rules may
# contribute price components, whatever their child components claim.
RULE_STATUSES = frozenset({"draft", "approved"})
RULE_STATUS_APPROVED = "approved"

_MISSING = object()
_INVALID = object()


# ---------------------------------------------------------------------------
# Numeric helpers
# ---------------------------------------------------------------------------


def _parse_decimal(value: Any) -> Decimal | object:
    """Return a finite Decimal, ``_MISSING`` for empty, or ``_INVALID``."""
    if value is None:
        return _MISSING
    if isinstance(value, bool):
        return _INVALID
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            return _INVALID
        result = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return _MISSING
        try:
            result = Decimal(text)
        except (InvalidOperation, ValueError):
            return _INVALID
    else:
        return _INVALID
    if not result.is_finite():
        return _INVALID
    try:
        if not math.isfinite(float(result)):
            return _INVALID
    except (OverflowError, ValueError):
        return _INVALID
    return result


def _money(value: Decimal) -> Decimal:
    """Round a Decimal to two decimal places, half-up."""
    try:
        return value.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        # Extreme exponents cannot be represented with cents.  Keep the finite
        # value rather than silently turning it into zero; export guards
        # against non-finite floats.
        return value


def _as_float(value: Decimal | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return 0.0 if number == 0 else number


def _display_name(value: Any, fallback: str) -> str:
    if isinstance(value, str):
        name = value.strip()
        if name:
            return name
    elif value is not None and not isinstance(value, (dict, list, tuple)):
        name = str(value).strip()
        if name:
            return name
    return fallback


def _safe_text(value: Any) -> str | None:
    """Return display text or ``None`` for an unknown value."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "Ya" if value else "Tidak"
    if isinstance(value, (dict, list, tuple)):
        return None
    text = str(value)
    return text if text.strip() else None


# ---------------------------------------------------------------------------
# Components and rules
# ---------------------------------------------------------------------------


def _normalise_component(
    raw: Any, index: int, *, fallback: str = "Komponen"
) -> tuple[dict[str, Any], list[str]]:
    blockers: list[str] = []

    if not isinstance(raw, dict):
        name = f"{fallback} {index}"
        return (
            {
                "name": name,
                "quantity": None,
                "unit_price": None,
                "amount": None,
                "approved": False,
            },
            [f"{name} bukan objek komponen yang valid."],
        )

    name = _display_name(raw.get("name"), f"{fallback} {index}")

    approved = False
    approval = raw.get("approved")
    if approval is True:
        approved = True
    elif approval is False:
        blockers.append(f"Komponen '{name}' belum disetujui.")
    elif approval is None:
        blockers.append(
            f"Status persetujuan komponen '{name}' harus boolean eksplisit "
            "(true/false)."
        )
    else:
        blockers.append(
            f"Status persetujuan komponen '{name}' harus boolean eksplisit, "
            "bukan teks atau angka."
        )

    quantity_raw = raw.get("quantity")
    quantity = _parse_decimal(quantity_raw)
    if quantity is _MISSING:
        quantity = Decimal(1)
    elif quantity is _INVALID:
        quantity = None
        blockers.append(f"Jumlah komponen '{name}' tidak valid.")
    elif quantity <= 0:
        quantity = None
        blockers.append(f"Jumlah komponen '{name}' harus lebih dari 0.")

    unit_raw = _parse_decimal(raw.get("unit_price"))
    unit_price: Decimal | None
    if unit_raw is _MISSING:
        unit_price = None
    elif unit_raw is _INVALID:
        unit_price = None
        blockers.append(f"Harga satuan komponen '{name}' tidak valid.")
    elif unit_raw < 0:
        unit_price = None
        blockers.append(f"Harga satuan komponen '{name}' tidak boleh negatif.")
    else:
        unit_price = _money(unit_raw)

    amount_raw = _parse_decimal(raw.get("amount"))
    amount: Decimal | None
    if amount_raw is _MISSING:
        amount = None
    elif amount_raw is _INVALID:
        amount = None
        blockers.append(f"Jumlah harga komponen '{name}' tidak valid.")
    elif amount_raw < 0:
        amount = None
        blockers.append(f"Jumlah harga komponen '{name}' tidak boleh negatif.")
    else:
        amount = _money(amount_raw)

    if amount is None and unit_price is not None and quantity is not None:
        amount = _money(quantity * unit_raw)
    if amount is None and amount_raw is _MISSING and unit_raw is _MISSING:
        blockers.append(
            f"Komponen '{name}' belum memiliki harga (unit_price/amount)."
        )

    return (
        {
            "name": name,
            "quantity": quantity,
            "unit_price": unit_price,
            "amount": amount,
            "approved": approved,
        },
        blockers,
    )


def _selector_matches(selector: Any, item_code: Any) -> bool:
    if selector is None:
        return True
    if isinstance(selector, (list, tuple, set)):
        return any(_selector_matches(part, item_code) for part in selector)
    text = str(selector).strip().casefold()
    if text in ("", "*", "all", "semua"):
        return True
    return text == str(item_code or "").strip().casefold()


def _rule_selector(entry: dict[str, Any]) -> Any:
    for key in ("applies_to", "item_code", "code"):
        if key in entry:
            return entry.get(key)
    return None


def _looks_like_component(entry: dict[str, Any]) -> bool:
    return "unit_price" in entry or "amount" in entry


def _rule_approval_status(record: dict[str, Any]) -> str | None:
    """Return the record's own rule status, or ``None`` if it has none.

    ``None`` marks a standalone component entry (no rule wrapper), which keeps
    the explicit ``approved: true`` component contract.  Any other value must
    normalise to ``approved`` before the record can contribute a price.
    """
    if "status" not in record:
        return None
    value = record.get("status")
    if not isinstance(value, str):
        return ""  # present but unusable, so never approved
    return value.strip().casefold()


def _rule_is_approved(record: dict[str, Any]) -> bool:
    """True for standalone components or records whose status is approved."""
    status = _rule_approval_status(record)
    return status is None or status == RULE_STATUS_APPROVED


def _iter_rule_components(rules: Any, item_code: Any):
    """Yield explicit, matching component entries from flexible rule shapes.

    Rule-shaped records (anything carrying a ``status``) contribute only when
    that status is ``approved``; draft, unknown or malformed statuses are
    ignored even when a child component says ``approved: true``.  A rule never
    approves its own components, so the component approval check still applies
    downstream.
    """
    groups: list[Any] = []
    if isinstance(rules, dict):
        handled = False
        if isinstance(rules.get("components"), (list, tuple)):
            groups.append(rules)
            handled = True
        if isinstance(rules.get("catalog"), (list, tuple)):
            groups.extend(rules["catalog"])
            handled = True
        if not handled:
            groups.append(rules)
    elif isinstance(rules, (list, tuple)):
        groups.extend(rules)

    for group in groups:
        if not isinstance(group, dict):
            continue
        if not _rule_is_approved(group):
            continue
        if not _selector_matches(_rule_selector(group), item_code):
            continue
        nested = group.get("components")
        if isinstance(nested, (list, tuple)):
            for entry in nested:
                if not isinstance(entry, dict):
                    continue
                if not _rule_is_approved(entry):
                    continue
                selector = entry.get("applies_to", entry.get("item_code"))
                if selector is None or _selector_matches(selector, item_code):
                    if _looks_like_component(entry):
                        yield entry
        elif _looks_like_component(group):
            yield group


def _normalise_components(
    item: dict[str, Any], rules: Any
) -> tuple[list[dict[str, Any]], list[str]]:
    blockers: list[str] = []
    raw_components = item.get("components", [])

    if raw_components is None:
        raw_components = []
    if not isinstance(raw_components, (list, tuple)):
        blockers.append("Daftar komponen harga item tidak valid.")
        raw_components = []

    components: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_components, start=1):
        component, component_blockers = _normalise_component(raw, index)
        components.append(component)
        blockers.extend(component_blockers)

    for index, raw in enumerate(
        _iter_rule_components(rules, item.get("code")), start=1
    ):
        component, component_blockers = _normalise_component(
            raw, index, fallback="Komponen aturan"
        )
        components.append(component)
        blockers.extend(component_blockers)

    if not components:
        blockers.append(
            "Belum ada komponen harga; harga satuan tidak dapat dihitung."
        )

    return components, blockers


# ---------------------------------------------------------------------------
# Item and project calculation
# ---------------------------------------------------------------------------


def _af_exclusion_reason(item: Any) -> str | None:
    """Return the AF exclusion reason when the scope excludes this type."""
    if not isinstance(item, dict):
        return None
    af = item.get("af")
    if not isinstance(af, dict):
        return None
    applicability = str(af.get("applicability") or "").strip().casefold()
    if applicability != "excluded":
        return None
    evidence = af.get("evidence")
    if isinstance(evidence, str) and evidence.strip():
        return (
            "Dikecualikan oleh lingkup AF"
            f" ({evidence.strip()}): tidak dihitung dalam penawaran."
        )
    return "Dikecualikan oleh lingkup AF: tidak dihitung dalam penawaran."


def _calculate_item(item: Any, rules: Any = None, catalog_entries: Any = None) -> dict[str, Any]:
    """Internal calculation that keeps exact Decimals for aggregation."""
    if not isinstance(item, dict):
        return {
            "status": STATUS_BLOCKED,
            "unit_price": None,
            "total_price": None,
            "components": [],
            "blockers": ["Item bukan objek yang valid."],
            "_quantity": None,
        }

    exclusion_reason = _af_exclusion_reason(item)
    if exclusion_reason:
        return {
            "status": STATUS_BLOCKED,
            "unit_price": None,
            "total_price": None,
            "components": [],
            "blockers": [exclusion_reason],
            "_quantity": None,
        }

    blockers: list[str] = []

    quantity = _parse_decimal(item.get("quantity"))
    if quantity is _MISSING:
        quantity = None
        blockers.append(
            "Jumlah item wajib diisi dan harus berupa angka berhingga."
        )
    elif quantity is _INVALID:
        quantity = None
        blockers.append("Jumlah item tidak valid (harus angka berhingga).")
    elif quantity <= 0:
        quantity = None
        blockers.append("Jumlah item harus lebih dari 0.")

    components, component_blockers = _normalise_components(item, rules)
    blockers.extend(component_blockers)

    # A stored catalog selection is only trusted while its catalog row still
    # exists and is confirmed.  Otherwise the old rate must not reach the quote
    # total; the component stays visible and the item is blocked until a person
    # re-selects a row.
    if catalog_entries is not None:
        index = _catalog_index(catalog_entries)
        for raw in item.get("components") or []:
            if not isinstance(raw, dict) or not raw.get("catalog_id"):
                continue
            entry = index.get(str(raw["catalog_id"]))
            status = str((entry or {}).get("status") or "").strip().casefold()
            label = (
                (entry or {}).get("label")
                or raw.get("name")
                or role_label(raw.get("role"))
                or "Komponen"
            )
            if not isinstance(entry, dict):
                blockers.append(
                    f"Komponen katalog {label} tidak ada lagi di katalog; "
                    "pilih ulang sebelum QT."
                )
            elif entry.get("needs_review") or status in {"draft", "needs_review", "rejected"}:
                blockers.append(
                    f"Komponen katalog {label} belum dikonfirmasi di katalog; "
                    "pilih ulang sebelum QT."
                )

    unit_price: Decimal | None = None
    total_price: Decimal | None = None
    if not blockers and quantity is not None:
        amounts = [component["amount"] for component in components]
        if all(amount is not None for amount in amounts):
            unit_price = _money(sum(amounts, Decimal(0)))
            total_price = _money(unit_price * quantity)
        else:  # defensive: every missing amount already produced a blocker
            blockers.append(
                "Sebagian komponen belum memiliki harga; total belum dihitung."
            )

    return {
        "status": STATUS_OK if not blockers else STATUS_BLOCKED,
        "unit_price": unit_price,
        "total_price": total_price,
        "components": components,
        "blockers": blockers,
        "_quantity": quantity,
    }


def _public_component(component: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": component["name"],
        "quantity": _as_float(component["quantity"]),
        "unit_price": _as_float(component["unit_price"]),
        "amount": _as_float(component["amount"]),
        "approved": component["approved"] is True,
    }


def _public_item(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": result["status"],
        "unit_price": _as_float(result["unit_price"]),
        "total_price": _as_float(result["total_price"]),
        "components": [
            _public_component(component) for component in result["components"]
        ],
        "blockers": list(result["blockers"]),
    }


def calculate_item(item: Any, rules: Any = None,
                   catalog_entries: Any = None) -> dict[str, Any]:
    """Calculate one item; see the module docstring for the contract."""
    return _public_item(_calculate_item(item, rules, catalog_entries))


BASE_ROLES = {"panel", "frame", "waku", "mikiri", "cover"}
ADDON_ROLES = {"core", "finish", "finishing", "grooving", "additional"}
ROLE_LABELS = {
    "panel": "Panel / daun",
    "frame": "Kusen",
    "waku": "Waku",
    "mikiri": "Mikiri",
    "cover": "Cover",
    "core": "Konstruksi inti",
    "finish": "Finishing",
    "finishing": "Finishing",
    "grooving": "Grooving",
    "additional": "Tambahan",
}


def role_kind(role: Any) -> str:
    """Classify a catalog role as structural base or additive add-on."""
    text = str(role or "").strip().casefold()
    if text in BASE_ROLES:
        return "base"
    if text in ADDON_ROLES:
        return "addon"
    return "other"


def role_label(role: Any) -> str:
    text = str(role or "").strip().casefold()
    return ROLE_LABELS.get(text, str(role or "Komponen"))


def _date_value(value: Any):
    text = str(value or "").strip()
    if len(text) < 10:
        return None
    try:
        return _date.fromisoformat(text[:10])
    except ValueError:
        return None


def _catalog_periods(entries: Any) -> list[tuple[Any, Any]]:
    periods: list[tuple[Any, Any]] = []
    for entry in entries if isinstance(entries, (list, tuple)) else []:
        if not isinstance(entry, dict):
            continue
        pricelist = entry.get("pricelist") if isinstance(entry.get("pricelist"), dict) else {}
        start = _date_value(pricelist.get("valid_from") or entry.get("valid_from"))
        end = _date_value(pricelist.get("valid_to") or entry.get("valid_to"))
        if start or end:
            periods.append((start, end))
    return periods


def catalog_validity(project: Any, entries: Any) -> tuple[str, list[str]]:
    """Return the PO-vs-catalog validity state plus human warnings.

    ``unconfirmed`` still permits a clearly conditional estimate.  ``invalid``
    (an explicit PO date outside every known catalog period) never produces a
    valid estimate; rates remain visible only as reference prices.
    """
    project = project if isinstance(project, dict) else {}
    po_date = _date_value(project.get("po_date"))
    if po_date is None:
        return "unconfirmed", [
            "Tanggal PO belum diisi; estimasi ini kondisional dan belum terverifikasi.",
        ]
    periods = _catalog_periods(entries)
    if not periods:
        return "valid", []
    for start, end in periods:
        if (start is None or po_date >= start) and (end is None or po_date <= end):
            return "valid", []
    starts = [start for start, _end in periods if start is not None]
    ends = [end for _start, end in periods if end is not None]
    window = ""
    if starts and ends:
        window = " (%s s.d. %s)" % (min(starts).isoformat(), max(ends).isoformat())
    return "invalid", [
        "Tanggal PO %s di luar masa berlaku katalog%s; tidak ada estimasi valid."
        % (po_date.isoformat(), window),
    ]


def _catalog_index(entries: Any) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for entry in entries if isinstance(entries, (list, tuple)) else []:
        if isinstance(entry, dict) and entry.get("id"):
            index[str(entry["id"])] = entry
    return index


def _catalog_sourced(component: dict) -> bool:
    return bool(
        component.get("catalog_id")
        or component.get("proposed")
        or str(component.get("source") or "").strip().casefold() == "catalog"
    )


def _dedupe_for_estimate(raw_components: Any) -> list[dict]:
    """Keep one component per role, preferring a stored override.

    Review merges stored components and automatic proposals separately; without
    this guard an override plus its proposal would be summed twice.
    """
    if not isinstance(raw_components, (list, tuple)):
        return []
    kept: list[dict] = []
    by_role: dict[str, int] = {}
    for raw in raw_components:
        if not isinstance(raw, dict):
            continue
        role = str(raw.get("role") or "").strip().casefold()
        if not role:
            kept.append(dict(raw))
            continue
        existing_index = by_role.get(role)
        if existing_index is None:
            by_role[role] = len(kept)
            kept.append(dict(raw))
            continue
        existing = kept[existing_index]
        existing_manual = not bool(existing.get("proposed"))
        new_manual = not bool(raw.get("proposed"))
        if new_manual and not existing_manual:
            kept[existing_index] = dict(raw)
    return kept


def _estimate_exclusion(item: dict, raw: dict, component: dict, entry: dict | None,
                        validity_status: str, catalog_known: bool = True) -> str | None:
    """Return why a priced component must stay out of the applicable subtotal."""
    if component.get("amount") is None:
        return "missing_price" if component.get("unit_price") is None else "invalid_amount"
    if raw.get("applicable") is False:
        return "not_applicable"
    validity = raw.get("validity")
    if isinstance(validity, dict):
        status = str(validity.get("status") or "").strip().casefold()
        if status in {"not_applicable", "invalid", "expired"}:
            return "date_invalid"
    if validity_status == "invalid" and _catalog_sourced(raw):
        return "date_invalid"
    if catalog_known and raw.get("catalog_id"):
        if not isinstance(entry, dict):
            return "catalog_entry_missing"
        entry_status = str(entry.get("status") or "").strip().casefold()
        if entry.get("needs_review") or entry_status in {"draft", "needs_review", "rejected"}:
            return "catalog_entry_invalid"
    role = str(raw.get("role") or "").strip().casefold()
    if role != "panel" or not isinstance(entry, dict):
        return None
    attributes = entry.get("attributes") if isinstance(entry.get("attributes"), dict) else {}
    substrate = _safe_text(item.get("substrate"))
    entry_substrate = _safe_text(attributes.get("substrate"))
    if entry_substrate and not substrate:
        return "substrate_unknown"
    entry_thickness = _parse_decimal(attributes.get("thickness_mm"))
    item_thickness = _parse_decimal(item.get("thickness_mm"))
    if (entry_thickness not in (_MISSING, _INVALID)
            and item_thickness not in (_MISSING, _INVALID)
            and entry_thickness and item_thickness
            and entry_thickness != item_thickness):
        return "thickness_not_in_table"
    dimensions = attributes.get("dimensions_mm")
    if isinstance(dimensions, dict):
        max_width = _parse_decimal(dimensions.get("width_mm"))
        max_height = _parse_decimal(dimensions.get("height_mm"))
        geometry = _leaf_geometry(item)
        state = geometry.get("state")
        # A component quantity is per leaf; the panel class is the widest leaf.
        # Never compare the opening width as if it were one leaf, and never
        # divide an unresolved opening by guesswork.
        if state in ("leaf_split_missing", "leaf_span_mismatch", "opening_missing"):
            return state
        width = geometry.get("leaf_width_mm")
        height = _parse_decimal(item.get("height_mm"))
        if (max_width not in (_MISSING, _INVALID) and width not in (_MISSING, _INVALID)
                and max_width and width and width > max_width):
            return "panel_too_small"
        if (max_height not in (_MISSING, _INVALID) and height not in (_MISSING, _INVALID)
                and max_height and height and height > max_height):
            return "panel_too_small"
    return None


def _leaf_geometry(item: Any) -> dict:
    """One shared per-leaf geometry for the estimator.

    Falls back to a minimal shape if :mod:`references` is unavailable so the
    pricing module stays importable on its own.  The fallback never invents a
    leaf split: a wide opening stays unresolved.
    """

    if _references is not None:
        return _references.leaf_geometry(item)
    width = _parse_decimal(item.get("width_mm") if isinstance(item, dict) else None)
    if width in (_MISSING, _INVALID) or not width:
        return {"state": "opening_missing", "leaf_width_mm": None,
                "opening_width_mm": None}
    return {"state": "single_leaf", "leaf_width_mm": width,
            "opening_width_mm": width}


def _exclusion_note(reason: str, raw: dict, entry: dict | None) -> str:
    label = (entry or {}).get("label") or raw.get("name") or role_label(raw.get("role"))
    if reason == "panel_too_small":
        return "%s lebih kecil dari pintu; harga hanya acuan, tidak dijumlahkan." % label
    if reason == "leaf_split_missing":
        return (
            "Bukaan terlalu lebar untuk satu daun, tetapi pembagian daun belum "
            "tercatat; harga %s hanya acuan dan bukaan tidak dibagi otomatis."
            % label
        )
    if reason == "leaf_span_mismatch":
        return (
            "Jumlah lebar daun tidak sama dengan lebar bukaan; harga %s hanya "
            "acuan dan pembagian tidak ditebak." % label
        )
    if reason == "substrate_unknown":
        return "Substrat pintu belum diketahui; harga %s hanya acuan." % label
    if reason == "thickness_not_in_table":
        return "Ketebalan pintu tidak cocok dengan baris %s; harga hanya acuan." % label
    if reason == "date_invalid":
        return "Tanggal PO di luar masa berlaku katalog; harga %s hanya acuan." % label
    if reason == "not_applicable":
        return "Komponen ditandai tidak berlaku; tidak dijumlahkan."
    if reason == "invalid_amount":
        return "Jumlah harga komponen tidak valid; tidak dijumlahkan."
    if reason == "catalog_entry_missing":
        return "%s tidak ada lagi di katalog; pilih ulang, harga lama tidak dipakai." % label
    if reason == "catalog_entry_invalid":
        return "%s belum dikonfirmasi di katalog; harga hanya acuan, tidak dijumlahkan." % label
    return "Harga komponen belum diketahui; tidak dijumlahkan."


def estimate_item(item: Any, components: Any = None, *,
                  project: Any = None, catalog_entries: Any = None) -> dict:
    """Return a clearly-labelled partial estimate from applicable components.

    A component contributes as soon as it has a deterministic valid rate and
    both quantities.  Missing add-ons stay ``None`` (never ``0``) and do not
    block the known subtotal.  Catalog rows that cannot apply (oversize panel,
    unknown substrate, wrong thickness, invalid PO date) remain visible as
    reference prices but never enter the applicable subtotal.  This is still
    not a quotation total and never approves a component.
    """
    if not isinstance(item, dict):
        return {
            "status": "none",
            "estimated_unit_subtotal": None,
            "estimated_total_subtotal": None,
            "verified_unit_subtotal": None,
            "verified_total_subtotal": None,
            "reference_unit_subtotal": None,
            "reference_total_subtotal": None,
            "estimated_component_count": 0,
            "unapproved_component_count": 0,
            "components": [],
            "by_role": [],
            "unknown_roles": [],
            "coverage": "none",
            "notes": ["Item bukan objek yang valid."],
        }

    quantity = _parse_decimal(item.get("quantity"))
    notes: list[str] = []
    quantity_missing = quantity is _MISSING or quantity is _INVALID or quantity <= 0
    quantity_value = None if quantity_missing else quantity
    if quantity_missing:
        notes.append("Jumlah item belum valid; harga satuan tetap tampil, total baris tidak dihitung.")

    payload = dict(item)
    if components is not None:
        payload["components"] = components
    raw_components = _dedupe_for_estimate(payload.get("components"))
    payload["components"] = raw_components
    normalised, validation = _normalise_components(payload, None)
    validity_status, validity_warnings = catalog_validity(project, catalog_entries)
    index = _catalog_index(catalog_entries)

    public_components: list[dict[str, Any]] = []
    by_role: list[dict[str, Any]] = []
    estimated_amounts: list[Decimal] = []
    verified_amounts: list[Decimal] = []
    reference_amounts: list[Decimal] = []
    unapproved = 0
    for position, component in enumerate(normalised):
        raw = raw_components[position] if position < len(raw_components) else {}
        raw = raw if isinstance(raw, dict) else {}
        entry = index.get(str(raw.get("catalog_id"))) if raw.get("catalog_id") else None
        reason = _estimate_exclusion(
            item, raw, component, entry, validity_status,
            catalog_known=catalog_entries is not None,
        )
        amount = component["amount"]
        included = amount is not None and reason is None
        role = str(raw.get("role") or "").strip().casefold()
        kind = role_kind(role)
        if amount is not None:
            if included:
                estimated_amounts.append(amount)
                verified_amounts.append(amount)
            else:
                reference_amounts.append(amount)
        if not component["approved"]:
            unapproved += 1
        status = (
            "included" if included
            else "reference" if amount is not None
            else "unknown"
        )
        note = _exclusion_note(reason, raw, entry) if reason else None
        public_components.append({
            **_public_component(component),
            "role": raw.get("role"),
            "role_label": role_label(raw.get("role")),
            "kind": kind,
            "status": status,
            "included": included,
            "excluded_reason": reason,
            "reference_amount": _as_float(amount) if not included and amount is not None else None,
            "catalog_id": raw.get("catalog_id"),
            "source": raw.get("source"),
            "catalog_label": (entry or {}).get("label"),
            "note": note,
        })
        by_role.append({
            "role": role or None,
            "role_label": role_label(role),
            "kind": kind,
            "status": status,
            "unit_price": _as_float(component["unit_price"]),
            "quantity": _as_float(component["quantity"]),
            "amount": _as_float(amount),
            "included": included,
            "reference_amount": _as_float(amount) if not included and amount is not None else None,
            "catalog_id": raw.get("catalog_id"),
            "catalog_label": (entry or {}).get("label"),
            "source": raw.get("source"),
            "reason": reason,
            "note": note,
        })

    unknown_roles = [
        entry["role"] for entry in by_role
        if entry.get("role") and entry.get("status") == "unknown"
    ]

    def _unit(values: list[Decimal]) -> float | None:
        return _as_float(_money(sum(values, Decimal(0)))) if values else None

    def _total(value: float | None) -> float | None:
        if value is None or quantity_value is None:
            return None
        return _as_float(_money(Decimal(str(value)) * quantity_value))

    estimated_unit = _unit(estimated_amounts)
    verified_unit = _unit(verified_amounts)
    reference_unit = _unit(reference_amounts)
    estimated_total = _total(estimated_unit)
    verified_total = _total(verified_unit)
    reference_total = _total(reference_unit)
    if unapproved:
        term = "%d komponen belum disetujui; angka ini estimasi, bukan total penawaran." % unapproved
    else:
        term = "Estimasi komponen; bukan total penawaran."
    notes.append(term)
    if unknown_roles:
        notes.append(
            "Belum termasuk peran tanpa harga pasti: %s. Tambahkan setelah rate jelas."
            % ", ".join(role_label(role) for role in unknown_roles)
        )
    if validity_status == "unconfirmed":
        notes.append("Estimasi kondisional: tanggal PO belum dikonfirmasi.")
    if verified_unit is None and reference_unit is not None:
        notes.append(
            "Harga katalog yang ada hanya acuan dan tidak dapat dijumlahkan untuk spesifikasi ini."
        )
    coverage = (
        "complete" if verified_unit is not None and not unknown_roles and not quantity_missing
        else "partial" if verified_unit is not None
        else "none"
    )
    if verified_unit is not None:
        status = "estimated"
    elif reference_unit is not None:
        status = "reference"
    else:
        status = "none"
    return {
        "status": status,
        "coverage": coverage,
        "estimated_unit_subtotal": estimated_unit,
        "estimated_total_subtotal": estimated_total,
        "verified_unit_subtotal": verified_unit,
        "verified_total_subtotal": verified_total,
        "reference_unit_subtotal": reference_unit,
        "reference_total_subtotal": reference_total,
        "known_unit_subtotal": verified_unit,
        "known_total_subtotal": verified_total,
        "estimated_component_count": len(estimated_amounts),
        "applicable_component_count": len(verified_amounts),
        "reference_component_count": len(reference_amounts),
        "unknown_component_count": sum(1 for entry in by_role if entry["status"] == "unknown"),
        "unapproved_component_count": unapproved,
        "quantity_missing": quantity_missing,
        "components": public_components,
        "by_role": by_role,
        "unknown_roles": unknown_roles,
        "validity_status": validity_status,
        "validity_warnings": validity_warnings,
        "conditional": validity_status == "unconfirmed",
        "notes": notes,
        "validation_issues": validation,
    }


def estimate_project(items: Any) -> dict[str, Any]:
    """Aggregate :func:`estimate_item` over every item, candidates included.

    The result is never a quotation total.  Items without any known component
    are counted but contribute nothing, and an explicit note keeps the
    distinction visible.
    """
    if not isinstance(items, (list, tuple)):
        return {
            "status": "none",
            "estimated_subtotal": None,
            "items": [],
            "estimated_items": 0,
            "unpriced_items": 0,
            "notes": ["Daftar item tidak valid."],
        }
    results = []
    total = Decimal(0)
    estimated_items = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        estimate = estimate_item(item)
        value = estimate.get("estimated_total_subtotal")
        if value is not None:
            total += Decimal(str(value))
            estimated_items += 1
        results.append({"id": item.get("id"), "code": item.get("code"), **estimate})
    priced_total = _as_float(_money(total)) if estimated_items else None
    return {
        "status": "estimated" if estimated_items else "none",
        "estimated_subtotal": priced_total,
        "items": results,
        "estimated_items": estimated_items,
        "unpriced_items": len(results) - estimated_items,
        "notes": [
            "Subtotal estimasi menjumlahkan komponen yang sudah punya harga, "
            "termasuk komponen yang belum disetujui. Ini bukan quote_total dan "
            "tidak boleh dipakai sebagai approval komersial.",
        ],
    }


def calculate_project(project: Any, rules: Any = None,
                      catalog_entries: Any = None) -> dict[str, Any]:
    """Calculate all project items and decide whether pricing is approvable."""
    if not isinstance(project, dict):
        return {
            "status": STATUS_BLOCKED,
            "unit_price": None,
            "total_price": None,
            "items": [],
            "components": [],
            "blockers": ["Proyek bukan objek yang valid."],
            "approvable": False,
        }

    raw_items = project.get("items")
    blockers: list[str] = []
    if raw_items is None:
        raw_items = []
    if not isinstance(raw_items, (list, tuple)):
        blockers.append("Daftar item proyek tidak valid.")
        raw_items = []
    # AF-excluded types stay visible in Data Pintu and the audit sheet but can
    # never contribute a price, a total, or an approvable row.
    raw_items = [raw for raw in raw_items if not _af_exclusion_reason(raw)]
    if not raw_items:
        blockers.append("Proyek belum memiliki item.")

    item_results: list[dict[str, Any]] = []
    calculated: list[dict[str, Any]] = []
    for index, raw_item in enumerate(raw_items, start=1):
        result = _calculate_item(raw_item, rules, catalog_entries)
        calculated.append(result)

        if isinstance(raw_item, dict):
            item_id = raw_item.get("id")
            code = raw_item.get("code")
            description = raw_item.get("description")
            label = _safe_text(code) or _safe_text(item_id) or f"Item {index}"
        else:
            item_id = code = description = None
            label = f"Item {index}"

        if result["status"] != STATUS_OK:
            for blocker in result["blockers"]:
                blockers.append(f"{label}: {blocker}")

        item_results.append(
            {
                "id": item_id,
                "code": code,
                "description": description,
                **_public_item(result),
            }
        )

    approvable = bool(raw_items) and all(
        result["status"] == STATUS_OK for result in calculated
    )

    unit_price: Decimal | None = None
    total_price: Decimal | None = None
    if approvable:
        unit_price = _money(
            sum((result["unit_price"] for result in calculated), Decimal(0))
        )
        total_price = _money(
            sum((result["total_price"] for result in calculated), Decimal(0))
        )

    return {
        "status": STATUS_OK if approvable else STATUS_BLOCKED,
        "unit_price": _as_float(unit_price),
        "total_price": _as_float(total_price),
        "items": item_results,
        "components": [
            component
            for item_result in item_results
            for component in item_result["components"]
        ],
        "blockers": blockers,
        "approvable": approvable,
    }


# ---------------------------------------------------------------------------
# XLSX draft export
# ---------------------------------------------------------------------------

_EXCEL_UNSAFE_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _openpyxl():
    """Import openpyxl lazily so pricing works without the export extras."""
    from openpyxl import Workbook  # noqa: WPS433 (intentional local import)

    return Workbook


def _sanitize_text(value: str) -> str:
    """Neutralise spreadsheet formula injection and illegal control chars."""
    text = value
    try:  # openpyxl exposes the exact character class it refuses to write
        from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

        text = ILLEGAL_CHARACTERS_RE.sub("", text)
    except Exception:  # pragma: no cover - defensive for older openpyxl
        text = "".join(
            char for char in text if char >= " " or char in "\t\n\r"
        )
    if text.startswith(_EXCEL_UNSAFE_PREFIXES):
        return "'" + text
    return text


def _write_cell(worksheet, row: int, column: int, value: Any):
    """Write a single cell with formula-injection guards and blank unknowns."""
    cell = worksheet.cell(row=row, column=column)
    if value is None:
        return cell
    if isinstance(value, bool):
        value = "Ya" if value else "Tidak"
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return cell
        if number.is_integer():
            value = int(number)
    elif not isinstance(value, str):
        value = str(value)
    if isinstance(value, str):
        if not value.strip():
            return cell
        value = _sanitize_text(value)
    cell.value = value
    return cell


def _styles():
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    return {
        "Alignment": Alignment,
        "Border": Border,
        "Font": Font,
        "PatternFill": PatternFill,
        "Side": Side,
        "thin": Side(style="thin", color="D5DED2"),
        "draft_fill": PatternFill("solid", fgColor="9C2C2C"),
        "head_fill": PatternFill("solid", fgColor="1F4D3A"),
        "section_fill": PatternFill("solid", fgColor="E8F0E5"),
        "total_fill": PatternFill("solid", fgColor="F3F6F1"),
    }


def _title(worksheet, text: str, last_column: int, styles):
    worksheet.merge_cells(
        start_row=1, start_column=1, end_row=1, end_column=last_column
    )
    cell = worksheet.cell(row=1, column=1, value=_sanitize_text(text))
    cell.font = styles["Font"](bold=True, size=14, color="FFFFFF")
    cell.fill = styles["draft_fill"]
    cell.alignment = styles["Alignment"](horizontal="center", vertical="center")
    worksheet.row_dimensions[1].height = 26


def _note(worksheet, row: int, text: str, last_column: int, styles):
    worksheet.merge_cells(
        start_row=row, start_column=1, end_row=row, end_column=last_column
    )
    cell = worksheet.cell(row=row, column=1, value=_sanitize_text(text))
    cell.font = styles["Font"](italic=True, size=9, color="555555")
    cell.alignment = styles["Alignment"](vertical="center", wrap_text=True)
    worksheet.row_dimensions[row].height = 28


def _meta(worksheet, row: int, label: str, value: Any, styles):
    _write_cell(worksheet, row, 1, label).font = styles["Font"](bold=True)
    _write_cell(worksheet, row, 2, value)


def _headers(worksheet, row: int, headers, styles):
    border = styles["Border"](bottom=styles["thin"])
    for column, name in enumerate(headers, start=1):
        cell = worksheet.cell(row=row, column=column, value=name)
        cell.font = styles["Font"](bold=True, color="FFFFFF")
        cell.fill = styles["head_fill"]
        cell.alignment = styles["Alignment"](
            horizontal="center", vertical="center", wrap_text=True
        )
        cell.border = border
    worksheet.row_dimensions[row].height = 30


def _section(worksheet, row: int, text: str, last_column: int, styles):
    worksheet.merge_cells(
        start_row=row, start_column=1, end_row=row, end_column=last_column
    )
    cell = worksheet.cell(row=row, column=1, value=_sanitize_text(text))
    cell.font = styles["Font"](bold=True, color="1F4D3A")
    cell.fill = styles["section_fill"]


def _widths(worksheet, widths):
    from openpyxl.utils import get_column_letter

    for index, width in enumerate(widths, start=1):
        worksheet.column_dimensions[get_column_letter(index)].width = width


def _item_rows(project):
    raw_items = project.get("items")
    if not isinstance(raw_items, (list, tuple)):
        return []
    return list(raw_items)


# Items the estimator has not accepted into the quotation.  The API already
# filters these before pricing; the export must apply the same rule or an
# unpriced candidate silently blanks a valid project total.  The same helpers
# are exported so the server and the workbook cannot drift apart.
def normalize_item_status(value: Any) -> str | None:
    """Return the canonical item status, or ``None`` when it is not known.

    The vocabulary is closed (:data:`ITEM_STATUSES`) and matching ignores case
    and surrounding whitespace.  Unknown values are reported as ``None`` so
    callers can refuse to quote them instead of guessing.
    """
    if not isinstance(value, str):
        return None
    text = value.strip().casefold()
    if text not in ITEM_STATUSES:
        return None
    return text


def is_quoted_item(item: Any) -> bool:
    """True when an item belongs in the quotation's priced rows.

    A missing status means "not classified yet" and stays quoted (legacy
    behaviour).  Any present status must be a known, quotable status:
    ``candidate``/``rejected`` and every unknown or malformed value are
    excluded so an unpriced or unapproved row can never reach ``QT``.
    """
    if not isinstance(item, dict):
        return True
    if _af_exclusion_reason(item):
        return False
    status = item.get("status")
    if status is None:
        return True
    return normalize_item_status(status) in QUOTED_ITEM_STATUSES


def _item_status(item: Any) -> str | None:
    """Return the raw status text for display, or ``None`` when absent."""
    if not isinstance(item, dict):
        return None
    status = item.get("status")
    if status is None:
        return None
    text = str(status).strip()
    return text or None


def _quote_items(project):
    return [raw for raw in _item_rows(project) if is_quoted_item(raw)]


def _excluded_items(project):
    return [raw for raw in _item_rows(project) if not is_quoted_item(raw)]


def _quoted_project(project):
    quoted = dict(project)
    quoted["items"] = _quote_items(project)
    return quoted


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _flat_value(value):
    """Return a scalar cell value; nested structures are not flattened."""
    if isinstance(value, (dict, list, tuple)):
        return None
    return value


def _source_dimension(item, key):
    return _flat_value(_mapping(_mapping(item).get("source_dimensions")).get(key))


def _evidence_value(item, key):
    return _flat_value(_mapping(_mapping(item).get("evidence")).get(key))


def _item_source(item):
    source = item.get("source") if isinstance(item, dict) else None
    if not isinstance(source, dict):
        return None, None
    return source.get("file"), source.get("page")


def _leaf_widths(item):
    values = item.get("leaf_widths_mm") if isinstance(item, dict) else None
    if not isinstance(values, (list, tuple)) or not values:
        return None
    return " x ".join(str(value) for value in values)


def _blocker_text(item_result, label: str | None = None):
    blockers = item_result.get("blockers") or []
    if not blockers:
        return None
    if label:
        return "\n".join(f"{label}: {blocker}" for blocker in blockers)
    return "\n".join(blockers)


def _display_status(status):
    return "ok" if status == STATUS_OK else "blocked"


def _build_qt(worksheet, project, result, styles):
    last_column = 11
    excluded_count = len(_excluded_items(project))
    worksheet.sheet_view.showGridLines = False
    _title(worksheet, "DRAFT — PENAWARAN HARGA (BELUM FINAL)", last_column, styles)
    _note(
        worksheet,
        2,
        "Harga aktual hanya berasal dari komponen yang disetujui. "
        "Harga historis tidak dipakai untuk penawaran; audit terpisah ada di sheet DATA. "
        "Item kandidat/ditolak tidak dihitung dan tidak tampil di sini.",
        last_column,
        styles,
    )

    _meta(worksheet, 4, "Proyek", project.get("name"), styles)
    _meta(worksheet, 5, "Pelanggan", project.get("customer"), styles)
    _meta(worksheet, 6, "AF Quantity", project.get("af_quantity"), styles)
    _meta(worksheet, 7, "Status Harga", _display_status(result["status"]), styles)
    _meta(worksheet, 8, "Total Proyek (Rp)", result["total_price"], styles)
    _meta(worksheet, 9, "Jumlah Item", len(result["items"]), styles)
    if excluded_count:
        _meta(
            worksheet,
            10,
            "Item Dikecualikan (tidak dihitung)",
            excluded_count,
            styles,
        )

    headers = [
        "No",
        "Kode",
        "Deskripsi",
        "Qty",
        "Tebal (mm)",
        "Lebar (mm)",
        "Tinggi (mm)",
        "Harga Satuan",
        "Total Harga",
        "Status Harga",
        "Blocker",
    ]
    header_row = 12 if excluded_count else 11
    _headers(worksheet, header_row, headers, styles)

    row = header_row + 1
    for index, (raw_item, item_result) in enumerate(
        zip(_quote_items(project), result["items"]), start=1
    ):
        raw = raw_item if isinstance(raw_item, dict) else {}
        label = _safe_text(raw.get("code")) or _safe_text(raw.get("id")) or f"Item {index}"
        values = [
            index,
            raw.get("code"),
            raw.get("description"),
            raw.get("quantity"),
            raw.get("thickness_mm"),
            raw.get("width_mm"),
            raw.get("height_mm"),
            item_result["unit_price"],
            item_result["total_price"],
            _display_status(item_result["status"]),
            _blocker_text(item_result, label),
        ]
        for column, value in enumerate(values, start=1):
            cell = _write_cell(worksheet, row, column, value)
            if column in (4, 5, 6, 7):
                cell.number_format = "0.###"
            if column in (8, 9):
                cell.number_format = "#,##0.00"
            if column == 11:
                cell.alignment = styles["Alignment"](wrap_text=True, vertical="top")
        row += 1

    if not result["items"]:
        worksheet.cell(row=row, column=1, value=1)
        worksheet.cell(
            row=row,
            column=3,
            value=_sanitize_text("Belum ada item pada proyek ini."),
        )
        row += 1

    total_row = row + 1
    worksheet.merge_cells(
        start_row=total_row, start_column=1, end_row=total_row, end_column=8
    )
    total_label = worksheet.cell(row=total_row, column=1, value="TOTAL PROYEK")
    total_label.font = styles["Font"](bold=True)
    total_label.alignment = styles["Alignment"](horizontal="right")
    total_value = _write_cell(worksheet, total_row, 9, result["total_price"])
    if total_value is not None:
        total_value.font = styles["Font"](bold=True)
        total_value.number_format = "#,##0.00"
    for column in range(1, last_column + 1):
        worksheet.cell(row=total_row, column=column).fill = styles["total_fill"]

    row = total_row + 2
    _section(worksheet, row, "BLOCKER PROYEK", last_column, styles)
    row += 1
    if result["blockers"]:
        for blocker in result["blockers"]:
            worksheet.merge_cells(
                start_row=row, start_column=1, end_row=row, end_column=last_column
            )
            cell = worksheet.cell(row=row, column=1, value=_sanitize_text(blocker))
            cell.alignment = styles["Alignment"](wrap_text=True, vertical="top")
            row += 1
    else:
        worksheet.cell(row=row, column=1, value="Tidak ada blocker harga.")

    _widths(worksheet, [6, 12, 34, 8, 10, 10, 10, 16, 18, 13, 46])
    worksheet.freeze_panes = f"A{header_row + 1}"


def _build_breakdown(worksheet, project, result, styles):
    last_column = 9
    worksheet.sheet_view.showGridLines = False
    _title(worksheet, "DRAFT — BREAK DOWN HARGA (BELUM FINAL)", last_column, styles)
    _note(
        worksheet,
        2,
        "Rincian komponen per item. Hanya komponen dengan persetujuan eksplisit "
        "(boolean true) yang boleh menjadi harga final. Item kandidat/ditolak "
        "dikecualikan dari rincian dan total ini.",
        last_column,
        styles,
    )
    _meta(worksheet, 4, "Proyek", project.get("name"), styles)
    _meta(worksheet, 5, "Pelanggan", project.get("customer"), styles)

    headers = [
        "No",
        "Kode Item",
        "Deskripsi Item",
        "Komponen",
        "Qty Komponen",
        "Harga Satuan",
        "Jumlah",
        "Disetujui",
        "Catatan",
    ]
    header_row = 7
    _headers(worksheet, header_row, headers, styles)

    row = header_row + 1
    for item_index, (raw_item, item_result) in enumerate(
        zip(_quote_items(project), result["items"]), start=1
    ):
        raw = raw_item if isinstance(raw_item, dict) else {}
        label = _safe_text(raw.get("code")) or _safe_text(raw.get("id")) or f"Item {item_index}"

        for column in range(1, last_column + 1):
            worksheet.cell(row=row, column=column).fill = styles["section_fill"]
        _write_cell(worksheet, row, 1, item_index)
        _write_cell(worksheet, row, 2, raw.get("code"))
        _write_cell(worksheet, row, 3, raw.get("description"))
        _write_cell(
            worksheet,
            row,
            4,
            f"Status: {_display_status(item_result['status'])}",
        ).font = styles["Font"](bold=True, color="1F4D3A")
        row += 1

        components = item_result["components"]
        if not components:
            _write_cell(
                worksheet,
                row,
                4,
                "Belum ada komponen harga yang dapat dihitung.",
            )
            row += 1
        for component_index, component in enumerate(components, start=1):
            values = [
                component_index,
                raw.get("code"),
                None,
                component["name"],
                component["quantity"],
                component["unit_price"],
                component["amount"],
                "Ya" if component["approved"] else "Tidak",
                None if component["approved"] else "Belum disetujui",
            ]
            for column, value in enumerate(values, start=1):
                cell = _write_cell(worksheet, row, column, value)
                if column == 5:
                    cell.number_format = "0.###"
                if column in (6, 7):
                    cell.number_format = "#,##0.00"
            row += 1

        subtotal = item_result["unit_price"]
        _write_cell(worksheet, row, 4, "Subtotal per unit").font = styles["Font"](bold=True)
        cell = _write_cell(worksheet, row, 7, subtotal)
        if cell is not None:
            cell.font = styles["Font"](bold=True)
            cell.number_format = "#,##0.00"

        _write_cell(worksheet, row + 1, 4, "Total item (qty x subtotal)")
        cell = _write_cell(worksheet, row + 1, 7, item_result["total_price"])
        if cell is not None:
            cell.number_format = "#,##0.00"
        blocker_text = _blocker_text(item_result, label)
        if blocker_text:
            cell = _write_cell(worksheet, row + 1, 9, blocker_text)
            cell.alignment = styles["Alignment"](wrap_text=True, vertical="top")
        row += 3

    row += 1
    worksheet.merge_cells(
        start_row=row, start_column=1, end_row=row, end_column=3
    )
    total_label = worksheet.cell(row=row, column=1, value="TOTAL PENAWARAN (item dihitung)")
    total_label.font = styles["Font"](bold=True)
    total_label.alignment = styles["Alignment"](horizontal="right")
    total_value = _write_cell(worksheet, row, 7, result["total_price"])
    if total_value is not None:
        total_value.font = styles["Font"](bold=True)
        total_value.number_format = "#,##0.00"
    for column in range(1, last_column + 1):
        worksheet.cell(row=row, column=column).fill = styles["total_fill"]

    _widths(worksheet, [6, 13, 30, 30, 13, 15, 16, 11, 44])
    worksheet.freeze_panes = "A8"


def _build_excluded_items(worksheet, start_row, excluded, styles, last_column):
    """Write the audit-only table of candidates/rejected items.

    These rows keep their evidence visible but never carry a current price.
    Returns the next free row.
    """
    _section(
        worksheet,
        start_row,
        "ITEM DIKECUALIKAN DARI PENAWARAN (KANDIDAT/DITOLAK) — TIDAK DIHITUNG",
        last_column,
        styles,
    )
    headers = [
        "No",
        "Kode",
        "Deskripsi",
        "Status",
        "Qty",
        "Satuan",
        "Sumber Qty",
        "Sumber Lebar (mm)",
        "Sumber Tinggi (mm)",
        "Sumber Tebal (mm)",
        "Alasan",
        "Sumber File",
        "Halaman",
        "Bukti",
        "Metode Bukti",
    ]
    header_row = start_row + 1
    _headers(worksheet, header_row, headers, styles)

    row = header_row + 1
    for index, raw_item in enumerate(excluded, start=1):
        raw = raw_item if isinstance(raw_item, dict) else {}
        status = _item_status(raw) or "tidak diketahui"
        source_file, source_page = _item_source(raw)
        reason = _af_exclusion_reason(raw) or (
            f"Status {status}: dikecualikan dari penawaran; tidak dihitung "
            "dalam QT, BREAK DOWN, atau total proyek."
        )
        values = [
            index,
            raw.get("code"),
            raw.get("description"),
            status,
            raw.get("quantity"),
            raw.get("quantity_unit"),
            _source_dimension(raw, "quantity"),
            _source_dimension(raw, "width_mm"),
            _source_dimension(raw, "height_mm"),
            _source_dimension(raw, "thickness_mm"),
            reason,
            source_file,
            source_page,
            _evidence_value(raw, "excerpt"),
            _evidence_value(raw, "method"),
        ]
        for column, value in enumerate(values, start=1):
            cell = _write_cell(worksheet, row, column, value)
            if column in (5, 7, 8, 9, 10, 13):
                cell.number_format = "0.###"
            if column in (11, 14):
                cell.alignment = styles["Alignment"](wrap_text=True, vertical="top")
        row += 1

    return row


SERIES_LABELS = {
    "Premiere": "Daiken Premiere",
    "Luxure": "Daiken Luxure",
    "Luxure Diamond": "Daiken Luxure Diamond",
}

DESIGN_LABELS = {
    "plain": "Plain",
    "grooveline": "Grooveline",
    "glass": "Glass",
    "louver": "Louver",
    "mixed": "Kombinasi",
}


def _series_display(raw: dict) -> str | None:
    """Workbook spelling for the stored series; unknown text stays visible."""
    value = _safe_text(raw.get("panel_series"))
    if value is None:
        return None
    return SERIES_LABELS.get(value, value)


def _design_display(raw: dict) -> str | None:
    value = _safe_text(raw.get("design_type"))
    if value is None:
        return None
    return DESIGN_LABELS.get(value.casefold(), value)


def _spec_text(raw: dict, kind: str) -> str | None:
    """``500x1000x2; 400x800x1`` for glass/louver geometry, or ``None``."""
    specs = raw.get(f"{kind}_specs")
    if not isinstance(specs, (list, tuple)) or not specs:
        return None
    parts = []
    for spec in specs:
        if not isinstance(spec, dict):
            continue
        parts.append("%sx%sx%s" % (
            _safe_text(spec.get("width_mm")) or "?",
            _safe_text(spec.get("height_mm")) or "?",
            _safe_text(spec.get("quantity") if spec.get("quantity") is not None else 1) or "?",
        ))
    return "; ".join(parts) or None


def _edging_display(raw: dict) -> tuple[str | None, str | None]:
    material = _safe_text(raw.get("edging_material"))
    edge_type = _safe_text(raw.get("edging_type"))
    if material is not None and material.casefold() == "none":
        material = "None (eksplisit)"
    if edge_type is not None and edge_type.casefold() == "none":
        edge_type = "None (eksplisit)"
    return material, edge_type


def _build_data(worksheet, project, result, styles):
    # 27 original columns + 7 attached-MOM specification columns.
    last_column = 34
    excluded = _excluded_items(project)
    worksheet.sheet_view.showGridLines = False
    _title(worksheet, "DRAFT — DATA ITEM & AUDIT (BELUM FINAL)", last_column, styles)
    _note(
        worksheet,
        2,
        "Nilai aktual dan sumbernya ada di tabel utama, termasuk satuan kuantitas, "
        "dimensi sumber, dan kutipan bukti. Harga historis dipisahkan di bagian "
        "audit dan tidak pernah menjadi harga berlaku. Item kandidat/ditolak "
        "disimpan sebagai bukti audit dan jelas ditandai tidak dihitung.",
        last_column,
        styles,
    )
    _meta(worksheet, 4, "Proyek", project.get("name"), styles)
    _meta(worksheet, 5, "Pelanggan", project.get("customer"), styles)
    _meta(worksheet, 6, "Status Harga", _display_status(result["status"]), styles)
    _meta(
        worksheet,
        7,
        "Item Dikecualikan (tidak dihitung)",
        len(excluded),
        styles,
    )

    headers = [
        "No",
        "Kode",
        "Deskripsi",
        "Qty",
        "Satuan",
        "Tebal (mm)",
        "Lebar (mm)",
        "Tinggi (mm)",
        "Leaf Widths (mm)",
        "Core",
        "Substrate",
        "Finishing",
        "Seri Panel",
        "Design",
        "Alur",
        "Glass (lebar×tinggi×qty)",
        "Louver (lebar×tinggi×qty)",
        "Edging Material",
        "Edging Tipe",
        "Scope",
        "Status Harga",
        "Harga Satuan",
        "Total Harga",
        "Blocker",
        "Sumber File",
        "Halaman",
        "Sumber Qty",
        "Sumber Lebar (mm)",
        "Sumber Tinggi (mm)",
        "Sumber Tebal (mm)",
        "Bukti",
        "Metode Bukti",
        "Bukti File",
        "Bukti Halaman",
    ]
    header_row = 8
    _headers(worksheet, header_row, headers, styles)

    row = header_row + 1
    for index, (raw_item, item_result) in enumerate(
        zip(_quote_items(project), result["items"]), start=1
    ):
        raw = raw_item if isinstance(raw_item, dict) else {}
        label = _safe_text(raw.get("code")) or _safe_text(raw.get("id")) or f"Item {index}"
        source_file, source_page = _item_source(raw)
        edging_material, edging_type = _edging_display(raw)
        values = [
            index,
            raw.get("code"),
            raw.get("description"),
            raw.get("quantity"),
            raw.get("quantity_unit"),
            raw.get("thickness_mm"),
            raw.get("width_mm"),
            raw.get("height_mm"),
            _leaf_widths(raw),
            raw.get("core"),
            raw.get("substrate"),
            raw.get("finishing"),
            _series_display(raw),
            _design_display(raw),
            raw.get("groove_lines"),
            _spec_text(raw, "glass"),
            _spec_text(raw, "louver"),
            edging_material,
            edging_type,
            raw.get("scope"),
            _display_status(item_result["status"]),
            item_result["unit_price"],
            item_result["total_price"],
            _blocker_text(item_result, label),
            source_file,
            source_page,
            _source_dimension(raw, "quantity"),
            _source_dimension(raw, "width_mm"),
            _source_dimension(raw, "height_mm"),
            _source_dimension(raw, "thickness_mm"),
            _evidence_value(raw, "excerpt"),
            _evidence_value(raw, "method"),
            _evidence_value(raw, "file"),
            _evidence_value(raw, "page"),
        ]
        for column, value in enumerate(values, start=1):
            cell = _write_cell(worksheet, row, column, value)
            if column in (4, 6, 7, 8, 15, 16, 17, 26, 27, 28, 29, 30, 34):
                cell.number_format = "0.###"
            if column in (22, 23):
                cell.number_format = "#,##0.00"
            if column in (24, 31):
                cell.alignment = styles["Alignment"](wrap_text=True, vertical="top")
        row += 1

    section_row = row + 2
    if excluded:
        section_row = _build_excluded_items(
            worksheet, section_row, excluded, styles, last_column
        )

    audit_row = section_row + 2
    _section(
        worksheet,
        audit_row,
        "AUDIT HARGA HISTORIS (BUKAN HARGA BERLAKU)",
        last_column,
        styles,
    )
    audit_headers = [
        "Kode",
        "Deskripsi",
        "Harga Satuan Historis",
        "Total Historis",
        "Catatan",
        "Sumber File",
        "Halaman",
        "Status Item",
        "Perlakuan",
    ]
    _headers(worksheet, audit_row + 1, audit_headers, styles)

    audit_row += 2
    historical_found = False
    for raw_item in _item_rows(project):
        raw = raw_item if isinstance(raw_item, dict) else {}
        historical = raw.get("historical")
        if not isinstance(historical, dict):
            continue
        if historical.get("unit_price") is None and historical.get("total_price") is None:
            continue
        historical_found = True
        source_file, source_page = _item_source(raw)
        status = _item_status(raw)
        excluded_item = not is_quoted_item(raw)
        values = [
            raw.get("code"),
            raw.get("description"),
            historical.get("unit_price"),
            historical.get("total_price"),
            "Audit saja — tidak dipakai untuk harga saat ini.",
            source_file,
            source_page,
            status,
            "Dikecualikan (tidak dihitung)" if excluded_item else "Dihitung dalam penawaran",
        ]
        for column, value in enumerate(values, start=1):
            cell = _write_cell(worksheet, audit_row, column, value)
            if column in (3, 4):
                cell.number_format = "#,##0.00"
        audit_row += 1

    if not historical_found:
        worksheet.cell(
            row=audit_row,
            column=1,
            value="Tidak ada harga historis pada proyek ini.",
        )

    _widths(
        worksheet,
        [
            6, 11, 30, 7, 8, 10, 10, 10,
            16, 14, 13, 14, 16, 12, 15, 16,
            42, 26, 9, 10, 12, 12, 12, 40, 13, 28, 10,
        ],
    )
    worksheet.freeze_panes = "A9"


def _save_workbook(workbook, destination):
    if hasattr(destination, "write"):
        workbook.save(destination)
        return destination

    path = Path(destination)
    if path.parent and str(path.parent) not in ("", "."):
        path.parent.mkdir(parents=True, exist_ok=True)

    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent or ".")
    )
    os.close(descriptor)
    try:
        workbook.save(temporary)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return str(path)


def export_workbook(project: Any, destination: Any, rules: Any = None, *,
                    layout: str = "legacy",
                    revision: str | None = None) -> Any:
    """Write the draft QT / BREAK DOWN / DATA workbook.

    ``project`` must be a project mapping.  ``destination`` may be a filesystem
    path (missing parent directories are created) or a binary file-like object
    such as :class:`io.BytesIO`; the same object is returned for file-likes and
    the path string is returned otherwise.  ``rules`` is the same optional rule
    payload :func:`calculate_project` accepts, so the workbook total equals
    ``calculate_project(project, rules)``; draft rules are ignored there and
    here alike.

    The export is always marked as a draft.  Current prices come only from
    :func:`calculate_project`; missing values stay blank.  Items whose status is
    ``candidate``, ``rejected`` or unknown are excluded from ``QT``,
    ``BREAK DOWN`` and the quoted total, exactly as the API does; they are
    retained only in a clearly marked audit section of ``DATA``.  Historical
    prices are written only in the clearly separated audit section of ``DATA``
    and never in ``QT`` or ``BREAK DOWN``.  ``DATA`` also carries
    ``quantity_unit``, ``source_dimensions`` and ``evidence`` provenance.  All
    text cells, including provenance text, are guarded against formula
    injection (leading ``=``, ``+``, ``-``, ``@``).
    """
    if not isinstance(project, dict):
        raise TypeError("project harus berupa dict proyek")
    if destination is None:
        raise TypeError("destination wajib berupa path atau file-like object")
    if layout == "template" and revision == "1":
        # Revision 1 is the pre-template workbook: flat 11-column QT with the
        # legacy BREAK DOWN table.  Route it to that builder instead of
        # rendering the template cover with a different BREAK DOWN.
        layout = "legacy"
    if layout == "template":
        return _export_template_workbook(project, destination, rules,
                                         revision=revision)
    if layout != "legacy":
        raise ValueError(f"layout tidak dikenal: {layout!r}")
    if revision not in (None, "1"):
        raise ValueError(
            f"revisi {revision!r} hanya tersedia untuk layout='template'"
        )

    result = calculate_project(
        _quoted_project(project), rules,
        catalog_entries=project.get("catalog_entries"),
    )
    Workbook = _openpyxl()
    styles = _styles()

    workbook = Workbook()
    workbook.properties.title = "DRAFT — Penawaran Harga Daiken"
    workbook.properties.creator = "Daiken Quotation Workspace"
    workbook.properties.description = (
        "Draf mesin harga. Bukan penawaran final. Harga historis hanya audit."
    )

    qt = workbook.active
    qt.title = "QT"
    breakdown = workbook.create_sheet("BREAK DOWN")
    data = workbook.create_sheet("DATA")

    _build_qt(qt, project, result, styles)
    _build_breakdown(breakdown, project, result, styles)
    _build_data(data, project, result, styles)

    for worksheet in (qt, breakdown, data):
        worksheet.oddFooter.center.text = (
            "DRAFT — belum final; harga historis tidak dipakai"
        )
        worksheet.oddFooter.center.size = 8
        worksheet.oddFooter.center.color = "777777"

    return _save_workbook(workbook, destination)




# ---------------------------------------------------------------------------
# Template-faithful export (QT / BREAK DOWN / Sheet1 / DATA)
# ---------------------------------------------------------------------------

def _template_module():
    """Import the template renderer from this package directory."""
    import importlib.util
    import sys

    name = "qt_export_template"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).with_name("qt_export_template.py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _export_template_workbook(project: dict, destination: Any, rules: Any = None,
                              *, revision: str | None = None) -> Any:
    """Export using the reference QT/BREAK DOWN layout instead of the flat table.

    ``QT`` is rebuilt from the project exactly as the sample Daiken workbooks do
    it (letterhead, DAIKEN logo, PRICE groups per door part, SET PRICE × TOTAL
    Q'ty, terms), and ``DATA`` keeps the provenance audit.

    ``revision`` selects the BREAK DOWN model behind that cover:

    ``"3"`` (default)
        the first draft's component table (``pricing._build_breakdown``
        headings and order): one band row per item, one row per component,
        ``Subtotal per unit``, ``Total item (qty x subtotal)``, one
        ``TOTAL PENAWARAN`` — every money cell a live ``qty x rate`` formula
        that the QT reads cell by cell, plus the project's door elevations in
        the QT ``Design`` column.
    ``"2"``
        the per-design column-block BREAK DOWN of the template workbooks.
    """
    template = _template_module()
    revision = revision or template.DEFAULT_REVISION
    if revision not in template.REVISIONS:
        raise ValueError(f"revisi QT tidak dikenal: {revision!r}")
    quoted = _quoted_project(project)
    result = calculate_project(
        quoted, rules, catalog_entries=project.get("catalog_entries")
    )
    Workbook = _openpyxl()
    styles = _styles()
    workbook = Workbook()
    workbook.properties.title = "DRAFT — Penawaran Harga Daiken (template QT)"
    workbook.properties.creator = "Daiken Quotation Workspace"
    workbook.properties.description = (
        "Draf mesin harga dengan tata letak QT Daiken. Bukan penawaran final."
    )
    qt = workbook.active
    qt.title = "QT"
    breakdown = workbook.create_sheet("BREAK DOWN")
    layout_sheet = workbook.create_sheet("Sheet1")
    data = workbook.create_sheet("DATA")

    context = template.render_workbook(
        # render_workbook finds QT/BREAK DOWN/Sheet1 on the workbook it is given
        workbook, project, result, mode="draft", revision=revision,
    )
    _build_data(data, project, result, styles)
    # Record where each QT door elevation came from (file, checksum, source).
    template.append_image_provenance(data, context)

    for worksheet in (qt, breakdown, layout_sheet, data):
        worksheet.oddFooter.center.text = (
            "DRAFT — belum final; harga historis tidak dipakai"
        )
        worksheet.oddFooter.center.size = 8
        worksheet.oddFooter.center.color = "777777"

    return template.save_with_values(workbook, destination, context.formula_values)
