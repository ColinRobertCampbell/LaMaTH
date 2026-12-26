# Instruction: Writing LaMaTH Worksheet JSON Files 

Use this instruction whenever you generate a .json worksheet for LaMaTH.
The rules come from the available worksheet/editor source (worksheet.html, parser.py,
evaluator.py, units.py, solvers.py, odes.py, odesolve.py, formulas.py).
Re-check them if those files change. Section 15 (FEA) comes from
fea-core.js, fea-editor.js, fea-modal.html, and fea.html, plus a
stored engine result reproduced by an independent P1 solver.

## 1. File structure

```json
{
  "title": "Beam check",
  "blocks": [
    { "id": "b1", "raw": "# Beam check" },
    { "id": "b2", "raw": "L_b : 2.5 m" },
    { "id": "b3", "raw": "" }
  ]
}
```

- Required top-level fields: `blocks` (array). `title` is optional.
  The current application also reads optional `schemaVersion`, `settings`,
  `symbols`, `scenarios`, and `activeScenario`; preserve these when editing
  an existing worksheet. The loader rejects a file without `blocks`.
- Each block needs only `id` and `raw`. The loader re-parses `raw` and
  sets `editing: false`. Do not write `parsed`, `result`, or `editing`.
- `id`: a unique string per block (`b1`, `b2`, ...). Duplicate ids break
  editing, focus, and reordering.
- `source` (optional): `"scipy"`, `"fluids"`, `"sympy"`, `"coolprop"`, or
  `"worksheet"` shows the library source tag. Set it only on a block whose
  `raw` is a "Line to insert" from the section 11 catalog, unchanged.
  Never set it on your own text.
- One worksheet line = one block. Do not put newlines inside `raw`.
- Use empty blocks (`"raw": ""`) for spacing between headings, notes,
  input groups, solve blocks, results, and checks. Consecutive empty
  blocks are permitted where extra separation helps. Remove accidental
  or excessive blank blocks.
- End with one empty block so the user has a line to type on.
- The paper title block (Calculation, Project, Author, Organisation, Date)
  is not stored in `blocks`. The top-level `title` loads into the toolbar
  document title; `settings.unitProfile` and `settings.pagination` are
  worksheet settings, not line content.

## 2. Line types (first matching rule wins)

| `raw` starts with or matches | Result |
|---|---|
| `#`, `##`, `###` | Heading |
| `'` | Prose |
| `>` | Yellow assumption box |
| `<` | Blue reference box |
| `---` (exactly) | Page break |
| `Given` (alone) | Starts a solve block |
| `plot(...)` or `graph(...)` | Plot |
| `fbd(...)` | Free-body diagram |
| `cfd(...)` or `CFD_n : cfd(...)` | CFD result block (stored snapshot; see 2.5) |
| `fea(...)` or `FEA_n : fea(...)` | FEA result block (stored snapshot; see 15) |
| `f(x, y) : expr` | User function |
| `unit NAME : definition` | Define a custom unit (e.g. `unit kip : 1000 lbf`) |
| `name : expr` or `name := expr` | Definition (no value shown) |
| `name =` | Show the value of name |
| `name = expr` | Define and show in one line |
| Contains `<`, `<=`, `>`, `>=`, `==`, `!=` | PASS/FAIL check (constraint inside a Given block) |
| Anything else | Prose |

Rules that follow from the parser:

- Prose that contains `:` or `=` must start with `'`, or it becomes a
  definition.
- A definition does not display its value. Add a `name =` line for every
  value the reader must see.
- Do not use inline comments. Put notes on a separate `'` line.
- Each name may be defined once per sheet. A duplicate gives an error.
- Write `minerr` for least squares and read its residual from `ERR`.
  The README and Help also list `least_squares` and `<name>_ERR`, but
  these have been observed not to work; do not use them until an
  evaluation confirms them. `minimize` and `maximize` return the
  minimiser, not the minimum.
- Line order does not matter for evaluation, but organise the worksheet
  in engineering reading order: scope and limitations, structural model,
  references, inputs, geometry, calculations, displayed results, checks,
  and closing limitations.

## 3. Names

- Use identifiers only: letters, digits, `_`, not starting with a digit.
  Underscores render as subscripts (`sigma_max`).
- **Use at most one underscore in any name you define.** A second
  underscore renders as a stacked subscript and is hard to read. Write
  `sigma_tm`, not `sigma_toe_mid`; `T_sat1`, not `T_sat_1`. This applies
  to your own names only. Library names in section 11 are fixed; use a
  wrapper (11.2) where they appear in a calculation.
- Greek names render as symbols (`sigma`, `tau`, `theta`, `Delta`).
- Unicode Greek letters in names and expressions (`σ`, `π`, `Δ`) are
  canonicalised to their ASCII names (`sigma`, `pi`, `Delta`) outside
  string literals, so dependencies resolve across both spellings.
  Prefer the ASCII spelling in JSON for portability.
- A leading underscore marks Greek when a name would otherwise collide
  with an English word: `_Phi` → Φ, `_Phi_2` → Φ₂, `_Omega` → Ω.
  Without the underscore the name renders as upright text.
- Do not use Python keywords as names: `lambda`, `in`, `is`, `if`, `or`,
  `and`, `not`, `for`, `def`, `class`, `return`, `None`, `True`, `False`.
  Use `lam` for lambda.
- Avoid names that match units or constants (`m`, `s`, `t`, `g`, `N`,
  `K`, `e`, `pi`). Use `m_1`, `t_w`, `g_acc` instead.
- Do not name a variable `I` and index it. `I[]` and `I[n]` become
  identity matrices.
- Do not define a variable with the same name as an ƒx function you
  insert (for example `I_rect`).

## 4. Numbers and units

- A unit written directly after a number is always a unit: `2 t` = 2
  tonnes. Use `2*t` to multiply by a variable `t`.
- Chain units with `*` and `/` and no spaces or parentheses:

  ```
  9.81 m/s^2
  200 kN*m
  7850 kg/m^3
  45 W/m/K
  ```

  Not `100 m / s`, not `45 W/(m*K)`.
- Single-letter units allowed after a number: `m g s t h N J W K V A L l`.
  Write others in full (`2 farad`).
- Use plain numbers: no thousands separators. `2e-3 MPa` is accepted.
- `%` is the modulo operator, not percent. Write `0.15` or `15 percent`.
- Angles: `sin(30 deg)` or radians.
- Temperatures: `20 degC` is absolute. Add differences with `delta_degC`.
  Absolute temperature and delta temperature share a dimensionality;
  the profile keeps whichever the value arrived as. A delta stays a
  delta (Δ°C / Δ°F); an absolute temperature stays absolute
  (K / degC / degF). Do not expect a delta to be promoted to K.
- Moment (N·m) and energy (J) share a dimensionality. When the profile
  cannot tell them apart from the unit alone, it picks the display unit
  whose converted magnitude is closest to 1 on a log10 scale. Set
  `quantity_role` on a block (or a per-line override) when that guess
  is wrong.
- Custom units: `unit kip : 1000 lbf` registers `kip` for the lifetime
  of the backend process; after registration, `5 kip` parses as a unit
  literal and `P -> kip` is a valid override. Redefining a name with a
  different expression is refused. Restart the server to reset.
- An explicit result unit on a line (`F -> kN`) overrides the active
  display profile. The toolbar's profile selector (engineering-metric,
  si-base, uscs, cgs) changes display only; the stored quantity is
  unaffected.
- `log` is base 10. `ln` is natural log. Use `^` for powers.

## 5. Matrices

```
A : [[1, 2], [3, 4]]
v : [1, 2, 3]
F : A[] * N
```

- `v` is a column vector.
- Entries must be dimensionless. Attach the unit to the whole matrix.
- Indexing is 0-based: `A[0, 1]`.
- Functions: `det inv adj transpose trace rank dot cross norm zeros ones`.
- Unit-tagged matrices (`A[] * N`) stay unit-tagged through `det`, `inv`,
  `transpose`, `trace`, `adj`, `dot`, `cross`, `norm`. Bare SymPy numbers
  leaving matrix-land are wrapped back into Pint quantities.
- Display-only bracket form: `M[2a,support]` on its own line renders as
  one subscript group. `A[0,1]` and `A[i,j]` remain element access; the
  bracket rendering fires only when the whole line matches that shape
  and the bracketed content is not a plain two-token index pair.
- Put a blank block before and after every matrix definition.

## 6. Checks

```
sigma_max <= 165 MPa | criterion: CSA S16 cl. 13.5, assumed
```

- Renders the expression through KaTeX, the evaluated comparison in
  parentheses (e.g. `(25 N ≤ 100 N)`), and a status badge.
- Both sides must have compatible units and be dimensionless after
  cancellation; comparisons between complex values are refused.
- Record the criterion source after the `|` bar. With a criterion:
  `CRITERION MET` / `REVIEW REQUIRED`. Without one:
  `WITHIN TOLERANCE` / `REVIEW REQUIRED`. `CRITERION MET` /
  `REVIEW REQUIRED` is the fallback when the response omits
  `check_status`.
- PASS/CRITERION MET reports only the stated comparison. It is not
  design approval, code compliance, or a safety finding. A criterion
  source does not make the criterion correct, applicable, or
  sufficient.

## 7. Solve blocks

```
x : 1
y : 1
Given
x^2 + y^2 == 4
x - y == 0
sol : find(x, y)
sol =
```

- Define a guess for every unknown before `Given`. The guess unit is the
  answer unit.
- Constraints use `==` (never `=`), `<`, `<=`, `>`, `>=`.
- The solver line (`find`, `minerr`, `minimize`, `maximize`, `odesolve`,
  `stiffsolve`) must follow the constraints. Do not place a definition,
  function, or result line between `Given` and the solver line.
