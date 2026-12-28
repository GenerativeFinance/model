"""An invented product in which one calculation is reached under other names, through packages, languages and files."""

from __future__ import annotations

PRICE, CURVE = "platform/packages/calc/src/price.ts", "platform/services/engine/engine/curve.py"
RUST = "platform/services/risk/src/curve.rs"
SCHEMA = "platform/packages/schemas/price.schema.json"
WEB, API = "platform/apps/web/src/", "platform/apps/api/src/"

HARD: dict[str, str | bytes | None] = {
    "platform/package.json": '{"name": "platform", "workspaces": ["packages/*", "apps/*"]}\n',
    "platform/packages/calc/package.json": '{"name": "@demo/calc", "exports": {".": "./src/index.ts"}}\n',
    PRICE: """export function price(rate: number): number {
  return 100 / (1 + rate);
}

export function spread(rate: number): number {
  return price(rate) - 1;
}

export default function yieldOf(value: number): number {
  return 100 / value - 1;
}
""",
    "platform/packages/calc/src/index.ts": 'export * from "./named.js";\n',
    "platform/packages/calc/src/named.ts": 'export { price as quote, default as yieldOf } from "./price.js";\n'
    'export { spread } from "./price.js";\n',
    "platform/packages/calc/src/quote.test.ts": """import { quote } from "./index.js";
import { test } from "vitest";

test("quote", () => {
  if (quote(0) !== 100) throw new Error("quote");
});
""",
    "platform/apps/api/package.json": '{"name": "@demo/api", "dependencies": {"@demo/calc": "*"}}\n',
    f"{API}routes.ts": """import { quote as current } from "@demo/calc";
import { Hono } from "hono";

export function routes(app: Hono): void {
  app.get("/v1/quote", async (c) => {
    return c.json({ value: current(0.1) });
  });
}
""",
    f"{API}namespace.ts": """import * as calc from "@demo/calc";

export function table(): number[] {
  return [calc.quote(0.1), calc.yieldOf(90)];
}

export function other(): number {
  return calc.spread(0.1);
}
""",
    f"{API}lazy.ts": """export async function late(): Promise<number> {
  const { quote } = await import("@demo/calc");
  return quote(0.2);
}
""",
    f"{API}engine.ts": """import schema from "../../../packages/schemas/price.schema.json";
import { spawn } from "node:child_process";

export function start(): unknown {
  return [schema, spawn("python", ["-m", "engine.worker"])];
}
""",
    SCHEMA: '{"$id": "price", "type": "object", "properties": {"rate": {"type": "number"}}}\n',
    "platform/services/engine/engine/__init__.py": "from .curve import discount as factor\n",
    CURVE: '''def discount(rate, years):
    """A discount factor."""
    return (1 + rate) ** -years


def forward(rate):
    return discount(rate, 1)
''',
    "platform/services/engine/engine/worker.py": """import importlib
import json
from pathlib import Path

from engine import factor

SCHEMA = Path("platform/packages/schemas/price.schema.json")


def run(rate):
    json.loads(SCHEMA.read_text())
    return factor(rate, 2)


def load():
    return importlib.import_module("engine.curve").forward(0.1)
""",
    "platform/services/engine/tests/test_factor.py": """from engine import factor


def test_factor():
    assert factor(0, 1) == 1
""",
    "platform/services/risk/Cargo.toml": '[package]\nname = "risk"\nversion = "0.1.0"\n',
    "platform/services/risk/src/lib.rs": "pub mod curve;\npub mod book;\npub use curve::discount as factor;\n",
    RUST: "pub fn discount(rate: f64) -> f64 {\n    1.0 / (1.0 + rate)\n}\n",
    "platform/services/risk/src/book.rs": "use crate::factor;\n\npub fn value(rate: f64) -> f64 {\n"
    "    factor(rate) * 100.0\n}\n",
    "platform/infra/Dockerfile.engine": "FROM python\nCOPY services/engine /app\n"
    'CMD ["python", "-m", "engine.worker"]\n',
}

# (what changes, file that uses it, symbol there or None for any). What a reviewer would have to look at.
USES: list[tuple[str, str, str | None]] = [
    (f"{PRICE}#price", "platform/packages/calc/src/quote.test.ts", None),
    (f"{PRICE}#price", f"{API}routes.ts", "route GET /v1/quote"),
    (f"{PRICE}#price", f"{API}namespace.ts", "table"),
    (f"{PRICE}#price", f"{API}lazy.ts", "late"),
    (f"{PRICE}#spread", f"{API}namespace.ts", "other"),
    (f"{PRICE}#yieldOf", f"{API}namespace.ts", "table"),
    (f"{CURVE}#discount", "platform/services/engine/engine/worker.py", "run"),
    (f"{CURVE}#discount", "platform/services/engine/tests/test_factor.py", None),
    (f"{CURVE}#forward", "platform/services/engine/engine/worker.py", "load"),
    (f"{RUST}#discount", "platform/services/risk/src/book.rs", "value"),
    (SCHEMA, f"{API}engine.ts", None),
    (SCHEMA, "platform/services/engine/engine/worker.py", None),
    ("platform/services/engine/engine/worker.py", f"{API}engine.ts", "start"),
]
# Pairs that share a file or a name and no use. A link between them would be wrong.
NOT_USES: list[tuple[str, str, str | None]] = [
    (f"{PRICE}#spread", f"{API}lazy.ts", "late"),
    (f"{PRICE}#yieldOf", f"{API}routes.ts", "route GET /v1/quote"),
    (f"{PRICE}#yieldOf", f"{API}namespace.ts", "other"),
    (f"{CURVE}#forward", "platform/services/engine/engine/worker.py", "run"),
    (f"{RUST}#discount", "platform/services/engine/engine/worker.py", None),
    (f"{CURVE}#discount", "platform/services/risk/src/book.rs", None),
]

