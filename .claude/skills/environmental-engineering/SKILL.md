---
name: environmental-engineering
description: Deep domain methodology for Environmental Engineering research (water and wastewater treatment, AOPs/photocatalysis/electrochemistry, adsorption and membrane separation, biological BNR/anaerobic processes, air pollution and gas-solid catalysis, soil/groundwater remediation, and solid waste valorization). Enforces analytical QA/QC (LOD/LOQ, spike recovery, independent reactor triplicates, validated quenching), nonlinear kinetics/isotherm regression (AICc/RMSE) and thermodynamic consistency, multi-line ROS mechanism proof, IUPAC EE/O energy accounting, real-matrix interference validation, lookup_standard_clause regulatory checks (GB/HJ/EPA/WHO), and handoff to lca-carbon.
allowed-tools: [read_file, write_file, edit_file, bash, run_python]
---

# Environmental Engineering Research Methodology

## Overview

Use this skill when designing experiments, fitting kinetic/isotherm/energy-efficiency models, auditing mechanistic claims, verifying regulatory discharge/quality thresholds, writing manuscripts, or reviewing papers across **Water & Wastewater Treatment, Advanced Oxidation & Environmental Catalysis, Adsorption & Membrane Separation, Biological Nutrient Removal & Anaerobic Digestion, Air Pollution Control ($\text{NO}_x$/VOCs/PM), Soil & Groundwater Remediation, and Solid Waste Resource Recovery** (targeting *Environmental Science & Technology*, *Water Research*, *Applied Catalysis B*, *Journal of Membrane Science*, *Journal of Hazardous Materials*, and 《环境科学》 / 《中国环境科学》).

**Cross-Skill Routing**:
- ISO 14040/14044 Life Cycle Assessment (LCA), Scope 1–3 carbon footprint, & LCOE: `lca-carbon`
- Kinetic decay curves, isotherm fits, speciation bars, & contour plots: `figure-generation`
- Treatment train PFDs, reactor configurations, & catalytic mechanism schematics: `scientific-schematics`
- Multivariate ordination (PCA/RDA), ANOVA, & dose-response statistics: `statistical-analysis`

---

## Hard Scientific Constraints (Red Lines)

1. **Ban Linearized Ho PSO & Scatchard Isotherm Fits**: Never estimate adsorption parameters from linearized Pseudo-Second-Order ($t/q_t$ vs $t$, where $t$ appears on both axes causing spurious $R^2 > 0.999$) or linearized Langmuir/Scatchard transforms. Fit **nonlinear models directly** via `scipy.optimize.curve_fit` and select models using **$R^2_{\text{adj}}$, RMSE, reduced $\chi^2$, and AICc**.
2. **Parent Disappearance $\ne$ Mineralization or Detoxification**: Never claim "complete mineralization" or "environmental safety" from parent-compound HPLC decay alone. Quantify **TOC/DOC removal**, heteroatom mass balance ($\text{Cl}^-, \text{F}^-, \text{NO}_3^-, \text{SO}_4^{2-}$), **dissolved metal leaching** (especially toxic $\text{Co}^{2+}, \text{Cr(VI)}, \text{Cu}^{2+}$), and bioassay ecotoxicity.
3. **No Single-Scavenger ROS Overclaiming**: Never claim dominant $^1\text{O}_2$, $\cdot\text{OH}$, $\text{SO}_4^{\cdot-}$, or high-valent metal-oxo pathways from alcohol/FFA/L-histidine quenching inhibition alone (scavengers frequently consume PMS/PDS/$\text{O}_3$ directly or foul catalyst active sites). Require oxidant-consumption controls, probe competition kinetics, and EPR/$\text{D}_2\text{O}$ confirmation.
4. **Dimensionless Thermodynamic Equilibrium Constant $K^\circ$**: Never compute $\Delta G^\circ = -RT\ln K_L$ directly from dimensional $K_L$ in $\text{L/mg}$ or $\text{L/g}$; always convert $K_L$ to dimensionless standard-state $K^\circ$ ($1\text{ mol/L}$, $\gamma \approx 1$) via adsorbate molar mass.
5. **Independent Reactor Triplicates & Validated Quenching**: Report `mean ± SD` across $n \ge 3$ **independent experimental reactors** (not repeated injections of one vial), and disclose exact filtration + chemical quenching protocols alongside **LOD, LOQ, method blanks, and matrix spike recoveries**.
6. **Mandatory `lookup_standard_clause` Verification & Zero Fabricated `[S]` DOIs**: Query `lookup_standard_clause` (when standard texts are imported into Project Sources) before citing class thresholds or methods from `GB 3838`, `GB 5749`, `GB 18918`, `GB 3095`, `GB 15618`, `GB 36600`, `HJ`, `US EPA`, or `WHO`. Standards and government bulletins naturally lack DOIs — omit `doi` on `@standard`/`@techreport`.

