"""Deterministic review rules for the defect classes in Finding.v1.

Each rule is a heuristic over text. It can miss defects and raise false alarms, and it never proves a flaw. Its value
is that it is repeatable, cites exact lines and needs no model. Blind scores are in docs/typescript-specialist.md:
treat a hit as a place to look, and silence as nothing.

The rules follow a value through local functions with `Program`. Three questions recur:

- Is the check anywhere in the handler or in what it calls?
- Does a sibling make a check that this one lacks?
- Does the declared type have a field that the decision ignores?
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from gefi_model.profiles.typescript.finding import DefectClass, Layer
from gefi_model.profiles.typescript.program import Program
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


_TENANT_WORD = r"(?:organi[sz]ation|tenant|org|workspace|account|company|team)"
_TENANT = (
    r"(?:\b(?:org|tenant|workspace)\b|\b\w*(?:[oO]rgani[sz]ation|[tT]enant|\borg|Org|[wW]orkspace)(?:Id|ID|_id)\b)"
)
_IDENTITY = r"\b(?:principal|actor|session|viewer|caller|member|membership|user|me|who|identity|claims|admin)\b"
_ROLE = r"(?:\b(?:\w*R|r)oles?\b|\b(?:\w*P|p)ermissions?\b)"
_ROLE_CHECK = re.compile(
    _ROLE + r"\s*(?:\([^()]*\))?\s*(?:[!=]==|\)|\]|\.)|\.(?:has|includes)\s*\([^()]*(?:\([^()]*\))?[^()]*" + _ROLE
    + r"|\b(?:is|can|may)[A-Z]\w*\s*\(|\b(?:require|assert|authori[sz]e|ensure|demand|guard|permit|permitted|allow"
    r"|allowed"
    r"|must|need)\w*(?:Role|Admin|Owner|Permission|Access|Billing|Grant|Manager|Manage|Staff|itted|ize|ise)\w*\s*\("
    r"|\b(?:permitted|authori[sz]e|requireRole|allow|can|may)\s*\("
)  # fmt: skip
_NOT_ROLE_CHECKS = re.compile(r"\bis(?:Array|Finite|Integer|NaN|SafeInteger|Valid\w*|String|Number|Empty\w*)\s*\(")
_STATUS = r"(?:status|state|stage|phase)"
_CLIENT = r"(?:input|body|params|query|payload|data|args|json|form|request|req)"
"""Usual names for parsed client input."""
_FROM_CLIENT = r"(?:\.req\.(?:param|query|header)\s*\(|\bsearchParams\.get\s*\(|\bheaders\.get\s*\(|\bparams\.\w)"
_JSON = r"(?:\.req\.json\s*\(|\b(?:request|req)\.json\s*\(|\.req\.valid\s*\()"
_EVENT = (
    r"(?:event|webhook|notification|delivery|message|scan|update|change|incoming|observation|notice|callback|signal)"
)


def _hit(defect: DefectClass, unit: Unit, start: int, end: int, *related: tuple[SourceFile, int, int]) -> Hit:
    """`start` and `end` count from the unit's first character."""
    return Hit(defect, unit.file, unit.start + start, unit.start + max(end, start + 1), unit.name, related)


def _handlers(program: Program) -> Iterator[tuple[Unit, Unit]]:
    """Each route, and the unit that holds its statements."""
    for file in program.files:
        for route in file.routes:
            yield route, program.handler(route)


def _server_units(program: Program) -> Iterator[Unit]:
    """Handlers, and functions that receive a caller's identity."""
    seen = set()
    for _, unit in _handlers(program):
        seen.add((unit.file.path, unit.start))
        yield unit
    for unit in program.units:
        if unit.method is None and (unit.file.path, unit.start) not in seen and not unit.file.is_page:
            signature = unit.bare[: closing(unit.bare, unit.bare.find("("))] if "(" in unit.bare else ""
            if re.search(_IDENTITY + r"\s*[:,)]", signature):
                yield unit


def _statement(text: str, start: int) -> int:
    """Where the statement that holds `start` begins."""
    return max(text.rfind(";", 0, start), text.rfind("\n", 0, start), text.rfind("{\n", 0, start)) + 1


def _result_name(text: str, start: int) -> str | None:
    """`row` in `const row = await store.find(...)`, where `start` is the call."""
    opening = max(text.rfind(";", 0, start), text.rfind("}", 0, start)) + 1
    match = re.search(
        r"\b(?:const|let|var)\s+(\w+)\s*(?::[^=;]+)?=\s*(?:await\s+)?[\w.?!\s\[\]()]*$", text[opening:start]
    )
    return match[1] if match else None


# Tenant isolation ----------------------------------------------------------------------------------------------------


def _client_names(text: str) -> set[str]:
    """Variables that hold a value the client chose."""
    names: set[str] = set()
    names |= set(re.findall(rf"\b(?:const|let)\s+(\w+)\s*(?::[^=;\n]+)?=[^;\n]*{_FROM_CLIENT}", text))
    parsed = re.findall(rf"\b(?:const|let)\s+(\{{[^}}]*\}}|\w+)\s*(?::[^=;\n]+)?=[^;]*?{_JSON}", text)
    for target in parsed:
        names |= {n.split(":")[-1].strip() for n in target.strip("{} ").split(",")}
    return {re.sub(r"\W.*", "", name) for name in names} - {""}


def _checks_owner(text: str, row: str) -> bool:
    """The row's organization or parent is compared, or a helper judges the row."""
    row = re.escape(row)
    judges = r"(?:owns|same|belongs|allowed|authori[sz]e|assert|require|ensure|check|can|may)"
    field = (
        r"(?:\w+\??\.)*\w*(?:[oO]rg\w*|[tT]enant\w*|[wW]orkspace\w*|[oO]wner\w*|[uU]ser\w*|[aA]uthor\w*|\w+Id|\w+_id)"
    )
    return bool(
        re.search(rf"\b{row}[?!]?\.{field}\s*[!=]==", text)
        or re.search(rf"[!=]==\s*{row}[?!]?\.{field}\b", text)
        or re.search(rf"\b{judges}\w*\s*\([^;]*\b{row}\b", text)
        or re.search(rf"\{{[^}}]*{_TENANT}[^}}]*\}}\s*=\s*{row}\b", text)
        or re.search(rf"\b{row}[?!]?\.(?:public|published\w*|visibility|isPublic)\b", text)
    )  # fmt: skip


def _checks_shape(line: str) -> bool:
    return bool(re.search(r"\btypeof\b|\.test\s*\(", line))


_SCOPED = re.compile(rf"{_TENANT}|{_IDENTITY}|\bscoped\w*\s*\(|\b\w+[?!]?\.(?:id|organization|tenant)\b(?!\s*===)")
_LOOKUP_NAME = re.compile(
    r"^(?:find|get|load|read|fetch|select|lookup|query|by|one|first|open|retrieve)(?:$|[A-Z_]\w*|One|ById)"
)


