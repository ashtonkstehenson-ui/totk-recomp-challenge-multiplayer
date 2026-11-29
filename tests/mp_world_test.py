"""Exercise the room's enemy health protocol through real loopback connections."""

import asyncio
from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import mp_server


ENEMY = 'ab01020304050607'
CAP = '18a27bf0'
TRANSFORM = '14.2500,127.5000,-19.2000,1.0000,0.0000,0.0000,0.0000,1.0000,0.0000,0.0000,0.0000,1.0000'


class RoomHealthTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.room = mp_server.Room('Co-op QA', '', None)
        self.server = await asyncio.start_server(self.handle, '127.0.0.1', 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []
        self.handlers = []

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.handlers.append(task)
        await mp_server.handle(self.room, reader, writer)

    async def asyncTearDown(self):
        for _, writer in self.clients:
            await self.close(writer)
        self.server.close()
        await self.server.wait_closed()
        await asyncio.gather(*self.handlers)

    @staticmethod
    async def close(writer):
        writer.close()
        await writer.wait_closed()

    async def read(self, client, command):
        while True:
            raw = await asyncio.wait_for(client[0].readline(), 2)
            self.assertTrue(raw, f'Connection closed while waiting for {command}')
            fields = raw.decode().rstrip('\r\n').split('\t')
            if fields[0] == command:
                return fields

    @staticmethod
    async def send(client, *fields):
        client[1].write(mp_server.line(*fields, limit=mp_server.MAX_LINE))
        await client[1].drain()

    async def join(self, name, life=True, field=False, revive=False, campaign=False):
        client = await asyncio.open_connection('127.0.0.1', self.port)
        self.clients.append(client)
        capabilities = [
            mp_server.LIFE_CAPABILITY,
            mp_server.FIELD_CAPABILITY if field else '',
            mp_server.REVIVE_CAPABILITY if revive else '',
            mp_server.CAMPAIGN_CAPABILITY if campaign else '',
        ] if life else []
        while capabilities and not capabilities[-1]:
            capabilities.pop()
        await self.send(client, 'HELLO', '1', name, '', *capabilities)
        await self.read(client, 'WELCOME')
        if life:
            self.assertEqual(await self.read(client, 'WORLD'), ['WORLD', mp_server.LIFE_CAPABILITY])
        if field:
            self.assertEqual(await self.read(client, 'WORLD'), ['WORLD', mp_server.FIELD_CAPABILITY])
        if revive:
            self.assertEqual(await self.read(client, 'WORLD'), ['WORLD', mp_server.REVIVE_CAPABILITY])
        if campaign:
            self.assertEqual(await self.read(client, 'WORLD'), ['WORLD', mp_server.CAMPAIGN_CAPABILITY])
        return client

    async def bind(self, client, key=ENEMY, hp=100, maximum=100):
        await self.send(client, 'WBIND', key, CAP, hp, maximum)
        return await self.read(client, 'WLIFE')

    async def cart_client(self, name):
        player = await self.join(name, field=True)
        await self.send(player, 'CART_ENABLE', 'cart1')
        self.assertEqual(await self.read(player, 'CART_READY'), ['CART_READY', 'cart1'])
        return player

    async def test_default_room_has_no_challenges_but_keeps_roster_and_enemy_combat(self):
        guest = await self.join('Guest')
        self.assertEqual(await self.read(guest, 'CHALLENGES'), ['CHALLENGES', '0'])
        await self.send(guest, 'STATUS', '', 114, 83, 12, 83, 25, 19)
        roster = await self.read(guest, 'ROSTER')
        self.assertEqual(roster[-6:], ['114', '83', '12', '83', '25', '19'])
        await self.send(guest, 'CHALLENGE_EARN', 127)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        self.assertNotIn('room_achievements_v1', self.room.state)
        self.assertEqual((await self.bind(guest))[0], 'WLIFE')

    async def test_challenges_only_credit_fresh_receipts_across_reconnect_and_restart(self):
        import json
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory, 'room.json')
            state.write_text(json.dumps({'best': {'Guest': {'towers': 15}}, 'tiers': {'towers': 3}}))
            self.room = mp_server.Room('Co-op QA', '', state, challenges=True)
            guest = await self.join('Guest')
            self.assertEqual((await self.read(guest, 'CHALLENGES'))[:5], ['CHALLENGES', '1', 'achievements', '0', '0'])
            await self.send(guest, 'STATUS', '', 1, 2, 3, 4, 5, 6)
            await self.send(guest, 'STATUS', '', 152, 120, 15, 999, 40, 60)
            await self.send(guest, 'ACH', 'mp_guia', 'Guia', 'rare')
            await self.send(guest, 'CHALLENGE_EARN', 128)
            await self.send(guest, 'PING')
            await self.read(guest, 'PONG')
            self.assertEqual(self.room.challenge_total(), 0)
            with patch.object(mp_server.os, 'replace', side_effect=OSError('temporarily locked')):
                await self.send(guest, 'CHALLENGE_EARN', 1)
                await self.send(guest, 'PING')
                await self.read(guest, 'PONG')
                self.assertEqual(self.room.challenge_total(), 0)
            await self.send(guest, 'CHALLENGE_EARN', 1)
            self.assertEqual(await self.read(guest, 'CHALLENGE_ACK'), ['CHALLENGE_ACK', '1'])
            self.assertEqual(self.room.challenge_total(), 1)
            await self.close(guest[1])
            await asyncio.gather(*self.handlers)
            self.room = mp_server.Room('Co-op QA', '', state, challenges=True)
            guest = await self.join('GUEST')
            self.assertEqual((await self.read(guest, 'CHALLENGES'))[2:5], ['achievements', '1', '1'])
            await self.send(guest, 'STATUS', '', 152, 120, 15, 999, 40, 61)
            await self.send(guest, 'CHALLENGE_EARN', 1)
            await self.read(guest, 'CHALLENGE_ACK')
            self.assertFalse(any(row[0]=='challenge' for row in self.room.log))
            await self.send(guest, 'CHALLENGE_EARN', 3)
            await self.read(guest, 'CHALLENGE_ACK')
            other = await self.join('Host')
            await self.send(other, 'CHALLENGE_EARN', 2)
            await self.read(other, 'CHALLENGE_ACK')
            self.assertEqual(self.room.challenge_total(), 3)
            self.assertEqual(sum(row[0]=='challenge' for row in self.room.log), 1)
            stored = json.loads(state.read_text())
            self.assertEqual(stored['room_achievements_v1']['Co-op QA'], {'guest': 3, 'host': 2})
            self.assertEqual(stored['tiers'], {'towers': 3})
            self.assertEqual(mp_server.Room('Other', '', state, challenges=True).challenge_total(), 0)

    async def test_invalid_challenge_ledger_cannot_award_or_block_other_players(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory, 'room.json')
            for raw in ('{', '[]', 'null', json.dumps({'room_achievements_v1': []}),
                        json.dumps({'room_achievements_v1': {'Co-op QA': 7}}),
                        json.dumps({'room_achievements_v1': {'Co-op QA': {'guest': 256}}}),
                        json.dumps({'room_achievements_v1': {'Co-op QA': {'guest': '3'}}})):
                state.write_text(raw)
                self.room = mp_server.Room('Co-op QA', '', state, challenges=True)
                guest = await self.join('Guest')
                self.assertEqual(await self.read(guest, 'CHALLENGES'), ['CHALLENGES', '0'])
                await self.send(guest, 'CHALLENGE_EARN', 1)
                await self.send(guest, 'PING')
                await self.read(guest, 'PONG')
                await self.close(guest[1])
                await asyncio.gather(*self.handlers)

    async def test_cart_handoff_uses_current_native_pose_after_rejoin(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        key, moved = '5a4ee47adf1e95e1', TRANSFORM.replace('14.2500', '17.2500')
        guest = await self.cart_client('Guest')
        await self.send(guest, 'CART_BIND', key, 45, TRANSFORM)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        self.assertFalse(self.room.placed_carts)
        host = await self.cart_client('Host')
        await self.send(host, 'CART_BIND', key, 21, TRANSFORM)
        self.assertEqual((await self.read(guest, 'CART_STATE'))[2:], ['45','1','1','free',TRANSFORM])
        await self.read(host, 'CART_STATE')
        await self.send(host, 'CART_ACK', key, 21, 1, 1, TRANSFORM)
        await self.send(host, 'CART_TAKE', key, 21, 1, 1)
        self.assertEqual((await self.read(host,'CART_STATE'))[3:6], ['2','2','self'])
        self.assertEqual((await self.read(guest,'CART_STATE'))[5], 'peer')
        await self.send(guest, 'CART_MOVE', key, 45, 2, 2, moved)
        self.assertEqual((await self.read(guest,'CART_STATE'))[-1], TRANSFORM)
        await self.send(host, 'CART_REST', key, 21, 2, 2, moved)
        self.assertEqual((await self.read(guest,'CART_STATE'))[3:], ['3','3','free',moved])
        await self.close(guest[1])
        while any(p.name == 'Guest' for p in self.room.players):
            await self.read(host, 'ROSTER')
        guest = await self.cart_client('Guest')
        await self.send(guest,'CART_BIND',key,1,TRANSFORM)
        self.assertEqual((await self.read(guest,'CART_STATE'))[-1],moved)
        await self.send(guest,'CART_ACK',key,1,3,3,TRANSFORM)
        await self.read(guest, 'CART_STATE')
        await self.send(guest,'CART_TAKE',key,1,3,3)
        self.assertEqual((await self.read(guest,'CART_STATE'))[5],'free')
        await self.send(guest,'CART_ACK',key,1,3,3,moved)
        await self.send(guest,'CART_TAKE',key,1,3,3)
        self.assertEqual((await self.read(guest,'CART_STATE'))[3:6],['4','4','self'])
        await self.send(guest,'CART_REST',key,1,4,4,TRANSFORM)
        self.assertEqual((await self.read(guest,'CART_STATE'))[-1],TRANSFORM)

    async def test_prop_stream_preserves_burst_and_momentum_when_owner_leaves(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        host, guest = await self.cart_client('Host'), await self.cart_client('Guest')
        key, kind = 'cc02030405060708', 'Obj_TreeMaple_A_01_Trunk'
        for client, token in ((host, 11), (guest, 17)):
            await self.send(client, 'CART_ENABLE', 'prop2')
            await self.read(client, 'CART_READY')
            await self.send(client, 'CART_BIND', key, token, TRANSFORM, kind)
            frame = await self.read(client, 'CART_FRAME')
            self.assertEqual(frame[5:8], ['free', TRANSFORM, '0'])
            await self.send(client, 'CART_ACK', key, token, 1, 1, TRANSFORM)
        await self.send(host, 'CART_TAKE', key, 11, 1, 1)
        self.assertEqual((await self.read(guest,'CART_FRAME'))[5], 'peer')
        velocity = '3.5,1.0,-0.8,0.0,0.6,0.0'
        for tick in (1000, 1050, 1100):
            await self.send(host, 'CART_STEP', key, 11, 2, tick, TRANSFORM, velocity, 0)
        for tick in (1000, 1050, 1100):
            self.assertEqual((await self.read(guest,'CART_FRAME'))[-2:], [str(tick),velocity])
        for client,token,tick in ((guest,17,1200),(host,11,1080)):
            await self.send(client,'CART_STEP',key,token,2,tick,TRANSFORM,'0,0,0,0,0,0',0)
            await self.send(client,'PING')
            await self.read(client,'PONG')
        await self.close(host[1])
        promoted = await self.read(guest,'CART_FRAME')
        self.assertEqual(promoted[3:6],['3','6','self'])
        self.assertEqual(promoted[-1],velocity)
        self.assertEqual(self.room.placed_carts[key].kind,kind)
        moved = TRANSFORM.replace('14.2500', '20.2500')
        await self.send(guest, 'CART_SLEEP', key, 17, 3, 1300, moved, velocity, 0)
        settled = await self.read(guest, 'CART_FRAME')
        self.assertEqual(settled[5:7], ['free', moved])
        late = await self.join('Visitor', field=True)
        await self.send(late, 'CART_ENABLE', 'prop2')
        self.assertEqual(await self.read(late, 'CART_READY'), ['CART_READY', 'prop2'])
        self.assertEqual(await self.read(late, 'CART_STORED'), ['CART_STORED', key, kind, settled[4], moved])
        await self.send(late, 'CART_BIND', key, 29, TRANSFORM, kind)
        self.assertEqual((await self.read(late, 'CART_FRAME'))[2:7], ['29', *settled[3:7]])
        await self.send(late, 'CART_TAKE', key, 29, *settled[3:5])
        self.assertEqual((await self.read(late, 'CART_FRAME'))[5:7], ['free', moved])

    async def test_recall_transfers_one_prop_and_keeps_its_native_reverse_motion(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        host, guest = await self.join('Host', field=True), await self.join('Guest', field=True)
        key, kind = '1020304050607080', 'Obj_TreeMaple_A_01_Trunk'
        moved = TRANSFORM.replace('14.2500', '15.2500')
        forward, backward = '2.0,0.0,0.0,0.0,0.0,0.0', '-2.0,0.0,0.0,0.0,0.0,0.0'
        for peer, token in ((host,11), (guest,17)):
            await self.send(peer, 'CART_ENABLE', 'prop2')
            await self.read(peer, 'CART_READY')
            self.assertEqual(await self.read(peer, 'CART_FEATURE'), ['CART_FEATURE','recall1'])
            await self.send(peer, 'CART_BIND', key, token, TRANSFORM, kind)
            await self.read(peer, 'CART_FRAME')
            await self.send(peer, 'CART_ACK', key, token, 1, 1, TRANSFORM)
        await self.send(host, 'CART_TAKE', key, 11, 1, 1)
        await self.read(guest, 'CART_FRAME')
        await self.send(host, 'CART_STEP', key, 11, 2, 1000, moved, forward, 1)
        await self.read(guest, 'CART_FRAME')
        await self.send(guest, 'POS', 45, 127, -19)
        await self.send(guest, 'CART_RECALL', key, 17, 2, 3)
        self.assertEqual((await self.read(guest, 'CART_FRAME'))[5], 'peer')
        await self.send(host, 'CART_STEP', key, 11, 2, 1050, moved, forward, 0)
        await self.read(guest, 'CART_FRAME')
        for epoch, revision in ((1,3), (2,0), (2,1), (2,99), (2,'-1')):
            await self.send(guest, 'CART_RECALL', key, 17, epoch, revision)
            self.assertEqual((await self.read(guest, 'CART_FRAME'))[3:6], ['2','4','peer'])
        await self.send(guest, 'CART_RECALL', key, 17, 2, 3)
        frame = await self.read(guest, 'CART_FRAME')
        self.assertEqual(frame[3:], ['3','5','self',moved,'0','0,0,0,0,0,0'])
        await self.send(host, 'CART_STEP', key, 11, 2, 1100, moved, forward, 0)
        await self.send(host, 'PING')
        await self.read(host, 'PONG')
        self.assertEqual(self.room.placed_carts[key].revision, 5)
        await self.send(guest, 'CART_STEP', key, 17, 3, 42, TRANSFORM, backward, 1)
        self.assertEqual((await self.read(host, 'CART_FRAME'))[5:], ['peer',TRANSFORM,'42',backward])

    async def test_ultrahand_grab_requires_a_current_lease_and_recent_player_position(self):
        self.room = mp_server.Room('Co-op QA','',None,'Host',host_authority=True)
        host, guest = await self.prop_client('Host'), await self.prop_client('Guest')
        key = 'cc02030405060708'
        for peer, token in ((host,11),(guest,17)):
            await self.send(peer,'CART_BIND',key,token,TRANSFORM,'SpObj_Cart_A_01')
            await self.read(peer,'CART_FRAME')
            await self.send(peer,'CART_ACK',key,token,1,1,TRANSFORM)
        await self.send(host,'CART_TAKE',key,11,1,1)
        self.assertEqual((await self.read(guest,'CART_FRAME'))[3:6], ['2','2','peer'])
        await self.send(guest,'POS',14,127,-19)
        for revision in ('1','99','?'):
            await self.send(guest,'CART_GRAB',key,17,2,revision)
            self.assertEqual((await self.read(guest,'CART_FRAME'))[5], 'peer')
        player = next(p for p in self.room.players if p.name == 'Guest')
        player.pos_at -= 3
        await self.send(guest,'CART_GRAB',key,17,2,2)
        self.assertEqual((await self.read(guest,'CART_FRAME'))[5], 'peer')
        await self.send(guest,'POS',14,127,-19)
        await self.send(guest,'CART_GRAB',key,17,2,2)
        self.assertEqual((await self.read(guest,'CART_FRAME'))[5], 'self')

    async def prop_client(self, name, bonds=True):
        peer = await self.join(name, field=True)
        await self.send(peer, 'CART_ENABLE', 'prop2')
        await self.read(peer, 'CART_FEATURE')
        if bonds:
            await self.send(peer, 'CART_BONDS', 'bond1')
            self.assertEqual(await self.read(peer, 'CART_BONDS_READY'), ['CART_BONDS_READY','bond1'])
        return peer

    async def bind_prop(self, peer, key, token):
        await self.send(peer, 'CART_BIND', key, token, TRANSFORM, 'SpObj_Cart_A_01')
        frame = await self.read(peer, 'CART_FRAME')
        self.assertEqual(frame[1:3], [key,str(token)])
        if frame[5] == 'free':
            await self.send(peer, 'CART_ACK', key, token, *frame[3:5], frame[6])
        return frame

    async def test_typed_body_triangle_persists_exact_roles_and_rejects_legacy_overwrite(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'roles.json'
            def reopen():
                return mp_server.Room('Workshop','',path,'Host',host_authority=True,persist_campaign=True)
            self.room = reopen()
            host, old = await self.prop_client('Host'), await self.prop_client('Old')
            await self.send(host,'CART_BONDS','bond2')
            self.assertEqual(await self.read(host,'CART_BONDS_READY'),['CART_BONDS_READY','bond2'])
            a,b,c = (s*16 for s in 'abc')
            for peer, start in ((host,10),(old,20)):
                for i,key in enumerate((a,b,c)):
                    await self.bind_prop(peer,key,start+i)
            await self.send(host,'CART_TAKE',a,10,1,1)
            await self.read(host,'CART_FRAME')
            frame_a = TRANSFORM.replace('127.5000','0.5000')
            frame_b = frame_a.replace('14.2500','1.2500')
            ends = {a:(10,2,2),b:(11,1,1),c:(12,1,1)}
            async def set_joint(x,y,sx,sy,rev=0,action='set'):
                frames = (frame_b,frame_a) if x>y else (frame_a,frame_b)
                if action=='clear':
                    frames = ('-','-')
                await self.send(host,'CART_BOND2',x,*ends[x],y,*ends[y],rev,action,*frames,sx,sy)
                return await self.read(host,'CART_BOND2_STATE')
            self.assertEqual((await set_joint(b,c,6,1))[5:],['0','clear','-','-','0','0'])
            for x,y,sx,sy in ((b,a,3,2),(a,c,0,4),(b,c,6,1)):
                reply=await set_joint(x,y,sx,sy)
                expected=(sy,sx) if x>y else (sx,sy)
                self.assertEqual(reply[5:],['1','set',frame_a,frame_b,*map(str,expected)])
                self.assertEqual((await self.read(old,'CART_BOND_STATE'))[5:],['1','clear','-','-'])
            self.assertEqual(len(self.room.cart_bonds),3)
            # A main-only owner cannot replace a live typed edge, even with current body and pair revisions.
            await self.send(host,'CART_BONDS','bond1')
            await self.read(host,'CART_BONDS_READY')
            await self.send(host,'PING'); await self.read(host,'PONG')
            await self.send(host,'CART_BOND',a,*ends[a],b,*ends[b],1,'set',frame_a,frame_b)
            self.assertEqual((await self.read(host,'CART_BOND_STATE'))[5:],['1','clear','-','-'])
            self.assertEqual(self.room.cart_bonds[a,b],(1,'set',frame_a,frame_b,2,3))
            await self.send(host,'CART_BONDS','bond2')
            await self.read(host,'CART_BONDS_READY')
            await self.send(host,'PING'); await self.read(host,'PONG')
            self.assertEqual((await set_joint(a,b,1,3,1,'clear'))[5:],['1','set',frame_a,frame_b,'2','3'])
            self.assertEqual((await set_joint(b,a,3,2,1,'clear'))[5:],['2','clear','-','-','2','3'])
            await self.close(host[1]); await self.close(old[1])
            await asyncio.gather(*self.handlers)
            await self.room.finish_cart_checkpoints()
            self.room=reopen()
            self.assertEqual(self.room.cart_bonds[a,b],(2,'clear','-','-',2,3))
            self.assertEqual(self.room.cart_bonds[a,c],(1,'set',frame_a,frame_b,0,4))
            self.assertEqual(self.room.cart_bonds[b,c],(1,'set',frame_a,frame_b,6,1))
            guest=await self.prop_client('Guest')
            await self.send(guest,'CART_BONDS','bond2')
            await self.read(guest,'CART_BONDS_READY')
            await self.bind_prop(guest,a,40); await self.bind_prop(guest,b,41)
            self.assertEqual(await self.read(guest,'CART_BOND2_STATE'), [
                'CART_BOND2_STATE',a,'40',b,'41','2','clear','-','-','2','3'])
            await self.bind_prop(guest,c,42)
            for key,token,body,other in ((a,40,0,4),(b,41,6,1)):
                self.assertEqual(await self.read(guest,'CART_BOND2_STATE'), [
                    'CART_BOND2_STATE',key,str(token),c,'42','1','set',frame_a,frame_b,str(body),str(other)])
            await self.close(guest[1])
            await asyncio.gather(*self.handlers)

    async def test_persistent_prop_settle_disconnect_and_joint_clear_replay(self):
        import json
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'adventure.json'
            def reopen(**options):
                return mp_server.Room(options.get('name','Expedition'), '', options.get('file',path),
                                      options.get('host','Host'), host_authority=True,
                                      persist_campaign=options.get('persist',True))
            self.room = reopen()
            host = await self.prop_client('Host')
            a, b, c = ('a'*16, 'b'*16, 'c'*16)
            for i, key in enumerate((a,b,c)):
                await self.bind_prop(host, key, 10+i)
            await self.send(host, 'CART_TAKE', a, 10, 1, 1)
            frame = await self.read(host, 'CART_FRAME')
            velocity = '2.000,0.000,0.000,0.000,0.000,0.000'
            for step in range(5):
                pose = TRANSFORM.replace('14.2500', f'{20+step}.2500')
                await self.send(host, 'CART_STEP', a, 10, frame[3], 1000+step*50, pose, velocity)
                frame = await self.read(host, 'CART_FRAME')
            self.assertIsNone(self.room.cart_writer)
            self.assertEqual(self.room.cart_settled, {})
            anchor = TRANSFORM.replace('127.5000','1.0000')
            for end, token, expected, action in ((b,11,0,'set'), (c,12,0,'set'), (c,12,1,'clear')):
                joint_frame = anchor if action == 'set' else '-'
                await self.send(host,'CART_BOND',a,10,*frame[3:5],end,token,1,1,expected,action,joint_frame,joint_frame)
                reply = await self.read(host, 'CART_BOND_STATE')
                self.assertEqual(reply[5:7], [str(expected+1), action])
            final_a = TRANSFORM.replace('14.2500', '28.2500')
            await self.send(host, 'CART_SLEEP', a, 10, frame[3], 1500, final_a, velocity)
            await self.read(host, 'CART_FRAME')
            await self.send(host,'CART_TAKE',b,11,1,1)
            held = await self.read(host, 'CART_FRAME')
            final_b = TRANSFORM.replace('14.2500','31.2500')
            await self.send(host,'CART_STEP',b,11,held[3],2000,final_b,velocity)
            await self.read(host, 'CART_FRAME')
            await self.close(host[1])
            await asyncio.gather(*self.handlers)
            if self.room.cart_writer is not None:
                await self.room.cart_writer
            self.assertEqual(self.room.cart_saved_serial, self.room.cart_change_serial)
            saved = json.loads(path.read_text())['campaigns_v1']['Expedition']['host']['placed_props_v1']
            self.assertEqual(saved['placements'][b], ['SpObj_Cart_A_01', final_b])
            for other in [reopen(name='Elsewhere'),reopen(host='Another'),reopen(persist=False),
                          reopen(file=Path(folder)/'other.json')]:
                self.assertFalse(other.placed_carts)
            for candidate in (self.room, reopen(host='HOST')):
                # Long empty grace and a fresh process both create a free, stationary binding.
                candidate.world_empty_at = -mp_server.WORLD_REJOIN_GRACE
                candidate.resume_world(mp_server.Player(None), '127.0.0.1')
                self.assertEqual(candidate.placed_carts[a].pose, final_a)
                self.assertEqual(candidate.placed_carts[b].pose, final_b)
                self.assertEqual(candidate.placed_carts[b].velocity, '0,0,0,0,0,0')
                self.assertIsNone(candidate.placed_carts[b].owner)
                self.assertIsNone(candidate.placed_carts[b].released_by)
                self.assertFalse(candidate.placed_carts[b].held)
                self.assertEqual(candidate.placed_carts[b].stamp, 0)
            ephemeral = reopen(persist=False)
            ephemeral.placed_carts[a] = mp_server.PlacedCart(final_a)
            ephemeral.placed_carts[a].changed = True
            ephemeral.world_empty_at = -mp_server.WORLD_REJOIN_GRACE
            ephemeral.resume_world(mp_server.Player(None),'127.0.0.1')
            self.assertFalse(ephemeral.placed_carts)
            self.room = reopen()
            guest = await self.prop_client('Rejoined')
            first = await self.bind_prop(guest,a,40)
            self.assertEqual(first[2:8], ['40','1','1','free',final_a,'0'])
            await self.send(guest,'PING')
            async with asyncio.timeout(2):
                while True:
                    kind = (await guest[0].readline()).decode().split('\t')[0].strip()
                    self.assertNotIn(kind, ('', 'CART_BOND_STATE'))
                    if kind == 'PONG':
                        break
            await self.bind_prop(guest,b,41)
            self.assertEqual(await self.read(guest,'CART_BOND_STATE'),
                             ['CART_BOND_STATE',a,'40',b,'41','1','set',anchor,anchor])
            await self.bind_prop(guest,c,42)
            self.assertEqual(await self.read(guest,'CART_BOND_STATE'),
                             ['CART_BOND_STATE',a,'40',c,'42','2','clear','-','-'])
            await self.close(guest[1])
            await asyncio.gather(*self.handlers)

    async def test_prop_checkpoint_cannot_overwrite_a_newer_campaign_commit(self):
        from tempfile import TemporaryDirectory
        from threading import Event, current_thread, main_thread
        from unittest.mock import patch
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'adventure.json'
            def reopen():
                return mp_server.Room('Co-op QA', '', path, 'Host', host_authority=True, persist_campaign=True)
            self.room = reopen()
            host = await self.join('Host',campaign=True)
            key = 'a'*16
            cart = self.room.placed_carts[key] = mp_server.PlacedCart(TRANSFORM)
            cart.changed = True
            writing, resume = Event(), Event()
            original = self.room.prepare_save
            def pause_first_draft(state, durable):
                if current_thread() is not main_thread() and not writing.is_set():
                    writing.set()
                    if not resume.wait(4):
                        raise OSError('test worker timed out')
                return original(state, durable)
            with patch.object(self.room,'prepare_save',side_effect=pause_first_draft):
                self.room.checkpoint_carts(key)
                self.room.cart_wake.set()
                try:
                    self.assertTrue(await asyncio.to_thread(writing.wait, 2))
                    await self.send(host,'CFLAG','wind-locks',4)
                    self.assertEqual(await self.read(host,'CFLAG'), ['CFLAG','wind-locks','1','4'])
                finally:
                    resume.set()
                await self.room.finish_cart_checkpoints()
            loaded = reopen()
            self.assertEqual(loaded.campaign_flags['wind-locks'], (1,4))
            self.assertEqual(loaded.placed_carts[key].pose, TRANSFORM)
            self.assertFalse(list(Path(folder).glob('*.tmp')))
            await self.close(host[1])
            await asyncio.gather(*self.handlers)

    async def test_prop_checkpoint_skips_corrupt_or_missing_bond_endpoints(self):
        import json
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'story.json'
            a,b,c,d = (s*16 for s in 'abcd')
            props = {a:['SpObj_Cart_A_01',TRANSFORM], b:['SpObj_Cart_A_01',TRANSFORM],
                     c:['SpObj_Cart_A_01','broken'], d:['bad/kind',TRANSFORM], 'f'*16:['Tree',TRANSFORM]}
            anchor = TRANSFORM.replace('127.5000','1.0000')
            def load(pairs):
                record = {'placements': props, 'joints': pairs}
                path.write_text(json.dumps({'campaigns_v1': {'Room': {'host': {'placed_props_v1':record}}}}))
                return mp_server.Room('Room','',path,'Host',host_authority=True,persist_campaign=True)
            valid = [9,'set',anchor,anchor]
            good = load({a+':'+b:valid, a+':'+c:valid, d+':'+a:valid})
            self.assertEqual(set(good.placed_carts), {a,b})
            self.assertEqual(good.cart_bonds, {(a,b):tuple(valid)})
            for value in ([0,'clear','-','-'],[True,'clear','-','-'],[3,'clear',anchor,'-'],
                          [4,'set',TRANSFORM,anchor],[9,'ignore',anchor,anchor],
                          [9,'set',anchor,anchor,7,0],[9,'clear','-','-',True,0]):
                self.assertFalse(load({a+':'+b:value}).cart_bonds)

    async def test_bond_state_replays_for_both_loads_and_keeps_detach_revision(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        host = await self.prop_client('Host')
        guest = await self.prop_client('Guest')
        old = await self.prop_client('Old', bonds=False)
        a, b, c = 'a'*16, 'b'*16, 'c'*16
        anchor_a = TRANSFORM.replace('127.5000','0.5000')
        anchor_b = anchor_a.replace('14.2500','0.7500')
        for client, first in ((host,10), (guest,20), (old,30)):
            for n, key in enumerate((a,b,c)):
                await self.bind_prop(client, key, first+n)
        await self.send(host, 'CART_TAKE', a, 10, 1, 1)
        await self.read(host, 'CART_FRAME')
        # Reverse endpoint order. Local frames must follow their respective bodies.
        await self.send(host, 'CART_BOND', b,11,1,1,a,10,2,2,0,'set',anchor_b,anchor_a)
        def state(first, revision, op, *frames):
            return ['CART_BOND_STATE',a,str(first),b,str(first+1),str(revision),op,*frames]
        for client, first in ((host,10), (guest,20)):
            self.assertEqual(await self.read(client,'CART_BOND_STATE'),state(first,1,'set',anchor_a,anchor_b))
        # Retransmission with an older expected pair revision cannot overwrite the active joint.
        await self.send(host,'CART_BOND',a,10,2,2,b,11,1,1,0,'set',anchor_b,anchor_a)
        self.assertEqual(await self.read(host,'CART_BOND_STATE'),state(10,1,'set',anchor_a,anchor_b))
        await self.send(host,'CART_BOND',a,10,2,2,c,12,1,1,0,'set',anchor_a,anchor_b)
        await self.read(host,'CART_BOND_STATE')
        await self.send(old,'PING')
        while True:
            msg = (await asyncio.wait_for(old[0].readline(),2)).decode().split('\t')[0].strip()
            self.assertTrue(msg)
            self.assertNotEqual(msg,'CART_BOND_STATE')
            if msg == 'PONG':
                break

        late = await self.prop_client('Visitor')
        await self.bind_prop(late,b,41)
        await self.bind_prop(late,a,40)
        self.assertEqual(await self.read(late,'CART_BOND_STATE'),state(40,1,'set',anchor_a,anchor_b))
        await self.send(host,'CART_SLEEP',a,10,2,1800,TRANSFORM,'0.0,0.0,0.0,0.0,0.0,0.0',0)
        settled = await self.read(host,'CART_FRAME')
        self.assertEqual(settled[3:6], ['3','3','free'])
        await self.send(host,'CART_ACK',a,10,3,3,TRANSFORM)
        # Both are settled now. The connection that just drove A may publish the observed detach.
        await self.send(host,'CART_BOND',a,10,3,3,b,11,1,1,1,'clear','-','-')
        self.assertEqual(await self.read(host,'CART_BOND_STATE'),state(10,2,'clear','-','-'))
        self.assertEqual(await self.read(late,'CART_BOND_STATE'),state(40,2,'clear','-','-'))
        self.assertEqual(self.room.cart_bonds[(a,c)][1],'set')
        await self.send(host,'CART_BOND',a,10,3,3,b,11,1,1,1,'set',anchor_a,anchor_b)
        self.assertEqual(await self.read(host,'CART_BOND_STATE'),state(10,2,'clear','-','-'))
        await self.close(host[1])
        await self.send(late,'CART_LEAVE',b,41)
        await self.bind_prop(late,b,51)
        self.assertEqual(await self.read(late,'CART_BOND_STATE'),
                         ['CART_BOND_STATE',a,'40',b,'51','2','clear','-','-'])

    async def test_bond_rejects_foreign_stale_unbound_and_invalid_body_frames(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        host, guest = await self.prop_client('Host'), await self.prop_client('Guest')
        a, b = '1'*16, '2'*16
        frame = TRANSFORM.replace('127.5000','0.5000')
        for peer, first in ((host,10),(guest,20)):
            await self.bind_prop(peer,a,first)
            await self.bind_prop(peer,b,first+1)
        await self.send(host,'CART_TAKE',a,10,1,1)
        await self.read(host,'CART_FRAME')
        await self.send(guest,'CART_TAKE',b,21,1,1)
        await self.read(guest,'CART_FRAME')
        await self.send(guest,'PING')
        await self.read(guest,'PONG')
        self.assertIsNotNone(self.room.placed_carts[b].owner)
        async def claim(tok,epoch,rev,b_epoch,b_rev,anchor):
            await self.send(host,'CART_BOND',a,tok,epoch,rev,b,11,b_epoch,b_rev,0,'set',anchor,frame)
            return await self.read(host,'CART_BOND_STATE')
        absent = ['CART_BOND_STATE',a,'10',b,'11','0','clear','-','-']
        self.assertEqual(await claim(10,2,2,2,2,frame),absent)
        await self.send(guest,'CART_SLEEP',b,21,2,800,TRANSFORM,'0.0,0.0,0.0,0.0,0.0,0.0',0)
        while (await self.read(host,'CART_FRAME'))[3] != '3':
            pass
        self.assertEqual(await claim(10,2,2,3,3,frame),absent)   # no physics acknowledgement of B
        await self.send(host,'CART_ACK',b,11,3,3,TRANSFORM)
        for tok,epoch,rev,anchor in ((99,2,2,frame),(10,1,2,frame),(10,2,1,frame),(10,2,9,frame),
                                      (10,2,2,'1,2,3'),(10,2,2,TRANSFORM),(10,2,2,frame.replace('1.0000','0.0000'))):
            self.assertEqual(await claim(tok,epoch,rev,3,3,anchor),absent)
        self.assertFalse(self.room.cart_bonds)
        self.room.placed_carts[a].deadline = 0
        self.assertEqual(await claim(10,2,2,3,3,frame),absent)
        self.assertFalse(self.room.cart_bonds)

    async def test_concurrent_settled_bond_claims_and_reconnect_keep_one_joint(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        host, guest = await self.prop_client('Host'), await self.prop_client('Guest')
        a, b = '1'*16, '2'*16
        frame = TRANSFORM.replace('127.5000','0.5000')
        other = frame.replace('14.2500','1.2500')
        for peer, first in ((host,10),(guest,20)):
            await self.bind_prop(peer,a,first)
            await self.bind_prop(peer,b,first+1)
        for peer, key, token in ((host,a,10),(guest,b,21)):
            await self.send(peer,'CART_TAKE',key,token,1,1)
            await self.send(peer,'CART_SLEEP',key,token,2,1280,TRANSFORM,'0.0,0.0,0.0,0.0,0.0,0.0',0)
            for receiver in (host,guest):
                while (await self.read(receiver,'CART_FRAME'))[3] != '3':
                    pass
        for peer, first in ((host,10),(guest,20)):
            await self.send(peer,'CART_ACK',a,first,3,3,TRANSFORM)
            await self.send(peer,'CART_ACK',b,first+1,3,3,TRANSFORM)
            await self.send(peer,'PING')
            await self.read(peer,'PONG')
        # Each connection recently released one of the two props and has acknowledged both.
        await asyncio.gather(self.send(host,'CART_BOND',a,10,3,3,b,11,3,3,0,'set',frame,other),
                             self.send(guest,'CART_BOND',a,20,3,3,b,21,3,3,0,'set',other,frame))
        for peer in (host,guest):
            await self.send(peer,'PING')
            await self.read(peer,'PONG')
        selected = self.room.cart_bonds[a,b]
        self.assertIn(selected, ((1,'set',frame,other), (1,'set',other,frame)))
        await self.close(guest[1])
        # Wait until the former connection actually left the room.
        while any(p.name == 'Guest' for p in self.room.players):
            await self.read(host,'ROSTER')
        guest = await self.prop_client('Guest')
        await self.bind_prop(guest,b,51)
        await self.bind_prop(guest,a,50)
        expected = ['CART_BOND_STATE',a,'50',b,'51','1',*selected[1:]]
        self.assertEqual(await self.read(guest,'CART_BOND_STATE'), expected)
        await self.send(guest,'CART_BOND',a,50,3,3,b,51,3,3,1,'clear','-','-')
        self.assertEqual(await self.read(guest,'CART_BOND_STATE'), expected)
        self.assertEqual(self.room.cart_bonds[a,b], selected)

    async def test_cart_expiry_stale_load_and_invalid_placement(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        key = '5a4ee47adf1e95e1'
        host = await self.cart_client('Host')
        for invalid in ('0'*16,'f'*16,'not-a-placement'):
            await self.send(host,'CART_BIND',invalid,1,TRANSFORM)
        await self.send(host,'CART_BIND',key,1,TRANSFORM)
        await self.read(host,'CART_STATE')
        self.assertEqual(list(self.room.placed_carts),[key])
        await self.send(host,'CART_ACK',key,1,1,1,TRANSFORM)
        await self.send(host,'CART_TAKE',key,1,1,1)
        await self.read(host,'CART_STATE')
        self.room.placed_carts[key].deadline = 0
        await self.send(host,'CART_BIND',key,2,TRANSFORM)
        await self.read(host,'CART_STATE')
        self.assertEqual((await self.read(host,'CART_STATE'))[2:6],['2','3','3','free'])
        await self.send(host,'CART_ACK',key,1,3,3,TRANSFORM)
        await self.send(host,'CART_TAKE',key,2,3,3)
        self.assertEqual((await self.read(host,'CART_STATE'))[5], 'free')

    async def test_host_owns_life_and_campaign_when_guest_arrives_first(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        guest = await self.join('Guest', campaign=True)
        await self.send(guest, 'WBIND', ENEMY, CAP, 15, 100)
        await self.send(guest, 'CFLAG', 'fire-locks', 1)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        self.assertEqual(self.room.enemy_life, {})
        self.assertEqual(self.room.campaign_flags, {})

        host = await self.join('Host', campaign=True)
        self.assertEqual((await self.bind(host))[-3:], ['1', '100', '100'])
        self.assertEqual((await self.read(guest, 'WLIFE'))[-3:], ['1', '100', '100'])
        self.assertEqual((await self.bind(guest, hp=15))[-3:], ['1', '100', '100'])
        await self.send(guest, 'WDAMAGE', ENEMY, 40, 15)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        self.assertEqual(self.room.enemy_life[ENEMY].life, 100)

        await self.send(host, 'WDAMAGE', ENEMY, 1, 14)
        self.assertEqual((await self.read(host, 'WLIFE'))[-3:], ['2', '86', '100'])
        self.assertEqual((await self.read(guest, 'WLIFE'))[-3:], ['2', '86', '100'])
        await self.send(host, 'CFLAG', 'fire-locks', 2)
        self.assertEqual(await self.read(guest, 'CFLAG'), ['CFLAG', 'fire-locks', '1', '2'])

    async def test_environment_comes_from_the_designated_host(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        host = await self.join('Host', field=True)
        guest = await self.join('Guest', field=True)
        self.assertEqual(await self.read(host, 'ENV_ROLE'), ['ENV_ROLE', 'host'])
        self.assertEqual(await self.read(guest, 'ENV_ROLE'), ['ENV_ROLE', 'guest'])
        await self.send(guest, 'ENVIRONMENT', 10, 5500000, 1, 4, 600)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        guest_room = next(p for p in self.room.players if p.name == 'Guest')
        self.assertEqual(guest_room.environment_at, 0.)

        for values in ((2, 8640000, 0, 0, 0), (-1, 0, 0, 0, 0), (1000001, 0, 0, 0, 0),
                       ('bad', 500, 0, 0, 0), (2, 4320000, 12, 1, 500), (2, 0, 1, 1, 1001),
                       (2, 0, 1, 11, 0), (2, 0, 11, 11, 1)):
            await self.send(host, 'ENVIRONMENT', *values)
        await self.send(host, 'PING')
        await self.read(host, 'PONG')
        host_room = next(p for p in self.room.players if p.name == 'Host')
        self.assertEqual(host_room.environment_at, 0.)

        await self.send(host, 'ENVIRONMENT', 2, 4320000, 1, 4, 600)
        self.assertEqual(await self.read(guest, 'ENVIRONMENT'), ['ENVIRONMENT', '2', '4320000', '11', '11', '0'])
        self.assertGreater(host_room.environment_at, 0.)

        legacy = await self.join('Legacy', field=True)
        for peer in (host, guest):
            await self.send(peer, 'ENV_ENABLE', 'climate1')
            self.assertEqual(await self.read(peer, 'ENV_READY'), ['ENV_READY', 'climate1'])
        await asyncio.sleep(.04)
        await self.send(host, 'ENVIRONMENT', 2, 4320100, 1, 4, 600, 9, 'nan,0,0')
        await self.send(host, 'ENVIRONMENT', 2, 4320100, 1, 4, 600, 9, '10,20,30')
        self.assertEqual(await self.read(guest, 'ENVIRONMENT'),
                         ['ENVIRONMENT', '2', '4320100', '1', '4', '600', '9', '10.0,20.0,30.0'])
        self.assertEqual(await self.read(legacy, 'ENVIRONMENT'), ['ENVIRONMENT', '2', '4320100', '11', '11', '0'])

    async def test_only_designated_host_can_own_motion_after_reconnect(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        host = await self.join('Host', field=True)
        guest = await self.join('Guest', field=True)
        await self.bind(host)
        await self.bind(guest)
        await self.send(guest, 'WCLAIM', ENEMY)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        self.assertEqual(self.room.field_actors, {})

        await self.send(host, 'WCLAIM', ENEMY)
        self.assertEqual(await self.read(host, 'WROLE'), ['WROLE', ENEMY, '1', '1'])
        self.assertEqual(await self.read(guest, 'WROLE'), ['WROLE', ENEMY, '1', '0'])
        state = self.room.field_actors[ENEMY]
        state.owner_since -= mp_server.FIELD_LEASE + 1
        await self.send(guest, 'WKEEP', ENEMY)
        await self.send(guest, 'WPOSE', ENEMY, 1, TRANSFORM)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        self.assertEqual(state.field_owner.name, 'Host')
        self.assertEqual(state.field_revision, 0)

        await self.send(host, 'WPOSE', ENEMY, 1, TRANSFORM)
        self.assertEqual(await self.read(guest, 'WPOSE'), ['WPOSE', ENEMY, '1', '1', TRANSFORM])
        await self.close(host[1])
        self.assertEqual(await self.read(guest, 'WROLE'), ['WROLE', ENEMY, '2', '0'])
        await self.send(guest, 'WCLAIM', ENEMY)
        self.assertEqual(await self.read(guest, 'WROLE'), ['WROLE', ENEMY, '2', '0'])
        self.assertIsNone(state.field_owner)

        host = await self.join('Host', field=True)
        await self.bind(host)
        await self.send(host, 'WCLAIM', ENEMY)
        self.assertEqual(await self.read(host, 'WROLE'), ['WROLE', ENEMY, '3', '1'])
        self.assertEqual(await self.read(guest, 'WROLE'), ['WROLE', ENEMY, '3', '0'])
        await self.send(host, 'WPOSE', ENEMY, 3, TRANSFORM)
        self.assertEqual(await self.read(guest, 'WPOSE'), ['WPOSE', ENEMY, '3', '1', TRANSFORM])

    async def test_shared_hits_and_duplicate_events(self):
        host, guest = await self.join('Host'), await self.join('Guest')
        self.assertEqual((await self.bind(host))[-3:], ['1', '100', '100'])
        await self.bind(guest)
        for peer, sequence, amount, expected in ((host, 1, 21, 79), (guest, 1, 32, 47), (host, 2, 99, 0)):
            await self.send(peer, 'WDAMAGE', ENEMY, sequence, amount)
            state_for_host = await self.read(host, 'WLIFE')
            self.assertEqual(state_for_host, await self.read(guest, 'WLIFE'))
            self.assertEqual(int(state_for_host[-2]), expected)
            await self.send(peer, 'WDAMAGE', ENEMY, sequence, amount)
            await self.send(peer, 'PING')
            await self.read(peer, 'PONG')
            self.assertEqual(self.room.enemy_life[ENEMY].life, expected)

    async def test_room_keeps_health_when_guest_reconnects(self):
        host, guest = await self.join('Host'), await self.join('Guest')
        await self.bind(host)
        await self.bind(guest)
        await self.send(guest, 'WDAMAGE', ENEMY, 10, 40)
        self.assertEqual((await self.read(host, 'WLIFE'))[-2], '60')
        await self.close(guest[1])
        await self.read(host, 'EVENT')   # wait for the old Guest's leave, rather than depending on socket timing
        while any(player.name == 'Guest' for player in self.room.players):
            await self.read(host, 'ROSTER')
        guest = await self.join('Guest')
        self.assertEqual((await self.bind(guest))[-3:], ['2', '60', '100'])
        await self.send(guest, 'WDAMAGE', ENEMY, 1, 15)
        self.assertEqual((await self.read(host, 'WLIFE'))[-2], '45')

    async def test_room_preserves_health_and_locks_during_a_brief_full_outage(self):
        host = await self.join('Host', campaign=True)
        guest = await self.join('Guest', campaign=True)
        observer = await self.join('Legacy', life=False)
        await self.bind(host)
        await self.bind(guest)
        await self.send(guest, 'WDAMAGE', ENEMY, 1, 25)
        await self.read(host, 'WLIFE')
        await self.send(host, 'CFLAG', 'fire-locks', 31)
        await self.read(guest, 'CFLAG')

        await self.close(host[1])
        await self.close(guest[1])
        while self.room.world_empty_at is None:
            await self.read(observer, 'ROSTER')
        guest = await self.join('Guest', campaign=True)
        self.assertEqual(await self.read(guest, 'CFLAG'), ['CFLAG', 'fire-locks', '1', '31'])
        self.assertEqual((await self.bind(guest))[-3:], ['2', '75', '100'])

        await self.close(guest[1])
        while self.room.world_empty_at is None:
            await self.read(observer, 'ROSTER')
        self.room.world_empty_at -= mp_server.WORLD_REJOIN_GRACE
        host = await self.join('Host', campaign=True)
        self.assertEqual((await self.bind(host))[-3:], ['1', '100', '100'])
        self.assertEqual(self.room.campaign_flags, {})

    async def test_damage_submitted_with_a_new_phase_binding(self):
        host, guest = await self.join('Host'), await self.join('Guest')
        key = ENEMY + '-21'
        self.assertEqual((await self.bind(host, key, 1, 1))[-2], '1')
        await self.send(guest, 'WBIND', key, CAP, 1, 1)
        await self.send(guest, 'WDAMAGE', key, 1, 1)
        self.assertEqual((await self.read(guest, 'WLIFE'))[-2], '1')
        self.assertEqual((await self.read(guest, 'WLIFE'))[-2], '0')
        self.assertEqual((await self.read(host, 'WLIFE'))[-2], '0')

    async def test_a_lower_observed_life_at_binding_reaches_existing_peers(self):
        host, guest = await self.join('Host'), await self.join('Guest')
        self.assertEqual((await self.bind(host))[-3:], ['1', '100', '100'])
        self.assertEqual((await self.bind(guest, hp=80))[-3:], ['2', '80', '100'])
        self.assertEqual((await self.read(host, 'WLIFE'))[-3:], ['2', '80', '100'])
        self.assertEqual((await self.bind(guest))[-3:], ['2', '80', '100'])

    async def test_phase_scopes_and_late_binding(self):
        host, guest = await self.join('Host'), await self.join('Guest')
        earlier, later = ENEMY + '-11', ENEMY + '-21'
        await self.bind(host, earlier, 1, 1)
        await self.send(host, 'WDAMAGE', earlier, 1, 1)
        self.assertEqual((await self.read(host, 'WLIFE'))[-2], '0')
        self.assertEqual((await self.bind(guest, earlier, 1, 1))[-2], '0')
        self.assertEqual((await self.bind(host, later, 1, 1))[-2], '1')
        self.assertEqual((await self.bind(guest, later, 1, 1))[-2], '1')

    async def test_simultaneous_hits_each_count_once(self):
        host, guest = await self.join('Host'), await self.join('Guest')
        await self.bind(host)
        await self.bind(guest)
        await asyncio.gather(self.send(host, 'WDAMAGE', ENEMY, 1, 12), self.send(guest, 'WDAMAGE', ENEMY, 1, 36))
        for peer in (host, guest):
            snapshots = [await self.read(peer, 'WLIFE'), await self.read(peer, 'WLIFE')]
            self.assertEqual({int(s[-3]) for s in snapshots}, {2, 3})
            latest = max(snapshots, key=lambda s: int(s[-3]))
            self.assertEqual(latest[-2:], ['52', '100'])

    async def test_old_clients_and_mismatched_classes_cannot_damage(self):
        host = await self.join('Host')
        await self.bind(host)
        old, mismatch = await self.join('Legacy', False), await self.join('Mismatch')
        for peer, kind, cap in ((old, CAP, 100), (mismatch, 'abcdefab', 100), (mismatch, CAP, 80)):
            await self.send(peer, 'WBIND', ENEMY, kind, cap, cap)
            await self.send(peer, 'WDAMAGE', ENEMY, 1, 20)
            await self.send(peer, 'PING')
            await self.read(peer, 'PONG')
        self.assertEqual(self.room.enemy_life[ENEMY].life, 100)

    async def claim(self, client, owner, epoch, key=ENEMY):
        await self.bind(client, key)
        await self.send(client, 'WCLAIM', key)
        self.assertEqual(await self.read(client, 'WROLE'), ['WROLE', key, str(epoch), str(owner)])

    async def focus_client(self, name):
        client = await self.join(name, field=True)
        await self.send(client, 'WFOCUS_ENABLE', 'focus1')
        self.assertEqual(await self.read(client, 'WORLD'), ['WORLD', 'focus1'])
        return client

    async def test_timed_enemy_poses_keep_sender_spacing_across_a_burst(self):
        host, guest = await self.focus_client('Host'), await self.focus_client('Guest')
        for client in (host,guest):
            await self.send(client,'WTIME_ENABLE','ticks1')
            self.assertEqual(await self.read(client,'WORLD'), ['WORLD','ticks1'])
        await self.claim(host,1,1)
        await self.claim(guest,0,1)
        for tick in (1000,1065,1065,1050,1130):
            await self.send(host,'WFOCUS',ENEMY,1,TRANSFORM,'Walk','1.0','none','-',tick)
        for revision,tick in enumerate((1000,1065,1130),1):
            frame=await self.read(guest,'WFOCUS')
            self.assertEqual((frame[3],frame[-1]), (str(revision),str(tick)))
        legacy = await self.focus_client('Old')
        await self.claim(legacy,0,1)
        self.assertEqual((await self.read(legacy,'WFOCUS'))[-2:],['none','-'])

    async def test_field_focus_identifies_the_victim_and_supports_existing_clients(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        host, guest = await self.focus_client('Host'), await self.focus_client('Guest')
        await self.claim(host, 1, 1)
        await self.claim(guest, 0, 1)
        point = '9.5,120.0,-20.0'
        await self.send(host, 'WFOCUS', ENEMY, 1, TRANSFORM, 'Attack', '12.0', 'peer', point)
        self.assertEqual((await self.read(guest, 'WFOCUS'))[3:], ['1', TRANSFORM, 'Attack', '12.0', 'self', point])
        legacy = await self.join('Old', field=True)
        await self.claim(legacy, 0, 1)
        self.assertEqual((await self.read(legacy, 'WPOSE'))[3:], ['1', TRANSFORM, 'Attack', '12.0'])
        await self.close(guest[1])
        while 'Guest' in (await self.read(host, 'SLOTS'))[2::2]:
            pass
        state = self.room.field_actors[ENEMY]
        self.assertIsNone(next((p for p in self.room.players if p.name == 'Guest'), None))
        returning = await self.focus_client('Guest')
        await self.claim(returning, 0, 1)
        # A new connection reusing a slot never inherits the departed player's attack.
        self.assertEqual(state.field_packet(ENEMY, self.room.players[-1], self.room.players).decode().split()[-2:],
                         ['none', '-'])
        state.field_at -= .05
        for who, bad_point in [('none', point), ('self', 'nan,1.0,2.0'), ('self', '1.0,2.0,10001.0'), ('unknown', '-')]:
            await self.send(host, 'WFOCUS', ENEMY, 1, TRANSFORM, '-', 0, who, bad_point)
        await self.send(host, 'PING')
        await self.read(host, 'PONG')
        self.assertEqual(state.field_revision, 1)

    async def test_nearby_guest_can_run_ai_between_attacks_and_host_recovers_a_stall(self):
        self.room = mp_server.Room('Co-op QA', '', None, 'Host', host_authority=True)
        host, guest = await self.focus_client('Host'), await self.focus_client('Guest')
        await self.claim(host, 1, 1)
        await self.claim(guest, 0, 1)
        await self.send(host, 'POS', 52, 127, -19)
        await self.send(guest, 'POS', 15, 127, -19)
        await self.send(host, 'WFOCUS', ENEMY, 1, TRANSFORM, 'MeleeWeaponDoubleAttack', '7.0', 'self', '52.0,127.0,-19.0')
        await self.read(guest, 'WFOCUS')
        state = self.room.field_actors[ENEMY]
        state.owner_since -= 2
        await self.send(guest, 'WKEEP', ENEMY, 1, 1)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        self.assertEqual(state.field_owner.name, 'Host')
        state.field_at -= .05
        await self.send(host, 'WFOCUS', ENEMY, 1, TRANSFORM, 'Run', '0.0', 'self', '52.0,127.0,-19.0')
        await self.read(guest, 'WFOCUS')
        await self.send(guest, 'WKEEP', ENEMY, 1, 9)
        await self.send(guest, 'WKEEP', ENEMY, 1, 2)
        self.assertEqual(await self.read(guest, 'WROLE'), ['WROLE', ENEMY, '2', '1'])
        self.assertEqual(await self.read(host, 'WROLE'), ['WROLE', ENEMY, '2', '0'])
        await self.send(host, 'WFOCUS', ENEMY, 1, TRANSFORM, 'Run', '3.0', 'none', '-')
        await self.send(guest, 'WDAMAGE', ENEMY, 1, 50)
        await self.send(guest, 'WFOCUS', ENEMY, 2, TRANSFORM, 'Attack', '3.0', 'self', '15.0,127.0,-19.0')
        self.assertEqual((await self.read(host, 'WFOCUS'))[-2:], ['peer', '15.0,127.0,-19.0'])
        self.assertEqual(self.room.enemy_life[ENEMY].life, 100)
        self.assertEqual(state.field_revision, 1)
        state.field_at = state.owner_since = mp_server.time.monotonic() - mp_server.FIELD_LEASE - .1
        await self.send(host, 'WKEEP', ENEMY)
        self.assertEqual(await self.read(host, 'WROLE'), ['WROLE', ENEMY, '3', '1'])
        self.assertIsNone(state.focus)

    async def test_only_the_current_owner_controls_a_field_actor(self):
        host = await self.join('Host', field=True)
        guest = await self.join('Guest', field=True)
        await self.claim(host, 1, 1)
        await self.claim(guest, 0, 1)
        for peer, epoch, transform in ((guest, 1, TRANSFORM), (host, 0, TRANSFORM),
                                       (host, 1, TRANSFORM.replace('-19.2000', 'nan')),
                                       (host, 1, TRANSFORM.replace('-19.2000', '-99999.9999')),
                                       (host, 1, '0.0,0.0,0.0,' + ','.join(['1.0,0.0,0.0'] * 3))):
            await self.send(peer, 'WPOSE', ENEMY, epoch, transform)
            await self.send(peer, 'PING')
            await self.read(peer, 'PONG')
            self.assertEqual(self.room.field_actors[ENEMY].field_revision, 0)
        await self.send(host, 'WPOSE', ENEMY, 1, TRANSFORM)
        self.assertEqual(await self.read(guest, 'WPOSE'), ['WPOSE', ENEMY, '1', '1', TRANSFORM])

    async def test_world_host_takes_over_after_loading_the_guest_snapshot(self):
        self.room.configured_world_host = self.room.world_host = 'Host'
        guest = await self.join('Guest', field=True)
        await self.claim(guest, 1, 1)
        await self.send(guest, 'WPOSE', ENEMY, 1, TRANSFORM)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        host = await self.join('Host', field=True)
        await self.claim(host, 0, 1)
        self.assertEqual(await self.read(host, 'WPOSE'), ['WPOSE', ENEMY, '1', '1', TRANSFORM])

        for epoch, revision in ((0, 1), (1, 2)):
            await self.send(host, 'WKEEP', ENEMY, epoch, revision)
            await self.send(host, 'PING')
            await self.read(host, 'PONG')
            self.assertEqual(self.room.field_actors[ENEMY].field_owner.name, 'Guest')
        await self.send(host, 'WKEEP', ENEMY, 1, 1)
        self.assertEqual(await self.read(host, 'WROLE'), ['WROLE', ENEMY, '2', '1'])
        self.assertEqual(await self.read(guest, 'WROLE'), ['WROLE', ENEMY, '2', '0'])

        await self.send(guest, 'WDAMAGE', ENEMY, 1, 25)
        self.assertEqual((await self.read(host, 'WLIFE'))[-3:], ['2', '75', '100'])
        await self.close(host[1])
        self.assertEqual(await self.read(guest, 'WROLE'), ['WROLE', ENEMY, '3', '1'])

    async def test_field_owner_transfers_on_unload_or_disconnect(self):
        host = await self.join('Host', field=True)
        guest = await self.join('Guest', field=True)
        await self.claim(host, 1, 1)
        await self.claim(guest, 0, 1)
        await self.send(host, 'WDAMAGE', ENEMY, 1, 16)
        await self.read(host, 'WLIFE')
        await self.read(guest, 'WLIFE')
        await self.send(host, 'WRELEASE', ENEMY)
        self.assertEqual(await self.read(guest, 'WROLE'), ['WROLE', ENEMY, '2', '1'])
        await self.claim(host, 0, 2)
        await self.send(guest, 'WPOSE', ENEMY, 1, TRANSFORM)
        await self.send(guest, 'WPOSE', ENEMY, 2, TRANSFORM)
        self.assertEqual(await self.read(host, 'WPOSE'), ['WPOSE', ENEMY, '2', '1', TRANSFORM])
        await self.close(guest[1])
        self.assertEqual(await self.read(host, 'WROLE'), ['WROLE', ENEMY, '3', '1'])
        self.assertEqual(self.room.enemy_life[ENEMY].life, 84)

    async def test_stalled_owner_loses_lease_with_its_connection_open(self):
        host = await self.join('Host', field=True)
        guest = await self.join('Guest', field=True)
        await self.claim(host, 1, 1)
        await self.claim(guest, 0, 1)
        await self.send(host, 'WPOSE', ENEMY, 1, TRANSFORM)
        self.assertEqual((await self.read(guest, 'WPOSE'))[2:4], ['1', '1'])
        await self.send(guest, 'WKEEP', ENEMY)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        self.assertEqual(self.room.field_actors[ENEMY].field_owner.name, 'Host')
        await asyncio.sleep(mp_server.FIELD_LEASE + .05)
        await self.send(guest, 'WKEEP', ENEMY)
        self.assertEqual(await self.read(host, 'WROLE'), ['WROLE', ENEMY, '2', '0'])
        self.assertEqual(await self.read(guest, 'WROLE'), ['WROLE', ENEMY, '2', '1'])
        await self.send(host, 'WPOSE', ENEMY, 1, TRANSFORM)
        await self.send(host, 'PING')
        await self.read(host, 'PONG')
        self.assertEqual(self.room.field_actors[ENEMY].field_revision, 0)
        await self.send(guest, 'WPOSE', ENEMY, 2, TRANSFORM)
        self.assertEqual(await self.read(host, 'WPOSE'), ['WPOSE', ENEMY, '2', '1', TRANSFORM])

    async def test_field_owner_can_forward_a_valid_animation_and_frame(self):
        host = await self.join('Host', field=True)
        guest = await self.join('Guest', field=True)
        await self.claim(host, 1, 1)
        await self.claim(guest, 0, 1)
        for name, frame in (('bad clip', '10.5'), ('LeftHandAttack', 'nan'), ('Walk', '-0.5'), ('Walk', '25000.0')):
            await self.send(host, 'WPOSE', ENEMY, 1, TRANSFORM, name, frame)
            await self.send(host, 'PING')
            await self.read(host, 'PONG')
            self.assertEqual(self.room.field_actors[ENEMY].field_revision, 0)
        await self.send(host, 'WPOSE', ENEMY, 1, TRANSFORM, 'LeftHandAttack', '10.5')
        self.assertEqual(await self.read(guest, 'WPOSE'), ['WPOSE', ENEMY, '1', '1', TRANSFORM, 'LeftHandAttack', '10.5'])

    async def test_boss_action_and_part_poses_are_scoped_to_owner_and_phase(self):
        host = await self.join('Host', field=True)
        guest = await self.join('Guest', field=True)
        for client, owner in ((host, 1), (guest, 0)):
            await self.bind(client, ENEMY + '-11', 1, 1)
            await self.send(client, 'WCLAIM', ENEMY, 'colgera')
            self.assertEqual(await self.read(client, 'WROLE'), ['WROLE', ENEMY, '1', str(owner)])
        parts = ';'.join([TRANSFORM] * 9 + ['-'])
        for writer, epoch, phase, action, poses in (
            (guest, 1, 1, 133, parts),
            (host, 0, 1, 133, parts),
            (host, 1, 1, 512, parts),
            (host, 1, 1, 133, parts + ';-'),
            (host, 1, 2, 133, parts),
        ):
            await self.send(writer, 'WBOSS', ENEMY, epoch, phase, action, poses)
            await self.send(writer, 'PING')
            await self.read(writer, 'PONG')
            self.assertEqual(self.room.field_actors[ENEMY].field_revision, 0)
        await self.send(host, 'WBOSS', ENEMY, 1, 1, 133, parts)
        self.assertEqual(await self.read(guest, 'WBOSS'), ['WBOSS', ENEMY, '1', '1', '1', '133', parts])
        await self.bind(host, ENEMY + '-21', 1, 1)
        await asyncio.sleep(.04)
        await self.send(host, 'WBOSS', ENEMY, 1, 2, 138, parts)
        self.assertEqual(await self.read(guest, 'WBOSS'), ['WBOSS', ENEMY, '1', '2', '2', '138', parts])
        await asyncio.sleep(.04)
        await self.send(host, 'WBOSS', ENEMY, 1, 1, 76, parts)
        await self.send(host, 'PING')
        await self.read(host, 'PONG')
        self.assertEqual(self.room.field_actors[ENEMY].field_revision, 2)
        await self.close(host[1])
        self.assertEqual(await self.read(guest, 'WROLE'), ['WROLE', ENEMY, '2', '1'])

    async def test_queen_gibdo_accepts_only_its_root_pose(self):
        host = await self.join('Host', field=True)
        guest = await self.join('Guest', field=True)
        gibdo = '8c2e82a7d12f2460'
        await self.bind(host)
        await self.send(host, 'WCLAIM', ENEMY, 'queen-gibdo')
        await self.send(host, 'PING')
        await self.read(host, 'PONG')
        self.assertNotIn(ENEMY, self.room.field_actors)
        for client, owner in ((host, 1), (guest, 0)):
            await self.send(client, 'WBIND', gibdo, mp_server.QUEEN_GIBDO_CLASS, 3335, 3335)
            await self.read(client, 'WLIFE')
            await self.send(client, 'WCLAIM', gibdo, 'queen-gibdo')
            self.assertEqual(await self.read(client, 'WROLE'), ['WROLE', gibdo, '1', str(owner)])
        root = ';'.join([TRANSFORM] + ['-'] * 9)
        for action, poses in ((138, root), (0, root.replace(';-', ';' + TRANSFORM, 1))):
            await self.send(host, 'WBOSS', gibdo, 1, 1, action, poses)
        await self.send(host, 'PING')
        await self.read(host, 'PONG')
        self.assertEqual(self.room.field_actors[gibdo].field_revision, 0)
        await self.send(host, 'WBOSS', gibdo, 1, 1, 0, root)
        self.assertEqual(await self.read(guest, 'WBOSS'), ['WBOSS', gibdo, '1', '1', '1', '0', root])

    async def test_revive_requires_current_nearby_teammate_and_is_granted_once(self):
        host = await self.join('Host', revive=True)
        guest = await self.join('Guest', revive=True)
        visitor = await self.join('Legacy')
        near = '14.0,127.0,-12.0'
        await self.send(host, 'RSTAT', 'up', 0, '35.0,127.0,-12.0')
        self.assertEqual((await self.read(guest, 'RSTATE'))[1:4], ['0', 'up', '0'])
        await self.send(guest, 'RSTAT', 'down', 21, near)
        self.assertEqual(await self.read(host, 'RSTATE'), ['RSTATE', '1', 'down', '1', near])
        for client, slot, token in ((host, 1, 1), (visitor, 1, 1), (guest, 1, 1)):
            await self.send(client, 'RHELP', slot, token)
            await self.send(client, 'PING')
            await self.read(client, 'PONG')
        downed = next(player for player in self.room.players if player.name == 'Guest')
        self.assertFalse(downed.revive_granted)
        await asyncio.sleep(.13)
        await self.send(host, 'RSTAT', 'up', 0, near)
        await self.read(guest, 'RSTATE')
        await self.send(host, 'RHELP', 1, 42)
        await self.send(host, 'PING')
        await self.read(host, 'PONG')
        self.assertFalse(downed.revive_granted)
        await self.send(host, 'RHELP', 1, 1)
        self.assertEqual(await self.read(guest, 'RGO'), ['RGO', '21'])
        await self.send(host, 'RHELP', 1, 1)
        await self.send(host, 'PING')
        await self.read(host, 'PONG')
        await self.send(guest, 'PING')
        self.assertEqual((await asyncio.wait_for(guest[0].readline(), 2)).strip(), b'PONG')
        await self.close(guest[1])
        self.assertEqual((await self.read(host, 'RSTATE'))[1:4], ['1', 'off', '0'])

    async def test_guest_contributes_new_terminal_without_importing_an_older_save(self):
        self.room = mp_server.Room('Story', '', None, 'Host', host_authority=True)
        guest = await self.join('Guest',campaign=True)
        wind = 'wind-locks'
        await self.send(guest,'CFLAG',wind,16)
        await self.send(guest,'PING')
        await self.read(guest,'PONG')
        self.assertFalse(self.room.campaign_flags)
        host = await self.join('Host',campaign=True)
        await self.send(host,'CFLAG',wind,1)
        for peer in (host,guest):
            self.assertEqual(await self.read(peer,'CFLAG'),['CFLAG',wind,'1','1'])
        await self.send(guest,'CFLAG',wind,19)   # personal bit 16 and host bit 1, plus newly opened bit 2
        for peer in (host,guest):
            self.assertEqual(await self.read(peer,'CFLAG'),['CFLAG',wind,'2','3'])
        for value in (0,19,19):
            await self.send(guest,'CFLAG',wind,value)
            self.assertEqual(await self.read(guest,'CFLAG'),['CFLAG',wind,'2','3'])
        await self.send(guest,'CFLAG','water-locks',8)
        await self.send(guest,'CFLAG','water-locks',9)
        await self.send(guest,'PING')
        await self.read(guest,'PONG')
        self.assertNotIn('water-locks',self.room.campaign_flags)
        await self.close(host[1])
        while any(p.name=='Host' for p in self.room.players):
            await self.read(guest,'ROSTER')
        await self.send(guest,'CFLAG',wind,23)
        await self.send(guest,'PING')
        await self.read(guest,'PONG')
        self.assertEqual(self.room.campaign_flags[wind],(2,3))
        host = await self.join('Host',campaign=True)
        self.assertEqual(await self.read(host,'CFLAG'),['CFLAG',wind,'2','3'])
        await self.send(guest,'CFLAG',wind,23)
        self.assertEqual(await self.read(guest,'CFLAG'),['CFLAG',wind,'2','3'])
        await self.close(guest[1])
        while any(p.name=='Guest' for p in self.room.players):
            await self.read(host,'ROSTER')
        late = await self.join('Guest',campaign=True)
        self.assertEqual(await self.read(late,'CFLAG'),['CFLAG',wind,'2','3'])
        await self.send(late,'CFLAG',wind,31)
        self.assertEqual(await self.read(late,'CFLAG'),['CFLAG',wind,'2','3'])

    async def test_named_campaign_state_survives_restart_and_grace_and_isolated_adventures(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            path = Path(directory)/'story.json'
            path.write_text('{"tiers": {}, "best": {}, "slots": {}}')
            def open_room(file=path, name='Story', host='Host', persist=True):
                return mp_server.Room(name,'',file,host,host_authority=True,persist_campaign=persist)
            self.room = open_room()
            host = await self.join('Host',campaign=True)
            for key,mask in mp_server.CAMPAIGN_MASKS.items():
                for revision, value in enumerate((0,mask),1):
                    await self.send(host,'CFLAG',key,value)
                    self.assertEqual(await self.read(host,'CFLAG'),['CFLAG',key,str(revision),str(value)])
            expected = {key:(2,v) for key,v in mp_server.CAMPAIGN_MASKS.items()}
            self.assertEqual(open_room(host='HOST').campaign_flags,expected)
            self.assertEqual(open_room(persist=False).campaign_flags,{})
            self.assertEqual(open_room(name='Second run').campaign_flags,{})
            self.assertEqual(open_room(host='Other').campaign_flags,{})
            self.assertEqual(open_room(Path(directory)/'another.json').campaign_flags,{})
            other = open_room(host='Other')
            other.campaign_record(create=True)['wind-locks']=[1,0]
            other.save(durable=True)
            self.assertEqual(open_room(host='Other').campaign_flags,{'wind-locks':(1,0)})
            self.assertEqual(open_room().campaign_flags,expected)
            self.assertFalse(list(Path(directory).glob('*.tmp')))
            participant = next(iter(self.room.players))
            session_only = open_room(persist=False)
            session_only.campaign_flags.update(expected)
            for room, outcome in ((session_only,{}),(self.room,expected)):
                room.world_empty_at = -mp_server.WORLD_REJOIN_GRACE
                room.resume_world(participant,'127.0.0.1')
                self.assertEqual(room.campaign_flags,outcome)

    async def test_campaign_retries_a_failed_replace_before_sending_the_new_revision(self):
        import json
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'story.json'
            def reopen():
                return mp_server.Room('Story', '', path, 'Host', host_authority=True, persist_campaign=True)
            self.room = reopen()
            host = await self.join('Host', campaign=True)
            guest = await self.join('Guest', campaign=True)
            await self.send(host, 'CFLAG', 'wind-locks', 1)
            for peer in (host, guest):
                self.assertEqual((await self.read(peer, 'CFLAG'))[2:], ['1', '1'])
            # Establish the guest baseline, then activate a second terminal once.
            await self.send(guest, 'CFLAG', 'wind-locks', 1)
            self.assertEqual((await self.read(guest, 'CFLAG'))[2:], ['1', '1'])
            failed = asyncio.Event()
            allow_write = False
            replace = mp_server.os.replace
            def transient_replace(tmp, dst):
                draft = json.loads(Path(tmp).read_text(encoding='utf-8'))
                flags = draft['campaigns_v1']['Story']['host']['wind-locks']
                if not allow_write and flags != [1, 1]:
                    failed.set()
                    raise PermissionError('temporary sharing violation')
                return replace(tmp, dst)
            with patch.object(mp_server.os, 'replace', side_effect=transient_replace):
                await self.send(guest, 'CFLAG', 'wind-locks', 3)
                await asyncio.wait_for(failed.wait(), 2)
                self.assertEqual(self.room.campaign_flags, {'wind-locks': (1, 1)})
                self.assertEqual(self.room.pending_campaign, {'wind-locks': (2, 3)})
                self.room.save()  # an unrelated room write must not leak staged progress
                self.assertEqual(reopen().campaign_flags, {'wind-locks': (1, 1)})
                visitor = await self.join('Visitor', campaign=True)
                self.assertEqual((await self.read(visitor, 'CFLAG'))[2:], ['1', '1'])
                # Even a duplicate from the same sender cannot acknowledge an uncommitted revision.
                await self.send(guest, 'CFLAG', 'wind-locks', 3)
                await self.send(guest, 'PING')
                while True:
                    response = await asyncio.wait_for(guest[0].readline(), 2)
                    self.assertTrue(response)
                    self.assertFalse(response.startswith(b'CFLAG'))
                    if response.startswith(b'PONG'):
                        break
                allow_write = True
                for peer in (host, guest, visitor):
                    self.assertEqual((await self.read(peer, 'CFLAG'))[2:], ['2', '3'])
                self.assertEqual(reopen().campaign_flags, {'wind-locks': (2, 3)})
                self.assertFalse(self.room.pending_campaign)
                await self.room.finish_campaign()
                self.assertFalse(list(path.parent.glob('*.tmp')))

    async def test_campaign_shutdown_commits_pending_terminal_without_another_packet(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'story.json'
            self.room = mp_server.Room('Story', '', path, 'Host', host_authority=True, persist_campaign=True)
            host = await self.join('Host', campaign=True)
            await self.send(host, 'PING')
            await self.read(host, 'PONG')
            with patch.object(self.room, 'save', side_effect=PermissionError('temporary sharing violation')):
                await self.send(host, 'CFLAG', 'fire-locks', 4)
                await self.send(host, 'PING')
                await self.read(host, 'PONG')
                self.assertEqual(self.room.pending_campaign, {'fire-locks': (1, 4)})
            await self.room.finish_campaign()
            reopened = mp_server.Room('Story', '', path, 'Host', host_authority=True, persist_campaign=True)
            self.assertEqual(reopened.campaign_flags, {'fire-locks': (1, 4)})

    async def test_corrupt_campaign_records_do_not_seed_native_terminal_bits(self):
        import json
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            path = Path(directory)/'story.json'
            def load():
                return mp_server.Room('Story','',path,'Host',host_authority=True,persist_campaign=True)
            for text in ('{', 'null', '[]', '{"campaigns_v1": 5}'):
                path.write_text(text)
                self.assertFalse(load().campaign_flags)
            record={'wind-locks':[1,1],'water-locks':[False,1],'fire-locks':[99,31],
                    'lightning-locks':[1,16],'unknown':[2,1]}
            path.write_text(json.dumps({'campaigns_v1':{'Story':{'host':record}}}))
            self.assertEqual(load().campaign_flags,{'wind-locks':(1,1)})

    async def test_each_temple_has_independent_locks_and_mask(self):
        host, guest = await self.join('Host', campaign=True), await self.join('Guest', campaign=True)
        await self.send(guest, 'CFLAG', 'water-locks', 16)
        await self.send(guest, 'CFLAG', 'lightning-locks', 31)
        await self.send(guest, 'PING')
        await self.read(guest, 'PONG')
        self.assertEqual(self.room.campaign_flags, {})
        for client, stage, bits, expected in ((guest, 'fire-locks', 15, 15), (host, 'wind-locks', 3, 3),
                                              (guest, 'lightning-locks', 14, 14), (host, 'fire-locks', 16, 31),
                                              (host, 'water-locks', 13, 13), (host, 'lightning-locks', 1, 15),
                                              (guest, 'water-locks', 2, 15)):
            await self.send(client, 'CFLAG', stage, bits)
            for peer in (host, guest):
                fields = await self.read(peer, 'CFLAG')
                self.assertEqual((fields[1], int(fields[-1])), (stage, expected))
        self.assertEqual(self.room.campaign_flags, {'fire-locks': (2, 31), 'wind-locks': (1, 3),
                                                    'lightning-locks': (2, 15), 'water-locks': (2, 15)})

    async def test_wind_locks_merge_and_a_late_guest_receives_them(self):
        host = await self.join('Host', campaign=True)
        guest = await self.join('Guest', campaign=True)
        legacy = await self.join('Legacy', False)
        for writer, name, value in ((legacy, 'wind-locks', 31), (host, 'unmapped', 31),
                                    (host, 'wind-locks', 32)):
            await self.send(writer, 'CFLAG', name, value)
            await self.send(writer, 'PING')
            await self.read(writer, 'PONG')
        self.assertEqual(self.room.campaign_flags, {})
        await self.send(host, 'CFLAG', 'wind-locks', 15)
        for peer in (host, guest):
            self.assertEqual(await self.read(peer, 'CFLAG'), ['CFLAG', 'wind-locks', '1', '15'])
        await self.send(guest, 'CFLAG', 'wind-locks', 17)
        for peer in (host, guest):
            self.assertEqual(await self.read(peer, 'CFLAG'), ['CFLAG', 'wind-locks', '2', '31'])
        await self.send(host, 'CFLAG', 'wind-locks', 7)
        self.assertEqual(await self.read(host, 'CFLAG'), ['CFLAG', 'wind-locks', '2', '31'])
        await self.close(guest[1])
        while any(player.name == 'Guest' for player in self.room.players):
            await self.read(host, 'ROSTER')
        late = await self.join('Guest', campaign=True)
        self.assertEqual(await self.read(late, 'CFLAG'), ['CFLAG', 'wind-locks', '2', '31'])


if __name__ == '__main__':
    unittest.main()
