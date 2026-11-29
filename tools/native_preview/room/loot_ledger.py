"""Host-owned loot ledger for the local Challenge Mode experiment.

The game adapter must observe the authoritative death before publishing drops,
verify host-world positions when reserving, and give at most one native inventory
credit to the reservation winner before it acknowledges that credit here.
"""
from dataclasses import dataclass, replace
import math
import re

ID = re.compile(r"[0-9a-f]{16}")
ITEM = re.compile(r"Item_Enemy_[0-9]{3}(?:_[A-Za-z0-9]{1,12})?")
MAX_SLOTS = 24
MAX_DEATHS = 8192
REACH = 2.6

def valid_placement(v):
    return isinstance(v,str) and v not in ("0000000000000000","ffffffffffffffff") and ID.fullmatch(v)

def valid_point(v):
    return (isinstance(v,(tuple,list)) and len(v)==3 and
            all(type(n) in (float,int) and math.isfinite(n) and -10000<=n<=10000 for n in v))

@dataclass(frozen=True)
class Drop:
    kind: str
    position: tuple[float,float,float]

@dataclass(frozen=True)
class Row:
    key: str
    drop: Drop
    revision: int
    reserved: str | None = None
    token: int = 0
    taken: str | None = None

class LootLedger:
    def __init__(self, host):
        self.host=host
        self.next_rev=0
        self.next_token=0
        self.deaths={}
        self.rows={}

    def _revision(self):
        self.next_rev+=1
        return self.next_rev

    def publish(self, sender, placement, death_revision, live_hp, drops):
        """An exact repeated report is idempotent; conflicting reports do not reroll."""
        if (sender!=self.host or not valid_placement(placement) or
                type(death_revision) is not int or not 1<=death_revision<=0xffffffff or
                type(live_hp) is not int or live_hp!=0 or not isinstance(drops,(list,tuple)) or
                len(drops)>MAX_SLOTS):
            return None
        if any(not isinstance(d,Drop) or not isinstance(d.kind,str) or
               not ITEM.fullmatch(d.kind) or not valid_point(d.position) for d in drops):
            return None
        manifest=tuple(Drop(d.kind,tuple(d.position)) for d in drops)
        death=(placement,death_revision)
        if death in self.deaths:
            original, ids=self.deaths[death]
            return [self.rows[i] for i in ids] if original==manifest else None
        if len(self.deaths)>=MAX_DEATHS:
            return None
        ids=tuple(f"{placement}-{death_revision:08x}-{i:02x}" for i in range(len(manifest)))
        self.deaths[death]=(manifest,ids)
        for i,d in zip(ids,manifest):
            self.rows[i]=Row(i,d,self._revision())
        return [self.rows[i] for i in ids]

    def reserve(self, sender, claimant, row_key, position, revision):
        # sender and position are supplied by the authoritative host adapter, never raw guest data.
        if sender!=self.host or not claimant or not valid_point(position):
            return None
        row=self.rows.get(row_key)
        if row is None or row.taken or math.dist(row.drop.position,position)>REACH:
            return None
        if row.reserved:
            return row if row.reserved==claimant else None
        if revision!=row.revision:
            return None
        self.next_token+=1
        row=replace(row, revision=self._revision(), reserved=claimant, token=self.next_token)
        self.rows[row_key]=row
        return row

    def acknowledge(self, sender, claimant, row_key, token):
        if sender!=self.host:
            return None
        row=self.rows.get(row_key)
        if row is None or not token or row.token!=token:
            return None
        if row.taken:
            return row if row.taken==claimant else None
        if not claimant or row.reserved!=claimant:
            return None
        row=replace(row,revision=self._revision(),reserved=None,taken=claimant)
        self.rows[row_key]=row
        return row

    def release(self,sender,row_key,token):
        """Only release after host proved no credit occurred. A disconnect isn't proof."""
        row=self.rows.get(row_key)
        if sender!=self.host or row is None or row.taken or not row.reserved or row.token!=token:
            return None
        row=replace(row,revision=self._revision(),reserved=None,token=0)
        self.rows[row_key]=row
        return row

    def snapshot(self):
        return tuple(sorted(self.rows.values(),key=lambda r:r.revision))