- Several unknowns must share one unit or be dimensionless. Mixed
  units are refused with an explanation.
- `find` accepts a root when every constraint is satisfied to 1e-8
  relative to max(1, |lhs|, |rhs|) in the constraint's own unit;
  otherwise the block reports an error.
- `minerr` never fails because the residual is non-zero. `ERR` holds
  the root-sum-square residual of the last `minerr` block (each
  residual in its own constraint's unit).
- `minimize(f, x, y)` / `maximize(f, x, y)` return the minimiser /
  maximiser. They use SLSQP with ftol=1e-12; expect about six correct
  digits. The unit of the objective is ignored.
- `<` and `<=` are treated alike (closed constraints), as are `>` and
  `>=`. Guesses are ordinary variables; the unit of a guess is the
  unit of its answer.
- Iteration cap: 500 (SLSQP).

## 8. ODEs

```
D(t, y) : [y[1], -4*y[0]]
y0 : [1, 0]
S : rkfixed(y0, 0, 2, 200, D)
```

```
y''(t) + k*y(t) == 0
y(0) == 1
y'(0) == 0
Y : odesolve(t, 2)
```

- State, time, and equation values must be dimensionless in this
  version. Normalise units first.
- `rkfixed`, `rkadapt`, `stiffr` accept t1 < t0 to integrate backwards.
  `rkadapt` and `stiffr` report values at npoints + 1 equally spaced
  times; `rkfixed` takes one fixed step per output row.
- The result matrix has time in column 0 and the states after it, so
  `S[100, 1]` is the first state after 100 steps. Inside `D(t, y)` the
  states are indexed from 0 (`y[0]`, `y[1]`).
- `npoints` is capped at `CALCBOOK_MAX_ODE_POINTS` (default 100000);
  RHS calls at `CALCBOOK_MAX_ODE_CALLS` (default 250000).
- `odesolve` / `stiffsolve`: initial conditions for every
  differentiated unknown, all at the same time; unknowns may only be
  evaluated at the independent variable (no delays); algebraic
  equations must determine their unknowns (index-1 only). An initial
  condition for an algebraic unknown is optional (a starting guess).
  `odesolve` uses RK45, `stiffsolve` uses Radau. Wall-clock cap
  `CALCBOOK_MAX_ODE_SECONDS` (default 30 s).

## 9. Plots

```
plot(x^2, xmin=0, xmax=5, title="Deflection", xlabel="x", ylabel="y")
```

In JSON, escape the inner double quotes:

```json
{ "id": "b40", "raw": "plot(y, title=\"Deflection\")" }
```

- One free variable per curve. Plot a named result with `plot(Y(t))` or
  `plot(S)`.
- Kinds: `xy` (default), `polar`, `contour`, `surface`, `vector`,
  `line3d`, `quiver`, `streamline` (see 2.7 for the last two). A contour
  or surface with more than one expression is refused. Contour/surface
  use `samples=` (16..400, default 120); contour `nlevels` 2..64.
  `line3d` accepts an N×3 matrix (`plot(Helix, kind="line3d")`), a
  3-vector of one free variable
  (`plot([cos(t), sin(t), t], kind="line3d")`), or three scalar
  expressions of one shared variable
  (`plot(cos(t), sin(t), t, kind="line3d")`).
- `fit=` applies to the first expression only and requires a table;
  `linear`, `poly` (with `fitdegree` 1..6), `exp`, `power`, `log`.
  Preconditions are checked per model (`exp` requires all y > 0,
  `power`/`log` require all x > 0).
- Options: `style`, `colors`, `linestyles`, `markers`, `labels`
  (`labels="sin(x)|cos(x)"`), `annotate`, `title`, `xlabel`, `ylabel`,
  `xmin`/`xmax`/`ymin`/`ymax`, `elev`/`azim` (3-D). fn1..fn5, f1..f5,
  expr1..expr5 are aliases for positional expressions; empty ones are
  skipped.
- The `plot()` settings dialog has no live UI preview for styling
  options; type them in the raw line or via JSON import.
- Do not define the plot variable (`x`) anywhere on the sheet.
- Normalise units before plotting:

  ```
  w_n : w_b/(1000 N/m)
  ```

  The form `w_b/(1 kN/m)` is unverified in LaMaTH. Use `1000 N/m` until
  it is tested.
- Put a blank block before and after every plot.
- Include only the plots the reader needs. Every plot is re-requested
  from the server on each commit, so extra plots slow the sheet. Remove
  this rule once plot caching is in place.

## 10. String literals

- Allowed only as the first argument of the CoolProp functions:

  ```
  h_1 : cp_H("Water", 300 K, 101325 Pa)
  ```

  Anywhere else they are a parse error.

## 11. ƒx library formulas (green traceability)

A block shows the green source tag only when its `raw` is the ƒx library
equation text, unchanged, and the block carries the matching `source`.
Use the catalog in 11.3 to write these blocks by name.

### 11.1 How to insert a library formula

1. Pick the item by name from the catalog in 11.3. Confirm it matches the
   design case (support condition, load type, geometry). See 11.2.
2. Write one block with `raw` set to the "Line to insert" exactly, and
   `source` set to the catalog source:

   ```json
   { "id": "b12", "raw": "I_rect(b, h) : b*h^3/12", "source": "sympy" }
   ```

3. Follow it with one `<` reference line:

   ```json
   { "id": "b13", "raw": "< ƒx I_rect (SymPy integrate): rectangle second moment of area about its own centroid" }
   ```

4. Write the calculation as the explicit expression, display it, and
   cross-check it against the function:

   ```
   M_max : w_b*L_b^2/8
   M_max =
   abs(M_max - M_ss(w_b, L_b)) <= 1e-9*M_max | criterion: agrees with ƒx M_ss_w
   ```

5. Put all inserted library lines in one `## ƒx library functions`
   section near the top of the sheet.

### 11.2 Rules

- Never edit an inserted line. Rename at the call site, not in the
  function.
- Argument order is fixed by the library. Use the order in the catalog.
- Use a library formula only within its stated case. `M_ss_w`,
  `defl_ss_w`, `M_ss_P`, and `defl_ss_P` are simply supported only.
  `M_cant_P` and `defl_cant_P` are cantilevers only. Do not use them for
  fixed-end or continuous members.
- The reader must see the formula, not just a function call. Write each
  calculation line as the explicit expression, then prove it against the
  library with a cross-check line:

  ```
  p_b : rho_w*n_g*g_acc*h_w
  p_b =
  abs(p_b - P_h(h_w, rho_w, n_g*g_acc)) <= 1e-9*p_b | criterion: agrees with ƒx P_from_head
  ```

  The tagged library line plus a PASS cross-check gives traceability.
  The explicit line gives readability.
- Library names with more than one underscore (`P_from_head`, `M_ss_w`,
  `defl_ss_w`) render as stacked subscripts. For the cross-check lines,
  add a one-line wrapper with a single-underscore name:

  ```
  P_h(z_h, rho_f, a_g) : P_from_head(z_h, rho_f, a_g)
  ```

- Apply factors in the call, not in the function body:
  `P_h(h_w, rho_w, n_g*g_acc)`.
- Use a relative tolerance in cross-checks, not `==`. Reordered products
  can differ in the last floating-point digit.
- `source` values are `"scipy"`, `"fluids"`, `"sympy"`, `"coolprop"`,
  or `"worksheet"`. `"worksheet"` items are hand-stated in
  formulas.py and checked for parse and dimensions only; verify them
  against a reference before relying on them.
- Every entry is self-checked before it is listed (re-parse to the
  same expression at random points, library match for fluids items,
  dimensional consistency against documented parameter units). Rejected
  items are listed with their reason. Inclusion is not design approval
  or certification.
- References: when a block was inserted from the ƒx library (or is a
  derived SymPy entry), the sheet ends with an APA-7 reference list
  naming the generating library. Curated entries appear as a provenance
  line. The list is recomputed on every evaluation and is not saved.
- The `validated` flag returned by `/api/templates` means only that a
  template passed LaMaTH's own internal checks; it is not independent
  verification of the formula.
- Every inserted library line must be called and cross-checked. Delete
  any tagged line the sheet does not use.
- Do not set `source` on any line that is not in the catalog. Formulas
  not in the library stay hand-written with a `<` reference line.
- `"worksheet"` items are hand-stated in formulas.py and checked for
  parse and dimensions only. Verify them against a reference before
  relying on them.
- A green tag shows where the text came from. It does not show that the
  formula suits the design case.
- If LaMaTH reports the block as edited, or the tag does not appear, the
  installed library printed the text differently. Insert the item from
  the ƒx panel and update this catalog.

### 11.3 Catalog

Copy the "Line to insert" exactly, without the backticks. Text was
generated by running the derivations in formulas.py with SymPy 1.14.0
and fluids 1.3.1.

#### Beams (source "sympy", SymPy Beam solver, linear elastic, small deflection)

| Name | Case | Line to insert |
|---|---|---|
| defl_cant_P | Cantilever, tip load | `defl_cant_P(P, L, E, I_x) : L^3*P/(3*E*I_x)` |
| M_cant_P | Cantilever, tip load | `M_cant_P(P, L) : L*P` |
| defl_ss_P | Simply supported, central load | `defl_ss_P(P, L, E, I_x) : L^3*P/(48*E*I_x)` |
| M_ss_P | Simply supported, central load | `M_ss_P(P, L) : L*P/4` |
| defl_ss_w | Simply supported, uniform load | `defl_ss_w(w, L, E, I_x) : 5*L^4*w/(384*E*I_x)` |
| M_ss_w | Simply supported, uniform load | `M_ss_w(w, L) : L^2*w/8` |

#### Section properties (source "sympy", SymPy integrate)

| Name | Line to insert |
|---|---|
| I_rect | `I_rect(b, h) : b*h^3/12` |
| S_rect | `S_rect(b, h) : b*h^2/6` |
| I_circ | `I_circ(d) : pi*d^4/64` |
| J_solid | `J_solid(d) : pi*d^4/32` |
| J_hollow | `J_hollow(D, d) : pi*(D^4 - d^4)/32` |
| I_rect_base | `I_rect_base(b, h) : b*h^3/3` |
| I_tri | `I_tri(b, h) : b*h^3/36` |
| S_circ | `S_circ(d) : pi*d^3/32` |

#### Vibrations and heat transfer (source "sympy", SymPy dsolve)

| Name | Line to insert |
|---|---|
| omega_spring | `omega_spring(m, k) : sqrt(k)/sqrt(m)` |
| T_rod_steady | `T_rod_steady(x, T_1, T_2, L) : (L*T_1 - x*(T_1 - T_2))/L` |
| q_rod_steady | `q_rod_steady(k, T_1, T_2, L) : k*(T_1 - T_2)/L` |

#### Fluids: dimensionless groups (source "fluids", fluids.core)

| Name | Line to insert |
|---|---|
| Reynolds | `Reynolds(V, D, rho, mu) : D*V*rho/mu` |
| Prandtl | `Prandtl(Cp, k, mu) : Cp*mu/k` |
| Froude | `Froude(V, L, g) : V/(sqrt(L)*sqrt(g))` |
| Mach | `Mach(V, c) : V/c` |
| Euler | `Euler(dP, rho, V) : dP/(V^2*rho)` |
| Weber | `Weber(V, L, rho, sigma) : L*V^2*rho/sigma` |
| Nusselt | `Nusselt(h, L, k) : L*h/k` |
| Biot | `Biot(h, L, k) : L*h/k` |
| Stanton | `Stanton(h, V, rho, Cp) : h/(Cp*V*rho)` |
| Strouhal | `Strouhal(f, L, V) : L*f/V` |
| Cavitation | `Cavitation(P, Psat, rho, V) : 2.0*(P - Psat)/(V^2*rho)` |
| Drag | `Drag(F, A, V, rho) : 2.0*F/(A*V^2*rho)` |
| Archimedes | `Archimedes(L, rhof, rhop, mu, g) : L^3*g*rhof*(-rhof + rhop)/mu^2` |
| Bond | `Bond(rhol, rhog, sigma, L) : L^2*(-9.80665*rhog + 9.80665*rhol)/sigma` |
| Capillary | `Capillary(V, mu, sigma) : V*mu/sigma` |
| Eckert | `Eckert(V, Cp, dT) : V^2/(Cp*dT)` |
| Rayleigh | `Rayleigh(Pr, Gr) : Gr*Pr` |
| Power_number | `Power_number(P, L, N, rho) : P/(L^5*N^3*rho)` |

Bond has g fixed at 9.80665 m/s^2 inside the function.

#### Fluids: pipe flow (source "fluids", fluids.core)

| Name | Line to insert |
|---|---|
| K_from_f | `K_from_f(fd, L, D) : L*fd/D` |
| dP_from_K | `dP_from_K(K, rho, V) : 0.5*K*V^2*rho` |
| head_from_K | `head_from_K(K, V, g) : 0.5*K*V^2/g` |
| head_from_P | `head_from_P(P, rho, g) : P/(g*rho)` |
| P_from_head | `P_from_head(head, rho, g) : g*head*rho` |

#### Fluids: friction factor (source "fluids", fluids.friction)

| Name | Line to insert |
|---|---|
| friction_laminar | `friction_laminar(Re) : 64.0/Re` |
| Blasius | `Blasius(Re) : 0.3164/Re^(1/4)` |
| Haaland | `Haaland(Re, eD) : 0.308641975308642*ln(10)^2/ln(0.234043231705236*eD^1.11 + 6.9/Re)^2` |
| Swamee_Jain_1976 | `Swamee_Jain_1976(Re, eD) : 0.25*ln(10)^2/ln(5.73996838395879/Re^0.9 + 0.27027027027027*eD)^2` |
| Churchill_1977 | `Churchill_1977(Re, eD) : 8.0*(1.0/(1763934.69982639*ln(5.76219877795131/Re^0.9 + 0.27*eD)^16 + 15490200195060479098732599811767131400414561946992899667210000000000000000/Re^16)^1.5 + 68719476736.0/Re^12)^0.0833333333333333` |

Haaland, Swamee_Jain_1976, and Churchill_1977 carry long numeric
constants. If LaMaTH does not tag them, insert them from the ƒx panel.
Not in the library (rejected): Colebrook (implicit; use a Given/find
block), friction_factor (regime switch), Colebrook_3,
K_contraction_sudden, and K_expansion_sudden (not in fluids 1.3.1).

#### Curated (source "worksheet", hand-stated in formulas.py)

Checked for reparse and dimensions only. Verify against a reference
before relying on them.

| Name | Group | Line to insert |
|---|---|---|
| P_ideal | Thermodynamics | `P_ideal(n, T, V, R_gas) : R_gas*T*n/V` |
| T_ideal | Thermodynamics | `T_ideal(P, V, n, R_gas) : P*V/(R_gas*n)` |
| V_ideal | Thermodynamics | `V_ideal(n, R_gas, T, P) : R_gas*T*n/P` |
| eta_Carnot | Thermodynamics | `eta_Carnot(T_h, T_c) : -T_c/T_h + 1` |
| T2_isentropic | Thermodynamics | `T2_isentropic(T_1, P_1, P_2, k) : T_1*(P_2/P_1)^((k - 1)/k)` |
| W_comp_isentropic | Thermodynamics | `W_comp_isentropic(Cp, T_1, P_1, P_2, k) : Cp*T_1*((P_2/P_1)^((k - 1)/k) - 1)` |
| c_wave | Waves | `c_wave(f, wavelength) : f*wavelength` |
| f_doppler_observer | Waves | `f_doppler_observer(f_src, v_obs, c_sound) : f_src*(1 + v_obs/c_sound)` |
| f_doppler_source | Waves | `f_doppler_source(f_src, v_src, c_sound) : c_sound*f_src/(c_sound - v_src)` |
| n2_snell | Light | `n2_snell(n_1, theta_1, theta_2) : n_1*sin(theta_1)/sin(theta_2)` |
| R_fresnel_normal | Light | `R_fresnel_normal(n_1, n_2) : (n_1 - n_2)^2/(n_1 + n_2)^2` |
| f_thin_lens | Light | `f_thin_lens(d_o, d_i) : 1/(1/d_o + 1/d_i)` |
| q_conv | Heat transfer | `q_conv(h, A, dT) : A*dT*h` |
| q_rad | Heat transfer | `q_rad(epsilon, sigma_SB, A, T_1, T_2) : A*epsilon*sigma_SB*(T_1^4 - T_2^4)` |
| R_cond_slab | Heat transfer | `R_cond_slab(L, k, A) : L/(A*k)` |
| f_spring_mass | Vibrations | `f_spring_mass(m, k) : sqrt(k)/(2*pi*sqrt(m))` |
| f_pendulum | Vibrations | `f_pendulum(L, g) : sqrt(g)/(2*pi*sqrt(L))` |

#### CoolProp (source "coolprop")

Edit only the numeric arguments after inserting. FLUID is one of Water,
R134a, R410A, R32, R22, R404A, R507A, Ammonia, CO2, Propane, Isobutane.

| Name | Line to insert |
|---|---|
| cp_H_FLUID_tp | `h_1 : cp_H("FLUID", 300 K, 101325 Pa)` |
| cp_S_FLUID_tp | `s_1 : cp_S("FLUID", 300 K, 101325 Pa)` |
| cp_D_FLUID_tp | `rho_1 : cp_D("FLUID", 300 K, 101325 Pa)` |
| T_sat_FLUID | `T_sat_1 : cp_T_sat("FLUID", 101325 Pa)` |
| P_sat_FLUID | `P_sat_1 : cp_P_sat("FLUID", 300 K)` |
| eta_rankine_Water | `eta_th : cp_eta_rankine("Water", 10 MPa, 10 kPa, 500 degC, 0.9, 0.9)` |
| eta_rankine_R134a | `eta_th : cp_eta_rankine("R134a", 3 MPa, 0.4 MPa, 80 degC, 0.85, 0.85)` |
| eta_brayton | `eta_th : eta_brayton(12, 1500 K, 300 K, 0.85, 0.9)` |
| COP_vcr_R134a | `COP : cp_COP_vcr("R134a", 5 degC, 40 degC, 0.7)` |
| COP_vcr_R410A | `COP : cp_COP_vcr("R410A", 5 degC, 40 degC, 0.7)` |

Each inserted CoolProp line defines `h_1`, `s_1`, `rho_1`, `T_sat_1`,
`P_sat_1`, `eta_th`, or `COP`. Use each only once per sheet. For a second
state, call the function directly on your own line (no tag) and follow
the one-underscore rule (`h_2`, `T_sat2`).

#### Constants (source "scipy", CODATA via scipy.constants)

Insert constants from the ƒx panel. The value text is SciPy's float repr
and must match exactly. Common names: `g_n`, `R_gas`, `sigma_SB`, `k_B`,
`N_A`, `p_atm`, `c_0`, `h_P`. Do not redefine them.

#### Analysis helpers (no insert needed)

`mean median stdev histogram slope intercept regress polyfit fit fit_exp
fit_power fit_log interp spline pchip smooth fft ifft fftfreq convolve
filter lowpass highpass bandpass jv yv iv kv norm_pdf norm_cdf norm_inv
binom_pmf binom_cdf poisson_pmf poisson_cdf gcd lcm primes isprime fv pv
npv irr`

Call them directly with dimensionless arguments. Their ƒx entries are
display text only, so do not insert them as lines.

### 11.4 Not in the library

Write these by hand with a `<` reference line. Do not set `source`.

- Shear `V = w*L/2`, reactions, and `V(x)`, `M(x)` plot expressions.
- Fixed-fixed beams (`M_end = w*L^2/12`, `M_mid = w*L^2/24`,
  `delta = w*L^4/(384*E*I)` for uniform load) and continuous beams.
- Parallel axis transfer terms `A*d^2`.
- Self-weight per metre (`rho_st*n_g*g_acc*A_tot`).
- Plate stress (Roark), weld, bolt, and buckling formulas.
- Rule and standard formulas (class, Transport Canada, CSA, ISO).

## 12. Worksheet organisation and presentation

- Begin with a descriptive `#` heading.
- State the purpose, screening status, method, and principal limitations
  before the inputs.
- **State the structural model before any calculation**, in `>` lines:
  - support condition at each end (pinned, roller, fixed, continuous,
    free), and what end connection makes that condition valid;
  - the full load set (water head, self-weight, equipment, vent head)
    and the factor applied to each;
  - how the load is applied (uniform, point, varying).
  The formulas, the FBD, and the plots must all follow this model.
- Use `##` headings for major stages and `###` for sub-stages.
- Place blank blocks around headings, between groups, and before and
  after plots, `fbd()` blocks, matrices, and any line longer than one
  page width.
- Keep related definitions together.
- Display intermediate results only when they help the reader verify
  the calculation. Always display the controlling results and
  utilisation.
- Place PASS/FAIL checks together near the end.
- End with a prose line listing exclusions and work not checked.
- Verification and audit features organise what you entered; they do
  not verify it (see 12a).
- Uncertainty and tolerance propagation are not implemented.

## 12a. Verification, audit, and provenance

These features are organisational aids. A `CRITERION MET` label reports
only that your recorded comparison evaluated to true against the
criterion source you supplied.

- **Quality gate** (pre-export): lists evaluation errors, failed checks,
  duplicate keys, edited library blocks, FBD equilibrium and unbound
  reactions, and display-unit overrides naming an unknown unit. It does
  not check overlapping or clipped blocks, footer incursions, orphan
  headings, split matrices or plots, or missing source metadata. It is a
  report, not a block: Export anyway still prints.
- **Dependency graph**: a named variable's ancestry and downstream
  dependents from the last evaluation.
- **Provenance**: every ƒx library block, with formula ID, source, and
  whether its text has been edited since.
- **Compare with JSON…**: block-level differences by id against a second
  worksheet, separating calculation changes from layout-only changes.
- **Named scenarios**: blocks with a `scenario` field evaluate only
  while that scenario is active; untagged blocks always run.
- **Audit package**: plain-text bundle with every raw line, provenance,
  dependency trace, and the verbatim v2 JSON (including each check's
  recorded `criterion`). It does not embed quality-gate results and is
  not an audit opinion.
- **Audit log** (`auditchain`): every evaluate/save/export appends a
  record to a SHA-256 hash chain in `audit.sqlite`
  (`CALCBOOK_AUDIT_PATH`). With `CALCBOOK_AUDIT_SEAL_KEY` (32 bytes, hex
  or file path), records are also HMAC-SHA256 signed. The chain detects
  modification, insertion, reordering, removal of middle records, and
  sequence gaps; it does not by itself detect tail truncation. Use
  signed checkpoints (`auditchain checkpoint`) stored outside the log, or
  `python -m auditchain verify audit.sqlite --expected-count N`. It is
  not encrypted.
- **Auto-backup**: every 60 seconds (`CALCBOOK_BACKUP_INTERVAL`) a plain
  `.tar.gz` of the audit log and `CALCBOOK_BACKUP_SOURCES` is written to
  `CALCBOOK_BACKUP_DIR` (default `./backups`), pruned to the newest
  `CALCBOOK_BACKUP_RETAIN` (default 1440). Not signed, not encrypted.
- **JSON schema**: saved JSON has no `parsed`, `result`, `editing`, or
  `dirty` fields. Version 1 files (bare `{ title, blocks }`) still load
  and are promoted to version 2 on the next save. Unknown fields written
  by a newer LaMaTH are preserved. There is no published JSON Schema
  file.
- **Fields present but not populated**: `symbol.latex` (accepted on
  load; no editor entry point), `tolerance` (accepted on load; no
  evaluator reads it), `settings.pagination` (written but not
  user-selectable).

## 13. Free-body diagrams

Source: worksheet.html (parseRaw fbd branch, _fbdParseSpec,
_fbdRenderSvg, _fbdSerialise, _collectQualityIssues). Re-check if those
change.

### 13.1 Define the bound values first

Arrows bind by name to worksheet values. Define each reaction, resultant,
and end moment on its own definition line plus a display line:

```
R_A : w_tot*L_b/2
R_A =
M_end : w_tot*L_b^2/12
M_end =
```

A combined line such as `R_A = w_tot*L_b/2` parses as two parts and does
not bind.

### 13.2 Insert in the editor

1. Type `fbd()` on an empty line and press Esc. An empty grid appears.
2. Click the grid. The editor opens. The ✎ button in the hover strip
   appears only after the line is a diagram, so it cannot start one.
3. Choose a tool (Rectangle, Circle, Polygon, Force, Moment, Pin, Roller,
   Fixed, Dimension), then click the canvas to place it.
4. Choose Select, then click an element to edit it in the right panel,
   or drag it. Snap to the 24 px grid is on by default.
5. For a force or moment, type the worksheet name (for example `R_A`) in
   Variable. Leave Label blank to show `R_A = value`, or type a label.
6. Fill Title and Caption at the top of the right panel.
7. Click Save. Closing with × discards the edits.

### 13.3 Write it directly in JSON

`raw` is `fbd(` + compact JSON + `)` on one line. Shown wrapped here:

```
fbd({"v":1,"title":"...","caption":"...",
 "bodies":[{"id":"beam","kind":"rect","x":144,"y":216,"w":432,"h":48,"label":"..."}],
 "forces":[{"id":"RA","x":180,"y":100,"angle":90,"mag":5.35,"var":"R_A","label":""}],
 "moments":[{"id":"MA","x":144,"y":264,"angle":-80,"size":40,"mag":0.89,"var":"M_end","label":"M_A = M_end","cw":false}],
 "supports":[{"id":"supA","kind":"pin","x":120,"y":194,"label":""}],
 "dims":[{"id":"span","x1":144,"y1":72,"x2":576,"y2":72,"label":"L_b = 1000 mm"}]})
```

- Canvas is 720 x 480. Origin is bottom left. y increases upward.
- `rect`: (x, y) is the bottom-left corner. `circle`: (x, y) is the
  centre, `r` is the radius. `poly`: `points` list of `{x, y}`.
- Force: the arrow tail is at (x, y). `angle` is degrees
  counter-clockwise from +x: 270 points down, 90 points up. Length scales
  so the largest magnitude on the diagram draws at 90 px (minimum 14 px).
  For a load that lands on a surface, put the tail one arrow length
  above it.
- Distributed load: a row of equal down arrows along the span, no
  variable bound, `label` `" "` on all but one, which carries the load
  name (for example `w_tot`). Do not add a resultant arrow when the load
  is distributed.
- Moment: arc centred at (x, y), radius `size`, `cw` true for clockwise.
- Supports: `pin`, `roller`, or `fixed`. The symbol apex is 22 px above
  y, so set y 22 px below the body underside.
- Fixed end into a bulkhead: draw the bulkhead as a narrow `rect` body
  (for example 24 x 192) at the beam end, and add the end moment as a
  `moments` entry bound to the end moment variable.
- `label`: an empty string shows `var = value`. Use a single space `" "`
  for no label. An empty label on an unbound arrow shows `F = mag`.
- Unbound names fall back to `mag` and are reported by the quality gate
  as an informational item (`fbd-unbound` is a warning, not an error).
- A support may carry a `vars` map naming the worksheet symbol for each
  reaction component it provides (`Rx`, `Ry`, `M`). A bound reaction
  slot draws a solid arrow with the numeric value; an unbound slot draws
  a dashed ghost arrow labelled `symbol = ?`. A support without a `vars`
  map reports "not enough information".
- `fbd-no-closure` is a separate warning: the symbols are bound but the
  reaction arrows and equilibrium residual do not close (usually because
  a force was edited after solving). Neither warning establishes that
  the drawn loads are the applied loads, or that reactions are correct.
- `check_fbd(name)` is a separate, weaker builtin: it reads stored `mag`
  only (never `var`) and sums moments about the body centroid, not the
  origin. Its result can disagree with the badge on the drawing.
- The balance panel and `engine/fbd_equilibrium.py` solve 3-unknown
  planar statics. **Insert solve block** calls `/api/fbd/equilibrium`,
  emits `ΣFx=0`, `ΣFy=0`, `ΣM=0` in the named reaction symbols, and
  inserts a Given block below the diagram. Only planar, single rigid
  body, statically determinate, exactly three reaction components.
- SVG export is the drawing only and does not embed bound values.
- Support definitions come from `SUPPORT_SPECS` via `/api/fbd/supports`.
- Save in the editor rewrites the whole payload.

### 13.4 Limits

An FBD is a drawing. It does not check equilibrium or resolve reactions.
The definition and display lines (13.1) are the calculation record. The
supports and loads drawn must match the `>` structural model (12).

## 14. Before delivering a file

- Parse the JSON (`python -m json.tool file.json`).
- Confirm every id is unique and every block has `raw`.
- Confirm no `raw` contains a newline.
- Confirm every block with `source` matches a section 11 catalog line
  character for character, with the catalog source.
- Confirm every tagged library line is called and cross-checked, and
  each library formula is used only within its stated case.
- Confirm no name you defined has more than one underscore.
- Scan for keyword names, unit-name collisions, spaced unit chains, `%`,
  and `=` inside a Given block.
- Confirm the `>` structural model lines exist, and that the formulas,
  FBD supports and loads, and plots all match them.
- Confirm blank blocks surround plots, `fbd()` blocks, matrices, and long
  lines.
- Confirm every key result has a `name =` display line.
- Confirm externally sourced equations, allowable values, and criteria
  have a `<` reference line. One reference line may cover a clearly
  identified group of related equations.
- Confirm material assumptions and limitations have nearby `>` lines.
- State that the file has not been evaluated in LaMaTH unless it was.
  Load it and check for red error lines before relying on it.
- Respect the hard caps: 20,000 characters per line; 2,000 AST nodes
  per expression; 999 iterations per `for`/`while`; `polyfit` degree
  1..10 and ≤ (points − 1); `fit` poly degree 1..10, plot `fit=`
  overlay 1..6; `smooth` window 1..len(v) (Savitzky-Golay odd window >
  order, order ≤ 10); `fft`/`ifft` length 1..4,194,304; `primes`
  0..10,000,000; `norm_inv` 0 < p < 1; filter order 1..12; plot samples
  16..400; contour nlevels 2..64; annotations per chart 50, text 80
  chars; per-series style entries 40; crossing markers 20 per series;
  figure size 1..20 in; linewidth (0, 10]. A value beyond a cap raises
  an `EvaluationError` naming the limit; it is not clipped.
- There is no fixed cap on matrix dimension, worksheet lines, blocks, or
  plot series beyond the 40-entry per-series style cap.
- Do not define a variable with the same name as an ƒx function you
  insert, and do not index a variable named `I`.
- Confirm no local file path or user name is stored in a block (a 3-D
  CFD bundle records its mesh path) before sharing the file.
- Confirm every name used in a formula is defined somewhere on the sheet.
- Confirm the `>` notes match the values stored in each FEA/CFD bundle
  (dimensions, loads, facet ids).
- Use only function names confirmed by evaluation. Help text is not
  proof: use `minerr` and `ERR`, not `least_squares` or `name_ERR`.
- For every fea() block: boundary_facets present with node pairs;
facet ids for each edge stated in a > line; units set stated;
thickness basis stated; result produced by the engine or by a solver
verified against an engine result, and disclosed.
- For every FEA comparison: FEA values typed with their source node,
element, or facet; tolerance justified by what P1 can represent; a
line stating what the agreement does and does not verify.
- For every 3-D compressible CFD result: say whether the target machine
has MPI, whether the mesh is CGNS (needs CGNS + METIS DLLs) or Gmsh
(single-core only), and state that the solver ran as a separate
process. A 3-D result is a snapshot; it does not re-solve on
re-evaluation.
- For every 2-D cfd() block: state the scope limits (2-D planar,
  incompressible, Newtonian, laminar; no turbulence, compressible flow,
  or free surface), the Reynolds number and warn/refuse caps, the solver
  kind, and that the result is a stored snapshot.
- Say "2-D cfd(...)" or "3-D cfd(...)"; both use the `cfd(` line form.
- Confirm the sheet ends with one empty block.

## 15. FEA blocks

Source: fea-editor.js (`buildPayload`, `loadPayloadIntoEditor`, Insert
button), fea-core.js (`feaEquilibrium`, `feaVerification`,
`feaCaptionData`). The engine itself (fea.py) was not available when
this section was written. The result schema in 15.3 was confirmed by
reproducing a stored engine result with an independent P1 solver to
better than 1e-11 relative.

The FEA engine (`engine/fea.py`, `engine/fea_mesh.py`) and routes
(`/api/fea/mesh`, `/api/fea/run`, `/api/fea/adaptive`,
`/api/fea/convergence`) are part of the source tree. The FEA path is
experimental and is not covered by the existing test suite. Re-check this
section whenever those files or the route registration change.

### 15.1 What a fea() block is

```
fea({"payload":{...},"result":{...}})
FEA_1 : fea({"payload":{...},"result":{...}})
```

- One line. `raw` is `fea(` + compact JSON + `)`, or the named form.
  In the worksheet JSON every inner `"` is escaped as `\"`.
- A solved block stores `{ "engine":"fea", "payload":{...}, "result":{...},
  "ui":{...} }`. The parser also accepts an editable starter containing
  `payload` and `payload.mesh` but no `result`. A starter displays a
  placeholder; clicking it opens the editor with the stored model.
- Preferred route: build or open the model in the FEA editor, Solve, then
  Insert result. Inserting from an existing block replaces that block;
  opening the toolbar editor with no selected block appends a new block.
  The worksheet renders stored results and does not re-solve during
  evaluation.
- Minimal starter form (the ellipses below are explanatory placeholders,
  not literal JSON):

```text
FEA_1 : fea({"engine":"fea","payload":{...},"ui":{"polygon":[[0,1],[0,0],[4,0],[4,1]]}})
```
  The payload must include `mesh.nodes`, `mesh.elements`, and
  `mesh.boundary_facets` with `id`, `nodes`, and `edge`. Prefer `ui.polygon`;
  older bundles can be reconstructed only when the boundary-facet edge
  tags form a complete ordered perimeter.
- The editor stores the original sketch polygon (`ui.polygon`) so
  reopening a result preserves the facet-to-edge mapping.
- The renderer reads the solver result directly: elasticity needs a
  nodal `displacement` array and conduction a nodal `temperature` array.
  Unlike CFD, the FEA result does not need `status: "ok"`.
- Polygon meshing (with holes) uses PythonCDT (MPL-2.0; bundled
  predicates.h is BSD-3-Clause, portable_nth_element.hpp is Apache-2.0
  WITH LLVM-exception). Without it (the `fea` extra) the rectangle path
  (scikit-fem, BSD-3-Clause) remains; the polygon path raises an
  install hint.
- The optional name (for example `FEA_1`) is preserved when the editor
  replaces a named starter. Values inside a fea() block cannot be referenced
  by worksheet lines. Any FEA number used in a calculation or check is typed
  on its own line and labelled with the node, element, or facet it came from.

### 15.2 Payload schema

```
{"kind": "elasticity",
 "mesh": {"nodes": [[x, y], ...],
          "elements": [[i, j, k], ...],
          "boundary_facets": [{"id": 0, "midpoint": [x, y],
                               "nodes": [a, b], "edge": null}, ...]},
 "material": {"E": 200000, "nu": 0.3, "plane": "plane_stress"},
 "dirichlet": {"20": [0, null], "0": [null, 0]},
 "neumann":   {"8": [100, 0]}}
```

- `kind`: `"elasticity"` or `"conduction"`.
- `elements`: 0-based node indices, P1 (3-node) triangles.
- `boundary_facets`: every boundary edge, with `nodes` [a, b]. Without
  them the block cannot be re-opened for editing. Facet ids are per
  mesh, not a convention. State which ids form each edge in a `>` line.
- `material`: elasticity `{E, nu, plane}` with plane `"plane_stress"`
  or `"plane_strain"`; conduction `{k}`.
- `dirichlet`: elasticity `{facet: [ux, uy]}`, `null` = free in that
  direction; conduction `{facet: T}`.
- `neumann`: elasticity `{facet: [tx, ty]}`, traction applied to the
  body; conduction `{facet: q}`.
- `pressure` (elasticity, optional): `{facet: p}`. Positive p pushes
  into the surface; traction = -p n, with n the outward normal. A
  negative p pulls. Confirmed against fea-core.js `feaEquilibrium` on
  the plane-strain plate in the syntax tour (17.6). The automatic
  closed-form check does not run when pressure is present.
- `robin` (conduction, optional): `{facet: [h, T_inf]}`.
- `body_force` (elasticity, optional): `[fx, fy]` per unit area.
  fea-core.js reads it; confirm the engine applies it before relying
  on it.
- Restrain rigid-body motion. Solve stays disabled until one
  displacement or temperature is fixed.
- `robin` (conduction, optional): `{facet: [h, T_inf]}`.
- `body_force` (elasticity, optional): `[fx, fy]` per unit area.
  fea-core.js reads it; confirm the engine applies it before relying
  on it.
- Restrain rigid-body motion: enough directions fixed to stop
  translation and rotation. Solve stays disabled until one displacement
  or temperature is fixed.

### 15.3 Result schema (elasticity)

```
{"status": "ok", "kind": "elasticity", "nodes": [...], "elements": [...],
 "displacement": [[ux, uy], ...],
 "stress_elemental": [[sxx, syy, txy], ...],
 "estimator": {"method": "ZZ", "recovery": "area-weighted nodal averaging",
               "element_error_sq": [...], "element_area": [...],
               "error_norm": ..., "stress_norm_sq": ..., "relative": ...},
 "reactions": {"by_facet": {"20": {"fx": ..., "fy": ...}},
               "sum": {"fx": ..., "fy": ..., "mz": ...}},
 "energy": ...,
 "convergence": {"residual": ..., "rhs_norm": ..., "iterations": 1}}
```

Definitions confirmed against a stored engine result:

- `energy` = 1/2 f.u (per unit thickness).
- `reactions.by_facet`: each restrained node's reaction split equally
  between the restrained facets that share it. `sum.mz` is about the
  origin.
- `stress_norm_sq` = sum over elements of A*sigma.D^-1.sigma.
- `relative` = error_norm / sqrt(stress_norm_sq + error_norm^2).
- `rhs_norm` = norm of the assembled load vector.
- `study` and `adaptive` are added by the editor's Mesh study and
  Adaptive buttons. Do not write them by hand.

Never write a result that was not produced by the engine, or by an
independent solver that has first reproduced a stored engine result.
Disclose which was used.

### 15.4 Units

- The FEA is dimensionless; no unit conversion is applied. Choose one
  consistent set and state it in a `>` line. Recommended structural
  set: mm, N, MPa (displacement mm, energy N*mm).
- The solver is per unit thickness (plane stress) or per unit depth
  (plane strain). There is no thickness input. Reactions and energy
  are per unit thickness; multiply by the thickness on a worksheet line.
- Do not attach units inside the payload.

### 15.5 Closed-form comparison pattern

After the `>` structural model lines:

1. `<` reference line for the closed form.
2. Inputs with units.
3. Analytical results, each with a `name =` display line.
4. Blank, the fea() block, blank.
5. FEA values typed from the stored result, with their source named.
6. Relative differences (`err_dx : abs(dx_fe - dx_an)/abs(dx_an)`).
7. Checks with the criterion after the `|` bar.
8. Interpretation: what the agreement verifies, what it does not, and
   any support-model sensitivity.

Rules:

- Compare like with like: same node, thickness basis, and sign
  convention. Reactions oppose the load.
- Choose the tolerance from what the element can represent. P1
  triangles represent any field u = a + b*x + c*y exactly (patch test),
  so a uniform-stress case agrees to rounding (use 1e-6). For a stress
  gradient, bending, a hole, or a notch the FEA is approximate: show the
  difference, run the mesh study, and state the observed convergence.
- Exact agreement on a linear-field case verifies set-up (facets,
  loads, supports, material matrix, reactions), not mesh adequacy for
  any other case. Say so on the sheet.
- The support condition must match the closed form. A fully fixed edge
  restrains Poisson contraction and invalidates the uniaxial closed
  form near that edge.

### 15.6 Editor automatic checks

- Global equilibrium: applied loads plus reactions, forces and moment
  about the origin, at 1e-6 relative.
- Solve residual: green below 1e-8 x rhs_norm. Not a mesh-convergence
  measure.
- Closed-form check (`feaVerification`) runs only when all hold:
  elasticity; full rectangle; every boundary facet on a bounding-box
  side; left facets `[0, null]`; bottom facets `[null, 0]`; right
  facets one uniform `[tx, 0]` with tx not zero; top free; no pressure;
  no body force. Otherwise it shows "No closed-form reference" and the
  worksheet comparison (15.5) is the verification.
- ZZ error estimate: an estimate, not a bound. Zero to rounding when
  the stress is exactly constant.

### 15.7 Presentation

- Blank blocks before and after every fea() block.
- Keep the `>` model lines, the fea() block, and the comparison in one
  ### sub-section.
- P1 suits plane stress and plane strain membranes, not bending. State
  this where bending is present.



2. CFD engine
2.1 Scope and limits (must be stated in the UI and in the caption)
2-D planar, incompressible, Newtonian, laminar flow only. No turbulence model, no compressible flow, no free surface. Steady results are refused if the solver does not converge or if Re exceeds the hard cap.

3-D compressible flow is a separate engine: the bundled pyBARAM solver
(BSD-3-Clause, Inha University) is driven from the 3-D CFD editor
(toolbar button **3D CFD**) and runs as a separate child process (see
the README section "3-D compressible CFD"). Its stored result is still a `cfd({...})` line, with
`"engine": "cfd"`, `payload.dimension: "3d"`, and `result.three_d: true`;
the worksheet shows one slice plane. `payload.mesh` is a mesh file path,
not inline nodes, so the path is machine-specific and may contain a user
name. Say "2-D cfd(...)" or "3-D cfd(...)" when you mean one of them.

MPI is required on the target machine even for a one-core solve: install
MS-MPI on Windows (or use a bundled impi-rt), and add the CGNS and METIS
DLLs with --lib for CGNS meshes or multi-core runs. Treat the 3-D path as unverified until
tests/test_cfd_3d.py passes against your solver build; the Linux build was
tested end-to-end and matched the unfrozen run. A 3-D result is a snapshot; it does not
re-solve on re-evaluation. Say on the sheet whether the target machine
has MPI, whether the mesh is CGNS or Gmsh, and that the solver ran as a
separate process.

Reynolds-number gating is fetched from /api/cfd/limits and exposes:

scope — array of scope strings (rendered into the UI notice).

re_warn_default — Re above which a warning is shown (default 100).

re_max_default — Re above which a steady solve is refused (default 1000).

re_max_ceiling — the absolute cap (5000); re_max may never exceed it.

The UI text is verbatim: "warn above re_warn_default, refuse above re_max_default (options re_warn / re_max, never above re_max_ceiling)."

Re = rho U L / mu with U the largest inlet or moving-wall speed and L the
stated reynolds_length (if omitted it defaults to the longest inlet
extent and a warning says so). Real flows above roughly Re = 40–50 past
bluff bodies shed vortices and are not steady. The same limits are shown
on the /cfd page and returned by GET /api/cfd/limits. A steady result
that has not converged, or whose Reynolds number is above the hard cap,
is refused, not reported.

2.2 Solver kinds (kind)
| kind | Meaning |
|---|---|
| `potential` | Laplace equation for the velocity potential (P2); u = grad(phi); pressure from Bernoulli. Inviscid: walls are slip walls. Velocity is singular at re-entrant corners. |
| `stokes` | Creeping flow, Taylor-Hood P2/P1. |
| `navier_stokes` | Steady, Taylor-Hood. Picard; `options.method = "newton"` runs Picard until the residual is below `newton_switch` (default 1e-2, or `picard_warmup` passes) then Newton with step halving. Raises (HTTP 422, with history) if `tolerance` (default 1e-8) is not met within `max_iterations` (default 100). |
| `transient` | Linearised implicit Euler or BDF2 (`options.scheme`). Capped by `max_steps` (default 2000, ceiling 100000) and `max_seconds` (default 120, ceiling 900). A capped run returns `status: "incomplete"` and is never given to a worksheet. |

A passive scalar block (temperature or concentration) is available on any
viscous kind, steady or transient, P1 with SUPG. Optional boussinesq
{beta, reference, gravity} couples buoyancy back into the momentum
equation (navier_stokes, transient).

The caption label map (KIND_LABEL) must be used consistently in the editor and the worksheet.

2.3 Payload shape (payload)
Built by buildPayload() in cfd.html; this is what the worksheet must accept and re-render.

jsonc
{
  "kind": "navier_stokes",                 // one of the four kinds above
  "mesh": {
    "nodes": [[x, y], ...],                // model units, see length_unit
    "elements": [[i, j, k], ...]           // linear triangles (P1) used for drawing
  },
  "length_unit": "m",                      // "m" | "mm" | ... ; mesh length unit
  "fluid": {
    "density":    "1000 kg/m^3",           // free-text with unit, parsed by engine
    "viscosity":  "1 Pa*s"
  },
  "reynolds_length": "1 m",                // optional; characteristic length for Re
  "depth": 1.0,                            // optional; per unit depth, default 1 m
  "flow_direction": [1, 0],                // optional; drag direction, default +x
  "bc": {
    "inlet":    [{ "facets": [id, ...], "velocity": "0.01 m/s", "profile": "parabolic" }, ...],
    "outlet":   [{ "facets": [id, ...], "pressure": "0 Pa" }, ...],
    "wall":     [{ "facets": [id, ...], "velocity": [1, 0] }, ...],   // velocity optional; [] = no-slip
    "slip":     [id, ...],                 // facet-id lists
    "symmetry": [id, ...]
  },
  "integrals": {
    "flow_edge<k>":        { "type": "flow_rate",     "facets": [...] },
    "force_x_edge<k>":     { "type": "force", "facets": [...], "component": "x" },  // walls only
    "force_y_edge<k>":     { "type": "force", "facets": [...], "component": "y" },  // walls only
    "pressure_drop":       { "type": "pressure_drop", "from": [...], "to": [...] }  // if both an inlet and outlet exist
  },
  "options": { },                          // free JSON; e.g. {"method":"newton"} or {"dt":"0.01 s","t_end":"2 s"}
  "scalar": {                              // optional passive scalar block
    "diffusivity": "1e-5 m^2/s",
    "bc": { "dirichlet": {facet: value}, "robin": {facet: [h, T_inf]} },
    "boussinesq": { "beta": 1e-3, "reference": "300 K", "gravity": [0, -9.81] }
  }
}
Notes the authoring doc should make explicit:

Empty groups are dropped before the payload is sent (delete bc[k] when empty).

profile is fixed to "parabolic" for inlets by the editor today.

Wall velocity is parsed as two numbers 1,0; anything else is a hard error.

Facet ids come from mesh.boundary_facets[].id; edge tag edge = -1 is a fatal error ("could not be tied to an edge").

integrals are keyed by edge index k, not by BC type, so a re-render can show per-edge flow rate and wall forces independently.

Integral types: flow_rate {facets} (m^3/s, positive leaving),
pressure_drop {from, to} (Pa, length-averaged static pressure, from minus
to), force {facets, component: drag|lift|x|y} (N, fluid on boundary,
includes coefficient = F / (1/2 rho U^2 L depth); drag along
flow_direction, default +x), scalar_flux (also scalar_diffusive_flux,
scalar_advective_flux; outward positive; diffusive part is -D dc/dn).
Values are per unit depth, default 1 m.

Density, viscosity, velocity, pressure, length and time take a number
(SI) or a Pint string ("998 kg/m^3", "1 mPa*s", "0.5 m/s"); dimensions
are checked. Mesh coordinates are in length_unit; every field is returned
in SI. Facet ids are scikit-fem's, as for FEA payloads, and
POST /api/fea/mesh returns the polygon edge tag of each boundary facet.

No driving force (no inlet, no moving wall, no non-zero outlet pressure) yields the hint string: "Nothing drives this flow: there is no inlet, no moving wall and no pressure difference, so the answer is rest. Set an edge to inlet (or give a wall a velocity such as 1,0)."

2.4 Result shape (result)
As returned by POST /api/cfd/solve and stored (compacted) in the bundle:

jsonc
{
  "nodes":          [[x, y], ...],         // present on fresh solve; omitted from stored bundle
  "elements":       [[i, j, k], ...],      // present on fresh solve; omitted from stored bundle
  "velocity":       [[ux, uy], ...],       // nodal
  "pressure":       [p, ...],              // nodal
  "vorticity":      [w, ...],              // nodal
  "stream_function":[psi, ...],            // nodal
  "scalar":         [v, ...],              // optional extra scalar (adds a "scalar" field option)
  "units":          { "scalar": "..." },   // optional; use K, not degC, for a scalar's unit
  "convergence": {
    "converged": true,
    "method":    "newton" | "picard" | ...,
    "iterations": 12,
    "residual":  1.2e-8,
    "tolerance": 1e-6,
    "history":   [{ "iter": 0, "method": "...", "residual": ..., "step": ... }, ...]
  },
  "transient": {                            // present only for transient kind
    "steps": 200, "dt": 0.01, "scheme": "...",
    "t_reached": 2.0, "t_end": 2.0,
    "completed": true, "reason": null
  },
  "reynolds": {
    "value": 10.0, "velocity_ms": 0.01, "length_m": 1.0,
    "length_source": "..."                  // human text: "inlet mean speed", "user length", ...
  },
  "inlets":    [{ "group": 0, "nominal_flow": ..., "delivered_flow": ... }, ...],
  "integrals": { "flow_edge0": { "value": ..., "unit": "m^2/s", "coefficient": ... }, ... },
  "warnings":  ["...", ...],
  "depth_m":   1.0,                         // optional; default 1 m
  "speed":     [...],                       // nodal |u|
  "status":    "ok"                         // required for display; "incomplete" for capped transient runs
}
2.5 Stored bundle (cfd engine)
A solved worksheet line is `cfd(<bundle-json>)`; the named form
`CFD_1 : cfd(<bundle-json>)` is also parsed. The bundle must contain
`engine: "cfd"`, `payload`, and `result`. The worksheet requires
`result.status == "ok"` before drawing a solved CFD result. A failed
steady solve is refused and produces no displayable bundle. A payload-only
CFD bundle is not an editor seed in the current iframe contract. For a blank
named starter use `CFD_1 : cfd(`; clicking it opens a fresh CFD editor.
Select a built-in example (for example `channel`), Solve, then Insert result.
The solved result replaces the starter and preserves its name.
Clicking a solved block reopens the editor with geometry, conditions and
view restored; inserting again replaces the selected block; opening the
editor from the toolbar with no selection appends a new block. The delete
control removes the whole block and records the change for undo.

```jsonc
{
  "engine": "cfd",
  "payload":  { ... },        // full payload, uncompacted
  "result":   { ... },        // same as above, minus nodes/elements, numbers rounded to 6 sig figs
  "view": {
    "field":       "speed",   // one of FIELDS keys, or "scalar"
    "streamlines": true,
    "vectors":     false,
    "mesh":        false
  },
  "ui": {
    "kind": "navier_stokes",
    "rho": "1000 kg/m^3", "mu": "1 Pa*s",
    "relen": "1 m", "lunit": "m", "opts": "{}",
    "poly": [[0,0],[4,0],[4,1],[0,1]],
    "holes": [],
    "refine": 2,
    "edgeTypes": [ { "type": "wall", "value": "" }, ... ],
    "facets":   [ [id, edge], ... ]      // maps boundary facet id -> edge index
  }
}
```
Compaction rules (enforced by compactBundle / hydrate in cfd-core.js):

Stored result omits nodes and elements; hydrate() restores them from payload.mesh.

All numbers are rounded to 6 significant digits via roundDeep. (About 25 KB for a 300-element case.)

Worksheet helpers: cfd_value("{...json...}") returns a unit-carrying
value named by the payload's "output" ("reynolds", an integral name such
as "dp" or "drag", or "<force>.coefficient"); cfd_solve("{...}") returns
an N x 2 matrix [x, |u|] for plot(); cfd_at(payload, field, x, y) samples
ux, uy, speed, pressure, vorticity, stream_function or scalar at a point
(linear between mesh vertices, NaN outside the domain). x and y are
lengths or bare numbers in the payload's length_unit. One solve is shared
by every call with the same payload apart from output; an unconverged or
incomplete run raises.

