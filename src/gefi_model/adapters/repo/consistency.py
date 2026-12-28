"""Checks an index against itself and against the commit it was made from.

The digest of an index proves that nobody changed the file. It says nothing about whether its parts fit together, so
each rule below names what every correct index satisfies. A broken rule is an error of the indexer, not of the product.
"""

from __future__ import annotations

from typing import Any

from gefi_model.adapters.repo.query import Index

# Each statement returns the rows that break the rule, as one text column.
RULES: dict[str, str] = {
    "edge_from_unknown_file": "SELECT src FROM edges e WHERE NOT EXISTS (SELECT 1 FROM files f WHERE f.path=e.src)",
    # A document may link to a folder.
    "edge_to_unknown_file": (
        "SELECT src || ' -> ' || dst FROM edges e WHERE dst IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM files f WHERE f.path=e.dst) "
        "AND NOT (kind='doc-ref' AND EXISTS (SELECT 1 FROM files f WHERE f.path >= rtrim(e.dst,'/') || '/' "
        "AND f.path < rtrim(e.dst,'/') || '0'))"
    ),
    "resolved_edge_without_target": "SELECT src || ':' || line FROM edges WHERE status='resolved' AND dst IS NULL",
    "open_edge_with_target": (
        "SELECT src || ':' || line FROM edges WHERE status IN ('unresolved','external') AND dst IS NOT NULL"
    ),
    "edge_after_end_of_file": (
        "SELECT e.src || ':' || e.line FROM edges e JOIN files f ON f.path=e.src WHERE e.line < 1 OR e.line > f.lines"
    ),
    "call_to_unknown_symbol": (
        "SELECT e.src || ':' || e.line || ' ' || e.symbol FROM edges e JOIN files f ON f.path=e.dst "
        "WHERE e.kind='call' AND e.status='resolved' AND e.symbol IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM symbols s WHERE s.uid=e.symbol AND s.file=f.id)"
    ),
    "symbol_outside_its_file": (
        "SELECT f.path || '#' || s.qualname FROM symbols s LEFT JOIN files f ON f.id=s.file "
        'WHERE f.id IS NULL OR s.start < 1 OR s."end" < s.start OR s."end" > f.lines'
    ),
    "unit_outside_its_file": (
        "SELECT f.path || ':' || u.start FROM units u LEFT JOIN files f ON f.id=u.file "
        'WHERE f.id IS NULL OR u.start < 1 OR u."end" < u.start OR u."end" > f.lines'
    ),
    "content_of_a_withheld_file": (
        "SELECT path FROM files f WHERE status <> 'ok' AND (EXISTS (SELECT 1 FROM symbols WHERE file=f.id) "
        "OR EXISTS (SELECT 1 FROM units WHERE file=f.id) OR EXISTS (SELECT 1 FROM edges WHERE src=f.path))"
    ),
    "symbol_id_used_twice": "SELECT uid FROM symbols GROUP BY uid HAVING count(*) > 1",
    "route_in_unknown_file": "SELECT r.path FROM routes r WHERE NOT EXISTS (SELECT 1 FROM files f WHERE f.path=r.file)",
    "table_in_unknown_file": "SELECT t.name FROM tables t WHERE NOT EXISTS (SELECT 1 FROM files f WHERE f.path=t.file)",
    "migration_of_other_content": (
        "SELECT m.file FROM migrations m LEFT JOIN files f ON f.path=m.file WHERE f.blob IS NOT m.blob"
    ),
    "unit_without_search_entry": (
        "SELECT 'units ' || u || ', entries ' || t FROM (SELECT count(*) AS u FROM units), "
        "(SELECT count(*) AS t FROM terms) WHERE u <> t"
    ),
}
SHOWN = 5


def consistency(index: Index) -> dict[str, Any]:
    """Every rule with the number of rows that break it. `consistent` is true only when all rules ran and held."""
    broken: dict[str, dict[str, Any]] = {}
    for name, statement in RULES.items():
        rows = [str(r[0]) for r in index.db.execute(statement)]
        if rows:
            broken[name] = {"rows": len(rows), "examples": sorted(set(rows))[:SHOWN]}
    # The commit decides which files exist and what is in them.
    held = {str(p): (str(m), str(b)) for p, m, b in index.db.execute("SELECT path, mode, blob FROM files")}
    tree = {path: (str(entry[0]), str(entry[1])) for path, entry in index.git.ls_tree(index.commit).items()}
    for name, wrong in (
        ("file_missing_from_index", sorted(tree.keys() - held.keys())),
        ("file_not_in_commit", sorted(held.keys() - tree.keys())),
        ("file_of_another_revision", sorted(p for p in tree.keys() & held.keys() if tree[p] != held[p])),
    ):
        if wrong:
            broken[name] = {"rows": len(wrong), "examples": wrong[:SHOWN]}
    return {
        "commit": index.commit,
        "consistent": not broken,
        "rules": len(RULES) + 3,
        "files": len(held),
        "broken": broken,
    }
