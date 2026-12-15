"""Source-traceable door/window schedule observations (not production sizes).

This module is the *application* side of ``scripts/drawing_probe.py``.  It
answers two questions only:

1. Is this PDF shaped like a supported schedule (a ``TYPE`` row with
   ``D1 (2 UNIT)``-style entries on at least one page)?  If not, no OCR/vector
   probe is started.
2. What did the bounded probe actually read, with which page bbox, crop and
   Tesseract confidence?

What it deliberately does NOT do:

* write ``width_mm``/``height_mm``/``leaf_widths_mm`` into quotation items;
* treat the head-level tag (``H.+2.200``) as a measured door height -- it is
  stored as a *level observation* only;
* decide whether an observed width is the structural opening or the frame;
* add or multiply quantities of a merged TYPE cell (``D2 & D2'``);
* call a window a door, or attach any price;
* invent a confidence.  ``ocr_conf`` is the Tesseract TSV confidence of the
  candidate that supports the value, or ``None`` when no single token does.

Every observation keeps ``status = needs_review``.  A human must decide what
the drawing means before anything becomes a production dimension.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from pdf_guard import PDFIUM_LOCK

APP_DIR = Path(__file__).resolve().parent
PROBE_PATH = APP_DIR / "scripts" / "drawing_probe.py"

MAX_DOCUMENT_BYTES = 40 * 1024 * 1024
MAX_DOCUMENT_PAGES = 25
MAX_ANALYSIS_PAGES = 3
PROBE_DPI = 600
PROBE_PAGE_TIMEOUT_S = 50.0
PROBE_TOTAL_TIMEOUT_S = 55.0
MAX_OUTPUT_CHARS = 4000

_TYPE_ENTRY_RE = re.compile(r"\b([DPW]\d{1,2}['’]?)\s*\(\s*(\d+)\s*UNIT\s*\)", re.I)
_LEVEL_RE = re.compile(r"H\s*[.·]?\s*\+?\s*([0-9])[.,]([0-9]{3})", re.I)
_CROP_NAME_RE = re.compile(r"^r\d{1,3}c\d{1,3}_(?:plan|section)\.png$")


class ScheduleError(RuntimeError):
    """The document cannot be inspected as a schedule."""


# ---------------------------------------------------------------------------
# Eligibility (cheap text-layer gate; no rendering, no OCR)
# ---------------------------------------------------------------------------


def _pdfium():
    import pypdfium2  # type: ignore

    return pypdfium2


def inspect_document(path, max_pages: int = MAX_DOCUMENT_PAGES) -> dict:
    """Cheap shape gate.  Only schedule-like PDFs may reach the probe.

    ``max_pages`` bounds the *document size* (a 400-page book is refused),
    not the number of pages analysed.  The text layer is read with pdfium and
    searched for a TYPE/TIPE/SCHEDULE marker plus at least two
    ``code (n UNIT)`` entries.  This is intentionally conservative: a false
    negative is a manual review, a false positive costs one bounded probe.
    """
    path = Path(path)
    result = {
        "eligible": False,
        "reasons": [],
        "pages": [],
        "page_count": None,
        "type_entries": 0,
        "native_text_chars": 0,
        "max_pages": max_pages,
        "method": "pdf_text_layer_type_row",
    }
    if path.suffix.lower() != ".pdf":
        result["reasons"].append("Bukan PDF; analisis jadwal hanya untuk PDF asli.")
        return result
    try:
        size = path.stat().st_size
    except OSError as exc:
        result["reasons"].append(f"Berkas tidak dapat dibaca: {exc}")
        return result
    if size > MAX_DOCUMENT_BYTES:
        result["reasons"].append(
            "Berkas lebih dari %d MB; analisis jadwal dibatasi."
            % (MAX_DOCUMENT_BYTES // (1024 * 1024))
        )
        return result
    try:
        pdfium = _pdfium()
    except Exception as exc:  # corrupt/encrypted PDF
        result["reasons"].append(f"PDF tidak dapat dibuka: {exc}")
        return result
    with PDFIUM_LOCK:
        try:
            document = pdfium.PdfDocument(str(path))
        except Exception as exc:  # corrupt/encrypted PDF
            result["reasons"].append(f"PDF tidak dapat dibuka: {exc}")
            return result
        try:
            page_count = len(document)
            result["page_count"] = page_count
            if page_count > max_pages:
                result["reasons"].append(
                    f"Dokumen {page_count} halaman melebihi batas {max_pages} halaman "
                    "untuk analisis jadwal."
                )
                return result
            for page in range(1, page_count + 1):
                try:
                    textpage = document[page - 1].get_textpage()
                    text = textpage.get_text_range()
                    textpage.close()
                except Exception:
                    continue
                result["native_text_chars"] += len(text or "")
                entries = _TYPE_ENTRY_RE.findall(text or "")
                upper = (text or "").upper()
                marker = any(token in upper for token in
                             ("TYPE", "TIPE", "SCHEDULE", "SKEDUL"))
                if marker and len(entries) >= 2:
                    result["pages"].append(page)
                    result["type_entries"] += len(entries)
        finally:
            document.close()
    result["pages"] = result["pages"][:MAX_ANALYSIS_PAGES]
    result["eligible"] = bool(result["pages"])
    if not result["eligible"]:
        result["reasons"].append(
            "Tidak ditemukan baris TYPE dengan minimal dua entri "
            "'KODE (n UNIT)'. Ini bukan jadwal pintu/jendela yang didukung."
        )
    return result


# ---------------------------------------------------------------------------
# Bounded probe execution
# ---------------------------------------------------------------------------


def _clean_af_line(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _af_code(value: str) -> str:
    return re.sub(r"[.\s]", "", str(value or "")).upper()


def extract_af_scope(text, source_name=None) -> dict:
    """Extract application-form defaults and exceptions from native text.

    AF is not a price list and not a schedule.  It carries product defaults
    (frame, core, finishing, substrate), explicit exclusions, optional height
    overrides and an application quantity.  A blank SPECIAL REQUEST field means
    "no exception stated", never "all products absent".
    """
    raw_lines = str(text or "").replace("\r", "\n").splitlines()
    lines = [_clean_af_line(line) for line in raw_lines]
    lines = [line for line in lines if line]
    defaults: dict[str, str] = {}
    clauses: list[dict] = []
    excluded_codes: set[str] = set()
    excluded_features: set[str] = set()
    code_rules: dict[str, dict] = {}
    height_overrides: list[dict] = []
    quantity = None
    quantity_unit = None
    special_blank = False

    for line in lines:
        low = line.lower()
        bullet = low.startswith(("-", "•"))
        body = _clean_af_line(line.lstrip("-• "))
        body_low = body.lower()

        height_match = re.search(
            r"([A-Za-z]{1,3}\s*\.?\s*\d{1,3})\s*.*?\btinggi\b\s*(\d{3,4})"
            r".*?\b(?:menjadi|jadi|dis(?:e|e)suaikan menjadi)\b\s*(\d{3,4})",
            body, re.I,
        )
        if height_match:
            height_overrides.append({
                "code": _af_code(height_match.group(1)),
                "source_height_mm": int(height_match.group(2)),
                "height_mm": int(height_match.group(3)),
                "text": body,
            })
            clauses.append({"kind": "height_override", "text": body})
            continue

        if bullet and re.search(r"\bdaun\s+pintu\b", body_low):
            if re.search(r"\bonly\b|\bsaja\b", body_low):
                defaults["frame"] = "Daun Pintu Only"
                defaults["frame_mode"] = "leaf_only"
            elif re.search(r"\bkusen\b", body_low):
                defaults["frame"] = "Daun Pintu + Kusen"
                defaults["frame_mode"] = "leaf_and_frame"
            clauses.append({"kind": "frame", "text": body})

        if bullet and re.search(r"\b(honeycomb|hollow\s+core|full\s+core|solid\s+core)\b", body_low):
            match = re.search(r"(honeycomb|hollow\s+core|full\s+core|solid\s+core)", body_low)
            defaults["core"] = " ".join(part.capitalize() for part in match.group(1).split())
            clauses.append({"kind": "core", "text": body})

        if bullet and re.search(r"\b(fin|finish|finishing)\b", body_low):
            finish = re.sub(r"^[-•\s]*", "", body)
            finish = re.sub(r"^(fin|finish|finishing)\s+", "", finish, flags=re.I).strip()
            if finish:
                existing = defaults.get("finishing")
                defaults["finishing"] = (
                    f"{existing}; {finish}" if existing and finish not in existing else (existing or finish)
                )
                clauses.append({"kind": "finishing", "text": body})

        if bullet and "substrate" in body_low:
            substrate = re.sub(r"^[-•\s]*", "", body)
            substrate = re.sub(r"^substrate\s+", "", substrate, flags=re.I).strip()
            defaults["substrate"] = substrate
            clauses.append({"kind": "substrate", "text": body})

        if re.search(r"tidak\s+(?:include|termasuk)|tidak\s+di\s*include|exclude|dikecualikan", body_low):
            codes = {_af_code(item) for item in re.findall(r"\b([DPW]\s*\.?\s*\d{1,2}'?)\b", body, re.I)}
            excluded_codes.update(code for code in codes if code)
            for feature in ("bouven", "kaca", "glass", "kusen alumunium", "alumunium"):
                if feature in body_low:
                    excluded_features.add(feature)
            clauses.append({"kind": "exclusion", "text": body})

        rule = re.match(
            r"^([DPW][\d'’.,\s]*?(?:\s*,\s*[DPW][\d'’.,\s]*?)*)\s*=\s*(.+)$",
            body, re.I,
        )
        if rule and not bullet:
            codes = [_af_code(item) for item in re.findall(r"[DPW]\s*\.?\s*\d{1,2}'?", rule.group(1), re.I)]
            spec = rule.group(2)
            spec_low = spec.lower()
            core = None
            substrate = None
            if "honeycomb" in spec_low:
                core = "Honeycomb"
            elif "full core" in spec_low:
                core = "Full Core"
            elif "hollow core" in spec_low:
                core = "Hollow Core"
            for candidate in ("PW", "MDF", "HMR", "Plywood"):
                if re.search(r"\b%s\b" % re.escape(candidate.lower()), spec_low):
                    substrate = candidate
                    break
            for code in codes:
                if code:
                    code_rules[code] = {
                        "core": core, "substrate": substrate, "text": body,
                    }
            clauses.append({"kind": "code_rule", "text": body})

        qty_match = re.match(r"^(\d{1,4})\s*(SET|PCS|UNIT)S?\s*(?:\(S\))?$", body, re.I)
        if qty_match:
            quantity = int(qty_match.group(1))
            quantity_unit = qty_match.group(2).upper()
        elif re.match(r"^(\d{1,4})$", body):
            quantity = int(body)
        elif re.match(r"^(SET|PCS|UNIT)S?$", body, re.I):
            value = body.upper()
            quantity_unit = "SET" if value.startswith("SET") else ("PCS" if value.startswith("PCS") else "UNIT")

    if quantity is None:
        # PDF text extraction often keeps the application quantity inline with
        # neighbouring table cells ("M ... 17 SET(S)") instead of on its own
        # line. Recover that field only when no standalone cell matched.
        for line in lines:
            inline = re.search(r"\b(\d{1,4})\s*(SET|PCS|UNIT)S?\s*(?:\(S\))?\b",
                               line, re.I)
            if inline:
                quantity = int(inline.group(1))
                quantity_unit = inline.group(2).upper()
                break

    if not excluded_codes and not excluded_features and not height_overrides and any(
        clause["kind"] in ("frame", "core", "finishing", "substrate") for clause in clauses
    ):
        special_blank = True

    if not defaults.get("frame") and "kusen" in str(text or "").lower():
        # Do not infer inclusion from a stray word; leave the frame UNKNOWN.
        defaults["frame_mode"] = "unknown"
    if not defaults:
        coverage = "unknown"
    elif excluded_codes or excluded_features:
        coverage = "exclusions_present"
    elif code_rules:
        coverage = "code_groups"
    else:
        coverage = "all_doors_default"
    if excluded_codes or excluded_features:
        special_status = "exclusions"
    elif height_overrides:
        special_status = "height_override"
    elif special_blank:
        special_status = "blank"
    else:
        special_status = None
    return {
        "available": True,
        "source_file": source_name,
        "frame": defaults.get("frame"),
        "frame_mode": defaults.get("frame_mode") or "unknown",
        "core": defaults.get("core"),
        "substrate": defaults.get("substrate"),
        "finishing": defaults.get("finishing"),
        "quantity": quantity,
        "quantity_unit": quantity_unit,
        "quantity_basis": "af_application_field" if quantity is not None else None,
        "excluded_codes": sorted(excluded_codes),
        "excluded_features": sorted(excluded_features),
        "code_rules": code_rules,
        "height_overrides": height_overrides,
        "special_request": special_status,
        "coverage": coverage,
        "mapping": "unknown_until_review",
        "clauses": clauses[:80],
        "caveats": [
            "AF default, bukan dimensi terukur; lebar/tinggi produksi tidak diisi.",
            "SPECIAL REQUEST kosong berarti tidak ada pengecualian tertulis, bukan produk tidak ada.",
            "Pemetaan kuantitas AF ke kode gambar tetap unknown sampai direview.",
        ],
    }


def inspect_af_document(path, max_pages: int = 8, max_chars: int = 30000) -> dict:
    """Read bounded native text from an AF PDF and extract its scope defaults."""
    path = Path(path)
    if not path.is_file():
        raise ScheduleError("Dokumen AF tidak ditemukan.")
    if path.suffix.lower() != ".pdf":
        return {"available": False, "reasons": ["AF bukan PDF."], "scope": None}
    if path.stat().st_size > MAX_DOCUMENT_BYTES:
        raise ScheduleError("Dokumen AF melebihi batas ukuran.")
    pdfium = _pdfium()
    with PDFIUM_LOCK:
        document = pdfium.PdfDocument(str(path))
        try:
            page_count = len(document)
            if page_count > MAX_DOCUMENT_PAGES:
                raise ScheduleError("Dokumen AF melebihi batas halaman.")
            pages = min(page_count, max_pages)
            chunks = []
            used = 0
            for index in range(pages):
                text = document[index].get_textpage().get_text_range() or ""
                remaining = max_chars - used
                if remaining <= 0:
                    break
                chunks.append(text[:remaining])
                used += len(chunks[-1])
        finally:
            document.close()
    text = "\n".join(chunks)
    scope = extract_af_scope(text, source_name=path.name)
    scope["source_path"] = str(path)
    scope["page_count"] = page_count
    scope["text_chars"] = len(text)
    scope["truncated"] = len(text) >= max_chars
    return {"available": True, "scope": scope, "text_chars": len(text)}


def af_defaults_for_code(scope: dict, code: str) -> dict:
    """Return applicable AF defaults for one drawing code, plus exceptions."""
    scope = scope if isinstance(scope, dict) else {}
    normalized = _af_code(code)
    excluded = {_af_code(item) for item in (scope.get("excluded_codes") or [])}
    if normalized and normalized in excluded:
        return {
            "applicability": "excluded",
            "defaults": {},
            "evidence": "AF exclusion clause",
        }
    rule = (scope.get("code_rules") or {}).get(normalized) or {}
    defaults = {
        key: scope.get(key)
        for key in ("frame", "core", "substrate", "finishing")
        if scope.get(key)
    }
    if scope.get("coverage") == "code_groups":
        # A code-group AF usually states both full-core and honeycomb groups.
        # Only copy the general core/substrate when this code has an explicit
        # rule; otherwise the group is UNKNOWN, not the last general bullet.
        defaults.pop("core", None)
        defaults.pop("substrate", None)
    for key in ("core", "substrate"):
        if rule.get(key):
            defaults[key] = rule[key]
    if scope.get("frame_mode") == "leaf_only":
        defaults["scope"] = "Daun Pintu Only (kusen tidak termasuk)"
    elif scope.get("frame"):
        defaults["scope"] = scope["frame"]
    if not defaults:
        return {"applicability": "unknown", "defaults": {}, "evidence": None}
    return {
        "applicability": "applicable",
        "defaults": defaults,
        "evidence": rule.get("text") or "AF product summary",
    }


def _run_probe(path: str, page: int, crops_dir: Path, timeout: float) -> dict:
    output = crops_dir / f"probe-p{page}.json"
    command = [
        sys.executable, str(PROBE_PATH), str(path),
        "--page", str(page), "--dpi", str(PROBE_DPI),
        "--quiet", "--crops", str(crops_dir), "--out", str(output),
    ]
    environment = dict(os.environ)
    environment.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        completed = subprocess.run(
            command,
            cwd=str(APP_DIR),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=environment,
        )
    except subprocess.TimeoutExpired as exc:
        raise ScheduleError(
            f"Probe halaman {page} melebihi batas waktu {timeout:.0f} detik."
        ) from exc
    if completed.returncode != 0 or not output.is_file():
        detail = (completed.stderr or completed.stdout or "").strip()
        raise ScheduleError(
            f"Probe halaman {page} gagal (kode {completed.returncode}): "
            f"{detail[-MAX_OUTPUT_CHARS:] or 'tanpa keluaran'}"
        )
    try:
        payload = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ScheduleError(f"Keluaran probe halaman {page} tidak valid: {exc}") from exc
    payload["page"] = page
    return payload


def _cleanup_probe_temp(crops_dir: Path) -> None:
    """The probe uses tempfile.mkdtemp(dir=crops_dir) for OCR tiles."""
    for entry in crops_dir.glob("probe-*"):
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)


def analyze_document(path, pages, crops_dir, timeout: float = PROBE_TOTAL_TIMEOUT_S) -> dict:
    """Run the probe page by page inside a hard wall-clock budget.

    Each page gets at most ``PROBE_PAGE_TIMEOUT_S`` and the whole run at most
    ``timeout`` seconds.  A timeout is reported, never retried blindly.
    """
    crops_dir = Path(crops_dir)
    crops_dir.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(1.0, float(timeout))
    results, failures = [], []
    timed_out = False
    for page in pages:
        remaining = deadline - time.monotonic()
        if remaining <= 1.0:
            failures.append({"page": page, "error": "Anggaran waktu analisis habis."})
            timed_out = True
            break
        try:
            results.append(_run_probe(
                str(path), int(page), crops_dir,
                timeout=min(PROBE_PAGE_TIMEOUT_S, remaining),
            ))
        except ScheduleError as exc:
            failures.append({"page": page, "error": str(exc)})
            if "batas waktu" in str(exc).lower() or "anggaran" in str(exc).lower():
                timed_out = True
                break
        finally:
            _cleanup_probe_temp(crops_dir)
    return {
        "results": results,
        "failures": failures,
        "timed_out": timed_out,
        "pages_done": [int(result.get("page")) for result in results],
    }


# ---------------------------------------------------------------------------
# Probe JSON -> observations (pure; no I/O)
# ---------------------------------------------------------------------------


def _box_list(box) -> list[float] | None:
    if not isinstance(box, dict):
        return None
    try:
        values = [float(box[key]) for key in ("x0", "y0", "x1", "y1")]
    except (KeyError, TypeError, ValueError):
        return None
    if values[2] <= values[0] or values[3] <= values[1]:
        return None
    return [round(value, 3) for value in values]


def _level_mm(text: str | None) -> int | None:
    if not text:
        return None
    match = _LEVEL_RE.search(text)
    if not match:
        return None
    return int(match.group(1)) * 1000 + int(match.group(2))


def _category(code: str | None) -> tuple[str, bool]:
    upper = str(code or "").strip().upper()
    if upper.startswith("D"):
        return "door", True
    if upper.startswith("W"):
        return "window", False
    return "unknown", False


def _crop_name(panel: dict) -> str | None:
    try:
        row, column = int(panel["row"]), int(panel["column"])
    except (KeyError, TypeError, ValueError):
        return None
    name = f"r{row}c{column}_plan.png"
    return name if _CROP_NAME_RE.match(name) else None


def observations_from_probe(results, project_id: str, document_id: str,
                            run_id: str, crop_dir: str) -> dict:
    """Convert probe pages into review-only observations.

    ``results`` is a list of probe page payloads.  The returned dict has
    ``observations`` and ``summary``; no production dimension key
    (``width_mm``/``height_mm``/``leaf_widths_mm``) ever appears.
    """
    observations: list[dict] = []
    warnings: list[str] = []
    panel_count = 0
    skipped_no_code = 0
    single_total = 0
    all_total = 0
    shared_codes: set[str] = set()
    quantity_by_code: dict[str, list[dict]] = {}

    for result in results:
        page = int(result.get("page") or 1)
        grid = result.get("grid") or {}
        rows = grid.get("rows") or []
        for warning in result.get("warnings") or []:
            if isinstance(warning, str) and warning not in warnings:
                warnings.append(warning)
        for panel in result.get("panels") or []:
            if not isinstance(panel, dict):
                continue
            panel_count += 1
            try:
                row_index = int(panel.get("row")) - 1
            except (TypeError, ValueError):
                row_index = -1
            grid_row = rows[row_index] if 0 <= row_index < len(rows) else {}
            flags = [str(flag) for flag in (panel.get("flags") or [])]
            flags = [flag for flag in flags if not flag.startswith("height")]
            flags.append("scope_unknown:opening_or_frame")

            code = panel.get("code")
            if not code:
                # Empty grid cells are not door/window observations.  They stay
                # counted as panels but never become code-less rows in review.
                skipped_no_code += 1
                continue
            category, is_door = _category(code)
            cell = f"{panel.get('row')}/{panel.get('column')}"
            panel_box = _box_list(panel.get("bbox_pt"))
            plan_band = grid_row.get("plan_band") or []
            table_top = grid_row.get("table_top")
            region = None
            if panel_box:
                y0 = float(panel_box[1])
                y1 = float(plan_band[1]) if len(plan_band) == 2 else float(panel_box[3])
                if "width_band_expanded" in flags and isinstance(table_top, (int, float)):
                    y0, y1 = float(table_top) - 58.0, float(table_top) - 20.0
                region = [panel_box[0], round(y0, 3), panel_box[2], round(y1, 3)]
            crop = f"{crop_dir}/{_crop_name(panel)}" if _crop_name(panel) else None
            crop_url = (
                f"/api/documents/{document_id}/schedule/{run_id}/crop/"
                f"{_crop_name(panel)}"
                if _crop_name(panel) else None
            )
            header_box = _box_list(panel.get("header_bbox_pt")) or panel_box

            # -- quantities: one observation per TYPE entry; shared cells keep
            #    each code's own units and are never summed into a total.
            entries = [
                entry for entry in (panel.get("types") or [])
                if isinstance(entry, dict) and entry.get("code") is not None
            ]
            if not entries and panel.get("quantity") is not None and code:
                entries = [{"code": code, "quantity": panel.get("quantity")}]
            if not entries:
                # Older probe JSON carried merged TYPE cells only as a flag:
                # "multiple_types_in_cell:D2(x4)/D2'(x7)".  Parse it so a
                # stored probe result keeps its per-code quantities.
                for flag in flags:
                    if not flag.startswith("multiple_types_in_cell:"):
                        continue
                    payload = flag.split(":", 1)[1]
                    for match in re.finditer(
                        r"([DPW]\d{1,2}['’]?)\(x(\d+)\)", payload, re.I
                    ):
                        entries.append({
                            "code": match.group(1),
                            "quantity": int(match.group(2)),
                        })
            shared = bool(panel.get("shared_cell")) or len(entries) > 1
            for entry in entries:
                entry_code = str(entry.get("code")).upper()
                try:
                    quantity = int(entry.get("quantity"))
                except (TypeError, ValueError):
                    continue
                if quantity <= 0:
                    continue
                quantity_by_code.setdefault(entry_code, []).append(
                    {"page": page, "cell": cell, "quantity": quantity,
                     "shared_cell": shared}
                )
                if shared:
                    shared_codes.add(entry_code)
                    all_total += quantity
                    note = (
                        "Jumlah dari baris TYPE sel gabungan %s. Setiap kode "
                        "dihitung terpisah; jangan menjumlahkan D2 dan D2' "
                        "menjadi satu total pintu." % cell
                    )
                else:
                    single_total += quantity
                    all_total += quantity
                    note = (
                        "Jumlah unit dari baris TYPE (teks PDF), bukan hasil "
                        "OCR dan bukan cakupan pasokan."
                    )
                observations.append({
                    "project_id": project_id,
                    "document_id": document_id,
                    "run_id": run_id,
                    "page": page,
                    "code": entry_code,
                    "kind": "quantity",
                    "value_mm": quantity,
                    "unit": "unit",
                    "level_text": None,
                    "scope": "sheet_type_header",
                    "interpretation": "jumlah unit pada baris TYPE",
                    "method": "pdf_text_type_header",
                    "ocr_conf": None,
                    "bbox": header_box,
                    "bbox_space": "pdf_points",
                    "crop": crop,
                    "crop_url": crop_url,
                    "cell": cell,
                    "shared_cell": shared,
                    "status": "needs_review",
                    "review_required": True,
                    "flags": list(flags),
                    "category": category,
                    "is_door": is_door,
                    "note": note,
                })

            # -- width: opening/frame not distinguished, never a leaf width.
            candidates = [c for c in (panel.get("width_candidates") or [])
                          if isinstance(c, dict)]
            resolved = panel.get("width_mm")
            width_conf = None
            width_box = region
            if resolved is not None:
                matching = [c for c in candidates if c.get("value_mm") == resolved]
                pool = matching or candidates
                if pool:
                    best = max(pool, key=lambda c: float(c.get("conf") or -1))
                    width_box = _box_list(best.get("bbox_pt")) or region
                    conf = best.get("conf")
                    if isinstance(conf, (int, float)) and conf >= 0:
                        width_conf = round(float(conf), 1)
            kind = "window_width" if category == "window" else "width"
            if resolved is None:
                width_note = (
                    "Lebar belum terbaca/tidak konsisten. Angka pada gambar "
                    "tidak boleh ditebak; perlu crop dan review manual."
                )
                width_status = "unresolved"
            else:
                width_note = (
                    "Lebar terukur pada garis denah (bukaan/kusen). Apakah ini "
                    "bukaan struktur atau muka kusen belum dibedakan, dan lebar "
                    "daun tidak diukur. Wajib review manusia."
                )
                width_status = "needs_review"
            observations.append({
                "project_id": project_id,
                "document_id": document_id,
                "run_id": run_id,
                "page": page,
                "code": code,
                "kind": kind,
                "value_mm": resolved,
                "unit": "mm",
                "level_text": None,
                "scope": "opening_or_frame_unknown",
                "interpretation": (
                    "lebar bukaan/kusen; daun belum dibedakan"
                    if resolved is not None else "lebar belum terbaca"
                ),
                "method": "vector_grid_ocr_dual_pass",
                "ocr_conf": width_conf,
                "bbox": width_box,
                "bbox_space": "pdf_points",
                "crop": crop,
                "crop_url": crop_url,
                "cell": cell,
                "shared_cell": shared,
                "status": width_status,
                "review_required": True,
                "flags": list(flags),
                "category": category,
                "is_door": is_door,
                "note": width_note,
                "ocr_excerpt": str(panel.get("ocr_excerpt") or "")[:300] or None,
            })

            # -- level tag: an elevation, never a measured height.
            level_text = panel.get("level")
            level_value = _level_mm(level_text)
            if level_text and level_value is not None:
                level_conf = panel.get("level_conf")
                observations.append({
                    "project_id": project_id,
                    "document_id": document_id,
                    "run_id": run_id,
                    "page": page,
                    "code": code,
                    "kind": "level",
                    "value_mm": level_value,
                    "unit": "mm",
                    "level_text": level_text,
                    "scope": "elevation_head_level",
                    "interpretation": "tag level kepala (elevasi), bukan tinggi terukur",
                    "method": "ocr_tsv_level_tag",
                    "ocr_conf": (
                        round(float(level_conf), 1)
                        if isinstance(level_conf, (int, float)) and level_conf >= 0
                        else None
                    ),
                    "bbox": _box_list(panel.get("level_bbox_pt")),
                    "bbox_space": "pdf_points",
                    "crop": f"{crop_dir}/r{panel.get('row')}c{panel.get('column')}_section.png",
                    "crop_url": (
                        f"/api/documents/{document_id}/schedule/{run_id}/crop/"
                        f"r{panel.get('row')}c{panel.get('column')}_section.png"
                    ),
                    "cell": cell,
                    "shared_cell": shared,
                    "status": "needs_review",
                    "review_required": True,
                    "flags": list(flags),
                    "category": category,
                    "is_door": is_door,
                    "note": (
                        "H.+2.200 adalah level/elevasi kepala, bukan tinggi "
                        "terukur. Tinggi daun butuh pengurangan level lantai-"
                        "finish yang tidak ada di lembar ini."
                    ),
                })

    if skipped_no_code:
        warnings.append(
            f"{skipped_no_code} sel grid tanpa kode TYPE dilewati; sel kosong "
            "bukan observasi pintu/jendela."
        )
    width_observed = sum(1 for item in observations
                         if item["kind"] in ("width", "window_width")
                         and item["value_mm"] is not None)
    width_unresolved = sum(1 for item in observations
                           if item["kind"] in ("width", "window_width")
                           and item["value_mm"] is None)
    summary = {
        "panel_count": panel_count,
        "skipped_no_code_panels": skipped_no_code,
        "observation_count": len(observations),
        "width_observed": width_observed,
        "width_unresolved": width_unresolved,
        "level_observed": sum(1 for item in observations if item["kind"] == "level"),
        "quantity_observed": sum(1 for item in observations if item["kind"] == "quantity"),
        "unit_total_single_type_cells": single_total,
        "unit_total_all_type_cells": all_total,
        "shared_cell_codes": sorted(shared_codes),
        "shared_cells_are_not_a_combined_total": True,
        "auto_total_is_coverage": False,
        "production_dimensions_written": False,
        "prices_attached": False,
        "human_review": (
            "Wajib review manusia: lebar adalah bukaan/kusen dengan batas "
            "bukaan-vs-kusen UNKNOWN, tinggi hanya level, dan jumlah sel "
            "gabungan tidak boleh dijumlahkan otomatis."
        ),
        "notes": [
            "Angka berasal dari PDF asli (vektor + OCR dua lintasan), bukan QT.",
            "Tidak ada harga yang dihitung atau disarankan.",
            "Cakupan AF vs jumlah gambar tidak ditetapkan otomatis.",
        ],
        "quantity_by_code": quantity_by_code,
        "warnings": warnings,
    }
    return {"observations": observations, "summary": summary, "warnings": warnings}


# ---------------------------------------------------------------------------
# Public helpers used by server/tests
# ---------------------------------------------------------------------------


def crop_name_valid(name: str) -> bool:
    return bool(_CROP_NAME_RE.match(str(name or "")))
