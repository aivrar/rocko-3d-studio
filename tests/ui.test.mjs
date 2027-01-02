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

describe('Rocko 3D Studio v0.5.0 manifest & UI contract', () => {
  it('rocko-app.json is valid, <= 64 KiB, zero pip bloat, and zero removed indie repo refs', () => {
    const raw = fs.readFileSync(MANIFEST_PATH, 'utf8');
    const bytes = Buffer.byteLength(raw, 'utf8');
    assert.ok(bytes <= 65536, `Manifest exceeds 64 KiB cap: ${bytes} bytes`);

    const manifest = JSON.parse(raw);
    assert.equal(manifest.app_id, 'rocko-3d-studio');
    assert.equal(manifest.version, '0.5.0');
    assert.deepEqual(manifest.python.requirements, []);

    const lower = raw.toLowerCase();
    assert.ok(!lower.includes('nkieswetter/ashen-engine'), 'Manifest must not reference nkieswetter/ashen-engine');
    assert.ok(!lower.includes('georgevibing/raysynapse'), 'Manifest must not reference georgevibing/raysynapse');
    assert.ok(!lower.includes('pyyaml'), 'Manifest must not include unused PyYAML');

    const toolNames = new Set(manifest.tools.map((t) => t.name));
    assert.ok(toolNames.has('rocko_render_execute'));
    assert.ok(toolNames.has('ashen_render_execute'));
    assert.ok(toolNames.has('backend_install_status'));
    assert.ok(toolNames.has('backend_run'));
    assert.ok(toolNames.has('mesh_budget_analyze'));
  });

  it('ui/index.html enforces strict CSP with zero inline scripts/styles/handlers and zero CDN URLs', () => {
    const html = fs.readFileSync(path.join(UI_DIR, 'index.html'), 'utf8');
    assert.match(html, /http-equiv="Content-Security-Policy"/i);
    assert.ok(html.includes("default-src 'none'"));
    assert.ok(html.includes("script-src 'self'"));
    assert.ok(html.includes("style-src 'self'"));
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
    assert.ok(html.includes('v0.5.0'), 'UI header should display v0.5.0');
    assert.ok(html.includes('rocko_renderer'));
    assert.ok(html.includes('rocko_viewport'));
  });

  it('all ui/*.js files pass node --check syntax validation', () => {
    const jsFiles = fs.readdirSync(UI_DIR).filter((f) => f.endsWith('.js'));
    assert.ok(jsFiles.length >= 3, 'Expected app.js, bridge.js, viewport3d.js');
    for (const file of jsFiles) {
      execFileSync(process.execPath, ['--check', path.join(UI_DIR, file)], { stdio: 'pipe' });
    }
  });

  it('ui/app.js implements live onState auto-sync, dirty guard, and safe DOM rendering', () => {
    const appJs = fs.readFileSync(path.join(UI_DIR, 'app.js'), 'utf8');
    assert.ok(appJs.includes('onState: () => refresh({ preserveDirty: true })'));
    assert.ok(appJs.includes('loadedAssetKey'));
    assert.ok(appJs.includes('inspectorDirty'));
    assert.ok(!appJs.includes('innerHTML'), 'Must not use innerHTML');
    assert.ok(!appJs.includes('.style.'), 'Must not mutate .style directly under strict CSP');
    assert.ok(!appJs.toLowerCase().includes('ashen'), 'app.js must not reference legacy Ashen engine');
    assert.ok(!appJs.toLowerCase().includes('raysynapse'), 'app.js must not reference legacy RaySynapse viewer');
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
          initial_state: { tri: { last: 'save' } },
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
          state: { tri: { last: 'render' } },
          tool: 'rocko_render_execute',
        },
      });
      assert.ok(statePayload);
      assert.equal(statePayload.state_revision, 2);
      assert.equal(statePayload.tool, 'rocko_render_execute');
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