def cross_tenant_access(program: Program, context: Context) -> Iterator[Hit]:
    defect = DefectClass.CROSS_TENANT_ACCESS
    for unit in _server_units(program):
        text, code = program.own(unit), program.own(unit, strings=True)
        client = _client_names(code)
        ids = "|".join(sorted(map(re.escape, client))) or r"(?!)"
        chosen = re.compile(rf"{_FROM_CLIENT}|(?<![.\w])(?:{ids}|\w+Id|id)\b(?!\s*[:(])")

        def unchecked(start: int, end: int, text: str = text, client: set[str] = client) -> bool:
            before = text[_statement(text, start) : start]
            if re.search(rf"\(\s*{_IDENTITY}\??\.\w+[^)]*\)\s*\.?\s*$", before):
                return False  # A search in what one organization owns.
            # Shared goods: an earlier statement decides about this ID for this caller, as an entitlement check does.
            for name in client & set(re.findall(r"\w+", text[start:end])):
                for use in re.finditer(rf"\b{name}\b", text[:start]):
                    line = text[_statement(text, use.start()) : text.find("\n", use.start())]
                    if re.search(_IDENTITY + r"|" + _TENANT, line) and not _checks_shape(line):
                        return False
            if context.tenant_scoped_store and not re.match(r"\.?(?:where|select)", text[start:end]):
                return False
            row = _result_name(text, start)
            return row is None or not _checks_owner(text[end:], row)

        found: list[tuple[int, int]] = []
        for match in re.finditer(r"\.(?:find|findIndex|findLast|filter)\s*\(|\.where\s*\(", text):
            end = closing(text, match.end() - 1)
            call, words = text[match.start() : end], code[match.start() : end]
            # An ID taken from a row that was already fetched (`review.artifactId`) inherits the check made on that row.
            by_id = re.search(
                r"\.id\s*===\s*(?:\w+\b(?!\.)|\w+\.req\b)|\beq\s*\(\s*\w+\.id\b"
                rf"|\.\w*[iI]d\s*===\s*\w+\.req\.(?:param|query)|\.id\s*===\s*(?:\w+\.)?{_CLIENT}\."
                rf"|(?:\)|(?<![.\w])\w*[iI]d|{_CLIENT}\.\w+)\s*===\s*\w+\.id\b",
                words,
            )
            if by_id and not re.search(rf"{_TENANT}|\bscoped\w*\s*\(|\.\w+Id\s*===\s*\w+\.id\b", call):
                found.append((match.start(), end))
        for access in re.finditer(r"\b(\w+)\s*\[\s*([^\]]+)\]", code):
            if (
                chosen.search(access[2])
                and not access[1].isupper()
                and re.search(r"\b(?:rows|records|byId|store|table)\b|s$", access[1])
            ):
                found.append((access.start(), access.end()))
        for made in program.calls(unit):
            start, end = made.start - unit.start, made.end - unit.start
            words = ", ".join(made.arguments)
            target = program.target(made, unit.file)
            if not chosen.search(words) or made.name in {"param", "query", "header", "has", "json"}:
                continue
            method = text[:start].rstrip().endswith(".")
            if _SCOPED.search(re.sub(_FROM_CLIENT + r"[^)]*\)?", "", words)):
                continue
            if target is None:
                if not (method and _LOOKUP_NAME.match(made.name)) or re.search(
                    r"\b(?:headers|params|searchParams|c|URL\w*)\s*\.\s*$", text[:start]
                ):
                    continue
            else:
                inner = program.text(target)
                if not (_LOOKUP_NAME.match(made.name) or re.search(r"\.(?:get|find|select\w*)\s*\(", inner)):
                    continue
                if re.search(_TENANT, inner):
                    continue
            found.append((start, end))
        for start, end in found:
            if unchecked(start, end):
                yield _hit(
                    defect,
                    unit,
                    _statement(text, start) if "\n" not in text[_statement(text, start) : start] else start,
                    end,
                )
    yield from _unscoped_sibling(program, context)


def _unscoped_sibling(program: Program, context: Context) -> Iterator[Hit]:
    """A route lists a collection that the other routes of the file filter by organization."""
    if context.tenant_scoped_store:
        return
    for file in program.files:
        texts = {route: program.text(program.handler(route)) for route in file.routes}
        scoped: set[str] = set()
        for text in texts.values():
            for match in re.finditer(r"\b(\w+)(?:\.values\(\)\])?\)?\s*\.(?:filter|find)\s*\(", text):
                if re.search(_TENANT, text[match.end() - 1 : closing(text, match.end() - 1)]):
                    scoped.add(match[1])
        for route, text in texts.items():
            shown = program.text(program.handler(route), strings=True)
            if re.search(_TENANT, text) or re.search(r"publi[cs]|visib|featured|catalog", shown, re.IGNORECASE):
                continue
            for name in sorted(scoped):
                own = program.own(program.handler(route))
                if listed := re.search(rf"\b{name}\b(?!\s*:)", own):
                    place = (listed.start(), listed.end())
                    yield _hit(DefectClass.CROSS_TENANT_ACCESS, program.handler(route), *place)
                    break


def client_controlled_tenant(program: Program, context: Context) -> Iterator[Hit]:
    name = rf"{_TENANT_WORD}(?:[-_]?id|Id|ID)?"
    direct = re.compile(
        rf"(?:\.req\.(?:query|header)|\bsearchParams\.get|\bheaders\.get|\bcookies?\.get)\s*\(\s*[\"'](?:x-)?{name}[\"']\s*\)",
        re.IGNORECASE,
    )
    for unit in program.units:
        if unit.file.is_page:
            continue
        code, text = program.own(unit, strings=True), program.own(unit)
        if re.search(r"role\s*===\s*[\"'](?:service|worker|system)[\"']", code):
            continue  # A trusted caller may name the organization it acts for.
        found = [(m.start(), m.end()) for m in direct.finditer(code)]
        # In `/organizations/:organizationId/...` the path chooses the organization. Elsewhere it names a record.
        for match in re.finditer(rf"\.req\.param\s*\(\s*[\"']({name})[\"']\s*\)", code, re.IGNORECASE):
            if unit.route and re.match(rf"(?:/v\d+|/api)*/\w+/:{re.escape(match[1])}\b", unit.route):
                found.append((match.start(), match.end()))
        for match in re.finditer(rf"\{{([^}}=]*)\}}\s*(?::[^=;]+)?=[^;]*?{_JSON}", code):
            if field := re.search(rf"\b{name}\b", match[1], re.IGNORECASE):
                found.append((match.start(1) + field.start(), match.start(1) + field.end()))
        for variable in re.findall(rf"\b(?:const|let)\s+(\w+)\s*(?::[^=;\n]+)?=[^;]*?{_JSON}", code):
            found += [(m.start(), m.end()) for m in re.finditer(rf"\b{variable}\??\.{name}\b", code, re.IGNORECASE)]
        reached = program.text(unit)
        for start, end in sorted(found):
            around = code[max(0, start - 90) : end + 90]
            holder = re.search(r"(?:const|let)\s+\{?\s*(\w+)[^=;]*=[^;=]*$", code[:start])
            held = holder[1] if holder else (re.findall(r"\w+", code[start:end]) or [""])[0]
            if code[start:end].isidentifier():
                held = code[start:end]
            member = rf"(?:[!=]==\s*{held}\b|\b{held}\s*[!=]==|\.(?:has|includes)\s*\(\s*{held}\b)"
            if re.search(
                rf"[!=]==\s*(?:{_IDENTITY}\??\.|\w+\.organi[sz]ationId\b)|{_IDENTITY}\??\.\w+\s*[!=]==", around
            ):
                continue
            if held and any(
                re.search(member, text[m.end() : closing(text, m.end() - 1)]) for m in re.finditer(r"\bif\s*\(", text)
            ):
                continue
            passed = [c for c in program.calls(unit) if re.search(rf"\b{held}\b", ", ".join(c.arguments)) and held]
            if any(
                re.search(r"^(?:is|has|can|may|assert|require|ensure|check|verify|member|authori)", c.name)
                or re.search(r"[mM]ember|[aA]ccess|[gG]rant", c.name)
                for c in passed
            ):
                continue
            if (
                re.search(r"\b\w*(?:[mM]ember(?:ship)?s?|[gG]rants?)\w*\.(?:some|find|get|has)\s*\(", reached)
                and held
                and re.search(rf"===\s*{held}\b|\b{held}\s*===|\[\s*{held}", reached)
            ):
                continue
            yield _hit(DefectClass.CLIENT_CONTROLLED_TENANT, unit, start, end)
            break


# Permission ----------------------------------------------------------------------------------------------------------