# Written after the links above were repaired, and scored once before anything else changed.
FEE, TAX = "platform/packages/ledger/src/fee.ts", "platform/services/ledger/ledger/tax.py"
CRATE = "platform/services/limits/src/"
SECOND: dict[str, str | bytes | None] = {
    "platform/packages/ledger/package.json": '{"name": "@demo/ledger", "exports": {".": "./src/index.ts"}}\n',
    FEE: """function fee(amount: number): number {
  return amount * 0.01;
}

function rebate(amount: number): number {
  return amount * 0.002;
}

export class Ledger {
  post(amount: number): number {
    return amount - fee(amount);
  }
  close(): void {}
}

export { fee as charge, rebate };
""",
    "platform/packages/ledger/src/index.ts": 'export * as fees from "./fee.js";\n'
    'export { Ledger as Book } from "./fee.js";\n',
    f"{API}ledger.ts": """import { Book, fees } from "@demo/ledger";

export function post(): number {
  return new Book().post(100);
}

export function charged(): number {
  return fees.charge(100);
}
""",
    f"{API}then.ts": """export function soon(): Promise<number> {
  return import("../../../packages/ledger/src/fee.js").then((m) => m.rebate(5));
}
""",
    f"{API}migrate.ts": """import { readFileSync } from "node:fs";

export function migrate(): string {
  return readFileSync("platform/services/ledger/sql/init.sql", "utf8");
}
""",
    "platform/services/ledger/sql/init.sql": "SELECT 1;\n",
    "platform/services/ledger/ledger/__init__.py": "from .tax import *\n",
    TAX: "def levy(x):\n    return x * 0.2\n\n\ndef exempt(x):\n    return 0\n",
    "platform/services/ledger/ledger/report.py": """from ledger import tax
import ledger.tax as rules


def total(x):
    return tax.levy(x)


def free(x):
    return rules.exempt(x)


def table():
    return {"levy": tax.levy}
""",
    "platform/services/ledger/ledger/star.py": "from ledger import levy\n\n\ndef twice(x):\n    return levy(x) * 2\n",
    "platform/services/ledger/run.sh": "#!/bin/sh\npython3 -u -m ledger.report\n",
    "platform/services/limits/Cargo.toml": '[package]\nname = "limits"\nversion = "0.1.0"\n',
    f"{CRATE}lib.rs": "pub mod caps;\npub mod check;\npub mod prelude;\n",
    f"{CRATE}caps.rs": "pub fn cap(x: f64) -> f64 {\n    x.min(1.0)\n}\n\npub fn floor(x: f64) -> f64 {\n"
    "    x.max(0.0)\n}\n",
    f"{CRATE}prelude.rs": "pub use crate::caps::{cap as limit, floor};\n",
    f"{CRATE}check.rs": "use crate::prelude::{limit, floor};\nuse crate::caps;\n\npub fn both(x: f64) -> f64 {\n"
    "    limit(floor(x))\n}\n\npub fn low(x: f64) -> f64 {\n    caps::floor(x)\n}\n",
}
SECOND_USES: list[tuple[str, str, str | None]] = [
    (f"{FEE}#fee", f"{API}ledger.ts", "charged"),
    (f"{FEE}#Ledger", f"{API}ledger.ts", "post"),
    (f"{FEE}#rebate", f"{API}then.ts", "soon"),
    ("platform/services/ledger/sql/init.sql", f"{API}migrate.ts", "migrate"),
    (f"{TAX}#levy", "platform/services/ledger/ledger/report.py", "total"),
    (f"{TAX}#levy", "platform/services/ledger/ledger/report.py", "table"),
    (f"{TAX}#exempt", "platform/services/ledger/ledger/report.py", "free"),
    (f"{TAX}#levy", "platform/services/ledger/ledger/star.py", "twice"),
    ("platform/services/ledger/ledger/report.py", "platform/services/ledger/run.sh", None),
    (f"{CRATE}caps.rs#cap", f"{CRATE}check.rs", "both"),
    (f"{CRATE}caps.rs#floor", f"{CRATE}check.rs", "both"),
    (f"{CRATE}caps.rs#floor", f"{CRATE}check.rs", "low"),
]
SECOND_NOT_USES: list[tuple[str, str, str | None]] = [
    (f"{FEE}#rebate", f"{API}ledger.ts", "charged"),
    (f"{FEE}#fee", f"{API}then.ts", "soon"),
    (f"{TAX}#exempt", "platform/services/ledger/ledger/report.py", "total"),
    (f"{TAX}#exempt", "platform/services/ledger/ledger/star.py", "twice"),
    (f"{CRATE}caps.rs#cap", f"{CRATE}check.rs", "low"),
    ("platform/services/ledger/sql/init.sql", f"{API}ledger.ts", None),
]
