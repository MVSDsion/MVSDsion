"""The replacement maps the proxy serves from, rebuilt only when a config changes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from fleasion.config.profiles import ConfigProfiles
    from fleasion.config.replacements import FilteredReplacements
    from fleasion.config.types import ReplacementMaps


@dataclass(frozen=True, slots=True)
class ReplacementSnapshot:
    """Replacement maps for one set of enabled configs.

    A new snapshot is made only when the maps are rebuilt, so a reader that
    caches routes derived from them compares snapshots by identity.
    """

    maps: ReplacementMaps
    filtered: FilteredReplacements
    enabled_configs: tuple[str, ...] = ()


class ReplacementSource(Protocol):
    """Where the proxy gets its current replacement maps."""

    @property
    def generation(self) -> int:
        """Bumped whenever the maps may have been rebuilt; cheap to read on every request."""
        ...

    def current(self) -> ReplacementSnapshot:
        """The maps of the enabled configs, rebuilt if a config file changed."""
        ...


type OverlayMaps = tuple[dict[int, int], dict[int, str], dict[int, str]]


class ReplacementOverlay(Protocol):
    """MVSDsion's skins and General rows, laid over the config rules."""

    def replacement_signature(self) -> tuple[object, ...]:
        """Changes whenever :meth:`replacement_maps` would return something new."""
        ...

    def replacement_maps(self) -> OverlayMaps:
        """``(id -> id, id -> CDN URL, id -> local path)`` overrides."""
        ...


def _overlaid(maps: ReplacementMaps, overlay: OverlayMaps) -> ReplacementMaps:
    """Copy of ``maps`` where each overlay entry replaces every config rule for its asset."""
    replacements, removals, cdn_replacements, local_replacements = (
        dict(maps[0]),
        set(maps[1]),
        dict(maps[2]),
        dict(maps[3]),
    )
    extra_ids, extra_cdn, extra_local = overlay
    for source_id, target_id in extra_ids.items():
        removals.discard(source_id)
        cdn_replacements.pop(source_id, None)
        local_replacements.pop(source_id, None)
        replacements[source_id] = target_id
    for source_id, url in extra_cdn.items():
        removals.discard(source_id)
        replacements.pop(source_id, None)
        local_replacements.pop(source_id, None)
        cdn_replacements[source_id] = url
    for source_id, path in extra_local.items():
        removals.discard(source_id)
        replacements.pop(source_id, None)
        cdn_replacements.pop(source_id, None)
        local_replacements[source_id] = path
    return replacements, removals, cdn_replacements, local_replacements


class ReplacementIndex:
    """The maps of the enabled configs, rebuilt when a config file changes.

    An enabled config whose file is gone adds nothing until the profiles
    reconcile it away, so serving a request never scans the configs folder.
    MVSDsion's overlay (skins and General rows) wins over the config rules; it
    invalidates the profiles when it changes, which bumps :attr:`generation`.
    """

    def __init__(self, profiles: ConfigProfiles, overlay: ReplacementOverlay | None = None) -> None:
        self._profiles = profiles
        self._overlay = overlay
        self._snapshot: ReplacementSnapshot | None = None
        self._base_maps: ReplacementMaps | None = None
        self._overlay_signature: tuple[object, ...] | None = None

    @property
    def generation(self) -> int:
        return self._profiles.generation

    def current(self) -> ReplacementSnapshot:
        enabled = tuple(self._profiles.enabled)
        maps, filtered = self._profiles.compiled(enabled)
        overlay_signature = self._overlay.replacement_signature() if self._overlay else None

        snapshot = self._snapshot
        if (
            snapshot is None
            or self._base_maps is not maps
            or snapshot.enabled_configs != enabled
            or overlay_signature != self._overlay_signature
        ):
            served = maps if self._overlay is None else _overlaid(maps, self._overlay.replacement_maps())
            self._base_maps = maps
            self._overlay_signature = overlay_signature
            snapshot = self._snapshot = ReplacementSnapshot(served, filtered, enabled)
        return snapshot
