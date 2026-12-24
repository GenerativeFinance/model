"""Who owns what in the product's TypeScript code, read at the pinned commit.

`tests/integration/test_product_ownership.py` checks each path and marker against a real clone.
"""

from __future__ import annotations

from dataclasses import dataclass

from gefi_model.paths import covers

PRODUCT_REPO = "GenerativeFinance/gefi"
PRODUCT_PIN = "a81d26931d59006789e1157a0260df00c39da205"


@dataclass(frozen=True)
class Area:
    name: str
    paths: tuple[str, ...]
    authority: str
    """What this code decides."""
    not_authority: str
    """What it must not be taken to prove."""
    markers: tuple[tuple[str, str], ...] = ()
    """(path, text) pairs that show the claim at the pin."""


_API = "platform/apps/api/src"
_WEB = "platform/apps/web/src"

AREAS: tuple[Area, ...] = (
    Area(
        "tenant-isolation",
        ("platform/packages/db/src/row-level-security.ts", f"{_API}/domain-access.ts"),
        "Tenant scope of stored rows: row-level security, and one repository transaction per organization",
        "Role or project permission",
        (
            ("platform/packages/db/src/row-level-security.ts", "gefi_tenant_isolation"),
            (f"{_API}/domain-access.ts", "repository.transaction(organizationId"),
        ),
    ),
    Area(
        "authorization",
        (f"{_API}/authorization.ts", f"{_API}/browser-sessions.ts", f"{_API}/identity-issuers.json"),
        "Verified subject, current membership and the central route allowlist",
        "Ownership of an individual row",
        (
            (f"{_API}/authorization.ts", "export function authorizeRoute("),
            (f"{_API}/authorization.ts", "export function currentPrincipal("),
        ),
    ),
    Area(
        "billing",
        (
            f"{_API}/billing.ts",
            f"{_API}/billing-reconcile.ts",
            f"{_API}/billing-evidence.ts",
            f"{_API}/billing-signature.ts",
            f"{_API}/stripe-checkout.ts",
        ),
        "Checkout operations, provider observations, settlement and the resulting entitlement",
        "Anything a provider has not confirmed",
        (
            (f"{_API}/billing-reconcile.ts", "export function entitlementOf("),
            (f"{_API}/billing.ts", "/v1/billing/webhook"),
        ),
    ),
    Area(
        "marketplace-ui",
        (f"{_WEB}/app/(workspace)/marketplace", f"{_WEB}/lib/m8/marketplace.ts", f"{_WEB}/components/m8"),
        "Demo screens and what they say. Billing and payouts are held",
        "Any entitlement, charge or permission",
        ((f"{_WEB}/app/(workspace)/marketplace/billing/page.tsx", "Billing, subscriptions and payouts (held)"),),
    ),
    Area(
        "web",
        ("platform/apps/web",),
        "Rendering, input handling and the calls a browser makes",
        "Authorization. A hidden or disabled control protects nothing",
    ),
    Area(
        "control-api",
        ("platform/apps/api",),
        "The only product control API: routing, validation and use cases",
        "Page wording",
        ((f"{_API}/index.ts", 'app.get("/v1/auth/me"'),),
    ),
    Area(
        "schemas",
        ("platform/packages/schemas",),
        "Runtime validation and shared wire types",
        "Stored state",
        (("platform/packages/schemas/src/domain/jobs.ts", "export const JobSpec"),),
    ),
    Area(
        "persistence",
        ("platform/packages/db",),
        "Tables, constraints, migrations and repository transactions",
        "Permission to call a route",
        (("platform/packages/db/src/schema.ts", 'pgTable("billing_ledger"'),),
    ),
    Area(
        "calculation",
        ("platform/packages/calc",),
        "Deterministic TypeScript financial calculations in integer minor units",
        "Accounting truth or an admitted model result",
        (("platform/packages/calc/src/runway.ts", "export function planRunway("),),
    ),
)


def area_for(path: str) -> Area | None:
    """The first, most specific area that covers `path`."""
    return next((area for area in AREAS if any(covers(scope, path) for scope in area.paths)), None)
