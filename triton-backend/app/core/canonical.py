"""Version-one inventory identities and shared canonical JSON helpers."""

from app.schemas.canonical import canonical_bytes as canonical_bytes
from app.schemas.canonical import digest as digest
from app.schemas.lineage import InventoryV1


def inventory_digest(inventory: InventoryV1) -> str:
    data = inventory.model_dump(mode="json")
    data["files"] = sorted(data["files"], key=lambda item: item["path"].encode("utf-8"))
    return digest(data)
