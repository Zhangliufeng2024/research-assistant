# Civil & Structural Engineering Manuscript Templates

Standardized SI-compliant tables and BibTeX templates for Structural, Bridge, Earthquake, Geotechnical, and Materials Engineering manuscripts. Fill bracketed placeholders strictly from verified laboratory logs, FEM post-processing outputs, or `lookup_standard_clause` results.

---

## 1. Measured Material Coupon / Concrete Companion Test Table

Never confuse nominal design grades (e.g., `C40`, `HRB400`, `Q355B`) with measured companion test values.

### A. Concrete / Cementitious Materials (Curing Age: `[28]` days, $n = [3]$ per batch)

| Batch / Grade | Cube Strength $f_{cu,150}$ (MPa, Mean ± SD) | Prism Axial Strength $f_c$ (MPa, Mean ± SD) | Equivalent Cylinder $f_c'$ (MPa) | Splitting Tensile $f_{ts}$ (MPa) | Elastic Modulus $E_c$ (GPa) |
| --- | :---: | :---: | :---: | :---: | :---: |
| C40-Batch-1 | [46.8 ± 1.9] | [35.6 ± 1.5] | [37.4] | [3.42 ± 0.18] | [33.8 ± 0.9] |
| UHPC-2%Steel | [134.2 ± 4.1] | [118.5 ± 3.6] | [121.0] | [14.80 ± 0.75] | [46.2 ± 1.2] |

> **Test Standard Note**: Tested per `[GB/T 50081-2019]` (`150 × 150 × 150 mm` cubes and `150 × 150 × 300 mm` prisms) or `[ASTM C39 / C469]` (`Φ150 × 300 mm` cylinders). State exact specimen shape and loading rate.

### B. Reinforcing Bar / Structural Steel / FRP Coupons ($n = [3]$ per diameter/thickness)

| Material ID | Nominal Grade | Diameter / Thickness (mm) | Yield Strength $f_y$ (MPa, Mean ± SD) | Ultimate Strength $f_u$ (MPa, Mean ± SD) | Yield Ratio $f_u / f_y$ | Elastic Modulus $E_s$ (GPa) | Elongation $\delta$ (%) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Longitudinal Rebar | HRB400E | $\varnothing 18$ | [438.5 ± 6.2] | [596.0 ± 8.4] | [1.36] | [202.4 ± 3.1] | [21.5 ± 1.1] |
| Stirrup | HRB400 | $\varnothing 8$ | [445.0 ± 7.8] | [605.2 ± 9.1] | [1.36] | [200.8 ± 3.5] | [19.2 ± 1.4] |
| Web Plate | Q355B | $t = 12$ | [378.2 ± 5.5] | [524.6 ± 7.0] | [1.39] | [206.1 ± 2.4] | [24.8 ± 1.0] |

---

## 2. Specimen Matrix & Axial Load Ratio Disclosure Table

Always distinguish **experimental axial load ratio** $n_t = N / (f_{c,\text{measured}} A_g)$ from **code design axial load ratio** $n_d = N_d / (f_{c,\text{design}} A_g)$.

| Specimen ID | Cross-Section $b \times h$ (mm) | Shear Span $H$ (mm) | Shear-Span Ratio $\lambda = M/(V h_0)$ | Long. Reinf. Ratio $\rho_l$ (%) | Vol. Stirrup Ratio $\rho_{sv}$ (%) | Axial Load $N$ (kN) | Test Axial Ratio $n_t$ | Design Axial Ratio $n_d$ | Failure Mode |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | --- |
| RC-C1 | $300 \times 300$ | 1350 | [4.91] | [1.79] | [0.84] | [640] | [0.20] | [0.45] | [Flexural] |
| RC-C2 | $300 \times 300$ | 1350 | [4.91] | [1.79] | [0.84] | [1280] | [0.40] | [0.90] | [Flexure-Shear] |

---

## 3. Characteristic Seismic / Monotonic Skeleton Performance Table

Generated deterministically via `structural_curve_analyzer.py`. Explicitly declare the yield and ultimate definitions in a table footnote.

| Specimen | Loading Dir. | Initial Stiffness $K_0$ (kN/mm) | Yield $\Delta_y$ (mm) | Yield $P_y$ (kN) | Peak $\Delta_{\max}$ (mm) | Peak $P_{\max}$ (kN) | Ultimate $\Delta_u$ (mm) | Ultimate Drift $\theta_u$ (%) | Ductility $\mu = \Delta_u / \Delta_y$ | Cum. Energy $E_{\text{cum}}$ (kJ) | Peak $\zeta_{eq}$ (%) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| RC-C1 | Push (`+`) | [24.60] | [11.20] | [186.4] | [34.50] | [228.5] | [58.65] | [4.34] | [5.24] | [42.80] | [21.4] |
| RC-C1 | Pull (`-`) | [23.95] | [11.55] | [182.1] | [35.10] | [223.0] | [56.90] | [4.21] | [4.93] | — | — |
| RC-C1 | Mean | [24.28] | [11.38] | [184.3] | [34.80] | [225.8] | [57.78] | [4.28] | [5.08] | [42.80] | [21.4] |

