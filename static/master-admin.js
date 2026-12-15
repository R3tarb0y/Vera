/* ------------------------------------------------------------------ */
/* Master Admin: mandatory rules + reference management                */
/*                                                                      */
/* Owns the "Aturan wajib" tab and the reference add-form for the       */
/* Master Admin dialog. Loaded after app.js (defer) and hooked in by    */
/* openAdminDialog() via window.VeraMaster — no estimator-form code     */
/* lives here. All changes go through the authenticated backend:        */
/*   GET  /api/master/rules            (any signed-in user, read-only)  */
/*   PATCH /api/master/rules            {rules:{field:bool}} master only*/
/*   PATCH /api/master/rules/{field}    {required:bool}       master only*/
/*   GET  /api/master/references        substrates/cores/options/rules  */
/*   POST /api/master/references        {kind,code,label,data} master   */
/*   PATCH /api/master/references/{id}  {label,status,data}   master    */
/*   DELETE /api/master/references/{id}                       master    */
/* Admin (non-master) sessions render the same controls disabled and    */
/* the backend answers 403 master_required for any write.               */
/* ------------------------------------------------------------------ */

const MASTER_RULE_LABELS = {
  panel_series: 'Seri panel (finishing)',
  substrate: 'Substrate',
  core: 'Core',
  design_type: 'Tipe design pintu',
  edging_material: 'Material edging',
  edging_type: 'Jenis edging',
};
const MASTER_ALWAYS_REQUIRED = ['thickness_mm', 'width_mm', 'height_mm', 'quantity'];
const MASTER_ALWAYS_LABELS = {
  thickness_mm: 'Tebal pintu (mm)',
  width_mm: 'Lebar pintu (mm)',
  height_mm: 'Tinggi pintu (mm)',
  quantity: 'Jumlah (quantity)',
};
const MASTER_KIND_HINTS = {
  substrate: 'Substrate — tampil di editor & validasi QT final.',
  core: 'Core — hanya 9 konstruksi resmi; alias ditambah lewat data.aliases.',
  glass: 'Material kaca — dipakai spec kaca (design glass/mixed).',
  louver: 'Material louver — dipakai spec louver (design louver/mixed).',
  series: 'Seri panel — kode kanonik (mis. “Luxure Diamond”).',
  edging_material: 'Material edging (PVC/ABS/Aluminium/none).',
  edging_type: 'Jenis edging (standard/custom/none).',
  design: 'Tipe design pintu.',
  frame_type: 'Jenis kusen.',
  frame_joint: 'Sambungan kusen.',
};

function masterIsMaster() {
  return typeof veraCan === 'function'
    ? veraCan('masterData')
    : Boolean(state.user && state.user.role === 'master');
}

async function veraLoadMasterRules(pane, fail) {
  let data;
  try {
    data = await api.listMasterRules();
  } catch (error) {
    fail(error);
    return;
  }
  clear(pane);
  const master = masterIsMaster();
  const rows = (data.rules || []).map((rule) => {
    const configurable = Boolean(rule.configurable);
    const labelText = MASTER_RULE_LABELS[rule.field] || MASTER_ALWAYS_LABELS[rule.field] || rule.field;
    const toggle = h('input', {
      type: 'checkbox',
      checked: rule.required ? true : false,
      disabled: configurable && !master ? true : (configurable ? false : true),
      'aria-label': 'Wajib: ' + labelText,
    });
    const stateText = h('span', {
      class: 'small muted',
      text: configurable
        ? (rule.required ? 'Wajib' : 'Opsional')
        : 'Selalu wajib (integritas harga/ukuran)',
    });
    if (configurable) {
      toggle.addEventListener('change', async () => {
        const previous = !toggle.checked;
        toggle.disabled = true;
        try {
          await api.updateMasterRule(rule.field, { required: toggle.checked });
          await veraLoadMasterRules(pane, fail);
        } catch (error) {
          toggle.checked = previous;
          toggle.disabled = !master;
          window.alert(error.message);
        }
      });
    }
    return h('tr', {},
      h('td', {}, h('code', { text: rule.field })),
      h('td', { text: labelText }),
      h('td', {}, toggle),
      h('td', {}, stateText),
      h('td', { class: 'small muted', text: rule.configurable ? ('v' + rule.version) : '—' }));
  });

  pane.appendChild(h('section', { class: 'admin-ref-group' },
    h('h3', { text: 'Field wajib untuk QT final' }),
    h('p', { class: 'small muted', text: master
      ? 'Master dapat menjadikan field yang dapat dikonfigurasi opsional. Field integritas (tebal/lebar/tinggi/jumlah) selalu wajib dan tidak dapat dimatikan. Perubahan menginvalidasi review yang sudah diterima dan mengembalikan proyek approved ke draft — penawaran lama tidak dihitung ulang.'
      : 'Hanya Master Admin yang dapat mengubah aturan ini. Anda dapat melihat aturan aktif di bawah.' }),
    h('table', { class: 'admin-table' },
      h('thead', {}, h('tr', {},
        h('th', { text: 'Field' }), h('th', { text: 'Label' }),
        h('th', { text: 'Wajib' }), h('th', { text: 'Status' }), h('th', { text: 'Versi' }))),
      h('tbody', {}, ...rows))));
}

