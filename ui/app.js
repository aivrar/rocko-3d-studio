import { connect } from './bridge.js';
import { MATERIAL_PALETTE, StudioViewport3D } from './viewport3d.js';

const APP_ID = 'rocko-3d-studio';
const $ = (id) => document.getElementById(id);

let host = null;
let assets = [];
let selected = null;
let loadedAssetId = null;
let loadingPreview = false;

// Clean fallback faceted crystal prism shown briefly before live asset loads
const FALLBACK_POSITIONS = new Float32Array([
  0, 0.72, 0,
  0.52, 0.16, 0.52,  -0.52, 0.16, 0.52,  -0.52, 0.16, -0.52,  0.52, 0.16, -0.52,
  0.52, -0.16, 0.52, -0.52, -0.16, 0.52, -0.52, -0.16, -0.52, 0.52, -0.16, -0.52,
  0, -0.72, 0,
]);
const FALLBACK_INDICES = new Uint32Array([
  0, 2, 1,  0, 3, 2,  0, 4, 3,  0, 1, 4,
  1, 2, 6,  1, 6, 5,  2, 3, 7,  2, 7, 6,
  3, 4, 8,  3, 8, 7,  4, 1, 5,  4, 5, 8,
  9, 5, 6,  9, 6, 7,  9, 7, 8,  9, 8, 5,
]);

function banner(msg, danger = false) {
  const el = $('banner');
  el.textContent = msg;
  el.dataset.tone = danger ? 'danger' : 'info';
  el.hidden = !msg;
}

async function api(tool, payload = {}) {
  const raw = await host.invoke(tool, payload);
  const res =
    raw && typeof raw === 'object' && raw.result && typeof raw.result === 'object' && !Array.isArray(raw.result)
      ? raw.result
      : raw;
  if (res && res.ok === false) throw new Error(res.error?.message || res.error?.code || 'Error');
  return res;
}

function updateMaterialSwatches(usedIds) {
  const box = $('hud-materials');
  if (!box) return;
  box.replaceChildren();
  const list = usedIds && usedIds.length
    ? usedIds.map((id) => MATERIAL_PALETTE[id]).filter(Boolean)
    : [{ name: 'Studio Sculpt Alloy', hex: '#aeb9c8', id: -1 }];

  for (const m of list) {
    const chip = document.createElement('span');
    chip.className = 'mat-chip';
    const dot = document.createElement('span');
    dot.className = 'mat-dot' + (m.id === 4 ? ' emissive' : '');
    dot.style.background = m.hex;
    const lbl = document.createElement('span');
    lbl.textContent = m.name;
    chip.append(dot, lbl);
    box.appendChild(chip);
  }
}

function updateTelemetry(stats) {
  const el = $('mesh-stats');
  if (!el) return;
  const tris = (stats.triangleCount || 0).toLocaleString();
  const verts = (stats.vertexCount || 0).toLocaleString();
  const mats = stats.materialCount || 1;
  const fps = stats.fps || 60;
  const eng = stats.renderer || 'WebGL2 PBR';
  el.replaceChildren();

  const items = [
    ['TRIS', tris],
    ['VERTS', verts],
    ['MATS', String(mats)],
    ['ENGINE', eng],
    ['FPS', String(fps)],
  ];
  items.forEach(([k, v], i) => {
    if (i > 0) {
      const sep = document.createElement('span');
      sep.className = 'tel-sep';
      sep.textContent = '·';
      el.appendChild(sep);
    }
    const wrap = document.createElement('span');
    wrap.className = 'tel-item';
    const ke = document.createElement('span');
    ke.className = 'tel-k';
    ke.textContent = k;
    const ve = document.createElement('span');
    ve.className = 'tel-v';
    ve.textContent = v;
    wrap.append(ke, ve);
    el.appendChild(wrap);
  });

  updateMaterialSwatches(stats.usedMaterialIds);
}

const viewport = new StudioViewport3D($('viewport'), $('axis-gizmo'), {
  onStats: updateTelemetry,
});
viewport.setMesh(FALLBACK_POSITIONS, FALLBACK_INDICES, null, { resetCamera: true });

