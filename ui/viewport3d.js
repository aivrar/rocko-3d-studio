/**
 * Rocko 3D Studio — Pro Dark-Studio PBR 3D Viewport Engine.
 * Primary: Native WebGL2 Cook-Torrance GGX PBR + Studio Softbox IBL +
 *          Turntable Radial Floor Grid + Contact AO + Barycentric Wireframe + Normals.
 * Fallback: High-craft Canvas2D lit shaded studio renderer (zero external deps, 100% offline).
 */

export const MATERIAL_PALETTE = Object.freeze([
  { id: 0, name: 'Brushed Titanium', color: [0.73, 0.78, 0.85], hex: '#bac7d9', metallic: 0.86, roughness: 0.27, emissive: [0.0, 0.0, 0.0] },
  { id: 1, name: 'Obsidian Carbon', color: [0.13, 0.16, 0.21], hex: '#232a36', metallic: 0.22, roughness: 0.56, emissive: [0.0, 0.0, 0.0] },
  { id: 2, name: 'Anodized Cobalt', color: [0.16, 0.46, 0.88], hex: '#2975e0', metallic: 0.88, roughness: 0.23, emissive: [0.01, 0.04, 0.10] },
  { id: 3, name: 'Machined Gunmetal', color: [0.30, 0.35, 0.43], hex: '#4d596e', metallic: 0.82, roughness: 0.35, emissive: [0.0, 0.0, 0.0] },
  { id: 4, name: 'Cyan Optical Core', color: [0.18, 0.90, 1.00], hex: '#2ee6ff', metallic: 0.08, roughness: 0.12, emissive: [0.32, 1.25, 1.50] },
]);

const DEFAULT_MAT = {
  color: [0.68, 0.74, 0.82],
  metallic: 0.42,
  roughness: 0.34,
  emissive: [0.0, 0.0, 0.0],
};

function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

/* =========================================================================
 * Minimal 4x4 Matrix Math (Column-Major for WebGL)
 * ========================================================================= */

function mat4Perspective(fovRad, aspect, near, far) {
  const f = 1.0 / Math.tan(fovRad * 0.5);
  const nf = 1.0 / (near - far);
  const out = new Float32Array(16);
  out[0] = f / Math.max(0.01, aspect);
  out[5] = f;
  out[10] = (far + near) * nf;
  out[11] = -1.0;
  out[14] = 2.0 * far * near * nf;
  return out;
}

function mat4LookAt(eye, target, up) {
  let zx = eye[0] - target[0];
  let zy = eye[1] - target[1];
  let zz = eye[2] - target[2];
  let len = Math.hypot(zx, zy, zz) || 1;
  zx /= len; zy /= len; zz /= len;

  let xx = up[1] * zz - up[2] * zy;
  let xy = up[2] * zx - up[0] * zz;
  let xz = up[0] * zy - up[1] * zx;
  len = Math.hypot(xx, xy, xz) || 1;
  xx /= len; xy /= len; xz /= len;

  const yx = zy * xz - zz * xy;
  const yy = zz * xx - zx * xz;
  const yz = zx * xy - zy * xx;

  const out = new Float32Array(16);
  out[0] = xx; out[1] = yx; out[2] = zx; out[3] = 0;
  out[4] = xy; out[5] = yy; out[6] = zy; out[7] = 0;
  out[8] = xz; out[9] = yz; out[10] = zz; out[11] = 0;
  out[12] = -(xx * eye[0] + xy * eye[1] + xz * eye[2]);
  out[13] = -(yx * eye[0] + yy * eye[1] + yz * eye[2]);
  out[14] = -(zx * eye[0] + zy * eye[1] + zz * eye[2]);
  out[15] = 1;
  return out;
}

function mat4Mul(a, b) {
  const out = new Float32Array(16);
  for (let c = 0; c < 4; c += 1) {
    const b0 = b[c * 4], b1 = b[c * 4 + 1], b2 = b[c * 4 + 2], b3 = b[c * 4 + 3];
    out[c * 4]     = a[0] * b0 + a[4] * b1 + a[8] * b2 + a[12] * b3;
    out[c * 4 + 1] = a[1] * b0 + a[5] * b1 + a[9] * b2 + a[13] * b3;
    out[c * 4 + 2] = a[2] * b0 + a[6] * b1 + a[10] * b2 + a[14] * b3;
    out[c * 4 + 3] = a[3] * b0 + a[7] * b1 + a[11] * b2 + a[15] * b3;
  }
  return out;
}

/* =========================================================================
 * Geometry Prep: Center/Normalize, Crease-Split Normals, Cavity AO, Barycentrics
 * ========================================================================= */