---

## Sub-Discipline Rigor Standards

### 1. Adsorption, AOPs, Photocatalysis, Electrochemistry & Membranes
- **Boundary Conditions**: Always report initial pollutant concentration $C_0$ (reporting `% removal` without $C_0$ and dosage $m/V$ is meaningless), **initial and equilibrium pH**, ionic strength, temperature, oxidant concentration, light irradiance ($\text{mW/cm}^2$ + wavelength band), and **IUPAC Electrical Energy per Order ($\text{EE/O}$, $\text{kWh}\,\text{m}^{-3}\,\text{order}^{-1}$)**.
- **Membrane Rigor**: Exclude transient adsorption artifacts via permeate/retentate mass balance before claiming rejection $R\%$; report pure-water permeance (`LMH/bar`), cross-flow hydrodynamics, Flux Recovery Ratio ($\text{FRR}$), and fouling resistance series ($R_t = R_m + R_c + R_p$).
- **Real-Matrix & Stability Validation**: Validate against competing ions ($\text{Cl}^-, \text{HCO}_3^-, \text{NO}_3^-, \text{SO}_4^{2-}, \text{Ca}^{2+}$), humic/fulvic NOM, and authentic matrices (river water, municipal/industrial wastewater, landfill leachate), plus $\ge 4\text{--}5$ regeneration cycles with spent-catalyst XRD/XPS/leaching characterization.

### 2. Biological Treatment, Air Catalysis & Soil/Solid-Waste Remediation
- **Bioprocesses**: Operate $\ge 3\text{ SRTs}$ before claiming steady state; close **COD, Total Nitrogen ($\text{NH}_4^+, \text{NO}_2^-, \text{NO}_3^-, \text{N}_2, \text{N}_2\text{O}$, biomass N), and Phosphorus balances**; report 16S/metagenomic ASV pipeline, sequencing depth, accession numbers, and FDR-corrected statistics.
- **Air & Flue-Gas Catalysis**: Report $\text{GHSV}$ ($\text{h}^{-1}$) and $\text{WHSV}$ ($\text{mL}\,\text{g}^{-1}\,\text{h}^{-1}$), $T_{50}/T_{90}$, **$\text{N}_2$ or $\text{CO}_2$ selectivity** (tracking $\text{N}_2\text{O}$ / $\text{CO}$ byproducts), and $\text{H}_2\text{O} + \text{SO}_2$ co-poisoning durability.
- **Soil, Groundwater & Solid Waste**: Verify BCR/Tessier sequential-extraction sum against total digestion (`85–115%`), report standardized leaching toxicity (`HJ 557`, `HJ/T 299`, `EPA TCLP Method 1311`), and state exposure parameters for USEPA Hazard Index ($\text{HI}$) and Carcinogenic Risk ($\text{CR}$).

---

## Deterministic Helper Script (`scripts/env_kinetics_isotherm.py`)

Always fit nonlinear kinetic, isotherm, and IUPAC $\text{EE/O}$ models deterministically via `run_python` (writing `--output` to a distinct file path):

```python
# 1. Nonlinear adsorption kinetics (PFO, PSO, Elovich, Weber-Morris) + AICc ranking & linearized-bias diagnostic
run_script(f"{WS}/.claude/skills/environmental-engineering/scripts/env_kinetics_isotherm.py", ["--mode", "kinetics", "--input", f"{WS}/data/adsorption_kinetics.csv", "--output", f"{WS}/outputs/kinetics_fit.json"])

# 2. Nonlinear adsorption isotherms (Langmuir + R_L + dimensionless K0/DeltaG0, Freundlich, Sips, Temkin)
run_script(f"{WS}/.claude/skills/environmental-engineering/scripts/env_kinetics_isotherm.py", ["--mode", "isotherm", "--input", f"{WS}/data/isotherm_data.csv", "--molar-mass-g-mol", "236.27", "--temp-k", "298.15", "--output", f"{WS}/outputs/isotherm_fit.json"])

# 3. AOP nonlinear pseudo-first-order decay (k_obs, t_1/2) & IUPAC Electrical Energy per Order (EE/O, batch)
run_script(f"{WS}/.claude/skills/environmental-engineering/scripts/env_kinetics_isotherm.py", ["--mode", "aop-eeo", "--input", f"{WS}/data/aop_decay.csv", "--power-kw", "0.036", "--volume-l", "0.25", "--oxidant-conc-mm", "1.0", "--oxidant-molar-mass", "307.38", "--oxidant-kwh-per-kg", "4.2", "--output", f"{WS}/outputs/aop_eeo.json"])
```

