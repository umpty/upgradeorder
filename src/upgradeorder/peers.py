"""Finds out whether the peers of a package agree, before npm looks for a place for it.

npm does that without looking at what is installed already: it takes the newest versions that fit
what the asking package says, and replaces one only when everything in the set allows that. A set
that does not work out stops the installation, also when the versions in the tree would do.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from upgradeorder.model import Kind, Release, Requirement
from upgradeorder.solver import Fact

MOST_STEPS = 500


class Unfinished(Exception):  # noqa: N818 (not an error, the tree itself will tell more)
    """Something is not known, or it went on for too long."""


class Refused(Exception):  # noqa: N818 (an answer, not an error)
    def __init__(self, fact: Fact) -> None:
        super().__init__()
        self.fact = fact


@dataclass
class PeerSet:
    """The set for one requirement of a package."""

    asker: str
    release: Release
    releases: Callable[[str, str], Release | None]
    pick: Callable[[Requirement], str | None]
    fits: Callable[[Requirement, str], bool]
    is_in_the_way: Callable[[Requirement], bool]
    chosen: dict[str, str] = field(default_factory=dict)
    required: set[str] = field(default_factory=lambda: {""})
    steps: int = 0

    def conflict(self, need: Requirement) -> Fact | None:
        try:
            self.add(need, "")
        except Refused as refused:
            return refused.fact
        except Unfinished:
            return None
        return None

    def add(self, need: Requirement, asker: str, other: Requirement | None = None) -> None:
        """Takes a version for a requirement, preferably one that suits the other as well.

        With another one that is what the asker needs, and only that makes it required.
        """
        self.steps += 1
        version = self.pick(need)
        if version is None or self.steps > MOST_STEPS:
            raise Unfinished
        if other and not self.fits(other, version):
            second = self.pick(other)
            if second is not None and self.fits(need, second):
                version = second
        self.chosen[need.name] = version
        if asker in self.required and not (other or need).optional:
            self.required.add(need.name)
        self.add_peers(need.name, version)

    def add_peers(self, name: str, version: str) -> None:
        release = self.releases(name, version)
        if release is None:
            raise Unfinished
        for peer in sorted(peers_of(release), key=lambda one: one.name):
            if self.chosen.get(name) != version:
                return
            self.add_peer(name, version, peer)

    def add_peer(self, name: str, version: str, peer: Requirement) -> None:
        present = self.chosen.get(peer.name)
        if present is not None and self.fits(peer, present):
            return
        direct = next((one for one in self.release.requirements if one.name == peer.name), None)
        if present is None and direct is None:
            if not peer.optional or self.is_in_the_way(peer):
                self.add(peer, name)
            return
        if present is None and direct:
            self.add(direct, name, peer)
            if self.chosen.get(name) != version or self.fits(peer, self.chosen[peer.name]):
                return
            if peer.name not in self.required:
                return
        elif self.can_replace(peer, direct):
            self.add(peer, name)
            return
        if name in self.required:
            raise Refused(Fact(name, version, peer.name, peer.constraint, through=self.asker))

    def can_replace(self, peer: Requirement, direct: Requirement | None) -> bool:
        taken = self.pick(peer)
        if taken is None:
            raise Unfinished
        others = [direct] if direct else []
        for name, version in self.chosen.items():
            release = self.releases(name, version)
            others += [one for one in peers_of(release) if one.name == peer.name] if release else []
        return all(self.fits(one, taken) for one in others)


def peers_of(release: Release) -> list[Requirement]:
    return [one for one in release.requirements if one.kind == Kind.PEER]
