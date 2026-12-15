"""Dimension-line evidence from shop drawings.

The title block tells us what the drawing *says* a door is.  The dimension
lines on the elevation tell us what the drawing *measures*.  This module reads
the second source independently and keeps it separate from production values.

Design rules
------------
* Native PDF word boxes are the primary evidence.  OCR is only a fallback for
  pages with no usable text layer and is rotated per orientation (vertical
  dimension labels are common on rotated shop drawings).
* No bounding box is invented: every box is the word box returned by
  ``pdftotext -bbox`` or by Tesseract after mapping back to page coordinates.
* No confidence score is treated as proof.  A dimension is ``verified`` only
  when an independent dimension label matches the title size, and any chain of
  segments sums to the overall height.
* A right-side label in the handle band (roughly 600–1400 mm) is recorded as a
  handle/hardware level and explicitly rejected as an overall height.
* Unknown stays unknown.  A title-only reading is ``title_only``, never
  ``dimension_verified``.

The output is deliberately scalar-friendly for ``item.source_dimensions``:
strings such as ``"900 + 200 + 1660 = 2760"`` and bbox strings such as
``"96.6,238.3,105.0,258.3"`` survive the server's scalar-only provenance
boundary.
"""

from __future__ import annotations

import itertools
import math
import re
import time
from pathlib import Path

import drawing

MAX_PAGES = 8
MAX_PANELS_PER_PAGE = 8
MIN_DIMENSION_MM = 100
MAX_DIMENSION_MM = 6000
CHAIN_TOLERANCE_MM = 5.0

