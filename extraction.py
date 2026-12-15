"""Ekstraksi dokumen lokal untuk Daiken Quotation Workspace.

Fungsi utama:

    extract_document(path) -> {
        "text": str,
        "pages": int,          # jumlah halaman dokumen (PDF), 1 untuk gambar
        "method": str,         # "pdf_text" | "pdf_text+ocr" | "ocr"
        "candidates": list[dict],
        "warnings": list[str],
        "page_details": list[dict],   # {"page", "method", "chars"}
    }

Format yang didukung: PDF, PNG, JPG/JPEG. PDF dibaca lebih dulu lewat lapisan
teks asli (pdftotext, cadangan pypdf). Halaman yang tidak punya teks dirender
300 dpi lalu di-OCR dengan Tesseract. Gambar langsung di-OCR.

Batas: maksimal MAX_PAGES halaman, MAX_FILE_BYTES byte, TOTAL_BUDGET_S detik
untuk seluruh dokumen (teks asli + render + OCR), dan OCR dibatasi
ocr_budget_s detik (default OCR_TOTAL_BUDGET_S). Setiap keluaran eksternal
(pdftotext, tesseract) ditulis ke berkas lalu dibaca dengan batas ukuran;
halaman dirender dengan batas MAX_RENDER_PIXELS piksel (dpi turun otomatis,
halaman yang terlalu besar dilewati dengan peringatan jujur). Teks per halaman
dibatasi MAX_PAGE_TEXT_CHARS dan teks total MAX_TEXT_CHARS. Bila batas
tercapai, hasil dikembalikan sebagian dengan warnings yang jujur, bukan
ditebak.

Kandidat item hanya dibuat bila ada kode pintu DAN pasangan ukuran eksplisit
yang berdekatan. Kuantitas hanya diisi bila ada bukti eksplisit berupa label
QTY/JUMLAH dengan satuan, atau angka dengan satuan (UNIT/SET/PCS/DAUN/...)
pada baris yang sama. Kuantitas yang tidak terbukti tetap None (tidak pernah
diasumsikan 1). Field material yang tidak eksplisit tetap None.

Bukti tiap kandidat menyimpan berkas, halaman, metode ("pdf_text"/"ocr"), dan
kutipan teks. OCR Tesseract hanya membaca teks yang tercetak; hasilnya bukan
pemahaman gambar/multimodal dan tidak menafsirkan garis ukur, simbol, atau
maksud gambar.

Skema kandidat (selaras item pada IMPLEMENTATION.md):

    {
      "id", "code", "description", "quantity", "quantity_unit",
      "width_mm", "height_mm", "thickness_mm", "leaf_widths_mm",
      "core", "substrate", "finishing", "scope", "status",
      "source": {"file", "page"},
      "evidence": {"file", "page", "method", "excerpt"},
      "historical": {"unit_price", "total_price"},
      "components": []
    }

Nilai yang tidak diketahui adalah None (bukan 0). "quantity_unit" disertakan
agar jumlah SET dan UNIT tidak tertukar saat review.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import shutil
import subprocess
import tempfile
import time

from pdf_guard import PDFIUM_LOCK

__all__ = [
    "extract_document",
    "extract_candidates",
    "ExtractionError",
    "UnsupportedFormatError",
    "MAX_PAGES",
    "MAX_FILE_BYTES",
    "OCR_PAGE_TIMEOUT_S",
    "OCR_TOTAL_BUDGET_S",
    "TOTAL_BUDGET_S",
    "MAX_TEXT_CHARS",
    "MAX_PAGE_TEXT_CHARS",
    "MAX_PDF_TEXT_BYTES",
    "MAX_RENDER_PIXELS",
]

MAX_PAGES = 25
MAX_FILE_BYTES = 25 * 1024 * 1024
OCR_PAGE_TIMEOUT_S = 60.0
OCR_TOTAL_BUDGET_S = 120.0
MAX_CANDIDATES = 200

# Anggaran total satu dokumen, termasuk pembacaan teks asli (pdftotext/pypdf),
# render halaman, dan OCR. Tidak ada tahap yang boleh berjalan tanpa batas.
TOTAL_BUDGET_S = 210.0
PDFTOTEXT_TIMEOUT_S = 60.0

# Batas CPU/memori (SEC05). Keluaran alat eksternal dan teks hasil ekstraksi
# dibatasi agar PDF "bom" (isi terkompresi raksasa) tidak menghabiskan memori.
MAX_TEXT_CHARS = 2 * 1024 * 1024
MAX_PAGE_TEXT_CHARS = 100_000
MAX_PDF_TEXT_BYTES = 2 * 1024 * 1024
MAX_RENDER_PIXELS = 12_000_000
MAX_RENDER_FILE_BYTES = 24 * 1024 * 1024
MIN_RENDER_DPI = 72.0
# Margin agar pembulatan piksel library render (pdfium/pdftoppm) tidak
# melewati MAX_RENDER_PIXELS: targetkan 95% dari batas.
RENDER_PIXEL_MARGIN = 0.95
# Batas keras untuk gambar masukan (PNG/JPG). Di atas ini dekode PIL sendiri
# sudah tidak aman, jadi OCR dilewati dengan peringatan jujur.
MAX_IMAGE_PIXELS = MAX_RENDER_PIXELS * 4

# Halaman dengan teks asli lebih pendek dari ini dianggap tidak punya lapisan
# teks yang berguna (mis. hanya "Page 1 of 6") dan akan di-OCR.
MIN_NATIVE_TEXT_CHARS = 20

# Teks total di bawah ini dianggap meragukan; hasil tetap dikembalikan dengan
# peringatan agar tidak dipakai sebagai dasar produksi.
MIN_USEFUL_TEXT_CHARS = 40

OCR_DPI = 300

SUPPORTED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}


class ExtractionError(RuntimeError):
    """Berkas tidak dapat diekstraksi (rusak, kosong, terenkripsi, batas)."""


class UnsupportedFormatError(ExtractionError):
    """Ekstensi berkas tidak didukung."""


# ------------------------------------------------------------------ pola teks

_ITEM_RE = re.compile(
    r"""
    (?:(?P<label>TIPE\s+PINTU|TYPE\s+PINTU|TIPE|TYPE|MODEL|KODE)\s*[:\-]?\s*)?
    (?P<code>[A-Z]{1,4}(?:[.\-]?\d{1,3})?['’]?)
    \s*[\(\[]\s*
    (?P<w>\d{2,4}(?:[.,]\d{1,2})?)\s*[xX×*]\s*(?P<h>\d{3,4}(?:[.,]\d{1,2})?)
    \s*(?P<unit>MM|CM)?\s*[\)\]]?
    """,
    re.VERBOSE | re.IGNORECASE,
)

_QTY_LABEL_RE = re.compile(
    r"\b(?:QTY|Q'TY|QUANTITY|JUMLAH)\b\s*[:.]?\s*"
    r"(?P<n>\d{1,4})\s*"
    r"(?P<unit>SET|SETS|UNIT|UNITS|PCS|PC|BUAH|DAUN|LEAF|LEAVES|BH)\b",
    re.IGNORECASE,
)

_QTY_LABEL_ONLY_RE = re.compile(
    r"\b(?:QTY|Q'TY|QUANTITY|JUMLAH)\b\s*[:.]?\s*(?P<n>\d{1,4})\b"
    r"(?!\s*(?:MM|CM|M|X|×)\b)",
    re.IGNORECASE,
)

_QTY_UNIT_RE = re.compile(
    r"(?<![\d.,])(?P<n>\d{1,4})\s*"
    r"(?P<unit>SET|SETS|UNIT|UNITS|PCS|PC|BUAH|DAUN|LEAF|LEAVES|BH)\b",
    re.IGNORECASE,
)

_THICKNESS_RE = re.compile(
    r"(?:TEBAL|THICKNESS|THK|T)\s*[:=]?\s*(?P<n>\d{1,3}(?:[.,]\d)?)\s*(?P<unit>MM|CM)?\b",
    re.IGNORECASE,
)

# Kode dengan jumlah eksplisit tetapi tanpa ukuran (mis. a door schedule).
_UNDIMENSIONED_RE = re.compile(
    r"\b(?P<code>[A-Z]{1,3}\d{1,3}['’]?)\s*\(\s*(?P<n>\d{1,4})\s*"
    r"(?P<unit>UNIT|SET|PCS|BUAH|DAUN|LEAF)\s*\)",
    re.IGNORECASE,
)

# Sel header `TYPE` yang hanya memuat kode tanpa jumlah, mis. `TYPE ... W3`.
# Kode tetap ditampilkan sebagai item parsial (jumlah/ukuran belum tercetak).
_TYPE_ROW_RE = re.compile(r"^\s*TYPE\b(?P<rest>.*)$", re.IGNORECASE)
_TYPE_CELL_CODE_RE = re.compile(
    r"\b(?P<code>[A-Z]{1,3}\s?\.?\s?\d{1,3}['’]?)(?!\s*['’]?\s*\()",
    re.IGNORECASE,
)

# Baris titleblock/gambar bukan jadwal pintu. Kode seperti A1/B2 pada titleblock
# tidak boleh berubah menjadi item palsu.
_TITLEBLOCK_LINE_RE = re.compile(
    r"\b(?:DRAWING|NO\.|REVISION|REV\.|SCALE|DATE|SHEET|PROJECT|TITLE|"
    r"OWNER|CONSULTANT|ARCHITECT|STRUCTURE|MECHANICAL|ELECTRICAL|PLUMBING|"
    r"QUANTITY SURVEYOR|DRAWN|CHECKED|APPROVED|INITIALS|SIGN|ISSUED|"
    r"CONSTRUCTION|FLOOR|JAKARTA|INDONESIA|TEL|FAX|EMAIL|WWW)\b",
    re.IGNORECASE,
)
# Prefix kode yang lazim pada jadwal pintu. Ini bukan allowlist produksi; ia
# hanya menolak kode sheet/grid (A1, B2) yang tidak pernah menjadi tipe pintu.
_DOOR_CODE_PREFIXES = ("D", "P", "PK", "PT", "PU", "PW", "W", "J", "DP", "SD")

_UNIT_ALIASES = {
    "SET": "SET",
    "SETS": "SET",
    "UNIT": "UNIT",
    "UNITS": "UNIT",
    "PCS": "PCS",
    "PC": "PCS",
    "BUAH": "BUAH",
    "BH": "BUAH",
    "DAUN": "DAUN",
    "LEAF": "DAUN",
    "LEAVES": "DAUN",
}


# ------------------------------------------------------------------ util kecil


def _number(raw, default=None):
    """Parse angka '870', '870,5', '870.5' menjadi int/float."""
    if raw is None:
        return default
    text = str(raw).strip().replace(",", ".")
    try:
        value = float(text)
    except ValueError:
        return default
    if value.is_integer():
        return int(value)
    return round(value, 1)


def _squash(text):
    return re.sub(r"\s+", " ", text or "").strip()


def _code_key(code):
    """Kunci pembanding kode: 'P 01', 'P.01' dan 'p01' sama; 'D9'' tetap beda.

    Apostrof adalah bagian identitas tipe (D9 vs D9'), jadi tidak boleh
    dihapus seperti tanda baca lain.
    """
    text = str(code or "").upper().replace("\u2019", "'").replace("`", "'")
    return re.sub(r"[^A-Z0-9']", "", text)


def _candidate_id(file_name, page, code, width, height):
    payload = "%s|%s|%s|%sx%s" % (file_name, page, code, width, height)
    return "cand-" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:10]


def _cells(line):
    """Pecah baris layout menjadi (kolom_awal, teks) pada celah 2+ spasi."""
    cells = []
    position = 0
    for match in re.finditer(r"\s{2,}", line):
        if match.start() > position:
            text = line[position:match.start()].strip()
            if text:
                cells.append((position, text))
        position = match.end()
    if position < len(line):
        text = line[position:].strip()
        if text:
            cells.append((position, text))
    return cells


_CELL_LABELS = {
    "qty", "q'ty", "quantity", "jumlah", "lokasi", "location",
    "tipe pintu", "type pintu", "tipe", "type", "model", "kode",
}


def _cell_excerpt(line, column):
    """Ambil sel layout yang sejajar dengan kolom kode item.

    Menghindari mencampur dua pintu yang dicetak berdampingan. Bila tidak ada
    sel yang cukup dekat, kembalikan string kosong.
    """
    cells = _cells(line)
    if not cells:
        return ""
    chosen = None
    for index, (start, text) in enumerate(cells):
        if start <= column < start + len(text) + 2:
            chosen = index
            break
    if chosen is None:
        nearest = min(range(len(cells)), key=lambda i: abs(cells[i][0] - column))
        if abs(cells[nearest][0] - column) <= 10:
            chosen = nearest
    if chosen is None:
        return ""

    def is_label(text):
        return text.strip().lower().rstrip(":") in _CELL_LABELS

    first = chosen
    if chosen > 0 and is_label(cells[chosen - 1][1]):
        first = chosen - 1
    last = chosen
    if is_label(cells[chosen][1]) and chosen + 1 < len(cells):
        last = chosen + 1
    return " ".join(cells[i][1] for i in range(first, last + 1))


def _bounded_excerpt(line, start, end):
    """Kutipan yang dibatasi pada satu sel jadwal, bukan seluruh baris.

    Jadwal pintu sering mencetak beberapa tipe dalam satu baris. Kutipan harus
    membuktikan kode yang dimaksud tanpa mencampur tipe tetangga.
    """
    for cell_start, text in _cells(line):
        if cell_start <= start < cell_start + len(text) + 2:
            if len(text) <= 160:
                return _squash(text)
            local_start = max(0, start - cell_start - 20)
            local_end = min(len(text), end - cell_start + 20)
            return _squash(text[local_start:local_end])
    return _squash(line[max(0, start - 30): end + 30])


def _add_warning(warnings, message):
    if message and message not in warnings:
        warnings.append(message)


# ------------------------------------------------------- batas CPU / memori


def _cap_text(text, limit):
    """Potong teks pada `limit` karakter. Mengembalikan (teks, terpotong)."""
    if not text:
        return "", False
    if limit is None or len(text) <= limit:
        return text, False
    return text[:limit], True


def _read_capped_text(path, max_bytes):
    """Baca berkas teks paling banyak `max_bytes`. Mengembalikan (teks, terpotong)."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError:
        return "", False
    truncated = len(raw) > max_bytes
    return raw[:max_bytes].decode("utf-8", "replace"), truncated


def _stderr_detail(path, limit=2048):
    detail, _ = _read_capped_text(path, limit)
    return " ".join(detail.split())[:160]


# ------------------------------------------------------------------ kandidat


def _quantity_for_item(lines, line_index, code_column, relaxed):
    """Cari kuantitas eksplisit di sekitar satu kode pintu.

    Label QTY diutamakan; angka+satuan tanpa label hanya diterima pada baris
    yang sama. Jarak kolom dipakai karena jadwal pintu biasanya dua kolom.
    """
    labelled = []
    labelled_without_unit = []
    unlabelled = []
    window_end = min(len(lines), line_index + 6)
    for offset in range(0, window_end - line_index):
        line = lines[line_index + offset]
        for match in _QTY_LABEL_RE.finditer(line):
            labelled.append((offset, match.start("n"), int(match.group("n")),
                             _UNIT_ALIASES[match.group("unit").upper()]))
        for match in _QTY_LABEL_ONLY_RE.finditer(line):
            labelled_without_unit.append(
                (offset, match.start("n"), int(match.group("n")), None)
            )
        for match in _QTY_UNIT_RE.finditer(line):
            unlabelled.append((offset, match.start("n"), int(match.group("n")),
                               _UNIT_ALIASES[match.group("unit").upper()]))

    def pick(tokens, max_score):
        best = None
        for offset, column, value, unit in tokens:
            score = abs(column - code_column) + 20 * offset
            if best is None or score < best[0]:
                best = (score, offset, column, value, unit)
        if best is None:
            return None
        if best[0] <= max_score or relaxed:
            return best
        return None

    chosen = pick(labelled, 120)
    if chosen is not None:
        return chosen[3], chosen[4]
    chosen = pick(labelled_without_unit, 120)
    if chosen is not None:
        return chosen[3], None
    # Tanpa label QTY: hanya angka+satuan pada baris kode itu sendiri.
    same_line = [token for token in unlabelled if token[0] == 0]
    chosen = pick(same_line, 60)
    if chosen is not None:
        return chosen[3], chosen[4]
    return None, None


def _schedule_candidates(text, page_no, source_file, method, dimensioned_codes):
    """Kandidat parsial dari jadwal ``D1 (2 UNIT)`` tanpa ukuran.

    Ukuran tidak dikarang. Kandidat tetap ditampilkan agar estimator melihat
    hasil pembacaan dan dapat melengkapi ukuran, bukan disembunyikan di balik
    satu peringatan dokumen.
    """
    candidates = []
    seen = set()
    seen_codes = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        matches = list(_UNDIMENSIONED_RE.finditer(line))
        schedule_hit = any(
            _UNIT_ALIASES.get((match.group("unit") or "").upper())
            and any(match.group("code").upper().startswith(prefix)
                    for prefix in _DOOR_CODE_PREFIXES)
            for match in matches
        )
        if _TITLEBLOCK_LINE_RE.search(line) and not schedule_hit:
            # Baris titleblock murni.  Sebagian gambar menumpuk teks titleblock
            # pada baris header jadwal (mis. `DRAWINGS D18 (1 UNIT)  DATE :`),
            # jadi bukti kode + jumlah eksplisit menang atas kata titleblock.
            continue
        for match in matches:
            code = match.group("code").upper()
            if not any(code.startswith(prefix) for prefix in _DOOR_CODE_PREFIXES):
                continue
            if code in dimensioned_codes:
                continue
            quantity = int(match.group("n"))
            unit = _UNIT_ALIASES.get(match.group("unit").upper())
            key = (code, quantity, unit)
            if key in seen:
                continue
            seen.add(key)
            seen_codes.add(code)
            excerpt = _bounded_excerpt(line, match.start(), match.end())
            candidates.append({
                "id": _candidate_id(source_file, page_no, code, None, None),
                "code": code,
                "description": "Pintu %s — ukuran belum terbaca" % code,
                "quantity": quantity,
                "quantity_unit": unit,
                "width_mm": None,
                "height_mm": None,
                "thickness_mm": None,
                "leaf_widths_mm": [],
                "core": None,
                "substrate": None,
                "finishing": None,
                "scope": None,
                "status": "candidate",
                "reading_state": "partial",
                "incomplete_fields": ["width_mm", "height_mm"],
                "source": {"file": source_file, "page": page_no},
                "evidence": {
                    "file": source_file,
                    "page": page_no,
                    "method": method,
                    "excerpt": excerpt[:280],
                    "fields": {"quantity": "explicit", "width_mm": "missing",
                               "height_mm": "missing"},
                },
                "historical": {"unit_price": None, "total_price": None},
                "components": [],
            })
        # Sel `TYPE` tanpa `(n UNIT)` tetap menjadi item parsial: kode terbaca,
        # jumlah dan ukuran belum. Tanpa ini kode seperti `W3` hilang total.
        header = _TYPE_ROW_RE.match(line)
        if header:
            taken = {match.group("code").upper() for match in matches}
            for cell in _TYPE_CELL_CODE_RE.finditer(header.group("rest")):
                code = re.sub(r"\s+", "", cell.group("code")).upper()
                if not any(code.startswith(prefix) for prefix in _DOOR_CODE_PREFIXES):
                    continue
                if code in taken or code in seen_codes or code in dimensioned_codes:
                    continue
                seen_codes.add(code)
                excerpt = _bounded_excerpt(line, cell.start(), cell.end())
                candidates.append({
                    "id": _candidate_id(source_file, page_no, code, None, None),
                    "code": code,
                    "description": "Tipe %s — jumlah dan ukuran belum terbaca" % code,
                    "quantity": None,
                    "quantity_unit": None,
                    "width_mm": None,
                    "height_mm": None,
                    "thickness_mm": None,
                    "leaf_widths_mm": [],
                    "core": None,
                    "substrate": None,
                    "finishing": None,
                    "scope": None,
                    "status": "candidate",
                    "reading_state": "partial",
                    "incomplete_fields": ["quantity", "width_mm", "height_mm"],
                    "source": {"file": source_file, "page": page_no},
                    "evidence": {
                        "file": source_file,
                        "page": page_no,
                        "method": method,
                        "excerpt": excerpt[:280],
                        "fields": {"quantity": "missing", "width_mm": "missing",
                                   "height_mm": "missing"},
                    },
                    "historical": {"unit_price": None, "total_price": None},
                    "components": [],
                })
    return candidates


def _page_candidates(text, page_no, source_file, method):
    candidates = []
    warnings = []
    if not text:
        return candidates, warnings

    lines = text.splitlines()
    items = []
    for index, line in enumerate(lines):
        for match in _ITEM_RE.finditer(line):
            code = (match.group("code") or "").strip().upper()
            if not re.search(r"[A-Z]", code) or not re.search(r"\d", code):
                # Kode tanpa angka hanya boleh bila didahului label.
                if not match.group("label"):
                    continue
            width = _number(match.group("w"))
            height = _number(match.group("h"))
            unit = (match.group("unit") or "").upper()
            if width is None or height is None:
                continue
            if unit == "CM":
                width, height = round(width * 10, 1), round(height * 10, 1)
            elif unit not in ("MM", ""):
                continue
            if not (150 <= width <= 4000 and 300 <= height <= 6000):
                continue
            items.append({
                "line": index,
                "column": match.start("code"),
                "code": code,
                "width": width,
                "height": height,
                "converted_cm": unit == "CM",
                "line_text": line,
            })

    for item in items:
        nearby = [other for other in items
                  if item["line"] <= other["line"] <= item["line"] + 5]
        quantity, quantity_unit = _quantity_for_item(
            lines, item["line"], item["column"], relaxed=len(nearby) == 1
        )

        thickness = None
        thickness_match = _THICKNESS_RE.search(item["line_text"])
        if thickness_match:
            thickness = _number(thickness_match.group("n"))
            if (thickness_match.group("unit") or "").upper() == "CM" and thickness:
                thickness = round(thickness * 10, 1)
            if thickness is not None and not (5 <= thickness <= 300):
                thickness = None

        if item["converted_cm"]:
            _add_warning(
                warnings,
                "Ukuran kode %s ditulis dalam cm dan dikonversi ke mm (%s x %s mm); "
                "verifikasi satuan gambar." % (item["code"], item["width"], item["height"]),
            )

        excerpt_lines = [_cell_excerpt(item["line_text"], item["column"])]
        for extra in lines[item["line"] + 1: item["line"] + 4]:
            if _ITEM_RE.search(extra):
                break
            if extra.strip():
                excerpt_lines.append(_cell_excerpt(extra, item["column"]))
            if len(excerpt_lines) >= 3:
                break
        excerpt_lines = [line for line in excerpt_lines if line]

        summary = "Pintu %s" % item["code"]
        missing = []
        if item["width"] is None:
            missing.append("width_mm")
        if item["height"] is None:
            missing.append("height_mm")
        if quantity is None:
            missing.append("quantity")
        candidates.append({
            "id": _candidate_id(source_file, page_no, item["code"],
                                item["width"], item["height"]),
            "code": item["code"],
            "description": summary,
            "quantity": quantity,
            "quantity_unit": quantity_unit,
            "width_mm": item["width"],
            "height_mm": item["height"],
            "thickness_mm": thickness,
            "leaf_widths_mm": [],
            "core": None,
            "substrate": None,
            "finishing": None,
            "scope": None,
            "status": "candidate",
            "reading_state": "partial" if missing else "complete",
            "incomplete_fields": missing,
            "source": {"file": source_file, "page": page_no},
            "evidence": {
                "file": source_file,
                "page": page_no,
                "method": method,
                "excerpt": _squash(" | ".join(excerpt_lines))[:280],
            },
            "historical": {"unit_price": None, "total_price": None},
            "components": [],
        })

    dimensioned_codes = {candidate["code"] for candidate in candidates}
    partials = _schedule_candidates(
        text, page_no, source_file, method, dimensioned_codes
    )
    if partials:
        codes = []
        for candidate in partials:
            if candidate["code"] not in codes:
                codes.append(candidate["code"])
        _add_warning(
            warnings,
            "Kode dengan jumlah eksplisit tetapi ukuran belum terbaca: %s. "
            "Kandidat parsial tetap dibuat; ukuran harus dilengkapi estimator, "
            "tidak dikarang oleh pembacaan." % ", ".join(codes[:12]),
        )
    candidates.extend(partials)

    return candidates, warnings


# ------------------------------- blok label cetak (mis. a legacy schedule `Door Type`)
#
# Sebagian gambar kerja mencetak tiap tipe pintu sebagai blok label vertikal,
# bukan tabel berkolom:
#
#     Door Type            P 01
#     Door Material        Solid Engineering
#     Width (mm)           920 mm
#     Height (mm)          2360 mm
#     Thickness (mm)       36 mm
#     Number of Units      112,00
#
# Label dan nilainya berada di baris terpisah dan blok dapat terpotong
# pergantian halaman, jadi pembacaan dilakukan atas teks gabungan seluruh
# halaman (bukan per halaman) dan halaman asal dihitung dari offset kecocokan.
# Hanya nilai yang tercetak yang diisi; label kosong tetap `None`.

_BLOCK_TYPE_RE = re.compile(
    r"^[ \t]*Door Type[ \t]{2,}(?P<code>[A-Z]{1,3} ?\d{1,2}(?:-\d{1,2})?[A-Z]?)[ \t]*$",
    re.M,
)
_BLOCK_MM_LABEL = (
    r"^[ \t]*%s[ \t]+(?P<value>\d[\d.,]*(?:[ \t]*\+[ \t]*[\d.,]+)*)[ \t]*(?:mm)?(?=\s|$)"
)
_BLOCK_QTY_RE = re.compile(
    r"^[ \t]*Number of Units[ \t]+(?P<value>\d[\d.,]*)", re.M
)
_BLOCK_MATERIAL_RE = re.compile(
    r"^[ \t]*Door Material[ \t]{2,}(?P<value>[A-Za-z][A-Za-z0-9 /&.,'-]*?)[ \t]*$", re.M
)
_BLOCK_FIRE_RE = re.compile(
    r"^[ \t]*Fire Rating[ \t]{1,}(?P<value>\S[^\n]*?)[ \t]*$", re.M
)
_BLOCK_LOCATION_RE = re.compile(
    r"^[ \t]*Location[ \t]{2,}(?P<value>[A-Za-z0-9][A-Za-z0-9 /&.,'-]*?)[ \t]*$", re.M
)


def _printed_mm(raw, minimum=100, maximum=6000):
    """`900 + 900 mm` -> (1800, [900, 900]); `920 mm` -> (920, [])."""
    if not raw:
        return None, []
    parts = [_number(part.strip()) for part in str(raw).split("+")]
    values = [value for value in parts if value and minimum <= value <= maximum]
    if not values or len(values) != len(parts):
        return None, []
    if len(values) == 1:
        return values[0], []
    total = sum(values)
    if not minimum <= total <= maximum:
        return None, []
    return total, values


def _cell_value(pattern, block):
    """Nilai satu sel label: berhenti pada kolom berikutnya (2+ spasi)."""
    found = pattern.search(block)
    if not found:
        return None
    value = re.split(r"\s{2,}", found.group("value"))[0].strip()
    return value or None


def _block_candidates(page_texts, source_file, methods):
    """Kandidat dari blok label `Door Type ... Number of Units`."""
    candidates = []
    warnings = []
    text = "\f".join(page_texts or [])
    if not text or text.count("Door Type") < 3:
        # Satu-dua sebutan "Door Type" bukan jadwal cetak; jangan mengarang
        # kandidat dari dokumen AF yang hanya menyebut tipe.
        return candidates, warnings

    page_starts = []
    offset = 0
    for index, page_text in enumerate(page_texts or []):
        page_starts.append((offset, index + 1))
        offset += len(page_text or "") + 1

    def page_of(position):
        page_no = 1
        for start, number in page_starts:
            if start <= position:
                page_no = number
            else:
                break
        return page_no

    matches = list(_BLOCK_TYPE_RE.finditer(text))
    for order, match in enumerate(matches):
        end = matches[order + 1].start() if order + 1 < len(matches) else len(text)
        block = text[match.end():end]
        code = re.sub(r"[ \t]+", " ", match.group("code")).strip().upper()

        def mm(label, minimum=100, maximum=6000):
            found = re.search(_BLOCK_MM_LABEL % label, block, re.M)
            return _printed_mm(found.group("value") if found else None, minimum, maximum)

        width, leaves = mm(r"Width \(mm\)")
        height, _ = mm(r"Height \(mm\)")
        thickness, _ = mm(r"Thickness \(mm\)", 5, 300)
        quantity_match = _BLOCK_QTY_RE.search(block)
        quantity = _number(quantity_match.group("value")) if quantity_match else None
        if quantity is not None and not 0 <= quantity <= 100000:
            quantity = None
        material = _cell_value(_BLOCK_MATERIAL_RE, block)
        fire = _cell_value(_BLOCK_FIRE_RE, block)
        location = _cell_value(_BLOCK_LOCATION_RE, block)
        page_no = page_of(match.start())
        method = methods[page_no - 1] if methods and page_no - 1 < len(methods) else "pdf_text"

        if width is None and height is None and quantity is None:
            warnings.append(
                "Blok cetak '%s' (halaman %s) tidak memuat ukuran maupun jumlah; "
                "tidak dijadikan kandidat." % (code, page_no)
            )
            continue

        kind = "Jendela" if code[:1] in ("J", "W") else "Pintu"
        description = "%s %s" % (kind, code)
        if material:
            description += " - %s" % material

        missing = [
            field for field, value in
            (("code", code), ("quantity", quantity),
             ("width_mm", width), ("height_mm", height))
            if value in (None, "")
        ]
        excerpt = " | ".join(
            line.strip() for line in block.splitlines()[:6] if line.strip()
        )
        candidates.append({
            "id": _candidate_id(source_file, page_no, code, width, height),
            "code": code,
            "description": description[:300],
            "quantity": quantity,
            "quantity_unit": "unit" if quantity is not None else None,
            "width_mm": width,
            "height_mm": height,
            "thickness_mm": thickness,
            "leaf_widths_mm": list(leaves),
            "core": None,
            "substrate": None,
            "finishing": None,
            "scope": None,
            "status": "candidate",
            "reading_state": "partial" if missing else "complete",
            "incomplete_fields": missing,
            "source": {"file": source_file, "page": page_no},
            "evidence": {
                "file": source_file,
                "page": page_no,
                "method": method,
                "excerpt": _squash("Door Type %s | %s" % (code, excerpt))[:280],
                "block_label": "Door Type",
                "door_material": material,
                "fire_rating": fire,
                "location": location,
                "width_expression": (
                    " + ".join(str(part) for part in leaves) if leaves else None
                ),
            },
            "historical": {"unit_price": None, "total_price": None},
            "components": [],
        })

    return candidates, warnings


def extract_candidates(page_texts, source_file="", method="pdf_text", methods=None):
    """Ambil kandidat item dari daftar teks per halaman.

    Mengembalikan (candidates, warnings). Dipisahkan dari extract_document agar
    logika parsing dapat diuji tanpa PDF/OCR.
    """
    if methods is None:
        methods = [method] * len(page_texts)
    raw = []
    warnings = []
    for index, text in enumerate(page_texts):
        page_method = methods[index] if index < len(methods) else method
        found, page_warnings = _page_candidates(
            text or "", index + 1, source_file, page_method
        )
        raw.extend(found)
        for warning in page_warnings:
            _add_warning(warnings, warning)

    candidates = []
    seen = {}
    dimensions_by_code = {}
    for candidate in raw:
        dimensions_by_code.setdefault(candidate["code"], set()).add(
            (candidate["width_mm"], candidate["height_mm"])
        )
        key = (candidate["code"], candidate["width_mm"], candidate["height_mm"])
        existing = seen.get(key)
        if existing is None:
            seen[key] = candidate
            candidates.append(candidate)
            continue
        if (candidate["quantity"] is not None
                and existing["quantity"] is not None
                and candidate["quantity"] != existing["quantity"]):
            _add_warning(
                warnings,
                "Kuantitas kode %s berbeda antar halaman (%s di halaman %s vs %s "
                "di halaman %s); kandidat pertama dipakai, verifikasi manual."
                % (candidate["code"], existing["quantity"],
                   existing["source"]["page"], candidate["quantity"],
                   candidate["source"]["page"]),
            )

    for code, dimensions in dimensions_by_code.items():
        if len(dimensions) > 1:
            rendered = ", ".join("%sx%s" % pair for pair in sorted(dimensions))
            _add_warning(
                warnings,
                "Kode %s muncul dengan ukuran berbeda (%s); konflik harus "
                "diselesaikan estimator." % (code, rendered),
            )

    # Blok label cetak (`Door Type ... Number of Units`) dibaca dari teks
    # gabungan karena blok dapat terpotong pergantian halaman.
    block_candidates, block_warnings = _block_candidates(
        page_texts, source_file, methods or [method] * len(page_texts)
    )
    for warning in block_warnings:
        _add_warning(warnings, warning)
    if block_candidates:
        by_code = {_code_key(c.get("code")): c for c in candidates if c.get("code")}
        for candidate in block_candidates:
            key = _code_key(candidate["code"])
            existing = by_code.get(key)
            if existing is None:
                candidates.append(candidate)
                by_code[key] = candidate
                continue
            empty = (None, "", [])
            if existing.get("width_mm") in empty and existing.get("height_mm") in empty:
                # Kandidat parsial dari tabel diisi dari blok label cetak;
                # identitas dan bukti text-layer kandidat tetap dipakai.
                for field in ("width_mm", "height_mm", "thickness_mm", "quantity",
                              "quantity_unit", "leaf_widths_mm"):
                    if existing.get(field) in empty and candidate.get(field) not in empty:
                        existing[field] = candidate[field]
                missing = [f for f in ("code", "quantity", "width_mm", "height_mm")
                           if existing.get(f) in (None, "")]
                existing["reading_state"] = "partial" if missing else "complete"
                existing["incomplete_fields"] = missing
                existing["evidence"] = {
                    **(existing.get("evidence") or {}),
                    "block_label": "Door Type",
                    "block_page": candidate["source"]["page"],
                }
                continue
            for field in ("width_mm", "height_mm"):
                if (existing.get(field) is not None and candidate.get(field) is not None
                        and existing[field] != candidate[field]):
                    _add_warning(
                        warnings,
                        "Ukuran kode %s berbeda antara tabel (%s) dan blok label "
                        "halaman %s (%s); konflik harus diselesaikan estimator."
                        % (existing["code"], existing.get(field),
                           candidate["source"]["page"], candidate[field]),
                    )

    if len(candidates) > MAX_CANDIDATES:
        _add_warning(
            warnings,
            "Kandidat dipotong pada %s item pertama (ditemukan %s); "
            "periksa dokumen secara manual." % (MAX_CANDIDATES, len(candidates)),
        )
        candidates = candidates[:MAX_CANDIDATES]

    # Kode tanpa ukuran kini menjadi kandidat parsial (lihat _schedule_candidates)
    # agar hasil pembacaan tidak hilang. Peringatan sudah dibuat per halaman.

    return candidates, warnings


# ------------------------------------------------------------------ PDF/OCR


def _require_pypdf():
    try:
        import pypdf  # noqa: F401
    except ImportError as exc:  # pragma: no cover - environment normal ada
        raise ExtractionError(
            "pypdf tidak tersedia; ekstraksi PDF tidak dapat dijalankan."
        ) from exc
    return pypdf


def _open_pdf(path):
    pypdf = _require_pypdf()
    try:
        reader = pypdf.PdfReader(str(path))
    except Exception as exc:
        raise ExtractionError("PDF tidak dapat dibaca: %s" % exc) from exc
    if getattr(reader, "is_encrypted", False):
        try:
            opened = reader.decrypt("")
        except Exception as exc:
            raise ExtractionError(
                "PDF terenkripsi; ekstraksi memerlukan kata sandi."
            ) from exc
        if not opened:
            raise ExtractionError("PDF terenkripsi; ekstraksi memerlukan kata sandi.")
    try:
        page_count = len(reader.pages)
    except Exception as exc:
        raise ExtractionError("PDF tidak dapat dibaca: %s" % exc) from exc
    if page_count < 1:
        raise ExtractionError("PDF tidak memiliki halaman.")
    return reader, page_count


def _pdftotext_pages(path, page_count, workdir, timeout_s=None):
    """Teks asli per halaman lewat pdftotext; None bila tidak tersedia/gagal.

    Keluaran ditulis ke berkas di `workdir` (bukan pipe stdout) lalu dibaca
    maksimal MAX_PDF_TEXT_BYTES. Berkas dipantau saat proses berjalan dan
    proses dihentikan bila melebihi 2x batas, sehingga PDF dengan isi
    terkompresi raksasa tidak menghabiskan memori maupun disk.
    """
    exe = shutil.which("pdftotext")
    if not exe:
        return None, None
    out_path = os.path.join(workdir, "native.txt")
    err_path = os.path.join(workdir, "native.err")
    command = [
        exe, "-layout", "-enc", "UTF-8",
        "-f", "1", "-l", str(page_count), str(path), out_path,
    ]
    timeout = PDFTOTEXT_TIMEOUT_S if timeout_s is None else max(0.5, timeout_s)
    hard_cap = MAX_PDF_TEXT_BYTES * 2
    started = time.monotonic()
    killed_for_size = False
    timed_out = False
    try:
        with open(err_path, "wb") as err_handle:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err_handle,
            )
            try:
                while True:
                    try:
                        process.wait(timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if (os.path.exists(out_path)
                            and os.path.getsize(out_path) > hard_cap):
                        killed_for_size = True
                        process.kill()
                        break
                    if time.monotonic() - started >= timeout:
                        timed_out = True
                        process.kill()
                        break
                process.wait()
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
    except OSError:
        return None, "pdftotext gagal dijalankan; memakai pypdf."

    if timed_out:
        return None, "pdftotext melebihi batas waktu; memakai pypdf."
    if process.returncode != 0 and not killed_for_size:
        detail = _stderr_detail(err_path)
        return None, "pdftotext gagal (%s); memakai pypdf." % (
            detail or "kode %s" % process.returncode
        )

    text, truncated = _read_capped_text(out_path, MAX_PDF_TEXT_BYTES)
    warning = None
    if truncated or killed_for_size:
        warning = (
            "Teks asli PDF melebihi batas %s byte dan dipotong; periksa "
            "dokumen secara manual." % MAX_PDF_TEXT_BYTES
        )
    pages = text.split("\f")
    if len(pages) > page_count:
        pages = pages[:page_count]
    while len(pages) < page_count:
        pages.append("")

    capped = []
    page_truncated = False
    for page_text in pages:
        page_text, cut = _cap_text(page_text, MAX_PAGE_TEXT_CHARS)
        page_truncated = page_truncated or cut
        capped.append(page_text)
    if page_truncated and not warning:
        warning = (
            "Teks satu halaman melebihi %s karakter dan dipotong; periksa "
            "halaman tersebut manual." % MAX_PAGE_TEXT_CHARS
        )
    return capped, warning


def _pypdf_pages(reader, max_pages=None, deadline=None):
    """Teks per halaman lewat pypdf, hanya untuk halaman yang diminta.

    `reader.pages` memuat objek halaman secara malas; halaman diambil satu per
    satu sampai `max_pages` (bukan seluruh dokumen). Tiap halaman dipotong pada
    MAX_PAGE_TEXT_CHARS dan total teks dihentikan pada MAX_TEXT_CHARS, sehingga
    isi yang mengembang besar tidak menghabiskan memori/CPU.

    Mengembalikan (pages, warnings).
    """
    try:
        total = len(reader.pages)
    except Exception:
        return [], ["Jumlah halaman PDF tidak dapat dibaca; teks asli dilewati."]

    limit = total if max_pages is None else min(total, max_pages)
    pages = []
    warnings = []
    used = 0
    for index in range(limit):
        if deadline is not None and time.monotonic() > deadline:
            _add_warning(
                warnings,
                "Batas waktu total tercapai saat membaca teks asli halaman %s; "
                "halaman berikutnya tidak diproses." % (index + 1),
            )
            break
        try:
            page = reader.pages[index]
        except Exception:
            pages.append("")
            continue
        layout = ""
        try:
            layout = page.extract_text(extraction_mode="layout") or ""
        except TypeError:  # pypdf sangat lama
            layout = ""
        except Exception:
            layout = ""
        if not layout.strip():
            # Mode layout kadang kosong untuk PDF hasil desain; teks biasa
            # masih berguna sebagai cadangan.
            try:
                layout = page.extract_text() or ""
            except Exception:
                layout = ""

        text, cut = _cap_text(layout, MAX_PAGE_TEXT_CHARS)
        if cut:
            _add_warning(
                warnings,
                "Teks halaman %s dipotong pada %s karakter agar ekstraksi "
                "tetap terbatas." % (index + 1, MAX_PAGE_TEXT_CHARS),
            )
        if used + len(text) > MAX_TEXT_CHARS:
            text = text[: max(0, MAX_TEXT_CHARS - used)]
            _add_warning(
                warnings,
                "Teks asli PDF dipotong pada %s karakter; sisa halaman tidak "
                "dibaca." % MAX_TEXT_CHARS,
            )
            pages.append(text)
            break
        pages.append(text)
        used += len(text)
    return pages, warnings


def _render_plan(page_size):
    """Hitung dpi & ukuran piksel render. Mengembalikan (plan, alasan_lewati).

    `plan` = (dpi, width_px, height_px). Bila halaman terlalu besar sehingga
    dpi harus turun di bawah MIN_RENDER_DPI (teks tidak akan terbaca), rencana
    ditolak dengan alasan yang jujur alih-alih merender gambar raksasa.
    """
    if not page_size:
        return None, None
    try:
        width_pt = float(page_size[0])
        height_pt = float(page_size[1])
    except (TypeError, ValueError, IndexError):
        return None, None
    if width_pt <= 0 or height_pt <= 0:
        return None, "ukuran halaman tidak valid"
    area_in2 = (width_pt / 72.0) * (height_pt / 72.0)
    if area_in2 <= 0:
        return None, "ukuran halaman tidak valid"
    pixel_budget = MAX_RENDER_PIXELS * RENDER_PIXEL_MARGIN
    dpi = min(float(OCR_DPI), math.sqrt(pixel_budget / area_in2))
    if dpi < MIN_RENDER_DPI:
        return None, (
            "halaman terlalu besar (%.0f x %.0f pt) sehingga hanya muat "
            "di bawah %s dpi pada batas %s piksel"
            % (width_pt, height_pt, int(MIN_RENDER_DPI), MAX_RENDER_PIXELS)
        )
    width_px = max(1, int(round(width_pt / 72.0 * dpi)))
    height_px = max(1, int(round(height_pt / 72.0 * dpi)))
    while width_px * height_px > pixel_budget:
        width_px = max(1, int(width_px * 0.98))
        height_px = max(1, int(height_px * 0.98))
    return (dpi, width_px, height_px), None


def _page_size(reader, page_no):
    """Ukuran halaman (pt) untuk perencanaan piksel; None bila tidak terbaca."""
    try:
        box = reader.pages[page_no - 1].mediabox
        return (float(box.width), float(box.height))
    except Exception:
        return None


def _pdfium_page_size(path, page_no):
    try:
        import pypdfium2 as pdfium

        with PDFIUM_LOCK:
            document = pdfium.PdfDocument(str(path))
            try:
                page = document[page_no - 1]
                try:
                    return page.get_size()
                finally:
                    page.close()
            finally:
                document.close()
    except Exception:
        return None


def _render_pdf_page(path, page_no, workdir, timeout_s, page_size=None):
    """Render satu halaman PDF ke PNG. Mengembalikan (path|None, peringatan).

    Ukuran piksel dibatasi MAX_RENDER_PIXELS: dpi diturunkan otomatis untuk
    halaman besar, dan halaman yang tetap tidak aman dilewati dengan
    peringatan jujur (bukan dirender raksasa atau di-OCR dari gambar buram).
    """
    base = os.path.join(workdir, "page-%03d" % page_no)
    png = base + ".png"

    plan, skip_reason = _render_plan(page_size)
    if plan is None and skip_reason is None:
        # Ukuran tidak diketahui (mis. mediabox rusak): ukur dulu tanpa render.
        plan, skip_reason = _render_plan(_pdfium_page_size(path, page_no))
    if plan is None:
        reason = skip_reason or "ukuran halaman tidak dapat dibaca"
        return None, (
            "Halaman %s tidak dirender: %s. Periksa halaman tersebut manual."
            % (page_no, reason)
        )
    dpi, width_px, height_px = plan

    exe = shutil.which("pdftoppm")
    if exe:
        command = [
            exe, "-f", str(page_no), "-l", str(page_no),
            "-scale-to-x", str(width_px), "-scale-to-y", str(height_px),
            "-png", "-singlefile", str(path), base,
        ]
        try:
            subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout_s,
                check=True,
            )
            if os.path.exists(png) and os.path.getsize(png) > 0:
                if os.path.getsize(png) > MAX_RENDER_FILE_BYTES:
                    os.remove(png)
                    return None, (
                        "Hasil render halaman %s melebihi %s byte; halaman "
                        "dilewati. Periksa manual."
                        % (page_no, MAX_RENDER_FILE_BYTES)
                    )
                return png, None
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError):
            pass

    # Cadangan: pypdfium2 (in-process, jadi batas piksel wajib dipatuhi dulu).
    try:
        import pypdfium2 as pdfium

        with PDFIUM_LOCK:
            document = pdfium.PdfDocument(str(path))
            try:
                page = document[page_no - 1]
                try:
                    bitmap = page.render(scale=dpi / 72.0)
                    try:
                        if bitmap.width * bitmap.height > MAX_RENDER_PIXELS:
                            return None, (
                                "Render cadangan halaman %s akan melebihi %s piksel; "
                                "halaman dilewati. Periksa manual."
                                % (page_no, MAX_RENDER_PIXELS)
                            )
                        image = bitmap.to_pil()
                    finally:
                        bitmap.close()
                finally:
                    page.close()
                image.save(png)
            finally:
                document.close()
        if not os.path.exists(png) or os.path.getsize(png) == 0:
            return None, "Halaman %s gagal dirender untuk OCR." % page_no
        if os.path.getsize(png) > MAX_RENDER_FILE_BYTES:
            os.remove(png)
            return None, (
                "Hasil render halaman %s melebihi %s byte; halaman "
                "dilewati. Periksa manual." % (page_no, MAX_RENDER_FILE_BYTES)
            )
        return png, None
    except Exception:
        return None, "Halaman %s gagal dirender untuk OCR." % page_no


def _run_tesseract(image_path, timeout_s, workdir=None):
    """OCR satu gambar. Mengembalikan (text, error_message).

    Keluaran OCR ditulis ke berkas lalu dibaca maksimal MAX_PAGE_TEXT_CHARS
    karakter; bila terpotong, teks sebagian tetap dikembalikan bersama pesan
    yang menyebut pemotongan (bukan dibuang diam-diam).
    """
    exe = shutil.which("tesseract")
    if not exe:
        return None, "tesseract tidak ditemukan; OCR tidak tersedia."
    parent = workdir or tempfile.gettempdir()
    out_dir = tempfile.mkdtemp(prefix="daiken-ocr-", dir=parent)
    try:
        out_base = os.path.join(out_dir, "ocr")
        err_path = os.path.join(out_dir, "ocr.err")
        command = [
            exe, str(image_path), out_base, "-l", "eng", "--psm", "3",
            "-c", "preserve_interword_spaces=1",
        ]
        try:
            with open(err_path, "wb") as err_handle:
                completed = subprocess.run(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=err_handle,
                    timeout=timeout_s,
                    check=False,
                )
        except subprocess.TimeoutExpired:
            return None, "OCR halaman melebihi batas waktu."
        except OSError as exc:
            return None, "OCR gagal dijalankan: %s" % exc
        if completed.returncode != 0:
            detail = _stderr_detail(err_path)
            return None, "OCR gagal (kode %s): %s" % (
                completed.returncode, detail or "tanpa pesan"
            )
        text, byte_truncated = _read_capped_text(
            out_base + ".txt", MAX_PAGE_TEXT_CHARS * 4
        )
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        text, char_truncated = _cap_text(text, MAX_PAGE_TEXT_CHARS)
        if byte_truncated or char_truncated:
            return text, (
                "Teks OCR halaman dipotong pada %s karakter agar hasil tetap "
                "terbatas; periksa halaman manual." % MAX_PAGE_TEXT_CHARS
            )
        return text, None
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def _ocr_pdf_page(path, page_no, workdir, timeout_s, page_size=None):
    image, render_warning = _render_pdf_page(
        path, page_no, workdir, timeout_s, page_size=page_size
    )
    if image is None:
        return None, render_warning or "Halaman %s gagal dirender untuk OCR." % page_no
    return _run_tesseract(image, timeout_s, workdir=workdir)


def _prepare_image_for_ocr(path, workdir):
    """Batasi piksel gambar masukan sebelum OCR.

    Mengembalikan (path_untuk_ocr|None, peringatan). Gambar di atas
    MAX_RENDER_PIXELS diperkecil ke berkas sementara; gambar di atas
    MAX_IMAGE_PIXELS (atau yang sudah ditolak PIL sebagai decompression bomb)
    dilewati dengan peringatan jujur. Tidak mengubah setelan global PIL.
    """
    try:
        import warnings

        from PIL import Image
    except Exception:
        return path, None

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(path) as image:
                width, height = image.size
    except Image.DecompressionBombError:
        return None, (
            "Gambar melebihi batas aman dekode (%s piksel); OCR dilewati. "
            "Perkecil gambar lalu ulangi." % MAX_IMAGE_PIXELS
        )
    except Exception:
        # Biarkan tesseract yang melaporkan gambar rusak/tidak dikenal.
        return path, None

    pixels = int(width) * int(height)
    if pixels <= MAX_RENDER_PIXELS:
        return path, None
    if pixels > MAX_IMAGE_PIXELS:
        return None, (
            "Gambar %sx%s piksel (%s piksel) melebihi batas aman %s piksel; "
            "OCR dilewati. Perkecil gambar lalu ulangi."
            % (width, height, pixels, MAX_IMAGE_PIXELS)
        )
    scale = math.sqrt(MAX_RENDER_PIXELS * RENDER_PIXEL_MARGIN / pixels)
    target = (max(1, int(width * scale)), max(1, int(height * scale)))
    out_path = os.path.join(workdir, "input-scaled.png")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(path) as image:
                image.thumbnail(target, Image.LANCZOS)
                image.convert("RGB").save(out_path)
    except Exception:
        return None, (
            "Gambar %sx%s piksel gagal diperkecil untuk OCR; halaman "
            "dilewati. Perkecil gambar lalu ulangi." % (width, height)
        )
    return out_path, (
        "Gambar diperkecil dari %sx%s ke %sx%s piksel agar OCR tetap dalam "
        "batas memori; detail halus bisa hilang, verifikasi manual."
        % (width, height, target[0], target[1])
    )


def _ocr_available():
    return shutil.which("tesseract") is not None


# ------------------------------------------------------------------ publik


def extract_document(path, *, max_pages=None, ocr_budget_s=None,
                     ocr_timeout_s=None, total_budget_s=None):
    """Ekstrak teks + kandidat item dari PDF/gambar lokal (lihat docstring modul)."""
    max_pages = MAX_PAGES if max_pages is None else max_pages
    budget = OCR_TOTAL_BUDGET_S if ocr_budget_s is None else ocr_budget_s
    page_timeout = OCR_PAGE_TIMEOUT_S if ocr_timeout_s is None else ocr_timeout_s
    total_budget = TOTAL_BUDGET_S if total_budget_s is None else total_budget_s

    # Satu tenggat untuk seluruh dokumen: teks asli, render, dan OCR. Semua
    # sub-proses memakai sisa waktu ini, jadi tidak ada tahap tanpa batas.
    started = time.monotonic()
    deadline = started + max(0.0, float(total_budget))
    ocr_deadline = started + max(0.0, float(budget))

    source = os.path.abspath(os.fspath(path))
    if not os.path.exists(source):
        raise FileNotFoundError("Berkas tidak ditemukan: %s" % source)
    if os.path.isdir(source):
        raise ExtractionError("Berkas tidak valid: %s adalah folder." % source)

    extension = os.path.splitext(source)[1].lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise UnsupportedFormatError(
            "Format %s tidak didukung. Gunakan PDF, PNG, atau JPG/JPEG."
            % (extension or "(tanpa ekstensi)")
        )

    file_size = os.path.getsize(source)
    if file_size == 0:
        raise ExtractionError("Berkas kosong: %s" % os.path.basename(source))
    if file_size > MAX_FILE_BYTES:
        raise ExtractionError(
            "Ukuran berkas %s byte melebihi batas %s byte; unggah berkas yang lebih kecil."
            % (file_size, MAX_FILE_BYTES)
        )

    file_name = os.path.basename(source)
    warnings = []
    page_details = []
    page_texts = []

    workdir = tempfile.mkdtemp(prefix="daiken-extract-")
    try:
        if extension == ".pdf":
            reader, total_pages = _open_pdf(source)
            processed = min(total_pages, max_pages)
            if total_pages > max_pages:
                _add_warning(
                    warnings,
                    "Dokumen memiliki %s halaman; hanya %s halaman pertama yang "
                    "diproses." % (total_pages, max_pages),
                )

            native_remaining = deadline - time.monotonic()
            if native_remaining < 1.0:
                _add_warning(
                    warnings,
                    "Batas waktu total (%ss) tercapai sebelum teks asli dibaca; "
                    "hasil kosong. Periksa dokumen secara manual." % total_budget,
                )
                native_pages = []
            else:
                native_pages, fallback_warning = _pdftotext_pages(
                    source, processed, workdir, timeout_s=native_remaining
                )
                if native_pages is None:
                    if fallback_warning:
                        _add_warning(warnings, fallback_warning)
                    native_pages, pypdf_warnings = _pypdf_pages(
                        reader, processed, deadline=deadline
                    )
                    for warning in pypdf_warnings:
                        _add_warning(warnings, warning)
                elif fallback_warning:
                    _add_warning(warnings, fallback_warning)

            ocr_used = False
            for index in range(processed):
                page_no = index + 1
                native_text = native_pages[index] if index < len(native_pages) else ""
                curated = (native_text or "").strip()
                if len(re.findall(r"[0-9A-Za-z]", curated)) >= MIN_NATIVE_TEXT_CHARS:
                    page_texts.append(native_text)
                    page_details.append({
                        "page": page_no, "method": "pdf_text", "chars": len(curated),
                    })
                    continue

                remaining_total = deadline - time.monotonic()
                remaining_ocr = ocr_deadline - time.monotonic()
                remaining = min(remaining_total, remaining_ocr)
                if remaining < 1.5:
                    if remaining_total <= remaining_ocr:
                        _add_warning(
                            warnings,
                            "Batas waktu total (%ss) tercapai sebelum halaman %s "
                            "diproses; hasil tidak lengkap. Periksa halaman "
                            "tersebut manual." % (total_budget, page_no),
                        )
                    else:
                        _add_warning(
                            warnings,
                            "Batas waktu OCR (%ss) tercapai sebelum halaman %s "
                            "diproses; hasil tidak lengkap. Periksa halaman "
                            "tersebut manual." % (budget, page_no),
                        )
                    page_texts.append(native_text)
                    page_details.append({
                        "page": page_no, "method": "timeout", "chars": len(curated),
                    })
                    continue

                if not _ocr_available():
                    _add_warning(
                        warnings,
                        "tesseract tidak ditemukan; halaman %s tidak di-OCR." % page_no,
                    )
                    page_texts.append(native_text)
                    page_details.append({
                        "page": page_no, "method": "pdf_text" if curated else "none",
                        "chars": len(curated),
                    })
                    continue

                ocr_used = True
                timeout = max(1.0, min(page_timeout, remaining))
                ocr_text, error = _ocr_pdf_page(
                    source, page_no, workdir, timeout,
                    page_size=_page_size(reader, page_no),
                )
                if error:
                    _add_warning(warnings, error)
                ocr_text = ocr_text or ""
                if ocr_text:
                    page_texts.append(ocr_text)
                    page_details.append({
                        "page": page_no, "method": "ocr", "chars": len(ocr_text),
                    })
                else:
                    _add_warning(
                        warnings,
                        "OCR halaman %s tidak menemukan teks yang dapat dibaca "
                        "(kemungkinan tulisan tangan, foto buram, atau halaman "
                        "kosong); verifikasi manual." % page_no,
                    )
                    page_texts.append(native_text)
                    page_details.append({
                        "page": page_no, "method": "ocr", "chars": len(curated),
                    })
        else:
            total_pages = 1
            if not _ocr_available():
                raise ExtractionError(
                    "tesseract tidak ditemukan; OCR gambar tidak tersedia."
                )
            ocr_used = True
            ocr_source, image_warning = _prepare_image_for_ocr(source, workdir)
            if image_warning:
                _add_warning(warnings, image_warning)
            remaining_total = deadline - time.monotonic()
            effective_budget = min(max(0.0, float(budget)), max(0.0, remaining_total))
            if ocr_source is None:
                ocr_text, error = "", None
            elif effective_budget <= 0:
                if remaining_total <= 0 and budget > 0:
                    _add_warning(
                        warnings,
                        "Batas waktu total (%ss) tercapai; gambar tidak di-OCR. "
                        "Periksa gambar secara manual." % total_budget,
                    )
                else:
                    _add_warning(
                        warnings,
                        "Batas waktu OCR %s detik; gambar tidak di-OCR. "
                        "Periksa gambar secara manual." % budget,
                    )
                ocr_text, error = "", None
            else:
                ocr_text, error = _run_tesseract(ocr_source, max(1.0, effective_budget))
            if error and not ocr_text:
                raise ExtractionError("Gambar tidak dapat di-OCR: %s" % error)
            if error:
                _add_warning(warnings, error)
            ocr_text = ocr_text or ""
            if not ocr_text and ocr_source is not None:
                _add_warning(
                    warnings,
                    "OCR gambar tidak menemukan teks yang dapat dibaca "
                    "(kemungkinan tulisan tangan, foto buram, atau gambar tanpa "
                    "teks); verifikasi manual.",
                )
            page_texts.append(ocr_text)
            page_details.append({"page": 1, "method": "ocr", "chars": len(ocr_text)})

        text = "\f".join(page_texts)
        text, text_capped = _cap_text(text, MAX_TEXT_CHARS)
        if text_capped:
            _add_warning(
                warnings,
                "Teks hasil ekstraksi dipotong pada %s karakter agar pemrosesan "
                "tetap terbatas; periksa sisa halaman manual." % MAX_TEXT_CHARS,
            )
        usable = len(re.findall(r"[0-9A-Za-z]", text))

        if extension == ".pdf":
            native_count = sum(1 for detail in page_details if detail["method"] == "pdf_text")
            if native_count == len(page_details):
                method = "pdf_text"
            elif native_count > 0:
                method = "pdf_text+ocr"
            else:
                method = "ocr"
        else:
            method = "ocr"

        if ocr_used:
            _add_warning(
                warnings,
                "OCR lokal (Tesseract) hanya membaca teks yang tercetak; hasilnya "
                "bukan pemahaman gambar/multimodal. Garis ukur, simbol, dan maksud "
                "gambar tidak ditafsirkan.",
            )
        if usable < MIN_USEFUL_TEXT_CHARS:
            _add_warning(
                warnings,
                "Teks yang terbaca sangat sedikit (%s karakter). Dokumen mungkin "
                "hasil pindai atau tulisan tangan; periksa manual." % usable,
            )

        methods = [detail["method"] for detail in page_details]
        candidates, candidate_warnings = extract_candidates(
            page_texts, source_file=file_name, methods=methods
        )
        for warning in candidate_warnings:
            _add_warning(warnings, warning)

        # Lebar/tinggi yang dicetak sebagai teks vektor di dalam panel tidak
        # pernah muncul di teks judul.  Bila sebagian besar kandidat masih
        # tanpa ukuran, panel dibaca dari PDF asli (600 dpi per panel) dan
        # hanya angka yang benar-benar tercetak yang mengisi kolom kosong.
        schedule_report = None
        if extension == ".pdf" and candidates:
            missing_width = sum(1 for c in candidates if c.get("width_mm") is None)
            if missing_width >= max(1, len(candidates) // 2):
                try:
                    import dimension_evidence
                    candidates, schedule_report = (
                        dimension_evidence.attach_vector_schedule_dimensions(
                            candidates, source, deadline=deadline
                        )
                    )
                    for warning in schedule_report["warnings"]:
                        _add_warning(warnings, warning)
                except Exception as exc:  # pragma: no cover - lingkungan tanpa OCR
                    _add_warning(
                        warnings,
                        "Panel ukuran pada gambar tidak dapat dibaca (%s); "
                        "lebar/tinggi harus diisi manual." % exc,
                    )

        if not candidates and usable >= MIN_USEFUL_TEXT_CHARS:
            _add_warning(
                warnings,
                "Tidak ditemukan kode pintu dengan pasangan ukuran eksplisit; "
                "item harus diisi/diverifikasi manual.",
            )

        return {
            "text": text,
            "pages": total_pages,
            "method": method,
            "candidates": candidates,
            "warnings": warnings,
            "page_details": page_details,
            "schedule_panels": schedule_report,
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