function prepareGeometry(rawPositions, rawIndices, rawMaterials) {
  const vCount = Math.floor((rawPositions?.length || 0) / 3);
  const tCount = Math.floor((rawIndices?.length || 0) / 3);
  if (vCount === 0 || tCount === 0) {
    return null;
  }

  // Compute raw bounds
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  for (let i = 0; i < vCount; i += 1) {
    const x = rawPositions[i * 3];
    const y = rawPositions[i * 3 + 1];
    const z = rawPositions[i * 3 + 2];
    if (x < minX) minX = x; if (x > maxX) maxX = x;
    if (y < minY) minY = y; if (y > maxY) maxY = y;
    if (z < minZ) minZ = z; if (z > maxZ) maxZ = z;
  }
  const cx = (minX + maxX) * 0.5;
  const cy = (minY + maxY) * 0.5;
  const cz = (minZ + maxZ) * 0.5;
  const dx = maxX - minX, dy = maxY - minY, dz = maxZ - minZ;
  const maxExtent = Math.max(dx, dy, dz, 1e-5);
  const normScale = 1.65 / maxExtent; // fits nicely in [-0.825, +0.825]

  const normPos = new Float32Array(vCount * 3);
  let nMinX = Infinity, nMaxX = -Infinity;
  let nMinY = Infinity, nMaxY = -Infinity;
  let nMinZ = Infinity, nMaxZ = -Infinity;
  for (let i = 0; i < vCount; i += 1) {
    const x = (rawPositions[i * 3] - cx) * normScale;
    const y = (rawPositions[i * 3 + 1] - cy) * normScale;
    const z = (rawPositions[i * 3 + 2] - cz) * normScale;
    normPos[i * 3] = x;
    normPos[i * 3 + 1] = y;
    normPos[i * 3 + 2] = z;
    if (x < nMinX) nMinX = x; if (x > nMaxX) nMaxX = x;
    if (y < nMinY) nMinY = y; if (y > nMaxY) nMaxY = y;
    if (z < nMinZ) nMinZ = z; if (z > nMaxZ) nMaxZ = z;
  }

  // Face normals + incident face lists per vertex for crease-angle smooth normals
  const faceNormals = new Float32Array(tCount * 3);
  const vertFaces = new Array(vCount);
  for (let i = 0; i < vCount; i += 1) vertFaces[i] = [];

  for (let f = 0; f < tCount; f += 1) {
    const ia = rawIndices[f * 3];
    const ib = rawIndices[f * 3 + 1];
    const ic = rawIndices[f * 3 + 2];
    if (ia >= vCount || ib >= vCount || ic >= vCount) continue;
    const ax = normPos[ia * 3], ay = normPos[ia * 3 + 1], az = normPos[ia * 3 + 2];
    const bx = normPos[ib * 3], by = normPos[ib * 3 + 1], bz = normPos[ib * 3 + 2];
    const cxp = normPos[ic * 3], cyp = normPos[ic * 3 + 1], czp = normPos[ic * 3 + 2];
    const ux = bx - ax, uy = by - ay, uz = bz - az;
    const vx = cxp - ax, vy = cyp - ay, vz = czp - az;
    let nx = uy * vz - uz * vy;
    let ny = uz * vx - ux * vz;
    let nz = ux * vy - uy * vx;
    const len = Math.hypot(nx, ny, nz) || 1;
    faceNormals[f * 3] = nx / len;
    faceNormals[f * 3 + 1] = ny / len;
    faceNormals[f * 3 + 2] = nz / len;
    vertFaces[ia].push(f);
    vertFaces[ib].push(f);
    vertFaces[ic].push(f);
  }

  // Expand non-indexed triangle stream (tCount * 3 verts) for per-face materials,
  // crease-split normals, cavity AO, and pixel-accurate barycentric wireframe edges
  const outVerts = tCount * 3;
  const positions = new Float32Array(outVerts * 3);
  const normals = new Float32Array(outVerts * 3);
  const barycentrics = new Float32Array(outVerts * 3);
  const colors = new Float32Array(outVerts * 3);
  const metalRoughAo = new Float32Array(outVerts * 3);
  const emissives = new Float32Array(outVerts * 3);

  const hasMat = rawMaterials && rawMaterials.length === tCount;
  const usedMatIds = new Set();
  const creaseCos = Math.cos((42 * Math.PI) / 180);
  const ySpan = Math.max(0.05, nMaxY - nMinY);
  const rSpan = Math.max(0.1, Math.hypot(nMaxX - nMinX, nMaxZ - nMinZ) * 0.5);

  // Also preserve compact data for Canvas2D fallback
  const fallbackTris = new Array(tCount);

  for (let f = 0; f < tCount; f += 1) {
    const ia = rawIndices[f * 3];
    const ib = rawIndices[f * 3 + 1];
    const ic = rawIndices[f * 3 + 2];
    if (ia >= vCount || ib >= vCount || ic >= vCount) {
      fallbackTris[f] = null;
      continue;
    }
    const fnx = faceNormals[f * 3], fny = faceNormals[f * 3 + 1], fnz = faceNormals[f * 3 + 2];
    const matId = hasMat ? rawMaterials[f] : -1;
    const mat = (matId >= 0 && matId < MATERIAL_PALETTE.length) ? MATERIAL_PALETTE[matId] : DEFAULT_MAT;
    if (matId >= 0 && matId < MATERIAL_PALETTE.length) usedMatIds.add(matId);

    const triIdx = [ia, ib, ic];
    fallbackTris[f] = {
      a: ia,
      b: ib,
      c: ic,
      n: [fnx, fny, fnz],
      mat,
    };

    for (let corner = 0; corner < 3; corner += 1) {
      const vi = triIdx[corner];
      const dst = f * 3 + corner;
      const px = normPos[vi * 3], py = normPos[vi * 3 + 1], pz = normPos[vi * 3 + 2];
      positions[dst * 3] = px;
      positions[dst * 3 + 1] = py;
      positions[dst * 3 + 2] = pz;

      // Smooth normal across incident faces within 42-degree crease angle
      let sx = 0, sy = 0, sz = 0;
      let avgDot = 0;
      const inc = vertFaces[vi];
      for (let k = 0; k < inc.length; k += 1) {
        const of = inc[k];
        const onx = faceNormals[of * 3], ony = faceNormals[of * 3 + 1], onz = faceNormals[of * 3 + 2];
        const d = fnx * onx + fny * ony + fnz * onz;
        avgDot += d;
        if (d >= creaseCos) {
          sx += onx; sy += ony; sz += onz;
        }
      }
      const slen = Math.hypot(sx, sy, sz) || 1;
      const nx = sx / slen, ny = sy / slen, nz = sz / slen;
      normals[dst * 3] = nx;
      normals[dst * 3 + 1] = ny;
      normals[dst * 3 + 2] = nz;

      // Barycentric coordinates
      barycentrics[dst * 3]     = corner === 0 ? 1 : 0;
      barycentrics[dst * 3 + 1] = corner === 1 ? 1 : 0;
      barycentrics[dst * 3 + 2] = corner === 2 ? 1 : 0;

      // Material attributes
      colors[dst * 3]     = mat.color[0];
      colors[dst * 3 + 1] = mat.color[1];
      colors[dst * 3 + 2] = mat.color[2];
      emissives[dst * 3]     = mat.emissive[0];
      emissives[dst * 3 + 1] = mat.emissive[1];
      emissives[dst * 3 + 2] = mat.emissive[2];

      // Physically motivated vertex Ambient Occlusion (height + cavity + underside shadowing)
      const hNorm = clamp((py - nMinY) / ySpan, 0, 1);
      const groundAo = 0.64 + 0.36 * Math.pow(hNorm, 0.55);
      const upHemisphere = 0.78 + 0.22 * clamp(ny * 0.5 + 0.5, 0, 1);
      const rNorm = clamp(Math.hypot(px, pz) / rSpan, 0, 1);
      // Inward-facing surfaces close to inner chassis / turbine ducts get deeper occlusion
      const radialOut = (px * nx + pz * nz) / Math.max(0.08, Math.hypot(px, pz));
      const cavityAo = radialOut < -0.15 ? 0.74 : 1.0;
      const sharpEdge = inc.length > 0 ? clamp(avgDot / inc.length, 0.3, 1.0) : 1.0;
      const ao = clamp(groundAo * upHemisphere * cavityAo * (0.86 + 0.14 * sharpEdge) * (0.90 + 0.10 * rNorm), 0.38, 1.0);

      metalRoughAo[dst * 3]     = mat.metallic;
      metalRoughAo[dst * 3 + 1] = mat.roughness;
      metalRoughAo[dst * 3 + 2] = ao;
    }
  }

  return {
    vertexCount: vCount,
    triangleCount: tCount,
    drawVertexCount: outVerts,
    positions,
    normals,
    barycentrics,
    colors,
    metalRoughAo,
    emissives,
    normPos,
    fallbackTris,
    floorY: nMinY - 0.014,
    footprintX: Math.max(0.28, (nMaxX - nMinX) * 0.52),
    footprintZ: Math.max(0.28, (nMaxZ - nMinZ) * 0.52),
    boundsRaw: { dx, dy, dz },
    usedMaterialIds: Array.from(usedMatIds).sort((a, b) => a - b),
  };
}

/* =========================================================================
 * WebGL2 Studio Shaders (GLSL ES 3.00)
 * ========================================================================= */