_MUTATION = re.compile(
    r"\.(?:push|splice|unshift|insert\w*|update\w*|upsert\w*|delete\w*|remove\w*|set|save\w*|create\w*|add\w*|put\w*|"
    r"revoke\w*|cancel\w*|refund\w*|transfer\w*|publish\w*|archive\w*|mark\w*|write\w*)\s*\("
    r"|\b\w+[?!]?(?:\.\w+|\[[^\]]+\])+\s*(?:[-+*/|&?]{1,2})?=(?![=>])|\bdelete\s+\w"
)
_SENSITIVE = re.compile(
    r"refund|payout|member|role|key|billing|plan|price|setting|secret|limit|seat|webhook|publish|invit|subscription"
    r"|bank|transfer|approv|polic|invoice|licen|domain|token|integration",
    re.IGNORECASE,
)


def _checks_role(text: str) -> bool:
    return bool(_ROLE_CHECK.search(_NOT_ROLE_CHECKS.sub("(", text)))


def _own_record(text: str) -> bool:
    """The caller may change what is their own."""
    field = r"\w*(?:[uU]ser|[aA]uthor|[oO]wner|[cC]reated[bB]y|[aA]ssignee)\w*"
    return bool(
        re.search(rf"\.{field}\s*[!=]==\s*{_IDENTITY}\??\.\w*(?:id|Id)\b", text)
        or re.search(rf"{_IDENTITY}\??\.\w*(?:id|Id)\s*[!=]==\s*\w+\??\.{field}", text)
    )


def _public(route: Unit, text: str) -> bool:
    """A machine calls it, or it is how a person gets an identity."""
    return bool(
        re.search(r"webhook|/hooks?/|callback|sign-?in|sign-?up|login|logout|session|health", route.route or "", re.I)
        or re.search(r"\b(?:verify|valid)\w*(?:Signature|Hmac|Webhook)|\bsignature\b|\btimingSafeEqual\b", text)
    )


def _page_gates(program: Program) -> list[tuple[SourceFile, int, int]]:
    """Where a page shows or enables something by role."""
    gates = []
    for file in program.files:
        if file.routes or not file.is_page:
            continue
        gate = re.search(
            rf"\b(?:disabled|hidden|visible|enabled|show\w*|can\w*|is[A-Z]\w*|may\w*|allowed)\b\s*[:=][^;\n]*{_ROLE}"
            rf"|{_ROLE}\s*[!=]==|\.(?:has|includes)\s*\([^)]*{_ROLE}",
            file.bare,
        )
        if gate:
            gates.append((file, gate.start(), gate.end()))
    return gates


def _nouns(path: str) -> set[str]:
    words = {w for part in path.split("/") if part[:1] not in (":", "") for w in re.split(r"[-_]", part.lower())}
    return {w.rstrip("s") for w in words if len(w) > 3 and not re.fullmatch(r"v\d+|api", w)}


def authorization(program: Program, context: Context) -> Iterator[Hit]:
    """A change without a role check. If a page gates the same thing by role, that gate is the only one."""
    if context.central_authorization:
        return
    gates = _page_gates(program)
    for file in program.files:
        guarded = _checks_role("\n".join(program.text(program.handler(r)) for r in file.routes))
        roles = any(re.search(_ROLE, f.bare) for f in program.files)
        for route in file.routes:
            unit = program.handler(route)
            text = program.text(unit)
            if route.method == "GET" or not _MUTATION.search(text) or _checks_role(text) or _own_record(text):
                continue
            if _public(route, text):
                continue
            nouns = _nouns(route.route or "")
            related = tuple(g for g in gates if any(n in g[0].text.lower() for n in nouns))
            if not related and not guarded and not roles and not _SENSITIVE.search(f"{route.route} {unit.name}"):
                continue
            # A thin route only names the method that should have made the check.
            subject = unit
            own = program.own(unit)
            if ";" not in own.rstrip("; \n)}") and not _MUTATION.search(own):
                subject = next(
                    (u for u in program.reach(unit)[1:] if _MUTATION.search(program.own(u))
                     and re.search(_IDENTITY, u.bare[: closing(u.bare, u.bare.find("("))])), unit
                )  # fmt: skip
            line = subject.bare.find("\n")
            defect = DefectClass.UI_ONLY_AUTHORIZATION if related else DefectClass.MISSING_SERVER_AUTHORIZATION
            yield _hit(defect, subject, 0, line if line > 0 else len(subject.bare), *related)


def stale_permission(program: Program, context: Context) -> Iterator[Hit]:
    """A role read at sign-in, or kept in a cache, decides although the current membership can be read."""
    defect = DefectClass.STALE_PERMISSION
    directory = any(
        re.search(r"\b\w*(?:[mM]ember|[dD]irectory|roleOf|currentRole)\w*\b", f.bare) for f in program.files
    )
    snapshot = r"\b(?:session|token|claims?|jwt|cookie|ticket|cached\w*|\w*[cC]ache\w*|\w*[sS]napshot\w*)"
    for file in program.files:
        yield from _role_caches(program, file)
    for unit in program.units:
        if unit.file.is_page:
            continue
        text = program.own(unit)
        decision = re.compile(rf"(?:\b(\w+)(?:\??\.\w+)*?\??\.){_ROLE}")
        reached = program.text(unit)
        fresh = [
            m[1]
            for m in re.finditer(
                r"\b(?:const|let)\s+\{?\s*(?:\w+,\s*)?(\w+)\s*\}?\s*(?::[^=;]+)?=\s*(?:await\s+)?[\w.]*?"
                r"(?:[mM]embers?(?:hips?)?|[dD]irectory|[lL]ookup|current\w*|active\w*|[rR]oleOf|signedIn)\w*[.(]",
                text,
            )
        ]
        for match in decision.finditer(text):
            line = text[_statement(text, match.start()) : closing(text, match.start())]
            rest = text[match.end() : match.end() + 30]
            before = text[_statement(text, match.start()) : match.start()]
            compares = re.match(r"\s*(?:[!=]==|\)|\??\.(?:includes|some|has)|\])", rest) and re.search(
                r"\bif\b|\breturn\b|&&|\|\||=(?!=)|\(", before
            )
            if not compares or re.search(r"\w+\s*:\s*$", before) or not line:
                continue
            base = match[1]
            if base in fresh and not re.fullmatch(snapshot, base):
                continue
            identity = re.fullmatch(_IDENTITY, base)
            typed = re.search(rf"\b{base}\s*:\s*(?:Session|Token|Claims|Jwt|Cookie)\w*", unit.bare)
            is_snapshot = re.fullmatch(snapshot, base) or re.search(
                snapshot + r"\b[\w?.]*$", text[: match.end()].split("\n")[-1]
            )
            strong = base == "session" or re.search(
                r"\b(?:token|claims?|jwt|cookie|ticket|cached\w*|\w*[cC]ache\w*)\b", match.group()
            )
            others = [f for f in fresh if f != base]
            if (is_snapshot or typed) and (strong or directory):
                yield _hit(defect, unit, match.start(), match.end())
                break
            if identity and others and not re.search(rf"\b(?:{'|'.join(map(re.escape, others))})\??\.role", reached):
                yield _hit(defect, unit, match.start(), match.end())
                break


def _role_caches(program: Program, file: SourceFile) -> Iterator[Hit]:
    """A role kept in a map outlives the membership it was read from."""
    for kept in re.finditer(r"\b(\w+)\.set\s*\(", file.bare):
        end = closing(file.bare, kept.end() - 1)
        name = re.escape(kept[1])
        value = file.bare[kept.end() : end]
        declared = re.search(rf"\b{name}\s*(?::[^=;]*)?=\s*new Map[^;\n]*", file.bare)
        if re.match(rf"\s*(?:\w+\.)?{_ROLE}\s*,", value):
            continue  # Computed from the role, not from the person.
        roleful = re.search(_ROLE, value) or (declared and re.search(_ROLE + r"|Role", declared.group()))
        reads = re.search(rf"\b{name}\.get\s*\(", file.bare)
        if not roleful or not reads:
            continue
        if re.search(
            r"\b\w*(?:expir|ttl|until|version|epoch|maxAge|fetchedAt|cachedAt|loadedAt)\w*", file.bare, re.IGNORECASE
        ):
            continue
        if re.search(rf"\b{name}\.(?:delete|clear)\s*\(", file.bare):
            continue
        yield Hit(
            DefectClass.STALE_PERMISSION, file, reads.start(), reads.end(), "role cache", ((file, kept.start(), end),)
        )


