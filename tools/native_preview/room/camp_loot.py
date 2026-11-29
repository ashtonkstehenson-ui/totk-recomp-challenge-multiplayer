"""Private camp-only adapter. Identity and the terminal Life revision come from the room."""
from loot_ledger import Drop, LootLedger, valid_point

CAMP = "2ec47766f6fcff75"
ITEMS = {"Item_Enemy_132", "Item_Enemy_135", "Item_Enemy_136"}

class CampLoot:
    def __init__(self, host):
        self.ledger = LootLedger(host)

    def manifest(self, identity, placement, life_state, fields):
        """Transform a checked native sample into an ordered host manifest."""
        if placement != CAMP or life_state is None or life_state.life != 0 or not 1 <= len(fields) <= 24:
            return None
        try:
            drops = []
            for value in fields:
                parts = value.split(":")
                if len(parts) != 4 or parts[0] not in ITEMS or any(len(v)>12 for v in parts[1:]):
                    return None
                position=tuple(map(float,parts[1:]))
                if not valid_point(position) or not (-3 <= position[0] <= 26 and
                        120 <= position[1] <= 137 and -118 <= position[2] <= -76):
                    return None
                drops.append(Drop(parts[0],position))
        except (ValueError, TypeError, AttributeError):
            return None
        return self.ledger.publish(identity,placement,life_state.revision,life_state.life,drops)

    def host_picked(self, identity, key, host_position, expected_revision):
        """Use only after a verified native acquisition. Does not award anything itself."""
        row=self.ledger.reserve(identity,identity,key,host_position,expected_revision)
        return None if row is None else self.ledger.acknowledge(identity,identity,key,row.token)