const BACKDROP_VS = `#version 300 es
out vec2 vUv;
void main() {
  vec2 pos = vec2((gl_VertexID == 1) ? 3.0 : -1.0, (gl_VertexID == 2) ? 3.0 : -1.0);
  vUv = pos * 0.5 + 0.5;
  gl_Position = vec4(pos, 0.9999, 1.0);
}`;

const BACKDROP_FS = `#version 300 es
precision highp float;
in vec2 vUv;
uniform vec2 uResolution;
uniform float uLightTheme;
out vec4 fragColor;

float hash12(vec2 p) {
  vec3 p3 = fract(vec3(p.xyx) * 0.1031);
  p3 += dot(p3, p3.yzx + 33.33);
  return fract((p3.x + p3.y) * p3.z);
}

void main() {
  vec2 aspect = vec2(uResolution.x / max(1.0, uResolution.y), 1.0);
  vec2 p = (vUv - vec2(0.5, 0.54)) * aspect;
  float r = length(p);

  // Dark matte Marmoset/Substance studio sweep with radial vignette
  vec3 darkCenter = vec3(0.088, 0.112, 0.156);
  vec3 darkMid    = vec3(0.044, 0.056, 0.080);
  vec3 darkEdge   = vec3(0.020, 0.025, 0.038);
  vec3 darkCol = mix(darkCenter, darkMid, smoothstep(0.0, 0.65, r));
  darkCol = mix(darkCol, darkEdge, smoothstep(0.42, 1.25, r));
  // Subtle upper studio overhead softbox horizon gradient
  darkCol += vec3(0.018, 0.030, 0.048) * smoothstep(0.25, 0.98, vUv.y) * (1.0 - smoothstep(0.0, 0.95, abs(vUv.x - 0.5) * 2.0));

  // Optional crisp light studio sweep
  vec3 lightCenter = vec3(0.94, 0.96, 0.99);
  vec3 lightEdge   = vec3(0.81, 0.85, 0.91);
  vec3 lightCol = mix(lightCenter, lightEdge, smoothstep(0.1, 1.15, r));

  vec3 col = mix(darkCol, lightCol, uLightTheme);
  // Anti-banding dither
  col += (hash12(gl_FragCoord.xy) - 0.5) / 255.0;
  fragColor = vec4(col, 1.0);
}`;

const FLOOR_VS = `#version 300 es
layout(location=0) in vec3 aPos;
uniform mat4 uViewProj;
uniform float uFloorY;
out vec3 vWorldPos;
void main() {
  vec3 wp = vec3(aPos.x, uFloorY, aPos.z);
  vWorldPos = wp;
  gl_Position = uViewProj * vec4(wp, 1.0);
}`;

const FLOOR_FS = `#version 300 es
precision highp float;
in vec3 vWorldPos;
uniform vec2 uFootprint;
uniform float uShowGrid;
uniform float uLightTheme;
out vec4 fragColor;

float gridLine(vec2 coord, float stepSize, float widthPx) {
  vec2 scaled = coord / stepSize;
  vec2 grid = abs(fract(scaled - 0.5) - 0.5) / max(fwidth(scaled), vec2(1e-4));
  float line = min(grid.x, grid.y);
  return 1.0 - smoothstep(widthPx * 0.6, widthPx * 1.45, line);
}

void main() {
  vec2 xz = vWorldPos.xz;
  float dist = length(xz);

  // Grounded soft contact shadow under asset footprint
  vec2 fp = xz / max(uFootprint, vec2(0.18));
  float shadowCore = exp(-dot(fp, fp) * 1.85);
  float shadowSoft = exp(-dot(fp, fp) * 0.58);
  float shadowAlpha = (shadowCore * 0.58 + shadowSoft * 0.24) * (1.0 - smoothstep(1.2, 2.2, dist));

  vec3 col = mix(vec3(0.010, 0.013, 0.020), vec3(0.18, 0.22, 0.30), uLightTheme);
  float alpha = shadowAlpha;

  if (uShowGrid > 0.5) {
    float radialFade = 1.0 - smoothstep(0.65, 2.55, dist);
    float minor = gridLine(xz, 0.16, 0.85) * 0.14;
    float major = gridLine(xz, 0.80, 1.05) * 0.28;

    // Turntable calibration rings (inner hero ring + outer turntable perimeter)
    float fw = max(fwidth(dist), 0.002);
    float ringInner = (1.0 - smoothstep(fw * 0.8, fw * 2.0, abs(dist - 0.92))) * 0.34;
    float ringOuter = (1.0 - smoothstep(fw * 0.8, fw * 2.2, abs(dist - 1.48))) * 0.22;

    // Subtle 15-degree turntable compass ticks on outer ring
    float ang = atan(xz.y, xz.x);
    float tickPhase = abs(fract(ang / (3.14159265 / 12.0) - 0.5) - 0.5) * 2.0;
    float tickBand = smoothstep(1.42, 1.44, dist) * (1.0 - smoothstep(1.52, 1.54, dist));
    float ticks = (1.0 - smoothstep(0.04, 0.10, tickPhase)) * tickBand * 0.28;

    // Center world X / Z axes
    vec2 fwXZ = max(fwidth(xz), vec2(0.002));
    float axisX = (1.0 - smoothstep(fwXZ.y * 0.8, fwXZ.y * 1.9, abs(xz.y))) * 0.42 * radialFade;
    float axisZ = (1.0 - smoothstep(fwXZ.x * 0.8, fwXZ.x * 1.9, abs(xz.x))) * 0.42 * radialFade;

    float g = (minor + major + ringInner + ringOuter + ticks) * radialFade;
    vec3 gridCol = mix(vec3(0.42, 0.56, 0.78), vec3(0.24, 0.32, 0.45), uLightTheme);
    vec3 ringCol = mix(vec3(0.32, 0.74, 0.98), vec3(0.14, 0.42, 0.78), uLightTheme);

    vec3 lineColor = mix(gridCol, ringCol, clamp((ringInner + ticks) * 2.2, 0.0, 1.0));
    lineColor = mix(lineColor, vec3(0.92, 0.36, 0.38), clamp(axisX * 1.4, 0.0, 1.0));
    lineColor = mix(lineColor, vec3(0.28, 0.62, 0.98), clamp(axisZ * 1.4, 0.0, 1.0));

    float lineAlpha = clamp(g + max(axisX, axisZ) * 0.55, 0.0, 0.72);
    // Blend grid over contact shadow
    float outAlpha = lineAlpha + alpha * (1.0 - lineAlpha);
    if (outAlpha > 0.001) {
      col = (lineColor * lineAlpha + col * alpha * (1.0 - lineAlpha)) / outAlpha;
    }
    alpha = outAlpha;
  }

  if (alpha < 0.003) discard;
  fragColor = vec4(col, alpha);
}`;