# State ---------------------------------------------------------------------------------------------------------------


def _reads_status(text: str) -> bool:
    """Some record's current status is part of a condition or a lookup."""
    kept = re.sub(rf"\)\s*\??\.{_STATUS}\b|\b{_CLIENT}\??\.{_STATUS}\b", "", text)
    return bool(
        re.search(rf"\.{_STATUS}\b\s*(?:[!=]==|\]|\|\||&&)", kept)
        or re.search(rf"\b(?:if|has|includes)\s*\([^;]*\.{_STATUS}\s*\)", kept)
        or re.search(rf"[!=]==\s*\w+\??\.{_STATUS}\b", kept)
        or re.search(rf"\{{[^}}=]*\b{_STATUS}\b[^}}=]*\}}\s*=", kept)
        or re.search(rf"\bswitch\s*\([^)]*\.{_STATUS}\b", kept)
        or re.search(r"\b(?:transition|canMove|canTransition|assertTransition|advance|nextState)\w*\s*\(", kept)
        or re.search(rf"\bconst\s+(?:from|current|previous|before)\w*\s*=\s*\w+\.{_STATUS}\b", kept)
    )


_ORDER = (
    r"\w*(?:sequence|Sequence|version|Version|revision|(?<!received)(?<!received_)[aA]t|seq|timestamp|Timestamp|Time)\b"
)


def unchecked_transition(program: Program, context: Context) -> Iterator[Hit]:
    defect = DefectClass.UNCHECKED_TRANSITION
    assign = rf"\b(\w+(?:\.\w+)*)\.{_STATUS}\s*=(?![=>])\s*([^;\n]+)"
    replace = r"\.(?:update\w*|patch\w*|save\w*|set\w*|put\w*|transition\w*|mark\w*|write\w*)\s*\("
    for unit in program.units:
        text, code = program.own(unit), program.own(unit, strings=True)
        if unit.file.is_page and not unit.method:
            continue
        writes: list[tuple[int, int]] = []
        for match in re.finditer(assign, text):
            owner = re.escape(match[1])
            if re.search(rf"\w+\s*\(\s*{owner}\b", match[2]):
                continue  # Derived from the record itself.
            if re.search(
                rf"\b(?:const|let)\s+{owner}\s*(?::[^=;]+)?=\s*(?:\{{(?!\s*\.\.\.)|new\b)", text[: match.start()]
            ):
                continue  # A record that this function creates.
            writes.append((match.start(), match.end()))
        for match in re.finditer(replace, text):
            end = closing(text, match.end() - 1)
            inside = code[match.end() : end]
            status = re.search(rf"\b{_STATUS}\s*(?::\s*([^,}}\n]+)|(?=\s*[,}}]))", inside)
            fresh = re.search(r"\b(?:id|createdAt|created_at)\s*:", inside) and "..." not in inside
            if status and not fresh and not re.search(rf"\bwhere\b[^)]*{_STATUS}|\b(?:from|expected\w*)\s*:", inside):
                value = (status[1] or "").strip()
                if re.match(rf"\w*{_EVENT}\w*\??\.|incoming|remote", value, re.IGNORECASE):
                    continue  # Event application, which unordered_event judges.
                writes.append((match.start(), end))
        if not writes:
            continue
        start, end = min(writes)
        before = text[max(text.find("{"), 0) : start]
        if _reads_status(before):
            continue
        if re.search(rf"\b\w*{_EVENT}\w*\??\.{_ORDER}", text, re.IGNORECASE):
            continue
        callers = program.called_from(unit)
        checked = []
        if unit.method is None and callers:
            for caller, call in callers:
                offset = call.start - caller.start
                earlier = program.own(caller)[:offset]
                helpers = [program.target(c, caller.file) for c in program.calls(caller) if c.start < call.start]
                checked.append(
                    _reads_status(earlier) or any(h and _reads_status(h.bare) and "throw" in h.bare for h in helpers)
                )
            if any(checked):
                for (caller, call), fine in zip(callers, checked, strict=True):
                    if not fine:
                        place = (unit.file, unit.start + start, unit.start + end)
                        yield _hit(defect, caller, call.start - caller.start, call.end - caller.start, place)
                continue
        helpers = [program.target(c, unit.file) for c in program.calls(unit) if c.start < unit.start + start]
        if any(h and _reads_status(h.bare) and "throw" in h.bare for h in helpers):
            continue
        # A check that the new status exists is not a check that it may follow the old one.
        weak = re.search(
            r"\bif\s*\(\s*!?\s*(?:Object\.hasOwn\s*\(|\(?\s*\w+\s+in\s|\w+\.(?:includes|has)\s*\()[^;\n]*", before
        )
        if weak and re.search(r"[sS]tat|[tT]arget|[nN]ext|[sS]tage|\bto\b", weak.group()):
            start, end = weak.start() + len(text) - len(text[max(text.find("{"), 0) :]), start
        yield _hit(defect, unit, start, end)


def _event_units(program: Program) -> Iterator[tuple[Unit, str, dict[str, str]]]:
    """Functions that receive one event: the parameter's name, and its declared fields if the type is known."""
    for unit in program.units:
        if unit.method is None:
            for name, declared in program.parameters(unit).items():
                fields = program.types[declared].fields if declared in program.types else {}
                ordered = any(re.fullmatch(_ORDER, f) for f in fields)
                if re.search(_EVENT, name, re.IGNORECASE) or (re.search(_EVENT, declared, re.IGNORECASE) and ordered):
                    yield unit, name, fields
        elif re.search(r"webhook|event|hook|callback", unit.route or "", re.IGNORECASE):
            match = re.search(rf"\b(?:const|let)\s+(\w+)\s*(?::\s*(\w+))?[^=;]*=[^;]*{_JSON}", program.own(unit))
            if match:
                known = program.types.get(match[2] or "")
                yield unit, match[1], known.fields if known else {}


def unordered_event(program: Program, context: Context) -> Iterator[Hit]:
    defect = DefectClass.UNORDERED_EVENT
    for unit, name, fields in _event_units(program):
        text, reached = program.own(unit), program.text(unit)
        nested = {f for t in fields.values() if t in program.types for f in program.types[t].fields}
        order = {f for f in {*fields, *nested} if re.fullmatch(_ORDER, f)}
        order |= {m for m in re.findall(rf"\b{name}\??\.(\w+)", reached) if re.fullmatch(_ORDER, m)}
        received = {f for f in {*fields, *nested} if re.search(r"receiv|deliver|arriv|ingest", f, re.IGNORECASE)}
        order -= received
        if not order:
            continue
        state = r"(?:status|state|stage|active|plan|tier|seats|enabled|price\w*|balance|location"
        state += r"|department|role|quantity|level)"
        write = re.search(
            rf"\b\w+(?:\.\w+)*\.{state}\s*=(?![=>])[^;\n]+"
            r"|\.(?:set|upsert\w*|update\w*|put\w*|save\w*|replace\w*)\s*\(",
            text,
        )
        writes = [write] if write else []
        while writes and writes[0].group().rstrip().endswith("("):
            opening = writes[0].end() - 1
            call = text[opening : closing(text, opening)]
            carries = re.search(rf"\b{name}\b", call) and (
                re.search(rf"\b{state}\b|\.\.\.", call) or re.search(rf"\(\s*{name}\s*\)|,\s*{name}\s*\)", call)
            )
            log = re.fullmatch(rf"\(\s*{name}\.\w+\s*,\s*{name}\s*\)", call.strip())
            if carries and not log:
                break
            later = re.compile(r"\.(?:set|upsert\w*|update\w*|put\w*|save\w*|replace\w*)\s*\(").search(
                text, writes[0].end()
            )
            writes = [later] if later else []
        if not writes or (not writes[0].group().endswith("(") and not re.search(rf"\b{name}\b", writes[0].group())):
            continue
        names = {*order, *re.findall(rf"\b(?:const|let)\s+(\w+)\s*=[^;\n]*\.(?:{'|'.join(order)})\b", reached)}
        any_order = "|".join(sorted(map(re.escape, names)))
        compared = rf"\b(?:last_?|\w*_)?(?:{any_order})\b[\s)?!]*(?:<=?|>=?)(?![=>])"
        compared += rf"|(?:<=?|>=?)\s*[\w.?!()\s]*?\b(?:{any_order})\b"
        snake = "|".join(sorted(re.sub(r"(?<!^)([A-Z])", r"_\1", f).lower() for f in order))
        if re.search(compared, reached) or re.search(rf"\w*(?:{snake})\b\s*(?:<=?|>=?)|\.sort\s*\(", reached):
            continue
        # Comparing when a message arrived does not order what happened.
        arrival = re.search(
            r"[\w.]*(?:[rR]eceived|[dD]elivered|[aA]rrived|[iI]ngested)_?[aA]t\s*(?:<=?|>=?)[^;\n]*", text
        )
        place = arrival or writes[0]
        yield _hit(defect, unit, place.start(), place.end())


