"""Gambar kerja helpers: bounded page render, panel regions, crop OCR geometry.

Coordinate convention (explicit everywhere in API output):

* PDF pages use **PDF points** (1 pt = 1/72 inch) exactly like
  ``pdftotext -bbox``.  Origin is the **top-left** of the page, x grows to the
  right, y grows down, boxes are half-open ``[x0, x1) x [y0, y1)``.
* Raster images use **natural image pixels** with the same top-left origin.
* "relative" boxes are 0..1 fractions of the same page box.

Nothing here guesses door dimensions.  OCR only returns what a local
Tesseract/PDF text layer actually read; absent values stay absent.
"""

from __future__ import annotations

import csv
import html
import io
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from pdf_guard import PDFIUM_LOCK

MAX_PAGE_PIXELS = 4_000_000
MAX_CROP_PIXELS = 4_000_000
MAX_CROP_DIM = 5000
MAX_REGIONS = 40
MIN_REGION_WIDTH = 24.0
MIN_REGION_HEIGHT = 18.0
OCR_TSV_TIMEOUT_S = 45.0

COORDINATE_CONVENTION = (
    "top-left origin; x right; y down; half-open [x0,x1) x [y0,y1); "
    "PDF page points (1/72 in) or natural image pixels"
)

_DOOR_CODE_RE = re.compile(r"^[A-Z]{1,3}\d{1,2}['’]?$", re.IGNORECASE)
_NUMBER_RE = re.compile(r"^\d{2,4}(?:[.,]\d{1,2})?$")


class DrawingError(RuntimeError):
    """Berkas gambar tidak dapat dirender/dibaca."""


# ---------------------------------------------------------------------------
# Page metadata / rendering
# ---------------------------------------------------------------------------


def _suffix(path) -> str:
    return Path(path).suffix.lower()


def _pdfium():
    try:
        import pypdfium2  # type: ignore
    except Exception as exc:  # pragma: no cover - environment specific
        raise DrawingError("pypdfium2 tidak tersedia untuk merender PDF.") from exc
    return pypdfium2


def _pillow():
    try:
        from PIL import Image  # type: ignore
    except Exception as exc:  # pragma: no cover - environment specific
        raise DrawingError("Pillow tidak tersedia untuk membaca gambar.") from exc
    return Image


