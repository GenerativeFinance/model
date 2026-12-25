"""Deterministic review rules for the defect classes in Finding.v1.

Each rule is a heuristic over text. It can miss defects and raise false alarms, and it never proves a flaw. Its value
is that it is repeatable, cites exact lines and needs no model. On code by authors who had not seen the rules it found
few of the seeded defects (docs/typescript-specialist.md), so treat a hit as a place to look, and silence as nothing.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

from gefi_model.profiles.typescript.finding import DefectClass, Layer
from gefi_model.profiles.typescript.source import SourceFile, Unit, closing


@dataclass(frozen=True)
class Context:
    """Facts about the reviewed code that one file cannot show. The caller must be able to cite them."""

    central_authorization: bool = False
    """Every route passes a central role check before its handler."""
    tenant_scoped_store: bool = False
    """The store that a handler receives already holds one organization only."""


@dataclass(frozen=True)
class Hit:
    defect: DefectClass
    file: SourceFile
    offset: int
    end: int
    subject: str
    """The route or function in which it was found."""
    related: tuple[tuple[SourceFile, int, int], ...] = ()


_TENANT = r"\b(?:organi[sz]ation|tenant|org|workspace)(?:Id|ID|_id)\b"
_IDENTITY = r"\b(?:principal|actor|session|viewer|caller|member|user|me|identity|claims)\b"
_ROLE = r"(?:\b(?:\w*R|r)oles?\b|\b(?:\w*P|p)ermissions?\b)"
_GUARD = re.compile(
    r"\b(?:require|assert|authori[sz]e|ensure|check|can|may|must|has|is|allow|allowed|permit|demand|guard|verify)"
    r"[A-Za-z]*(?:Role|Roles|Admin|Owner|Permission|Permissions|Permitted|Access|Allowed|Billing|Grant|Manager|Manage)?"
    r"\s*\(",
)
_NOT_GUARDS = re.compile(r"\b(?:hasOwn|has|isArray|isFinite|isInteger|isNaN|isSafeInteger|check)\s*\($")
_MONEY = r"(?:amount|price|cost|balance|cash|fee|commission|payout|refund|subtotal|charge|revenue|gross)"
_CLIENT = r"(?:input|body|params|query|payload|data|args)"
"""Usual names for parsed client input."""
_STORE = re.compile(r"\b(?:store|state|db|tx|s)\b")
"""Usual names for the store a handler receives."""


def _spans(pattern: str | re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    return re.finditer(pattern, text)


def _call_span(unit: Unit, match: re.Match[str]) -> tuple[int, int]:
    """Offsets within the unit of a call whose opening bracket ends `match`."""
    return match.start(), closing(unit.bare, match.end() - 1)


def _checks_role(unit: Unit, files: tuple[SourceFile, ...]) -> bool:
    """True if the unit compares a role or calls something that does."""
    if re.search(
        _ROLE + r"\s*(?:!==|===|\)|\]|\.)|includes\s*\([^)]*" + _ROLE + r"|\.has\s*\([^)]*" + _ROLE, unit.bare
    ):
        return True
    for guard in _GUARD.finditer(unit.bare):
        if not _NOT_GUARDS.search(guard.group()):
            return True
    called = set(re.findall(r"\b(\w+)\s*\(", unit.bare))
    helpers = [f for file in files for f in file.functions if f.name in called and f.start != unit.start]
    return any(re.search(_ROLE, helper.bare) and "throw" in helper.bare for helper in helpers)


def _is_page(file: SourceFile) -> bool:
    """A file with no routes that builds something to look at."""
    return not file.routes and bool(
        re.search(r"\b(?:href|label|text|heading|disabled|className|title)\s*[:=]", file.bare)
    )


def _server_units(files: tuple[SourceFile, ...]) -> Iterator[Unit]:
    """Route handlers, and functions that receive a caller's identity."""
    for file in (f for f in files if not _is_page(f)):
        yield from file.routes
        for function in file.functions:
            inside_route = any(r.start <= function.start < r.end for r in file.routes)
            signature = function.bare[: function.bare.find("{") if "{" in function.bare else None]
            if not inside_route and re.search(_IDENTITY + r"\s*[:,)]", signature):
                yield function