# Money ---------------------------------------------------------------------------------------------------------------

_EFFECT = re.compile(
    r"\.(?:increment|credit|debit|transfer|payOut|release|charge|capture)\w*\s*\("
    r"|\b\w*(?:[lL]edger|[sS]ettlement|[pP]ayout|[pP]ayment|[cC]harge|[cC]redit|[eE]ntrie|[pP]osting|[jJ]ournal)s?\w*(?:\.\w+)*"
    r"\.(?:push|insert|add|create|append|record)\s*\("
    r"|\.insert\s*\(\s*\w*(?:ledger|settlement|payout|payment)\w*"
    r"|\b\w+(?:\.\w+)*\.\w*(?:balance|settled|credited|total|paid|credits)\w*\s*\+="
    r"|\b\w*[bB]alances?\w*(?:\[[^\]]+\]\s*(?:\+=|=(?![=>]))|\.set\s*\()"
)
_ONCE = re.compile(
    r"\.(?:some|find|has|findFirst|exists|includes)\s*\(|\bonConflict\w*|\b(?:seen|processed|already|duplicate|claim)\w*\s*[.(]"
    r"|\b\w*(?:insertOrIgnore|insertIfAbsent|putIfAbsent|tryInsert|recordOnce|claim)\w*\s*\(",
    re.IGNORECASE,
)


def duplicate_settlement(program: Program, context: Context) -> Iterator[Hit]:
    defect = DefectClass.DUPLICATE_SETTLEMENT
    unused = r"(?:^|[;{}])\s*(?:await\s+)?[\w.]+\.(?:insertOrIgnore|insertIfAbsent|putIfAbsent|tryInsert|claim\w*)\s*\("
    fleeting = r"\b\w*(?:[dD]elivery|[aA]ttempt|[rR]equest|[mM]essage|[tT]race|[nN]otification)_?(?:Id|ID|id)\b"
    units = {(u.file.path, u.start): u for u, _, _ in _event_units(program)}
    for unit in program.units:
        if re.search(r"settle|webhook|payout|reconcile|deliver|payment|topup", f"{unit.name}", re.IGNORECASE):
            units.setdefault((unit.file.path, unit.start), unit)
    for unit in units.values():
        if unit.file.is_page:
            continue
        text = program.own(unit)
        if re.search(r"\bonConflict", text):
            continue
        # The statement that detects a duplicate runs, but nobody looks at its answer.
        if (dropped := re.search(unused, text)) and _EFFECT.search(text, dropped.end()):
            first = re.compile(r"[\w]").search(text, dropped.start() + (dropped.group()[0] in ";{}"))
            yield _hit(defect, unit, first.start() if first else dropped.start(), dropped.end())
            continue
        effect = _EFFECT.search(text)
        place = (effect.start(), effect.end()) if effect else None
        if place is None:
            for call in program.calls(unit):
                target = program.target(call, unit.file)
                if (
                    target
                    and (target.file.path, target.start) not in units
                    and _EFFECT.search(program.text(target))
                    and not _ONCE.search(program.text(target))
                ):
                    place = (call.start - unit.start, call.end - unit.start)
                    break
        if place is None:
            continue
        earlier = text[: place[0]]
        # A key that changes with every delivery never matches the first one.
        holders = set(re.findall(rf"\b(?:const|let)\s+(\w+)\s*=\s*[^;\n]*{fleeting}", earlier))
        for guard in re.finditer(r"\.(?:has|get|add|includes|claim\w*|insertOrIgnore)\s*\(([^()]*)\)", earlier):
            used = next((h for h in holders if re.search(rf"\b{h}\b", guard[1])), None)
            if used or re.search(fleeting, guard[1]):
                source = re.search(rf"\b(?:const|let)\s+{used}\s*=[^;\n]*", earlier) if used else guard
                assert source is not None  # noqa: S101 - `used` came from this text
                yield _hit(defect, unit, source.start(), source.end())
                break
        else:
            helpers = [program.target(c, unit.file) for c in program.calls(unit)]
            guarded = _ONCE.search(earlier) or any(h and _ONCE.search(program.own(h)) for h in helpers)
            status = re.search(rf"\.(?:{_STATUS}|settled\w*|paid\w*|credited\w*)\s*(?:[!=]==|\)|\|\|)", earlier)
            by_type = re.search(r"\.(?:type|kind)\s*[!=]==", status.group()) if status else None
            called = program.called_from(unit)
            outside = called and all(_ONCE.search(program.own(c)[: k.start - c.start]) for c, k in called)
            if not guarded and not (status and not by_type) and not outside:
                yield _hit(defect, unit, *place)


_FRESH = (
    r"(?:\w+\.)?randomUUID\s*\(|\bDate\.now\s*\(|\bMath\.random\s*\(|\bnew Date\s*\(|\bnanoid\s*\(|\brandomBytes\s*\("
    r"|\buuid(?:v4)?\s*\(|\bulid\s*\(|\bperformance\.now\s*\("
)
_KEY = (
    r"\w*(?:[iI]dempoten\w*|[dD]edupe\w*|[cC]lientReferenceId"
    r"|(?:[tT]ransfer|[rR]equest|[cC]harge|[pP]ayment|[pP]ayout|[oO]peration|[rR]efund|[oO]rder)_?[kK]ey)\w*"
)


def _unstable(program: Program, unit: Unit | None, file: SourceFile, value: str, depth: int = 2) -> bool:
    """The value differs when the same operation is tried again."""
    if re.search(r"\?\?=?|\|\|", value) and not re.search(r"\b(?:attempt|retry|tries)\w*", value):
        return False  # A stored key is used when there is one.
    if re.search(_FRESH, value) or re.search(
        r"\$\{[^}]*\b(?:attempt|retry|retries|tries|now|timestamp|startedAt)\w*[^}]*\}", value
    ):
        return True
    if re.search(r"(?:\+|\[|,)\s*(?:String\()?(?:attempt|retry|now|timestamp)\w*\b", value):
        return True
    for name in re.findall(r"\b(\w+)\s*\(", value):
        aliased = re.search(
            rf"\b{name}\s*(?::[^=;]*?(?:=>\s*\w+)?)?\s*=\s*(?:\(\s*\)\s*=>\s*)?(?:\w+\.)?(?:randomUUID|nanoid|uuid|ulid|Date\.now)\b",
            file.bare,
        )
        if aliased:
            return True
        target = program.resolve(name, file)
        # A helper that looks for the earlier attempt first gives the same key again.
        kept = target and re.search(r"\.get\s*\(|\.current\b|\bfind\s*\(", target.bare)
        if (
            target
            and depth
            and not kept
            and target is not unit
            and _unstable(program, target, target.file, program.own(target, strings=True), depth - 1)
        ):
            return True
    return False