> **Definitions**: Initial stiffness $K_0$ evaluated as secant at $0.40 P_{\max}$; yield point $(\Delta_y, P_y)$ determined by the `[Equivalent Elastoplastic Energy / R. Park 0.75 P_max]` method; ultimate displacement $\Delta_u$ defined at post-peak load degradation to $0.85 P_{\max}$; drift ratio $\theta_u = \Delta_u / H$.

---

## 4. FEM Mesh Convergence & Experimental Calibration Table

Report at least **three** mesh densities before presenting parametric studies.

| Mesh Scheme | Characteristic Element Size (mm) | Total Elements / DOFs | Initial Stiffness $K_0$ (kN/mm) | Peak Capacity $P_{\max}$ (kN) | $\Delta P_{\max}$ vs Fine Mesh (%) | Error vs Experiment $P_{\max,\text{exp}}$ (%) | Wall-Clock Time (min) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Coarse | [50] | [14,200 / 51,800] | [26.40] | [241.2] | [+6.16%] | [+6.82%] | [8] |
| **Medium (Adopted)** | **[25]** | **[86,500 / 284,000]** | **[24.85]** | **[228.9]** | **[+0.75%]** | **[+1.37%]** | **[34]** |
| Fine | [12.5] | [612,000 / 1,920,000] | [24.71] | [227.2] | 0.00% | [+0.62%] | [265] |

> **Constitutive & Solver Disclosure**: Concrete modeled via Abaqus CDP (`dilation angle ψ = [30°]`, `eccentricity = 0.1`, `fb0/fc0 = 1.16`, `K_c = 0.667`, `viscosity μ_v = [0.0005]`, fracture-energy crack-band regularization $G_f$ preventing mesh pathological localization); rebar modeled via Menegotto-Pinto (`B31` truss/beam embedded / bond-slip spring).

---

## 5. Geotechnical Constitutive & Stage Verification Table

| Soil / Rock Stratum | Depth (m) | Model (`MC` / `MCC` / `HSS`) | $\gamma$ ($\text{kN/m}^3$) | $c'$ (kPa) | $\varphi'$ ($^\circ$) | $E_{50}^{\text{ref}}$ (MPa) | $E_{\text{oed}}^{\text{ref}}$ (MPa) | $E_{\text{ur}}^{\text{ref}}$ (MPa) | $G_0^{\text{ref}}$ (MPa) | $K_0$ | Drainage |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Silty Clay | [0–8.5] | [HSS] | [18.6] | [14.0] | [22.5] | [8.5] | [8.0] | [25.5] | [68.0] | [0.62] | [Undrained A] |
| Medium Sand | [8.5–22.0] | [HSS] | [19.8] | [2.0] | [33.0] | [28.0] | [28.0] | [84.0] | [165.0] | [0.46] | [Drained] |

---

## 6. GB/T 7714 `[S]` Non-DOI Standard BibTeX Templates

Design codes and testing specifications naturally have **no DOI**. Always omit `doi`, populate `standard_number` and institutional `author` in double braces `{{...}}`, and verify exact clauses via `lookup_standard_clause`.

```bibtex
@standard{gb50010_2010_2024,
  title           = {混凝土结构设计规范 (2024年版)},
  author          = {{中华人民共和国住房和城乡建设部}},
  standard_number = {GB/T 50010-2010},
  publisher       = {中国建筑工业出版社},
  address         = {北京},
  year            = {2024}
}

@standard{gb50011_2010_2024,
  title           = {建筑抗震设计规范 (2024年版)},
  author          = {{中华人民共和国住房和城乡建设部}},
  standard_number = {GB/T 50011-2010},
  publisher       = {中国建筑工业出版社},
  address         = {北京},
  year            = {2024}
}

@standard{aci318_19,
  title           = {Building Code Requirements for Structural Concrete and Commentary},
  author          = {{American Concrete Institute}},
  standard_number = {ACI 318-19(22)},
  publisher       = {American Concrete Institute},
  address         = {Farmington Hills, MI},
  year            = {2022}
}

@standard{en1992_1_1,
  title           = {Eurocode 2: Design of Concrete Structures -- Part 1-1: General Rules and Rules for Buildings},
  author          = {{European Committee for Standardization}},
  standard_number = {EN 1992-1-1},
  publisher       = {CEN},
  address         = {Brussels},
  year            = {2004}
}
```
