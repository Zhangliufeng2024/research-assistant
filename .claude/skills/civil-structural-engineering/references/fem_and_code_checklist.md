# Civil & Structural Engineering Pre-Submission Audit Checklist

Complete this checklist before finalizing experimental structural papers, FEM/CFD/DEM numerical studies, bridge/seismic dynamic analyses, geotechnical modeling, or code-comparison manuscripts (targeting *Engineering Structures*, *Journal of Structural Engineering (ASCE)*, *Earthquake Engineering & Structural Dynamics*, *Cement and Concrete Research*, *Journal of Geotechnical and Geoenvironmental Engineering*, *Tunnelling and Underground Space Technology*, 《建筑结构学报》, 《土木工程学报》, 《岩土工程学报》).

---

## 1. Cross-Code Concrete Strength & Axial Ratio Harmonization Reference

Never plug a strength value from one standard directly into an empirical formula calibrated under another specimen geometry or quantile definition!

| Symbol | Code System | Specimen Geometry | Statistical Definition | Approx. Relation (Normal-Strength Concrete `<= C50`) |
| --- | --- | --- | --- | --- |
| $f_{cu,k}$ | Chinese (`GB/T 50010`, `JTG 3362`) | `150 × 150 × 150 mm` cube | 95% characteristic quantile ($\mu - 1.645\sigma$) | Reference Chinese grade (`C40` $\Rightarrow f_{cu,k} = 40\text{ MPa}$) |
| $f_{ck}$ (China) | Chinese (`GB/T 50010`) | `150 × 150 × 300 mm` prism | 95% characteristic axial compressive strength | $f_{ck} \approx 0.88\,\alpha_{c1}\,\alpha_{c2}\,f_{cu,k}$ ($\approx 0.67\,f_{cu,k}$ for `<= C50`) |
| $f_c$ (China design) | Chinese (`GB/T 50010`) | Prism design value | $f_{ck} / \gamma_c$ ($\gamma_c = 1.40$) | $f_c = f_{ck} / 1.40$ (`C40`: $f_{ck} = 26.8$, $f_c = 19.1\text{ MPa}$) |
| $f_c'$ / $f_{ck,\text{cyl}}$ | `ACI 318` / `Eurocode 2` | $\varnothing 150 \times 300\text{ mm}$ cylinder | Specified / 95% characteristic cylinder strength | $f_c' \approx (0.79\text{--}0.83)\,f_{cu,150}$ (increases toward `0.85–0.90` for HSC/UHPC) |

- [ ] **Specimen Geometry Disclosed**: Cube size (`100 mm` non-standard cubes require size-conversion factor `0.95` for normal concrete per `GB/T 50081`), prism dimensions, or cylinder dimensions explicitly stated.
- [ ] **Axial Load Ratio Disambiguated**: Experimental axial compression ratio $n_t = N / (f_{c,\text{measured}} A_g)$ is clearly distinguished from Chinese code design axial compression ratio $n_d = N_d / (f_{c,\text{design}} A_g)$ (which commonly differs by a factor of `~2.0–2.3x`!).

---

## 2. Sub-Discipline Audit Checklists

