import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT = path.resolve(__dirname, '..');
const UI_DIR = path.join(ROOT, 'ui');
const MANIFEST_PATH = path.join(ROOT, 'rocko-app.json');
const PACKS_PATH = path.join(ROOT, 'rocko-packs.json');

describe('Rocko 3D Studio v0.7.0 manifest, Pro UI & live-sync contract', () => {
  it('rocko-app.json is valid, compact 1-tool-per-line, <= 60,000 B, zero pip bloat, dynamic GPU', () => {
    const raw = fs.readFileSync(MANIFEST_PATH, 'utf8');
    const bytes = Buffer.byteLength(raw, 'utf8');
    assert.ok(bytes <= 60000, `Manifest exceeds 60,000 B budget: ${bytes} bytes`);

    const manifest = JSON.parse(raw);
    assert.equal(manifest.app_id, 'rocko-3d-studio');
    assert.equal(manifest.version, '0.7.0');
    assert.deepEqual(manifest.python.requirements, []);
    assert.equal(manifest.resources.gpu, false);
    assert.equal(manifest.tools.length, 27);

    // Compact 1 tool per line check
    const toolLines = raw.split(/\r?\n/).filter((ln) => ln.startsWith('{"name":'));
    assert.equal(toolLines.length, manifest.tools.length, 'Expected 1 compact JSON tool per line');

    const lower = raw.toLowerCase();
    assert.ok(!lower.includes('nkieswetter/ashen-engine'), 'Manifest must not reference nkieswetter/ashen-engine');
    assert.ok(!lower.includes('georgevibing/raysynapse'), 'Manifest must not reference georgevibing/raysynapse');
    assert.ok(!lower.includes('pyyaml'), 'Manifest must not include unused PyYAML');

    const toolNames = new Set(manifest.tools.map((t) => t.name));
    for (const expected of [
      'rocko_render_execute',
      'ashen_render_execute',
      'backend_install_status',
      'backend_run',
      'mesh_budget_analyze',
      'rig_plan',
      'mesh_repair',
      'mesh_process',
      'uv_unwrap',
      'texture_bake',
      'rig_execute',
      'animation_retarget',
      'lod_generate',
      'scene_export',
    ]) {
      assert.ok(toolNames.has(expected), `Missing tool ${expected}`);
    }

    // rocko-packs.json exists and is valid JSON
    const packsDoc = JSON.parse(fs.readFileSync(PACKS_PATH, 'utf8'));
    assert.equal(packsDoc.schema_version, 1);
    assert.equal(packsDoc.host_app_id, 'rocko-3d-studio');
    assert.ok(Array.isArray(packsDoc.packs) && packsDoc.packs.length >= 10);
  });

  it('ui/index.html enforces strict CSP with zero inline scripts/styles/handlers and includes Pro Studio panels', () => {
    const html = fs.readFileSync(path.join(UI_DIR, 'index.html'), 'utf8');
    assert.match(html, /http-equiv="Content-Security-Policy"/i);
    assert.ok(html.includes("default-src 'none'"));
    assert.ok(html.includes("script-src 'self'"));
    assert.ok(html.includes("style-src 'self'"));
    assert.ok(html.includes("connect-src 'none'"));
    assert.ok(!html.includes('unsafe-inline'), 'CSP must not allow unsafe-inline');
    assert.ok(!html.includes('unsafe-eval'), 'CSP must not allow unsafe-eval');
    assert.doesNotMatch(html, /<style[\s>]/i, 'No inline <style> blocks allowed');
    assert.doesNotMatch(html, /\sstyle\s*=/i, 'No inline style="" attributes allowed');
    assert.doesNotMatch(html, /\son[a-z]+\s*=/i, 'No inline on*= event handlers allowed');
    assert.doesNotMatch(html, /<script(?![^>]*\bsrc=)[^>]*>/i, 'No inline <script> blocks allowed');
    assert.doesNotMatch(html, /https?:\/\//i, 'No remote CDN URLs allowed in ui/index.html');

    const lower = html.toLowerCase();
    assert.ok(!lower.includes('nkieswetter'), 'UI must not reference nkieswetter');
    assert.ok(!lower.includes('georgevibing'), 'UI must not reference georgevibing');
    assert.ok(!lower.includes('ashen'), 'UI must not reference removed Ashen engine');
    assert.ok(!lower.includes('raysynapse'), 'UI must not reference removed RaySynapse viewer');
    assert.ok(html.includes('v0.7.0'), 'UI header should display v0.7.0');

    // Pro UI panels present
    for (const id of [
      'scene-hierarchy',
      'transform-panel',
      'material-inspector',
      'uv-canvas',
      'rig-weights-list',
      'anim-scrub',
      'lod-compare-bars',
      'scene-export-form',
      'drawer-rt',
    ]) {
      assert.ok(html.includes(`id="${id}"`), `Missing Pro UI panel id="${id}"`);
    }
  });

  it('all ui/*.js files pass node --check syntax validation', () => {
    const jsFiles = fs.readdirSync(UI_DIR).filter((f) => f.endsWith('.js'));
    assert.ok(jsFiles.length >= 4, 'Expected app.js, bridge.js, live_sync.js, viewport3d.js');
    for (const file of jsFiles) {
      execFileSync(process.execPath, ['--check', path.join(UI_DIR, file)], { stdio: 'pipe' });
    }
  });

  it('ui/app.js implements document.hasFocus() non-sticky coalesced live sync and safe DOM rendering', () => {
    const appJs = fs.readFileSync(path.join(UI_DIR, 'app.js'), 'utf8');
    assert.ok(appJs.includes('document.hasFocus'), 'app.js must check document.hasFocus()');
    assert.ok(appJs.includes('createLiveSyncController'), 'app.js must use coalesced live sync controller');
    assert.ok(appJs.includes('onState: () => liveSync.notify()'));
    assert.ok(appJs.includes('loadedAssetKey'));
    assert.ok(appJs.includes('inspectorDirty'));
    assert.ok(!appJs.includes('innerHTML'), 'Must not use innerHTML');
    assert.ok(!appJs.includes('.style.'), 'Must not mutate .style directly under strict CSP');
    assert.ok(!appJs.toLowerCase().includes('ashen'), 'app.js must not reference legacy Ashen engine');
    assert.ok(!appJs.toLowerCase().includes('raysynapse'), 'app.js must not reference legacy RaySynapse viewer');
  });

  it('test_canvas_live_sync: unfocused editable controls never block sync, bursts coalesce, dirty foreground edits survive', async () => {
    const liveMod = await import(pathToFileURL(path.join(UI_DIR, 'live_sync.js')).href);
    assert.equal(typeof liveMod.createLiveSyncController, 'function');

    const calls = [];
    let focused = false;
    let dirty = false;
    const fakeInput = { tagName: 'INPUT', disabled: false, readOnly: false };
    const winListeners = new Map();
    const docListeners = new Map();
    const fakeDoc = {
      activeElement: fakeInput,
      visibilityState: 'visible',
      hasFocus: () => focused,
      addEventListener: (ev, fn) => docListeners.set(ev, fn),
      removeEventListener: (ev) => docListeners.delete(ev),
    };
    const fakeWin = {
      addEventListener: (ev, fn) => winListeners.set(ev, fn),
      removeEventListener: (ev) => winListeners.delete(ev),
    };

    const ctrl = liveMod.createLiveSyncController({
      doc: fakeDoc,
      win: fakeWin,
      syncFn: async (opts) => {
        calls.push(opts);
      },
      isDirtyFn: () => dirty,
      debounceMs: 15,
    });

    try {
      // 1. Document unfocused while activeElement is an <input> -> NOT considered actively editing, sync proceeds!
      assert.equal(ctrl.hasActiveFocusedEditor(), false);
      for (let i = 0; i < 12; i += 1) ctrl.notify();
      await new Promise((r) => setTimeout(r, 60));
      assert.equal(calls.length, 1, '12 rapid burst notifications must coalesce into 1 sync');
      assert.equal(calls[0].preserveDirty, false, 'Unfocused non-dirty input must not preserveDirty/block');

      // 2. Document focused + active <input> + dirty foreground edit -> sync still runs with preserveDirty: true
      focused = true;
      dirty = true;
      assert.equal(ctrl.hasActiveFocusedEditor(), true);
      ctrl.notify();
      ctrl.notify();
      await new Promise((r) => setTimeout(r, 60));
      assert.equal(calls.length, 2);
      assert.equal(calls[1].preserveDirty, true, 'Dirty foreground edit must survive live sync');

      // 3. Blur flushes a pending sync cleanly
      focused = false;
      dirty = false;
      ctrl.notify();
      winListeners.get('blur')?.();
      await new Promise((r) => setTimeout(r, 30));
      assert.equal(calls.length, 3);
      assert.equal(calls[2].preserveDirty, false);
    } finally {
      ctrl.dispose();
    }
  });

  it('ui/bridge.js dispatches host.init and host.state.changed to onInit/onState cleanly', async () => {
    const bridgeMod = await import(pathToFileURL(path.join(UI_DIR, 'bridge.js')).href);
    assert.equal(typeof bridgeMod.connect, 'function');

    const listeners = new Map();
    const posted = [];
    const parentRef = { postMessage: (msg) => posted.push(msg) };
    const fakeWin = {
      parent: parentRef,
      innerWidth: 1280,
      innerHeight: 800,
      document: {
        documentElement: { dataset: {}, clientWidth: 1280, clientHeight: 800 },
        body: { dataset: {} },
        getElementById: () => null,
      },
      addEventListener: (ev, fn) => listeners.set(ev, fn),
      removeEventListener: (ev) => listeners.delete(ev),
    };

    let initPayload = null;
    let statePayload = null;
    const client = bridgeMod.connect(
      'rocko-3d-studio',
      {
        onInit: (p) => { initPayload = p; },
        onState: (p) => { statePayload = p; },
      },
      { win: fakeWin, readyIntervalMs: 50000 },
    );

    try {
      assert.equal(posted.length, 1);
      assert.equal(posted[0].type, 'app.ready');

      const onMsg = listeners.get('message');
      assert.equal(typeof onMsg, 'function');

      onMsg({
        source: parentRef,
        data: {
          protocol: 'rocko-app-bridge',
          version: 1,
          type: 'host.init',
          app_id: 'rocko-3d-studio',
          session_nonce: 'nonce-abc',
          theme: 'dark',
          density: 'normal',
          state_revision: 1,
          initial_state: { host_key: 'keep-me' },
        },
      });
      assert.ok(initPayload);
      assert.equal(initPayload.state_revision, 1);

      onMsg({
        source: parentRef,
        data: {
          protocol: 'rocko-app-bridge',
          version: 1,
          type: 'host.state.changed',
          app_id: 'rocko-3d-studio',
          session_nonce: 'nonce-abc',
          state_revision: 2,
          state: { host_key: 'keep-me' },
          tool: 'mesh_process',
        },
      });
      assert.ok(statePayload);
      assert.equal(statePayload.state_revision, 2);
      assert.equal(statePayload.tool, 'mesh_process');
    } finally {
      client.dispose();
    }
  });

  it('ui/viewport3d.js exports MATERIAL_PALETTE and StudioViewport3D cleanly', async () => {
    const vpMod = await import(pathToFileURL(path.join(UI_DIR, 'viewport3d.js')).href);
    assert.ok(Array.isArray(vpMod.MATERIAL_PALETTE));
    assert.equal(vpMod.MATERIAL_PALETTE.length, 5);
    assert.equal(typeof vpMod.StudioViewport3D, 'function');
    for (const mat of vpMod.MATERIAL_PALETTE) {
      assert.equal(typeof mat.name, 'string');
      assert.ok(Array.isArray(mat.color) && mat.color.length === 3);
      assert.equal(typeof mat.metallic, 'number');
      assert.equal(typeof mat.roughness, 'number');
    }
  });
});
