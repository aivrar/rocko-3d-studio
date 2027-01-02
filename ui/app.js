import { connect } from './bridge.js';
import { MATERIAL_PALETTE, StudioViewport3D } from './viewport3d.js';

const APP_ID = 'rocko-3d-studio';
const $ = (id) => document.getElementById(id);

let host = null;
let assets = [];
let selected = null;
let loadedAssetId = null;
let loadedAssetKey = null;
let loadingPreview = false;
let inspectorDirty = false;
let backendStatuses = [];
let sharedRuntimesDir = '';
let statusPollTimer = null;
const INSPECTOR_FIELD_IDS = ['a-name', 'a-img', 'a-seed', 'a-steps', 'a-tex', 'a-faces'];
const licenseAcceptedMap = new Map();
const reuseTorchMap = new Map();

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

async function api(tool, payload = {}, options = {}) {
  const raw = await host.invoke(tool, payload, options);
  const res =
    raw && typeof raw === 'object' && raw.result && typeof raw.result === 'object' && !Array.isArray(raw.result)
      ? raw.result
      : raw;
  if (res && res.ok === false) throw new Error(res.error?.message || res.error?.code || 'Error');
  return res;
}

function syncInspectorFields(asset, { force = false } = {}) {
  if (!asset) return;
  if (inspectorDirty && !force) return;
  $('a-name').value = asset.name || '';
  $('a-img').value = asset.image_ref || '';
  if (Number.isFinite(asset.seed)) $('a-seed').value = String(asset.seed);
  if (Number.isFinite(asset.steps)) $('a-steps').value = String(asset.steps);
  if (Number.isFinite(asset.texture_size)) $('a-tex').value = String(asset.texture_size);
  if (Number.isFinite(asset.target_faces)) $('a-faces').value = String(asset.target_faces);
  $('vp-label').textContent = asset.name || 'Studio Turntable Viewport';
  inspectorDirty = false;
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
    const dotVariant = m.id >= 0 && m.id <= 4 ? ` mat-dot-${m.id}` : '';
    dot.className = 'mat-dot' + dotVariant + (m.id === 4 ? ' emissive' : '');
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
    const prevOff = off;
    off = r.next_offset;
    vCount = r.vertex_count || vCount;
    tCount = r.triangle_count || tCount;
    if (r.done) break;
    if (!(off > prevOff)) {
      throw new Error(`Preview mesh offset stalled for ${part} at ${prevOff}`);
    }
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
    loadedAssetKey = `${targetAsset.id}:${targetAsset.revision}:${targetAsset.status}`;
    $('vp-label').textContent = targetAsset.name;
    if (badge) {
      badge.textContent = matBytes ? 'MULTI-PBR · READY' : 'STUDIO · READY';
      badge.className = 'pill pill-ready';
    }
    if (!silent) {
      banner(`Loaded preview mesh for ${targetAsset.name} (${pos.vCount.toLocaleString()} verts · ${idx.tCount.toLocaleString()} tris).`);
    }
    analyzeMeshBudget({ sourceMode: 'selected', silent: true }).catch(() => {});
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

function setDrawerNotice(msg, danger = false) {
  const el = $('rt-action-notice');
  if (!el) return;
  el.textContent = msg;
  el.dataset.tone = danger ? 'danger' : 'info';
  el.hidden = !msg;
}

function scheduleStatusPolling() {
  const anyInstalling = backendStatuses.some((b) => b.state === 'installing');
  if (anyInstalling && !statusPollTimer) {
    statusPollTimer = setInterval(() => {
      refreshBackends({ silent: true }).catch(() => {});
    }, 1500);
  } else if (!anyInstalling && statusPollTimer) {
    clearInterval(statusPollTimer);
    statusPollTimer = null;
  }
}

async function refreshBackends({ silent = false } = {}) {
  try {
    const res = await api('backend_install_status', { log_lines: 35 });
    backendStatuses = res.backends || [];
    sharedRuntimesDir = res.shared_runtimes_dir || '';
    const readyCount = backendStatuses.filter((b) => b.state === 'ready').length;
    const installingCount = backendStatuses.filter((b) => b.state === 'installing').length;
    const pill = $('rt-pill');
    if (pill) {
      if (installingCount > 0) {
        pill.textContent = `Backends: ${readyCount}/${backendStatuses.length} Ready · ${installingCount} Installing…`;
        pill.className = 'pill pill-accent';
      } else if (readyCount > 0) {
        pill.textContent = `Backends: ${readyCount}/${backendStatuses.length} Ready`;
        pill.className = 'pill pill-ready';
      } else {
        pill.textContent = `Backends: 0/${backendStatuses.length} Installed`;
        pill.className = 'pill';
      }
    }
    const spEl = $('rt-shared-path');
    if (spEl) {
      spEl.textContent = sharedRuntimesDir
        ? `Built-in Native MIT 3D engines ready · Portable runtimes root: ${sharedRuntimesDir}`
        : 'Built-in Native MIT 3D engines ready';
    }
    renderBackendsPanel();
    scheduleStatusPolling();
  } catch (e) {
    if (!silent) banner(e.message, true);
  }
}

async function triggerRockoRender({
  width = 1280,
  height = 720,
  samples = 1,
  passMode = 'beauty',
  turntableFrames = 1,
  sourceMode = 'selected',
  customPath = '',
} = {}) {
  const payload = { width, height, samples, pass_mode: passMode, turntable_frames: turntableFrames };
  if (sourceMode === 'path') {
    if (!customPath) throw new Error('Enter a mesh path (data/inbox/..., data/procedural/..., or data/assets/.../model.glb).');
    payload.relative_path = customPath;
  } else if (sourceMode === 'cube' || sourceMode === 'pyramid' || sourceMode === 'valkyrie_drone') {
    payload.shape = sourceMode;
    payload.size = 2;
  } else if (selected && selected.status === 'ready') {
    payload.relative_path = `data/assets/${selected.id}/model.glb`;
  } else {
    payload.shape = 'valkyrie_drone';
    payload.size = 2;
  }
  const result = await api('rocko_render_execute', payload, { timeoutMs: 320000 });
  const outEl = $('rocko-render-out');
  if (outEl) outEl.textContent = JSON.stringify(result, null, 2);
  banner(
    `Rocko 3D rendered ${result.relative_path} (${result.width}x${result.height}, ${result.pass_mode}, ${result.bytes.toLocaleString()} bytes, renderer: ${result.renderer_used}).`
  );
  setDrawerNotice(
    `Rendered ${result.relative_path} (${result.width}x${result.height}, ${result.pass_mode}, ${result.bytes.toLocaleString()} bytes, ${result.renderer_used}).`
  );
  return result;
}

async function refresh({ preserveDirty = false } = {}) {
  const [aR] = await Promise.all([api('asset_list'), refreshBackends({ silent: true })]);
  assets = aR.assets || [];

  // Preserve current selection or auto-select the top showcase/ready asset
  if (selected) {
    const updated = assets.find((a) => a.id === selected.id);
    if (updated) {
      selected = updated;
      if (!(preserveDirty && inspectorDirty)) {
        syncInspectorFields(selected, { force: !preserveDirty });
      }
    }
  }
  if (!selected && !(preserveDirty && inspectorDirty) && assets.length > 0) {
    selected = assets.find((a) => a.status === 'ready') || assets[0];
    syncInspectorFields(selected, { force: !preserveDirty });
  }
  renderAssets();

  if (selected && selected.status === 'ready') {
    const nextKey = `${selected.id}:${selected.revision}:${selected.status}`;
    if (loadedAssetKey !== nextKey) {
      await loadPreviewMesh({ silent: true, resetCamera: loadedAssetId !== selected.id });
    }
  }
}

function renderMeshBudget(report) {
  const pill = $('budget-tier-pill');
  const kpisEl = $('budget-kpis');
  const tiersEl = $('budget-tiers');
  const lodsEl = $('budget-lods');
  const adviceEl = $('budget-advice');
  if (!kpisEl || !tiersEl || !lodsEl || !adviceEl) return;

  const tierLabels = {
    mobile_web: 'FITS MOBILE WEB (<=15K)',
    desktop_webgpu: 'FITS DESKTOP WEBGPU (<=80K)',
    hero_prop: 'FITS HERO PROP (<=200K)',
    exceeds_hero_prop: 'EXCEEDS HERO PROP (>200K)',
  };
  if (pill) {
    const rec = report.recommended_tier || 'exceeds_hero_prop';
    pill.textContent = tierLabels[rec] || rec;
    pill.className =
      rec === 'mobile_web' || rec === 'desktop_webgpu'
        ? 'pill pill-ready'
        : rec === 'hero_prop'
          ? 'pill pill-warn'
          : 'pill pill-danger';
  }

  const ext = Array.isArray(report.extents) ? report.extents : [0, 0, 0];
  const extText = `${Number(ext[0]).toFixed(2)} × ${Number(ext[1]).toFixed(2)} × ${Number(ext[2]).toFixed(2)}`;
  const topoText = report.topology_analyzed
    ? `${(report.degenerate_faces || 0).toLocaleString()} deg · ${(report.nonmanifold_edges || 0).toLocaleString()} NM`
    : 'Header-only';

  const kpiRows = [
    ['Format / Size', `${String(report.source?.format || '').toUpperCase()} · ${((report.source?.bytes || 0) / 1024).toFixed(1)} KB`],
    ['Triangles', (report.triangle_count || 0).toLocaleString()],
    ['Vertices', (report.vertex_count || 0).toLocaleString()],
    ['Normals / UVs', `${(report.normal_count || 0).toLocaleString()} / ${(report.uv_count || 0).toLocaleString()}`],
    ['AABB Extents', `${extText} (diag ${Number(report.diagonal || 0).toFixed(2)})`],
    ['Topology Hints', topoText],
  ];

  const kpiNodes = kpiRows.map(([k, v]) => {
    const card = document.createElement('div');
    card.className = 'budget-kpi';
    const lbl = document.createElement('span');
    lbl.className = 'budget-kpi-label';
    lbl.textContent = k;
    const val = document.createElement('span');
    val.className = 'budget-kpi-val';
    val.textContent = v;
    card.append(lbl, val);
    return card;
  });
  kpisEl.replaceChildren(...kpiNodes);

  const tierNodes = (report.budgets || []).map((b) => {
    const card = document.createElement('div');
    card.className = `budget-tier-card status-${b.status || 'pass'}`;

    const head = document.createElement('div');
    head.className = 'budget-tier-head';
    const name = document.createElement('span');
    name.textContent = `${b.label} (<= ${(b.max_triangles || 0).toLocaleString()})`;
    const badge = document.createElement('span');
    badge.className =
      b.status === 'pass'
        ? 'pill pill-ready'
        : b.status === 'warn'
          ? 'pill pill-warn'
          : 'pill pill-danger';
    badge.textContent =
      b.status === 'pass' ? 'PASS' : b.status === 'warn' ? 'TIGHT' : `OVER +${(b.over_by_triangles || 0).toLocaleString()}`;
    head.append(name, badge);

    const prog = document.createElement('progress');
    prog.className = 'budget-progress';
    prog.max = 100;
    prog.value = Math.min(100, Math.round(Number(b.utilization_pct) || 0));

    const meta = document.createElement('div');
    meta.className = 'budget-tier-meta';
    const uSpan = document.createElement('span');
    uSpan.textContent = `${Number(b.utilization_pct || 0).toFixed(1)}% utilized`;
    const rSpan = document.createElement('span');
    rSpan.textContent = b.within_budget ? 'Within budget' : `Decimate ${Number(b.reduction_pct_needed || 0).toFixed(1)}%`;
    meta.append(uSpan, rSpan);

    card.append(head, prog, meta);
    return card;
  });
  tiersEl.replaceChildren(...tierNodes);

  const lodNodes = (report.lod_targets || []).map((l) => {
    const chip = document.createElement('span');
    chip.className = 'pill pill-accent';
    chip.textContent = `${l.level}: ${(l.target_triangles || 0).toLocaleString()} tris (-${Number(l.reduction_pct || 0).toFixed(0)}%)`;
    chip.title = l.use_case || '';
    return chip;
  });
  lodsEl.replaceChildren(...lodNodes);

  const adviceNodes = (report.lod_advice || []).map((line) => {
    const li = document.createElement('li');
    li.className = 'budget-advice-item';
    li.textContent = line;
    return li;
  });
  adviceEl.replaceChildren(...adviceNodes);
}

function renderMeshBudgetMessage(msg, isError = false) {
  for (const id of ['budget-kpis', 'budget-tiers', 'budget-lods']) {
    $(id)?.replaceChildren();
  }
  const pill = $('budget-tier-pill');
  const adviceEl = $('budget-advice');
  if (pill) {
    pill.textContent = isError ? 'ANALYSIS ERROR' : 'READY';
    pill.className = isError ? 'pill pill-danger' : 'pill';
  }
  if (adviceEl) {
    const li = document.createElement('li');
    li.className = 'budget-advice-item';
    li.textContent = msg;
    adviceEl.replaceChildren(li);
  }
}

async function analyzeMeshBudget({ sourceMode = 'selected', meshPath = '', silent = false } = {}) {
  const payload = {};
  if (sourceMode === 'selected') {
    if (!selected || selected.status !== 'ready') {
      if (!silent) {
        renderMeshBudgetMessage('Select a generated/ready asset or switch Source to a mesh file path.', true);
      }
      return null;
    }
    payload.asset_id = selected.id;
  } else if (sourceMode === 'relative_path') {
    if (!meshPath) {
      if (!silent) renderMeshBudgetMessage('Enter an app-relative or workspace-relative .stl/.obj/.gltf/.glb path.', true);
      return null;
    }
    payload.relative_path = meshPath;
  } else {
    if (!meshPath) {
      if (!silent) renderMeshBudgetMessage('Enter a safe local path off C: (.stl/.obj/.gltf/.glb).', true);
      return null;
    }
    payload.path = meshPath;
  }
  const report = await api('mesh_budget_analyze', payload);
  renderMeshBudget(report);
  if (!silent) {
    banner(
      `Mesh budget (${report.source.format}): ${report.triangle_count.toLocaleString()} tris, ` +
      `recommended tier ${report.recommended_tier}.`
    );
  }
  return report;
}

function renderBackendsPanel() {
  const box = $('rt-box');
  if (!box) return;
  box.replaceChildren();
  if (!backendStatuses.length) {
    const n = document.createElement('div');
    n.className = 'notice notice-flush';
    n.textContent = 'Loading 3D backend statuses…';
    box.appendChild(n);
    return;
  }

  for (const b of backendStatuses) {
    const card = document.createElement('div');
    card.className = `backend-card is-${b.state || 'not_installed'}`;

    const head = document.createElement('div');
    head.className = 'backend-head';

    const titleWrap = document.createElement('div');
    titleWrap.className = 'backend-title';
    const nameEl = document.createElement('span');
    nameEl.textContent = b.display_name || b.backend;
    titleWrap.appendChild(nameEl);

    const repoBadge = document.createElement('span');
    repoBadge.className = 'pill';
    repoBadge.textContent = b.repo || b.backend;
    titleWrap.appendChild(repoBadge);

    if (b.native) {
      const nativePill = document.createElement('span');
      nativePill.className = 'pill pill-accent';
      nativePill.textContent = 'NATIVE MIT';
      titleWrap.appendChild(nativePill);
    } else if (b.shared_runtime) {
      const sharedPill = document.createElement('span');
      sharedPill.className = 'pill pill-accent';
      sharedPill.textContent = 'SHARED';
      titleWrap.appendChild(sharedPill);
    }

    const statusBadge = document.createElement('span');
    if (b.state === 'ready') {
      statusBadge.className = 'pill pill-ready';
      statusBadge.textContent = 'READY';
    } else if (b.state === 'installing') {
      statusBadge.className = 'pill pill-accent';
      statusBadge.textContent = `INSTALLING · ${(b.phase || 'working').toUpperCase()}`;
    } else if (b.state === 'failed') {
      statusBadge.className = 'pill pill-danger';
      statusBadge.textContent = 'FAILED';
    } else {
      statusBadge.className = 'pill';
      statusBadge.textContent = 'NOT INSTALLED';
    }

    head.append(titleWrap, statusBadge);
    card.appendChild(head);

    const metaEl = document.createElement('div');
    metaEl.className = 'backend-meta';
    metaEl.textContent = `${b.role || ''} · License: ${b.license || 'See upstream'}`;
    card.appendChild(metaEl);

    if (b.regional_notice) {
      const reg = document.createElement('div');
      reg.className = 'backend-regional';
      reg.textContent = b.regional_notice;
      card.appendChild(reg);
    }

    const actions = document.createElement('div');
    actions.className = 'row';

    if (b.native) {
      if (b.backend === 'rocko_renderer') {
        const btnRender = document.createElement('button');
        btnRender.type = 'button';
        btnRender.className = 'btn btn-xs btn-primary';
        btnRender.textContent = 'Render 3D PNG';
        btnRender.addEventListener('click', async () => {
          btnRender.disabled = true;
          setDrawerNotice('Rendering with Rocko Native 3D Renderer…');
          try {
            await triggerRockoRender();
          } catch (err) {
            setDrawerNotice(err.message, true);
          } finally {
            btnRender.disabled = false;
          }
        });
        actions.appendChild(btnRender);
      } else if (b.backend === 'rocko_viewport') {
        const btnStage = document.createElement('button');
        btnStage.type = 'button';
        btnStage.className = 'btn btn-xs btn-primary';
        btnStage.textContent = 'Stage Native 3D Viewer';
        btnStage.addEventListener('click', async () => {
          btnStage.disabled = true;
          setDrawerNotice('Staging GLB in Rocko Native 3D Viewport…');
          try {
            const payload = { backend: 'rocko_viewport', timeout_seconds: 60 };
            if (selected && selected.status === 'ready') {
              payload.input_path = `data/assets/${selected.id}/model.glb`;
            }
            const res = await api('backend_run', payload, { timeoutMs: 120000 });
            setDrawerNotice(`Staged Rocko Native 3D Viewport at ${res.output_dir}. ${res.stdout || ''}`);
            banner(`Staged Rocko Native 3D Viewport at ${res.output_dir}.`);
          } catch (err) {
            setDrawerNotice(err.message, true);
          } finally {
            btnStage.disabled = false;
          }
        });
        actions.appendChild(btnStage);
      }
    } else {
      const licLabel = document.createElement('label');
      licLabel.className = 'backend-check';
      const licCb = document.createElement('input');
      licCb.type = 'checkbox';
      licCb.checked = Boolean(licenseAcceptedMap.get(b.backend) || b.state === 'ready');
      licCb.addEventListener('change', () => {
        licenseAcceptedMap.set(b.backend, licCb.checked);
      });
      const licSpan = document.createElement('span');
      licSpan.textContent = `I accept ${b.license || 'upstream'} license terms${b.regional_notice ? ' & regional eligibility' : ''}.`;
      licLabel.append(licCb, licSpan);
      card.appendChild(licLabel);

      let torchCb = null;
      if (b.gpu) {
        const tLabel = document.createElement('label');
        tLabel.className = 'backend-check';
        torchCb = document.createElement('input');
        torchCb.type = 'checkbox';
        torchCb.checked = reuseTorchMap.has(b.backend) ? reuseTorchMap.get(b.backend) : true;
        torchCb.addEventListener('change', () => {
          reuseTorchMap.set(b.backend, torchCb.checked);
        });
        const tSpan = document.createElement('span');
        tSpan.textContent = 'Reuse system PyTorch (--system-site-packages)';
        tLabel.append(torchCb, tSpan);
        card.appendChild(tLabel);
      }

      const btnInstall = document.createElement('button');
      btnInstall.type = 'button';
      btnInstall.className = b.state === 'ready' ? 'btn btn-xs' : 'btn btn-xs btn-primary';
      btnInstall.textContent =
        b.state === 'installing' ? 'Installing…' : b.state === 'ready' ? 'Reinstall' : 'Install';
      btnInstall.disabled = b.state === 'installing';
      btnInstall.addEventListener('click', async () => {
        const accepted = Boolean(licCb.checked);
        licenseAcceptedMap.set(b.backend, accepted);
        btnInstall.disabled = true;
        setDrawerNotice(`Starting install for ${b.display_name || b.backend}…`);
        try {
          const res = await api('backend_install', {
            backend: b.backend,
            accept_license: accepted,
            reuse_system_torch: torchCb ? Boolean(torchCb.checked) : false,
            force: b.state === 'ready' || b.state === 'failed',
            background: true,
          }, { timeoutMs: 300000 });
          setDrawerNotice(
            `${b.display_name || b.backend}: ${res.state} (${res.phase || 'active'})${res.pid ? ` · pid ${res.pid}` : ''}.`
          );
          await refreshBackends({ silent: true });
        } catch (err) {
          setDrawerNotice(err.message, true);
          btnInstall.disabled = false;
        }
      });
      actions.appendChild(btnInstall);

      const btnRemove = document.createElement('button');
      btnRemove.type = 'button';
      btnRemove.className = 'btn btn-xs btn-danger';
      btnRemove.textContent = 'Remove';
      btnRemove.disabled = b.state === 'not_installed' || b.state === 'installing';
      btnRemove.addEventListener('click', async () => {
        btnRemove.disabled = true;
        setDrawerNotice(`Removing ${b.display_name || b.backend}…`);
        try {
          const res = await api('backend_remove', { backend: b.backend });
          setDrawerNotice(
            `Removed ${b.display_name || b.backend}.${res.warning ? ' ' + res.warning : ''}`
          );
          await refreshBackends({ silent: true });
        } catch (err) {
          setDrawerNotice(err.message, true);
          await refreshBackends({ silent: true });
        }
      });
      actions.appendChild(btnRemove);
    }

    card.appendChild(actions);

    if (b.installed_path || b.notes || b.error_message) {
      const pInfo = document.createElement('div');
      pInfo.className = 'backend-path';
      const parts = [];
      if (b.installed_path) parts.push(`Path: ${b.installed_path}`);
      if (b.version) parts.push(`Rev: ${b.version.slice(0, 12)}`);
      if (b.notes) parts.push(b.notes);
      if (b.error_message) parts.push(`Error: ${b.error_message}`);
      pInfo.textContent = parts.join(' · ');
      card.appendChild(pInfo);
    }

    if (b.log_tail) {
      const pre = document.createElement('pre');
      pre.className = 'backend-log';
      pre.textContent = b.log_tail;
      card.appendChild(pre);
    }

    box.appendChild(card);
  }
}

function renderAssets() {
  const box = $('asset-list');
  box.replaceChildren();
  if (!assets.length) {
    const d = document.createElement('div');
    d.className = 'empty-hint';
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
      inspectorDirty = false;
      syncInspectorFields(a, { force: true });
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

for (const fieldId of INSPECTOR_FIELD_IDS) {
  const fieldEl = $(fieldId);
  if (!fieldEl) continue;
  const markDirty = () => { inspectorDirty = true; };
  fieldEl.addEventListener('input', markDirty);
  fieldEl.addEventListener('change', markDirty);
}

$('btn-load-mesh').addEventListener('click', () => loadPreviewMesh({ silent: false, resetCamera: true }));
$('btn-refresh').addEventListener('click', () => {
  inspectorDirty = false;
  refresh().catch((e) => banner(e.message, true));
});
$('btn-runtime').addEventListener('click', () => {
  $('drawer-rt').hidden = false;
  refreshBackends().catch((e) => setDrawerNotice(e.message, true));
});
$('btn-rt-refresh').addEventListener('click', () => refreshBackends().catch((e) => setDrawerNotice(e.message, true)));
$('close-rt').addEventListener('click', () => { $('drawer-rt').hidden = true; });
$('btn-render-quick').addEventListener('click', async () => {
  const btn = $('btn-render-quick');
  btn.disabled = true;
  try {
    await triggerRockoRender();
  } catch (e) {
    banner(e.message, true);
  } finally {
    btn.disabled = false;
  }
});
$('btn-new').addEventListener('click', () => {
  selected = null;
  inspectorDirty = true;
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
    inspectorDirty = false;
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
  onState: () => refresh({ preserveDirty: true }).catch(() => {}),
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
    if (tool === 'mesh_budget_analyze') {
      const mode = payload.source_mode || 'selected';
      const customPath = (payload.mesh_path || '').trim();
      button.disabled = true;
      try {
        await analyzeMeshBudget({ sourceMode: mode, meshPath: customPath, silent: false });
      } catch (error) {
        renderMeshBudgetMessage(error.message, true);
        banner(error.message, true);
      } finally {
        button.disabled = false;
      }
      return;
    }
    if (tool === 'rocko_render_execute') {
      const mode = payload.source_mode || 'selected';
      const customPath = (payload.relative_path || '').trim();
      const passMode = payload.pass_mode || 'beauty';
      const turntableFrames = payload.turntable_frames || 1;
      delete payload.source_mode;
      delete payload.relative_path;
      button.disabled = true;
      output.textContent = 'Rendering with Rocko Native 3D Renderer…';
      try {
        await triggerRockoRender({
          width: payload.width || 1280,
          height: payload.height || 720,
          samples: payload.samples || 1,
          passMode,
          turntableFrames,
          sourceMode: mode,
          customPath,
        });
      } catch (error) {
        output.textContent = error.message;
        banner(error.message, true);
      } finally {
        button.disabled = false;
      }
      return;
    }
    if (tool === 'backend_run') {
      if (!payload.input_path?.trim()) delete payload.input_path;
      else payload.input_path = payload.input_path.trim();
      if (!payload.prompt?.trim()) delete payload.prompt;
      else payload.prompt = payload.prompt.trim();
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
      const opts = tool === 'backend_run'
        ? { timeoutMs: Math.max(120000, ((Number(payload.timeout_seconds) || 300) + 30) * 1000) }
        : {};
      const result = await api(tool, payload, opts);
      if (tool === 'procedural_3d_generate' && result.relative_path) {
        if (result.format === 'obj') {
          $('repair-path').value = result.relative_path;
          if ($('render-mesh-path')) $('render-mesh-path').value = result.relative_path;
        }
        if ($('budget-mesh-path')) $('budget-mesh-path').value = result.relative_path;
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