ui.facets is required so the editor can rebuild mesh.boundary_facets without re-meshing.

2.6 Field names and units (FIELDS)
key	label	unit
speed	|u|	m/s
ux	u_x	m/s
uy	u_y	m/s
pressure	p	Pa
vorticity	vorticity	1/s
stream_function	stream function	m²/s
scalar	scalar	(from result.units.scalar)
2.7 Rendering contract (cfd-core.js)
renderResultFigure(canvas, payload, result, opts) — colour field, optional mesh/streamlines/vectors, boundary edges, legend. Returns {field, lo, hi, view, loc, vals, tris, nodes} for hover.

Two plot routes:
- POST /api/cfd/plot (engine/cfd_plots.py) plots a whole solved result:
  contour (any field), quiver, streamline. Caps (400 if exceeded): quiver
  samples 4..60 per axis (default 24), streamline samples 20..200
  (default 100) and density 0.3..3, contour nlevels 2..64.
- In a worksheet, plot(u, v, kind="quiver") and
  plot(u, v, kind="streamline") draw a planar vector field from two
  component expressions: quiver samples 4..60 (default 20), streamline
  samples 20..160 (default 80), density 0.3..3 (default 1). Components
  must share units; NaN points are left out.

To plot a solved flow, sample it with cfd_at:

    u(x, y) : cfd_at("{...payload...}", "ux", x, y)
    v(x, y) : cfd_at("{...payload...}", "uy", x, y)
    plot(u(x, y), v(x, y), kind="streamline", vars="x,y", xmin=0, xmax=4, ymin=0, ymax=1)