def cross_tenant_access(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    lookups = (
        # An ID taken from a row that was already fetched (`review.artifactId`) inherits the check made on that row.
        (
            r"\.(?:find|findIndex|findLast|filter)\s*\(",
            rf"\.id\s*===\s*(?:\w+\b(?!\.)|\w+\.req\b|(?:\w+\.)?{_CLIENT}\.)"
            rf"|(?:\)|(?<![.\w])\w*[iI]d|{_CLIENT}\.\w+)\s*===\s*\w+\.id\b(?<!Id\.id)",
        ),
        (r"\.where\s*\(", r"\beq\s*\(\s*\w+\.id\b"),
    )
    for unit in _server_units(files):
        for opening, by_id in lookups:
            for match in _spans(opening, unit.bare):
                start, end = _call_span(unit, match)
                call = unit.bare[start:end]
                if not re.search(by_id, call) or re.search(_TENANT + r"|\bscoped\w*\s*\(", call):
                    continue
                line_start = unit.bare.rfind("\n", 0, start) + 1
                receiver = unit.code[line_start:start]
                if context.tenant_scoped_store and _STORE.search(receiver):
                    continue
                if _owner_checked(unit, line_start, end):
                    continue
                yield Hit(
                    DefectClass.CROSS_TENANT_ACCESS,
                    unit.file,
                    unit.start + start,
                    unit.start + end,
                    unit.name,
                )
        for match in _spans(r"\.(?:get|findById|getById|load|read|fetchById)\s*\(", unit.code):
            start, end = _call_span(unit, match)
            call = unit.code[start:end]
            by_param = re.search(r"\.req\.param\s*\(|\b(?:\w+Id|id)\s*\)$", call)
            if unit.bare[:start].isidentifier() or not by_param or re.search(_TENANT + "|" + _IDENTITY, call):
                continue
            if context.tenant_scoped_store or _owner_checked(unit, unit.bare.rfind("\n", 0, start) + 1, end):
                continue
            yield Hit(DefectClass.CROSS_TENANT_ACCESS, unit.file, unit.start + start, unit.start + end, unit.name)


def _owner_checked(unit: Unit, line_start: int, end: int) -> bool:
    """The fetched row's organization is compared, or the row passes through an ownership helper."""
    name = re.search(r"\b(?:const|let|var)\s+(\w+)\s*(?::[^=]+)?=", unit.bare[line_start:end])
    rest = unit.bare[end:]
    if name is None:
        return False
    row = re.escape(name[1])
    return bool(
        re.search(rf"\b{row}\??\.(?:\w+\.)?{_TENANT[2:]}\s*[!=]==", rest)
        or re.search(rf"[!=]==\s*{row}\??\.(?:\w+\.)?{_TENANT[2:]}", rest)
        or re.search(
            rf"\b(?:owns|sameOrg|sameTenant|belongs|allowed|authorize|assert|require)\w*\s*\([^)]*\b{row}\b", rest
        )
    )


def client_controlled_tenant(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    name = r"(?:organi[sz]ation|tenant|org|workspace)(?:Id|ID|_id)?"
    direct = rf"\.req\.(?:query|header|param)\s*\(\s*[\"'](?:x-)?{name.replace('_id', '[_-]id')}[\"']"
    helpers = [f for file in files for f in file.functions if re.search(direct, f.code) and not _is_page(file)]
    for unit in (*_server_units(files), *helpers):
        if re.search(r"role\s*===\s*[\"'](?:service|worker|system)[\"']", unit.code):
            continue  # A trusted caller may name the organization it acts for.
        body = re.findall(r"\b(?:const|let)\s+(\w+)\s*=\s*(?:[\w.]+\s*\(\s*)?\(?\s*await\s+\w+\.req\.json", unit.code)
        patterns = [
            direct,
            rf"\{{[^}}=]*\b{name}\b[^}}=]*\}}\s*=\s*(?:\w+\.parse\s*\(\s*)?\(?\s*await\s+\w+\.req\.json",
        ]
        patterns += [rf"\b{re.escape(variable)}\??\.{name}\b" for variable in body]
        for pattern in patterns:
            for match in re.finditer(pattern, unit.code, re.IGNORECASE):
                around = unit.code[max(0, match.start() - 80) : match.end() + 80]
                compared = re.search(
                    rf"[!=]==\s*(?:{_IDENTITY}|\w+\.organi[sz]ationId\b)|{_IDENTITY}\.\w+\s*[!=]==", around
                )
                if not compared:
                    yield Hit(
                        DefectClass.CLIENT_CONTROLLED_TENANT,
                        unit.file,
                        unit.start + match.start(),
                        unit.start + match.end(),
                        unit.name,
                    )


def _changes_state(unit: Unit) -> bool:
    return bool(
        re.search(r"\.(?:push|splice|insert|update|delete|set|save|create|add)\s*\(", unit.bare)
        or re.search(r"\b\w+(?:\.\w+|\[[^\]]+\])+\s*(?:[-+*/|&?]{1,2})?=(?![=>])", unit.bare)
        or re.search(r"\bdelete\s+\w", unit.bare)
    )


def _handler(route: Unit) -> Unit:
    """The function a route names, as in `app.post("/x", refund(books))`, or the route itself."""
    named = re.search(r",\s*(\w+)\s*(?:\([^()]*\)\s*)?\)$", route.bare)
    if named is None or "=>" in route.bare:
        return route
    function = next((f for f in route.file.functions if f.name == named[1]), None)
    return replace(function, method=route.method, route=route.route) if function else route


def _unguarded(files: tuple[SourceFile, ...], context: Context) -> Iterator[Unit]:
    if context.central_authorization:
        return
    for file in files:
        for route in file.routes:
            unit = _handler(route)
            if route.method != "GET" and _changes_state(unit) and not _checks_role(unit, files):
                yield unit


def _ui_gates(files: tuple[SourceFile, ...]) -> Iterator[tuple[SourceFile, int, int, str]]:
    """Places where a page depends on a role and names an API path."""
    for file in files:
        if file.routes or not re.search(_ROLE, file.bare):
            continue
        gate = re.search(
            rf"\b(?:disabled|hidden|visible|enabled|show\w*|can\w+|allowed)\b\s*[:=]"
            rf"|\b(?:const\s+\w+\s*=|if\s*\()[^;\n]*{_ROLE}\s*[!=]==",
            file.bare,
        )
        if gate is None:
            continue
        for path in re.finditer(r"[\"'`](/[a-z][^\"'`\s]*/[^\"'`\s]*)[\"'`]", file.code):
            yield file, gate.start(), gate.end(), re.sub(r"\$\{[^}]*\}", ":x", path[1]).split("?")[0]


def _same_route(left: str, right: str) -> bool:
    a, b = left.strip("/").split("/"), right.strip("/").split("/")
    return len(a) == len(b) and all(x == y or x[:1] == ":" or y[:1] == ":" for x, y in zip(a, b, strict=True))


def authorization(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    """A mutation without a role check. If a page gates the same route by role, that gate is the only one."""
    gates = list(_ui_gates(files))
    for unit in _unguarded(files, context):
        related = tuple((f, s, e) for f, s, e, path in gates if _same_route(path, unit.route or ""))
        defect = DefectClass.UI_ONLY_AUTHORIZATION if related else DefectClass.MISSING_SERVER_AUTHORIZATION
        first_line = unit.bare.find("\n")
        end = unit.start + (first_line if first_line > 0 else len(unit.bare))
        yield Hit(defect, unit.file, unit.start, end, unit.name, related)


def stale_permission(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    """A role read from a sign-in snapshot decides, and nothing in the handler reads the current membership."""
    snapshot = (
        r"\b(?:session|token|claims|jwt|cookie|cached\w*|\w*[cC]ache\w*)\b"
        r"(?:\??\.\w+)*\??\.(?:role|roles|permissions?)\b"
    )
    for file in files:
        # A role kept in a map outlives the membership it was read from.
        for kept in re.finditer(rf"\b\w+\.set\s*\(\s*\w+\s*,[^()\n]*{_ROLE}[^()\n]*\)", file.bare):
            yield Hit(DefectClass.STALE_PERMISSION, file, kept.start(), kept.end(), "role cache")
    for unit in _server_units(files):
        if re.search(r"\bmembers?(?:hips?)?\b\s*[.(]|\bcurrent(?:Principal|Member|Role)\w*\s*\(", unit.bare):
            continue
        if match := re.search(snapshot, unit.bare):
            yield Hit(
                DefectClass.STALE_PERMISSION,
                unit.file,
                unit.start + match.start(),
                unit.start + match.end(),
                unit.name,
            )
        elif match := re.search(r"\b\w*(?:[cC]ache|[mM]emo)\w*\.get\s*\(", unit.bare):
            line = unit.bare[match.start() : unit.bare.find("\n", match.start())]
            if re.search(_ROLE, unit.bare) and re.search(_IDENTITY + "|user", line):
                yield Hit(
                    DefectClass.STALE_PERMISSION,
                    unit.file,
                    unit.start + match.start(),
                    unit.start + match.end(),
                    unit.name,
                )


def _innermost(files: tuple[SourceFile, ...]) -> Iterator[Unit]:
    """Functions and handlers, each without the text of functions nested in it."""
    for file in files:
        units = [*file.functions, *file.routes]
        for unit in units:
            nested = [u for u in units if u is not unit and unit.start <= u.start and u.end <= unit.end]
            if not any(u.start == unit.start and u.end == unit.end for u in nested):
                yield unit


def _nested_in(unit: Unit, offset: int) -> bool:
    inner = [*unit.file.functions, *unit.file.routes]
    return any(
        u.start <= unit.start + offset < u.end and unit.start <= u.start and u.end <= unit.end and u.start != unit.start
        for u in inner
    )


def unchecked_transition(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    assign = r"\b(\w+(?:\.\w+)*)\.(status|state|stage|phase)\s*=(?![=>])\s*([^;\n]+)"
    for unit in _innermost(files):
        for match in _spans(assign, unit.bare):
            if _nested_in(unit, match.start()):
                continue
            owner, field = re.escape(match[1]), match[2]
            before = unit.bare[max(unit.bare.find("{"), 0) : match.start()]
            if re.search(rf"\b{owner}\??\.{field}\b", before):
                continue
            if re.search(r"\b(?:sequence|version|revision|occurredAt|createdAt)\b", unit.bare):
                continue  # Event application, which unordered_event judges.
            if re.search(r"\b(?:transition|canMove|canTransition|assertTransition|advance)\w*\s*\(", before):
                continue
            yield Hit(
                DefectClass.UNCHECKED_TRANSITION,
                unit.file,
                unit.start + match.start(),
                unit.start + match.end(),
                unit.name,
            )


def duplicate_settlement(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    record = (
        r"\b\w*(?:ledger|settlements?|payouts?|payments?|charges|credits|entries|postings)\w*"
        r"(?:\.\w+)*\.(?:push|insert|add|create|append|record)\s*\(|\.insert\s*\(\s*\w*(?:ledger|settlement|payout|payment)\w*"
        r"|\b\w+\.(?:balance|settled|credited|total|paid)\w*\s*\+="
    )
    guard = (
        r"\.(?:some|find|has|findFirst|exists|includes)\s*\(|\bonConflict\w*"
        r"|\b(?:seen|processed|already|duplicate|claim)\w*"
    )
    unused = r"(?:^|[;{}])\s*await\s+[\w.]+\.(?:insertOrIgnore|insertIfAbsent|putIfAbsent|claim\w*)\s*\("
    effect = r"\.(?:increment|credit|debit|transfer|payOut|release)\w*\s*\("
    for unit in _innermost(files):
        # The statement that detects a duplicate runs, but nobody looks at its answer.
        dropped = re.search(unused, unit.bare)
        if dropped and re.search(effect, unit.bare[dropped.end() :]) and not _nested_in(unit, dropped.end()):
            first = unit.bare.index("await", dropped.start())
            yield Hit(
                DefectClass.DUPLICATE_SETTLEMENT,
                unit.file,
                unit.start + first,
                unit.start + dropped.end(),
                unit.name,
            )
            continue
        event = re.search(r"\b(?:event|webhook|notification|delivery|message|payload|receipt)\w*\b", unit.bare)
        named = re.search(r"settle|webhook|payout|reconcile|deliver", unit.name, re.IGNORECASE)
        if not event and not named:
            continue
        for match in re.finditer(record, unit.bare, re.IGNORECASE):
            if _nested_in(unit, match.start()) or re.search(guard, unit.bare[: match.start()], re.IGNORECASE):
                continue
            if re.search(r"onConflict", unit.bare):
                continue
            yield Hit(
                DefectClass.DUPLICATE_SETTLEMENT,
                unit.file,
                unit.start + match.start(),
                unit.start + match.end(),
                unit.name,
            )
            break


def unstable_idempotency_key(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    fresh = (
        r"(?:\w+\.)?randomUUID\s*\(|\bDate\.now\s*\(|\bMath\.random\s*\(|\bnew Date\s*\("
        r"|\bnanoid\s*\(|\brandomBytes\s*\("
    )
    for file in files:
        named = re.finditer(r"\b(\w*[iI]dempoten\w*)[\"']?\s*(?:\]\s*)?[:=](?!=)\s*([^\n]*)", file.code)
        for match in named:
            value = re.split(r",|;|\}", match[2])[0]
            if re.search(fresh, value):
                yield Hit(DefectClass.UNSTABLE_IDEMPOTENCY_KEY, file, match.start(), match.end(), match[1])
                continue
            variable = re.match(r"(\w+)\s*[,;})]?\s*$", value)
            source = variable and re.search(
                rf"\b(?:const|let)\s+{re.escape(variable[1])}\s*=\s*[^\n]*(?:{fresh})", file.code
            )
            if source:
                yield Hit(DefectClass.UNSTABLE_IDEMPOTENCY_KEY, file, source.start(), source.end(), match[1])


def unordered_event(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    order = r"(?:sequence|version|revision|occurredAt|createdAt|timestamp|observedAt|emittedAt)"
    for unit in _innermost(files):
        if not re.search(rf"\b(?:event|update|notification|message|observation|incoming)\w*\??\.{order}\b", unit.bare):
            continue
        if re.search(rf"\.{order}\b\)*\s*(?:<=?|>=?)(?!=>)|(?:<=?|>=?)\s*[\w.?()]*\.{order}\b", unit.bare):
            continue
        match = re.search(r"\b\w+\.(?:status|state|stage|active|plan|tier)\s*=(?![=>])[^;\n]+", unit.bare)
        if match and not _nested_in(unit, match.start()):
            yield Hit(
                DefectClass.UNORDERED_EVENT,
                unit.file,
                unit.start + match.start(),
                unit.start + match.end(),
                unit.name,
            )


def incomplete_entitlement_check(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    lookup = (
        r"\b\w*(?:[eE]ntitlement|[lL]icen[cs]e|[gG]rant|[sS]ubscription)\w*(?:\.\w+)*"
        r"\.(?:some|find|filter|get|has)\s*\("
    )
    for unit in _innermost(files):
        for match in _spans(lookup, unit.bare):
            if _nested_in(unit, match.start()):
                continue
            start, end = _call_span(unit, match)
            state = re.search(r"\b(?:state|status|active|licensed|revoked\w*|canceled\w*|held)\b", unit.bare)
            expiry = re.search(r"\b(?:valid(?:Until|To|Thru)|expir\w*|period(?:End|Until)|ends?At|until)\b", unit.bare)
            if state and expiry:
                continue
            decides = re.search(r"\breturn\b|=>", unit.bare)
            if decides and re.search(r"may|can|has|is|allow|entitle|licen|access|run|check", unit.name, re.IGNORECASE):
                yield Hit(
                    DefectClass.INCOMPLETE_ENTITLEMENT_CHECK,
                    unit.file,
                    unit.start + start,
                    unit.start + end,
                    unit.name,
                )


def display_status_as_settlement(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    paid = r"[\"'`](?:Paid|Settled|Payment (?:received|complete|settled)|Funds received|Payout sent)\b[^\"'`]*[\"'`]"
    decision = re.compile(r"\bif\s*\(|\breturn\b|=(?![=>])|;")
    for file in files:
        if file.routes:
            continue
        for match in re.finditer(paid, file.code):
            before = file.code[max(0, match.start() - 300) : match.start()]
            starts = [m.start() for m in decision.finditer(before)]
            # The nearest `if (` or expression that compares something decides which text is shown.
            condition = next((before[at:] for at in reversed(starts) if re.search(r"[!=]==", before[at:])), "")
            weak = re.search(r"\b(?:checkout|redirect|session|return|intent|order)\w*(?:\??\.\w+)*\s*[=!]==", condition)
            strong = re.search(r"settle|receipt\w*\s*[!=]==|ledger|reconcil|accepted", condition, re.IGNORECASE)
            if weak and not strong:
                shown = match.start() - len(condition) + weak.start()
                yield Hit(DefectClass.DISPLAY_STATUS_AS_SETTLEMENT, file, shown, match.end(), "page text")


def _object_keys(file: SourceFile, start: int) -> list[tuple[str, int]]:
    """Top-level keys of the object literal at `start`."""
    keys, index, end = [], start + 1, closing(file.bare, start) - 1
    while index < end:
        key = re.compile(r"\s*,?\s*(\w+)\s*(?=[:,}])").match(file.bare, index)
        if key is None:
            break
        keys.append((key[1], key.start(1)))
        index = key.end()
        while index < end and file.bare[index] != ",":
            index = closing(file.bare, index) if file.bare[index] in "([{" else index + 1
    return keys


def _accepted_fields(file: SourceFile) -> set[str]:
    fields: set[str] = set()
    for match in re.finditer(
        r"\b\w*(?:FIELDS|fields|KEYS|keys)\w*\s*(?::[^=]+)?=\s*(?:new Set\()?\[([^\]]*)\]", file.code
    ):
        fields |= set(re.findall(r"[\"'](\w+)[\"']", match[1]))
    for match in re.finditer(r"\bz\s*\.\s*(?:object|strictObject)\s*\(\s*(?=\{)", file.bare):
        fields |= {name for name, _ in _object_keys(file, match.end())}
    return fields


def contract_mismatch(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    servers = [f for f in files if f.routes]
    for page in (f for f in files if not f.routes):
        for path in re.finditer(r"[\"'`](/[a-z][^\"'`\s]*)[\"'`]", page.code):
            called = re.sub(r"\$\{[^}]*\}", ":x", path[1]).split("?")[0]
            for server in servers:
                route = next(
                    (r for r in server.routes if _same_route(called, r.route or "") and r.method != "GET"), None
                )
                accepted = _accepted_fields(server)
                if route is None or not accepted:
                    continue
                nearby = re.compile(r"\bbody\s*:\s*(?:JSON\.stringify\s*\(\s*)?(?=\{)").search(page.bare, path.start())
                if nearby is None or nearby.start() - path.end() > 300:  # a different call
                    continue
                for key, offset in _object_keys(page, nearby.end()):
                    if key not in accepted:
                        yield Hit(
                            DefectClass.CONTRACT_MISMATCH,
                            page,
                            offset,
                            offset + len(key),
                            called,
                            ((server, route.start, route.start + 1),),
                        )


def binary_float_money(files: tuple[SourceFile, ...], context: Context) -> Iterator[Hit]:
    money = rf"[\w.]*{_MONEY}\w*"
    patterns = (
        rf"\b(?:Number|parseFloat)\s*\(\s*{money}\s*\)\s*[*/]",
        rf"\bparseFloat\s*\(\s*{money}",
        rf"\b{money}\s*\*\s*(?:0?\.\d+|\(?\s*1\s*[-+]|[\w.]*(?:rate|percent|pct|ratio|share)\w*)(?!n)",
        rf"\b{money}\s*/\s*100\b(?!n)",
        rf"\bMath\.(?:round|floor|ceil|trunc)\s*\([^;\n)]*{_MONEY}",
        rf"\b{money}\.toFixed\s*\(",
    )
    for file in files:
        for unit in _innermost((file,)):
            if re.search(r"format|display|label|render|badge|show|text", unit.name, re.IGNORECASE):
                continue
            for pattern in patterns:
                match = re.search(pattern, unit.bare, re.IGNORECASE)
                if match is None or _nested_in(unit, match.start()):
                    continue
                line = unit.bare[unit.bare.rfind("\n", 0, match.start()) + 1 : unit.bare.find("\n", match.end())]
                if re.search(r"\bBigInt\s*\(|\d+n\b", line) and "Number(" not in line and "Math." not in line:
                    continue
                yield Hit(
                    DefectClass.BINARY_FLOAT_MONEY,
                    file,
                    unit.start + match.start(),
                    unit.start + match.end(),
                    unit.name,
                )
                break


Rule = Callable[[tuple[SourceFile, ...], Context], Iterator[Hit]]
RULES: tuple[Rule, ...] = (
    cross_tenant_access,
    client_controlled_tenant,
    authorization,
    stale_permission,
    unchecked_transition,
    duplicate_settlement,
    unstable_idempotency_key,
    unordered_event,
    incomplete_entitlement_check,
    display_status_as_settlement,
    contract_mismatch,
    binary_float_money,
)

LAYERS = {
    DefectClass.CROSS_TENANT_ACCESS: Layer.SERVER_AUTHORIZATION,
    DefectClass.CLIENT_CONTROLLED_TENANT: Layer.SERVER_AUTHORIZATION,
    DefectClass.MISSING_SERVER_AUTHORIZATION: Layer.SERVER_AUTHORIZATION,
    DefectClass.UI_ONLY_AUTHORIZATION: Layer.SERVER_AUTHORIZATION,
    DefectClass.STALE_PERMISSION: Layer.SERVER_AUTHORIZATION,
    DefectClass.UNCHECKED_TRANSITION: Layer.PERSISTENCE,
    DefectClass.DUPLICATE_SETTLEMENT: Layer.PERSISTENCE,
    DefectClass.UNSTABLE_IDEMPOTENCY_KEY: Layer.PERSISTENCE,
    DefectClass.UNORDERED_EVENT: Layer.PERSISTENCE,
    DefectClass.INCOMPLETE_ENTITLEMENT_CHECK: Layer.SERVER_AUTHORIZATION,
    DefectClass.DISPLAY_STATUS_AS_SETTLEMENT: Layer.UI_VISIBILITY,
    DefectClass.CONTRACT_MISMATCH: Layer.SCHEMA,
    DefectClass.BINARY_FLOAT_MONEY: Layer.CALCULATION,
}


def run_rules(files: tuple[SourceFile, ...], context: Context) -> tuple[Hit, ...]:
    """All hits in non-test files, at most one per class and line."""
    reviewed = tuple(f for f in files if not f.is_test)
    seen: dict[tuple[DefectClass, str, int], Hit] = {}
    for rule in RULES:
        for hit in rule(reviewed, context):
            seen.setdefault((hit.defect, hit.file.path, hit.file.line(hit.offset)), hit)
    return tuple(sorted(seen.values(), key=lambda h: (h.file.path, h.offset, h.defect)))
