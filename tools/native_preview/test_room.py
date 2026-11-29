"""Run the staged native QA server through the same capability handshake as the game."""
import asyncio
import json
import tempfile
from unittest.mock import patch
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / 'room'))
import mp_server_native_qa as room


class NativeRoomTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.room = room.Room('Private QA', '', None, 'Host', host_authority=True)
        self.writers = []
        self.tasks = []
        self.server = await asyncio.start_server(self.accept, '127.0.0.1', 0)
        self.port = self.server.sockets[0].getsockname()[1]

    def accept(self, reader, writer):
        self.tasks.append(asyncio.create_task(room.handle(self.room, reader, writer)))

    async def asyncTearDown(self):
        for writer in self.writers:
            writer.close()
        self.server.close()
        await self.server.wait_closed()
        await asyncio.gather(*self.tasks)

    async def read(self, peer, kind):
        async with asyncio.timeout(2):
            while packet := await peer[0].readline():
                fields = packet.decode().rstrip('\r\n').split('\t')
                if fields[0] == kind:
                    return fields[1:]
        self.fail(f'Connection closed before {kind}')

    async def send(self, peer, *fields):
        peer[1].write(room.line(*fields))
        await peer[1].drain()

    async def join(self, name):
        peer = await asyncio.open_connection('127.0.0.1', self.port)
        self.writers.append(peer[1])
        await self.send(peer, 'HELLO', '1', name, '', 'life1', 'field1', 'revive1', 'campaign1', 'nativeinput1')
        self.assertEqual(await self.read(peer, 'WELCOME'), ['1', 'Private QA'])
        role = 'host' if name.lower() == 'host' else 'guest'
        self.assertEqual(await self.read(peer, 'GUEST_ROLE'), [role])
        return peer

    async def test_native_handshake_relays_guest_input_and_host_state(self):
        host = await self.join('Host')
        guest = await self.join('Guest')
        await self.send(guest, 'GUEST_INPUT', '1', '200', '-450', '7', room.CAMP)
        self.assertEqual(await self.read(host, 'GUEST_INPUT'), ['Guest', '1', '200', '-450', '7', room.CAMP])
        await self.send(host, 'GUEST_STATE', 'Guest', '17', '8', '128', '-91', '5', '4', '12')
        self.assertEqual(await self.read(guest, 'GUEST_STATE'), ['17', '8.000', '128.000', '-91.000', '5', '4', '12'])

    async def test_per_player_claim_survives_case_changed_reconnect(self):
        host = await self.join('HOST')
        guest = await self.join('Guest')
        await self.send(host, 'WBIND', room.CAMP, '18a27bf0', '0', '100')
        await self.read(host, 'WLIFE')
        pos = ['8.000', '128.000', '-91.000']
        await self.send(host, 'PERSONAL_HOST', 0, 2, 0, *pos)
        await self.send(host, 'PERSONAL_HOST', 1, 2, 0, *pos)
        for index in ('0','1'):
            self.assertEqual(await self.read(guest, 'PERSONAL_ITEM'), [index,'2','0',*pos,'0'])
        for _ in range(2):
            await self.send(guest, 'PERSONAL_TAKEN', 0, *pos)
            self.assertEqual(await self.read(guest, 'PERSONAL_ACK'), ['0'])
        guest[1].close()
        await guest[1].wait_closed()
        async with asyncio.timeout(2):
            while any(p.name == 'Guest' for p in self.room.players):
                await asyncio.sleep(.005)
        returning = await self.join('gUEsT')
        for index,spent in [('0','1'),('1','0')]:
            self.assertEqual(await self.read(returning, 'PERSONAL_ITEM'), [index,'2','0',*pos,spent])
        other = await self.join('Other')
        for index in ('0','1'):
            self.assertEqual(await self.read(other, 'PERSONAL_ITEM'), [index,'2','0',*pos,'0'])


    async def restart(self, state_file, host='Host'):
        for writer in self.writers:
            writer.close()
        self.server.close()
        await self.server.wait_closed()
        await asyncio.gather(*self.tasks)
        self.tasks.clear()
        self.writers.clear()
        self.room = room.Room('Private QA', '', state_file, host, host_authority=True, persist_campaign=True)
        self.server = await asyncio.start_server(self.accept, '127.0.0.1', 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def publish_three(self, host):
        await self.send(host, 'WBIND', room.CAMP, '18a27bf0', '0', '100')
        await self.read(host, 'WLIFE')
        for i in range(3):
            await self.send(host, 'PERSONAL_HOST', i, 3, i, f'{8+i}.000', '128.000', '-91.000')

    async def slots(self, peer, spent):
        for i in range(3):
            self.assertEqual(await self.read(peer, 'PERSONAL_ITEM'), [
                str(i), '3', str(i), f'{8+i}.000', '128.000', '-91.000', '1' if i in spent else '0'])

    async def take(self, peer, index):
        await self.send(peer, 'PERSONAL_TAKEN', index, f'{8+index}.000', '128.000', '-91.000')
        self.assertEqual(await self.read(peer, 'PERSONAL_ACK'), [str(index)])

    async def test_named_room_restart_restores_each_players_claimed_slots(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / 'campaign.json'
            state.write_text(json.dumps({'tiers': {'hearts': 3}}), encoding='utf8')
            await self.restart(state)
            host = await self.join('Host')
            guest = await self.join('Guest')
            other = await self.join('Other')
            await self.publish_three(host)
            await self.slots(guest, set())
            await self.slots(other, set())
            await self.take(guest, 0)
            await self.take(host, 1)
            await self.take(other, 2)
            saved = json.loads(state.read_text(encoding='utf8'))
            self.assertEqual(saved['tiers']['hearts'], 3)
            record = saved['campaigns_v1']['Private QA']['host']['personal_camp_v1']
            self.assertEqual(record['claims'], {'guest': 1, 'host': 2, 'other': 4})
            for name, owner, persist in [('Another room', 'Host', True), ('Private QA', 'Other host', True),
                                         ('Private QA', 'Host', False)]:
                isolated = room.Room(name, '', state, owner, host_authority=True, persist_campaign=persist)
                self.assertFalse(isolated.native_personal_rows)
            unrelated = room.Room('Private QA', '', Path(temp) / 'different.json', 'Host',
                                  host_authority=True, persist_campaign=True)
            self.assertFalse(unrelated.native_personal_rows)
            await self.restart(state, 'HOST')
            # Both the original host and earlier sessions are offline.
            guest = await self.join('gUEST')
            other = await self.join('OTHER')
            await self.slots(guest, {0})
            await self.slots(other, {2})
            self.assertEqual([r.spent for r in self.room.personal.items.snapshot('host')], [False,True,False])
            await self.take(guest, 0)
            await self.take(other, 2)
            after = json.loads(state.read_text(encoding='utf8'))
            self.assertEqual(after['campaigns_v1']['Private QA']['host']['personal_camp_v1'], record)
            newcomer = await self.join('Third')
            await self.slots(newcomer, set())
            await self.take(guest, 1)
            await self.restart(state)
            await self.slots(await self.join('Guest'), {0, 1})
            await self.slots(await self.join('Other'), {2})
            await self.slots(await self.join('Third'), set())
            await self.restart(None)

    async def test_bad_claim_record_does_not_restore_an_unspent_manifest(self):
        valid = {'death_revision': 1, 'slots': [[0,'8.000','128.000','-91.000']], 'claims': {'guest':1}}
        bad_records = [
            {**valid, 'claims': {'guest': 2}}, {**valid, 'claims': {'Guest': 1}},
            {**valid, 'claims': {'guest': True}}, {**valid, 'death_revision': False},
            {**valid, 'slots': [[0, '908.000', '128.000', '-91.000']]},
            {**valid, 'slots': [[9, '8.000', '128.000', '-91.000']]}, None,
        ]
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / 'campaign.json'
            for invalid in bad_records:
                document = {'campaigns_v1': {'Private QA': {'host': {'personal_camp_v1': invalid}}}}
                state.write_text(json.dumps(document), encoding='utf8')
                recovered = room.Room('Private QA', '', state, 'Host', host_authority=True, persist_campaign=True)
                self.assertTrue(recovered.personal_blocked)
                self.assertFalse(recovered.native_personal_rows)
                self.assertFalse(recovered.save_personal((), 1))
            legacy = {'tiers': {'hearts': 3}}
            state.write_text(json.dumps(legacy), encoding='utf8')
            recovered = room.Room('Private QA', '', state, 'Host', host_authority=True, persist_campaign=True)
            self.assertFalse(recovered.personal_blocked)
            self.assertFalse(recovered.native_personal_rows)
            self.assertEqual(recovered.state['tiers'], legacy['tiers'])

    async def test_guest_reconnect_waits_for_durable_snapshot_then_receives_it_automatically(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / 'campaign.json'
            await self.restart(state)
            host = await self.join('Host')
            guest = await self.join('Guest')
            await self.publish_three(host)
            await self.slots(guest, set())
            original_save = self.room.save
            retried = asyncio.Event()
            attempts = 0

            def disk_busy(*, durable=False, state=None):
                nonlocal attempts
                if durable:
                    attempts += 1
                    if attempts >= 2:
                        retried.set()
                    raise OSError('busy')
                return original_save(durable=durable, state=state)

            async def confirmed_no_loot_message(peer):
                await self.send(peer, 'PING')
                async with asyncio.timeout(2):
                    while True:
                        kind = (await peer[0].readline()).decode().split('\t')[0].strip()
                        self.assertNotIn(kind, ('', 'PERSONAL_ITEM', 'PERSONAL_ACK'))
                        if kind == 'PONG':
                            return

            with patch.object(self.room, 'save', side_effect=disk_busy):
                await self.send(guest, 'PERSONAL_TAKEN', 1, '9.000', '128.000', '-91.000')
                await confirmed_no_loot_message(guest)
                guest[1].close()
                await guest[1].wait_closed()
                async with asyncio.timeout(2):
                    while any(p.name == 'Guest' for p in self.room.players):
                        await asyncio.sleep(.005)
                returning = await self.join('gUEST')
                third = await self.join('Third')
                await confirmed_no_loot_message(returning)
                await confirmed_no_loot_message(third)
                await asyncio.wait_for(retried.wait(), 2)
                self.assertEqual(self.room.campaign_record()['personal_camp_v1']['claims'], {})
            # No new pickup request or guest reconnect after the disk recovers.
            await self.slots(returning, {1})
            await self.slots(third, set())
            self.assertEqual(self.room.campaign_record()['personal_camp_v1']['claims'], {'guest': 2})
            await self.restart(state)
            await self.slots(await self.join('Guest'), {1})
            await self.restart(None)

    async def test_named_room_preserves_camp_temple_and_settled_cart_together(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / 'campaign.json'
            await self.restart(state)
            host = await self.join('Host')
            guest = await self.join('Guest')
            await self.publish_three(host)
            await self.slots(guest, set())
            await self.take(guest, 1)
            await self.send(host,'CFLAG','wind-locks',2)
            self.assertEqual(await self.read(host,'CFLAG'), ['wind-locks','1','2'])
            await self.send(host,'CART_ENABLE','prop2')
            await self.read(host,'CART_FEATURE')
            key = 'ac1df00000000432'
            basis = '1.000,0.000,0.000,0.000,1.000,0.000,0.000,0.000,1.000'
            start = '2.000,128.000,-91.000,' + basis
            moved = '10.000,128.000,-91.000,' + basis
            await self.send(host,'CART_BIND',key,12,start,'Obj_TestCart')
            initial = await self.read(host,'CART_FRAME')
            await self.send(host,'CART_ACK',key,12,*initial[2:4],start)
            await self.send(host,'CART_TAKE',key,12,*initial[2:4])
            held = await self.read(host,'CART_FRAME')
            await self.send(host,'CART_SLEEP',key,12,held[2],1000,moved,'0.0,0.0,0.0,0.0,0.0,0.0')
            await self.read(host,'CART_FRAME')
            await self.room.finish_cart_checkpoints()
            await self.restart(state)
            returning = await self.join('Guest')
            await self.slots(returning,{1})
            self.assertEqual(await self.read(returning,'CFLAG'), ['wind-locks','1','2'])
            await self.send(returning,'CART_ENABLE','prop2')
            self.assertEqual(await self.read(returning,'CART_STORED'),[key,'Obj_TestCart','1',moved])
            await self.send(returning,'CART_BIND',key,98,start,'Obj_TestCart')
            frame = await self.read(returning,'CART_FRAME')
            self.assertEqual(frame,[key,'98','1','1','free',moved,'0','0,0,0,0,0,0'])
            await self.restart(None)

    async def test_uncommitted_pickup_is_not_acknowledged_and_can_be_retried(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / 'campaign.json'
            await self.restart(state)
            host = await self.join('Host')
            guest = await self.join('Guest')
            await self.publish_three(host)
            await self.slots(guest, set())
            with patch.object(self.room, 'save', side_effect=OSError('busy')):
                await self.send(guest, 'PERSONAL_TAKEN', 0, '8.000', '128.000', '-91.000')
                await self.send(guest, 'PING')
                async with asyncio.timeout(2):
                    while True:
                        packet = (await guest[0].readline()).decode().split('\t')[0].strip()
                        self.assertNotIn(packet, ('', 'PERSONAL_ACK'))
                        if packet == 'PONG':
                            break
                self.assertTrue(self.room.personal_dirty)
                saved = self.room.campaign_record()['personal_camp_v1']
                self.assertEqual(saved['claims'], {})
            await self.take(guest, 0)
            self.assertFalse(self.room.personal_dirty)
            await self.restart(state)
            await self.slots(await self.join('Guest'), {0})
            await self.restart(None)


if __name__ == '__main__':
    unittest.main()
