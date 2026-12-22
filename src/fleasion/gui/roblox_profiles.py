"""Public Roblox data shown on MVSDsion's Accounts tab. No cookie is sent."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import requests

COUNTS = (('friends', 'Friends'), ('followers', 'Followers'), ('followings', 'Following'))


@dataclass
class Profile:
    """Public Roblox data of one account."""

    user_id: int
    display: str
    head: bytes = b''
    # Only loaded for the account in use
    body: bytes = b''
    joined: str = ''
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        return bool(self.body and self.joined) and len(self.counts) == len(COUNTS)


# username (lower case) -> profile; kept for the session
profiles: dict[str, Profile] = {}


def _thumbnails(session: requests.Session, kind: str, size: str, ids: list[int]) -> dict[int, bytes]:
    thumbs = session.get(
        f'https://thumbnails.roblox.com/v1/users/{kind}',
        params={'userIds': ','.join(map(str, ids)), 'size': size, 'format': 'Png'},
        timeout=10,
    ).json().get('data', [])
    return {
        int(thumb['targetId']): session.get(thumb['imageUrl'], timeout=10).content
        for thumb in thumbs
        if thumb.get('state') == 'Completed' and thumb.get('imageUrl')
    }


def _failures() -> tuple[type[Exception], ...]:
    import requests

    return (requests.RequestException, ValueError, KeyError, TypeError, AttributeError)


def open_session() -> requests.Session:
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util import Retry

    session = requests.Session()
    session.trust_env = False
    # Some firewalls refuse the first connection to a host and allow the next one
    session.mount('https://', HTTPAdapter(max_retries=Retry(total=4, backoff_factor=0.3)))
    return session


def load_profiles(session: requests.Session, names: list[str]) -> None:
    """Names, IDs and headshots of the accounts not known yet."""
    missing = [name for name in names if name.lower() not in profiles]
    if not missing:
        return
    with contextlib.suppress(*_failures()):
        users = session.post(
            'https://users.roblox.com/v1/usernames/users',
            json={'usernames': missing, 'excludeBannedUsers': False},
            timeout=10,
        ).json().get('data', [])
        found = {
            str(user['requestedUsername']).lower(): Profile(int(user['id']), str(user['displayName']))
            for user in users
        }
        if found:
            heads = _thumbnails(session, 'avatar-headshot', '150x150', [p.user_id for p in found.values()])
            for profile in found.values():
                profile.head = heads.get(profile.user_id, b'')
            profiles.update(found)


def load_details(session: requests.Session, profile: Profile) -> None:
    """What only the profile panel shows: full avatar, counts and join date."""
    uid = profile.user_id
    with contextlib.suppress(*_failures()):
        profile.body = _thumbnails(session, 'avatar', '352x352', [uid]).get(uid, b'')
    for kind, _label in COUNTS:
        with contextlib.suppress(*_failures()):
            url = f'https://friends.roblox.com/v1/users/{uid}/{kind}/count'
            profile.counts[kind] = int(session.get(url, timeout=10).json()['count'])
    with contextlib.suppress(*_failures()):
        created = session.get(f'https://users.roblox.com/v1/users/{uid}', timeout=10).json()['created']
        profile.joined = f'{datetime.fromisoformat(created):%b %d, %Y}'
