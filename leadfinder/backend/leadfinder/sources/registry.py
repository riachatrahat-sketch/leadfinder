from __future__ import annotations

from leadfinder.sources.base import SourceAdapter, SourceInfo


class SourceRegistry:
    """Holds the adapters enabled for this deployment. The rest of the app only
    looks sources up by key, so adding a source never changes calling code."""

    def __init__(self) -> None:
        self._adapters: dict[str, SourceAdapter] = {}

    def register(self, adapter: SourceAdapter) -> None:
        if adapter.key in self._adapters:
            raise ValueError(f"Source '{adapter.key}' is already registered")
        self._adapters[adapter.key] = adapter

    def get(self, key: str) -> SourceAdapter:
        try:
            return self._adapters[key]
        except KeyError:
            raise KeyError(f"Unknown source '{key}'") from None

    def keys(self) -> list[str]:
        return list(self._adapters)

    def infos(self) -> list[SourceInfo]:
        return [a.info() for a in self._adapters.values()]