drawGeometry(canvas, geo, opts) — pre-solve view; geo.loops, geo.mesh, geo.edgeTypes.

captionRows(payload, result, ui) — the authoritative caption table rows (classes: ok, bad, warn, key, units, verify).

SCOPE_TEXT — the exact scope sentence to repeat verbatim.

Boundary colours (BC_COLOURS): inlet #16a34a, outlet #2563eb, wall #1e293b, slip #d97706, symmetry #9333ea.

The worksheet must call cfdCore.hydrate(bundle) and cfdCore.renderResultFigure / cfdCore.captionRows rather than re-implementing any of the above.

2.8 Caption rows (in order)
Solver — KIND_LABEL[kind]

Convergence (steady NS only) — converged/NOT converged, method, iterations, final residual, tolerance

Time (transient only) — steps, dt, scheme, t_reached / t_end, completed

Fluid — ρ, μ

Reynolds number — Re = … (U = …, L = …, length …)

Mesh — nodes, triangles, "(P2 velocity, P1 pressure)"

Boundaries — bcSummary

Inlet flow <group> — nominal / delivered

Each integrals entry — value, unit, coefficient if any

Each warnings entry (class warn)

Scope — SCOPE_TEXT + refusal rule (class key)

Units — SI + per-unit-depth note (class units)

