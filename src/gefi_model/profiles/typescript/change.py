"""Review a change: which checks does it take away or weaken?

Judging one version of a file needs a guess about what should be there. A change shows what was there. This reader
compares two versions and lists the checks, exact amounts, stable keys and shared names that the new one lacks. It
does not know why they went. Every note is a question for the reviewer, and a change without notes is not a safe one.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Literal

from gefi_model.profiles.typescript.source import SourceFile, closing

Kind = Literal[
    "check_removed", "check_changed", "guard_call_removed", "scope_removed", "result_ignored", "input_trusted",
    "amount_inexact", "key_changed", "name_changed",
]  # fmt: skip

_OPERAND = (
    r"[\w$.?!]+(?:\([^()\n]*(?:\([^()\n]*\)[^()\n]*)*\))?(?:\??\.[\w$]+(?:\([^()\n]*\))?)*|[\"'`][^\"'`\n]*[\"'`]"
)
_COMPARISON = re.compile(rf"({_OPERAND})\s*(===?|!==?|<=|>=|(?<![=<])<(?![<=])|(?<![=>-])>(?![>=]))\s*({_OPERAND})")
_CONDITION = re.compile(r"\b(?:if|while)\s*\(")
_GUARD_CALL = re.compile(
    r"\b(?:require|assert|authori[sz]e|ensure|verify|check|guard|demand|permit|validate|enforce|must|allow|admit|claim"
    r"|lock|only)\w*\s*\(|\b\w+(?:Only|OrThrow|Allowed|Permitted)\s*\("
)
_SCOPE_KEY = re.compile(
    r"\b(\w*(?:[oO]rg|[tT]enant|[wW]orkspace|[aA]ccount|[oO]wner|[uU]ser|[sS]eller|[sS]tatus|[sS]tate|[vV]ersion"
    r"|[pP]arent|[rR]evision|[eE]xpected|[pP]ermission|[rR]ole|[sS]cope|[gG]uard|[aA]uth)\w*|\w+(?:Id|_id))"
    r"\s*(?::\s*([\w.?!]+|[\"'][\w:.-]+[\"']))?\s*(?=[,}])"
)
_CLIENT = re.compile(
    r"\.req\.(?:param|query|header|json)\s*\(|\bsearchParams\.get\s*\(|\bheaders\.get\s*\(|\b(?:body|input|payload|query)"
    r"\??\.\w+|\b(?:request|req)\.json\s*\("
)
_KEY = re.compile(
    r"[\"']?\b(\w*(?:[iI]dempoten|[dD]edup)[\w-]*|\w*(?:_k|K)ey|key)[\"']?\s*(?:\?\?=|=(?![=>])|:(?!:))\s*([^\n]+)"
)
_WORD = re.compile(r"[\"']([\w-]+)[\"']|(?:^|[{,(\s])([a-z]\w*)\s*(?=:)", re.MULTILINE)


_SQL = re.compile(r"\b(?:SELECT|UPDATE|DELETE FROM|INSERT INTO|ON CONFLICT|WHERE)\b")
_SQL_CONDITION = re.compile(
    r"\b([\w.\"]+\s*(?:=|<>|!=|<=|>=|<|>|\bIS(?:\s+NOT)?\b|\b(?:NOT\s+)?IN\b|\bLIKE\b)\s*(?:\([^()]*\)|[\w.?$:']+))"
)


@dataclass(frozen=True)
class Note:
    kind: Kind
    path: str
    line: int
    """In the new version. For something removed, the line that now follows it."""
    before: str
    after: str
    """What replaced it, or an empty string."""

    def to_json(self) -> dict[str, object]:
        return {"kind": self.kind, "path": self.path, "line": self.line, "before": self.before, "after": self.after}


@dataclass(frozen=True)
class _Atom:
    kind: Kind
    text: str
    line: int
    words: frozenset[str]


def _normal(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("?.", ".").replace("!.", ".")).strip()


def _words(text: str) -> frozenset[str]:
    return frozenset(w for w in re.findall(r"\w+", text) if len(w) > 1 and not w.isdigit())


def _split(text: str) -> Iterator[tuple[int, str]]:
    """The parts of a condition between `&&`, `||` and outer brackets."""
    index = start = 0
    while index < len(text):
        if text[index] in "([{":
            index = closing(text, index)
        elif text[index : index + 2] in ("&&", "||"):
            yield start, text[start:index]
            index = start = index + 2
        else:
            index += 1
    yield start, text[start:]


def _atoms(file: SourceFile) -> list[_Atom]:
    found: list[_Atom] = []
    code, bare = file.code, file.bare

    def add(kind: Kind, text: str, offset: int) -> None:
        normal = _normal(text)
        found.append(_Atom(kind, normal, file.line(offset), _words(normal)))

    covered: set[int] = set()
    for match in _COMPARISON.finditer(code):
        if match[1] in ("typeof",) or bare[match.start(2)] == " ":
            continue
        add("check_changed", match.group(), match.start())
        covered.add(file.line(match.start()))
    for match in _CONDITION.finditer(bare):
        end = closing(bare, match.end() - 1) - 1
        for start, part in _split(bare[match.end() : end]):
            offset = match.end() + start
            words = code[offset : offset + len(part)]
            if part.strip() and not _COMPARISON.search(words):
                add("check_changed", words, offset + len(part) - len(part.lstrip()))
    for match in _GUARD_CALL.finditer(bare):
        if not re.search(
            r"\b(?:function|async)\s+$|^\s*(?:private\s+|public\s+)?$", bare[: match.start()].split("\n")[-1]
        ) or bare[closing(bare, match.end() - 1) :].lstrip()[:1] not in ("{", ":"):
            add("guard_call_removed", code[match.start() : closing(bare, match.end() - 1)], match.start())
    for match in re.finditer(r"\breturn\b([^;\n]*(?:&&|\|\|)[^;]*)", bare):
        for start, part in _split(match[1]):
            offset = match.start(1) + start
            words = code[offset : offset + len(part)]
            if part.strip() and not _COMPARISON.search(words) and "=>" not in part:
                add("check_changed", words, offset + len(part) - len(part.lstrip()))
    # Statements in SQL keep their conditions in text.
    for match in re.finditer(r"[\"'`]", bare):
        end = bare.find(bare[match.start()], match.end())
        text = code[match.end() : end] if end > 0 else ""
        if not _SQL.search(text) or not re.search(r"\b(?:WHERE|ON CONFLICT)\b", text):
            continue
        for clause in re.finditer(
            r"\b(?:WHERE|ON|HAVING)\b(?!\s+CONFLICT)(.*?)(?=\b(?:SET|GROUP|ORDER|LIMIT|RETURNING|WHERE)\b|$)",
            text,
            re.DOTALL,
        ):
            for condition in _SQL_CONDITION.finditer(clause[1]):
                add("check_changed", condition[1], match.end() + clause.start(1) + condition.start())
    for match in re.finditer(r"[({,]\s*(?=\{)", bare):
        end = closing(bare, match.end())
        block = code[match.end() + 1 : end]
        if "\n\n" in block or len(block) > 600:
            continue
        for key in _SCOPE_KEY.finditer(block):
            add("scope_removed", f"{key[1]}: {key[2] or key[1]}", match.end() + 1 + key.start())
    return found


def _place(before: SourceFile, after: SourceFile, line: int) -> int:
    """The line of the new version that stands where `line` stood."""
    old, new = before.text.split("\n"), after.text.split("\n")
    for tag, i, k, j, m in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if i <= line - 1 < k:
            return min(j + (line - 1 - i if tag == "equal" else min(line - 1 - i, max(m - j - 1, 0))) + 1, len(new))
    return len(new)


def _edits(before: SourceFile, after: SourceFile) -> Iterator[tuple[int, list[str], int, list[str]]]:
    old, new = before.code.split("\n"), after.code.split("\n")
    for tag, i, k, j, m in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "equal":
            yield i + 1, old[i:k], j + 1, new[j:m]


def _line_notes(path: str, before: SourceFile, after: SourceFile) -> Iterator[Note]:
    for _, old, start, new in _edits(before, after):
        gone, came = "\n".join(old), "\n".join(new)

        def at(pattern: str | re.Pattern[str], start: int = start, new: list[str] = new) -> int:
            return next((start + n for n, line in enumerate(new) if re.search(pattern, line)), start)

        exact = r"\bBigInt\b|\b\d+n\b|\bbigint\b|\b(?:Decimal|Money)\b"
        inexact = r"\bNumber\s*\(|\bparseFloat\s*\(|\bMath\.(?:round|floor|ceil|trunc)\s*\(|\.toFixed\s*\(|\b0?\.\d+\b"
        lost = len(re.findall(exact, gone)) > len(re.findall(exact, came))
        gained = len(re.findall(inexact, came)) > len(re.findall(inexact, gone))
        if (lost and re.search(inexact, came)) or (
            gained and re.search(r"parseFloat|\*\s*100\b|/\s*100\b|\*\s*0?\.\d", came)
        ):
            yield Note("amount_inexact", path, at(inexact), _normal(gone)[:300], _normal(came)[:300])
        for wide in re.finditer(r"(?m)^.*(?:\bif\s*\(|\breturn\b|=).*\|\|.*$", came):
            if gone.count("||") < came.count("||") and _words(wide.group()) & _words(gone):
                yield Note(
                    "check_changed", path, at(re.escape(wide.group())), _normal(gone)[:300], _normal(wide.group())[:300]
                )
                break
        used = "\n".join(
            m.group() for m in re.finditer(r"\b(?:if|while)\s*\([^\n]*|\.(?:has|get|some|find)\s*\([^\n]*", after.code)
        )
        for name, value in re.findall(r"\b(?:const|let)\s+(\w+)\s*(?::[^=;\n]+)?=\s*([^;\n]+)", came):
            previous = re.search(rf"\b(?:const|let)\s+{name}\s*(?::[^=;\n]+)?=\s*([^;\n]+)", gone)
            if previous and _normal(previous[1]) != _normal(value) and re.search(rf"\b{name}\b", used):
                yield Note("check_changed", path, at(rf"\b{name}\b"), _normal(previous[1])[:300], _normal(value)[:300])
        ignored = re.search(r"\b(?:const|let)\s+\w+\s*=\s*(await\s+)?([\w.#]+)\(", gone)
        if ignored and re.search(rf"(?m)^\s*(?:await\s+)?{re.escape(ignored[2])}\(", came):
            yield Note("result_ignored", path, at(re.escape(ignored[2])), _normal(gone)[:300], _normal(came)[:300])
        old_keys = dict(_KEY.findall(gone))
        for match in _KEY.finditer(came):
            previous = old_keys.get(match[1])
            if (previous is not None and _normal(previous) != _normal(match[2])) or (
                "??=" in gone and "??=" not in came
            ):
                yield Note(
                    "key_changed",
                    path,
                    at(re.escape(match[1])),
                    _normal(previous or gone)[:300],
                    _normal(match[2])[:300],
                )
                break
        spread = r"\.\.\.\s*(\w*(?:form|body|input|payload|data|json|patch|params|fields)\w*)"
        if (moved := re.search(spread, came, re.IGNORECASE)) and after.code.count(moved.group()) >= 1:
            # In an object literal the last value wins, so a spread below a fixed field can replace it.
            place = at(re.escape(moved.group()))
            above = after.code.split("\n")[max(0, place - 8) : place - 1]
            fixed = [x for x in above if _SCOPE_KEY.search(x.strip() + "}")]
            if fixed and before.code.find(fixed[-1].strip()) > before.code.find(moved.group()) >= 0:
                yield Note("input_trusted", path, place, fixed[-1].strip()[:300], moved.group())
        owner = [f.name for f in after.functions if f.start <= after.text.find(came) < f.end] if came.strip() else []
        old_parts, new_parts = (re.findall(r"\$\{([^}]*)\}", x) for x in (gone, came))
        if any(re.search(r"[kK]ey$|[iI]dempoten", name) for name in owner) and old_parts != new_parts and new_parts:
            yield Note("key_changed", path, start, _normal(gone)[:300], _normal(came)[:300])
        fresh = r"randomUUID\(|Date\.now\(|Math\.random\(|\bnanoid\(|\b(?:attempt|retry|tries)\b"
        if (made := re.search(fresh, came)) and not re.search(fresh, gone) and re.search(r"[kK]ey", came):
            yield Note("key_changed", path, at(re.escape(made.group())), _normal(gone)[:300], _normal(came)[:300])
        sources = [m.group() for m in _CLIENT.finditer(came) if m.group() not in gone]
        named = re.search(
            r"\b\w*(?:[oO]rg|[tT]enant|[wW]orkspace|[aA]ccount|[oO]wner|[rR]ole|[uU]ser|[sS]eller)\w*", came
        )
        if sources and named and old:
            yield Note("input_trusted", path, at(re.escape(sources[0])), _normal(gone)[:300], _normal(came)[:300])


def _names(files: Mapping[str, SourceFile]) -> Counter[str]:
    return Counter(a or b for file in files.values() for a, b in _WORD.findall(file.code))


def _renamed(path: str, before: SourceFile, after: SourceFile, old: Counter[str], new: Counter[str]) -> Iterator[Note]:
    """A quoted value or a field name is replaced here, while other places still use the old one."""
    for _, was, start, now in _edits(before, after):
        gone = {a or b for a, b in _WORD.findall("\n".join(was))}
        came = {a or b for a, b in _WORD.findall("\n".join(now))}
        for name in sorted(gone - came):
            fresh = sorted(n for n in came - gone if not old[n])
            if new[name] and fresh:
                line = next(
                    (start + n for n, text in enumerate(now) if re.search(rf"\b{re.escape(fresh[0])}\b", text)), start
                )
                yield Note("name_changed", path, line, name, fresh[0])
                break


def review_change(before: Mapping[str, str], after: Mapping[str, str]) -> tuple[Note, ...]:
    """Notes on the files that differ. A check that moved to another given file is not reported."""
    old = {p: SourceFile(p, t) for p, t in before.items()}
    new = {p: SourceFile(p, t) for p, t in after.items()}
    old_atoms = {p: _atoms(f) for p, f in old.items() if not f.is_test}
    new_atoms = {p: _atoms(f) for p, f in new.items() if not f.is_test}
    lost = Counter((a.kind, a.text) for atoms in old_atoms.values() for a in atoms)
    lost.subtract(Counter((a.kind, a.text) for atoms in new_atoms.values() for a in atoms))
    gained = {key: -count for key, count in lost.items() if count < 0}
    old_names, new_names = _names(old), _names(new)
    notes: list[Note] = []
    for path, file in old.items():
        if path not in new or file.is_test or file.text == new[path].text:
            continue
        touched = {start + n for start, was, _, _ in _edits(file, new[path]) for n in range(len(was))}
        came = [a for a in new_atoms[path] if gained.get((a.kind, a.text))]
        for atom in old_atoms[path]:
            if atom.line not in touched or lost[(atom.kind, atom.text)] <= 0:
                continue
            place = _place(file, new[path], atom.line)
            lost[(atom.kind, atom.text)] -= 1
            near = [a for a in came if a.kind == atom.kind and abs(a.line - place) <= 6 and a.words & atom.words]
            heir = max(near, key=lambda a: len(a.words & atom.words), default=None)
            if heir and atom.kind == "scope_removed":
                continue
            if heir:
                notes.append(Note(atom.kind, path, heir.line, atom.text, heir.text))
            else:
                kind: Kind = "check_removed" if atom.kind == "check_changed" else atom.kind
                notes.append(Note(kind, path, place, atom.text, ""))
        notes += _line_notes(path, file, new[path])
        notes += _renamed(path, file, new[path], old_names, new_names)
    unique = {(n.kind, n.path, n.line): n for n in reversed(notes)}
    return tuple(sorted(unique.values(), key=lambda n: (n.path, n.line, n.kind)))


__all__ = ["Kind", "Note", "review_change"]
