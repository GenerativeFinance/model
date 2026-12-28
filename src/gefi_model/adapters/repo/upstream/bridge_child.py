# mypy: ignore-errors
"""Child half of the bridge. Runs as `python -I bridge_child.py <package dir> <operation> <request> <result>`.

It imports the unpacked upstream package and nothing from this repository. Upstream has no JavaScript entry in its
language table, although its TypeScript scanner reads JavaScript. `index` adds the four suffixes to the table for this
process only; the index records the table in `config.languages`, so its digest shows the difference.
"""

import json
import sys

JAVASCRIPT = (".js", ".mjs", ".cjs", ".jsx")
CODE = (".py", ".ts", ".tsx", ".mts", ".cts", ".rs", ".sql", *JAVASCRIPT)


def share_blobs(source):
    """Let every GitTree in this process reuse blobs that one of them has already read and re-hashed.

    Upstream reads one file per Git process, thousands of times. The first such read fetches all code files in one
    batch instead, through upstream's own reader, which checks each blob against its id.
    """
    seen, read, read_many = {}, source.GitTree.read, source.GitTree.read_many
    fetched = set()

    def shared_read(self, path):
        entry = self.entries.get(path)
        if entry and entry.blob not in seen and path.endswith(CODE) and self.commit not in fetched:
            fetched.add(self.commit)
            shared_read_many(self, [p for p, e in self.entries.items() if p.endswith(CODE) and e.blob not in seen])
        return seen[entry.blob] if entry and entry.blob in seen else read(self, path)

    def shared_read_many(self, paths):
        found = read_many(self, paths)
        seen.update({self.entries[p].blob: data for p, data in found.items()})
        return found

    source.GitTree.read, source.GitTree.read_many = shared_read, shared_read_many


def share_masks(symbols):
    """Blank the strings and comments of a text once. Upstream does it for the graph and again for the routes."""
    seen, mask = {}, symbols.mask_typescript

    def shared(text):
        if text not in seen:
            seen[text] = mask(text)
        masked, spans = seen[text]
        return masked, list(spans)

    symbols.mask_typescript = shared


def index(request):
    import gc

    from intelligence.repo_index import source

    # The syntax trees hold no reference cycles worth collecting, and the process ends after one answer.
    gc.disable()

    share_blobs(source)
    from intelligence.repo_index import graph as G
    from intelligence.repo_index import index as I
    from intelligence.repo_index import migrations as M
    from intelligence.repo_index import routes as R
    from intelligence.repo_index import symbols as S

    share_masks(S)
    if request.get("javascript", True):
        S.LANGUAGES.update(dict.fromkeys(JAVASCRIPT, "typescript"))
    repo, commit = request["repo"], request["commit"]
    include, exclude = tuple(request["include"]), tuple(I.DEFAULT_EXCLUDE) + tuple(request.get("exclude", ()))
    cache, reused = {}, None
    if request.get("previous"):
        with open(request["previous"], "rb") as handle:
            previous = json.load(handle)
        config = I.config_of(include, exclude, I.MAX_BLOB_BYTES)
        if I.seal(previous)["digest"] == previous.get("digest") and previous["config"] == config:
            for r in previous["files"]:
                if r["blob"]:
                    cache[
                        I.record_cache_key(r["path"], r["mode"], r["blob"], S.EXTRACTOR_VERSION, config["maxBlobBytes"])
                    ] = r
            before = len(cache)
    built = I.build_index(repo, commit, include, exclude, cache=cache)
    if request.get("previous") and cache:
        reused = before
    graph = G.build_graph(repo, commit, include, exclude, tuple(request.get("python_roots", ())), index=built)
    routes = R.build_routes(repo, commit, include, exclude, graph=graph)
    migrations = M.build_migrations(repo, commit, include, exclude)
    return {"index": built, "graph": graph, "routes": routes, "migrations": migrations, "cachedRecords": reused}