Disclaimer — "Independently verify – this is a comparison, not design approval." (class verify)

3. FEA engine
3.1 Scope
Two kinds only: elasticity and conduction.

All values are dimensionless; the banner says so verbatim: "All values are dimensionless; SI scaling is the caller's job."

Plane assumption for elasticity: plane_stress | plane_strain.

Mesh: P1 triangles, generated by /api/fea/mesh (or the equivalent engine call) with refinement level 0–6.

Materials: elasticity {E, nu, plane}; conduction {k}.

3.2 Payload shape (payload)
From fea-core.js consumers (feaDescribeConditions, feaEquilibrium, feaVerification, renderFieldToCanvas):

jsonc
{
  "kind": "elasticity" | "conduction",
  "mesh": {
    "nodes":    [[x, y], ...],
    "elements": [[i, j, k], ...],
    "boundary_facets": [
      { "id": 0, "nodes": [a, b], "edge": 2, "midpoint": [mx, my] }
    ]
  },
  "material": { "E": 1000, "nu": 0.3, "plane": "plane_stress" } | { "k": 1 },
  "dirichlet": { "<facet-id>": [ux, uy] | T },     // [null, uy] means free in x, fixed in y
  "neumann":   { "<facet-id>": [tx, ty] | q },
  "pressure":  { "<facet-id>": p },                 // elasticity only; traction = -p n
  "robin":     { "<facet-id>": [h, T_inf] },        // conduction only
  "body_force":[fx, fy]                             // elasticity only; optional
}
Notes:

dirichlet/neumann/pressure/robin keys are facet ids as strings.

dirichlet values with a null component mean that component is free. This is what feaVerification checks for.

boundary_facets in the stored payload uses {id, nodes:[a,b], edge, midpoint}; the in-memory editor form uses {id, a, b}. normalizeFacets bridges them — the worksheet must use it too.

pressure is applied as traction = −p·n (outward normal).

3.3 Result shape (result)
The FEA run response is stored as the result object. The worksheet renderer
does not require a `status` field; it requires the field appropriate to the
payload kind:

```json
{
  "displacement": [[ux, uy], ...],           // elasticity: one pair per node
  "temperature": [T, ...],                   // conduction: one value per node
  "reactions": { "sum": { "fx": ..., "fy": ..., "mz": ... } },
  "estimator": {
    "element_error_sq": [...], "element_area": [...],
    "error_norm": ...
  }
}
```
Only fields returned by the solver should be included. Do not type or
invent a result array to make a starter look solved.
3.4 Stored bundle (fea engine)
The editor emits a bundle that the worksheet stores verbatim. The worksheet
serializes it as `fea(<bundle>)`. Fields:

jsonc
{
  "engine": "fea",
  "payload":  { ... },          // as in §3.2
  "result":   { ... },          // as in §3.3
  "study":    { ... },          // optional; see §3.6
  "ui": {
    "polygon": [[x, y], ...]     // original sketch polygon; preferred for exact editor round-trip
  }
}
3.5 Colour quantities (QUANTITY_LABEL)
key	meaning
u_mag	|u| (default for elasticity)
u_x	u_x
u_y	u_y
T	T (default for conduction)
zz	ZZ error energy density per element (e²/A)
zz_contrib	ZZ error contribution per element (e²); what adaptive refinement marks
feaQuantityNodal gives nodal values (for legend/probe); feaQuantityElement gives per-element values for zz / zz_contrib. The worksheet must use these — a previous bug painted |u| regardless of the selector.