function veraReferenceKindOptions(data) {
  const kinds = new Set(Object.keys(MASTER_KIND_HINTS));
  (data.kinds || []).forEach((kind) => kinds.add(kind));
  return [...kinds].sort();
}

function veraRenderReferenceAddForm(pane, fail, refresh) {
  const kind = h('select', { class: 'admin-inline-select' });
  const applyHint = () => {
    const hint = pane.querySelector('[data-master-kind-hint]');
    if (hint) hint.textContent = MASTER_KIND_HINTS[kind.value] || '';
  };
  const label = h('input', { type: 'text', placeholder: 'Label (opsional)' });
  const code = h('input', { type: 'text', placeholder: 'Kode unik', required: true });
  const aliases = h('input', { type: 'text', placeholder: 'Alias tambahan, pisahkan koma (opsional)' });
  const message = h('p', { class: 'admin-message', role: 'alert', hidden: true });
  const add = h('button', { type: 'button', class: 'btn btn-primary', text: 'Tambah referensi' });
  if (!masterIsMaster()) add.disabled = true;
  add.addEventListener('click', async () => {
    message.hidden = true;
    add.disabled = true;
    try {
      const aliasList = aliases.value.split(',').map((s) => s.trim()).filter(Boolean);
      await api.createMasterReference({
        kind: kind.value.trim(),
        code: code.value.trim(),
        label: label.value.trim(),
        data: aliasList.length ? { aliases: aliasList } : {},
      });
      await refresh();
    } catch (error) {
      message.textContent = error.message;
      message.hidden = false;
      add.disabled = false;
    }
  });
  const form = h('div', { class: 'admin-add' },
    h('h3', { text: 'Tambah referensi' }),
    h('p', { class: 'small muted', text: 'Referensi baru langsung tersedia di editor dan validasi. Menonaktifkan kode tidak menghapus nilai dari penawaran lama.' }),
    h('div', { class: 'admin-form-grid' }, kind, code, label, aliases),
    h('p', { class: 'small muted', 'data-master-kind-hint': '' }),
    message,
    h('div', { class: 'admin-actions' }, add));
  return { form, kind, applyHint };
}

async function veraFillReferenceKinds(select, hintNode) {
  let data;
  try {
    data = await api.listMasterReferences();
  } catch (error) {
    data = { kinds: [] };
  }
  clear(select);
  veraReferenceKindOptions(data).forEach((kind) => {
    select.appendChild(h('option', { value: kind, text: kind }));
  });
  if (hintNode) hintNode.textContent = MASTER_KIND_HINTS[select.value] || '';
  return data;
}

window.VeraMaster = {
  isMaster: masterIsMaster,
  loadRules: veraLoadMasterRules,
  renderReferenceAddForm: veraRenderReferenceAddForm,
  fillReferenceKinds: veraFillReferenceKinds,
  ruleLabels: MASTER_RULE_LABELS,
  alwaysRequired: MASTER_ALWAYS_REQUIRED,
};
