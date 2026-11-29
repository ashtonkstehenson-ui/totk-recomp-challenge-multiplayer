"""Durable personal copies of the private camp's host-authored drop manifest."""
import asyncio
from copy import deepcopy
import re
from types import SimpleNamespace

from personal_camp_loot import CAMP, PersonalCamp


_RECORD = 'personal_camp_v1'
_KINDS = ('Item_Enemy_132', 'Item_Enemy_135', 'Item_Enemy_136')
_COORD = re.compile(r'-?[0-9]{1,5}\.[0-9]{1,4}')


class PersonalCampState:
    def restore_personal(self):
        self.personal_death_revision = 0
        self.personal_dirty = False
        self.personal_retry = None
        self.personal_blocked = False
        if not self.persist_campaign:
            return
        saved = self.campaign_record()
        if _RECORD not in saved:
            return
        # A damaged claim table must never turn spent slots into fresh offers.
        self.personal_blocked = True
        data = saved[_RECORD]
        if not isinstance(data, dict):
            return
        revision = data.get('death_revision')
        rows = data.get('slots')
        claims = data.get('claims')
        if (type(revision) is not int or not 1 <= revision <= 0xffffffff or
                not isinstance(rows, list) or not 1 <= len(rows) <= 12 or not isinstance(claims, dict)):
            return
        slots = []
        for row in rows:
            if (not isinstance(row, list) or len(row) != 4 or
                    type(row[0]) is not int or not 0 <= row[0] < len(_KINDS) or
                    not all(isinstance(v, str) and _COORD.fullmatch(v) for v in row[1:])):
                return
            slots.append((len(rows), *row))
        ledger = PersonalCamp(self.configured_world_host)
        text = ';'.join(':'.join((_KINDS[kind], *point)) for _, kind, *point in slots)
        if not ledger.publish(self.configured_world_host, CAMP, SimpleNamespace(life=0, revision=revision), text):
            return
        keys = [row.key for row in ledger.items.manifests.snapshot()]
        for name, mask in claims.items():
            if (not isinstance(name, str) or name != name.strip().lower() or
                    any(ord(c) < 32 for c in name) or not ledger.items.register(name) or
                    type(mask) is not int or not 0 < mask < (1 << len(keys))):
                return
            ledger.items.spent[name].update(key for i, key in enumerate(keys) if mask & (1 << i))
        self.personal = ledger
        self.native_personal_rows = tuple(slots)
        self.personal_death_revision = revision
        self.personal_blocked = False

    def save_personal(self, rows, revision):
        if self.personal_blocked:
            return False
        if self.persist_campaign:
            keys = [row.key for row in self.personal.items.manifests.snapshot()]
            claims = {name: sum(1 << i for i, key in enumerate(keys) if key in spent)
                      for name, spent in self.personal.items.spent.items() if spent}
            data = {'death_revision': revision, 'slots': [list(row[1:]) for row in rows], 'claims': claims}
            draft = deepcopy(self.state)
            self.campaign_record(create=True, state=draft)[_RECORD] = data
            try:
                self.save(durable=True, state=draft)
            except OSError:
                # The native host repeats its manifest and clients retry unacknowledged pickups.
                return False
            self.campaign_record(create=True)[_RECORD] = data
        self.personal_death_revision = revision
        self.personal_dirty = False
        return True

    def record_personal_pickup(self, name, row, point):
        if not self.native_personal_rows:
            return False
        if not row.spent:
            if not self.personal.native_pickup(name, row.key, row.manifest_revision, point, True):
                return False
            self.personal_dirty = True
        if not self.personal_dirty or self.save_personal(self.native_personal_rows, self.personal_death_revision):
            return True
        self.schedule_personal_retry()
        return False

    def personal_replay_ready(self, peer):
        # The socket can finish joining while storage is unavailable.
        peer.personal_replay_pending = self.personal_dirty
        if peer.personal_replay_pending:
            self.schedule_personal_retry()
            return False
        return True

    def schedule_personal_retry(self):
        if self.personal_retry is None:
            self.personal_retry = asyncio.create_task(self.retry_personal())

    async def retry_personal(self):
        delay = .25
        try:
            while True:
                await asyncio.sleep(delay)
                if self.personal_dirty and not self.save_personal(self.native_personal_rows, self.personal_death_revision):
                    delay = min(delay * 2, 5.)
                    continue
                # Waiting belongs to this connection. Disconnected peers disappear from players.
                for peer in self.players[:]:
                    if getattr(peer, 'personal_replay_pending', False):
                        await self.personal_send(peer)
                if not self.personal_dirty:
                    return
                delay = .25
        finally:
            self.personal_retry = None

    async def finish_personal(self):
        if self.personal_retry is not None:
            self.personal_retry.cancel()
            await asyncio.gather(self.personal_retry, return_exceptions=True)
        for delay in (0., .25, 1.):
            if not self.personal_dirty:
                return
            if delay:
                await asyncio.sleep(delay)
            if self.save_personal(self.native_personal_rows, self.personal_death_revision):
                return
        raise OSError('Could not save pending personal camp claims before shutdown.')