def ci_import(request):
    """Unpack one artifact into quarantine, verify it, and return redacted facts. The quarantine never outlives this."""
    from pathlib import Path

    from intelligence import assertions as A
    from intelligence import bounded_archive, bundle, canonical, fingerprints, manifest, redaction

    out = {
        "verdict": None, "findings": [], "manifest_sha256": None, "manifest_schema": None, "lane": None,
        "report_error": None, "source_sha256": None, "report_status": None, "checks": [], "uncovered": [],
        "assertions": [], "redactions": 0,
        "policies": {
            "normalization": fingerprints.NORMALIZATION, "redaction": redaction.CONTRACT,
            "extraction": bounded_archive.CONTRACT,
        },
    }  # fmt: skip
    redactor = redaction.Redactor()

    def clean(value):
        if value is None:
            return None
        text, found = redactor.redact_text(str(value))
        out["redactions"] += sum(found.values())
        return "[REDACTED:residual]" if redactor.scan(text) else text

    root = Path(request["quarantine"])
    root.mkdir(mode=0o700)
    try:
        report = bounded_archive.extract_to_quarantine(Path(request["archive"]).read_bytes(), root)
    except bounded_archive.ArchiveRefused as error:
        out.update(verdict="rejected", findings=[{"code": error.reason}])
        return out
    folder = Path(report["quarantine"])
    try:
        checked = manifest.verify(str(folder), request["expected"])
        # A finding may name a path from the archive, never its content.
        out["findings"] = [
            {k: clean(v) for k, v in f.items() if k in ("code", "field", "path")} for f in checked["findings"]
        ]
        out.update(verdict=checked["verdict"], manifest_sha256=checked["manifest_sha256"], lane=checked["lane"])
        if checked["manifest_sha256"]:
            out["manifest_schema"] = canonical.strict_loads((folder / manifest.MANIFEST_NAME).read_bytes())["schema"]
        if checked["verdict"] != "verified":
            return out
        raw = (folder / f"{checked['lane']}.json").read_bytes()
        try:
            lane = fingerprints.parse_report(raw)
        except fingerprints.ReportInvalid as error:
            out["report_error"] = error.reason
            return out
        prints = {f["check"]: f for f in fingerprints.fingerprints(raw)}
        out.update(source_sha256=lane["source_sha256"], report_status=lane["status"])
        for check in lane["checks"]:
            f = prints.get(check["name"]) or {}
            failure = check.get("failure") or {}
            line = failure.get("line")
            out["checks"].append(
                {
                    "name": check["name"], "status": check["status"], "counts": check.get("counts"),
                    "exit_code": check["exit_code"] if type(check.get("exit_code")) is int else None,
                    "kind": clean(f.get("kind")), "fingerprint": f.get("fingerprint"),
                    "test_id": clean(failure.get("test_id")), "file": clean(failure.get("file")),
                    "line": line if type(line) is int and line > 0 else None,
                    "message": clean(failure.get("message") or check.get("reason")),
                }
            )  # fmt: skip
        documents = {}
        for item in checked["artifacts"]:
            if item["path"].endswith(".json"):
                try:
                    documents[item["path"]] = canonical.strict_loads((folder / item["path"]).read_bytes())
                except canonical.CanonicalError:
                    out["findings"].append({"code": "document_malformed", "path": clean(item["path"])})
        entries = (documents.get("coverage.json") or {}) if isinstance(documents.get("coverage.json"), dict) else {}
        out["uncovered"] = [
            {"check": clean(e.get("check")), "state": clean(e.get("state"))}
            for e in entries.get("entries", [])
            if isinstance(e, dict) and e.get("state") not in ("passed", "not_passed")
        ]
        by_digest = {item["sha256"]: item["path"] for item in checked["artifacts"]}
        for path in sorted(documents):
            document = documents[path]
            if not isinstance(document, dict) or document.get("schema") != A.SCHEMA:
                continue
            source = document.get("source") if isinstance(document.get("source"), dict) else {}
            bound = bundle.bind(checked, document, source_path=by_digest.get(source.get("sha256"), "absent"))
            row = {"path": clean(path), "group": clean(document.get("group")), "binding": bound["verdict"]}
            row["findings"] = [f["code"] for f in bound["findings"]]
            if bound["verdict"] == "bound":
                result = A.compare(document, (request.get("expected_ids") or {}).get(document.get("group")))
                known = {r["id"]: r for r in document["assertions"]}
                row["verdict"] = result["verdict"]
                row["counts"] = {k: len(result[k]) for k in (*A.OUTCOMES, "missing", "unexpected")}
                row["missing"] = result["missing"][:100]
                row["failed"] = [
                    {"id": i, "file": clean(known[i]["file"]), "path": [clean(t) for t in known[i]["path"]]}
                    for i in result["failed"][:100]
                ]
            out["assertions"].append(row)
        return out
    finally:
        bounded_archive.remove_quarantine(report, root)


def main():
    package, operation, source, target = sys.argv[1:]
    sys.path.insert(0, package)
    with open(source, "rb") as handle:
        request = json.load(handle)
    try:
        answer = {
            "index": index,
            "ci_import": ci_import,
        }[operation](request)
    except Exception as error:  # noqa: BLE001 - typed upstream refusals carry a code; anything else is named by its class
        answer = {
            "refused": getattr(error, "code", None) or getattr(error, "reason", None) or type(error).__name__,
            "detail": str(error)[:400],
        }
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(answer, handle, ensure_ascii=False)


if __name__ == "__main__":
    main()