### A. Structural Testing (RC, Steel, Composite, Masonry, Timber, UHPC/FRP)
- [ ] Measured companion material properties ($f_{cu}, f_c, f_c', f_y, f_u, E_s, \delta$) reported with replicate count $n \ge 3$ and `SD` or `CV` — never nominal grades alone.
- [ ] Boundary conditions (fixed, pinned, pantograph double-curvature, cantilever), actuator stroke/capacity, lateral bracing against out-of-plane instability, and P-$\Delta$ geometric second-order correction formula fully documented.
- [ ] Cyclic protocol specified (force/displacement-controlled, cycles per drift level, loading rate, e.g., `JGJ/T 101`, `ACI 374.2R`, `AISC 341`).
- [ ] Yield point $(\Delta_y, P_y)$ method explicitly named (**R. Park `0.75 P_max`**, **Equivalent Elastoplastic Energy**, or **Geometric Tangent**) and applied consistently across all specimens.
- [ ] Ultimate point $(\Delta_u, P_u)$ criterion stated (`0.85 P_max` post-peak drop, bar fracture, core crushing, or actuator limit if `0.85 P_max` was not reached).

### B. Steel & Stability Analysis
- [ ] Initial geometric imperfections measured (3D laser scan / LVDT) or scaled to code tolerances ($L/1000$ global member bow, $b/200$ local plate out-of-flatness) and residual stress pattern (e.g., ECCS / Ban-type self-equilibrating distribution) included in nonlinear Riks/arc-length buckling FEM.
- [ ] Connection behavior (high-strength bolt slip factor $\mu$, pretension $P_0$, prying action, weld throat size, heat-affected zone ductile fracture locus) explicitly modeled rather than idealized rigid ties when joint deformation governs.

### C. Earthquake, Bridge & Wind Dynamics
- [ ] Ground-motion suite selection complies with target design spectrum (`GB/T 50011`, `ASCE 7`, `Eurocode 8`): record count ($N \ge 7$ for mean response or $\ge 11$ per `ASCE 7-22`), source database (PEER NGA-West2), fault distance, site class ($V_{s30}$), scaling factor bounds (`0.5–4.0`), and period matching window (`[0.2 T_1, 1.5–2.0 T_1]`).
- [ ] Damping model disclosed (Rayleigh mass/stiffness proportional anchor frequencies $\omega_i, \omega_j$ avoiding artificial overdamping of higher modes, or modal damping).
- [ ] For wind/CFD studies: domain blockage ratio (`<= 3–5%`), inflow turbulence intensity profile $I_u(z)$, $y^+$ wall treatment, time-step Courant number ($\text{CFL} \le 1$), and aeroelastic similarity numbers ($St, Re, Sc$) verified.

### D. Geotechnical, Underground & Foundation Engineering
- [ ] Drainage condition (`Drained`, `Undrained A` effective stress + excess pore pressure, or `Undrained B` total stress $s_u$) justified against hydraulic conductivity $k$ and construction rate.
- [ ] **Unloading Stiffness Rigor**: Excavation, tunneling, and retaining-wall settlement models use unloading/small-strain constitutive laws (`Hardening Soil / HSS`, `Modified Cam-Clay`, `Bounding Surface`) rather than simple linear-elastic `Mohr-Coulomb` (which predicts unrealistic basal heave).
- [ ] Initial geostatic equilibrium verified ($K_0$, groundwater table, phreatic seepage) with pre-construction displacement reset to `< 10^-4 m`.
- [ ] Dynamic / liquefaction boundaries use non-reflecting viscous / free-field / PML boundaries placed sufficiently far from the structure to eliminate wave reflection artifacts.

### E. FEM / Numerical Verification & Energy Balance
- [ ] At least **3 mesh densities** (coarse / medium / fine) tested, demonstrating convergence of stiffness and peak load; fracture-energy ($G_f, G_c$) crack-band regularization applied for softening materials (concrete/rock) to eliminate pathological mesh dependence.
- [ ] If an **explicit dynamic solver** (`Abaqus/Explicit`, `LS-DYNA`) is used for quasi-static simulation: loading duration vs fundamental period ($t_{\text{load}} \ge 10 T_1$), mass-scaling factor, kinetic-to-internal energy ratio ($E_K / E_I < 5\%$), and artificial hourglass energy ($E_{HG} / E_I < 5\%$) are verified throughout loading.
- [ ] Quantitative error table (`%` difference in $K_0$, $P_{\max}$, $\Delta_{\max}$, $\Delta_u$, energy) presented before any parametric extrapolation.

---

## 3. Standards Verification & GB/T 7714 `[S]` Hygiene
- [ ] Every cited clause number, partial safety factor ($\gamma_G, \gamma_Q, \gamma_c, \gamma_s, \phi$), and code equation verified via `lookup_standard_clause` (when standard PDFs are imported into Project Sources) — zero clauses quoted from memory.
- [ ] SI units (`mm`, `m`, `kN`, `MPa`, `GPa`, `kN·m`, `kJ`, `Hz`) used consistently; no unlabelled `kgf/cm²`, `kip`, `ksi`, or `in.` mixed into SI equations.
- [ ] All `@standard` BibTeX entries omit `doi` (zero fabricated DOIs) and specify `standard_number`, institutional `author`, `publisher`, and `year` (including amendment year such as `2024年版`).
