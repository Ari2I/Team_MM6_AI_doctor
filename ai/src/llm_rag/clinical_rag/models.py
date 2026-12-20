"""Stable addresses within one imported source snapshot."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Block:
    edition: str
    ordinal: int
    section: str
    locator: str
    text: str
    table_id: str = ""
    row: int = 0
    column: int = 0
    context: str = ""
    context_ordinals: tuple[int, ...] = ()
    search_text: str = ""
    heading_level: int = 0


@dataclass(frozen=True)
class GroupLink:
    """Search candidate only. Proof contains source block ordinals, not a medical verdict."""

    term: str
    proof: tuple[int, ...]
    kind: str