def _value_end(bare: str, start: int) -> int:
    """Where the expression at `start` ends: a comma, semicolon, line end or closing bracket outside brackets."""
    index = start
    while index < len(bare) and bare[index] not in ",;\n)}]":
        index = closing(bare, index) if bare[index] in "([{" else index + 1
    return index


def unstable_idempotency_key(program: Program, context: Context) -> Iterator[Hit]:
    defect = DefectClass.UNSTABLE_IDEMPOTENCY_KEY
    for file in program.files:
        for match in re.finditer(
            rf"[\"']?\b({_KEY}|[iI]dempotency-[kK]ey)[\"']?\s*(?:\]\s*)?(?::(?!:)|=(?![=>]))\s*([^\n]*)", file.code
        ):
            value = file.code[match.start(2) : _value_end(file.bare, match.start(2))]
            if re.match(r"\s*(?:string|number)\b", value) or "??=" in match.group():
                continue
            if _unstable(program, None, file, value):
                holder = next(
                    (u for u in reversed(program.units) if u.file is file and u.start <= match.start() < u.end), None
                )
                earlier = file.bare[holder.start : match.start()] if holder else ""
                # Made once and kept: a second call returns the stored record first.
                if not re.search(r"\bif\s*\(\s*\w+\s*\)\s*(?:\{\s*)?return\b", earlier):
                    yield Hit(defect, file, match.start(), match.end(), match[1])
                continue
            variable = re.match(r"(?:await\s+)?(\w+)\s*[,;})]?\s*$", value)
            if variable is None:
                continue
            for source in re.finditer(rf"\b(?:const|let)\s+{variable[1]}\s*(?::[^=;]+)?=\s*([^;\n]*)", file.code):
                resolved = re.match(r"(?:await\s+)?(\w+)\s*\(", source[1])
                target = program.resolve(resolved[1], file) if resolved else None
                if target and re.search(rf"\b{_KEY}\s*=(?![=>])", target.code):
                    continue  # Judged where the key is made.
                if not re.fullmatch(_KEY, variable[1]) and _unstable(program, None, file, source[1]):
                    yield Hit(defect, file, source.start(), source.end(), match[1])
                    break


_GRANT = r"(?:[eE]ntitlement|[lL]icen[cs]e|[gG]rant|[sS]ubscription|[mM]embership|[pP]ass\b|[aA]ccess|[sS]eat|[sS]hare)"
_FACETS = {
    "expiry": r"\b\w*(?:valid_?(?:[uU]ntil|[tT]o|[tT]hru)|[eE]xpir\w*|[pP]eriod_?(?:[eE]nd|[uU]ntil)\w*"
    r"|[eE]nds?_?(?:[aA]t|[oO]n)|until|paid_?[tT]hrough\w*)\b",
    "revocation": r"\b\w*(?:[rR]evoked|[wW]ithdrawn|[cC]ancell?ed|[sS]uspended|[dD]isabled|[dD]eactivated|[hH]eld"
    r"|[rR]emoved)\w*\b",
    "state": r"\b(?:status|state|active|licensed)\b",
}
_ANY_FACET = "|".join(pattern.removeprefix(r"\b").removesuffix(r"\b") for pattern in _FACETS.values())


def incomplete_entitlement_check(program: Program, context: Context) -> Iterator[Hit]:
    """A decision reads some of the fields that end an entitlement, and the type has others."""
    defect = DefectClass.INCOMPLETE_ENTITLEMENT_CHECK
    lookup = rf"\b(?!\w*[mM]embership)\w*{_GRANT}\w*(?:\.\w+)*\.(?:some|find|filter|get|has)\s*\("
    granted = {n: t for n, t in program.types.items() if re.search(_GRANT, n)}
    judged: set[tuple[str, int]] = set()
    for unit in program.units:
        if unit.method not in (None, "GET") and not re.search(
            r"run|download|export|access|open|use|play|redeem", unit.route or ""
        ):
            continue
        if unit.file.is_page or (unit.method is None and program.called_from(unit)):
            continue  # Judged from the caller, which may make the missing check itself.
        reach = program.reach(unit)
        text = "\n".join(program.own(u) for u in reach)
        for declared in granted.values():
            facets = {k for k, p in _FACETS.items() if any(re.fullmatch(p, f) for f in declared.fields)}
            if not facets:
                continue
            place = _grant_decision(program, reach, declared.name, lookup)
            if place is None or (not place[3] and declared.file is not unit.file):
                continue
            holder, start, end, _ = place
            if (holder.file.path, holder.start) in judged:
                continue
            missing = {k for k in facets if not re.search(_FACETS[k], text)}
            allowed = "|".join(f for f in ("status", "state") if f in declared.fields)
            denied = allowed and re.search(rf"\.(?:{allowed})\s*!==\s*[\"'](\w+)[\"']", holder.code)
            if denied:
                values = program.literals(declared.fields.get("state") or declared.fields.get("status") or "")
                named = set(re.findall(rf"\.(?:{allowed})\s*!==\s*[\"'](\w+)[\"']", holder.code))
                endings = {
                    v
                    for v in values
                    if re.search(r"revoke|suspend|expire|cancel|pending|paused|held|past_due|unpaid", v)
                }
                if endings - named and not re.search(rf"\.(?:{allowed})\s*===", holder.code):
                    judged.add((holder.file.path, holder.start))
                    yield _hit(defect, holder, denied.start(), denied.end())
                    continue
            if missing:
                judged.add((holder.file.path, holder.start))
                yield _hit(defect, holder, start, end)
    if granted:
        return
    for unit in program.units:  # Without a declared type, a decision should read both a state and an end.
        text = program.own(unit)
        for match in re.finditer(lookup, text):
            reached = program.text(unit)
            ends = re.search(_FACETS["expiry"], reached)
            state = re.search(_FACETS["state"], reached) or re.search(_FACETS["revocation"], reached)
            names = re.search(r"may|can|has|is|allow|entitle|licen|access|run|check", unit.name, re.IGNORECASE)
            if re.search(r"\breturn\b|=>", text) and names and not (ends and state):
                yield _hit(defect, unit, match.start(), closing(text, match.end() - 1))
                break


def _grant_decision(
    program: Program, reach: tuple[Unit, ...], type_name: str, lookup: str
) -> tuple[Unit, int, int, bool] | None:
    """Where the code decides about a record of this type: a predicate on it, else a lookup in its collection."""
    fallback = None
    for unit in reach:
        text = program.own(unit)
        typed = [n for n, t in program.parameters(unit).items() if re.search(rf"\b{type_name}\b", t)]
        for name in typed:
            facet = re.search(
                rf"\b{name}\??\.(?:{_ANY_FACET})\b",
                text,
            )
            if facet and (re.search(r"\breturn\b", text) or "=>" in text):
                return unit, facet.start(), facet.end(), True
        if match := re.search(lookup, text):
            end = closing(text, match.end() - 1)
            decided = re.search(r"\bif\s*\(|\breturn\b|=>", text)
            if fallback is None and decided:
                fallback = (unit, match.start(), end, False)
    return fallback


