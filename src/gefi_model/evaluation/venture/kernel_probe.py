"""Run the product's kernels in a separate process. Usage: kernel_probe.py <dir containing gefi_quant>"""

import json
import sys
from importlib import import_module

sys.path.insert(0, sys.argv[1])
CALLS = {
    "GF-M31": ("startup", "startup_model"),
    "GF-M32": ("vc_valuation", "vc_valuation"),
    "GF-M38": ("runway", "plan_runway"),
    "GF-M49/period": ("working_capital", "working_capital_period"),
    "GF-M49/forecast": ("working_capital", "forecast_working_capital"),
    "GF-M49/collections": ("working_capital", "schedule_collections"),
    "GF-M47/lease-or-buy": ("lease_buy", "lease_vs_buy"),
    "GF-M19/liquidation": ("liquidation", "liquidation"),
    "GF-M02/portfolio": ("portfolio_optimiser", "portfolio_optimiser"),
    "GF-M81/expected-loss": ("ecl", "ecl"),
    "GF-M48/schedule": ("debt", "debt_schedule"),
    "GF-M79/comparison": ("scenario_comparison", "scenario_comparison"),
    "GF-M04/snapshot": ("yield_curve", "curve_snapshot"),
}
answers = []
for request in json.load(sys.stdin):
    module, function = CALLS[request["model"]]
    kernel = getattr(import_module(f"gefi_quant.{module}"), function)
    try:
        answers.append({"value": kernel(request["input"])})
    except Exception as error:  # noqa: BLE001 - a crash is an observation, not a probe failure
        answers.append({"error": getattr(error, "code", None) or f"CRASH:{type(error).__name__}"})
json.dump(answers, sys.stdout)
