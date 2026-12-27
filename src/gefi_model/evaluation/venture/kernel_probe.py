"""Run the product's venture kernels in a separate process. Usage: kernel_probe.py <dir containing gefi_quant>"""

import json
import sys

sys.path.insert(0, sys.argv[1])
from gefi_quant.runway import plan_runway  # type: ignore[import-not-found]
from gefi_quant.startup import startup_model  # type: ignore[import-not-found]
from gefi_quant.vc_valuation import vc_valuation  # type: ignore[import-not-found]
from gefi_quant.working_capital import (  # type: ignore[import-not-found]
    forecast_working_capital,
    schedule_collections,
    working_capital_period,
)

CALLS = {"GF-M31": startup_model, "GF-M32": vc_valuation, "GF-M38": plan_runway}
CALLS |= {
    "GF-M49/period": working_capital_period,
    "GF-M49/forecast": forecast_working_capital,
    "GF-M49/collections": schedule_collections,
}
answers = []
for request in json.load(sys.stdin):
    try:
        answers.append({"value": CALLS[request["model"]](request["input"])})
    except Exception as error:  # noqa: BLE001 - a crash is an observation, not a probe failure
        answers.append({"error": getattr(error, "code", None) or f"CRASH:{type(error).__name__}"})
json.dump(answers, sys.stdout)
