"""Run the product's Python kernels in a separate process. Usage: kernel_probe.py <dir containing gefi_quant>"""

import json
import sys

sys.path.insert(0, sys.argv[1])
from gefi_quant.cash import format_money  # type: ignore[import-not-found]
from gefi_quant.runway import plan_runway  # type: ignore[import-not-found]
from gefi_quant.working_capital import (  # type: ignore[import-not-found]
    forecast_working_capital,
    ratio_days,
    schedule_collections,
    working_capital_period,
)

CALLS = {
    "runway": plan_runway,
    "working_capital": working_capital_period,
    "collections": schedule_collections,
    "forecast": forecast_working_capital,
    "ratio": lambda a: ratio_days(a["opening"], a["closing"], a["flow"], a["days"]),
    "format": lambda a: format_money(a["amountMinor"], a["currency"], a["minorDigits"], a.get("displayCurrency")),
}
answers = []
for request in json.load(sys.stdin):
    try:
        answers.append({"value": CALLS[request["op"]](request["input"])})
    except Exception as error:  # noqa: BLE001 - a crash is an observation, not a probe failure
        answers.append({"error": getattr(error, "code", None) or f"CRASH:{type(error).__name__}"})
json.dump(answers, sys.stdout)