_CODE_RE = re.compile(r"^[A-Z]{1,3}(?:\.\d{1,2})?'?$", re.IGNORECASE)
_NUMBER_RE = re.compile(r"^(\d{2,4})(?:[.,](\d{1,2}))?$")
_TITLE_HEAD_RE = re.compile(r"^(tipe|type|door\s*type|pintu)$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# small geometry/text helpers


def canonical_code(value) -> str:
    """Normalise ``P.1``/``P1`` to one key **without** erasing a prime.

    ``D9`` and ``D9'`` are different door types on the same schedule.  The
    apostrophe is identity, so it survives normalisation; curly and straight
    primes are the same character for comparison.
    """
    text = str(value or "").upper().replace("\u2019", "'").replace("`", "'")
    return re.sub(r"[^A-Z0-9']", "", text)



def _number(value):
    match = _NUMBER_RE.match(str(value or "").strip())
    if not match:
        return None
    whole = int(match.group(1))
    fraction = match.group(2)
    if fraction:
        return round(whole + int(fraction) / (10 ** len(fraction)), 2)
    return whole


def _bbox(words) -> list[float]:
    return [
        round(min(word["x0"] for word in words), 2),
        round(min(word["y0"] for word in words), 2),
        round(max(word["x1"] for word in words), 2),
        round(max(word["y1"] for word in words), 2),
    ]


def _center(box) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def _inside(point, box, pad: float = 0.0) -> bool:
    return (box[0] - pad <= point[0] <= box[2] + pad
            and box[1] - pad <= point[1] <= box[3] + pad)


def _bbox_text(box) -> str:
    return ",".join("%.2f" % value for value in box)


def _rows(words) -> list[dict]:
    rows = []
    for word in sorted(words, key=lambda item: (round(item["y0"], 1), item["x0"])):
        for row in rows:
            if abs(row["y"] - word["y0"]) <= 2.4:
                row["words"].append(word)
                break
        else:
            rows.append({"y": word["y0"], "words": [word]})
    for row in rows:
        row["words"].sort(key=lambda item: item["x0"])
    return rows


def _line_text(words, anchor, limit: int = 160) -> str:
    """Text on the same visual row around ``anchor`` (for display only)."""
    row = [word["text"] for word in words
           if abs(word["y0"] - anchor["y0"]) <= 2.4]
    text = " ".join(row)
    return text[:limit]


def _orientation(word) -> str | None:
    width = word["x1"] - word["x0"]
    height = word["y1"] - word["y0"]
    if width > height * 1.2:
        return "horizontal"
    if height > width * 1.2:
        return "vertical"
    return None


def _page_words(path, page: int, info: dict) -> tuple[list[dict], str]:
    """Native boxes first; rotated OCR only when dimensions are not readable."""
    words, method = drawing.page_words(path, page)
    numeric = [word for word in words if _number(word.get("text")) is not None]
    if len(numeric) >= 2:
        return words, "native_pdf_text_bbox" if method == "pdf_text_bbox" else method

    rotated = _ocr_page_rotated(path, page, info)
    if not rotated:
        return words, method
    merged = list(words)
    seen = {(word["text"].strip().lower(),
             round((word["x0"] + word["x1"]) / 2),
             round((word["y0"] + word["y1"]) / 2)) for word in merged}
    for word in rotated:
        key = (word["text"].strip().lower(),
               round((word["x0"] + word["x1"]) / 2),
               round((word["y0"] + word["y1"]) / 2))
        if key not in seen:
            merged.append(word)
            seen.add(key)
    return merged, "ocr_tsv_rotated"


def _ocr_page_rotated(path, page: int, info: dict) -> list[dict]:
    """Render one page and OCR it at 0/90/270, mapping boxes back to page."""
    try:
        png, width, height, _scale = drawing.render_page_png(path, page, max_dim=2600)
    except Exception:
        return []
    import tempfile

    with tempfile.TemporaryDirectory(prefix="daiken-dim-ocr-") as tmp:
        image_path = Path(tmp) / "page.png"
        image_path.write_bytes(png)
        try:
            local = drawing.ocr_words_rotated(image_path, rotations=(0, 90, 270))
        except Exception:
            return []
    if not local:
        return []
    sx = info["width"] / max(1, width)
    sy = info["height"] / max(1, height)
    words = []
    for word in local:
        x0 = min(max(0.0, word["x0"] * sx), info["width"])
        x1 = min(max(0.0, word["x1"] * sx), info["width"])
        y0 = min(max(0.0, word["y0"] * sy), info["height"])
        y1 = min(max(0.0, word["y1"] * sy), info["height"])
        if x1 <= x0 or y1 <= y0:
            continue
        words.append({
            "text": word["text"], "x0": x0, "y0": y0, "x1": x1, "y1": y1,
            "rotation": word.get("rotation", 0),
        })
    return words


# ---------------------------------------------------------------------------
# title-block parsing


def _titles(words, page_height: float) -> list[dict]:
    titles = []
    seen = set()
    for row in _rows(words):
        tokens = row["words"]
        for index, token in enumerate(tokens):
            code = token["text"].strip()
            if not _CODE_RE.match(code) or canonical_code(code) in seen:
                continue
            cursor = index + 1
            if cursor >= len(tokens):
                continue
            if tokens[cursor]["text"].strip() == "(":
                cursor += 1
            if cursor >= len(tokens):
                continue
            width_token = tokens[cursor]["text"].strip()
            width_match = re.match(r"^\(?(\d{2,4})(?:[.,]\d{1,2})?", width_token)
            if not width_match:
                continue
            cursor += 1
            if cursor >= len(tokens) or tokens[cursor]["text"].strip().lower() not in ("x", "×"):
                continue
            cursor += 1
            if cursor >= len(tokens):
                continue
            height = _number(tokens[cursor]["text"])
            if height is None:
                continue
            if cursor + 1 < len(tokens) and "mm" not in tokens[cursor + 1]["text"].lower():
                # The next token is usually "mm)"; allow it to be attached or separate.
                pass
            block = tokens[max(0, index - 2):min(len(tokens), cursor + 2)]
            text = " ".join(word["text"] for word in block).strip()
            if "pintu" not in text.lower() and "door" not in text.lower():
                # A code followed by a size is still a title if the row has the
                # "Tipe Pintu" label, but do not accept arbitrary code+size rows.
                continue
            box = _bbox(block)
            titles.append({
                "code": code,
                "title_width_mm": int(width_match.group(1)),
                "title_height_mm": int(height),
                "title_text": text,
                "title_bbox": box,
                "title_y": token["y0"],
                "page_height": page_height,
            })
            seen.add(canonical_code(code))
    return titles[:MAX_PANELS_PER_PAGE]


# ---------------------------------------------------------------------------
# panel geometry


def _numeric_labels(words, titles, page_width: float, page_height: float) -> list[dict]:
    title_rows = {round(title["title_y"], 1) for title in titles}
    title_boxes = [title["title_bbox"] for title in titles]
    labels = []
    for word in words:
        value = _number(word.get("text"))
        if value is None or not (MIN_DIMENSION_MM <= value <= MAX_DIMENSION_MM):
            continue
        if any(abs(word["y0"] - row) <= 3.0 for row in title_rows):
            continue
        center = _center([word["x0"], word["y0"], word["x1"], word["y1"]])
        if any(_inside(center, box, pad=2.0) for box in title_boxes):
            continue
        # Date/title-block year, not a door dimension.  Keep a genuine 2000 mm
        # width if it appears in the drawing area.
        if (1900 <= value <= 2100 and word["x0"] > page_width * 0.65
                and word["y0"] < page_height * 0.25):
            continue
        orientation = _orientation(word)
        if orientation is None:
            continue
        box = [round(word["x0"], 2), round(word["y0"], 2),
               round(word["x1"], 2), round(word["y1"], 2)]
        labels.append({
            "value_mm": value,
            "text": word["text"].strip(),
            "bbox": box,
            "orientation": orientation,
            "line": _line_text(words, word),
            "center": _center(box),
        })
    return labels


def _pair_width_labels(titles, width_labels):
    """Pair each title with the width label nearest its own horizontal band."""
    ordered_titles = sorted(titles, key=lambda item: item["title_bbox"][0])
    ordered_widths = sorted(width_labels, key=lambda item: item["bbox"][0])
    if len(ordered_titles) == len(ordered_widths):
        return list(zip(ordered_titles, ordered_widths))
    pairs = []
    used = set()
    for title in ordered_titles:
        center = _center(title["title_bbox"])[0]
        candidates = [
            (abs(label["center"][0] - center), index, label)
            for index, label in enumerate(ordered_widths) if index not in used
        ]
        if not candidates:
            pairs.append((title, None))
            continue
        _, index, label = min(candidates, key=lambda item: item[0])
        used.add(index)
        pairs.append((title, label))
    return pairs


def _nearest_label(labels, center):
    if not labels:
        return None
    return min(labels, key=lambda item: abs(item["center"][0] - center))


def _expand(box, dx: float, dy: float, page_width: float, page_height: float):
    return [
        round(max(0.0, box[0] - dx), 2),
        round(max(0.0, box[1] - dy), 2),
        round(min(page_width, box[2] + dx), 2),
        round(min(page_height, box[3] + dy), 2),
    ]


def _union(boxes):
    return [min(box[0] for box in boxes), min(box[1] for box in boxes),
            max(box[2] for box in boxes), max(box[3] for box in boxes)]


def _chain_from_verticals(verticals, overall):
    """Find a set of dimension segments that sums to the overall height."""
    others = [label for label in verticals if label is not overall]
    ordered = sorted(others, key=lambda item: item["bbox"][1], reverse=True)
    if len(ordered) >= 2:
        total = sum(item["value_mm"] for item in ordered)
        if abs(total - overall["value_mm"]) <= CHAIN_TOLERANCE_MM:
            return ordered
    # Tolerate one unrelated small label in the same column (e.g. a threshold).
    for size in range(min(4, len(ordered)), 1, -1):
        for subset in itertools.combinations(ordered, size):
            if abs(sum(item["value_mm"] for item in subset) - overall["value_mm"]) <= CHAIN_TOLERANCE_MM:
                return sorted(subset, key=lambda item: item["bbox"][1], reverse=True)
    return None


def _checks(title_width, title_height, width_label, height_label, chain, handle):
    checks = []
    checks.append({
        "id": "title_has_width_and_height",
        "ok": bool(title_width and title_height),
        "title_width_mm": title_width, "title_height_mm": title_height,
    })
    checks.append({
        "id": "width_line_independent_of_title",
        "ok": width_label is not None,
        "measured_width_mm": width_label["value_mm"] if width_label else None,
    })
    checks.append({
        "id": "height_line_independent_of_title",
        "ok": height_label is not None,
        "measured_height_mm": height_label["value_mm"] if height_label else None,
    })
    checks.append({
        "id": "title_width_matches_dimension_line",
        "ok": bool(title_width and width_label and title_width == width_label["value_mm"]),
        "title_mm": title_width,
        "measured_mm": width_label["value_mm"] if width_label else None,
    })
    checks.append({
        "id": "title_height_matches_dimension_line",
        "ok": bool(title_height and height_label and title_height == height_label["value_mm"]),
        "title_mm": title_height,
        "measured_mm": height_label["value_mm"] if height_label else None,
    })
    checks.append({
        "id": "height_chain_sums",
        "ok": None if chain is None else bool(chain["verified"]),
        "formula": chain["formula"] if chain else None,
        "sum_mm": chain["sum_mm"] if chain else None,
        "measured_height_mm": height_label["value_mm"] if height_label else None,
    })
    checks.append({
        "id": "handle_height_not_used_as_overall",
        "ok": handle is None or not height_label or handle["value_mm"] != height_label["value_mm"],
        "handle_mm": handle["value_mm"] if handle else None,
    })
    return checks


def _status(title_width, title_height, width_label, height_label, chain, handle):
    if width_label and height_label and title_width and title_height:
        if (title_width == width_label["value_mm"]
                and title_height == height_label["value_mm"]
                and (chain is None or chain["verified"])):
            return "dimension_verified"
        return "dimension_conflict"
    if width_label or height_label:
        return "dimension_partial"
    return "title_only"


def _note(status, chain, handle):
    if status == "dimension_verified":
        text = "Angka dari garis/label dimensi PDF asli dan cocok dengan judul."
    elif status == "dimension_conflict":
        text = "Angka garis dimensi berbeda dari judul; jangan pakai salah satunya sebagai produksi."
    elif status == "dimension_partial":
        text = "Sebagian angka hanya dari judul; garis dimensi belum lengkap."
    else:
        text = "Hanya ukuran judul; tidak ada garis dimensi independen yang terbaca."
    if chain:
        text += " Rantai tinggi: %s." % chain["formula"]
    if handle:
        text += " %d mm di sisi kanan adalah level handle, bukan tinggi keseluruhan." % handle["value_mm"]
    return text


# ---------------------------------------------------------------------------
# public page/document readers


def read_page_dimensions(path, page: int = 1, words=None, info=None) -> dict:
    """Read dimension-line evidence for every door panel on one page."""
    info = dict(info or drawing.page_info(path, page))
    if words is None:
        words, method = _page_words(path, page, info)
    else:
        method = "native_pdf_text_bbox"
    page_width, page_height = float(info["width"]), float(info["height"])
    titles = _titles(words, page_height)
    labels = _numeric_labels(words, titles, page_width, page_height)

    lower_widths = [
        label for label in labels
        if label["orientation"] == "horizontal"
        and page_height * 0.58 <= label["bbox"][1] <= page_height * 0.84
        and all(label["bbox"][1] < title["title_y"] - 4 for title in titles)
        and 300 <= label["value_mm"] <= 4000
    ]
    pairs = _pair_width_labels(titles, lower_widths)

    panels = []
    for title, width_label in pairs:
        center_x = width_label["center"][0] if width_label else _center(title["title_bbox"])[0]
        # Panel boundaries are midpoints between panel centres, so labels that
        # sit between two doors are assigned by proximity, never by a hardcoded x.
        centres = sorted({
            (label["center"][0] if label else _center(item["title_bbox"])[0])
            for item, label in pairs
        })
        boundaries = [0.0]
        for left, right in zip(centres, centres[1:]):
            boundaries.append((left + right) / 2.0)
        boundaries.append(page_width)
        index = centres.index(center_x) if center_x in centres else 0
        left_boundary = boundaries[index]
        right_boundary = boundaries[index + 1]

        in_panel = [
            label for label in labels
            if left_boundary - 1 <= label["center"][0] <= right_boundary + 1
        ]
        verticals = [label for label in in_panel if label["orientation"] == "vertical"]
        left_verticals = [label for label in verticals if label["center"][0] < center_x - 10]
        right_verticals = [label for label in verticals if label["center"][0] > center_x + 10]
        middle_verticals = [label for label in verticals
                            if abs(label["center"][0] - center_x) <= 10]

        height_label = max(left_verticals, key=lambda item: item["value_mm"]) if left_verticals else None
        if height_label is None and verticals:
            height_label = max(verticals, key=lambda item: item["value_mm"])
        chain_labels = _chain_from_verticals(left_verticals, height_label) if height_label else None

        chain = None
        if chain_labels:
            segments = [
                {"value_mm": label["value_mm"], "bbox": label["bbox"],
                 "text": label["text"], "xy": [label["bbox"][0], label["bbox"][1]]}
                for label in chain_labels
            ]
            total = sum(segment["value_mm"] for segment in segments)
            chain = {
                "formula": " + ".join(str(segment["value_mm"]) for segment in segments)
                           + " = " + str(height_label["value_mm"]),
                "segments": segments,
                "sum_mm": total,
                "status": "verified" if abs(total - height_label["value_mm"]) <= CHAIN_TOLERANCE_MM else "mismatch",
                "verified": abs(total - height_label["value_mm"]) <= CHAIN_TOLERANCE_MM,
            }

        handle = None
        for label in sorted(right_verticals, key=lambda item: abs(item["center"][1] - page_height * 0.58)):
            if (height_label and 600 <= label["value_mm"] <= 1400
                    and label["value_mm"] < height_label["value_mm"]):
                handle = {
                    "value_mm": label["value_mm"],
                    "bbox": label["bbox"],
                    "side": "right",
                    "role": "handle_or_hardware_height",
                    "line": label["line"],
                    "note": "Label sisi kanan; level handle/gagang, bukan tinggi keseluruhan.",
                }
                break

        rejected = []
        for label in verticals:
            if label is height_label:
                continue
            if handle and label["value_mm"] == handle["value_mm"]:
                rejected.append({
                    "value_mm": label["value_mm"], "bbox": label["bbox"],
                    "reason": "handle_or_hardware_height",
                })
            elif chain_labels and any(label is item for item in chain_labels):
                continue
            else:
                rejected.append({
                    "value_mm": label["value_mm"], "bbox": label["bbox"],
                    "reason": "not_part_of_overall_height_chain",
                })

        status = _status(
            title["title_width_mm"], title["title_height_mm"],
            width_label, height_label, chain, handle,
        )
        checks = _checks(
            title["title_width_mm"], title["title_height_mm"],
            width_label, height_label, chain, handle,
        )

        panel_labels = in_panel + ([width_label] if width_label else [])
        all_boxes = [label["bbox"] for label in panel_labels if label]
        if all_boxes:
            panel_crop = [
                round(max(0.0, min(box[0] for box in all_boxes) - 18), 2),
                round(max(0.0, min(box[1] for box in all_boxes) - 24), 2),
                round(min(page_width, max(box[2] for box in all_boxes) + 18), 2),
                round(min(page_height, title["title_y"] + 24), 2),
            ]
        else:
            panel_crop = _expand(title["title_bbox"], 24, 24, page_width, page_height)

        crops = {"panel": panel_crop}
        if width_label:
            crops["width"] = [
                round(max(0.0, width_label["bbox"][0] - 70), 2),
                round(max(0.0, width_label["bbox"][1] - 120), 2),
                round(min(page_width, width_label["bbox"][2] + 70), 2),
                round(min(page_height, width_label["bbox"][3] + 20), 2),
            ]
        if height_label:
            crops["height"] = [
                round(max(0.0, height_label["bbox"][0] - 34), 2),
                round(max(0.0, height_label["bbox"][1] - 30), 2),
                round(min(page_width, height_label["bbox"][2] + 95), 2),
                round(min(page_height, height_label["bbox"][3] + 30), 2),
            ]
        if chain_labels:
            crops["chain"] = _expand(_union([label["bbox"] for label in chain_labels]),
                                     38, 16, page_width, page_height)
        if handle:
            crops["handle"] = _expand(handle["bbox"], 34, 26, page_width, page_height)

        panels.append({
            "code": title["code"],
            "title_text": title["title_text"],
            "title_width_mm": title["title_width_mm"],
            "title_height_mm": title["title_height_mm"],
            "title_bbox": title["title_bbox"],
            "measured_width_mm": width_label["value_mm"] if width_label else None,
            "measured_height_mm": height_label["value_mm"] if height_label else None,
            "dimension_basis": "drawing_dimension_lines" if (width_label or height_label) else "title_text_only",
            "status": status,
            "width_evidence": _evidence(width_label, "horizontal") if width_label else None,
            "height_evidence": _evidence(height_label, "vertical") if height_label else None,
            "chain": chain,
            "handle_evidence": handle,
            "rejected_height_candidates": rejected,
            "checks": checks,
            "crops": crops,
            "caveats": [
                "Angka diukur dari label/garis dimensi pada PDF asli, bukan dari judul saja.",
                "Terverifikasi berarti angka garis cocok dengan judul; ini bukan approval produksi.",
                "Lebar dan tinggi adalah bukaan/level yang digambar; batas daun vs kusen belum final.",
                "Tinggi handle di sisi kanan tidak pernah dipakai sebagai tinggi keseluruhan.",
            ],
        })

    verified = sum(1 for panel in panels if panel["status"] == "dimension_verified")
    return {
        "page": page,
        "page_width": round(page_width, 3),
        "page_height": round(page_height, 3),
        "coordinate_space": info.get("coordinate_space", "pdf_points"),
        "method": method,
        "panels": panels,
        "summary": {
            "panels": len(panels),
            "verified": verified,
            "title_only": sum(1 for panel in panels if panel["status"] == "title_only"),
            "conflict": sum(1 for panel in panels if panel["status"] == "dimension_conflict"),
            "partial": sum(1 for panel in panels if panel["status"] == "dimension_partial"),
        },
        "warnings": [] if panels else [
            "Tidak ada blok 'Tipe Pintu' dengan garis dimensi yang terbaca di halaman ini."
        ],
    }


def _evidence(label, orientation):
    return {
        "value_mm": label["value_mm"],
        "text": label["text"],
        "line": label["line"],
        "bbox": label["bbox"],
        "orientation": orientation,
        "method": "native_pdf_text_bbox",
    }


def read_document_dimensions(path, pages=None) -> dict:
    """Read bounded pages and aggregate panel evidence."""
    first = drawing.page_info(path, 1)
    page_count = int(first.get("pages") or 1)
    if pages is None:
        pages = list(range(1, min(page_count, MAX_PAGES) + 1))
    else:
        pages = sorted({int(page) for page in pages if 1 <= int(page) <= page_count})
    results = [read_page_dimensions(path, page) for page in pages]
    panels = []
    for result in results:
        for panel in result["panels"]:
            panel = dict(panel)
            panel["page"] = result["page"]
            panel["method"] = result["method"]
            panels.append(panel)
    return {
        "file": Path(path).name,
        "pages": pages,
        "page_count": page_count,
        "panels": panels,
        "pages_detail": results,
        "summary": {
            "panels": len(panels),
            "verified": sum(1 for panel in panels if panel["status"] == "dimension_verified"),
            "title_only": sum(1 for panel in panels if panel["status"] == "title_only"),
            "conflict": sum(1 for panel in panels if panel["status"] == "dimension_conflict"),
            "partial": sum(1 for panel in panels if panel["status"] == "dimension_partial"),
        },
    }


# ---------------------------------------------------------------------------
# vector panel schedule (600 dpi, per panel)
#
# Sebagian gambar mencetak kode + jumlah di tabel, tetapi lebar/tinggi pintu
# digambar sebagai teks vektor di dalam panel.  Teks judul karena itu tidak
# memuat ukuran apa pun dan seluruh kandidat menjadi "ukuran kosong".  Panel
# dibaca dari PDF aslinya (bukan raster layar) pada 600 dpi, per panel, dengan
# dua pass OCR + uji rantai ukur; hanya angka yang benar-benar tercetak yang
# dipakai.  Tag level (`H.+2.200`) tetap catatan level, bukan tinggi pintu.

VECTOR_MAX_PAGES = 4
VECTOR_MAX_PANELS_PER_PAGE = 18
VECTOR_MIN_CONF = 60.0
VECTOR_DPI = 600
VECTOR_PAGE_BUDGET_S = 45.0
VECTOR_TOTAL_BUDGET_S = 70.0

_PROBE_MODULE = None


def _probe_module():
    """Muat ``scripts/drawing_probe.py`` (mesin panel yang sudah teruji)."""
    global _PROBE_MODULE
    if _PROBE_MODULE is not None:
        return _PROBE_MODULE
    import importlib.util

    path = Path(__file__).resolve().parent / "scripts" / "drawing_probe.py"
    spec = importlib.util.spec_from_file_location("daiken_drawing_probe", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _PROBE_MODULE = module
    return module


def read_vector_schedule(drawing_path, pages=None, crops_dir=None,
                         min_conf=VECTOR_MIN_CONF, deadline=None):
    """Baca panel jadwal pintu dari teks vektor pada PDF asli.

    ``pages`` dibatasi ``VECTOR_MAX_PAGES``; setiap halaman dibatasi
    ``VECTOR_MAX_PANELS_PER_PAGE`` panel dan ``VECTOR_PAGE_BUDGET_S`` detik.
    Halaman yang tidak dapat dipetakan (mis. bukan jadwal) dilaporkan sebagai
    peringatan, bukan kegagalan.
    """
    module = _probe_module()
    pages = [int(page) for page in (pages or [1]) if int(page) >= 1]
    started = time.monotonic()
    result = {
        "file": Path(drawing_path).name,
        "pages": 0,
        "panels": [],
        "warnings": [],
        "render": {"dpi": VECTOR_DPI, "method": "vector_panel_ocr"},
    }
    for page in pages[:VECTOR_MAX_PAGES]:
        if deadline is not None and time.monotonic() > deadline - VECTOR_PAGE_BUDGET_S:
            result["warnings"].append(
                "Batas waktu tercapai sebelum panel halaman %s dibaca; "
                "lebar panel halaman tersebut belum terisi." % page
            )
            break
        if time.monotonic() - started > VECTOR_TOTAL_BUDGET_S:
            result["warnings"].append(
                "Batas waktu panel (%ss) tercapai; halaman %s dan seterusnya "
                "belum dibaca." % (VECTOR_TOTAL_BUDGET_S, page)
            )
            break
        page_dir = None
        if crops_dir:
            page_dir = Path(crops_dir) / ("p%d" % page)
        try:
            probed = module.probe(
                str(drawing_path), page, dpi=VECTOR_DPI, min_conf=min_conf,
                crops_dir=str(page_dir) if page_dir else None,
            )
        except SystemExit as exc:
            result["warnings"].append(
                "Halaman %s bukan tabel jadwal berkolom: %s" % (page, exc)
            )
            continue
        except Exception as exc:  # pragma: no cover - lingkungan tanpa pdfplumber
            result["warnings"].append(
                "Panel halaman %s tidak dapat dibaca: %s" % (page, exc)
            )
            continue
        for warning in probed.get("warnings") or []:
            result["warnings"].append("Halaman %s: %s" % (page, warning))
        result["pages"] += 1
        panels = (probed.get("panels") or [])
        if len(panels) > VECTOR_MAX_PANELS_PER_PAGE:
            result["warnings"].append(
                "Halaman %s memiliki %s panel; hanya %s panel pertama dibaca."
                % (page, len(panels), VECTOR_MAX_PANELS_PER_PAGE)
            )
        for panel in panels[:VECTOR_MAX_PANELS_PER_PAGE]:
            section_crop = panel.get("crop_section")
            if section_crop:
                # Bukti yang disimpan hanya crop lebar (yang dipakai mengisi
                # nilai). Crop section hanya duplikat piksel; bbox level tetap
                # tercatat dalam point PDF.
                try:
                    Path(section_crop).unlink()
                except OSError:
                    pass
            result["panels"].append({
                "page": page,
                "code": panel.get("code"),
                "codes": panel.get("codes") or [],
                "element_type": panel.get("element_type"),
                "types": panel.get("types") or [],
                "shared_cell": bool(panel.get("shared_cell")),
                "header_text": panel.get("header_text"),
                "quantity": panel.get("quantity"),
                "quantity_basis": panel.get("quantity_basis"),
                "width_mm": panel.get("width_mm"),
                "width_candidates": panel.get("width_candidates") or [],
                "panel_bbox": panel.get("bbox_pt"),
                "level": panel.get("level"),
                "level_conf": panel.get("level_conf"),
                "level_bbox": panel.get("level_bbox_pt"),
                "head_level_mm": panel.get("head_level_mm"),
                "head_level_basis": panel.get("head_level_basis"),
                "flags": panel.get("flags") or [],
                "ocr_excerpt": panel.get("ocr_excerpt"),
                "crop_plan": panel.get("crop_plan"),
                "crop_section": None,
                "dpi": probed.get("render", {}).get("dpi", VECTOR_DPI),
            })
    return result


def _bbox_dict_to_text(box):
    if not isinstance(box, dict):
        return None
    keys = ("x0", "y0", "x1", "y1")
    if not all(key in box for key in keys):
        return None
    return _bbox_text([box[key] for key in keys])


def _page_names_a_code(drawing_path, page, wanted):
    """Halaman hanya dipindai bila teks aslinya menyebut kode yang dicari."""
    if not wanted:
        return True
    try:
        words, _method = drawing.page_words(drawing_path, page)
    except Exception:
        return True
    tokens = {canonical_code(word.get("text")) for word in words or []}
    return bool(tokens & wanted)


def attach_vector_schedule_dimensions(candidates, drawing_path, pages=None,
                                      crops_dir=None, deadline=None,
                                      min_conf=VECTOR_MIN_CONF):
    """Isi lebar panel yang tercetak pada kandidat yang ukurannya masih kosong.

    Nilai yang sudah ada tidak pernah ditimpa.  Tinggi tidak diisi dari tag
    level: tag level dicatat terpisah sebagai ``dimension_level_tag`` dan
    ``dimension_height_note`` supaya estimator melihat bahwa tingginya memang
    tidak dicetak.  Mengembalikan ``(candidates, report)``.
    """
    working = []
    for candidate in candidates or []:
        item = dict(candidate)
        item["source"] = dict(item.get("source") or {})
        item["evidence"] = dict(item.get("evidence") or {})
        item["source_dimensions"] = dict(item.get("source_dimensions") or {})
        working.append(item)

    report = {
        "file": Path(drawing_path).name,
        "pages": 0,
        "panels": 0,
        "panel_types": 0,
        "typed_panels": 0,
        "shared_cells": 0,
        "matched": [],
        "duplicate_matches": [],
        "width_filled": [],
        "height_filled": [],
        "quantity_filled": [],
        "unmatched_panels": [],
        "warnings": [],
        "evidence": [],
    }
    if not working:
        return working, report

    if crops_dir is None:
        stem = re.sub(r"[^A-Za-z0-9]+", "-", Path(drawing_path).stem).strip("-")[:60]
        crops_dir = Path(__file__).resolve().parent / "docs" / "dimension_evidence" / ("panel-" + stem)

    if pages is None:
        pages = sorted({
            item["source"].get("page") for item in working
            if isinstance(item["source"].get("page"), int)
        }) or [1]
    wanted = {canonical_code(item.get("code")) for item in working if item.get("code")}
    if not wanted:
        return working, report
    pages = [page for page in pages if _page_names_a_code(drawing_path, page, wanted)]
    if not pages:
        return working, report

    schedule = read_vector_schedule(
        drawing_path, pages=pages, crops_dir=crops_dir,
        min_conf=min_conf, deadline=deadline,
    )
    report["pages"] = schedule["pages"]
    report["panels"] = len(schedule["panels"])
    report["warnings"].extend(schedule["warnings"])

    by_code = {}
    for item in working:
        key = canonical_code(item.get("code"))
        if key:
            by_code.setdefault(key, []).append(item)

    def _width_note(panel, shared_with=()):
        if panel.get("width_mm") is None:
            flags = panel.get("flags") or []
            ambiguous = next((flag for flag in flags
                              if str(flag).startswith("width_ambiguous")), None)
            if ambiguous:
                values = str(ambiguous).split(":", 1)[-1]
                note = ("Lebar tidak diisi: OCR membaca beberapa angka berbeda pada "
                        "panel ini (%s mm) tanpa garis ukur yang dapat dipastikan; "
                        "isi manual dari gambar." % values)
            else:
                note = ("Lebar tidak diisi: garis ukur panel tidak menghasilkan angka "
                        "yang lolos uji OCR; isi manual dari gambar.")
        else:
            note = ("Lebar dibaca dari garis ukur panel pada render %s dpi; nilai harus "
                    "lolos dua pass OCR/uji rantai. Angka adalah bukaan panel, bukan "
                    "lebar daun." % panel.get("dpi"))
        if shared_with:
            note += (" Sel ini mencetak beberapa tipe (%s) dengan satu geometri; "
                     "nilai ini bukan dua pengukuran independen."
                     % "/".join([str(panel.get("code") or "?")] + list(shared_with)))
        return note

    shared_boxes = set()
    attached = set()
    for panel in schedule["panels"]:
        report["panel_types"] += len(panel.get("types") or [])
        if panel.get("code"):
            report["typed_panels"] += 1
        # The header's `types` list is authoritative.  One plan cell can print
        # two types (D2/D2'), but that is one geometry, not two detections.
        codes = []
        for entry in panel.get("types") or []:
            code = canonical_code(entry.get("code"))
            if code and code not in codes:
                codes.append(code)
        panel_code = canonical_code(panel.get("code"))
        if not codes and panel_code:
            codes = [panel_code]
        if not codes:
            continue
        targets = []
        for code in codes:
            targets.extend(by_code.get(code) or [])
        if not targets:
            report["unmatched_panels"].append(
                "%s (halaman %s)" % ("/".join(codes), panel["page"])
            )
            continue
        shared = len(codes) > 1
        bbox_text = _bbox_dict_to_text(panel.get("panel_bbox"))
        if shared:
            shared_boxes.add((panel["page"], bbox_text))
        width_candidates = [
            {"value_mm": entry.get("value_mm"), "conf": entry.get("conf"),
             "upscale": entry.get("pass_upscale"),
             "bbox": _bbox_dict_to_text(entry.get("bbox_pt"))}
            for entry in panel["width_candidates"]
        ]
        for item in targets:
            if id(item) in attached:
                report["duplicate_matches"].append(item["code"])
                continue
            attached.add(id(item))
            report["matched"].append(item["code"])
            key = canonical_code(item.get("code"))
            dimensions = item["source_dimensions"]
            if item.get("width_mm") is None and panel.get("width_mm") is not None:
                item["width_mm"] = panel["width_mm"]
                report["width_filled"].append(item["code"])
            dimensions.update({
                "dimension_method": "vector_panel_ocr_600dpi",
                "dimension_basis": "printed_panel_dimension",
                "dimension_status": "dimension_partial",
                "dimension_width_mm": panel.get("width_mm"),
                "dimension_width_bbox": bbox_text,
                "dimension_width_candidates": width_candidates,
                "dimension_width_note": _width_note(
                    panel,
                    shared_with=[code for code in codes if code != key],
                ),
                "dimension_height_mm": None,
                "dimension_level_tag": panel.get("level"),
                "dimension_head_level_mm": panel.get("head_level_mm"),
                "dimension_head_level_basis": panel.get("head_level_basis"),
                "dimension_element_type": (
                    panel.get("element_type")
                    or ("window" if str(item.get("code") or "").startswith("W") else "door")
                ),
                "dimension_shared_cell": shared,
                "dimension_shared_with": [code for code in codes if code != key],
                "dimension_cell_codes": list(codes),
                "dimension_height_note": (
                    "Tinggi daun pintu tidak dicetak sebagai angka pada panel ini; "
                    "tag level %s adalah elevasi kepala pintu, bukan tinggi daun, "
                    "jadi tidak dipakai sebagai height_mm." % panel.get("level")
                    if panel.get("level") else
                    "Tinggi daun pintu tidak dicetak sebagai angka pada panel ini."
                ),
                "dimension_page": panel["page"],
                "dimension_flags": panel["flags"],
                "dimension_panel_types": panel["types"],
                "dimension_crop_plan": panel.get("crop_plan"),
            })
            # Quantity comes from each type's own header, never from a shared
            # cell's single (first-type) count and never from a dimension.
            if not shared and panel.get("quantity") is not None:
                if item.get("quantity") is None:
                    item["quantity"] = panel["quantity"]
                    item["quantity_unit"] = item.get("quantity_unit") or "unit"
                    report["quantity_filled"].append(item["code"])
                elif item["quantity"] != panel["quantity"]:
                    report["warnings"].append(
                        "Jumlah kode %s berbeda: header panel %s vs kandidat %s."
                        % (item["code"], panel["quantity"], item["quantity"])
                    )
            missing = [
                field for field in ("code", "quantity", "width_mm", "height_mm")
                if item.get(field) in (None, "")
            ]
            item["reading_state"] = "partial" if missing else "complete"
            item["incomplete_fields"] = missing
            item["evidence"].update({
                "dimension_method": "vector_panel_ocr_600dpi",
                "dimension_page": panel["page"],
                "dimension_status": "dimension_partial",
                "dimension_crop_plan": panel.get("crop_plan"),
                "dimension_flags": panel["flags"],
            })
            report["evidence"].append({
                "code": item["code"],
                "codes": list(codes),
                "element_type": dimensions.get("dimension_element_type"),
                "shared_cell": shared,
                "page": panel["page"],
                "width_mm": panel.get("width_mm"),
                "level": panel.get("level"),
                "head_level_mm": panel.get("head_level_mm"),
                "crop_plan": panel.get("crop_plan"),
                "crop_section": panel.get("crop_section"),
                "flags": panel["flags"],
            })

    report["shared_cells"] = len(shared_boxes)
    if report["duplicate_matches"]:
        report["warnings"].append(
            "Panel ganda untuk kode yang sama tidak ditimpa: %s."
            % ", ".join(sorted(set(report["duplicate_matches"])))
        )

    if report["width_filled"]:
        report["warnings"].append(
            "Lebar panel terisi dari gambar: %s. Tinggi belum dicetak pada "
            "panel tersebut; lengkapi dari sumber lain."
            % ", ".join(report["width_filled"])
        )
    if report["unmatched_panels"]:
        report["warnings"].append(
            "Panel tanpa kandidat teks: %s (kode ganda/mirror atau kode tidak "
            "tercetak sebagai teks)." % ", ".join(report["unmatched_panels"][:12])
        )
    return working, report



def _find_panel(panels, code):
    key = canonical_code(code)
    for panel in panels:
        if canonical_code(panel.get("code")) == key:
            return panel
    return None


def attach_dimension_evidence(candidates, drawing_path, pages=None):
    """Attach measured dimension evidence to extraction candidates.

    Returns ``(enriched_candidates, report)``.  The candidate's title-derived
    ``width_mm``/``height_mm`` are left untouched; measured values live in
    ``source_dimensions`` under distinct keys.
    """
    candidates = [dict(candidate) for candidate in candidates]
    if not candidates:
        return candidates, {"file": Path(drawing_path).name, "panels": 0,
                            "verified": 0, "unmatched": [], "warnings": []}

    if pages is None:
        source_pages = []
        for candidate in candidates:
            source = candidate.get("source") if isinstance(candidate.get("source"), dict) else {}
            page = source.get("page")
            if isinstance(page, int) and page >= 1:
                source_pages.append(page)
        pages = sorted(set(source_pages)) or None

    document = read_document_dimensions(drawing_path, pages=pages)
    panels = document["panels"]
    matched = set()
    unmatched = []
    for candidate in candidates:
        code = candidate.get("code")
        panel = _find_panel(panels, code)
        dimensions = dict(candidate.get("source_dimensions") or {})
        if panel is None:
            if candidate.get("width_mm") or candidate.get("height_mm"):
                dimensions.setdefault("dimension_basis", "title_text_only")
                dimensions.setdefault("dimension_status", "title_only")
                dimensions.setdefault(
                    "dimension_note",
                    "Tidak ada panel/garis dimensi yang cocok; ukuran hanya dari judul.",
                )
            candidate["source_dimensions"] = dimensions
            if code:
                unmatched.append(str(code))
            continue

        matched.add(canonical_code(code))
        dimensions.update({
            "dimension_basis": panel["dimension_basis"],
            "dimension_status": panel["status"],
            "dimension_width_mm": panel["measured_width_mm"],
            "dimension_height_mm": panel["measured_height_mm"],
            "dimension_width_bbox": _bbox_text(panel["width_evidence"]["bbox"]) if panel["width_evidence"] else None,
            "dimension_height_bbox": _bbox_text(panel["height_evidence"]["bbox"]) if panel["height_evidence"] else None,
            "dimension_chain": panel["chain"]["formula"] if panel["chain"] else None,
            "dimension_chain_segments": ",".join(
                str(segment["value_mm"]) for segment in panel["chain"]["segments"]
            ) if panel["chain"] else None,
            "dimension_chain_sum_mm": panel["chain"]["sum_mm"] if panel["chain"] else None,
            "dimension_handle_mm": panel["handle_evidence"]["value_mm"] if panel["handle_evidence"] else None,
            "dimension_title": panel["title_text"],
            "dimension_page": panel["page"],
            "dimension_method": "native_pdf_text_bbox" if panel["method"] == "native_pdf_text_bbox" else panel["method"],
            "dimension_note": _note(panel["status"], panel["chain"], panel["handle_evidence"]),
        })
        source = dimensions.get("source") if isinstance(dimensions.get("source"), dict) else {}
        source = dict(source)
        source.setdefault("dimension_basis", panel["dimension_basis"])
        source.setdefault("dimension_status", panel["status"])
        dimensions["source"] = source
        candidate["source_dimensions"] = dimensions

        evidence = dict(candidate.get("evidence") or {})
        evidence.update({
            "dimension_status": panel["status"],
            "dimension_basis": panel["dimension_basis"],
            "dimension_page": panel["page"],
            "dimension_chain": panel["chain"]["formula"] if panel["chain"] else None,
            "dimension_handle_mm": panel["handle_evidence"]["value_mm"] if panel["handle_evidence"] else None,
        })
        candidate["evidence"] = evidence
        candidate["dimension_evidence"] = panel

    report = {
        "file": document["file"],
        "pages": document["pages"],
        "panels": len(panels),
        "verified": sum(1 for panel in panels if panel["status"] == "dimension_verified"),
        "title_only": sum(1 for panel in panels if panel["status"] == "title_only"),
        "conflict": sum(1 for panel in panels if panel["status"] == "dimension_conflict"),
        "partial": sum(1 for panel in panels if panel["status"] == "dimension_partial"),
        "matched": sorted(matched),
        "unmatched": sorted(set(unmatched)),
        "warnings": [],
    }
    if report["unmatched"]:
        report["warnings"].append(
            "Kode tanpa panel dimensi: %s. Dimensi kode tersebut tetap dari judul."
            % ", ".join(report["unmatched"])
        )
    return candidates, report
