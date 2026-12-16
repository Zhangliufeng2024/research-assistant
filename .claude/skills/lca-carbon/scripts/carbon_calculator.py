#!/usr/bin/env python3
"""Carbon Footprint Calculator.

Calculate carbon emissions for materials, energy, and transport using
externalized emission factors (default: ``assets/emission_factors.json``).

Usage:
    python carbon_calculator.py --material concrete_c30 --quantity 100 --unit m3
    python carbon_calculator.py --energy electricity --quantity 5000 --region china
    python carbon_calculator.py --transport truck_heavy --mass 100 --distance 500
    python carbon_calculator.py --input project_data.json --output results.json
    python carbon_calculator.py --factors-file custom_factors.json --list
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# Fix Windows console encoding for emoji/non-ASCII characters
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DEFAULT_FACTORS_PATH = Path(__file__).resolve().parent.parent / "assets" / "emission_factors.json"
REQUIRED_SECTIONS = ("materials", "energy", "transport")


def load_emission_factors(factors_file: str | Path | None = None) -> dict[str, Any]:
    """Load emission factor database from JSON (defaults to assets/emission_factors.json)."""
    path = Path(factors_file) if factors_file is not None else DEFAULT_FACTORS_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Emission factors file not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Emission factors file must contain a JSON object: {path}")
    for section in REQUIRED_SECTIONS:
        if section not in data or not isinstance(data[section], dict):
            raise ValueError(f"Emission factors file missing required '{section}' mapping: {path}")
    return data


_DEFAULT_DB = load_emission_factors()
EMISSION_FACTORS: dict[str, dict[str, dict[str, Any]]] = {
    section: _DEFAULT_DB[section] for section in REQUIRED_SECTIONS
}
GWP: dict[str, float] = {
    gas: (float(entry["factor"]) if isinstance(entry, dict) else float(entry))
    for gas, entry in _DEFAULT_DB.get("gwp", {}).items()
}


def calculate_material_emissions(
    material: str,
    quantity_kg: float,
    factors: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Calculate emissions from material consumption."""
    db = factors if factors is not None else EMISSION_FACTORS
    materials = db.get("materials", {})
    mat_key = material.lower().replace(" ", "_").replace("-", "_")
    if mat_key not in materials:
        available = ", ".join(materials.keys())
        raise ValueError(f"Unknown material '{material}'. Available: {available}")

    factor_data = materials[mat_key]
    emissions_kg = quantity_kg * factor_data["factor"]

    result: dict[str, Any] = {
        "material": material,
        "quantity_kg": quantity_kg,
        "emission_factor": factor_data["factor"],
        "factor_unit": factor_data["unit"],
        "source": factor_data["source"],
        "emissions_kg_CO2eq": round(emissions_kg, 2),
        "emissions_t_CO2eq": round(emissions_kg / 1000, 4),
    }
    if "year" in factor_data:
        result["year"] = factor_data["year"]
    if "uncertainty" in factor_data:
        result["uncertainty"] = factor_data["uncertainty"]
    return result


