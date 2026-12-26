import { connect } from './bridge.js';

const APP_ID = 'rocko-3d-studio';
const $ = (id) => document.getElementById(id);

let host = null;
let assets = [];
let selected = null;
let yaw = 0.6;
let pitch = 0.4;
let spinning = true;
let dragging = false;
let lastX = 0;
let lastY = 0;

// Default demo octahedron mesh (replaced when a generated TRELLIS.2 mesh is loaded)
let meshPositions = new Float32Array([
  0, 1, 0,  1, 0, 0,  0, 0, 1,  -1, 0, 0,  0, 0, -1,  0, -1, 0,
]);
let meshIndices = new Uint32Array([
  0, 1, 2,  0, 2, 3,  0, 3, 4,  0, 4, 1,
  5, 2, 1,  5, 3, 2,  5, 4, 3,  5, 1, 4,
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

function drawMesh() {
  const cv = $('viewport');
  const ctx = cv.getContext('2d');
  const w = cv.width;
  const h = cv.height;
  ctx.fillStyle = '#0c0f14';
  ctx.fillRect(0, 0, w, h);

  const cy = Math.cos(yaw), sy = Math.sin(yaw);
  const cp = Math.cos(pitch), sp = Math.sin(pitch);
  const scale = Math.min(w, h) * 0.34;
  const cx = w / 2, cy2 = h / 2;

  const projected = [];
  for (let i = 0; i < meshPositions.length; i += 3) {
    const x = meshPositions[i], y = meshPositions[i + 1], z = meshPositions[i + 2];
    const x1 = x * cy - z * sy;
    const z1 = x * sy + z * cy;
    const y2 = y * cp - z1 * sp;
    const z2 = y * sp + z1 * cp + 3.2;
    const persp = 2.6 / Math.max(0.4, z2);
    projected.push([cx + x1 * scale * persp, cy2 - y2 * scale * persp, z2]);
  }

  ctx.strokeStyle = '#60a5fa';
  ctx.fillStyle = 'rgba(96, 165, 250, 0.14)';
  ctx.lineWidth = 1.25;

  const tris = [];
  for (let i = 0; i < meshIndices.length; i += 3) {
    const a = projected[meshIndices[i]];
    const b = projected[meshIndices[i + 1]];
    const c = projected[meshIndices[i + 2]];
    if (!a || !b || !c) continue;
    tris.push({ a, b, c, z: (a[2] + b[2] + c[2]) / 3 });
  }
  tris.sort((u, v) => v.z - u.z);
  for (const t of tris) {
    ctx.beginPath();
    ctx.moveTo(t.a[0], t.a[1]);
    ctx.lineTo(t.b[0], t.b[1]);
    ctx.lineTo(t.c[0], t.c[1]);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
  }
}

function animate() {
  if (spinning && !dragging) yaw += 0.01;
  drawMesh();
  requestAnimationFrame(animate);
}

async function loadPreviewMesh() {
  if (!selected) return banner('Select an asset first.', true);
  try {
    const fetchPart = async (part) => {
      const chunks = [];
      let off = 0;
      let total = 0;
      let vCount = 0, tCount = 0;
      while (true) {
        const r = await api('mesh_preview', { asset_id: selected.id, part, offset: off });
        const bytes = Uint8Array.from(atob(r.base64), (c) => c.charCodeAt(0));
        chunks.push(bytes);
        total += bytes.length;
        off = r.next_offset;
        vCount = r.vertex_count || vCount;
        tCount = r.triangle_count || tCount;
        if (r.done) break;
      }
      const merged = new Uint8Array(total);
      let p = 0;
      for (const ch of chunks) { merged.set(ch, p); p += ch.length; }
      return { buf: merged.buffer, vCount, tCount };
    };
    const pos = await fetchPart('positions');
    const idx = await fetchPart('indices');
    meshPositions = new Float32Array(pos.buf);
    meshIndices = new Uint32Array(idx.buf);
    $('mesh-stats').textContent = `${selected.name}: ${pos.vCount} verts · ${idx.tCount} tris`;
    banner(`Loaded preview mesh for ${selected.name}.`);
  } catch (e) {
    banner(e.message, true);
  }
}

async function refresh() {
  const [aR, rtR] = await Promise.all([api('asset_list'), api('runtime_status')]);
  assets = aR.assets || [];
  $('rt-pill').textContent = rtR.ready ? 'TRELLIS.2: Ready' : `TRELLIS.2: Optional (${(rtR.missing || []).length} missing)`;
  renderRt(rtR);
  renderAssets();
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
    d.textContent = 'No 3D assets yet. Create one below.';
    box.appendChild(d);
    return;
  }
  for (const a of assets) {
    const row = document.createElement('div');
    row.className = 'item' + (selected?.id === a.id ? ' selected' : '');
    const l = document.createElement('div');
    l.textContent = a.name;
    const b = document.createElement('span');
    b.className = 'pill';
    b.textContent = `${a.status} · r${a.revision}`;
    row.append(l, b);
    row.addEventListener('click', () => {
      selected = a;
      $('a-name').value = a.name;
      $('a-img').value = a.image_ref || '';
      renderAssets();
    });
    box.appendChild(row);
  }
}

const cv = $('viewport');
cv.addEventListener('pointerdown', (e) => { dragging = true; lastX = e.clientX; lastY = e.clientY; });
window.addEventListener('pointerup', () => { dragging = false; });
window.addEventListener('pointermove', (e) => {
  if (!dragging) return;
  yaw += (e.clientX - lastX) * 0.01;
  pitch = Math.max(-1.4, Math.min(1.4, pitch + (e.clientY - lastY) * 0.01));
  lastX = e.clientX;
  lastY = e.clientY;
});

$('btn-spin').addEventListener('click', () => { spinning = !spinning; $('btn-spin').textContent = `Spin: ${spinning ? 'On' : 'Off'}`; });
$('btn-load-mesh').addEventListener('click', loadPreviewMesh);
$('btn-refresh').addEventListener('click', () => refresh().catch((e) => banner(e.message, true)));
$('btn-runtime').addEventListener('click', () => { $('drawer-rt').hidden = false; });
$('close-rt').addEventListener('click', () => { $('drawer-rt').hidden = true; });
$('btn-new').addEventListener('click', () => { selected = null; $('a-name').value = ''; $('a-img').value = ''; renderAssets(); });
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
    banner(`Verified GLB: ${r.relative_path} (${r.bytes} bytes, sha256:${r.sha256.slice(0, 12)}…)`);
  } catch (e) {
    banner(e.message, true);
  }
});

requestAnimationFrame(animate);
host = connect(APP_ID, {
  onInit: () => refresh().catch((e) => banner(e.message, true)),
  onState: () => refresh().catch(() => {}),
});

for (const form of document.querySelectorAll('.factory form')) {
  form.addEventListener('submit', async event => {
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
        ? result.backends.map(pack => pack.name + ' · ' + pack.role + ' · ' +
            (pack.ready ? 'Files present' : 'Missing ' + pack.missing.join(', '))).join('\n')
        : JSON.stringify(result, null, 2);
    } catch (error) {
      output.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}
