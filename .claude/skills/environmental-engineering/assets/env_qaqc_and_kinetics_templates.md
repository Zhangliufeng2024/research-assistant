# Environmental Engineering Manuscript Templates

Standardized QA/QC, nonlinear process modeling, mass/energy balance, real-matrix interference, and non-DOI regulatory BibTeX templates for *Environmental Science & Technology (ES&T)*, *Water Research*, *Applied Catalysis B*, *Journal of Hazardous Materials*, and 《中国环境科学》 / 《环境科学学报》.

---

## 1. Analytical Instrument & QA/QC Disclosure Table

Always report method detection/quantification limits, spike recoveries, internal standards, and instantaneous reaction quenchers.

| Analyte | Instrument & Column / Mode | Linear Range | Calibration $R^2$ | LOD | LOQ | Matrix Spike Recovery (%, $n=3$) | Intra-Day RSD (%) | Sampling Filter & Quencher |
| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | --- |
| [Carbamazepine] | [UPLC-MS/MS, BEH C18, ESI+ MRM `237.1 -> 194.1`] | [`0.5–500 μg/L`] | [0.9994] | [`0.08 μg/L`] | [`0.25 μg/L`] | [96.4 ± 3.8] | [2.9] | [`0.22 μm` PTFE + `10 mM` $\text{NaNO}_2$] |
| [TOC / DOC] | [Shimadzu TOC-L CPH, NPOC] | [`0.5–100 mg/L`] | [0.9991] | [`0.15 mg/L`] | [`0.50 mg/L`] | [98.1 ± 2.1] | [2.2] | [`0.45 μm` PES, quencher-free immediate run] |
| [Leached $\text{Co}^{2+}$] | [ICP-MS, He KED mode] | [`0.1–200 μg/L`] | [0.9998] | [`0.03 μg/L`] | [`0.10 μg/L`] | [101.2 ± 2.6] | [1.8] | [`0.22 μm` PES + `2%` $\text{HNO}_3$] |

> **Replicate Policy**: All batch and continuous experiments were conducted in **independent reactor triplicates** ($n = 3$, reported as `mean ± SD`), distinct from analytical injection replicates.

---

## 2. Nonlinear Adsorption Kinetics & Isotherm Model Selection Table

Generated deterministically via `env_kinetics_isotherm.py` (`scipy.optimize.curve_fit`). Never substitute linearized `t/q_t vs t` or Scatchard `1/q_e vs 1/C_e` regressions.

### A. Nonlinear Kinetic Models ($C_0 = [50]\text{ mg/L}$, Dosage $= [0.40]\text{ g/L}$, $\text{pH}_{\text{init/eq}} = [7.0 / 6.8]$, $T = [298.15]\text{ K}$)

| Model (Nonlinear Form) | Fitted Parameters (Estimate ± SE) | $R^2$ | $R^2_{\text{adj}}$ | RMSE ($\text{mg/g}$) | Reduced $\chi^2$ | AICc | $\Delta\text{AICc}$ |
| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: |
| Pseudo-First-Order: $q_t = q_e(1 - e^{-k_1 t})$ | $q_e = [112.4 \pm 2.8]\text{ mg/g}$, $k_1 = [0.048 \pm 0.004]\text{ min}^{-1}$ | [0.9762] | [0.9732] | [4.85] | [0.38] | [36.4] | [14.2] |
| **Pseudo-Second-Order**: $q_t = \frac{q_e^2 k_2 t}{1 + q_e k_2 t}$ | $q_e = [124.6 \pm 1.5]\text{ mg/g}$, $k_2 = [5.12 \pm 0.31]\times 10^{-4}\text{ g mg}^{-1}\text{min}^{-1}$ | **[0.9954]** | **[0.9948]** | **[2.13]** | **[0.08]** | **[22.2]** | **0.0** |
| Elovich: $q_t = \frac{1}{\beta}\ln(1 + \alpha\beta t)$ | $\alpha = [18.4 \pm 2.1]\text{ mg g}^{-1}\text{min}^{-1}$, $\beta = [0.046 \pm 0.003]\text{ g/mg}$ | [0.9881] | [0.9864] | [3.41] | [0.19] | [29.8] | [7.6] |

### B. Nonlinear Isotherm Models ($\text{pH}_{\text{eq}} = [6.8 \pm 0.1]$, $T = [298.15]\text{ K}$, Contact Time $= [24]\text{ h}$)

