# Vera — Daiken Quotation Workspace

Local-first workspace for reviewing door-project documents, checking extracted
data, costing approved components, and drafting quotation Excel files.
Unknown values stay empty (not zero) until a reviewer confirms them.

> This public repository is **code-only**. It ships with an empty seed
> (`data/seed.json`: no projects). Historical quotations, client documents,
> pricelists, uploaded drawings, databases, exports, diagnostic artifacts,
> and project-specific assets from the original working copy are **not**
> included. See “What is not in this repo” below.

## Run (local, loopback only)

Requires Python 3.11+ and a C compiler toolchain for some wheels.

```bash
git clone https://github.com/R3tarb0y/Vera.git
cd Vera
python3 -m venv .venv
. .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python server.py run --host 127.0.0.1 --port 8765
```

Open http://127.0.0.1:8765 . The server binds loopback only by design;
do not expose it directly to the internet.

On first start the SQLite database (`data/workspace.db`, created locally and
git-ignored) is seeded once from `data/seed.json`. With the shipped blank
seed there are no projects — create one from the UI, or point
`--seed` / `DAIKEN_SEED_PATH` at your own seed file. Use
`DAIKEN_DB_PATH`, `DAIKEN_UPLOADS_DIR`, and `DAIKEN_STATIC_DIR` to relocate
runtime state. `python server.py run --reseed` rebuilds the database.

Authentication has no default account and no shared password. The first
Master Admin is created interactively on loopback (CLI / one-time setup
endpoint); only salted hashes are stored. See `auth.py`.

Optional local OCR uses Tesseract if installed (`extraction.py` /
`drawing.py` shell out to it when present). Without it, PDF text extraction
still works; image-only drawings will yield fewer candidates. No external
OCR service is called.

## Workflow (summary)

1. Create a project; upload PDF/image source documents.
2. Run extraction; review candidates in **Review Pembacaan**. Partial
   candidates keep unread fields empty with quoted evidence.
3. Resolve conflicts, catalog proposals, and price components. Empty means
   “not yet calculable”, never zero.
4. Accept the reading review (separate from commercial approval), then
   export a draft Excel quotation. Source/rule/component changes revoke
   acceptance and close export again.

Pricelist handling (`pricelist.py`): import is user-supplied at runtime
(PDF imported in the UI rules page, stored in your local SQLite). No
pricelist PDF or pricing data ships in this repo, and hardcoded commercial
rates mentioned in the original working copy have been removed from
user-facing messages in this sanitized copy. Runtime parsing of a
user-provided pricelist is unchanged.

## Repository layout

- `server.py` — stdlib HTTP API + SQLite workspace (entry point)
- `auth.py`, `references.py`, `mom_requirements.py` — auth, shared
  reference data, MOM requirements
- `af_scope.py`, `extraction.py`, `drawing.py`, `drawing_schedule.py`,
  `dimension_evidence.py`, `pdf_guard.py` — document/AF/drawing extraction
- `pricing.py`, `pricelist.py`, `diagnostics.py`, `qt_export_template.py` —
  costing, pricelist import, diagnostics, QT Excel export
- `static/` — browser UI (`index.html`, `app.js`, `master-admin.js`,
  `style.css`, favicons, Vera marks)
- `data/seed.json` — blank public seed; `data/uploads/` is runtime-only

## What is not in this repo

Excluded from the original working copy (and git-ignored if recreated):

- `data/*.db`, `data/backups/`, `data/drawing_crops/`, `data/trials/`,
  uploaded PDFs/images, and the original `data/seed.json` / `build_seed.py`
  inputs (client/project/pricing data)
- `exports/` (generated quotations), `docs/` diagnostic reports and
  evidence images, `scripts/` project-trial/e2e scripts tied to real
  projects, and `tests/` + `tests/fixtures/` (fixtures embed real client
  PDFs/images and a pricelist extract; some tests embed test passwords)
- Project/client assets: company letterhead artwork used in QT export
  (`static/assets/qt-daiken-dharma-indonesia.jpg`) and the project-scoped
  door-image manifest/images (`static/assets/qt-door-images/`, which
  referenced a real project). QT export still works without them; supplied
  door pictures simply will not be embedded.
- Logs (`stdout.txt`, `test_*.log`), `__pycache__/`, and private absolute
  paths. Client/project names in code comments/messages were replaced with
  generic wording in this sanitized copy (`af_scope.py`, `diagnostics.py`,
  `extraction.py`, `pricelist.py`, `qt_export_template.py`,
  `references.py`).

Consequences, honestly:

- A clean checkout starts empty. You must supply your own projects,
  documents, rules, and (if you use it) pricelist PDF.
- The original test suite is **not** shipped, because its fixtures are
  real project documents. Clean-checkout verification for this repo is:
  `pip install -r requirements.txt`, compile all modules, and a loopback
  smoke start against a temp workspace (see commit history / PR notes).
- Features that depended on excluded assets degrade gracefully: no QT
  letterhead image, no embedded door-design pictures. Core review,
  costing (with your own approved components), and Excel draft export do
  not require them.

## Dependencies

Pinned in `requirements.txt` (audited runtime snapshot from the working
copy). Includes `openpyxl`, `pypdf`, `pdfplumber`, `pdfminer.six`,
`pypdfium2`, `Pillow`, `python-docx`, `python-pptx`, `reportlab`,
`lxml`, `cryptography`, and supporting packages. Re-audit after upgrades.

## License / status

Initial sanitized code-only commit. No license file is included yet;
the original working copy is a local quotation workspace, its outputs are
drafts rather than approved commercial quotations, and business
confirmation is still required for pricelist acceptance and specification
mapping. Do not treat historical figures (not shipped here) as current
prices.