3.6 Mesh-refinement study (fea.convergence_study)
jsonc
{
  "kind": "elasticity" | "conduction",
  "status": "ok",
  "truncated": false,
  "max_dof": 500000,
  "levels": [ { "nodes": N0, "elements": E0, "dof": D0 }, ... ],
  "series": {
    "energy": { "values": [...], "status": "converging"|"invariant"|"not_monotone"|"irregular"|"insufficient",
                "rel_change_last": ..., "order": ..., "extrapolated": ..., "est_error_rel": ... },
    "max_u":  { ... },
    "max_T":  { ... }
  }
}
Rules enforced by feaStudyIsCurrent:

status === "ok" and levels.length >= 2.

study.kind === payload.kind.

levels[0].nodes === payload.mesh.nodes.length and levels[0].elements === payload.mesh.elements.length.

Otherwise the study is ignored (never shown) — it was run on a different mesh.

studyLines(study) produces the human-readable summary lines; feaDrawConvergencePlot(canvas, study) draws the value / finest-value vs DOF plot (log x). The worksheet should call both rather than re-implement.

3.7 Engineering-review checks (must be surfaced)
feaEquilibrium(payload, result) — global equilibrium: applied loads + reactions = 0 (forces and moment about the origin).

Returns {applied, reactions, residual, ok} or null.