def display_status_as_settlement(program: Program, context: Context) -> Iterator[Hit]:
    paid = (
        r"[\"'`>](?:Paid|Settled|Payment (?:received|complete|settled|confirmed|successful)|Funds received|Payout sent"
        r"|Paid in full|Purchase complete|Refunded|Refund (?:complete|sent)|Money received)\b[^\"'`<]*[\"'`<]"
    )
    source = r"(?:[cC]heckout|[rR]edirect|[rR]eturned|searchParams|URLSearchParams|[iI]ntent|sessionStatus|success_url"
    source += r"|\bsession\b)"
    strong = r"[sS]ettle|[rR]eceipt|[lL]edger|[rR]econcil|[aA]ccepted|[cC]aptured"
    decision = re.compile(r"\bif\s*\(|\breturn\b|(?<![=!<>])=(?![=>])|;|\{")
    for file in program.files:
        if file.routes:
            continue
        weak = {
            m[1]
            for m in re.finditer(r"\b(?:const|let|function)\s+(\w+)\s*(?::[^=;]+)?[=(](?=([^;]*))", file.code)
            if re.search(source, m[1] + m[2]) and not re.search(strong, m[1])
        }
        weak |= {
            m[1] for m in re.finditer(r"\b(?:const|let)\s+(\w+)\s*(?::[^=;]+)?=(?=([^;]*))", file.bare)
            if any(re.search(rf"\b{w}\b", m[2]) for w in weak) and not re.search(strong, m[2]) and "=>" not in m[2]
        }  # fmt: skip
        weak_name = rf"\b(?:{'|'.join(sorted(map(re.escape, weak)))})\b" if weak else r"(?!)"
        for match in re.finditer(paid, file.code):
            before = file.code[max(0, match.start() - 300) : match.start()]
            # `complete: "Paid"` in a table that is read with a checkout's status.
            if key := re.search(
                r"\b(complete\w*|succeeded|success|processing|pending|open|authori[sz]ed|returned)\s*:\s*$", before
            ):
                table = re.findall(r"\b(?:const|let)\s+(\w+)[^=]*=\s*\{", file.code[: match.start()])
                if table and re.search(rf"\b{table[-1]}\s*\[[^\]]*{source}", file.code):
                    yield Hit(
                        DefectClass.DISPLAY_STATUS_AS_SETTLEMENT,
                        file,
                        match.start() - len(key.group()),
                        match.end(),
                        "page text",
                    )
                continue
            starts = [m.start() for m in decision.finditer(before)]
            condition = next(
                (before[at:] for at in reversed(starts) if re.search(r"[!=]==|\.has\s*\(|if\s*\(|\?", before[at:])), ""
            )
            found = re.search(
                rf"\b(?:checkout|redirect|session|return|intent|order)\w*(?:\??\.\w+)*\s*[=!]==|\.\w*(?:[cC]heckout|[rR]edirect|[iI]ntent)\w*(?:\??\.\w+)*\s*[=!]==|{weak_name}|\.checkout\w*\s*[=!]==",
                condition,
            )
            if found is None or (re.search(strong, condition) and "||" not in condition):
                continue
            shown = match.start() - len(condition) + found.start()
            yield Hit(DefectClass.DISPLAY_STATUS_AS_SETTLEMENT, file, shown, match.end(), "page text")


# Contracts -----------------------------------------------------------------------------------------------------------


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


def _same_route(left: str, right: str) -> bool:
    a, b = left.strip("/").split("/"), right.strip("/").split("/")
    return len(a) == len(b) and all(x == y or x[:1] == ":" or y[:1] == ":" for x, y in zip(a, b, strict=True))


def _accepted_fields(program: Program, route: Unit) -> set[str]:
    """Body fields that the route reads. Empty if that is not clear."""
    file, unit = route.file, program.handler(route)
    code = program.text(unit, strings=True)
    fields: set[str] = set()
    for match in re.finditer(rf"\{{([^}}=]*)\}}\s*(?::[^=;]+)?=\s*[^;]*?{_JSON}", code):
        if "..." in match[1]:
            return set()
        fields |= {re.sub(r"\W.*", "", f.strip()) for f in match[1].split(",")}
    whole = False
    bodies = re.findall(rf"\b(?:const|let)\s+(\w+)\s*(?::[^=;\n]+)?=[^;]*?{_JSON}", code)
    for body in bodies:
        fields |= set(re.findall(rf"\b{body}\??\.(\w+)\b(?!\s*\()", code))
        whole = whole or bool(re.search(rf"[(,]\s*(?:\.\.\.)?{body}\s*[,)}}]", code))
        for match in re.finditer(rf"\{{([^}}=]*)\}}\s*=\s*{body}\b", code):
            fields |= {re.sub(r"\W.*", "", f.strip()) for f in match[1].split(",")}
    if fields - {""} and not whole:
        return fields - {""}
    for match in re.finditer(
        r"\b\w*(?:FIELDS|fields|KEYS|keys)\w*\s*(?::[^=]+)?=\s*(?:new Set\()?\[([^\]]*)\]", file.code
    ):
        fields |= set(re.findall(r"[\"'](\w+)[\"']", match[1]))
    for match in re.finditer(r"\bz\s*\.\s*(?:object|strictObject)\s*\(\s*(?=\{)", file.bare):
        fields |= {name for name, _ in _object_keys(file, match.end())}
    return fields


def _returned_fields(program: Program, route: Unit) -> set[str]:
    """Top-level keys of what the route answers. Empty if any answer is not an object literal."""
    keys: set[str] = set()
    for unit in program.reach(program.handler(route)):
        own = program.own(unit)
        for match in re.finditer(r"\.json\s*\(\s*(?=\S)", own):
            if own[: match.start()].rstrip().endswith("req") or own[match.end()] == ")":
                continue
            if own[match.end()] != "{" or "..." in own[match.end() : closing(own, match.end())]:
                return set()
            keys |= {name for name, _ in _object_keys(unit.file, unit.start + match.end())}
    return keys


def contract_mismatch(program: Program, context: Context) -> Iterator[Hit]:
    defect = DefectClass.CONTRACT_MISMATCH
    routes = [(f, r) for f in program.files for r in f.routes]
    for page in (f for f in program.files if not f.routes):
        for path in re.finditer(r"[\"'`](/[a-z][^\"'`\s]*)[\"'`]", page.code):
            called = re.sub(r"\$\{[^}]*\}", ":x", path[1])
            address, _, query = called.partition("?")
            answered = [(f, r) for f, r in routes if _same_route(address, r.route or "")]
            if not answered:
                continue
            verb = re.search(
                r"[\"'](POST|PUT|PATCH|DELETE)[\"']", page.code[max(0, path.start() - 90) : path.end() + 90]
            )
            server, route = next(((f, r) for f, r in answered if verb and r.method == verb[1]), answered[0])
            related = (server, route.start, route.start + 1)
            code = program.text(program.handler(route), strings=True)
            for key in re.findall(r"(?:^|&)(\w+)=", query):
                known = set(re.findall(r"\.req\.query\s*\(\s*[\"'](\w+)[\"']", code))
                if known and key not in known:
                    yield Hit(defect, page, path.start(), path.end(), address, (related,))
            accepted = _accepted_fields(program, route) if route.method != "GET" else set()
            around = page.bare[path.end() : path.end() + 300]
            body = re.search(r"\bbody\s*:\s*(?:JSON\.stringify\s*\(\s*)?(?=\{)|^\s*,\s*(?=\{)", around)
            if accepted and body:
                keys = _object_keys(page, path.end() + body.end())
                if not {k for k, _ in keys} & {"method", "headers", "body"}:
                    for key, offset in keys:
                        if key not in accepted:
                            yield Hit(defect, page, offset, offset + len(key), address, (related,))
                    yield from _wrong_unit(program, page, server, route, keys)
            yield from _unknown_answer(program, page, path.start(), address, route, related)
    yield from _unknown_literals(program)


def _wrong_unit(
    program: Program, page: SourceFile, server: SourceFile, route: Unit, keys: list[tuple[str, int]]
) -> Iterator[Hit]:
    """The server takes whole minor units, and the page sends the number a person typed."""
    code = program.text(program.handler(route), strings=True)
    if not re.search(r"[mM]inor|[cC]ents|pence", code):
        return
    for key, offset in keys:
        if not re.search(rf"is(?:Safe)?Integer\s*\([^)]*\b{key}\b", code):
            continue
        end = offset
        while end < len(page.bare) and page.bare[end] not in ",}":
            end = closing(page.bare, end) if page.bare[end] in "([{" else end + 1
        value = page.code[offset:end]
        if re.search(r"\bNumber\b|parseInt|parseFloat", value) and not re.search(
            r"100|[\"']00[\"']|[mM]inor|[cC]ents|padEnd", value
        ):
            related = (server, route.start, route.start + 1)
            yield Hit(DefectClass.CONTRACT_MISMATCH, page, offset, end, key, (related,))