const MESH_VS = `#version 300 es
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec3 aBary;
layout(location=3) in vec3 aColor;
layout(location=4) in vec3 aMetalRoughAo;
layout(location=5) in vec3 aEmissive;

uniform mat4 uViewProj;

out vec3 vWorldPos;
out vec3 vNormal;
out vec3 vBary;
out vec3 vColor;
out vec3 vMetalRoughAo;
out vec3 vEmissive;

void main() {
  vWorldPos = aPos;
  vNormal = aNormal;
  vBary = aBary;
  vColor = aColor;
  vMetalRoughAo = aMetalRoughAo;
  vEmissive = aEmissive;
  gl_Position = uViewProj * vec4(aPos, 1.0);
}`;

const MESH_FS = `#version 300 es
precision highp float;

in vec3 vWorldPos;
in vec3 vNormal;
in vec3 vBary;
in vec3 vColor;
in vec3 vMetalRoughAo;
in vec3 vEmissive;

uniform vec3 uCamPos;
uniform int uMode;        // 0: Studio PBR, 1: Shaded + Rim, 2: Wireframe, 3: Normals
uniform float uWireOverlay;

out vec4 fragColor;

const float PI = 3.14159265359;

float distGGX(float NdotH, float rough) {
  float a = rough * rough;
  float a2 = a * a;
  float denom = NdotH * NdotH * (a2 - 1.0) + 1.0;
  return a2 / max(PI * denom * denom, 1e-5);
}

float geomSchlickGGX(float NdotV, float rough) {
  float r = rough + 1.0;
  float k = (r * r) / 8.0;
  return NdotV / max(NdotV * (1.0 - k) + k, 1e-5);
}

float geomSmith(float NdotV, float NdotL, float rough) {
  return geomSchlickGGX(NdotV, rough) * geomSchlickGGX(NdotL, rough);
}

vec3 fresnelSchlick(float cosTheta, vec3 F0) {
  return F0 + (1.0 - F0) * pow(clamp(1.0 - cosTheta, 0.0, 1.0), 5.0);
}

// Procedural dark studio softbox environment map (Marmoset/Substance-style strip reflections)
vec3 sampleStudioEnv(vec3 R, float rough) {
  float y = R.y;
  vec3 floorBounce = vec3(0.055, 0.068, 0.095);
  vec3 horizonGlow = vec3(0.16, 0.21, 0.29);
  vec3 skyDome     = vec3(0.11, 0.16, 0.24);
  vec3 env = mix(floorBounce, horizonGlow, smoothstep(-0.28, 0.06, y));
  env = mix(env, skyDome, smoothstep(0.06, 0.72, y));

  float sharpness = mix(28.0, 2.5, rough * rough);
  // Key overhead right softbox
  vec3 sb1 = normalize(vec3(0.55, 0.78, 0.45));
  float s1 = pow(max(dot(R, sb1), 0.0), sharpness);
  // Cool left overhead fill strip
  vec3 sb2 = normalize(vec3(-0.72, 0.52, 0.28));
  float s2 = pow(max(dot(R, sb2), 0.0), sharpness * 0.75);
  // Rear cyan studio accent rim strip
  vec3 sb3 = normalize(vec3(-0.35, 0.32, -0.88));
  float s3 = pow(max(dot(R, sb3), 0.0), sharpness * 0.85);
  // Horizon studio specular band
  float band = exp(-pow((y - 0.14) / max(0.08, rough * 0.45), 2.0)) * 0.36;

  env += vec3(1.55, 1.50, 1.44) * s1;
  env += vec3(0.58, 0.78, 1.15) * s2;
  env += vec3(0.32, 0.82, 1.18) * s3;
  env += vec3(0.28, 0.38, 0.54) * band;
  return env;
}

vec3 evalLight(vec3 N, vec3 V, vec3 L, vec3 radiance, vec3 albedo, float metallic, float rough, vec3 F0) {
  float NdotL = max(dot(N, L), 0.0);
  if (NdotL <= 0.0) return vec3(0.0);
  float NdotV = max(dot(N, V), 0.001);
  vec3 H = normalize(V + L);
  float NdotH = max(dot(N, H), 0.0);
  float HdotV = max(dot(H, V), 0.0);

  float D = distGGX(NdotH, rough);
  float G = geomSmith(NdotV, NdotL, rough);
  vec3 F = fresnelSchlick(HdotV, F0);

  vec3 spec = (D * G * F) / max(4.0 * NdotV * NdotL, 1e-4);
  vec3 kD = (vec3(1.0) - F) * (1.0 - metallic);
  return (kD * albedo / PI + spec) * radiance * NdotL;
}

vec3 acesToneMap(vec3 x) {
  return clamp((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0);
}

float edgeFactor(vec3 bary, float width) {
  vec3 d = fwidth(bary);
  vec3 a3 = smoothstep(vec3(0.0), d * width, bary);
  return 1.0 - min(min(a3.x, a3.y), a3.z);
}

void main() {
  vec3 N = normalize(vNormal);
  if (!gl_FrontFacing) N = -N;
  vec3 V = normalize(uCamPos - vWorldPos);
  float NdotV = max(dot(N, V), 0.001);
  float ao = vMetalRoughAo.z;

  // Mode 3: Normals inspection
  if (uMode == 3) {
    vec3 nVis = N * 0.5 + 0.5;
    float edge = edgeFactor(vBary, 0.9) * uWireOverlay * 0.25;
    vec3 col = mix(nVis * (0.85 + 0.15 * ao), vec3(0.05, 0.08, 0.12), edge);
    fragColor = vec4(col, 1.0);
    return;
  }

  // Mode 2: Technical Wireframe (solid occluded dark shell + crisp anti-aliased topology)
  if (uMode == 2) {
    float wire = edgeFactor(vBary, 1.25);
    float fresnel = pow(1.0 - NdotV, 2.4);
    float key = max(dot(N, normalize(vec3(0.55, 0.72, 0.55))), 0.0);
    vec3 shell = vec3(0.032, 0.046, 0.072) + vec3(0.04, 0.07, 0.12) * key + vec3(0.08, 0.22, 0.36) * fresnel;
    vec3 wireCol = mix(vec3(0.24, 0.62, 0.96), vec3(0.45, 0.92, 1.0), clamp(fresnel * 1.1 + length(vEmissive) * 0.5, 0.0, 1.0));
    vec3 col = mix(shell * ao, wireCol, wire * 0.92);
    fragColor = vec4(col, 1.0);
    return;
  }

  // Shared 3-point studio light rig
  vec3 Lkey  = normalize(vec3(0.58, 0.74, 0.56));
  vec3 Lfill = normalize(vec3(-0.78, 0.28, 0.44));
  vec3 Lrim  = normalize(vec3(-0.44, 0.58, -0.78));

  // Mode 1: Shaded + Rim (studio clay-titanium sculpt with dramatic Fresnel rim + subtle edge seams)
  if (uMode == 1) {
    vec3 clayAlbedo = mix(vec3(0.46, 0.51, 0.59), vColor, 0.22);
    float rough = 0.34;
    float metallic = 0.28;
    vec3 F0 = mix(vec3(0.04), clayAlbedo, metallic);
    vec3 Lo = vec3(0.0);
    Lo += evalLight(N, V, Lkey,  vec3(2.35, 2.30, 2.26), clayAlbedo, metallic, rough, F0);
    Lo += evalLight(N, V, Lfill, vec3(0.62, 0.80, 1.10), clayAlbedo, metallic, rough, F0);
    Lo += evalLight(N, V, Lrim,  vec3(1.10, 1.85, 2.45), clayAlbedo, metallic, rough, F0);

    float fresnel = pow(1.0 - NdotV, 2.7);
    vec3 rimGlow = vec3(0.32, 0.76, 1.0) * fresnel * 0.95;
    vec3 envSpec = sampleStudioEnv(reflect(-V, N), rough) * fresnelSchlick(NdotV, F0) * 0.42;
    vec3 ambient = clayAlbedo * (0.14 + 0.10 * (N.y * 0.5 + 0.5)) * ao;

    vec3 col = (ambient + Lo + envSpec) * (0.30 + 0.70 * ao) + rimGlow + vEmissive * 0.45;
    col = pow(acesToneMap(col), vec3(1.0 / 2.2));

    float wire = edgeFactor(vBary, 0.95);
    col = mix(col, vec3(0.08, 0.14, 0.22), wire * (0.22 + 0.32 * uWireOverlay));
    fragColor = vec4(col, 1.0);
    return;
  }

  // Mode 0: Studio PBR (Full multi-material Cook-Torrance GGX + Softbox IBL + Emissive Core)
  vec3 albedo = pow(clamp(vColor, 0.0, 1.0), vec3(2.2)); // convert sRGB swatch to linear
  float metallic = clamp(vMetalRoughAo.x, 0.0, 1.0);
  float rough = clamp(vMetalRoughAo.y, 0.08, 0.95);

  // Subtle machined micro-brushed sheen modulation on metallic surfaces
  float brush = sin((vWorldPos.x * 110.0 + vWorldPos.z * 85.0)) * 0.015 * metallic;
  rough = clamp(rough + brush, 0.08, 0.95);

  vec3 F0 = mix(vec3(0.04), albedo, metallic);

  vec3 Lo = vec3(0.0);
  Lo += evalLight(N, V, Lkey,  vec3(3.15, 3.08, 2.98), albedo, metallic, rough, F0);
  Lo += evalLight(N, V, Lfill, vec3(0.76, 0.98, 1.38), albedo, metallic, rough, F0);
  Lo += evalLight(N, V, Lrim,  vec3(1.25, 1.85, 2.55), albedo, metallic, rough, F0);

  // Studio IBL diffuse + glossy softbox specular reflections
  vec3 R = reflect(-V, N);
  vec3 F_env = fresnelSchlick(NdotV, F0);
  vec3 kD_env = (vec3(1.0) - F_env) * (1.0 - metallic);
  vec3 envDiffuse = mix(vec3(0.08, 0.10, 0.15), vec3(0.28, 0.35, 0.46), N.y * 0.5 + 0.5);
  vec3 envSpec = sampleStudioEnv(R, rough) * F_env * (1.05 - rough * 0.50);

  // Crisp studio edge rim separating dark obsidian & titanium against matte dark backdrop
  float rim = pow(1.0 - NdotV, 3.0) * (0.50 + 0.50 * clamp(N.y * 0.5 + 0.5, 0.0, 1.0));
  vec3 studioRim = mix(vec3(0.32, 0.68, 1.0), vec3(0.74, 0.90, 1.0), metallic) * rim * 0.55;

  // Emissive optical / reactor core with bright core + Fresnel optical glass glint
  vec3 emissive = vEmissive * (1.28 + 0.72 * pow(NdotV, 0.75));

  vec3 color = (kD_env * albedo * envDiffuse * 0.78 + envSpec * 1.05 + Lo) * (0.34 + 0.66 * ao)
             + studioRim * ao
             + emissive;

  // ACES filmic tone mapping + sRGB gamma
  color = pow(acesToneMap(color), vec3(1.0 / 2.2));

  // Optional clean technical wireframe overlay
  if (uWireOverlay > 0.5) {
    float wire = edgeFactor(vBary, 1.0);
    color = mix(color, vec3(0.38, 0.82, 1.0), wire * 0.32);
  }

  fragColor = vec4(color, 1.0);
}`;