---

## Counter-Examples & Desk-Reject Traps (Bad vs Good)

### Trap 1: Spurious $R^2 = 0.999$ from Linearized Ho Pseudo-Second-Order Plot
- **Bad (*ES&T* / *Water Research* Desk-Reject)**: Plotting $t / q_t$ vs $t$, obtaining $R^2 = 0.9994$, and concluding "chemisorption is the rate-limiting step because linearized PSO fits best."
- **Good**: Fitting nonlinear `PFO`, `PSO`, and `Elovich` directly on $(t, q_t)$ via `env_kinetics_isotherm.py`, comparing RMSE and AICc, and corroborating chemisorption with spectroscopic evidence (FTIR/XPS/EXAFS or isosteric heat) rather than empirical rate-law exponents alone.

### Trap 2: Claiming "100% Singlet Oxygen ($^1\text{O}_2$) Non-Radical Pathway" from Furfuryl Alcohol (FFA) Quenching Alone
- **Bad**: Observing `92%` inhibition upon adding `50 mM` FFA or L-histidine in a Co-catalyst/PMS system and concluding $^1\text{O}_2$ dominates, ignoring that FFA nucleophilicly depletes PMS directly within seconds.
- **Good**: Measuring residual PMS concentration `[PMS]_t` in the presence of scavengers, verifying rate acceleration in $\text{D}_2\text{O}$ vs $\text{H}_2\text{O}$ (accounting for solvent viscosity/solubility), quantifying `TEMP-1O2` spin adducts against a calibrated standard, and testing electron-transfer currents via electrochemical chronopotentiometry.

### Trap 3: Dimensional Equilibrium Constant in $\Delta G^\circ = -RT\ln K_L$
- **Bad**: Substituting $K_L = 0.12\text{ L/mg}$ directly into $\Delta G^\circ = -RT\ln(0.12) = +5.25\text{ kJ/mol}$ and concluding adsorption is non-spontaneous ($\Delta G^\circ > 0$), when changing units to $\text{L/g}$ ($K_L = 120$) flips the sign to $-11.87\text{ kJ/mol}$!
- **Good**: Passing `--molar-mass-g-mol` to `env_kinetics_isotherm.py` to convert $K_L$ into dimensionless standard-state $K^\circ$ ($1\text{ mol/L}$) before computing $\Delta G^\circ$, $\Delta H^\circ$, and $\Delta S^\circ$.

### Trap 4: Reporting "99% Degradation" Without TOC, Leaching, or $C_0$/Dosage Context
- **Bad**: Claiming `"Our Co3O4 catalyst achieves 99.2% antibiotic degradation in 20 min, proving green water purification"` in ultrapure water with unmeasured $\text{Co}^{2+}$ leaching and zero TOC data.
- **Good**: Reporting $C_0$, catalyst/PMS dosage, TOC mineralization (`64.2%`), ICP-MS leached $\text{Co}^{2+}$ (`18.4 μg/L`, verified below `GB 3838-2002` `1.0 mg/L` limit via `lookup_standard_clause`), $\text{EE/O}_{\text{total}}$, and retention of activity in real river water and WWTP secondary effluent.

---

## Templates & Pre-Submission Audit

- Copy standardized QA/QC, nonlinear kinetics/isotherm, AOP mineralization + $\text{EE/O}$, real-matrix interference, and `@standard` BibTeX templates from [assets/env_qaqc_and_kinetics_templates.md](assets/env_qaqc_and_kinetics_templates.md).
- Complete the full environmental audit in [references/env_qaqc_and_modeling.md](references/env_qaqc_and_modeling.md) before submission or peer review.
