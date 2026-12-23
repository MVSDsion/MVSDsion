"""GitHub release and update-channel resolution without UI dependencies."""

from __future__ import annotations

import hashlib
import re
import sys
from collections.abc import Mapping
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, TypeIs
from urllib.parse import urlsplit

from packaging.version import InvalidVersion, Version
lazy import requests

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import ClassVar
    from urllib.parse import SplitResult


def _is_object_mapping(value: object) -> TypeIs[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_object_list(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


# MVSDsion: Windows and Linux builds are published as releases of their own, with tags such
# as 'v2.4.2-Linux', and the file name carries the version that was really built
_PLATFORM_TAG = re.compile(r'-(windows|linux|macos)$', re.IGNORECASE)
_ASSET_NAME = re.compile(r'-v?(\d[^-]*)-(windows\.exe|linux)$', re.IGNORECASE)


def _is_platform_asset(name: str) -> bool:
    """Whether a release file is the program for this operating system."""
    lowered = name.lower()
    if sys.platform.startswith('linux'):
        return lowered.endswith('-linux')
    return sys.platform == 'win32' and lowered.endswith('.exe')


def _release_version(tag: str, asset_name: str) -> Version | None:
    """The version a release installs: its file's if named, else the tag's.

    Build metadata such as ``+gabcdef0`` is dropped, or every install of a beta
    would be offered that same beta again.
    """
    named = _ASSET_NAME.search(asset_name)
    for text in (named.group(1) if named else '', _PLATFORM_TAG.sub('', tag.strip())):
        try:
            return Version(Version(text).public)
        except InvalidVersion:
            continue
    return None


class ReleaseCandidate(NamedTuple):
    """A parsed GitHub release eligible for an application update."""

    version: Version
    tag: str
    html_url: str
    asset_url: str = ''  # Direct download URL of this system's program, if the release has one
    is_prerelease: bool = False
    sha256: str = ''  # of that program, from GitHub


class UpdateResolver:
    """Resolve the highest published GitHub release for an installed version."""

    GITHUB_API_ORIGIN: ClassVar[str] = 'https://api.github.com'
    PRERELEASE_PAGE_SIZE: ClassVar[int] = 10

    def __init__(
        self,
        current_version: str,
        repository_url: str,
        *,
        timeout: int = 10,
        offer_prereleases: bool = False,
        program: str = '',
    ) -> None:
        # MVSDsion: the running program file, to recognize a release uploaded under a
        # higher version than the one built into it
        self.program = program
        # MVSDsion: a stable install hears about betas too, marked as such
        self.offer_prereleases = offer_prereleases
        self.current_version = current_version
        self.repository_url = repository_url.rstrip('/')
        self.timeout = timeout

    @cached_property
    def parsed_current_version(self) -> Version | None:
        """Return the installed version, or ``None`` when it is invalid."""
        try:
            return Version(self.current_version)
        except InvalidVersion:
            return None

    @cached_property
    def parsed_repository_url(self) -> SplitResult:
        """Return the repository URL parsed once for all derived endpoints."""
        return urlsplit(self.repository_url)

    @cached_property
    def repository_slug(self) -> str:
        """Return the validated GitHub owner and repository path."""
        parsed = self.parsed_repository_url
        path_parts = parsed.path.strip('/').split('/')
        if parsed.scheme != 'https' or parsed.hostname != 'github.com' or len(path_parts) != 2:
            msg = f'Unsupported GitHub repository URL: {self.repository_url!r}'
            raise ValueError(msg)
        owner, repository = path_parts
        repository = repository.removesuffix('.git')
        if not owner or not repository:
            msg = f'Unsupported GitHub repository URL: {self.repository_url!r}'
            raise ValueError(msg)
        return f'{owner}/{repository}'

    @cached_property
    def releases_page(self) -> str:
        """Return the browser URL for the latest full release."""
        parsed = self.parsed_repository_url
        return f'{parsed.scheme}://{parsed.netloc}/{self.repository_slug}/releases/latest'

    @cached_property
    def latest_release_api(self) -> str:
        """Return the GitHub API endpoint for the latest full release."""
        return f'{self.GITHUB_API_ORIGIN}/repos/{self.repository_slug}/releases/latest'

    @cached_property
    def releases_api(self) -> str:
        """Return the GitHub API endpoint for published release-channel resolution."""
        return f'{self.GITHUB_API_ORIGIN}/repos/{self.repository_slug}/releases'

    @staticmethod
    def display_version(tag: str) -> str:
        """Return a normalized release version for presentation."""
        try:
            return str(Version(tag))
        except InvalidVersion:
            return tag.strip()

    @cached_property
    def prerelease_channel(self) -> bool:
        """Return whether the installed version follows published prereleases."""
        current = self.parsed_current_version
        return current is not None and (current.is_prerelease or current.is_devrelease)

    @cached_property
    def release_api(self) -> str:
        """Return the minimal GitHub API endpoint needed by the current channel."""
        return self.releases_api if self._reads_release_list else self.latest_release_api

    @property
    def _reads_release_list(self) -> bool:
        return self.prerelease_channel or self.offer_prereleases

    def _release_candidate(
        self,
        current: Version,
        release: Mapping[object, object],
        *,
        prerelease_channel: bool,
    ) -> ReleaseCandidate | None:
        """Parse one published GitHub release into an eligible update candidate."""
        if release.get('draft') is True:
            return None
        if not prerelease_channel and release.get('prerelease') is True:
            return None

        tag = release.get('tag_name')
        if not isinstance(tag, str):
            return None

        asset_name, asset_url, sha256, has_programs = self._platform_asset(release)
        if has_programs and not asset_url:
            return None  # published for another operating system only
        candidate = _release_version(tag, asset_name)
        if candidate is None or candidate <= current:
            return None

        html_value = release.get('html_url')
        html_url = html_value.strip() if isinstance(html_value, str) else ''
        return ReleaseCandidate(
            version=candidate,
            tag=tag,
            html_url=html_url or self.releases_page,
            asset_url=asset_url,
            is_prerelease=candidate.is_prerelease or release.get('prerelease') is True,
            sha256=sha256,
        )

    @staticmethod
    def _platform_asset(release: Mapping[object, object]) -> tuple[str, str, str, bool]:
        """This system's program as (name, URL, SHA-256), and whether the release has files."""
        assets = release.get('assets')
        if not _is_object_list(assets):
            return '', '', '', False
        for asset in assets:
            if not _is_object_mapping(asset):
                continue
            name = asset.get('name')
            url = asset.get('browser_download_url')
            if isinstance(name, str) and isinstance(url, str) and _is_platform_asset(name):
                digest = asset.get('digest')
                sha256 = digest.removeprefix('sha256:') if isinstance(digest, str) else ''
                return name, url.strip(), sha256, True
        return '', '', '', bool(assets)

    def _published_version(self, releases: Sequence[object]) -> Version | None:
        """The version under which the running program file itself was published."""
        try:
            with Path(self.program).open('rb') as handle:
                own = hashlib.file_digest(handle, 'sha256').hexdigest()
        except OSError:
            return None
        for release in releases:
            if _is_object_mapping(release):
                name, _url, sha256, _files = self._platform_asset(release)
                if sha256 == own:
                    return _release_version(str(release.get('tag_name')), name)
        return None

    def select_update(self, release_data: object) -> ReleaseCandidate | None:
        """Select the highest eligible release for the installed update channel."""
        current = self.parsed_current_version
        if current is None:
            return None

        releases: Sequence[object]
        if _is_object_mapping(release_data):
            releases = (release_data,)
        elif _is_object_list(release_data):
            releases = release_data
        else:
            return None

        found = self._newest(current, releases)
        if found is not None and self.program:
            published = self._published_version(releases)
            if published is not None and published > current:
                return self._newest(published, releases)
        return found

    def _newest(self, current: Version, releases: Sequence[object]) -> ReleaseCandidate | None:
        follows_prereleases = current.is_prerelease or current.is_devrelease
        candidates: list[ReleaseCandidate] = []
        for release in releases:
            if not _is_object_mapping(release):
                continue
            candidate = self._release_candidate(
                current,
                release,
                prerelease_channel=follows_prereleases or self.offer_prereleases,
            )
            if candidate is not None:
                candidates.append(candidate)
        if not candidates:
            return None

        # A stable install gets a newer stable release before any beta
        if not follows_prereleases:
            candidates = [c for c in candidates if not c.is_prerelease] or candidates
        return max(candidates, key=lambda candidate: candidate.version)

    def check(self) -> ReleaseCandidate | None:
        """Fetch GitHub releases and resolve an available update, if any."""
        try:
            response = requests.get(
                self.release_api,
                timeout=self.timeout,
                headers={'Accept': 'application/vnd.github+json'},
                params=(
                    {'per_page': self.PRERELEASE_PAGE_SIZE} if self._reads_release_list else None
                ),
            )
            response.raise_for_status()
            release_data = response.json()
        except requests.RequestException, ValueError:
            return None
        return self.select_update(release_data)