| Model (Nonlinear Form) | Fitted Parameters (Estimate ± SE) | Separation / Heterogeneity | $R^2_{\text{adj}}$ | RMSE ($\text{mg/g}$) | AICc | $\Delta\text{AICc}$ |
| --- | --- | :---: | :---: | :---: | :---: | :---: |
| Langmuir: $q_e = \frac{q_{\max} K_L C_e}{1 + K_L C_e}$ | $q_{\max} = [186.5 \pm 4.2]\text{ mg/g}$, $K_L = [0.084 \pm 0.007]\text{ L/mg}$ | $R_L \in [0.056, 0.543]$ | [0.9912] | [4.12] | [28.5] | [3.1] |
| Freundlich: $q_e = K_F C_e^{1/n}$ | $K_F = [38.2 \pm 2.9]$, $1/n = [0.342 \pm 0.021]$ | $1/n < 1$ (favorable) | [0.9745] | [7.04] | [37.9] | [12.5] |
| **Sips**: $q_e = \frac{q_{\max}(K_S C_e)^{m_S}}{1 + (K_S C_e)^{m_S}}$ | $q_{\max} = [198.0 \pm 5.1]\text{ mg/g}$, $K_S = [0.076 \pm 0.006]\text{ L/mg}$, $m_S = [0.86 \pm 0.04]$ | $m_S = [0.86]$ | **[0.9958]** | **[2.76]** | **[25.4]** | **0.0** |

---

## 3. AOP Degradation, Mineralization, Leaching & IUPAC $\text{EE/O}$ Table

Always pair parent-pollutant removal with mineralization (TOC), active-metal leaching vs discharge/drinking limits, and energy efficiency ($\text{EE/O}$).

| Process / Control | $k_{\text{obs}}$ ($\text{min}^{-1}$) | Parent Removal (%, $[30]\text{ min}$) | TOC Mineralization (%, $[30]\text{ min}$) | Oxidant Utilization (%) | Leached Metal ($\mu\text{g/L}$) vs Standard Limit | $\text{EE/O}_{\text{elec}}$ ($\text{kWh m}^{-3}\text{order}^{-1}$) | $\text{EE/O}_{\text{total}}$ ($\text{kWh m}^{-3}\text{order}^{-1}$) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Adsorption Only (Dark / No Oxidant) | [0.0021 ± 0.0003] | [6.4 ± 0.8] | [5.9 ± 0.7] | — | [`< LOD`] | — | — |
| Oxidant Only (No Catalyst) | [0.0045 ± 0.0004] | [12.6 ± 1.1] | [3.2 ± 0.5] | [8.4] | — | — | [14.8] |
| **Catalyst + Oxidant + UV (Target)** | **[0.1420 ± 0.0065]** | **[98.6 ± 0.4]** | **[64.2 ± 2.3]** | **[76.5]** | **[`18.4 ± 1.9` (`< GB 3838` `1000 μg/L`)]** | **[1.35]** | **[1.82]** |

---

## 4. Real-Matrix Water / Flue-Gas Interference Validation Table

| Matrix Type | pH | Conductivity ($\mu\text{S/cm}$) | DOC / TOC ($\text{mg C/L}$) | Major Co-existing Ions ($\text{Cl}^- / \text{HCO}_3^- / \text{SO}_4^{2-}$, $\text{mg/L}$) | $k_{\text{obs}}$ ($\text{min}^{-1}$) | Removal at $[30]\text{ min}$ (%) | Relative Efficiency vs Ultrapure (%) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Ultrapure Water (`18.2 MΩ·cm`) | [7.0] | [1.2] | [`< 0.15`] | — | [0.142 ± 0.006] | [98.6 ± 0.4] | 100.0% |
| River Surface Water | [7.6] | [342] | [4.8] | `[24.5 / 118.0 / 36.2]` | [0.098 ± 0.005] | [94.7 ± 0.9] | [69.0% ($k_{\text{obs}}$)] |
| Secondary WWTP Effluent | [7.4] | [890] | [9.6] | `[112.0 / 185.0 / 74.0]` | [0.071 ± 0.004] | [88.1 ± 1.4] | [50.0% ($k_{\text{obs}}$)] |

---

## 5. Non-DOI Environmental Standards BibTeX Templates (`[S]`)

Environmental quality standards, discharge standards, and `HJ` / `EPA` monitoring methods naturally have **no DOI**. Always verify limits via `lookup_standard_clause` (when imported into Project Sources), populate `standard_number`, and omit `doi`.

```bibtex
@standard{gb3838_2002,
  title           = {地表水环境质量标准},
  author          = {{国家环境保护总局} and {国家质量监督检验检疫总局}},
  standard_number = {GB 3838-2002},
  publisher       = {中国环境科学出版社},
  address         = {北京},
  year            = {2002}
}

@standard{gb18918_2002,
  title           = {城镇污水处理厂污染物排放标准},
  author          = {{国家环境保护总局} and {国家质量监督检验检疫总局}},
  standard_number = {GB 18918-2002},
  publisher       = {中国环境科学出版社},
  address         = {北京},
  year            = {2002}
}

@standard{gb3095_2012,
  title           = {环境空气质量标准},
  author          = {{中华人民共和国环境保护部} and {国家质量监督检验检疫总局}},
  standard_number = {GB 3095-2012},
  publisher       = {中国环境科学出版社},
  address         = {北京},
  year            = {2012}
}

@standard{epa_method_1311,
  title           = {Method 1311: Toxicity Characteristic Leaching Procedure (TCLP)},
  author          = {{United States Environmental Protection Agency}},
  standard_number = {EPA SW-846 Method 1311},
  publisher       = {US EPA},
  address         = {Washington, DC},
  year            = {1992}
}
```
