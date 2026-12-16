# Environmental Engineering Pre-Submission Audit Checklist

Complete this domain checklist before finalizing manuscripts or peer reviews targeting *Environmental Science & Technology (ES&T)*, *Water Research*, *Applied Catalysis B: Environment and Energy*, *Journal of Membrane Science*, *Journal of Hazardous Materials*, *Bioresource Technology*, 《环境科学》, 《中国环境科学》, or 《环境科学学报》.

---

## 1. Analytical Chemistry & QA/QC Audit
- [ ] **Instrument & Method Specificity**: Exact instrument model, chromatographic column, mobile-phase gradient, ionization/MRM transitions (or ICP collision-cell mode / wavelength), linear dynamic range, and calibration $R^2$ disclosed.
- [ ] **Detection Limits & Blanks**: Method **LOD** and **LOQ**, procedural/field blanks, and matrix spike recoveries (`80–120%`, with isotope-labeled internal standards for complex LC-MS/MS wastewater/soil matrices) reported.
- [ ] **Independent Reactor Triplicates**: Error bars (`mean ± SD`, $n \ge 3$) represent independent batch/column reactors — never repeated analytical injections from a single flask.
- [ ] **Validated Reaction Quenching**: Time-resolved AOP/catalytic aliquots quenched immediately with a validated quencher (verifying that excess $\text{Na}_2\text{S}_2\text{O}_3$ or MeOH does not reduce unstable intermediates prior to HPLC injection or distort TOC/COD assays).

---

## 2. Sub-Discipline Process & Modeling Checklists

### A. Adsorption & Interfacial Processes
- [ ] Experimental boundary conditions fully specified: initial concentration $C_0$, adsorbent dosage $m/V$ ($\text{g/L}$), solution volume $V$, **both initial and equilibrium pH**, background electrolyte/ionic strength, agitation speed, and temperature $T$ ($\text{K}$).
- [ ] **Nonlinear Regression Only**: Kinetics (`PFO`, `PSO`, `Elovich`) and isotherms (`Langmuir`, `Freundlich`, `Sips`, `Temkin`) fitted via nonlinear least squares (`env_kinetics_isotherm.py`) and compared via $R^2_{\text{adj}}$, **RMSE**, reduced **$\chi^2$**, and **AICc** — zero linearized Ho $t/q_t$ vs $t$ or Scatchard plots used for parameter estimation.
- [ ] Saturation plateau verified: maximum measured $q_e$ approaches fitted $q_{\max}$ (fitted $q_{\max} \le 1.5\text{--}1.8 \times q_{e,\max,\text{exp}}$).
- [ ] **Thermodynamic Consistency**: When calculating $\Delta G^\circ = -RT\ln K^\circ$ and van't Hoff $\Delta H^\circ, \Delta S^\circ$, equilibrium constant $K^\circ$ is converted to a **dimensionless standard state** ($1\text{ mol/L}$, activity coefficient $\gamma \approx 1$) using adsorbate molar mass — never taking $\ln(K_L)$ directly on $K_L$ in $\text{L/mg}$ or $\text{L/g}$.

### B. Advanced Oxidation (AOPs), Photocatalysis & Electrochemistry
- [ ] Mandatory baseline controls included: **adsorption-only (dark/oxidant-free)**, **oxidant-only (catalyst-free)**, and **photolysis-only (catalyst/oxidant-free)**.
- [ ] **Mineralization, Heteroatom Balance & Toxicity**: TOC/DOC removal, inorganic ion release ($\text{Cl}^-, \text{F}^-, \text{NO}_3^-, \text{SO}_4^{2-}$ stoichiometric balance), transformation pathway intermediates, and actual bioassay toxicity (not *in-silico* QSAR/ECOSAR predictions alone) reported before claiming "detoxification".
- [ ] **Multi-Line ROS Mechanism Proof**: Radical/non-radical claims ($\cdot\text{OH}$, $\text{SO}_4^{\cdot-}$, $\text{O}_2^{\cdot-}$, $^1\text{O}_2$, high-valent $\text{Fe(IV)=O}/\text{Co(IV)=O}$, direct electron transfer) verified across **>= 3 independent lines of evidence** (oxidant decomposition kinetics checking whether scavengers directly consume PMS/PDS, quantitative probe competition kinetics, $\text{D}_2\text{O}$ solvent exchange or EPR spin-trapping with `DMPO`/`TEMP`, and electrochemical open-circuit potential/chronoamperometry) — never alcohol/FFA quenching alone.
- [ ] **Metal Leaching & Stability**: Dissolved active-metal leaching ($\text{Co}, \text{Cu}, \text{Fe}, \text{Mn}, \text{Cr}$) measured by ICP-MS/OES after reaction and compared against drinking/surface-water/discharge standards (`GB 3838`, `GB 5749`, `GB 18918`, `WHO`); $\ge 4\text{--}5$ reuse cycles + post-reaction XRD/XPS/TEM structural check included.
- [ ] **Energy Efficiency ($\text{EE/O}$)**: IUPAC Electrical Energy per Order ($\text{kWh}\,\text{m}^{-3}\,\text{order}^{-1}$) reported for UV, ultrasound, plasma, ozone, and electrochemical systems, accounting for chemical oxidant embodied energy.

