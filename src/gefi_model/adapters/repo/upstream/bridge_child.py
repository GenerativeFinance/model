# mypy: ignore-errors
"""Child half of the bridge. Runs as `python -I bridge_child.py <package dir> <operation> <request> <result>`.

It imports the unpacked upstream package and nothing from this repository. Upstream has no JavaScript entry in its
language table, although its TypeScript scanner reads JavaScript. `index` adds the four suffixes to the table for this
process only; the index records the table in `config.languages`, so its digest shows the difference.
"""

import json
import sys

JAVASCRIPT = (".js", ".mjs", ".cjs", ".jsx")


def share_blobs(source):
    """Let every GitTree in this process reuse blobs that one of them has already read and re-hashed."""
    seen, read, read_many = {}, source.GitTree.read, source.GitTree.read_many

    def shared_read(self, path):
        entry = self.entries.get(path)
        return seen[entry.blob] if entry and entry.blob in seen else read(self, path)

    def shared_read_many(self, paths):
        found = read_many(self, paths)
        seen.update({self.entries[p].blob: data for p, data in found.items()})
        return found

    source.GitTree.read, source.GitTree.read_many = shared_read, shared_read_many


def index(request):
    from intelligence.repo_index import source

    share_blobs(source)
    from intelligence.repo_index import graph as G
    from intelligence.repo_index import index as I
    from intelligence.repo_index import migrations as M
    from intelligence.repo_index import routes as R
    from intelligence.repo_index import symbols as S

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


def bundle(request):
    from pathlib import Path

    from intelligence import fingerprints, manifest

    folder = Path(request["dir"])
    result = manifest.verify(str(folder), request["expected"])
    out = {"verification": result, "manifest_schema": None, "fingerprints": None, "report": None, "report_error": None}
    if result["manifest_sha256"]:
        out["manifest_schema"] = json.loads((folder / manifest.MANIFEST_NAME).read_bytes())["schema"]
    if result["verdict"] == "verified":
        raw = (folder / f"{result['lane']}.json").read_bytes()
        try:
            out["report"] = fingerprints.parse_report(raw)
            out["fingerprints"] = fingerprints.fingerprints(raw)
        except fingerprints.ReportInvalid as error:
            out["report_error"] = error.reason
    return out


def assertions(request):
    from intelligence import assertions as A

    with open(request["path"], "rb") as handle:
        document = json.loads(handle.read())
    if (
        not isinstance(document, dict)
        or document.get("schema") != A.SCHEMA
        or not isinstance(document.get("assertions"), list)
    ):
        return {"refused": "assertions_schema_unknown"}
    return {"comparison": A.compare(document, request.get("expected"))}


def build_bundle(request):
    """Synthetic fixtures only: seal a directory with the upstream manifest builder."""
    from pathlib import Path

    from intelligence import manifest

    value = manifest.build(request["dir"], request["lane"], request["attribution"])
    Path(request["dir"], manifest.MANIFEST_NAME).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    return {"manifest_sha256": value["manifest_sha256"]}


def lessons(request):
    from intelligence.repair import history, retrieval

    target = history.Target(**request["target"])
    result = retrieval.retrieve(
        request["lessons"],
        target=target,
        revision=request["revision"],
        admitted=request["admitted"],
        revoked=request["revoked"],
        locate=lambda revision, t: retrieval.git_locator(request["repo"], revision, t),
    )
    return {"result": result}


def main():
    package, operation, source, target = sys.argv[1:]
    sys.path.insert(0, package)
    with open(source, "rb") as handle:
        request = json.load(handle)
    try:
        answer = {
            "index": index,
            "bundle": bundle,
            "assertions": assertions,
            "lessons": lessons,
            "build_bundle": build_bundle,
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
