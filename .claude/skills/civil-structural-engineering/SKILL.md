---
name: civil-structural-engineering
description: Deep domain methodology for Civil, Structural, Bridge, Tunnel, Geotechnical, Earthquake, Wind, and Construction Materials Engineering research. Enforces measured-vs-nominal material reporting, cross-code strength harmonization (f_cu,k vs f_ck vs f_c'), deterministic hysteresis/ductility/Park-and-energy-yield extraction, 3-grid FEM mesh convergence and constitutive calibration, geotechnical unloading/effective-stress rigor, lookup_standard_clause verification, and GB/T 7714 [S] no-DOI citations.
allowed-tools: [read_file, write_file, edit_file, bash, run_python]
---

# Civil & Structural Engineering Research Methodology

## Overview

Use this skill when analyzing structural/geotechnical test data, auditing FEM/CFD/DEM numerical simulations, verifying national or international design-code clauses, writing manuscripts, or conducting peer reviews across **Reinforced/Prestressed Concrete, Steel & Composite Structures, Bridge & Wind Engineering, Earthquake Engineering, Geotechnical & Tunnel Engineering, Construction Materials (UHPC, FRP, recycled concrete), and Structural Health Monitoring**.

**Cross-Skill Routing**:
- Embodied carbon, building operational EUI, & ISO 14040/14044 construction LCA: `lca-carbon`
- Load-displacement, hysteresis loop, fragility curve, & contour plotting: `figure-generation`
- Test-rig schematics, sensor layouts, & structural detail diagrams: `scientific-schematics`
- Multi-factor ANOVA, Weibull reliability, & regression modeling: `statistical-analysis`

---

## Hard Engineering Constraints (Red Lines)

1. **Never Mix Cross-Code Concrete Strengths or Axial Load Ratios**: Never substitute Chinese 150 mm cube strength ($f_{cu,k}$) directly into `ACI 318` / `Eurocode 2` cylinder-based formulas ($f_c'$), and never conflate **experimental axial compression ratio** $n_t = N / (f_{c,\text{measured}} A_g)$ with **Chinese code design axial compression ratio** $n_d = N_d / (f_{c,\text{design}} A_g)$.
2. **Never Report Ductility $\mu$ Without an Explicit Yield & Ultimate Definition**: Always state the exact mathematical definition of yield $(\Delta_y, P_y)$ (**R. Park `0.75 P_max` secant** or **Equivalent Elastoplastic Energy**) and ultimate displacement $\Delta_u$ (typically `0.85 P_max` post-peak drop, noting explicitly if test termination occurred prior to `0.85 P_max`).
3. **Zero Uncalibrated Single-Mesh FEM Extrapolations**: Every FEM/CFD/DEM parametric study must be preceded by a **3-level mesh convergence study** (coarse/medium/fine), full constitutive disclosure (including softening fracture-energy regularization, CDP dilation/viscosity, steel imperfections + residual stresses, or soil initial geostatic balance), and a quantitative error audit against physical tests.
4. **Quasi-Static Explicit Energy Gate**: Whenever an explicit dynamic solver (`Abaqus/Explicit`, `LS-DYNA`) simulates quasi-static structural tests, verify kinetic energy $E_K / E_I < 5\%$ and artificial hourglass energy $E_{HG} / E_I < 5\%$.
5. **Mandatory `lookup_standard_clause` Verification & Zero Fabricated `[S]` DOIs**: Before quoting any clause number, partial factor, or formula from `GB`, `GB/T`, `JGJ`, `JTG`, `CJJ`, `TB`, `DB`, `ACI`, `AISC`, `ASCE`, `AASHTO`, or `Eurocode`, query `lookup_standard_clause` (when standard PDFs exist in Project Sources). Standards naturally have **no DOI** — always use `@standard` with `standard_number` and omit `doi`.

---

## Sub-Discipline Rigor Standards

### 1. Structural Testing (RC, PC, Steel, Composite, UHPC, FRP)
- **Measured Companion Coupons/Cubes**: Report measured $f_{cu}$, $f_c$, $f_c'$, $E_c$ (with curing age and specimen dimensions) and steel/FRP $f_y$, $f_u$, $E_s$, elongation $\delta$ ($n \ge 3$, `mean ± SD`) separately from nominal grades (`C40`, `HRB400`, `Q355`).
- **Loading & Instrumentation**: Document boundary constraints, shear-span ratio $\lambda = M / (V h_0)$, P-$\Delta$ lateral-load correction, cyclic drift protocol (`JGJ/T 101`, `ACI 374.2R`), crack widths, rebar/flange strain-gauge yielding sequence, secant stiffness degradation $K_i$, cumulative energy dissipation $\sum E_i$, and equivalent viscous damping $\zeta_{eq}$.
- **Steel Stability & Fatigue**: Include measured or code-scaled initial geometric imperfections ($L/1000$ global bow, $b/200$ local plate imperfection), residual stresses, high-strength bolt slip/pretension, and detail category $S\text{-}N$ curves ($\Delta\sigma^m N = C$).

### 2. Earthquake, Bridge & Wind Dynamics
- **Seismic Time-History Suites**: Disclose record count ($N \ge 7$ or $\ge 11$ per target code), PEER NGA metadata (event, station, $M_w$, $R_{jb}$, $V_{s30}$), spectral matching period band (`[0.2 T_1, 1.5–2.0 T_1]`), amplitude scale factors, Rayleigh/modal damping configuration, and story-drift / fragility lognormal parameters ($\theta_m, \beta$).
- **Wind & Bridge Aerodynamics**: Report wind-tunnel blockage ratio (`<= 5%`), turbulence intensity/integral length scale, CFD $y^+$, Courant number, flutter critical wind speed, and vortex-induced vibration (VIV) lock-in amplitude.

### 3. Geotechnical, Tunnel & Foundation Engineering
- **Effective Stress & Unloading Laws**: Match drainage settings (`Drained`, `Undrained A`, `Undrained B`) to permeability $k$ and loading rate. For deep excavations and tunneling, adopt small-strain/unloading-capable models (`Hardening Soil / HSS`, `Modified Cam-Clay`) rather than linear-elastic `Mohr-Coulomb`.
- **Geostatic & Seepage Equilibrium**: Verify initial $K_0$ stress state, steady/transient pore-water pressure boundary conditions, pre-excavation displacement reset (`< 10^-4 m`), and slope Strength Reduction Method (SRM) convergence criteria.

---

## Deterministic Helper Script (`scripts/structural_curve_analyzer.py`)

Never eyeball yield displacements, ductility factors, hysteresis loop areas, or FEM calibration errors from plots. Run `structural_curve_analyzer.py` via `run_python` (always specifying a distinct `--output` path):

```python
# 1. Monotonic pushover / backbone curve: K0, R. Park & Equivalent-Energy yield, 0.85*Pmax ultimate, ductility mu
run_script(f"{WS}/.claude/skills/civil-structural-engineering/scripts/structural_curve_analyzer.py", ["--mode", "monotonic", "--input", f"{WS}/data/pushover_curve.csv", "--height-mm", "1350", "--output", f"{WS}/outputs/pushover_metrics.json"])

# 2. Cyclic hysteresis test: +/- skeleton envelopes, per-cycle energy E_i (kJ), stiffness degradation & zeta_eq
run_script(f"{WS}/.claude/skills/civil-structural-engineering/scripts/structural_curve_analyzer.py", ["--mode", "cyclic", "--input", f"{WS}/data/hysteresis_loops.csv", "--height-mm", "1500", "--output", f"{WS}/outputs/hysteresis_metrics.json"])

# 3. Quantitative FEM-vs-Experiment calibration audit (% errors in K0, P_max, Delta_max, Delta_u, energy)
run_script(f"{WS}/.claude/skills/civil-structural-engineering/scripts/structural_curve_analyzer.py", ["--mode", "monotonic", "--input", f"{WS}/data/exp_backbone.csv", "--fem-input", f"{WS}/data/abaqus_backbone.csv", "--height-mm", "1350", "--output", f"{WS}/outputs/fem_calibration.json"])
```

---

## Counter-Examples & Desk-Reject Traps (Bad vs Good)

### Trap 1: Direct Substitution of Cube Strength $f_{cu}$ into Cylinder $f_c'$ Equations
- **Bad (Fatal Engineering Error)**: Plugging Chinese `C50` cube strength $f_{cu} = 53.2\text{ MPa}$ directly into `ACI 318-19` shear capacity $V_c = 0.17\lambda\sqrt{f_c'} b_w d$, inflating predicted concrete shear contribution by `~10–12%`.
- **Good**: Converting measured 150 mm cube strength to equivalent cylinder strength $f_c'$ (or testing companion $\varnothing 150 \times 300\text{ mm}$ cylinders) and explicitly documenting the conversion relation in the material properties table.

### Trap 2: Arbitrary Yield Point inflating Displacement Ductility $\mu$
- **Bad**: Visually picking an early cracking kink ($\Delta_y = 6.2\text{ mm}$) for the proposed specimen while picking a higher secant point ($\Delta_y = 11.0\text{ mm}$) for the control specimen to claim "ductility increased by 85%".
- **Good**: Computing $(\Delta_y, P_y)$ uniformly across every specimen with `structural_curve_analyzer.py` using **Equivalent Elastoplastic Energy** (and cross-checking with **R. Park `0.75 P_max`**), stating the definition in the table note.

### Trap 3: Single-Mesh Abaqus CDP Model Without Regularization or Imperfections
- **Bad**: Presenting a parametric sweep of 24 CFST columns from a single `40 mm` mesh without reporting CDP dilation angle $\psi$, viscosity parameter $\mu_v$, mesh sensitivity, or initial $L/1000$ out-of-straightness.
- **Good**: Reporting a 3-grid convergence table (`50 / 25 / 12.5 mm`), disclosing $\psi$, $\mu_v$ (kept small enough to avoid artificial post-peak hardening), crack-band fracture energy $G_f$, $L/1000$ imperfection, and `< 10%` peak-load discrepancy against multiple physical tests.

### Trap 4: Linear-Elastic Mohr-Coulomb for Deep Excavation Settlement
- **Bad**: Modeling a `20 m` braced urban excavation with a single-modulus `Mohr-Coulomb` model ($E = E_{50}$), predicting `35 mm` of unrealistic pit-bottom heave and upward movement of adjacent tunnels.
- **Good**: Using `Hardening Soil with Small-Strain Stiffness (HSS)` differentiating compression ($E_{50}^{\text{ref}}, E_{\text{oed}}^{\text{ref}}$), unloading-reloading ($E_{\text{ur}}^{\text{ref}} \approx 3 E_{50}^{\text{ref}}$), and small-strain shear modulus ($G_0^{\text{ref}}$), calibrated against inclinometer wall deflection profiles.

### Trap 5: Memory-Quoted Code Clauses & Fabricated Standard DOIs
- **Bad**: Writing `"According to GB 50010-2010 Clause 6.2.15 (doi: 10.1000/gb50010.2010)..."` with an invented clause number and fake DOI.
- **Good**: Querying `lookup_standard_clause` against the ingested `GB/T 50010-2010 (2024年版)` PDF to cite the exact verified clause and citing `@standard` with `standard_number = {GB/T 50010-2010}` and **no `doi` field**.

---

## Templates & Pre-Submission Audit

- Use the ready-to-fill material coupon, specimen matrix, seismic backbone, FEM mesh-convergence, geotechnical parameter, and `@standard` BibTeX templates in [assets/civil_test_and_fem_templates.md](assets/civil_test_and_fem_templates.md).
- Verify cross-code strength conversions and sub-discipline checklists in [references/fem_and_code_checklist.md](references/fem_and_code_checklist.md).