/* =========================================================================
 * StudioViewport3D Class
 * ========================================================================= */

export class StudioViewport3D {
  constructor(canvas, gizmoCanvas, options = {}) {
    this.canvas = canvas;
    this.gizmoCanvas = gizmoCanvas || null;
    this.onStats = typeof options.onStats === 'function' ? options.onStats : null;

    this.mode = 'pbr'; // 'pbr' | 'shaded_rim' | 'wireframe' | 'normals'
    this.wireOverlay = false;
    this.showGrid = true;
    this.spinning = true;

    // Camera orbit state (Hero 3/4 view)
    this.yaw = 0.62;
    this.pitch = 0.30;
    this.distance = 2.18;
    this.target = [0, -0.02, 0];

    this.targetYaw = this.yaw;
    this.targetPitch = this.pitch;
    this.targetDistance = this.distance;
    this.targetFocus = [0, -0.02, 0];

    this.dragging = false;
    this.panning = false;
    this.lastX = 0;
    this.lastY = 0;

    this.geom = null;
    this.rendererLabel = 'Canvas2D';
    this.gl = null;
    this.glState = null;
    this.ctx2d = null;

    this._rafId = null;
    this._lastTime = performance.now();
    this._fpsSmooth = 60;
    this._frameCount = 0;
    this._resizeObserver = null;

    this._initRenderer();
    this._bindEvents();
    this.resize();
    this._startLoop();
  }

  _initRenderer() {
    if (!this.canvas) return;
    let gl = null;
    try {
      gl = this.canvas.getContext('webgl2', {
        antialias: true,
        alpha: false,
        depth: true,
        powerPreference: 'high-performance',
        preserveDrawingBuffer: true,
      });
    } catch {
      gl = null;
    }

    if (gl) {
      const ok = this._setupWebGL2(gl);
      if (ok) {
        this.gl = gl;
        this.rendererLabel = 'WebGL2 PBR';
        return;
      }
    }

    // Fallback to Canvas2D
    this.gl = null;
    this.ctx2d = this.canvas.getContext('2d');
    this.rendererLabel = 'Canvas2D Studio';
  }

