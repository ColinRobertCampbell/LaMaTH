/* fea-editor.js — the FEA editor's behaviour. Loaded by fea.html (the
 * standalone page) and by worksheet.html (the modal). One editor, two
 * shells: initFeaEditor(root) takes the root of the editor DOM (the
 * subtree fea-modal.html produces) and wires it up. It returns
 * { loadPayloadIntoEditor, getState }.
 *
 * Why not a singleton on `document`? Because then the standalone page
 * and the modal would need two copies of this file, and the copies
 * would drift on the first palette change. The cost is that every id
 * lookup is scoped to `root` — mechanical, but it is the difference
 * between one editor and two.
 *
 * fea-core.js must be loaded before this file. The four shared helpers
 * (viridis, fieldStats, feaFieldFromResult, renderFieldToCanvas) are
 * read from window.feaCore, not redefined here.
 */
(function (global) {
"use strict";

// Minimal HTML escaper for the BC editor's innerHTML assignments.
// Kept local to this file (rather than reusing worksheet.html's) so
// fea-editor.js works in the standalone shell, which does not load the
// worksheet's helpers. Escapes only what the BC editor needs: the
// characters that terminate an attribute or a text node.
function escapeHtml(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

const API_BASE = location.protocol === "file:" ? "http://localhost:8090" : "";
const TAU = Math.PI * 2;

const TYPE_CONFIG = {
  elasticity: [
    { id: "free",     label: "Free" },
    { id: "pin",      label: "Pin" },
    { id: "force",    label: "Force" },
    { id: "pressure", label: "Pressure" },
  ],
  conduction: [
    { id: "free",  label: "Free" },
    { id: "pin",   label: "Fixed T" },
    { id: "force", label: "Flux" },
    { id: "robin", label: "Robin" },
  ],
};

function initFeaEditor(root) {
  if (!root) throw new Error("initFeaEditor: root is required");
  const el = (id) => root.querySelector("#" + id);

  // ---- state (unchanged shape from fea.html) --------------------------
  const state = {
    mode: "sketch",
    kind: "elasticity",
    tool: "polygon",
    polygon: [],
    rectDrag: null,
    vertexDrag: null,
    hoverVertex: -1,
    sketchProblem: null,
    viewLock: null,
    mouseHover: null,
    mesh: null,
    facetPolyEdge: new Map(),
    edgeBcs: new Map(),
    selectedEdgeKey: null,
    selectedPolyIdx: null,
    selectedAnchor: null,
    hoveredEdgeKey: null,
    result: null,
    payload: null,
    selectedNode: null,
    selectedTri: null,
    meshStatus: null,
    meshBusy: false,
    bcEditorEdgeKey: null,
    // Render-only controls (spec §B.7, §B.8). Never written to the block.
    magnification: 1,
    colourQuantity: "u_mag",
    showReactionArrows: true,
  };

  const view = { scale: 1, ox: 0, oy: 0, W: 0, H: 0 };

  const canvas = el("canvas");
  const ctx = canvas.getContext("2d");
  const canvasWrap = el("canvas-wrap");
  const hint = el("canvas-hint");
  const palette = el("palette");
  const palTypes = el("pal-types");
  const palBody = el("pal-body");
  const palEdgeName = el("pal-edge-name");
  const legendList = el("legend-list");
  const legendEmpty = el("legend-empty");
  const solveError = el("solve-error");
  const btnSolve = el("btn-solve");
  const btnInsert = el("btn-insert-fea");
  const refineInput = el("inp-refine");
  const refineValue = el("refine-value");
  const btnMesh = el("btn-mesh");
  const btnRect = el("btn-rect");
  const btnPoly = el("btn-poly");
  const resultsLegend = el("results-legend");
  const resMin = el("res-min");
  const resMax = el("res-max");
  const resRamp = el("res-ramp");
  const resTick = el("res-tick");
  const inpMag = el("inp-mag");
  const magCaption = el("mc-mag-caption");
  const inpColour = el("inp-colour");
  const legendLabel = el("mc-legend-label");
  const chkReactionArrows = el("chk-reaction-arrows");
  const btnReset = el("btn-reset");
  const btnReset2 = el("btn-reset-2");
  const btnClose = el("btn-close-fea");
  const btnClose2 = el("btn-close-fea-2");
  const btnDeleteBc = el("btn-clear-bc-always");

  // fea-core.js provides these; a missing core is a load-order bug and
  // should fail loudly, not silently paint nothing.
  const core = global.feaCore;
  if (!core) throw new Error("fea-editor.js: fea-core.js must be loaded first");
  const { viridis, fieldStats, feaFieldFromResult, renderFieldToCanvas, maxAbsDisplacement,
          feaAutoMagnification, feaCaptionData, feaDisplacedNodes, feaDrawGhostOutline } = core;

  // === EVERYTHING ELSE FROM fea.html's INLINE SCRIPT ===
  // Function bodies are unchanged. The mechanical edits are:
  //   - every `document.getElementById('x')` -> `el('x')`
  //   - every `document.querySelector('sel')` on the editor subtree
  //     -> `root.querySelector('sel')`
  //   - the two `document.querySelectorAll('.mode-btn')` calls below
  //     -> `root.querySelectorAll('.mode-btn')`, because the topbar
  //     (which holds the mode-bar) is NOT part of the fragment for the
  //     modal shell; the modal shell supplies its own mode-bar, OR
  //     (simpler, chosen here) the fragment does not include the mode
  //     bar at all, and `setMode` is driven only by the tab buttons
  //     when they exist. See the note at setMode.
  //   - `document.getElementById('sketch-tools').hidden` -> `el('sketch-tools').hidden`
  //   - the two `document.getElementById('inp-E')` etc. lookups -> `el(...)`
  //
  // Every function below is the current fea.html code with those edits.

  // ---- the model & check panel (spec §B) ------------------------------
  // All values are read from `state.result` (the engine response) and
  // `state.payload` (the payload sent). Nothing is recomputed from the
  // DOM. A field that is not in the response is reported as "—", not
  // inferred.
  function updateModelCheckPanel() {
    const kind = state.kind;

    // Element type (spec §B.1) — the word "bending" must appear (§D.4).
    const elType = el("mc-element-type");
    if (elType) elType.textContent =
      "P1 (linear) triangles — suitable for membrane / plane stress and strain, not for bending.";

    // Mesh (spec §B.2).
    const meshEl = el("mc-mesh");
    if (meshEl) {
      const nNodes = state.mesh ? state.mesh.nodes.length : 0;
      const nElems = state.mesh ? state.mesh.elements.length : 0;
      const nDof = kind === "elasticity" ? 2 * nNodes : nNodes;
      meshEl.textContent = state.mesh
        ? `${nNodes} nodes · ${nElems} triangles · ${nDof} DOF`
        : "No mesh yet.";
    }

    // Material (spec §B.3) — the numbers the user typed.
    const matEl = el("mc-material");
    if (matEl) {
      const mat = state.payload ? state.payload.material : null;
      if (mat) {
        if (kind === "elasticity") {
          matEl.textContent =
            `E = ${mat.E} · ν = ${mat.nu} · ${mat.plane === "plane_strain" ? "plane strain" : "plane stress"}` +
            ` · ${mat.plane === "plane_strain" ? "unit depth" : "t = 1 (per unit thickness; no thickness input)"}`;
        } else {
          matEl.textContent = `k = ${mat.k}`;
        }
      } else {
        matEl.textContent = "No material yet.";
      }
    }

    // Boundary conditions (spec §B.4).
    const bcEl = el("mc-boundary");
    if (bcEl) {
      const bcLines = [];
      for (const [key, rec] of state.edgeBcs) {
        if (!rec) continue;
        bcLines.push(`${key} — ${describeBc(rec)}`);
      }
      bcEl.innerHTML = bcLines.length
        ? bcLines.map(s => `<div>${escapeHtml(s)}</div>`).join("")
        : "No boundary conditions yet.";
    }

    // Reactions (spec §B.5). Only mechanical, only elasticity.
    const rc = el("mc-reactions");
    const sumEl = el("mc-reaction-sum");
    const rowsEl = el("mc-reaction-rows");
    if (rc && sumEl && rowsEl) {
      if (kind === "elasticity" && state.result && state.result.reactions && state.result.reactions.sum) {
        rc.hidden = false;
        const s = state.result.reactions.sum;
        // Reactions balance the applied loads; they do not vanish. The test
        // is applied + reactions = 0, from the stored payload.
        const eq = state.payload ? core.feaEquilibrium(state.payload, state.result) : null;
        let html = `<div>\u03a3 reactions: Fx = ${s.fx.toExponential(2)} &nbsp; Fy = ${s.fy.toExponential(2)} &nbsp; ` +
                   `M(origin) = ${s.mz.toExponential(2)}</div>`;
        if (eq) {
          html += `<div>\u03a3 applied: Fx = ${eq.applied.fx.toExponential(2)} &nbsp; Fy = ${eq.applied.fy.toExponential(2)} &nbsp; ` +
                  `M(origin) = ${eq.applied.mz.toExponential(2)}</div>` +
                  `<div style="color:${eq.ok ? "#047857" : "#b91c1c"};font-weight:600;">` +
                  `${eq.ok ? "\u2713" : "\u2717"} equilibrium: \u0394Fx = ${eq.residual.fx.toExponential(1)}, ` +
                  `\u0394Fy = ${eq.residual.fy.toExponential(1)}, \u0394M = ${eq.residual.mz.toExponential(1)}</div>`;
        }
        sumEl.innerHTML = html;
        const rows = [];
        for (const [fid, r] of Object.entries(state.result.reactions.by_facet || {})) {
          rows.push(`<div>facet ${fid}: Fx=${r.fx.toExponential(2)}  Fy=${r.fy.toExponential(2)}</div>`);
        }
        rowsEl.innerHTML = rows.join("");
      } else {
        rc.hidden = true;
      }
    }

    // Solve residual (spec §B.6) — linear solve residual, not a mesh-
    // convergence measure. Green when < 1e-8 * ||b||, amber otherwise.
    const resEl = el("mc-residual");
    if (resEl) {
      if (state.result && state.result.convergence) {
        const conv = state.result.convergence;
        const rhs = conv.rhs_norm || 0;
        const r = conv.residual || 0;
        const green = rhs > 0 && r < 1e-8 * rhs;
        resEl.innerHTML =
          `<span style="color:${green ? "#047857" : "#b45309"};font-weight:600;">` +
          `${green ? "✓" : "!"} residual = ${r.toExponential(2)}</span>` +
          `<br><span style="color:#64748b;font-size:0.72rem;">` +
          `linear solve residual — not a mesh-convergence measure</span>`;
      } else {
        resEl.textContent = "Solve first.";
      }
    }

    // Magnification (spec §B.7) — render-only.
    const magCap = el("mc-mag-caption");
    if (magCap) {
      magCap.textContent = state.magnification === 1
        ? "deformation drawn at true scale (×1); dashed outline = undeformed"
        : `deformation exaggerated ×${state.magnification} (true scale is ×1); dashed outline = undeformed`;
    }

    // ZZ error estimate. Older stored bundles carry no estimator: say so, and
    // fall back from the ZZ colour map rather than painting nothing.
    const hasEst = !!(state.result && state.result.estimator);
    for (const v of ["zz", "zz_contrib"]) {
      const o = inpColour && inpColour.querySelector(`option[value="${v}"]`);
      if (o) o.disabled = !hasEst;
    }
    if (!hasEst && (state.colourQuantity === "zz" || state.colourQuantity === "zz_contrib")) {
      state.colourQuantity = "u_mag"; inpColour.value = "u_mag";
    }
    const estEl = el("mc-estimator");
    if (estEl) {
      if (state.payload && state.result && hasEst) {
        const cap = feaCaptionData(state.payload, state.result, state.magnification);
        const colour = cap.estimatorWarn ? "#b45309" : "#334155";
        estEl.innerHTML = `<div>${escapeHtml(cap.estimator)}</div>` +
          `<div style="color:${colour};${cap.estimatorWarn ? "font-weight:600;" : ""}">${escapeHtml(cap.estimatorEffectivity)}</div>` +
          `<div style="color:#64748b;">${escapeHtml(cap.estimatorNote)}</div>`;
      } else {
        estEl.textContent = state.result ? "No estimate in this result: solve again to compute it." : "Solve first.";
      }
    }

    // Adaptive vs uniform — stored on the result beside the study.
    const adEl = el("mc-adaptive"), adPlot = el("mc-adaptive-plot"), adMesh = el("mc-adaptive-mesh"), btnAd = el("btn-adaptive");
    if (btnAd) btnAd.disabled = !(state.payload && state.result && state.kind === "elasticity") || !!state.studyBusy;
    if (adEl) {
      const curAd = state.payload && state.result && state.kind === "elasticity" &&
                    core.feaStudyIsCurrent(state.payload, state.result.study) &&
                    core.feaAdaptiveIsCurrent(state.payload, state.result.adaptive);
      adEl.hidden = !curAd;
      if (adPlot) adPlot.hidden = !curAd;
      if (adMesh) adMesh.hidden = true;
      if (curAd) {
        const cap = feaCaptionData(state.payload, state.result, state.magnification);
        adEl.innerHTML = cap.adaptive.map((l, i) =>
          `<div style="${i === 0 ? `font-weight:600;color:${cap.adaptiveOk ? "#047857" : "#b45309"};` : ""}">${escapeHtml(l)}</div>`).join("") +
          `<div style="color:#64748b;">${escapeHtml(cap.adaptiveNote)}</div>`;
        if (adPlot) core.feaDrawAdaptivePlot(adPlot, state.result.study, state.result.adaptive);
        if (adMesh && state.result.adaptive.final_mesh) { adMesh.hidden = false; core.feaRenderMeshFigure(adMesh, state.result.adaptive); }
      }
    }

    // Mesh study — stored on the result, so a re-solve clears it.
    const studyEl = el("mc-study"), studyPlot = el("mc-study-plot"), btnStudy = el("btn-study");
    if (btnStudy) btnStudy.disabled = !(state.payload && state.result) || !!state.studyBusy;
    if (studyEl) {
      const cur = state.payload && state.result && core.feaStudyIsCurrent(state.payload, state.result.study);
      if (cur) {
        const cap = feaCaptionData(state.payload, state.result, state.magnification);
        studyEl.innerHTML = cap.study.map((l, i) =>
          `<div style="${i === 0 ? `font-weight:600;color:${cap.studyOk ? "#047857" : "#b91c1c"};` : ""}">${escapeHtml(l)}</div>`).join("") +
          `<div style="color:#64748b;">${escapeHtml(cap.studyNote)}</div>`;
        if (studyPlot) { studyPlot.hidden = false; core.feaDrawConvergencePlot(studyPlot, state.result.study); }
      } else {
        studyEl.textContent = state.result
          ? "Not run. The residual is not a convergence measure; run the study for evidence."
          : "Solve first.";
        if (studyPlot) studyPlot.hidden = true;
      }
    }

    // Verification (closed form where one exists) — from the stored bundle.
    const verEl = el("mc-verify");
    if (verEl) {
      if (state.payload && state.result) {
        const cap = feaCaptionData(state.payload, state.result, state.magnification);
        const colour = cap.verificationOk === true ? "#047857" : cap.verificationOk === false ? "#b91c1c" : "#475569";
        verEl.innerHTML = `<div style="color:${colour};">${escapeHtml(cap.verification)}</div>` +
          (cap.verificationNote ? `<div style="color:#64748b;">${escapeHtml(cap.verificationNote)}</div>` : "");
      } else {
        verEl.textContent = "Solve first.";
      }
    }

    // Colour quantity (spec §B.8).
    const legendLbl = el("mc-legend-label");
    if (legendLbl) {
      const q = state.colourQuantity;
      // No unit system is applied (see the units note), so never print SI units.
      const suffix = kind === "conduction" ? "[temperature units]" : "[mesh length units]";
      const label = q === "u_mag" ? `|u| ${suffix}`
                  : q === "u_x"   ? `u_x ${suffix}`
                  : q === "u_y"   ? `u_y ${suffix}`
                  : q === "zz"    ? core.QUANTITY_LABEL.zz
                  : q === "zz_contrib" ? core.QUANTITY_LABEL.zz_contrib
                  : `T ${suffix}`;
      legendLbl.textContent = label;
    }

    // Enable the Insert button only when there is a solved payload.
    if (typeof btnInsert !== "undefined" && btnInsert) {
      btnInsert.disabled = !(state.payload && state.result);
    }
  }

    // ================================================================
  // Geometry helpers (verbatim from fea.html; use `state` and view)
  // ================================================================
  function m2c(x, y) { return { x: view.ox + view.scale * x, y: view.oy - view.scale * y }; }
  function c2m(x, y) { return { x: (x - view.ox) / view.scale, y: (view.oy - y) / view.scale }; }

  function polyEdgeKey(poly, i) {
    const p1 = poly[i], p2 = poly[(i + 1) % poly.length];
    return ((p1.x + p2.x) / 2).toFixed(5) + "," + ((p1.y + p2.y) / 2).toFixed(5);
  }

  function polyEdgeMid(poly, i) {
    const p1 = poly[i], p2 = poly[(i + 1) % poly.length];
    return { x: (p1.x + p2.x) / 2, y: (p1.y + p2.y) / 2 };
  }

  function polyEdgeOutwardNormal(poly, idx) {
    const p1 = poly[idx], p2 = poly[(idx + 1) % poly.length];
    const dx = p2.x - p1.x, dy = p2.y - p1.y;
    const len = Math.hypot(dx, dy) || 1;
    const s = polySignedArea(poly) > 0 ? 1 : -1;
    return { nx: s * dy / len, ny: -s * dx / len };
  }

  function polySignedArea(poly) {
    let a = 0;
    for (let i = 0; i < poly.length; i++) {
      const j = (i + 1) % poly.length;
      a += poly[i].x * poly[j].y - poly[j].x * poly[i].y;
    }
    return a / 2;
  }

  function polygonProblem(poly) {
    const pts = [];
    for (const p of poly) {
      const q = pts[pts.length - 1];
      if (!q || Math.hypot(p.x - q.x, p.y - q.y) > 1e-9) pts.push(p);
    }
    while (pts.length > 1 &&
           Math.hypot(pts[0].x - pts[pts.length - 1].x, pts[0].y - pts[pts.length - 1].y) <= 1e-9) pts.pop();
    const n = pts.length;
    if (n < 3) return null;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const p of pts) {
      minX = Math.min(minX, p.x); maxX = Math.max(maxX, p.x);
      minY = Math.min(minY, p.y); maxY = Math.max(maxY, p.y);
    }
    const scale = Math.max(maxX - minX, maxY - minY, 1e-300);
    const tol = 1e-12 * scale * scale;
    const orient = (a, b, c) => {
      const v = (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
      return Math.abs(v) <= tol ? 0 : (v > 0 ? 1 : -1);
    };
    const onSeg = (a, b, p) =>
      Math.min(a.x, b.x) - 1e-12 * scale <= p.x && p.x <= Math.max(a.x, b.x) + 1e-12 * scale &&
      Math.min(a.y, b.y) - 1e-12 * scale <= p.y && p.y <= Math.max(a.y, b.y) + 1e-12 * scale;
    const touch = (p1, p2, p3, p4) => {
      const o1 = orient(p1, p2, p3), o2 = orient(p1, p2, p4);
      const o3 = orient(p3, p4, p1), o4 = orient(p3, p4, p2);
      if (o1 !== o2 && o3 !== o4) return true;
      return (o1 === 0 && onSeg(p1, p2, p3)) || (o2 === 0 && onSeg(p1, p2, p4)) ||
             (o3 === 0 && onSeg(p3, p4, p1)) || (o4 === 0 && onSeg(p3, p4, p2));
    };
    const msg = "Edges cross, overlap or touch - drag a vertex so the outline does not intersect itself.";
    for (let i = 0; i < n; i++) {
      const a = pts[i], b = pts[(i + 1) % n], c = pts[(i + 2) % n];
      if (orient(a, b, c) === 0 &&
          (b.x - a.x) * (c.x - b.x) + (b.y - a.y) * (c.y - b.y) < 0) return msg;
      for (let j = i + 2; j < n; j++) {
        if (i === 0 && j === n - 1) continue;
        if (touch(a, b, pts[j], pts[(j + 1) % n])) return msg;
      }
    }
    if (Math.abs(polySignedArea(pts)) * 2 <= tol) return "All vertices are in a line - the outline has no area.";
    return null;
  }

  function cleanPolygon() {
    const p = state.polygon;
    let ext = 1e-9;
    if (p.length) {
      const xs = p.map(v => v.x), ys = p.map(v => v.y);
      ext = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys), 1e-9) * 1e-9;
    }
    const out = [];
    for (const v of p) {
      const q = out[out.length - 1];
      if (!q || Math.hypot(v.x - q.x, v.y - q.y) > ext) out.push(v);
    }
    while (out.length > 1 &&
           Math.hypot(out[0].x - out[out.length - 1].x, out[0].y - out[out.length - 1].y) <= ext) out.pop();
    if (out.length !== p.length) state.polygon = out;
  }

  function pointOnSegment(p, a, b, tol) {
    const dx = b.x - a.x, dy = b.y - a.y;
    const len2 = dx * dx + dy * dy;
    const len = Math.sqrt(len2);
    if (len < 1e-12) return false;
    const px = p.x - a.x, py = p.y - a.y;
    const t = (px * dx + py * dy) / len2;
    if (t < -tol || t > 1 + tol) return false;
    const cross = px * dy - py * dx;
    return Math.abs(cross) / len <= tol;
  }

  function distToSegment(px, py, x1, y1, x2, y2) {
    const vx = x2 - x1, vy = y2 - y1;
    const len2 = vx * vx + vy * vy;
    if (len2 < 1e-12) return Math.hypot(px - x1, py - y1);
    let t = ((px - x1) * vx + (py - y1) * vy) / len2;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(px - (x1 + t * vx), py - (y1 + t * vy));
  }

  function pointInTriangle(p, a, b, c) {
    const d1 = (p.x - b.x) * (a.y - b.y) - (a.x - b.x) * (p.y - b.y);
    const d2 = (p.x - c.x) * (b.y - c.y) - (b.x - c.x) * (p.y - c.y);
    const d3 = (p.x - a.x) * (c.y - a.y) - (c.x - a.x) * (p.y - a.y);
    const neg = (d1 < 0) || (d2 < 0) || (d3 < 0);
    const pos = (d1 > 0) || (d2 > 0) || (d3 > 0);
    return !(neg && pos);
  }

  // ================================================================
  // View fitting
  // ================================================================
  function fitView() {
    const W = view.W, H = view.H;
    // 16 px, not 40. The old margin was reserving a page-wide gutter
    // inside the canvas and making every mesh look half-size. The mesh
    // should nearly fill the canvas; the canvas's own padding is inside
    // the pane, not between the pane and the mesh.
    // Results view with reaction arrows needs room for their labels.
    const margin = (state.mode === "results" && state.result && state.showReactionArrows) ? 64 : 16;
    if (!(state.mesh && state.mesh.nodes && state.mesh.nodes.length)) {
      if (state.viewLock) {
        view.scale = state.viewLock.scale; view.ox = state.viewLock.ox; view.oy = state.viewLock.oy;
      } else {
        view.scale = Math.min(W, H) / 12; view.ox = W / 2; view.oy = H / 2;
      }
      return;
    }
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    // In the results view fit the union of undeformed and displaced shapes so
    // a magnified deformation is never clipped.
    const fitNodes = (state.mode === "results" && state.result && state.kind === "elasticity")
      ? state.mesh.nodes.concat(displacedNodes()) : state.mesh.nodes;
    for (const [x, y] of fitNodes) {
      if (x < minX) minX = x; if (x > maxX) maxX = x;
      if (y < minY) minY = y; if (y > maxY) maxY = y;
    }
    const w = Math.max(maxX - minX, 1e-9);
    const h = Math.max(maxY - minY, 1e-9);
    const scale = Math.min((W - 2 * margin) / w, (H - 2 * margin) / h);
    view.scale = scale;
    view.ox = W / 2 - scale * (minX + maxX) / 2;
    view.oy = H / 2 + scale * (minY + maxY) / 2;
  }

  // ================================================================
  // Facet-to-polygon-edge map
  // ================================================================
  // Map mesh facet -> polygon edge index. A facet belongs to the polygon
  // edge whose line it lies on (distance to the infinite line < a small
  // fraction of the edge length, and the facet's midpoint projects into
  // the segment). This is correct for any refinement: a facet at the
  // middle of a long top edge is on the top edge line, not on a diagonal
  // polygon edge's midpoint. The prior "nearest midpoint" matcher was
  // the source of "the pin appeared on a different edge than the one I
  // picked."
  function buildFacetPolyEdgeMap(poly, boundaryFacets, meshNodes) {
    const m = new Map();
    for (const f of boundaryFacets) {
      // Use the facet's own node coordinates when available; fall back to
      // midpoint when the facet came in without node ids (older payload).
      let mx = f.midpoint ? f.midpoint[0] : 0;
      let my = f.midpoint ? f.midpoint[1] : 0;
      if (meshNodes && f.a != null && f.b != null) {
        mx = (meshNodes[f.a][0] + meshNodes[f.b][0]) / 2;
        my = (meshNodes[f.a][1] + meshNodes[f.b][1]) / 2;
      }
      let bestIdx = -1, bestD = Infinity;
      for (let i = 0; i < poly.length; i++) {
        const p1 = poly[i], p2 = poly[(i + 1) % poly.length];
        const ex = p2.x - p1.x, ey = p2.y - p1.y;
        const len = Math.hypot(ex, ey) || 1;
        const dist = Math.abs((mx - p1.x) * ey - (my - p1.y) * ex) / len;
        const t = ((mx - p1.x) * ex + (my - p1.y) * ey) / (len * len);
        if (t < -1e-6 || t > 1 + 1e-6) continue;
        if (dist < bestD) { bestD = dist; bestIdx = i; }
      }
      m.set(f.id, bestIdx);
    }
    return m;
  }

  // ================================================================
  // Server mesh
  // ================================================================
  async function requestMesh() {
    cleanPolygon();
    state.sketchProblem = polygonProblem(state.polygon);
    if (state.sketchProblem) { showError(state.sketchProblem); updateHint(); return; }
    if (state.polygon.length < 3) {
      showError(
        state.tool === "rectangle"
          ? "Drag on the canvas to draw a rectangle (or click once for a 1×1 one), then press Mesh."
          : "Click to place at least 3 polygon vertices, then press Mesh."
      );
      return;
    }
    if (state.meshBusy) return;
    state.meshBusy = true;
    btnMesh.disabled = true;
    btnMesh.textContent = "Meshing…";
    solveError.hidden = true;

    const refine = Number(refineInput.value) || 0;
    const body = {
      kind: "polygon",
      polygon: state.polygon.map(p => [p.x, p.y]),
      refine,
    };

    try {
      const r = await fetch(API_BASE + "/api/fea/mesh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) {
        const msg = data && data.detail ? data.detail : `HTTP ${r.status}`;
        showError(msg);
        return;
      }
      const facets = (data.boundary_facets || []).map(f => ({
        id: f.id,
        midpoint: f.midpoint,
        a: f.nodes ? f.nodes[0] : null,
        b: f.nodes ? f.nodes[1] : null,
        edge: f.edge,
      }));
      if (facets.some(f => f.a == null || f.b == null)) {
        showError("Server returned a mesh without facet node ids; cannot anchor boundary conditions.");
        return;
      }
      state.mesh = {
        nodes: data.nodes,
        elements: data.elements,
        boundaryFacets: facets,
      };
      state.facetPolyEdge = buildFacetPolyEdgeMap(state.polygon, facets, state.mesh.nodes);
      state.viewLock = null;
      state.meshStatus = { nodeCount: data.nodes.length, elementCount: data.elements.length };
      state.result = null;
      btnMesh.textContent = "Remesh";
      setMode("conditions");
      updateLegend();
      updateSolveButton();
      updateModelCheckPanel();
      syncBcEditor();
      redraw();
    } catch (err) {
      showError("Mesh request failed: " + err.message);
    } finally {
      state.meshBusy = false;
      btnMesh.disabled = false;
      if (state.mesh) btnMesh.textContent = "Remesh";
    }
  }

  // ================================================================
  // Drawing helpers
  // ================================================================
  function drawArrow(x1, y1, x2, y2, color, width) {
    const dx = x2 - x1, dy = y2 - y1;
    const len = Math.hypot(dx, dy);
    if (len < 1) return;
    const ux = dx / len, uy = dy / len;
    const headLen = Math.min(9, len * 0.45);
    const headW = 4;
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = width;
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2 - ux * headLen * 0.55, y2 - uy * headLen * 0.55);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - ux * headLen - uy * headW, y2 - uy * headLen + ux * headW);
    ctx.lineTo(x2 - ux * headLen + uy * headW, y2 - uy * headLen - ux * headW);
    ctx.closePath();
    ctx.fill();
  }

  function drawPinTri(cx, cy, dx, dy, color) {
    const px = -dy, py = dx;
    const halfBase = 4.5;
    const height = 7;
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(cx - px * halfBase, cy - py * halfBase);
    ctx.lineTo(cx + px * halfBase, cy + py * halfBase);
    ctx.lineTo(cx + dx * height, cy + dy * height);
    ctx.closePath();
    ctx.fill();
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function drawSketchGrid() {
    const step = snapStep();
    const x0 = c2m(0, 0).x, x1 = c2m(view.W, 0).x;
    const yTop = c2m(0, 0).y, yBot = c2m(0, view.H).y;
    ctx.fillStyle = "#e2e8f0";
    for (let gx = Math.ceil(x0 / step) * step; gx <= x1; gx += step) {
      for (let gy = Math.ceil(yBot / step) * step; gy <= yTop; gy += step) {
        const c = m2c(gx, gy);
        ctx.fillRect(c.x - 1, c.y - 1, 2, 2);
      }
    }
  }

  function drawVertexHandles() {
    const poly = state.polygon;
    for (let i = 0; i < poly.length; i++) {
      const c = m2c(poly[i].x, poly[i].y);
      const hot = i === state.hoverVertex || (state.vertexDrag && state.vertexDrag.idx === i);
      ctx.beginPath();
      ctx.arc(c.x, c.y, hot ? 7 : 5, 0, TAU);
      ctx.fillStyle = hot ? "#1d4ed8" : "#fff";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = state.sketchProblem ? "#dc2626" : "#1d4ed8";
      ctx.stroke();
    }
  }

  function drawSketch() {
    const poly = state.polygon;
    const drag = state.rectDrag;
    drawSketchGrid();

    if (poly.length === 0 && !drag) return;

    if (poly.length > 0) {
      ctx.beginPath();
      for (let i = 0; i < poly.length; i++) {
        const c = m2c(poly[i].x, poly[i].y);
        if (i === 0) ctx.moveTo(c.x, c.y);
        else ctx.lineTo(c.x, c.y);
      }
      if (poly.length >= 3) ctx.closePath();
      ctx.strokeStyle = state.sketchProblem ? "#dc2626" : "#1d4ed8";
      ctx.lineWidth = 2;
      ctx.stroke();
      if (state.sketchProblem && poly.length >= 3) {
        ctx.fillStyle = "rgba(220,38,38,0.06)";
        ctx.fill();
      }
      drawVertexHandles();

      if (state.tool === "polygon" && state.mouseHover && !state.mesh) {
        const last = poly[poly.length - 1];
        const c1 = m2c(last.x, last.y);
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = "#94a3b8";
        ctx.lineWidth = 1;
        ctx.beginPath();
        const hp = snapPos(state.mouseHover, null);
        ctx.moveTo(c1.x, c1.y);
        ctx.lineTo(hp.x, hp.y);
        ctx.stroke();
        ctx.setLineDash([]);
      }
    }

    if (drag) {
      const x0 = Math.min(drag.start.x, drag.current.x);
      const x1 = Math.max(drag.start.x, drag.current.x);
      const y0 = Math.min(drag.start.y, drag.current.y);
      const y1 = Math.max(drag.start.y, drag.current.y);
      const c0 = m2c(x0, y0), c1 = m2c(x1, y1);
      ctx.strokeStyle = "#1d4ed8";
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(c0.x, c1.y, c1.x - c0.x, c0.y - c1.y);
      ctx.setLineDash([]);
    }
  }

  function drawMeshTriangles() {
    const mesh = state.mesh;
    ctx.strokeStyle = "#e2e8f0";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (const [i, j, k] of mesh.elements) {
      const a = m2c(mesh.nodes[i][0], mesh.nodes[i][1]);
      const b = m2c(mesh.nodes[j][0], mesh.nodes[j][1]);
      const c = m2c(mesh.nodes[k][0], mesh.nodes[k][1]);
      ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.lineTo(c.x, c.y); ctx.closePath();
    }
    ctx.stroke();
  }

  function drawBoundaryEdges() {
    const mesh = state.mesh;
    ctx.strokeStyle = "#64748b";
    ctx.lineWidth = 2;
    ctx.lineCap = "round";
    ctx.beginPath();
    for (const f of mesh.boundaryFacets) {
      const a = m2c(mesh.nodes[f.a][0], mesh.nodes[f.a][1]);
      const b = m2c(mesh.nodes[f.b][0], mesh.nodes[f.b][1]);
      ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y);
    }
    ctx.stroke();
    ctx.lineCap = "butt";
  }

  function drawFacetLabels() {
    const mesh = state.mesh;
    ctx.font = "9px ui-monospace, Menlo, Consolas, monospace";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    for (const f of mesh.boundaryFacets) {
      const c = m2c(f.midpoint[0], f.midpoint[1]);
      const label = String(f.id);
      const tw = ctx.measureText(label).width;
      const r = Math.max(7, tw / 2 + 3);
      ctx.fillStyle = "rgba(100,116,139,0.92)";
      ctx.beginPath(); ctx.arc(c.x, c.y, r, 0, TAU); ctx.fill();
      ctx.fillStyle = "#fff";
      ctx.fillText(label, c.x, c.y);
    }
    ctx.textAlign = "left";
  }

  function drawBcForEdge(polyIdx, rec, emphasized) {
    const poly = state.polygon;
    const facetsOnEdge = [];
    for (const f of state.mesh.boundaryFacets) {
      if (state.facetPolyEdge.get(f.id) === polyIdx) facetsOnEdge.push(f);
    }
    if (!facetsOnEdge.length) return;

    const midC = m2c(polyEdgeMid(poly, polyIdx).x, polyEdgeMid(poly, polyIdx).y);
    const { nx, ny } = polyEdgeOutwardNormal(poly, polyIdx);
    const nxC = nx, nyC = -ny;

    if (state.kind === "elasticity") {
      if (rec.type === "pin") {
        const color = emphasized ? "#065f46" : "#047857";
        for (const f of facetsOnEdge) {
          const c = m2c(f.midpoint[0], f.midpoint[1]);
          if (rec.ux) drawPinTri(c.x, c.y, Math.sign(nxC) || 1, 0, color);
          if (rec.uy) drawPinTri(c.x, c.y, 0, Math.sign(nyC) || 1, color);
        }
      } else if (rec.type === "force") {
        const mag = Math.hypot(rec.tx, rec.ty);
        if (mag > 1e-12) {
          const ux = rec.tx / mag, uy = rec.ty / mag;
          const len = Math.max(14, Math.min(90, 12 + 20 * Math.log10(1 + mag * 10)));
          drawArrow(midC.x, midC.y, midC.x + ux * len, midC.y - uy * len,
                    emphasized ? "#1e3a8a" : "#1d4ed8", emphasized ? 3 : 2.5);
        }
      } else if (rec.type === "pressure") {
        const arrowLen = Math.max(10, Math.min(32, 8 + 10 * Math.log10(1 + Math.abs(rec.p) * 10)));
        const color = emphasized ? "#991b1b" : "#b91c1c";
        const offset = 26;
        for (const f of facetsOnEdge) {
          const c = m2c(f.midpoint[0], f.midpoint[1]);
          let rootX, rootY, tipX, tipY;
          if (rec.direction === "inward") {
            rootX = c.x + nxC * offset; rootY = c.y + nyC * offset;
            tipX = rootX - nxC * arrowLen; tipY = rootY - nyC * arrowLen;
          } else {
            rootX = c.x; rootY = c.y;
            tipX = rootX + nxC * arrowLen; tipY = rootY + nyC * arrowLen;
          }
          drawArrow(rootX, rootY, tipX, tipY, color, emphasized ? 2 : 1.5);
        }
      }
    } else {
      if (rec.type === "pin") {
        const color = emphasized ? "#065f46" : "#047857";
        for (const f of facetsOnEdge) {
          const c = m2c(f.midpoint[0], f.midpoint[1]);
          drawPinTri(c.x, c.y, Math.sign(nxC) || 1, Math.sign(nyC) || 1, color);
        }
      } else if (rec.type === "force") {
        if (Math.abs(rec.q) > 1e-12) {
          const len = Math.max(14, Math.min(80, 12 + 20 * Math.log10(1 + Math.abs(rec.q) * 10)));
          const ux = Math.sign(nxC) || 1, uy = Math.sign(nyC) || 0;
          drawArrow(midC.x, midC.y, midC.x + ux * len, midC.y + uy * len,
                    emphasized ? "#1e3a8a" : "#1d4ed8", emphasized ? 3 : 2.5);
        }
      } else if (rec.type === "robin") {
        const color = emphasized ? "#b45309" : "#d97706";
        for (const f of facetsOnEdge) {
          const c = m2c(f.midpoint[0], f.midpoint[1]);
          const len = 16;
          drawArrow(c.x, c.y, c.x + nxC * len, c.y + nyC * len, color, emphasized ? 2 : 1.5);
        }
        ctx.fillStyle = color;
        ctx.font = "600 11px system-ui";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("h=" + rec.h, midC.x + nxC * 30, midC.y + nyC * 30);
        ctx.textAlign = "left";
      }
    }
  }

  function drawBcGlyphs(opacity) {
    if (!state.mesh || !state.polygon.length) return;
    ctx.save();
    ctx.globalAlpha = opacity;
    for (let i = 0; i < state.polygon.length; i++) {
      const key = polyEdgeKey(state.polygon, i);
      const rec = state.edgeBcs.get(key);
      if (!rec) continue;
      const emph = key === state.selectedEdgeKey || key === state.hoveredEdgeKey;
      drawBcForEdge(i, rec, emph);
    }
    ctx.restore();
  }

  function drawSelectedEdgeHighlight() {
    const key = state.selectedEdgeKey;
    if (!key) return;
    for (let i = 0; i < state.polygon.length; i++) {
      if (polyEdgeKey(state.polygon, i) !== key) continue;
      const p1 = state.polygon[i];
      const p2 = state.polygon[(i + 1) % state.polygon.length];
      const c1 = m2c(p1.x, p1.y), c2 = m2c(p2.x, p2.y);
      ctx.strokeStyle = "#1d4ed8";
      ctx.lineWidth = 4;
      ctx.lineCap = "round";
      ctx.beginPath(); ctx.moveTo(c1.x, c1.y); ctx.lineTo(c2.x, c2.y); ctx.stroke();
      ctx.lineCap = "butt";
      break;
    }
  }

  function drawModelCanvas() {
    if (!state.mesh) {
      drawSketch();
      return;
    }
    drawMeshTriangles();
    drawBoundaryEdges();
    drawFacetLabels();
    drawBcGlyphs(1.0);
    if (state.selectedEdgeKey && state.mode === "conditions") drawSelectedEdgeHighlight();
    if (state.mode === "sketch") drawVertexHandles();
  }

  // ================================================================
  // Results drawing
  // ================================================================
  // The quantity the "Colour by" selector names. (This used to ignore the
  // selector: u_x and u_y changed the legend label but still painted |u|.)
  function getNodeValues() {
    if (!state.result) return [];
    return core.feaQuantityNodal(state.kind, state.result, state.colourQuantity, state.mesh);
  }

  // Per-element field (ZZ error) or null; and the stats the colour map and
  // legend scale to, so the picture and the legend always agree.
  function getElementValues() {
    return state.result ? core.feaQuantityElement(state.result, state.colourQuantity) : null;
  }
  function currentFieldStats() {
    const ev = getElementValues();
    return fieldStats(ev || getNodeValues());
  }

  // Displaced node positions, with magnification applied. Render-only.
  function displacedNodes() {
    const mesh = state.mesh;
    const d = state.result && state.result.displacement;
    if (!d || state.kind !== "elasticity") return mesh.nodes;
    return feaDisplacedNodes(mesh.nodes, d, state.magnification || 1);
  }

  // Pick the magnification for a fresh result: largest displacement about 8%
  // of the model's largest side, so the deformation is visible without the
  // user hunting for the slider. The slider stays a render-only control and
  // the caption always states the factor in use.
  function applyAutoMagnification() {
    if (!state.mesh || !state.result || state.kind !== "elasticity") {
      state.magnification = 1;
      return;
    }
    const auto = feaAutoMagnification(state.mesh.nodes, state.result.displacement);
    state.magnification = auto;
    inpMag.max = String(Math.max(1000, auto * 10));
    inpMag.value = String(auto);
  }

  function computeTriangleStress(triIdx) {
    const mesh = state.mesh;
    const [i0, i1, i2] = mesh.elements[triIdx];
    const p0 = mesh.nodes[i0], p1 = mesh.nodes[i1], p2 = mesh.nodes[i2];
    const d = state.result.displacement;
    if (!d) return null;
    const u0 = d[i0], u1 = d[i1], u2 = d[i2];

    const x0 = p0[0], y0 = p0[1];
    const x1 = p1[0], y1 = p1[1];
    const x2 = p2[0], y2 = p2[1];
    const twoA = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0);
    if (Math.abs(twoA) < 1e-14) return null;
    const dN1dx = (y2 - y0) / twoA;
    const dN1dy = -(x2 - x0) / twoA;
    const dN2dx = -(y1 - y0) / twoA;
    const dN2dy = (x1 - x0) / twoA;
    const dN0dx = -dN1dx - dN2dx;
    const dN0dy = -dN1dy - dN2dy;

    const duxdx = u0[0] * dN0dx + u1[0] * dN1dx + u2[0] * dN2dx;
    const duxdy = u0[0] * dN0dy + u1[0] * dN1dy + u2[0] * dN2dy;
    const duydx = u0[1] * dN0dx + u1[1] * dN1dx + u2[1] * dN2dx;
    const duydy = u0[1] * dN0dy + u1[1] * dN1dy + u2[1] * dN2dy;

    const exx = duxdx;
    const eyy = duydy;
    const gxy = duxdy + duydx;

    const E = Number(el("inp-E").value) || 1;
    const nu = Number(el("inp-nu").value) || 0;
    const plane = el("inp-plane").value;

    let sxx, syy, sxy;
    if (plane === "plane_strain") {
      const denom = (1 + nu) * (1 - 2 * nu);
      sxx = E / denom * ((1 - nu) * exx + nu * eyy);
      syy = E / denom * (nu * exx + (1 - nu) * eyy);
      sxy = E / (2 * (1 + nu)) * gxy;
    } else {
      const f = E / (1 - nu * nu);
      sxx = f * (exx + nu * eyy);
      syy = f * (eyy + nu * exx);
      sxy = E / (2 * (1 + nu)) * gxy;
    }
    return { sxx, syy, sxy };
  }

  function drawTooltipBox(anchor, lines) {
    ctx.font = "11px ui-monospace, Menlo, Consolas, monospace";
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    const padding = 8;
    const lineHeight = 15;
    let w = 0;
    for (const line of lines) w = Math.max(w, ctx.measureText(line).width);
    w += padding * 2;
    const h = lines.length * lineHeight + padding * 2 - 4;
    let x = anchor.x + 14, y = anchor.y + 14;
    if (x + w > view.W - 8) x = anchor.x - w - 14;
    if (y + h > view.H - 8) y = anchor.y - h - 14;
    x = Math.max(8, x); y = Math.max(8, y);
    ctx.fillStyle = "rgba(15,23,42,0.92)";
    roundRect(ctx, x, y, w, h, 6);
    ctx.fill();
    ctx.fillStyle = "#fff";
    for (let i = 0; i < lines.length; i++) {
      ctx.fillText(lines[i], x + padding, y + padding + i * lineHeight);
    }
  }

  function drawResultsCanvas() {
    const mesh = state.mesh;
    const result = state.result;
    if (!result) { drawModelCanvas(); return; }

    const values = getNodeValues();
    if (!values.length) { drawModelCanvas(); return; }
    const elVals = getElementValues();
    const stats = currentFieldStats();

    // Render-only magnification. The undeformed geometry is what the
    // solver returned; the picture is the user's zoom on it, not a
    // second solution.
    const drawNodes = displacedNodes();

    for (let ei = 0; ei < mesh.elements.length; ei++) {
      const [i, j, k] = mesh.elements[ei];
      const v = elVals ? elVals[ei] : (values[i] + values[j] + values[k]) / 3;
      const a = m2c(drawNodes[i][0], drawNodes[i][1]);
      const b = m2c(drawNodes[j][0], drawNodes[j][1]);
      const c = m2c(drawNodes[k][0], drawNodes[k][1]);
      ctx.fillStyle = viridis((v - stats.vmin) / stats.span);
      ctx.beginPath();
      ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.lineTo(c.x, c.y);
      ctx.closePath();
      ctx.fill();
    }

    ctx.strokeStyle = "rgba(15,23,42,0.35)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (const f of mesh.boundaryFacets) {
      const a = m2c(drawNodes[f.a][0], drawNodes[f.a][1]);
      const b = m2c(drawNodes[f.b][0], drawNodes[f.b][1]);
      ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y);
    }
    ctx.stroke();

    // Dashed undeformed outline: the reference the displacement is read against.
    if (state.kind === "elasticity") {
      feaDrawGhostOutline(ctx, mesh.nodes, mesh.boundaryFacets, m2c);
    }

    // Reaction arrows at supported nodes (spec §B.9). Hidden when the
    // check is off; drawn from the stored displacement, not re-fetched.
    if (state.showReactionArrows && result.reactions && result.reactions.by_facet) {
      drawReactionArrows(drawNodes, result.reactions);
    }

    // Pins and loads on top of the field. 0.4 opacity left them effectively
    // invisible. A stored block re-opened in a fresh editor has no sketch
    // polygon, which drawBcGlyphs needs, so fall back to the facet-based
    // glyphs from fea-core (same drawing the worksheet figure uses).
    if (state.polygon.length) drawBcGlyphs(0.9);
    else if (state.payload) core.feaDrawConditionGlyphs(ctx, state.payload, m2c);

    if (state.selectedTri != null && mesh.elements[state.selectedTri]) {
      const [i, j, k] = mesh.elements[state.selectedTri];
      const a = m2c(drawNodes[i][0], drawNodes[i][1]);
      const b = m2c(drawNodes[j][0], drawNodes[j][1]);
      const c = m2c(drawNodes[k][0], drawNodes[k][1]);
      ctx.strokeStyle = "#111827";
      ctx.lineWidth = 2.5;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.lineTo(c.x, c.y);
      ctx.closePath();
      ctx.stroke();
    }

    if (state.selectedNode != null && mesh.nodes[state.selectedNode]) {
      const n = drawNodes[state.selectedNode];
      const c = m2c(n[0], n[1]);
      ctx.fillStyle = "#fff";
      ctx.strokeStyle = "#111827";
      ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(c.x, c.y, 5, 0, TAU); ctx.fill(); ctx.stroke();
    }

    if (state.selectedNode != null) {
      const n = mesh.nodes[state.selectedNode];
      const dn = drawNodes[state.selectedNode];
      const anchor = m2c(dn[0], dn[1]);
      if (state.kind === "elasticity") {
        const d = (result.displacement || [])[state.selectedNode] || [0, 0];
        drawTooltipBox(anchor, [
          `node ${state.selectedNode}  (x=${n[0].toFixed(3)}, y=${n[1].toFixed(3)})`,
          `ux = ${d[0].toExponential(2)}   uy = ${d[1].toExponential(2)}`,
          `|u| = ${Math.hypot(d[0], d[1]).toExponential(2)}`,
        ]);
      } else {
        const T = (result.temperature || [])[state.selectedNode];
        const Tval = (T == null ? 0 : T);
        drawTooltipBox(anchor, [
          `node ${state.selectedNode}  (x=${n[0].toFixed(3)}, y=${n[1].toFixed(3)})`,
          `T = ${T.toExponential(2)}`,
        ]);
      }
    } else if (state.selectedTri != null) {
      const [i0, i1, i2] = mesh.elements[state.selectedTri];
      const p0 = drawNodes[i0], p1 = drawNodes[i1], p2 = drawNodes[i2];
      const anchor = m2c((p0[0] + p1[0] + p2[0]) / 3, (p0[1] + p1[1] + p2[1]) / 3);
      if (state.kind === "elasticity") {
        const s = computeTriangleStress(state.selectedTri);
        if (s) {
          drawTooltipBox(anchor, [
            `tri ${state.selectedTri}  (${i0}, ${i1}, ${i2})`,
            `σxx = ${s.sxx.toExponential(2)}`,
            `σyy = ${s.syy.toExponential(2)}`,
            `τxy = ${s.sxy.toExponential(2)}`,
          ]);
        }
      } else {
        const d = result.temperature || [];
        const avg = ((d[i0] ?? 0) + (d[i1] ?? 0) + (d[i2] ?? 0)) / 3;
        drawTooltipBox(anchor, [
          `tri ${state.selectedTri}  (${i0}, ${i1}, ${i2})`,
          `T̅ = ${avg.toExponential(2)}`,
        ]);
      }
    }
  }

  // Delegates to fea-core so the editor and the worksheet figure draw the same
  // arrows. The previous local version drew a 10 px arrow for any non-zero
  // reaction (including 1e-16 round-off), anchored at a facet's first node,
  // and clipped its labels at the canvas edge.
  function drawReactionArrows(drawNodes, reactions) {
    if (!state.payload) return;
    core.feaDrawReactionArrows(ctx, state.payload, state.result, drawNodes, m2c);
  }

  // ================================================================
  // Main redraw
  // ================================================================
  function redraw() {
    const dpr = window.devicePixelRatio || 1;
    const wrapW = canvasWrap.clientWidth;
    const wrapH = canvasWrap.clientHeight;
    if (wrapW < 1 || wrapH < 1) return;
    const desiredW = Math.round(wrapW * dpr);
    const desiredH = Math.round(wrapH * dpr);
    if (canvas.width !== desiredW || canvas.height !== desiredH) {
      canvas.width = desiredW;
      canvas.height = desiredH;
      canvas.style.width = wrapW + "px";
      canvas.style.height = wrapH + "px";
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    view.W = wrapW; view.H = wrapH;
    fitView();
    ctx.clearRect(0, 0, view.W, view.H);
    if (state.mode === "sketch") updateSketchStatus();

    if (state.mode === "results" && state.result && state.mesh) {
      drawResultsCanvas();
    } else {
      drawModelCanvas();
    }

    if (state.mode === "conditions" && state.selectedEdgeKey && !palette.hidden) {
      positionPalette();
    }
  }

  // ================================================================
  // Palette
  // ================================================================
  // Edge label. Determined ENTIRELY by the edge's midpoint, compared to
  // the bounding box of the polygon. Winding-independent, polyIdx-
  // independent, and identical to how the human eye reads the drawing.
  // The "edge number" in the returned string is a stable identifier
  // (polyIdx + 1), but it is not the name; the name is Top / Bottom /
  // Left / Right / Diagonal.
  //
  // Any code that needs "the edge the user just clicked" must convert
  // its polyIdx to a display name here, and any code that needs "the
  // polygon edge closest to this mesh facet" must NOT go through a
  // name — it must find the polyIdx whose endpoints both lie on that
  // facet. See polygonEdgesOnFacet() below.
  function edgeDisplayName(polyIdx) {
    if (polyIdx == null || !state.polygon[polyIdx]) return "Edge";
    const poly = state.polygon;
    const p1 = poly[polyIdx], p2 = poly[(polyIdx + 1) % poly.length];
    const mx = (p1.x + p2.x) / 2;
    const my = (p1.y + p2.y) / 2;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const p of poly) {
      if (p.x < minX) minX = p.x; if (p.x > maxX) maxX = p.x;
      if (p.y < minY) minY = p.y; if (p.y > maxY) maxY = p.y;
    }
    const w = Math.max(maxX - minX, 1e-9);
    const h = Math.max(maxY - minY, 1e-9);
    const fx = (mx - minX) / w;
    const fy = (my - minY) / h;
    const T = 0.06;
    const nearTop = fy >= 1 - T, nearBottom = fy <= T;
    const nearRight = fx >= 1 - T, nearLeft = fx <= T;
    let name;
    if (nearTop && !nearLeft && !nearRight) name = "Top";
    else if (nearBottom && !nearLeft && !nearRight) name = "Bottom";
    else if (nearLeft && !nearTop && !nearBottom) name = "Left";
    else if (nearRight && !nearTop && !nearBottom) name = "Right";
    else name = "Diagonal";
    return `${name} edge (${polyIdx + 1})`;
  }

  // For a given mesh facet, return the polygon edge index whose two
  // endpoints lie on that facet's endpoints. This is the CORRECT
  // mapping — the previous midpoint-nearest match was wrong on any
  // mesh refined past a few triangles, because a facet at the middle
  // of the top edge sits closer to a diagonal polygon edge's midpoint
  // than to the top edge's own midpoint.
  //
  // "Lies on" is: the facet midpoint is within a small fraction of the
  // polygon edge length of the polygon edge. That is enough for a
  // convex polygon; for a concave outline the closest polygon edge on
  // the facet's line wins, which is the visually obvious edge.
  function polygonEdgesOnFacet(facetId) {
    const mesh = state.mesh;
    if (!mesh) return [];
    const facet = mesh.boundaryFacets.find(f => f.id === facetId);
    if (!facet) return [];
    const a = mesh.nodes[facet.a], b = mesh.nodes[facet.b];
    const mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2;
    const out = [];
    for (let i = 0; i < state.polygon.length; i++) {
      const p1 = state.polygon[i], p2 = state.polygon[(i + 1) % state.polygon.length];
      const ex = p2.x - p1.x, ey = p2.y - p1.y;
      const len = Math.hypot(ex, ey) || 1;
      // Distance from facet midpoint to the infinite line through p1-p2.
      const dist = Math.abs((mx - p1.x) * ey - (my - p1.y) * ex) / len;
      // Project onto the segment; must lie inside [0,1].
      const t = ((mx - p1.x) * ex + (my - p1.y) * ey) / (len * len);
      if (dist < Math.max(1e-6, len * 0.02) && t >= -1e-6 && t <= 1 + 1e-6) {
        out.push(i);
      }
    }
    return out;
  }

  function positionPalette() {
    if (palette.hidden || !state.selectedAnchor) return;
    const wrapW = canvasWrap.clientWidth;
    const wrapH = canvasWrap.clientHeight;
    const pw = palette.offsetWidth || 240;
    const ph = palette.offsetHeight || 160;
    let left = state.selectedAnchor.x - pw / 2;
    let top = state.selectedAnchor.y - ph / 2;
    left = Math.max(8, Math.min(wrapW - pw - 8, left));
    top = Math.max(8, Math.min(wrapH - ph - 8, top));
    palette.style.left = left + "px";
    palette.style.top = top + "px";
  }

  function newBcRecord(type) {
    if (state.kind === "elasticity") {
      if (type === "pin") return { type: "pin", ux: false, uy: false, value: 0 };
      if (type === "force") return { type: "force", tx: 0, ty: 0 };
      if (type === "pressure") return { type: "pressure", p: 0, direction: "outward" };
    } else {
      if (type === "pin") return { type: "pin", T: 0 };
      if (type === "force") return { type: "force", q: 0 };
      if (type === "robin") return { type: "robin", h: 0, tInf: 0 };
    }
    return null;
  }

  function renderPalette() {
    if (!state.selectedEdgeKey || state.selectedPolyIdx == null) {
      palette.hidden = true;
      return;
    }
    palette.hidden = false;
    palEdgeName.textContent = edgeDisplayName(state.selectedPolyIdx);

    const rec = state.edgeBcs.get(state.selectedEdgeKey);
    const currentType = rec ? rec.type : "free";

    palTypes.innerHTML = "";
    for (const t of TYPE_CONFIG[state.kind]) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = t.label;
      btn.setAttribute("role", "radio");
      btn.setAttribute("aria-checked", t.id === currentType ? "true" : "false");
      btn.setAttribute("aria-label", t.label + " boundary condition");
      btn.addEventListener("click", () => setBcType(t.id));
      palTypes.appendChild(btn);
    }

    palBody.innerHTML = "";
    if (currentType === "free") {
      const p = document.createElement("p");
      p.style.margin = "6px 0 0";
      p.style.color = "#6b7280";
      p.style.fontSize = "11px";
      p.textContent = "No boundary condition on this edge.";
      palBody.appendChild(p);
    } else if (state.kind === "elasticity") {
      if (currentType === "pin") renderPinElasticityBody(rec);
      else if (currentType === "force") renderForceElasticityBody(rec);
      else if (currentType === "pressure") renderPressureBody(rec);
    } else {
      if (currentType === "pin") renderPinConductionBody(rec);
      if (currentType === "force") renderFluxBody(rec);
      if (currentType === "robin") renderRobinBody(rec);
    }

    positionPalette();
    updateLegend();
  }

  function setBcType(type) {
    if (!state.selectedEdgeKey) return;
    if (type === "free") {
      state.edgeBcs.delete(state.selectedEdgeKey);
    } else {
      state.edgeBcs.set(state.selectedEdgeKey, newBcRecord(type));
    }
    renderPalette();
    redraw();
    updateLegend();
    updateSolveButton();
    syncBcEditor();
  }

  // ================================================================
  // Boundary conditions editor (the always-visible one)
  //
  // The palette is a transient dialog triggered by an edge click; the
  // panel below is the discoverable path. Both write the same record
  // shape (state.edgeBcs), so a BC set either way is indistinguishable
  // afterwards. The panel's job is three things the palette does not do:
  //   1. list every boundary edge up front, so the user does not have
  //      to hunt for one on the canvas;
  //   2. show the current BC (if any) for the picked edge;
  //   3. show every BC that is already set, so "did my pin take?" is a
  //      question the panel answers without a click.
  // ================================================================
  function boundaryEdges() {
    const out = [];
    if (!state.polygon.length) return out;
    const usedPolyIdx = new Set();
    if (state.mesh) {
      for (const f of state.mesh.boundaryFacets) {
        const idx = state.facetPolyEdge.get(f.id);
        if (idx != null && idx >= 0) usedPolyIdx.add(idx);
      }
    }
    for (let i = 0; i < state.polygon.length; i++) {
      if (state.mesh && !usedPolyIdx.has(i)) continue;
      out.push({
        polyIdx: i,
        key: polyEdgeKey(state.polygon, i),
        name: edgeDisplayName(i),
      });
    }
    return out;
  }

  function populateEdgeSelect() {
    const sel = el("bc-edge");
    if (!sel) return;
    const edges = boundaryEdges();
    const prev = sel.value;
    sel.innerHTML = "";
    if (!edges.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = state.mesh ? "(no boundary edges)" : "Click a few vertices first";
      sel.appendChild(opt);
      sel.disabled = true;
      return;
    }
    sel.disabled = false;
    for (const e of edges) {
      const opt = document.createElement("option");
      opt.value = e.key;
      opt.textContent = e.name + " · " + (state.edgeBcs.get(e.key) ? describeBc(state.edgeBcs.get(e.key)) : "free");
      sel.appendChild(opt);
    }
    // Precedence: the state's explicit pick wins over the select's
    // last value. selectEdge() and the dropdown's change handler both
    // write state.bcEditorEdgeKey; the select's `prev` value is only a
    // fallback for the case where the state was cleared (e.g. a type
    // change that reset the record). Without this, clicking an edge on
    // the canvas updates state.bcEditorEdgeKey, but populateEdgeSelect
    // then overwrites it with the previous select value, and the BC
    // lands on whichever edge the select happened to show — the bottom,
    // by default.
    let keep = null;
    if (state.bcEditorEdgeKey && edges.some(e => e.key === state.bcEditorEdgeKey)) {
      keep = state.bcEditorEdgeKey;
    } else if (prev && edges.some(e => e.key === prev)) {
      keep = prev;
    } else {
      keep = edges[0].key;
    }
    sel.value = keep;
    state.bcEditorEdgeKey = keep;
  }

  function syncBcEditor() {
    populateEdgeSelect();
    const typesBox = el("bc-types");
    const fieldsBox = el("bc-fields");
    const hint = el("bc-hint");
    if (!typesBox || !fieldsBox || !hint) return;

    const key = state.bcEditorEdgeKey;
    const edges = boundaryEdges();
    const edgeInfo = edges.find(e => e.key === key);
    if (!edgeInfo) {
      typesBox.innerHTML = "";
      fieldsBox.innerHTML = "";
      hint.className = "bc-hint";
      hint.textContent = state.mesh
        ? "Draw or select an edge first."
        : "Draw the outline, then Mesh, then pick an edge here.";
      return;
    }

    const rec = state.edgeBcs.get(key);
    const currentType = rec ? rec.type : "free";

    typesBox.innerHTML = "";
    for (const t of TYPE_CONFIG[state.kind]) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = t.label;
      btn.setAttribute("role", "radio");
      btn.setAttribute("aria-checked", t.id === currentType ? "true" : "false");
      btn.addEventListener("click", () => {
        const rec2 = state.edgeBcs.get(key);
        const next = t.id === "free" ? null : newBcRecord(t.id);
        if (next) state.edgeBcs.set(key, next);
        else state.edgeBcs.delete(key);
        // Mirror the palette so both paths agree.
        state.selectedEdgeKey = key;
        state.selectedPolyIdx = edgeInfo.polyIdx;
        syncBcEditor();
        updateLegend();
        updateSolveButton();
        redraw();
      });
      typesBox.appendChild(btn);
    }

    fieldsBox.innerHTML = "";
    if (currentType === "free") {
      const p = document.createElement("p");
      p.style.margin = "6px 0 0";
      p.style.color = "#6b7280";
      p.style.fontSize = "12px";
      p.textContent = "No boundary condition on this edge. Choose a type above.";
      fieldsBox.appendChild(p);
      hint.className = "bc-hint";
      hint.textContent = "";
      return;
    }
    // Reuse the palette's field builders so the two surfaces stay in
    // lockstep. Those builders append to `palBody` (the palette's body),
    // not `fieldsBox`; move the appended children across after the
    // renderer runs. Rendering into `palBody` first is deliberate: it
    // keeps `renderPalette` working unchanged for users who prefer the
    // canvas dialog, and the move is one `appendChild` per field.
    palBody.innerHTML = "";        // clear any leftover fields from a prior type
    fieldsBox.innerHTML = "";      // clear the editor's own container too
    if (state.kind === "elasticity") {
      if (currentType === "pin") renderPinElasticityBody(rec);
      else if (currentType === "force") renderForceElasticityBody(rec);
      else if (currentType === "pressure") renderPressureBody(rec);
    } else {
      if (currentType === "pin") renderPinConductionBody(rec);
      else if (currentType === "force") renderFluxBody(rec);
      else if (currentType === "robin") renderRobinBody(rec);
    }
    movePaletteFieldsInto(fieldsBox);
    hint.className = "bc-hint ok";
    hint.textContent = `${edgeInfo.name}: ${describeBc(rec)}`;
    renderBcList();
  }

  // The list at the top of the BC editor. One row per set BC, with
  // edge name, description, and a remove button. Clicking a row picks
  // that edge in the editor below. This is what "visible BCs" means:
  // the list is live, above the editor, and reads as a ledger.
  function renderBcList() {
    const list = el("bc-list");
    const empty = el("bc-empty");
    if (!list || !empty) return;
    list.innerHTML = "";
    const edges = boundaryEdges();
    let n = 0;
    for (const e of edges) {
      const rec = state.edgeBcs.get(e.key);
      if (!rec) continue;
      n++;
      const li = document.createElement("li");
      li.className = "bc-list-row";
      li.setAttribute("role", "button");
      li.setAttribute("tabindex", "0");
      if (e.key === state.bcEditorEdgeKey) li.setAttribute("aria-selected", "true");
      const dot = document.createElement("span");
      dot.className = "bc-list-dot";
      dot.style.background = bcColor(rec);
      const label = document.createElement("span");
      label.className = "bc-list-label";
      label.innerHTML = `<strong>${escapeHtml(e.name)}</strong> · ${escapeHtml(describeBc(rec))}`;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "bc-list-x";
      remove.title = "Remove this boundary condition";
      remove.setAttribute("aria-label", `Remove ${e.name}`);
      remove.textContent = "×";
      remove.addEventListener("click", (ev) => {
        ev.stopPropagation();
        state.edgeBcs.delete(e.key);
        if (state.bcEditorEdgeKey === e.key) state.bcEditorEdgeKey = null;
        redraw();
        updateSolveButton();
        updateModelCheckPanel();
        syncBcEditor();
      });
      const pick = () => {
        state.bcEditorEdgeKey = e.key;
        state.selectedEdgeKey = e.key;
        state.selectedPolyIdx = e.polyIdx;
        syncBcEditor();
        redraw();
      };
      li.addEventListener("click", pick);
      li.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); pick(); }
      });
      li.appendChild(dot);
      li.appendChild(label);
      li.appendChild(remove);
      list.appendChild(li);
    }
    empty.hidden = n > 0;
  }
  // through a shim so the BC editor can reuse them without duplicating
  // the nine field renderers. `palBody` is a DOM node; the shim passes
  // it through, and after each `renderXxxBody` call returns, we move
  // the appended children into `fieldsBox`. That is one extra append
  // per edit and it keeps a single source of truth for the fields.
  function movePaletteFieldsInto(fieldsBox) {
    if (!palBody) return;
    while (palBody.firstChild) fieldsBox.appendChild(palBody.firstChild);
  }

  function onBcApply() {
    const key = state.bcEditorEdgeKey;
    if (!key) return;
    // Fields already wrote through to state.edgeBcs on input. Applying
    // is a no-op in data terms; it exists so the button is not a lie.
    // It re-renders both surfaces so the user sees the change take
    // effect everywhere (canvas glyphs, legend, BC list).
    state.selectedEdgeKey = key;
    const edges = boundaryEdges();
    const info = edges.find(e => e.key === key);
    if (info) state.selectedPolyIdx = info.polyIdx;
    redraw();
    updateLegend();
    updateSolveButton();
    updateModelCheckPanel();
    syncBcEditor();
  }

  function onBcClear() {
    const key = state.bcEditorEdgeKey;
    if (!key) return;
    state.edgeBcs.delete(key);
    redraw();
    updateLegend();
    updateSolveButton();
    updateModelCheckPanel();
    syncBcEditor();
  }

  // Called from onCanvasMouseDown's conditions branch and from
  // requestMesh: keep the panel in step with the canvas selection.
  function setSelectedEdge(key, polyIdx) {
    state.selectedEdgeKey = key;
    state.selectedPolyIdx = polyIdx;
    state.bcEditorEdgeKey = key;
    syncBcEditor();
  }

  function mkNumberField(parent, labelText, val, ariaLabel, onInput) {
    const lbl = document.createElement("label");
    lbl.textContent = labelText;
    const inp = document.createElement("input");
    inp.type = "number";
    inp.step = "any";
    inp.value = val;
    inp.setAttribute("aria-label", ariaLabel);
    inp.addEventListener("input", () => {
      const v = parseFloat(inp.value);
      onInput(Number.isFinite(v) ? v : 0);
      redraw(); updateLegend(); updateSolveButton();
    });
    lbl.appendChild(inp);
    parent.appendChild(lbl);
    return inp;
  }

  function renderPinElasticityBody(rec) {
    const row = document.createElement("div");
    row.className = "check-row";
    const mkCheck = (labelText, checked, ariaLabel, onChange) => {
      const lbl = document.createElement("label");
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.checked = checked;
      chk.setAttribute("aria-label", ariaLabel);
      chk.addEventListener("change", () => { onChange(chk.checked); redraw(); updateLegend(); updateSolveButton(); });
      lbl.appendChild(chk);
      lbl.append(" " + labelText);
      return lbl;
    };
    row.appendChild(mkCheck("ux", rec.ux, "Pin x displacement", v => rec.ux = v));
    row.appendChild(mkCheck("uy", rec.uy, "Pin y displacement", v => rec.uy = v));
    palBody.appendChild(row);
    mkNumberField(palBody, "value", rec.value, "Pinned displacement value", v => rec.value = v);
  }

  function renderForceElasticityBody(rec) {
    const row = document.createElement("div");
    row.className = "row";
    const c1 = document.createElement("div");
    const c2 = document.createElement("div");
    mkNumberField(c1, "tx", rec.tx, "Traction x", v => rec.tx = v);
    mkNumberField(c2, "ty", rec.ty, "Traction y", v => rec.ty = v);
    row.appendChild(c1); row.appendChild(c2);
    palBody.appendChild(row);
  }

  function renderPressureBody(rec) {
    mkNumberField(palBody, "p", rec.p, "Pressure magnitude", v => rec.p = v);
    const lbl = document.createElement("label");
    lbl.textContent = "direction";
    palBody.appendChild(lbl);
    const dir = document.createElement("div");
    dir.className = "segmented";
    dir.setAttribute("role", "radiogroup");
    dir.setAttribute("aria-label", "Pressure direction");
    for (const d of ["outward", "inward"]) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = d;
      btn.setAttribute("role", "radio");
      btn.setAttribute("aria-checked", rec.direction === d ? "true" : "false");
      btn.addEventListener("click", () => {
        rec.direction = d;
        for (const b of dir.children) b.setAttribute("aria-checked", b === btn ? "true" : "false");
        redraw(); updateLegend(); updateSolveButton();
      });
      dir.appendChild(btn);
    }
    palBody.appendChild(dir);
  }

  function renderPinConductionBody(rec) {
    mkNumberField(palBody, "T", rec.T, "Fixed temperature", v => rec.T = v);
  }

  function renderFluxBody(rec) {
    mkNumberField(palBody, "q", rec.q, "Heat flux", v => rec.q = v);
  }

  function renderRobinBody(rec) {
    mkNumberField(palBody, "h", rec.h, "Robin coefficient h", v => rec.h = v);
    mkNumberField(palBody, "T∞", rec.tInf, "Ambient temperature", v => rec.tInf = v);
  }

  // ================================================================
  // Legend
  // ================================================================
  function bcColor(rec) {
    if (!rec) return "#cbd5e1";
    if (state.kind === "elasticity") {
      if (rec.type === "pin") return "#047857";
      if (rec.type === "force") return "#1d4ed8";
      if (rec.type === "pressure") return "#b91c1c";
    } else {
      if (rec.type === "pin") return "#047857";
      if (rec.type === "force") return "#1d4ed8";
      if (rec.type === "robin") return "#d97706";
    }
    return "#cbd5e1";
  }

  function describeBc(rec) {
    if (!rec) return "free";
    if (state.kind === "elasticity") {
      if (rec.type === "pin") {
        const ux = rec.ux ? `ux=${rec.value}` : "ux=free";
        const uy = rec.uy ? `uy=${rec.value}` : "uy=free";
        return `pin (${ux}, ${uy})`;
      }
      if (rec.type === "force") return `force (tx=${rec.tx}, ty=${rec.ty})`;
      if (rec.type === "pressure") return `pressure p=${rec.p} ${rec.direction}`;
    } else {
      if (rec.type === "pin") return `fixed T=${rec.T}`;
      if (rec.type === "force") return `flux q=${rec.q}`;
      if (rec.type === "robin") return `robin h=${rec.h}, T∞=${rec.tInf}`;
    }
    return rec.type;
  }

  function updateLegend() {
    legendList.innerHTML = "";
    let count = 0;
    for (let i = 0; i < state.polygon.length; i++) {
      const key = polyEdgeKey(state.polygon, i);
      const rec = state.edgeBcs.get(key);
      if (!rec) continue;
      count++;
      const li = document.createElement("li");
      li.setAttribute("role", "button");
      li.setAttribute("tabindex", "0");
      li.setAttribute("aria-label", edgeDisplayName(i) + ": " + describeBc(rec));
      if (key === state.selectedEdgeKey) li.setAttribute("aria-selected", "true");
      const sw = document.createElement("span");
      sw.className = "swatch";
      sw.style.background = bcColor(rec);
      li.appendChild(sw);
      li.append(`${edgeDisplayName(i)} — ${describeBc(rec)}`);
      li.addEventListener("click", () => {
        setMode("conditions");
        selectEdge(key, i);
      });
      li.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          setMode("conditions");
          selectEdge(key, i);
        }
      });
      li.addEventListener("mouseenter", () => { state.hoveredEdgeKey = key; redraw(); });
      li.addEventListener("mouseleave", () => { state.hoveredEdgeKey = null; redraw(); });
      legendList.appendChild(li);
    }
    legendEmpty.hidden = count > 0;
    renderBcList();
  }

  // ================================================================
  // Selection and mode
  // ================================================================
  function selectEdge(key, polyIdx) {
    state.selectedEdgeKey = key;
    state.selectedPolyIdx = polyIdx;
    state.bcEditorEdgeKey = key;
    state.selectedNode = null;
    state.selectedTri = null;

    const p1 = state.polygon[polyIdx];
    const p2 = state.polygon[(polyIdx + 1) % state.polygon.length];
    const mid = m2c((p1.x + p2.x) / 2, (p1.y + p2.y) / 2);

    const { nx, ny } = polyEdgeOutwardNormal(state.polygon, polyIdx);
    const off = 70;
    state.selectedAnchor = { x: mid.x + nx * off, y: mid.y - ny * off };

    renderPalette();
    syncBcEditor();
    renderBcList();
    redraw();
    updateLegend();
    updateSolveButton();
  }

  function deselectEdge() {
    state.selectedEdgeKey = null;
    state.selectedPolyIdx = null;
    state.selectedAnchor = null;
    palette.hidden = true;
    redraw();
    updateLegend();
    updateSolveButton();
  }

  function setMode(mode) {
    state.mode = mode;
    for (const btn of root.querySelectorAll(".mode-btn")) {
      btn.setAttribute("aria-selected", btn.dataset.mode === mode ? "true" : "false");
    }
    const st = el("sketch-tools");
    if (st) st.hidden = mode !== "sketch";

    if (mode === "conditions") {
      if (state.selectedEdgeKey && state.selectedPolyIdx != null) {
        renderPalette();
      } else {
        palette.hidden = true;
      }
    } else {
      palette.hidden = true;
    }

    resultsLegend.hidden = !(mode === "results" && state.result);
    if (mode === "results" && state.result) updateResultsLegendRange();

    updateHint();
    redraw();
  }

  // ================================================================
  // Solve
  // ================================================================
  function canSolve() {
    if (!state.mesh) return false;
    for (const [, rec] of state.edgeBcs) {
      if (state.kind === "elasticity" && rec.type === "pin" && (rec.ux || rec.uy)) return true;
      if (state.kind === "conduction" && rec.type === "pin") return true;
    }
    return false;
  }

  function buildPayload() {
    const mesh = state.mesh;
    const kind = state.kind;
    const dirichlet = {}, neumann = {}, pressure = {}, robin = {};
    for (const f of mesh.boundaryFacets) {
      const polyIdx = state.facetPolyEdge.get(f.id);
      if (polyIdx == null || polyIdx < 0) continue;
      const key = polyEdgeKey(state.polygon, polyIdx);
      const rec = state.edgeBcs.get(key);
      if (!rec) continue;
      if (kind === "elasticity") {
        if (rec.type === "pin" && (rec.ux || rec.uy)) {
          dirichlet[f.id] = [rec.ux ? rec.value : null, rec.uy ? rec.value : null];
        } else if (rec.type === "force") {
          neumann[f.id] = [rec.tx, rec.ty];
        } else if (rec.type === "pressure") {
          pressure[f.id] = rec.direction === "outward" ? -rec.p : rec.p;
        }
      } else {
        if (rec.type === "pin") {
          dirichlet[f.id] = rec.T;
        } else if (rec.type === "force") {
          neumann[f.id] = rec.q;
        } else if (rec.type === "robin") {
          robin[f.id] = [rec.h, rec.tInf];
        }
      }
    }

    const payload = {
      kind,
      // Persist boundary_facets so the round-trip through a stored fea
      // block can rebuild the facet list without re-fetching the mesh.
      // fea.py's _parse_mesh ignores unknown keys.
      mesh: {
        nodes: mesh.nodes,
        elements: mesh.elements,
        boundary_facets: mesh.boundaryFacets.map(f => ({
          id: f.id, midpoint: f.midpoint, nodes: [f.a, f.b], edge: f.edge,
        })),
      },
      material: kind === "elasticity"
        ? {
            E: Number(el("inp-E").value),
            nu: Number(el("inp-nu").value),
            plane: el("inp-plane").value,
          }
        : { k: Number(el("inp-k").value) },
      dirichlet,
      neumann,
    };
    if (Object.keys(pressure).length) payload.pressure = pressure;
    if (Object.keys(robin).length) payload.robin = robin;
    return payload;
  }

  function showError(msg) {
    solveError.textContent = String(msg);
    solveError.hidden = false;
  }

  async function solve() {
    solveError.hidden = true;
    solveError.textContent = "";
    if (!state.mesh) return;

    const payload = buildPayload();
    state.payload = payload;

    const oldLabel = btnSolve.textContent;
    btnSolve.disabled = true;
    btnSolve.textContent = "Solving…";
    try {
      const r = await fetch(API_BASE + "/api/fea/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ payload }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) {
        showError(data && data.detail ? data.detail : `HTTP ${r.status}`);
        return;
      }
      state.result = data;
      applyAutoMagnification();
      setMode("results");
      updateResultsLegendRange();
      updateModelCheckPanel();
      redraw();
    } catch (err) {
      showError("Solve request failed: " + err.message);
    } finally {
      btnSolve.textContent = oldLabel;
      updateSolveButton();
      updateModelCheckPanel();
    }
  }

  // ================================================================
  // Results legend (the colour ramp at the bottom of the canvas)
  // ================================================================
  function updateResultsLegendRange() {
    if (!state.result) return;
    const values = getNodeValues();
    if (!values.length) return;
    const stats = currentFieldStats();
    resMin.textContent = stats.vmin.toExponential(2);
    resMax.textContent = stats.vmax.toExponential(2);

    const rctx = resRamp.getContext("2d");
    const W = resRamp.width;
    for (let x = 0; x < W; x++) {
      rctx.fillStyle = viridis(x / (W - 1));
      rctx.fillRect(x, 0, 1, resRamp.height);
    }

    if (state.selectedNode != null && values[state.selectedNode] !== undefined) {
      const v = values[state.selectedNode];
      const t = (v - stats.vmin) / stats.span;
      resTick.style.left = (t * 100) + "%";
      resTick.hidden = false;
    } else {
      resTick.hidden = true;
    }
  }

  // ================================================================
  // Canvas events
  // ================================================================
  function getCanvasPos(ev) {
    const rect = canvas.getBoundingClientRect();
    return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
  }

  function snapStep() {
    const raw = 16 / view.scale;
    const p = Math.pow(10, Math.floor(Math.log10(raw)));
    const f = raw / p;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
  }

  function snapPos(pos, ev) {
    if (ev && ev.altKey) return pos;
    const step = snapStep();
    const m = c2m(pos.x, pos.y);
    return m2c(Math.round(m.x / step) * step, Math.round(m.y / step) * step);
  }

  function hitTestVertex(pos) {
    let best = -1, bestD = 10;
    for (let i = 0; i < state.polygon.length; i++) {
      const c = m2c(state.polygon[i].x, state.polygon[i].y);
      const d = Math.hypot(pos.x - c.x, pos.y - c.y);
      if (d < bestD) { bestD = d; best = i; }
    }
    return best;
  }

  function hitTestBoundaryEdge(pos) {
    if (!state.mesh) return null;
    const tol = 10;
    let best = null, bestD = tol;
    for (const f of state.mesh.boundaryFacets) {
      const c1 = m2c(state.mesh.nodes[f.a][0], state.mesh.nodes[f.a][1]);
      const c2 = m2c(state.mesh.nodes[f.b][0], state.mesh.nodes[f.b][1]);
      const d = distToSegment(pos.x, pos.y, c1.x, c1.y, c2.x, c2.y);
      if (d < bestD) { bestD = d; best = f; }
    }
    if (!best) return null;
    const polyIdx = state.facetPolyEdge.get(best.id);
    if (polyIdx == null || polyIdx < 0) return null;
    return { facet: best, polyIdx, key: polyEdgeKey(state.polygon, polyIdx) };
  }

  function onCanvasMouseDown(ev) {
    if (ev.button !== 0) return;
    ev.preventDefault();
    const pos = getCanvasPos(ev);

    if (state.mode === "results") {
      handleResultsClick(pos);
      return;
    }

    if (state.mode === "sketch") {
      const vi = hitTestVertex(pos);
      if (vi >= 0) {
        state.vertexDrag = { idx: vi, moved: false };
        updateHint();
        return;
      }
    }

    if (state.mode === "conditions") {
      const hit = hitTestBoundaryEdge(pos);
      if (hit) selectEdge(hit.key, hit.polyIdx);
      else deselectEdge();
      return;
    }

    if (state.mesh) {
      const hit = hitTestBoundaryEdge(pos);
      if (hit) {
        setMode("conditions");
        selectEdge(hit.key, hit.polyIdx);
      }
      return;
    }

    const cpos = snapPos(pos, ev);

    if (state.tool === "polygon") {
      if (state.polygon.length >= 3) {
        const first = m2c(state.polygon[0].x, state.polygon[0].y);
        if (Math.hypot(pos.x - first.x, pos.y - first.y) < 12) {
          updateHint();
          redraw();
          return;
        }
      }
      const m = c2m(cpos.x, cpos.y);
      const last = state.polygon[state.polygon.length - 1];
      if (last && Math.hypot(m.x - last.x, m.y - last.y) < 1e-9) return;
      state.polygon.push(m);
      updateHint();
      updateRefineLabel();
      redraw();
    } else if (state.tool === "rectangle") {
      const m = c2m(pos.x, pos.y);
      state.rectDrag = { start: m, current: m };
    }
  }

  function invalidateMeshForEdit() {
    if (!state.mesh) return;
    state.viewLock = { scale: view.scale, ox: view.ox, oy: view.oy };
    state.mesh = null;
    state.facetPolyEdge = new Map();
    state.result = null;
    state.selectedEdgeKey = null;
    state.selectedPolyIdx = null;
    state.selectedNode = null;
    state.selectedTri = null;
    palette.hidden = true;
    btnMesh.textContent = "Mesh";
    updateLegend();
    updateSolveButton();
  }

  function dragVertexTo(pos, ev) {
    const d = state.vertexDrag;
    const m = (() => { const c = snapPos(pos, ev); return c2m(c.x, c.y); })();
    const v = state.polygon[d.idx];
    if (Math.hypot(m.x - v.x, m.y - v.y) < 1e-12) return;
    if (!d.moved) { d.moved = true; invalidateMeshForEdit(); }
    const n = state.polygon.length;
    const idxs = n >= 3 ? [(d.idx - 1 + n) % n, d.idx] : [];
    const recs = idxs.map(i => state.edgeBcs.get(polyEdgeKey(state.polygon, i)));
    idxs.forEach(i => state.edgeBcs.delete(polyEdgeKey(state.polygon, i)));
    v.x = m.x; v.y = m.y;
    idxs.forEach((i, j) => { if (recs[j]) state.edgeBcs.set(polyEdgeKey(state.polygon, i), recs[j]); });
  }

  function onCanvasMouseMove(ev) {
    const pos = getCanvasPos(ev);
    state.mouseHover = pos;

    if (state.vertexDrag) {
      dragVertexTo(pos, ev);
      redraw();
      return;
    }
    if (state.mode === "sketch") {
      const hv = hitTestVertex(pos);
      if (hv !== state.hoverVertex) {
        state.hoverVertex = hv;
        canvas.style.cursor = hv >= 0 ? "grab" : "crosshair";
        redraw();
      }
    } else if (state.hoverVertex !== -1) {
      state.hoverVertex = -1;
      canvas.style.cursor = "crosshair";
    }

    if (state.rectDrag) {
      state.rectDrag.current = c2m(pos.x, pos.y);
      redraw();
      return;
    }

    if (state.mode === "sketch" && state.tool === "polygon" && state.polygon.length > 0 && !state.mesh) {
      redraw();
      return;
    }

    if (state.mode === "conditions" && state.mesh) {
      const hit = hitTestBoundaryEdge(pos);
      const key = hit ? hit.key : null;
      if (key !== state.hoveredEdgeKey) {
        state.hoveredEdgeKey = key;
        redraw();
      }
    }
  }

  function onGlobalMouseUp(ev) {
    if (state.vertexDrag) {
      state.vertexDrag = null;
      updateLegend();
      updateSolveButton();
      updateHint();
      redraw();
      return;
    }
    if (!state.rectDrag) return;
    const rect = canvas.getBoundingClientRect();
    const pos = { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    const m = c2m(pos.x, pos.y);
    const start = state.rectDrag.start;
    let w = Math.abs(m.x - start.x);
    let h = Math.abs(m.y - start.y);
    if (w < 1e-6 && h < 1e-6) {
      state.polygon = [
        { x: start.x - 0.5, y: start.y - 0.5 },
        { x: start.x + 0.5, y: start.y - 0.5 },
        { x: start.x + 0.5, y: start.y + 0.5 },
        { x: start.x - 0.5, y: start.y + 0.5 },
      ];
    } else {
      const x0 = Math.min(start.x, m.x);
      const y0 = Math.min(start.y, m.y);
      state.polygon = [
        { x: x0, y: y0 },
        { x: x0 + w, y: y0 },
        { x: x0 + w, y: y0 + h },
        { x: x0, y: y0 + h },
      ];
    }
    state.rectDrag = null;
    state.edgeBcs.clear();
    updateHint();
    updateRefineLabel();
    updateLegend();
    updateSolveButton();
    redraw();
  }

  function onCanvasDblClick() {
    if (state.mode !== "sketch" || state.mesh || state.tool !== "polygon") return;
    if (state.polygon.length < 3) return;
    const n = state.polygon.length;
    const p1 = state.polygon[n - 1], p2 = state.polygon[n - 2];
    if (Math.hypot(p1.x - p2.x, p1.y - p2.y) < 1e-6) state.polygon.pop();
    updateHint();
    updateRefineLabel();
    redraw();
  }

  function onCanvasContextMenu(ev) {
    if (state.mode !== "sketch" || state.mesh) return;
    ev.preventDefault();
    if (state.polygon.length === 0) return;
    state.polygon.pop();
    if (state.polygon.length === 1) state.polygon = [];
    updateHint();
    updateRefineLabel();
    redraw();
  }

  function onCanvasLeave() {
    state.mouseHover = null;
    if (state.mode === "sketch") redraw();
  }

  function handleResultsClick(pos) {
    if (!state.result || !state.mesh) return;
    const mesh = state.mesh;
    // Pick against what is drawn: the displaced (magnified) mesh.
    const dn = displacedNodes();

    let bestNode = null, bestD = 10;
    for (let i = 0; i < dn.length; i++) {
      const c = m2c(dn[i][0], dn[i][1]);
      const d = Math.hypot(pos.x - c.x, pos.y - c.y);
      if (d < bestD) { bestD = d; bestNode = i; }
    }
    if (bestNode !== null) {
      state.selectedNode = bestNode;
      state.selectedTri = null;
      updateResultsLegendRange();
      redraw();
      return;
    }

    const m = c2m(pos.x, pos.y);
    for (let ti = 0; ti < mesh.elements.length; ti++) {
      const [i, j, k] = mesh.elements[ti];
      if (pointInTriangle(m, dn[i], dn[j], dn[k])) {
        state.selectedTri = ti;
        state.selectedNode = null;
        updateResultsLegendRange();
        redraw();
        return;
      }
    }
    state.selectedNode = null;
    state.selectedTri = null;
    updateResultsLegendRange();
    redraw();
  }

  // ================================================================
  // Keyboard navigation
  // ================================================================
  function onCanvasKeyDown(ev) {
    if (ev.key === "Escape") { deselectEdge(); return; }
    if (!state.mesh) return;
    if (state.mode !== "conditions" && !(state.mode === "sketch")) return;

    const keys = state.polygon.map((_, i) => polyEdgeKey(state.polygon, i));
    if (!keys.length) return;

    const hasSel = keys.indexOf(state.selectedEdgeKey) >= 0;

    if (ev.key === "ArrowRight" || ev.key === "ArrowDown") {
      ev.preventDefault();
      const idx = hasSel ? keys.indexOf(state.selectedEdgeKey) : -1;
      const nextIdx = (idx + 1) % keys.length;
      setMode("conditions");
      selectEdge(keys[nextIdx], nextIdx);
    } else if (ev.key === "ArrowLeft" || ev.key === "ArrowUp") {
      ev.preventDefault();
      const idx = hasSel ? keys.indexOf(state.selectedEdgeKey) : 0;
      const prevIdx = (idx - 1 + keys.length) % keys.length;
      setMode("conditions");
      selectEdge(keys[prevIdx], prevIdx);
    } else if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      if (!state.selectedEdgeKey) {
        setMode("conditions");
        selectEdge(keys[0], 0);
      } else {
        setMode("conditions");
        renderPalette();
      }
    }
  }

  // ================================================================
  // The four helpers `initFeaEditor`'s boot block calls
  // ================================================================
  function updateRefineLabel() {
    const r = Number(refineInput.value) || 0;
    refineValue.textContent = `${r}`;
    refineInput.setAttribute("aria-valuetext", `refine ${r}`);
  }

  function updateSketchStatus() {
    state.sketchProblem = polygonProblem(state.polygon);
    const bad = !!state.sketchProblem;
    if (!state.meshBusy) btnMesh.disabled = bad;
    btnMesh.title = bad ? state.sketchProblem : "Generate the finite-element mesh";
    updateHint();
  }

  function updateHint() {
    let text = "", cls = "hint";
    if (state.mode !== "sketch" || state.rectDrag || state.vertexDrag) {
      hint.hidden = true;
      return;
    }
    const n = state.polygon.length;
    if (state.sketchProblem) { text = state.sketchProblem; cls += " warn"; }
    else if (state.mesh) { text = "Drag a vertex to reshape. Press Mesh again afterwards; conditions on the other edges are kept."; cls += " note"; }
    else if (n === 0) {
      text = state.tool === "rectangle"
        ? "Drag to draw a rectangle, or click once for a 1×1 one"
        : "Click to place vertices (right-click undoes the last one), then press Mesh";
    }
    else if (n < 3) { text = "Keep clicking to add vertices (at least 3)"; cls += " note"; }
    else { text = "Drag any vertex to adjust, then press Mesh"; cls += " note"; }
    hint.className = cls;
    hint.textContent = text;
    hint.hidden = false;
  }

  function updateSolveButton() {
    const ok = canSolve();
    btnSolve.disabled = !ok;
    if (!ok) {
      if (!state.mesh) btnSolve.title = "Build a mesh first";
      else btnSolve.title = "Apply at least one displacement/thermal constraint first";
    } else {
      btnSolve.title = "Solve the model";
    }
    // The Insert button in the fragment also depends on a solved payload.
    if (typeof btnInsert !== "undefined" && btnInsert) {
      btnInsert.disabled = !(state.payload && state.result);
    }
  }


  function polygonFromBoundaryFacets(nodes, facets) {
    if (!Array.isArray(nodes) || !Array.isArray(facets) || !facets.length) return [];
    const groups = new Map();
    for (const f of facets) {
      const edge = Number(f.edge);
      const pair = Array.isArray(f.nodes) ? f.nodes : [f.a, f.b];
      if (!Number.isInteger(edge) || edge < 0 || pair.length !== 2) continue;
      if (!groups.has(edge)) groups.set(edge, new Set());
      groups.get(edge).add(Number(pair[0]));
      groups.get(edge).add(Number(pair[1]));
    }
    const edgeIds = Array.from(groups.keys()).sort((a, b) => a - b);
    if (edgeIds.length < 3) return [];
    const ends = [];
    for (const edge of edgeIds) {
      const ids = Array.from(groups.get(edge)).filter(i => Number.isInteger(i) && nodes[i]);
      let best = null, bestD = -1;
      for (let i = 0; i < ids.length; i++) {
        for (let j = i + 1; j < ids.length; j++) {
          const a = nodes[ids[i]], b = nodes[ids[j]];
          const d = (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2;
          if (d > bestD) { bestD = d; best = [ids[i], ids[j]]; }
        }
      }
      if (!best) return [];
      ends.push(best);
    }
    // Orient edge 0 so its end joins edge 1, then follow the edge indices.
    if (ends[1].includes(ends[0][0])) ends[0].reverse();
    if (!ends[1].includes(ends[0][1])) return [];
    const polygon = [];
    let previousEnd = null;
    for (let i = 0; i < ends.length; i++) {
      const pair = ends[i];
      if (previousEnd != null) {
        if (pair[0] === previousEnd) {
          // already oriented
        } else if (pair[1] === previousEnd) {
          pair.reverse();
        } else {
          return [];
        }
      }
      polygon.push({ x: Number(nodes[pair[0]][0]), y: Number(nodes[pair[0]][1]) });
      previousEnd = pair[1];
    }
    return polygon;
  }

  function loadPayloadIntoEditor(payload, result, ui) {
    if (!payload || !payload.mesh) {
      // Reset to empty editor.
      state.mesh = null;
      state.polygon = [];
      state.edgeBcs = new Map();
      state.facetPolyEdge = new Map();
      state.result = null;
      state.payload = null;
      state.selectedEdgeKey = null;
      state.selectedPolyIdx = null;
      state.kind = "elasticity";
      state.bcEditorEdgeKey = null;
      btnMesh.textContent = "Mesh";
      palette.hidden = true;
      updateModelCheckPanel();
      updateLegend();
      updateSolveButton();
      syncBcEditor();
      renderBcList();
      redraw();
      return;
    }

    // Assign into state.mesh FIRST, then read from state.mesh. Never
    // declare a local `const mesh = payload.mesh` here: the closure's
    // hoisted helpers (syncBcEditor, renderBcList, etc.) read state.mesh,
    // and a local binding with the same name shadows it in a way that is
    // easy to get wrong under TDZ when a helper runs before the const
    // initialises. Using state.mesh as the single storage means the
    // helper reads the same object the loader wrote.
    const incoming = payload.mesh;
    state.mesh = {
      nodes: incoming.nodes,
      elements: incoming.elements,
      boundaryFacets: Array.isArray(incoming.boundary_facets) ? incoming.boundary_facets.map(f => ({
        id: f.id,
        midpoint: f.midpoint,
        a: f.nodes[0],
        b: f.nodes[1],
        edge: f.edge,
      })) : [],
    };
    // Restore the original sketch polygon so boundary-condition edge
    // mappings remain correct when a saved FEA block is reopened.
    state.polygon = Array.isArray(ui && ui.polygon)
      ? ui.polygon.map(([x, y]) => ({ x: Number(x), y: Number(y) }))
      : polygonFromBoundaryFacets(incoming.nodes, incoming.boundary_facets);

    if (!state.mesh.boundaryFacets.length) {
      showError("This fea block was stored without boundary_facets. " +
                "It cannot be re-opened for editing; the stored result " +
                "and figure are still valid.");
      state.mesh = null;
      updateModelCheckPanel();
      return;
    }

    if (Array.isArray(incoming.boundary_facets) && incoming.boundary_facets.length) {
      state.facetPolyEdge = buildFacetPolyEdgeMap(state.polygon, incoming.boundary_facets, incoming.nodes);
    } else {
      state.facetPolyEdge = new Map();
    }
    state.edgeBcs = new Map();
    for (const [fid, pair] of Object.entries(payload.dirichlet || {})) {
      const [ux, uy] = pair;
      state.edgeBcs.set(`facet:${fid}`, {
        type: "pin", ux: ux != null, uy: uy != null,
        value: ux != null ? ux : uy, facet: Number(fid),
      });
    }
    for (const [fid, pair] of Object.entries(payload.neumann || {})) {
      state.edgeBcs.set(`facet:${fid}`, { type: "force", tx: pair[0], ty: pair[1], facet: Number(fid) });
    }
    for (const [fid, p] of Object.entries(payload.pressure || {})) {
      state.edgeBcs.set(`facet:${fid}`, { type: "pressure", p, direction: p < 0 ? "outward" : "inward", facet: Number(fid) });
    }
    for (const [fid, pair] of Object.entries(payload.robin || {})) {
      state.edgeBcs.set(`facet:${fid}`, { type: "robin", h: pair[0], tInf: pair[1], facet: Number(fid) });
    }

    state.kind = payload.kind || "elasticity";
    state.payload = payload;
    state.result = result || null;
    state.viewLock = null;
    state.meshStatus = { nodeCount: state.mesh.nodes.length, elementCount: state.mesh.elements.length };

    if (state.kind === "elasticity" && payload.material) {
      el("inp-E").value = payload.material.E;
      el("inp-nu").value = payload.material.nu;
      el("inp-plane").value = payload.material.plane || "plane_stress";
    } else if (payload.material) {
      el("inp-k").value = payload.material.k;
    }

    btnMesh.textContent = "Remesh";
    applyAutoMagnification();
    setMode(state.result ? "results" : "conditions");
    updateModelCheckPanel();
    updateLegend();
    updateSolveButton();
    redraw();
  }

  // getState(): what the worksheet's Insert button reads, snapshotted at
  // the last successful solve. Returns { payload, result } or null.
  function getState() {
    if (!state.payload || !state.result) return null;
    return {
      engine: "fea",
      payload: JSON.parse(JSON.stringify(state.payload)),
      result: JSON.parse(JSON.stringify(state.result)),
      ui: { polygon: state.polygon.map(p => [p.x, p.y]) },
    };
  }

  // ---- Insert button (spec §A.3) ------------------------------------
  btnInsert.addEventListener("click", () => {
    const bundle = getState();
    if (!bundle) { showError("Solve first."); return; }
    if (typeof global._feaInsertHook === "function") {
      global._feaInsertHook(bundle);
    }
  });

  // ---- Render-only selectors (spec §B.7, §B.8) ----------------------
  inpMag.addEventListener("input", () => {
    state.magnification = Math.max(1, Number(inpMag.value) || 1);
    updateModelCheckPanel();
    redraw();
  });
  const btnAdaptiveRun = el("btn-adaptive");
  if (btnAdaptiveRun) btnAdaptiveRun.addEventListener("click", async () => {
    if (!state.payload || !state.result || state.studyBusy || state.kind !== "elasticity") return;
    solveError.hidden = true;
    state.studyBusy = true;
    const label = btnAdaptiveRun.textContent;
    btnAdaptiveRun.textContent = "Running\u2026";
    updateModelCheckPanel();
    const resultAtStart = state.result;   // a re-solve while this runs replaces the object
    try {
      const levels = Number((el("study-levels") || {}).value) || 3;
      const r = await fetch(API_BASE + "/api/fea/adaptive", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ payload: state.payload, levels, theta: 0.5 }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) { showError(data && data.detail ? data.detail : `HTTP ${r.status}`); return; }
      if (state.result === resultAtStart) {            // dropped if the model was re-solved meanwhile
        resultAtStart.study = data.study;               // the uniform curve is the mesh study
        resultAtStart.adaptive = Object.assign({}, data.adaptive, { summary: data.summary });
      }
    } catch (err) {
      showError("Adaptive study request failed: " + err.message);
    } finally {
      state.studyBusy = false;
      btnAdaptiveRun.textContent = label;
      updateModelCheckPanel();
    }
  });

  const btnStudyRun = el("btn-study");
  if (btnStudyRun) btnStudyRun.addEventListener("click", async () => {
    if (!state.payload || !state.result || state.studyBusy) return;
    solveError.hidden = true;
    state.studyBusy = true;
    const label = btnStudyRun.textContent;
    btnStudyRun.textContent = "Running\u2026";
    updateModelCheckPanel();
    const resultAtStart = state.result;   // a re-solve while this runs replaces the object
    try {
      const levels = Number((el("study-levels") || {}).value) || 3;
      const r = await fetch(API_BASE + "/api/fea/convergence", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ payload: state.payload, levels }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) { showError(data && data.detail ? data.detail : `HTTP ${r.status}`); return; }
      if (state.result === resultAtStart) resultAtStart.study = data;   // stale if the model was re-solved meanwhile
    } catch (err) {
      showError("Mesh study request failed: " + err.message);
    } finally {
      state.studyBusy = false;
      btnStudyRun.textContent = label;
      updateModelCheckPanel();
    }
  });

  const btnMagAuto = el("btn-mag-auto");
  if (btnMagAuto) btnMagAuto.addEventListener("click", () => {
    applyAutoMagnification();
    updateModelCheckPanel();
    redraw();
  });
  inpColour.addEventListener("change", () => {
    state.colourQuantity = inpColour.value;
    updateModelCheckPanel();
    updateResultsLegendRange();   // the legend range follows the quantity; it was left stale
    redraw();
  });
  chkReactionArrows.addEventListener("change", () => {
    state.showReactionArrows = !!chkReactionArrows.checked;
    redraw();
  });

  // ---- Editor controls (verbatim from fea.html's inline script) -----
  btnPoly.addEventListener("click", () => {
    state.tool = "polygon";
    btnPoly.setAttribute("aria-pressed", "true");
    btnRect.setAttribute("aria-pressed", "false");
    state.rectDrag = null;
    updateHint();
    redraw();
  });

  btnRect.addEventListener("click", () => {
    state.viewLock = null;
    state.tool = "rectangle";
    btnRect.setAttribute("aria-pressed", "true");
    btnPoly.setAttribute("aria-pressed", "false");
    state.polygon = [];
    state.mesh = null;
    state.facetPolyEdge = new Map();
    state.result = null;
    state.rectDrag = null;
    state.edgeBcs.clear();
    state.selectedEdgeKey = null;
    state.selectedPolyIdx = null;
    palette.hidden = true;
    btnMesh.textContent = "Mesh";
    updateHint();
    updateRefineLabel();
    updateLegend();
    updateSolveButton();
    redraw();
  });

  el("btn-clear").addEventListener("click", () => {
    state.viewLock = null;
    state.vertexDrag = null;
    state.polygon = [];
    state.mesh = null;
    state.facetPolyEdge = new Map();
    state.result = null;
    state.rectDrag = null;
    state.edgeBcs.clear();
    state.selectedEdgeKey = null;
    state.selectedPolyIdx = null;
    state.selectedNode = null;
    state.selectedTri = null;
    palette.hidden = true;
    btnMesh.textContent = "Mesh";
    solveError.hidden = true;
    updateHint();
    updateRefineLabel();
    updateLegend();
    updateSolveButton();
    redraw();
  });

  refineInput.addEventListener("input", () => {
    updateRefineLabel();
    btnMesh.textContent = state.mesh ? "Remesh" : "Mesh";
  });

  btnMesh.addEventListener("click", requestMesh);

  for (const btn of root.querySelectorAll(".mode-btn")) {
    btn.addEventListener("click", () => setMode(btn.dataset.mode));
  }

  const selKind = el("sel-kind");
  if (selKind) selKind.addEventListener("change", () => {
    state.kind = selKind.value;
    state.edgeBcs.clear();
    state.selectedEdgeKey = null;
    state.selectedPolyIdx = null;
    state.selectedNode = null;
    state.selectedTri = null;
    state.result = null;
    palette.hidden = true;
    const me = el("mat-elasticity");
    const mc = el("mat-conduction");
    if (me) me.hidden = state.kind !== "elasticity";
    if (mc) mc.hidden = state.kind !== "conduction";
    solveError.hidden = true;
    updateLegend();
    updateSolveButton();
    updateModelCheckPanel();
    redraw();
  });

  el("btn-close-pal").addEventListener("click", deselectEdge);

  el("btn-clear-bc").addEventListener("click", () => {
    if (!state.selectedEdgeKey) return;
    state.edgeBcs.delete(state.selectedEdgeKey);
    renderPalette();
    redraw();
    updateLegend();
    updateSolveButton();
  });

  btnSolve.addEventListener("click", solve);

  // ---- Downloads ----------------------------------------------------
  function downloadJSON(name, data) {
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = name;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { a.remove(); URL.revokeObjectURL(url); }, 100);
  }
  el("btn-dl-payload").addEventListener("click", () => {
    if (!state.mesh) { showError("Build a mesh first."); return; }
    const p = state.payload || buildPayload();
    downloadJSON("fea-payload.json", p);
  });
  el("btn-dl-result").addEventListener("click", () => {
    if (!state.result) { showError("Solve first."); return; }
    downloadJSON("fea-result.json", state.result);
  });

  // ---- Canvas events ------------------------------------------------
  canvas.addEventListener("mousedown", onCanvasMouseDown);
  canvas.addEventListener("mousemove", onCanvasMouseMove);
  canvas.addEventListener("dblclick", onCanvasDblClick);
  canvas.addEventListener("contextmenu", onCanvasContextMenu);
  canvas.addEventListener("mouseleave", onCanvasLeave);
  canvas.addEventListener("keydown", onCanvasKeyDown);
  document.addEventListener("mouseup", onGlobalMouseUp);
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !palette.hidden) deselectEdge();
  });
  window.addEventListener("resize", () => { redraw(); });

  // ---- Reset, delete-BC, close -------------------------------------
  function resetModel() {
    // Ask before discarding, because the polygon and the BCs are not
    // recoverable after this. The dialog text names both so a stray
    // click on Reset is not "I just lost my mesh" with no way back.
    if (state.mesh || state.polygon.length || state.edgeBcs.size) {
      if (!confirm("Reset the model? The polygon, the mesh, and every boundary condition will be cleared.")) return;
    }
    state.viewLock = null;
    state.vertexDrag = null;
    state.polygon = [];
    state.mesh = null;
    state.facetPolyEdge = new Map();
    state.result = null;
    state.payload = null;
    state.rectDrag = null;
    state.edgeBcs.clear();
    state.selectedEdgeKey = null;
    state.selectedPolyIdx = null;
    state.selectedNode = null;
    state.selectedTri = null;
    state.sketchProblem = null;
    palette.hidden = true;
    btnMesh.textContent = "Mesh";
    solveError.hidden = true;
    setMode("sketch");
    updateHint();
    updateRefineLabel();
    updateLegend();
    updateSolveButton();
    updateModelCheckPanel();
    syncBcEditor();
    redraw();
  }

  function deleteSelectedBc() {
    if (!state.selectedEdgeKey) {
      showError("Select an edge first (click it on the canvas, or pick one from the Legend).");
      return;
    }
    state.edgeBcs.delete(state.selectedEdgeKey);
    renderPalette();
    redraw();
    updateLegend();
    updateSolveButton();
  }

  function closeEditor() {
    // The shell (standalone page or worksheet modal) owns how "close"
    // is interpreted. It listens for `fea:close` on the editor root and
    // decides: hide the modal, or navigate away.
    root.dispatchEvent(new CustomEvent("fea:close", { bubbles: true }));
  }

  if (btnReset)  btnReset.addEventListener("click", resetModel);
  if (btnReset2) btnReset2.addEventListener("click", resetModel);
  if (btnClose)  btnClose.addEventListener("click", closeEditor);
  if (btnClose2) btnClose2.addEventListener("click", closeEditor);
  if (btnDeleteBc) btnDeleteBc.addEventListener("click", deleteSelectedBc);

  // Focus the canvas without scrolling the modal. Without
  // `preventScroll: true`, clicking the canvas focuses it and the browser
  // scrolls the nearest scrollable ancestor (the modal) to reveal the
  // caret, which is the "it scrolled as soon as I clicked" symptom.
  canvas.addEventListener("mousedown", () => {
    canvas.focus({ preventScroll: true });
  }, { passive: true });

  // ---- Boot ---------------------------------------------------------
  updateRefineLabel();
  updateHint();
  updateSolveButton();
  updateModelCheckPanel();
  setMode("sketch");
  requestAnimationFrame(() => redraw());

  // BC editor is the discoverable path; the palette is still there for
  // users who prefer canvas-first. Both write state.edgeBcs.
  const selEdge = el("bc-edge");
  if (selEdge) selEdge.addEventListener("change", () => {
    state.bcEditorEdgeKey = selEdge.value;
    // Sync the canvas selection so the palette and the canvas highlight
    // follow the picker. Do not re-render the picker from here — that
    // would reset focus; just sync the state and redraw.
    const edges = boundaryEdges();
    const info = edges.find(e => e.key === selEdge.value);
    if (info) {
      state.selectedEdgeKey = info.key;
      state.selectedPolyIdx = info.polyIdx;
      const p1 = state.polygon[info.polyIdx];
      const p2 = state.polygon[(info.polyIdx + 1) % state.polygon.length];
      const mid = m2c((p1.x + p2.x) / 2, (p1.y + p2.y) / 2);
      const { nx, ny } = polyEdgeOutwardNormal(state.polygon, info.polyIdx);
      const off = 70;
      state.selectedAnchor = { x: mid.x + nx * off, y: mid.y - ny * off };
    }
    syncBcEditor();
    redraw();
  });
  el("bc-apply") && el("bc-apply").addEventListener("click", onBcApply);
  el("bc-clear") && el("bc-clear").addEventListener("click", onBcClear);

  // Re-sync the BC editor after a mesh and after a reset.
  const _origRequestMesh = requestMesh;
  // (No re-wrapping needed; requestMesh already calls updateLegend and
  // updateModelCheckPanel. Add syncBcEditor to those, below.)

  // After a mesh: refresh the edge list (facet-to-poly-edge map changed).
  if (btnMesh) btnMesh.addEventListener("click", () => {
    // requestMesh is async; sync after it resolves.
    setTimeout(() => syncBcEditor(), 0);
  }, { passive: true });

  // Initial sync so the picker is populated before any click.
  syncBcEditor();

    function setMode(m) {
    if (!m) return;
    state.mode = m;
    if (typeof redraw === "function") redraw();
    if (typeof updateHint === "function") updateHint();
    if (typeof syncBcEditor === "function") syncBcEditor();
    if (typeof updateLegend === "function") updateLegend();
  }
  function setKind(k) {
    if (!k) return;
    state.kind = k;
    if (typeof updateModelCheckPanel === "function") updateModelCheckPanel();
    if (typeof updateSolveButton === "function") updateSolveButton();
    if (typeof redraw === "function") redraw();
  }
  return { loadPayloadIntoEditor, getState, setMode, setKind };
}

// The IIFE's only job is to put `initFeaEditor` on `window`. A parse
// error anywhere above stops this line from running, which is why the
// caller's error message tells the user to look in DevTools; the file
// parses or it does not, and there is no partial-parse recovery.
if (typeof initFeaEditor !== "function") {
  // This can never fire if the file parses; it is a marker so a future
  // edit that accidentally closes the IIFE before the function
  // declaration will fail loudly instead of silently exporting nothing.
  throw new Error("fea-editor.js: initFeaEditor is not a function");
}
global.initFeaEditor = initFeaEditor;
})(typeof window !== "undefined" ? window : globalThis);