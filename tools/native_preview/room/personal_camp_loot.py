"""Spot-bound camp integration of personal loot views; game side still needed."""
from camp_loot import CAMP, ITEMS
from loot_ledger import Drop, valid_point
from personal_loot import PersonalLoot

class PersonalCamp:
    def __init__(self, host):
        self.items=PersonalLoot(host)

    def publish(self, owner, actor_placement, life, text):
        if (actor_placement!=CAMP or life is None or life.life!=0 or
                not isinstance(text,str) or not 1<=len(text)<=1500):
            return False
        rows=[]
        for cell in text.split(";"):
            fields=cell.split(":")
            if len(fields)!=4 or fields[0] not in ITEMS:
                return False
            try:
                pos=tuple(float(v) for v in fields[1:])
            except ValueError:
                return False
            if not valid_point(pos) or not (-3<=pos[0]<=26 and 120<=pos[1]<=137 and -118<=pos[2]<=-76):
                return False
            rows.append(Drop(fields[0],pos))
        return self.items.publish(owner,CAMP,life.revision,life.life,rows) is not None

    def packets_for(self, identity):
        return [f"PERSONAL_DROP\t{row.key}\t{row.manifest_revision}\t{row.kind}\t"
                +"\t".join(f"{v:.3f}" for v in row.position)+f"\t{int(row.spent)}\n"
                for row in self.items.snapshot(identity)]

    def native_pickup(self, identity, key, revision, native_world_pos, advanced_stock_by_one):
        return self.items.collected(identity,key,native_world_pos,revision,confirmed=advanced_stock_by_one is True)