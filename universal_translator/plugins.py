"""Shared protocol for the original single-resource workspace."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Entry:
    key: str
    source: str
    context: str
    tokens: tuple[str, ...] = ()
    existing: str = ''


@dataclass(frozen=True)
class Scan:
    entries: list[Entry]
    terms: list[tuple[str, str]]


class ReaderWriter(Protocol):
    name: str
    game: str
    language: str
    extensions: tuple[str, ...]
    help: str
    reuse_source: bool

    def scan(self, name: str, source: bytes) -> Scan: ...
    def validate(self, entry: Entry, translation: str) -> None: ...
    def write(self, name: str, source: bytes, translations: dict[str, str]) -> tuple[str, bytes]: ...


PLUGINS: dict[str, ReaderWriter] = {}
