/* cfd-core.js: shared renderer for 2-D incompressible CFD results.
 *
 * Loaded by cfd.html (the editor) and by worksheet.html (the result figure and caption of a
 * `cfd({...})` block), so the editor and the sheet draw the same model the same way. Everything
 * here is pure drawing and formatting: it never calls the server and never solves anything.
 *
 * Scope (also shown in the UI): 2-D planar, incompressible, Newtonian, laminar flow. No
 * turbulence model, no compressible flow, no free surface.
 *
 * A stored bundle is {engine: "cfd", payload, result, view, ui}. To keep the sheet small the
 * stored result omits nodes/elements (they equal payload.mesh) and rounds its numbers to six
 * significant digits; hydrate() puts the mesh back.
 */
(function (global) {
  'use strict';

  const BC_COLOURS = { wall: '#1e293b', inlet: '#16a34a', outlet: '#2563eb', slip: '#d97706', symmetry: '#9333ea' };
  const FIELDS = {
    speed: { label: '|u|', unit: 'm/s' },
    mach: { label: 'Mach', unit: '' },
    ux: { label: 'u_x', unit: 'm/s' },
    uy: { label: 'u_y', unit: 'm/s' },
    pressure: { label: 'p', unit: 'Pa' },
    vorticity: { label: 'vorticity', unit: '1/s' },
    stream_function: { label: 'stream function', unit: 'm\u00b2/s' },
    scalar: { label: 'scalar', unit: '' },
  };
  const SCOPE_TEXT = '2-D planar, incompressible, Newtonian, laminar flow. No turbulence model, ' +
    'no compressible flow, no free surface.';
  const KIND_LABEL = {
    potential: 'Potential flow', stokes: 'Stokes flow (Taylor-Hood P2/P1)',
    navier_stokes: 'Steady Navier-Stokes (Taylor-Hood P2/P1)', transient: 'Transient Navier-Stokes',
  };
  const VIRIDIS = [[68, 1, 84], [72, 40, 120], [62, 74, 137], [49, 104, 142], [38, 130, 142],
                   [31, 158, 137], [53, 183, 121], [109, 205, 89], [180, 222, 44], [253, 231, 37]];

  // ---- colour and number formatting ------------------------------------------------------
  function rgb(t) {
    t = Math.min(1, Math.max(0, Number.isFinite(t) ? t : 0));
    const p = t * (VIRIDIS.length - 1), i = Math.min(VIRIDIS.length - 2, Math.floor(p)), f = p - i;
    const a = VIRIDIS[i], b = VIRIDIS[i + 1];
    return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];
  }
  function css(t) { const c = rgb(t); return 'rgb(' + Math.round(c[0]) + ',' + Math.round(c[1]) + ',' + Math.round(c[2]) + ')'; }

  function fmt(v, digits) {
    if (v === null || v === undefined || !Number.isFinite(v)) return '\u2013';
    if (v === 0) return '0';
    const d = digits || 4, a = Math.abs(v);
    if (a >= 1e5 || a < 1e-3) return v.toExponential(d - 1).replace(/\.?0+e/, 'e').replace('e+', 'e');
    return String(Number(v.toPrecision(d)));
  }
  function prettyUnit(u) {
    if (!u) return '';
    return String(u).replace(/\*\*2/g, '\u00b2').replace(/\*\*3/g, '\u00b3').replace(/\*/g, '\u00b7');
  }

  // ---- data access -----------------------------------------------------------------------
  function fieldValues(result, name) {
    if (name === 'ux' || name === 'uy') {
      const i = name === 'ux' ? 0 : 1;
      return (result.velocity || []).map(function (v) { return v[i]; });
    }
    return result[name] || null;
  }
  function valueRange(vals) {
    let lo = Infinity, hi = -Infinity;
    for (let i = 0; i < vals.length; i++) { const v = vals[i]; if (Number.isFinite(v)) { if (v < lo) lo = v; if (v > hi) hi = v; } }
    if (!Number.isFinite(lo)) return { lo: 0, hi: 1, flat: true };
    const scale = Math.max(1e-300, Math.abs(lo), Math.abs(hi));
    if (hi - lo <= 1e-9 * scale) { const d = scale > 1e-12 ? 0.5 * scale : 0.5; return { lo: lo - d, hi: hi + d, flat: true, value: lo }; }
    return { lo: lo, hi: hi, flat: false };
  }
  function hydrate(bundle) {
    const payload = bundle.payload, result = Object.assign({}, bundle.result);
    if (!result.nodes) result.nodes = payload.mesh.nodes;
    if (!result.elements) result.elements = payload.mesh.elements;
    return { payload: payload, result: result, view: bundle.view || {}, ui: bundle.ui || null };
  }
  function roundDeep(v) {
    if (typeof v === 'number') return Number.isFinite(v) ? Number(v.toPrecision(6)) : null;
    if (Array.isArray(v)) return v.map(roundDeep);
    if (v && typeof v === 'object') { const o = {}; Object.keys(v).forEach(function (k) { o[k] = roundDeep(v[k]); }); return o; }
    return v;
  }
  /** What the worksheet stores: no duplicate mesh, six significant digits. */
  function compactBundle(b) {
    const result = {};
    Object.keys(b.result).forEach(function (k) { if (k !== 'nodes' && k !== 'elements') result[k] = roundDeep(b.result[k]); });
    return { engine: 'cfd', payload: b.payload, result: result, view: b.view || {}, ui: b.ui || null };
  }

  // ---- geometry helpers ------------------------------------------------------------------
  function bbox(points) {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < points.length; i++) {
      const p = points[i];
      if (p[0] < x0) x0 = p[0]; if (p[0] > x1) x1 = p[0]; if (p[1] < y0) y0 = p[1]; if (p[1] > y1) y1 = p[1];
    }
    return { x0: x0, y0: y0, x1: x1, y1: y1 };
  }
  function makeView(points, w, h, pad) {
    const b = bbox(points), dx = (b.x1 - b.x0) || 1, dy = (b.y1 - b.y0) || 1;
    const aw = w - pad.l - pad.r, ah = h - pad.t - pad.b, s = Math.min(aw / dx, ah / dy);
    const ox = pad.l + (aw - s * dx) / 2, oy = pad.t + (ah - s * dy) / 2;
    return {
      s: s, bbox: b,
      X: function (x) { return ox + (x - b.x0) * s; },
      Y: function (y) { return oy + (b.y1 - y) * s; },
      invX: function (px) { return (px - ox) / s + b.x0; },
      invY: function (py) { return b.y1 - (py - oy) / s; },
    };
  }
  function suggestHeight(points, width, extra) {
    const b = bbox(points), dx = (b.x1 - b.x0) || 1, dy = (b.y1 - b.y0) || 1;
    return Math.round(Math.min(760, Math.max(280, (width - 24) * dy / dx + (extra || 70))));
  }

  /** Uniform-grid point locator over the triangles: locate(x, y) -> {t, l:[l0,l1,l2]} or null. */
  function buildLocator(nodes, tris) {
    const b = bbox(nodes), w = (b.x1 - b.x0) || 1, h = (b.y1 - b.y0) || 1;
    const n = Math.max(1, Math.min(200, Math.round(Math.sqrt(tris.length))));
    const gx = n, gy = n, cells = new Array(gx * gy);
    function cellRange(lo, hi, o, span, cnt) {
      return [Math.max(0, Math.floor((lo - o) / span * cnt)), Math.min(cnt - 1, Math.floor((hi - o) / span * cnt))];
    }
    for (let t = 0; t < tris.length; t++) {
      const p = tris[t].map(function (i) { return nodes[i]; });
      const xr = cellRange(Math.min(p[0][0], p[1][0], p[2][0]), Math.max(p[0][0], p[1][0], p[2][0]), b.x0, w, gx);
      const yr = cellRange(Math.min(p[0][1], p[1][1], p[2][1]), Math.max(p[0][1], p[1][1], p[2][1]), b.y0, h, gy);
      for (let j = yr[0]; j <= yr[1]; j++) for (let i = xr[0]; i <= xr[1]; i++) { (cells[j * gx + i] = cells[j * gx + i] || []).push(t); }
    }
    return {
      locate: function (x, y) {
        const i = Math.min(gx - 1, Math.max(0, Math.floor((x - b.x0) / w * gx)));
        const j = Math.min(gy - 1, Math.max(0, Math.floor((y - b.y0) / h * gy)));
        const list = cells[j * gx + i];
        if (!list) return null;
        for (let k = 0; k < list.length; k++) {
          const t = list[k], a = nodes[tris[t][0]], bb = nodes[tris[t][1]], c = nodes[tris[t][2]];
          const det = (bb[1] - c[1]) * (a[0] - c[0]) + (c[0] - bb[0]) * (a[1] - c[1]);
          if (Math.abs(det) < 1e-300) continue;
          const l0 = ((bb[1] - c[1]) * (x - c[0]) + (c[0] - bb[0]) * (y - c[1])) / det;
          const l1 = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / det;
          const l2 = 1 - l0 - l1, e = -1e-9;
          if (l0 >= e && l1 >= e && l2 >= e) return { t: t, l: [l0, l1, l2] };
        }
        return null;
      },
    };
  }
  /** Value of a nodal field at (x, y), or null outside the flow domain. */
  function valueAt(loc, tris, vals, x, y) {
    const hit = loc.locate(x, y);
    if (!hit) return null;
    const tr = tris[hit.t];
    return vals[tr[0]] * hit.l[0] + vals[tr[1]] * hit.l[1] + vals[tr[2]] * hit.l[2];
  }

  // ---- drawing primitives ----------------------------------------------------------------
  function drawField(ctx, view, nodes, tris, vals, lo, hi, k) {
    const span = (hi - lo) || 1, cap = Math.max(1, Math.floor(Math.sqrt(60000 / Math.max(tris.length, 1))));
    ctx.lineJoin = 'round';
    ctx.lineWidth = 0.8 * k;
    function tri(ax, ay, bx, by, cx, cy, v) {
      const c = css((v - lo) / span);
      ctx.fillStyle = c; ctx.strokeStyle = c;
      ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.lineTo(cx, cy); ctx.closePath(); ctx.fill(); ctx.stroke();
    }
    for (let t = 0; t < tris.length; t++) {
      const ia = tris[t][0], ib = tris[t][1], ic = tris[t][2];
      const ax = view.X(nodes[ia][0]), ay = view.Y(nodes[ia][1]), bx = view.X(nodes[ib][0]), by = view.Y(nodes[ib][1]);
      const cx = view.X(nodes[ic][0]), cy = view.Y(nodes[ic][1]);
      const va = vals[ia], vb = vals[ib], vc = vals[ic];
      const len = Math.max(Math.hypot(bx - ax, by - ay), Math.hypot(cx - bx, cy - by), Math.hypot(ax - cx, ay - cy));
      const n = Math.max(1, Math.min(cap, 10, Math.ceil(len / (6 * k))));
      if (n === 1) { tri(ax, ay, bx, by, cx, cy, (va + vb + vc) / 3); continue; }
      const px = function (i, j) { const u = i / n, v = j / n; return [ax + (bx - ax) * u + (cx - ax) * v, ay + (by - ay) * u + (cy - ay) * v, va * (1 - u - v) + vb * u + vc * v]; };
      for (let i = 0; i < n; i++) {
        for (let j = 0; j < n - i; j++) {
          const p = px(i, j), q = px(i + 1, j), r = px(i, j + 1);
          tri(p[0], p[1], q[0], q[1], r[0], r[1], (p[2] + q[2] + r[2]) / 3);
          if (i + j < n - 1) {
            const s = px(i + 1, j + 1);
            tri(q[0], q[1], s[0], s[1], r[0], r[1], (q[2] + s[2] + r[2]) / 3);
          }
        }
      }
    }
  }
  function drawMeshLines(ctx, view, nodes, tris, k, colour) {
    ctx.strokeStyle = colour || 'rgba(15,23,42,0.28)'; ctx.lineWidth = 0.6 * k;
    ctx.beginPath();
    for (let t = 0; t < tris.length; t++) {
      const p = tris[t].map(function (i) { return [view.X(nodes[i][0]), view.Y(nodes[i][1])]; });
      ctx.moveTo(p[0][0], p[0][1]); ctx.lineTo(p[1][0], p[1][1]); ctx.lineTo(p[2][0], p[2][1]); ctx.closePath();
    }
    ctx.stroke();
  }
  /** Mesh boundary edges: those used by exactly one triangle. */
  function boundaryEdges(tris) {
    const count = {};
    tris.forEach(function (t) {
      [[t[0], t[1]], [t[1], t[2]], [t[2], t[0]]].forEach(function (e) {
        const key = Math.min(e[0], e[1]) + ':' + Math.max(e[0], e[1]);
        count[key] = (count[key] || 0) + 1;
      });
    });
    return Object.keys(count).filter(function (k) { return count[k] === 1; }).map(function (k) { return k.split(':').map(Number); });
  }
  function drawMeshBoundary(ctx, view, nodes, tris, k) {
    ctx.strokeStyle = '#0f172a'; ctx.lineWidth = 1.4 * k; ctx.lineCap = 'round';
    ctx.beginPath();
    boundaryEdges(tris).forEach(function (e) {
      ctx.moveTo(view.X(nodes[e[0]][0]), view.Y(nodes[e[0]][1])); ctx.lineTo(view.X(nodes[e[1]][0]), view.Y(nodes[e[1]][1]));
    });
    ctx.stroke();
  }

  function signedArea(loop) { let a = 0; for (let i = 0; i < loop.length; i++) { const p = loop[i], q = loop[(i + 1) % loop.length]; a += p[0] * q[1] - q[0] * p[1]; } return a / 2; }
  function arrow(ctx, x0, y0, x1, y1, head, colour, width) {
    const dx = x1 - x0, dy = y1 - y0, L = Math.hypot(dx, dy);
    if (L < 1e-6) return;
    const ux = dx / L, uy = dy / L;
    ctx.strokeStyle = colour; ctx.fillStyle = colour; ctx.lineWidth = width; ctx.lineCap = 'round';
    ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1 - ux * head * 0.6, y1 - uy * head * 0.6); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(x1, y1);
    ctx.lineTo(x1 - ux * head + uy * head * 0.45, y1 - uy * head - ux * head * 0.45);
    ctx.lineTo(x1 - ux * head - uy * head * 0.45, y1 - uy * head + ux * head * 0.45);
    ctx.closePath(); ctx.fill();
  }
  function parseVec(text) {
    const m = String(text || '').split(',').map(Number);
    return m.length === 2 && m.every(Number.isFinite) ? m : null;
  }
  /** Polygon edges coloured by boundary condition, inlet/outlet arrows, and edge-number badges. */
  function drawLoops(ctx, view, loops, edgeTypes, k, labels) {
    let idx = 0;
    ctx.font = (11 * k) + 'px system-ui, sans-serif'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    loops.forEach(function (loop, li) {
      const orient = signedArea(loop) >= 0 ? 1 : -1, sideSign = li === 0 ? 1 : -1;   // fluid-outward normal sign
      for (let i = 0; i < loop.length; i++, idx++) {
        const p = loop[i], q = loop[(i + 1) % loop.length], et = (edgeTypes && edgeTypes[idx]) || { type: 'wall', value: '' };
        const col = BC_COLOURS[et.type] || BC_COLOURS.wall;
        const x0 = view.X(p[0]), y0 = view.Y(p[1]), x1 = view.X(q[0]), y1 = view.Y(q[1]);
        ctx.strokeStyle = col; ctx.lineWidth = 3.2 * k; ctx.lineCap = 'round';
        ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
        const mx = (x0 + x1) / 2, my = (y0 + y1) / 2, L = Math.hypot(x1 - x0, y1 - y0);
        // outward (from the fluid) unit normal in pixel space: model (dy, -dx) -> pixel (dy, dx)
        const tx = (q[0] - p[0]), ty = (q[1] - p[1]), tl = Math.hypot(tx, ty) || 1;
        const nx = (ty / tl) * orient * sideSign, ny = -(tx / tl) * orient * sideSign;
        const pnx = nx, pny = -ny, a = 20 * k;
        if (et.type === 'inlet') arrow(ctx, mx + pnx * a * 1.6, my + pny * a * 1.6, mx + pnx * 4 * k, my + pny * 4 * k, 8 * k, col, 2 * k);
        else if (et.type === 'outlet') arrow(ctx, mx + pnx * 4 * k, my + pny * 4 * k, mx + pnx * a * 1.6, my + pny * a * 1.6, 8 * k, col, 2 * k);
        else if (et.type === 'wall') {
          const v = parseVec(et.value);
          if (v && (v[0] || v[1])) { const vl = Math.hypot(v[0], v[1]); arrow(ctx, mx - v[0] / vl * L * 0.18, my + v[1] / vl * L * 0.18, mx + v[0] / vl * L * 0.18, my - v[1] / vl * L * 0.18, 8 * k, col, 2 * k); }
        }
        if (labels) {
          const bx = mx - pnx * 13 * k, by = my - pny * 13 * k, r = 8.5 * k;
          ctx.fillStyle = '#ffffff'; ctx.strokeStyle = col; ctx.lineWidth = 1.5 * k;
          ctx.beginPath(); ctx.arc(bx, by, r, 0, 2 * Math.PI); ctx.fill(); ctx.stroke();
          ctx.fillStyle = col; ctx.fillText(String(idx), bx, by + 0.5 * k);
        }
      }
    });
  }

  /** Level sets of a nodal field, with the flow direction (u, v) = (psi_y, -psi_x) of each segment. */
  function contourSegments(nodes, tris, vals, levels) {
    const out = levels.map(function () { return []; });
    for (let t = 0; t < tris.length; t++) {
      const ia = tris[t][0], ib = tris[t][1], ic = tris[t][2], a = nodes[ia], b = nodes[ib], c = nodes[ic];
      const va = vals[ia], vb = vals[ib], vc = vals[ic];
      if (!(Number.isFinite(va) && Number.isFinite(vb) && Number.isFinite(vc))) continue;
      const lo = Math.min(va, vb, vc), hi = Math.max(va, vb, vc);
      const det = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1]);
      if (Math.abs(det) < 1e-300) continue;
      const gx = ((vb - va) * (c[1] - a[1]) - (vc - va) * (b[1] - a[1])) / det;
      const gy = ((vc - va) * (b[0] - a[0]) - (vb - va) * (c[0] - a[0])) / det;
      for (let li = 0; li < levels.length; li++) {
        const L = levels[li];
        if (!(lo < L && L <= hi)) continue;
        const pts = [];
        [[a, va, b, vb], [b, vb, c, vc], [c, vc, a, va]].forEach(function (e) {
          if ((e[1] >= L) !== (e[3] >= L)) { const f = (L - e[1]) / (e[3] - e[1]); pts.push([e[0][0] + (e[2][0] - e[0][0]) * f, e[0][1] + (e[2][1] - e[0][1]) * f]); }
        });
        if (pts.length === 2) out[li].push([pts[0][0], pts[0][1], pts[1][0], pts[1][1], gy, -gx]);
      }
    }
    return out;
  }
  function drawStreamlines(ctx, view, nodes, tris, psi, count, k) {
    const r = valueRange(psi);
    if (r.flat) return;
    const levels = [];
    for (let i = 1; i <= count; i++) levels.push(r.lo + (r.hi - r.lo) * i / (count + 1));
    const segs = contourSegments(nodes, tris, psi, levels);
    [['rgba(0,0,0,0.45)', 3.4], ['rgba(255,255,255,0.95)', 1.5]].forEach(function (pass) {
      ctx.strokeStyle = pass[0]; ctx.lineWidth = pass[1] * k; ctx.lineCap = 'round';
      ctx.beginPath();
      segs.forEach(function (list) { list.forEach(function (s) { ctx.moveTo(view.X(s[0]), view.Y(s[1])); ctx.lineTo(view.X(s[2]), view.Y(s[3])); }); });
      ctx.stroke();
    });
    segs.forEach(function (list) {          // a few direction arrows per streamline
      const step = Math.max(1, Math.floor(list.length / 3));
      for (let i = Math.floor(step / 2); i < list.length; i += step) {
        const s = list[i], mx = view.X((s[0] + s[2]) / 2), my = view.Y((s[1] + s[3]) / 2), dl = Math.hypot(s[4], s[5]);
        if (dl < 1e-300) continue;
        const ux = s[4] / dl * 5 * k, uy = -s[5] / dl * 5 * k;
        arrow(ctx, mx - ux, my - uy, mx + ux, my + uy, 6 * k, '#ffffff', 1.2 * k);
      }
    });
  }
  function drawVectors(ctx, view, nodes, tris, vel, loc, k) {
    let vmax = 0;
    vel.forEach(function (v) { vmax = Math.max(vmax, Math.hypot(v[0], v[1])); });
    if (vmax <= 0) return;
    const spacing = 26 * k, bb = view.bbox, x0 = view.X(bb.x0), x1 = view.X(bb.x1), y0 = view.Y(bb.y1), y1 = view.Y(bb.y0);
    const items = [];
    for (let py = y0 + spacing / 2; py < y1; py += spacing) {
      for (let px = x0 + spacing / 2; px < x1; px += spacing) {
        const x = view.invX(px), y = view.invY(py), hit = loc.locate(x, y);
        if (!hit) continue;
        const tr = tris[hit.t];
        let ux = 0, uy = 0;
        for (let i = 0; i < 3; i++) { ux += vel[tr[i]][0] * hit.l[i]; uy += vel[tr[i]][1] * hit.l[i]; }
        const sp = Math.hypot(ux, uy);
        if (sp < 1e-9 * vmax) continue;
        const len = spacing * 0.85 * sp / vmax;
        items.push([px, py, ux / sp * len, -uy / sp * len]);
      }
    }
    [['rgba(255,255,255,0.9)', 3.2], ['#0f172a', 1.4]].forEach(function (pass) {
      items.forEach(function (it) { arrow(ctx, it[0] - it[2] / 2, it[1] - it[3] / 2, it[0] + it[2] / 2, it[1] + it[3] / 2, 6 * k + (pass[1] > 3 ? 1.5 * k : 0), pass[0], pass[1] * k); });
    });
  }
  function drawLegend(ctx, w, h, lo, hi, label, k, flat) {
    const x0 = 44 * k, x1 = w - 44 * k, y = h - 30 * k, bh = 12 * k;
    for (let px = 0; px <= x1 - x0; px++) { ctx.fillStyle = css(px / (x1 - x0)); ctx.fillRect(x0 + px, y, 1.5, bh); }
    ctx.strokeStyle = '#475569'; ctx.lineWidth = 0.8 * k; ctx.strokeRect(x0, y, x1 - x0, bh);
    ctx.fillStyle = '#334155'; ctx.font = (11 * k) + 'px system-ui, sans-serif'; ctx.textBaseline = 'top'; ctx.textAlign = 'center';
    const n = flat ? 0 : 4;
    if (flat) ctx.fillText(fmt((lo + hi) / 2), (x0 + x1) / 2, y + bh + 3 * k);
    for (let i = 0; i <= n; i++) ctx.fillText(fmt(lo + (hi - lo) * i / n), x0 + (x1 - x0) * i / n, y + bh + 3 * k);
    ctx.textAlign = 'left'; ctx.fillText(label, x0, y - 14 * k);
  }

  /**
   * Draw a solved result: colour field, optional mesh / streamlines / vectors, boundary edges and a
   * legend. view = {field, mesh, streamlines, vectors, k}. Returns {field, lo, hi, view, loc, vals}.
   */
  function renderResultFigure(canvas, payload, result, opts) {
    opts = opts || {};
    const k = opts.k || 1, w = canvas.width, h = canvas.height, ctx = canvas.getContext('2d');
    const field = FIELDS[opts.field] ? opts.field : 'speed';
    const nodes = result.nodes || payload.mesh.nodes, tris = result.elements || payload.mesh.elements;
    ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, w, h);
    const view = makeView(nodes, w, h, { l: 14 * k, r: 14 * k, t: 14 * k, b: 66 * k });
    let vals = fieldValues(result, field);
    if (!vals) { vals = fieldValues(result, 'speed'); }
    const rng = valueRange(vals);
    drawField(ctx, view, nodes, tris, vals, rng.lo, rng.hi, k);
    if (opts.mesh) drawMeshLines(ctx, view, nodes, tris, k);
    if (opts.streamlines && result.stream_function) drawStreamlines(ctx, view, nodes, tris, result.stream_function, opts.nLines || 14, k);
    const loc = buildLocator(nodes, tris);
    if (opts.vectors && result.velocity) drawVectors(ctx, view, nodes, tris, result.velocity, loc, k);
    drawMeshBoundary(ctx, view, nodes, tris, k);
    if (opts.loops) drawLoops(ctx, view, opts.loops, opts.edgeTypes, k, !!opts.labels);
    const info = FIELDS[field];
    if (result.faces3d) { drawPolys(canvas, result.faces3d, result.faces3dLabel); return; }
    const unit = result.three_d ? '' : field === 'scalar' ? ((result.units && result.units.scalar) || '') : info.unit;
    drawLegend(ctx, w, h, rng.lo, rng.hi, info.label + (unit && unit !== '1' ? ' [' + prettyUnit(unit) + ']' : '') + (rng.flat ? '  (uniform: ' + fmt(rng.value) + ')' : ''), k, rng.flat);
    return { field: field, lo: rng.lo, hi: rng.hi, view: view, loc: loc, vals: vals, tris: tris, nodes: nodes };
  }

  /** The geometry (and mesh) before or without a solution: domain, mesh, tagged edges. */
  function drawGeometry(canvas, geo, opts) {
    opts = opts || {};
    const k = opts.k || 1, w = canvas.width, h = canvas.height, ctx = canvas.getContext('2d');
    ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, w, h);
    const loops = geo.loops || [];
    const pts = geo.mesh ? geo.mesh.nodes : [].concat.apply([], loops);
    if (!pts.length) return null;
    const view = makeView(pts, w, h, { l: 34 * k, r: 34 * k, t: 30 * k, b: 30 * k });
    if (geo.mesh) {
      ctx.fillStyle = '#e8f0fe';
      geo.mesh.elements.forEach(function (t) {
        ctx.beginPath(); ctx.moveTo(view.X(geo.mesh.nodes[t[0]][0]), view.Y(geo.mesh.nodes[t[0]][1]));
        ctx.lineTo(view.X(geo.mesh.nodes[t[1]][0]), view.Y(geo.mesh.nodes[t[1]][1])); ctx.lineTo(view.X(geo.mesh.nodes[t[2]][0]), view.Y(geo.mesh.nodes[t[2]][1]));
        ctx.closePath(); ctx.fill();
      });
      drawMeshLines(ctx, view, geo.mesh.nodes, geo.mesh.elements, k, 'rgba(51,85,160,0.35)');
    } else {
      ctx.fillStyle = '#e8f0fe'; ctx.beginPath();
      loops.forEach(function (lp) { lp.forEach(function (p, i) { if (i) ctx.lineTo(view.X(p[0]), view.Y(p[1])); else ctx.moveTo(view.X(p[0]), view.Y(p[1])); }); ctx.closePath(); });
      ctx.fill('evenodd');
    }
    drawLoops(ctx, view, loops, geo.edgeTypes, k, true);
    return { view: view };
  }

  // ---- 3-D surface view (painter's algorithm, no library) ----
  // faces: [{p: [[x,y,z],...], c: [cx,cy,cz] of the owning cell, v: value}]. Faces turned towards
  // the viewer are dropped, so the domain is seen as a cutaway with bodies visible inside.
  function project3d(faces, az, el) {
    const ca = Math.cos(az), sa = Math.sin(az), ce = Math.cos(el), se = Math.sin(el);
    const rot = function (q) { const x = q[0] * ca - q[1] * sa, y = q[0] * sa + q[1] * ca; return [x, q[2] * ce + y * se, y * ce - q[2] * se]; };
    const out = [];
    faces.forEach(function (f) {
      const p = f.p.map(rot), c = rot(f.c), m = [0, 0, 0];
      p.forEach(function (q) { m[0] += q[0] / p.length; m[1] += q[1] / p.length; m[2] += q[2] / p.length; });
      const a = [p[1][0] - p[0][0], p[1][1] - p[0][1], p[1][2] - p[0][2]], b = [p[2][0] - p[0][0], p[2][1] - p[0][1], p[2][2] - p[0][2]];
      const n = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
      const outward = n[0] * (m[0] - c[0]) + n[1] * (m[1] - c[1]) + n[2] * (m[2] - c[2]) < 0 ? -1 : 1;
      if (n[2] * outward < 0) return;                       // depth grows away from the viewer
      const poly = [Math.round(f.v * 1e4) / 1e4];
      p.forEach(function (q) { poly.push(Math.round(q[0] * 1e3) / 1e3, Math.round(q[1] * 1e3) / 1e3); });
      out.push({ z: m[2], poly: poly });
    });
    return out.sort(function (a, b) { return b.z - a.z; }).map(function (o) { return o.poly; });
  }

  function drawPolys(canvas, polys, label) {
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity, lo = Infinity, hi = -Infinity;
    polys.forEach(function (p) {
      lo = Math.min(lo, p[0]); hi = Math.max(hi, p[0]);
      for (let i = 1; i < p.length; i += 2) { x0 = Math.min(x0, p[i]); x1 = Math.max(x1, p[i]); y0 = Math.min(y0, p[i + 1]); y1 = Math.max(y1, p[i + 1]); }
    });
    const W = canvas.width, H = canvas.height = Math.max(360, Math.min(700, Math.round(W * (y1 - y0) / (x1 - x0)) + 60));
    const g = canvas.getContext('2d'), k = Math.min((W - 30) / (x1 - x0), (H - 60) / (y1 - y0));
    const stops = [[68, 1, 84], [59, 82, 139], [33, 145, 140], [94, 201, 98], [253, 231, 37]];
    const colour = function (v) {
      const t = (hi > lo ? (v - lo) / (hi - lo) : 0.5) * 4, i = Math.min(3, Math.floor(t));
      return 'rgb(' + stops[i].map(function (c, j) { return Math.round(c + (stops[i + 1][j] - c) * (t - i)); }).join(',') + ')';
    };
    g.fillStyle = '#fff'; g.fillRect(0, 0, W, H);
    polys.forEach(function (p) {
      g.beginPath();
      for (let i = 1; i < p.length; i += 2) g.lineTo(W / 2 + k * (p[i] - (x0 + x1) / 2), (H - 40) / 2 - k * (p[i + 1] - (y0 + y1) / 2));
      g.closePath(); g.fillStyle = colour(p[0]); g.fill(); g.strokeStyle = 'rgba(0,0,0,.25)'; g.lineWidth = 0.6; g.stroke();
    });
    if (label) {
      for (let i = 0; i < 200; i++) { g.fillStyle = colour(lo + (hi - lo) * i / 199); g.fillRect(20 + i, H - 22, 1.5, 10); }
      g.fillStyle = '#334155'; g.font = '13px system-ui'; g.fillText(label + '  ' + lo.toPrecision(3) + ' to ' + hi.toPrecision(3), 232, H - 13);
    }
  }

  // ---- caption (the table under the figure, and the editor's summary) ---------------------
  function bcSummary(ui, payload) {
    const types = ui && ui.edgeTypes;
    if (types && types.length) {
      return types.map(function (t, i) { return 'edge ' + i + ': ' + t.type + (t.value && t.type !== 'wall' ? ' ' + t.value : (t.value ? ' (moving ' + t.value + ')' : '')); }).join(' \u00b7 ');
    }
    const bc = (payload && payload.bc) || {}, parts = [];
    ['inlet', 'wall', 'slip', 'symmetry', 'outlet'].forEach(function (key) {
      if (!bc[key]) return;
      const n = bc[key].reduce(function (s, g) { return s + (Array.isArray(g) ? g.length : (g && g.facets ? g.facets.length : 1)); }, 0);
      parts.push(key + ': ' + n + ' facet' + (n === 1 ? '' : 's'));
    });
    return parts.join(' \u00b7 ');
  }
  /** [{label, text, cls}] rows; cls is one of '', ok, bad, warn, key, units, verify. */
  function captionRows(payload, result, ui) {
    const rows = [], add = function (label, text, cls) { rows.push({ label: label, text: text, cls: cls || '' }); };
    if (result.three_d) return result.caption.map(function (r) { return { label: r[0], text: r[1], cls: r[2] || '' }; });
    const conv = result.convergence || {}, re = result.reynolds, fl = payload.fluid || {};
    let solver = KIND_LABEL[result.kind || payload.kind] || (result.kind || payload.kind);
    add('Solver', solver);
    if (result.kind === 'navier_stokes' || (payload.kind === 'navier_stokes')) {
      add('Convergence', (conv.converged ? 'converged' : 'NOT converged') + ': ' + conv.method + ', ' + conv.iterations + ' iteration(s), final relative residual ' + (conv.residual !== undefined ? Number(conv.residual).toExponential(2) : '\u2013') + ' (tolerance ' + (conv.tolerance !== undefined ? Number(conv.tolerance).toExponential(0) : '\u2013') + ')', conv.converged ? 'ok' : 'bad');
    }
    if (result.transient) {
      const t = result.transient;
      add('Time', t.steps + ' steps of ' + fmt(t.dt) + ' s (' + t.scheme + '), reached t = ' + fmt(t.t_reached) + ' s of ' + fmt(t.t_end) + ' s' + (t.completed ? '' : ' \u2013 INCOMPLETE (' + t.reason + ')'), t.completed ? 'ok' : 'bad');
    }
    add('Fluid', '\u03c1 = ' + fl.density + ', \u03bc = ' + fl.viscosity);
    if (re) add('Reynolds number', 'Re = ' + fmt(re.value) + '  (U = ' + fmt(re.velocity_ms) + ' m/s, L = ' + fmt(re.length_m) + ' m, length ' + re.length_source + ')');
    const nn = (result.nodes || payload.mesh.nodes).length, nt = (result.elements || payload.mesh.elements).length;
    add('Mesh', nn + ' nodes, ' + nt + ' triangles (P2 velocity, P1 pressure)');
    const bcs = bcSummary(ui, payload);
    if (bcs) add('Boundaries', bcs);
    (result.inlets || []).forEach(function (g) {
      add('Inlet flow ' + g.group, 'nominal ' + fmt(g.nominal_flow) + ' m\u00b3/s, delivered ' + fmt(g.delivered_flow) + ' m\u00b3/s');
    });
    Object.keys(result.integrals || {}).forEach(function (name) {
      const it = result.integrals[name];
      add(name, fmt(it.value) + ' ' + prettyUnit(it.unit) + (it.coefficient !== undefined ? '  (coefficient ' + fmt(it.coefficient) + ')' : ''));
    });
    (result.warnings || []).forEach(function (w) { add('Warning', w, 'warn'); });
    add('Scope', SCOPE_TEXT + ' Steady results are refused if they do not converge or if Re exceeds the hard cap.', 'key');
    add('Units', 'SI: m/s, Pa, 1/s, m\u00b2/s. Forces and flow rates are per unit depth' + (result.depth_m && result.depth_m !== 1 ? ' (depth ' + fmt(result.depth_m) + ' m applied)' : ' (1 m)') + '. Positive flow rate = leaving the domain.', 'units');
    add('Disclaimer', 'Independently verify \u2013 this is a comparison, not design approval.', 'verify');
    return rows;
  }

  global.cfdCore = {
    BC_COLOURS: BC_COLOURS, FIELDS: FIELDS, SCOPE_TEXT: SCOPE_TEXT,
    colour: css, rgb: rgb, fmt: fmt, prettyUnit: prettyUnit,
    fieldValues: fieldValues, valueRange: valueRange, hydrate: hydrate, compactBundle: compactBundle,
    makeView: makeView, suggestHeight: suggestHeight, buildLocator: buildLocator, valueAt: valueAt,
    boundaryEdges: boundaryEdges, contourSegments: contourSegments,
    project3d: project3d, drawPolys: drawPolys,
    renderResultFigure: renderResultFigure, drawGeometry: drawGeometry, captionRows: captionRows,
  };
})(typeof window !== 'undefined' ? window : globalThis);
