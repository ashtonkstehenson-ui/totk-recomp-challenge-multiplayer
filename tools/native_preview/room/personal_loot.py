"""Personal copies of one host-authored drop manifest.

Each stable player identity may collect each canonical slot once. Only the requested
viewer's spent slots go into their reconnect snapshot. Native acquisition and world
reconciliation are the game adapter's responsibility; this ledger never writes a save.
"""
from dataclasses import dataclass
import math

from loot_ledger import LootLedger, REACH, valid_point

@dataclass(frozen=True)
class PersonalRow:
    key: str
    kind: str
    position: tuple[float,float,float]
    manifest_revision: int
    spent: bool

class PersonalLoot:
    def __init__(self, host):
        self.manifests=LootLedger(host)
        self.members=set()
        self.spent={}

    def register(self, identity):
        if not isinstance(identity,str) or not 1<=len(identity)<=96 or identity in self.members:
            return False
        self.members.add(identity)
        self.spent[identity]=set()
        return True

    def publish(self, authority, placement, death_revision, health, drops):
        return self.manifests.publish(authority,placement,death_revision,health,drops)

    def collected(self, identity, key, observed_position, expected_revision, *, confirmed):
        """Mark one actual native acquisition for this authenticated local player."""
        if identity not in self.members or confirmed is not True or not valid_point(observed_position):
            return False
        row=self.manifests.rows.get(key)
        if (row is None or row.revision!=expected_revision or
                math.dist(observed_position,row.drop.position)>REACH or
                key in self.spent[identity]):
            return False
        self.spent[identity].add(key)
        return True

    def snapshot(self, identity):
        if identity not in self.members:
            return ()
        spent=self.spent[identity]
        return tuple(PersonalRow(row.key,row.drop.kind,row.drop.position,row.revision,row.key in spent)
                     for row in self.manifests.snapshot())