"""Cost per accepted engineering task, in integer microdollars.

Every input is declared by an operator or measured; there are no built-in prices. The cost of failed attempts and of
human review is included, and zero accepted tasks gives an undefined cost, never zero.
"""

from __future__ import annotations

from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, ceil_div, need_int, need_keys, seal

SCHEMA = "gefi.model.task-cost.v1"
RATES = ("hardware_microusd", "lifetime_active_seconds", "electricity_microusd_per_kwh", "review_microusd_per_hour")


def task_cost(
    *, active_us: int, energy_mj: Any, review_us: int, attempted: int, accepted: int, rates: Record
) -> Record:
    need_keys(rates, "rates", RATES)
    for name in RATES:
        need_int(rates[name], name, 1 if name == "lifetime_active_seconds" else 0)
    for name, value in (("active_us", active_us), ("review_us", review_us), ("attempted", attempted)):
        need_int(value, name)
    need_int(accepted, "accepted", 0, attempted)
    parts = {
        "hardware": ceil_div(rates["hardware_microusd"] * active_us, rates["lifetime_active_seconds"] * 10**6),
        "review": ceil_div(rates["review_microusd_per_hour"] * review_us, 3600 * 10**6),
        # 1 kWh = 3.6e9 mJ. Unmeasured energy stays unavailable instead of counting as free.
        "energy": None
        if energy_mj is None
        else ceil_div(rates["electricity_microusd_per_kwh"] * need_int(energy_mj, "energy_mj"), 3_600_000_000),
    }
    known = sum(value for value in parts.values() if value is not None)
    reasons = (["energy_unmeasured"] if energy_mj is None else []) + (["no_accepted_tasks"] if not accepted else [])
    return seal(
        {
            "schema": SCHEMA,
            "attempted": attempted,
            "accepted": accepted,
            "parts_microusd": parts,
            "total_known_microusd": known,
            "rates": dict(rates),
            "incomplete": reasons,
            "microusd_per_accepted_task": ceil_div(known, accepted) if accepted else None,
        }
    )