### C. Membrane Separation & Desalination
- [ ] Pure-water permeance ($\text{L}\,\text{m}^{-2}\,\text{h}^{-1}\,\text{bar}^{-1}$), solute rejection $R\%$, cross-flow velocity / Reynolds number (controlling concentration polarization), compaction pre-conditioning duration, and mass-balance adsorption check (verifying rejection is size/Donnan exclusion rather than transient membrane adsorption!) reported.
- [ ] Fouling quantified via Flux Recovery Ratio ($\text{FRR}$), reversible/irreversible fouling ratios ($R_r, R_{ir}$), and resistance-in-series ($R_m, R_c, R_p$).

### D. Biological Wastewater Treatment & Environmental Microbiome
- [ ] Reactor operating parameters disclosed: HRT, SRT, MLSS/MLVSS, DO, temperature, C/N/P ratio, and startup/acclimation duration (at least `>= 3 SRTs` for steady-state claims).
- [ ] **COD, Nitrogen & Phosphorus Mass Balance**: Influent vs effluent + waste sludge + gaseous products ($\text{CH}_4, \text{N}_2, \text{N}_2\text{O}$) closed within `90–110%`.
- [ ] Microbial sequencing rigor: primer pair (e.g., `338F/806R` V3–V4), sequencing depth, ASV denoising pipeline (`DADA2` / `QIIME2`), rarefaction normalization, raw-read repository accession (`NCBI SRA` / `GSA`), and FDR-adjusted differential abundance tests reported.

### E. Air Pollution Control, Soil/Groundwater & Solid Waste
- [ ] **Gas-Phase Catalysis**: $\text{GHSV}$ ($\text{h}^{-1}$) and $\text{WHSV}$ ($\text{mL}\,\text{g}^{-1}\,\text{h}^{-1}$), $T_{50}/T_{90}$, **$\text{N}_2$ or $\text{CO}_2$ product selectivity** (ensuring zero hidden $\text{N}_2\text{O}$ or $\text{CO}$ byproduct formation), carbon/nitrogen mass balance, and $\text{H}_2\text{O}/\text{SO}_2$ co-feed resistance reported.
- [ ] **Soil, Sediment & Solid Waste**: BCR/Tessier sequential-extraction recovery (`85–115%` vs total digestion), standardized leaching compliance (`HJ 557`, `HJ/T 299`, `EPA TCLP Method 1311`), soil physicochemical background ($\text{pH}$, CEC, SOM, texture), and USEPA health risk parameters ($\text{HI}$, $\text{CR}$) documented.

---

## 3. Standards Verification, LCA Handoff & No-DOI Hygiene
- [ ] Regulatory thresholds (`GB 3838`, `GB 5749`, `GB 18918`, `GB 3095`, `GB 15618`, `GB 36600`, `HJ` methods, `US EPA`, `WHO`) verified via `lookup_standard_clause` when standard PDFs are imported into Project Sources.
- [ ] Full cradle-to-grave / gate-to-gate environmental footprint or GHG claims delegated to sibling skill `lca-carbon` (ISO 14040/14044 functional unit, system boundary, sensitivity analysis).
- [ ] Environmental standards (`@standard`) and government monitoring bulletins (`@techreport`) omit `doi` cleanly with `standard_number` / report identifiers and **zero fabricated DOIs**.