Tolerance: |residual| ≤ 1e-6 · max(|applied|, |reactions|) (moment scaled by bbox diagonal).

The doc must state clearly: "The reactions alone are NOT zero on a loaded body, so a ΣFx = 0 tick on the reactions is a false alarm."

feaVerification(payload, result) — closed-form check for uniaxial tension of a rectangle:

Rig: left pinned ux=0, bottom pinned uy=0, right face uniform tx = σ, ty = 0, top free, no body force, no pressure, mesh = rectangle (no slanted/notched boundary).

Exact solution: ε_xx = σ/E (plane stress) or σ(1−ν²)/E (plane strain); ε_yy = −νσ/E or −ν(1+ν)σ/E.

Returns {title, sigma, exx, eyy, closedMax, feaMax, relMax, relNodal, ok} with ok = relMax < 1e-6 && relNodal < 1e-6.

The doc must state: "P1 triangles reproduce a linear field exactly, so agreement to rounding verifies the load and BC wiring and the element; it says nothing about mesh adequacy for any other geometry."

feaEffectivity(payload, result, study) — ZZ effectivity η / ||e||:

Uses the Galerkin identity ||e||² = 2(U_ref − U_h) with U_ref from the study's Richardson energy.

Returns null when: not elasticity, no estimator, study stale or not converging, prescribed non-zero displacement present, or U_ref ≤ U_h.

The doc should note the empirical claim: "Against fine-mesh reference solutions this reproduced the true error to within about 3 % on three test problems."

3.8 Describing conditions (feaDescribeConditions)
Returns {supports: [...], loads: [...], body: string|null}, grouping facets by side (left, right, bottom, top) and by condition text, so a 16-facet edge reads as one phrase. Facet sides are computed by facetSide against the model bbox; unsided facets fall back to "edge <k>" or "facet <id>". The doc should specify this format, since the caption must use it verbatim.

3.9 Rendering contract (fea-core.js)
renderFieldToCanvas(field, nodes, elements, canvas, options) — P1 triangle fill via viridis. Required option: m2c. Returns {vmin, vmax, span}.

feaFittedM2C(nodes, W, H, margin) — the fit-to-bounds transform; the worksheet figure must use it so it matches the editor.

feaFieldFromResult(kind, result) — |u| for elasticity, T for conduction. Single source of truth.

feaRenderErrorFigure(canvas, payload, result) — two-panel error figure (density left, contribution right), each with its own colour bar.

feaDrawConvergencePlot(canvas, study) — the convergence plot.

viridis(t) — the colormap; do not tune stops without tuning the round-trip test.

3.10 Standalone-shell round trip
fea.html's standalone shell writes the bundle as the text fea(<bundle-json>) to fea-block.txt. The worksheet consumes that same text. The doc should state that the bundle is verbatim-serializable — no editor state outside the bundle is needed to re-render.

3.11 Worksheet editing and deletion
- FEA and CFD are each one source block, even though the worksheet renders
  a figure fragment and a caption/metadata fragment for pagination.
- The delete control belongs to the source block and removes both fragments.
  It must remain visible outside the figure's clipping region.
- Deleting a result is an undoable worksheet mutation.
- Clicking a solved FEA/CFD block opens its editor. Inserting from that
  editor replaces the selected source block; opening the editor from the
  toolbar with no selected block appends a new result.

4. Cross-engine conventions
4.1 Bundle envelope
Both engines share:

jsonc
{ "engine": "cfd" | "fea", "payload": {...}, "result": {...}, "view"?: {...}, "ui"?: {...} }
The worksheet must dispatch on bundle.engine.

Unknown engine values should be rejected with a clear message, not silently rendered.

4.2 Hydration
CFD: cfdCore.hydrate(bundle) restores result.nodes / result.elements from payload.mesh and returns {payload, result, view, ui}.

FEA: no hydration step is required for the result itself; normalizeFacets is required on payload.mesh.boundary_facets before rendering.

4.3 Compaction
CFD stores compacted result (no nodes/elements, 6 sig figs).

FEA stores the result as returned (no compaction helper exists in fea-core.js); the doc should not claim FEA results are rounded.

4.4 Verification and honesty
Both engines must surface, in the caption:

CFD: SCOPE_TEXT, convergence/transient status with class ok/bad, Re limit, refusal rule, and the disclaimer "Independently verify – this is a comparison, not design approval." (class verify).

FEA: the equilibrium check (feaEquilibrium), the closed-form verification when applicable (feaVerification), and — when a current study exists — the study summary and effectivity (feaEffectivity). The doc must repeat the FEA caveat that the rectangle-uniaxial check verifies wiring and element, not mesh adequacy.

4.5 Anti-drift rules
The worksheet must not re-implement field selection, colour mapping, caption rows, or the fit-to-bounds transform. It calls cfd-core.js / fea-core.js.

The editor and the worksheet must use the same KIND_LABEL, FIELDS, SCOPE_TEXT, QUANTITY_LABEL, and STUDY_LABEL maps — these live in the core files and must not be duplicated.

The edge = -1 condition in CFD is a hard error; the FEA normalizeFacets skip-on-missing rule is intentional (a stored payload's facets are {id, nodes, edge, midpoint}; a re-derived in-memory facet is {id, a, b}).

5. Suggested rows for the "Engine field summary" table
engine	payload	result	stored-as	compaction	verification
| cfd kind, mesh, length_unit, fluid{density,viscosity}, reynolds_length?, bc{inlet,outlet,wall,slip,symmetry}, integrals, options velocity, pressure, vorticity, stream_function, optional scalar/units, convergence, optional transient, reynolds, inlets, integrals, warnings, optional depth_m {engine:"cfd", payload, result, view, ui} drop nodes/elements, round to 6 sig figs (compactBundle/hydrate) convergence + Re cap gate steady results; scope text + disclaimer
| cfd (3-D) dimension:"3d", mesh (file path), boundaries, physics, mach, aoa_deg, limiter, time, slice; slice nodes, elements, velocity, pressure, speed, mach, caption, three_d, status {engine:"cfd", payload, result, view, ui} (none — solver runs out-of-process) solver exit status + residuals; MPI required even on one core
fea	kind, mesh{nodes,elements,boundary_facets}, material, dirichlet, neumann, pressure?, robin?, body_force?	displacement | temperature, reactions?, estimator?	{engine:"fea", payload, result, study?, ui?}	none in fea-core.js	feaEquilibrium, feaVerification, feaEffectivity