async function fetchMeshPart(assetId, part) {
  const chunks = [];
  let off = 0;
  let total = 0;
  let vCount = 0;
  let tCount = 0;
  while (true) {
    const r = await api('mesh_preview', { asset_id: assetId, part, offset: off });
    if (r.base64) {
      const bin = atob(r.base64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
      chunks.push(bytes);
      total += bytes.length;
    }
    off = r.next_offset;
    vCount = r.vertex_count || vCount;
    tCount = r.triangle_count || tCount;
    if (r.done) break;
  }
  const merged = new Uint8Array(total);
  let p = 0;
  for (const ch of chunks) {
    merged.set(ch, p);
    p += ch.length;
  }
  return { buf: merged.buffer, bytes: merged, vCount, tCount };
}

async function loadPreviewMesh({ silent = false, resetCamera = false } = {}) {
  if (!selected) {
    if (!silent) banner('Select an asset first.', true);
    return;
  }
  if (loadingPreview) return;
  const targetAsset = selected;
  loadingPreview = true;
  const badge = $('vp-badge');
  if (badge) badge.textContent = 'LOADING…';
  try {
    const pos = await fetchMeshPart(targetAsset.id, 'positions');
    const idx = await fetchMeshPart(targetAsset.id, 'indices');
    let matBytes = null;
    try {
      const mats = await fetchMeshPart(targetAsset.id, 'materials');
      if (mats.bytes.length === idx.tCount) {
        matBytes = mats.bytes;
      }
    } catch {
      matBytes = null;
    }
    const positions = new Float32Array(pos.buf);
    const indices = new Uint32Array(idx.buf);
    viewport.setMesh(positions, indices, matBytes, { resetCamera });
    loadedAssetId = targetAsset.id;
    $('vp-label').textContent = targetAsset.name;
    if (badge) {
      badge.textContent = matBytes ? 'MULTI-PBR · READY' : 'STUDIO · READY';
      badge.className = 'pill pill-ready';
    }
    if (!silent) {
      banner(`Loaded preview mesh for ${targetAsset.name} (${pos.vCount.toLocaleString()} verts · ${idx.tCount.toLocaleString()} tris).`);
    }
  } catch (e) {
    if (badge) {
      badge.textContent = targetAsset.status?.toUpperCase() || 'DRAFT';
      badge.className = 'pill';
    }
    if (!silent) banner(e.message, true);
  } finally {
    loadingPreview = false;
  }
}

async function refresh() {
  const [aR, rtR] = await Promise.all([api('asset_list'), api('runtime_status')]);
  assets = aR.assets || [];
  $('rt-pill').textContent = rtR.ready ? 'TRELLIS.2: Ready' : `TRELLIS.2: Optional (${(rtR.missing || []).length} missing)`;
  renderRt(rtR);

  // Preserve current selection or auto-select the top showcase/ready asset
  if (selected) {
    const updated = assets.find((a) => a.id === selected.id);
    if (updated) selected = updated;
  }
  if (!selected && assets.length > 0) {
    selected = assets.find((a) => a.status === 'ready') || assets[0];
    $('a-name').value = selected.name;
    $('a-img').value = selected.image_ref || '';
    $('vp-label').textContent = selected.name;
  }
  renderAssets();

  if (selected && selected.status === 'ready' && loadedAssetId !== selected.id) {
    await loadPreviewMesh({ silent: true, resetCamera: true });
  }
}

function renderRt(rt) {
  const box = $('rt-box');
  box.replaceChildren();
  const n = document.createElement('div');
  n.className = 'notice';
  n.textContent = rt.ready ? 'TRELLIS.2 GPU runtime verified.' : 'Optional TRELLIS.2 GPU runtime not installed yet. Nothing downloads automatically.';
  box.appendChild(n);
  if ((rt.missing || []).length) {
    const ul = document.createElement('ul');
    for (const m of rt.missing) {
      const li = document.createElement('li');
      li.textContent = m;
      ul.appendChild(li);
    }
    box.appendChild(ul);
  }
  const ol = document.createElement('ol');
  for (const s of rt.steps || []) {
    const li = document.createElement('li');
    li.textContent = s;
    ol.appendChild(li);
  }
  box.appendChild(ol);
}

function renderAssets() {
  const box = $('asset-list');
  box.replaceChildren();
  if (!assets.length) {
    const d = document.createElement('div');
    d.style.color = 'var(--muted)';
    d.style.fontSize = '12px';
    d.textContent = 'No 3D assets yet. Create one below.';
    box.appendChild(d);
    return;
  }
  for (const a of assets) {
    const row = document.createElement('div');
    row.className = 'item' + (selected?.id === a.id ? ' selected' : '');
    const l = document.createElement('div');
    l.className = 'item-name';
    l.textContent = a.name;
    l.title = a.name;
    const b = document.createElement('span');
    b.className = 'pill' + (a.status === 'ready' ? ' pill-ready' : '');
    b.textContent = `${a.status} · r${a.revision}`;
    row.append(l, b);
    row.addEventListener('click', () => {
      selected = a;
      $('a-name').value = a.name;
      $('a-img').value = a.image_ref || '';
      $('vp-label').textContent = a.name;
      renderAssets();
      if (a.status === 'ready') {
        loadPreviewMesh({ silent: true, resetCamera: true });
      } else {
        const badge = $('vp-badge');
        if (badge) {
          badge.textContent = (a.status || 'draft').toUpperCase();
          badge.className = 'pill';
        }
      }
    });
    box.appendChild(row);
  }
}

/* =========================================================================
 * Viewport Mode & Studio Controls
 * ========================================================================= */

const modeButtons = document.querySelectorAll('[data-render-mode]');
for (const btn of modeButtons) {
  btn.addEventListener('click', () => {
    const mode = btn.dataset.renderMode;
    viewport.setMode(mode);
    for (const b of modeButtons) b.classList.toggle('active', b === btn);
  });
}

for (const btn of document.querySelectorAll('[data-cam-preset]')) {
  btn.addEventListener('click', () => {
    viewport.setViewPreset(btn.dataset.camPreset);
  });
}

$('btn-wire-overlay').addEventListener('click', () => {
  const next = !viewport.wireOverlay;
  viewport.setWireOverlay(next);
  $('btn-wire-overlay').textContent = `Wire: ${next ? 'On' : 'Off'}`;
  $('btn-wire-overlay').classList.toggle('active', next);
});

$('btn-grid').addEventListener('click', () => {
  const next = !viewport.showGrid;
  viewport.setShowGrid(next);
  $('btn-grid').textContent = `Grid: ${next ? 'On' : 'Off'}`;
  $('btn-grid').classList.toggle('active', next);
});

$('btn-spin').addEventListener('click', () => {
  const next = !viewport.spinning;
  viewport.setSpinning(next);
  $('btn-spin').textContent = `Spin: ${next ? 'On' : 'Off'}`;
  $('btn-spin').classList.toggle('active', next);
});

$('btn-load-mesh').addEventListener('click', () => loadPreviewMesh({ silent: false, resetCamera: true }));
$('btn-refresh').addEventListener('click', () => refresh().catch((e) => banner(e.message, true)));
$('btn-runtime').addEventListener('click', () => { $('drawer-rt').hidden = false; });
$('close-rt').addEventListener('click', () => { $('drawer-rt').hidden = true; });
$('btn-new').addEventListener('click', () => {
  selected = null;
  $('a-name').value = '';
  $('a-img').value = '';
  renderAssets();
});

$('btn-save').addEventListener('click', async () => {
  try {
    const payload = {
      name: $('a-name').value.trim(),
      image_ref: $('a-img').value.trim(),
      seed: Number($('a-seed').value) || 0,
      steps: Number($('a-steps').value) || 12,
      texture_size: Number($('a-tex').value) || 1024,
      target_faces: Number($('a-faces').value) || 50000,
    };
    if (selected) {
      payload.asset_id = selected.id;
      payload.expected_revision = selected.revision;
    }
    const r = await api('asset_save', payload);
    selected = { ...(selected || {}), ...payload, id: r.asset_id, revision: r.revision };
    banner(`Saved 3D asset ${r.asset_id} (rev ${r.revision}).`);
    await refresh();
  } catch (e) {
    banner(e.message, true);
  }
});

$('btn-preflight').addEventListener('click', async () => {
  if (!selected) return banner('Select an asset first.', true);
  try {
    const r = await api('preflight', { asset_id: selected.id });
    const box = $('issues');
    box.replaceChildren();
    for (const iss of r.issues || []) {
      const n = document.createElement('div');
      n.className = 'notice';
      if (iss.level === 'error') n.dataset.tone = 'danger';
      n.textContent = `[${iss.level.toUpperCase()}] ${iss.message}`;
      box.appendChild(n);
    }
  } catch (e) {
    banner(e.message, true);
  }
});

$('btn-export').addEventListener('click', async () => {
  if (!selected) return banner('Select an asset first.', true);
  try {
    const r = await api('asset_export', { asset_id: selected.id });
    banner(`Verified GLB: ${r.relative_path} (${r.bytes.toLocaleString()} bytes, sha256:${r.sha256.slice(0, 12)}…)`);
  } catch (e) {
    banner(e.message, true);
  }
});

host = connect(APP_ID, {
  onInit: () => refresh().catch((e) => banner(e.message, true)),
  onState: () => refresh().catch(() => {}),
});

for (const form of document.querySelectorAll('.factory form')) {
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const output = form.nextElementSibling;
    const button = form.querySelector('button');
    const tool = form.dataset.tool;
    const payload = Object.fromEntries(new FormData(form));
    for (const field of form.querySelectorAll('input[type=number]')) {
      payload[field.name] = field.valueAsNumber;
    }
    if (tool === 'rig_plan') {
      if (!selected) {
        output.textContent = 'Select a generated asset first.';
        return;
      }
      payload.asset_id = selected.id;
    }
    button.disabled = true;
    output.textContent = 'Working…';
    try {
      const result = await api(tool, payload);
      if (tool === 'procedural_3d_generate' && result.relative_path && result.format === 'obj') {
        $('repair-path').value = result.relative_path;
      }
      output.textContent = tool === 'backend_catalog'
        ? result.backends.map((pack) => pack.name + ' · ' + pack.role + ' · ' +
            (pack.ready ? 'Files present' : 'Missing ' + pack.missing.join(', '))).join('\n')
        : JSON.stringify(result, null, 2);
    } catch (error) {
      output.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}