def page_info(path, page: int = 1) -> dict:
    """Return page dimensions in the natural coordinate space of the file."""
    path = str(path)
    suffix = _suffix(path)
    if suffix == ".pdf":
        pdfium = _pdfium()
        with PDFIUM_LOCK:
            document = pdfium.PdfDocument(path)
            try:
                count = len(document)
                if page < 1 or page > count:
                    raise DrawingError(f"Halaman {page} di luar rentang 1..{count}.")
                width, height = document[page - 1].get_size()
            finally:
                document.close()
        return {
            "page": page,
            "pages": count,
            "width": round(float(width), 3),
            "height": round(float(height), 3),
            "unit": "pt",
            "coordinate_space": "pdf_points",
        }
    if suffix in (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"):
        Image = _pillow()
        try:
            with Image.open(path) as image:
                width, height = image.size
        except Exception as exc:
            raise DrawingError(f"Gambar tidak dapat dibuka: {exc}") from exc
        if page != 1:
            raise DrawingError("Gambar hanya memiliki satu halaman.")
        return {
            "page": 1,
            "pages": 1,
            "width": int(width),
            "height": int(height),
            "unit": "px",
            "coordinate_space": "image_pixels",
        }
    raise DrawingError("Pratinjau halaman hanya tersedia untuk PDF atau gambar.")


def _scale_for(width: float, height: float, max_pixels: int, max_dim: int | None = None):
    if width <= 0 or height <= 0:
        raise DrawingError("Ukuran halaman tidak valid.")
    scales = [math.sqrt(max(1, max_pixels * 0.98) / (width * height))]
    if max_dim:
        scales.append(max_dim / max(width, height))
    return max(0.05, min(scales))


def _png_bytes(image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def render_page_png(path, page: int = 1, max_pixels: int = MAX_PAGE_PIXELS,
                    max_dim: int | None = 2200):
    """Render one page/image bounded by pixels and longest edge."""
    info = page_info(path, page)
    width, height = info["width"], info["height"]
    if info["coordinate_space"] == "pdf_points":
        pdfium = _pdfium()
        with PDFIUM_LOCK:
            document = pdfium.PdfDocument(str(path))
            try:
                pdf_page = document[page - 1]
                scale = _scale_for(width, height, max_pixels, max_dim)
                bitmap = pdf_page.render(scale=scale)
                image = bitmap.to_pil()
                return _png_bytes(image), image.width, image.height, scale
            finally:
                document.close()
    Image = _pillow()
    with Image.open(str(path)) as image:
        image = image.convert("RGB")
        scale = 1.0
        if image.width * image.height > max_pixels or (
            max_dim and max(image.size) > max_dim
        ):
            scale = _scale_for(image.width, image.height, max_pixels, max_dim)
            size = (max(1, int(image.width * scale)), max(1, int(image.height * scale)))
            image = image.resize(size)
        return _png_bytes(image), image.width, image.height, scale


def _clamp_box(box: dict, width: float, height: float) -> dict:
    x0 = max(0.0, min(float(box["x0"]), width))
    y0 = max(0.0, min(float(box["y0"]), height))
    x1 = max(0.0, min(float(box["x1"]), width))
    y1 = max(0.0, min(float(box["y1"]), height))
    if x1 - x0 < 1 or y1 - y0 < 1:
        raise DrawingError("Kotak crop kosong atau di luar halaman.")
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


def normalize_bbox(value, page_width: float | None = None,
                   page_height: float | None = None,
                   max_area_ratio: float = 0.9) -> dict:
    """Validate an input box and return canonical page/relative coordinates.

    Accepted shapes: ``{x0,y0,x1,y1}``, ``{x,y,width,height}``,
    ``{left,top,right,bottom}`` or a 4-item list.  ``unit``/``coordinate_space``
    may be ``"px"``, ``"pt"``, ``"ratio"``/``"relative"``.
    """
    if isinstance(value, (list, tuple)) and len(value) == 4:
        x0, y0, x1, y1 = value
        unit = "ratio" if max(abs(float(v)) for v in value) <= 1.0001 else "pt"
        raw = {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "unit": unit}
    elif isinstance(value, dict):
        raw = dict(value)
    else:
        raise DrawingError("bbox harus objek atau list 4 angka.")
    unit = str(raw.get("unit") or raw.get("coordinate_space") or "").lower()
    if "x0" in raw or "y0" in raw:
        try:
            x0, y0, x1, y1 = (float(raw[k]) for k in ("x0", "y0", "x1", "y1"))
        except (KeyError, TypeError, ValueError):
            raise DrawingError("bbox x0/y0/x1/y1 tidak valid.")
    elif "left" in raw:
        try:
            x0, y0, x1, y1 = (float(raw[k]) for k in ("left", "top", "right", "bottom"))
        except (KeyError, TypeError, ValueError):
            raise DrawingError("bbox left/top/right/bottom tidak valid.")
    else:
        try:
            x0 = float(raw["x"])
            y0 = float(raw["y"])
            x1 = x0 + float(raw["width"])
            y1 = y0 + float(raw["height"])
        except (KeyError, TypeError, ValueError):
            raise DrawingError("bbox x/y/width/height tidak valid.")
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        raise DrawingError("bbox mengandung angka tidak valid.")
    if x1 <= x0 or y1 <= y0:
        raise DrawingError("bbox harus memiliki lebar dan tinggi positif.")
    relative = unit in ("ratio", "relative", "normalized", "fraction")
    if relative:
        if x0 < 0 or y0 < 0 or x1 > 1.0001 or y1 > 1.0001:
            raise DrawingError("bbox relatif harus berada pada 0..1.")
        if (x1 - x0) * (y1 - y0) > max_area_ratio:
            raise DrawingError("Area crop terlalu besar; pilih area panel yang lebih kecil.")
        result = {
            "x0": x0, "y0": y0, "x1": x1, "y1": y1,
            "coordinate_space": "relative_page",
            "convention": "normalized 0..1; top-left origin",
        }
        if page_width and page_height:
            result["page_width"] = float(page_width)
            result["page_height"] = float(page_height)
            result["absolute"] = {
                "x0": x0 * page_width, "y0": y0 * page_height,
                "x1": x1 * page_width, "y1": y1 * page_height,
            }
        return result
    if not page_width or not page_height:
        raise DrawingError("bbox piksel/point memerlukan page_width dan page_height.")
    if x0 < 0 or y0 < 0 or x1 > page_width + 0.01 or y1 > page_height + 0.01:
        raise DrawingError("bbox keluar dari batas halaman.")
    if (x1 - x0) * (y1 - y0) > page_width * page_height * max_area_ratio:
        raise DrawingError("Area crop terlalu besar; pilih area panel yang lebih kecil.")
    return {
        "x0": x0, "y0": y0, "x1": x1, "y1": y1,
        "coordinate_space": "page_units",
        "convention": COORDINATE_CONVENTION,
        "page_width": float(page_width),
        "page_height": float(page_height),
        "relative": {
            "x0": x0 / page_width, "y0": y0 / page_height,
            "x1": x1 / page_width, "y1": y1 / page_height,
        },
    }


def render_crop_png(path, page: int, box: dict,
                    max_pixels: int = MAX_CROP_PIXELS) -> dict:
    """Render exactly ``box`` (page coordinates) and return PNG geometry."""
    info = page_info(path, page)
    width, height = info["width"], info["height"]
    box = _clamp_box(box, width, height)
    crop_width = box["x1"] - box["x0"]
    crop_height = box["y1"] - box["y0"]
    max_scale = min(MAX_CROP_DIM / crop_width, MAX_CROP_DIM / crop_height)
    scale = min(600.0 / 72.0, max_scale, math.sqrt(max_pixels * 0.98 / (crop_width * crop_height)))
    scale = max(1.0, scale)
    if info["coordinate_space"] == "pdf_points":
        pdfium = _pdfium()
        with PDFIUM_LOCK:
            document = pdfium.PdfDocument(str(path))
            try:
                pdf_page = document[page - 1]
                # pypdfium2 crop is "amount cut off": left, bottom, right, top.
                cut = (
                    box["x0"],
                    height - box["y1"],
                    width - box["x1"],
                    box["y0"],
                )
                bitmap = pdf_page.render(scale=scale, crop=cut)
                image = bitmap.to_pil()
            finally:
                document.close()
        actual_scale = scale
        offset = (box["x0"], box["y0"])
    else:
        Image = _pillow()
        with Image.open(str(path)) as source:
            image = source.convert("RGB").crop(
                (int(round(box["x0"])), int(round(box["y0"])),
                 int(round(box["x1"])), int(round(box["y1"])))
            )
        actual_scale = 1.0
        offset = (box["x0"], box["y0"])
    return {
        "png": _png_bytes(image),
        "width": image.width,
        "height": image.height,
        "scale": actual_scale,
        "box": box,
        "offset": offset,
    }


# ---------------------------------------------------------------------------
# OCR text / word boxes
# ---------------------------------------------------------------------------


def _tesseract_bin():
    return shutil.which("tesseract")


def ocr_words(image_path, timeout: float = OCR_TSV_TIMEOUT_S) -> list[dict]:
    """Tesseract TSV words in image pixels (top-left). Empty when unavailable."""
    binary = _tesseract_bin()
    if not binary:
        return []
    candidates: list[list[dict]] = []
    for psm in ("11", "6"):
        try:
            result = subprocess.run(
                [binary, str(image_path), "stdout", "--psm", psm, "tsv"],
                capture_output=True, timeout=max(1.0, timeout), check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode != 0 or not result.stdout:
            continue
        words = _parse_tsv(result.stdout.decode("utf-8", "replace"))
        if words:
            candidates.append(words)
    if not candidates:
        return []
    # Sparse drawing panels are much cleaner with psm 11.  Score real
    # high-confidence words first; garbage from the wrong page mode has many
    # low-confidence fragments.
    return max(candidates, key=_score_words)


def _score_words(words: list[dict]) -> float:
    confident = sum(1 for word in words if word.get("conf", 0) >= 60)
    return confident + len(words) * 0.05


def _parse_tsv(text: str) -> list[dict]:
    reader = csv.DictReader(io.StringIO(text), delimiter="\t")
    words = []
    for row in reader:
        word = (row.get("text") or "").strip()
        if not word:
            continue
        try:
            left = int(float(row.get("left") or 0))
            top = int(float(row.get("top") or 0))
            width = int(float(row.get("width") or 0))
            height = int(float(row.get("height") or 0))
            conf = float(row.get("conf") or 0)
        except (TypeError, ValueError):
            continue
        if width <= 0 or height <= 0 or conf < 0:
            continue
        words.append({
            "text": word,
            "x0": left, "y0": top, "x1": left + width, "y1": top + height,
            "line": (row.get("block_num"), row.get("par_num"), row.get("line_num")),
            "conf": conf,
        })
    return words


def words_from_pdf_text(path, page: int) -> list[dict]:
    """Native PDF text word boxes via pdftotext -bbox (PDF points, top-left)."""
    binary = shutil.which("pdftotext")
    if not binary:
        return []
    with tempfile.TemporaryDirectory(prefix="daiken-bbox-") as tmp:
        destination = Path(tmp) / "page.html"
        try:
            result = subprocess.run(
                [binary, "-bbox", "-f", str(page), "-l", str(page), str(path), str(destination)],
                capture_output=True, timeout=45, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        if result.returncode != 0 or not destination.exists():
            return []
        content = destination.read_text(encoding="utf-8", errors="replace")
    words = []
    for match in re.finditer(
        r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>',
        content,
    ):
        text = html.unescape(match.group(5)).strip()
        if not text:
            continue
        words.append({
            "text": text,
            "x0": float(match.group(1)), "y0": float(match.group(2)),
            "x1": float(match.group(3)), "y1": float(match.group(4)),
        })
    return words


def ocr_words_tiled(image_path, tile: int = 1600, overlap: int = 80,
                    timeout: float = 25.0, max_tiles: int = 24) -> list[dict]:
    """OCR a large sheet in bounded tiles, never by shrinking the whole page.

    Coordinates are returned in the original image pixel space.  Overlapping
    tiles are de-duplicated by text plus centre position so the same label on
    a tile seam is not counted twice.
    """
    Image = _pillow()
    source = Path(image_path)
    with Image.open(str(source)) as image:
        width, height = image.size
        if max(width, height) <= tile:
            return ocr_words(source, timeout=timeout)
        if math.ceil(width / tile) * math.ceil(height / tile) > max_tiles:
            tile = max(900, int(math.ceil(math.sqrt(width * height / max_tiles))))
            tile = min(tile, 2000)
        stride = max(200, tile - overlap)
        words: list[dict] = []
        seen = set()
        with tempfile.TemporaryDirectory(prefix="daiken-ocr-tiles-") as tmp:
            for top in range(0, height, stride):
                for left in range(0, width, stride):
                    right = min(width, left + tile)
                    bottom = min(height, top + tile)
                    if right - left < 24 or bottom - top < 24:
                        continue
                    crop = image.crop((left, top, right, bottom))
                    tile_path = Path(tmp) / f"tile-{left}-{top}.png"
                    crop.save(tile_path, format="PNG")
                    for word in ocr_words(tile_path, timeout=timeout):
                        item = dict(word)
                        for key in ("x0", "x1"):
                            item[key] = word[key] + left
                        for key in ("y0", "y1"):
                            item[key] = word[key] + top
                        centre = (
                            item["text"].strip().lower(),
                            round((item["x0"] + item["x1"]) / 2 / 8),
                            round((item["y0"] + item["y1"]) / 2 / 8),
                        )
                        if centre in seen:
                            continue
                        seen.add(centre)
                        words.append(item)
                    # Skip tiles fully inside the overlap of the previous column.
                    if right >= width:
                        break
                if bottom >= height:
                    break
    words.sort(key=lambda item: (item["y0"], item["x0"]))
    return words


def ocr_words_rotated(image_path, rotations=(0, 90, 270),
                      timeout: float = OCR_TSV_TIMEOUT_S) -> list[dict]:
    """OCR an image at several rotations and map boxes back to source pixels.

    Shop-drawing dimension labels are often rotated 90°/270° relative to the
    page.  Running unrotated OCR over the whole page loses those labels, while
    shrinking the page to make the text horizontal loses small glyphs.  This
    helper rotates the actual pixels, OCRs each orientation, and maps every
    word box back to the original image coordinate space.

    ``rotations`` uses degrees counter-clockwise: 90 is Pillow's ROTATE_90 and
    270 is ROTATE_270.  Returned words keep ``rotation`` so callers can see
    which pass produced them; no confidence threshold is applied here.
    """
    Image = _pillow()
    source = Path(image_path)
    with Image.open(str(source)) as opened:
        image = opened.convert("RGB")
        width, height = image.size
        results: list[dict] = []
        with tempfile.TemporaryDirectory(prefix="daiken-ocr-rot-") as tmp:
            for angle in rotations:
                angle = int(angle) % 360
                if angle not in (0, 90, 180, 270):
                    continue
                if angle == 0:
                    rotated = image
                elif angle == 90:
                    rotated = image.transpose(Image.ROTATE_90)
                elif angle == 180:
                    rotated = image.transpose(Image.ROTATE_180)
                else:
                    rotated = image.transpose(Image.ROTATE_270)
                path = Path(tmp) / ("rot-%d.png" % angle)
                rotated.save(path)
                for word in ocr_words(path, timeout=timeout):
                    box = _map_rotated_box(
                        [word["x0"], word["y0"], word["x1"], word["y1"]],
                        angle, width, height,
                    )
                    if box[2] <= box[0] or box[3] <= box[1]:
                        continue
                    item = dict(word)
                    item.update({
                        "x0": box[0], "y0": box[1], "x1": box[2], "y1": box[3],
                        "rotation": angle,
                    })
                    results.append(item)
    # The same label can be read on more than one pass; keep the best box per
    # text+centre and prefer a rotated pass when confidence ties.
    best: dict[tuple, dict] = {}
    for word in results:
        key = (
            str(word.get("text") or "").strip().lower(),
            round((word["x0"] + word["x1"]) / 2 / 8),
            round((word["y0"] + word["y1"]) / 2 / 8),
        )
        current = best.get(key)
        if current is None:
            best[key] = word
            continue
        current_conf = float(current.get("conf") or 0)
        new_conf = float(word.get("conf") or 0)
        if new_conf > current_conf or (
            new_conf == current_conf and word.get("rotation") and not current.get("rotation")
        ):
            best[key] = word
    return list(best.values())


def _map_rotated_box(box, angle: int, width: int, height: int) -> list[float]:
    """Map a box from a rotated image back to the original image pixels."""
    x0, y0, x1, y1 = box
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    mapped = []
    for x, y in corners:
        if angle == 90:
            # ROTATE_90 (CCW): original (x,y) -> (y, width-1-x).
            mapped.append((width - 1 - y, x))
        elif angle == 180:
            mapped.append((width - 1 - x, height - 1 - y))
        elif angle == 270:
            # ROTATE_270 (CW): original (x,y) -> (height-1-y, x).
            mapped.append((y, height - 1 - x))
        else:
            mapped.append((x, y))
    xs = [point[0] for point in mapped]
    ys = [point[1] for point in mapped]
    return [min(xs), min(ys), max(xs), max(ys)]


def page_words(path, page: int) -> tuple[list[dict], str]:
    """Word boxes in page coordinates plus the actual source of the boxes."""
    info = page_info(path, page)
    if info["coordinate_space"] == "pdf_points":
        words = words_from_pdf_text(path, page)
        if len(words) >= 8:
            return words, "pdf_text_bbox"
        png, width, height, scale = render_page_png(path, page, max_dim=3000)
        with tempfile.TemporaryDirectory(prefix="daiken-ocr-page-") as tmp:
            image_path = Path(tmp) / "page.png"
            image_path.write_bytes(png)
            local = ocr_words_tiled(image_path, timeout=30)
        factor = info["width"] / max(1, width)
        for word in local:
            for key in ("x0", "x1"):
                word[key] = word[key] * factor
            for key in ("y0", "y1"):
                word[key] = word[key] * (info["height"] / max(1, height))
        return local, "ocr_tsv"
    # Images: OCR the original pixels in bounded tiles.  Resizing a whole
    # large sheet to 2400 px destroys small door labels and dimensions.
    local = ocr_words_tiled(path, timeout=30)
    return local, "ocr_tsv"


# ---------------------------------------------------------------------------
# Region detection (text layout only; never visual door interpretation)
# ---------------------------------------------------------------------------


def _union(boxes: list[dict]) -> dict:
    return {
        "x0": min(box["x0"] for box in boxes),
        "y0": min(box["y0"] for box in boxes),
        "x1": max(box["x1"] for box in boxes),
        "y1": max(box["y1"] for box in boxes),
    }


def _line_text(words: list[dict], limit: int = 180) -> str:
    ordered = sorted(words, key=lambda word: (round(word["y0"], 1), word["x0"]))
    return " ".join(word["text"] for word in ordered)[:limit]


def _door_code(value: str) -> bool:
    text = (value or "").strip()
    return bool(_DOOR_CODE_RE.match(text)) and any(ch.isdigit() for ch in text)


def _row_groups(words: list[dict], tolerance: float) -> list[list[dict]]:
    ordered = sorted(words, key=lambda word: ((word["y0"] + word["y1"]) / 2, word["x0"]))
    groups: list[list[dict]] = []
    for word in ordered:
        center = (word["y0"] + word["y1"]) / 2
        if groups:
            last = groups[-1]
            last_center = sum((item["y0"] + item["y1"]) / 2 for item in last) / len(last)
            if abs(center - last_center) <= tolerance:
                last.append(word)
                continue
        groups.append([word])
    return groups


def detect_regions(path, page: int = 1, max_regions: int = MAX_REGIONS) -> dict:
    """Detect panel crops from actual text layout.

    Door schedule sheets often label panels with ``D1 (2 UNIT)`` etc.  Those
    labels give real anchor rows; column boundaries come from the x-extent of
    all words between two anchor rows.  When no labels exist, conservative
    text-band regions are returned.  The method is reported, never hidden.
    """
    info = page_info(path, page)
    words, source = page_words(path, page)
    pristine = [word for word in words if word["text"].strip()]
    if not pristine:
        return {
            "regions": [], "method": source, "warnings": [
                "Tidak ada teks/koordinat yang terbaca pada halaman ini. "
                "Gambar tetap dapat di-crop manual untuk OCR."
            ],
        }
    heights = sorted(word["y1"] - word["y0"] for word in pristine)
    line_height = heights[len(heights) // 2] or 8.0
    code_words = [
        word for word in pristine
        if _door_code(word["text"]) and word["x0"] < info["width"] * 0.82
    ]
    regions: list[dict] = []
    warnings: list[str] = []
    if len(code_words) >= 2:
        tolerance = max(3.0, line_height * 0.9)
        rows = [
            group for group in _row_groups(code_words, tolerance)
            if len(group) >= 1
        ]
        rows.sort(key=lambda group: min(word["y0"] for word in group))
        page_width, page_height = info["width"], info["height"]
        for index, row in enumerate(rows):
            label_y = min(word["y0"] for word in row)
            next_y = (
                min(word["y0"] for word in rows[index + 1])
                if index + 1 < len(rows)
                else min(page_height, label_y + page_height * 0.45)
            )
            y0 = max(0.0, label_y - line_height * 1.4)
            y1 = max(y0 + line_height * 2, next_y - line_height * 1.4)
            row.sort(key=lambda word: word["x0"])
            # Codes closer than one estimated panel belong to one panel
            # (e.g. "D2" and "D2'" share a door elevation).
            panels: list[list[dict]] = []
            for code in row:
                if panels and code["x0"] - max(item["x1"] for item in panels[-1]) < 70:
                    panels[-1].append(code)
                else:
                    panels.append([code])
            for panel_index, panel_codes in enumerate(panels):
                left_anchor = (
                    max(item["x1"] for item in panels[panel_index - 1])
                    if panel_index > 0 else None
                )
                right_anchor = (
                    min(item["x0"] for item in panels[panel_index + 1])
                    if panel_index + 1 < len(panels) else None
                )
                x_start = min(item["x0"] for item in panel_codes)
                x_end = max(item["x1"] for item in panel_codes)
                x0 = (
                    (left_anchor + x_start) / 2 if left_anchor is not None
                    else max(0.0, x_start - 40)
                )
                x1 = (
                    (x_end + right_anchor) / 2 if right_anchor is not None
                    else min(page_width, x_end + 40)
                )
                padding = 8.0
                x0 = max(0.0, x0 - padding)
                x1 = min(page_width, x1 + padding)
                if x1 - x0 < 70:
                    grow = (70 - (x1 - x0)) / 2
                    x0 = max(0.0, x0 - grow)
                    x1 = min(page_width, x1 + grow)
                region_box = {"x0": x0, "y0": y0, "x1": x1, "y1": y1}
                label_words = [
                    word for word in pristine
                    if x_start - 2 <= (word["x0"] + word["x1"]) / 2 <= x_end + 42
                    and label_y - line_height * 1.6 <= (word["y0"] + word["y1"]) / 2
                    <= label_y + line_height * 2.2
                ]
                code_text = " / ".join(item["text"] for item in panel_codes)
                label = _line_text(label_words or panel_codes, 120)
                regions.append({
                    "label": label or code_text,
                    "code": code_text,
                    "codes": [item["text"] for item in panel_codes],
                    "kind": "door_panel",
                    "bbox": region_box,
                    "source": "layout",
                    "method": source,
                    "excerpt": _line_text(
                        [
                            word for word in pristine
                            if x0 <= (word["x0"] + word["x1"]) / 2 <= x1
                            and y0 <= (word["y0"] + word["y1"]) / 2 <= y1
                        ],
                        300,
                    ),
                })
                if len(regions) >= max_regions:
                    break
            if len(regions) >= max_regions:
                break
        if regions:
            warnings.append(
                "Batas panel adalah perkiraan dari posisi teks kode pintu, bukan "
                "pemahaman gambar. Sesuaikan crop manual bila batas meleset."
            )
        else:
            warnings.append("Kode pintu ditemukan tetapi batas panel tidak dapat dihitung.")
    if not regions:
        warnings.append(
            "Tidak ada label kode pintu yang dapat dijadikan region panel. "
            "Seret kotak manual pada halaman untuk crop dan OCR."
        )
    return {
        "regions": regions,
        "method": source,
        "warnings": warnings,
        "words": len(pristine),
    }


# ---------------------------------------------------------------------------
# Field → word box mapping (only exact, unique OCR tokens)
# ---------------------------------------------------------------------------


def _norm_code(value: str) -> str:
    text = str(value or "").upper().replace("\u2019", "'").replace("`", "'")
    return re.sub(r"[^A-Z0-9']", "", text)


def _find_code_box(code: str, words: list[dict]) -> list[float] | None:
    target = _norm_code(code)
    if not target:
        return None
    boxes = []
    for size in (1, 2, 3):
        for index in range(0, len(words) - size + 1):
            chunk = words[index:index + size]
            joined = _norm_code("".join(word["text"] for word in chunk))
            if joined == target:
                boxes.append(_union(chunk))
    if not boxes:
        return None
    box = boxes[0]
    return [box["x0"], box["y0"], box["x1"], box["y1"]]


def _same_line(words: list[dict], anchor: dict) -> list[dict]:
    center_y = (anchor["y0"] + anchor["y1"]) / 2
    height = max(1.0, anchor["y1"] - anchor["y0"])
    return [
        word for word in words
        if abs((word["y0"] + word["y1"]) / 2 - center_y) <= height * 1.2
    ]


def _exact_number(value) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if abs(number - round(number)) < 0.001:
        return str(int(round(number)))
    return ("%s" % number).rstrip("0").rstrip(".")


def assign_field_boxes(candidate: dict, words: list[dict]) -> dict:
    """Attach field boxes only where an exact OCR token exists.

    Returns ``{field: {bbox, line, text}}`` in crop-image pixels.  No numeric
    value is ever matched to a drawing size by assumption; a token must equal
    the value that extraction actually wrote into ``candidate``.
    """
    if not words:
        return {}
    code_box = _find_code_box(candidate.get("code") or "", words)
    result: dict[str, dict] = {}
    anchor = None
    if code_box:
        anchor = {"x0": code_box[0], "y0": code_box[1], "x1": code_box[2], "y1": code_box[3]}
        result["code"] = {
            "bbox": list(code_box),
            "text": candidate.get("code"),
            "line": _line_text(_same_line(words, anchor)),
        }
    anchor_words = _same_line(words, anchor) if anchor else words
    for field in ("quantity", "width_mm", "height_mm", "thickness_mm"):
        target = _exact_number(candidate.get(field))
        if not target:
            continue
        exact = [word for word in words if word["text"].strip().replace(",", ".") == target]
        if field == "quantity" and not exact:
            # Door labels often OCR as "(2" + "UNIT)" on the same line as the
            # code.  The token still contains the real box; strip punctuation
            # for comparison but keep the original text in the excerpt.
            exact = [
                word for word in words
                if word["text"].strip().replace(",", ".").strip("()[]{}.,;:") == target
            ]
        if not exact:
            continue
        if field == "quantity":
            nearby = [word for word in anchor_words if word in exact]
            if not nearby:
                continue
            match = nearby[0]
        else:
            unique = {(word["x0"], word["y0"]) for word in exact}
            if len(unique) > 1:
                if not anchor:
                    continue
                match = min(
                    exact,
                    key=lambda word: (
                        ((word["x0"] + word["x1"]) / 2 - (anchor["x0"] + anchor["x1"]) / 2) ** 2
                        + ((word["y0"] + word["y1"]) / 2 - (anchor["y1"] + anchor["y0"]) / 2) ** 2
                    ),
                )
                if (match["y0"] - anchor["y1"]) > 260:
                    continue
            else:
                match = exact[0]
        result[field] = {
            "bbox": [match["x0"], match["y0"], match["x1"], match["y1"]],
            "text": match["text"],
            "line": _line_text(_same_line(words, match)),
        }
    return result


def candidate_fields_local(candidate: dict, words: list[dict]) -> list[dict]:
    """Per-field presentation rows for one extracted candidate."""
    boxes = assign_field_boxes(candidate, words)
    specs = (
        ("code", "Kode", "", "unknown"),
        ("quantity", "Jumlah", candidate.get("quantity_unit") or "unit", "unknown"),
        ("width_mm", "Lebar", "mm", "opening"),
        ("height_mm", "Tinggi", "mm", "opening"),
        ("thickness_mm", "Tebal", "mm", "unknown"),
    )
    fields = []
    for field, label, unit, interpretation in specs:
        value = candidate.get(field)
        box = boxes.get(field)
        fields.append({
            "field": field,
            "label": label,
            "value": value,
            "unit": unit,
            "interpretation": interpretation,
            "method": "ocr_tsv" if box else "ocr_text",
            "status": "explicit" if value not in (None, "") else "missing",
            "excerpt": box.get("text") if box else candidate.get("evidence", {}).get("excerpt"),
            "has_bbox": bool(box),
            "bbox_local": box.get("bbox") if box else None,
            "bbox_text": box.get("text") if box else None,
        })
    return fields


def dimension_observations(words: list[dict]) -> tuple[list[dict], list[dict]]:
    """Read numeric drawing text without assigning it to a door field.

    Values are returned as observations with their exact OCR box and line
    context.  Interpretation stays ``unknown``; the caller/UI must not treat
    these as production dimensions.
    """
    numbers = []
    for word in words:
        raw = word["text"].strip().replace(",", ".")
        if not re.fullmatch(r"\d{2,4}(?:\.\d{1,2})?", raw):
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if not (100 <= value <= 6000):
            continue
        if 1900 <= value <= 2100:  # plan dates / years, never a door size
            continue
        numbers.append({
            "value": value,
            "text": word["text"],
            "bbox": [word["x0"], word["y0"], word["x1"], word["y1"]],
            "line": _line_text(_same_line(words, word), 120),
            "conf": word.get("conf"),
        })
    observations = []
    seen = set()
    for item in numbers:
        key = (item["value"], round(item["bbox"][0], 1), round(item["bbox"][1], 1))
        if key in seen:
            continue
        seen.add(key)
        observations.append({
            **item,
            "unit": "mm?",
            "interpretation": "unknown",
            "method": "ocr_tsv",
            "status": "observed",
            "note": "Angka terbaca dari gambar; belum ditetapkan sebagai ukuran pintu.",
        })
    patterns = []
    by_value: dict[float, list[dict]] = {}
    for number in numbers:
        by_value.setdefault(number["value"], []).append(number)
    for value, items in by_value.items():
        distinct = {(round(item["bbox"][0]), round(item["bbox"][1])) for item in items}
        if len(distinct) < 2 or len(distinct) > 6:
            continue
        total_value = value * len(distinct)
        total_match = next(
            (item for item in numbers if abs(item["value"] - total_value) <= max(1.0, total_value * 0.01)),
            None,
        )
        if not total_match:
            continue
        boxes = [item["bbox"] for item in items] + [total_match["bbox"]]
        patterns.append({
            "kind": "observed_leaf_arithmetic",
            "leaf_value": value,
            "leaf_count": len(distinct),
            "total_value": total_match["value"],
            "bbox": [
                min(box[0] for box in boxes), min(box[1] for box in boxes),
                max(box[2] for box in boxes), max(box[3] for box in boxes),
            ],
            "text": "%d × %s = %s" % (len(distinct), ("%g" % value), total_match["text"]),
            "interpretation": "leaf / opening (belum final)",
            "method": "ocr_tsv_arithmetic",
            "status": "observed",
            "note": (
                "Pola angka berulang dan jumlahnya cocok secara aritmetika. "
                "Ini observasi gambar, bukan nilai produksi; estimator tetap menentukan."
            ),
        })
    return observations, patterns
