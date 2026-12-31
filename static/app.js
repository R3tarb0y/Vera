'use strict';

/* Daiken quotation workspace — vanilla JS, no build step. */

/* Five working steps. "ringkasan" and "aturan" stay reachable as secondary
   routes so existing links keep working, but they are not part of the rail. */
const STAGES = [
  { id: 'dokumen', label: 'Dokumen' },
  { id: 'data', label: 'Data Pintu' },
  { id: 'harga', label: 'Estimasi' },
  { id: 'review', label: 'Review' },
  { id: 'qt', label: 'QT' }
];

const SECONDARY_STAGES = [
  { id: 'ringkasan', label: 'Ringkasan proyek' },
  { id: 'aturan', label: 'Aturan & asumsi' }
];

const STAGE_LABELS = STAGES.concat(SECONDARY_STAGES).reduce((acc, stage) => {
  acc[stage.id] = stage.label;
  return acc;
}, {});

const state = {
  auth: null,
  user: null,
  csrfToken: null,
  masterOptions: null,
  projects: [],
  globalIssues: [],
  project: null,
  pricing: null,
  review: null,
  stage: 'dokumen',
  search: '',
  precisionItemId: null,
  precisionFilter: 'all',
  selectedDocId: null,
  viewerPage: null,
  projectMenuOpen: false,
  extractBusy: null,
  extractResult: null,
  extractProgress: null,
  drawing: {
    docId: null,
    page: 1,
    info: null,
    regions: [],
    crops: [],
    selected: null,
    schedule: null,
    scheduleSelected: null,
    scheduleBusy: false,
    highlight: null,
    busy: false,
    scanBusy: false,
    error: null,
    warnings: [],
    zoom: 100,
    manual: null
  },
  extractError: null,
  uploadBusy: false,
  pricingItemId: null,
  componentDraft: null,
  componentDraftItemId: null,
  componentDirty: false,
  pricingError: null,
  issueFilter: 'all',
  reviewNote: '',
  reviewConfirmed: false,
  reviewBusy: null,
  reviewLoading: false,
  reviewError: null,
  reviewNotice: '',
  reviewFieldError: null,
  diagnostics: null,
  diagnosticsLoading: false,
  diagnosticsError: null,
  diagnosticOpenField: null,
  diagnosticExpanded: false,
  diagnosticBusy: null,
  diagnosticNotice: '',
  diagnosticFieldError: null,
  diagnosticDraft: {},
  rulesData: null,
  rulesLoading: false,
  rulesError: null,
  ruleDraft: null,
  rulesDirty: false,
  rulesSaveError: null,
  pricelists: [],
  pricelistsLoaded: false,
  pricelistsLoading: false,
  pricelistsError: null,
  pricelistDetail: null,
  pricelistDetailLoading: false,
  pricelistFilter: 'all',
  pricelistQuery: '',
  pricelistBusy: null,
  pricelistNotice: null,
  catalogPickerLoading: false,
  catalogQuery: '',
  catalogCategory: 'all',
  routeToken: 0,
  renderedHash: '',
  lastAnnounceKey: '',
  veraView: 'board',
  veraItemId: null,
  veraBusy: null,
  veraError: null
};

const els = {};

document.addEventListener('DOMContentLoaded', boot);

/* ------------------------------------------------------------------ */
/* Tiny DOM helpers: values always go through textContent / properties. */
/* ------------------------------------------------------------------ */

function h(tag, props, ...children) {
  const node = document.createElement(tag);
  if (props) {
    for (const [key, value] of Object.entries(props)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key === 'dataset') Object.assign(node.dataset, value);
      else if (key === 'style') Object.assign(node.style, value);
      else if (key === 'form') node.setAttribute('form', value);
      else if (key.startsWith('on') && typeof value === 'function') {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (key === 'value') node.value = value;
      else if (key === 'checked') node.checked = value === true;
      else if (key === 'selected') node.selected = value === true;
      else if (key === 'disabled') node.disabled = value === true;
      else if (key === 'required') node.required = value === true;
      else if (key === 'for') node.htmlFor = value;
      else if (key === 'tabIndex') node.tabIndex = value;
      else if (key in node && !key.startsWith('aria-') && key !== 'role' && key !== 'list') {
        try { node[key] = value; } catch (_) { node.setAttribute(key, String(value)); }
      } else {
        node.setAttribute(key, value === true ? '' : String(value));
      }
    }
  }
  appendChildren(node, children);
  return node;
}

function appendChildren(node, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) appendChildren(node, child);
    else if (child instanceof Node) node.appendChild(child);
    else node.appendChild(document.createTextNode(String(child)));
  }
}

function icon(name, cls) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', 'icon' + (cls ? ' ' + cls : ''));
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', '#i-' + name);
  svg.appendChild(use);
  return svg;
}

function spinner() {
  return h('span', { class: 'spinner', 'aria-hidden': 'true' });
}

function clear(node) {
  node.replaceChildren();
  return node;
}

function deepCopy(value) {
  if (value === null || value === undefined) return value;
  if (typeof structuredClone === 'function') {
    try { return structuredClone(value); } catch (_) { /* fall through */ }
  }
  return JSON.parse(JSON.stringify(value));
}

/* ------------------------------------------------------------------ */
/* Formatting and normalization                                        */
/* ------------------------------------------------------------------ */

const nf0 = new Intl.NumberFormat('id-ID', { maximumFractionDigits: 0 });
const nf2 = new Intl.NumberFormat('id-ID', { maximumFractionDigits: 2 });

function isNum(value) {
  return typeof value === 'number' && Number.isFinite(value);
}

function fmtNum(value, decimals) {
  if (!isNum(value)) return '—';
  return decimals === 2 ? nf2.format(value) : nf0.format(value);
}

function fmtMoney(value) {
  if (!isNum(value)) return '—';
  return 'Rp ' + nf0.format(value);
}

/* Unknown stays visibly unknown. Zero is a real number and must not borrow
   the blank treatment used for "not calculated yet". */
function formatUnknown(value, fallback) {
  const blank = fallback === undefined ? '—' : fallback;
  if (value === null || value === undefined || value === '') return blank;
  if (typeof value === 'number') return Number.isFinite(value) ? fmtNum(value) : blank;
  return String(value);
}

/* The rail is the page's spine: five steps, each with a state and a metric.
   A candidate-only project must never read as "0" priced. */
function stageNavModel(metrics) {
  const source = metrics || {};
  const items = isNum(source.items) ? source.items : 0;
  const documents = isNum(source.documents) ? source.documents : 0;
  const estimateItems = isNum(source.estimateItems) ? source.estimateItems : null;
  const reviewPercent = isNum(source.reviewPercent) ? source.reviewPercent : null;
  const quoteReady = source.quoteReady === true;

  const detail = {
    dokumen: () => documents
      ? { metric: String(documents), title: documents + ' dokumen sumber tersimpan', state: 'done' }
      : { metric: '—', title: 'Belum ada dokumen sumber', state: 'pending' },
    data: () => items
      ? { metric: String(items), title: items + ' item terbaca; periksa yang masih perlu data', state: 'done' }
      : { metric: '—', title: 'Belum ada item', state: 'pending' },
    harga: () => {
      if (estimateItems === null) {
        return { metric: '—', title: 'Subtotal diketahui belum ada untuk item mana pun', state: 'pending' };
      }
      const covered = Math.min(estimateItems, items || estimateItems);
      return {
        metric: covered + '/' + (items || covered),
        title: covered + ' dari ' + (items || covered) + ' item punya subtotal diketahui; sisanya belum ada angka',
        state: covered > 0 ? 'partial' : 'pending'
      };
    },
    review: () => reviewPercent === null
      ? { metric: '—', title: 'Kelengkapan review belum dihitung', state: 'pending' }
      : { metric: reviewPercent + '%', title: reviewPercent + '% field bacaan terisi (bukan gerbang QT final)', state: reviewPercent >= 100 ? 'done' : 'partial' },
    qt: () => quoteReady
      ? { metric: 'Siap', title: 'Total QT dapat dihitung', state: 'done' }
      : { metric: 'Terkunci', title: 'QT menunggu review diterima, field wajib QT, dan harga lengkap', state: 'locked' }
  };

  return STAGES.map((stage, index) => Object.assign(
    { id: stage.id, label: stage.label, step: index + 1 },
    detail[stage.id] ? detail[stage.id]() : { metric: '—', title: stage.label, state: 'pending' }
  ));
}

function estimateSummaryView(document, itemCount) {
  const summary = diagnosticWarningSummary(document);
  const total = isNum(itemCount) ? itemCount : null;
  const covered = isNum(summary.estimate_items) ? summary.estimate_items : null;
  const remaining = total !== null && covered !== null ? Math.max(total - covered, 0) : null;
  return {
    known: summary.known,
    knownText: isNum(summary.known) ? fmtMoney(summary.known) : 'Belum ada angka diketahui',
    coveredItems: covered,
    totalItems: total,
    remainingItems: remaining,
    remainingText: remaining === null
      ? 'Cakupan item belum diketahui'
      : remaining + ' dari ' + total + ' item belum ada angka',
    unknownRoles: summary.unknown_roles,
    unknownText: summary.unknown_roles.length
      ? 'Belum termasuk: ' + summary.unknown_roles.join(', ') + ' (bukan Rp0)'
      : '',
    conditional: Boolean(summary.conditional) && isNum(summary.known),
    statusLabel: summary.status_label,
    coverage: summary.coverage,
    reference: summary.reference,
    verified: summary.verified,
    baseSubtotal: summary.base_subtotal,
    addonSubtotal: summary.addon_subtotal
  };
}

function compactReviewStats(completeness) {
  const source = completeness || {};
  return [
    ['items', 'item'],
    ['partial_items', 'item parsial'],
    ['critical_missing', 'field kritis kosong'],
    ['conflicts', 'konflik sumber'],
    ['documents_unreadable', 'dokumen tak terbaca']
  ].map(([key, label]) => ({
    label: label,
    valueText: isNum(source[key]) ? String(source[key]) : '—'
  }));
}

function quoteGateView(review, pricing, document) {
  const source = document || {};
  const summary = diagnosticWarningSummary(source);
  const counts = source.counts || {};
  const total = pricing && isNum(pricing.total_price) ? pricing.total_price : null;
  const accepted = Boolean(review && review.accepted);
  const candidate = isNum(counts.candidate_items) ? counts.candidate_items : null;
  const blockers = (pricing && Array.isArray(pricing.blockers) ? pricing.blockers : [])
    .filter((blocker) => !(isNum(counts.items) && counts.items > 0 && /belum memiliki item/i.test(String(blocker))));
  const finalQt = (review && review.final_qt) || {};
  const qtDecisions = veraMandatoryDecisions(review);
  const qtGaps = finalQt.summary && isNum(finalQt.summary.field_gaps)
    ? finalQt.summary.field_gaps : (Array.isArray(finalQt.blockers) ? finalQt.blockers.length : 0);
  const qtBlocked = finalQt.summary && isNum(finalQt.summary.blocked_items)
    ? finalQt.summary.blocked_items : (Array.isArray(finalQt.blocked_items) ? finalQt.blocked_items.length : null);
  const qtReady = finalQt.ready !== false;
  const qtLabel = Array.from(new Set(qtDecisions.map((entry) => entry.group_label).filter(Boolean))).join(' · ');
  const reasons = [];
  if (!qtReady) {
    reasons.push('QT final: ' + qtDecisions.length + ' keputusan (' + qtGaps + ' isian'
      + (qtBlocked === null ? '' : ' pada ' + qtBlocked + ' item') + ')'
      + (qtLabel ? ' — ' + qtLabel : '') + '.');
  }
  if (candidate) reasons.push(candidate + ' item masih kandidat dan belum masuk QT.');
  if (!accepted) reasons.push('Review Pembacaan belum diterima.');
  if (!isNum(total)) reasons.push('Total QT belum dapat dihitung dari komponen yang disetujui.');
  for (const blocker of blockers.slice(0, 3)) reasons.push(String(blocker));

  const gates = [
    {
      label: 'Data pintu terbaca',
      ok: isNum(counts.items) ? counts.items > 0 : true,
      note: isNum(counts.items) ? counts.items + ' item' : 'Jumlah item belum diketahui'
    },
    {
      label: 'Review diterima',
      ok: accepted,
      note: accepted ? 'Diterima ' + fmtDate(review.accepted_at) : 'Terima Review Pembacaan lebih dahulu',
      stage: 'review'
    },
    {
      label: 'Field wajib QT',
      ok: qtReady,
      note: qtReady ? 'Semua field wajib terisi'
        : qtDecisions.length + ' keputusan · ' + qtGaps + ' isian'
          + (qtLabel ? ' (' + qtLabel + ')' : ''),
      stage: 'review'
    },
    {
      label: 'Harga komponen lengkap',
      ok: isNum(total),
      note: isNum(total) ? fmtMoney(total) : 'Belum ada komponen yang disetujui',
      stage: 'harga'
    },
    {
      label: 'Kandidat dikonfirmasi',
      ok: candidate === null || candidate === 0,
      note: candidate ? candidate + ' kandidat belum dikonfirmasi' : 'Tidak ada kandidat tertunda',
      stage: 'data'
    }
  ];

  return {
    ready: accepted && isNum(total) && !candidate && qtReady,
    total: total,
    totalText: isNum(total) ? fmtMoney(total) : 'Belum dapat dihitung',
    knownText: isNum(summary.known) ? fmtMoney(summary.known) : '—',
    reasons: reasons,
    gates: gates
  };
}

function fmtDay(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  try {
    return new Intl.DateTimeFormat('id-ID', { dateStyle: 'medium' }).format(date);
  } catch (_) {
    return date.toLocaleDateString('id-ID');
  }
}

function fmtDate(iso) {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  try {
    return new Intl.DateTimeFormat('id-ID', { dateStyle: 'medium', timeStyle: 'short' }).format(date);
  } catch (_) {
    return date.toLocaleString('id-ID');
  }
}

function toInputValue(value) {
  return value === null || value === undefined ? '' : String(value);
}

function titleCase(text) {
  return String(text || '').replace(/[_-]+/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

function humanStatus(value) {
  const key = String(value || '').toLowerCase();
  const labels = {
    draft: 'Draf',
    candidate: 'Kandidat',
    confirmed: 'Terkonfirmasi',
    imported: 'Historis',
    historical: 'Historis',
    approved: 'Disetujui',
    open: 'Terbuka',
    resolved: 'Selesai',
    ok: 'Siap',
    blocked: 'Terhambat',
    partial: 'Sebagian',
    proposed: 'Diusulkan',
    ambiguous: 'Ambigu',
    applied: 'Diterapkan',
    invalid: 'Tidak berlaku',
    not_started: 'Belum dimulai',
    invalidated: 'Perlu diulang',
    not_extracted: 'Belum diekstraksi',
    unreadable: 'Tidak terbaca',
    manually_reviewed: 'Diperiksa manual',
    metadata: 'Metadata AF',
    pending: 'Menunggu',
    no_text: 'Tanpa teks',
    detected: 'Terdeteksi',
    complete: 'Lengkap',
    incomplete: 'Belum lengkap',
    skipped: 'Dilewati',
    unsupported: 'Tidak didukung',
    rejected: 'Ditolak',
    unavailable: 'Tidak tersedia',
    error: 'Gagal',
    none: 'Tanpa teks',
    info: 'Info',
    warning: 'Perhatian',
    blocker: 'Blocker'
  };
  return labels[key] || titleCase(value || '—');
}

function badgeClass(value) {
  const key = String(value || '').toLowerCase();
  if (['approved', 'resolved', 'ok', 'confirmed'].includes(key)) return 'badge-approved';
  if (['open', 'candidate', 'partial', 'warning', 'draft', 'proposed'].includes(key)) return 'badge-open';
  if (['blocked', 'blocker', 'error', 'unavailable', 'unreadable'].includes(key)) return 'badge-danger';
  if (['imported', 'historical'].includes(key)) return 'badge-historical';
  if (['metadata'].includes(key)) return 'badge-info';
  return 'badge-quiet';
}

function statusBadge(value, text) {
  return h('span', { class: 'badge ' + badgeClass(value) },
    h('span', { class: 'dot', 'aria-hidden': 'true' }),
    text || humanStatus(value)
  );
}

function parseLocaleNumber(value) {
  if (typeof value === 'number') return Number.isFinite(value) ? value : NaN;
  let text = String(value ?? '').trim();
  if (!text) return null;
  let negative = false;
  if (text.startsWith('-')) { negative = true; text = text.slice(1); }
  text = text.replace(/rp/gi, '').replace(/\s+/g, '').replace(/[^\d.,]/g, '');
  if (!text) return NaN;
  if (text.includes('.') && text.includes(',')) {
    text = text.replace(/\./g, '').replace(',', '.');
  } else if (text.includes(',')) {
    text = text.replace(/\./g, '').replace(',', '.');
  } else if (text.includes('.')) {
    const parts = text.split('.');
    if (parts.length > 2) text = parts.join('');
    else if (parts[1] && parts[1].length === 3 && parts[0].length <= 3) text = parts.join('');
  }
  const number = Number(text);
  if (!Number.isFinite(number)) return NaN;
  return negative ? -number : number;
}

function readOptionalNumber(container, name, label, options = {}) {
  const field = container.querySelector('[name="' + name + '"]');
  const raw = field ? field.value : '';
  if (!String(raw).trim()) return null;
  const number = parseLocaleNumber(raw);
  if (Number.isNaN(number)) throw new Error(label + ' harus berupa angka.');
  if (options.min !== undefined && number < options.min) {
    throw new Error(label + ' tidak boleh kurang dari ' + fmtNum(options.min) + '.');
  }
  if (options.positive && number <= 0) {
    throw new Error(label + ' harus lebih dari 0, atau kosongkan bila belum diketahui.');
  }
  if (options.integer && !Number.isInteger(number)) {
    throw new Error(label + ' harus berupa bilangan bulat.');
  }
  return number;
}

function parseLeafWidths(text) {
  // Retained only to parse source-extracted text; no manual Lebar Daun
  // input anywhere calls this to write leaf_widths_mm.
  const raw = String(text || '').trim();
  if (!raw) return [];
  const tokens = raw.split(/[,;+x×\s]+/).filter(Boolean);
  const widths = [];
  for (const token of tokens) {
    const number = parseLocaleNumber(token);
    if (Number.isNaN(number) || number === null || number <= 0) {
      throw new Error('Lebar daun harus berupa angka positif, dipisahkan koma.');
    }
    widths.push(number);
  }
  return widths;
}

function parseFlexibleValue(text) {
  const raw = String(text ?? '').trim();
  if (!raw) return null;
  if (/^-?\d+(?:[.,]\d+)?$/.test(raw)) {
    const number = parseLocaleNumber(raw);
    if (!Number.isNaN(number)) return number;
  }
  return raw;
}

function fmtDimensions(item) {
  const parts = [];
  if (isNum(item.width_mm)) parts.push(fmtNum(item.width_mm));
  if (isNum(item.height_mm)) parts.push(fmtNum(item.height_mm));
  if (isNum(item.thickness_mm)) parts.push(fmtNum(item.thickness_mm));
  if (!parts.length) return '';
  return parts.join(' × ') + ' mm';
}

function documentKind(doc) {
  const kind = String(doc.kind || '').toLowerCase();
  const name = String(doc.name || '').toLowerCase();
  if (kind.includes('pdf') || name.endsWith('.pdf')) return 'pdf';
  if (kind.includes('image') || /\.(png|jpe?g|webp|tiff?|bmp|gif)$/.test(name)) return 'image';
  return 'file';
}

function documentUrl(doc) {
  return doc.url || '/api/documents/' + encodeURIComponent(doc.id) + '/file';
}

function findDocumentForSource(source) {
  if (!source || !source.file) return null;
  const docs = state.project?.documents || [];
  const target = String(source.file).toLowerCase();
  return docs.find((doc) => {
    const name = String(doc.name || '').toLowerCase();
    return name === target || name.endsWith('/' + target) || target.endsWith(name);
  }) || null;
}

function itemHasHistorical(item) {
  return Boolean(item && item.historical && (isNum(item.historical.unit_price) || isNum(item.historical.total_price)));
}

function sourceLabel(source) {
  // Seed issues store their reference as a plain string ("file › sheet!cell");
  // items store {file, page}. Both must render, never "Tanpa rujukan sumber".
  if (typeof source === 'string') {
    const text = source.trim();
    return text || 'Tanpa rujukan sumber';
  }
  if (!source || (!source.file && !isNum(source.page))) return 'Tanpa rujukan sumber';
  const file = source.file || 'Dokumen';
  return source.page !== null && source.page !== undefined && source.page !== ''
    ? file + ' · hal. ' + source.page
    : file;
}

function itemStatusView(item) {
  const status = (item && item.status) || 'draft';
  if (item && item.needs_review) {
    return { status, label: 'Impor historis · perlu review', badge: 'badge-historical' };
  }
  return { status, label: humanStatus(status), badge: badgeClass(status) };
}

function itemStatusBadge(item) {
  const view = itemStatusView(item);
  const title = item && item.needs_review
    ? 'Status berasal dari impor historis; belum ada keputusan eksplisit estimator.'
    : null;
  return h('span', { class: 'badge ' + view.badge, title },
    h('span', { class: 'dot', 'aria-hidden': 'true' }),
    view.label
  );
}

function readingMethodKind(method) {
  const key = String(method || '').toLowerCase();
  if (!key) return { label: 'Belum tercatat', kind: 'unknown' };
  if (key.includes('ocr') || key.includes('tesseract')) return { label: 'OCR', kind: 'ocr' };
  if (['pdftotext', 'layout', 'text_band', 'native', 'embedded_text'].includes(key)) {
    return { label: 'Teks asli (native)', kind: 'native' };
  }
  if (key === 'manual') return { label: 'Crop manual', kind: 'manual' };
  return { label: titleCase(key), kind: 'other' };
}

function itemSourceMethod(item) {
  const evidence = item?.evidence || {};
  const doc = findDocumentForSource(item?.source || {});
  const method = evidence.method || doc?.extraction_method || null;
  return { method, ...readingMethodKind(method) };
}

function itemLayerStatuses(item) {
  const reviewItem = reviewItemsIndex()[item.id] || null;
  const reading = reviewItem && reviewItem.reading ? reviewItem.reading : null;
  const source = item.source || {};
  const evidence = item.evidence || {};
  const hasSource = Boolean(source.file || evidence.file || item.fingerprint);
  const methodInfo = itemSourceMethod(item);
  const conflicts = reading
    ? ((reading.conflicts || []).length + (reading.source_vs_production || []).length)
    : 0;
  const missing = reading && Array.isArray(reading.missing_fields)
    ? reading.missing_fields.filter((entry) => entry.critical !== false).map((entry) => entry.label || entry.field)
    : [];
  if (!reading) {
    if (!item.code) missing.push('Kode');
    if (!isNum(item.quantity)) missing.push('Jumlah');
    if (!isNum(item.width_mm)) missing.push('Lebar');
    if (!isNum(item.height_mm)) missing.push('Tinggi');
  }
  const proposals = catalogProposalsFor(item);
  const components = Array.isArray(item.components) ? item.components : [];
  const catalogComponents = components.filter((component) => component.catalog_id);
  const manualComponents = components.filter((component) => !component.catalog_id);
  const status = String(item.status || '').toLowerCase();
  const review = state.review || null;

  let readState;
  if (!hasSource) {
    readState = { state: 'warn', short: 'tanpa bukti', detail: 'Belum ada file/halaman/kutipan sumber untuk item ini.' };
  } else if (conflicts) {
    readState = { state: 'warn', short: conflicts + ' konflik', detail: conflicts + ' nilai sumber berbeda dari data produksi dan belum diselesaikan.' };
  } else if (reading && reading.status === 'partial') {
    readState = { state: 'warn', short: 'sebagian', detail: 'Sebagian field belum terbaca dari sumber; lihat Review Pembacaan.' };
  } else {
    readState = { state: 'ok', short: methodInfo.kind === 'ocr' ? 'OCR' : methodInfo.kind === 'native' ? 'native' : 'sumber', detail: 'Terbaca dari ' + sourceLabel(source) + ' · metode ' + methodInfo.label + '.' };
  }

  const dataState = missing.length
    ? { state: 'warn', short: missing.length + ' kurang', detail: 'Perlu data: ' + missing.join(', ') + '.' }
    : { state: 'ok', short: 'lengkap', detail: 'Data wajib (kode, jumlah, lebar, tinggi) sudah terisi.' };

  let matchState;
  if (proposals.length) {
    matchState = { state: 'ok', short: proposals.length + ' padanan', detail: proposals.length + ' padanan katalog ditemukan; belum disetujui dan belum masuk total.' };
  } else if (catalogComponents.length) {
    matchState = { state: 'ok', short: catalogComponents.length + ' katalog', detail: catalogComponents.length + ' komponen katalog sudah tersimpan sebagai draf.' };
  } else if (missing.length) {
    matchState = { state: 'pending', short: 'perlu data', detail: 'Padanan harga menunggu data pintu yang masih kurang.' };
  } else if (manualComponents.length) {
    matchState = { state: 'warn', short: 'manual', detail: manualComponents.length + ' komponen manual; tidak ada padanan katalog yang ditemukan.' };
  } else {
    matchState = { state: 'warn', short: 'tanpa padanan', detail: 'Belum ada padanan katalog untuk item ini.' };
  }

  let proposalState;
  if (proposals.length) {
    proposalState = { state: 'ok', short: proposals.length + ' usulan', detail: proposals.length + ' usulan katalog tersedia, masih berstatus belum disetujui.' };
  } else if (catalogComponents.length) {
    proposalState = { state: 'ok', short: 'ditambahkan', detail: 'Usulan katalog sudah ditambahkan sebagai komponen draf.' };
  } else {
    proposalState = { state: 'pending', short: 'tanpa usulan', detail: 'Tidak ada usulan katalog; periksa blocker padanan sebelum mengisi komponen manual.' };
  }

  let reviewState;
  if (item.needs_review) {
    reviewState = { state: 'warn', short: 'perlu review', detail: 'Impor historis: status belum merupakan keputusan estimator.' };
  } else if (status === 'candidate') {
    reviewState = { state: 'warn', short: 'kandidat', detail: 'Kandidat belum dikonfirmasi dan tidak dihitung dalam penawaran.' };
  } else if (!review) {
    reviewState = { state: 'pending', short: 'memuat', detail: 'Review Pembacaan belum dimuat.' };
  } else if (!review.accepted) {
    reviewState = { state: 'pending', short: 'menunggu', detail: 'Review Pembacaan belum diterima; QT belum boleh dibuat.' };
  } else {
    reviewState = { state: 'ok', short: 'diterima', detail: 'Review Pembacaan sudah diterima.' };
  }

  return [
    { key: 'terbaca', label: 'Terbaca', ...readState },
    { key: 'data', label: 'Perlu data', ...dataState },
    { key: 'padanan', label: 'Padanan harga', ...matchState },
    { key: 'usulan', label: 'Usulan', ...proposalState },
    { key: 'review', label: 'Menunggu review', ...reviewState }
  ];
}

function renderLayerTrack(item, compact) {
  const layers = itemLayerStatuses(item);
  return h('ol', { class: 'layer-track' + (compact ? ' is-compact' : ''), 'aria-label': 'Tahap Data Pintu' },
    layers.map((layer) => h('li', {
      class: 'layer is-' + layer.state,
      title: layer.label + ': ' + layer.detail
    },
      h('span', { class: 'layer-dot', 'aria-hidden': 'true' }),
      h('span', { class: 'layer-label', text: layer.label }),
      compact ? null : h('span', { class: 'layer-short', text: layer.short, title: layer.detail }),
      h('span', { class: 'visually-hidden', text: ': ' + layer.detail })
    ))
  );
}

function openSourceProof(item) {
  const source = item.source || {};
  const evidence = item.evidence || {};
  const doc = findDocumentForSource(source);
  const methodInfo = itemSourceMethod(item);
  const hasSource = Boolean(source.file || evidence.file || item.fingerprint);
  const page = isNum(source.page) ? source.page : (isNum(evidence.page) ? evidence.page : null);
  const excerpt = evidence.excerpt ? String(evidence.excerpt) : '';
  const rows = [
    ['File', source.file || (doc && doc.name) || 'Tidak tercatat'],
    ['Halaman', page !== null ? 'hal. ' + page : 'Tidak tercatat'],
    ['Metode pembacaan', methodInfo.label + (methodInfo.kind === 'ocr' ? ' — teks dibaca dari gambar' : methodInfo.kind === 'native' ? ' — teks tertanam di PDF' : '')],
    ['Jenis bukti', evidence.method
      ? 'Field diekstraksi dari sumber'
      : (hasSource ? 'Sumber tercatat tanpa metode ekstraksi tersimpan' : 'Tidak ada bukti sumber')]
  ];
  if (excerpt) rows.push(['Kutipan sumber', excerpt]);
  if (source.sheet) rows.push(['Sheet', String(source.sheet)]);
  if (source.cell || source.row) {
    rows.push(['Sel/baris', [source.cell, source.row ? 'baris ' + source.row : ''].filter(Boolean).join(' · ')]);
  }
  if (isNum(evidence.confidence)) rows.push(['Kepercayaan', fmtNum(evidence.confidence)]);

  const content = h('div', { class: 'source-proof' },
    h('p', { class: 'source-proof-lead', text: 'Bukti ini menunjukkan dari halaman dan metode mana nilai item berasal. Nilai yang tidak punya bukti tetap ditandai, bukan dianggap terverifikasi.' }),
    storedReadings(item, true),
    h('dl', { class: 'source-proof-grid' }, rows.map(([label, value]) =>
      h('div', {}, h('dt', { text: label }), h('dd', { text: value }))
    ))
  );

  openFormDialog({
    title: 'Bukti sumber — ' + (item.code || 'item'),
    subtitle: sourceLabel(source) + ' · ' + methodInfo.label,
    content,
    actions: [
      { label: 'Tutup', onClick: closeFormDialog },
      doc ? {
        label: state.auth?.cloud_mode ? 'Daftar dokumen' : 'Buka halaman di Dokumen & OCR',
        className: 'btn-secondary',
        onClick: () => {
          closeFormDialog();
          state.selectedDocId = doc.id;
          state.viewerPage = page;
          goStageDirect('dokumen');
        }
      } : null
    ].filter(Boolean)
  });
}

function itemSourceDimensionRows(item) {
  const dim = item && item.source_dimensions;
  if (!dim || typeof dim !== 'object' || !Object.keys(dim).length) return [];
  const rows = [];
  const unit = item.quantity_unit ? ' ' + item.quantity_unit : '';
  if (isNum(dim.quantity)) rows.push({ label: 'Jumlah sumber', value: fmtNum(dim.quantity) + unit });
  const size = fmtDimensions(dim);
  if (size) rows.push({ label: 'Dimensi sumber', value: size });
  if (Array.isArray(dim.leaf_widths_mm) && dim.leaf_widths_mm.length) {
    rows.push({ label: 'Lebar daun sumber', value: dim.leaf_widths_mm.map((value) => fmtNum(value)).join(' + ') + ' mm' });
  }
  if (dim.width_basis) {
    const basis = dim.width_basis === 'printed_panel_dimension'
      ? 'Bukaan panel tercetak (bukan lebar daun)'
      : String(dim.width_basis);
    rows.push({ label: 'Basis lebar', value: basis });
  }
  if (dim.dimension_status) {
    const labels = {
      dimension_verified: 'Terverifikasi (garis ukur cocok dengan judul)',
      title_only: 'Judul saja (tidak ada garis ukur independen)',
      dimension_conflict: 'Konflik (garis ukur berbeda dari judul)',
      dimension_partial: 'Sebagian (garis ukur belum lengkap)'
    };
    rows.push({ label: 'Status dimensi', value: labels[dim.dimension_status] || String(dim.dimension_status) });
  }
  if (isNum(dim.dimension_width_mm) || isNum(dim.dimension_height_mm)) {
    const measured = [dim.dimension_width_mm, dim.dimension_height_mm]
      .filter(isNum).map((value) => fmtNum(value)).join(' × ');
    rows.push({ label: 'Dimensi garis ukur', value: measured + ' mm' });
  }
  if (dim.dimension_chain) {
    rows.push({ label: 'Rantai tinggi', value: String(dim.dimension_chain) });
  }
  if (isNum(dim.dimension_handle_mm)) {
    rows.push({ label: 'Level handle', value: fmtNum(dim.dimension_handle_mm) + ' mm (bukan tinggi keseluruhan)' });
  }
  const source = dim.source;
  if (source && typeof source === 'object') {
    rows.push({ label: 'Rujukan dimensi', value: sourceLabel(source) });
    if (source.kind) rows.push({ label: 'Jenis sumber', value: String(source.kind) });
  }
  if (dim.note) rows.push({ label: 'Catatan sumber', value: String(dim.note) });
  return rows;
}

function itemEvidenceRows(item) {
  const evidence = item && item.evidence;
  if (!evidence || typeof evidence !== 'object' || !Object.keys(evidence).length) return [];
  const rows = [];
  if (evidence.method) rows.push({ label: 'Metode', value: String(evidence.method) });
  if (evidence.excerpt) rows.push({ label: 'Kutipan', value: String(evidence.excerpt) });
  if (evidence.file || isNum(evidence.page)) {
    rows.push({ label: 'Rujukan bukti', value: sourceLabel({ file: evidence.file, page: evidence.page }) });
  }
  return rows;
}

// The drawing may print a panel opening width even when the production leaf
// width is still unknown. Show that source value beside the empty production
// field instead of a bare blank, and never call it a leaf width.
function itemMeasuredWidth(item) {
  const dim = item && item.source_dimensions;
  if (!dim || typeof dim !== 'object') return null;
  if (isNum(dim.dimension_width_mm)) return dim.dimension_width_mm;
  if (isNum(dim.width_mm)) return dim.width_mm;
  return null;
}

function itemWidthHint(item) {
  const measured = itemMeasuredWidth(item);
  const dim = item && item.source_dimensions;
  if (!isNum(item && item.width_mm)) {
    if (measured === null) return '';
    return 'Gambar mencetak lebar ' + fmtNum(measured) +
      ' mm (bukaan panel, bukan lebar daun). Isi lebar produksi setelah verifikasi.';
  }
  if (dim && typeof dim === 'object' && dim.width_applied_from === 'reextraction_drawing') {
    return 'Lebar diisi dari gambar saat ekstraksi ulang; angka bukaan panel, bukan lebar daun.';
  }
  return '';
}

function newId(prefix) {
  if (window.crypto && typeof window.crypto.randomUUID === 'function') {
    return prefix + '-' + window.crypto.randomUUID().slice(0, 8);
  }
  return prefix + '-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 7);
}

function openIssues(project) {
  return (project?.issues || []).filter((issue) => String(issue.status || 'open').toLowerCase() !== 'resolved');
}

// AF quantity/scope reconciliation is advisory evidence, not a gate.  Only
// non-advisory issues block finalisation or mark a project as needing attention.
function actionableIssues(project) {
  return openIssues(project).filter((issue) => !issue.advisory);
}

function projectPricing() {
  return state.pricing || state.project?.pricing || null;
}

function itemPricing(item) {
  return item?.pricing || null;
}

function pricingIsOk(item) {
  return itemPricing(item)?.status === 'ok';
}

function totalHistorical(project) {
  return (project?.items || []).reduce((sum, item) => {
    const value = item?.historical?.total_price;
    return isNum(value) ? sum + value : sum;
  }, 0);
}

function projectApproved(project) {
  return project?.status === 'approved' || Boolean(project?.approved_at);
}

function itemsNeedingData(project) {
  return (project?.items || []).filter((item) =>
    item.quantity === null || item.quantity === undefined ||
    item.width_mm === null || item.width_mm === undefined ||
    item.height_mm === null || item.height_mm === undefined
  );
}

/* ------------------------------------------------------------------ */
/* API                                                                 */
/* ------------------------------------------------------------------ */

function isLocalWorkspace() {
  return ['127.0.0.1', 'localhost', '[::1]'].includes(window.location.hostname);
}

function errorMessage(data, status) {
  if (!isLocalWorkspace() && status === 504) return 'Waktu respons VERA online habis. Silakan coba lagi.';
  const error = data && data.error;
  if (typeof error === 'string' && error) return error;
  if (error && error.message) return error.message;
  if (data && data.message) return data.message;
  return 'Permintaan gagal (HTTP ' + status + ').';
}

async function request(path, options = {}) {
  const opts = { method: options.method || 'GET', headers: { Accept: 'application/json' }, credentials: 'same-origin' };
  const writeMethod = ['POST', 'PATCH', 'PUT', 'DELETE'].includes(opts.method);
  if (writeMethod && state.csrfToken) opts.headers['X-CSRF-Token'] = state.csrfToken;
  if (options.formData) {
    opts.body = options.formData;
  } else if (options.body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, opts);
  } catch (_) {
    throw new Error(isLocalWorkspace() ? 'Tidak dapat menghubungi server lokal. Pastikan aplikasi masih berjalan.' : 'Koneksi ke VERA online gagal. Periksa koneksi internet lalu coba lagi.');
  }
  const text = await response.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch (_) { data = null; }
  }
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/api/auth/')) {
      state.user = null;
      state.csrfToken = null;
      renderAuthScreen('login', 'Sesi berakhir. Silakan masuk kembali.');
    }
    const error = new Error(errorMessage(data, response.status));
    error.status = response.status;
    error.data = data;
    error.details = data && data.error ? data.error.details : null;
    throw error;
  }
  return data;
}

const api = {
  listProjects: () => request('/api/projects'),
  getProject: (id) => request('/api/projects/' + encodeURIComponent(id)),
  createProject: (payload) => request('/api/projects', { method: 'POST', body: payload }),
  patchProject: (id, payload) => request('/api/projects/' + encodeURIComponent(id), { method: 'PATCH', body: payload }),
  deleteProject: (id, payload) => request('/api/projects/' + encodeURIComponent(id), { method: 'DELETE', body: payload }),
  upload: (id, formData) => request('/api/projects/' + encodeURIComponent(id) + '/upload', { method: 'POST', formData }),
  extract: (id, payload) => request('/api/projects/' + encodeURIComponent(id) + '/extract', { method: 'POST', body: payload || {} }),
  approve: (id) => request('/api/projects/' + encodeURIComponent(id) + '/approve', { method: 'POST', body: {} }),
  getRules: () => request('/api/rules'),
  patchRules: (payload) => request('/api/rules', { method: 'PATCH', body: payload }),
  getGlobalIssues: () => request('/api/global-issues'),
  patchGlobalIssues: (payload) => request('/api/global-issues', { method: 'PATCH', body: payload }),
  listPricelists: () => request('/api/pricelists'),
  getPricelist: (id) => request('/api/pricelists/' + encodeURIComponent(id)),
  importPricelist: (formData) => request('/api/pricelists/import', { method: 'POST', formData }),
  patchPricelist: (id, payload) => request('/api/pricelists/' + encodeURIComponent(id), { method: 'PATCH', body: payload }),
  acknowledgePricelist: (id) => request('/api/pricelists/' + encodeURIComponent(id) + '/acknowledge', { method: 'POST', body: {} }),
  pricelistComponent: (id, payload) => request('/api/pricelists/' + encodeURIComponent(id) + '/component', { method: 'POST', body: payload }),
  getReview: (id) => request('/api/projects/' + encodeURIComponent(id) + '/review'),
  saveReview: (id, payload) => request('/api/projects/' + encodeURIComponent(id) + '/review/save', { method: 'POST', body: payload || {} }),
  adoptCatalogProposals: (id, itemId, payload) => request('/api/projects/' + encodeURIComponent(id) + '/items/' + encodeURIComponent(itemId) + '/catalog-proposals', { method: 'POST', body: payload || {} }),
  acceptReview: (id, payload) => request('/api/projects/' + encodeURIComponent(id) + '/review/accept', { method: 'POST', body: payload || {} }),
  acknowledgeReviewDocument: (id, payload) => request('/api/projects/' + encodeURIComponent(id) + '/review/document', { method: 'POST', body: payload || {} }),
  getDrawingPage: (docId, page) => request('/api/documents/' + encodeURIComponent(docId) + '/page?page=' + encodeURIComponent(page || 1)),
  scanDrawing: (docId, page) => request('/api/documents/' + encodeURIComponent(docId) + '/scan', { method: 'POST', body: { page: page || 1 } }),
  cropDrawing: (docId, payload) => request('/api/documents/' + encodeURIComponent(docId) + '/crop', { method: 'POST', body: payload || {} }),
  getSchedule: (docId) => request('/api/documents/' + encodeURIComponent(docId) + '/schedule'),
  runSchedule: (docId, payload) => request('/api/documents/' + encodeURIComponent(docId) + '/schedule', { method: 'POST', body: payload || {} }),
  getDiagnostics: (id) => request('/api/projects/' + encodeURIComponent(id) + '/diagnostics'),
  completeFields: (id, payload) => request('/api/projects/' + encodeURIComponent(id) + '/completion', { method: 'POST', body: payload || {} }),
  catalogEligibility: (projectId, itemId, role) => request('/api/catalog/eligibility?project_id='
    + encodeURIComponent(projectId) + '&item_id=' + encodeURIComponent(itemId)
    + '&role=' + encodeURIComponent(role || 'panel')),
  validateCatalogComponent: (projectId, itemId, payload) => request('/api/projects/'
    + encodeURIComponent(projectId) + '/items/' + encodeURIComponent(itemId)
    + '/pricelist-component', { method: 'POST', body: Object.assign({ validate_only: true }, payload || {}) }),
  listUsers: () => request('/api/auth/users'),
  createUser: (payload) => request('/api/auth/users', { method: 'POST', body: payload }),
  updateUser: (id, payload) => request('/api/auth/users/' + encodeURIComponent(id), { method: 'PATCH', body: payload }),
  resetUserPassword: (id, payload) => request('/api/auth/users/' + encodeURIComponent(id) + '/reset-password', { method: 'POST', body: payload }),
  listAudit: (limit) => request('/api/auth/audit?limit=' + encodeURIComponent(limit || 100)),
  getMasterOptions: () => request('/api/master/options'),
  listMasterReferences: () => request('/api/master/references'),
  createMasterReference: (payload) => request('/api/master/references', { method: 'POST', body: payload }),
  updateMasterReference: (id, payload) => request('/api/master/references/' + encodeURIComponent(id), { method: 'PATCH', body: payload }),
  deleteMasterReference: (id) => request('/api/master/references/' + encodeURIComponent(id), { method: 'DELETE' }),
  listMasterRules: () => request('/api/master/rules'),
  updateMasterRule: (field, payload) => request('/api/master/rules/' + encodeURIComponent(field), { method: 'PATCH', body: payload }),
  updateMasterRules: (payload) => request('/api/master/rules', { method: 'PATCH', body: payload })
};

/* ------------------------------------------------------------------ */
/* Diagnostik harga: ringkasan warning, target bulk, field editable    */
/* ------------------------------------------------------------------ */

// Mirror of the server-side persisted item schema.  Frame/mikiri/cover/groove
// columns are real PATCH columns and the fields MOM edits most often.
const DIAGNOSTIC_ITEM_FIELDS = ['width_mm', 'height_mm', 'thickness_mm',
  'substrate', 'core', 'finishing', 'scope',
  'frame_type', 'frame_profile', 'frame_thickness_mm', 'frame_wall_mm',
  'frame_joint', 'frame_scope', 'mikiri_wall_mm', 'mikiri_sides',
  'cover_length_mm', 'cover_sides', 'groove_lines'];

function diagnosticEditableField(field, scope) {
  if (!field) return false;
  if (scope === 'project') return field === 'po_date';
  return DIAGNOSTIC_ITEM_FIELDS.includes(field);
}

function diagnosticBlank(value) {
  if (value === null || value === undefined) return true;
  if (typeof value === 'string' && !value.trim()) return true;
  if (Array.isArray(value) && !value.length) return true;
  return false;
}

function diagnosticWarningSummary(document) {
  const summary = (document && document.summary) || {};
  const counts = (document && document.counts) || {};
  const totals = (document && document.totals) || {};
  const fields = (document && document.fields) || [];
  const stageOf = (entry) => entry.stage
    || (entry.primary_cause === 'approval_only' ? 'final_approval' : 'calculation');
  const advisoryFields = fields.filter((entry) => entry.advisory === true
    || stageOf(entry) === 'advisory');
  const blockingFields = fields.filter((entry) => !advisoryFields.includes(entry));
  const groupWeight = (entry) => Number(entry.count) || (entry.affected_items || []).length || 1;
  const fieldCalculation = blockingFields.filter((entry) => stageOf(entry) === 'calculation')
    .reduce((total, entry) => total + groupWeight(entry), 0);
  const fieldApproval = blockingFields.filter((entry) => stageOf(entry) === 'final_approval')
    .reduce((total, entry) => total + groupWeight(entry), 0);
  const calculation = Number.isFinite(Number(summary.calculation_blockers))
    ? Number(summary.calculation_blockers)
    : Number.isFinite(Number(counts.calculation_blockers)) ? Number(counts.calculation_blockers) : fieldCalculation;
  const approval = Number.isFinite(Number(summary.final_approval_only))
    ? Number(summary.final_approval_only)
    : Number.isFinite(Number(counts.final_approval_only)) ? Number(counts.final_approval_only) : fieldApproval;
  const rawEstimate = isNum(summary.known_subtotal) ? summary.known_subtotal
    : isNum(totals.known_subtotal) ? totals.known_subtotal
    : isNum(summary.estimated_subtotal) ? summary.estimated_subtotal
    : isNum(totals.estimated_subtotal) ? totals.estimated_subtotal : null;
  const estimate = rawEstimate;
  const estimateItems = summary.estimated_items !== undefined && summary.estimated_items !== null
    ? Number(summary.estimated_items)
    : (totals.estimated_items !== undefined && totals.estimated_items !== null ? Number(totals.estimated_items) : null);
  const missingRoles = Array.isArray(summary.missing_roles) ? summary.missing_roles
    : Array.isArray(totals.missing_roles) ? totals.missing_roles : [];
  const unknownRoles = Array.isArray(totals.unknown_roles) ? totals.unknown_roles
    : Array.isArray(summary.unknown_roles) ? summary.unknown_roles
    : missingRoles;
  const byRole = Array.isArray(totals.by_role) ? totals.by_role
    : Array.isArray(summary.by_role) ? summary.by_role : [];
  const coverage = totals.coverage || summary.coverage
    || (estimate !== null ? 'partial' : 'none');
  const statusLabel = totals.status_label || summary.status_label
    || (coverage === 'complete' ? 'Lengkap' : coverage === 'partial' ? 'Parsial' : 'Belum ada');
  const reference = isNum(totals.reference_subtotal) ? totals.reference_subtotal
    : isNum(summary.reference_subtotal) ? summary.reference_subtotal : null;
  const verified = isNum(totals.verified_subtotal) ? totals.verified_subtotal
    : isNum(summary.verified_subtotal) ? summary.verified_subtotal : null;
  const baseSubtotal = isNum(totals.base_subtotal) ? totals.base_subtotal
    : isNum(summary.base_subtotal) ? summary.base_subtotal : null;
  const addonSubtotal = isNum(totals.addon_subtotal) ? totals.addon_subtotal
    : isNum(summary.addon_subtotal) ? summary.addon_subtotal : null;
  const conditional = totals.conditional === true || summary.conditional === true;
  const validityWarnings = Array.isArray(totals.validity_warnings) ? totals.validity_warnings
    : Array.isArray(summary.validity_warnings) ? summary.validity_warnings : [];
  const quoteReady = summary.quote_ready === true || totals.quote_ready === true;
  let headline = summary.headline;
  if (!headline) {
    if (estimate !== null) {
      headline = 'Subtotal diketahui ' + fmtMoney(estimate) + ': estimasi '
        + statusLabel.toLowerCase() + '; total QT belum final.';
    } else if (reference !== null) {
      headline = 'Harga acuan tersedia ' + fmtMoney(reference)
        + ', tetapi belum dapat dijumlahkan untuk spesifikasi ini.';
    } else if (calculation) {
      headline = 'Harga belum dapat dihitung: ' + calculation + ' field menghambat.';
    } else if (!quoteReady) {
      headline = 'Tidak ada penghambat data; total penawaran belum lengkap.';
    } else {
      headline = 'Semua item berharga lengkap.';
    }
  }
  if (unknownRoles.length) {
    headline += ' Belum termasuk: ' + unknownRoles.join(', ') + '.';
  }
  return {
    calculation: calculation,
    approval: approval,
    estimate: estimate,
    known: estimate,
    estimate_items: estimateItems,
    missing_roles: missingRoles,
    unknown_roles: unknownRoles,
    by_role: byRole,
    coverage: coverage,
    status_label: statusLabel,
    reference: reference,
    verified: verified,
    base_subtotal: baseSubtotal,
    addon_subtotal: addonSubtotal,
    conditional: conditional,
    validity_warnings: validityWarnings,
    excluded: Number(summary.excluded_items) || Number(counts.excluded_items) || 0,
    advisory: advisoryFields.length,
    advisory_fields: advisoryFields,
    blocking_fields: blockingFields,
    quote_ready: quoteReady,
    status: summary.status || (calculation ? 'blocked' : (estimate !== null ? 'partial' : 'unknown')),
    headline: headline
  };
}

function diagnosticFieldGroup(document, field) {
  const fields = (document && document.fields) || [];
  return fields.find((entry) => entry.field === field) || null;
}

function diagnosticBulkTargets(document, field) {
  const group = diagnosticFieldGroup(document, field);
  if (!group) return [];
  return (group.affected_items || [])
    .filter((entry) => diagnosticBlank(entry.current_value))
    .map((entry) => ({ item_id: entry.item_id, code: entry.code }));
}

function exportUrl(project) {
  return '/api/projects/' + encodeURIComponent(project.id) + '/export';
}

function handleExportClick(event) {
  const pricing = projectPricing();
  if (pricing && ['unavailable', 'error'].includes(pricing.status)) {
    event.preventDefault();
    toast('Ekspor belum bisa dibuat karena modul harga tidak tersedia.', 'error');
    return;
  }
  if (!state.review || !state.review.accepted) {
    event.preventDefault();
    toast('Terima Review Pembacaan terlebih dahulu sebelum membuat QT.', 'error');
    goStageDirect('review');
    return;
  }
  const finalQt = state.review.final_qt || {};
  if (finalQt.ready === false) {
    event.preventDefault();
    const blockers = Array.isArray(finalQt.blockers) ? finalQt.blockers : [];
    const first = blockers[0];
    toast('QT final diblokir: ' + (first ? (first.item_code || 'item') + ' — ' + (first.label || first.field) : 'field wajib belum lengkap'), 'error');
    goStageDirect('review');
  }
}

/* ------------------------------------------------------------------ */
/* Boot and routing                                                    */
/* ------------------------------------------------------------------ */

function bindStatic() {
  els.sidebar = document.getElementById('sidebar');
  els.scrim = document.getElementById('sidebarScrim');
  els.menuBtn = document.getElementById('menuBtn');
  els.search = document.getElementById('projectSearch');
  els.projectList = document.getElementById('projectList');
  els.projectCount = document.getElementById('projectCount');
  els.topbarContext = document.getElementById('topbarContext');
  els.topbarActions = document.getElementById('topbarActions');
  els.railNav = document.getElementById('railNav');
  els.railProjectBtn = document.getElementById('railProjectBtn');
  els.railProjectInitials = document.getElementById('railProjectInitials');
  els.railMasterBtn = document.getElementById('railMasterBtn');
  els.railAccountBtn = document.getElementById('railAccountBtn');
  els.railAccountInitials = document.getElementById('railAccountInitials');
  els.stageNav = document.getElementById('stageNav');
  els.view = document.getElementById('view');
  els.pageAnnounce = document.getElementById('pageAnnounce');
  els.main = document.getElementById('main');
  els.toasts = document.getElementById('toasts');
  els.formDialog = document.getElementById('formDialog');
  els.formDialogCard = document.getElementById('formDialogCard');
  els.itemDialog = document.getElementById('itemDialog');
  els.itemDialogCard = document.getElementById('itemDialogCard');

  document.getElementById('newProjectBtn').addEventListener('click', openCreateProject);
  document.getElementById('rulesShortcut').addEventListener('click', () => {
    if (!state.project) return toast('Pilih proyek terlebih dahulu.', 'error');
    goStage('aturan');
  });

  els.search.addEventListener('input', () => {
    state.search = els.search.value;
    renderSidebar();
  });

  els.menuBtn.addEventListener('click', () => {
    if (document.body.classList.contains('nav-open')) closeMobileNav();
    else openMobileNav();
  });
  els.scrim.addEventListener('click', closeMobileNav);

  els.railProjectBtn.addEventListener('click', () => openMobileNav());
  document.getElementById('railSearchBtn').addEventListener('click', () => {
    openMobileNav();
    window.setTimeout(() => els.search && els.search.focus(), 40);
  });
  els.railMasterBtn.addEventListener('click', () => openAdminDialog('users'));
  els.railAccountBtn.addEventListener('click', () => {
    if (veraCan('masterData')) openAdminDialog('users');
    else toast((state.user && state.user.display_name) || 'Pengguna VERA', 'info');
  });

  window.addEventListener('hashchange', onHashChange);
  window.addEventListener('beforeunload', (event) => {
    if (hasDirtyState()) {
      event.preventDefault();
      event.returnValue = '';
    }
  });
  document.addEventListener('keydown', (event) => {
    if ((event.ctrlKey || event.metaKey) && String(event.key).toLowerCase() === 'k') {
      const search = document.getElementById('commandSearch');
      if (search) {
        event.preventDefault();
        search.focus();
        search.select();
      }
      return;
    }
    if (event.key !== 'Escape') return;
    const search = document.getElementById('commandSearch');
    if (search && document.activeElement === search) {
      search.value = '';
      applyCommandFilter();
      search.blur();
    }
    if (document.body.classList.contains('nav-open')) closeMobileNav();
    if (state.projectMenuOpen) {
      state.projectMenuOpen = false;
      renderTopbar();
    }
  });

  // Project menu is rendered into the topbar, so its dismissal lives here
  // instead of on a DOM node that is replaced on every render.
  document.addEventListener('click', (event) => {
    if (!state.projectMenuOpen) return;
    if (event.target instanceof Element && event.target.closest('.project-menu-wrap')) return;
    state.projectMenuOpen = false;
    renderTopbar();
  });

  els.formDialog.addEventListener('click', (event) => {
    if (event.target === els.formDialog) closeFormDialog();
  });
  els.itemDialog.addEventListener('click', (event) => {
    if (event.target === els.itemDialog) {
      const close = els.itemDialog._requestClose;
      if (typeof close === 'function') close();
    }
  });
}

function renderAuthScreen(mode, notice) {
  document.querySelectorAll('.auth-screen').forEach((node) => node.remove());
  const app = document.getElementById('app');
  if (app) app.hidden = true;
  const isSetup = mode === 'setup';
  const username = h('input', {
    id: 'authUsername', name: 'username', type: 'text', autocomplete: 'username',
    placeholder: 'mis. nama.admin', required: true
  });
  const password = h('input', {
    id: 'authPassword', name: 'password', type: 'password',
    autocomplete: isSetup ? 'new-password' : 'current-password', required: true
  });
  const confirm = isSetup ? h('input', {
    id: 'authConfirm', name: 'confirm', type: 'password', autocomplete: 'new-password',
    placeholder: 'Ulangi kata sandi', required: true
  }) : null;
  const message = h('p', {
    class: 'auth-message', role: 'alert', hidden: !notice,
    text: notice || ''
  });
  const submit = h('button', {
    class: 'btn btn-primary auth-submit', type: 'submit',
    text: isSetup ? 'Buat Master Admin' : 'Masuk'
  });
  const form = h('form', { class: 'auth-form', novalidate: true },
    h('div', { class: 'field' },
      h('label', { for: 'authUsername' }, 'Username'),
      username
    ),
    h('div', { class: 'field' },
      h('label', { for: 'authPassword' }, 'Kata sandi'),
      password,
      isSetup ? h('span', {
        class: 'field-hint',
        text: 'Minimal 10 karakter. Disimpan sebagai hash scrypt bergaram, tidak pernah ditampilkan lagi.'
      }) : null
    ),
    isSetup ? h('div', { class: 'field' },
      h('label', { for: 'authConfirm' }, 'Konfirmasi kata sandi'),
      confirm
    ) : null,
    message,
    submit
  );
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    message.hidden = true;
    const name = username.value.trim();
    let secret = password.value;
    if (!name || !secret) {
      message.textContent = 'Username dan kata sandi wajib diisi.';
      message.hidden = false;
      return;
    }
    if (isSetup && secret !== confirm.value) {
      message.textContent = 'Konfirmasi kata sandi tidak sama.';
      message.hidden = false;
      return;
    }
    submit.disabled = true;
    submit.textContent = isSetup ? 'Menyiapkan…' : 'Memeriksa…';
    try {
      const data = await request(isSetup ? '/api/auth/setup' : '/api/auth/login', {
        method: 'POST', body: { username: name, password: secret }
      });
      state.user = data.user;
      state.csrfToken = data.csrf_token;
      secret = '';
      password.value = '';
      if (confirm) confirm.value = '';
      const node = document.querySelector('.auth-screen');
      if (node) node.remove();
      if (app) app.hidden = false;
      await bootWorkspace();
    } catch (error) {
      message.textContent = error.message;
      message.hidden = false;
      submit.disabled = false;
      submit.textContent = isSetup ? 'Buat Master Admin' : 'Masuk';
    }
  });
  const overlay = h('div', { class: 'auth-screen' },
    h('div', { class: 'auth-card' },
      h('div', { class: 'auth-brand' },
        h('img', { src: '/assets/vera-precision-mark.png', alt: '', width: 40, height: 40 }),
        h('div', {},
          h('strong', { class: 'auth-wordmark', text: 'VERA' }),
          h('span', { class: 'auth-descriptor', text: 'Terverifikasi Sebelum Ditawarkan' })
        )
      ),
      h('h1', { class: 'auth-title', text: isSetup ? 'Siapkan Master Admin pertama' : 'Masuk ke ruang penawaran' }),
      h('p', { class: 'auth-lead', text: isSetup
        ? 'Akun ini hanya dibuat sekali dari mesin lokal. Tidak ada akun default atau kata sandi bersama.'
        : 'Gunakan akun yang diberikan Master Admin. Setiap proyek dan perubahan master tercatat di audit.' }),
      form,
      h('p', { class: 'auth-foot', text: isSetup
        ? 'Setup hanya tersedia selama belum ada akun. Setelah itu endpoint ini menolak permintaan.'
        : 'Sesi berakhir otomatis setelah tidak aktif; keluar juga mencabut sesi.' })
    )
  );
  document.body.appendChild(overlay);
  requestAnimationFrame(() => username.focus());
}

async function boot() {
  bindStatic();
  renderSidebarLoading();
  setViewSkeleton();
  let auth = null;
  try {
    auth = await request('/api/auth/status');
  } catch (error) {
    if (error.status === 404) {
      // Older backend still serving this static bundle has no auth layer.
      // Show the workspace without inventing a session; the API remains the
      // authority and will reject anything it does not allow.
      state.auth = null;
      state.user = null;
      state.csrfToken = null;
      await bootWorkspace();
      return;
    }
    renderBootError(error);
    return;
  }
  state.auth = auth;
  if (auth.setup_required) {
    renderAuthScreen('setup');
    return;
  }
  if (!auth.authenticated) {
    renderAuthScreen('login');
    return;
  }
  state.user = auth.user;
  state.csrfToken = auth.csrf_token;
  await bootWorkspace();
}

async function bootWorkspace() {
  try {
    await loadProjects();
  } catch (error) {
    renderBootError(error);
    return;
  }
  try {
    state.masterOptions = await api.getMasterOptions();
  } catch (_) {
    state.masterOptions = null;
  }
  if (!location.hash || !parseHash().projectId) {
    if (state.projects.length) {
      const first = state.projects[0];
      history.replaceState(null, '', '#/p/' + encodeURIComponent(first.id) + (state.auth?.cloud_mode ? '/data' : '/dokumen'));
    } else {
      renderNoProjects();
      return;
    }
  }
  await routeFromHash();
}

async function loadProjects() {
  const data = await api.listProjects();
  state.projects = Array.isArray(data) ? data : (data.projects || []);
  state.globalIssues = Array.isArray(data.global_issues) ? data.global_issues : [];
  renderSidebar();
}

async function refreshProjectListSilently() {
  try {
    const data = await api.listProjects();
    state.projects = Array.isArray(data) ? data : (data.projects || []);
    state.globalIssues = Array.isArray(data.global_issues) ? data.global_issues : [];
    renderSidebar();
  } catch (_) { /* The main view already has the authoritative error state. */ }
}

function parseHash() {
  const match = String(location.hash || '').match(/^#\/p\/([^/]+)(?:\/([a-z]+))?/);
  if (!match) return { projectId: null, stage: 'dokumen' };
  let projectId = match[1];
  try { projectId = decodeURIComponent(projectId); } catch (_) { /* keep */ }
  const known = STAGES.concat(SECONDARY_STAGES).some((entry) => entry.id === match[2]);
  const stage = known ? match[2] : 'dokumen';
  return { projectId, stage };
}

async function routeFromHash() {
  const parsed = parseHash();
  if (!parsed.projectId) {
    if (state.projects.length) {
      const first = state.projects[0];
      history.replaceState(null, '', '#/p/' + encodeURIComponent(first.id) + (state.auth?.cloud_mode ? '/data' : '/dokumen'));
      return routeFromHash();
    }
    renderNoProjects();
    return;
  }

  const token = ++state.routeToken;
  const previousId = state.project?.id || null;
  state.stage = parsed.stage;

  if (!state.project || previousId !== parsed.projectId) {
    setViewSkeleton();
    try {
      const data = await api.getProject(parsed.projectId);
      if (token !== state.routeToken) return;
      applyProjectPayload(data);
      if (previousId !== parsed.projectId) resetProjectScopedState();
    } catch (error) {
      if (token !== state.routeToken) return;
      renderProjectError(error, parsed.projectId);
      return;
    }
  }
  if (token !== state.routeToken) return;

  renderAll();
  state.renderedHash = location.hash;
  if (state.stage === 'aturan') ensureRulesLoaded();
  if (state.stage === 'review' || state.stage === 'harga' || state.stage === 'qt') ensureReviewLoaded(true);
}

function applyProjectPayload(data) {
  const project = data && data.project ? data.project : data;
  if (!project || !project.id) return;
  state.project = project;
  state.pricing = (data && data.pricing) || project.pricing || null;
  state.review = (data && data.review) || project.review || null;
  // Diagnostics is a server-side calculation over the item rows.  Any save
  // invalidates it: keeping the previous payload shows the old subtotal and
  // the old blockers until the next hard reload.
  state.diagnostics = null;
  state.diagnosticsError = null;
}

function resetProjectScopedState() {
  state.selectedDocId = null;
  state.viewerPage = null;
  state.projectMenuOpen = false;
  state.extractBusy = null;
  state.extractResult = null;
  state.extractError = null;
  state.uploadBusy = false;
  state.pricingItemId = null;
  state.componentDraft = null;
  state.componentDraftItemId = null;
  state.componentDirty = false;
  state.pricingError = null;
  state.issueFilter = 'all';
  state.reviewNote = '';
  state.reviewConfirmed = false;
  state.reviewBusy = null;
  state.reviewLoading = false;
  state.reviewError = null;
  state.reviewNotice = '';
  state.reviewFieldError = null;
  state.diagnostics = null;
  state.diagnosticsLoading = false;
  state.diagnosticsError = null;
  state.diagnosticOpenField = null;
  state.diagnosticExpanded = false;
  state.diagnosticBusy = null;
  state.diagnosticNotice = '';
  state.diagnosticFieldError = null;
  state.diagnosticDraft = {};
  state.rulesDirty = false;
  state.rulesSaveError = null;
  state.ruleDraft = state.rulesData ? deepCopy(state.rulesData.rules || []) : null;
}

function onHashChange() {
  if (hasDirtyState() && location.hash !== state.renderedHash) {
    const proceed = window.confirm('Ada perubahan yang belum disimpan. Tinggalkan halaman ini?');
    if (!proceed) {
      history.replaceState(null, '', state.renderedHash || '#/');
      return;
    }
    discardDirtyState();
  }
  routeFromHash();
}

function navigateToProject(id) {
  if (!guardedNavigation()) return;
  closeMobileNav();
  const same = state.project && state.project.id === id;
  const stage = same && STAGE_LABELS[state.stage] ? state.stage : (state.auth?.cloud_mode ? 'data' : 'dokumen');
  const target = '#/p/' + encodeURIComponent(id) + '/' + stage;
  if (location.hash === target) routeFromHash();
  else location.hash = target;
}

function goStage(stage) {
  if (!state.project) return;
  if (state.stage === stage) return;
  if (!guardedNavigation()) return;
  closeMobileNav();
  const target = '#/p/' + encodeURIComponent(state.project.id) + '/' + stage;
  if (location.hash === target) routeFromHash();
  else location.hash = target;
}

function goStageDirect(stage) {
  if (!state.project) return;
  const target = '#/p/' + encodeURIComponent(state.project.id) + '/' + stage;
  if (location.hash === target) routeFromHash();
  else location.hash = target;
}

function hasDirtyState() {
  return Boolean(state.componentDirty || state.rulesDirty);
}

function guardedNavigation() {
  if (!hasDirtyState()) return true;
  const proceed = window.confirm('Ada perubahan yang belum disimpan. Tinggalkan halaman ini?');
  if (proceed) discardDirtyState();
  return proceed;
}

function discardDirtyState() {
  state.rulesDirty = false;
  state.rulesSaveError = null;
  if (state.rulesData) state.ruleDraft = deepCopy(state.rulesData.rules || []);
  state.componentDirty = false;
  state.componentDraft = null;
  state.componentDraftItemId = null;
  state.pricingError = null;
  updateDirtyFlag();
}

function openMobileNav() {
  document.body.classList.add('nav-open');
  els.scrim.hidden = false;
  els.menuBtn.setAttribute('aria-expanded', 'true');
  // Move focus into the drawer for keyboard users.
  const first = els.projectList.querySelector('button');
  if (first) first.focus({ preventScroll: true });
}

function closeMobileNav() {
  document.body.classList.remove('nav-open');
  els.scrim.hidden = true;
  els.menuBtn.setAttribute('aria-expanded', 'false');
}

/* ------------------------------------------------------------------ */
/* Shell rendering                                                     */
/* ------------------------------------------------------------------ */

/* Slim 60px rail: labels live in tooltips and screen-reader text so the
   compact bar never trades away the existing accessible stage navigation. */
function precisionInitials(value, fallback) {
  const words = String(value || '').trim().split(/\s+/).filter((word) => /[A-Za-z0-9]/.test(word));
  if (!words.length) return fallback || 'VR';
  if (words.length === 1) return (words[0].slice(0, 2) || fallback || 'VR').toUpperCase();
  return (words[0][0] + words[1][0]).toUpperCase();
}

const PRECISION_RAIL_ICONS = {
  dokumen: 'file',
  data: 'door',
  harga: 'scale',
  review: 'check-circle',
  qt: 'download'
};

function renderRail() {
  if (!els.railNav) return;
  clear(els.railNav);
  const user = state.user || {};
  if (els.railAccountInitials) {
    els.railAccountInitials.textContent = precisionInitials(
      user.display_name || user.username || 'VERA', 'VR'
    );
  }
  if (els.railMasterBtn) els.railMasterBtn.hidden = !veraCan('masterData');
  if (els.railAccountBtn) {
    els.railAccountBtn.setAttribute('aria-label',
      'Akun pengguna: ' + (user.display_name || user.username || 'Pengguna'));
  }
  if (!state.project) {
    if (els.railProjectInitials) els.railProjectInitials.textContent = 'VR';
    if (els.railProjectBtn) els.railProjectBtn.setAttribute('aria-label', 'Ganti proyek');
    return;
  }
  const project = state.project;
  if (els.railProjectInitials) {
    els.railProjectInitials.textContent = precisionInitials(project.name || 'VERA', 'VR');
  }
  if (els.railProjectBtn) {
    els.railProjectBtn.setAttribute('aria-label', 'Ganti proyek: ' + (project.name || 'Proyek'));
    els.railProjectBtn.title = 'Ganti proyek: ' + (project.name || 'Proyek');
  }
  const stages = stageNavModel(projectStageMetrics(project));
  for (const stage of stages) {
    const active = state.stage === stage.id;
    const link = h('button', {
      type: 'button',
      class: 'pc-rail-link',
      'data-stage': stage.id,
      'aria-current': active ? 'page' : null,
      'aria-label': stage.label + ' — ' + stage.metric,
      title: stage.label + ' · ' + stage.metric,
      onClick: () => goStage(stage.id)
    },
      icon(PRECISION_RAIL_ICONS[stage.id] || 'file'),
      h('span', { class: 'pc-rail-tip', 'aria-hidden': 'true', text: stage.label + ' · ' + stage.metric })
    );
    link.classList.add('is-' + stage.state);
    if (active) link.classList.add('is-active');
    if (stage.state !== 'done') link.appendChild(h('span', { class: 'pc-rail-mark', 'aria-hidden': 'true' }));
    els.railNav.appendChild(link);
  }
  // The legacy horizontal step strip is hidden on desktop. Keep its two
  // secondary destinations reachable from the rail so no route is lost.
  els.railNav.appendChild(h('span', { class: 'pc-rail-sep', 'aria-hidden': 'true' }));
  for (const extra of [
    { id: 'ringkasan', label: 'Ringkasan', iconName: 'layers' },
    { id: 'aturan', label: 'Aturan & asumsi', iconName: 'lock' }
  ]) {
    const active = state.stage === extra.id;
    const link = h('button', {
      type: 'button',
      class: 'pc-rail-link pc-rail-util',
      'data-stage': extra.id,
      'aria-current': active ? 'page' : null,
      'aria-label': extra.label,
      title: extra.label,
      onClick: () => goStage(extra.id)
    },
      icon(extra.iconName),
      h('span', { class: 'pc-rail-tip', 'aria-hidden': 'true', text: extra.label })
    );
    if (active) link.classList.add('is-active');
    els.railNav.appendChild(link);
  }
}

function renderAll() {
  renderSidebar();
  renderRail();
  renderTopbar();
  renderStageNav();
  renderView();
  updateDirtyFlag();
  announcePage();
}

function announcePage() {
  if (!els.pageAnnounce || !state.project) return;
  const key = state.project.id + '/' + state.stage;
  if (key === state.lastAnnounceKey) return;
  state.lastAnnounceKey = key;
  const stage = STAGES.find((entry) => entry.id === state.stage);
  const text = (stage ? stage.label : state.stage) + ' — ' + state.project.name;
  window.setTimeout(() => {
    if (els.pageAnnounce) els.pageAnnounce.textContent = text;
  }, 60);
}

function renderSidebarLoading() {
  const wrapper = h('div', { class: 'project-list', 'aria-label': 'Memuat proyek' });
  for (let i = 0; i < 3; i += 1) {
    wrapper.appendChild(h('div', { class: 'sk-block', style: { height: '58px', marginBottom: '2px' } }));
  }
  els.projectList.replaceChildren(...wrapper.childNodes);
  els.projectCount.textContent = '—';
}

function renderSidebar() {
  if (!els.projectList) return;
  const query = state.search.trim().toLowerCase();
  const projects = state.projects.filter((project) => {
    if (!query) return true;
    return [project.name, project.customer].filter(Boolean).join(' ').toLowerCase().includes(query);
  });

  const list = h('div', { class: 'project-list-inner', style: { display: 'flex', flexDirection: 'column', gap: '3px' } });
  if (!projects.length) {
    list.appendChild(h('p', {
      class: 'doc-empty',
      text: state.projects.length ? 'Tidak ada proyek yang cocok.' : 'Belum ada proyek.'
    }));
  }
  for (const project of projects) {
    const active = state.project && state.project.id === project.id;
    const itemCount = project.item_count !== undefined ? project.item_count : (project.items || []).length;
    const docCount = project.document_count !== undefined ? project.document_count : (project.documents || []).length;
    const issueCount = project.open_issue_count !== undefined ? project.open_issue_count : openIssues(project).length;
    const blockingCount = project.blocking_issue_count !== undefined
      ? project.blocking_issue_count
      : (Array.isArray(project.issues) ? actionableIssues(project).length : issueCount);
    const dotClass = 'project-dot' + (projectApproved(project) ? ' is-approved' : (blockingCount > 0 || (project.pricing && project.pricing.status === 'blocked') ? ' is-attention' : ''));

    list.appendChild(h('button', {
      type: 'button',
      class: 'project-link',
      'aria-current': active ? 'true' : null,
      onClick: () => navigateToProject(project.id)
    },
      h('span', { class: 'project-top' },
        h('span', { class: 'project-name', text: project.name || 'Proyek tanpa nama' }),
        h('span', { class: dotClass, title: projectApproved(project) ? 'Sudah difinalisasi' : (blockingCount ? blockingCount + ' isu terbuka' : (issueCount ? issueCount + ' catatan advisory' : 'Draf')), 'aria-hidden': 'true' })
      ),
      h('span', { class: 'project-customer', text: project.customer || 'Customer belum diisi' }),
      h('span', { class: 'project-meta' },
        active && STAGE_LABELS[state.stage]
          ? h('span', { class: 'project-stage', text: STAGE_LABELS[state.stage] })
          : h('span', { text: itemCount + ' item' }),
        h('span', { class: 'sep', text: '·' }),
        h('span', { text: docCount + ' dok' }),
        issueCount > 0 ? h('span', { class: 'sep', text: '·' }) : null,
        issueCount > 0 ? h('span', { class: 'item-dims', style: { color: '#8a5a11' } }, issueCount + ' isu') : null
      )
    ));
  }
  els.projectList.replaceChildren(list);
  els.projectCount.textContent = String(state.projects.length);
}

function renderCommandSearch() {
  const input = h('input', {
    type: 'search',
    id: 'commandSearch',
    class: 'cmd-search-input',
    placeholder: 'Cari item, kode, atau dokumen',
    'aria-label': 'Cari pada halaman ini (Ctrl atau Command + K)',
    autocomplete: 'off'
  });
  input.addEventListener('input', applyCommandFilter);
  return h('label', { class: 'cmd-search' },
    icon('search'),
    input,
    h('kbd', { class: 'cmd-search-key', 'aria-hidden': 'true', text: '⌘K' })
  );
}

function renderTopbar() {
  clear(els.topbarContext);
  clear(els.topbarActions);
  const project = state.project;
  if (!project) {
    els.topbarContext.appendChild(h('span', { class: 'topbar-eyebrow', text: 'Ruang kerja' }));
    els.topbarContext.appendChild(h('span', { class: 'topbar-title', text: 'Penawaran pintu' }));
    els.topbarActions.appendChild(accountActions());
    return;
  }
  els.topbarContext.appendChild(h('div', { class: 'cmd-project-block' },
    h('span', { class: 'topbar-eyebrow', text: state.auth?.cloud_mode ? `Pilih proyek · ${state.projects.length}` : (project.customer || 'Proyek') }),
    h('button', {
      type: 'button',
      class: 'topbar-title cmd-project',
      'aria-haspopup': 'dialog',
      'aria-controls': 'sidebar',
      'aria-label': 'Ganti proyek: ' + (project.name || 'Proyek'),
      onClick: () => openMobileNav()
    },
      h('span', { class: 'cmd-project-name', text: project.name || 'Proyek' }),
      icon('chevron-down')
    )
  ));
  els.topbarContext.appendChild(renderCommandSearch());

  els.topbarActions.appendChild(h('span', {
    class: 'dirty-flag',
    id: 'dirtyFlag',
    hidden: !hasDirtyState(),
    text: 'Belum disimpan'
  }));

  const menuItems = h('div', {
    class: 'project-menu',
    role: 'menu',
    'aria-label': 'Menu proyek',
    hidden: !state.projectMenuOpen
  },
    h('button', {
      type: 'button',
      class: 'project-menu-item',
      role: 'menuitem',
      onClick: () => {
        state.projectMenuOpen = false;
        renderTopbar();
        openRenameProject();
      }
    }, icon('edit'), h('span', {}, h('strong', { text: 'Ubah nama' }))),
    h('button', {
      type: 'button',
      class: 'project-menu-item',
      role: 'menuitem',
      onClick: () => {
        state.projectMenuOpen = false;
        renderTopbar();
        goStage('ringkasan');
      }
    }, icon('info'), h('span', {}, h('strong', { text: 'Ringkasan proyek' }))),
    h('button', {
      type: 'button',
      class: 'project-menu-item',
      role: 'menuitem',
      onClick: () => {
        state.projectMenuOpen = false;
        renderTopbar();
        goStage('aturan');
      }
    }, icon('lock'), h('span', {}, h('strong', { text: 'Aturan & asumsi' }))),
    h('button', {
      type: 'button',
      class: 'project-menu-item is-danger',
      role: 'menuitem',
      onClick: () => {
        state.projectMenuOpen = false;
        renderTopbar();
        openDeleteProjectDialog();
      }
    },
      icon('trash'),
      h('span', {},
        h('strong', { text: 'Hapus proyek…' }),
        h('small', { text: 'Hapus catatan proyek; file tetap diarsipkan' })
      )
    )
  );

  els.topbarActions.appendChild(h('a', {
    class: 'btn btn-ghost topbar-export',
    href: exportUrl(project),
    onClick: handleExportClick,
    title: state.review && state.review.accepted
      ? 'Unduh draf Excel dari server'
      : 'Review Pembacaan harus diterima sebelum QT dapat dibuat',
    'aria-label': 'Ekspor draf Excel'
  },
    icon('download'),
    h('span', { class: 'btn-label', text: 'Ekspor' })
  ));

  els.topbarActions.appendChild(h('button', {
    type: 'button',
    class: 'btn btn-primary',
    disabled: !(state.review && state.review.accepted),
    title: state.review && state.review.accepted
      ? 'Finalisasi komersial proyek'
      : 'Terima Review Pembacaan sebelum finalisasi komersial',
    onClick: openFinalizeDialog
  },
    icon('check-circle'),
    h('span', { text: projectApproved(project) ? 'Final' : 'Finalisasi' })
  ));

  els.topbarActions.appendChild(h('div', { class: 'project-menu-wrap' },
    h('button', {
      type: 'button',
      class: 'icon-btn project-menu-btn',
      'aria-haspopup': 'menu',
      'aria-label': 'Menu proyek',
      'aria-expanded': state.projectMenuOpen ? 'true' : 'false',
      onClick: (event) => {
        event.stopPropagation();
        state.projectMenuOpen = !state.projectMenuOpen;
        renderTopbar();
      }
    }, icon('menu')),
    menuItems
  ));
  els.topbarActions.appendChild(accountActions());
}

function accountActions() {
  const user = state.user || {};
  const label = user.display_name || user.username || 'Pengguna';
  const role = user.role === 'master' ? 'Master Admin' : 'Admin';
  return h('div', { class: 'account-chip' },
    h('div', { class: 'account-identity' },
      h('strong', { text: label }),
      h('span', { text: role })
    ),
    user.role === 'master' ? h('button', {
      type: 'button', class: 'btn btn-ghost btn-sm',
      title: 'Kelola akun dan referensi master',
      onClick: () => openAdminDialog('users')
    }, icon('sliders'), h('span', { class: 'btn-label', text: 'Master' })) : null,
    h('button', {
      type: 'button', class: 'btn btn-ghost btn-sm', title: 'Keluar',
      onClick: async () => {
        try { await request('/api/auth/logout', { method: 'POST', body: {} }); } catch (_) {}
        state.user = null;
        state.csrfToken = null;
        state.project = null;
        location.hash = '';
        renderAuthScreen('login', 'Anda sudah keluar.');
      }
    }, icon('lock'), h('span', { class: 'btn-label', text: 'Keluar' }))
  );
}

function projectStageMetrics(project) {
  const items = project.items || [];
  const documents = project.documents || [];
  const diagnostics = state.diagnostics || {};
  const summary = diagnostics.summary || {};
  const counts = diagnostics.counts || {};
  const review = state.review || {};
  const completeness = review.completeness || {};
  const pricing = projectPricing();
  return {
    documents: documents.length,
    items: items.length,
    estimateItems: isNum(summary.estimated_items) ? summary.estimated_items : null,
    reviewPercent: isNum(completeness.percent) ? completeness.percent
      : (isNum(counts.review_percent) ? counts.review_percent : null),
    quoteItems: items.filter((item) => !['candidate', 'rejected'].includes(String(item.status || '').toLowerCase())).length,
    candidateItems: items.filter((item) => String(item.status || '').toLowerCase() === 'candidate').length,
    quoteReady: Boolean(pricing && isNum(pricing.total_price)
      && (review.final_qt || {}).ready !== false),
    approved: projectApproved(project)
  };
}

function renderStageNav() {
  clear(els.stageNav);
  if (!state.project) return;
  const metrics = projectStageMetrics(state.project);
  const model = stageNavModel(metrics);
  const rail = h('div', { class: 'step-rail', role: 'list', 'aria-label': 'Alur pengerjaan' });
  model.forEach((stage, index) => {
    if (index) rail.appendChild(h('span', { class: 'step-connect', 'aria-hidden': 'true' }));
    const active = state.stage === stage.id;
    rail.appendChild(h('button', {
      type: 'button',
      class: 'step is-' + stage.state + (active ? ' is-active' : ''),
      role: 'listitem',
      'aria-current': active ? 'step' : null,
      title: stage.title,
      'data-stage': stage.id,
      onClick: () => goStage(stage.id)
    },
      h('span', { class: 'step-num', text: String(stage.step) }),
      h('span', { class: 'step-body' },
        h('span', { class: 'step-name', text: stage.label }),
        h('span', { class: 'step-metric', text: stage.metric })
      )
    ));
  });
  els.stageNav.appendChild(rail);
  els.stageNav.appendChild(h('div', { class: 'rail-secondary' },
    h('button', {
      type: 'button',
      class: 'rail-link',
      'aria-current': state.stage === 'ringkasan' ? 'page' : null,
      onClick: () => goStage('ringkasan')
    }, 'Ringkasan'),
    h('span', { class: 'rail-sep', 'aria-hidden': 'true' }),
    h('button', {
      type: 'button',
      class: 'rail-link',
      'aria-current': state.stage === 'aturan' ? 'page' : null,
      onClick: () => goStage('aturan')
    }, 'Aturan')
  ));
}

function renderView() {
  if (!els.view) return;
  els.view.setAttribute('aria-busy', 'false');
  clear(els.view);
  if (!state.project) {
    renderNoProjects();
    return;
  }
  if (state.auth?.cloud_mode && ['dokumen', 'data'].includes(state.stage)) {
    els.view.appendChild(h('button', {type:'button', class:'btn btn-secondary online-project-picker',
      onClick:()=>{ els.search.value=''; state.search=''; renderSidebar(); openMobileNav(); els.search.focus(); }
    }, icon('search'), `Pilih proyek (${state.projects.length})`));
  }
  if (state.stage === 'dokumen') renderDocuments();
  else if (state.stage === 'data') renderItems();
  else if (state.stage === 'review') renderReview();
  else if (state.stage === 'harga') renderPricing();
  else if (state.stage === 'qt') renderQT();
  else if (state.stage === 'aturan') renderRules();
  else renderOverview();
}

function setViewSkeleton() {
  if (!els.view) return;
  els.view.setAttribute('aria-busy', 'true');
  els.view.replaceChildren(
    h('div', { class: 'skeleton-view' },
      h('div', { class: 'sk-line sk-title' }),
      h('div', { class: 'sk-line sk-sub' }),
      h('div', { class: 'sk-block' }),
      h('div', { class: 'sk-block' }),
      h('div', { class: 'sk-grid' },
        h('div', { class: 'sk-panel' }),
        h('div', { class: 'sk-panel' })
      )
    )
  );
}

function renderBootError(error) {
  clear(els.topbarContext);
  clear(els.topbarActions);
  els.topbarContext.appendChild(h('span', { class: 'topbar-eyebrow', text: 'Ruang kerja' }));
  els.topbarContext.appendChild(h('span', { class: 'topbar-title', text: 'Tidak dapat memuat data' }));
  els.projectCount.textContent = '—';
  els.projectList.replaceChildren(h('p', { class: 'doc-empty', text: isLocalWorkspace() ? 'Server lokal tidak merespons.' : 'Daftar proyek belum tersedia.' }));
  els.stageNav.replaceChildren();

  els.view.setAttribute('aria-busy', 'false');
  els.view.replaceChildren(h('div', { class: 'error-state' },
    h('div', { class: 'empty-mark' }, icon('alert')),
    h('h2', { class: 'page-title', text: isLocalWorkspace() ? 'Server lokal tidak dapat dihubungi' : 'VERA online belum dapat dimuat' }),
    h('p', { class: 'page-sub', text: isLocalWorkspace() ? 'Pastikan aplikasi berjalan di alamat ini, lalu coba lagi. Data tidak diubah.' : 'Layanan belum merespons. Coba lagi atau hubungi admin jika masalah berulang.' }),
    h('div', { class: 'error-detail', text: error.message || String(error) }),
    h('button', { type: 'button', class: 'btn btn-primary', style: { marginTop: '16px' }, onClick: boot },
      icon('refresh'), 'Coba lagi'
    )
  ));
}

function renderProjectError(error, projectId) {
  els.stageNav.replaceChildren();
  clear(els.topbarContext);
  clear(els.topbarActions);
  els.topbarContext.appendChild(h('span', { class: 'topbar-title', text: 'Proyek tidak dapat dimuat' }));
  els.view.setAttribute('aria-busy', 'false');
  const back = state.projects.find((project) => project.id !== projectId);
  els.view.replaceChildren(h('div', { class: 'error-state' },
    h('div', { class: 'empty-mark' }, icon('alert')),
    h('h2', { class: 'page-title', text: 'Proyek tidak ditemukan atau tidak dapat dibaca' }),
    h('p', { class: 'page-sub', text: error.message || 'Terjadi kesalahan saat memuat proyek.' }),
    h('div', { class: 'error-detail', text: 'ID proyek: ' + projectId }),
    h('button', {
      type: 'button',
      class: 'btn btn-primary',
      style: { marginTop: '16px' },
      onClick: () => {
        if (back) navigateToProject(back.id);
        else location.hash = '';
      }
    }, 'Kembali ke daftar proyek')
  ));
}

function renderNoProjects() {
  els.stageNav.replaceChildren();
  clear(els.topbarActions);
  clear(els.topbarContext);
  els.topbarContext.appendChild(h('span', { class: 'topbar-eyebrow', text: 'Ruang kerja' }));
  els.topbarContext.appendChild(h('span', { class: 'topbar-title', text: 'Belum ada proyek' }));
  els.view.setAttribute('aria-busy', 'false');
  els.view.replaceChildren(h('div', { class: 'empty-state' },
    h('div', { class: 'empty-mark' }, icon('door')),
    h('h2', { text: 'Mulai dari proyek pertama' }),
    h('p', { text: 'Buat proyek untuk mengunggah gambar kerja (AF opsional sebagai bukti tambahan), meninjau data pintu, dan menyusun draf quotation.' }),
    h('button', { type: 'button', class: 'btn btn-primary', onClick: openCreateProject },
      icon('plus'), 'Buat proyek'
    )
  ));
}

/* ------------------------------------------------------------------ */
/* Overview                                                            */
/* ------------------------------------------------------------------ */

function renderOverview() {
  const project = state.project;
  const items = project.items || [];
  const documents = project.documents || [];
  const issues = project.issues || [];
  const open = openIssues(project);
  const resolved = issues.length - open.length;
  const globalOpen = state.globalIssues.filter((issue) => String(issue.status || 'open').toLowerCase() !== 'resolved');
  const metrics = projectStageMetrics(project);
  const steps = stageNavModel(metrics);

  if (!state.diagnostics && !state.diagnosticsLoading) ensureDiagnosticsLoaded();
  if (!state.review && !state.reviewLoading) ensureReviewLoaded();

  els.view.appendChild(h('div', { class: 'page-head page-head-tight' },
    h('div', { class: 'page-head-main' },
      h('div', { class: 'eyebrow' }, 'Ringkasan proyek'),
      h('h1', { class: 'page-title', text: project.name || 'Tanpa nama' }),
      h('p', { class: 'page-sub', text: [project.customer || 'Customer belum diisi', metrics.items + ' item', metrics.documents + ' dokumen'].join(' · ') })
    ),
    h('div', { class: 'page-actions' },
      h('button', { type: 'button', class: 'btn btn-primary', onClick: () => goStage(metrics.items ? 'data' : 'dokumen') },
        metrics.items ? 'Lanjut ke Data Pintu' : 'Mulai dari Dokumen', icon('arrow-right'))
    )
  ));

  if (globalOpen.length) {
    els.view.appendChild(h('div', { class: 'notice', role: 'note' },
      icon('alert'),
      h('div', {},
        h('strong', { text: 'Blocker bersama: ' + (globalOpen[0].title || 'Isu global') }),
        globalOpen[0].detail ? h('p', { text: globalOpen[0].detail }) : null,
        h('div', { class: 'issue-actions' },
          globalOpen.map((issue) => h('button', {
            type: 'button',
            class: 'link-btn',
            onClick: () => openResolveGlobalIssue(issue)
          }, 'Selesaikan: ' + (issue.title || 'Isu global'), icon('arrow-right')))
        )
      )
    ));
  }

  const estimate = renderEstimateSummaryStrip(state.diagnostics, {
    itemCount: items.length,
    action: { label: 'Buka Estimasi', stage: 'harga' }
  });
  if (estimate) els.view.appendChild(estimate);

  const stepsPanel = h('section', { class: 'panel step-summary', 'aria-labelledby': 'stepsTitle' },
    h('div', { class: 'panel-head' },
      h('h2', { id: 'stepsTitle', text: 'Langkah pengerjaan' }),
      h('span', { class: 'spacer' }),
      h('span', { class: 'small muted', text: 'Satu alur, bukan enam tab terpisah' })
    ),
    h('ol', { class: 'step-list' }, steps.map((step) => h('li', { class: 'step-list-row is-' + step.state },
      h('span', { class: 'step-list-num', text: String(step.step) }),
      h('button', { type: 'button', class: 'step-list-body', onClick: () => goStage(step.id) },
        h('span', { class: 'step-list-name', text: step.label }),
        h('span', { class: 'step-list-metric', text: step.metric })
      ),
      h('span', { class: 'step-list-note', text: step.title })
    )))
  );
  els.view.appendChild(stepsPanel);

  const facts = h('section', { class: 'panel overview-facts', 'aria-labelledby': 'factsTitle' },
    h('div', { class: 'panel-head' },
      h('h2', { id: 'factsTitle', text: 'Data proyek' }),
      h('span', { class: 'spacer' }),
      h('button', { type: 'button', class: 'link-btn', onClick: openRenameProject }, 'Ubah nama')
    ),
    h('dl', { class: 'info-list' },
      h('div', { class: 'info-row' }, h('dt', { text: 'Customer' }), h('dd', { text: project.customer || 'Belum diisi' })),
      h('div', { class: 'info-row' }, h('dt', { text: 'Jumlah Produk' }),
        h('dd', { text: isNum(project.af_quantity) ? fmtNum(project.af_quantity) + ' ' + (project.af_quantity_unit || 'unit') : 'Belum diketahui' })),
      h('div', { class: 'info-row' }, h('dt', { text: 'Status' }),
        h('dd', { text: projectApproved(project) ? 'Final ' + fmtDate(project.approved_at) : humanStatus(project.status || 'draft') }))
    ),
    h('div', { class: 'panel-foot' },
      h('button', { type: 'button', class: 'link-btn', onClick: () => goStage('aturan') }, 'Aturan & asumsi', icon('chevron-right'))
    )
  );
  els.view.appendChild(facts);
  els.view.appendChild(renderIssuesPanel(issues, open, resolved));
}

function renderGlobalIssueRow(issue) {
  const status = String(issue.status || 'open').toLowerCase() === 'resolved' ? 'resolved' : 'open';
  const severity = String(issue.severity || 'info').toLowerCase();
  return h('article', { class: 'issue-row' },
    h('div', { class: 'issue-head' },
      h('span', { class: 'badge ' + (severity === 'blocker' ? 'badge-danger' : (severity === 'warning' ? 'badge-open' : 'badge-info')), text: humanStatus(severity) }),
      h('span', { class: 'badge badge-quiet', text: 'Bersama' }),
      h('h3', { class: 'issue-title', text: issue.title || 'Isu global' }),
      statusBadge(status)
    ),
    issue.detail ? h('p', { class: 'issue-detail', text: issue.detail }) : null,
    issue.source ? h('div', { class: 'issue-source' }, h('span', { text: sourceLabel(issue.source) })) : null,
    status === 'resolved' && issue.resolution
      ? h('div', { class: 'issue-resolution' }, h('strong', { text: 'Penyelesaian: ' }), issue.resolution)
      : null,
    h('div', { class: 'issue-actions' },
      status === 'open'
        ? h('button', { type: 'button', class: 'link-btn', onClick: () => openResolveGlobalIssue(issue) },
          'Selesaikan', icon('arrow-right')
        )
        : h('button', { type: 'button', class: 'link-btn', onClick: () => reopenGlobalIssue(issue) },
          'Buka kembali'
        )
    )
  );
}

function renderIssuesPanel(issues, open, resolved) {
  const filter = state.issueFilter || 'all';
  const visible = issues.filter((issue) => {
    if (filter === 'all') return true;
    const status = String(issue.status || 'open').toLowerCase() === 'resolved' ? 'resolved' : 'open';
    return status === filter;
  });

  const filters = h('div', { class: 'segmented', role: 'group', 'aria-label': 'Filter isu' });
  [['all', 'Semua'], ['open', 'Terbuka'], ['resolved', 'Selesai']].forEach(([value, label]) => {
    filters.appendChild(h('button', {
      type: 'button',
      'aria-pressed': filter === value ? 'true' : 'false',
      onClick: () => { state.issueFilter = value; renderView(); }
    }, label));
  });

  const globalIssues = Array.isArray(state.globalIssues) ? state.globalIssues : [];
  const globalOpen = globalIssues.filter((issue) => String(issue.status || 'open').toLowerCase() !== 'resolved');
  const panel = h('section', { class: 'section', id: 'issues', 'aria-labelledby': 'issuesTitle' },
    h('div', { class: 'section-head' },
      h('h2', { class: 'section-title', id: 'issuesTitle', text: 'Masalah & keputusan' }),
      h('span', { class: 'section-hint', text: open.length + ' terbuka · ' + resolved + ' selesai' + (globalOpen.length ? ' · ' + globalOpen.length + ' blocker bersama' : '') }),
      h('span', { class: 'spacer' }),
      h('button', { type: 'button', class: 'btn btn-sm btn-secondary', onClick: openNewIssueDialog },
        icon('plus'), 'Catat isu'
      )
    ),
    h('div', { class: 'panel panel-flush' },
      globalIssues.length
        ? h('div', { class: 'issue-list' },
          h('div', { class: 'issue-toolbar' },
            h('span', { class: 'filter-label', text: 'Blocker bersama (semua proyek)' })
          ),
          globalIssues.map(renderGlobalIssueRow)
        )
        : null,
      h('div', { class: 'issue-toolbar' },
        h('span', { class: 'filter-label', text: 'Tampilkan' }),
        filters
      ),
      visible.length
        ? h('div', { class: 'issue-list' }, visible.map(renderIssueRow))
        : h('div', { class: 'doc-empty', text: filter === 'all' ? 'Belum ada isu yang dicatat.' : 'Tidak ada isu pada filter ini.' }),
      h('div', { class: 'panel-foot', text: 'Aplikasi tidak memperbaiki isu secara otomatis. Penyelesaian dicatat sebagai keputusan estimator.' })
    )
  );
  return panel;
}

function renderIssueRow(issue) {
  const status = String(issue.status || 'open').toLowerCase() === 'resolved' ? 'resolved' : 'open';
  const severity = String(issue.severity || 'info').toLowerCase();
  const advisory = Boolean(issue.advisory);
  return h('article', { class: 'issue-row' + (advisory ? ' is-advisory' : '') },
    h('div', { class: 'issue-head' },
      h('span', { class: 'badge ' + (advisory ? 'badge-info' : (severity === 'blocker' ? 'badge-danger' : (severity === 'warning' ? 'badge-open' : 'badge-info'))), text: advisory ? 'Advisory' : humanStatus(severity) }),
      h('h3', { class: 'issue-title', text: issue.title || 'Isu tanpa judul' }),
      statusBadge(status)
    ),
    issue.detail ? h('p', { class: 'issue-detail', text: issue.detail }) : null,
    (issue.source || issue.file || issue.page)
      ? h('div', { class: 'issue-source' },
        issue.source ? h('span', { text: sourceLabel(issue.source) }) : null,
        issue.file ? h('span', { text: String(issue.file) }) : null,
        issue.page !== undefined && issue.page !== null ? h('span', { text: 'hal. ' + issue.page }) : null
      )
      : null,
    status === 'resolved' && issue.resolution
      ? h('div', { class: 'issue-resolution' }, h('strong', { text: 'Penyelesaian: ' }), issue.resolution)
      : null,
    h('div', { class: 'issue-actions' },
      status === 'open'
        ? h('button', { type: 'button', class: 'link-btn', onClick: () => openResolveIssue(issue) },
          'Selesaikan', icon('arrow-right')
        )
        : h('button', { type: 'button', class: 'link-btn', onClick: () => reopenIssue(issue) },
          'Buka kembali'
        )
    )
  );
}

/* ------------------------------------------------------------------ */
/* Documents                                                           */
/* ------------------------------------------------------------------ */

function renderOnlineDocuments(project) {
  const docs = project.documents || [];
  const items = project.items || [];
  els.view.appendChild(h('section', { class:'panel' },
    h('div', { class:'panel-body' },
      h('h1', {class:'page-title', text:'Dokumen · ' + project.name}),
      h('p', {class:'page-sub', text:'Hasil pembacaan tersimpan di VERA online. Berkas asli dan ekstraksi ulang hanya tersedia di aplikasi lokal.'}),
      h('button',{type:'button',class:'btn btn-primary',onClick:()=>goStage('data')}, `Data Pintu · ${items.length} item`),
      !docs.length ? h('p',{class:'doc-empty',text:'Tidak ada metadata dokumen untuk proyek ini.'}) : null,
      docs.map(doc=>h('div',{style:{padding:'14px 0',borderBottom:'1px solid #dce6ed',overflowWrap:'anywhere'}},
        h('strong',{text:doc.name}),
        h('div',{class:'small muted',text:`${doc.pages ?? '—'} halaman · ${items.filter(i=>i.source?.file===doc.name).length} item bersumber di sini · ` + ({ok:'Diproses',partial:'Terbaca sebagian',unreadable:'Tidak terbaca'}[doc.extraction_status] || 'Belum lengkap')})
      ))
    )
  ));
}

function renderDocuments() {
  if (state.auth?.cloud_mode) return renderOnlineDocuments(state.project);
  const project = state.project;
  const documents = project.documents || [];
  if (!state.selectedDocId || !documents.some((doc) => doc.id === state.selectedDocId)) {
    // Source-first: open the drawing that carries door codes and readings, not
    // the AF cover letter that only carries offer metadata.
    const drawing = documents.find((doc) => doc.role !== 'af');
    state.selectedDocId = drawing ? drawing.id : (documents.length ? documents[0].id : null);
  }
  const selected = documents.find((doc) => doc.id === state.selectedDocId) || null;
  const busyAll = state.extractBusy === 'all';

  const head = h('div', { class: 'page-head' },
    h('div', { class: 'page-head-main' },
      h('div', { class: 'eyebrow', text: 'Sumber' }),
      h('h1', { class: 'page-title', text: 'Dokumen' }),
      h('p', { class: 'page-sub', text: 'Pilih gambar kerja untuk melihat halaman asli dan pembacaan pintu. Hasil ekstraksi tetap kandidat sampai diperiksa di Data Pintu.' })
    ),
    h('div', { class: 'page-actions' },
      h('button', {
        type: 'button',
        class: 'btn btn-secondary',
        disabled: !documents.length || Boolean(state.extractBusy),
        onClick: () => runExtraction('all')
      },
        busyAll ? spinner() : icon('ocr'),
        busyAll ? 'Mengekstrak…' : 'Ekstrak semua'
      ),
      h('button', { type: 'button', class: 'btn btn-primary', disabled: state.uploadBusy, onClick: () => document.getElementById('uploadInput')?.click() },
        state.uploadBusy ? spinner() : icon('upload'),
        'Unggah dokumen'
      )
    )
  );
  els.view.appendChild(head);

  if (state.extractError) {
    els.view.appendChild(h('div', { class: 'notice notice-danger', role: 'alert', style: { marginBottom: '14px' } },
      icon('alert'),
      h('div', {},
        h('strong', { text: 'Ekstraksi gagal' }),
        h('p', { text: state.extractError })
      )
    ));
  }

  if (state.extractProgress && state.extractProgress.projectId === project.id) {
    els.view.appendChild(h('div', { class: 'notice notice-info', role: 'status', style: { marginBottom: '14px' } },
      spinner(),
      h('div', {},
        h('strong', { text: 'Ekstraksi batch ' + state.extractProgress.batch + '…' }),
        h('p', { text: state.extractProgress.processed + ' dokumen diproses; ' + state.extractProgress.pending + ' dokumen menunggu batch berikutnya.' })
      )
    ));
  }

  if (state.extractResult && state.extractResult.projectId === project.id) {
    els.view.appendChild(renderExtractionResult(state.extractResult));
  }

  const input = h('input', {
    type: 'file',
    id: 'uploadInput',
    multiple: true,
    accept: '.pdf,application/pdf,image/*',
    class: 'visually-hidden',
    onChange: (event) => {
      uploadFiles(event.target.files);
      event.target.value = '';
    }
  });

  const uploadStrip = h('div', { class: 'upload-strip', id: 'uploadStrip' },
    h('span', { class: 'upload-icon' }, icon('upload')),
    h('div', { class: 'upload-strip-text' },
      h('div', { class: 'upload-strip-title', text: 'Tambah AF atau gambar kerja' }),
      h('div', { class: 'upload-strip-note', text: 'PDF, PNG, JPG, atau TIFF. Maksimal 10 file per unggahan. File asli disimpan tanpa diubah.' })
    ),
    h('span', { class: 'spacer' }),
    state.uploadBusy
      ? h('span', { class: 'upload-progress' }, spinner(), 'Mengunggah…')
      : h('button', { type: 'button', class: 'btn btn-sm btn-secondary', onClick: () => input.click() }, 'Pilih file'),
    input
  );

  uploadStrip.addEventListener('dragover', (event) => {
    event.preventDefault();
    uploadStrip.classList.add('is-dragging');
  });
  uploadStrip.addEventListener('dragleave', () => uploadStrip.classList.remove('is-dragging'));
  uploadStrip.addEventListener('drop', (event) => {
    event.preventDefault();
    uploadStrip.classList.remove('is-dragging');
    if (state.uploadBusy) return;
    uploadFiles(event.dataTransfer.files);
  });
  els.view.appendChild(uploadStrip);

  if (!documents.length) {
    els.view.appendChild(h('div', { class: 'empty-state' },
      h('div', { class: 'empty-mark' }, icon('file')),
      h('h2', { text: 'Belum ada dokumen' }),
      h('p', { text: 'Unggah AF atau gambar kerja untuk mulai meninjau sumber dan menjalankan OCR.' }),
      h('button', { type: 'button', class: 'btn btn-primary', onClick: () => input.click() },
        icon('upload'), state.auth?.cloud_mode ? 'Daftar dokumen' : 'Baca dokumen'
      )
    ));
    return;
  }

  const docList = h('div', { class: 'panel doc-list' },
    h('div', { class: 'doc-list-head' },
      h('span', { text: 'Dokumen' }),
      h('span', { class: 'spacer', style: { flex: '1' } }),
      h('span', { class: 'count-badge', text: String(documents.length) })
    ),
    h('div', { class: 'doc-items' },
      documents.map((doc) => {
        const kind = documentKind(doc);
        const active = doc.id === state.selectedDocId;
        return h('button', {
          type: 'button',
          class: 'doc-item',
          'aria-current': active ? 'true' : null,
          onClick: () => { state.selectedDocId = doc.id; state.viewerPage = null; renderView(); }
        },
          h('span', { class: 'doc-item-icon' }, icon(kind === 'image' ? 'eye' : 'file')),
          h('span', {},
            h('span', { class: 'doc-item-name', text: doc.name || 'Dokumen' }),
            h('span', { class: 'doc-item-meta' },
              h('span', { text: kind === 'pdf' ? 'PDF' : kind === 'image' ? 'Gambar' : titleCase(kind) }),
              isNum(doc.pages) ? h('span', { text: doc.pages + ' hal.' }) : null
            )
          ),
          h('span', { class: 'doc-item-status', text: active ? 'Dibuka' : '' })
        );
      })
    )
  );

  let detail;
  if (!selected) {
    detail = renderViewer(null);
  } else if (selected.role === 'af') {
    detail = h('div', { class: 'doc-detail' },
      renderDrawingInspector(selected),
      h('details', { class: 'panel doc-preview-fold' },
        h('summary', { class: 'review-fold-head' },
          h('strong', { text: 'Pratinjau PDF asli' }),
          h('span', { class: 'small muted', text: 'Dibuka hanya bila perlu' }),
          icon('chevron-down')
        ),
        renderViewer(selected)
      )
    );
  } else {
    // Drawing source is already the inspector's page image; do not stack a
    // second copy of the same page in an iframe above it.
    detail = renderDrawingInspector(selected);
  }
  els.view.appendChild(h('div', { class: 'docs-layout' }, docList, detail));
}

function renderViewer(doc) {
  if (!doc) {
    return h('div', { class: 'panel viewer' },
      h('div', { class: 'viewer-fallback', style: { margin: '40px auto' } },
        icon('file'),
        h('h3', { text: 'Pilih dokumen' }),
        h('p', { text: 'Pilih dokumen di sebelah kiri untuk melihat pratinjau aslinya.' })
      )
    );
  }
  const kind = documentKind(doc);
  const url = documentUrl(doc);
  const busy = state.extractBusy === doc.id || state.extractBusy === 'all';

  const frame = h('div', { class: 'viewer-frame', id: 'docFrame' });
  if (kind === 'pdf') {
    const targetPage = state.viewerPage && isNum(state.viewerPage) && state.selectedDocId === doc.id
      ? '#page=' + Math.max(1, Math.round(state.viewerPage)) + '&view=FitH&navpanes=0'
      : '#view=FitH&navpanes=0';
    frame.appendChild(h('iframe', {
      src: url + targetPage,
      title: 'Pratinjau PDF ' + (doc.name || ''),
      loading: 'lazy'
    }));
  } else if (kind === 'image') {
    const img = h('img', {
      src: url,
      alt: 'Pratinjau ' + (doc.name || 'dokumen'),
      loading: 'lazy'
    });
    img.addEventListener('error', () => {
      clear(frame);
      frame.appendChild(renderViewerFallback(doc, url, 'Gambar tidak dapat ditampilkan di sini.'));
    });
    frame.appendChild(img);
  } else {
    frame.appendChild(renderViewerFallback(doc, url, 'Pratinjau untuk jenis file ini belum tersedia.'));
  }

  return h('div', { class: 'panel viewer' },
    h('div', { class: 'viewer-head' },
      h('div', { class: 'viewer-title' },
        h('h2', { title: doc.name || '', text: doc.name || 'Dokumen' }),
        h('p', { text: [kind === 'pdf' ? 'PDF asli' : kind === 'image' ? 'Gambar asli' : 'Dokumen', isNum(doc.pages) ? doc.pages + ' halaman' : null].filter(Boolean).join(' · ') })
      ),
      h('span', { class: 'spacer' }),
      h('button', { type: 'button', class: 'btn btn-sm btn-secondary', disabled: busy, onClick: () => runExtraction(doc.id) },
        busy ? spinner() : icon('ocr'),
        busy ? 'Membaca…' : 'Ekstrak'
      ),
      h('a', {
        class: 'btn btn-sm btn-ghost',
        href: url,
        target: '_blank',
        rel: 'noopener',
        title: 'Buka file asli di tab baru'
      }, icon('external'), 'Buka asli')
    ),
    frame,
    h('div', { class: 'viewer-foot' },
      h('span', { text: 'Dokumen asli disajikan dari server lokal tanpa diubah.' }),
      h('span', { class: 'spacer' }),
      isNum(doc.pages) ? h('span', { text: doc.pages + ' halaman' }) : null
    )
  );
}

function renderViewerFallback(doc, url, message) {
  return h('div', { class: 'viewer-fallback' },
    icon('file'),
    h('h3', { text: 'Pratinjau tidak tersedia' }),
    h('p', { text: message }),
    h('a', { class: 'btn btn-sm btn-secondary', href: url, target: '_blank', rel: 'noopener' },
      icon('external'), 'Buka file asli'
    )
  );
}

function renderDrawingInspector(doc) {
  const role = doc.role || 'other';
  if (role === 'af') {
    return h('section', { class: 'panel drawing-panel', 'aria-labelledby': 'drawingTitle' },
      h('div', { class: 'panel-head' },
        h('h2', { id: 'drawingTitle', text: 'Breakdown Gambar' }),
        h('span', { class: 'badge badge-historical', text: 'AF · metadata' }),
        h('span', { class: 'spacer' }),
        h('span', { class: 'small muted', text: doc.name || '' })
      ),
      h('div', { class: 'panel-body' },
        h('div', { class: 'drawing-empty' },
          icon('info'),
          h('div', {},
            h('strong', { text: 'Dokumen AF dibaca sebagai metadata penawaran.' }),
            h('p', { text: 'Dokumen ini bukan jadwal pintu, jadi tidak ada pencarian kode pintu otomatis. Buka gambar kerja untuk breakdown panel dan crop OCR.' })
          )
        )
      )
    );
  }
  const d = state.drawing;
  if (d.docId !== doc.id) {
    if (d.loadingDocId !== doc.id) {
      d.loadingDocId = doc.id;
      queueMicrotask(() => openDrawing(doc.id, 1));
    }
    return h('section', { class: 'panel drawing-panel', id: 'drawingPanel' },
      h('div', { class: 'panel-head' },
        h('h2', { text: 'Breakdown Gambar' }),
        h('span', { class: 'spacer' }),
        spinner(),
        h('span', { class: 'small muted', text: 'Membaca halaman asli…' })
      )
    );
  }

  const info = d.info;
  const doorEntries = drawingDoorEntries(d);
  const pageUrl = '/api/documents/' + encodeURIComponent(doc.id) + '/page.png?page=' + encodeURIComponent(d.page) + '&width=1600';
  const pageTileUrl = info
    ? ('/api/documents/' + encodeURIComponent(doc.id) + '/tile.png?page=' + encodeURIComponent(d.page)
      + '&x0=0&y0=0&x1=' + encodeURIComponent(info.width) + '&y1=' + encodeURIComponent(info.height)
      + '&zoom=' + encodeURIComponent(d.zoom || 100))
    : pageUrl;
  const hiRes = (d.zoom || 100) > 100;
  const pageEl = h('div', { class: 'drawing-page', id: 'drawingPage' });
  const img = h('img', {
    src: hiRes ? pageTileUrl : pageUrl,
    alt: 'Halaman ' + d.page + ' dari ' + (doc.name || 'dokumen'),
    draggable: 'false'
  });
  pageEl.appendChild(img);
  const overlay = h('div', { class: 'drawing-overlay' });
  (d.regions || []).forEach((region) => {
    const box = region.bbox;
    if (!box || !info) return;
    overlay.appendChild(h('button', {
      type: 'button',
      class: 'drawing-region',
      title: (region.label || region.code || 'Panel') + ' · klik untuk OCR crop',
      style: {
        left: pct(box.x0, info.width), top: pct(box.y0, info.height),
        width: pct(box.x1 - box.x0, info.width),
        height: pct(box.y1 - box.y0, info.height)
      },
      onClick: (event) => {
        event.stopPropagation();
        selectDrawingCrop(doc, box, region.label, region.code, 'layout');
      }
    }, h('span', { class: 'drawing-region-label', text: region.code || region.label || 'Panel' })));
  });
  schedulePageObservations(d).forEach((observation) => {
    const box = observationBox(observation);
    if (!box || !info) return;
    overlay.appendChild(h('button', {
      type: 'button',
      class: 'drawing-schedule-box' + (d.scheduleSelected && d.scheduleSelected.id === observation.id ? ' is-selected' : ''),
      title: scheduleObservationTitle(observation),
      style: {
        left: pct(box.x0, info.width), top: pct(box.y0, info.height),
        width: pct(Math.max(box.x1 - box.x0, 1), info.width),
        height: pct(Math.max(box.y1 - box.y0, 1), info.height)
      },
      onClick: (event) => {
        event.stopPropagation();
        selectScheduleObservation(observation);
      }
    }, h('span', { class: 'drawing-schedule-box-label',
      text: [observation.code || '—', scheduleValueText(observation)].join(' ') })));
  });
  const focusEntry = doorEntries.find((entry) => entry.key === d.focusKey);
  const focusBox = focusBoxForEntry(focusEntry);
  if (focusBox && info && focusBox.x1 > focusBox.x0 && focusBox.y1 > focusBox.y0) {
    overlay.appendChild(h('div', {
      class: 'drawing-focus-box',
      title: (focusEntry.code || 'Pintu') + ' · area sumber yang dipilih',
      style: {
        left: pct(focusBox.x0, info.width), top: pct(focusBox.y0, info.height),
        width: pct(focusBox.x1 - focusBox.x0, info.width),
        height: pct(focusBox.y1 - focusBox.y0, info.height)
      }
    }));
  }
  const manualRect = h('div', { class: 'drawing-manual-rect', id: 'drawingManualRect', hidden: true });
  overlay.appendChild(manualRect);
  pageEl.appendChild(overlay);
  attachDrawingDrag(pageEl, doc, manualRect);
  const pageStage = h('div', { class: 'drawing-page-scroll' },
    h('div', { class: 'drawing-page-zoom', style: { width: (d.zoom || 100) + '%' } }, pageEl)
  );

  const zoomInput = h('input', {
    type: 'range', min: '60', max: '220', step: '10', value: String(d.zoom || 100),
    class: 'drawing-zoom', 'aria-label': 'Zoom halaman',
    onInput: (event) => {
      const value = Number(event.target.value) || 100;
      d.zoom = value;
      const holder = pageStage.querySelector('.drawing-page-zoom');
      if (holder) holder.style.width = value + '%';
      const label = document.getElementById('drawingZoomLabel');
      if (label) label.textContent = value + '%';
      // Above 100% the page must come from the bounded tile renderer, not a
      // CSS-upscaled 1600px thumbnail.
      if (info) {
        img.src = value > 100
          ? ('/api/documents/' + encodeURIComponent(doc.id) + '/tile.png?page=' + encodeURIComponent(d.page)
            + '&x0=0&y0=0&x1=' + encodeURIComponent(info.width) + '&y1=' + encodeURIComponent(info.height)
            + '&zoom=' + encodeURIComponent(value))
          : pageUrl;
      }
    }
  });

  const head = h('div', { class: 'panel-head drawing-head' },
    h('div', { class: 'drawing-title-wrap' },
      h('h2', { id: 'drawingTitle', text: 'Breakdown Gambar' }),
      h('span', { class: 'badge badge-info', text: doc.role === 'drawing' ? 'Gambar kerja' : 'Sumber' }),
      h('span', { class: 'small muted', text: info ? [info.pages + ' halaman', info.coordinate_space === 'pdf_points' ? 'PDF points' : 'piksel gambar'].join(' · ') : '' })
    ),
    h('span', { class: 'spacer' }),
    h('div', { class: 'drawing-page-nav' },
      h('button', {
        type: 'button', class: 'btn btn-sm btn-ghost', title: 'Halaman sebelumnya',
        disabled: d.page <= 1 || d.busy,
        onClick: () => openDrawing(doc.id, d.page - 1)
      }, icon('chevron-down', 'rotate-90')),
      h('span', { class: 'drawing-page-label', text: info ? 'Hal. ' + d.page + ' / ' + info.pages : 'Hal. —' }),
      h('button', {
        type: 'button', class: 'btn btn-sm btn-ghost', title: 'Halaman berikutnya',
        disabled: !info || d.page >= info.pages || d.busy,
        onClick: () => openDrawing(doc.id, d.page + 1)
      }, icon('chevron-right'))
    ),
    h('label', { class: 'drawing-zoom-wrap' }, icon('search'), zoomInput,
      h('span', { class: 'small muted', id: 'drawingZoomLabel', text: (d.zoom || 100) + '%' })
    ),
    h('button', {
      type: 'button', class: 'btn btn-sm btn-secondary',
      disabled: d.scanBusy || d.busy,
      title: 'Deteksi ulang panel dari posisi teks pada halaman',
      onClick: () => scanDrawing(doc)
    }, d.scanBusy ? spinner() : icon('refresh'), d.scanBusy ? 'Memindai…' : 'Deteksi panel'),
    h('button', {
      type: 'button', class: 'btn btn-sm btn-primary',
      disabled: d.scheduleBusy || d.busy || !(d.schedule && d.schedule.eligibility && d.schedule.eligibility.eligible),
      title: scheduleButtonTitle(d),
      onClick: () => runSchedule(doc)
    }, d.scheduleBusy ? spinner() : icon('layers'),
      d.scheduleBusy ? 'Menganalisis…' : 'Analisis jadwal')
  );

  if (!d.focusKey && doorEntries.length) d.focusKey = doorEntries[0].key;
  const focusedDoor = doorEntries.find((entry) => entry.key === d.focusKey) || null;

  const inspector = h('aside', { class: 'drawing-inspector', 'aria-label': 'Ringkasan pintu, pembacaan, dan bukti crop' });
  if (d.error) {
    inspector.appendChild(h('div', { class: 'notice notice-danger', role: 'alert' }, icon('alert'), h('p', { text: d.error })));
  }
  if (d.busy) {
    inspector.appendChild(h('div', { class: 'drawing-loading' }, spinner(), h('span', { text: d.selected ? 'Membaca crop…' : 'Menyiapkan halaman…' })));
  }
  inspector.appendChild(renderDrawingSummary(d, doorEntries));
  if ((d.warnings || []).length) {
    inspector.appendChild(h('div', { class: 'drawing-warnings' },
      d.warnings.map((warning) => h('p', {}, icon('info'), String(warning)))
    ));
  }
  inspector.appendChild(renderDoorList(doc, d, doorEntries));
  if (focusedDoor) {
    inspector.appendChild(renderDoorDetail(doc, d, focusedDoor));
  } else if (!d.busy) {
    inspector.appendChild(h('div', { class: 'drawing-empty' },
      icon('layers'),
      h('div', {},
        h('strong', { text: 'Belum ada pintu terbaca di halaman ini.' }),
        h('p', { text: 'Seret kotak pada halaman asli untuk crop manual. Hasil OCR tampil sebagai pembacaan yang harus diperiksa, bukan data sah.' })
      )
    ));
  }
  if (d.selected && (!focusedDoor || !focusedDoor.crop || !d.selected.crop || focusedDoor.crop.id !== d.selected.crop.id)) {
    inspector.appendChild(renderDrawingCropDetail(d));
  }
  if (d.schedule) {
    inspector.appendChild(h('details', { class: 'drawing-aux', open: Boolean(d.scheduleSelected) },
      h('summary', { text: 'Observasi jadwal · bukan nilai produksi' }),
      renderScheduleSection(d)
    ));
  }

  const body = h('div', { class: 'drawing-body' },
    h('div', { class: 'drawing-page-pane' },
      pageStage,
      h('p', { class: 'drawing-hint', text: 'Halaman asli adalah sumber: pilih pintu di daftar kanan untuk menyorot areanya, atau seret kotak untuk crop manual.' })
    ),
    inspector
  );
  return h('section', { class: 'panel drawing-panel', id: 'drawingPanel', 'aria-labelledby': 'drawingTitle' },
    head,
    body,
    h('div', { class: 'drawing-foot' },
      h('span', { class: 'small muted', text: d.convention || 'Koordinat: titik asal kiri-atas; x kanan, y bawah.' }),
      h('span', { class: 'spacer' }),
      h('span', { class: 'small muted', text: 'Crop dirender dari berkas asli; nilai produksi tidak diisi otomatis.' })
    )
  );
}

/* ------------------------------------------------------------------ */
/* Source-first door reading: list -> breakdown -> optional proof      */
/* ------------------------------------------------------------------ */

const DIMENSION_STATUS_LABELS = {
  dimension_verified: 'Terverifikasi',
  dimension_conflict: 'Konflik',
  dimension_partial: 'Sebagian',
  title_only: 'Judul saja'
};

function dimensionStatusText(panel) {
  return DIMENSION_STATUS_LABELS[String((panel && panel.status) || '')] || 'Judul saja';
}

function dimensionStatusClass(panel) {
  const status = String((panel && panel.status) || '');
  if (status === 'dimension_verified') return 'badge-approved';
  if (status === 'dimension_conflict') return 'badge-danger';
  return 'badge-historical';
}

function doorCodeKey(value) {
  return String(value || '').toUpperCase().replace(/[^A-Z0-9.]/g, '');
}

function boxFromList(value) {
  if (Array.isArray(value) && value.length === 4 && value.every(isNum)) {
    return { x0: Number(value[0]), y0: Number(value[1]), x1: Number(value[2]), y1: Number(value[3]) };
  }
  if (value && isNum(value.x0) && isNum(value.y0) && isNum(value.x1) && isNum(value.y1)) {
    return { x0: Number(value.x0), y0: Number(value.y0), x1: Number(value.x1), y1: Number(value.y1) };
  }
  return null;
}

function doorMeasureText(panel) {
  if (!panel) return '';
  const measured = [panel.measured_width_mm, panel.measured_height_mm].filter(isNum).map(fmtNum).join(' × ');
  const title = [panel.title_width_mm, panel.title_height_mm].filter(isNum).map(fmtNum).join(' × ');
  if (measured) return measured + ' mm' + (title && title !== measured ? ' · judul ' + title + ' mm' : '');
  if (title) return 'judul ' + title + ' mm';
  return 'ukuran belum terbaca';
}

function cropStatusText(crop) {
  if (!crop) return '—';
  return [
    crop.status ? humanStatus(crop.status) : null,
    crop.crop_width ? crop.crop_width + '×' + crop.crop_height + ' px' : null
  ].filter(Boolean).join(' · ') || 'crop tersimpan';
}

function cropProofUrls(entry, crop) {
  const urls = [];
  const panelUrls = (entry && entry.panel && entry.panel.crop_urls) || {};
  [['panel', 'Panel'], ['width', 'Lebar'], ['height', 'Tinggi'], ['chain', 'Rantai'], ['handle', 'Handle']]
    .forEach(([key, label]) => {
      if (panelUrls[key]) urls.push({ key, label, url: panelUrls[key] });
    });
  if (crop && crop.url) urls.push({ key: 'crop', label: 'Crop OCR', url: crop.url });
  return urls;
}

function doorSortKey(code) {
  const match = String(code || '').match(/([A-Za-z]+)\s*\.?\s*(\d+)/);
  if (!match) return 10000;
  return Number(match[2]) + (/^[Ww]$/.test(match[1]) ? 10000 : 0);
}

function drawingDoorEntries(d) {
  const panels = Array.isArray(d && d.dimensions && d.dimensions.panels) ? d.dimensions.panels : [];
  const crops = Array.isArray(d && d.crops) ? d.crops : [];
  const rows = [];
  const usedCropIds = new Set();
  panels.forEach((panel, index) => {
    const key = doorCodeKey(panel.code);
    const crop = (key && crops.find((entry) => doorCodeKey(entry.code) === key)) || null;
    if (crop) usedCropIds.add(crop.id);
    rows.push({ key: 'panel:' + (panel.code || index), code: panel.code || 'Tanpa kode', panel, crop });
  });
  crops.forEach((crop) => {
    if (usedCropIds.has(crop.id)) return;
    rows.push({ key: 'crop:' + crop.id, code: crop.code || crop.label || 'Crop', panel: null, crop });
  });
  return rows.sort((a, b) => doorSortKey(a.code) - doorSortKey(b.code)
    || String(a.code).localeCompare(String(b.code), 'id', { numeric: true }));
}

function renderDrawingSummary(d, entries) {
  const panels = entries.filter((entry) => entry.panel).map((entry) => entry.panel);
  const verified = panels.filter((panel) => panel.status === 'dimension_verified').length;
  const codes = new Set(entries.map((entry) => entry.code).filter(Boolean));
  const doorCount = entries.length;
  const cropCount = entries.filter((entry) => entry.crop).length;
  const regionCount = (d.regions || []).length;
  const method = d.dimensions && d.dimensions.method === 'native_pdf_text_bbox'
    ? 'teks PDF asli (bbox kata)' : 'pembacaan halaman';
  // "0 pintu" here used to mean "0 panels verified" while ten door rows were
  // listed. Count door rows and panel verification separately, never as zero
  // doors when rows exist.
  return h('div', { class: 'drawing-source-summary' },
    h('div', { class: 'drawing-source-counts' },
      h('strong', { text: doorCount + ' baris pintu' + (codes.size && codes.size !== doorCount ? ' · ' + codes.size + ' kode' : '') + ' di halaman ini' }),
      h('div', { class: 'drawing-summary-metrics small muted' }, [
        verified + '/' + doorCount + ' terverifikasi garis ukur',
        panels.length ? panels.length + ' panel terdeteksi' : 'batas panel perkiraan',
        cropCount ? cropCount + ' crop OCR tersimpan' : 'belum ada crop OCR',
        regionCount ? regionCount + ' region panel' : null,
        'hal. ' + d.page + (d.info && d.info.pages ? ' / ' + d.info.pages : '')
      ].filter(Boolean).map(text => h('span', { class: 'drawing-summary-metric', text })))
    ),
    h('span', { class: 'badge badge-quiet', title: 'Metode pembacaan halaman', text: method }),
    h('p', { class: 'drawing-summary-note', text: 'Terverifikasi berarti angka garis ukur cocok dengan judul; ini bukan ukuran produksi. Bukti gambar hanya dibuka bila diminta.' })
  );
}

function renderDoorList(doc, d, entries) {
  const section = h('div', { class: 'drawing-doors' },
    h('div', { class: 'drawing-section-head' },
      h('strong', { text: 'Daftar pintu' }),
      h('span', { class: 'small muted', text: entries.length ? entries.length + ' baris' : 'kosong' })
    )
  );
  if (!entries.length) {
    section.appendChild(h('div', { class: 'drawing-empty small' },
      h('div', {},
        h('strong', { text: 'Tidak ada pintu dengan kode + ukuran di halaman ini.' }),
        h('p', { text: 'Gunakan crop manual bila kode pintu hanya terbaca sebagai teks bebas.' })
      )
    ));
    return section;
  }
  section.appendChild(h('div', { class: 'drawing-door-list' },
    entries.map((entry) => {
      const active = entry.key === d.focusKey;
      const statusNode = entry.panel
        ? h('span', { class: 'badge ' + dimensionStatusClass(entry.panel), text: dimensionStatusText(entry.panel) })
        : h('span', { class: 'badge ' + badgeClass(entry.crop && entry.crop.status), text: humanStatus(entry.crop && entry.crop.status) });
      return h('button', {
        type: 'button',
        class: 'drawing-door-row' + (active ? ' is-active' : ''),
        'aria-current': active ? 'true' : null,
        title: 'Tampilkan rincian ' + entry.code,
        onClick: () => selectDoorEntry(entry.key)
      },
        h('span', { class: 'drawing-door-code', text: entry.code }),
        h('span', { class: 'drawing-door-measure', text: entry.panel ? doorMeasureText(entry.panel) : cropStatusText(entry.crop) }),
        entry.crop ? h('span', { class: 'drawing-door-flag', text: 'crop' }) : null,
        statusNode
      );
    })
  ));
  section.appendChild(h('p', { class: 'drawing-hint', text: 'Baris dipilih tanpa memanggil OCR. Rincian tampil sebelum bukti gambar.' }));
  return section;
}

function renderDoorDetail(doc, d, entry) {
  const panel = entry.panel;
  const crop = entry.crop;
  const rows = [];
  if (panel) {
    const measured = [panel.measured_width_mm, panel.measured_height_mm].filter(isNum).map(fmtNum).join(' × ');
    const title = [panel.title_width_mm, panel.title_height_mm].filter(isNum).map(fmtNum).join(' × ');
    rows.push(['Garis ukur', measured ? measured + ' mm' : 'belum terbaca']);
    rows.push(['Judul', title ? title + ' mm' : '—']);
    if (panel.chain && panel.chain.formula) {
      rows.push(['Rantai tinggi', panel.chain.formula + (panel.chain.verified ? ' = tinggi keseluruhan' : '')]);
    }
    if (panel.handle_evidence && isNum(panel.handle_evidence.value_mm)) {
      rows.push(['Label handle', fmtNum(panel.handle_evidence.value_mm) + ' mm · level handle, bukan tinggi']);
    }
    rows.push(['Metode', d.dimensions && d.dimensions.method === 'native_pdf_text_bbox'
      ? 'teks PDF asli (bbox kata)' : String((d.dimensions && d.dimensions.method) || '—')]);
  }
  if (crop) rows.push(['Crop OCR', cropStatusText(crop)]);
  rows.push(['Halaman', String(d.page)]);

  const detail = h('div', { class: 'drawing-door-detail', id: 'drawingDoorDetail' },
    h('div', { class: 'drawing-door-detail-head' },
      h('div', {},
        h('strong', { text: entry.code }),
        h('div', { class: 'small muted', text: [panel && panel.title_text ? panel.title_text : null,
          panel && panel.dimension_basis === 'drawing_dimension_lines' ? 'dari garis dimensi gambar' : null].filter(Boolean).join(' · ') })
      ),
      h('span', { class: 'spacer' }),
      panel
        ? h('span', { class: 'badge ' + dimensionStatusClass(panel), text: dimensionStatusText(panel) })
        : statusBadge(crop.status, humanStatus(crop.status))
    ),
    h('dl', { class: 'drawing-read-grid' },
      rows.map(([label, value]) => h('div', {}, h('dt', { text: label }), h('dd', { text: value })))
    )
  );
  if (panel && panel.note) {
    detail.appendChild(h('p', { class: 'drawing-door-note', text: panel.note }));
  }
  if (crop) detail.appendChild(renderCropReading(d, cropReadingFromCrop(crop)));
  const urls = cropProofUrls(entry, crop);
  const proof = urls.length ? renderProofDetails(entry, urls, crop) : h('p', { class: 'drawing-hint', text: 'Tidak ada crop bukti untuk pintu ini; nilai di atas berasal dari teks halaman asli.' });
  detail.appendChild(proof);
  return detail;
}

function cropReadingFromCrop(crop) {
  return {
    crop,
    text: crop.ocr_text || '',
    candidates: Array.isArray(crop.candidates) ? crop.candidates : [],
    observations: Array.isArray(crop.observations) ? crop.observations : [],
    patterns: Array.isArray(crop.patterns) ? crop.patterns : [],
    warnings: Array.isArray(crop.warnings) ? crop.warnings : [],
    status: crop.status,
    reading_state: crop.reading_state,
    method: crop.method
  };
}

function renderProofDetails(entry, urls, crop) {
  const tabs = h('div', { class: 'drawing-proof-tabs' });
  const img = h('img', { class: 'drawing-proof-img', alt: 'Bukti potongan gambar ' + entry.code, 'data-src': urls[0].url, hidden: true, loading: 'lazy' });
  const caption = h('figcaption', { class: 'drawing-hint', text: '' });
  const meta = h('p', { class: 'drawing-hint', text: urls.length > 1
    ? 'Satu region ditampilkan pada satu waktu; pilih tab untuk mengganti potongan.'
    : 'Potongan dirender dari halaman asli.' });
  const figure = h('figure', { class: 'drawing-proof-figure' }, img, caption);
  const details = h('details', { class: 'drawing-proof' },
    h('summary', { text: 'Bukti gambar ' + entry.code + ' (' + urls.length + ')' }),
    tabs,
    figure,
    meta
  );
  const show = (item) => {
    img.src = item.url;
    img.dataset.src = item.url;
    img.hidden = false;
    caption.textContent = item.label + ' · halaman ' + ((crop && crop.page) || state.drawing.page);
    Array.from(tabs.children).forEach((button) => {
      button.setAttribute('aria-pressed', button.dataset.key === item.key ? 'true' : 'false');
    });
  };
  urls.forEach((item, index) => {
    tabs.appendChild(h('button', {
      type: 'button',
      class: 'drawing-proof-tab',
      dataset: { key: item.key },
      'aria-pressed': index === 0 ? 'true' : 'false',
      onClick: () => show(item)
    }, item.label));
  });
  details.addEventListener('toggle', () => {
    if (!details.open) return;
    const src = img.getAttribute('src');
    if (!src) show(urls[0]);
  });
  return details;
}

function cropFieldButton(d, field) {
  const value = field.value;
  const shown = value === null || value === undefined || value === ''
    ? '—'
    : (field.unit === 'mm' ? fmtNum(value) + ' mm' : String(value) + (field.unit ? ' ' + field.unit : ''));
  const enabled = Boolean(field.bbox);
  return h('button', {
    type: 'button',
    class: 'drawing-field-row' + (enabled ? ' has-source' : ''),
    disabled: !enabled,
    title: enabled
      ? 'Tampilkan kotak sumber OCR: ' + field.bbox.map((n) => fmtNum(n, 2)).join(', ')
      : 'Tidak ada kotak OCR untuk field ini; jangan dianggap sudah terbukti posisinya.',
    onClick: () => {
      if (!field.bbox) return;
      d.highlight = field.bbox;
      d.highlightLabel = field.label + ' · ' + (field.excerpt || '');
      renderView();
    }
  },
    h('span', { class: 'drawing-field-label', text: field.label || field.field }),
    h('span', { class: 'drawing-field-value', text: shown }),
    h('span', { class: 'drawing-field-meta', text: [field.interpretation || 'unknown', methodLabel(field.method), field.status === 'explicit' ? 'eksplisit' : 'kosong'].join(' · ') }),
    field.has_bbox ? h('span', { class: 'drawing-field-source', text: 'kotak sumber' }) : h('span', { class: 'drawing-field-source muted', text: 'tanpa kotak' }),
    h('span', { class: 'drawing-field-excerpt', text: field.excerpt ? '“' + String(field.excerpt).slice(0, 140) + '”' : 'Tidak ada kutipan sumber.' })
  );
}

function renderCropReading(d, result) {
  const candidates = Array.isArray(result.candidates) ? result.candidates : [];
  const observations = Array.isArray(result.observations) ? result.observations : [];
  const patterns = Array.isArray(result.patterns) ? result.patterns : [];
  const wrap = h('div', { class: 'drawing-reading' });
  if (candidates.length) {
    wrap.appendChild(h('div', { class: 'drawing-section-head' },
      h('strong', { text: 'Pembacaan OCR' }),
      h('span', { class: 'small muted', text: candidates.length + ' kandidat' })
    ));
    candidates.forEach((candidate, index) => {
      wrap.appendChild(h('div', { class: 'drawing-door' },
        h('div', { class: 'drawing-door-head' },
          h('strong', { text: candidate.code || 'Tanpa kode' }),
          h('span', { class: 'small muted', text: [
            isNum(candidate.quantity) ? fmtNum(candidate.quantity) + ' ' + (candidate.quantity_unit || 'unit') : 'jumlah —',
            isNum(candidate.width_mm) && isNum(candidate.height_mm) ? fmtNum(candidate.width_mm) + ' × ' + fmtNum(candidate.height_mm) + ' mm' : 'ukuran —'
          ].join(' · ') }),
          h('span', { class: 'spacer' }),
          h('span', { class: 'badge ' + (candidate.width_mm && candidate.height_mm ? 'badge-approved' : 'badge-open'), text: candidate.width_mm && candidate.height_mm ? 'Ukuran terbaca' : 'Parsial' })
        ),
        h('div', { class: 'drawing-fields' }, (candidate.fields || []).map((field) => cropFieldButton(d, field))),
        candidate.evidence && candidate.evidence.excerpt ? h('details', { class: 'drawing-excerpt' },
          h('summary', { text: 'Teks bukti untuk ' + (candidate.code || 'kandidat ' + (index + 1)) }),
          h('pre', { text: candidate.evidence.excerpt })
        ) : null
      ));
    });
  } else {
    wrap.appendChild(h('p', { class: 'drawing-reading-empty', text: 'Crop ini tidak memuat kode + ukuran eksplisit. Angka yang terlihat tetap observasi, bukan lebar/tinggi pintu.' }));
  }
  if (patterns.length) {
    wrap.appendChild(h('div', { class: 'drawing-pattern' },
      patterns.map((pattern) => h('button', {
        type: 'button', class: 'drawing-pattern-row',
        title: pattern.note || '',
        onClick: () => { d.highlight = pattern.bbox; d.highlightLabel = pattern.text; renderView(); }
      },
        h('strong', { text: pattern.text }),
        h('span', { text: pattern.interpretation || 'observasi' }),
        h('span', { class: 'small muted', text: pattern.note || '' })
      ))
    ));
  }
  if (observations.length) {
    wrap.appendChild(h('details', { class: 'drawing-text' },
      h('summary', { text: 'Angka terbaca, belum ditetapkan (' + observations.length + ')' }),
      h('div', { class: 'drawing-chips' },
        observations.slice(0, 24).map((observation) => h('button', {
          type: 'button', class: 'drawing-chip', title: observation.note || '',
          onClick: () => { d.highlight = observation.bbox; d.highlightLabel = observation.line || observation.text; renderView(); }
        }, observation.text, h('span', { class: 'small muted', text: ' ' + (observation.unit || '') })))
      )
    ));
  }
  if ((result.warnings || []).length) {
    wrap.appendChild(h('div', { class: 'drawing-warnings' },
      result.warnings.map((warning) => h('p', {}, icon('info'), String(warning)))
    ));
  }
  wrap.appendChild(h('details', { class: 'drawing-text' },
    h('summary', { text: 'Teks OCR penuh (' + String(result.text || '').length + ' karakter)' }),
    h('pre', { text: result.text || 'Tidak ada teks terbaca.' })
  ));
  return wrap;
}

function selectDoorEntry(key) {
  const d = state.drawing;
  if (!key) return;
  d.focusKey = key;
  d.highlight = null;
  renderView();
  requestAnimationFrame(() => {
    const stage = document.querySelector('.drawing-page-scroll');
    const box = document.querySelector('.drawing-focus-box');
    if (!stage || !box) return;
    const stageBox = stage.getBoundingClientRect();
    const target = box.getBoundingClientRect();
    if (!target.width && !target.height) return;
    stage.scrollLeft += (target.left - stageBox.left) - (stageBox.width - target.width) / 2;
    stage.scrollTop += (target.top - stageBox.top) - (stageBox.height - target.height) / 2;
  });
}

function focusBoxForEntry(entry) {
  if (!entry) return null;
  if (entry.panel) {
    const crops = entry.panel.crops || {};
    return boxFromList(crops.panel) || boxFromList(entry.panel.title_bbox);
  }
  return boxFromList(entry.crop && entry.crop.bbox);
}


function pct(value, total) {
  if (!isNum(value) || !isNum(total) || total <= 0) return '0%';
  return Math.max(0, Math.min(100, (value / total) * 100)) + '%';
}

function revealDrawingResult() {
  requestAnimationFrame(() => {
    const panel = document.querySelector('.drawing-inspector');
    const result = panel && panel.querySelector('.drawing-result');
    if (!panel || !result) return;
    const top = result.getBoundingClientRect().top - panel.getBoundingClientRect().top + panel.scrollTop;
    panel.scrollTop = Math.max(0, top - 8);
  });
}

async function openDrawing(docId, page) {
  const d = state.drawing;
  d.docId = docId;
  d.loadingDocId = null;
  d.page = page || 1;
  d.info = null;
  d.regions = [];
  d.crops = [];
  d.selected = null;
  d.schedule = null;
  d.dimensions = null;
  d.scheduleSelected = null;
  d.highlight = null;
  d.focusKey = null;
  d.error = null;
  d.warnings = [];
  d.busy = true;
  renderView();
  try {
    const data = await api.getDrawingPage(docId, d.page);
    if (d.docId !== docId) return;
    d.info = data.page;
    d.regions = Array.isArray(data.regions) ? data.regions : [];
    d.crops = Array.isArray(data.crops) ? data.crops : [];
    d.dimensions = data.dimensions || null;
    d.schedule = data.schedule || null;
    d.warnings = Array.isArray(data.warnings) ? data.warnings : [];
    d.convention = data.coordinate_convention || null;
    const entries = drawingDoorEntries(d);
    d.focusKey = entries.length ? entries[0].key : null;
    if (data.role === 'af') {
      d.warnings.push('Dokumen ini dikenali sebagai AF; breakdown pintu tidak dijalankan.');
      d.regions = [];
    }
  } catch (error) {
    if (d.docId === docId) d.error = error.message;
  } finally {
    if (d.docId === docId) {
      d.busy = false;
      renderView();
    }
  }
}

async function scanDrawing(doc) {
  const d = state.drawing;
  if (d.scanBusy) return;
  d.scanBusy = true;
  d.error = null;
  renderView();
  try {
    const data = await api.scanDrawing(doc.id, d.page);
    d.info = data.page;
    d.regions = Array.isArray(data.regions) ? data.regions : [];
    d.crops = Array.isArray(data.crops) ? data.crops : [];
    d.schedule = data.schedule || d.schedule;
    d.warnings = Array.isArray(data.warnings) ? data.warnings : [];
    d.convention = data.coordinate_convention || d.convention;
    toast(d.regions.length ? d.regions.length + ' panel terdeteksi dari tata letak teks.' : 'Tidak ada panel terdeteksi; pilih crop manual.', d.regions.length ? 'info' : 'error');
  } catch (error) {
    d.error = error.message;
    toast('Deteksi panel gagal: ' + error.message, 'error');
  } finally {
    d.scanBusy = false;
    renderView();
  }
}

async function selectDrawingCrop(doc, bbox, label, code, method) {
  const d = state.drawing;
  if (!bbox || d.busy || !d.info) return;
  d.busy = true;
  d.error = null;
  d.highlight = null;
  let created = false;
  renderView();
  try {
    const data = await api.cropDrawing(doc.id, {
      page: d.page, bbox, label: label || null, code: code || null, method: method || 'manual'
    });
    d.selected = data;
    created = true;
    if (data.crop) d.crops = [data.crop, ...(d.crops || []).filter((crop) => crop.id !== data.crop.id)];
    const match = drawingDoorEntries(d).find((entry) => doorCodeKey(data.crop && data.crop.code)
      && doorCodeKey(entry.code) === doorCodeKey(data.crop.code));
    if (match) d.focusKey = match.key;
  } catch (error) {
    d.error = error.message;
    toast('Crop gagal dibaca: ' + error.message, 'error');
  } finally {
    d.busy = false;
    renderView();
    if (created) revealDrawingResult();
  }
}

function loadSavedCrop(doc, crop) {
  const d = state.drawing;
  if (!crop) return;
  d.selected = {
    crop,
    text: crop.ocr_text || '',
    candidates: crop.candidates || [],
    observations: crop.observations || [],
    patterns: crop.patterns || [],
    warnings: crop.warnings || [],
    status: crop.status,
    reading_state: crop.reading_state,
    method: crop.method,
    ocr_available: (crop.observations || []).length > 0
  };
  d.highlight = null;
  renderView();
  revealDrawingResult();
}

function attachDrawingDrag(pageEl, doc, manualRect) {
  let start = null;
  let active = false;
  pageEl.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || event.target.closest('.drawing-region')) return;
    const rect = pageEl.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    start = {
      clientX: event.clientX, clientY: event.clientY,
      x: (event.clientX - rect.left) / rect.width,
      y: (event.clientY - rect.top) / rect.height
    };
    active = false;
    try { pageEl.setPointerCapture(event.pointerId); } catch (_) { /* ignore */ }
  });
  pageEl.addEventListener('pointermove', (event) => {
    if (!start) return;
    const rect = pageEl.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const x = (event.clientX - rect.left) / rect.width;
    const y = (event.clientY - rect.top) / rect.height;
    if (Math.abs(event.clientX - start.clientX) + Math.abs(event.clientY - start.clientY) > 6) active = true;
    if (!active) return;
    const left = Math.max(0, Math.min(start.x, x));
    const top = Math.max(0, Math.min(start.y, y));
    const right = Math.max(0.001, Math.min(1, Math.max(start.x, x)));
    const bottom = Math.max(0.001, Math.min(1, Math.max(start.y, y)));
    manualRect.hidden = false;
    manualRect.style.left = left * 100 + '%';
    manualRect.style.top = top * 100 + '%';
    manualRect.style.width = (right - left) * 100 + '%';
    manualRect.style.height = (bottom - top) * 100 + '%';
  });
  const finish = (event) => {
    if (!start) return;
    const began = start;
    start = null;
    manualRect.hidden = true;
    if (!active) return;
    const rect = pageEl.getBoundingClientRect();
    if (!rect.width || !rect.height || !state.drawing.info) return;
    const x = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    const y = Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height));
    const left = Math.min(began.x, x);
    const top = Math.min(began.y, y);
    const right = Math.max(began.x, x);
    const bottom = Math.max(began.y, y);
    if (right - left < 0.015 || bottom - top < 0.015) return;
    const info = state.drawing.info;
    selectDrawingCrop(doc, {
      x0: left * info.width, y0: top * info.height,
      x1: right * info.width, y1: bottom * info.height,
      unit: info.unit
    }, 'Crop manual', null, 'manual');
  };
  pageEl.addEventListener('pointerup', finish);
  pageEl.addEventListener('pointercancel', () => { start = null; manualRect.hidden = true; });
}

function schedulePageObservations(d) {
  const schedule = d.schedule || {};
  return (schedule.observations || []).filter((observation) =>
    isNum(observation.page) && Number(observation.page) === Number(d.page)
    && ['width', 'window_width'].includes(observation.kind));
}

function observationBox(observation) {
  const box = observation && observation.bbox;
  if (Array.isArray(box) && box.length === 4) {
    return { x0: Number(box[0]), y0: Number(box[1]), x1: Number(box[2]), y1: Number(box[3]) };
  }
  if (box && isNum(box.x0) && isNum(box.y0) && isNum(box.x1) && isNum(box.y1)) return box;
  return null;
}

function scheduleKindLabel(kind) {
  return ({
    width: 'Lebar', window_width: 'Lebar jendela', level: 'Level',
    quantity: 'Jumlah'
  })[kind] || titleCase(kind || 'observasi');
}

function scheduleValueText(observation) {
  if (!observation) return '—';
  if (observation.kind === 'level') return observation.level_text || '—';
  if (!isNum(observation.value_mm)) return '—';
  return fmtNum(observation.value_mm) + (observation.unit ? ' ' + observation.unit : '');
}

function scheduleObservationTitle(observation) {
  return [
    (observation.code || 'tanpa kode'),
    scheduleKindLabel(observation.kind),
    scheduleValueText(observation),
    'review manusia wajib'
  ].join(' · ');
}

function scheduleButtonTitle(d) {
  const eligibility = (d.schedule && d.schedule.eligibility) || {};
  if (eligibility.eligible) {
    return 'Jalankan probe terbatas pada PDF asli untuk halaman ini. Hasil hanya observasi, bukan nilai produksi.';
  }
  return (eligibility.reasons || ['Dokumen ini tidak berbentuk jadwal yang didukung.']).join(' ');
}

function selectScheduleObservation(observation) {
  const d = state.drawing;
  d.scheduleSelected = observation;
  d.highlight = null;
  renderView();
}

async function runSchedule(doc) {
  const d = state.drawing;
  if (d.scheduleBusy) return;
  d.scheduleBusy = true;
  d.error = null;
  renderView();
  try {
    const data = await api.runSchedule(doc.id, { pages: [d.page] });
    d.schedule = {
      eligibility: data.eligibility,
      run: data.run,
      observations: Array.isArray(data.observations) ? data.observations : [],
      warnings: data.warnings || [],
      caveats: (d.schedule && d.schedule.caveats) || []
    };
    d.scheduleSelected = null;
    const run = data.run || {};
    toast(
      (run.width_count || 0) + ' lebar terbaca · ' + (run.level_count || 0) + ' level · perlu review manusia',
      run.status === 'completed' ? 'info' : 'error'
    );
  } catch (error) {
    d.error = error.message;
    toast('Analisis jadwal gagal: ' + error.message, 'error');
  } finally {
    d.scheduleBusy = false;
    renderView();
  }
}

function renderScheduleSection(d) {
  const schedule = d.schedule || {};
  const eligibility = schedule.eligibility || {};
  const run = schedule.run || null;
  const observations = Array.isArray(schedule.observations) ? schedule.observations : [];
  const pageObservations = observations.filter((item) => Number(item.page) === Number(d.page));
  const section = h('div', { class: 'drawing-schedule' },
    h('div', { class: 'drawing-section-head' },
      h('strong', { text: 'Observasi jadwal (bukan nilai produksi)' }),
      h('span', { class: 'badge ' + (eligibility.eligible ? 'badge-open' : 'badge-historical'),
        text: eligibility.eligible ? 'PDF jadwal' : 'tidak didukung' })
    )
  );
  if (!eligibility.eligible) {
    section.appendChild(h('div', { class: 'drawing-empty small' },
      h('div', {},
        h('strong', { text: 'Analisis jadwal tidak dijalankan.' }),
        h('p', { text: (eligibility.reasons || []).join(' ') || 'Bentuk jadwal TYPE tidak ditemukan.' })
      )
    ));
    return section;
  }
  section.appendChild(h('p', { class: 'drawing-schedule-scope',
    text: 'Lebar = bukaan/kusen, batas bukaan-vs-kusen UNKNOWN. H.+x.xxx = level elevasi, bukan tinggi. Kode W = jendela. Tidak ada harga.' }));
  if (!run) {
    section.appendChild(h('div', { class: 'drawing-empty small' },
      h('div', {},
        h('strong', { text: 'Belum ada analisis untuk dokumen ini.' }),
        h('p', { text: 'Tombol “Analisis jadwal” menjalankan probe terbatas pada halaman ini dari PDF asli. Hasil disimpan sebagai observasi review.' })
      )
    ));
    return section;
  }
  section.appendChild(h('div', { class: 'drawing-schedule-meta' },
    h('span', {}, 'Status: ', h('strong', { text: humanStatus(run.status) })),
    h('span', {}, 'Lebar: ', h('strong', { text: String(run.width_count || 0) })),
    h('span', {}, 'Level: ', h('strong', { text: String(run.level_count || 0) })),
    h('span', {}, 'Sel gabungan: ', h('strong', { text: String(run.shared_cell_count || 0) })),
    h('span', {}, 'Halaman: ', h('strong', { text: (run.pages || []).join(', ') || '—' }))
  ));
  if (isNum(run.unit_total_single_type_cells) || isNum(run.unit_total_all_type_cells)) {
    section.appendChild(h('p', { class: 'drawing-schedule-scope',
      text: 'Header TYPE: ' + (isNum(run.unit_total_single_type_cells) ? run.unit_total_single_type_cells : '—')
        + ' unit pada sel tipe tunggal; ' + (isNum(run.unit_total_all_type_cells) ? run.unit_total_all_type_cells : '—')
        + ' unit bila sel gabungan ikut dihitung. Angka ini bukan cakupan AF dan tidak dijumlahkan otomatis.' }));
  }
  if (isNum(run.af_quantity)) {
    section.appendChild(h('p', { class: 'drawing-schedule-scope',
      text: 'AF menyebut ' + run.af_quantity + ' unit. Rekonsiliasi AF vs gambar belum otomatis; jangan memakai salah satunya sebagai pengali.' }));
  }
  const runWarnings = (schedule.warnings || (run && run.warnings) || []).filter((warning) => typeof warning === 'string');
  if (runWarnings.length) {
    section.appendChild(h('details', { class: 'drawing-text' },
      h('summary', { text: 'Catatan probe (' + runWarnings.length + ')' }),
      h('ul', { class: 'drawing-schedule-warnings' },
        runWarnings.map((warning) => h('li', { text: warning })))));
  }
  if (d.scheduleSelected) {
    section.appendChild(renderScheduleDetail(d, d.scheduleSelected));
  }
  const widths = pageObservations
    .filter((item) => ['width', 'window_width'].includes(item.kind))
    .sort((a, b) => codeSortKey(a.code) - codeSortKey(b.code) || String(a.cell).localeCompare(String(b.cell)));
  const quantities = pageObservations.filter((item) => item.kind === 'quantity');
  const levels = pageObservations.filter((item) => item.kind === 'level');
  if (!widths.length) {
    section.appendChild(h('div', { class: 'drawing-empty small' },
      h('div', {}, h('strong', { text: 'Tidak ada observasi pada halaman ini.' }),
        h('p', { text: 'Jalankan analisis untuk halaman ini; hasil halaman lain tetap tersimpan.' }))
    ));
    return section;
  }
  section.appendChild(h('div', { class: 'drawing-schedule-list' },
    widths.map((width) => {
      const code = width.code || '—';
      const level = levels.find((item) => item.code === code && item.cell === width.cell);
      const quantity = quantities.filter((item) => item.code === code && item.cell === width.cell);
      return h('button', {
        type: 'button',
        class: 'drawing-schedule-row' + (d.scheduleSelected && d.scheduleSelected.id === width.id ? ' is-selected' : ''),
        title: scheduleObservationTitle(width),
        onClick: () => selectScheduleObservation(width)
      },
        h('span', { class: 'drawing-schedule-code', text: code + (width.category === 'window' ? ' · jendela' : '') }),
        h('span', { class: 'drawing-schedule-value', text: scheduleValueText(width) }),
        h('span', { class: 'drawing-schedule-detail-text', text: [
          level ? level.level_text : 'level —',
          'sel ' + (width.cell || '—'),
          quantity.length ? 'qty ' + quantity.map((item) => item.code + '=' + item.value_mm).join(', ') : 'qty —',
          width.shared_cell ? 'sel gabungan' : null,
          width.scope === 'opening_or_frame_unknown' ? 'bukaan/kusen ?' : null
        ].filter(Boolean).join(' · ') }),
        h('span', { class: 'badge ' + (width.status === 'needs_review' ? 'badge-open' : 'badge-historical'),
          text: width.status === 'needs_review' ? 'review' : humanStatus(width.status) })
      );
    })
  ));
  return section;
}

function codeSortKey(code) {
  const match = String(code || '').match(/([A-Za-z]+)(\d+)/);
  if (!match) return 9999;
  return Number(match[2]) + (match[1].toUpperCase() === 'W' ? 1000 : 0);
}

function renderScheduleDetail(d, observation) {
  const box = observationBox(observation);
  const detail = h('div', { class: 'drawing-schedule-selected' },
    h('div', { class: 'drawing-section-head' },
      h('strong', { text: (observation.code || 'Tanpa kode') + ' · ' + scheduleKindLabel(observation.kind) }),
      h('span', { class: 'badge badge-open', text: 'perlu review' })
    )
  );
  if (observation.crop_url) {
    detail.appendChild(h('img', { class: 'drawing-schedule-crop', src: observation.crop_url,
      alt: 'Crop sumber ' + (observation.code || ''), draggable: 'false' }));
  }
  const rows = [
    ['Nilai', scheduleValueText(observation)],
    ['Lingkup', observation.scope === 'opening_or_frame_unknown'
      ? 'bukaan/kusen — belum dibedakan (UNKNOWN)' : (observation.scope || '—')],
    ['Metode', methodLabel(observation.method)],
    ['OCR conf', isNum(observation.ocr_conf) ? fmtNum(observation.ocr_conf, 1) + ' (Tesseract TSV)' : 'tidak ada — bukan OCR / tidak terbaca'],
    ['Halaman', String(observation.page)],
    ['Sel', observation.cell || '—'],
    ['Bbox', box ? [box.x0, box.y0, box.x1, box.y1].map((n) => fmtNum(n, 1)).join(', ') : 'tidak ada kotak sumber']
  ];
  detail.appendChild(h('dl', { class: 'drawing-schedule-rows' },
    rows.map(([label, value]) => h('div', {}, h('dt', { text: label }), h('dd', { text: value })))
  ));
  detail.appendChild(h('p', { class: 'drawing-schedule-note', text: observation.note || '' }));
  if ((observation.flags || []).length) {
    detail.appendChild(h('details', { class: 'drawing-text' },
      h('summary', { text: 'Flag sumber (' + observation.flags.length + ')' }),
      h('pre', { text: observation.flags.join('\n') })
    ));
  }
  return detail;
}

function renderDrawingCropDetail(d) {
  const result = d.selected;
  const crop = result.crop || {};
  const bbox = boxFromList(crop.bbox) || {};
  const view = h('div', { class: 'drawing-crop-view' });
  if (crop.url) {
    const img = h('img', {
      src: crop.url + '?t=' + encodeURIComponent(crop.created_at || Date.now()),
      alt: 'Crop ' + (crop.code || crop.label || ''),
      draggable: 'false', loading: 'lazy'
    });
    view.appendChild(img);
    if (d.highlight && bbox.x1 > bbox.x0 && bbox.y1 > bbox.y0) {
      const box = Array.isArray(d.highlight) ? boxFromList(d.highlight) : d.highlight;
      view.appendChild(h('div', {
        class: 'drawing-highlight',
        title: d.highlightLabel || 'Kotak sumber OCR',
        style: {
          left: pct(box.x0 - bbox.x0, bbox.x1 - bbox.x0),
          top: pct(box.y0 - bbox.y0, bbox.y1 - bbox.y0),
          width: pct(box.x1 - box.x0, bbox.x1 - bbox.x0),
          height: pct(box.y1 - box.y0, bbox.y1 - bbox.y0)
        }
      }));
    }
  }

  const inspectorHead = h('div', { class: 'drawing-inspector-head' },
    h('div', {},
      h('strong', { text: crop.code || crop.label || 'Crop' }),
      h('div', { class: 'small muted', text: [
        'Halaman ' + (crop.page || d.page),
        methodLabel(result.method || crop.method),
        crop.crop_width ? crop.crop_width + '×' + crop.crop_height + ' px' : null,
        bbox.x0 !== undefined ? 'x ' + fmtNum(bbox.x0, 1) + '–' + fmtNum(bbox.x1, 1) : null
      ].filter(Boolean).join(' · ') })
    ),
    h('span', { class: 'spacer' }),
    statusBadge(result.status || crop.status, humanStatus(result.status || crop.status))
  );

  const figure = h('figure', { class: 'drawing-proof-figure' }, view);
  const proof = h('details', { class: 'drawing-proof' },
    h('summary', { text: 'Bukti crop ' + (crop.code || crop.label || '') + ' · ' + (crop.crop_width ? crop.crop_width + '×' + crop.crop_height + ' px' : 'gambar') }),
    figure,
    h('p', { class: 'drawing-hint', text: 'Crop dirender dari halaman asli. Kotak sumber hanya tampil bila OCR memberi koordinat.' })
  );

  return h('div', { class: 'drawing-result' },
    inspectorHead,
    renderCropReading(d, result),
    proof
  );
}

function methodLabel(method) {
  const key = String(method || '').toLowerCase();
  const labels = {
    ocr_tsv: 'OCR + kotak kata',
    ocr_tsv_arithmetic: 'Aritmetika OCR',
    ocr_text: 'OCR teks',
    pdftotext: 'Teks PDF',
    tesseract: 'Tesseract',
    layout: 'Tata letak teks',
    manual: 'Crop manual',
    text_band: 'Kelompok teks'
  };
  return labels[key] || titleCase(method || '—');
}

function renderExtractionResult(result) {
  const data = result.data || {};
  const added = Array.isArray(data.added) ? data.added : [];
  const skipped = isNum(data.skipped_duplicates) ? data.skipped_duplicates : 0;
  const warnings = (Array.isArray(data.warnings) ? data.warnings : []).map(warningText).filter(Boolean);
  const docResults = Array.isArray(data.documents) ? data.documents : [];
  const status = data.status || (warnings.length ? 'partial' : 'ok');
  const batch = data.batch || {};
  const summary = data.summary || {};
  const sourceDoc = (state.project.documents || []).find((doc) => doc.id === result.docId);
  const partialCount = added.filter((entry) => entry.reading_state === 'partial').length;

  return h('section', { class: 'panel extract-panel', 'aria-labelledby': 'extractResultTitle' },
    h('div', { class: 'panel-head' },
      h('h2', { id: 'extractResultTitle', text: 'Hasil ekstraksi terakhir' }),
      statusBadge(status),
      h('span', { class: 'spacer' }),
      h('span', { class: 'small muted', text: sourceDoc ? sourceDoc.name : (result.docId === 'all' ? 'Semua dokumen' : 'Dokumen') })
    ),
    h('div', { class: 'panel-body' },
      h('div', { class: 'extract-summary' },
        h('div', {},
          h('div', { class: 'extract-count' },
            h('strong', { text: String(added.length) }),
            h('span', { text: 'kandidat baru ditambahkan' + (partialCount ? ' · ' + partialCount + ' parsial' : '') })
          ),
          h('div', { class: 'extract-meta' },
            h('span', {}, 'Duplikat dilewati: ', h('strong', { text: String(skipped) })),
            h('span', {}, 'Metode: ', h('strong', { text: [...new Set(docResults.map((entry) => entry.method).filter(Boolean))].join(', ') || '—' })),
            h('span', {}, 'Halaman: ', h('strong', { text: String(docResults.reduce((sum, entry) => sum + (isNum(entry.pages) ? entry.pages : 0), 0)) })),
            isNum(batch.batches) ? h('span', {}, 'Batch: ', h('strong', { text: String(batch.batches) })) : null,
            isNum(summary.unreadable) && summary.unreadable ? h('span', {}, 'Tidak terbaca: ', h('strong', { text: String(summary.unreadable) })) : null,
            isNum(summary.partial) && summary.partial ? h('span', {}, 'Parsial: ', h('strong', { text: String(summary.partial) })) : null,
            isNum(summary.metadata) && summary.metadata ? h('span', {}, 'Metadata AF: ', h('strong', { text: String(summary.metadata) })) : null
          )
        ),
        h('div', { class: 'extract-actions' },
          h('button', { type: 'button', class: 'btn btn-sm btn-secondary', onClick: () => goStage('data') },
            'Data Pintu', icon('arrow-right')
          ),
          h('button', { type: 'button', class: 'btn btn-sm btn-primary', onClick: () => goStage('review') },
            'Review Pembacaan', icon('arrow-right')
          )
        )
      ),
      added.length
        ? h('div', { class: 'extract-candidates' },
          h('div', { class: 'extract-candidates-head' },
            h('strong', { text: 'Data yang berhasil dibaca' }),
            h('span', { class: 'small muted', text: 'Field kosong berarti tidak terbaca, bukan nol.' })
          ),
          added.slice(0, 12).map((entry) => h('div', { class: 'extract-candidate' },
            h('span', { class: 'extract-candidate-code', text: entry.code || 'Tanpa kode' }),
            h('span', { class: 'extract-candidate-dims', text: [
              isNum(entry.quantity) ? fmtNum(entry.quantity) + (entry.quantity_unit ? ' ' + entry.quantity_unit : '') : 'jumlah —',
              (isNum(entry.width_mm) && isNum(entry.height_mm)) ? fmtNum(entry.width_mm) + ' × ' + fmtNum(entry.height_mm) + ' mm' : 'ukuran —'
            ].join(' · ') }),
            h('span', { class: 'badge ' + badgeClass(entry.reading_state || 'partial'), text: entry.reading_state === 'complete' ? 'Lengkap' : 'Parsial' }),
            (entry.incomplete_fields || []).length
              ? h('span', { class: 'extract-candidate-missing', text: 'Perlu: ' + entry.incomplete_fields.map((field) => REVIEW_FIELD_LABELS[field] || field).join(', ') })
              : null,
            entry.evidence?.excerpt ? h('span', { class: 'extract-candidate-evidence', text: entry.evidence.excerpt }) : null
          )),
          added.length > 12 ? h('p', { class: 'small muted', text: '+' + (added.length - 12) + ' kandidat lain. Buka Review Pembacaan untuk daftar lengkap.' }) : null
        )
        : null,
      warnings.length
        ? h('div', { class: 'extract-warnings' },
          warnings.map((warning) => h('p', {}, icon('alert'), warning))
        )
        : null,
      docResults.length
        ? h('div', { class: 'extract-doc-results' },
          docResults.map((entry) => {
            const doc = (state.project.documents || []).find((candidate) => candidate.id === entry.document_id);
            const entryWarnings = (Array.isArray(entry.warnings) ? entry.warnings : []).map(warningText).filter(Boolean);
            const entryStatus = entry.result_status || entry.status;
            const detail = entry.status === 'error'
              ? (entry.error || 'Ekstraksi gagal.')
              : entryStatus === 'unreadable'
                ? 'Tidak ada teks terbaca (0 karakter). Coba crop manual di Breakdown Gambar.'
                : entryStatus === 'metadata'
                  ? 'Metadata penawaran AF; bukan jadwal pintu.'
                  : (entryWarnings[0] || (isNum(entry.pages) ? entry.pages + ' halaman' : ''));
            return h('div', { class: 'extract-doc-row' },
              h('span', { class: 'extract-doc-name', text: doc ? doc.name : (entry.document_id || 'Dokumen') }),
              entry.role ? h('span', { class: 'badge badge-info', text: entry.role === 'af' ? 'AF' : entry.role === 'drawing' ? 'Gambar' : 'Sumber' }) : null,
              h('span', { class: 'badge ' + badgeClass(entryStatus), text: humanStatus(entryStatus) }),
              h('span', { class: 'extract-doc-detail', text: detail })
            );
          })
        )
        : null,
      h('p', { class: 'small muted', style: { marginTop: '9px' }, text: 'Kandidat masuk ke Data Pintu dengan status Kandidat. Field yang kosong tidak dikarang; lengkapi atau koreksi pada Review Pembacaan.' })
    )
  );
}

function warningText(warning) {
  if (!warning) return '';
  if (typeof warning === 'string') return warning;
  if (typeof warning === 'object' && warning.message) return String(warning.message);
  return 'Peringatan ekstraksi tanpa detail teks.';
}

async function uploadFiles(fileList) {
  const project = state.project;
  if (!project || state.uploadBusy) return;
  const files = Array.from(fileList || []);
  if (!files.length) return;
  if (files.length > 10) {
    toast('Maksimal 10 file per unggahan.', 'error');
    return;
  }
  const allowed = files.filter((file) => {
    const type = String(file.type || '').toLowerCase();
    return type === 'application/pdf' || type.startsWith('image/') || /\.(pdf|png|jpe?g|tiff?|webp)$/i.test(file.name);
  });
  if (allowed.length !== files.length) {
    toast('Hanya PDF atau gambar yang dapat diunggah.', 'error');
    return;
  }
  state.uploadBusy = true;
  state.extractError = null;
  renderView();
  try {
    const form = new FormData();
    for (const file of allowed) form.append('file', file, file.name);
    const data = await api.upload(project.id, form);
    const uploaded = Array.isArray(data?.documents) ? data.documents : [];
    await reloadProjectDataOnly();
    if (uploaded.length) state.selectedDocId = uploaded[0].id;
    toast(uploaded.length + ' dokumen diunggah. Jalankan ekstraksi bila diperlukan.');
    refreshProjectListSilently();
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    state.uploadBusy = false;
    renderAll();
  }
}

async function runExtraction(docId) {
  if (!state.project || state.extractBusy) return;
  const projectId = state.project.id;
  state.extractBusy = docId || 'all';
  state.extractError = null;
  state.extractProgress = null;
  renderView();
  try {
    let payload = docId && docId !== 'all' ? { document_id: docId } : {};
    const documents = [];
    const added = [];
    const warnings = [];
    const pendingSeen = new Set();
    let skipped = 0;
    let batches = 0;
    let lastStatus = 'ok';
    let data = null;
    while (batches < 40) {
      batches += 1;
      data = await api.extract(projectId, payload);
      lastStatus = data.status || lastStatus;
      (Array.isArray(data.documents) ? data.documents : []).forEach((entry) => {
        const existing = documents.findIndex((item) => item.document_id === entry.document_id);
        if (existing >= 0) documents[existing] = entry;
        else documents.push(entry);
      });
      (Array.isArray(data.added) ? data.added : []).forEach((entry) => added.push(entry));
      (Array.isArray(data.warnings) ? data.warnings : []).forEach((warning) => {
        const text = warningText(warning);
        if (text && !warnings.includes(text)) warnings.push(text);
      });
      skipped += isNum(data.skipped_duplicates) ? data.skipped_duplicates : 0;
      const pending = Array.isArray(data.pending_document_ids) ? data.pending_document_ids : [];
      if (!pending.length) break;
      const signature = pending.join('|');
      if (pendingSeen.has(signature)) {
        warnings.push('Batch berikutnya tidak membuat kemajuan; sisa ' + pending.length + ' dokumen ditandai menunggu.');
        break;
      }
      pendingSeen.add(signature);
      state.extractProgress = {
        projectId, batch: batches + 1,
        processed: documents.length, pending: pending.length
      };
      renderView();
      payload = { document_ids: pending.slice(0, 50) };
    }
    const unreadable = documents.filter((entry) => entry.result_status === 'unreadable').length;
    const partial = documents.filter((entry) => entry.result_status === 'partial').length;
    const metadata = documents.filter((entry) => entry.result_status === 'metadata').length;
    const status = documents.length && documents.every((entry) => entry.status === 'error')
      ? 'error'
      : (unreadable || partial || lastStatus === 'partial' ? 'partial' : 'ok');
    state.extractResult = {
      projectId,
      docId: docId && docId !== 'all' ? docId : 'all',
      data: {
        ...(data || {}),
        status,
        documents,
        added,
        warnings,
        skipped_duplicates: skipped,
        pending_document_ids: [],
        batch: { batches, processed: documents.length, pending: 0, total: documents.length },
        summary: {
          processed: documents.length,
          unreadable, partial, metadata,
          errors: documents.filter((entry) => entry.status === 'error').length
        }
      }
    };
    await reloadProjectDataOnly();
    if (added.length) toast(added.length + ' kandidat ditambahkan. Periksa di Data Pintu.');
    else if (unreadable) toast(unreadable + ' dokumen tidak terbaca; gunakan Breakdown Gambar untuk crop manual.', 'error');
    else if (skipped) toast('Tidak ada kandidat baru; ' + skipped + ' duplikat dilewati.', 'error');
    else toast('Ekstraksi selesai tanpa kandidat eksplisit.', 'error');
    refreshProjectListSilently();
  } catch (error) {
    state.extractError = error.message;
    toast('Ekstraksi gagal: ' + error.message, 'error');
  } finally {
    state.extractBusy = null;
    state.extractProgress = null;
    renderAll();
  }
}

async function reloadProjectDataOnly() {
  const data = await api.getProject(state.project.id);
  applyProjectPayload(data);
  if (state.pricingItemId && !(state.project.items || []).some((item) => item.id === state.pricingItemId)) {
    state.pricingItemId = null;
    state.componentDraft = null;
    state.componentDraftItemId = null;
    state.componentDirty = false;
  }
}

/* ------------------------------------------------------------------ */
/* Items                                                               */
/* ------------------------------------------------------------------ */

function renderItems() {
  const project = state.project;
  const items = project.items || [];
  const candidates = items.filter((item) => String(item.status || '').toLowerCase() === 'candidate').length;
  const missing = itemsNeedingData(project);
  if (!state.review && !state.reviewLoading) ensureReviewLoaded();

  const layers = items.map((item) => itemLayerStatuses(item));
  const waitingReview = layers.filter((entries) => entries[4].state !== 'ok').length;
  const noMatch = layers.filter((entries) => entries[2].short === 'tanpa padanan').length;

  const head = h('div', { class: 'page-head' },
    h('div', { class: 'page-head-main' },
      h('div', { class: 'eyebrow', text: 'Data teknis' }),
      h('h1', { class: 'page-title', text: 'Data pintu' }),
      h('p', { class: 'page-sub', text: 'Periksa kode, jumlah, ukuran, material, dan sumber. Tahap ringkas di setiap baris menunjukkan apa yang sudah terbaca dan apa yang perlu data.' })
    ),
    h('div', { class: 'page-actions' },
      h('button', { type: 'button', class: 'btn btn-primary', onClick: () => goStage('dokumen') },
        icon('upload'), state.auth?.cloud_mode ? 'Daftar dokumen' : 'Baca dokumen'
      ),
      h('button', { type: 'button', class: 'btn btn-ghost', onClick: () => openItemEditor(null) },
        icon('plus'), 'Tambah manual'
      )
    )
  );
  els.view.appendChild(head);

  const toolbar = h('div', { class: 'toolbar' },
    h('span', { class: 'toolbar-summary' },
      h('strong', { text: items.length + ' item' }),
      candidates ? h('span', { text: ' · ' + candidates + ' kandidat' }) : h('span', { text: ' · tidak ada kandidat' })
    ),
    h('span', { class: 'spacer' }),
    missing.length ? h('span', { class: 'badge badge-open', text: missing.length + ' perlu data' }) : null,
    noMatch ? h('span', { class: 'badge badge-quiet', text: noMatch + ' tanpa padanan' }) : null,
    h('details', { class: 'toolbar-help' },
      h('summary', { text: 'Cara membaca' }),
      h('p', { text: 'Klik baris untuk mengubah detail, klik sumber untuk melihat halaman dan metode bukti. Tahap: hijau selesai, kuning perlu tindakan, putus-putus menunggu. Kandidat tetap terlihat dan belum masuk QT.' })
    )
  );
  els.view.appendChild(toolbar);

  if (!items.length) {
    els.view.appendChild(h('div', { class: 'panel empty-state', style: { marginTop: '0' } },
      h('div', { class: 'empty-mark' }, icon('ocr')),
      h('h2', { text: 'Belum ada item terbaca' }),
      h('p', { text: state.auth?.cloud_mode ? `Proyek ini memuat ${(project.documents || []).length} dokumen, tetapi belum memiliki baris Data Pintu. Periksa sumber di aplikasi lokal.` : 'Item pintu berasal dari pembacaan AF atau gambar kerja. Unggah dan ekstrak dokumen terlebih dahulu; data yang belum terbaca tetap kosong sampai ada bukti.' }),
      h('button', { type: 'button', class: 'btn btn-primary', onClick: () => goStage('dokumen') },
        icon('upload'), state.auth?.cloud_mode ? 'Daftar dokumen' : 'Buka dokumen & OCR'
      ),
      h('button', { type: 'button', class: 'link-btn secondary-link', onClick: () => openItemEditor(null) },
        'Tambah item manual (override)'
      )
    ));
    return;
  }

  const table = h('div', { class: 'panel table-wrap' },
    h('table', { class: 'data-table' },
      h('caption', { class: 'visually-hidden', text: 'Daftar item pintu proyek' }),
      h('thead', {},
        h('tr', {},
          h('th', { class: 'col-code', scope: 'col', text: 'Kode' }),
          h('th', { scope: 'col', text: 'Deskripsi & sumber' }),
          h('th', { scope: 'col', text: 'Ukuran' }),
          h('th', { class: 'col-qty', scope: 'col', text: 'Qty' }),
          h('th', { class: 'col-status', scope: 'col', text: 'Status' }),
          h('th', { class: 'col-price', scope: 'col', text: 'Harga dihitung' }),
          h('th', { class: 'col-action', scope: 'col' }, h('span', { class: 'visually-hidden', text: 'Buka' }))
        )
      ),
      h('tbody', {}, items.map(renderItemRow))
    )
  );
  els.view.appendChild(table);

  const cards = h('div', { class: 'item-cards' }, items.map(renderItemCard));
  els.view.appendChild(cards);
}

function afBadge(item) {
  const af = item.af || {};
  if (!af.applicability) return null;
  if (af.applicability === 'excluded') return h('span', { class: 'badge badge-risk', text: 'AF: dikecualikan' });
  if (Array.isArray(af.conflicts) && af.conflicts.length) {
    return h('span', { class: 'badge badge-risk', text: 'AF: konflik (' + af.conflicts.length + ')' });
  }
  if (af.height_override) return h('span', { class: 'badge badge-open', text: 'AF: override tinggi' });
  if (af.applicability === 'applicable') return h('span', { class: 'badge badge-af', text: 'AF: default' });
  return h('span', { class: 'badge', text: 'AF: belum dipetakan' });
}

function afMaterialText(item) {
  const af = item.af || {};
  const parts = [];
  ['core', 'substrate', 'finishing', 'scope'].forEach((field) => {
    const value = item[field] || (af.defaults || {})[field];
    const text = field === 'core' ? coreDisplay(value) : (value === null || value === undefined ? '' : String(value));
    if (text && parts.indexOf(text) === -1) parts.push(text);
  });
  return parts.join(' · ');
}

function storedReadings(item, detail=false) {
  const evidence=item?.evidence || {};
  function list(raw) {
    try {
      const rows=typeof raw==='string' ? JSON.parse(raw) : raw;
      return Array.isArray(rows) ? rows.filter(r=>r && Number.isInteger(r.page) && r.page>0) : [];
    } catch { return []; }
  }
  const dims=list(evidence.dimension_v8).filter(r=>r.code===item.code && Number.isFinite(r.value));
  const checks=list(evidence.dimension_v9);
  if (!dims.length && !checks.length) return null;
  const section=h('div',{class:'stored-readings'},h('strong',{text:'Angka gambar · mm · belum dikonfirmasi'}));
  const statuses=new Map(Object.entries({agree:'Bacaan cocok',disagree:'Bacaan berbeda',incomplete:'Belum lengkap',unresolved:'Perlu diperiksa',blank_cell:'Sel jadwal kosong',not_rendered:'Belum dirender',unreadable:'Tidak terbaca',component_only:'Ukuran komponen'}));
  for (const [key,label] of [['width_mm','Lebar'],['height_mm','Tinggi'],['thickness_mm','Tebal']]) {
    const readings=dims.filter(r=>r.field===key);
    const notes=checks.filter(r=>r.field===key);
    const values=[...new Set(readings.map(r=>`${r.method==='compound_width'?r.text:r.value} (hal. ${r.page})`))];
    if (!detail && !values.length && !notes.length) continue;
    const warning=notes.some(r=>r.status!=='agree') || readings.some(r=>r.status==='conflict');
    const info=values.join(' / ') || (notes.length ? (statuses.get(notes[0].status)||'Periksa') : 'Belum ada bukti terpisah');
    section.append(h('div',{text:`${label}: ${info}${values.length && warning?' · cek':''}`}));
    if (detail) for (const row of notes) {
      const pair=row.ocr || row.model ? ` · OCR: ${row.ocr || '—'} · Model: ${row.model || '—'}` : '';
      section.append(h('div',{class:'small muted',text:`Hal. ${row.page} · ${statuses.get(row.status)||'Periksa'}${pair}`}));
    }
  }
  if (detail) section.append(h('p',{text:'Angka ini berasal dari gambar, bukan ukuran produksi yang disetujui.'}));
  return section;
}

function renderItemRow(item) {
  const pricing = itemPricing(item);
  const historical = item.historical || {};
  const priceOk = pricing && pricing.status === 'ok';
  const dims = fmtDimensions(item);
  const leaves = Array.isArray(item.leaf_widths_mm) && item.leaf_widths_mm.length
    ? 'Lebar daun sumber: ' + item.leaf_widths_mm.map((value) => fmtNum(value)).join(' + ') + ' mm'
    : null;

  const row = h('tr', { onClick: () => openItemEditor(item) },
    h('td', {},
      h('button', {
        type: 'button',
        class: 'code-link',
        onClick: (event) => { event.stopPropagation(); openItemEditor(item); }
      }, item.code || 'Tanpa kode')
    ),
    h('td', {},
      h('div', { class: 'item-desc', text: item.description || 'Deskripsi belum diisi' }),
      h('div', { class: 'item-dims' },
        (item.source && (item.source.file || isNum(item.source.page)))
          ? h('button', {
            type: 'button',
            class: 'source-link',
            title: 'Lihat bukti halaman, kutipan, dan metode OCR/native',
            onClick: (event) => { event.stopPropagation(); openSourceProof(item); }
          },
            icon('eye'),
            h('span', { text: sourceLabel(item.source) }),
            h('span', { class: 'source-method', text: itemSourceMethod(item).kind === 'ocr' ? 'OCR' : itemSourceMethod(item).kind === 'native' ? 'native' : itemSourceMethod(item).label })
          )
          : h('span', { title: 'Tidak ada rujukan sumber', text: sourceLabel(item.source) }),
        leaves ? h('span', { class: 'mono', text: leaves }) : null
      ),
      afMaterialText(item)
        ? h('div', { class: 'item-dims', title: 'Material dari AF atau isian item', text: afMaterialText(item) })
        : null,
      h('div', { class: 'item-af-badges' }, afBadge(item)),
      itemHasHistorical(item)
        ? h('div', { style: { marginTop: '4px' } }, h('span', { class: 'badge badge-historical', text: 'Historis · belum disetujui' }))
        : null,
      h('div', { class: 'item-layers' }, renderLayerTrack(item, true))
    ),
    h('td', {},
      h('div', { class: 'item-dims', style: { marginTop: '0' } },
        h('span', { text: dims || 'Ukuran produksi belum diisi' })
      ),storedReadings(item)
    ),
    h('td', { class: 'col-qty' },
      isNum(item.quantity)
        ? h('span', { class: 'qty-value', text: fmtNum(item.quantity) })
        : h('span', { class: 'qty-missing', text: 'Belum' })
    ),
    h('td', { class: 'col-status' }, itemStatusBadge(item)),
    h('td', { class: 'col-price' },
      h('div', { class: 'price-value', text: priceOk ? fmtMoney(pricing.total_price) : '—' }),
      h('span', { class: 'price-sub', text: priceOk ? 'Satuan ' + fmtMoney(pricing.unit_price) : 'Belum dihitung' }),
      (itemHasHistorical(item) && isNum(historical.total_price))
        ? h('span', { class: 'price-sub', style: { color: '#7b5314' }, text: 'Historis ' + fmtMoney(historical.total_price) })
        : null
    ),
    h('td', { class: 'col-action' },
      h('button', {
        type: 'button',
        class: 'icon-btn row-btn',
        'aria-label': 'Buka detail ' + (item.code || 'item'),
        onClick: (event) => { event.stopPropagation(); openItemEditor(item); }
      }, icon('edit'))
    )
  );
  row.style.cursor = 'pointer';
  return row;
}

function renderItemCard(item) {
  const pricing = itemPricing(item);
  const priceOk = pricing && pricing.status === 'ok';
  const dims = fmtDimensions(item);
  return h('button', { type: 'button', class: 'item-card', onClick: () => openItemEditor(item) },
    h('div', { class: 'item-card-top' },
      h('span', { class: 'item-card-code', text: item.code || 'Tanpa kode' }),
      h('div', { class: 'item-af-badges' }, afBadge(item)),
      itemStatusBadge(item)
    ),
    h('div', { class: 'item-card-desc', text: item.description || 'Deskripsi belum diisi' }),
    (item.source && (item.source.file || isNum(item.source.page))) ? h('button', {
      type: 'button',
      class: 'source-link',
      onClick: (event) => { event.stopPropagation(); openSourceProof(item); }
    },
      icon('eye'), h('span', { text: sourceLabel(item.source) }),
      h('span', { class: 'source-method', text: itemSourceMethod(item).kind === 'ocr' ? 'OCR' : itemSourceMethod(item).kind === 'native' ? 'native' : itemSourceMethod(item).label })
    ) : null,
    renderLayerTrack(item, false),
    storedReadings(item),
    h('div', { class: 'item-card-foot' },
      h('div', { class: 'item-card-meta' },
        h('span', {}, 'Qty ', h('strong', { text: isNum(item.quantity) ? fmtNum(item.quantity) : '—' })),
        h('span', { text: dims || 'Ukuran produksi belum diisi' }),
        itemHasHistorical(item) ? h('span', { class: 'badge badge-historical', text: 'Historis' }) : null
      ),
      h('div', { class: 'item-card-price' },
        priceOk ? fmtMoney(pricing.total_price) : '—',
        h('span', { text: priceOk ? 'dihitung server' : 'belum dihitung' })
      )
    )
  );
}

const CORE_FALLBACK = ['Hollow Core', 'Composite Mix Core', 'PB Core', 'Paper Honeycomb',
  'MDF Honeycomb', 'Wooden Core', 'Rockwool', 'Wooden Core + Rubber Soundproof',
  'PB Core + Rubber Soundproof'];
const SUBSTRATE_FALLBACK = ['Plywood', 'HMR', 'MDF'];

// Display only: the canonical core value stays "Paper Honeycomb" (distinct
// SKU) everywhere it is persisted; generic OCR "Honeycomb" is ambiguous and
// is returned unchanged so it keeps blocking instead of being auto-priced.
function coreDisplay(value) {
  const raw = value === null || value === undefined ? '' : String(value);
  return raw.trim() === 'Paper Honeycomb' ? 'Honeycomb' : raw;
}

// The Review payload now carries ``final_qt.policy`` as an object
// ({message, field_rules, vocabulary}); older payloads may carry a plain
// string.  Always resolve to displayable text before concatenation.
function finalQtPolicyText(finalQt) {
  const policy = finalQt && finalQt.policy;
  if (typeof policy === 'string' && policy.trim()) return policy;
  if (policy && typeof policy === 'object'
      && typeof policy.message === 'string' && policy.message.trim()) {
    return policy.message;
  }
  return 'Kelengkapan wajib hanya untuk QT final; estimasi parsial tetap ditampilkan.';
}

function coreOptions() {
  // Built-in fallbacks apply only while the Master lists have not loaded
  // yet.  Once /api/master/options answered, an explicitly empty list is
  // authoritative (the Master deactivated everything) and must never
  // resurrect the deactivated defaults.
  if (!state.masterOptions || !Array.isArray(state.masterOptions.cores)) {
    return CORE_FALLBACK.slice();
  }
  return state.masterOptions.cores.slice();
}

function substrateOptions() {
  if (!state.masterOptions || !Array.isArray(state.masterOptions.substrates)) {
    return SUBSTRATE_FALLBACK.slice();
  }
  return state.masterOptions.substrates.slice();
}

const SERIES_OPTIONS = [
  ['Premiere', 'Daiken Premiere'],
  ['Luxure', 'Daiken Luxure'],
  ['Luxure Diamond', 'Daiken Luxure Diamond']
];
const DESIGN_OPTIONS = [
  ['plain', 'Plain / tanpa design khusus'],
  ['grooveline', 'Grooveline'],
  ['glass', 'Glass'],
  ['louver', 'Louver'],
  ['mixed', 'Kombinasi (grooveline/glass/louver)']
];
const EDGING_MATERIAL_OPTIONS = [
  ['PVC', 'PVC'], ['ABS', 'ABS'], ['Aluminium', 'Aluminium'],
  ['none', 'None (tanpa edging, eksplisit)']
];
const EDGING_TYPE_OPTIONS = [
  ['standard', 'Standard'], ['custom', 'Custom'],
  ['none', 'None (tanpa edging, eksplisit)']
];

// A stored row may hold the internal value ("Premiere") or the workbook
// spelling ("Daiken Premiere").  Preselect the canonical option in both cases
// so a persisted series never reopens the editor as "Belum diketahui".
function masterOptionPairs(kind, fallback) {
  const options = state.masterOptions || {};
  // An explicitly empty Master list stays empty; the built-in fallback is
  // only for the not-yet-loaded state (masterOptions is null).
  const loaded = state.masterOptions !== null && state.masterOptions !== undefined;
  const rawPairs = options.options && Array.isArray(options.options[kind])
    ? options.options[kind]
    : [];
  if (rawPairs.length) {
    return rawPairs.map((entry) => {
      if (Array.isArray(entry)) return [String(entry[0] || ''), String(entry[1] || entry[0] || '')];
      if (entry && typeof entry === 'object') {
        return [String(entry.value || entry.code || ''), String(entry.label || entry.value || entry.code || '')];
      }
      return [String(entry), String(entry)];
    }).filter(([value]) => value);
  }
  const pairs = referenceCodeList(kind);
  if (!pairs.length) return loaded ? [] : fallback;
  return pairs.map((code) => [code, code]);
}

function seriesValue(value) {
  const raw = value === null || value === undefined ? '' : String(value).trim();
  if (!raw) return '';
  const found = SERIES_OPTIONS.find(([key, label]) =>
    key.toLowerCase() === raw.toLowerCase() || label.toLowerCase() === raw.toLowerCase());
  return found ? found[0] : raw;
}

function specsToLines(specs) {
  if (!Array.isArray(specs)) return '';
  return specs.map((spec) => [
    toInputValue(spec.width_mm), toInputValue(spec.height_mm),
    toInputValue(spec.quantity == null ? 1 : spec.quantity)
  ].join(' x ') + (spec.note ? ' | ' + spec.note : '')).join('\n');
}

// Master-managed Glass/Louver materials for spec dropdowns.  Options come
// from /api/master/options (glass/louver code lists, or the options pairs);
// the built-in fallbacks mirror references.GLASS_MATERIALS/LOUVER_MATERIALS
// which the server seeds.  No type is pre-selected: a row starts empty.
const GLASS_MATERIAL_FALLBACK = ['Clear Glass', 'Frosted Glass', 'Mirror Glass', 'Bronze Glass'];
const LOUVER_MATERIAL_FALLBACK = ['Aluminium Louver', 'Wooden Louver', 'PVC Louver'];

function referenceCodeList(kind) {
  const options = state.masterOptions || {};
  const fromPairs = Array.isArray(options.options && options.options[kind])
    ? options.options[kind].map((entry) => (
      Array.isArray(entry) ? String(entry[0] || '')
        : String((entry && (entry.value || entry.code)) || '')))
    : [];
  const lists = [options[kind], fromPairs].filter((list) => Array.isArray(list) && list.length);
  if (!lists.length) return [];
  const codes = (lists[0] || []).map((entry) => (
    entry && typeof entry === 'object' ? String(entry.code || entry.value || '') : String(entry || '')));
  return codes.map((code) => code.trim()).filter(Boolean);
}

function designSpecOptions(kind) {
  // An explicitly empty Master list stays empty (only the not-yet-loaded
  // state may use the built-in mirror of the seeded defaults).
  const master = referenceCodeList(kind);
  const loaded = state.masterOptions !== null && state.masterOptions !== undefined;
  if (master.length || loaded) return master;
  return kind === 'glass' ? GLASS_MATERIAL_FALLBACK.slice() : LOUVER_MATERIAL_FALLBACK.slice();
}

function specMaterialValue(spec) {
  const material = spec && spec.material !== null && spec.material !== undefined
    ? String(spec.material).trim() : '';
  return material;
}

// One persisted spec row: geometry inputs + material dropdown bound to
// spec.material (validated server-side against the active Master list).
// A saved material outside the active list stays selectable as a preserved
// custom value; sentinel values keep their literal meaning.
function designSpecRow(idPrefix, label, spec, options) {
  const current = specMaterialValue(spec);
  const known = options.includes(current);
  const manualSelected = current !== '' && !known;
  const select = h('select', { id: idPrefix + 'MaterialSelect', class: 'material-select', 'data-spec-field': 'material' },
    h('option', { value: '', text: 'Belum dipilih', selected: current === '' }));
  options.forEach((option) => select.appendChild(h('option', {
    value: option, text: option, selected: known && current === option
  })));
  if (manualSelected) {
    select.appendChild(h('option', { value: '__custom__', text: current + ' (tersimpan)', selected: true }));
  }
  const custom = h('input', {
    type: 'text', value: manualSelected ? current : '', 'data-spec-field': 'material_custom',
    placeholder: 'Material kaca custom', style: { display: manualSelected ? '' : 'none' }
  });
  custom.dataset.specCustom = '1';
  select.addEventListener('change', () => {
    if (select.value === '__custom__') {
      custom.style.display = '';
      custom.focus();
    } else {
      custom.style.display = 'none';
      custom.value = '';
    }
  });
  const numberField = (field, text, value, span) => h('label', { class: 'field', style: span ? { gridColumn: 'span 2' } : null },
    h('span', { text: text }),
    h('input', {
      type: 'text', inputmode: 'decimal', 'data-spec-field': field,
      value: toInputValue(value), placeholder: '—'
    }));
  const row = h('div', { class: 'form-grid three' },
    h('label', { class: 'field' },
      h('span', { text: label + ' — material' }),
      select,
      custom,
      manualSelected
        ? h('span', { class: 'field-hint warn', text: 'Nilai tersimpan dipertahankan apa adanya.' })
        : null),
    numberField('width_mm', 'Lebar (mm)', spec ? spec.width_mm : null),
    numberField('height_mm', 'Tinggi (mm)', spec ? spec.height_mm : null),
    numberField('quantity', 'Jumlah', spec && spec.quantity != null ? spec.quantity : null),
    h('label', { class: 'field', style: { gridColumn: 'span 2' } },
      h('span', { text: 'Catatan' }),
      h('input', { type: 'text', 'data-spec-field': 'note', value: toInputValue(spec && spec.note), placeholder: '—' }))
  );
  row.dataset.specRow = '1';
  return row;
}

function designSpecsField(idPrefix, label, specs, kind) {
  const safeSpecs = Array.isArray(specs) ? specs : [];
  const options = designSpecOptions(kind);
  const rows = safeSpecs.length
    ? safeSpecs.map((spec, index) => designSpecRow(idPrefix + index, label, spec, options))
    : [designSpecRow(idPrefix + '0', label, null, options)];
  const container = h('div', { class: 'field', style: { gridColumn: 'span 2' } },
    h('label', {}, label + ' — spesifikasi'),
    h('span', { class: 'field-hint', text: 'Pilih material dari Master; geometri wajib diisi per baris. Baris kosong diabaikan.' }),
    ...rows,
    h('button', {
      type: 'button', class: 'btn btn-secondary btn-sm',
      onClick: () => {
        const fresh = designSpecRow(idPrefix + Date.now(), label, null, options);
        rows.push(fresh);
        container.insertBefore(fresh, container.lastChild);
      }
    }, 'Tambah baris ' + label.toLowerCase()));
  container.dataset.specGroup = kind;
  return container;
}

function collectSpecRows(container, label) {
  if (!container) return [];
  const rows = [];
  container.querySelectorAll('[data-spec-row]').forEach((rowNode, index) => {
    const field = (name) => {
      const input = rowNode.querySelector('[data-spec-field="' + name + '"]');
      return input ? String(input.value || '').trim() : '';
    };
    const widthRaw = field('width_mm');
    const heightRaw = field('height_mm');
    const quantityRaw = field('quantity');
    const materialRaw = field('material');
    const customRaw = field('material_custom');
    const note = field('note');
    const numeric = (raw, name) => {
      if (!raw) return null;
      const value = parseLocaleNumber(raw);
      if (!isNum(value) || value <= 0) {
        throw new Error(label + ' baris ' + (index + 1) + ': ' + name + ' harus angka positif.');
      }
      return value;
    };
    if (!widthRaw && !heightRaw && !quantityRaw && !materialRaw && !customRaw && !note) return;
    const width = numeric(widthRaw, 'lebar');
    const height = numeric(heightRaw, 'tinggi');
    if (width === null || height === null) {
      throw new Error(label + ' baris ' + (index + 1) + ' harus berformat lebar x tinggi x jumlah, mis. 900 x 2100 x 1.');
    }
    const spec = { width_mm: width, height_mm: height, quantity: numeric(quantityRaw, 'jumlah') || 1 };
    const material = materialRaw === '__custom__' ? customRaw : materialRaw;
    if (material) spec.material = material.slice(0, 200);
    if (note) spec.note = note.slice(0, 300);
    rows.push(spec);
  });
  return rows;
}

function parseSpecLines(text, label) {
  const rows = [];
  String(text || '').split(/\r?\n/).forEach((line, index) => {
    const value = line.trim();
    if (!value) return;
    const parts = value.split('|');
    const numbers = parts[0].split(/[x×*]/).map((entry) => Number(String(entry).trim().replace(',', '.')));
    if (numbers.length < 2 || numbers.some((entry) => !isNum(entry) || entry <= 0)) {
      throw new Error(label + ' baris ' + (index + 1) + ' harus berformat lebar x tinggi x jumlah, mis. 900 x 2100 x 1.');
    }
    const spec = { width_mm: numbers[0], height_mm: numbers[1], quantity: numbers[2] == null ? 1 : numbers[2] };
    if (parts[1] && parts[1].trim()) spec.note = parts[1].trim().slice(0, 300);
    rows.push(spec);
  });
  return rows;
}

function materialField(id, name, label, value, options, allowManual, labelForOption) {
  const raw = value === null || value === undefined ? '' : String(value);
  const known = options.includes(raw);
  const manualSelected = raw !== '' && !known;
  const optionText = (option) => labelForOption ? labelForOption(option) : option;
  const select = h('select', { id: id + 'Select', class: 'material-select' });
  select.appendChild(h('option', { value: '', text: 'Belum diketahui', selected: raw === '' }));
  options.forEach((option) => select.appendChild(h('option', {
    value: option, text: optionText(option), selected: known && raw === option
  })));
  if (allowManual) {
    select.appendChild(h('option', { value: '__manual__', text: 'Lainnya (manual)', selected: manualSelected }));
  }
  const manual = h('input', {
    id: id, name: name, type: 'text', value: raw,
    placeholder: allowManual ? 'Contoh: Aluminium' : 'Tulis nilai apa adanya',
    style: { display: manualSelected ? '' : 'none' }
  });
  select.addEventListener('change', () => {
    if (select.value === '__manual__') {
      manual.style.display = '';
      manual.focus();
      return;
    }
    manual.style.display = 'none';
    manual.value = select.value;
  });
  return h('div', { class: 'field' },
    h('label', { for: id + 'Select' }, label),
    select,
    manual,
    allowManual
      ? h('span', { class: 'field-hint', text: 'Plywood, HMR, atau MDF. Pilih Lainnya untuk bahan khusus seperti Aluminium; teks asli dipertahankan.' })
      : h('span', { class: 'field-hint', text: 'Sembilan core resmi. Tidak ada harga untuk “Honeycomb” generik.' }),
    manualSelected
      ? h('span', { class: 'field-hint warn', text: 'Nilai lama dipertahankan sebagai teks manual, tidak dibuang.' })
      : null
  );
}

function selectControl(id, name, options, value) {
  const raw = value === null || value === undefined ? '' : String(value);
  const known = options.some(([key]) => key === raw);
  const select = h('select', { id: id, name: name });
  options.forEach(([key, text]) => select.appendChild(h('option', {
    value: key, text: text, selected: key === raw
  })));
  if (raw && !known) {
    select.appendChild(h('option', { value: raw, text: raw + ' (nilai tersimpan)', selected: true }));
  }
  return select;
}

function numberControl(id, name, label, value, suffix, constraints) {
  const options = Object.assign({ id: id, name: name, type: 'number', min: '0', step: 'any',
    value: value === null || value === undefined ? '' : value }, constraints || {});
  if (options.integer) { options.step = '1'; }
  return h('div', { class: 'field' },
    h('label', { for: id }, label, suffix ? h('span', { class: 'optional', text: suffix }) : null),
    h('input', options)
  );
}

function blankItem() {
  return {
    id: newId('itm'),
    code: '',
    description: '',
    quantity: null,
    width_mm: null,
    height_mm: null,
    thickness_mm: null,
    leaf_widths_mm: [],
    core: null,
    substrate: null,
    finishing: null,
    scope: null,
    status: 'draft',
    source: { file: null, page: null },
    historical: { unit_price: null, total_price: null },
    components: []
  };
}

function prepareItemsForPatch(items) {
  return items.map((item) => {
    const copy = deepCopy(item);
    delete copy.pricing;
    return copy;
  });
}

function openItemEditor(existing) {
  const isNew = !existing;
  const item = existing ? deepCopy(existing) : blankItem();
  const historical = item.historical || {};
  const source = item.source || {};
  const af = item.af && typeof item.af === 'object' ? item.af : {};
  const dialog = els.itemDialog;
  const card = els.itemDialogCard;
  clear(card);

  const statusOptions = [
    ['draft', 'Draf'],
    ['candidate', 'Kandidat (hasil ekstraksi)'],
    ['confirmed', 'Terkonfirmasi'],
    ['imported', 'Historis (impor)']
  ];
  if (item.status && !statusOptions.some(([value]) => value === item.status)) {
    statusOptions.push([item.status, humanStatus(item.status)]);
  }

  const form = h('form', { id: 'itemForm', novalidate: true });
  const readings = storedReadings(item, true);
  if (readings) form.appendChild(readings);
  const errorBox = h('p', { class: 'form-error', role: 'alert', hidden: true });

  const sourceList = h('datalist', { id: 'sourceDocs' },
    (state.project.documents || []).map((doc) => h('option', { value: doc.name || '' }))
  );

  form.appendChild(h('div', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('door'), 'Identitas'),
    h('div', { class: 'form-grid' },
      h('div', { class: 'field' },
        h('label', { for: 'itemCode' }, 'Kode pintu'),
        h('input', { id: 'itemCode', name: 'code', type: 'text', value: item.code || '', placeholder: 'Contoh: P 01', autocomplete: 'off' }),
        h('span', { class: 'field-hint', text: 'Kode dari gambar atau QT. Wajib agar item dapat dirujuk.' })
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemDescription' }, 'Deskripsi'),
        h('textarea', { id: 'itemDescription', name: 'description', rows: 3, placeholder: 'Tipe daun, jumlah groove, aksesori…' }, item.description || '')
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemStatus' }, 'Status data'),
        h('select', { id: 'itemStatus', name: 'status' },
          statusOptions.map(([value, label]) => h('option', { value, selected: (item.status || 'draft') === value }, label))
        ),
        h('span', { class: 'field-hint', text: 'Status kandidat berarti hasil ekstraksi belum dikonfirmasi. Konfirmasi adalah keputusan estimator.' })
      )
    )
  ));

  form.appendChild(h('div', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('scale'), 'Ukuran & jumlah'),
    h('div', { class: 'form-grid three' },
      h('div', { class: 'field' },
        h('label', { for: 'itemQty' }, 'Jumlah', h('span', { class: 'optional', text: item.quantity_unit || 'unit' })),
        h('input', { id: 'itemQty', name: 'quantity', type: 'text', inputmode: 'decimal', value: toInputValue(item.quantity), placeholder: 'Belum diketahui' }),
        h('span', { class: 'field-hint warn', text: 'Kosongkan bila belum ada bukti. Jangan isi 1 otomatis.' })
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemWidth' }, 'Lebar', h('span', { class: 'optional', text: 'mm' })),
        h('input', { id: 'itemWidth', name: 'width_mm', type: 'text', inputmode: 'decimal', value: toInputValue(item.width_mm), placeholder: isNum(itemMeasuredWidth(item)) ? toInputValue(itemMeasuredWidth(item)) : '—' }),
        itemWidthHint(item)
          ? h('span', { class: 'field-hint warn', text: itemWidthHint(item) })
          : null
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemHeight' }, 'Tinggi', h('span', { class: 'optional', text: 'mm' })),
        h('input', { id: 'itemHeight', name: 'height_mm', type: 'text', inputmode: 'decimal', value: toInputValue(item.height_mm), placeholder: '—' })
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemThickness' }, 'Tebal', h('span', { class: 'optional', text: 'mm' })),
        h('input', { id: 'itemThickness', name: 'thickness_mm', type: 'text', inputmode: 'decimal', value: toInputValue(item.thickness_mm), placeholder: '—' })
      ),
      h('div', { class: 'field', style: { gridColumn: 'span 2' } },
        h('label', { for: 'itemLeafWidthsSource' }, 'Lebar daun sumber', h('span', { class: 'optional', text: 'tidak diubah manual' })),
        h('input', {
          id: 'itemLeafWidthsSource',
          readonly: true,
          disabled: true,
          value: (item.leaf_widths_mm || []).map((value) => fmtNum(value)).join(' + ') + ((item.leaf_widths_mm || []).length ? ' mm' : ''),
          placeholder: 'Belum ada lebar daun sumber'
        }),
        h('span', { class: 'field-hint', text: 'Geometri daun berasal dari sumber gambar dan dipertahankan apa adanya saat simpan.' })
      )
    )
  ));

  form.appendChild(h('div', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('layers'), 'Material & lingkup'),
    h('div', { class: 'form-grid two' },
      materialField('itemCore', 'core', 'Core', item.core, coreOptions(), false, coreDisplay),
      materialField('itemSubstrate', 'substrate', 'Substrate', item.substrate, substrateOptions(), true),
      item.material_provenance && item.material_provenance.core && item.material_provenance.core.state === 'unrecognized'
        ? h('p', { class: 'field-hint warn', style: { gridColumn: 'span 2' } },
            'Nilai core asli dipertahankan: “' + (item.material_provenance.core.raw || item.core || '') + '”. Belum ada padanan dari 9 core resmi, jadi harga inti tidak ditebak. Pilih core yang tepat bila sudah pasti.')
        : null,
      item.material_provenance && item.material_provenance.substrate && item.material_provenance.substrate.state === 'manual'
        ? h('p', { class: 'field-hint warn', style: { gridColumn: 'span 2' } },
            'Substrate khusus dipertahankan: “' + (item.material_provenance.substrate.raw || item.substrate || '') + '”. Gunakan Lainnya hanya untuk bahan di luar Plywood/HMR/MDF.')
        : null,
      h('div', { class: 'field' },
        h('label', { for: 'itemPanelSeries' }, 'Finishing / seri panel'),
        selectControl('itemPanelSeries', 'panel_series', [
          ['', 'Belum diketahui'], ...masterOptionPairs('series', SERIES_OPTIONS)
        ], seriesValue(item.panel_series)),
        item.series_provenance && item.series_provenance.source && item.series_provenance.source !== 'manual'
          ? h('span', { class: 'field-hint' }, 'Sumber nilai: ',
              item.series_provenance.source === 'af' ? 'AF (disimpan terpisah)' : 'nama finishing lama (dapat ditinjau)')
          : h('span', { class: 'field-hint', text: 'Pilihan dari Item quotation B5:B7. Tidak diisi otomatis dari teks finishing.' }),
        af.defaults && af.defaults.series
          ? h('span', { class: 'field-hint' }, 'AF series: ', h('strong', { text: af.defaults.series }))
          : null
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemFinishing' }, 'Finishing permukaan'),
        h('input', { id: 'itemFinishing', name: 'finishing', type: 'text', value: item.finishing || '', placeholder: 'Contoh: Daiken Sheet / HPL' }),
        h('span', { class: 'field-hint', text: 'Teks permukaan (mis. Daiken Sheet) terpisah dari seri panel di atas.' }),
        af.defaults && af.defaults.finishing ? h('span', { class: 'field-hint' }, 'AF: ', h('strong', { text: af.defaults.finishing })) : null
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemScope' }, 'Lingkup'),
        h('input', { id: 'itemScope', name: 'scope', type: 'text', value: item.scope || '', placeholder: 'Supply, pasang, atau lainnya' }),
        af.defaults && af.defaults.scope ? h('span', { class: 'field-hint' }, 'AF: ', h('strong', { text: af.defaults.scope })) : null
      )
    )
  ));

  form.appendChild(h('div', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('door'), 'Kusen, mikiri & cover'),
    h('p', { class: 'field-hint', style: { marginTop: '-2px' } },
      'Harga per SET: daun 1 + daun 2 + kusen + mikiri/cover + tambahan, lalu dikali jumlah SET satu kali. Ukuran daun tidak disamakan dengan ukuran kusen.'),
    h('div', { class: 'form-grid two' },
      h('div', { class: 'field' },
        h('label', { for: 'itemFrameType' }, 'Tipe kusen'),
        selectControl('itemFrameType', 'frame_type', [
          ['', 'Belum diketahui'], ['waku', 'WAKU'], ['adumanis', 'Adu manis'],
          ['tanpa_kusen', 'Tanpa kusen']
        ], item.frame_type)
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemFrameProfile' }, 'Profil kusen'),
        h('input', { id: 'itemFrameProfile', name: 'frame_profile', type: 'text', value: item.frame_profile || '', placeholder: 'Contoh: WAKU 36 x 120' })
      ),
      numberControl('itemFrameThickness', 'frame_thickness_mm', 'Tebal kusen', item.frame_thickness_mm, 'mm'),
      numberControl('itemFrameWall', 'frame_wall_mm', 'Dinding kusen', item.frame_wall_mm, 'mm'),
      h('div', { class: 'field' },
        h('label', { for: 'itemFrameJoint' }, 'Sambungan'),
        h('input', { id: 'itemFrameJoint', name: 'frame_joint', type: 'text', value: item.frame_joint || '', placeholder: 'Contoh: Adu manis' })
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemFrameScope' }, 'Kusen dalam harga'),
        selectControl('itemFrameScope', 'frame_scope', [
          ['unknown', 'Belum diketahui'], ['include', 'Termasuk'], ['exclude', 'Tidak termasuk']
        ], item.frame_scope || 'unknown')
      ),
      numberControl('itemMikiriWall', 'mikiri_wall_mm', 'Mikiri — dinding', item.mikiri_wall_mm, 'mm'),
      h('div', { class: 'field' },
        h('label', { for: 'itemMikiriSides' }, 'Mikiri — sisi'),
        selectControl('itemMikiriSides', 'mikiri_sides', [
          ['', 'Tidak ada'], ['1 sisi', '1 sisi'], ['2 sisi', '2 sisi']
        ], item.mikiri_sides)
      ),
      numberControl('itemCoverLength', 'cover_length_mm', 'Cover — panjang', item.cover_length_mm, 'mm'),
      h('div', { class: 'field' },
        h('label', { for: 'itemCoverSides' }, 'Cover — sisi'),
        selectControl('itemCoverSides', 'cover_sides', [
          ['', 'Tidak ada'], ['1 sisi', '1 sisi'], ['2 sisi', '2 sisi']
        ], item.cover_sides)
      )
    )
  ));

  form.appendChild(h('div', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('sliders'), 'Design & edging'),
    h('p', { class: 'field-hint', style: { marginTop: '-2px' } },
      'Wajib pada QT final, bukan pada estimasi parsial. Plain harus dipilih eksplisit; kosong berarti belum diketahui.'),
    h('div', { class: 'form-grid two' },
      h('div', { class: 'field' },
        h('label', { for: 'itemDesignType' }, 'Design pintu'),
        selectControl('itemDesignType', 'design_type', [
          ['', 'Belum diketahui'], ...masterOptionPairs('design', DESIGN_OPTIONS)
        ], item.design_type || ''),
        h('span', { class: 'field-hint', text: 'Grooveline/glass/louver hanya dihargai bila kebutuhan dan geometri eksplisit.' })
      ),
      numberControl('itemGrooveLines', 'groove_lines', 'Jumlah alur', item.groove_lines, 'alur', { integer: true }),
      designSpecsField('itemGlass', 'Glass', item.glass_specs, 'glass'),
      designSpecsField('itemLouver', 'Louver', item.louver_specs, 'louver'),
      h('div', { class: 'field' },
        h('label', { for: 'itemEdgingMaterial' }, 'Edging — material'),
        selectControl('itemEdgingMaterial', 'edging_material', [
          ['', 'Belum diketahui'], ...masterOptionPairs('edging_material', EDGING_MATERIAL_OPTIONS)
        ], item.edging_material || ''),
        h('span', { class: 'field-hint warn', text: 'Katalog 2027 belum memuat baris harga edging; material non-none akan diblokir, bukan dihargai 0.' })
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemEdgingType' }, 'Edging — tipe'),
        selectControl('itemEdgingType', 'edging_type', [
          ['', 'Belum diketahui'], ...masterOptionPairs('edging_type', EDGING_TYPE_OPTIONS)
        ], item.edging_type || ''),
        h('span', { class: 'field-hint', text: 'Pilih None hanya bila memang tanpa edging. Kosong tidak pernah dianggap None.' })
      )
    )
  ));

  if (af.applicability) {
    const afLabel = af.applicability === 'applicable' ? 'Default berlaku'
      : (af.applicability === 'excluded' ? 'Dikecualikan AF' : 'Belum ada pemetaan');
    const afRows = [
      ['Status AF', afLabel],
      ['Sumber AF', af.source_file || '—'],
      ['Cakupan', af.coverage || '—'],
      ['SPECIAL REQUEST', af.special_request === 'blank' ? 'kosong (bukan berarti tidak ada produk)' : (af.special_request || '—')],
      ['Default', Object.keys(af.defaults || {}).length
        ? Object.keys(af.defaults).map((key) => key + ': ' + af.defaults[key]).join(' · ')
        : '—'],
      ['Perbedaan (advisory)', Array.isArray(af.conflicts) && af.conflicts.length
        ? af.conflicts.map((row) => row.field + ' item "' + row.item_value + '" vs AF "' + row.af_value + '"').join(' · ')
        : 'Tidak ada perbedaan nilai.'],
      ['Override tinggi', af.height_override
        ? (af.height_override.code + ': ' + af.height_override.source_height_mm + ' → ' + af.height_override.height_mm + ' mm (catatan AF, bukan tinggi terukur)')
        : '—'],
      ['Bukti', af.evidence || '—']
    ];
    form.appendChild(h('div', { class: 'form-section af-provenance' },
      h('div', { class: 'form-section-title' }, icon('layers'), 'Default AF (review-only)'),
      h('div', { class: 'historical-grid' },
        afRows.map(([label, value]) => h('div', { class: 'historical-cell' },
          label, h('strong', { text: value })
        ))
      ),
      h('p', { class: 'field-hint' },
        'AF adalah bukti tambahan: ia mengisi material/lingkup yang kosong, dan nilai estimator tetap menang. ',
        'Ukuran, jumlah, status, dan harga tidak diubah. ',
        af.requires_review ? 'Item ini ditandai perlu review.' : 'Perbedaan nilai dicatat sebagai advisory.'
      )
    ));
  }

  form.appendChild(h('div', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('file'), 'Sumber & bukti'),
    h('div', { class: 'form-grid two' },
      h('div', { class: 'field' },
        h('label', { for: 'itemSourceFile' }, 'File sumber'),
        h('input', { id: 'itemSourceFile', name: 'source_file', type: 'text', list: 'sourceDocs', value: source.file || '', placeholder: 'Nama dokumen' }),
        sourceList
      ),
      h('div', { class: 'field' },
        h('label', { for: 'itemSourcePage' }, 'Halaman'),
        h('input', { id: 'itemSourcePage', name: 'source_page', type: 'text', inputmode: 'numeric', value: toInputValue(source.page), placeholder: '—' })
      )
    ),
    h('div', { class: 'evidence-block', style: { marginTop: '9px' } },
      h('div', { class: 'file-line' },
        icon('file'),
        h('span', { text: source.file ? 'Rujukan tersimpan: ' + sourceLabel(source) : 'Belum ada rujukan dokumen.' })
      ),
      findDocumentForSource(source)
        ? h('button', {
          type: 'button',
          class: 'link-btn',
          onClick: () => {
            const target = findDocumentForSource(source);
            if (!target) return;
            if (!isNew && formDirty && !window.confirm('Tutup tanpa menyimpan perubahan?')) return;
            formDirty = false;
            dialog.close();
            state.selectedDocId = target.id;
            goStageDirect('dokumen');
          }
        }, state.auth?.cloud_mode ? 'Daftar dokumen' : 'Lihat dokumen sumber', icon('external'))
        : null
    )
  ));

  const dimensionRows = itemSourceDimensionRows(item);
  const evidenceRows = itemEvidenceRows(item);
  const provenanceBlock = h('div', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('file'), 'Provenans sumber (baca saja)'),
    item.needs_review
      ? h('p', {
        class: 'field-hint warn',
        text: 'Status item berasal dari impor historis; belum ada keputusan eksplisit estimator. Verifikasi lalu ubah status data.'
      })
      : null,
    dimensionRows.length
      ? h('div', { class: 'historical-grid' },
        dimensionRows.map((row) => h('div', { class: 'historical-cell' },
          row.label,
          h('strong', { text: row.value })
        ))
      )
      : h('p', {
        class: 'field-hint',
        text: 'Tidak ada dimensi sumber tersimpan. Dimensi produksi di atas berasal dari QT dan tidak digantikan.'
      }),
    evidenceRows.length
      ? h('div', { style: { marginTop: '10px' } },
        h('div', { class: 'file-line' }, icon('file'), h('span', { text: 'Bukti ekstraksi' })),
        evidenceRows.map((row) => h('p', { class: 'field-hint', text: row.label + ': ' + row.value }))
      )
      : null
  );
  form.appendChild(provenanceBlock);

  const historicalBlock = h('div', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('info'), 'Nilai historis'),
    itemHasHistorical(item)
      ? h('div', {},
        h('div', { class: 'historical-grid' },
          h('div', { class: 'historical-cell' }, 'Harga satuan', h('strong', { text: fmtMoney(historical.unit_price) })),
          h('div', { class: 'historical-cell' }, 'Total', h('strong', { text: fmtMoney(historical.total_price) }))
        ),
        h('p', { class: 'field-hint warn', style: { marginTop: '8px' }, text: 'Diimpor dari QT lama. Bukan harga berlaku, bukan pricelist resmi, dan tidak dipakai menghitung harga saat ini.' })
      )
      : h('p', { class: 'field-hint', text: 'Tidak ada nilai historis untuk item ini.' }),
    h('p', { class: 'field-hint', style: { marginTop: '8px' }, text: (item.components || []).length + ' komponen harga tersimpan. Edit komponen di tahap Harga & QT.' })
  );
  form.appendChild(historicalBlock);

  const proposalBody = h('div', { class: 'form-proposals' });
  const proposalBlock = h('div', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('file'), 'Usulan katalog otomatis'),
    proposalBody
  );
  form.appendChild(proposalBlock);
  let proposalRequested = false;
  const paintProposals = () => {
    proposalBody.replaceChildren();
    proposalBody.appendChild(renderCatalogProposals(item, {
      readOnly: true,
      compact: true,
      onReview: () => {
        if (formDirty && !window.confirm('Tutup tanpa menyimpan perubahan?')) return;
        formDirty = false;
        dialog.close();
        state.pricingItemId = item.id;
        state.componentDraft = null;
        state.componentDraftItemId = null;
        goStageDirect('harga');
      }
    }));
    if (!state.review && !state.reviewLoading && !proposalRequested) {
      proposalRequested = true;
      ensureReviewLoaded().then(() => { if (dialog.open) paintProposals(); });
    }
  };
  paintProposals();

  const fileLine = h('span', { class: 'small muted', text: 'ID ' + item.id });
  const cancelBtn = h('button', { type: 'button', class: 'btn btn-ghost', onClick: requestClose }, 'Batal');
  const deleteBtn = h('button', { type: 'button', class: 'btn btn-danger', onClick: handleDelete }, icon('trash'), 'Hapus');
  const saveBtn = h('button', { type: 'button', class: 'btn btn-primary', onClick: () => form.requestSubmit() }, isNew ? 'Tambah item' : 'Simpan perubahan');
  const hint = h('span', { class: 'small muted' });

  const head = h('div', { class: 'drawer-head' },
    h('div', {},
      h('div', { class: 'eyebrow', text: isNew ? 'Item baru' : 'Detail item' }),
      h('h2', { id: 'itemDialogTitle', text: isNew ? 'Tambah pintu' : (item.code || 'Tanpa kode') })
    ),
    h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Tutup detail item', onClick: requestClose }, icon('x'))
  );

  const body = h('div', { class: 'drawer-body' }, form);
  const foot = h('div', { class: 'drawer-foot' },
    fileLine,
    h('span', { class: 'spacer' }),
    hint,
    isNew ? null : deleteBtn,
    cancelBtn,
    saveBtn
  );

  card.appendChild(head);
  card.appendChild(body);
  card.appendChild(foot);
  form.appendChild(errorBox);

  let formDirty = false;
  const markDirty = () => {
    formDirty = true;
    hint.textContent = 'Belum disimpan';
  };
  form.addEventListener('input', markDirty);
  form.addEventListener('change', markDirty);

  function requestClose() {
    if (formDirty && !window.confirm('Tutup tanpa menyimpan perubahan?')) return;
    formDirty = false;
    dialog.close();
  }
  dialog._requestClose = requestClose;
  dialog.oncancel = (event) => {
    event.preventDefault();
    requestClose();
  };

  async function handleSubmit(event) {
    event.preventDefault();
    errorBox.hidden = true;
    errorBox.textContent = '';
    try {
      const code = form.querySelector('[name="code"]').value.trim();
      if (!code) throw new Error('Kode pintu wajib diisi.');
      const quantity = readOptionalNumber(form, 'quantity', 'Jumlah', { positive: true });
      const width = readOptionalNumber(form, 'width_mm', 'Lebar', { positive: true });
      const height = readOptionalNumber(form, 'height_mm', 'Tinggi', { positive: true });
      const thickness = readOptionalNumber(form, 'thickness_mm', 'Tebal', { positive: true });
      const pageRaw = form.querySelector('[name="source_page"]').value;
      let page = null;
      if (String(pageRaw).trim()) {
        page = readOptionalNumber(form, 'source_page', 'Halaman', { min: 1, integer: true });
      }
      // Source leaf geometry is never edited in the form; keep it verbatim.
      const leafWidths = deepCopy(item.leaf_widths_mm || []);
      const updated = {
        ...deepCopy(item),
        code,
        description: form.querySelector('[name="description"]').value.trim(),
        quantity,
        width_mm: width,
        height_mm: height,
        thickness_mm: thickness,
        leaf_widths_mm: leafWidths,
        core: form.querySelector('[name="core"]').value.trim() || null,
        substrate: form.querySelector('[name="substrate"]').value.trim() || null,
        finishing: form.querySelector('[name="finishing"]').value.trim() || null,
        panel_series: form.querySelector('[name="panel_series"]').value || null,
        series_provenance: {
          source: 'manual',
          raw: item.series_provenance && item.series_provenance.raw ? item.series_provenance.raw : null
        },
        design_type: form.querySelector('[name="design_type"]').value || null,
        glass_specs: collectSpecRows(form.querySelector('[data-spec-group="glass"]'), 'Glass'),
        louver_specs: collectSpecRows(form.querySelector('[data-spec-group="louver"]'), 'Louver'),
        edging_type: form.querySelector('[name="edging_type"]').value || null,
        edging_material: form.querySelector('[name="edging_type"]').value === 'none'
          ? null : (form.querySelector('[name="edging_material"]').value || null),
        scope: form.querySelector('[name="scope"]').value.trim() || null,
        frame_type: form.querySelector('[name="frame_type"]').value || null,
        frame_profile: form.querySelector('[name="frame_profile"]').value.trim() || null,
        frame_thickness_mm: readOptionalNumber(form, 'frame_thickness_mm', 'Tebal kusen', { positive: true }),
        frame_wall_mm: readOptionalNumber(form, 'frame_wall_mm', 'Dinding kusen', { positive: true }),
        frame_joint: form.querySelector('[name="frame_joint"]').value.trim() || null,
        frame_scope: form.querySelector('[name="frame_scope"]').value || 'unknown',
        mikiri_wall_mm: readOptionalNumber(form, 'mikiri_wall_mm', 'Mikiri dinding', { positive: true }),
        mikiri_sides: form.querySelector('[name="mikiri_sides"]').value || null,
        cover_length_mm: readOptionalNumber(form, 'cover_length_mm', 'Panjang cover', { positive: true }),
        cover_sides: form.querySelector('[name="cover_sides"]').value || null,
        groove_lines: readOptionalNumber(form, 'groove_lines', 'Jumlah alur', { min: 0, integer: true }),
        status: form.querySelector('[name="status"]').value,
        source: {
          ...(source && typeof source === 'object' ? source : {}),
          file: form.querySelector('[name="source_file"]').value.trim() || null,
          page
        },
        historical: historical,
        components: Array.isArray(item.components) ? deepCopy(item.components) : []
      };
      delete updated.pricing;

      const currentItems = (state.project.items || []).map((entry) => deepCopy(entry));
      const index = currentItems.findIndex((entry) => entry.id === updated.id);
      if (index >= 0) currentItems[index] = updated;
      else currentItems.push(updated);

      saveBtn.disabled = true;
      saveBtn.textContent = 'Menyimpan…';
      const data = await api.patchProject(state.project.id, { items: prepareItemsForPatch(currentItems) });
      applyProjectPayload(data);
      state.componentDraft = null;
      state.componentDraftItemId = null;
      state.componentDirty = false;
      formDirty = false;
      dialog.close();
      renderAll();
      refreshProjectListSilently();
      toast(isNew ? 'Item ditambahkan.' : 'Perubahan item disimpan.');
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
      saveBtn.disabled = false;
      saveBtn.textContent = isNew ? 'Tambah item' : 'Simpan perubahan';
      requestAnimationFrame(() => errorBox.scrollIntoView({ block: 'center', behavior: 'smooth' }));
    }
  }

  async function handleDelete() {
    if (!window.confirm('Hapus item ' + (item.code || 'ini') + '? Tindakan ini langsung disimpan.')) return;
    try {
      deleteBtn.disabled = true;
      const remaining = (state.project.items || []).filter((entry) => entry.id !== item.id);
      const data = await api.patchProject(state.project.id, { items: prepareItemsForPatch(remaining) });
      applyProjectPayload(data);
      state.componentDraft = null;
      state.componentDraftItemId = null;
      state.componentDirty = false;
      formDirty = false;
      dialog.close();
      renderAll();
      refreshProjectListSilently();
      toast('Item dihapus.');
    } catch (error) {
      deleteBtn.disabled = false;
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    }
  }

  form.addEventListener('submit', handleSubmit);
  dialog.showModal();
  const firstField = form.querySelector('input[name="code"]');
  if (firstField) firstField.focus({ preventScroll: true });
}

/* ------------------------------------------------------------------ */
/* Review Pembacaan (satu halaman sebelum QT)                          */
/* ------------------------------------------------------------------ */

const REVIEW_FIELD_LABELS = {
  code: 'Kode',
  description: 'Deskripsi',
  quantity: 'Jumlah',
  quantity_unit: 'Satuan jumlah',
  width_mm: 'Lebar (mm)',
  height_mm: 'Tinggi (mm)',
  thickness_mm: 'Tebal (mm)',
  leaf_widths_mm: 'Lebar daun sumber (mm)',
  core: 'Core',
  substrate: 'Substrat',
  finishing: 'Finishing',
  scope: 'Lingkup',
  frame_type: 'Jenis kusen',
  frame_profile: 'Profil kusen',
  frame_thickness_mm: 'Tebal kusen (mm)',
  frame_wall_mm: 'Dinding kusen (mm)',
  frame_joint: 'Sambungan kusen',
  frame_scope: 'Lingkup kusen',
  mikiri_wall_mm: 'Dinding mikiri (mm)',
  mikiri_sides: 'Sisi mikiri',
  cover_length_mm: 'Panjang cover (mm)',
  cover_sides: 'Sisi cover',
  groove_lines: 'Jumlah alur',
  panel_series: 'Finishing / seri panel',
  design_type: 'Design pintu',
  glass_specs: 'Glass — geometri',
  louver_specs: 'Louver — geometri',
  edging_material: 'Edging — material',
  edging_type: 'Edging — tipe'
};

const REVIEW_NUMERIC_FIELDS = new Set([
  'quantity', 'width_mm', 'height_mm', 'thickness_mm',
  'frame_thickness_mm', 'frame_wall_mm', 'mikiri_wall_mm',
  'cover_length_mm', 'groove_lines'
]);

function reviewValueText(value, field) {
  if (value === null || value === undefined || value === '') return '—';
  if (Array.isArray(value)) {
    if (!value.length) return '—';
    return value.map((entry) => fmtNum(entry)).join(' + ') + (field === 'leaf_widths_mm' ? ' mm' : '');
  }
  if (isNum(value)) return fmtNum(value, String(value).includes('.') ? 2 : 0);
  return String(value);
}

function reviewProvenanceLabel(value) {
  if (value === 'historical_import') return 'Impor historis';
  if (value === 'extraction') return 'Hasil ekstraksi';
  if (value === 'manual') return 'Input manual';
  return titleCase(value || 'Tidak diketahui');
}

function reviewStatusTone(review) {
  if (review.accepted) return { value: 'approved', label: 'Diterima' };
  if (review.status === 'invalidated') return { value: 'blocked', label: 'Perlu diulang' };
  if (review.status === 'draft') return { value: 'partial', label: 'Draf tersimpan' };
  return { value: 'open', label: 'Belum diterima' };
}

function setReviewData(data) {
  if (!data) return;
  const review = data.review && data.review.project_id ? data.review : data;
  if (!review || !review.project_id) return;
  state.review = review;
  if (!state.reviewNote && review.note) state.reviewNote = review.note;
}

async function ensureReviewLoaded(force) {
  if (!state.project || state.reviewLoading) return;
  if (state.review && !force) return;
  state.reviewLoading = true;
  state.reviewError = null;
  try {
    const data = await api.getReview(state.project.id);
    setReviewData(data);
  } catch (error) {
    state.reviewError = error.message;
  } finally {
    state.reviewLoading = false;
    if (['review', 'harga', 'data'].includes(state.stage)) renderAll();
  }
}

async function refreshReview(force) {
  state.reviewLoading = false;
  await ensureReviewLoaded(force !== false);
  if (state.stage === 'review') renderAll();
}

/* ------------------------------------------------------------------ */
/* Diagnostik harga: peringatan dulu, rincian, lalu lengkapi field     */
/* ------------------------------------------------------------------ */

async function ensureDiagnosticsLoaded(force) {
  if (!state.project || state.diagnosticsLoading) return;
  if (state.diagnostics && !force) return;
  state.diagnosticsLoading = true;
  state.diagnosticsError = null;
  try {
    state.diagnostics = await api.getDiagnostics(state.project.id);
  } catch (error) {
    state.diagnosticsError = error.message;
  } finally {
    state.diagnosticsLoading = false;
    if (['review', 'harga', 'data'].includes(state.stage)) renderAll();
  }
}

function refreshDiagnostics() {
  state.diagnostics = null;
  return ensureDiagnosticsLoaded(true);
}

function diagnosticStageBadge(stage) {
  if (stage === 'final_approval') {
    return h('span', { class: 'badge badge-warn', title: 'Tidak menghalangi perhitungan; hanya menahan keputusan final' }, 'Perlu approval');
  }
  return h('span', { class: 'badge badge-danger', title: 'Menghalangi perhitungan harga' }, 'Menghambat hitung');
}

function diagnosticCauseChip(group) {
  const labels = group.cause_labels && Object.keys(group.cause_labels).length
    ? Object.values(group.cause_labels)
    : [group.primary_cause].filter(Boolean);
  return h('span', { class: 'diag-cause', text: labels.join(' · ') });
}

function diagnosticEvidenceList(entries) {
  const items = (entries || []).filter((entry) => entry && (entry.source_file || entry.excerpt));
  if (!items.length) return null;
  return h('ul', { class: 'diag-evidence' }, items.slice(0, 6).map((entry) => h('li', {},
    h('span', { class: 'diag-evidence-kind', text: entry.kind === 'catalog' ? 'Katalog' : entry.kind === 'af' ? 'AF' : 'Dokumen' }),
    h('span', { text: ' ' + (entry.source_file || 'sumber tidak bernama')
      + (entry.page ? ' · hal. ' + entry.page : '')
      + (entry.note ? ' · ' + entry.note : '') }),
    entry.excerpt ? h('em', { class: 'diag-evidence-excerpt', text: entry.excerpt }) : null
  )));
}

function diagnosticCatalogNote(group) {
  const references = group.catalog_references || [];
  if (!references.length) return null;
  return h('div', { class: 'diag-catalog' },
    h('strong', { text: 'Rujukan katalog' }),
    references.slice(0, 3).map((reference) => h('div', { class: 'small muted', text:
      [reference.section ? '§' + reference.section : null,
       reference.page ? 'hal. ' + reference.page : null,
       reference.thickness_mm ? 't' + reference.thickness_mm + ' mm' : null,
       reference.single_leaf_max_mm ? 'maks 1 daun ' + reference.single_leaf_max_mm + ' mm' : null,
       reference.note].filter(Boolean).join(' · ') }))
  );
}

function diagnosticCompletionForm(group) {
  if (!diagnosticEditableField(group.field, group.scope)) {
    return h('div', { class: 'diag-not-editable' },
      h('p', { class: 'small muted', text: 'Field ini tidak diisi lewat formulir ini: bukan kolom item yang tersimpan, atau butuh alokasi/approval estimator. Aplikasi tidak menebak angka.' }),
      h('div', { class: 'diag-actions' },
        h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onClick: () => goStage('data') },
          'Buka Data Pintu'),
        h('button', { type: 'button', class: 'btn btn-ghost btn-sm', onClick: () => goStage('review') },
          'Buka Review Pembacaan')
      )
    );
  }
  const field = group.field;
  const draft = state.diagnosticDraft || (state.diagnosticDraft = {});
  if (draft[field] === undefined) {
    const suggested = (group.affected_items || []).map((entry) => entry.suggested_value)
      .find((value) => value !== null && value !== undefined);
    draft[field] = suggested === undefined || suggested === null ? ''
      : Array.isArray(suggested) ? suggested.join(', ') : String(suggested);
  }
  const isProject = group.scope === 'project';
  const targets = isProject ? [] : diagnosticBulkTargets(state.diagnostics, field);
  const busy = state.diagnosticBusy === field;
  const inputType = isProject ? 'date' : 'text';
  const help = isProject
    ? 'Tanggal PO menentukan validitas katalog 2027; mengubahnya menghitung ulang semua item.'
    : targets.length
      ? targets.length + ' item masih kosong: ' + targets.map((entry) => entry.code || entry.item_id).join(', ')
        + '. Nilai yang sudah terisi tidak diubah.'
      : 'Semua item yang berlaku sudah berisi nilai ini; tidak ada yang ditimpa.';
  if (!isProject && !targets.length) {
    return h('div', { class: 'diag-not-editable' },
      h('p', { class: 'small muted', text: help }),
      h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onClick: () => focusDiagnosticItems(group) },
        'Periksa item terkait')
    );
  }
  return h('form', { class: 'diag-form', onSubmit: (event) => submitDiagnosticCompletion(event, group) },
    h('label', { class: 'diag-form-label', for: 'diag-input-' + field, text: (group.label || field) + (isProject ? ' (YYYY-MM-DD)' : '') }),
    h('input', {
      id: 'diag-input-' + field,
      class: 'input',
      type: inputType,
      value: draft[field],
      placeholder: '',
      onInput: (event) => { draft[field] = event.target.value; },
      'aria-describedby': 'diag-help-' + field,
    }),
    h('p', { id: 'diag-help-' + field, class: 'small muted', text: help }),
    h('div', { class: 'diag-actions' },
      h('button', { type: 'submit', class: 'btn btn-primary btn-sm', disabled: busy || !targets.length && !isProject },
        busy ? 'Menghitung ulang…' : (isProject ? 'Simpan tanggal & hitung ulang' : 'Isi ' + targets.length + ' field kosong & hitung ulang')),
      h('span', { class: 'small muted', text: 'Hanya field kosong yang diisi; approval komponen tetap terpisah.' })
    )
  );
}

function focusDiagnosticItems(group) {
  const first = (group.affected_items || [])[0];
  if (!first) return;
  state.pricingItemId = first.item_id;
  goStage('data');
}

function renderDiagnosticFieldCard(group) {
  const open = state.diagnosticOpenField === group.field;
  const card = h('article', { class: 'diag-field' + (open ? ' is-open' : '') });
  card.appendChild(h('button', {
    type: 'button',
    class: 'diag-field-head',
    'aria-expanded': open ? 'true' : 'false',
    onClick: () => {
      const willOpen = !open;
      state.diagnosticOpenField = willOpen ? group.field : null;
      state.diagnosticFieldError = null;
      renderView();
      if (willOpen && typeof document.getElementById === 'function') {
        const input = document.getElementById('diag-input-' + group.field);
        if (input && typeof input.focus === 'function') input.focus();
      }
    },
  },
    h('span', { class: 'diag-field-label', text: (group.label || group.field) + (group.count ? ' · ' + group.count + ' item' : '') }),
    diagnosticStageBadge(group.stage),
    diagnosticCauseChip(group),
    h('span', { class: 'diag-chevron', text: open ? '−' : '+' })
  ));
  if (!open) {
    if (group.message) card.appendChild(h('p', { class: 'diag-field-message', text: group.message }));
    return card;
  }
  card.appendChild(h('p', { class: 'diag-field-message', text: group.message || '' }));
  if (group.why && group.why !== group.message) {
    card.appendChild(h('p', { class: 'diag-field-why', text: group.why }));
  }
  const codes = (group.affected_items || []).slice(0, 8)
    .map((entry) => entry.code || entry.item_id).filter(Boolean);
  if (codes.length) {
    card.appendChild(h('p', { class: 'small muted', text: 'Kode terdampak: ' + codes.join(', ')
      + ((group.affected_items || []).length > codes.length ? '…' : '') }));
  }
  const evidence = diagnosticEvidenceList(group.evidence);
  if (evidence) card.appendChild(evidence);
  const catalog = diagnosticCatalogNote(group);
  if (catalog) card.appendChild(catalog);
  if (state.diagnosticFieldError && state.diagnosticOpenField === group.field) {
    card.appendChild(h('div', { class: 'notice notice-danger', text: state.diagnosticFieldError }));
  }
  card.appendChild(diagnosticCompletionForm(group));
  return card;
}

function partialEstimateView(document) {
  const summary = diagnosticWarningSummary(document);
  return {
    known: summary.known,
    reference: summary.reference,
    verified: summary.verified,
    coverage: summary.coverage,
    status_label: summary.status_label,
    unknown_roles: summary.unknown_roles,
    base_subtotal: summary.base_subtotal,
    addon_subtotal: summary.addon_subtotal,
    conditional: summary.conditional,
    validity_warnings: summary.validity_warnings,
    roles: (summary.by_role || []).map((entry) => ({
      role: entry.role,
      label: entry.role_label || entry.role,
      kind: entry.kind,
      status: entry.status,
      unit_price: isNum(entry.unit_price) ? entry.unit_price : null,
      amount: isNum(entry.amount) ? entry.amount : null,
      reference_amount: isNum(entry.reference_amount) ? entry.reference_amount : null,
      included: entry.included === true,
      note: entry.note || null
    }))
  };
}

function renderPartialEstimateCard(document) {
  const view = partialEstimateView(document);
  if (view.known === null && view.reference === null && !view.roles.length) return null;
  const card = h('div', { class: 'diag-estimate-card diag-estimate-' + view.coverage });
  card.appendChild(h('div', { class: 'diag-estimate-top' },
    h('div', {},
      h('div', { class: 'diag-estimate-eyebrow', text: 'Subtotal diketahui' }),
      h('div', { class: 'diag-estimate-amount', text: view.known !== null ? fmtMoney(view.known) : 'Belum ada' }),
      view.conditional
        ? h('div', { class: 'diag-estimate-note', text: 'Kondisional: tanggal PO belum dikonfirmasi.' })
        : null
    ),
    h('span', { class: 'diag-estimate-badge diag-estimate-badge-' + view.coverage,
                text: view.status_label })
  ));
  if (view.unknown_roles.length) {
    card.appendChild(h('p', { class: 'diag-estimate-unknown' },
      'Belum termasuk: ',
      h('strong', { text: view.unknown_roles.join(', ') }),
      '. Peran ini tetap kosong (bukan Rp0) dan ditambahkan setelah rate jelas.'));
  }
  if (view.base_subtotal !== null || view.addon_subtotal !== null) {
    card.appendChild(h('p', { class: 'diag-estimate-split' },
      'Base ' + (view.base_subtotal !== null ? fmtMoney(view.base_subtotal) : 'belum ada rate'),
      ' · Add-on ' + (view.addon_subtotal !== null ? fmtMoney(view.addon_subtotal) : 'belum ada rate')));
  }
  if (view.reference !== null) {
    card.appendChild(h('p', { class: 'diag-estimate-reference' },
      'Harga acuan ' + fmtMoney(view.reference)
      + ': tidak dijumlahkan karena ukuran/spesifikasi belum cocok.'));
  }
  if (view.roles.length) {
    card.appendChild(h('ul', { class: 'diag-role-list' }, view.roles.map((role) =>
      h('li', { class: 'diag-role-row diag-role-' + role.status },
        h('span', { class: 'diag-role-name', text: role.label }),
        h('span', { class: 'diag-role-kind', text: role.kind === 'base' ? 'base' : role.kind === 'addon' ? 'add-on' : 'lain' }),
        h('span', { class: 'diag-role-value', text:
          role.included && role.unit_price !== null ? fmtMoney(role.unit_price) + ' / unit'
            + (role.status === 'partial' ? ' (sebagian)' : '')
          : role.status === 'reference' && role.reference_amount !== null ? 'acuan ' + fmtMoney(role.reference_amount)
          : 'belum ada rate' })
      ))));
  }
  if (view.validity_warnings.length) {
    card.appendChild(h('p', { class: 'diag-estimate-validity', text: view.validity_warnings.join(' ') }));
  }
  return card;
}

function renderEstimateSummaryStrip(document, options) {
  if (!document) return null;
  const opts = options || {};
  const project = state.project || {};
  const itemCount = isNum(opts.itemCount) ? opts.itemCount : (project.items || []).length;
  const view = estimateSummaryView(document, itemCount);
  const percent = isNum(view.coveredItems) && isNum(view.totalItems) && view.totalItems > 0
    ? Math.round((view.coveredItems / view.totalItems) * 100)
    : 0;

  return h('section', { class: 'estimate-strip is-' + view.coverage, 'aria-label': 'Subtotal diketahui' },
    h('div', { class: 'estimate-main' },
      h('div', { class: 'estimate-label', text: 'Subtotal diketahui' }),
      h('div', { class: 'estimate-amount', text: view.knownText }),
      h('div', { class: 'estimate-tags' },
        h('span', { class: 'badge ' + (view.coverage === 'complete' ? 'badge-approved' : 'badge-open'), text: view.statusLabel }),
        view.conditional ? h('span', { class: 'estimate-conditional', text: 'bersyarat' }) : null
      )
    ),
    h('div', { class: 'estimate-coverage' },
      h('div', { class: 'estimate-coverage-top' },
        h('strong', { text: isNum(view.coveredItems) ? view.coveredItems + ' / ' + view.totalItems : '—' }),
        h('span', { text: 'item punya angka' })
      ),
      h('div', { class: 'estimate-track', 'aria-hidden': 'true' }, h('span', { style: { width: percent + '%' } })),
      h('div', { class: 'estimate-note', text: view.remainingText })
    ),
    h('div', { class: 'estimate-side' },
      view.unknownText ? h('p', { class: 'estimate-unknown', text: view.unknownText }) : null,
      view.reference !== null
        ? h('p', { class: 'estimate-note', text: 'Harga acuan ' + fmtMoney(view.reference) + ' tidak dijumlahkan.' })
        : null,
      opts.action
        ? h('button', {
          type: 'button',
          class: 'btn btn-sm btn-secondary',
          onClick: () => goStage(opts.action.stage)
        }, opts.action.label, icon('arrow-right'))
        : null
    )
  );
}

function renderDiagnosticWarningPanel(context) {
  const document = state.diagnostics;
  if (!document) {
    if (state.diagnosticsLoading) {
      return h('div', { class: 'panel diag-panel diag-loading' }, h('p', { text: 'Memeriksa alasan harga belum dapat dihitung…' }));
    }
    if (state.diagnosticsError) {
      return h('div', { class: 'notice notice-warn' },
        h('div', {}, h('strong', { text: 'Diagnostik harga tidak dapat dimuat' }),
          h('p', { text: state.diagnosticsError }),
          h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onClick: () => refreshDiagnostics() }, 'Coba lagi')));
    }
    return null;
  }
  const summary = diagnosticWarningSummary(document);
  const open = state.diagnosticExpanded === true;
  const fields = summary.blocking_fields || [];
  const advisoryFields = summary.advisory_fields || [];
  const panel = h('section', { class: 'panel diag-panel', 'aria-live': 'polite' });
  panel.appendChild(h('div', { class: 'diag-head' },
    h('div', { class: 'diag-head-main' },
      h('div', { class: 'diag-eyebrow', text: context === 'harga' ? 'Rincian estimasi' : 'Rincian pembacaan' }),
      h('h2', { class: 'diag-headline', text: summary.calculation
        ? summary.calculation + ' field menghambat perhitungan'
        : (summary.estimate !== null ? 'Tidak ada penghambat hitung' : 'Harga belum dapat dihitung') }),
      h('div', { class: 'diag-metrics' },
        h('span', { class: 'diag-metric' }, h('strong', { text: String(summary.calculation) }), ' perlu data'),
        h('span', { class: 'diag-metric' }, h('strong', { text: String(summary.approval) }), ' perlu approval'),
        summary.advisory
          ? h('span', { class: 'diag-metric' }, h('strong', { text: String(summary.advisory) }), ' advisory (tidak memblokir)')
          : null,
        summary.unknown_roles.length
          ? h('span', { class: 'diag-metric' }, 'belum termasuk ', h('strong', { text: summary.unknown_roles.join(', ') }))
          : null,
        summary.excluded ? h('span', { class: 'diag-metric' }, h('strong', { text: String(summary.excluded) }), ' baris dikecualikan') : null
      )
    ),
    h('button', {
      type: 'button',
      class: 'btn btn-ghost btn-sm',
      'aria-expanded': open ? 'true' : 'false',
      onClick: () => { state.diagnosticExpanded = !open; renderView(); }
    }, open ? 'Tutup' : 'Buka rincian', icon(open ? 'chevron-down' : 'chevron-right'))
  ));
  if (state.diagnosticNotice) {
    panel.appendChild(h('div', { class: 'notice notice-success diag-notice', text: state.diagnosticNotice }));
  }
  if (open) {
    const estimateCard = renderPartialEstimateCard(document);
    if (estimateCard) panel.appendChild(estimateCard);
    if (!fields.length) {
      panel.appendChild(h('p', { class: 'small muted', text: summary.excluded
        ? 'Tidak ada peringatan field: semua baris proyek dikecualikan oleh lingkup AF sehingga tidak ada harga yang dihitung.'
        : 'Tidak ada field yang menghambat perhitungan.' }));
    } else {
      panel.appendChild(h('div', { class: 'diag-fields' }, fields.map(renderDiagnosticFieldCard)));
    }
    if (advisoryFields.length) {
      panel.appendChild(h('div', { class: 'notice notice-info diag-advisory' },
        h('div', {},
          h('strong', { text: 'Catatan advisory (tidak memblokir)' }),
          h('ul', { class: 'vera-reason-list' }, advisoryFields.map((entry) => h('li', {
            text: (entry.message || entry.why || entry.label || entry.field || 'Catatan proyek')
          }))))));
    }
  } else {
    panel.appendChild(h('p', { class: 'diag-teaser', text: fields.length
      ? fields.length + ' kelompok field dapat dilengkapi dari sini. Data yang sudah terisi tidak ditimpa.'
      : (advisoryFields.length
        ? advisoryFields.length + ' catatan advisory tersedia; tidak memblokir perhitungan atau QT.'
        : 'Tidak ada field yang menghambat perhitungan.') }));
  }
  if (state.diagnosticsError) panel.appendChild(h('p', { class: 'small muted', text: state.diagnosticsError }));
  return panel;
}

async function submitDiagnosticCompletion(event, group) {
  event.preventDefault();
  const field = group.field;
  const draft = state.diagnosticDraft || {};
  const raw = String(draft[field] === undefined ? '' : draft[field]).trim();
  state.diagnosticFieldError = null;
  if (!raw) {
    state.diagnosticFieldError = 'Isi nilai terlebih dahulu; aplikasi tidak menebak angka.';
    renderView();
    return;
  }
  const entry = { field: field };
  try {
    if (field === 'po_date') {
      entry.value = raw;
    } else if (REVIEW_NUMERIC_FIELDS.has(field)) {
      const value = parseLocaleNumber(raw);
      if (!isNum(value)) throw new Error((group.label || field) + ' harus berupa angka.');
      entry.value = value;
    } else {
      entry.value = raw;
    }
  } catch (error) {
    state.diagnosticFieldError = error.message;
    renderView();
    return;
  }
  const targets = field === 'po_date' ? [] : diagnosticBulkTargets(state.diagnostics, field);
  if (field === 'po_date') {
    const confirmed = window.confirm('Simpan tanggal PO ' + raw + ' dan hitung ulang? Validitas katalog 2027 dihitung dari tanggal ini.');
    if (!confirmed) return;
  } else {
    if (!targets.length) {
      state.diagnosticFieldError = 'Tidak ada field kosong pada item yang berlaku; nilai yang sudah terisi tidak diubah.';
      renderView();
      return;
    }
    const codes = targets.map((target) => target.code || target.item_id).join(', ');
    const confirmed = window.confirm('Isi ' + (group.label || field) + ' = ' + raw + ' pada '
      + targets.length + ' item (' + codes + ')? Hanya field kosong yang diisi; nilai estimator tidak diubah.');
    if (!confirmed) return;
    entry.item_ids = targets.map((target) => target.item_id);
  }
  state.diagnosticBusy = field;
  renderView();
  try {
    const data = await api.completeFields(state.project.id, { entries: [entry] });
    applyProjectPayload(data);
    state.diagnostics = data.diagnostics || null;
    const applied = Array.isArray(data.applied) ? data.applied.length : 0;
    const skipped = Array.isArray(data.skipped) ? data.skipped.length : 0;
    state.diagnosticNotice = (group.label || field) + ' tersimpan pada ' + applied + ' isian'
      + (skipped ? '; ' + skipped + ' dilewati karena sudah terisi' : '')
      + '. Harga, review, dan diagnostik dihitung ulang otomatis.';
    state.diagnosticOpenField = null;
    delete (state.diagnosticDraft || {})[field];
    toast('Field terisi. Perhitungan dan Review Pembacaan dimuat ulang.');
  } catch (error) {
    state.diagnosticFieldError = error.status === 404
      ? 'Server yang berjalan belum memuat endpoint pengisian field. Mulai ulang server lokal sekali agar fitur ini aktif; data proyek tidak berubah.'
      : error.message;
  } finally {
    state.diagnosticBusy = null;
    renderAll();
  }
}

function reviewItemById(itemId) {
  return (state.project?.items || []).find((item) => item.id === itemId) || null;
}

async function patchReviewItemChanges(itemId, changes) {
  const items = (state.project?.items || []).map((item) => {
    if (item.id !== itemId) return item;
    const updated = deepCopy(item);
    for (const [field, value] of Object.entries(changes)) updated[field] = value;
    return updated;
  });
  const data = await api.patchProject(state.project.id, { items: prepareItemsForPatch(items) });
  applyProjectPayload(data);
  state.reviewConfirmed = false;
  state.reviewNotice = 'Perubahan tersimpan. Review yang pernah diterima otomatis dibatalkan.';
}

async function saveReviewGap(event, item, inputs) {
  event.preventDefault();
  state.reviewFieldError = null;
  const changes = {};
  try {
    for (const [field, input] of Object.entries(inputs)) {
      const raw = String(input.value || '').trim();
      if (!raw) continue;
      if (field === 'leaf_widths_mm') continue;
      if (REVIEW_NUMERIC_FIELDS.has(field)) {
        const value = parseLocaleNumber(raw);
        if (!isNum(value)) throw new Error(REVIEW_FIELD_LABELS[field] + ' harus berupa angka.');
        changes[field] = value;
      } else {
        changes[field] = raw;
      }
    }
    if (!Object.keys(changes).length) throw new Error('Isi minimal satu field.');
  } catch (error) {
    state.reviewFieldError = error.message;
    renderView();
    return;
  }
  state.reviewBusy = 'item-' + item.id;
  renderView();
  try {
    await patchReviewItemChanges(item.id, changes);
    state.reviewNote = state.reviewNote || '';
    toast('Field item ' + (item.code || '') + ' diperbarui. Periksa kembali lalu terima review.');
  } catch (error) {
    state.reviewFieldError = error.message;
  } finally {
    state.reviewBusy = null;
    renderAll();
  }
}

async function applyCatalogProposal(item, proposal) {
  const component = proposal && proposal.proposed_component;
  if (!component || !component.catalog_id) return;
  const manual = (item.components || []).filter((entry) => entry && !entry.catalog_id);
  let replace = false;
  if (manual.length) {
    if (!window.confirm('Item ini punya ' + manual.length + ' komponen manual. Ganti komponen manual dengan usulan katalog? Tindakan ini menghapus komponen manual dari item.')) return;
    replace = true;
  } else if (!window.confirm('Tambahkan komponen usulan ' + (proposal.label || proposal.entry_id) + '? Komponen tetap belum disetujui dan harus dicentang Setuju di Harga & QT.')) {
    return;
  }
  state.reviewBusy = 'catalog-' + item.id;
  state.reviewError = null;
  state.reviewFieldError = null;
  renderView();
  try {
    const data = await api.adoptCatalogProposals(state.project.id, item.id, {
      roles: [proposal.role],
      entry_ids: [component.catalog_id],
      replace
    });
    if (data && data.project) applyProjectPayload(data);
    state.componentDraft = null;
    state.componentDraftItemId = null;
    state.componentDirty = false;
    state.reviewNotice = 'Usulan katalog ditambahkan sebagai komponen draf; masih perlu disetujui.';
    state.reviewConfirmed = false;
    await ensureReviewLoaded(true);
    toast('Usulan ditambahkan sebagai komponen draf. Masih harus dicentang Setuju.');
  } catch (error) {
    state.reviewFieldError = error.message;
    toast(error.message, 'error');
    await ensureReviewLoaded(true);
  } finally {
    state.reviewBusy = null;
    renderAll();
  }
}

function reviewItemsIndex() {
  const items = state.review && Array.isArray(state.review.items) ? state.review.items : [];
  const index = {};
  items.forEach((item) => {
    if (item && item.id) index[item.id] = item;
  });
  return index;
}

function catalogProposalsFor(item) {
  const direct = item && Array.isArray(item.catalog_proposals) ? item.catalog_proposals : [];
  if (direct.length) return direct;
  const reviewItem = reviewItemsIndex()[item && item.id];
  return reviewItem && Array.isArray(reviewItem.catalog_proposals) ? reviewItem.catalog_proposals : [];
}

function itemCatalogIds(item) {
  return new Set((item && Array.isArray(item.components) ? item.components : [])
    .map((component) => component.catalog_id)
    .filter(Boolean));
}

function roleLabel(role) {
  return {
    panel: 'Panel pintu',
    core: 'Inti pintu',
    finish: 'Finishing',
    frame: 'Kusen',
    grooving: 'Alur',
    cover: 'Penutup/kusen',
    edging: 'Edging'
  }[role] || 'Komponen katalog';
}

function proposalValidityText(validity) {
  if (!validity) return null;
  const range = [validity.valid_from, validity.valid_to].filter(Boolean).join(' – ');
  if (!range && validity.applies_to_item === true) return 'masa berlaku cocok';
  if (!range && validity.valid_today === false) return 'di luar masa berlaku';
  if (!range) return null;
  const status = validity.applies_to_item ? 'masa berlaku cocok'
    : (validity.valid_today === false ? 'di luar masa berlaku' : 'masa berlaku belum dicocokkan');
  return 'berlaku ' + range + ' · ' + status;
}

function renderCatalogProposals(item, options) {
  const opts = options || {};
  const proposals = catalogProposalsFor(item);
  const ownedIds = itemCatalogIds(item);
  const wrap = h('div', { class: 'catalog-proposals' + (opts.compact ? ' is-compact' : '') });
  wrap.appendChild(h('div', { class: 'catalog-proposals-head' },
    h('div', {},
      h('h4', { class: 'section-title', text: 'Usulan komponen dari katalog' }),
      h('p', { class: 'catalog-proposals-sub', text: 'Dicocokkan server dari substrat, seri, tebal, ukuran, dan jumlah item. Usulan tidak pernah diterapkan otomatis dan tidak masuk total sebelum disetujui.' })
    ),
    h('span', { class: 'spacer' }),
    h('span', { class: 'badge badge-quiet', text: 'bukan harga final' })
  ));
  if (state.reviewLoading && !state.review) {
    wrap.appendChild(h('div', { class: 'catalog-proposals-state' }, spinner(), h('span', { text: 'Memuat usulan dari server…' })));
    return wrap;
  }
  if (state.reviewError && !proposals.length) {
    wrap.appendChild(h('div', { class: 'catalog-proposals-state is-error' },
      icon('alert'),
      h('span', { text: 'Usulan tidak dapat dimuat: ' + state.reviewError }),
      h('button', { type: 'button', class: 'btn btn-sm btn-ghost', onClick: () => refreshReview(true) }, 'Coba lagi')
    ));
    return wrap;
  }
  if (!proposals.length) {
    wrap.appendChild(h('div', { class: 'catalog-proposals-state' },
      icon('info'),
      h('div', {},
        h('strong', { text: 'Server tidak mengusulkan komponen katalog untuk item ini.' }),
        h('p', { text: 'Substrat, seri, tebal, atau ukuran belum lengkap/tidak cocok dengan katalog panel. Lengkapi data pintu, atau tambahkan komponen manual di bawah. Tidak ada harga yang diisi otomatis.' })
      )
    ));
    return wrap;
  }
  wrap.appendChild(h('div', { class: 'catalog-proposals-list' },
    proposals.map((proposal) => {
      const component = proposal.proposed_component;
      const owned = component && component.catalog_id && ownedIds.has(component.catalog_id);
      const busy = state.reviewBusy === 'catalog-' + item.id;
      const blockers = Array.isArray(proposal.blockers) ? proposal.blockers.filter(Boolean) : [];
      const reasons = Array.isArray(proposal.reasons) ? proposal.reasons.filter(Boolean) : [];
      return h('div', { class: 'catalog-proposal' },
        h('div', { class: 'catalog-proposal-head' },
          h('div', { class: 'catalog-proposal-title' },
            h('strong', { text: proposal.label || roleLabel(proposal.role) }),
            proposal.label ? h('span', { class: 'catalog-proposal-role', text: roleLabel(proposal.role) }) : null,
            h('span', { class: 'badge ' + badgeClass(owned ? 'approved' : proposal.status), text: owned ? 'Sudah ditambahkan' : humanStatus(proposal.status) })
          ),
          proposal.rate !== null && proposal.rate !== undefined
            ? h('div', { class: 'catalog-proposal-rate' }, fmtMoney(proposal.rate),
              h('span', { class: 'small muted', text: proposal.unit ? ' / ' + proposal.unit : '' }))
            : h('div', { class: 'catalog-proposal-rate muted', text: 'harga tidak pasti' })
        ),
        proposal.entry_id ? h('div', { class: 'catalog-proposal-source' },
          h('span', { text: 'Sumber: ' + proposal.entry_id }),
          proposal.pricelist && proposal.pricelist.title ? h('span', { text: proposal.pricelist.title }) : null,
          isNum(proposal.page) ? h('span', { text: 'hal. ' + proposal.page }) : null,
          proposal.section ? h('span', { text: '§' + proposal.section }) : null,
          proposalValidityText(proposal.validity) ? h('span', { text: proposalValidityText(proposal.validity) }) : null
        ) : null,
        reasons.length ? h('ul', { class: 'catalog-proposal-reasons' },
          reasons.slice(0, 3).map((reason) => h('li', { text: String(reason) }))) : null,
        isNum(proposal.proposed_quantity) ? h('p', { class: 'catalog-proposal-qty', text:
          'Usulan ' + fmtNum(proposal.proposed_quantity) + (proposal.unit ? ' ' + proposal.unit : '') + ' per unit'
          + (proposal.quantity_basis ? ' · dasar: ' + proposal.quantity_basis : '')
          + ' · belum disetujui' }) : null,
        blockers.length ? h('details', { class: 'catalog-proposal-blockers' },
          h('summary', { text: blockers.length + ' blocker padanan' }),
          h('ul', {}, blockers.map((blocker) => h('li', { text: String(blocker) })))) : null,
        h('div', { class: 'catalog-proposal-actions' },
          opts.readOnly
            ? h('div', { class: 'catalog-proposal-review' },
              owned ? h('span', { class: 'catalog-proposal-owned' }, icon('check'), 'Sudah ada sebagai komponen draf') : null,
              h('button', {
                type: 'button',
                class: 'btn btn-sm btn-secondary',
                onClick: () => { if (opts.onReview) opts.onReview(); }
              }, 'Periksa di Harga & QT', icon('arrow-right')))
            : component
            ? (owned
              ? h('span', { class: 'catalog-proposal-owned' }, icon('check'), 'Sudah ada sebagai komponen draf')
              : h('button', {
                type: 'button',
                class: 'btn btn-sm btn-secondary',
                disabled: busy,
                title: 'Tambahkan komponen usulan ini sebagai draf; tetap harus dicentang Setuju.',
                onClick: () => applyCatalogProposal(item, proposal)
              }, busy ? spinner() : icon('plus'), 'Tambahkan sebagai komponen draf'))
            : h('span', { class: 'catalog-proposal-none', text: 'Tidak ada komponen usulan — lengkapi blocker di atas.' }),
          component && !owned ? h('span', { class: 'small muted', text: 'Komponen draf tidak dihitung sampai disetujui.' }) : null
        )
      );
    })
  ));
  return wrap;
}

async function saveReviewDraft() {
  if (!state.project || state.reviewBusy) return;
  state.reviewBusy = 'save';
  state.reviewError = null;
  renderView();
  try {
    const data = await api.saveReview(state.project.id, { note: state.reviewNote });
    setReviewData(data);
    state.reviewNotice = 'Draf review tersimpan. Kelengkapan boleh belum penuh.';
    toast('Draf review tersimpan.');
  } catch (error) {
    state.reviewError = error.message;
  } finally {
    state.reviewBusy = null;
    renderAll();
  }
}

async function acceptReadingReview() {
  if (!state.project || state.reviewBusy) return;
  if (!state.reviewConfirmed) {
    state.reviewError = 'Centang pernyataan konfirmasi sebelum menerima review.';
    renderView();
    return;
  }
  state.reviewBusy = 'accept';
  state.reviewError = null;
  renderView();
  try {
    const data = await api.acceptReview(state.project.id, { confirmed: true, note: state.reviewNote });
    setReviewData(data);
    state.reviewNotice = 'Review Pembacaan diterima. QT sekarang boleh dibuat bila kelayakan komersial lain terpenuhi.';
    toast('Review Pembacaan diterima.');
  } catch (error) {
    const blockers = error.details && Array.isArray(error.details.blockers) ? error.details.blockers : [];
    state.reviewError = blockers.length
      ? error.message + ' ' + blockers.map((entry) => entry.detail || entry.field_path || entry).join(' ')
      : error.message;
  } finally {
    state.reviewBusy = null;
    renderAll();
  }
}

async function acknowledgeReviewDocument(doc) {
  const note = window.prompt('Catatan pemeriksaan manual untuk "' + (doc.name || 'dokumen') + '":', '');
  if (note === null) return;
  state.reviewBusy = 'doc-' + doc.id;
  state.reviewError = null;
  renderView();
  try {
    const data = await api.acknowledgeReviewDocument(state.project.id, {
      document_id: doc.id,
      note: note || 'Diperiksa manual oleh estimator.'
    });
    setReviewData(data);
    state.reviewNotice = 'Dokumen ditandai sudah diperiksa manual.';
  } catch (error) {
    state.reviewError = error.message;
  } finally {
    state.reviewBusy = null;
    renderAll();
  }
}

function focusReviewField(fieldPath) {
  const match = String(fieldPath || '').match(/^items\/([^/]+)\/([^/]+)$/);
  if (!match) {
    if (String(fieldPath || '').startsWith('documents/')) goStageDirect('dokumen');
    return;
  }
  const item = reviewItemById(match[1]);
  if (!item) return;
  const fold = document.getElementById('review-item-' + item.id);
  if (fold) fold.open = true;
  const input = document.getElementById('review-field-' + item.id + '-' + match[2]);
  if (input) {
    input.focus();
    input.scrollIntoView({ block: 'center', behavior: 'smooth' });
    return;
  }
  openItemEditor(item);
}

function renderReviewDocumentCard(doc) {
  const reading = doc.reading || {};
  const task = reading.task;
  const warnings = Array.isArray(reading.warnings) ? reading.warnings : [];
  return h('article', { class: 'review-doc' },
    h('div', { class: 'review-doc-head' },
      icon('file'),
      h('div', { class: 'review-doc-title' },
        h('strong', { text: doc.name || 'Dokumen' }),
        h('span', { class: 'small muted', text: [doc.kind ? String(doc.kind).toUpperCase() : null, doc.pages ? doc.pages + ' hal.' : null].filter(Boolean).join(' · ') || 'Dokumen sumber' })
      ),
      statusBadge(reading.status || 'not_extracted')
    ),
    h('div', { class: 'review-doc-meta' },
      h('span', { text: 'Metode: ' + (reading.method || 'belum ada') }),
      h('span', { text: 'Teks terbaca: ' + (isNum(reading.chars) ? fmtNum(reading.chars) : '—') + ' karakter' }),
      h('span', { text: reading.extracted_at ? 'Dibaca ' + fmtDay(reading.extracted_at) : 'Belum dibaca' })
    ),
    task ? h('p', { class: 'review-task-line', text: task.detail }) : null,
    warnings.length ? h('details', { class: 'review-details' },
      h('summary', { text: warnings.length + ' peringatan pembacaan' }),
      h('ul', {}, warnings.slice(0, 8).map((warning) => h('li', { text: String(warning) })))
    ) : null,
    reading.note ? h('p', { class: 'small muted', text: 'Catatan pemeriksaan: ' + reading.note }) : null,
    reading.status === 'unreadable'
      ? h('button', {
        type: 'button',
        class: 'btn btn-sm btn-secondary',
        disabled: state.reviewBusy === 'doc-' + doc.id,
        onClick: () => acknowledgeReviewDocument(doc)
      }, icon('check'), 'Tandai sudah diperiksa manual')
      : null
  );
}

function renderReviewGapField(item, entry, kind) {
  const field = entry.field;
  const label = REVIEW_FIELD_LABELS[field] || entry.label || field;
  // Source leaf geometry is read-only evidence: it is shown, never edited
  // here, and never submitted back as a manual correction.
  if (field === 'leaf_widths_mm') {
    return h('div', { class: 'review-gap-field is-readonly' },
      h('span', { class: 'review-gap-label' },
        label,
        h('span', { class: 'badge badge-quiet', text: 'Sumber' })),
      h('span', { class: 'review-source-value',
        text: 'Lebar daun sumber: ' + reviewValueText(item.leaf_widths_mm, field) }),
      h('span', { class: 'field-hint',
        text: 'Dipertahankan apa adanya dari sumber; tidak dapat diubah manual di sini.' })
    );
  }
  const current = item[field];
  const value = toInputValue(current);
  const inputProps = {
    id: 'review-field-' + item.id + '-' + field,
    name: field,
    value,
    placeholder: entry.action || 'Isi dari sumber',
    autocomplete: 'off'
  };
  if (REVIEW_NUMERIC_FIELDS.has(field)) {
    inputProps.type = 'number';
    inputProps.min = '0';
    inputProps.step = 'any';
    inputProps.inputMode = 'decimal';
  } else {
    inputProps.type = 'text';
  }
  return h('label', { class: 'review-gap-field' + (entry.critical ? ' is-critical' : '') },
    h('span', { class: 'review-gap-label' },
      label,
      entry.critical ? h('span', { class: 'badge badge-danger', text: 'Wajib' }) : null,
      kind === 'conflict' ? h('span', { class: 'badge badge-open', text: 'Beda dari sumber' }) : null
    ),
    kind === 'conflict'
      ? h('span', { class: 'review-source-value', text: 'Sumber: ' + reviewValueText(entry.source_value, field) })
      : null,
    h('input', inputProps),
    entry.action && kind !== 'conflict' ? h('span', { class: 'field-hint', text: entry.action }) : null
  );
}

function renderReviewItemCard(item) {
  const reading = item.reading || {};
  const missing = Array.isArray(reading.missing_fields) ? reading.missing_fields : [];
  const conflicts = Array.isArray(reading.source_vs_production) ? reading.source_vs_production : [];
  const gapEntries = [];
  const seen = new Set();
  for (const entry of missing) {
    if (seen.has(entry.field)) continue;
    seen.add(entry.field);
    gapEntries.push({ entry, kind: 'missing' });
  }
  for (const entry of conflicts) {
    if (seen.has(entry.field)) {
      const existing = gapEntries.find((candidate) => candidate.entry.field === entry.field);
      if (existing) {
        existing.kind = 'conflict';
        existing.entry = Object.assign({}, existing.entry, entry);
      }
      continue;
    }
    seen.add(entry.field);
    gapEntries.push({ entry, kind: 'conflict' });
  }

  const inputs = {};
  const card = h('details', { class: 'review-item', id: 'review-item-' + item.id });
  card.appendChild(h('summary', { class: 'review-item-head' },
    h('div', {},
      h('div', { class: 'review-item-code', text: item.code || 'Tanpa kode' }),
      h('h3', { text: item.description || 'Tanpa deskripsi' }),
      h('div', { class: 'review-item-badges' },
        statusBadge(reading.status || 'partial', humanStatus(reading.status || 'partial')),
        h('span', { class: 'badge badge-historical', text: reviewProvenanceLabel(item.provenance) }),
        item.needs_review ? h('span', { class: 'badge badge-open', text: 'Perlu review' }) : null
      )
    ),
    h('span', { class: 'review-item-caret', 'aria-hidden': 'true' }, icon('chevron-right'))
  ));

  const facts = Object.entries(REVIEW_FIELD_LABELS).map(([field, label]) =>
    h('div', { class: 'review-fact' + (reading.field_states && reading.field_states[field] === 'missing' ? ' is-missing' : '') },
      h('span', { text: label }),
      h('strong', { text: reviewValueText(item[field], field) })
    )
  );
  const body = h('div', { class: 'review-item-body' });
  card.appendChild(body);
  body.appendChild(h('div', { class: 'review-item-actions' },
    h('button', { type: 'button', class: 'btn btn-sm btn-secondary', onClick: () => openItemEditor(item) },
      icon('edit'), 'Koreksi semua data'),
    h('span', { class: 'review-item-hint', text: 'Field kosong, bukti sumber, dan komponen harga ada di dalam.' })
  ));
  body.appendChild(h('div', { class: 'review-facts' }, facts));

  if (item.source_dimensions && Object.keys(item.source_dimensions).length) {
    body.appendChild(h('details', { class: 'review-details' },
      h('summary', { text: 'Rujukan sumber dan bukti pembacaan' }),
      h('div', { class: 'review-evidence' },
        h('p', { text: 'Dimensi sumber: ' + reviewValueText(item.source_dimensions.width_mm, 'width_mm') + ' × ' + reviewValueText(item.source_dimensions.height_mm, 'height_mm') + ' mm' }),
        item.source_dimensions.quantity !== null && item.source_dimensions.quantity !== undefined
          ? h('p', { text: 'Jumlah sumber: ' + reviewValueText(item.source_dimensions.quantity, 'quantity') })
          : null,
        item.source?.file ? h('p', { text: 'Berkas: ' + item.source.file + (item.source.page ? ' · hal. ' + item.source.page : '') }) : null,
        item.evidence?.excerpt ? h('blockquote', { text: item.evidence.excerpt }) : null
      )
    ));
  }

  if (gapEntries.length) {
    const gapForm = h('form', { class: 'review-gap-form', novalidate: true });
    gapForm.appendChild(h('div', { class: 'review-gap-head' },
      h('strong', { text: gapEntries.length + ' field perlu dilengkapi atau dikoreksi' }),
      h('span', { class: 'small muted', text: 'Hanya field yang belum terbaca atau berbeda dari sumber yang diminta di sini. Lebar daun sumber hanya ditampilkan.' })
    ));
    const grid = h('div', { class: 'review-gap-grid' });
    const editableEntries = gapEntries.filter(({ entry }) => entry.field !== 'leaf_widths_mm');
    for (const { entry, kind } of editableEntries) {
      const node = renderReviewGapField(item, entry, kind);
      grid.appendChild(node);
      const input = node.querySelector('input');
      if (input) inputs[entry.field] = input;
    }
    gapForm.appendChild(grid);
    gapForm.appendChild(h('div', { class: 'review-gap-actions' },
      h('button', {
        type: 'submit',
        class: 'btn btn-sm btn-secondary',
        disabled: state.reviewBusy === 'item-' + item.id
      }, icon('save'), state.reviewBusy === 'item-' + item.id ? 'Menyimpan…' : 'Simpan koreksi field'),
      h('button', { type: 'button', class: 'btn btn-sm btn-ghost', onClick: () => goStage('data') }, 'Buka semua item')
    ));
    gapForm.addEventListener('submit', (event) => saveReviewGap(event, item, inputs));
    body.appendChild(gapForm);
  } else {
    body.appendChild(h('p', { class: 'review-ok-line', text: 'Semua field wajib terbaca. Tidak ada konflik sumber yang terdeteksi.' }));
  }

  const pricingReview = item.pricing_review || {};
  const components = Array.isArray(pricingReview.components) ? pricingReview.components : [];
  body.appendChild(h('div', { class: 'review-price' },
    h('div', { class: 'review-price-head' },
      h('strong', { text: 'Komponen harga dan katalog' }),
      statusBadge(pricingReview.status || 'blocked')
    ),
    components.length
      ? h('ul', { class: 'review-components' }, components.map((component) => h('li', {},
        h('span', { text: component.name || component.label || 'Komponen' }),
        h('span', { text: reviewValueText(component.quantity, 'quantity') + ' × ' + fmtMoney(component.unit_price) }),
        h('strong', { text: fmtMoney(component.amount) })
      )))
      : h('p', { class: 'small muted', text: 'Belum ada komponen harga yang disetujui.' }),
    (pricingReview.blockers || []).length
      ? h('ul', { class: 'review-blockers' }, pricingReview.blockers.slice(0, 4).map((blocker) => h('li', { text: String(blocker) })))
      : null,
    isNum(item.historical?.total_price)
      ? h('p', { class: 'review-historical', text: 'Harga historis (bukan harga QT): ' + fmtMoney(item.historical.total_price) })
      : null
  ));

  const proposals = Array.isArray(item.catalog_proposals) ? item.catalog_proposals : [];
  if (proposals.length) {
    const shown = proposals.slice(0, 4);
    body.appendChild(h('details', { class: 'review-proposals' },
      h('summary', { text: proposals.length + ' usulan padanan katalog (tidak diterapkan otomatis)' }),
      shown.map((proposal) => h('div', { class: 'review-proposal' },
        h('div', { class: 'review-proposal-head' },
          h('strong', { text: proposal.label || proposal.entry_id }),
          h('span', { class: 'badge badge-quiet', text: humanStatus(proposal.status) }),
          proposal.rate !== null && proposal.rate !== undefined ? h('span', { class: 'review-proposal-rate', text: fmtMoney(proposal.rate) + (proposal.unit ? ' / ' + proposal.unit : '') }) : null
        ),
        h('div', { class: 'review-proposal-meta' },
          h('span', { text: proposal.entry_id }),
          proposal.pricelist?.title ? h('span', { text: proposal.pricelist.title }) : null,
          proposal.validity ? h('span', { text: proposal.validity.applies_to_item ? 'Masa berlaku cocok' : 'Masa berlaku belum cocok' }) : null
        ),
        (proposal.blockers || []).length
          ? h('ul', { class: 'review-blockers' }, proposal.blockers.slice(0, 5).map((blocker) => h('li', { text: String(blocker) })))
          : null,
        proposal.proposed_component
          ? h('button', {
            type: 'button',
            class: 'btn btn-sm btn-secondary',
            disabled: state.reviewBusy === 'catalog-' + item.id,
            onClick: () => applyCatalogProposal(item, proposal)
          }, icon('plus'), 'Tambahkan komponen usulan')
          : null
      )),
      proposals.length > shown.length ? h('p', { class: 'small muted', text: '+' + (proposals.length - shown.length) + ' usulan lain dengan blocker yang sama.' }) : null
    ));
  }

  return card;
}

/* ------------------------------------------------------------------ */
/* VERA — papan alur review terpandu                                   */
/*                                                                    */
/* Every lane, count, and rupiah figure below is derived from the      */
/* server payloads (`/review`, `/diagnostics`).  Nothing is simulated: */
/* no local catalog, no fake upload, no local money arithmetic.        */
/* ------------------------------------------------------------------ */

const VERA_LANES = [
  { id: 'data', title: 'Perlu data', tone: 'stone',
    hint: 'Field wajib kosong atau konflik sumber yang harus diputuskan.' },
  { id: 'catalog', title: 'Pilih harga', tone: 'sky',
    hint: 'Data lengkap, tetapi komponen katalog belum ditetapkan.' },
  { id: 'approve', title: 'Menunggu keputusan', tone: 'bronze',
    hint: 'Harga sudah terbentuk; item atau komponen belum dikonfirmasi.' },
  { id: 'ready', title: 'Siap ditawarkan', tone: 'forest',
    hint: 'Terkonfirmasi, komponen disetujui, dan harga terbaca server.' }
];

const VERA_FIELD_META = {
  quantity: ['Jumlah', 'number'],
  quantity_unit: ['Satuan', 'text'],
  width_mm: ['Lebar (mm)', 'number'],
  height_mm: ['Tinggi (mm)', 'number'],
  thickness_mm: ['Tebal (mm)', 'number'],
  leaf_widths_mm: ['Lebar daun sumber (mm)', 'text'],
  substrate: ['Substrat', 'text'],
  core: ['Inti pintu', 'text'],
  finishing: ['Finishing', 'text'],
  scope: ['Lingkup', 'text'],
  frame_type: ['Tipe kusen', 'text'],
  frame_profile: ['Profil kusen', 'text'],
  frame_thickness_mm: ['Tebal kusen (mm)', 'number'],
  frame_wall_mm: ['Dinding kusen (mm)', 'number'],
  frame_joint: ['Sambungan kusen', 'text'],
  frame_scope: ['Lingkup kusen', 'text'],
  mikiri_wall_mm: ['Dinding mikiri (mm)', 'number'],
  mikiri_sides: ['Sisi mikiri', 'text'],
  cover_length_mm: ['Panjang cover (mm)', 'number'],
  cover_sides: ['Sisi cover', 'text'],
  groove_lines: ['Jumlah alur', 'text'],
  panel_series: ['Seri panel', 'text'],
  design_type: ['Tipe desain', 'text'],
  glass_specs: ['Spesifikasi kaca', 'text'],
  louver_specs: ['Spesifikasi louver', 'text'],
  edging_material: ['Material edging', 'text'],
  edging_type: ['Tipe edging', 'text']
};

function veraNumber(value) {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function veraPermissions(user) {
  const role = user && user.role ? String(user.role) : '';
  const signedIn = Boolean(user && (user.id || user.username || role));
  return {
    role: role || null,
    projectWrite: signedIn,
    masterData: role === 'master' || role === 'master_admin',
    signedIn
  };
}

function veraCan(action) {
  return Boolean(veraPermissions(state.user)[action]);
}

function veraMissing(item) {
  const reading = (item && item.reading) || {};
  const entries = Array.isArray(reading.missing_fields) ? reading.missing_fields : [];
  const out = [];
  const seen = new Set();
  for (const entry of entries) {
    const field = typeof entry === 'string' ? entry : entry && entry.field;
    // Source leaf geometry is display-only; it is never a manual VERA fill.
    if (!field || field === 'leaf_widths_mm' || seen.has(field)) continue;
    seen.add(field);
    const meta = VERA_FIELD_META[field] || null;
    out.push({
      field: field,
      label: (entry && entry.label) || (meta ? meta[0] : titleCase(field)),
      kind: meta ? meta[1] : 'text',
      critical: !(entry && entry.critical === false),
      action: (entry && entry.action) || null
    });
  }
  return out;
}

function veraConflicts(item) {
  const af = (item && item.af) || {};
  const rows = Array.isArray(af.conflicts) ? af.conflicts : [];
  return rows.filter((row) => (row.field || row.path || '') !== 'leaf_widths_mm').map((row) => ({
    field: row.field || row.path || '',
    label: row.label || (VERA_FIELD_META[row.field] ? VERA_FIELD_META[row.field][0] : titleCase(row.field || '')),
    sourceValue: row.af_value !== undefined ? row.af_value : row.source_value,
    itemValue: row.item_value !== undefined ? row.item_value : row.production_value,
    note: row.note || row.message || null
  }));
}

function veraCatalogBlockers(item) {
  const plan = (item && item.component_plan) || {};
  const out = [];
  for (const entry of (Array.isArray(plan.catalog_blockers) ? plan.catalog_blockers : [])) {
    if (typeof entry === 'string') out.push({ role: null, message: entry });
    else out.push({ role: entry.role || null, message: entry.message || entry.reason || 'Komponen belum dapat dipilih.' });
  }
  for (const proposal of (Array.isArray(item && item.catalog_proposals) ? item.catalog_proposals : [])) {
    const status = String(proposal.status || '').toLowerCase();
    if (status !== 'blocked' && status !== 'ambiguous') continue;
    out.push({
      role: proposal.role || null,
      message: proposal.reason || proposal.message
        || (status === 'ambiguous' ? 'Lebih dari satu entri katalog cocok; pilih manual.' : 'Usulan katalog terhalang.'),
      proposal: proposal
    });
  }
  return out;
}

function veraStoredComponents(item) {
  const direct = Array.isArray(item && item.components) ? item.components : [];
  if (direct.length) return direct;
  const plan = (item && item.component_plan) || {};
  const planned = Array.isArray(plan.components) ? plan.components : [];
  return planned.filter((component) => component && component.proposed !== true);
}

function veraPendingComponents(item) {
  return veraStoredComponents(item).filter((component) => component && component.approved !== true);
}

function veraProposedComponents(item) {
  const plan = (item && item.component_plan) || {};
  const components = Array.isArray(plan.components) ? plan.components : [];
  return components.filter((component) => component && component.proposed === true);
}

function veraDimensions(item) {
  const parts = [];
  for (const field of ['width_mm', 'height_mm', 'thickness_mm']) {
    if (isNum(item[field])) parts.push(fmtNum(item[field]));
  }
  return parts.length ? parts.join(' × ') + ' mm' : '';
}

function veraSpecLine(item) {
  const parts = [item.substrate, coreDisplay(item.core), item.finishing].filter((value) => value !== null && value !== undefined && String(value).trim());
  return parts.map((value) => String(value)).join(' · ');
}

function veraQuantityText(item) {
  const quantity = isNum(item.quantity) ? fmtNum(item.quantity) : (item.quantity ? String(item.quantity) : '—');
  const unit = item.quantity_unit ? String(item.quantity_unit) : 'unit';
  return quantity + ' ' + unit;
}

function veraLaneFor(item, mandatory) {
  const status = String(item && item.status || '').toLowerCase();
  if (status === 'rejected' || status === 'excluded') return 'excluded';
  if (veraMissing(item).some((entry) => entry.critical)) return 'data';
  if (!isNum(item.quantity)) return 'data';
  // A door with an open mandatory QT field is not "ready to offer": it may be
  // readable and priced, but the final-QT gate would still reject it.
  if (Array.isArray(mandatory) && mandatory.length) return 'data';
  if (veraCatalogBlockers(item).length) return 'catalog';
  if (veraProposedComponents(item).length) return 'catalog';
  if (!veraStoredComponents(item).length) return 'catalog';
  const pricing = (item && item.pricing) || {};
  if (status !== 'confirmed') return 'approve';
  if (veraPendingComponents(item).length) return 'approve';
  if (String(pricing.status || '').toLowerCase() !== 'ok') return 'approve';
  return 'ready';
}

function veraActionLabel(laneId) {
  return {
    data: 'Lengkapi data',
    catalog: 'Pilih harga',
    approve: 'Tinjau keputusan',
    ready: 'Lihat rincian'
  }[laneId] || 'Buka';
}

function veraCard(item, review, mandatory) {
  const lane = veraLaneFor(item, mandatory);
  const missing = veraMissing(item);
  const conflicts = veraConflicts(item);
  const blockers = veraCatalogBlockers(item);
  const pending = veraPendingComponents(item);
  const pricing = (item && item.pricing) || {};
  const reasons = [];
  if (missing.filter((entry) => entry.critical).length) {
    reasons.push(missing.filter((entry) => entry.critical).map((entry) => entry.label).slice(0, 3).join(', ') + ' belum ada');
  }
  if (Array.isArray(mandatory) && mandatory.length) {
    reasons.push('Wajib QT: ' + mandatory.map((entry) => entry.label).slice(0, 3).join(', ') + ' belum ada');
  }
  if (conflicts.length) reasons.push(conflicts.length + ' perbedaan AF (advisory)');
  if (blockers.length) reasons.push(blockers[0].message);
  if (pending.length) reasons.push(pending.length + ' komponen belum disetujui');
  if (String(item.status || '').toLowerCase() !== 'confirmed') reasons.push('Item masih kandidat');
  if (!reasons.length && isNum(pricing.total_price)) reasons.push('Harga dan approval lengkap');
  return {
    id: item.id,
    code: item.code || 'Tanpa kode',
    description: item.description || 'Tanpa deskripsi',
    lane: lane,
    status: item.status || null,
    quantityText: veraQuantityText(item),
    dimsText: veraDimensions(item),
    specText: veraSpecLine(item),
    money: veraNumber(pricing.total_price),
    missing: missing,
    mandatory: Array.isArray(mandatory) ? mandatory : [],
    conflicts: conflicts,
    catalogBlockers: blockers,
    pendingComponents: pending,
    proposedComponents: veraProposedComponents(item),
    reason: reasons.length ? reasons[0] : null,
    actionLabel: veraActionLabel(lane)
  };
}

function veraBoardTotals(diagnostics, review) {
  const diagnosticTotals = diagnostics && diagnostics.totals ? diagnostics.totals : null;
  const reviewTotals = review && review.totals ? review.totals : null;
  const totals = diagnosticTotals || reviewTotals || {};
  const counts = (diagnostics && diagnostics.counts) || {};
  const completeness = (review && review.completeness) || {};
  return {
    source: diagnosticTotals ? 'diagnostics' : (reviewTotals ? 'review' : 'none'),
    known: veraNumber(totals.known_subtotal),
    verified: veraNumber(totals.verified_subtotal),
    reference: veraNumber(totals.reference_subtotal),
    addon: veraNumber(totals.addon_subtotal),
    quote: veraNumber(totals.quote_total),
    quoteReady: totals.quote_ready === true,
    coverage: totals.coverage || null,
    statusLabel: totals.status_label || (totals.status ? humanStatus(totals.status) : null),
    estimatedItems: veraNumber(totals.estimated_items),
    itemCount: veraNumber(counts.items) !== null ? veraNumber(counts.items) : veraNumber(completeness.items),
    unknownRoles: Array.isArray(totals.unknown_roles) ? totals.unknown_roles : [],
    partialRoles: Array.isArray(totals.partial_roles) ? totals.partial_roles : [],
    reason: totals.reason || null
  };
}

function veraEvidence(item, documents) {
  const docs = Array.isArray(documents) ? documents : [];
  const findDoc = (name) => {
    if (!name) return null;
    const target = String(name).toLowerCase();
    return docs.find((doc) => {
      const label = String(doc.name || '').toLowerCase();
      return label === target || label.endsWith('/' + target) || target.endsWith(label);
    }) || null;
  };
  const linkFor = (doc) => (doc ? documentUrl(doc) : null);
  const out = [];
  const evidence = (item && item.evidence) || {};
  if (evidence.file || evidence.page || evidence.bbox || evidence.excerpt) {
    const doc = findDoc(evidence.file);
    out.push({
      kind: 'drawing',
      label: evidence.file || 'Bukti gambar kerja',
      page: veraNumber(evidence.page !== undefined ? evidence.page : evidence.source_page),
      bbox: evidence.bbox || null,
      excerpt: evidence.excerpt || evidence.quote || null,
      method: evidence.method || evidence.extraction_method || null,
      href: linkFor(doc)
    });
  }
  const af = (item && item.af) || {};
  if (af.source_file || af.evidence || af.page) {
    const doc = findDoc(af.source_file);
    out.push({
      kind: 'af',
      label: af.source_file || 'Dokumen AF',
      page: veraNumber(af.page),
      bbox: af.bbox || null,
      excerpt: af.evidence || null,
      method: null,
      href: linkFor(doc)
    });
  }
  return out;
}

const VERA_QT_GROUPS = {
  edging_material: ['edging', 'Edging'],
  edging_type: ['edging', 'Edging'],
  panel_series: ['series', 'Finishing / seri panel'],
  core: ['core', 'Core'],
  design_type: ['design', 'Design pintu'],
  groove_lines: ['design', 'Design pintu'],
  glass_specs: ['design', 'Design pintu'],
  louver_specs: ['design', 'Design pintu']
};

// One decision per logical group (Edging = material + tipe).  The server sends
// `final_qt.decisions`; this fallback keeps older cached payloads sane and is
// the single place the UI derives decision scope from flat blockers.
function veraMandatoryDecisions(review) {
  const finalQt = (review && review.final_qt) || {};
  if (Array.isArray(finalQt.decisions)) return finalQt.decisions;
  const groups = new Map();
  for (const blocker of (Array.isArray(finalQt.blockers) ? finalQt.blockers : [])) {
    const field = String((blocker && blocker.field) || '');
    const meta = VERA_QT_GROUPS[field] || [field, (blocker && blocker.label) || titleCase(field)];
    let entry = groups.get(meta[0]);
    if (!entry) {
      entry = { key: meta[0], group_label: meta[1], fields: [], labels: [], codes: [], item_ids: [], messages: [], gap_count: 0 };
      groups.set(meta[0], entry);
    }
    if (field && !entry.fields.includes(field)) entry.fields.push(field);
    const label = (blocker && blocker.label) || meta[1];
    if (label && !entry.labels.includes(label)) entry.labels.push(label);
    const code = (blocker && blocker.item_code) || '';
    if (code && !entry.codes.includes(code)) entry.codes.push(code);
    const itemId = (blocker && blocker.item_id) || '';
    if (itemId && !entry.item_ids.includes(itemId)) entry.item_ids.push(itemId);
    const message = (blocker && blocker.message) || '';
    if (message && !entry.messages.includes(message)) entry.messages.push(message);
    entry.gap_count += 1;
  }
  return Array.from(groups.values()).map((entry) => ({
    ...entry,
    codes_text: entry.codes.join(', '),
    action: 'Lengkapi ' + entry.group_label.toLowerCase() + ' untuk ' + (entry.codes.join(', ') || 'item terkait') + '.'
  }));
}

// Mandatory QT gaps per item, so the board lane and drawer use the same gate
// the export endpoint enforces.
function veraMandatoryByItem(review) {
  const map = {};
  for (const blocker of (((review || {}).final_qt || {}).blockers || [])) {
    const itemId = blocker && blocker.item_id;
    if (!itemId) continue;
    const entry = map[itemId] || (map[itemId] = []);
    if (!entry.some((row) => row.field === blocker.field)) {
      entry.push({ field: blocker.field, label: blocker.label || titleCase(blocker.field || '') });
    }
  }
  return map;
}

function veraFieldCoverageText(coverage) {
  if (!coverage || !isNum(coverage.present) || !isNum(coverage.total)) return null;
  return coverage.present + '/' + coverage.total + ' field wajib';
}

function veraQtView(review) {
  const finalQt = (review && review.final_qt) || {};
  const decisions = veraMandatoryDecisions(review);
  const summary = finalQt.summary || {};
  const blockedItems = isNum(summary.blocked_items) ? summary.blocked_items
    : (Array.isArray(finalQt.blocked_items) ? finalQt.blocked_items.length : null);
  const gapCount = isNum(summary.field_gaps) ? summary.field_gaps
    : (Array.isArray(finalQt.blockers) ? finalQt.blockers.length : 0);
  const codes = [];
  for (const decision of decisions) {
    for (const code of (decision.codes || [])) if (!codes.includes(code)) codes.push(code);
  }
  const labels = decisions.map((decision) => decision.group_label).filter(Boolean);
  const ready = finalQt.ready === true;
  return {
    ready: ready,
    decisions: decisions,
    decisionCount: decisions.length,
    gapCount: gapCount,
    blockedItems: blockedItems,
    codes: codes,
    codesText: codes.join(', '),
    labelsText: labels.join(', '),
    coverageText: veraFieldCoverageText(summary.field_coverage),
    headline: ready
      ? 'QT final siap — semua field wajib terisi'
      : 'QT final belum siap — ' + decisions.length + ' keputusan' +
        (decisions.length ? ' (' + labels.join(' · ') + (codes.length ? ' · ' + codes.join(', ') : '') + ')' : ''),
    sub: ready
      ? 'Ekspor tetap draf sampai keputusan komersial.'
      : gapCount + ' isian pada ' + (blockedItems === null ? 'item terkait' : blockedItems + ' item') +
        '; pembacaan dan estimasi parsial tetap tersimpan.',
    cta: decisions.length
      ? { label: 'Lengkapi ' + (labels[0] || 'field wajib'), itemId: (decisions[0].item_ids || [])[0] || null }
      : null
  };
}

function veraMissionView(review, counts) {
  const completeness = (review && review.completeness) || {};
  const percent = isNum(completeness.percent)
    ? Math.max(0, Math.min(100, Math.round(completeness.percent))) : null;
  const qt = veraQtView(review);
  const items = isNum(completeness.items) ? completeness.items : 0;
  const complete = isNum(completeness.complete_items) ? completeness.complete_items : null;
  const readyCount = counts && isNum(counts.ready) ? counts.ready : null;
  const pending = counts
    ? (counts.data || 0) + (counts.catalog || 0) + (counts.approve || 0) : 0;
  let title;
  if (!qt.ready) {
    title = 'QT final belum siap — ' + qt.decisionCount + ' keputusan tersisa';
  } else if (readyCount !== null) {
    title = readyCount + ' dari ' + items + ' item siap ditawarkan';
  } else {
    title = 'Field wajib QT lengkap';
  }
  let sub = qt.sub;
  if (qt.ready && pending > 0) {
    sub = pending + ' item masih perlu data, harga, atau keputusan sebelum dapat ditawarkan.'
      + (complete === null ? '' : ' Pembacaan ' + complete + '/' + items + ' item lengkap.');
  }
  return {
    readingPercent: percent,
    readingText: percent === null
      ? 'Pembacaan belum dapat diukur'
      : 'Terbaca ' + percent + '%' + (complete === null ? '' : ' · ' + complete + ' dari ' + items + ' item lengkap'),
    qtReady: qt.ready,
    qtText: qt.ready
      ? 'QT final: field wajib lengkap'
      : 'QT final: ' + qt.decisionCount + ' keputusan' +
        (qt.labelsText ? ' · ' + qt.labelsText : '') + (qt.codesText ? ' (' + qt.codesText + ')' : ''),
    title: title,
    sub: sub,
    cta: qt.cta
  };
}

function veraFinanceView(review) {
  const totals = (review && review.totals) || {};
  const finalQt = (review && review.final_qt) || {};
  const known = veraNumber(totals.known_subtotal);
  const unknownRoles = Array.isArray(totals.unknown_roles) ? totals.unknown_roles : [];
  const partialRoles = Array.isArray(totals.partial_roles) ? totals.partial_roles : [];
  const coverageLabel = totals.status_label || (totals.coverage === 'complete' ? 'Lengkap'
    : totals.coverage === 'partial' ? 'Parsial' : null);
  const bits = [];
  if (coverageLabel) bits.push('Cakupan ' + coverageLabel);
  const missingRoles = unknownRoles.concat(partialRoles).map(roleLabel);
  bits.push(missingRoles.length ? 'belum termasuk ' + missingRoles.join(', ') : 'semua peran berharga terhitung');
  if (totals.conditional) bits.push('PO belum ada — kondisional');
  const ready = finalQt.ready === true;
  let quoteText = 'Terkunci';
  if (ready && totals.coverage === 'complete' && totals.quote_ready === true && isNum(totals.quote_total)) {
    quoteText = fmtMoney(totals.quote_total);
  } else if (ready) {
    quoteText = 'Belum lengkap';
  }
  return {
    label: 'Subtotal diketahui',
    known: known,
    knownText: isNum(known) ? fmtMoney(known) : 'Belum ada angka',
    coverageText: bits.filter(Boolean).join(' · '),
    quoteText: quoteText,
    quoteLabel: 'QT final',
    ready: ready
  };
}

function veraBoardModel(review, diagnostics) {
  const source = review || {};
  const items = Array.isArray(source.items) ? source.items : [];
  const mandatoryByItem = veraMandatoryByItem(source);
  const lanes = VERA_LANES.map((lane) => ({
    id: lane.id, title: lane.title, tone: lane.tone, hint: lane.hint, items: []
  }));
  const index = {};
  for (const lane of lanes) index[lane.id] = lane;
  let excluded = 0;
  for (const item of items) {
    const card = veraCard(item, source, mandatoryByItem[item.id] || []);
    if (card.lane === 'excluded') { excluded += 1; continue; }
    index[card.lane].items.push(card);
  }
  const counts = {
    data: index.data.items.length,
    catalog: index.catalog.items.length,
    approve: index.approve.items.length,
    ready: index.ready.items.length,
    excluded: excluded,
    total: items.length
  };
  let next = null;
  for (const id of ['data', 'catalog', 'approve']) {
    if (index[id].items.length) { next = index[id].items[0].id; break; }
  }
  return {
    lanes: lanes,
    counts: counts,
    next: next,
    totals: veraBoardTotals(diagnostics, source),
    qt: veraQtView(source),
    reviewComplete: index.ready.items.length === items.length && items.length > 0,
    providedCount: counts.total - counts.excluded
  };
}

function veraMoney(value, fallback) {
  if (isNum(value)) return fmtMoney(value);
  return fallback === undefined ? '—' : fallback;
}

function precisionProgress(value, total) {
  if (!isNum(value) || !isNum(total) || total <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round((value / total) * 100)));
}

function precisionJourneyStep(options) {
  const percent = precisionProgress(options.value, options.total);
  const state = options.total > 0 && options.value >= options.total
    ? 'done' : (options.value > 0 ? 'partial' : 'pending');
  return h('button', {
    type: 'button',
    class: 'journey-step is-' + state + (options.locked ? ' is-locked' : ''),
    onClick: () => goStage(options.stage),
    title: options.title || options.label
  },
    h('span', { class: 'journey-step-top' },
      h('span', { class: 'journey-step-name', text: options.label }),
      h('span', { class: 'journey-step-metric mono', text: options.metric })
    ),
    h('span', { class: 'journey-bar', 'aria-hidden': 'true' },
      h('span', { style: { width: percent + '%' } })
    ),
    h('span', { class: 'journey-step-foot', text: options.foot })
  );
}

function renderVeraMission(model, review) {
  const project = state.project || {};
  const mission = veraMissionView(review, model.counts);
  const finance = veraFinanceView(review);
  const counts = model.counts;
  const totals = model.totals || {};
  const completeness = review.completeness || {};
  const docs = Array.isArray(review.documents) ? review.documents : [];
  const docsOk = docs.filter((doc) => ['ok', 'complete', 'done'].includes(
    String((doc.reading && doc.reading.status) || doc.extraction_status || '').toLowerCase()
  )).length;
  const items = isNum(completeness.items) ? completeness.items : counts.total;
  const completeItems = isNum(completeness.complete_items) ? completeness.complete_items : 0;
  const verifiedPercent = isNum(totals.known) && totals.known > 0 && isNum(totals.verified)
    ? Math.max(0, Math.min(100, Math.round((totals.verified / totals.known) * 100))) : null;
  const pendingCount = counts.data + counts.catalog + counts.approve;
  const coverageLabel = totals.statusLabel || (totals.coverage === 'complete' ? 'Lengkap' : 'Parsial');
  const missingRoles = (totals.unknownRoles || []).concat(totals.partialRoles || []);
  const nextItem = model.next ? ((review.items || []).find((item) => item.id === model.next) || null) : null;

  const journey = h('article', { class: 'bento-card journey-card' },
    h('header', { class: 'bento-head' },
      h('div', { class: 'bento-head-copy' },
        h('p', { class: 'bento-kicker', text: 'ALUR KESIAPAN PENAWARAN' }),
        h('h2', { class: 'bento-title', text: mission.title }),
        h('p', { class: 'bento-sub', text: [
          project.customer || 'Customer belum diisi',
          project.po_date ? 'PO ' + fmtDay(project.po_date) : 'PO belum ada',
          project.af_quantity ? 'AF ' + fmtNum(project.af_quantity) + ' ' + (project.af_quantity_unit || '') : null
        ].filter(Boolean).join(' · ') })
      ),
      h('span', { class: 'bento-badge ' + (pendingCount ? 'is-warn' : 'is-ok'), text:
        pendingCount ? pendingCount + ' perlu tindakan' : 'Beres' })
    ),
    h('div', { class: 'journey-steps' },
      precisionJourneyStep({
        stage: 'dokumen', label: '1. Dokumen', value: docsOk, total: docs.length,
        metric: docsOk + '/' + docs.length, foot: docs.length ? 'Sumber tersimpan' : 'Belum ada dokumen',
        title: docsOk + ' dari ' + docs.length + ' dokumen terbaca'
      }),
      precisionJourneyStep({
        stage: 'data', label: '2. Data & Harga', value: completeItems, total: items,
        metric: completeItems + '/' + items, foot: counts.data + ' item perlu data',
        title: completeItems + ' dari ' + items + ' item lengkap dibaca'
      }),
      precisionJourneyStep({
        stage: 'review', label: '3. Review & QT', value: counts.ready, total: counts.total,
        metric: mission.qtReady ? 'Siap' : 'Terkunci', foot: counts.ready + ' siap ditawarkan',
        locked: !mission.qtReady, title: mission.qtText
      })
    ),
    h('footer', { class: 'journey-foot' },
      h('span', { class: 'journey-reading' },
        h('strong', { class: 'mono', text: mission.readingPercent === null ? '—' : mission.readingPercent + '%' }),
        h('span', { text: 'pembacaan · ' + completeItems + '/' + items + ' item' })
      ),
      mission.cta && mission.cta.itemId
        ? h('button', { type: 'button', class: 'btn btn-primary btn-sm', onClick: () => openVeraDrawer(mission.cta.itemId) },
          mission.cta.label, icon('arrow-right'))
        : nextItem
          ? h('button', { type: 'button', class: 'btn btn-primary btn-sm', onClick: () => openVeraDrawer(nextItem.id) },
            'Bereskan ' + (nextItem.code || 'item'), icon('arrow-right'))
          : h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onClick: () => goStage('qt') },
            'Buka QT', icon('arrow-right'))
    )
  );

  const financeCard = h('article', { class: 'bento-card finance-card' },
    h('header', { class: 'bento-head' },
      h('div', { class: 'bento-head-copy' },
        h('p', { class: 'bento-kicker', text: 'RINGKASAN NILAI' }),
        h('h2', { class: 'bento-title', text: 'Subtotal & kesiapan QT' })
      ),
      h('span', { class: 'bento-badge is-neutral', text: 'Cakupan ' + coverageLabel })
    ),
    h('div', { class: 'finance-grid' },
      h('div', { class: 'finance-cell' },
        h('span', { text: 'SUBTOTAL DIKETAHUI' }),
        h('strong', { text: finance.knownText }),
        h('small', { text: (totals.estimatedItems || 0) + ' item berharga terbaca' })
      ),
      h('div', { class: 'finance-cell is-ok' },
        h('span', { text: 'TERVERIFIKASI' }),
        h('strong', { text: isNum(totals.verified) ? fmtMoney(totals.verified) : '—' }),
        h('small', { text: 'Komponen disetujui server' })
      ),
      h('div', { class: 'finance-cell' },
        h('span', { text: 'REFERENSI (NON-AKTIF)' }),
        h('strong', { text: isNum(totals.reference) ? fmtMoney(totals.reference) : '—' }),
        h('small', { text: 'Tidak dipakai otomatis' })
      ),
      h('div', { class: 'finance-cell ' + (finance.ready ? 'is-ok' : 'is-locked') },
        h('span', { text: 'TOTAL QT FINAL' }),
        h('strong', { text: finance.quoteText }),
        h('small', { text: finance.ready ? 'Draf sampai approval' : 'Terkunci field wajib' })
      )
    ),
    h('div', { class: 'verify-meter' },
      h('div', { class: 'verify-meter-top' },
        h('span', { text: 'Rasio terverifikasi' }),
        h('strong', { class: 'mono', text: verifiedPercent === null ? '—' : verifiedPercent + '%' })
      ),
      h('div', { class: 'verify-track', 'aria-hidden': 'true' },
        h('span', { class: 'is-verified', style: { width: (verifiedPercent || 0) + '%' } })
      ),
      h('p', { class: 'verify-note', text: missingRoles.length
        ? 'Belum termasuk ' + missingRoles.map(roleLabel).join(', ') + '.'
        : 'Semua peran berharga terhitung; QT tetap menunggu gerbang final.' })
    )
  );

  return h('section', { class: 'precision-hero', 'aria-label': 'Ringkasan kesiapan dan nilai proyek' },
    journey, financeCard);
}

function renderVeraCard(card) {
  const button = h('button', {
    type: 'button',
    class: 'vera-card tone-' + card.lane,
    'data-filter-text': [card.code, card.description, card.dimsText, card.specText, card.reason]
      .filter(Boolean).join(' ').toLowerCase()
  });
  button.addEventListener('click', () => openVeraDrawer(card.id));
  button.appendChild(h('div', { class: 'vera-card-top' },
    h('span', { class: 'vera-card-code', text: card.code }),
    isNum(card.money)
      ? h('span', { class: 'vera-card-money', text: fmtMoney(card.money) })
      : h('span', { class: 'vera-card-money is-empty', text: 'Belum berharga' })
  ));
  button.appendChild(h('h3', { class: 'vera-card-title', text: card.description }));
  const meta = [card.quantityText, card.dimsText].filter((value) => value && value !== '—').join(' · ');
  if (meta) button.appendChild(h('p', { class: 'vera-card-meta', text: meta }));
  if (card.specText) button.appendChild(h('p', { class: 'vera-card-spec', text: card.specText }));
  if (card.reason) button.appendChild(h('p', { class: 'vera-card-reason', text: card.reason }));
  button.appendChild(h('div', { class: 'vera-card-foot' },
    h('span', { class: 'vera-card-action', text: card.actionLabel }),
    icon('chevron-right')
  ));
  return button;
}

function renderVeraBoard(model) {
  const board = h('div', { class: 'vera-board' });
  for (const lane of model.lanes) {
    const column = h('section', { class: 'vera-lane tone-' + lane.tone, 'aria-label': lane.title });
    column.appendChild(h('header', { class: 'vera-lane-head' },
      h('span', { class: 'vera-lane-dot', 'aria-hidden': 'true' }),
      h('h2', { class: 'vera-lane-title', text: lane.title }),
      h('span', { class: 'vera-lane-count', text: String(lane.items.length) })
    ));
    column.appendChild(h('p', { class: 'vera-lane-hint', text: lane.hint }));
    const body = h('div', { class: 'vera-lane-body' });
    if (!lane.items.length) {
      body.appendChild(h('p', { class: 'vera-lane-empty', text: lane.id === 'ready' ? 'Belum ada item yang siap.' : 'Tidak ada item di tahap ini.' }));
    }
    for (const card of lane.items) body.appendChild(renderVeraCard(card));
    column.appendChild(body);
    board.appendChild(column);
  }
  return board;
}

/* Ledger + master-detail inspector: every fact is the same server payload the
   board and focus drawer use.  Selecting a row never mutates an item. */
const PRECISION_LANE_LABEL = {
  data: 'Perlu data',
  catalog: 'Pilih harga',
  approve: 'Keputusan',
  ready: 'Siap'
};

const PRECISION_LANE_TONE = {
  data: 'danger',
  catalog: 'info',
  approve: 'warn',
  ready: 'ok'
};

function precisionCards(model) {
  const cards = [];
  for (const lane of model.lanes) {
    for (const card of lane.items) cards.push(card);
  }
  return cards.sort((a, b) => String(a.code).localeCompare(String(b.code), 'id', { numeric: true }));
}

function precisionCardById(id) {
  const review = state.review;
  if (!review) return null;
  const model = veraBoardModel(review, state.diagnostics);
  return precisionCards(model).find((card) => card.id === id) || null;
}

function precisionInspectorFacts(card) {
  const item = veraReviewItem(card.id) || {};
  const source = item.evidence || item.source || {};
  return [
    { label: 'Jumlah', value: card.quantityText || '—' },
    { label: 'Dimensi', value: card.dimsText || '—' },
    { label: 'Inti / substrat', value: [coreDisplay(item.core), item.substrate].filter(Boolean).join(' · ') || '—' },
    { label: 'Finishing', value: item.finishing || '—' },
    {
      label: 'Sumber',
      value: source.file
        ? source.file + (source.page ? ' · Hal. ' + source.page : '')
        : 'Belum ada sumber'
    }
  ];
}

function renderPrecisionInspector(card, review) {
  const box = h('aside', {
    class: 'precision-inspector',
    id: 'precisionInspector',
    'aria-label': 'Rincian item terpilih',
    'aria-live': 'polite'
  });
  box.classList.add('panel');
  if (!card) {
    box.appendChild(h('div', { class: 'inspector-empty' },
      h('strong', { text: 'Belum ada item' }),
      h('p', { text: 'Item akan muncul setelah dokumen terbaca.' })
    ));
    return box;
  }
  const item = veraReviewItem(card.id) || {};
  const evidence = veraEvidence(item, review.documents || [])[0] || null;
  const missing = Array.isArray(card.missing) ? card.missing : [];
  const components = veraStoredComponents(item);
  const proposed = Array.isArray(card.proposedComponents) ? card.proposedComponents : [];
  const blockers = Array.isArray(card.catalogBlockers) ? card.catalogBlockers : [];

  box.appendChild(h('header', { class: 'inspector-head' },
    h('div', { class: 'inspector-head-top' },
      h('span', { class: 'inspector-code mono', text: card.code }),
      h('span', { class: 'badge badge-' + (PRECISION_LANE_TONE[card.lane] || 'quiet'), text: PRECISION_LANE_LABEL[card.lane] || card.lane })
    ),
    h('h2', { class: 'inspector-title', text: card.description }),
    h('p', { class: 'inspector-source', text: evidence && evidence.label
      ? evidence.label + (evidence.page ? ' · Hal. ' + evidence.page : '')
      : (item.source && item.source.file ? item.source.file : 'Sumber belum tersedia') })
  ));

  const body = h('div', { class: 'inspector-body' });
  body.appendChild(h('dl', { class: 'inspector-facts' }, precisionInspectorFacts(card).map((fact) =>
    h('div', { class: 'inspector-fact' },
      h('dt', { text: fact.label }),
      h('dd', { text: fact.value })
    )
  )));

  body.appendChild(h('div', { class: 'inspector-money' },
    h('div', {},
      h('span', { class: 'inspector-money-label', text: 'Harga dihitung' }),
      h('strong', { text: isNum(card.money) ? fmtMoney(card.money) : 'Belum berharga' })
    ),
    h('span', { class: 'badge badge-quiet', text: String((item.pricing && item.pricing.status) || 'kandidat') })
  ));

  if (card.reason) {
    body.appendChild(h('p', { class: 'inspector-reason', text: card.reason }));
  }

  if (missing.length) {
    body.appendChild(h('section', { class: 'inspector-section' },
      h('h3', { text: 'Field belum lengkap' }),
      h('div', { class: 'inspector-chips' }, missing.slice(0, 6).map((entry) =>
        h('span', { class: 'inspector-chip ' + (entry.critical ? 'is-critical' : 'is-advisory'), text: entry.label })
      ))
    ));
  }

  if (components.length || proposed.length || blockers.length) {
    const list = h('ul', { class: 'inspector-components' });
    for (const component of components.slice(0, 4)) {
      list.appendChild(h('li', {},
        h('span', { class: 'component-name', text: String(component.role || component.name || 'Komponen') }),
        h('span', { class: 'component-money mono', text: isNum(component.amount) ? fmtMoney(component.amount) : (isNum(component.unit_price) ? fmtMoney(component.unit_price) : '—') }),
        h('span', { class: 'badge ' + (component.approved ? 'badge-approved' : 'badge-open'), text: component.approved ? 'Disetujui' : 'Menunggu' })
      ));
    }
    for (const component of proposed.slice(0, 3)) {
      list.appendChild(h('li', {},
        h('span', { class: 'component-name', text: String(component.role || component.name || 'Usulan') }),
        h('span', { class: 'component-money mono', text: isNum(component.amount) ? fmtMoney(component.amount) : (isNum(component.unit_price) ? fmtMoney(component.unit_price) : '—') }),
        h('span', { class: 'badge badge-info', text: 'Usulan' })
      ));
    }
    for (const blocker of blockers.slice(0, 3)) {
      list.appendChild(h('li', { class: 'is-blocked' },
        h('span', { class: 'component-name', text: String(blocker.role || 'Komponen') }),
        h('span', { class: 'component-note', text: blocker.message || 'Katalog belum cocok' })
      ));
    }
    body.appendChild(h('section', { class: 'inspector-section' },
      h('h3', { text: 'Komponen & keputusan' }), list
    ));
  }

  box.appendChild(body);
  box.appendChild(h('footer', { class: 'inspector-actions' },
    evidence && evidence.href
      ? h('a', {
        class: 'btn btn-secondary btn-sm',
        href: evidence.href,
        target: '_blank',
        rel: 'noopener'
      }, icon('eye'), h('span', { text: 'Lihat bukti' }))
      : null,
    h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onClick: () => goStage('data') },
      icon('door'), h('span', { text: 'Data Pintu' })),
    h('button', { type: 'button', class: 'btn btn-primary btn-sm', onClick: () => openVeraDrawer(card.id) },
      h('span', { text: 'Buka panel fokus' }), icon('arrow-right'))
  ));
  return box;
}

function selectPrecisionItem(itemId) {
  const card = precisionCardById(itemId);
  if (!card) return;
  state.precisionItemId = itemId;
  for (const row of document.querySelectorAll('.precision-ledger-row')) {
    const current = row.getAttribute('data-item-id') === itemId;
    if (current) row.setAttribute('aria-current', 'true');
    else row.removeAttribute('aria-current');
  }
  const host = document.getElementById('precisionInspector');
  if (host) host.replaceWith(renderPrecisionInspector(card, state.review || {}));
}

function applyCommandFilter() {
  const input = document.getElementById('commandSearch');
  const query = (input && input.value ? input.value : '').trim().toLowerCase();
  let visible = 0;
  for (const row of document.querySelectorAll('.precision-ledger-row')) {
    const laneOk = state.precisionFilter === 'all' || row.getAttribute('data-lane') === state.precisionFilter;
    const text = (row.getAttribute('data-filter-text') || '').toLowerCase();
    const textOk = !query || text.includes(query);
    row.hidden = !(laneOk && textOk);
    if (!row.hidden) visible += 1;
  }
  const empty = document.querySelector('.precision-ledger-empty');
  if (empty) empty.hidden = visible > 0;
  for (const card of document.querySelectorAll('.vera-card')) {
    const text = (card.getAttribute('data-filter-text') || '').toLowerCase();
    card.hidden = Boolean(query) && !text.includes(query);
  }
}

function setPrecisionFilter(laneId) {
  state.precisionFilter = laneId || 'all';
  for (const tab of document.querySelectorAll('.precision-ledger-tab')) {
    const active = tab.getAttribute('data-lane') === state.precisionFilter;
    tab.classList.toggle('is-active', active);
    tab.setAttribute('aria-pressed', active ? 'true' : 'false');
  }
  applyCommandFilter();
}

function renderPrecisionLedger(model, review) {
  const cards = precisionCards(model);
  if (!cards.length) return null;
  if (!cards.some((card) => card.id === state.precisionItemId)) {
    const nextCard = model.next ? cards.find((card) => card.id === model.next) : null;
    state.precisionItemId = (nextCard || cards[0]).id;
  }
  const selected = cards.find((card) => card.id === state.precisionItemId) || cards[0];
  const counts = model.counts;
  const tabs = [
    ['all', 'Semua', cards.length],
    ['data', 'Data / Konflik', counts.data],
    ['catalog', 'Katalog', counts.catalog],
    ['approve', 'Persetujuan', counts.approve],
    ['ready', 'Beres', counts.ready]
  ];
  const ledger = h('section', { class: 'precision-ledger panel', 'aria-label': 'Buku item proyek' },
    h('header', { class: 'ledger-head' },
      h('div', { class: 'ledger-head-copy' },
        h('h2', { class: 'ledger-title', text: 'Buku item' }),
        h('p', { class: 'ledger-sub', text: cards.length + ' item · klik baris untuk melihat rincian' })
      ),
      h('div', { class: 'ledger-tabs', role: 'group', 'aria-label': 'Saring item' }, tabs.map(([id, label, count]) =>
        h('button', {
          type: 'button',
          class: 'precision-ledger-tab' + (state.precisionFilter === id ? ' is-active' : ''),
          'data-lane': id,
          'aria-pressed': state.precisionFilter === id ? 'true' : 'false',
          onClick: () => setPrecisionFilter(id)
        }, h('span', { text: label }), h('span', { class: 'tab-count', text: String(count) }))
      ))
    ),
    h('div', { class: 'ledger-columns', 'aria-hidden': 'true' },
      h('span', { text: 'Kode' }),
      h('span', { text: 'Deskripsi' }),
      h('span', { text: 'Qty' }),
      h('span', { text: 'Dimensi' }),
      h('span', { text: 'Harga' }),
      h('span', { text: 'Status' })
    ),
    h('div', { class: 'precision-ledger-rows' }, cards.map((card) => {
      const current = card.id === selected.id;
      const text = [card.code, card.description, card.dimsText, card.specText, card.reason,
        PRECISION_LANE_LABEL[card.lane]].filter(Boolean).join(' ').toLowerCase();
      const row = h('button', {
        type: 'button',
        class: 'precision-ledger-row',
        'data-item-id': card.id,
        'data-lane': card.lane,
        'data-filter-text': text,
        'aria-current': current ? 'true' : null,
        'aria-label': card.code + ' — ' + card.description + ' — ' + (PRECISION_LANE_LABEL[card.lane] || ''),
        onClick: () => selectPrecisionItem(card.id)
      },
        h('span', { class: 'ledger-code mono', text: card.code }),
        h('span', { class: 'ledger-desc' },
          h('span', { class: 'ledger-desc-title', text: card.description }),
          h('span', { class: 'ledger-desc-meta', text: [card.specText, card.reason].filter(Boolean).join(' · ') })
        ),
        h('span', { class: 'ledger-qty', text: card.quantityText }),
        h('span', { class: 'ledger-dims', text: card.dimsText || '—' }),
        h('span', { class: 'ledger-money', text: isNum(card.money) ? fmtMoney(card.money) : '—' }),
        h('span', { class: 'badge badge-' + (PRECISION_LANE_TONE[card.lane] || 'quiet'), text: PRECISION_LANE_LABEL[card.lane] || card.lane })
      );
      row.classList.add('tone-' + card.lane);
      return row;
    })),
    h('p', { class: 'precision-ledger-empty', hidden: true, text: 'Tidak ada item yang cocok dengan saringan.' })
  );
  const work = h('section', { class: 'precision-work' },
    ledger,
    renderPrecisionInspector(selected, review)
  );
  window.setTimeout(applyCommandFilter, 0);
  return work;
}

function renderVeraSwitch() {
  const wrap = h('div', { class: 'vera-switch', role: 'group', 'aria-label': 'Tampilan review' });
  for (const [id, label] of [['board', 'Papan'], ['list', 'Daftar']]) {
    wrap.appendChild(h('button', {
      type: 'button',
      class: 'vera-switch-btn' + (state.veraView === id ? ' is-active' : ''),
      'aria-pressed': state.veraView === id ? 'true' : 'false',
      onClick: () => {
        state.veraView = id;
        renderView();
      }
    }, label));
  }
  return wrap;
}

/* Focus drawer: one item, one decision, links back to the real sources. */

function veraCurrentCard() {
  const review = state.review;
  if (!review || !state.veraItemId) return null;
  const model = veraBoardModel(review, state.diagnostics);
  for (const lane of model.lanes) {
    const found = lane.items.find((card) => card.id === state.veraItemId);
    if (found) return found;
  }
  return null;
}

function veraReviewItem(itemId) {
  const items = (state.review && Array.isArray(state.review.items)) ? state.review.items : [];
  return items.find((item) => item.id === itemId) || null;
}

function veraProjectItem(itemId) {
  const items = (state.project && Array.isArray(state.project.items)) ? state.project.items : [];
  return items.find((item) => item.id === itemId) || null;
}

function openVeraDrawer(itemId) {
  state.veraItemId = itemId;
  state.veraError = null;
  renderVeraDrawer();
  const dialog = document.getElementById('veraDrawer');
  if (dialog && !dialog.open) {
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
  }
}

function closeVeraDrawer() {
  const dialog = document.getElementById('veraDrawer');
  if (dialog && dialog.open && typeof dialog.close === 'function') dialog.close();
  state.veraItemId = null;
  state.veraError = null;
}

function veraEvidenceRow(entry) {
  const bits = [entry.label];
  if (entry.page) bits.push('hal. ' + entry.page);
  if (entry.bbox) bits.push('area ' + entry.bbox);
  const row = h('div', { class: 'vera-evidence-row' },
    h('span', { class: 'vera-evidence-dot', 'aria-hidden': 'true' }),
    h('div', { class: 'vera-evidence-copy' },
      h('strong', { text: bits.join(' · ') }),
      entry.excerpt ? h('p', { class: 'vera-evidence-quote', text: entry.excerpt }) : null,
      !entry.href ? h('p', { class: 'small muted', text: 'File sumber tidak ada di proyek ini; bukti hanya berupa kutipan.' }) : null
    )
  );
  if (entry.href) {
    row.appendChild(h('a', {
      class: 'btn btn-sm btn-ghost',
      href: entry.href + (entry.page ? '#page=' + entry.page : ''),
      target: '_blank',
      rel: 'noopener'
    }, icon('external'), 'Buka'));
  }
  return row;
}

function renderVeraDrawer() {
  const card = document.getElementById('veraDrawerCard');
  if (!card) return;
  card.replaceChildren();
  const reviewItem = veraReviewItem(state.veraItemId);
  const projectItem = veraProjectItem(state.veraItemId);
  const cardModel = veraCurrentCard();
  if (!reviewItem || !projectItem) {
    card.appendChild(h('div', { class: 'drawer-head' },
      h('div', {}, h('h2', { id: 'veraDrawerTitle', text: 'Item tidak ditemukan' })),
      h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Tutup', onClick: closeVeraDrawer }, icon('x'))
    ));
    card.appendChild(h('div', { class: 'drawer-body' },
      h('p', { class: 'small muted', text: 'Muat ulang review untuk menyegarkan data item.' })));
    return;
  }
  const mandatoryForItem = veraMandatoryByItem(state.review)[reviewItem.id] || [];
  const lane = cardModel ? cardModel.lane : veraLaneFor(reviewItem, mandatoryForItem);
  const laneMeta = VERA_LANES.find((entry) => entry.id === lane) || VERA_LANES[0];
  const evidence = veraEvidence(reviewItem, state.review.documents || []);
  const permissions = veraPermissions(state.user);

  card.appendChild(h('div', { class: 'drawer-head' },
    h('div', {},
      h('div', { class: 'eyebrow', text: 'VERA · ' + (reviewItem.code || 'item') }),
      h('h2', { id: 'veraDrawerTitle', text: reviewItem.description || 'Tanpa deskripsi' }),
      h('div', { class: 'vera-drawer-badges' },
        h('span', { class: 'vera-lane-pill tone-' + laneMeta.tone, text: laneMeta.title }),
        statusBadge(reviewItem.status || 'candidate'),
        isNum(reviewItem.pricing && reviewItem.pricing.total_price)
          ? h('span', { class: 'badge badge-quiet', text: fmtMoney(reviewItem.pricing.total_price) })
          : h('span', { class: 'badge badge-quiet', text: 'Belum berharga' })
      )
    ),
    h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Tutup panel', onClick: closeVeraDrawer }, icon('x'))
  ));

  const body = h('div', { class: 'drawer-body' });
  card.appendChild(body);

  if (state.veraError) {
    body.appendChild(h('div', { class: 'notice notice-danger', role: 'alert' },
      icon('alert'), h('div', {}, h('strong', { text: 'Perubahan tidak tersimpan' }), h('p', { text: state.veraError }))));
  }

  const facts = h('div', { class: 'vera-drawer-facts' },
    h('div', {}, h('span', { text: 'Jumlah' }), h('strong', { text: cardModel ? cardModel.quantityText : veraQuantityText(reviewItem) })),
    h('div', {}, h('span', { text: 'Ukuran' }), h('strong', { text: veraDimensions(reviewItem) || '—' })),
    h('div', {}, h('span', { text: 'Spesifikasi' }), h('strong', { text: veraSpecLine(reviewItem) || '—' })),
    h('div', {}, h('span', { text: 'Sumber' }), h('strong', { text: reviewItem.source && reviewItem.source.file ? reviewItem.source.file + (reviewItem.source.page ? ' · hal. ' + reviewItem.source.page : '') : '—' }))
  );
  body.appendChild(h('section', { class: 'form-section' }, facts,
    h('div', { class: 'vera-drawer-links' },
      h('button', { type: 'button', class: 'btn btn-sm btn-secondary', onClick: () => {
        closeVeraDrawer();
        const target = veraProjectItem(reviewItem.id);
        if (target) openItemEditor(target);
      } }, icon('edit'), 'Koreksi semua data'),
      h('span', { class: 'small muted', text: 'Editor lengkap tetap di Data Pintu.' })
    )
  ));

  const missing = veraMissing(reviewItem);
  const conflicts = veraConflicts(reviewItem);
  if (missing.length) {
    const section = h('section', { class: 'form-section' },
      h('div', { class: 'form-section-title' }, icon('alert'), 'Yang menghalangi item ini'));
    const inputs = {};
    if (missing.length) {
      const form = h('div', { class: 'vera-gap-form' });
      for (const entry of missing) {
        const input = h('input', {
          id: 'veraField-' + entry.field,
          name: entry.field,
          type: entry.kind === 'number' ? 'text' : 'text',
          inputMode: entry.kind === 'number' ? 'decimal' : undefined,
          autocomplete: 'off',
          placeholder: entry.kind === 'number' ? 'angka' : 'isi dari sumber'
        });
        inputs[entry.field] = { input: input, entry: entry };
        form.appendChild(h('label', { class: 'field' + (entry.critical ? ' is-required' : '') },
          h('span', {}, entry.label, entry.critical
            ? h('em', { class: 'vera-required', text: ' wajib' })
            : h('em', { class: 'vera-optional', text: ' opsional' })),
          input,
          entry.action ? h('span', { class: 'field-hint', text: entry.action }) : null
        ));
      }
      section.appendChild(form);
      section.appendChild(h('div', { class: 'vera-gap-actions' },
        h('button', {
          type: 'button',
          class: 'btn btn-primary btn-sm',
          disabled: !permissions.projectWrite || Boolean(state.veraBusy),
          onClick: () => veraSaveGap(inputs)
        }, icon('save'), state.veraBusy === 'gap' ? 'Menyimpan…' : 'Simpan field'),
        h('span', { class: 'small muted', text: 'Nilai kosong tidak dikirim; angka tidak terbaca tetap kosong.' })
      ));
    }
    body.appendChild(section);
  }

  if (mandatoryForItem.length) {
    const mandatorySection = h('section', { class: 'form-section', id: 'veraMandatorySection' },
      h('div', { class: 'form-section-title' }, icon('lock'), 'Wajib untuk QT final'),
      h('p', { class: 'small muted', text: 'Gerbang QT final memakai 9 field spesifikasi. Field di bawah ini masih kosong/tidak konsisten; pembacaan tetap tersimpan tanpa nilai ini.' }));
    const controls = mandatoryForItem.map((entry) => veraMandatoryFieldControl(entry.field, entry.label, reviewItem[entry.field]));
    const siblings = [];
    for (const decision of veraMandatoryDecisions(state.review)) {
      if (!(decision.item_ids || []).includes(reviewItem.id)) continue;
      for (const code of (decision.codes || [])) {
        if (!siblings.includes(code)) siblings.push(code);
      }
    }
    mandatorySection.appendChild(h('div', { class: 'vera-gap-form' }, controls.map((control) => control.node)));
    mandatorySection.appendChild(h('div', { class: 'vera-gap-actions' },
      h('button', {
        type: 'button',
        class: 'btn btn-primary btn-sm',
        disabled: !permissions.projectWrite || Boolean(state.veraBusy),
        onClick: () => veraSaveMandatory(reviewItem, controls)
      }, icon('save'), state.veraBusy === 'mandatory' ? 'Menyimpan…' : 'Simpan field wajib'),
      siblings.length > 1
        ? h('button', {
          type: 'button',
          class: 'btn btn-sm btn-ghost',
          onClick: () => {
            const panel = document.getElementById('veraDecisions');
            closeVeraDrawer();
            if (panel) panel.scrollIntoView({ block: 'start' });
          }
        }, 'Isi untuk ' + siblings.join(', ') + ' sekaligus')
        : null,
      h('span', { class: 'small muted', text: 'Pilihan None hanya bila edging memang tidak dipakai.' })
    ));
    body.appendChild(mandatorySection);
  }

  if (conflicts.length) {
    const section = h('section', { class: 'form-section' },
      h('div', { class: 'form-section-title' }, icon('info'), 'Perbedaan AF (advisory, tidak menghalangi)'));
    for (const conflict of conflicts) {
      section.appendChild(h('div', { class: 'vera-conflict' },
        h('div', {},
          h('strong', { text: (conflict.label || conflict.field) + ' berbeda' }),
          h('p', { class: 'small', text: 'Gambar kerja: ' + reviewValueText(conflict.itemValue, conflict.field)
            + ' · AF: ' + reviewValueText(conflict.sourceValue, conflict.field) })),
        h('button', { type: 'button', class: 'btn btn-sm btn-secondary', onClick: () => {
          closeVeraDrawer();
          goStage('data');
        } }, 'Tinjau di Data Pintu')
      ));
    }
    body.appendChild(section);
  }

  const catalogBlockers = veraCatalogBlockers(reviewItem);
  const proposed = veraProposedComponents(reviewItem);
  const stored = veraStoredComponents(reviewItem);
  const catalogSection = h('section', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('layers'), 'Harga & komponen'));
  if (catalogBlockers.length) {
    catalogSection.appendChild(h('div', { class: 'notice notice-warn' },
      icon('alert'),
      h('div', {},
        h('strong', { text: 'Katalog belum bisa dipakai otomatis' }),
        h('ul', { class: 'vera-reason-list' }, catalogBlockers.map((entry) => h('li', { text: (entry.role ? roleLabel(entry.role) + ': ' : '') + entry.message }))))));
  }
  if (proposed.length) {
    catalogSection.appendChild(h('div', { class: 'vera-proposed' },
      h('p', { class: 'small muted', text: 'Server mengusulkan komponen berikut. Menambahkan usulan tidak menyetujui harga.' }),
      ...proposed.map((component) => h('div', { class: 'vera-proposed-row' },
        h('div', {},
          h('strong', { text: component.name || component.label || component.catalog_id || 'Komponen' }),
          h('span', { class: 'small muted', text: [component.section ? '§' + component.section : null, component.unit ? fmtMoney(component.unit_price) + '/' + component.unit : null].filter(Boolean).join(' · ') })),
        h('button', {
          type: 'button',
          class: 'btn btn-sm btn-secondary',
          disabled: !permissions.projectWrite || Boolean(state.veraBusy),
          onClick: () => veraAdoptProposal(reviewItem, component)
        }, 'Pakai usulan')
      ))
    ));
  }
  if (stored.length) {
    catalogSection.appendChild(h('div', { class: 'vera-stored' },
      h('p', { class: 'small muted', text: 'Komponen tersimpan pada item ini.' }),
      ...stored.map((component, index) => h('div', { class: 'vera-stored-row' + (component.approved === true ? ' is-approved' : '') },
        h('div', {},
          h('strong', { text: component.name || component.label || component.catalog_id || 'Komponen manual' }),
          h('span', { class: 'small muted', text: [
            component.section ? '§' + component.section : null,
            component.catalog_id || null,
            isNum(component.total_price) ? fmtMoney(component.total_price) : (isNum(component.unit_price) ? fmtMoney(component.unit_price) + (component.quantity ? ' × ' + fmtNum(component.quantity) : '') : 'harga belum ada')
          ].filter(Boolean).join(' · ') })),
        h('button', {
          type: 'button',
          class: 'btn btn-sm ' + (component.approved === true ? 'btn-secondary' : 'btn-primary'),
          disabled: !permissions.projectWrite || Boolean(state.veraBusy),
          onClick: () => veraSetComponentApproval(reviewItem, index, component.approved !== true)
        }, component.approved === true ? 'Batalkan setuju' : 'Setujui')
      ))
    ));
  } else if (!proposed.length) {
    catalogSection.appendChild(h('div', { class: 'vera-empty-note' },
      icon('info'), h('span', { text: 'Belum ada komponen katalog maupun manual. Lengkapi substrat/tebal agar server dapat mengusulkan harga.' })));
  }
  catalogSection.appendChild(h('button', {
    type: 'button',
    class: 'btn btn-sm btn-ghost',
    onClick: () => { closeVeraDrawer(); goStage('harga'); }
  }, 'Buka Estimasi', icon('arrow-right')));
  body.appendChild(catalogSection);

  body.appendChild(h('section', { class: 'form-section' },
    h('div', { class: 'form-section-title' }, icon('file'), 'Bukti sumber'),
    evidence.length
      ? h('div', { class: 'vera-evidence' }, evidence.map(veraEvidenceRow))
      : h('div', { class: 'vera-empty-note' }, icon('info'), h('span', { text: 'Belum ada rujukan file/halaman untuk item ini.' })),
    h('p', { class: 'small muted', text: 'Tautan membuka file asli yang tersimpan di proyek; area dan kutipan berasal dari hasil pembacaan server.' })
  ));

  const foot = h('div', { class: 'drawer-foot' },
    h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onClick: () => { closeVeraDrawer(); goStage('data'); } }, 'Data Pintu'),
    h('span', { class: 'spacer' }),
    h('span', { class: 'small muted', text: permissions.projectWrite ? 'Perubahan tersimpan ke server' : 'Baca saja' }),
    h('button', { type: 'button', class: 'btn btn-primary btn-sm', onClick: closeVeraDrawer }, 'Tutup')
  );
  card.appendChild(foot);
}

async function veraSaveGap(inputs) {
  const changes = {};
  try {
    for (const [field, entry] of Object.entries(inputs)) {
      // Source leaf geometry is never a manual VERA fill.
      if (field === 'leaf_widths_mm') continue;
      const raw = String(entry.input.value || '').trim();
      if (!raw) continue;
      if (entry.entry.kind === 'number') {
        const value = parseLocaleNumber(raw);
        if (!isNum(value)) throw new Error(entry.entry.label + ' harus berupa angka.');
        changes[field] = value;
      } else {
        changes[field] = raw;
      }
    }
    if (!Object.keys(changes).length) throw new Error('Isi minimal satu field sebelum menyimpan.');
  } catch (error) {
    state.veraError = error.message;
    renderVeraDrawer();
    return;
  }
  state.veraBusy = 'gap';
  try {
    await patchReviewItemChanges(state.veraItemId, changes);
    await Promise.all([refreshReview(true), refreshDiagnostics()]);
    state.veraError = null;
    toast('Field tersimpan. Item tetap perlu diperiksa; penerimaan review tidak otomatis.');
  } catch (error) {
    state.veraError = error.message;
  } finally {
    state.veraBusy = null;
    renderAll();
    renderVeraDrawer();
  }
}

async function veraSaveMandatory(reviewItem, controls) {
  let changes;
  try {
    changes = veraReadMandatoryControls(controls);
  } catch (error) {
    state.veraError = error.message;
    renderVeraDrawer();
    return;
  }
  state.veraBusy = 'mandatory';
  state.veraError = null;
  try {
    await patchReviewItemChanges(reviewItem.id, changes);
    state.reviewNotice = 'Field wajib QT disimpan. Penerimaan review dibatalkan sampai data diperiksa ulang.';
    toast('Field wajib QT tersimpan untuk ' + (reviewItem.code || 'item') + '.');
  } catch (error) {
    state.veraError = error.message;
  } finally {
    state.veraBusy = null;
    renderAll();
    if (state.veraItemId) renderVeraDrawer();
  }
}

async function veraAdoptProposal(reviewItem, component) {
  const projectItem = veraProjectItem(reviewItem.id) || reviewItem;
  const proposal = {
    role: (component && component.role) || null,
    label: component.name || component.label || null,
    entry_id: component.entry_id || component.catalog_id || null,
    proposed_component: {
      catalog_id: component.catalog_id || component.entry_id || null
    }
  };
  if (!proposal.proposed_component.catalog_id) {
    state.veraError = 'Usulan ini tidak menyertakan ID katalog.';
    renderVeraDrawer();
    return;
  }
  if (!window.confirm('Tambahkan ' + (proposal.label || proposal.proposed_component.catalog_id)
    + ' sebagai komponen draf? Komponen tetap belum disetujui.')) return;
  state.veraBusy = 'catalog';
  try {
    const data = await api.adoptCatalogProposals(state.project.id, reviewItem.id, {
      roles: proposal.role ? [proposal.role] : [],
      entry_ids: [proposal.proposed_component.catalog_id],
      replace: false
    });
    if (data && data.project) applyProjectPayload(data);
    state.reviewConfirmed = false;
    state.reviewNotice = 'Usulan katalog ditambahkan sebagai komponen draf; masih perlu disetujui.';
    await Promise.all([refreshReview(true), refreshDiagnostics()]);
    state.veraError = null;
    toast('Usulan ditambahkan sebagai komponen draf. Setujui komponen setelah diperiksa.');
  } catch (error) {
    state.veraError = error.message;
  } finally {
    state.veraBusy = null;
    renderAll();
    renderVeraDrawer();
  }
}

async function veraSetComponentApproval(reviewItem, index, approved) {
  const items = (state.project.items || []).map((item) => {
    if (item.id !== reviewItem.id) return item;
    const copy = deepCopy(item);
    const components = Array.isArray(copy.components) ? copy.components : [];
    if (!components[index]) return item;
    components[index].approved = approved === true;
    copy.components = components;
    return copy;
  });
  state.veraBusy = 'component';
  try {
    const data = await api.patchProject(state.project.id, { items: prepareItemsForPatch(items) });
    applyProjectPayload(data);
    state.reviewConfirmed = false;
    state.reviewNotice = 'Komponen diperbarui. Review yang pernah diterima otomatis dibatalkan.';
    await Promise.all([refreshReview(true), refreshDiagnostics()]);
    state.veraError = null;
    toast(approved ? 'Komponen disetujui. Harga server dihitung ulang.' : 'Persetujuan komponen dibatalkan.');
  } catch (error) {
    state.veraError = error.message;
  } finally {
    state.veraBusy = null;
    renderAll();
    renderVeraDrawer();
  }
}

/* One decision per group, with a focused form and the real door codes.   */

function veraOptionPairs(options) {
  return (options || []).map((entry) => (Array.isArray(entry) ? entry : [String(entry), String(entry)]));
}

function veraMandatoryFieldControl(field, label, currentValue) {
  if (field === 'glass_specs' || field === 'louver_specs') {
    const kind = field === 'glass_specs' ? 'glass' : 'louver';
    const name = kind === 'glass' ? 'Glass' : 'Louver';
    const specs = Array.isArray(currentValue) ? currentValue : [];
    const wrap = h('div', { class: 'vera-mini-field' },
      h('span', { text: label }),
      designSpecsField('vera' + name, name, specs, kind));
    return {
      field: field,
      label: label,
      node: wrap,
      kind: 'specs',
      read: () => collectSpecRows(wrap, name),
      current: specs
    };
  }
  const wrap = h('label', { class: 'vera-mini-field' }, h('span', { text: label }));
  const current = currentValue === null || currentValue === undefined ? '' : String(currentValue);
  let select = null;
  const options = {
    panel_series: veraOptionPairs(SERIES_OPTIONS),
    core: veraOptionPairs(coreOptions().map((entry) => [entry, coreDisplay(entry)])),
    design_type: veraOptionPairs(DESIGN_OPTIONS),
    edging_material: veraOptionPairs(EDGING_MATERIAL_OPTIONS.filter(([value]) => value !== 'none')),
    edging_type: veraOptionPairs(EDGING_TYPE_OPTIONS)
  }[field];
  if (options) {
    select = h('select', { name: field },
      h('option', { value: '' }, field === 'edging_type' ? '— pilih tipe —' : '— belum dipilih —'),
      options.map(([value, text]) => h('option', { value: value, selected: current === value }, text)));
    wrap.appendChild(select);
    return {
      field: field,
      label: label,
      node: wrap,
      kind: 'select',
      read: () => select.value,
      current: current
    };
  }
  const numeric = ['groove_lines', 'width_mm', 'height_mm', 'thickness_mm'].includes(field);
  const input = h('input', {
    name: field,
    type: 'text',
    inputmode: numeric ? 'decimal' : undefined,
    value: current,
    autocomplete: 'off',
    placeholder: numeric ? 'angka' : 'isi dari sumber'
  });
  wrap.appendChild(input);
  return {
    field: field,
    label: label,
    node: wrap,
    kind: numeric ? 'number' : 'text',
    read: () => String(input.value || '').trim(),
    current: current
  };
}

function veraReadMandatoryControls(controls) {
  const changes = {};
  const ordered = [...controls].sort((left, right) =>
    (left.field === 'edging_type' ? -1 : 0) - (right.field === 'edging_type' ? -1 : 0));
  for (const control of ordered) {
    if (control.field === 'edging_material' && changes.edging_type === 'none') continue;
    const raw = control.read();
    if (control.field === 'glass_specs' || control.field === 'louver_specs') {
      if (!Array.isArray(raw) || !raw.length) throw new Error(control.label + ' belum dipilih.');
      changes[control.field] = raw;
      continue;
    }
    if (control.field === 'edging_type' && raw === 'none') {
      changes.edging_type = 'none';
      changes.edging_material = null;
      continue;
    }
    if (!raw) throw new Error(control.label + ' belum dipilih.');
    if (control.kind === 'number') {
      const value = parseLocaleNumber(raw);
      if (!isNum(value)) throw new Error(control.label + ' harus berupa angka.');
      changes[control.field] = value;
    } else {
      changes[control.field] = raw;
    }
  }
  if (changes.edging_type && changes.edging_type !== 'none' && changes.edging_material === undefined) {
    throw new Error('Pilih material edging, atau tipe None bila memang tanpa edging.');
  }
  return changes;
}

function veraDecisionControls(decision, item) {
  const editable = new Set(['panel_series', 'core', 'design_type', 'edging_material', 'edging_type', 'groove_lines', 'glass_specs', 'louver_specs']);
  const fields = (decision.fields || []).filter((field) => editable.has(field));
  return fields.map((field) => {
    const label = (decision.labels || [])[decision.fields.indexOf(field)] || titleCase(field);
    return veraMandatoryFieldControl(field, label, item ? item[field] : '');
  });
}

function veraMandatoryFill(items, decision, changes) {
  const targetIds = Array.isArray(decision && decision.item_ids) ? decision.item_ids : [];
  const applied = [];
  const preserved = [];
  const next = (items || []).map((item) => {
    if (!targetIds.includes(item.id)) return item;
    const copy = deepCopy(item);
    for (const [field, value] of Object.entries(changes || {})) {
      const current = copy[field];
      const blank = current === null || current === undefined || String(current).trim() === '';
      if (blank) {
        copy[field] = value;
        applied.push((item.code || item.id) + ' ' + field);
      } else {
        preserved.push((item.code || item.id) + ' ' + field);
      }
    }
    return copy;
  });
  return { items: next, applied: applied, preserved: preserved };
}

async function veraApplyDecision(decision, controls) {
  let changes;
  try {
    changes = veraReadMandatoryControls(controls);
  } catch (error) {
    state.veraError = error.message;
    renderAll();
    return;
  }
  if (!Array.isArray(decision.item_ids) || !decision.item_ids.length) {
    state.veraError = 'Keputusan ini tidak menyebut item yang dapat diisi.';
    renderAll();
    return;
  }
  // Fill blanks only: an existing estimator value is never overwritten in bulk.
  const result = veraMandatoryFill(state.project.items || [], decision, changes);
  if (!result.applied.length) {
    state.veraError = 'Nilai sudah terisi; buka item untuk mengoreksi nilai yang ada.';
    renderAll();
    return;
  }
  const preserved = result.preserved;
  state.veraBusy = 'decision';
  state.veraError = null;
  try {
    const data = await api.patchProject(state.project.id, { items: prepareItemsForPatch(result.items) });
    applyProjectPayload(data);
    state.reviewConfirmed = false;
    state.reviewNotice = 'Field wajib QT diisi. Review yang pernah diterima otomatis dibatalkan.';
    await Promise.all([refreshReview(true), refreshDiagnostics()]);
    toast('Field wajib disimpan untuk ' + (decision.codes || []).join(', ')
      + (preserved.length ? '; nilai yang sudah ada tidak ditimpa.' : '.'));
  } catch (error) {
    state.veraError = error.message;
  } finally {
    state.veraBusy = null;
    renderAll();
    if (state.veraItemId) renderVeraDrawer();
  }
}

function renderMandatoryDecisions(review) {
  const decisions = veraMandatoryDecisions(review);
  if (!decisions.length) return null;
  const finalQt = review.final_qt || {};
  const summary = finalQt.summary || {};
  const blockedCount = isNum(summary.blocked_items) ? summary.blocked_items
    : (finalQt.blocked_items || []).length;
  const gaps = isNum(summary.field_gaps) ? summary.field_gaps
    : (finalQt.blockers || []).length;
  const panel = h('section', { class: 'panel vera-decisions', id: 'veraDecisions' },
    h('div', { class: 'section-head' },
      h('h2', { class: 'section-title', text: 'Keputusan sebelum QT final' }),
      h('span', { class: 'section-hint', text: decisions.length + ' keputusan · ' + gaps + ' isian · ' + blockedCount + ' item' })
    ),
    h('p', { class: 'small muted vera-decisions-note', text: 'Satu keputusan dapat mengisi beberapa pintu sekaligus. Hanya field kosong yang diisi; nilai yang sudah ada tidak ditimpa. Gerbang QT final tetap berlaku setelah penyimpanan.' })
  );
  if (state.veraError) {
    panel.appendChild(h('p', { class: 'form-error', role: 'alert', text: state.veraError }));
  }
  for (const decision of decisions) {
    const firstId = (decision.item_ids || [])[0] || null;
    const firstItem = firstId ? veraProjectItem(firstId) : null;
    const controls = veraDecisionControls(decision, null);
    const codes = (decision.codes || []).join(', ') || 'item terkait';
    const row = h('div', { class: 'vera-decision' },
      h('div', { class: 'vera-decision-copy' },
        h('strong', { text: decision.group_label }),
        h('p', { class: 'small muted', text: 'Kode: ' + codes + ' · ' + decision.gap_count + ' isian' }),
        (decision.messages || []).length
          ? h('p', { class: 'small', text: decision.messages[0] })
          : null
      )
    );
    if (controls.length) {
      const form = h('div', { class: 'vera-decision-form' },
        ...controls.map((control) => control.node),
        h('button', {
          type: 'button',
          class: 'btn btn-primary btn-sm',
          disabled: !veraCan('projectWrite') || Boolean(state.veraBusy),
          onClick: () => veraApplyDecision(decision, controls)
        }, icon('save'), state.veraBusy === 'decision' ? 'Menyimpan…' : 'Simpan untuk ' + codes)
      );
      row.appendChild(form);
    } else {
      row.appendChild(h('div', { class: 'vera-decision-form' },
        h('button', {
          type: 'button',
          class: 'btn btn-secondary btn-sm',
          disabled: !firstItem,
          onClick: () => { if (firstId) openVeraDrawer(firstId); }
        }, 'Periksa ' + (codes.split(',')[0] || 'item'), icon('arrow-right'))
      ));
    }
    row.appendChild(h('button', {
      type: 'button',
      class: 'btn btn-ghost btn-sm vera-decision-open',
      disabled: !firstItem,
      onClick: () => { if (firstId) openVeraDrawer(firstId); }
    }, 'Buka ' + (codes.split(',')[0] || 'item')));
    panel.appendChild(row);
  }
  return panel;
}


function renderVeraWorkspace(model, review, items) {
  const section = h('section', { class: 'section vera-workspace', id: 'veraWorkspace' });
  section.appendChild(h('div', { class: 'section-head' },
    h('h2', { class: 'section-title', text: 'Papan review' }),
    h('span', { class: 'section-hint', text: items.length + ' item · klik kartu untuk membuka satu keputusan' }),
    h('span', { class: 'spacer' }),
    state.veraView === 'board' || state.veraView === 'list' ? renderVeraSwitch() : null
  ));
  if (!items.length) {
    section.appendChild(h('div', { class: 'panel review-loading' },
      h('p', { text: 'Belum ada item. Unggah dan ekstrak dokumen terlebih dahulu.' }),
      h('button', { type: 'button', class: 'btn btn-secondary', onClick: () => goStage('dokumen') }, 'Buka Dokumen & OCR')
    ));
    return section;
  }
  if (state.veraView === 'list') {
    section.appendChild(h('div', { class: 'review-items' }, items.map(renderReviewItemCard)));
  } else {
    section.appendChild(renderVeraBoard(model));
    if (model.counts.excluded) {
      section.appendChild(h('p', { class: 'small muted vera-excluded-note',
        text: model.counts.excluded + ' item dikecualikan dari papan karena ditolak; item tersebut tetap tersimpan dan tidak dihitung ke total.' }));
    }
  }
  return section;
}

function renderReview() {
  if (!state.project) return;
  const review = state.review;
  const head = h('div', { class: 'page-head page-head-compact' },
    h('div', { class: 'page-head-main' },
      h('div', { class: 'eyebrow', text: 'VERA · Pemeriksaan' }),
      h('h1', { class: 'page-title', text: 'Papan verifikasi' }),
      h('p', { class: 'page-sub', text: 'Satu papan untuk melihat item mana yang perlu data, harga, keputusan, atau sudah siap ditawarkan. Kartu membuka satu panel fokus dengan bukti sumber dan aksi yang tersimpan ke server.' })
    ),
    h('div', { class: 'page-actions' },
      h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onClick: () => refreshReview(true) },
        icon('refresh'), state.reviewLoading ? 'Memuat…' : 'Muat ulang')
    )
  );
  els.view.appendChild(head);

  if (!state.diagnostics && !state.diagnosticsLoading) ensureDiagnosticsLoaded();
  const diagnosticPanel = renderDiagnosticWarningPanel('review');

  if (!review) {
    if (diagnosticPanel) els.view.appendChild(diagnosticPanel);
    els.view.appendChild(h('div', { class: 'panel review-loading' },
      state.reviewLoading ? h('p', { text: 'Memuat review pembacaan…' }) : h('p', { text: state.reviewError || 'Review belum tersedia. Muat ulang halaman ini.' })
    ));
    return;
  }

  const completeness = review.completeness || {};
  const blockers = Array.isArray(review.acceptance_blockers) ? review.acceptance_blockers : [];
  const warnings = Array.isArray(review.acceptance_warnings) ? review.acceptance_warnings : [];
  const tone = reviewStatusTone(review);
  const percent = isNum(completeness.percent) ? Math.max(0, Math.min(100, completeness.percent)) : 0;

  const boardModel = veraBoardModel(review, state.diagnostics);
  els.view.appendChild(renderVeraMission(boardModel, review));
  const precisionLedger = renderPrecisionLedger(boardModel, review);
  if (precisionLedger) els.view.appendChild(precisionLedger);
  if (diagnosticPanel) els.view.appendChild(diagnosticPanel);
  const decisionsPanel = renderMandatoryDecisions(review);
  if (decisionsPanel) els.view.appendChild(decisionsPanel);

  const summary = h('section', { class: 'panel review-summary' });
  summary.appendChild(h('div', { class: 'review-summary-top' },
    h('div', {},
      h('div', { class: 'review-summary-status' }, statusBadge(tone.value, tone.label)),
      h('h2', { text: review.accepted ? 'Pembacaan sudah diterima' : 'Pembacaan belum diterima' }),
      h('p', { class: 'small muted', text: review.accepted
        ? 'Diterima ' + fmtDate(review.accepted_at) + '. Perubahan item, aturan, atau pilihan katalog akan membatalkan penerimaan ini.'
        : 'Data hasil ekstraksi tetap dapat dilihat dan diedit. Penerimaan review dan pembuatan QT menunggu field wajib.' })
    ),
    h('div', { class: 'review-meter', title: percent + '% field bacaan terisi — bukan kesiapan QT final' },
      h('span', { class: 'review-meter-value', text: percent + '%' }),
      h('span', { class: 'small muted', text: 'kelengkapan pembacaan' }),
      h('div', { class: 'review-meter-bar' }, h('span', { style: { width: percent + '%' } })),
      h('span', { class: 'review-meter-note', text: '12 field bacaan per item · bukan gerbang QT final' })
    )
  ));
  summary.appendChild(h('div', { class: 'review-stats' }, compactReviewStats(completeness).map((stat) =>
    h('div', {}, h('strong', { text: stat.valueText }), h('span', { text: stat.label }))
  )));
  els.view.appendChild(summary);

  if (review.accepted) {
    els.view.appendChild(h('div', { class: 'notice notice-info' },
      icon('check-circle'),
      h('div', {},
        h('strong', { text: 'Review Pembacaan diterima — ini bukan approval komersial.' }),
        h('p', { text: 'QT masih memerlukan aturan yang disahkan, harga lengkap, dan finalisasi komersial seperti sebelumnya.' }),
        review.snapshot_digest ? h('p', { class: 'small', text: 'Snapshot: ' + review.snapshot_digest.slice(0, 16) + '…' }) : null
      )
    ));
  } else if (blockers.length) {
    const groups = [];
    const seen = new Map();
    for (const blocker of blockers) {
      const key = (blocker.title || '') + '\u0000' + (blocker.detail || '');
      if (seen.has(key)) { seen.get(key).count += 1; continue; }
      const entry = { blocker, count: 1 };
      seen.set(key, entry);
      groups.push(entry);
    }
    const list = h('ul', { class: 'review-blockers' }, groups.map((entry) => h('li', {},
      h('span', { text: (entry.blocker.title ? entry.blocker.title + ': ' : '') + (entry.blocker.detail || '') }),
      entry.count > 1 ? h('span', { class: 'badge badge-quiet', text: entry.count + '\u00d7' }) : null,
      entry.blocker.field_path
        ? h('button', { type: 'button', class: 'link-button', onClick: () => focusReviewField(entry.blocker.field_path) }, 'Buka field')
        : null
    )));
    const summaryText = blockers.length + ' hal menghalangi penerimaan';
    if (blockers.length > 3) {
      els.view.appendChild(h('details', { class: 'notice notice-danger review-blockers-fold' },
        h('summary', { class: 'review-blockers-summary' },
          icon('alert'),
          h('strong', { text: summaryText }),
          h('span', { class: 'small muted', text: groups.length + ' jenis field · buka untuk melihat' })
        ),
        list
      ));
    } else {
      els.view.appendChild(h('div', { class: 'notice notice-danger' },
        icon('alert'),
        h('div', {}, h('strong', { text: summaryText }), list)
      ));
    }
  } else if (review.can_accept) {
    els.view.appendChild(h('div', { class: 'notice' },
      icon('info'),
      h('div', {},
        h('strong', { text: 'Tidak ada field wajib yang menghalangi.' }),
        h('p', { text: warnings.length + ' catatan opsional tetap ditampilkan di bawah; periksa sebelum menerima.' })
      )
    ));
  }

  if (review.project_conflicts && review.project_conflicts.length) {
    els.view.appendChild(h('div', { class: 'notice notice-danger' },
      icon('alert'),
      h('div', {},
        h('strong', { text: 'Konflik antar-item' }),
        h('ul', { class: 'review-blockers' }, review.project_conflicts.map((conflict) => h('li', { text: conflict.message || String(conflict) })))
      )
    ));
  }

  const docs = Array.isArray(review.documents) ? review.documents : [];
  els.view.appendChild(h('details', { class: 'panel review-fold' },
    h('summary', { class: 'review-fold-head' },
      h('strong', { text: 'Dokumen sumber' }),
      h('span', { class: 'small muted', text: docs.length + ' dokumen · metode dan peringatan pembacaan' }),
      icon('chevron-down')
    ),
    docs.length
      ? h('div', { class: 'review-docs' }, docs.map(renderReviewDocumentCard))
      : h('p', { class: 'small muted', text: 'Belum ada dokumen.' })
  ));

  const items = Array.isArray(review.items) ? review.items : [];
  els.view.appendChild(renderVeraWorkspace(boardModel, review, items));

  const itemsWithOptional = items.filter((item) => (item.reading?.missing_fields || []).some((entry) => !entry.critical));
  if (itemsWithOptional.length) {
    els.view.appendChild(h('details', { class: 'section review-optional' },
      h('summary', { text: 'Catatan field opsional yang belum terbaca (' + warnings.length + ')' }),
      h('ul', { class: 'review-blockers' }, warnings.slice(0, 60).map((warning) => h('li', {},
        h('span', { text: warning.detail || warning.title || String(warning) }),
        warning.field_path ? h('button', { type: 'button', class: 'link-button', onClick: () => focusReviewField(warning.field_path) }, 'Buka field') : null
      ))),
      warnings.length > 60 ? h('p', { class: 'small muted', text: '+' + (warnings.length - 60) + ' catatan lain.' }) : null
    ));
  }

  const totals = review.totals || {};
  const totalsSection = h('section', { class: 'section' },
    h('div', { class: 'section-head' },
      h('h2', { class: 'section-title', text: 'Angka QT' }),
      h('span', { class: 'section-hint', text: 'Kosong berarti belum dihitung, bukan nol.' })
    ),
    h('div', { class: 'review-totals' },
      h('div', { class: 'panel review-total-card' },
        h('span', { class: 'small muted', text: 'Total QT dari komponen disetujui' }),
        h('strong', { text: isNum(totals.quote_total) ? fmtMoney(totals.quote_total) : 'Belum dapat dihitung' }),
        h('span', { class: 'small muted', text: (totals.priced_items || 0) + ' dari ' + (totals.quote_items || 0) + ' item berharga lengkap' })
      ),
      h('div', { class: 'panel review-total-card' },
        h('span', { class: 'small muted', text: 'Pembanding historis (bukan QT)' }),
        h('strong', { text: isNum(totals.historical_total) ? fmtMoney(totals.historical_total) : '—' }),
        h('span', { class: 'small muted', text: 'Tidak pernah dipakai otomatis sebagai harga baru.' })
      )
    ),
    totals.reason ? h('p', { class: 'small muted review-total-reason', text: totals.reason }) : null
  );
  els.view.appendChild(totalsSection);

  const finalQt = review.final_qt || {};
  const qtView = veraQtView(review);
  if (!qtView.ready) {
    const decisions = qtView.decisions;
    els.view.appendChild(h('div', { class: 'notice notice-danger', id: 'finalQtGate' },
      icon('lock'),
      h('div', {},
        h('strong', { text: 'QT final terkunci — ' + qtView.decisionCount + ' keputusan (' + qtView.gapCount
          + ' isian pada ' + (qtView.blockedItems === null ? 'item terkait' : qtView.blockedItems + ' item') + ')' }),
        h('ul', { class: 'review-blockers' }, decisions.map((decision) => h('li', {},
          h('span', { text: decision.group_label + ' — ' + (decision.codes || []).join(', ')
            + ' (' + (decision.fields || []).length + ' field)' }),
          (decision.item_ids || []).length
            ? h('button', {
              type: 'button',
              class: 'link-button',
              onClick: () => openVeraDrawer(decision.item_ids[0])
            }, 'Lengkapi ' + (decision.codes || [])[0])
            : null
        ))),
        h('p', { class: 'small muted', text: qtView.sub + ' ' + finalQtPolicyText(finalQt) })
      )
    ));
  } else if (finalQt.ready) {
    els.view.appendChild(h('div', { class: 'notice notice-info', id: 'finalQtGate' },
      icon('check-circle'),
      h('div', {}, h('strong', { text: 'Field wajib Item quotation lengkap.' }),
        h('p', { class: 'small muted', text: 'Ekspor tetap draf sampai keputusan komersial.' }))
    ));
  }

  const acceptance = h('section', { class: 'panel review-acceptance', id: 'reviewAcceptance' });
  acceptance.appendChild(h('div', { class: 'review-acceptance-head' },
    h('div', {},
      h('h2', { text: 'Simpan dan terima review' }),
      h('p', { class: 'small muted', text: 'Draf boleh disimpan walau belum lengkap. Penerimaan review hanya membuka QT; approval komersial tetap terpisah.' })
    ),
    statusBadge(tone.value, tone.label)
  ));
  if (!state.reviewNote && review.note) state.reviewNote = review.note;
  const note = h('textarea', {
    id: 'reviewNote',
    rows: 3,
    placeholder: 'Catatan pemeriksaan, misalnya: ukuran D1 dikonfirmasi dari gambar kerja revisi 2.',
    value: state.reviewNote
  });
  note.addEventListener('input', () => { state.reviewNote = note.value; });
  acceptance.appendChild(h('label', { class: 'field review-note' },
    h('span', { text: 'Catatan review (disimpan bersama snapshot)' }),
    note
  ));
  if (review.accepted) {
    acceptance.appendChild(h('div', { class: 'review-accepted-box' },
      icon('check-circle'),
      h('div', {},
        h('strong', { text: 'Diterima ' + fmtDate(review.accepted_at) + (review.accepted_by ? ' oleh ' + review.accepted_by : '') }),
        h('p', { class: 'small', text: 'Snapshot digest: ' + (review.snapshot_digest || '—') })
      )
    ));
  } else {
    const checkbox = h('input', { type: 'checkbox', id: 'reviewConfirm', checked: state.reviewConfirmed });
    checkbox.addEventListener('change', () => {
      state.reviewConfirmed = checkbox.checked;
      const button = document.getElementById('acceptReviewBtn');
      if (button) button.disabled = !state.reviewConfirmed || !review.can_accept || Boolean(state.reviewBusy);
    });
    const acceptDisabled = !state.reviewConfirmed || !review.can_accept || Boolean(state.reviewBusy);
    acceptance.appendChild(h('label', { class: 'review-confirm' },
      checkbox,
      h('span', { text: 'Saya sudah memeriksa dokumen sumber dan seluruh item di atas. Saya memahami ini adalah penerimaan pembacaan pra-QT, bukan approval komersial.' })
    ));
    acceptance.appendChild(h('div', { class: 'review-acceptance-actions' },
      h('button', {
        type: 'button',
        class: 'btn btn-secondary',
        disabled: Boolean(state.reviewBusy),
        onClick: saveReviewDraft
      }, icon('save'), state.reviewBusy === 'save' ? 'Menyimpan…' : 'Simpan draf review'),
      h('button', {
        type: 'button',
        class: 'btn btn-primary',
        id: 'acceptReviewBtn',
        disabled: acceptDisabled,
        title: review.can_accept ? 'Terima Review Pembacaan' : 'Lengkapi field wajib terlebih dahulu',
        onClick: acceptReadingReview
      }, icon('check-circle'), state.reviewBusy === 'accept' ? 'Menerima…' : 'Terima Review Pembacaan')
    ));
    if (!review.can_accept) {
      acceptance.appendChild(h('p', { class: 'small muted', text: 'Tombol terima dinonaktifkan sampai field wajib dan dokumen tak terbaca diselesaikan.' }));
    }
  }
  if (state.reviewError) {
    acceptance.appendChild(h('p', { class: 'form-error', role: 'alert', text: state.reviewError }));
  }
  if (state.reviewFieldError) {
    acceptance.appendChild(h('p', { class: 'form-error', role: 'alert', text: state.reviewFieldError }));
  }
  if (state.reviewNotice) {
    acceptance.appendChild(h('p', { class: 'review-notice', text: state.reviewNotice }));
  }
  acceptance.appendChild(h('p', { class: 'review-disclaimer', text: review.disclaimer || 'Penerimaan review bukan approval komersial.' }));
  els.view.appendChild(acceptance);
  els.view.appendChild(h('details', { class: 'page-note' },
    h('summary', { text: 'Bagaimana pembacaan ini bekerja' }),
    h('p', { text: 'Aplikasi membaca teks PDF dan OCR lokal; aplikasi tidak menafsirkan garis ukuran atau simbol pada gambar. Ukuran yang tidak terbaca tetap kosong dan harus diisi estimator dari sumber.' })
  ));
}

/* ------------------------------------------------------------------ */
/* Pricing                                                             */
/* ------------------------------------------------------------------ */

function renderPricing() {
  const project = state.project;
  const items = project.items || [];
  const pricing = projectPricing();
  const open = openIssues(project);

  if (!state.review && !state.reviewLoading) ensureReviewLoaded();
  const head = h('div', { class: 'page-head' },
    h('div', { class: 'page-head-main' },
      h('div', { class: 'eyebrow', text: 'Estimasi' }),
      h('h1', { class: 'page-title', text: 'Estimasi' }),
      h('p', { class: 'page-sub', text: 'Subtotal diketahui dihitung dari rate yang sudah pasti. Kandidat dan peran tanpa rate tetap di luar angka; QT hanya terbuka setelah review diterima.' })
    ),
    projectApproved(project)
      ? h('div', { class: 'page-actions' },
        h('span', { class: 'badge badge-approved badge-final', title: 'Proyek sudah difinalisasi' }, icon('check-circle'), 'Sudah final'))
      : null
  );
  els.view.appendChild(head);

  if (!items.length) {
    els.view.appendChild(h('div', { class: 'panel pricing-empty' },
      icon('ocr'),
      h('h3', { text: 'Belum ada data pintu untuk dihitung' }),
      h('p', { text: 'Data pintu dibaca dari AF dan gambar kerja. Setelah data lengkap, server mengusulkan komponen dari katalog; nilai yang belum dibuktikan tidak diisi dengan harga.' }),
      h('div', { class: 'pricing-empty-actions' },
        h('button', { type: 'button', class: 'btn btn-primary', style: { marginTop: '14px' }, onClick: () => goStage('dokumen') },
          icon('upload'), state.auth?.cloud_mode ? 'Daftar dokumen' : 'Baca dokumen'
        ),
        h('button', { type: 'button', class: 'btn btn-ghost', style: { marginTop: '14px' }, onClick: () => goStage('data') },
          'Periksa Data Pintu'
        )
      )
    ));
    return;
  }

  if (pricing && ['unavailable', 'error'].includes(pricing.status)) {
    els.view.appendChild(h('div', { class: 'notice notice-danger', style: { marginBottom: '16px' } },
      icon('alert'),
      h('div', {},
        h('strong', { text: 'Perhitungan tidak dapat dijalankan' }),
        h('p', { text: (pricing.blockers || ['Perhitungan tidak dapat dijalankan.']).join(' ') })
      )
    ));
  }

  if (!state.diagnostics && !state.diagnosticsLoading) ensureDiagnosticsLoaded();
  const strip = renderEstimateSummaryStrip(state.diagnostics, { itemCount: items.length });
  if (strip) els.view.appendChild(strip);
  const diagnosticPanel = renderDiagnosticWarningPanel('harga');
  if (diagnosticPanel) els.view.appendChild(diagnosticPanel);

  const quoteItems = items.filter((item) => !['candidate', 'rejected'].includes(String(item.status || '').toLowerCase()));
  const candidateCount = items.length - quoteItems.length;
  const priced = quoteItems.filter((item) => pricingIsOk(item)).length;
  const blockedItems = quoteItems.length - priced;
  const approvedComponents = quoteItems.reduce((sum, item) => {
    const components = item.pricing?.components || item.components || [];
    return sum + components.filter((component) => component.approved === true).length;
  }, 0);
  const totalComponents = quoteItems.reduce((sum, item) => {
    const components = item.pricing?.components || item.components || [];
    return sum + components.length;
  }, 0);

  els.view.appendChild(h('div', { class: 'summary-bar summary-bar-compact' },
    h('div', { class: 'summary-cell primary' },
      h('div', { class: 'summary-label', text: projectApproved(project) ? 'Total proyek final' : 'Total QT' }),
      h('div', { class: 'summary-value', text: isNum(pricing?.total_price) ? fmtMoney(pricing.total_price) : 'Belum final' }),
      h('div', { class: 'summary-note', text: projectApproved(project)
        ? 'Difinalisasi ' + fmtDate(project.approved_at || project.updated_at) + '.'
        : 'Baru keluar bila semua item dikonfirmasi dan komponennya disetujui.' })
    ),
    h('div', { class: 'summary-cell' },
      h('div', { class: 'summary-label', text: 'Item siap QT' }),
      h('div', { class: 'summary-value', text: quoteItems.length ? priced + ' / ' + quoteItems.length : 'Belum ada' }),
      h('div', { class: 'summary-note', text: quoteItems.length
        ? (blockedItems ? blockedItems + ' item terhambat harga' : 'Semua item terkonfirmasi siap')
        : candidateCount + ' kandidat belum dikonfirmasi' })
    ),
    h('div', { class: 'summary-cell' },
      h('div', { class: 'summary-label', text: 'Komponen disetujui' }),
      h('div', { class: 'summary-value', text: totalComponents ? approvedComponents + ' / ' + totalComponents : 'Belum ada' }),
      h('div', { class: 'summary-note', text: totalComponents ? 'Hanya komponen dicentang yang dihitung' : 'Belum ada komponen diusulkan' })
    ),
    h('div', { class: 'summary-cell' },
      h('div', { class: 'summary-label', text: 'Isu terbuka' }),
      h('div', { class: 'summary-value', text: String(open.length) }),
      h('div', { class: 'summary-note', text: open.length ? 'Finalisasi diblokir' : 'Tidak ada blocker isu' })
    )
  ));

  if (candidateCount) {
    els.view.appendChild(h('div', { class: 'notice notice-info', style: { marginBottom: '12px' } },
      icon('info'),
      h('div', {},
        h('strong', { text: candidateCount + ' item masih berstatus kandidat' }),
        h('p', { text: 'Kandidat tidak ikut dihitung server dan tidak masuk total proyek. Konfirmasi di Data Pintu bila datanya sudah diperiksa.' })
      )
    ));
  }

  const selected = items.find((item) => item.id === state.pricingItemId) || items[0];
  if (!state.pricingItemId || !items.some((item) => item.id === state.pricingItemId)) {
    state.pricingItemId = selected.id;
    state.componentDraft = null;
    state.componentDraftItemId = null;
    state.componentDirty = false;
  }

  const list = h('div', { class: 'panel pricing-list' },
    h('div', { class: 'panel-head' },
      h('h2', { text: 'Item & harga' }),
      h('span', { class: 'spacer' }),
      h('span', { class: 'small muted', text: items.length + ' item' })
    ),
    items.map((item) => {
      const itemPrice = itemPricing(item);
      const ok = itemPrice && itemPrice.status === 'ok';
      return h('button', {
        type: 'button',
        class: 'price-item',
        'aria-current': item.id === selected.id ? 'true' : null,
        onClick: () => {
          if (item.id === state.pricingItemId && state.componentDraft) return;
          if (item.id !== state.pricingItemId && state.componentDirty) {
            if (!window.confirm('Komponen pada item ini belum disimpan. Ganti item?')) return;
            state.componentDirty = false;
            state.componentDraft = null;
            state.componentDraftItemId = null;
          }
          state.pricingItemId = item.id;
          state.pricingError = null;
          state.componentDraft = makeComponentDraft(item);
          state.componentDraftItemId = item.id;
          renderView();
        }
      },
        h('span', {},
          h('div', { class: 'price-item-code', text: item.code || 'Tanpa kode' }),
          h('div', { class: 'price-item-desc', text: item.description || 'Tanpa deskripsi' })
        ),
        h('span', {},
          statusBadge(itemPrice?.status || 'blocked', humanStatus(itemPrice?.status || 'blocked'))
        ),
        h('span', { class: 'price-item-total' },
          ok ? fmtMoney(itemPrice.total_price) : '—',
          h('span', { text: ok ? fmtMoney(itemPrice.unit_price) + ' / unit' : 'Belum dihitung' })
        ),
        icon('chevron-right')
      );
    })
  );

  els.view.appendChild(h('div', { class: 'pricing-layout' }, list, renderPricingEditor(selected)));
}

function renderQT() {
  const project = state.project;
  if (!project) return;
  const items = project.items || [];
  const pricing = projectPricing();
  const review = state.review;
  if (!state.diagnostics && !state.diagnosticsLoading) ensureDiagnosticsLoaded();
  if (!review && !state.reviewLoading) ensureReviewLoaded();

  const gate = quoteGateView(review, pricing, state.diagnostics);
  const model = stageNavModel(projectStageMetrics(project));

  els.view.appendChild(h('div', { class: 'page-head' },
    h('div', { class: 'page-head-main' },
      h('div', { class: 'eyebrow', text: 'Keluaran' }),
      h('h1', { class: 'page-title', text: 'QT' }),
      h('p', { class: 'page-sub', text: 'Satu pintu keluar: total komponen yang disetujui, review yang diterima, dan ekspor draf. Belum ada angka yang dipaksakan.' })
    ),
    h('div', { class: 'page-actions' },
      h('a', {
        class: 'btn btn-primary' + (gate.ready ? '' : ' is-disabled'),
        href: exportUrl(project),
        onClick: handleExportClick,
        'aria-disabled': gate.ready ? null : 'true',
        title: gate.ready ? 'Unduh draf Excel' : 'Lengkapi gerbang QT terlebih dahulu'
      }, icon('download'), 'Ekspor draf'),
      h('button', { type: 'button', class: 'btn btn-ghost', onClick: () => goStage('review') }, 'Buka Review')
    )
  ));

  const status = h('section', { class: 'panel qt-status' + (gate.ready ? ' is-ready' : '') },
    h('div', { class: 'qt-status-main' },
      h('div', { class: 'qt-eyebrow', text: gate.ready ? 'Siap diekspor' : 'Terkunci' }),
      h('div', { class: 'qt-total', text: gate.totalText }),
      h('div', { class: 'qt-note', text: gate.ready
        ? 'Total dihitung server dari komponen yang disetujui. Ekspor tetap draf sampai finalisasi komersial.'
        : (isNum(gate.total)
          ? 'Total dari komponen yang disetujui; QT final belum boleh diekspor sampai gerbang terpenuhi.'
          : 'Angka ini bukan Rp0: total belum dapat dihitung dari data yang ada.') }),
    ),
    gate.reasons.length
      ? h('ul', { class: 'qt-reasons' }, gate.reasons.map((reason) => h('li', { text: reason })))
      : h('p', { class: 'small muted', text: 'Semua gerbang terpenuhi.' })
  );
  els.view.appendChild(status);

  const strip = renderEstimateSummaryStrip(state.diagnostics, { itemCount: items.length });
  if (strip) els.view.appendChild(strip);

  els.view.appendChild(h('section', { class: 'panel qt-gates', 'aria-labelledby': 'qtGatesTitle' },
    h('div', { class: 'panel-head' },
      h('h2', { id: 'qtGatesTitle', text: 'Gerbang QT' }),
      h('span', { class: 'spacer' }),
      h('span', { class: 'small muted', text: 'Diperiksa server saat ekspor dan finalisasi' })
    ),
    h('ul', { class: 'gate-list' }, gate.gates.map((entry) => h('li', { class: 'gate-row ' + (entry.ok ? 'is-ok' : 'is-bad') },
      h('span', { class: 'gate-mark', 'aria-hidden': 'true' }, icon(entry.ok ? 'check' : 'alert')),
      h('span', { class: 'gate-body' },
        h('strong', { text: entry.label }),
        h('span', { class: 'gate-note', text: entry.note })
      ),
      entry.stage && !entry.ok
        ? h('button', { type: 'button', class: 'link-btn', onClick: () => goStage(entry.stage) }, 'Buka', icon('chevron-right'))
        : null
    )))
  ));

  els.view.appendChild(h('div', { class: 'qt-footer-note' },
    h('span', { text: 'Langkah terakhir: finalisasi komersial.' }),
    h('button', { type: 'button', class: 'link-btn', onClick: () => goStage('review') }, 'Kembali ke Review'),
    h('span', { class: 'rail-sep', 'aria-hidden': 'true' }),
    h('button', { type: 'button', class: 'link-btn', onClick: () => openFinalizeDialog() }, 'Finalisasi proyek')
  ));
}

function makeComponentDraft(item) {
  return (item.components || []).map((component) => ({
    ...deepCopy(component),
    quantity: component.quantity === null || component.quantity === undefined ? null : component.quantity,
    unit_price: component.unit_price === null || component.unit_price === undefined ? null : component.unit_price,
    approved: component.approved === true,
    _edited: false
  }));
}

function componentAmountPreview(component) {
  if (!component._edited && isNum(component.amount)) return component.amount;
  const quantityRaw = component.quantity;
  const unitRaw = component.unit_price;
  const quantity = quantityRaw === '' || quantityRaw === null || quantityRaw === undefined ? 1 : parseLocaleNumber(quantityRaw);
  const unit = unitRaw === '' || unitRaw === null || unitRaw === undefined ? null : parseLocaleNumber(unitRaw);
  if (!isNum(quantity) || !isNum(unit) || quantity < 0 || unit < 0) return null;
  return quantity * unit;
}

function renderPricingEditor(item) {
  if (!state.componentDraft || state.componentDraftItemId !== item.id) {
    state.componentDraft = makeComponentDraft(item);
    state.componentDraftItemId = item.id;
    state.componentDirty = false;
  }
  const itemPrice = itemPricing(item);
  const pricing = projectPricing();
  const draft = state.componentDraft;
  const projectRuleCount = Math.max(0, (itemPrice?.components || []).length - draft.length);

  const blockers = Array.isArray(itemPrice?.blockers) ? itemPrice.blockers : [];
  const editor = h('section', { class: 'panel pricing-editor', 'aria-labelledby': 'pricingEditorTitle' });

  editor.appendChild(h('div', { class: 'pricing-editor-head' },
    h('div', { class: 'code', text: item.code || 'Tanpa kode' }),
    h('h3', { id: 'pricingEditorTitle', text: item.description || 'Item tanpa deskripsi' }),
    h('div', { style: { marginTop: '6px', display: 'flex', gap: '6px', flexWrap: 'wrap' } },
      statusBadge(itemPrice?.status || 'blocked', humanStatus(itemPrice?.status || 'blocked')),
      itemHasHistorical(item) ? h('span', { class: 'badge badge-historical', text: 'Pembanding historis' }) : null
    )
  ));

  const body = h('div', { class: 'pricing-editor-body' });

  if (!pricing || pricing.status === 'unavailable') {
    body.appendChild(h('div', { class: 'notice notice-danger' },
      icon('alert'),
      h('div', {}, h('strong', { text: 'Perhitungan tidak tersedia' }), h('p', { text: 'Server tidak dapat memuat modul harga.' }))
    ));
  }

  if (itemHasHistorical(item)) {
    body.appendChild(h('div', { class: 'historical-box' },
      h('h4', {}, icon('info'), 'Nilai historis · bukan harga berlaku'),
      h('div', { class: 'historical-grid' },
        h('div', { class: 'historical-cell' }, 'Harga satuan', h('strong', { text: fmtMoney(item.historical?.unit_price) })),
        h('div', { class: 'historical-cell' }, 'Total', h('strong', { text: fmtMoney(item.historical?.total_price) }))
      ),
      h('p', { text: 'Harga ini berasal dari QT lama dan tidak dipakai untuk menghitung penawaran saat ini.' })
    ));
  }

  if (blockers.length) {
    body.appendChild(h('div', { class: 'blocker-box' },
      h('h4', {}, icon('alert'), 'Yang menghambat harga'),
      h('ul', {}, blockers.map((blocker) => h('li', { text: blocker })))
    ));
  }

  if (state.pricingError) {
    body.appendChild(h('p', { class: 'form-error', role: 'alert', text: state.pricingError }));
  }

  body.appendChild(renderCatalogProposals(item));

  body.appendChild(h('div', { class: 'section-head', style: { marginTop: '14px', marginBottom: '0' } },
    h('h4', { class: 'section-title', text: 'Komponen manual (override)' }),
    h('span', { class: 'section-hint', text: 'Hanya bila usulan katalog tidak cocok; centang setelah diverifikasi' }),
    h('span', { class: 'spacer' }),
    h('button', {
      type: 'button',
      class: 'btn btn-sm btn-ghost',
      title: 'Isi komponen dari katalog pricelist 2027',
      onClick: () => openCatalogPicker(item)
    }, icon('file'), 'Pilih dari katalog')
  ));

  if (!draft.length) {
    body.appendChild(h('div', { class: 'components-empty' },
      icon('info'),
      h('div', {},
        h('strong', { text: 'Belum ada komponen tersimpan' }),
        h('p', { text: 'Server membuat usulan komponen dari katalog berdasarkan substrat, seri, tebal, ukuran, dan jumlah item. Periksa panel “Usulan komponen dari katalog” di atas; komponen manual hanya untuk override yang diaudit, bukan langkah pertama mengisi harga.' }),
        h('div', { class: 'components-empty-actions' },
          h('button', {
            type: 'button',
            class: 'btn btn-sm btn-secondary',
            onClick: () => {
              const panel = els.view.querySelector('.catalog-proposals');
              if (panel) {
                panel.scrollIntoView({ behavior: 'smooth', block: 'start' });
                panel.classList.add('is-highlighted');
                window.setTimeout(() => panel.classList.remove('is-highlighted'), 1600);
              }
            }
          }, 'Lihat usulan katalog'),
          h('button', {
            type: 'button',
            class: 'btn btn-sm btn-ghost',
            onClick: () => refreshReview(true)
          }, icon('refresh'), 'Muat ulang usulan')
        )
      )
    ));
  } else {
    const table = h('table', { class: 'component-table' },
      h('thead', {},
        h('tr', {},
          h('th', { scope: 'col', text: 'Nama' }),
          h('th', { scope: 'col', style: { width: '48px' }, text: 'Qty' }),
          h('th', { scope: 'col', style: { width: '92px' }, text: 'Harga' }),
          h('th', { scope: 'col', class: 'num-col', text: 'Jumlah' }),
          h('th', { scope: 'col', style: { width: '42px' }, text: 'Setuju' }),
          h('th', { scope: 'col', style: { width: '24px' } }, h('span', { class: 'visually-hidden', text: 'Hapus' }))
        )
      ),
      h('tbody', {}, draft.map((component, index) => renderComponentRow(component, index)))
    );
    body.appendChild(table);
  }

  body.appendChild(h('p', { class: 'amount-note', text: 'Pratinjau jumlah = qty × harga satuan. Total final tetap dihitung server dari komponen yang disetujui.' }));

  body.appendChild(h('div', { class: 'price-total-box' },
    h('div', { class: 'price-line' }, h('span', { text: 'Qty item' }), h('strong', { text: isNum(item.quantity) ? fmtNum(item.quantity) : 'Belum diisi' })),
    h('div', { class: 'price-line' }, h('span', { text: 'Harga satuan item' }), h('strong', { text: isNum(itemPrice?.unit_price) ? fmtMoney(itemPrice.unit_price) : '—' })),
    h('div', { class: 'price-line grand' }, h('span', { text: 'Total item' }), h('strong', { text: isNum(itemPrice?.total_price) ? fmtMoney(itemPrice.total_price) : 'Belum dihitung' }))
  ));

  if (projectRuleCount) {
    body.appendChild(h('p', { class: 'amount-note', text: projectRuleCount + ' komponen tambahan dari aturan ikut dihitung server, tidak dapat diubah dari item ini.' }));
  }

  const addBtn = h('button', {
    type: 'button',
    class: 'btn btn-sm btn-ghost',
    onClick: () => {
      state.componentDraft.push({ name: '', quantity: null, unit_price: null, amount: null, approved: false, _edited: true });
      markComponentDirty();
      renderView();
      requestAnimationFrame(() => {
        const names = els.view.querySelectorAll('.component-table input[data-component-name]');
        const last = names[names.length - 1];
        if (last) last.focus();
      });
    }
  }, icon('plus'), 'Komponen');

  const cancelBtn = h('button', {
    type: 'button',
    class: 'btn btn-sm btn-ghost',
    disabled: !state.componentDirty,
    onClick: () => {
      state.componentDraft = makeComponentDraft(item);
      state.componentDraftItemId = item.id;
      state.componentDirty = false;
      state.pricingError = null;
      updateDirtyFlag();
      renderView();
    }
  }, 'Batalkan');

  const saveBtn = h('button', {
    type: 'button',
    class: 'btn btn-sm btn-primary',
    disabled: !state.componentDirty,
    onClick: saveComponents
  }, 'Simpan komponen');

  editor.appendChild(body);
  editor.appendChild(h('div', { class: 'pricing-editor-foot' },
    h('span', { class: 'save-state', text: state.componentDirty ? 'Belum disimpan' : 'Tersimpan di server' }),
    h('span', { class: 'spacer' }),
    addBtn,
    cancelBtn,
    saveBtn
  ));

  function markComponentDirty() {
    state.componentDirty = true;
    updateDirtyFlag();
    const foot = els.view.querySelector('.pricing-editor-foot');
    if (foot) {
      const save = foot.querySelector('.btn-primary');
      if (save) save.disabled = false;
      const note = foot.querySelector('.save-state');
      if (note) note.textContent = 'Belum disimpan';
    }
  }

  function renderComponentRow(component, index) {
    const amount = componentAmountPreview(component);
    const row = h('tr', { class: component.approved ? '' : 'is-unapproved' });
    row.appendChild(h('td', {},
      h('input', {
        class: 'input-xs input-name',
        type: 'text',
        value: component.name || '',
        placeholder: 'Nama komponen',
        'aria-label': 'Nama komponen ' + (index + 1),
        'data-component-name': 'true',
        onInput: (event) => { component.name = event.target.value; markComponentDirty(); }
      })
    ));
    row.appendChild(h('td', {},
      h('input', {
        class: 'input-xs input-num',
        type: 'text',
        inputmode: 'decimal',
        value: toInputValue(component.quantity),
        placeholder: '1',
        'aria-label': 'Qty komponen ' + (component.name || index + 1),
        onInput: (event) => {
          component.quantity = event.target.value;
          component._edited = true;
          markComponentDirty();
          const cell = row.querySelector('.amount-cell');
          if (cell) cell.textContent = fmtMoney(componentAmountPreview(component));
        }
      })
    ));
    row.appendChild(h('td', {},
      h('input', {
        class: 'input-xs input-num',
        type: 'text',
        inputmode: 'decimal',
        value: toInputValue(component.unit_price),
        placeholder: '0',
        'aria-label': 'Harga satuan komponen ' + (component.name || index + 1),
        onInput: (event) => {
          component.unit_price = event.target.value;
          component._edited = true;
          markComponentDirty();
          const cell = row.querySelector('.amount-cell');
          if (cell) cell.textContent = fmtMoney(componentAmountPreview(component));
        }
      })
    ));
    row.appendChild(h('td', { class: 'amount-cell', text: fmtMoney(amount) }));
    row.appendChild(h('td', { class: 'check-cell' },
      h('input', {
        type: 'checkbox',
        checked: component.approved === true,
        'aria-label': 'Setujui komponen ' + (component.name || index + 1),
        onChange: (event) => {
          component.approved = event.target.checked;
          markComponentDirty();
          row.classList.toggle('is-unapproved', !component.approved);
        }
      })
    ));
    row.appendChild(h('td', { class: 'remove-cell' },
      h('button', {
        type: 'button',
        class: 'icon-btn component-del',
        'aria-label': 'Hapus komponen ' + (component.name || index + 1),
        onClick: () => {
          state.componentDraft.splice(index, 1);
          markComponentDirty();
          renderView();
        }
      }, icon('x'))
    ));
    return row;
  }

  async function saveComponents() {
    try {
      state.pricingError = null;
      const payload = draft.map((component, index) => {
        const name = String(component.name || '').trim();
        if (!name) throw new Error('Nama komponen ' + (index + 1) + ' wajib diisi.');
        let quantity = component.quantity;
        if (typeof quantity === 'string') {
          quantity = quantity.trim() ? parseLocaleNumber(quantity) : null;
        }
        if (quantity !== null && (Number.isNaN(quantity) || quantity <= 0)) {
          throw new Error('Qty komponen "' + name + '" harus lebih dari 0 atau dikosongkan.');
        }
        let unit = component.unit_price;
        if (typeof unit === 'string') {
          unit = unit.trim() ? parseLocaleNumber(unit) : null;
        }
        if (unit !== null && (Number.isNaN(unit) || unit < 0)) {
          throw new Error('Harga satuan komponen "' + name + '" tidak valid.');
        }
        const amount = component._edited ? null : (isNum(component.amount) ? component.amount : null);
        const clean = { ...deepCopy(component), name, quantity, unit_price: unit, amount, approved: component.approved === true };
        delete clean._edited;
        return clean;
      });

      const items = (state.project.items || []).map((entry) => {
        if (entry.id !== item.id) return deepCopy(entry);
        const copy = deepCopy(entry);
        copy.components = payload;
        delete copy.pricing;
        return copy;
      });

      saveBtn.disabled = true;
      saveBtn.textContent = 'Menyimpan…';
      const data = await api.patchProject(state.project.id, { items: prepareItemsForPatch(items) });
      applyProjectPayload(data);
      state.componentDirty = false;
      state.componentDraft = null;
      state.componentDraftItemId = null;
      state.pricingError = null;
      renderAll();
      refreshProjectListSilently();
      toast('Komponen harga disimpan. Total dihitung ulang oleh server.');
    } catch (error) {
      state.pricingError = error.message;
      state.componentDirty = true;
      renderView();
      requestAnimationFrame(() => {
        const errorNode = els.view.querySelector('.pricing-editor .form-error');
        if (errorNode) errorNode.scrollIntoView({ block: 'center', behavior: 'smooth' });
      });
    }
  }

  return editor;
}

/* ------------------------------------------------------------------ */
/* Rules                                                               */
/* ------------------------------------------------------------------ */

function ensureRulesLoaded(force) {
  if (state.rulesLoading) return;
  if (state.rulesData && !force) {
    if (!state.ruleDraft) state.ruleDraft = deepCopy(state.rulesData.rules || []);
    return;
  }
  state.rulesLoading = true;
  state.rulesError = null;
  if (state.stage === 'aturan') renderView();
  api.getRules()
    .then((data) => {
      state.rulesData = data;
      state.ruleDraft = deepCopy(data.rules || []);
      state.rulesDirty = false;
    })
    .catch((error) => {
      state.rulesError = error.message;
    })
    .finally(() => {
      state.rulesLoading = false;
      if (state.stage === 'aturan') renderView();
    });
}

function renderRules() {
  ensurePricelistsLoaded();
  const head = h('div', { class: 'page-head' },
    h('div', { class: 'page-head-main' },
      h('div', { class: 'eyebrow', text: 'Referensi global' }),
      h('h1', { class: 'page-title', text: 'Aturan & master harga' }),
      h('p', { class: 'page-sub', text: 'Pricelist resmi diimpor dari PDF dan disimpan apa adanya. Aturan internal tetap draf kecuali disahkan; tidak ada harga yang diterapkan otomatis ke item.' })
    ),
    h('div', { class: 'page-actions' },
      h('button', {
        type: 'button',
        class: 'btn btn-secondary',
        disabled: state.rulesLoading,
        onClick: () => {
          if (state.rulesDirty && !window.confirm('Muat ulang dan buang perubahan aturan?')) return;
          state.rulesDirty = false;
          ensureRulesLoaded(true);
        }
      }, icon('refresh'), 'Muat ulang')
    )
  );
  els.view.appendChild(head);
  els.view.appendChild(renderPricelistPanel());

  if (state.rulesLoading) {
    els.view.appendChild(h('div', { class: 'sk-line sk-title' }));
    els.view.appendChild(h('div', { class: 'sk-block' }));
    els.view.appendChild(h('div', { class: 'sk-block' }));
    return;
  }

  if (state.rulesError && !state.rulesData) {
    els.view.appendChild(h('div', { class: 'notice notice-danger' },
      icon('alert'),
      h('div', {}, h('strong', { text: 'Aturan tidak dapat dimuat' }), h('p', { text: state.rulesError }))
    ));
    els.view.appendChild(h('button', { type: 'button', class: 'btn btn-secondary', style: { marginTop: '12px' }, onClick: () => ensureRulesLoaded(true) },
      icon('refresh'), 'Coba lagi'
    ));
    return;
  }

  const data = state.rulesData;
  if (!data) return;
  if (!state.ruleDraft) state.ruleDraft = deepCopy(data.rules || []);
  const rules = state.ruleDraft;

  if (data.notice) {
    els.view.appendChild(h('div', { class: 'notice notice-info rules-intro' },
      icon('info'),
      h('div', {},
        h('strong', { text: 'Batas penggunaan' }),
        h('p', { text: data.notice })
      )
    ));
  }

  els.view.appendChild(h('div', { class: 'toolbar' },
    h('span', { class: 'toolbar-note' },
      icon('sliders'),
      rules.length + ' aturan tersimpan'
    ),
    h('span', { class: 'spacer' }),
    h('span', { class: 'badge badge-approved', text: (data.approved_count ?? rules.filter((rule) => rule.status === 'approved').length) + ' disetujui' }),
    h('span', { class: 'badge badge-open', text: (data.draft_count ?? rules.filter((rule) => rule.status !== 'approved').length) + ' draf' })
  ));

  if (!rules.length) {
    els.view.appendChild(h('div', { class: 'panel empty-state', style: { marginTop: '0' } },
      h('div', { class: 'empty-mark' }, icon('sliders')),
      h('h2', { text: 'Belum ada aturan' }),
      h('p', { text: 'Tidak ada aturan tersimpan. Jangan mengarang formula untuk menutupi data yang belum ada.' })
    ));
    return;
  }

  const grid = h('div', { class: 'rules-grid' });
  rules.forEach((rule, index) => grid.appendChild(renderRuleCard(rule, index)));
  els.view.appendChild(grid);

  const saveBtn = h('button', {
    type: 'button',
    class: 'btn btn-primary',
    disabled: !state.rulesDirty,
    onClick: saveRules
  }, icon('save'), 'Simpan aturan');

  els.view.appendChild(h('div', { class: 'rules-foot' },
    h('span', { class: 'small muted', text: state.rulesDirty ? 'Perubahan belum disimpan.' : 'Aturan dimuat dari server.' }),
    h('span', { class: 'spacer' }),
    h('button', {
      type: 'button',
      class: 'btn btn-ghost',
      disabled: !state.rulesDirty,
      onClick: () => {
        state.ruleDraft = deepCopy(data.rules || []);
        state.rulesDirty = false;
        state.rulesSaveError = null;
        updateDirtyFlag();
        renderView();
      }
    }, 'Batalkan'),
    saveBtn
  ));

  if (state.rulesSaveError) {
    els.view.appendChild(h('p', { class: 'form-error', role: 'alert', text: state.rulesSaveError }));
  }

  async function saveRules() {
    state.rulesSaveError = null;
    try {
      const payload = rules.map((rule) => {
        const clean = deepCopy(rule);
        clean.value = parseFlexibleValue(rule._valueText !== undefined ? rule._valueText : rule.value);
        delete clean._valueText;
        return clean;
      });
      saveBtn.disabled = true;
      saveBtn.textContent = 'Menyimpan…';
      const response = await api.patchRules({ rules: payload });
      state.rulesData = response;
      state.ruleDraft = deepCopy(response.rules || []);
      state.rulesDirty = false;
      updateDirtyFlag();
      renderView();
      toast('Aturan disimpan.');
    } catch (error) {
      state.rulesSaveError = error.message;
      state.rulesDirty = true;
      saveBtn.disabled = false;
      saveBtn.replaceChildren(icon('save'), document.createTextNode('Simpan aturan'));
      renderView();
    }
  }
}

/* ------------------------------------------------------------------ */
/* Master harga: pricelist import, catalog review, component picker     */
/* ------------------------------------------------------------------ */

const PRICELIST_CATEGORY_LABELS = {
  panel: 'Panel pintu',
  core_addon: 'Konstruksi inti (tambahan)',
  additional: 'Pekerjaan tambahan',
  wooden_thickness: 'Tebal wooden core',
  finish: 'Finishing & warna',
  waku: 'Kusen (Waku)',
  mikiri: 'Architrave (Mikiri)',
  cover: 'Cover pintu geser'
};

function pricelistCategoryLabel(entry) {
  return (entry && entry.category_label) || PRICELIST_CATEGORY_LABELS[entry && entry.category] || entry && entry.category || 'Lainnya';
}

function pricelistById(id) {
  return state.pricelists.find((item) => item.id === id) || null;
}

function activePricelist() {
  if (state.pricelistDetail) return state.pricelistDetail.pricelist;
  return state.pricelists[0] || null;
}

function ensurePricelistsLoaded(force) {
  if (state.pricelistsLoading) return Promise.resolve();
  if (state.pricelistsLoaded && !force) {
    if (state.pricelists.length && !state.pricelistDetail && !state.pricelistDetailLoading) {
      loadPricelistDetail(state.pricelists[0].id, { silent: true });
    }
    return Promise.resolve();
  }
  state.pricelistsLoading = true;
  state.pricelistsError = null;
  if (state.stage === 'aturan') renderView();
  return api.listPricelists()
    .then((data) => {
      state.pricelists = Array.isArray(data.pricelists) ? data.pricelists : [];
      state.pricelistsLoaded = true;
      if (state.pricelists.length && (!state.pricelistDetail
        || !state.pricelists.some((item) => item.id === state.pricelistDetail.pricelist.id))) {
        loadPricelistDetail(state.pricelists[0].id, { silent: true });
      }
    })
    .catch((error) => {
      state.pricelistsError = error.message;
    })
    .finally(() => {
      state.pricelistsLoading = false;
      if (state.stage === 'aturan') renderView();
    });
}

function loadPricelistDetail(id, options = {}) {
  state.pricelistDetailLoading = true;
  state.pricelistsError = null;
  if (state.stage === 'aturan' && !options.silent) renderView();
  return api.getPricelist(id)
    .then((data) => {
      state.pricelistDetail = data;
      state.pricelistQuery = '';
      state.pricelistFilter = 'all';
    })
    .catch((error) => {
      state.pricelistsError = error.message;
    })
    .finally(() => {
      state.pricelistDetailLoading = false;
      if (state.stage === 'aturan') renderView();
    });
}

function handlePricelistFile(file) {
  if (!file) return;
  if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') {
    toast('Pricelist harus berupa berkas PDF.', 'error');
    return;
  }
  if (file.size > 8 * 1024 * 1024) {
    toast('Berkas melebihi 8 MB; impor dibatalkan.', 'error');
    return;
  }
  const formData = new FormData();
  formData.append('file', file, file.name);
  state.pricelistBusy = 'import';
  state.pricelistNotice = null;
  renderView();
  api.importPricelist(formData)
    .then((data) => {
      const summary = data.pricelist;
      state.pricelists = [summary, ...state.pricelists.filter((item) => item.id !== summary.id)];
      state.pricelistNotice = (data.duplicate ? 'Pricelist ini sudah pernah diimpor; katalog tersimpan dipakai ulang. ' : '')
        + (data.message || 'Pricelist diimpor.');
      return loadPricelistDetail(summary.id);
    })
    .catch((error) => {
      state.pricelistNotice = 'Impor gagal: ' + error.message;
      state.pricelistBusy = null;
      renderView();
    })
    .finally(() => {
      state.pricelistBusy = null;
      if (state.stage === 'aturan') renderView();
    });
}

function renderPricelistPanel() {
  const panel = h('section', { class: 'panel pricelist-panel', 'aria-labelledby': 'pricelistPanelTitle' });
  const current = activePricelist();
  panel.appendChild(h('div', { class: 'panel-head pricelist-head' },
    h('div', {},
      h('div', { class: 'eyebrow', text: 'Master harga' }),
      h('h2', { id: 'pricelistPanelTitle', text: 'Pricelist resmi 2027' })
    ),
    h('span', { class: 'spacer' }),
    current ? statusBadge(current.status === 'reviewed' ? 'approved' : 'draft',
      current.status === 'reviewed' ? 'Sudah ditinjau' : 'Baru diekstrak') : null,
    current ? h('span', { class: 'badge badge-quiet', text: current.page_count + ' hlm · ' + (current.method || 'PDF') }) : null
  ));

  const body = h('div', { class: 'pricelist-body' });
  panel.appendChild(body);

  if (state.pricelistsLoading) {
    body.appendChild(h('div', { class: 'pricelist-loading' }, spinner(), h('span', { class: 'small muted', text: 'Memuat katalog…' })));
    return panel;
  }

  if (state.pricelistsError && !state.pricelists.length) {
    body.appendChild(h('div', { class: 'notice notice-danger' },
      icon('alert'),
      h('div', {}, h('strong', { text: 'Katalog tidak dapat dimuat' }), h('p', { text: state.pricelistsError }))
    ));
    body.appendChild(h('button', {
      type: 'button', class: 'btn btn-sm btn-secondary', style: { marginTop: '10px' },
      onClick: () => ensurePricelistsLoaded(true)
    }, icon('refresh'), 'Coba lagi'));
    return panel;
  }

  if (!state.pricelists.length) {
    body.appendChild(h('div', { class: 'pricelist-empty' },
      h('p', { class: 'pricelist-lead', text: 'Belum ada pricelist resmi tersimpan. Impor PDF General Price List yang diterbitkan Daiken; teks tiap halaman, harga, dan peringatan ekstraksi disimpan sebagai bukti.' }),
      renderPricelistImportControl('Impor PDF pricelist')
    ));
    if (state.pricelistNotice) {
      body.appendChild(h('p', { class: 'pricelist-notice', role: 'status', text: state.pricelistNotice }));
    }
    return panel;
  }

  if (state.pricelists.length > 1) {
    body.appendChild(h('div', { class: 'pricelist-switch' },
      h('label', { for: 'pricelistSelect', text: 'Pricelist tersimpan' }),
      h('select', {
        id: 'pricelistSelect',
        onChange: (event) => {
          state.pricelistDetail = null;
          loadPricelistDetail(event.target.value);
        }
      }, state.pricelists.map((item) => h('option', {
        value: item.id,
        selected: current && item.id === current.id
      }, item.source_file + ' · ' + fmtDate(item.created_at))))
    ));
  }

  const meta = current;
  body.appendChild(h('div', { class: 'pricelist-meta' },
    h('div', { class: 'pricelist-meta-main' },
      h('div', { class: 'pricelist-file' }, icon('file'), h('strong', { text: meta.source_file || meta.title || 'Pricelist' })),
      h('p', { class: 'small muted', text: [
        meta.issuer,
        meta.ref,
        meta.issue_date ? 'terbit ' + fmtDay(meta.issue_date) : null,
        meta.valid_from && meta.valid_to ? 'berlaku menurut tanggal PO ' + fmtDay(meta.valid_from) + ' – ' + fmtDay(meta.valid_to) : null
      ].filter(Boolean).join(' · ') }),
      meta.counts && meta.counts.entries
        ? h('p', { class: 'small', text: meta.counts.entries + ' entri · ' + meta.counts.priced_entries + ' berharga · '
            + meta.counts.priced_alternatives + ' harga alternatif · ' + meta.counts.unresolved_entries + ' belum pasti · '
            + meta.counts.needs_review + ' perlu review' })
        : null
    ),
    h('div', { class: 'pricelist-actions' },
      h('a', { class: 'btn btn-sm btn-secondary', href: meta.source_url, target: '_blank', rel: 'noopener' },
        icon('download'), 'PDF asli'),
      current && current.status !== 'reviewed'
        ? h('button', {
            type: 'button', class: 'btn btn-sm btn-ghost',
            disabled: state.pricelistBusy === 'review',
            onClick: () => markPricelistReviewed(current.id)
          }, icon('check-circle'), 'Tandai ditinjau')
        : null,
      globalPricelistIssueOpen()
        ? h('button', {
            type: 'button', class: 'btn btn-sm btn-ghost',
            disabled: state.pricelistBusy === 'ack',
            onClick: () => acknowledgePricelist(current.id)
          }, icon('check-circle'), 'Pricelist diterima')
        : null
    )
  ));

  if (state.pricelistNotice) {
    body.appendChild(h('p', { class: 'pricelist-notice', role: 'status', text: state.pricelistNotice }));
  }

  if (current && current.policy && current.policy.requires_explicit_selection) {
    body.appendChild(h('p', { class: 'pricelist-policy' },
      icon('info'),
      h('span', { text: 'Harga katalog tidak diterapkan otomatis dan tidak menimpa harga historis. Komponen dipilih per item lalu disetujui manual.' })
    ));
  }

  const counts = (current && current.counts && current.counts.by_category) || {};
  const chips = h('div', { class: 'pricelist-counts' });
  Object.keys(PRICELIST_CATEGORY_LABELS).forEach((category) => {
    const total = counts[category];
    if (!total) return;
    chips.appendChild(h('button', {
      type: 'button',
      class: 'count-chip',
      'aria-pressed': state.pricelistFilter === category ? 'true' : 'false',
      onClick: () => {
        state.pricelistFilter = state.pricelistFilter === category ? 'all' : category;
        renderView();
      }
    }, h('span', { text: PRICELIST_CATEGORY_LABELS[category] }), h('strong', { text: String(total) })));
  });
  if (chips.childNodes.length) body.appendChild(chips);

  const notes = (current && current.notes) || [];
  const warnings = (current && current.warnings) || [];
  if (notes.length || warnings.length) {
    const details = h('details', { class: 'pricelist-notes', open: notes.some((note) => note.severity === 'warning') || warnings.length > 0 },
      h('summary', {}, 'Catatan & peringatan ekstraksi (', String(notes.length + warnings.length), ')'),
      h('ul', {},
        notes.map((note) => h('li', { class: 'note-' + (note.severity || 'info') },
          h('strong', { text: (note.severity === 'warning' ? 'Perlu perhatian: ' : 'Catatan: ') }),
          note.message)),
        warnings.map((warning) => h('li', { class: 'note-warning' }, h('strong', { text: 'Ekstraksi: ' }), warning))
      )
    );
    body.appendChild(details);
  }

  const evidence = (state.pricelistDetail && state.pricelistDetail.pricelist.pages) || [];
  if (evidence.length) {
    body.appendChild(h('details', { class: 'pricelist-evidence' },
      h('summary', {}, 'Bukti teks halaman (' + evidence.length + ' halaman)'),
      evidence.map((page, index) => {
        const text = typeof page === 'string' ? page : (page && page.text) || '';
        const number = (page && page.page) || index + 1;
        return h('div', { class: 'pricelist-page' },
          h('div', { class: 'pricelist-page-head', text: 'Halaman ' + number }),
          h('pre', { class: 'pricelist-raw', text })
        );
      })
    ));
  }

  if (state.pricelistDetailLoading) {
    body.appendChild(h('div', { class: 'pricelist-loading' }, spinner(), h('span', { class: 'small muted', text: 'Memuat entri katalog…' })));
  } else if (state.pricelistDetail) {
    body.appendChild(renderCatalogReview(state.pricelistDetail));
  }

  body.appendChild(renderPricelistImportControl('Impor PDF lain', true));
  return panel;
}

function renderPricelistImportControl(label, compact) {
  const input = h('input', {
    type: 'file',
    accept: 'application/pdf,.pdf',
    class: 'visually-hidden',
    id: 'pricelistFileInput',
    onChange: (event) => {
      const file = event.target.files && event.target.files[0];
      event.target.value = '';
      handlePricelistFile(file);
    }
  });
  const busy = state.pricelistBusy === 'import';
  return h('div', { class: 'pricelist-import' + (compact ? ' is-compact' : '') },
    input,
    h('button', {
      type: 'button',
      class: compact ? 'btn btn-sm btn-ghost' : 'btn btn-primary',
      disabled: busy,
      onClick: () => input.click()
    }, busy ? spinner() : icon('upload'), busy ? 'Mengekstrak PDF…' : label),
    h('span', { class: 'small muted', text: 'PDF disimpan apa adanya. Harga historis tidak ditimpa.' })
  );
}

function globalPricelistIssueOpen() {
  const issue = (state.globalIssues || []).find((item) => item.id === 'ISS-GLOBAL-PRICELIST');
  return !issue || issue.status !== 'resolved';
}

function markPricelistReviewed(id) {
  state.pricelistBusy = 'review';
  api.patchPricelist(id, { status: 'reviewed', reviewed_by: 'estimator' })
    .then((data) => {
      state.pricelists = state.pricelists.map((item) => item.id === id ? data.pricelist : item);
      if (state.pricelistDetail && state.pricelistDetail.pricelist.id === id) {
        state.pricelistDetail = { ...state.pricelistDetail, pricelist: { ...state.pricelistDetail.pricelist, ...data.pricelist } };
      }
      state.pricelistNotice = 'Katalog ditandai sudah ditinjau. Ini tidak menyetujui komponen harga mana pun.';
      toast('Katalog ditandai sudah ditinjau.');
    })
    .catch((error) => { state.pricelistNotice = 'Gagal menandai: ' + error.message; })
    .finally(() => {
      state.pricelistBusy = null;
      if (state.stage === 'aturan') renderView();
    });
}

function acknowledgePricelist(id) {
  if (!window.confirm('Tandai pricelist resmi sudah diterima? Hanya isu "pricelist belum diterima" yang ditutup; ambiguitas harga tetap terbuka dan tidak ada harga yang diterapkan otomatis.')) return;
  state.pricelistBusy = 'ack';
  api.acknowledgePricelist(id)
    .then((data) => {
      state.globalIssues = (state.globalIssues || []).map((item) => item.id === data.issue.id ? data.issue : item);
      state.pricelistNotice = 'Pricelist ditandai diterima. Isu global lain dan ambiguitas entri tidak diubah.';
      toast('Pricelist ditandai diterima.');
    })
    .catch((error) => { state.pricelistNotice = 'Gagal menandai diterima: ' + error.message; })
    .finally(() => {
      state.pricelistBusy = null;
      if (state.stage === 'aturan') renderView();
    });
}

function renderCatalogReview(detail) {
  const entries = detail.entries || [];
  const wrap = h('div', { class: 'catalog-review' },
    h('div', { class: 'section-head' },
      h('h3', { class: 'section-title', text: 'Katalog hasil ekstraksi' }),
      h('span', { class: 'section-hint', text: 'ID internal, bukan SKU resmi' }),
      h('span', { class: 'spacer' })
    ),
    h('div', { class: 'catalog-toolbar' },
      h('label', { class: 'catalog-search' },
        icon('search'),
        h('input', {
          type: 'search',
          placeholder: 'Cari label, ID, atau ukuran…',
          'aria-label': 'Cari entri katalog',
          value: state.pricelistQuery,
          onInput: (event) => {
            state.pricelistQuery = event.target.value;
            applyCatalogFilter();
          }
        })
      ),
      h('select', {
        'aria-label': 'Filter kategori katalog',
        onChange: (event) => {
          state.pricelistFilter = event.target.value;
          applyCatalogFilter();
        }
      }, h('option', { value: 'all', selected: state.pricelistFilter === 'all' }, 'Semua kategori'),
        Object.keys(PRICELIST_CATEGORY_LABELS).map((category) => h('option', {
          value: category,
          selected: state.pricelistFilter === category
        }, PRICELIST_CATEGORY_LABELS[category]))),
      h('span', { class: 'small muted catalog-count', text: entries.length + ' entri' })
    )
  );

  const tableWrap = h('div', { class: 'catalog-table-wrap' });
  const table = h('table', { class: 'catalog-table' },
    h('thead', {},
      h('tr', {},
        h('th', { scope: 'col', text: 'Entri' }),
        h('th', { scope: 'col', text: 'Harga' }),
        h('th', { scope: 'col', text: 'Satuan' }),
        h('th', { scope: 'col', text: 'Sumber' }),
        h('th', { scope: 'col', text: 'Status' })
      )
    )
  );
  const tbody = h('tbody', {});
  entries.forEach((entry) => {
    const search = [entry.label, entry.id, entry.description, entry.section,
      Object.values(entry.attributes || {}).flat().join(' ')].join(' ').toLowerCase();
    const rates = (entry.rates || []).filter((rate) => rate !== null && rate !== undefined);
    const rateCell = entry.rate !== null && entry.rate !== undefined
      ? h('strong', { class: 'catalog-rate', text: fmtMoney(entry.rate) })
      : h('div', { class: 'catalog-rate-list' },
          h('span', { class: 'small muted', text: 'Dua harga, belum dipetakan:' }),
          rates.map((rate) => h('span', { class: 'badge badge-open', text: fmtMoney(rate) })));
    const row = h('tr', {
      class: entry.needs_review ? 'is-review' : '',
      dataset: { search, category: entry.category || '' }
    },
      h('td', {},
        h('div', { class: 'catalog-label', text: entry.label }),
        h('div', { class: 'mono small muted', text: entry.id }),
        entry.review_note ? h('div', { class: 'catalog-review-note', text: entry.review_note }) : null
      ),
      h('td', { class: 'num-col' }, rateCell),
      h('td', { class: 'small', text: entry.unit || '—' }),
      h('td', { class: 'small muted', text: [entry.section ? '§' + entry.section : null, entry.page ? 'hlm. ' + entry.page : null].filter(Boolean).join(' · ') || '—' }),
      h('td', {}, statusBadge(entry.needs_review ? 'warning' : entry.status, entry.needs_review ? 'Review' : (entry.status === 'unresolved' ? 'Belum pasti' : 'Terbaca')))
    );
    tbody.appendChild(row);
  });
  table.appendChild(tbody);
  tableWrap.appendChild(table);
  wrap.appendChild(tableWrap);
  wrap.appendChild(h('p', { class: 'small muted catalog-foot', text: 'Klik chip kategori untuk memfilter. Entri berlabel review tetap tersimpan; tidak ada harga yang diubah atau ditambahkan ke item dari halaman ini.' }));

  function applyCatalogFilter() {
    const query = state.pricelistQuery.trim().toLowerCase();
    const category = state.pricelistFilter;
    let visible = 0;
    tbody.querySelectorAll('tr').forEach((row) => {
      const matchesQuery = !query || (row.dataset.search || '').includes(query);
      const matchesCategory = category === 'all' || row.dataset.category === category;
      const show = matchesQuery && matchesCategory;
      row.hidden = !show;
      if (show) visible += 1;
    });
    const count = wrap.querySelector('.catalog-count');
    if (count) count.textContent = visible + ' dari ' + entries.length + ' entri';
  }
  applyCatalogFilter();
  return wrap;
}

async function openCatalogPicker(item) {
  if (!state.pricelists.length) {
    try {
      await ensurePricelistsLoaded(true);
    } catch (_) { /* handled below */ }
  }
  if (!state.pricelists.length) {
    toast('Belum ada pricelist. Impor PDF di Aturan → Master harga lebih dulu.', 'error');
    return;
  }
  const pricelist = activePricelist();
  if (!state.pricelistDetail || state.pricelistDetail.pricelist.id !== pricelist.id) {
    await loadPricelistDetail(pricelist.id, { silent: true });
  }
  if (!state.pricelistDetail) {
    toast('Katalog belum dapat dimuat. Coba lagi dari Aturan.', 'error');
    return;
  }
  const entries = state.pricelistDetail.entries || [];
  const eligibility = await loadPickerEligibility(item, entries);
  const content = h('div', { class: 'catalog-picker' });
  const search = h('input', {
    type: 'search',
    placeholder: 'Cari label, ID, atau ukuran…',
    'aria-label': 'Cari entri katalog',
    value: state.catalogQuery,
    onInput: (event) => {
      state.catalogQuery = event.target.value;
      applyPickerFilter();
    }
  });
  const category = h('select', {
    'aria-label': 'Filter kategori katalog',
    onChange: () => applyPickerFilter()
  }, h('option', { value: 'all' }, 'Semua kategori'),
    Object.keys(PRICELIST_CATEGORY_LABELS).map((key) => h('option', { value: key }, PRICELIST_CATEGORY_LABELS[key])));
  const list = h('div', { class: 'catalog-picker-list' });
  const count = h('span', { class: 'small muted', text: entries.length + ' entri' });
  const onlyEligible = h('input', {
    type: 'checkbox', checked: true,
    onChange: () => applyPickerFilter()
  });

  entries.forEach((entry) => {
    const searchText = [entry.label, entry.id, entry.description, entry.section,
      Object.values(entry.attributes || {}).flat().join(' ')].join(' ').toLowerCase();
    const decision = eligibility.map ? eligibility.map[entry.id] : null;
    const blocked = decision ? decision.eligible === false : false;
    const row = h('div', {
      class: 'catalog-pick-row' + (entry.needs_review ? ' is-review' : '') + (blocked ? ' is-ineligible' : ''),
      dataset: { search: searchText, category: entry.category || '', eligible: blocked ? '0' : '1' }
    },
      h('div', { class: 'catalog-pick-main' },
        h('div', { class: 'catalog-label', text: entry.label }),
        h('div', { class: 'mono small muted', text: entry.id }),
        h('div', { class: 'small muted', text: [pricelistCategoryLabel(entry),
          entry.unit ? 'satuan ' + entry.unit : null,
          entry.section ? '§' + entry.section : null,
          entry.page ? 'hlm. ' + entry.page : null].filter(Boolean).join(' · ') }),
        entry.review_note ? h('div', { class: 'catalog-review-note', text: entry.review_note }) : null,
        decision && decision.eligible === false
          ? h('div', { class: 'catalog-eligibility-note', text: 'Tidak cocok: ' + (decision.reason || decision.state || 'dimensi tidak memenuhi') })
          : (decision && decision.eligible === true && decision.state && decision.state !== 'eligible'
            ? h('div', { class: 'catalog-eligibility-note ok', text: 'Cocok — ' + decision.state })
            : null)
      ),
      h('div', { class: 'catalog-pick-actions' },
        (entry.rates && entry.rates.length > 1 && entry.rate === null
          ? entry.rates
          : [entry.rate]).filter((rate) => rate !== null && rate !== undefined).map((rate) => h('button', {
            type: 'button',
            class: 'btn btn-sm btn-secondary',
            disabled: state.catalogPickerLoading || blocked,
            title: blocked ? (decision.reason || 'Dimensi item tidak memenuhi entri ini') : null,
            onClick: () => addCatalogComponent(item, pricelist, entry, rate, decision)
          }, icon('plus'), fmtMoney(rate), entry.rates && entry.rates.length > 1 ? '' : '/ ' + (entry.unit || 'unit'))
        )
      )
    );
    list.appendChild(row);
  });

  function applyPickerFilter() {
    const query = (search.value || '').trim().toLowerCase();
    const selectedCategory = category.value;
    let visible = 0;
    list.querySelectorAll('.catalog-pick-row').forEach((row) => {
      const show = (!query || row.dataset.search.includes(query))
        && (selectedCategory === 'all' || row.dataset.category === selectedCategory)
        && (!onlyEligible.checked || row.dataset.eligible === '1');
      row.hidden = !show;
      if (show) visible += 1;
    });
    const eligible = list.querySelectorAll('.catalog-pick-row[data-eligible="1"]:not([hidden])').length;
    count.textContent = visible + ' dari ' + entries.length + ' entri · '
      + eligible + ' cocok untuk item ini';
  }

  content.appendChild(h('div', { class: 'catalog-toolbar' },
    h('label', { class: 'catalog-search' }, icon('search'), search),
    category,
    h('label', { class: 'small muted' }, onlyEligible, ' Hanya yang cocok'),
    count
  ));
  content.appendChild(list);
  content.appendChild(h('p', { class: 'small muted catalog-foot', text: eligibility.error
    ? 'Filter dimensi tidak dapat dimuat: ' + eligibility.error + '. Pilihan tidak ditampilkan sebagai cocok; perbaiki koneksi lalu buka ulang.'
    : 'Kelayakan dihitung di server dari lebar, tinggi, tebal, jumlah daun, dan ukuran katalog. Entri yang tidak cocok disembunyikan; matikan “Hanya yang cocok” untuk melihat alasan penolakannya. Entri tanpa dimensi tidak dianggap cocok. Komponen masuk sebagai draf belum disetujui.' }));

  openFormDialog({
    title: 'Pilih komponen dari katalog 2027',
    subtitle: (state.pricelistDetail.pricelist.source_file || 'Pricelist') + ' · ' +
      (state.pricelistDetail.pricelist.valid_from || '?') + ' – ' + (state.pricelistDetail.pricelist.valid_to || '?') +
      ' (menurut tanggal PO)',
    content,
    footNote: 'Tidak ada approval otomatis.',
    actions: [{ label: 'Tutup', onClick: closeFormDialog }]
  });
  applyPickerFilter();
}

function catalogRoleForEntry(entry) {
  const roleByCategory = {
    panel: 'panel', core_addon: 'core', waku: 'frame', mikiri: 'mikiri',
    cover: 'cover', finish: 'finish'
  };
  if (roleByCategory[entry.category]) return roleByCategory[entry.category];
  if (entry.category !== 'additional') return null;
  const text = String((entry.label || '') + ' ' + (entry.description || '')).toUpperCase();
  if (text.includes('GLASS') || text.includes('KACA')) return 'glass';
  if (text.includes('LOUVER')) return 'louver';
  if (text.includes('EDGING') || text.includes('EDGE BAND')) return 'edging';
  return 'grooving';
}

async function loadPickerEligibility(item, entries) {
  const roles = Array.from(new Set(entries.map((entry) => catalogRoleForEntry(entry))
    .filter(Boolean)));
  if (!roles.length) return { map: {} };
  try {
    const results = await Promise.all(roles.map((role) => api.catalogEligibility(
      state.project.id, item.id, role
    )));
    const map = {};
    results.forEach((result) => {
      (result.entries || []).forEach((row) => { map[row.id] = row.eligibility || {}; });
    });
    return { map };
  } catch (error) {
    return { map: {}, error: error.message };
  }
}

async function addCatalogComponent(item, pricelist, entry, rate, decision) {
  state.catalogPickerLoading = true;
  try {
    if (decision && decision.eligible === false) {
      throw new Error(decision.reason || 'Entri katalog tidak memenuhi dimensi item.');
    }
    await api.validateCatalogComponent(state.project.id, item.id, {
      entry_id: entry.id,
      pricelist_id: pricelist.id,
      role: catalogRoleForEntry(entry)
    });
    const data = await api.pricelistComponent(pricelist.id, {
      entry_id: entry.id,
      rate: rate === entry.rate ? undefined : rate
    });
    if (!state.componentDraft || state.componentDraftItemId !== item.id) {
      state.componentDraft = makeComponentDraft(item);
      state.componentDraftItemId = item.id;
    }
    state.componentDraft.push({
      ...data.component,
      approved: false,
      _edited: true,
      catalog_id: entry.id,
      pricelist_id: pricelist.id
    });
    state.componentDirty = true;
    updateDirtyFlag();
    closeFormDialog();
    renderView();
    toast('Komponen katalog ditambahkan sebagai draf. Setujui manual setelah diperiksa.');
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    state.catalogPickerLoading = false;
  }
}

function renderRuleCard(rule, index) {
  const statuses = ['draft', 'approved'];
  if (rule.status && !statuses.includes(rule.status)) statuses.push(rule.status);
  const label = rule.label || rule.name || titleCase(rule.key || rule.id || 'Aturan');
  const key = rule.key || rule.id || '';

  const valueInput = h('input', {
    type: 'text',
    value: toInputValue(rule._valueText !== undefined ? rule._valueText : rule.value),
    'aria-label': 'Nilai aturan ' + label,
    onInput: (event) => {
      rule._valueText = event.target.value;
      markRulesDirty();
    }
  });
  const unitInput = h('input', {
    type: 'text',
    value: rule.unit || '',
    'aria-label': 'Satuan aturan ' + label,
    onInput: (event) => { rule.unit = event.target.value || null; markRulesDirty(); }
  });
  const noteInput = h('textarea', {
    'aria-label': 'Catatan aturan ' + label,
    placeholder: 'Catatan atau sumber aturan',
    onInput: (event) => { rule.note = event.target.value || null; markRulesDirty(); }
  }, rule.note || '');

  const statusSelect = h('select', {
    'aria-label': 'Status aturan ' + label,
    onChange: (event) => { rule.status = event.target.value; markRulesDirty(); renderView(); }
  }, statuses.map((value) => h('option', { value, selected: (rule.status || 'draft') === value }, humanStatus(value))));

  const extras = [];
  if (rule.applies_to) extras.push(['Berlaku untuk', String(rule.applies_to)]);
  if (rule.source) extras.push(['Sumber', typeof rule.source === 'string' ? rule.source : 'Tercatat di data']);
  if (rule.type) extras.push(['Jenis', String(rule.type)]);

  return h('article', { class: 'panel rule-card' },
    h('div', { class: 'rule-card-head' },
      h('div', {},
        h('h3', { text: label }),
        key ? h('div', { class: 'mono small muted', text: key }) : null
      ),
      statusBadge(rule.status || 'draft')
    ),
    h('div', { class: 'rule-fields' },
      h('div', { class: 'field' }, h('label', { text: 'Nilai' }), valueInput),
      h('div', { class: 'field' }, h('label', { text: 'Satuan' }), unitInput),
      h('div', { class: 'field' }, h('label', { text: 'Status' }), statusSelect),
      h('div', { class: 'field', style: { gridColumn: '1 / -1' } }, h('label', { text: 'Catatan' }), noteInput)
    ),
    extras.length
      ? h('div', { class: 'rule-extra' }, extras.map(([name, value]) => h('span', {}, h('strong', { text: name + ': ' }), value)))
      : null
  );
}

function markRulesDirty() {
  state.rulesDirty = true;
  updateDirtyFlag();
  const foot = els.view.querySelector('.rules-foot .small');
  if (foot) foot.textContent = 'Perubahan belum disimpan.';
  const save = els.view.querySelector('.rules-foot .btn-primary');
  if (save) save.disabled = false;
}

/* ------------------------------------------------------------------ */
/* Dialogs: create, rename, issues, finalize                           */
/* ------------------------------------------------------------------ */

function openFormDialog(config) {
  const dialog = els.formDialog;
  const card = els.formDialogCard;
  clear(card);

  const head = h('div', { class: 'modal-head' },
    h('div', {},
      h('h2', { id: 'formDialogTitle', text: config.title || '' }),
      config.subtitle ? h('p', { text: config.subtitle }) : null
    ),
    h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Tutup dialog', onClick: closeFormDialog }, icon('x'))
  );
  const body = h('div', { class: 'modal-body' });
  if (config.content) body.appendChild(config.content);
  const foot = h('div', { class: 'modal-foot' });
  if (config.footNote) foot.appendChild(h('span', { class: 'small muted', text: config.footNote }));
  foot.appendChild(h('span', { class: 'spacer' }));
  for (const action of config.actions || []) {
    foot.appendChild(h('button', {
      type: 'button',
      class: 'btn ' + (action.className || (action.primary ? 'btn-primary' : 'btn-ghost')),
      disabled: action.disabled === true,
      onClick: action.onClick
    }, action.icon ? icon(action.icon) : null, action.label));
  }

  card.appendChild(head);
  card.appendChild(body);
  card.appendChild(foot);
  dialog.showModal();
  const focusTarget = card.querySelector('input, textarea, select, button.btn-primary');
  if (focusTarget) focusTarget.focus({ preventScroll: true });
  return { dialog, card, body, footer: foot };
}

function closeFormDialog() {
  if (els.formDialog.open) els.formDialog.close();
}

function openAdminDialog(tab) {
  const active = tab || 'users';
  const shell = openFormDialog({
    title: 'Master Admin',
    subtitle: 'Akun, referensi master, dan jejak audit. Perubahan berlaku pada permintaan berikutnya; penawaran lama tidak dihitung ulang.',
    content: h('div', { class: 'admin-shell' }),
    footNote: 'Kata sandi tidak pernah ditampilkan atau dicatat di audit.'
  });
  shell.card.classList.add('modal-card-wide');
  const body = shell.body.querySelector('.admin-shell');
  const tabs = h('div', { class: 'admin-tabs', role: 'tablist' });
  const pane = h('div', { class: 'admin-pane', role: 'tabpanel' });
  [['users', 'Pengguna'], ['rules', 'Aturan wajib'], ['references', 'Referensi master'], ['audit', 'Audit']].forEach(([key, label]) => {
    tabs.appendChild(h('button', {
      type: 'button', class: 'admin-tab' + (key === active ? ' is-active' : ''),
      role: 'tab', 'aria-selected': key === active ? 'true' : 'false',
      onClick: () => { closeFormDialog(); openAdminDialog(key); }
    }, label));
  });
  body.appendChild(tabs);
  body.appendChild(pane);
  pane.appendChild(h('p', { class: 'small muted', text: 'Memuat…' }));

  const fail = (error) => {
    clear(pane);
    pane.appendChild(h('div', { class: 'admin-error', text: error.message }));
  };

  if (active === 'users') loadUsers(pane, fail);
  else if (active === 'rules') {
    if (window.VeraMaster && window.VeraMaster.loadRules) window.VeraMaster.loadRules(pane, fail);
    else fail(new Error('Modul Master Admin belum dimuat.'));
  }
  else if (active === 'references') loadReferences(pane, fail);
  else loadAudit(pane, fail);
}

async function loadUsers(pane, fail) {
  let data;
  try { data = await api.listUsers(); } catch (error) { fail(error); return; }
  clear(pane);
  const table = h('table', { class: 'admin-table' },
    h('thead', {}, h('tr', {},
      h('th', { text: 'Username' }), h('th', { text: 'Nama' }),
      h('th', { text: 'Role' }), h('th', { text: 'Status' }), h('th', { text: '' })
    )),
    h('tbody', {}, ...data.users.map((user) => userRow(user, data.roles, pane, fail)))
  );
  pane.appendChild(table);

  const username = h('input', { type: 'text', placeholder: 'username', autocomplete: 'off', required: true });
  const display = h('input', { type: 'text', placeholder: 'Nama tampilan', autocomplete: 'off' });
  const password = h('input', { type: 'password', placeholder: 'Kata sandi awal (min. 10)', autocomplete: 'new-password', required: true });
  const role = h('select', {}, ...data.roles.map((entry) => h('option', { value: entry.value, text: entry.label })));
  const message = h('p', { class: 'admin-message', role: 'alert', hidden: true });
  const add = h('button', { type: 'button', class: 'btn btn-primary', text: 'Tambah akun' });
  add.addEventListener('click', async () => {
    message.hidden = true;
    add.disabled = true;
    try {
      await api.createUser({
        username: username.value.trim(), display_name: display.value.trim(),
        password: password.value, role: role.value
      });
      password.value = '';
      await loadUsers(pane, fail);
    } catch (error) {
      message.textContent = error.message;
      message.hidden = false;
      add.disabled = false;
    }
  });
  pane.appendChild(h('div', { class: 'admin-add' },
    h('h3', { text: 'Tambah akun' }),
    h('p', { class: 'small muted', text: 'Admin dapat membuat dan mengubah QT di semua proyek. Hanya Master Admin yang dapat mengubah referensi, katalog, dan akun.' }),
    h('div', { class: 'admin-form-grid' }, username, display, password, role),
    message,
    h('div', { class: 'admin-actions' }, add)
  ));
}

function userRow(user, roles, pane, fail) {
  const role = h('select', { class: 'admin-inline-select' },
    ...roles.map((entry) => h('option', {
      value: entry.value, text: entry.label, selected: entry.value === user.role
    }))
  );
  const status = h('select', { class: 'admin-inline-select' },
    h('option', { value: 'active', text: 'Aktif', selected: user.status === 'active' }),
    h('option', { value: 'disabled', text: 'Nonaktif', selected: user.status !== 'active' })
  );
  const save = h('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: 'Simpan' });
  save.addEventListener('click', async () => {
    save.disabled = true;
    try {
      await api.updateUser(user.id, { role: role.value, status: status.value });
      await loadUsers(pane, fail);
    } catch (error) {
      save.disabled = false;
      window.alert(error.message);
    }
  });
  const reset = h('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: 'Atur ulang sandi' });
  reset.addEventListener('click', async () => {
    const secret = window.prompt('Kata sandi baru untuk ' + user.username + ' (minimal 10 karakter):');
    if (secret === null) return;
    try {
      await api.resetUserPassword(user.id, { password: secret });
      window.alert('Kata sandi diperbarui. Semua sesi pengguna ini dicabut.');
    } catch (error) {
      window.alert(error.message);
    }
  });
  return h('tr', {},
    h('td', {}, h('strong', { text: user.username }),
      user.id === (state.user && state.user.id) ? h('span', { class: 'admin-badge', text: 'Anda' }) : null),
    h('td', { text: user.display_name || '—' }),
    h('td', {}, role),
    h('td', {}, status),
    h('td', { class: 'admin-row-actions' }, save, reset)
  );
}

async function loadReferences(pane, fail) {
  let data;
  try { data = await api.listMasterReferences(); } catch (error) { fail(error); return; }
  clear(pane);
  const groups = {};
  data.references.forEach((entry) => { (groups[entry.kind] ||= []).push(entry); });
  const masterOnly = !(state.user && state.user.role === 'master');
  Object.keys(groups).sort().forEach((kind) => {
    const rows = groups[kind].map((entry) => {
      const label = h('input', { type: 'text', value: entry.label, class: 'admin-inline-input', disabled: masterOnly ? true : false });
      const status = h('select', { class: 'admin-inline-select', disabled: masterOnly ? true : false },
        h('option', { value: 'active', text: 'Aktif', selected: entry.status === 'active' }),
        h('option', { value: 'inactive', text: 'Nonaktif', selected: entry.status !== 'active' })
      );
      const save = h('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: 'Simpan', disabled: masterOnly ? true : false });
      save.addEventListener('click', async () => {
        save.disabled = true;
        try {
          await api.updateMasterReference(entry.id, { label: label.value.trim(), status: status.value });
          await loadReferences(pane, fail);
        } catch (error) {
          save.disabled = false;
          window.alert(error.message);
        }
      });
      return h('tr', {},
        h('td', {}, h('code', { text: entry.code })),
        h('td', {}, label),
        h('td', {}, status),
        h('td', { class: 'small muted', text: 'v' + entry.version }),
        h('td', {}, save)
      );
    });
    pane.appendChild(h('section', { class: 'admin-ref-group' },
      h('h3', { text: kind }),
      h('table', { class: 'admin-table' },
        h('thead', {}, h('tr', {},
          h('th', { text: 'Kode' }), h('th', { text: 'Label' }),
          h('th', { text: 'Status' }), h('th', { text: 'Versi' }), h('th', { text: '' })
        )),
        h('tbody', {}, ...rows)
      )
    ));
  });

  if (window.VeraMaster && window.VeraMaster.renderReferenceAddForm) {
    const rendered = window.VeraMaster.renderReferenceAddForm(pane, fail, () => loadReferences(pane, fail));
    pane.appendChild(rendered.form);
    rendered.kind.addEventListener('change', rendered.applyHint);
    window.VeraMaster.fillReferenceKinds(rendered.kind, pane.querySelector('[data-master-kind-hint]'))
      .then(rendered.applyHint);
  } else {
    const kind = h('input', { type: 'text', placeholder: 'mis. waku, cover, rules', required: true });
    const code = h('input', { type: 'text', placeholder: 'Kode unik', required: true });
    const label = h('input', { type: 'text', placeholder: 'Label' });
    const message = h('p', { class: 'admin-message', role: 'alert', hidden: true });
    const add = h('button', { type: 'button', class: 'btn btn-primary', text: 'Tambah referensi' });
    if (masterOnly) add.disabled = true;
    add.addEventListener('click', async () => {
      message.hidden = true;
      add.disabled = true;
      try {
        await api.createMasterReference({ kind: kind.value.trim(), code: code.value.trim(), label: label.value.trim() });
        await loadReferences(pane, fail);
      } catch (error) {
        message.textContent = error.message;
        message.hidden = false;
        add.disabled = false;
      }
    });
    pane.appendChild(h('div', { class: 'admin-add' },
      h('h3', { text: 'Tambah referensi' }),
      h('p', { class: 'small muted', text: 'Referensi baru langsung tersedia di editor. Menonaktifkan kode tidak menghapusnya dari penawaran lama; nilai tersimpan tetap utuh.' }),
      h('div', { class: 'admin-form-grid' }, kind, code, label),
      message,
      h('div', { class: 'admin-actions' }, add)
    ));
  }
}

async function loadAudit(pane, fail) {
  let data;
  try { data = await api.listAudit(100); } catch (error) { fail(error); return; }
  clear(pane);
  pane.appendChild(h('table', { class: 'admin-table' },
    h('thead', {}, h('tr', {},
      h('th', { text: 'Waktu' }), h('th', { text: 'Aktor' }),
      h('th', { text: 'Aksi' }), h('th', { text: 'Target' })
    )),
    h('tbody', {}, ...data.audit.map((entry) => h('tr', {},
      h('td', { class: 'small', text: entry.at || '—' }),
      h('td', { text: entry.actor_username || '—' }),
      h('td', {}, h('code', { text: entry.action })),
      h('td', { class: 'small muted', text: (entry.target_type || '') + (entry.target_id ? ' · ' + entry.target_id : '') })
    )))
  ));
}

function openCreateProject() {
  const form = h('form', { id: 'createProjectForm', novalidate: true });
  const error = h('p', { class: 'modal-error', role: 'alert' });
  form.appendChild(h('div', { class: 'form-grid' },
    h('div', { class: 'field' },
      h('label', { for: 'newProjectName' }, 'Nama proyek'),
      h('input', { id: 'newProjectName', name: 'name', type: 'text', placeholder: 'Contoh: Hotel Baru', autocomplete: 'off' })
    ),
    h('div', { class: 'field' },
      h('label', { for: 'newProjectCustomer' }, 'Customer'),
      h('input', { id: 'newProjectCustomer', name: 'customer', type: 'text', placeholder: 'Nama perusahaan', autocomplete: 'organization' })
    ),
    h('div', { class: 'field' },
      h('label', { for: 'newProjectAf' }, 'Jumlah Produk', h('span', { class: 'optional', text: 'opsional' })),
      h('input', { id: 'newProjectAf', name: 'af_quantity', type: 'text', inputmode: 'numeric', placeholder: 'Kosongkan bila belum diketahui' }),
      h('span', { class: 'field-hint', text: 'Kosong berarti belum diketahui, bukan 1.' })
    ),
    h('div', { class: 'field' },
      h('label', { for: 'newProjectAfUnit' }, 'Satuan AF', h('span', { class: 'optional', text: 'opsional' })),
      h('input', { id: 'newProjectAfUnit', name: 'af_quantity_unit', type: 'text', maxlength: 20, placeholder: 'unit / set / pcs' }),
      h('span', { class: 'field-hint', text: 'Satuan asli dari AF, bukan asumsi aplikasi.' })
    )
  ));
  form.appendChild(error);

  let submitting = false;
  const submit = async () => {
    if (submitting) return;
    error.classList.remove('is-visible');
    try {
      const name = form.querySelector('[name="name"]').value.trim();
      if (!name) throw new Error('Nama proyek wajib diisi.');
      const afRaw = form.querySelector('[name="af_quantity"]').value;
      let af = null;
      if (String(afRaw).trim()) {
        af = readOptionalNumber(form, 'af_quantity', 'Jumlah Produk', { min: 0, integer: true });
      }
      submitting = true;
      const data = await api.createProject({
        name,
        customer: form.querySelector('[name="customer"]').value.trim(),
        af_quantity: af,
        af_quantity_unit: String(form.querySelector('[name="af_quantity_unit"]').value || '').trim() || null
      });
      const project = data.project || data;
      closeFormDialog();
      await loadProjects();
      refreshProjectListSilently();
      toast('Proyek "' + name + '" dibuat.');
      navigateToProject(project.id);
    } catch (err) {
      error.textContent = err.message;
      error.classList.add('is-visible');
    } finally {
      submitting = false;
    }
  };

  form.addEventListener('submit', (event) => { event.preventDefault(); submit(); });
  openFormDialog({
    title: 'Proyek baru',
    subtitle: 'Mulai ruang kerja kosong. Unggah dokumen setelah proyek dibuat.',
    content: form,
    footNote: isLocalWorkspace() ? 'Data disimpan di SQLite lokal.' : 'Data disimpan di database VERA online.',
    actions: [
      { label: 'Batal', onClick: closeFormDialog },
      { label: 'Buat proyek', className: 'btn btn-primary', onClick: submit }
    ]
  });
}

function openDeleteProjectDialog() {
  const project = state.project;
  if (!project) return;
  const items = project.items || [];
  const documents = project.documents || [];
  const open = openIssues(project);
  const review = state.review || null;
  const reviewText = review
    ? (review.accepted ? 'sudah diterima' : humanStatus(review.status || 'draft'))
    : 'belum dimuat';
  const error = h('p', { class: 'modal-error', role: 'alert' });
  const typed = h('input', {
    id: 'deleteProjectName',
    name: 'confirm_name',
    type: 'text',
    autocomplete: 'off',
    spellcheck: 'false',
    placeholder: project.name || '',
    'aria-describedby': 'deleteProjectHint'
  });

  const form = h('form', { id: 'deleteProjectForm', novalidate: true },
    h('div', { class: 'delete-scope' },
      h('h3', { text: 'Yang dihapus dari database' }),
      h('ul', {},
        h('li', {}, h('strong', { text: String(items.length) }), ' item pintu dan seluruh komponen harganya'),
        h('li', {}, h('strong', { text: String(documents.length) }), ' catatan dokumen, crop gambar, dan hasil pembacaan'),
        h('li', {}, h('strong', { text: String(open.length) }), ' isu proyek terbuka; isu yang sudah selesai ikut dihapus'),
        h('li', {}, 'Profil AF, review pembacaan, dan persetujuan konflik proyek ini')
      ),
      h('h3', { text: 'Yang tidak dihapus' }),
      h('ul', { class: 'delete-keep' },
        h('li', {}, 'Pricelist katalog, aturan harga, dan isu bersama'),
        h('li', {}, 'Semua file asli, file unggahan, dan crop bukti tetap diarsipkan di disk')
      ),
      h('p', { class: 'delete-review-note', text: 'Status review: ' + reviewText + '. Tindakan ini tidak dapat dibatalkan.' })
    ),
    h('div', { class: 'field' },
      h('label', { for: 'deleteProjectName' }, 'Ketik nama proyek persis untuk mengonfirmasi'),
      typed,
      h('span', { class: 'field-hint', id: 'deleteProjectHint', text: 'Nama harus sama persis, termasuk spasi dan huruf besar/kecil: ' + (project.name || '') })
    ),
    error
  );

  const dialog = openFormDialog({
    title: 'Hapus proyek?',
    subtitle: 'Catatan proyek dihapus permanen; file sumber tetap disimpan.',
    content: form,
    footNote: 'File tidak dihapus dari disk.',
    actions: [
      { label: 'Batal', onClick: closeFormDialog },
      { label: 'Hapus proyek', className: 'btn-danger', disabled: true, onClick: () => submit() }
    ]
  });

  const confirmBtn = dialog.footer.querySelector('.btn-danger');
  const expected = String(project.name || '').trim();
  const sync = () => {
    confirmBtn.disabled = typed.value.trim() !== expected;
  };
  typed.addEventListener('input', sync);
  sync();

  let submitting = false;
  const submit = async () => {
    if (submitting) return;
    error.classList.remove('is-visible');
    const name = typed.value.trim();
    if (name !== expected) {
      error.textContent = 'Nama proyek belum sama persis. Proyek tidak dihapus.';
      error.classList.add('is-visible');
      typed.focus();
      return;
    }
    submitting = true;
    confirmBtn.disabled = true;
    confirmBtn.textContent = 'Menghapus…';
    try {
      const data = await api.deleteProject(project.id, { confirm_name: name });
      closeFormDialog();
      state.projects = state.projects.filter((entry) => entry.id !== project.id);
      state.projectMenuOpen = false;
      state.project = null;
      state.pricing = null;
      state.review = null;
      state.stage = 'dokumen';
      resetProjectScopedState();
      renderSidebar();
      const next = state.projects[0];
      if (next) {
        toast('Proyek "' + name + '" dihapus. ' + String(data?.counts?.items ?? 0) + ' item dan catatan terkait dibersihkan; file tetap diarsipkan.');
        navigateToProject(next.id);
      } else {
        history.replaceState(null, '', '#/');
        renderAll();
        toast('Proyek "' + name + '" dihapus. File sumber tetap diarsipkan di disk.');
      }
    } catch (err) {
      error.textContent = err.message;
      error.classList.add('is-visible');
      confirmBtn.disabled = typed.value.trim() !== expected;
      confirmBtn.textContent = 'Hapus proyek';
    } finally {
      submitting = false;
    }
  };

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (!confirmBtn.disabled) submit();
  });
  typed.focus();
}

function openRenameProject() {
  const project = state.project;
  if (!project) return;
  const form = h('form', { id: 'renameForm', novalidate: true });
  const error = h('p', { class: 'modal-error', role: 'alert' });
  form.appendChild(h('div', { class: 'field' },
    h('label', { for: 'renameProject' }, 'Nama proyek'),
    h('input', { id: 'renameProject', name: 'name', type: 'text', value: project.name || '', autocomplete: 'off' })
  ));
  form.appendChild(error);

  const submit = async () => {
    error.classList.remove('is-visible');
    try {
      const name = form.querySelector('[name="name"]').value.trim();
      if (!name) throw new Error('Nama proyek tidak boleh kosong.');
      const data = await api.patchProject(project.id, { name });
      applyProjectPayload(data);
      closeFormDialog();
      renderAll();
      refreshProjectListSilently();
      toast('Nama proyek diperbarui.');
    } catch (err) {
      error.textContent = err.message;
      error.classList.add('is-visible');
    }
  };
  form.addEventListener('submit', (event) => { event.preventDefault(); submit(); });
  openFormDialog({
    title: 'Ubah nama proyek',
    content: form,
    actions: [
      { label: 'Batal', onClick: closeFormDialog },
      { label: 'Simpan', className: 'btn btn-primary', onClick: submit }
    ]
  });
}

async function saveIssues(nextIssues, successMessage) {
  const data = await api.patchProject(state.project.id, { issues: nextIssues });
  applyProjectPayload(data);
  renderAll();
  refreshProjectListSilently();
  if (successMessage) toast(successMessage);
}

function openResolveIssue(issue) {
  const content = h('div', {},
    h('div', { class: 'issue-detail-box', text: issue.detail || 'Tidak ada detail tambahan.' }),
    h('div', { class: 'issue-meta-line' },
      h('span', { text: 'Tingkat: ' + humanStatus(issue.severity || 'info') }),
      issue.source ? h('span', { text: sourceLabel(issue.source) }) : null
    ),
    h('div', { class: 'field', style: { marginTop: '14px' } },
      h('label', { for: 'issueResolution' }, 'Catatan penyelesaian'),
      h('textarea', { id: 'issueResolution', name: 'resolution', rows: 4, placeholder: 'Tulis dasar keputusan, dokumen yang dicek, atau persetujuan yang diterima.' }),
      h('span', { class: 'field-hint', text: 'Wajib diisi. Aplikasi tidak menyelesaikan isu secara otomatis.' })
    ),
    h('p', { class: 'modal-error', role: 'alert', id: 'issueError' })
  );

  const submit = async () => {
    const resolution = content.querySelector('[name="resolution"]').value.trim();
    const error = content.querySelector('#issueError');
    error.classList.remove('is-visible');
    if (!resolution) {
      error.textContent = 'Catatan penyelesaian wajib diisi.';
      error.classList.add('is-visible');
      return;
    }
    try {
      const next = (state.project.issues || []).map((entry) =>
        entry.id === issue.id ? { ...deepCopy(entry), status: 'resolved', resolution } : deepCopy(entry)
      );
      await saveIssues(next, 'Isu ditandai selesai.');
      closeFormDialog();
    } catch (err) {
      error.textContent = err.message;
      error.classList.add('is-visible');
    }
  };

  openFormDialog({
    title: 'Selesaikan isu',
    subtitle: issue.title || 'Isu proyek',
    content,
    footNote: 'Keputusan ini tercatat pada data proyek.',
    actions: [
      { label: 'Batal', onClick: closeFormDialog },
      { label: 'Simpan penyelesaian', className: 'btn btn-primary', onClick: submit }
    ]
  });
}

async function saveGlobalIssue(issue, status, resolution, note) {
  const wasApproved = Boolean(state.project && state.project.status === 'approved');
  const entry = { id: issue.id, status };
  if (resolution) entry.resolution = resolution;
  if (note) entry.note = note;
  const data = await api.patchGlobalIssues({ issues: [entry] });
  state.globalIssues = Array.isArray(data.global_issues) ? data.global_issues : state.globalIssues;
  await reloadProjectDataOnly();
  renderAll();
  toast(status === 'resolved'
    ? 'Blocker bersama diselesaikan.' + (wasApproved ? ' Approval proyek dibatalkan dan harus difinalisasi ulang.' : '')
    : 'Blocker bersama dibuka kembali.');
}

function openResolveGlobalIssue(issue) {
  const content = h('div', {},
    h('div', { class: 'issue-detail-box', text: issue.detail || 'Tidak ada detail tambahan.' }),
    h('div', { class: 'issue-meta-line' },
      h('span', { text: 'Tingkat: ' + humanStatus(issue.severity || 'info') }),
      issue.source ? h('span', { text: sourceLabel(issue.source) }) : null
    ),
    h('div', { class: 'field', style: { marginTop: '14px' } },
      h('label', { for: 'globalIssueResolution' }, 'Catatan penyelesaian'),
      h('textarea', { id: 'globalIssueResolution', name: 'resolution', rows: 4, placeholder: 'Dasar keputusan, dokumen yang diterima, atau persetujuan pricelist.' }),
      h('span', { class: 'field-hint', text: 'Wajib diisi. Blocker bersama berlaku untuk semua proyek.' })
    ),
    h('p', { class: 'modal-error', role: 'alert', id: 'globalIssueError' })
  );

  const submit = async () => {
    const resolution = content.querySelector('[name="resolution"]').value.trim();
    const error = content.querySelector('#globalIssueError');
    error.classList.remove('is-visible');
    if (!resolution) {
      error.textContent = 'Catatan penyelesaian wajib diisi.';
      error.classList.add('is-visible');
      return;
    }
    try {
      await saveGlobalIssue(issue, 'resolved', resolution);
      closeFormDialog();
    } catch (err) {
      error.textContent = err.message;
      error.classList.add('is-visible');
    }
  };

  openFormDialog({
    title: 'Selesaikan blocker bersama',
    subtitle: issue.title || 'Isu global',
    content,
    footNote: 'Menyelesaikan blocker bersama membatalkan approval proyek yang sudah ada.',
    actions: [
      { label: 'Batal', onClick: closeFormDialog },
      { label: 'Simpan penyelesaian', className: 'btn btn-primary', onClick: submit }
    ]
  });
}

async function reopenGlobalIssue(issue) {
  if (!window.confirm('Buka kembali blocker bersama "' + (issue.title || '') + '"?')) return;
  try {
    await saveGlobalIssue(issue, 'open');
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function reopenIssue(issue) {
  if (!window.confirm('Buka kembali isu "' + (issue.title || '') + '"? Catatan penyelesaian akan dihapus.')) return;
  try {
    const next = (state.project.issues || []).map((entry) => {
      if (entry.id !== issue.id) return deepCopy(entry);
      const copy = deepCopy(entry);
      copy.status = 'open';
      copy.resolution = null;
      return copy;
    });
    await saveIssues(next, 'Isu dibuka kembali.');
  } catch (error) {
    toast(error.message, 'error');
  }
}

function openNewIssueDialog() {
  const form = h('form', { id: 'newIssueForm', novalidate: true });
  const error = h('p', { class: 'modal-error', role: 'alert' });
  form.appendChild(h('div', { class: 'form-grid' },
    h('div', { class: 'field' },
      h('label', { for: 'issueTitle' }, 'Judul'),
      h('input', { id: 'issueTitle', name: 'title', type: 'text', placeholder: 'Contoh: Ukuran daun belum jelas' })
    ),
    h('div', { class: 'field' },
      h('label', { for: 'issueSeverity' }, 'Tingkat'),
      h('select', { id: 'issueSeverity', name: 'severity' },
        h('option', { value: 'warning', text: 'Perhatian' }),
        h('option', { value: 'blocker', text: 'Blocker' }),
        h('option', { value: 'info', text: 'Info' })
      )
    ),
    h('div', { class: 'field' },
      h('label', { for: 'issueDetail' }, 'Detail'),
      h('textarea', { id: 'issueDetail', name: 'detail', rows: 4, placeholder: 'Jelaskan konflik, sumber, dan apa yang perlu diputuskan.' }),
      h('span', { class: 'field-hint', text: 'Tulis detail yang dapat diperiksa orang lain.' })
    )
  ));
  form.appendChild(error);

  let submitting = false;
  const submit = async () => {
    if (submitting) return;
    error.classList.remove('is-visible');
    try {
      const title = form.querySelector('[name="title"]').value.trim();
      const detail = form.querySelector('[name="detail"]').value.trim();
      if (!title) throw new Error('Judul isu wajib diisi.');
      if (!detail) throw new Error('Detail isu wajib diisi.');
      submitting = true;
      const issue = {
        id: newId('iss'),
        title,
        detail,
        severity: form.querySelector('[name="severity"]').value,
        status: 'open'
      };
      await saveIssues([...(state.project.issues || []).map(deepCopy), issue], 'Isu dicatat.');
      closeFormDialog();
    } catch (err) {
      error.textContent = err.message;
      error.classList.add('is-visible');
    } finally {
      submitting = false;
    }
  };
  form.addEventListener('submit', (event) => { event.preventDefault(); submit(); });
  openFormDialog({
    title: 'Catat isu',
    subtitle: 'Isu baru disimpan dengan status terbuka sampai diselesaikan secara eksplisit.',
    content: form,
    actions: [
      { label: 'Batal', onClick: closeFormDialog },
      { label: 'Catat isu', className: 'btn btn-primary', onClick: submit }
    ]
  });
}

function openFinalizeDialog() {
  const project = state.project;
  if (!project) return;
  const pricing = projectPricing();
  const open = actionableIssues(project);
  const advisory = openIssues(project).filter((issue) => issue.advisory);
  const items = project.items || [];

  if (projectApproved(project)) {
    const content = h('div', {},
      h('div', { class: 'notice notice-info' },
        icon('check-circle'),
        h('div', {},
          h('strong', { text: 'Proyek sudah difinalisasi' }),
          h('p', { text: 'Difinalisasi ' + fmtDate(project.approved_at) + '. Perubahan data atau dokumen setelah ini akan membatalkan status final.' })
        )
      ),
      h('div', { class: 'price-total-box' },
        h('div', { class: 'price-line grand' }, h('span', { text: 'Total difinalisasi' }), h('strong', { text: fmtMoney(pricing?.total_price) }))
      ),
      h('p', { class: 'small muted', style: { marginTop: '8px' }, text: 'Ekspor tetap tersedia dari tombol Ekspor draf.' })
    );
    openFormDialog({
      title: 'Status final',
      subtitle: project.name,
      content,
      actions: [{ label: 'Tutup', onClick: closeFormDialog, className: 'btn btn-primary' }]
    });
    return;
  }

  const reviewAccepted = Boolean(state.review && state.review.accepted);
  const canApprove = reviewAccepted && Boolean(pricing && pricing.approvable) && open.length === 0 && items.length > 0;
  const quoteCount = items.filter((item) => !['candidate', 'rejected'].includes(String(item.status || '').toLowerCase())).length;
  const candidateCount = items.length - quoteCount;
  const draftCount = items.filter((item) => String(item.status || '').toLowerCase() === 'draft').length;
  const blockers = Array.isArray(pricing?.blockers) ? pricing.blockers : [];
  const content = h('div', {},
    h('p', { class: 'page-sub', style: { marginTop: '0' }, text: 'Finalisasi menandai data dan perhitungan sebagai final. Server akan menolak bila masih ada isu atau harga yang belum sah.' }),
    h('div', { class: 'check-list' },
      h('div', { class: 'check-row ' + (reviewAccepted ? 'ok' : 'bad') },
        icon(reviewAccepted ? 'check-circle' : 'alert'),
        h('span', {}, 'Review Pembacaan', h('span', { class: 'check-note', text: reviewAccepted ? 'Review bacaan sudah diterima dan disimpan dengan snapshot.' : 'Review Pembacaan harus diterima sebelum QT atau finalisasi komersial.' }))
      ),
      h('div', { class: 'check-row ' + (items.length ? 'ok' : 'bad') },
        icon(items.length ? 'check-circle' : 'alert'),
        h('span', {}, 'Item proyek', h('span', { class: 'check-note', text: items.length ? items.length + ' item tersimpan.' : 'Belum ada item.' }))
      ),
      h('div', { class: 'check-row ' + (pricing?.approvable ? 'ok' : 'bad') },
        icon(pricing?.approvable ? 'check-circle' : 'alert'),
        h('span', {}, 'Harga sah', h('span', { class: 'check-note', text: pricing?.approvable ? 'Semua item dihitung dari komponen yang disetujui.' : 'Masih ada item atau komponen yang belum siap.' }))
      ),
      candidateCount
        ? h('div', { class: 'check-row' },
          icon('info'),
          h('span', {}, 'Kandidat tidak dihitung', h('span', { class: 'check-note', text: candidateCount + ' kandidat tetap di luar total dan tidak ikut difinalisasi. Konfirmasi bila perlu.' }))
        )
        : null,
      draftCount
        ? h('div', { class: 'check-row' },
          icon('info'),
          h('span', {}, 'Status data masih draf', h('span', { class: 'check-note', text: draftCount + ' item belum dikonfirmasi. Harga dapat dihitung, tetapi status data tetap draf sampai Anda mengonfirmasinya di Data Pintu.' }))
        )
        : null,
      h('div', { class: 'check-row ' + (open.length ? 'bad' : 'ok') },
        icon(open.length ? 'alert' : 'check-circle'),
        h('span', {}, 'Isu terbuka', h('span', { class: 'check-note', text: open.length ? open.length + ' isu harus diselesaikan dan dicatat.' : 'Tidak ada isu terbuka.' }))
      )
    ),
    open.length
      ? h('div', { style: { marginTop: '14px' } },
        h('div', { class: 'section-title', text: 'Isu yang memblokir' }),
        h('ul', { class: 'blocker-list' }, open.map((issue) => h('li', { text: issue.title || 'Isu tanpa judul' })))
      )
      : null,
    blockers.length
      ? h('div', { style: { marginTop: '14px' } },
        h('div', { class: 'section-title', text: 'Hambatan harga dari server' }),
        h('ul', { class: 'blocker-list' }, blockers.map((blocker) => h('li', { text: blocker })))
      )
      : null,
    advisory.length
      ? h('div', { style: { marginTop: '14px' } },
        h('div', { class: 'section-title', text: 'Catatan advisory (tidak memblokir)' }),
        h('ul', { class: 'blocker-list' }, advisory.map((issue) => h('li', { text: issue.title || 'Catatan advisory' })))
      )
      : null,
    h('p', { class: 'modal-error', role: 'alert', id: 'finalizeError' })
  );

  const approve = async () => {
    const error = content.querySelector('#finalizeError');
    error.classList.remove('is-visible');
    try {
      const data = await api.approve(project.id);
      applyProjectPayload(data);
      closeFormDialog();
      renderAll();
      refreshProjectListSilently();
      toast('Proyek difinalisasi.');
    } catch (err) {
      let message = err.message;
      const details = err.details;
      if (details && Array.isArray(details.unresolved_issues) && details.unresolved_issues.length) {
        message += ' Isu: ' + details.unresolved_issues.map((issue) => issue.title).filter(Boolean).join('; ');
      }
      error.textContent = message;
      error.classList.add('is-visible');
      try {
        await reloadProjectDataOnly();
        renderAll();
      } catch (_) { /* keep server error visible */ }
    }
  };

  openFormDialog({
    title: 'Finalisasi proyek',
    subtitle: project.name,
    content,
    footNote: canApprove ? 'Server akan memvalidasi ulang saat tombol ditekan.' : 'Lengkapi hambatan di atas sebelum finalisasi.',
    actions: [
      { label: 'Tutup', onClick: closeFormDialog },
      { label: 'Setujui & finalisasi', className: 'btn btn-primary', disabled: !canApprove, onClick: approve }
    ]
  });
}

/* ------------------------------------------------------------------ */
/* Toasts and dirty indicator                                          */
/* ------------------------------------------------------------------ */

function toast(message, kind) {
  if (!els.toasts) return;
  const item = h('div', { class: 'toast' + (kind === 'error' ? ' is-error' : ''), role: kind === 'error' ? 'alert' : 'status' },
    icon(kind === 'error' ? 'alert' : 'check-circle'),
    h('span', { text: String(message || '') })
  );
  els.toasts.appendChild(item);
  window.setTimeout(() => {
    item.style.opacity = '0';
    item.style.transform = 'translateY(4px)';
    item.style.transition = 'opacity .2s, transform .2s';
    window.setTimeout(() => item.remove(), 220);
  }, kind === 'error' ? 6500 : 4200);
}

function updateDirtyFlag() {
  const flag = document.getElementById('dirtyFlag');
  if (flag) flag.hidden = !hasDirtyState();
}