  _compileShader(gl, type, src) {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      console.error('Shader compile error:', gl.getShaderInfoLog(sh));
      gl.deleteShader(sh);
      return null;
    }
    return sh;
  }

  _createProgram(gl, vsSrc, fsSrc) {
    const vs = this._compileShader(gl, gl.VERTEX_SHADER, vsSrc);
    const fs = this._compileShader(gl, gl.FRAGMENT_SHADER, fsSrc);
    if (!vs || !fs) return null;
    const prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      console.error('Program link error:', gl.getProgramInfoLog(prog));
      gl.deleteProgram(prog);
      return null;
    }
    return prog;
  }

  _setupWebGL2(gl) {
    const backdropProg = this._createProgram(gl, BACKDROP_VS, BACKDROP_FS);
    const floorProg = this._createProgram(gl, FLOOR_VS, FLOOR_FS);
    const meshProg = this._createProgram(gl, MESH_VS, MESH_FS);
    if (!backdropProg || !floorProg || !meshProg) return false;

    const emptyVao = gl.createVertexArray();

    // Floor quad VAO (-3.2..+3.2 in X and Z)
    const floorVao = gl.createVertexArray();
    gl.bindVertexArray(floorVao);
    const floorVbo = gl.createBuffer();
    const s = 3.2;
    gl.bindBuffer(gl.ARRAY_BUFFER, floorVbo);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([
      -s, 0, -s,   s, 0, -s,   s, 0, s,
      -s, 0, -s,   s, 0,  s,  -s, 0, s,
    ]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
    gl.bindVertexArray(null);

    this.glState = {
      backdropProg,
      backdropLoc: {
        uResolution: gl.getUniformLocation(backdropProg, 'uResolution'),
        uLightTheme: gl.getUniformLocation(backdropProg, 'uLightTheme'),
      },
      floorProg,
      floorLoc: {
        uViewProj: gl.getUniformLocation(floorProg, 'uViewProj'),
        uFloorY: gl.getUniformLocation(floorProg, 'uFloorY'),
        uFootprint: gl.getUniformLocation(floorProg, 'uFootprint'),
        uShowGrid: gl.getUniformLocation(floorProg, 'uShowGrid'),
        uLightTheme: gl.getUniformLocation(floorProg, 'uLightTheme'),
      },
      meshProg,
      meshLoc: {
        uViewProj: gl.getUniformLocation(meshProg, 'uViewProj'),
        uCamPos: gl.getUniformLocation(meshProg, 'uCamPos'),
        uMode: gl.getUniformLocation(meshProg, 'uMode'),
        uWireOverlay: gl.getUniformLocation(meshProg, 'uWireOverlay'),
      },
      emptyVao,
      floorVao,
      floorVbo,
      meshVao: null,
      meshBuffers: [],
      drawCount: 0,
    };
    return true;
  }

  _uploadMeshGL(geom) {
    const gl = this.gl;
    const st = this.glState;
    if (!gl || !st) return;

    if (st.meshVao) gl.deleteVertexArray(st.meshVao);
    for (const buf of st.meshBuffers) gl.deleteBuffer(buf);
    st.meshBuffers = [];
    st.meshVao = null;
    st.drawCount = 0;
    if (!geom) return;

    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);

    const bindAttr = (loc, data, size) => {
      const buf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, size, gl.FLOAT, false, 0, 0);
      st.meshBuffers.push(buf);
    };

    bindAttr(0, geom.positions, 3);
    bindAttr(1, geom.normals, 3);
    bindAttr(2, geom.barycentrics, 3);
    bindAttr(3, geom.colors, 3);
    bindAttr(4, geom.metalRoughAo, 3);
    bindAttr(5, geom.emissives, 3);

    gl.bindVertexArray(null);
    st.meshVao = vao;
    st.drawCount = geom.drawVertexCount;
  }

  setMesh(positions, indices, materials = null, { resetCamera = false } = {}) {
    this.geom = prepareGeometry(positions, indices, materials);
    if (this.gl) {
      this._uploadMeshGL(this.geom);
    }
    if (resetCamera) {
      this.setViewPreset('hero');
    }
    this._emitStats();
  }

  setMode(mode) {
    if (['pbr', 'shaded_rim', 'wireframe', 'normals'].includes(mode)) {
      this.mode = mode;
    }
  }

  setWireOverlay(enabled) {
    this.wireOverlay = Boolean(enabled);
  }

  setShowGrid(enabled) {
    this.showGrid = Boolean(enabled);
  }

  setSpinning(enabled) {
    this.spinning = Boolean(enabled);
  }

  setViewPreset(preset) {
    this.targetFocus = [0, -0.02, 0];
    if (preset === 'front') {
      this.targetYaw = 0.0;
      this.targetPitch = 0.14;
      this.targetDistance = 2.15;
    } else if (preset === 'side') {
      this.targetYaw = Math.PI * 0.5;
      this.targetPitch = 0.16;
      this.targetDistance = 2.25;
    } else if (preset === 'top') {
      this.targetYaw = 0.0;
      this.targetPitch = 1.38;
      this.targetDistance = 2.38;
    } else if (preset === 'rear') {
      this.targetYaw = Math.PI + 0.45;
      this.targetPitch = 0.28;
      this.targetDistance = 2.20;
    } else {
      // Hero 3/4 view
      this.targetYaw = 0.62;
      this.targetPitch = 0.30;
      this.targetDistance = 2.18;
    }
  }

  resize() {
    if (!this.canvas) return;
    const rect = this.canvas.getBoundingClientRect();
    const cssW = Math.max(240, Math.floor(rect.width || this.canvas.clientWidth || 760));
    const cssH = Math.max(260, Math.floor(rect.height || this.canvas.clientHeight || 540));
    const dpr = clamp(window.devicePixelRatio || 1, 1, 2);
    const w = Math.floor(cssW * dpr);
    const h = Math.floor(cssH * dpr);
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    this._cssW = cssW;
    this._cssH = cssH;
    this._dpr = dpr;

    if (this.gizmoCanvas) {
      const gs = 68;
      const gw = Math.floor(gs * dpr);
      if (this.gizmoCanvas.width !== gw || this.gizmoCanvas.height !== gw) {
        this.gizmoCanvas.width = gw;
        this.gizmoCanvas.height = gw;
      }
    }
  }

  _bindEvents() {
    if (!this.canvas) return;
    this.canvas.addEventListener('contextmenu', (e) => e.preventDefault());

    this.canvas.addEventListener('pointerdown', (e) => {
      this.dragging = true;
      this.panning = e.button === 2 || e.shiftKey;
      this.lastX = e.clientX;
      this.lastY = e.clientY;
      this.canvas.setPointerCapture?.(e.pointerId);
    });

    window.addEventListener('pointerup', () => {
      this.dragging = false;
      this.panning = false;
    });

    window.addEventListener('pointermove', (e) => {
      if (!this.dragging) return;
      const dx = e.clientX - this.lastX;
      const dy = e.clientY - this.lastY;
      this.lastX = e.clientX;
      this.lastY = e.clientY;

      if (this.panning) {
        const panScale = this.distance * 0.0018;
        const cy = Math.cos(this.yaw), sy = Math.sin(this.yaw);
        this.targetFocus[0] -= dx * panScale * cy;
        this.targetFocus[2] += dx * panScale * sy;
        this.targetFocus[1] += dy * panScale;
      } else {
        this.targetYaw -= dx * 0.0085;
        this.targetPitch = clamp(this.targetPitch + dy * 0.0075, -1.35, 1.44);
      }
    });

    this.canvas.addEventListener('wheel', (e) => {
      e.preventDefault();
      const factor = Math.exp(e.deltaY * 0.0011);
      this.targetDistance = clamp(this.targetDistance * factor, 1.15, 6.2);
    }, { passive: false });

    this.canvas.addEventListener('dblclick', () => {
      this.setViewPreset('hero');
    });

    if (typeof ResizeObserver === 'function') {
      this._resizeObserver = new ResizeObserver(() => this.resize());
      this._resizeObserver.observe(this.canvas);
    } else {
      window.addEventListener('resize', () => this.resize());
    }
  }

  _emitStats() {
    if (!this.onStats) return;
    this.onStats({
      vertexCount: this.geom?.vertexCount || 0,
      triangleCount: this.geom?.triangleCount || 0,
      materialCount: this.geom?.usedMaterialIds?.length || 1,
      usedMaterialIds: this.geom?.usedMaterialIds || [],
      boundsRaw: this.geom?.boundsRaw || null,
      renderer: this.rendererLabel,
      fps: Math.round(this._fpsSmooth),
    });
  }

  _startLoop() {
    const tick = (now) => {
      const dt = Math.min(0.05, Math.max(0.001, (now - this._lastTime) / 1000));
      this._lastTime = now;
      this._fpsSmooth = this._fpsSmooth * 0.92 + (1 / dt) * 0.08;
      this._frameCount += 1;

      if (this.spinning && !this.dragging) {
        this.targetYaw += dt * 0.28;
      }

      // Smooth critically-damped camera easing
      const k = 1 - Math.exp(-dt * 12);
      this.yaw += (this.targetYaw - this.yaw) * k;
      this.pitch += (this.targetPitch - this.pitch) * k;
      this.distance += (this.targetDistance - this.distance) * k;
      this.target[0] += (this.targetFocus[0] - this.target[0]) * k;
      this.target[1] += (this.targetFocus[1] - this.target[1]) * k;
      this.target[2] += (this.targetFocus[2] - this.target[2]) * k;

      this.render();
      if (this._frameCount % 30 === 0) {
        this._emitStats();
      }
      this._rafId = requestAnimationFrame(tick);
    };
    this._rafId = requestAnimationFrame(tick);
  }

  _cameraPosition() {
    const cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);
    const cy = Math.cos(this.yaw), sy = Math.sin(this.yaw);
    return [
      this.target[0] + this.distance * cp * sy,
      this.target[1] + this.distance * sp,
      this.target[2] + this.distance * cp * cy,
    ];
  }

  render() {
    const isLight = document.documentElement?.dataset?.theme === 'light' ? 1.0 : 0.0;
    const eye = this._cameraPosition();
    if (this.gl && this.glState) {
      this._renderWebGL2(eye, isLight);
    } else if (this.ctx2d) {
      this._renderCanvas2D(eye, isLight);
    }
    this._renderGizmo();
  }

  _renderWebGL2(eye, isLight) {
    const gl = this.gl;
    const st = this.glState;
    const w = this.canvas.width;
    const h = this.canvas.height;
    gl.viewport(0, 0, w, h);

    // 1. Studio Cyclorama Backdrop
    gl.disable(gl.DEPTH_TEST);
    gl.depthMask(false);
    gl.disable(gl.BLEND);
    gl.useProgram(st.backdropProg);
    gl.uniform2f(st.backdropLoc.uResolution, w, h);
    gl.uniform1f(st.backdropLoc.uLightTheme, isLight);
    gl.bindVertexArray(st.emptyVao);
    gl.drawArrays(gl.TRIANGLES, 0, 3);

    // Camera matrices
    const proj = mat4Perspective((36 * Math.PI) / 180, w / Math.max(1, h), 0.05, 40.0);
    const view = mat4LookAt(eye, this.target, [0, 1, 0]);
    const viewProj = mat4Mul(proj, view);

    gl.depthMask(true);
    gl.clearDepth(1.0);
    gl.clear(gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);
    gl.depthFunc(gl.LEQUAL);

    // 2. Hero Mesh
    if (st.meshVao && st.drawCount > 0) {
      gl.disable(gl.BLEND);
      gl.enable(gl.CULL_FACE);
      gl.cullFace(gl.BACK);

      const modeIndex = { pbr: 0, shaded_rim: 1, wireframe: 2, normals: 3 }[this.mode] ?? 0;
      gl.useProgram(st.meshProg);
      gl.uniformMatrix4fv(st.meshLoc.uViewProj, false, viewProj);
      gl.uniform3f(st.meshLoc.uCamPos, eye[0], eye[1], eye[2]);
      gl.uniform1i(st.meshLoc.uMode, modeIndex);
      gl.uniform1f(st.meshLoc.uWireOverlay, this.wireOverlay ? 1.0 : 0.0);

      gl.bindVertexArray(st.meshVao);
      gl.drawArrays(gl.TRIANGLES, 0, st.drawCount);
      gl.disable(gl.CULL_FACE);
    }

    // 3. Turntable Floor Grid + Contact AO Shadow (alpha-blended, depth-tested against mesh)
    gl.depthMask(false);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    gl.useProgram(st.floorProg);
    gl.uniformMatrix4fv(st.floorLoc.uViewProj, false, viewProj);
    gl.uniform1f(st.floorLoc.uFloorY, this.geom ? this.geom.floorY : -0.45);
    gl.uniform2f(st.floorLoc.uFootprint, this.geom ? this.geom.footprintX : 0.45, this.geom ? this.geom.footprintZ : 0.45);
    gl.uniform1f(st.floorLoc.uShowGrid, this.showGrid ? 1.0 : 0.0);
    gl.uniform1f(st.floorLoc.uLightTheme, isLight);
    gl.bindVertexArray(st.floorVao);
    gl.drawArrays(gl.TRIANGLES, 0, 6);

    gl.bindVertexArray(null);
    gl.depthMask(true);
    gl.disable(gl.BLEND);
  }

  _renderCanvas2D(eye, isLight) {
    const ctx = this.ctx2d;
    const dpr = this._dpr || 1;
    const w = this._cssW || 760;
    const h = this._cssH || 540;
    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Dark matte studio radial backdrop
    const grad = ctx.createRadialGradient(w * 0.5, h * 0.46, 20, w * 0.5, h * 0.5, Math.max(w, h) * 0.72);
    if (isLight) {
      grad.addColorStop(0, '#eef3f9');
      grad.addColorStop(1, '#cfd9e6');
    } else {
      grad.addColorStop(0, '#161c28');
      grad.addColorStop(0.55, '#0b0e15');
      grad.addColorStop(1, '#05070b');
    }
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, w, h);

    const view = mat4LookAt(eye, this.target, [0, 1, 0]);
    const proj = mat4Perspective((36 * Math.PI) / 180, w / Math.max(1, h), 0.05, 40.0);
    const vp = mat4Mul(proj, view);

    const project = (x, y, z) => {
      const cx = vp[0] * x + vp[4] * y + vp[8] * z + vp[12];
      const cy = vp[1] * x + vp[5] * y + vp[9] * z + vp[13];
      const cz = vp[2] * x + vp[6] * y + vp[10] * z + vp[14];
      const cw = vp[3] * x + vp[7] * y + vp[11] * z + vp[15];
      if (cw <= 0.05) return null;
      return [(cx / cw * 0.5 + 0.5) * w, (0.5 - cy / cw * 0.5) * h, cz / cw, cw];
    };

    // Floor grid
    const floorY = this.geom ? this.geom.floorY : -0.45;
    if (this.showGrid) {
      ctx.lineWidth = 1;
      for (let g = -1.6; g <= 1.601; g += 0.32) {
        const major = Math.abs(g) < 0.01 || Math.abs(Math.abs(g) - 0.96) < 0.05;
        ctx.strokeStyle = major ? 'rgba(96, 165, 250, 0.22)' : 'rgba(148, 163, 184, 0.11)';
        const a = project(g, floorY, -1.6), b = project(g, floorY, 1.6);
        if (a && b) { ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke(); }
        const c = project(-1.6, floorY, g), d = project(1.6, floorY, g);
        if (c && d) { ctx.beginPath(); ctx.moveTo(c[0], c[1]); ctx.lineTo(d[0], d[1]); ctx.stroke(); }
      }
    }

    if (!this.geom) {
      ctx.restore();
      return;
    }

    const pos = this.geom.normPos;
    const vCount = this.geom.vertexCount;
    const pts = new Array(vCount);
    for (let i = 0; i < vCount; i += 1) {
      pts[i] = project(pos[i * 3], pos[i * 3 + 1], pos[i * 3 + 2]);
    }

    const keyDir = [0.55, 0.72, 0.42];
    const rimDir = [-0.45, 0.55, -0.70];
    const tris = [];
    for (let f = 0; f < this.geom.fallbackTris.length; f += 1) {
      const t = this.geom.fallbackTris[f];
      if (!t) continue;
      const pa = pts[t.a], pb = pts[t.b], pc = pts[t.c];
      if (!pa || !pb || !pc) continue;
      // Screen-space backface cull
      const cross2 = (pb[0] - pa[0]) * (pc[1] - pa[1]) - (pb[1] - pa[1]) * (pc[0] - pa[0]);
      if (cross2 > 0) continue;
      tris.push({ pa, pb, pc, z: (pa[3] + pb[3] + pc[3]) / 3, n: t.n, mat: t.mat });
    }
    tris.sort((u, v) => v.z - u.z);

    for (const t of tris) {
      const [nx, ny, nz] = t.n;
      ctx.beginPath();
      ctx.moveTo(t.pa[0], t.pa[1]);
      ctx.lineTo(t.pb[0], t.pb[1]);
      ctx.lineTo(t.pc[0], t.pc[1]);
      ctx.closePath();

      if (this.mode === 'wireframe') {
        ctx.fillStyle = 'rgba(11, 16, 26, 0.84)';
        ctx.fill();
        ctx.strokeStyle = 'rgba(88, 184, 255, 0.85)';
        ctx.lineWidth = 0.8;
        ctx.stroke();
      } else if (this.mode === 'normals') {
        const r = Math.round((nx * 0.5 + 0.5) * 255);
        const g = Math.round((ny * 0.5 + 0.5) * 255);
        const b = Math.round((nz * 0.5 + 0.5) * 255);
        ctx.fillStyle = `rgb(${r},${g},${b})`;
        ctx.fill();
      } else {
        const ndl = Math.max(0, nx * keyDir[0] + ny * keyDir[1] + nz * keyDir[2]);
        const rim = Math.max(0, nx * rimDir[0] + ny * rimDir[1] + nz * rimDir[2]);
        const spec = Math.pow(ndl, 14) * (0.35 + t.mat.metallic * 0.65);
        const base = this.mode === 'shaded_rim' ? [0.54, 0.60, 0.68] : t.mat.color;
        const r = clamp(base[0] * (0.22 + ndl * 0.85) + spec * 0.7 + rim * 0.14 + t.mat.emissive[0], 0, 1);
        const g = clamp(base[1] * (0.22 + ndl * 0.85) + spec * 0.72 + rim * 0.28 + t.mat.emissive[1], 0, 1);
        const b = clamp(base[2] * (0.24 + ndl * 0.85) + spec * 0.76 + rim * 0.42 + t.mat.emissive[2], 0, 1);
        ctx.fillStyle = `rgb(${Math.round(r * 255)},${Math.round(g * 255)},${Math.round(b * 255)})`;
        ctx.fill();
        if (this.wireOverlay || this.mode === 'shaded_rim') {
          ctx.strokeStyle = this.wireOverlay ? 'rgba(96, 200, 255, 0.28)' : 'rgba(10, 16, 26, 0.25)';
          ctx.lineWidth = 0.6;
          ctx.stroke();
        }
      }
    }
    ctx.restore();
  }

  _renderGizmo() {
    if (!this.gizmoCanvas) return;
    const ctx = this.gizmoCanvas.getContext('2d');
    if (!ctx) return;
    const dpr = this._dpr || 1;
    const size = 68;
    const cx = size * 0.5;
    const cy = size * 0.5;
    const rad = 21;

    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, size, size);

    // Subtle circular ring backdrop
    ctx.beginPath();
    ctx.arc(cx, cy, 29, 0, Math.PI * 2);
    ctx.fillStyle = 'rgba(10, 14, 22, 0.55)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.09)';
    ctx.lineWidth = 1;
    ctx.stroke();

    const eye = this._cameraPosition();
    const view = mat4LookAt(eye, this.target, [0, 1, 0]);
    const axes = [
      { label: 'X', v: [1, 0, 0], color: '#f87171' },
      { label: 'Y', v: [0, 1, 0], color: '#4ade80' },
      { label: 'Z', v: [0, 0, 1], color: '#38bdf8' },
    ].map((a) => {
      const vx = view[0] * a.v[0] + view[4] * a.v[1] + view[8] * a.v[2];
      const vy = view[1] * a.v[0] + view[5] * a.v[1] + view[9] * a.v[2];
      const vz = view[2] * a.v[0] + view[6] * a.v[1] + view[10] * a.v[2];
      return { ...a, x: cx + vx * rad, y: cy - vy * rad, z: vz };
    }).sort((u, v) => u.z - v.z);

    ctx.font = '600 9px ui-monospace, SFMono-Regular, Menlo, monospace';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    for (const a of axes) {
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(a.x, a.y);
      ctx.strokeStyle = a.color;
      ctx.lineWidth = a.z >= 0 ? 2 : 1.2;
      ctx.stroke();

      ctx.beginPath();
      ctx.arc(a.x, a.y, 6.5, 0, Math.PI * 2);
      ctx.fillStyle = a.color;
      ctx.fill();
      ctx.fillStyle = '#070a10';
      ctx.fillText(a.label, a.x, a.y + 0.5);
    }
    ctx.restore();
  }
}
