/* fea-core.js — shared by fea.html (standalone editor) and
 * worksheet.html (modal + figure). One colormap, one field renderer,
 * one fit-to-bounds transform, one max-magnitude helper. If the two
 * shells disagree here, the same fea block renders differently in the
 * editor and in the worksheet; that is the bug this file exists to
 * prevent.
 *
 * No dependencies. Loaded as a plain <script>; attaches its exports to
 * window so a non-module page can consume them. (Modules would be
 * cleaner, but the worksheet is one giant inline <script> and adding
 * type="module" there would change its execution timing.)
 */
(function (global) {
  "use strict";

  // viridis(t): t in [0, 1] -> "rgb(r,g,b)". Stops pinned by the
  // round-trip test; do not tune them without also tuning the test.
  function viridis(t) {
    t = Math.max(0, Math.min(1, t));
    const stops = [
      [0.000, 68, 1, 84], [0.250, 59, 82, 139], [0.500, 33, 145, 140],
      [0.750, 94, 201, 98], [1.000, 253, 231, 37],
    ];
    let a = stops[0], b = stops[stops.length - 1];
    for (let i = 0; i < stops.length - 1; i++) {
      if (t >= stops[i][0] && t <= stops[i + 1][0]) { a = stops[i]; b = stops[i + 1]; break; }
    }
    const span = b[0] - a[0] || 1;
    const u = (t - a[0]) / span;
    return `rgb(${Math.round(a[1] + u * (b[1] - a[1]))},${Math.round(a[2] + u * (b[2] - a[2]))},${Math.round(a[3] + u * (b[3] - a[3]))})`;
  }

  // fieldStats(field): { vmin, vmax, span }. span is guarded with || 1 so
  // a constant field (vmax === vmin) is drawn as a flat colour rather
  // than NaN. Both callers must agree on this guard; a copy that uses
  // `vmax - vmin` unguarded paints half the mesh black on a constant
  // field, which the round-trip test does not catch because the test's
  // field is non-constant.
  function fieldStats(field) {
    let vmin = Infinity, vmax = -Infinity;
    for (let i = 0; i < field.length; i++) {
      const v = field[i];
      if (v < vmin) vmin = v;
      if (v > vmax) vmax = v;
    }
    if (!isFinite(vmin)) { vmin = 0; vmax = 0; }
    return { vmin, vmax, span: (vmax - vmin) || 1 };
  }

  // maxAbsDisplacement(displacement): displacement is [[ux, uy], ...].
  // Returns max hypot(ux, uy), or 0 for an empty array.
  function maxAbsDisplacement(displacement) {
    let m = 0;
    for (let i = 0; i < displacement.length; i++) {
      const [ux, uy] = displacement[i];
      const h = Math.hypot(ux, uy);
      if (h > m) m = h;
    }
    return m;
  }

  // feaFieldFromResult(kind, result): the scalar field the colour map
  // paints. Elasticity -> |u|, conduction -> T. One place, so the
  // editor's legend and the worksheet's caption cannot disagree about
  // which quantity "max |u|" is.
  function feaFieldFromResult(kind, result) {
    if (!result) return [];
    if (kind === "elasticity") {
      return (result.displacement || []).map(([ux, uy]) => Math.hypot(ux, uy));
    }
    return (result.temperature || []).slice();
  }

  // feaFittedM2C(nodes, W, H, margin): model -> canvas transform that
  // fits nodes into (W, H) with `margin` px on every side. Same numbers
  // fea.html uses for its view transform; extracted so the worksheet
  // figure fits the mesh the same way the editor does.
  function feaFittedM2C(nodes, W, H, margin) {
    margin = margin == null ? 30 : margin;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (let i = 0; i < nodes.length; i++) {
      const [x, y] = nodes[i];
      if (x < minX) minX = x; if (x > maxX) maxX = x;
      if (y < minY) minY = y; if (y > maxY) maxY = y;
    }
    if (!isFinite(minX)) { minX = 0; maxX = 1; minY = 0; maxY = 1; }
    const w = Math.max(maxX - minX, 1e-9);
    const h = Math.max(maxY - minY, 1e-9);
    const scale = Math.min((W - 2 * margin) / w, (H - 2 * margin) / h);
    const ox = W / 2 - scale * (minX + maxX) / 2;
    const oy = H / 2 + scale * (minY + maxY) / 2;
    return function m2c(x, y) {
      return { x: ox + scale * x, y: oy - scale * y };
    };
  }

  // renderFieldToCanvas(field, nodes, elements, canvas, options):
  // fill P1 triangles with viridis((v - vmin) / span). Draws no grid,
  // no axes, no tooltip; the caller owns the surrounding chrome.
  //
  // options:
  //   m2c            (x, y) -> {x, y}  required
  //   vmin, vmax     optional; if absent, taken from fieldStats
  //   boundaries     optional [{a, b}, ...] of node indices; drawn with
  //                  boundaryStroke after the fill
  //   boundaryStroke optional CSS colour; default rgba(15,23,42,0.4)
  //   clear          optional; default true. Set false to overdraw.
  //
  // Returns { vmin, vmax, span } so the caller can build a legend.
  function renderFieldToCanvas(field, nodes, elements, canvas, options) {
    options = options || {};
    const m2c = options.m2c;
    if (typeof m2c !== "function") {
      throw new Error("renderFieldToCanvas: options.m2c is required");
    }
    const elementField = Array.isArray(options.elementField) ? options.elementField : null;
    const stats = fieldStats(elementField || field);
    const vmin = options.vmin != null ? options.vmin : stats.vmin;
    const vmax = options.vmax != null ? options.vmax : stats.vmax;
    const span = (vmax - vmin) || 1;

    const ctx = canvas.getContext("2d");
    if (options.clear !== false) ctx.clearRect(0, 0, canvas.width, canvas.height);

    for (let e = 0; e < elements.length; e++) {
      const [i, j, k] = elements[e];
      const v = elementField ? elementField[e] : (field[i] + field[j] + field[k]) / 3;
      const a = m2c(nodes[i][0], nodes[i][1]);
      const b = m2c(nodes[j][0], nodes[j][1]);
      const c = m2c(nodes[k][0], nodes[k][1]);
      ctx.fillStyle = viridis((v - vmin) / span);
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.lineTo(c.x, c.y);
      ctx.closePath();
      ctx.fill();
    }

    if (Array.isArray(options.boundaries) && options.boundaries.length) {
      ctx.strokeStyle = options.boundaryStroke || "rgba(15,23,42,0.4)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (const f of options.boundaries) {
        if (!f || f.a == null || f.b == null) continue;
        const a = m2c(nodes[f.a][0], nodes[f.a][1]);
        const b = m2c(nodes[f.b][0], nodes[f.b][1]);
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
      }
      ctx.stroke();
    }

    return { vmin, vmax, span };
  }

  // ====================================================================
  // Engineering-review helpers (shared by the editor's results view and the
  // worksheet figure). Everything below reads the stored {payload, result}
  // bundle only; nothing re-calls the engine.
  // ====================================================================

  // Facets are stored in the payload as {id, midpoint, nodes:[a,b], edge};
  // the editor's in-memory form is {id, a, b}. renderFieldToCanvas reads
  // f.a / f.b, so a stored payload's boundary_facets were silently skipped
  // (no outline in the worksheet figure). Normalise once, here.
  function normalizeFacets(list) {
    const out = [];
    for (const f of (list || [])) {
      if (!f) continue;
      let a = f.a, b = f.b;
      if ((a == null || b == null) && Array.isArray(f.nodes)) { a = f.nodes[0]; b = f.nodes[1]; }
      if (a == null || b == null) continue;
      out.push({ id: f.id, a: a, b: b, edge: f.edge });
    }
    return out;
  }

  function feaBBox(nodes) {
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (let i = 0; i < nodes.length; i++) {
      const x = nodes[i][0], y = nodes[i][1];
      if (x < minX) minX = x; if (x > maxX) maxX = x;
      if (y < minY) minY = y; if (y > maxY) maxY = y;
    }
    if (!isFinite(minX)) { minX = 0; maxX = 1; minY = 0; maxY = 1; }
    const w = maxX - minX, h = maxY - minY;
    return { minX, maxX, minY, maxY, w, h, diag: Math.hypot(w, h) };
  }

  // Node positions with the displacement scaled by mag. Render-only.
  function feaDisplacedNodes(nodes, displacement, mag) {
    if (!displacement || !displacement.length) return nodes;
    const m = mag == null ? 1 : mag;
    return nodes.map((n, i) => [n[0] + m * displacement[i][0], n[1] + m * displacement[i][1]]);
  }

  // A magnification at which the largest displacement is about `frac` of the
  // model's largest side, rounded down to 1-2-5. At x1 a 4e-2 displacement on
  // a unit body is a 4% move and the picture looks undeformed; the figure
  // must always say what factor it used.
  function feaAutoMagnification(nodes, displacement, frac) {
    const m = maxAbsDisplacement(displacement || []);
    if (!(m > 0)) return 1;
    const bb = feaBBox(nodes);
    const size = Math.max(bb.w, bb.h);
    if (!(size > 0)) return 1;
    const raw = (frac == null ? 0.08 : frac) * size / m;
    if (!(raw > 1)) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(raw)));
    const f = raw / p;
    return Math.max(1, (f >= 5 ? 5 : f >= 2 ? 2 : 1) * p);
  }

  function fmtNum(v) {
    if (v == null || !isFinite(v)) return String(v);
    if (v === 0) return "0";
    const a = Math.abs(v);
    if (a >= 1e4 || a < 1e-3) return Number(v).toExponential(2).replace(/\.?0+e/, "e");
    return String(Number(v.toPrecision(4)));
  }

  // Which side of the bounding box a facet lies on, or null.
  function facetSide(nodes, f, bb) {
    const tol = 1e-6 * Math.max(bb.w, bb.h, 1e-12);
    const A = nodes[f.a], B = nodes[f.b];
    if (Math.abs(A[0] - bb.minX) < tol && Math.abs(B[0] - bb.minX) < tol) return "left";
    if (Math.abs(A[0] - bb.maxX) < tol && Math.abs(B[0] - bb.maxX) < tol) return "right";
    if (Math.abs(A[1] - bb.minY) < tol && Math.abs(B[1] - bb.minY) < tol) return "bottom";
    if (Math.abs(A[1] - bb.maxY) < tol && Math.abs(B[1] - bb.maxY) < tol) return "top";
    return null;
  }

  const SIDE_ORDER = { left: 0, right: 1, bottom: 2, top: 3 };

  // Human-readable loads and supports, grouped so a 16-facet edge reads as one
  // phrase: { supports: ["pin ux=0 (left)", ...], loads: ["traction tx=1, ty=0 (right)"], body: "..."|null }
  function feaDescribeConditions(payload) {
    const nodes = payload.mesh.nodes;
    const facets = normalizeFacets(payload.mesh.boundary_facets);
    const byId = new Map(facets.map(f => [String(f.id), f]));
    const bb = feaBBox(nodes);
    const groups = { supports: new Map(), loads: new Map() };

    function add(kind, text, fid) {
      const f = byId.get(String(fid));
      const side = f ? facetSide(nodes, f, bb) : null;
      const loc = side || (f && f.edge != null ? "edge " + f.edge : "facet " + fid);
      if (!groups[kind].has(text)) groups[kind].set(text, new Set());
      groups[kind].get(text).add(loc);
    }
    const isE = payload.kind === "elasticity";

    for (const [fid, v] of Object.entries(payload.dirichlet || {})) {
      if (isE) {
        const parts = [];
        if (v[0] != null) parts.push("ux=" + fmtNum(v[0]));
        if (v[1] != null) parts.push("uy=" + fmtNum(v[1]));
        add("supports", "pin " + parts.join(", "), fid);
      } else {
        add("supports", "fixed T=" + fmtNum(v), fid);
      }
    }
    for (const [fid, v] of Object.entries(payload.neumann || {})) {
      if (isE) add("loads", "traction tx=" + fmtNum(v[0]) + ", ty=" + fmtNum(v[1]), fid);
      else add("loads", "flux q=" + fmtNum(v), fid);
    }
    for (const [fid, p] of Object.entries(payload.pressure || {})) {
      add("loads", "pressure p=" + fmtNum(p) + (p >= 0 ? " (compressive)" : " (tensile)"), fid);
    }
    for (const [fid, v] of Object.entries(payload.robin || {})) {
      add("loads", "convection h=" + fmtNum(v[0]) + ", T\u221e=" + fmtNum(v[1]), fid);
    }

    function flatten(map) {
      return Array.from(map.entries()).map(([text, locs]) => {
        const arr = Array.from(locs).sort((a, b) =>
          (SIDE_ORDER[a] == null ? 9 : SIDE_ORDER[a]) - (SIDE_ORDER[b] == null ? 9 : SIDE_ORDER[b]) ||
          String(a).localeCompare(String(b), undefined, { numeric: true }));
        return text + " (" + arr.join(", ") + ")";
      });
    }
    const bf = payload.body_force;
    const body = (isE && Array.isArray(bf) && (bf[0] || bf[1]))
      ? "body force fx=" + fmtNum(bf[0]) + ", fy=" + fmtNum(bf[1]) : null;
    return { supports: flatten(groups.supports), loads: flatten(groups.loads), body };
  }

  // Outward unit normal of a boundary facet (away from the one triangle that
  // owns it), in model coordinates.
  function buildEdgeOwner(elements) {
    const m = new Map();
    for (const t of elements) {
      for (let q = 0; q < 3; q++) {
        const a = t[q], b = t[(q + 1) % 3], c = t[(q + 2) % 3];
        m.set(a < b ? a + "_" + b : b + "_" + a, c);
      }
    }
    return m;
  }
  function facetOutwardNormal(nodes, owner, f) {
    const A = nodes[f.a], B = nodes[f.b];
    const dx = B[0] - A[0], dy = B[1] - A[1];
    const L = Math.hypot(dx, dy) || 1;
    let nx = dy / L, ny = -dx / L;
    const c = owner.get(f.a < f.b ? f.a + "_" + f.b : f.b + "_" + f.a);
    if (c != null) {
      const C = nodes[c];
      if (nx * (C[0] - (A[0] + B[0]) / 2) + ny * (C[1] - (A[1] + B[1]) / 2) > 0) { nx = -nx; ny = -ny; }
    }
    return { nx, ny, L };
  }

  // Global equilibrium from the stored bundle: applied loads + reactions = 0
  // (forces and the moment about the origin). This is the test that means
  // something. The reactions alone are NOT zero on a loaded body, so a
  // "SigmaFx = 0" tick on them is a false alarm. Returns null when the bundle
  // has no reactions (conduction, or a fully free body).
  function feaEquilibrium(payload, result) {
    if (!payload || payload.kind !== "elasticity" || !result || !result.reactions || !result.reactions.sum) return null;
    const nodes = payload.mesh.nodes, elements = payload.mesh.elements;
    const facets = normalizeFacets(payload.mesh.boundary_facets);
    const byId = new Map(facets.map(f => [String(f.id), f]));
    const owner = buildEdgeOwner(elements);
    let fx = 0, fy = 0, mz = 0;
    function addNodal(n, Fx, Fy) { fx += Fx; fy += Fy; mz += nodes[n][0] * Fy - nodes[n][1] * Fx; }

    for (const [fid, t] of Object.entries(payload.neumann || {})) {
      const f = byId.get(String(fid)); if (!f) return null;
      const L = Math.hypot(nodes[f.b][0] - nodes[f.a][0], nodes[f.b][1] - nodes[f.a][1]);
      addNodal(f.a, t[0] * L / 2, t[1] * L / 2); addNodal(f.b, t[0] * L / 2, t[1] * L / 2);
    }
    for (const [fid, p] of Object.entries(payload.pressure || {})) {
      const f = byId.get(String(fid)); if (!f) return null;
      const n = facetOutwardNormal(nodes, owner, f);
      const Fx = -p * n.nx * n.L / 2, Fy = -p * n.ny * n.L / 2;   // traction = -p n, as fea.py applies it
      addNodal(f.a, Fx, Fy); addNodal(f.b, Fx, Fy);
    }
    const bf = payload.body_force;
    if (Array.isArray(bf) && (bf[0] || bf[1])) {
      for (const [i, j, k] of elements) {
        const A = Math.abs((nodes[j][0] - nodes[i][0]) * (nodes[k][1] - nodes[i][1]) -
                           (nodes[k][0] - nodes[i][0]) * (nodes[j][1] - nodes[i][1])) / 2;
        for (const n of [i, j, k]) addNodal(n, bf[0] * A / 3, bf[1] * A / 3);
      }
    }
    const R = result.reactions.sum;
    const res = { fx: fx + R.fx, fy: fy + R.fy, mz: mz + R.mz };
    const bb = feaBBox(nodes);
    const fScale = Math.max(Math.abs(fx), Math.abs(fy), Math.abs(R.fx), Math.abs(R.fy), 1e-300);
    const mScale = Math.max(fScale * Math.max(bb.diag, 1e-300), Math.abs(mz), Math.abs(R.mz));
    const ok = Math.abs(res.fx) <= 1e-6 * fScale && Math.abs(res.fy) <= 1e-6 * fScale &&
               Math.abs(res.mz) <= 1e-6 * mScale;
    return { applied: { fx, fy, mz }, reactions: { fx: R.fx, fy: R.fy, mz: R.mz }, residual: res, ok };
  }

  // Closed-form comparison where one exists: a rectangle pinned ux=0 on the
  // left and uy=0 on the bottom with a uniform traction tx on the right is
  // uniaxial tension, and the displacement field is linear:
  //   plane stress:  eps_x = s/E,            eps_y = -nu s/E
  //   plane strain:  eps_x = s(1-nu^2)/E,    eps_y = -nu(1+nu) s/E
  // P1 triangles reproduce a linear field exactly, so agreement to rounding
  // verifies the load and BC wiring and the element; it says nothing about
  // mesh adequacy for any other geometry. Returns null when the model is not
  // this rig.
  function feaVerification(payload, result) {
    if (!payload || payload.kind !== "elasticity" || !result || !result.displacement) return null;
    const nodes = payload.mesh.nodes, elements = payload.mesh.elements;
    const facets = normalizeFacets(payload.mesh.boundary_facets);
    if (!facets.length) return null;
    const bb = feaBBox(nodes);
    if (!(bb.w > 0 && bb.h > 0)) return null;
    const bf = payload.body_force;
    if ((Array.isArray(bf) && (bf[0] || bf[1])) || Object.keys(payload.pressure || {}).length) return null;

    const dir = payload.dirichlet || {}, neu = payload.neumann || {};
    const left = [], right = [], bottom = [];
    for (const f of facets) {
      const s = facetSide(nodes, f, bb);
      if (s === "left") left.push(f); else if (s === "right") right.push(f);
      else if (s === "bottom") bottom.push(f); else if (s === "top") { /* free */ }
      else return null;                       // slanted / notched boundary: not a rectangle
    }
    let area = 0;
    for (const [i, j, k] of elements) {
      area += Math.abs((nodes[j][0] - nodes[i][0]) * (nodes[k][1] - nodes[i][1]) -
                       (nodes[k][0] - nodes[i][0]) * (nodes[j][1] - nodes[i][1])) / 2;
    }
    if (Math.abs(area - bb.w * bb.h) > 1e-6 * bb.w * bb.h) return null;

    const ids = (arr) => new Set(arr.map(f => String(f.id)));
    const L = ids(left), R = ids(right), B = ids(bottom);
    const dirKeys = Object.keys(dir), neuKeys = Object.keys(neu);
    if (dirKeys.length !== L.size + B.size || neuKeys.length !== R.size) return null;
    for (const k of dirKeys) {
      const v = dir[k];
      if (L.has(k)) { if (!(v[0] === 0 && v[1] == null)) return null; }
      else if (B.has(k)) { if (!(v[0] == null && v[1] === 0)) return null; }
      else return null;
    }
    let sigma = null;
    for (const k of neuKeys) {
      if (!R.has(k)) return null;
      const t = neu[k];
      if (t[1] !== 0) return null;
      if (sigma === null) sigma = t[0]; else if (t[0] !== sigma) return null;
    }
    if (sigma === null || sigma === 0) return null;

    const mat = payload.material || {};
    const E = Number(mat.E), nu = Number(mat.nu);
    const strain = mat.plane === "plane_strain";
    const exx = strain ? sigma * (1 - nu * nu) / E : sigma / E;
    const eyy = strain ? -nu * (1 + nu) * sigma / E : -nu * sigma / E;
    let exactMax = 0, nodalErr = 0;
    for (let i = 0; i < nodes.length; i++) {
      const ux = exx * (nodes[i][0] - bb.minX), uy = eyy * (nodes[i][1] - bb.minY);
      exactMax = Math.max(exactMax, Math.hypot(ux, uy));
      nodalErr = Math.max(nodalErr, Math.hypot(result.displacement[i][0] - ux, result.displacement[i][1] - uy));
    }
    const feaMax = maxAbsDisplacement(result.displacement);
    const relMax = exactMax > 0 ? Math.abs(feaMax - exactMax) / exactMax : 0;
    const relNodal = exactMax > 0 ? nodalErr / exactMax : 0;
    return {
      title: "uniaxial tension of a rectangle (" + (strain ? "plane strain" : "plane stress") + ")",
      sigma, exx, eyy, closedMax: exactMax, feaMax, relMax, relNodal,
      ok: relMax < 1e-6 && relNodal < 1e-6,
    };
  }

  // ---- mesh-refinement study (engine: fea.convergence_study) ----------
  // A study is only meaningful for the mesh it was run on. The bundle stores it
  // beside the result; if the payload's mesh no longer matches level 0 (a
  // stale study from before an edit), it is ignored, never shown.
  function feaStudyIsCurrent(payload, study) {
    return !!(study && study.status === "ok" && Array.isArray(study.levels) && study.levels.length >= 2 &&
              study.kind === payload.kind && study.levels[0].nodes === payload.mesh.nodes.length &&
              study.levels[0].elements === payload.mesh.elements.length);
  }

  const STUDY_LABEL = { energy: "energy", max_u: "max |u|", max_T: "max |T|" };

  function studyLines(study) {
    const rows = study.levels, last = rows.length - 1;
    const lines = [];
    lines.push("Mesh study: stored mesh + " + last + " midpoint refinement" + (last > 1 ? "s" : "") +
               " (" + rows.map(r => r.dof).join(" \u2192 ") + " DOF)" +
               (study.truncated ? "; stopped early at the " + study.max_dof + " DOF cap" : ""));
    let ok = true;
    for (const [name, sr] of Object.entries(study.series)) {
      const v = sr.values;
      let txt = (STUDY_LABEL[name] || name) + ": " + v[0].toExponential(3) + " \u2192 " + v[last].toExponential(3) +
                "; change on the last refinement " + (100 * (sr.rel_change_last || 0)).toExponential(1) + " %";
      if (sr.status === "invariant") txt += " \u2014 unchanged by refinement (the solution is exactly representable by the element)";
      else if (sr.status === "converging") txt += " \u2014 observed order " + sr.order.toFixed(2) + ", Richardson estimate " +
        sr.extrapolated.toExponential(3) + " (estimated remaining change " + (100 * sr.est_error_rel).toExponential(1) + " %)";
      else if (sr.status === "irregular") { txt += " \u2014 observed order " + sr.order.toFixed(2) + " is outside 0.5\u20134, so no extrapolation is offered (not yet asymptotic, or a singularity)"; ok = false; }
      else if (sr.status === "not_monotone") { txt += " \u2014 NOT converging monotonically: mesh too coarse or a singularity; investigate"; ok = false; }
      else { txt += " \u2014 two meshes show a change but not an order; use at least 2 refinements"; ok = false; }
      lines.push(txt);
    }
    return { lines, ok };
  }

  // value / finest-mesh value against DOF (log x): every converging quantity
  // flattens onto 1, so convergence reads at a glance. A Richardson estimate is
  // drawn as a hollow diamond at the finest DOF.
  function feaDrawConvergencePlot(canvas, study) {
    const ctx = canvas.getContext("2d"), W = canvas.width, H = canvas.height;
    ctx.clearRect(0, 0, W, H); ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, W, H);
    const rows = study.levels, last = rows.length - 1;
    const dofs = rows.map(r => r.dof);
    const COL = { energy: "#1d4ed8", max_u: "#b45309", max_T: "#b45309" };
    const series = Object.entries(study.series).map(([name, sr]) => {
      const ref = sr.values[last] || 1;
      return { name, sr, ref, y: sr.values.map(x => x / ref),
               ex: sr.extrapolated != null ? sr.extrapolated / ref : null };
    });
    let ymin = 1, ymax = 1;
    for (const q of series) { for (const y of q.y) { ymin = Math.min(ymin, y); ymax = Math.max(ymax, y); }
                              if (q.ex != null) { ymin = Math.min(ymin, q.ex); ymax = Math.max(ymax, q.ex); } }
    if (ymax - ymin < 1e-6) { ymin -= 0.01; ymax += 0.01; }
    const pad = 0.08 * (ymax - ymin); ymin -= pad; ymax += pad;
    const L = 58, R = W - 18, T = 34, B = H - 42;
    const lx0 = Math.log10(dofs[0]), lx1 = Math.log10(dofs[last]) || lx0 + 1;
    const X = (d) => L + (Math.log10(d) - lx0) / ((lx1 - lx0) || 1) * (R - L - 12);
    const Y = (v) => B - (v - ymin) / (ymax - ymin) * (B - T);

    ctx.strokeStyle = "#94a3b8"; ctx.lineWidth = 1; ctx.strokeRect(L + 0.5, T + 0.5, R - L, B - T);
    ctx.font = "11px system-ui, sans-serif"; ctx.fillStyle = "#334155";
    ctx.textAlign = "center"; ctx.textBaseline = "top";
    for (const d of dofs) { ctx.fillText(String(d), X(d), B + 4); ctx.beginPath(); ctx.moveTo(X(d), B); ctx.lineTo(X(d), B + 3); ctx.stroke(); }
    ctx.fillText("degrees of freedom (log scale)", (L + R) / 2, B + 20);
    ctx.textAlign = "right"; ctx.textBaseline = "middle";
    for (let i = 0; i <= 4; i++) { const v = ymin + (ymax - ymin) * i / 4; ctx.fillText(v.toPrecision(4), L - 6, Y(v)); }
    ctx.save(); ctx.translate(12, (T + B) / 2); ctx.rotate(-Math.PI / 2); ctx.textAlign = "center";
    ctx.fillText("value / finest-mesh value", 0, 0); ctx.restore();

    ctx.setLineDash([4, 3]); ctx.strokeStyle = "#64748b"; ctx.beginPath(); ctx.moveTo(L, Y(1)); ctx.lineTo(R, Y(1)); ctx.stroke(); ctx.setLineDash([]);

    let lgx = L + 4;
    series.forEach((q, si) => {
      const col = COL[q.name] || "#0f766e";
      ctx.strokeStyle = col; ctx.fillStyle = col; ctx.lineWidth = 1.75; ctx.beginPath();
      q.y.forEach((y, i) => { const x = X(dofs[i]); if (i) ctx.lineTo(x, Y(y)); else ctx.moveTo(x, Y(y)); }); ctx.stroke();
      q.y.forEach((y, i) => { const x = X(dofs[i]), yy = Y(y); ctx.beginPath();
        if (si === 0) ctx.arc(x, yy, 3.5, 0, Math.PI * 2); else ctx.rect(x - 3.5, yy - 3.5, 7, 7); ctx.fill(); });
      if (q.ex != null) { const x = X(dofs[last]) + 8, yy = Y(q.ex); ctx.lineWidth = 1.5; ctx.beginPath();
        ctx.moveTo(x, yy - 5); ctx.lineTo(x + 5, yy); ctx.lineTo(x, yy + 5); ctx.lineTo(x - 5, yy); ctx.closePath(); ctx.stroke(); }
      ctx.textAlign = "left"; ctx.textBaseline = "middle"; ctx.font = "11px system-ui, sans-serif";
      ctx.beginPath(); if (si === 0) ctx.arc(lgx + 4, 16, 3.5, 0, Math.PI * 2); else ctx.rect(lgx, 12.5, 7, 7); ctx.fill();
      const lab = STUDY_LABEL[q.name] || q.name; ctx.fillStyle = "#334155"; ctx.fillText(lab, lgx + 12, 16); lgx += 24 + ctx.measureText(lab).width;
    });
    if (series.some(q => q.ex != null)) { ctx.fillStyle = "#334155"; ctx.textAlign = "left"; ctx.fillText("\u25c7 Richardson estimate", lgx + 6, 16); }
  }

  // ---- colour quantities --------------------------------------------
  // One definition of what each "Colour by" choice paints, for the editor and
  // the worksheet. (The editor previously ignored its selector: u_x and u_y
  // relabelled the legend but still painted |u|.)
  const QUANTITY_LABEL = {
    u_mag: "|u|", u_x: "u_x", u_y: "u_y", T: "T",
    zz: "ZZ error energy density (per element)",
    zz_contrib: "ZZ error contribution e\u00b2 (per element; what adaptive refinement marks)",
  };

  // Per-element ZZ error energy density e_e^2 / A_e, or null when the result
  // carries no estimator (older stored bundles).
  // Two different questions, two different fields. Density (e^2 / A) shows how
  // wrong the solution is locally; contribution (e^2) is each element's share
  // of eta^2 and is what Dorfler marking sorts on. They diverge wherever element
  // sizes vary, and the reddest density element is often NOT the one that most
  // needs refining.
  function feaEstimatorElementField(result, contribution) {
    const est = result && result.estimator;
    if (!est || !Array.isArray(est.element_error_sq) || !Array.isArray(est.element_area)) return null;
    if (contribution) return est.element_error_sq.slice();
    return est.element_error_sq.map((e2, i) => e2 / (est.element_area[i] || 1));
  }

  // Per-element field for quantities that live on elements; null for nodal ones.
  function feaQuantityElement(result, quantity) {
    if (quantity === "zz") return feaEstimatorElementField(result, false);
    if (quantity === "zz_contrib") return feaEstimatorElementField(result, true);
    return null;
  }

  // Nodal values for a quantity. For "zz" this is the area-weighted mean of the
  // element densities around each node (used for the legend tick and probes;
  // the picture itself paints the per-element values).
  function feaQuantityNodal(kind, result, quantity, mesh) {
    if (!result) return [];
    if (kind === "conduction") return (result.temperature || []).slice();
    const d = result.displacement || [];
    if (quantity === "u_x") return d.map(v => v[0]);
    if (quantity === "u_y") return d.map(v => v[1]);
    if (quantity === "zz" || quantity === "zz_contrib") {
      const el = feaEstimatorElementField(result, quantity === "zz_contrib");
      const elements = (mesh && mesh.elements) || result.elements;
      if (!el || !elements) return [];
      const area = result.estimator.element_area;
      const num = new Array(d.length).fill(0), den = new Array(d.length).fill(0);
      elements.forEach((t, e) => { for (const n of t) { num[n] += area[e] * el[e]; den[n] += area[e]; } });
      return num.map((v, i) => den[i] > 0 ? v / den[i] : 0);
    }
    return d.map(v => Math.hypot(v[0], v[1]));
  }

  // Effectivity of the ZZ estimate = eta / (true energy-norm error). The true
  // error is unknown in use, so it is estimated from the mesh study:
  //   ||e||^2 = 2 (U_ref - U_h)   (Galerkin orthogonality: fixed loads, zero
  //   prescribed displacement), with U_ref the study's Richardson energy.
  // Against fine-mesh reference solutions this reproduced the true error to
  // within about 3 % on three test problems. Returns null whenever the
  // identity does not apply or the study cannot supply a reference.
  function feaEffectivity(payload, result, study) {
    if (!payload || payload.kind !== "elasticity" || !result || !result.estimator) return null;
    if (!study || !feaStudyIsCurrent(payload, study)) return null;
    for (const v of Object.values(payload.dirichlet || {})) {
      if (Array.isArray(v) && v.some(c => c != null && c !== 0)) return null;   // prescribed non-zero displacement
    }
    const sr = study.series && study.series.energy;
    if (!sr || sr.status !== "converging" || sr.extrapolated == null) return null;
    const u0 = sr.values[0], uref = sr.extrapolated;
    if (!(uref > u0)) return null;
    const trueErr = Math.sqrt(2 * (uref - u0));
    const eta = result.estimator.error_norm;
    return { value: eta / trueErr, eta: eta, estimatedTrueError: trueErr };
  }

  // The worksheet's error figure: density (left) and contribution (right) on
  // the undeformed mesh, each with its own colour bar, so the two cannot be
  // confused. Refinement acts on the right-hand panel.
  function feaRenderErrorFigure(canvas, payload, result) {
    const dens = feaEstimatorElementField(result, false), contrib = feaEstimatorElementField(result, true);
    if (!dens || !contrib) return null;
    const W = canvas.width, H = canvas.height, BAR = 40, HEAD = 22, PW = W / 2;
    const nodes = payload.mesh.nodes, elements = payload.mesh.elements;
    const facets = normalizeFacets(payload.mesh.boundary_facets);
    const m2c0 = feaFittedM2C(nodes, PW, H - BAR - HEAD, 24);
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, W, H);
    const panels = [
      { field: dens, dx: 0, title: "error density e\u00b2/A  (how wrong, locally)" },
      { field: contrib, dx: PW, title: "error contribution e\u00b2  (what refinement marks)" },
    ];
    const out = [];
    for (const pn of panels) {
      const m2c = (x, y) => { const q = m2c0(x, y); return { x: q.x + pn.dx, y: q.y + HEAD }; };
      const st = renderFieldToCanvas([], nodes, elements, canvas, {
        m2c, elementField: pn.field, boundaries: facets, boundaryStroke: "rgba(15,23,42,0.45)", clear: false });
      const x0 = pn.dx + 28, x1 = pn.dx + PW - 28, y0 = H - BAR + 8, bh = 9;
      ctx.fillStyle = "#0f172a"; ctx.font = "600 11px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "top";
      ctx.fillText(pn.title, pn.dx + PW / 2, 4);
      for (let x = 0; x < x1 - x0; x++) { ctx.fillStyle = viridis(x / (x1 - x0 - 1)); ctx.fillRect(x0 + x, y0, 1, bh); }
      ctx.strokeStyle = "rgba(15,23,42,0.5)"; ctx.lineWidth = 1; ctx.strokeRect(x0 + 0.5, y0 + 0.5, x1 - x0 - 1, bh);
      ctx.fillStyle = "#334155"; ctx.font = "11px system-ui, sans-serif";
      ctx.textAlign = "left";  ctx.fillText(st.vmin.toExponential(2), x0, y0 + bh + 3);
      ctx.textAlign = "right"; ctx.fillText(st.vmax.toExponential(2), x1, y0 + bh + 3);
      out.push(st);
    }
    return out;
  }

  // ---- adaptive refinement (engine: fea.adaptive_comparison) --------------
  function feaAdaptiveIsCurrent(payload, ad) {
    return !!(ad && ad.status === "ok" && Array.isArray(ad.levels) && ad.levels.length >= 2 &&
              payload.kind === "elasticity" && ad.levels[0].nodes === payload.mesh.nodes.length &&
              ad.levels[0].elements === payload.mesh.elements.length);
  }

  // Least-squares slope of log(y) against log(x) over the last n rows.
  function feaLogSlope(rows, key, n) {
    const r = rows.slice(-n).filter(x => x[key] > 0 && x.dof > 0);
    if (r.length < 2) return null;
    const lx = r.map(x => Math.log(x.dof)), ly = r.map(x => Math.log(x[key]));
    const mx = lx.reduce((a, b) => a + b, 0) / lx.length, my = ly.reduce((a, b) => a + b, 0) / ly.length;
    let num = 0, den = 0;
    for (let i = 0; i < lx.length; i++) { num += (lx[i] - mx) * (ly[i] - my); den += (lx[i] - mx) ** 2; }
    return den > 0 ? num / den : null;
  }

  function adaptiveLines(payload, result) {
    const ad = result.adaptive, st = result.study, sm = ad.summary || {};
    const ar = ad.levels, ur = st.levels, last = ar.length - 1;
    const lines = [];
    lines.push("Adaptive refinement (D\u00f6rfler \u03b8 = " + ad.theta + " on the element error contribution, newest-vertex bisection): " +
               (ar.length - 1) + " steps, " + ar.map(r => r.dof).join(" \u2192 ") + " DOF");
    let ok = true;
    if (sm.eta_ratio_at_equal_dof != null) {
      const r = sm.eta_ratio_at_equal_dof;
      let t = "\u03b7 at the uniform study\u2019s final " + ur[ur.length - 1].dof + " DOF: uniform " + ur[ur.length - 1].eta.toExponential(2) +
              ", adaptive " + (ur[ur.length - 1].eta / r).toExponential(2) + " (" + r.toFixed(2) + "\u00d7 lower)";
      if (sm.dof_saving != null) t += "; adaptive reaches the uniform final \u03b7 with about " + Math.round(sm.dof_to_match_uniform_eta) +
                                      " DOF (" + sm.dof_saving.toFixed(2) + "\u00d7 fewer)";
      if (r < 1.05) { t += " \u2014 no clear gain from adaptive refinement on this problem"; ok = false; }
      lines.push(t);
    }
    const su = feaLogSlope(ur, "eta", 3), sa = feaLogSlope(ar, "eta", 4);
    if (su != null && sa != null) lines.push("Log-log slope of \u03b7 against DOF: uniform " + su.toFixed(2) + ", adaptive " + sa.toFixed(2) +
                                              " (the optimum for P1 in the energy norm is \u22120.50; a shallower uniform slope signals a singularity)");
    lines.push("Smallest element angle: " + Math.min(...ar.map(r => r.min_angle)).toFixed(1) + "\u00b0 across the adaptive meshes (bisection does not degrade it below the starting mesh)");
    return { lines, ok };
  }

  // eta against DOF on shared log-log axes: uniform and adaptive together, with
  // the optimal slope for reference.
  function feaDrawAdaptivePlot(canvas, study, ad) {
    const ctx = canvas.getContext("2d"), W = canvas.width, H = canvas.height;
    ctx.clearRect(0, 0, W, H); ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, W, H);
    const U = study.levels.filter(r => r.eta > 0), A = ad.levels.filter(r => r.eta > 0);
    const all = U.concat(A);
    if (!all.length) return;
    const xs = all.map(r => Math.log10(r.dof)), ys = all.map(r => Math.log10(r.eta));
    let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    if (x1 - x0 < 1e-9) { x0 -= 0.5; x1 += 0.5; }
    if (y1 - y0 < 1e-9) { y0 -= 0.5; y1 += 0.5; }
    const py = 0.08 * (y1 - y0); y0 -= py; y1 += py;
    const L = 62, R = W - 16, T = 34, B = H - 44;
    const X = (d) => L + (Math.log10(d) - x0) / (x1 - x0) * (R - L);
    const Y = (e) => B - (Math.log10(e) - y0) / (y1 - y0) * (B - T);
    ctx.strokeStyle = "#94a3b8"; ctx.lineWidth = 1; ctx.strokeRect(L + 0.5, T + 0.5, R - L, B - T);
    ctx.font = "11px system-ui, sans-serif"; ctx.fillStyle = "#334155";
    ctx.textAlign = "center"; ctx.textBaseline = "top";
    for (let k = Math.ceil(x0); k <= Math.floor(x1); k++) { const x = L + (k - x0) / (x1 - x0) * (R - L);
      ctx.beginPath(); ctx.moveTo(x, B); ctx.lineTo(x, B + 3); ctx.stroke(); ctx.fillText("1e" + k, x, B + 4); }
    ctx.fillText("degrees of freedom (log scale)", (L + R) / 2, B + 20);
    ctx.textAlign = "right"; ctx.textBaseline = "middle";
    for (let i = 0; i <= 4; i++) { const ly = y0 + (y1 - y0) * i / 4; ctx.fillText(Math.pow(10, ly).toExponential(1), L - 6, B - (ly - y0) / (y1 - y0) * (B - T)); }
    ctx.save(); ctx.translate(12, (T + B) / 2); ctx.rotate(-Math.PI / 2); ctx.textAlign = "center";
    ctx.fillText("\u03b7 (estimated energy-norm error)", 0, 0); ctx.restore();

    // optimal slope -1/2, anchored at the shared first point
    const a0 = U[0] || A[0];
    ctx.setLineDash([4, 3]); ctx.strokeStyle = "#94a3b8"; ctx.beginPath();
    ctx.moveTo(X(a0.dof), Y(a0.eta));
    const dEnd = Math.pow(10, x1); ctx.lineTo(X(dEnd), Y(a0.eta * Math.pow(dEnd / a0.dof, -0.5))); ctx.stroke(); ctx.setLineDash([]);

    const draw = (rows, col, square) => {
      ctx.strokeStyle = col; ctx.fillStyle = col; ctx.lineWidth = 1.75; ctx.beginPath();
      rows.forEach((r, i) => { if (i) ctx.lineTo(X(r.dof), Y(r.eta)); else ctx.moveTo(X(r.dof), Y(r.eta)); }); ctx.stroke();
      rows.forEach(r => { ctx.beginPath(); if (square) ctx.rect(X(r.dof) - 3.5, Y(r.eta) - 3.5, 7, 7); else ctx.arc(X(r.dof), Y(r.eta), 3.5, 0, Math.PI * 2); ctx.fill(); });
    };
    draw(U, "#1d4ed8", false); draw(A, "#c2410c", true);
    const su = feaLogSlope(U, "eta", 3), sa = feaLogSlope(A, "eta", 4);
    ctx.textAlign = "left"; ctx.textBaseline = "middle"; ctx.font = "11px system-ui, sans-serif";
    let lx = L + 4;
    [["uniform" + (su != null ? " (slope " + su.toFixed(2) + ")" : ""), "#1d4ed8", false],
     ["adaptive" + (sa != null ? " (slope " + sa.toFixed(2) + ")" : ""), "#c2410c", true],
     ["- - optimal \u22120.50", "#64748b", null]].forEach(([lab, col, sq]) => {
      ctx.fillStyle = col; if (sq === false) { ctx.beginPath(); ctx.arc(lx + 4, 16, 3.5, 0, Math.PI * 2); ctx.fill(); }
      else if (sq === true) ctx.fillRect(lx + 0.5, 12.5, 7, 7);
      ctx.fillStyle = "#334155"; ctx.fillText(lab, lx + (sq === null ? 0 : 12), 16); lx += (sq === null ? 0 : 12) + ctx.measureText(lab).width + 14; });
  }

  // The final adaptive mesh: where the degrees of freedom went (left), and the
  // error on it as density (middle) and contribution (right). After adaptation
  // the contribution is nearly even across elements, which is what marking
  // aims for, while the density is still highest on the smallest elements: the
  // reddest density element is not the one that most needs refining.
  function feaRenderMeshFigure(canvas, ad) {
    const fm = ad && ad.final_mesh; if (!fm) return null;
    const W = canvas.width, H = canvas.height, ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, W, H); ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, W, H);
    const haveErr = Array.isArray(fm.element_error_sq) && Array.isArray(fm.element_area);
    const nP = haveErr ? 3 : 1, PW = W / nP, HEAD = 22, FOOT = 22;
    const m2c0 = feaFittedM2C(fm.nodes, PW, H - HEAD - FOOT, 16);
    const titles = ["final adaptive mesh: " + fm.elements.length + " elements, " + 2 * fm.nodes.length + " DOF",
                    "error density e\u00b2/A (log colour scale)", "error contribution e\u00b2, marked (log colour scale)"];
    ctx.font = "600 11px system-ui, sans-serif"; ctx.fillStyle = "#0f172a"; ctx.textAlign = "center"; ctx.textBaseline = "top";
    for (let pi = 0; pi < nP; pi++) {
      const dx = pi * PW;
      const m2c = (x, y) => { const q = m2c0(x, y); return { x: q.x + dx, y: q.y + HEAD }; };
      ctx.fillStyle = "#0f172a"; ctx.font = "600 11px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "top";
      ctx.fillText(titles[pi], dx + PW / 2, 4);
      if (pi === 0) {
        ctx.strokeStyle = "rgba(30,41,59,0.8)"; ctx.lineWidth = 0.6; ctx.beginPath();
        for (const [i, j, k] of fm.elements) {
          const a = m2c(fm.nodes[i][0], fm.nodes[i][1]), b = m2c(fm.nodes[j][0], fm.nodes[j][1]), c = m2c(fm.nodes[k][0], fm.nodes[k][1]);
          ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.lineTo(c.x, c.y); ctx.closePath();
        }
        ctx.stroke();
      } else {
        const raw = pi === 1 ? fm.element_error_sq.map((e, i) => e / (fm.element_area[i] || 1)) : fm.element_error_sq;
        // A few elements dominate by orders of magnitude; a linear scale paints everything else one colour.
        const field = raw.map(v => Math.log10(Math.max(v, 1e-300)));
        const st = renderFieldToCanvas([], fm.nodes, fm.elements, canvas, { m2c, elementField: field, clear: false });
        const x0 = dx + 24, x1 = dx + PW - 24, y0 = H - FOOT + 3, bh = 6;
        for (let x = 0; x < x1 - x0; x++) { ctx.fillStyle = viridis(x / (x1 - x0 - 1)); ctx.fillRect(x0 + x, y0, 1, bh); }
        ctx.fillStyle = "#334155"; ctx.font = "10px system-ui, sans-serif"; ctx.textBaseline = "top";
        ctx.textAlign = "left"; ctx.fillText(Math.pow(10, st.vmin).toExponential(1), x0, y0 + bh + 1);
        ctx.textAlign = "right"; ctx.fillText(Math.pow(10, st.vmax).toExponential(1), x1, y0 + bh + 1);
      }
    }
    return true;
  }

  // One place that words every caption line, so the editor panel and the
  // worksheet figure cannot disagree. Plain strings; callers escape.
  function feaCaptionData(payload, result, magnification) {
    const isE = payload.kind === "elasticity";
    const mat = payload.material || {};
    const nodes = payload.mesh.nodes;
    const cond = feaDescribeConditions(payload);
    const eq = feaEquilibrium(payload, result);
    const ver = feaVerification(payload, result);
    const conv = result.convergence || {};
    const dof = isE ? 2 * nodes.length : nodes.length;
    const mag = magnification == null ? 1 : magnification;
    const out = {};

    out.material = isE
      ? "Elasticity \u00b7 " + (mat.plane === "plane_strain" ? "plane strain" : "plane stress") +
        " \u00b7 E = " + fmtNum(mat.E) + " \u00b7 \u03bd = " + fmtNum(mat.nu) +
        (mat.name ? " \u00b7 " + mat.name : "")
      : "Conduction \u00b7 k = " + fmtNum(mat.k);
    out.thickness = isE
      ? (mat.plane === "plane_strain"
          ? "Unit depth (plane strain): loads are per unit length of the out-of-plane direction."
          : "Thickness t = 1 (the solver is per unit thickness and has no thickness input): loads are force per unit length of edge.")
      : null;
    out.loads = cond.loads.slice();
    if (cond.body) out.loads.push(cond.body);
    out.supports = cond.supports.slice();
    out.mesh = "P1 triangles \u00b7 " + nodes.length + " nodes \u00b7 " + payload.mesh.elements.length +
               " elements \u00b7 " + dof + " DOF";
    const trueMax = isE
      ? maxAbsDisplacement(result.displacement || [])
      : Math.max(0, ...(result.temperature || []).map(Math.abs));
    out.metric = (isE ? "max |u| = " : "max |T| = ") + trueMax.toExponential(2) + " (true value)";
    out.magnification = (isE && mag !== 1)
      ? "Deformed shape drawn at \u00d7" + fmtNum(mag) + " magnification (exaggerated; dashed outline = undeformed)"
      : (isE ? "Deformed shape drawn at true scale (\u00d71); dashed outline = undeformed" : null);
    out.equilibrium = eq
      ? (eq.ok ? "\u2713 " : "\u2717 ") + "Global equilibrium (applied + reactions): \u0394Fx = " + eq.residual.fx.toExponential(1) +
        ", \u0394Fy = " + eq.residual.fy.toExponential(1) + ", \u0394M = " + eq.residual.mz.toExponential(1) +
        "  [\u03a3 applied Fx = " + fmtNum(eq.applied.fx) + ", Fy = " + fmtNum(eq.applied.fy) +
        "; \u03a3 reactions Fx = " + fmtNum(eq.reactions.fx) + ", Fy = " + fmtNum(eq.reactions.fy) + "]"
      : null;
    out.equilibriumOk = eq ? eq.ok : null;
    const study = feaStudyIsCurrent(payload, result.study) ? result.study : null;
    out.residual = "solve residual = " + (conv.residual || 0).toExponential(2) +
                   " \u2014 linear solve residual, not a mesh-convergence measure" +
                   (study ? " (see the mesh study)" : " (no h-refinement was run)");
    if (study) { const sl = studyLines(study); out.study = sl.lines; out.studyOk = sl.ok;
      out.studyNote = "Estimates, not error bounds. Energy and peak values can converge while stress at a re-entrant corner or under a point load does not."; }
    else { out.study = null; out.studyOk = null; out.studyNote = null; }
    if (!isE) out.verification = "No closed-form reference is programmed for conduction. Verify independently.";
    else if (ver) {
      out.verification = "Closed-form check, " + ver.title + ": \u03c3 = tx = " + fmtNum(ver.sigma) +
        ", analytical max |u| = " + ver.closedMax.toExponential(3) + " | FEA = " + ver.feaMax.toExponential(3) +
        " | difference " + (100 * ver.relMax).toExponential(1) + " %; max nodal |\u0394u| = " +
        ver.relNodal.toExponential(1) + " of max |u|" + (ver.ok ? " \u2713" : " \u2717 DISAGREES \u2014 investigate");
      out.verificationNote = "A linear field is reproduced exactly by P1 triangles, so this confirms load/BC wiring, not mesh adequacy.";
    } else {
      out.verification = "No closed-form reference for this geometry/loading. Only the equilibrium check above is automated; verify independently.";
    }
    out.verificationOk = ver ? ver.ok : null;

    // ZZ error estimate (elasticity). Words every caveat the verification runs
    // justified: it converges toward the true error from below.
    out.estimator = null; out.estimatorNote = null; out.estimatorWarn = null; out.effectivity = null;
    out.adaptive = null; out.adaptiveOk = null; out.adaptiveNote = null;
    if (isE && study && feaAdaptiveIsCurrent(payload, result.adaptive)) {
      const al = adaptiveLines(payload, result);
      out.adaptive = al.lines; out.adaptiveOk = al.ok;
      out.adaptiveNote = "\u03b7-based comparison: the estimator also steers the adaptive sequence, so read it as indicative. Measured against fine-mesh " +
        "references in the verification problems, adaptive refinement gave 1.2\u00d7 (smooth), 1.3\u00d7 (cantilever) and 2.0\u00d7 (L-shape) lower true error " +
        "at equal DOF, restored the optimal rate on the L-shape (\u22120.32 \u2192 \u22120.52), and needed about 3.4\u00d7 fewer DOF there.";
    }
    if (isE && result.estimator) {
      const est = result.estimator;
      const eff = feaEffectivity(payload, result, study);
      out.estimator = "ZZ error estimate (" + est.recovery + "): energy-norm error ≈ " + est.error_norm.toExponential(2) +
        ", " + (100 * est.relative).toFixed(est.relative < 0.001 ? 4 : 1) + " % of the energy norm of the solution";
      if (eff) {
        out.effectivity = eff.value;
        out.estimatorWarn = eff.value < 0.8;
        out.estimatorEffectivity = "Effectivity η / (estimated true error) = " + eff.value.toFixed(2) +
          " (true error estimated from the mesh study)" +
          (eff.value < 0.8 ? " — below 1: this mesh is too coarse for η to be trusted; η is a lower estimate" : "");
      } else if (est.error_norm < 1e-12 * Math.sqrt(est.stress_norm_sq || 1)) {
        out.estimatorEffectivity = "Estimated error is zero to rounding: the stress field is exactly recovered (constant or linear-exact solution).";
      } else {
        out.estimatorEffectivity = "Effectivity not yet known: run the mesh study to calibrate η against a reference energy " +
          "(it also requires zero prescribed displacement and a converging study).";
      }
      out.estimatorNote = "An estimate, not a bound. It assumes a smooth solution and a regular mesh, is least accurate at boundary nodes, " +
        "and in the verification problems it under-predicted the true error on coarse meshes (effectivity about 0.5\u20130.7 at 15\u201330 DOF, " +
        "0.85\u20130.95 at 130\u2013310 DOF, 0.91\u20131.02 at 450\u20134300 DOF).";
    }
    out.units = "Dimensionless: no unit conversion is applied. E, loads, coordinates and displacements are used as typed, " +
                "so they must already be in one consistent unit system (displacement is in the length unit of the mesh coordinates).";
    return out;
  }

  // ---- drawing ------------------------------------------------------
  function drawArrowOn(ctx, x1, y1, x2, y2, color, width) {
    const dx = x2 - x1, dy = y2 - y1, len = Math.hypot(dx, dy);
    if (len < 1) return;
    const ux = dx / len, uy = dy / len;
    const headLen = Math.min(9, len * 0.45), headW = 4;
    ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = width; ctx.lineCap = "round";
    ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2 - ux * headLen * 0.55, y2 - uy * headLen * 0.55); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - ux * headLen - uy * headW, y2 - uy * headLen + ux * headW);
    ctx.lineTo(x2 - ux * headLen + uy * headW, y2 - uy * headLen - ux * headW);
    ctx.closePath(); ctx.fill();
    ctx.lineCap = "butt";
  }

  // Text with a white halo so it stays legible on any colour-map value.
  function haloText(ctx, text, x, y, color) {
    ctx.lineJoin = "round"; ctx.lineWidth = 3; ctx.strokeStyle = "rgba(255,255,255,0.95)";
    ctx.strokeText(text, x, y);
    ctx.fillStyle = color; ctx.fillText(text, x, y);
  }

  // Keeps glyphs from stacking on a refined mesh: true if (x, y) is at least
  // `gap` px from every earlier accepted point in `taken`.
  function roomFor(taken, x, y, gap) {
    for (const p of taken) if (Math.hypot(p[0] - x, p[1] - y) < gap) return false;
    taken.push([x, y]);
    return true;
  }

  // Supports and applied loads, at the UNDEFORMED facet midpoints (the
  // conditions act on the original geometry; the dashed outline marks it).
  function feaDrawConditionGlyphs(ctx, payload, m2c) {
    const nodes = payload.mesh.nodes;
    const facets = normalizeFacets(payload.mesh.boundary_facets);
    const owner = buildEdgeOwner(payload.mesh.elements);
    const byId = new Map(facets.map(f => [String(f.id), f]));
    const isE = payload.kind === "elasticity";
    const SUP = "#15803d", LOAD = "#b91c1c", CONV = "#c2410c";
    const taken = [];

    function geom(fid) {
      const f = byId.get(String(fid)); if (!f) return null;
      const A = nodes[f.a], B = nodes[f.b];
      const mid = m2c((A[0] + B[0]) / 2, (A[1] + B[1]) / 2);
      const n = facetOutwardNormal(nodes, owner, f);
      // model y is up, canvas y is down
      return { x: mid.x, y: mid.y, nx: n.nx, ny: -n.ny };
    }
    ctx.save();
    ctx.font = "10px ui-monospace, Menlo, Consolas, monospace";
    for (const [fid, v] of Object.entries(payload.dirichlet || {})) {
      const g = geom(fid); if (!g || !roomFor(taken, g.x, g.y, 18)) continue;
      ctx.fillStyle = SUP; ctx.strokeStyle = "#fff"; ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.arc(g.x, g.y, 4.5, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      const lab = isE ? (v[0] != null && v[1] != null ? "u=0" : v[0] != null ? "ux" : "uy") : "T";
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      haloText(ctx, lab, g.x - g.nx * 16, g.y - g.ny * 16, SUP);
    }
    for (const [fid, t] of Object.entries(payload.neumann || {})) {
      const g = geom(fid); if (!g || !roomFor(taken, g.x, g.y, 18)) continue;
      if (isE) {
        const mag = Math.hypot(t[0], t[1]); if (!(mag > 0)) continue;
        const dx = t[0] / mag, dy = -t[1] / mag;
        const pull = (dx * g.nx + dy * g.ny) > 0;
        const L = 30;
        if (pull) drawArrowOn(ctx, g.x, g.y, g.x + dx * L, g.y + dy * L, LOAD, 2);
        else drawArrowOn(ctx, g.x - dx * L, g.y - dy * L, g.x, g.y, LOAD, 2);
      } else {
        drawArrowOn(ctx, g.x - g.nx * 26, g.y - g.ny * 26, g.x, g.y, LOAD, 2);
      }
    }
    for (const [fid, p] of Object.entries(payload.pressure || {})) {
      const g = geom(fid); if (!g || !roomFor(taken, g.x, g.y, 18)) continue;
      const s = p >= 0 ? -1 : 1;                 // p > 0 pushes into the surface
      const L = 30;
      if (s < 0) drawArrowOn(ctx, g.x + g.nx * L, g.y + g.ny * L, g.x, g.y, LOAD, 2);
      else drawArrowOn(ctx, g.x, g.y, g.x + g.nx * L, g.y + g.ny * L, LOAD, 2);
    }
    for (const [fid] of Object.entries(payload.robin || {})) {
      const g = geom(fid); if (!g || !roomFor(taken, g.x, g.y, 18)) continue;
      ctx.fillStyle = CONV; ctx.beginPath(); ctx.arc(g.x, g.y, 4, 0, Math.PI * 2); ctx.fill();
    }
    ctx.restore();
  }

  // Reaction arrows at the DISPLACED facet midpoints, labelled with the
  // value. Direction is the force the support applies to the body.
  function feaDrawReactionArrows(ctx, payload, result, drawNodes, m2c) {
    if (!result || !result.reactions || !result.reactions.by_facet) return;
    const facets = normalizeFacets(payload.mesh.boundary_facets);
    const byFacet = result.reactions.by_facet;
    let maxAbs = 0;
    for (const r of Object.values(byFacet)) maxAbs = Math.max(maxAbs, Math.abs(r.fx), Math.abs(r.fy));
    if (!(maxAbs > 0)) return;
    const len = (v) => 12 + 38 * Math.abs(v) / maxAbs;
    const REAC = "#1e40af", taken = [];
    ctx.save();
    ctx.font = "10px ui-monospace, Menlo, Consolas, monospace";
    for (const f of facets) {
      const r = byFacet[String(f.id)]; if (!r) continue;
      const A = drawNodes[f.a], B = drawNodes[f.b];
      const c = m2c((A[0] + B[0]) / 2, (A[1] + B[1]) / 2);
      if (Math.abs(r.fx) > 1e-9 * maxAbs && roomFor(taken, c.x, c.y, 16)) {
        const sg = r.fx > 0 ? 1 : -1;
        drawArrowOn(ctx, c.x, c.y, c.x + sg * len(r.fx), c.y, REAC, 2);
        ctx.textAlign = "center"; ctx.textBaseline = "bottom";
        haloText(ctx, "Rx=" + r.fx.toExponential(1), c.x + sg * len(r.fx) / 2, c.y - 3, REAC);
      }
      if (Math.abs(r.fy) > 1e-9 * maxAbs && roomFor(taken, c.x + 0.01, c.y, 16)) {
        const sg = r.fy > 0 ? 1 : -1;
        drawArrowOn(ctx, c.x, c.y, c.x, c.y - sg * len(r.fy), REAC, 2);
        ctx.textAlign = "left"; ctx.textBaseline = sg > 0 ? "bottom" : "top";
        haloText(ctx, "Ry=" + r.fy.toExponential(1), c.x + 5, c.y - sg * (len(r.fy) + 2), REAC);
      }
    }
    ctx.restore();
  }

  // Dashed undeformed boundary: the reference the displacement is read against.
  function feaDrawGhostOutline(ctx, nodes, facets, m2c) {
    // A white halo under a dark dotted line, so the original outline reads on any
    // field colour (viridis spans dark purple to yellow) and over the deformed edge.
    ctx.save();
    ctx.lineCap = "round"; ctx.lineJoin = "round";
    ctx.beginPath();
    for (const f of facets) {
      const a = m2c(nodes[f.a][0], nodes[f.a][1]), b = m2c(nodes[f.b][0], nodes[f.b][1]);
      ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y);
    }
    ctx.setLineDash([]); ctx.strokeStyle = "rgba(255,255,255,0.85)"; ctx.lineWidth = 4; ctx.stroke();
    ctx.setLineDash([1, 5]); ctx.strokeStyle = "#0f172a"; ctx.lineWidth = 2.25; ctx.stroke();
    ctx.restore();
  }

  // The worksheet figure, complete: deformed field + dashed undeformed
  // outline + BC/load glyphs + reaction arrows + colour bar with units-free
  // labels. Returns { magnification, vmin, vmax }.
  function feaRenderResultFigure(canvas, payload, result, options) {
    options = options || {};
    const W = canvas.width, H = canvas.height, BAR = 34;
    const nodes = payload.mesh.nodes, elements = payload.mesh.elements;
    const facets = normalizeFacets(payload.mesh.boundary_facets);
    const isE = payload.kind === "elasticity";
    const mag = isE
      ? (options.magnification != null ? options.magnification : feaAutoMagnification(nodes, result.displacement))
      : 1;
    const drawNodes = isE ? feaDisplacedNodes(nodes, result.displacement, mag) : nodes;
    const field = feaFieldFromResult(payload.kind, result);
    // Fit the union of undeformed and displaced so neither is clipped.
    const m2c = feaFittedM2C(nodes.concat(drawNodes), W, H - BAR, 66);
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, W, H);
    const stats = renderFieldToCanvas(field, drawNodes, elements, canvas, {
      m2c, boundaries: facets, boundaryStroke: "rgba(15,23,42,0.45)", clear: false,
    });
    if (isE) feaDrawGhostOutline(ctx, nodes, facets, m2c);
    feaDrawConditionGlyphs(ctx, payload, m2c);
    if (isE) feaDrawReactionArrows(ctx, payload, result, drawNodes, m2c);

    // colour bar
    const x0 = 40, x1 = W - 40, y0 = H - BAR + 10, bh = 10;
    for (let x = 0; x < x1 - x0; x++) { ctx.fillStyle = viridis(x / (x1 - x0 - 1)); ctx.fillRect(x0 + x, y0, 1, bh); }
    ctx.strokeStyle = "rgba(15,23,42,0.5)"; ctx.lineWidth = 1; ctx.strokeRect(x0 + 0.5, y0 + 0.5, x1 - x0 - 1, bh);
    ctx.fillStyle = "#334155"; ctx.font = "11px system-ui, sans-serif"; ctx.textBaseline = "top";
    ctx.textAlign = "left";  ctx.fillText(stats.vmin.toExponential(2), x0, y0 + bh + 3);
    ctx.textAlign = "right"; ctx.fillText(stats.vmax.toExponential(2), x1, y0 + bh + 3);
    ctx.textAlign = "center"; ctx.fillText(isE ? "|u| (mesh length units)" : "T", (x0 + x1) / 2, y0 + bh + 3);
    return { magnification: mag, vmin: stats.vmin, vmax: stats.vmax };
  }

  global.feaCore = {
    viridis,
    fieldStats,
    maxAbsDisplacement,
    feaFieldFromResult,
    feaFittedM2C,
    renderFieldToCanvas,
    normalizeFacets,
    feaBBox,
    feaDisplacedNodes,
    feaAutoMagnification,
    feaDescribeConditions,
    feaEquilibrium,
    feaVerification,
    feaCaptionData,
    feaDrawConditionGlyphs,
    feaDrawReactionArrows,
    feaDrawGhostOutline,
    feaRenderResultFigure,
    feaStudyIsCurrent,
    feaDrawConvergencePlot,
    QUANTITY_LABEL,
    feaEstimatorElementField,
    feaQuantityElement,
    feaQuantityNodal,
    feaEffectivity,
    feaRenderErrorFigure,
    feaAdaptiveIsCurrent,
    feaLogSlope,
    feaDrawAdaptivePlot,
    feaRenderMeshFigure,
  };
})(typeof window !== "undefined" ? window : globalThis);