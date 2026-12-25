"""What each defect class means: the rule, the usual effect and a test that would show it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from gefi_model.profiles.typescript.finding import DefectClass, Layer


@dataclass(frozen=True)
class Knowledge:
    severity: Literal["critical", "high", "medium", "low"]
    layer: Layer
    principal: str
    organization: str
    rule: str
    effect: str
    arrange: str
    act: str
    expect: str


_CALLER = "A signed-in member of another organization"
_VIEWER = "A member with a read-only role"
_PROVIDER = "The payment provider, or anyone who can cause it to resend"

KNOWLEDGE: dict[DefectClass, Knowledge] = {
    DefectClass.CROSS_TENANT_ACCESS: Knowledge(
        "critical", Layer.SERVER_AUTHORIZATION, _CALLER, "The organization that owns the row",
        "A row is found by its ID and the caller's own organization together",
        "The row is found by its ID alone, so an ID from another organization would be accepted",
        "Two organizations, with a row owned by the first",
        "A member of the second asks for the first one's row by ID",
        "404, no field of the row in the reply, and no change to it",
    ),
    DefectClass.CLIENT_CONTROLLED_TENANT: Knowledge(
        "critical", Layer.SERVER_AUTHORIZATION, _CALLER, "Any organization the caller names",
        "The organization comes from the verified session, never from the request",
        "The request chooses which organization is read or changed",
        "Two organizations, each with its own rows",
        "A member of the second sends the first one's organization ID",
        "The reply covers only the caller's organization, or the request is refused",
    ),
    DefectClass.MISSING_SERVER_AUTHORIZATION: Knowledge(
        "high", Layer.SERVER_AUTHORIZATION, _VIEWER, "The member's own organization",
        "The server checks the current role before it changes anything",
        "The handler changes state without checking a role",
        "A read-only member and a row the member may see",
        "The member calls the route directly",
        "403 and unchanged state. An administrator still succeeds",
    ),
    DefectClass.UI_ONLY_AUTHORIZATION: Knowledge(
        "high", Layer.SERVER_AUTHORIZATION, _VIEWER, "The member's own organization",
        "A hidden or disabled control is a courtesy. The server enforces the same rule",
        "Only the page checks the role, so a direct request succeeds",
        "A read-only member for whom the control is disabled",
        "The member sends the request without using the page",
        "403 and unchanged state",
    ),
    DefectClass.STALE_PERMISSION: Knowledge(
        "high", Layer.SERVER_AUTHORIZATION, "A member whose role was reduced or removed",
        "The organization that removed the permission",
        "The current membership decides, not a copy made at sign-in",
        "A permission removed after sign-in keeps working",
        "An administrator signs in, and the role is then reduced",
        "The same session repeats the protected action",
        "403 on the first request after the change",
    ),
    DefectClass.UNCHECKED_TRANSITION: Knowledge(
        "high", Layer.PERSISTENCE, "Any caller of the operation", "The organization that owns the record",
        "A state changes only along an allowed transition from the current state",
        "The new state is written without looking at the current one",
        "A record already in a final state",
        "The operation asks for an earlier or unrelated state",
        "409 and an unchanged record",
    ),
    DefectClass.DUPLICATE_SETTLEMENT: Knowledge(
        "critical", Layer.PERSISTENCE, _PROVIDER, "The organization that is paid or charged",
        "One provider event has at most one financial effect",
        "The same event delivered twice is recorded twice",
        "One settlement event",
        "The event is delivered twice, and once more under a new delivery ID",
        "One ledger entry, and each delivery is acknowledged",
    ),
    DefectClass.UNSTABLE_IDEMPOTENCY_KEY: Knowledge(
        "high", Layer.PERSISTENCE, "A customer who retries after a lost reply", "The customer's organization",
        "A retry of one operation sends the same key",
        "Each attempt has a new key, so the provider treats a retry as another purchase",
        "A provider that accepts the request and then drops the reply",
        "The operation is retried",
        "Both attempts carry one key, and there is one charge",
    ),
    DefectClass.UNORDERED_EVENT: Knowledge(
        "high", Layer.PERSISTENCE, _PROVIDER, "The subscribed organization",
        "An event older than the last one applied changes nothing",
        "A late event overwrites a newer state",
        "A newer event that has already been applied",
        "An older event arrives",
        "The newer state remains, and the late event is acknowledged",
    ),
    DefectClass.INCOMPLETE_ENTITLEMENT_CHECK: Knowledge(
        "high", Layer.SERVER_AUTHORIZATION, "A customer whose access ended", "The seller",
        "Access needs an entitlement that is active and not expired now",
        "An entitlement that was revoked or has expired still gives access",
        "One active, one revoked and one expired entitlement",
        "Each owner uses the paid feature",
        "Only the active one succeeds",
    ),
    DefectClass.DISPLAY_STATUS_AS_SETTLEMENT: Knowledge(
        "medium", Layer.UI_VISIBILITY, "Anyone who reads the page", "The organization that is owed the money",
        "The page says paid only when a settlement is recorded",
        "A finished checkout is shown as a payment",
        "A completed checkout with no settlement, and one with a settlement",
        "Both pages are rendered",
        "Only the settled one says paid",
    ),
    DefectClass.CONTRACT_MISMATCH: Knowledge(
        "medium", Layer.SCHEMA, "Anyone who uses the page", "The user's own organization",
        "The page sends exactly the fields that the API accepts",
        "The page sends a field that the API does not accept",
        "The body that the page builds",
        "The body is sent to the real handler",
        "The handler accepts it, and still refuses an unknown field",
    ),
    DefectClass.BINARY_FLOAT_MONEY: Knowledge(
        "medium", Layer.CALCULATION, "Anyone, without intent", "The parties to the calculation",
        "Money is held in integer minor units and rounded by one stated rule",
        "Money passes through binary floating point, so a cent can appear or vanish",
        "Amounts at a rounding boundary and above 2^53 minor units",
        "The calculation runs on each",
        "Exact results, and parts that add up to the whole",
    ),
}  # fmt: skip
