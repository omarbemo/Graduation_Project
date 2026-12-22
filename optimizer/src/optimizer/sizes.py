"""VM sizes we know. The price API has no hardware figures, so they are kept as data."""
import json
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files


@dataclass(frozen=True)
class VmSize:
    name: str
    vcpus: int
    memory_gib: int
    network_mbps: int
    temp_disk: bool


@lru_cache
def vm_sizes() -> dict[str, VmSize]:
    text = (files("optimizer") / "data" / "vm_sizes.json").read_text(encoding="utf-8")
    return {name: VmSize(name, **spec) for name, spec in json.loads(text).items()}