def _unknown_answer(
    program: Program, page: SourceFile, at: int, address: str, route: Unit, related: tuple[SourceFile, int, int]
) -> Iterator[Hit]:
    """The page reads a field that the route never answers."""
    unit = next((u for u in reversed(program.units) if u.file is page and u.start <= at < u.end), None)
    returned = _returned_fields(program, route)
    if unit is None or len(returned) < 2:
        return
    reply = re.search(r"\b(?:const|let)\s+(\w+)\s*=[^;]*$", page.code[unit.start : at])
    if reply is None:
        return
    names = {reply[1]}
    names |= set(
        re.findall(
            rf"\b(?:const|let)\s+(\w+)\s*(?::[^=;]+)?=\s*(?:\(?\s*await\s+)?{reply[1]}\.(?:json\s*\(\s*\)|body|data)\s*;",
            unit.code,
        )
    )
    transport = {"status", "ok", "json", "body", "headers", "text", "data", "error", "statusText"}
    for name in sorted(names):
        for read in re.finditer(rf"\b{name}(?:\.body|\.data)?\??\.(\w+)\b(?!\s*\()", unit.bare):
            if unit.start + read.start() > at and read[1] not in transport | returned:
                yield _hit(DefectClass.CONTRACT_MISMATCH, unit, read.start(), read.end(), related)
                return


def _linked(page: SourceFile, server: SourceFile) -> bool:
    """The page names a route or the module of the server file, or both are named after the same thing."""
    stems = [set(re.split(r"\W|_", re.sub(r"\.\w+$", "", f.path.rsplit("/", 1)[-1]).lower())) for f in (page, server)]
    nouns = [
        {w.rstrip("s") for w in stem if len(w) > 3 and w not in ("page", "view", "index", "types")} for stem in stems
    ]
    called = [re.sub(r"\$\{[^}]*\}", ":x", p) for p in re.findall(r"[\"'`](/[a-z][^\"'`\s?]*)", page.code)]
    return bool(nouns[0] & nouns[1]) or any(_same_route(p, r.route or "") for p in called for r in server.routes)


def _unknown_literals(program: Program) -> Iterator[Hit]:
    """Page and server list the same choices, and each has one that the other lacks."""
    literal = r"[\"'](\w+)[\"']"
    servers: list[tuple[SourceFile, int, frozenset[str]]] = []
    for file in (f for f in program.files if f.routes or (not f.is_page and any(x.routes for x in program.files))):
        for match in re.finditer(
            r"\btype\s+\w+\s*=\s*([^;{]+);|\[([^\[\]]*)\]\s*(?:as const|\))|\bz\.enum\s*\(\s*\[([^\]]*)\]", file.code
        ):
            values = frozenset(re.findall(literal, next(g for g in match.groups() if g is not None)))
            if len(values) >= 3:
                servers.append((file, match.start(), values))
    for page in (f for f in program.files if not f.routes and f.is_page):
        for match in re.finditer(r"=\s*(?=[\[{])", page.bare):
            block = (match.end(), closing(page.bare, match.end()))
            if page.bare[match.end()] == "{":
                shown = dict(_object_keys(page, match.end()))
            else:
                flat = not re.sub(literal, "", page.code[slice(*block)]).strip("[], \n\r\t").replace(",", "").strip()
                item = rf"(?<=[\[,\s]){literal}(?=\s*[,\]])" if flat else rf"\b(?:value|id|key|code)\s*:\s*{literal}()"
                inside = re.finditer(item, page.code[slice(*block)])
                shown = {m[1]: block[0] + m.start() for m in inside}
            for server, start, values in servers:
                common, unknown = values & set(shown), set(shown) - values
                if (
                    len(common) >= 2
                    and unknown
                    and values - set(shown)
                    and len(unknown) <= len(common)
                    and _linked(page, server)
                ):
                    first = min(unknown, key=lambda name: shown[name])
                    yield Hit(
                        DefectClass.CONTRACT_MISMATCH,
                        page,
                        shown[first],
                        shown[first] + len(first),
                        first,
                        ((server, start, start + 1),),
                    )
                    break


_MONEY = (
    r"[\w.]*(?:amount|price|cost|balance|cash|\bfee|Fee|commission|payout|refund|subtotal|charge|revenue|gross|minor|cents|"
    r"salary|wage|deposit|invoice\w*total|\btax|\bvat|\bnet)\w*"
)


def binary_float_money(program: Program, context: Context) -> Iterator[Hit]:
    rate = r"[\w.]*(?:rate|percent|pct|ratio|share|bps|discount|margin|factor)\w*"
    number = r"\b(?:Number|parseFloat)\s*\(\s*"
    patterns = (
        rf"{number}{_MONEY}\s*\)\s*[*/+]",
        rf"\bparseFloat\s*\(\s*{_MONEY}",
        r"\bparseFloat\s*\([^()]*\)\s*\*\s*100\b",
        rf"{number}[^()]*\)\s*\*\s*100\b",
        rf"{_MONEY}\s*\*\s*(?:0?\.\d+|\(?\s*1\s*[-+]|{rate})(?!n)",
        rf"{_MONEY}\s*\*\s*\(\s*{rate}\s*/\s*[\d_.]+",
        rf"{rate}\s*\*\s*{_MONEY}(?!n)",
        rf"\bMath\.(?:round|floor|ceil|trunc)\s*\([^;\n)]*{_MONEY}\s*\)?\s*[*/]",
        rf"\bMath\.(?:round|floor|ceil|trunc)\s*\([^;\n)]*[*/]\s*\(?{_MONEY}",
    )
    shown = (  # A page may do this to a number that it only prints.
        rf"{_MONEY}\s*/\s*100(?:\.0)?\b(?!n)",
        rf"{_MONEY}\.toFixed\s*\(",
        r"\bMath\.round\s*\([^;\n]*\*\s*100\s*\)\s*/\s*100\b",
    )
    # Whole units times a whole rate, divided once at the end, is exact below 2**53.
    exact = re.compile(
        r"\(\s*(?:\(\s*)?\w*(?:[mM]inor|[cC]ents)\w*\s*\*\s*[\w.]*(?:[bB]ps|[bB]asisPoints|[qQ]uantity|[pP]ercent)\w*\s*\)?(?:\s*[+-]\s*[\w.]+)?\s*/\s*1[0_]+\s*\)"
    )
    for unit in program.units:
        if unit.method == "GET" or re.search(
            r"format|display|label|render|badge|show|text|chart", unit.name, re.IGNORECASE
        ):
            continue
        text = program.own(unit)
        if not re.search(r"[*/]|\btoFixed\b|\bparseFloat\b|\bNumber\b", text):
            continue
        used = patterns if unit.file.is_page else (*patterns, *shown)
        hits = [m for p in used if (m := re.search(p, text, re.IGNORECASE))]
        for match in sorted(hits, key=lambda m: m.start()):
            line = text[text.rfind("\n", 0, match.start()) + 1 : text.find("\n", match.end()) % (len(text) + 1)]
            if re.search(r"\bBigInt\s*\(|\d+n\b", line) and "Number(" not in line and "Math." not in line:
                continue
            if (
                exact.search(line)
                or re.search(r"\bpad(?:End|Start)\b", line)
                or re.search(r"\w*(?:[lL]abel|[dD]isplay|[tT]ext)\w*\s*[:=]", line)
            ):
                continue
            yield _hit(DefectClass.BINARY_FLOAT_MONEY, unit, match.start(), match.end())
            break


Rule = Callable[[Program, Context], Iterator[Hit]]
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
    program = Program(tuple(f for f in files if not f.is_test))
    seen: dict[tuple[DefectClass, str, int], Hit] = {}
    for rule in RULES:
        for hit in rule(program, context):
            seen.setdefault((hit.defect, hit.file.path, hit.file.line(hit.offset)), hit)
    return tuple(sorted(seen.values(), key=lambda h: (h.file.path, h.offset, h.defect)))