def calculate_energy_emissions(
    energy_type: str,
    quantity: float,
    region: str = "china",
    factors: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Calculate emissions from energy consumption."""
    db = factors if factors is not None else EMISSION_FACTORS
    energy_map = db.get("energy", {})
    key = energy_type.lower().replace(" ", "_")
    if key in energy_map:
        factor_data = energy_map[key]
    elif key == "electricity":
        region_key = f"electricity_{region.lower()}"
        if region_key in energy_map:
            factor_data = energy_map[region_key]
        elif "electricity_global" in energy_map:
            factor_data = energy_map["electricity_global"]
        else:
            available = ", ".join(energy_map.keys())
            raise ValueError(f"Unknown electricity region '{region}'. Available: {available}")
    else:
        available = ", ".join(energy_map.keys())
        raise ValueError(f"Unknown energy type '{energy_type}'. Available: {available}")

    emissions_kg = quantity * factor_data["factor"]

    result: dict[str, Any] = {
        "energy_type": energy_type,
        "quantity": quantity,
        "region": region,
        "emission_factor": factor_data["factor"],
        "factor_unit": factor_data["unit"],
        "source": factor_data["source"],
        "emissions_kg_CO2eq": round(emissions_kg, 2),
        "emissions_t_CO2eq": round(emissions_kg / 1000, 4),
    }
    if "year" in factor_data:
        result["year"] = factor_data["year"]
    if "uncertainty" in factor_data:
        result["uncertainty"] = factor_data["uncertainty"]
    return result


def calculate_transport_emissions(
    transport_mode: str,
    mass_tonnes: float,
    distance_km: float,
    factors: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Calculate emissions from transportation."""
    db = factors if factors is not None else EMISSION_FACTORS
    transport_map = db.get("transport", {})
    mode_key = transport_mode.lower().replace(" ", "_").replace("-", "_")
    if mode_key not in transport_map:
        available = ", ".join(transport_map.keys())
        raise ValueError(f"Unknown transport mode '{transport_mode}'. Available: {available}")

    factor_data = transport_map[mode_key]
    tonne_km = mass_tonnes * distance_km
    emissions_kg = tonne_km * factor_data["factor"]

    result: dict[str, Any] = {
        "transport_mode": transport_mode,
        "mass_tonnes": mass_tonnes,
        "distance_km": distance_km,
        "tonne_km": round(tonne_km, 2),
        "emission_factor": factor_data["factor"],
        "factor_unit": factor_data["unit"],
        "source": factor_data["source"],
        "emissions_kg_CO2eq": round(emissions_kg, 2),
        "emissions_t_CO2eq": round(emissions_kg / 1000, 4),
    }
    if "year" in factor_data:
        result["year"] = factor_data["year"]
    if "uncertainty" in factor_data:
        result["uncertainty"] = factor_data["uncertainty"]
    return result


def calculate_project_emissions(
    project_data: dict[str, Any],
    factors: dict[str, Any] | None = None,
    strict: bool = True,
) -> dict[str, Any]:
    """Calculate total project emissions from JSON input.

    Raises ValueError when unknown emission factors are encountered unless strict=False.
    """
    results: dict[str, Any] = {
        "project_name": project_data.get("name", "Unnamed Project"),
        "categories": [],
        "total_emissions_kg_CO2eq": 0.0,
        "total_emissions_t_CO2eq": 0.0,
    }
    unknown_factors: list[dict[str, str]] = []

    specs = [
        (
            "materials",
            project_data.get("materials", []),
            lambda item: item["name"],
            lambda item: calculate_material_emissions(
                item["name"], item["quantity_kg"], factors=factors
            ),
        ),
        (
            "energy",
            project_data.get("energy", []),
            lambda item: item["type"],
            lambda item: calculate_energy_emissions(
                item["type"], item["quantity"], item.get("region", "china"), factors=factors
            ),
        ),
        (
            "transport",
            project_data.get("transport", []),
            lambda item: item["mode"],
            lambda item: calculate_transport_emissions(
                item["mode"], item["mass_tonnes"], item["distance_km"], factors=factors
            ),
        ),
    ]

    for category, items, get_name, calc_fn in specs:
        for item in items:
            try:
                result = calc_fn(item)
            except ValueError as exc:
                unknown_factors.append(
                    {"category": category, "name": str(get_name(item)), "error": str(exc)}
                )
                continue
            result["category"] = category
            results["categories"].append(result)
            results["total_emissions_kg_CO2eq"] += result["emissions_kg_CO2eq"]

    if unknown_factors:
        if strict:
            unknown_names = ", ".join(f"{u['category']}:{u['name']}" for u in unknown_factors)
            raise ValueError(f"Unknown emission factor(s) in project: {unknown_names}")
        results["unknown_factors"] = unknown_factors

    results["total_emissions_kg_CO2eq"] = round(results["total_emissions_kg_CO2eq"], 2)
    results["total_emissions_t_CO2eq"] = round(results["total_emissions_kg_CO2eq"] / 1000, 4)

    return results


def calculate_lcoe(
    capex: float,
    opex_annual: float | list[float],
    fuel_cost_annual: float | list[float],
    annual_production: float | list[float],
    lifetime: int,
    discount_rate: float = 0.06,
) -> float:
    """Calculate Levelized Cost of Energy (LCOE).

    Parameters:
    - capex: Capital expenditure (total, year 0)
    - opex_annual: Annual operating expenditure (list or constant)
    - fuel_cost_annual: Annual fuel cost (list or constant, 0 for renewables)
    - annual_production: Annual energy production in kWh (list or constant)
    - lifetime: Project lifetime in years
    - discount_rate: Discount rate (default 6%)

    Returns:
    - LCOE in currency/kWh
    """
    for name, series in (
        ("opex_annual", opex_annual),
        ("fuel_cost_annual", fuel_cost_annual),
        ("annual_production", annual_production),
    ):
        if isinstance(series, list) and len(series) < lifetime:
            raise ValueError(
                f"{name} length ({len(series)}) must be >= lifetime ({lifetime})"
            )

    total_cost = 0.0
    total_energy = 0.0

    for t in range(lifetime + 1):
        discount_factor = (1 + discount_rate) ** t

        if t == 0:
            total_cost += capex / discount_factor
        else:
            opex = opex_annual[t - 1] if isinstance(opex_annual, list) else opex_annual
            fuel = fuel_cost_annual[t - 1] if isinstance(fuel_cost_annual, list) else fuel_cost_annual
            total_cost += (opex + fuel) / discount_factor

            prod = annual_production[t - 1] if isinstance(annual_production, list) else annual_production
            total_energy += prod / discount_factor

    return total_cost / total_energy if total_energy > 0 else float("inf")


def calculate_building_carbon_intensity(
    eui_kwh: float,
    grid_intensity_gco2_kwh: float,
    floor_area_m2: float,
) -> float:
    """Calculate building operational carbon intensity (kgCO2e/m2/yr)."""
    _ = floor_area_m2
    return eui_kwh * grid_intensity_gco2_kwh / 1000


def calculate_energy_balance(
    solar_gains: float,
    internal_gains: float,
    heating_input: float,
    cooling_input: float,
    transmission_losses: float,
    infiltration_losses: float,
    ventilation_losses: float,
    dhw: float,
) -> dict[str, Any]:
    """Calculate building thermal energy balance.

    Heat gains/inputs (solar, internal, heating) enter the thermal zone;
    heat losses and cooling extraction (cooling_input) leave the thermal zone.
    """
    total_input = solar_gains + internal_gains + heating_input
    total_output = (
        transmission_losses
        + infiltration_losses
        + ventilation_losses
        + dhw
        + cooling_input
    )
    storage = total_input - total_output
    scale = max(abs(total_input), abs(total_output))

    return {
        "inputs": {
            "solar_gains": solar_gains,
            "internal_gains": internal_gains,
            "heating_input": heating_input,
            "total": total_input,
        },
        "outputs": {
            "transmission_losses": transmission_losses,
            "infiltration_losses": infiltration_losses,
            "ventilation_losses": ventilation_losses,
            "dhw": dhw,
            "cooling_input": cooling_input,
            "total": total_output,
        },
        "net_storage": storage,
        "balance_check": abs(storage) <= scale * 0.01 if scale > 0 else storage == 0,
    }


def list_emission_factors(factors: dict[str, Any] | None = None) -> None:
    """List all available emission factors."""
    db = factors if factors is not None else EMISSION_FACTORS
    print("\n=== AVAILABLE EMISSION FACTORS ===\n")
    for category in REQUIRED_SECTIONS:
        cat_factors = db.get(category, {})
        print(f"\n{category.upper()}:")
        for name, data in cat_factors.items():
            meta = f"{data['source']}"
            if "year" in data:
                meta += f", {data['year']}"
            if "uncertainty" in data:
                meta += f", {data['uncertainty']}"
            print(f"  {name}: {data['factor']} {data['unit']} ({meta})")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Carbon Footprint Calculator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --material concrete_c30 --quantity 100 --unit m3
  %(prog)s --energy electricity --quantity 5000 --region china
  %(prog)s --transport truck_heavy --mass 100 --distance 500
  %(prog)s --input project_data.json --output results.json
  %(prog)s --factors-file custom_factors.json --list
        """,
    )

    parser.add_argument("--material", type=str, help="Material type")
    parser.add_argument("--energy", type=str, help="Energy type")
    parser.add_argument("--transport", type=str, help="Transport mode")
    parser.add_argument("--quantity", type=float, help="Quantity (kg for materials, kWh/m3/L for energy)")
    parser.add_argument("--mass", type=float, help="Mass in tonnes (for transport)")
    parser.add_argument("--distance", type=float, help="Distance in km (for transport)")
    parser.add_argument("--unit", type=str, default="kg", help="Unit for material quantity (kg, m3, t)")
    parser.add_argument("--density", type=float, default=None, help="Material density in kg/m3 (required with --unit m3 if unknown)")
    parser.add_argument("--region", type=str, default="china", help="Region for electricity emission factor")
    parser.add_argument("--input", type=str, help="JSON input file with project data")
    parser.add_argument("--output", type=str, help="JSON output file for results")
    parser.add_argument(
        "--factors-file",
        type=str,
        default=None,
        help="Path to custom emission factors JSON file (defaults to assets/emission_factors.json)",
    )
    parser.add_argument("--list", action="store_true", help="List all emission factors")
    parser.add_argument(
        "--non-strict",
        "--allow-unknown",
        dest="non_strict",
        action="store_true",
        help="Warn and record unknown_factors instead of failing on unknown factors in --input mode",
    )

    args = parser.parse_args()

    try:
        factors = load_emission_factors(args.factors_file) if args.factors_file else EMISSION_FACTORS
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error loading emission factors: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.list:
        list_emission_factors(factors=factors)
        return

    if args.input:
        with open(args.input, encoding="utf-8") as f:
            project_data = json.load(f)
        try:
            results = calculate_project_emissions(
                project_data, factors=factors, strict=not args.non_strict
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        if results.get("unknown_factors"):
            unknown_list = ", ".join(u["name"] for u in results["unknown_factors"])
            print(f"WARNING: Unknown emission factors skipped: {unknown_list}", file=sys.stderr)
        if args.output:
            with open(args.output, "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2)
            print(f"Results saved to {args.output}")
        else:
            print(json.dumps(results, indent=2))
        return

    if args.material:
        if args.quantity is None:
            print("Error: --quantity required for material calculation", file=sys.stderr)
            sys.exit(1)
        quantity = args.quantity
        if args.unit == "m3":
            mat_key = args.material.lower().replace(" ", "_").replace("-", "_")
            mat_info = factors.get("materials", {}).get(mat_key, {})
            density = args.density if args.density is not None else mat_info.get("density")
            if density is None:
                print(
                    f"Error: --density (kg/m3) is required when --unit m3 is used for '{args.material}'",
                    file=sys.stderr,
                )
                sys.exit(1)
            quantity = args.quantity * density
            print(f"Converted {args.quantity} m3 x {density} kg/m3 = {quantity} kg")
        elif args.unit == "t":
            quantity = args.quantity * 1000

        try:
            result = calculate_material_emissions(args.material, quantity, factors=factors)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(result, indent=2))

    elif args.energy:
        if args.quantity is None:
            print("Error: --quantity required for energy calculation", file=sys.stderr)
            sys.exit(1)
        try:
            result = calculate_energy_emissions(args.energy, args.quantity, args.region, factors=factors)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(result, indent=2))

    elif args.transport:
        if args.mass is None or args.distance is None:
            print("Error: --mass (tonnes) and --distance (km) required for transport calculation", file=sys.stderr)
            sys.exit(1)
        try:
            result = calculate_transport_emissions(args.transport, args.mass, args.distance, factors=factors)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(result, indent=2))

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
