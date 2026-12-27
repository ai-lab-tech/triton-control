"""Find API changes between releases, including restores and switches between branches."""

from collections import defaultdict
from dataclasses import dataclass, field

from app.core.canonical import digest
from app.db.entities import CatalogReleaseEntity


@dataclass
class ReleaseChanges:
    # Each path contains the child digest of every breaking edge, in traversal order.
    paths: dict[str, list[str]] = field(default_factory=dict)
    blocked: list[str] = field(default_factory=list)


def release_changes(rows: list[CatalogReleaseEntity], active: str, candidates: set[str]) -> ReleaseChanges:
    origins: dict[str, list[str]] = defaultdict(list)
    parents = {}
    breaking = set()
    for row in rows:
        lineage = row.snapshot.get("lineage") or {}
        if lineage.get("origin"):
            origins[digest(lineage["origin"])].append(row.digest)
        if lineage.get("replaces_release"):
            parents[row.digest] = digest(lineage["replaces_release"])
        if (lineage.get("handoff") or {}).get("breaking_api_change"):
            breaking.add(row.digest)

    # A release describes the change from its parent, whichever way we cross it.
    edges: dict[str, list[tuple[str, str]]] = defaultdict(list)
    ambiguous = {key for group in origins.values() if len(group) > 1 for key in group}
    for child, ref in parents.items():
        if len(origins[ref]) == 1 and child not in ambiguous:
            parent = origins[ref][0]
            edges[parent].append((child, child))
            edges[child].append((parent, child))

    paths: dict[str, list[str]] = {active: []}
    pending = [(active, "")]
    cyclic = False
    while pending:
        current, previous_edge = pending.pop()
        for other, edge in edges[current]:
            if edge == previous_edge:
                continue
            if other in paths:
                cyclic = True
                continue
            paths[other] = paths[current] + [edge] if edge in breaking else paths[current]
            pending.append((other, edge))

    result = ReleaseChanges()
    for key in sorted(candidates - {active}):
        if cyclic or active in ambiguous or key in ambiguous:
            result.blocked.append(key)
        elif key in paths:
            if paths[key]:
                result.paths[key] = paths[key]
        elif key in parents or active in parents:
            # At least one release declares a predecessor but no path proves compatibility.
            result.blocked.append(key)
        elif key in breaking:
            # Older releases can declare an API change without recording a predecessor.
            result.paths[key] = [key]
    return result
