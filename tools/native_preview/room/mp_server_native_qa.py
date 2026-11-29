"""The multiplayer server: a room where friends' games meet. Run by one of the players (the setup makes a shortcut,
*Servidor Multijogador*) or on any machine with Python 3.10 or later:

    python mp_server.py [--port 5577] [--password SECRET] [--name "Sala do Arnaldo"]

What it does (runtime/net_mp.c is the game's side; docs/multiplayer.md the protocol):
- keeps the list of players in the room with the progress each game reports after its saves (shrines, lightroots,
  towers, Korok seeds, hearts, achievements);
- relays chat messages and achievement unlocks to everyone;
- keeps a scoreboard and the room's group challenges: six tracks of four tiers the players reach together (shrines
  done by the whole room, say), each tier announced to everyone when it is reached;
- relays voice frames to everyone but their sender;
- relays positions, markers and what each player wears (LOOK), and hands a newcomer the last of each;
- holds four players at most, as in Four Swords: each gets one of four slots (SLOTS), which picks their colour in the
  games (green, red, blue, purple), and keeps it while the slot is free when they come back.

The protocol is UTF-8 text over TCP, one message per line, fields separated by tabs (a tab or a line break inside a
field is sent as a space). Nothing is encrypted: it is for friends, not for strangers on the internet.

Standard library only.
"""
import argparse
import asyncio
import collections
import json
import math
import os
import re
import socket
import tempfile
import time
from pathlib import Path
from personal_camp_loot import CAMP, PersonalCamp
from native_camp_state import PersonalCampState

PROTOCOL = 1
STATS = ('shrines', 'lightroots', 'towers', 'koroks', 'hearts', 'achievements')
MAX_LINE = 4096
MAX_PLAYERS = 4      # named players: the four slots
MAX_CONNECTIONS = 8  # connections, those still saying HELLO included
# Bits in the achievement1 wire format. Keep this order in sync with runtime/net_mp.c.
ROOM_ACHIEVEMENTS = ('mp_primeiro_contato', 'mp_trio', 'mp_tagarela', 'mp_voz',
                     'mp_companhia', 'mp_encontro', 'mp_guia')
CHALLENGE_TARGETS = (1, 3, 6, 10)
TIERS = ('Bronze', 'Prata', 'Ouro', 'LendÃ¡rio')
# The room's log (EVENT lines): what a player's figures say they did, in Portuguese for games that name only the text;
# a newer game words each kind it knows in its own language from the player, the step and the total.
PROGRESS = {
    'shrines': ('{p} completou um santuÃ¡rio ({t}).', '{p} completou {n} santuÃ¡rios ({t}).'),
    'lightroots': ('{p} ativou uma raiz de luz ({t}).', '{p} ativou {n} raÃ­zes de luz ({t}).'),
    'towers': ('{p} ativou uma torre ({t}).', '{p} ativou {n} torres ({t}).'),
    'koroks': ('{p} achou uma semente de Korok ({t}).', '{p} achou {n} sementes de Korok ({t}).'),
    'hearts': ('{p} ganhou um recipiente de coraÃ§Ã£o ({t}).', '{p} ganhou {n} recipientes de coraÃ§Ã£o ({t}).'),
}
# what a player's Link does that their POS lines' animation shows: (prefixes, kind, text, seconds before it counts again)
ANIM_EVENTS = [
    (('Nml_Die', 'Swim_Die'), 'death', '{p} morreu.', 10),
    (('WarpHeightIn',), 'warp', '{p} viajou para outro lugar.', 10),
    (('Nml_Get',), 'chest', '{p} abriu um baÃº.', 3),   # Nml_Get and Nml_Get_Air: Link holds up what a chest gave
]
# the powers, by the actor whose "IsGet.<actor>" flag the game sets when Link gets one (ACT item lines)
POWERS = {'Obj_UltraHand': 'UltramÃ£o', 'Obj_ReverseRecorder': 'Retrocesso', 'Obj_AutoBuilder': 'AutoconstruÃ§Ã£o',
          'Obj_Camera': 'CÃ¢mera'}
LOG_KEEP = 60   # events a newcomer gets


def clean(s, limit=500):
    return str(s).replace('\t', ' ').replace('\r', ' ').replace('\n', ' ')[:limit]


GEAR_FIELD = re.compile(r'[A-Za-z0-9_:;,.|@-]*')   # a POS line's gear field (runtime/net_mp.c gear_text)
LIFE_KEY = re.compile(r'[0-9a-f]{16}(?:-[12][1-9])?')
LIFE_CLASS = re.compile(r'[0-9a-f]{8}')
LIFE_CAPABILITY = 'life1'
LIFE_TARGETS = 8192
WORLD_REJOIN_GRACE = 120
FIELD_CAPABILITY = 'field1'
FIELD_TARGETS = 32
FIELD_LEASE = 1.5
FIELD_VALUE = re.compile(r'-?[0-9]{1,5}\.[0-9]{1,4}')
FIELD_ANIMATION = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,62}')
QUEEN_GIBDO_CLASS = '8164cce8'  # FNV-1a of Enemy_DungeonBoss_Gerudo
REVIVE_CAPABILITY = 'revive1'
REVIVE_WINDOW = 20
REVIVE_FRESH = 1.5
REVIVE_REACH = 3.25
CAMPAIGN_CAPABILITY = 'campaign1'
CAMPAIGN_MASKS = {'wind-locks': 31, 'fire-locks': 31, 'water-locks': 15, 'lightning-locks': 15}


def line(*fields, limit=500):
    """A protocol line; each field at most limit characters (a POS line's body pose is longer than chat may be)."""
    return ('\t'.join(clean(f, limit) for f in fields) + '\n').encode('utf-8')


class Player:
    def __init__(self, writer):
        self.writer = writer
        self.name = ''
        self.stats = {k: 0 for k in STATS}
        self.place = ''
        self.joined = time.time()
        self.last = time.time()
        self.pos = None   # the last POS line's fields (x, y, z)
        self.look = None  # the last LOOK line's fields (head, upper, lower armor names)
        self.slot = -1    # 0..3 once named (Room.free_slot)
        self.stats_known = False   # a STATUS came: later ones that raise a figure are events
        self.anim = ''             # the animation of the last POS line, without its frame
        self.anim_at = {}          # event kind: when its animation last counted
        self.acts = []             # when the last ACT lines came (a few a second at most)
        self.quests = ''           # the last QUESTS line's list: quest:step numbers of the quests under way or done
        self.duel = False          # the duel is on in their game (DUEL lines)
        self.life_enabled = False
        self.life_targets = set()
        self.life_waiting = {}
        self.life_sequence = 0
        self.field_enabled = False
        self.focus_enabled = False
        self.pos_at = 0.
        self.native_inputs = False
        self.native_sequence = 0
        self.native_input_at = 0.0
        self.field_targets = set()
        self.field_waiting = {}
        self.environment_at = 0.
        self.scoped_weather = False
        self.revive_enabled = False
        self.revive_state = 'off'
        self.revive_position = (0., 0., 0.)
        self.revive_at = 0.
        self.revive_start = 0.
        self.revive_nonce = 0
        self.revive_token = 0
        self.revive_granted = False
        self.campaign_enabled = False
        self.campaign_observed = {}  # local lock bits observed since this connection joined, per temple
        self.cart_enabled = False
        self.timed_field = False
        self.prop_enabled = False
        self.bonds_enabled = False
        self.cart_identity = object()  # connection identity without retaining its socket after departure
        self.cart_bindings = {}  # placement hash -> (local load number, last acknowledged revision)


class EnemyLife:
    def __init__(self, kind, life, maximum):
        self.kind, self.life, self.maximum = kind, life, maximum
        self.revision = 1

    def packet(self, key):
        return line('WLIFE', key, self.kind, self.revision, self.life, self.maximum)


class FieldActor:
    def __init__(self, boss):
        self.boss = boss
        self.field_owner = None
        self.host_arrival = None
        self.field_epoch = 0
        self.owner_since = 0.
        self.field_revision = 0
        self.field_at = 0
        self.stamp = 0
        self.burst_credit = 4.
        self.field_transform = ''
        self.field_animation = ()
        self.focus = None
        self.phase = 0
        self.action = 0

    def change_owner(self, player, now):
        self.field_owner = player
        if self.host_arrival is player:
            self.host_arrival = None
        self.owner_since = now
        self.field_epoch += 1
        self.field_at = self.field_revision = 0
        self.stamp = 0
        self.burst_credit = 4.
        self.field_transform = ''
        self.field_animation = ()
        self.focus = None
        self.action = 0

    def field_role(self, key, player):
        return line('WROLE', key, self.field_epoch, int(self.field_owner is player))

    def field_packet(self, key, peer, players):
        stamp = (self.stamp,) if peer.timed_field and self.stamp else ()
        if self.boss:
            return line('WBOSS', key, self.field_epoch, self.field_revision, self.phase, self.action,
                        self.field_transform, *stamp, limit=1800)
        if self.focus is not None and peer.focus_enabled:
            victim, point = self.focus
            if victim is None:
                who = 'point' if point != '-' else 'none'
            elif victim not in players:
                who, point = 'none', '-'
            else:
                who = 'self' if victim is peer else 'peer' if sum(bool(p.name) for p in players) == 2 else 'point'
            animation = self.field_animation or ('-', '0')
            return line('WFOCUS', key, self.field_epoch, self.field_revision, self.field_transform, *animation, who, point, *stamp)
        return line('WPOSE', key, self.field_epoch, self.field_revision, self.field_transform, *self.field_animation)

    def accept_tick(self, player, now, text):
        if text is None:
            if now - self.field_at < .04:
                return False
            self.stamp = 0
            return True
        if not player.timed_field or not re.fullmatch('[1-9][0-9]{0,14}', text):
            return False
        stamp = int(text)
        credit = min(5., self.burst_credit + (now - self.field_at)*25.)
        if (self.stamp and stamp - self.stamp < 40) or credit < 1:
            return False
        self.stamp, self.burst_credit = stamp, credit - 1
        return True


def valid_field_pose(transform):
    fields = transform.split(',')
    if len(fields) != 12 or not all(FIELD_VALUE.fullmatch(value) for value in fields):
        return False
    values = tuple(map(float, fields))
    if any(abs(v) > 10000 for v in values[:3]) or any(abs(v) > 1.02 for v in values[3:]):
        return False
    if any(not .94 <= math.hypot(*values[i:i + 3]) <= 1.06 for i in (3, 6, 9)):
        return False
    if any(abs(sum(values[a + i] * values[b + i] for i in range(3))) > .07
           for a, b in ((3, 6), (3, 9), (6, 9))):
        return False
    a, b, c, d, e, f, g, h, i = values[3:]
    return a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g) >= .85


class PlacedCart:
    MAX_ROOM_CARTS = 8192
    MAX_ROOM_BONDS = 4096
    MAX_BOND_NEIGHBORS = 64

    def __init__(self, pose, kind='SpObj_Cart_A_01'):
        self.pose = pose
        self.kind = kind
        self.stamp = 0
        self.velocity = '0,0,0,0,0,0'
        self.changed = False
        self.preview_at = 0.
        self.bond_neighbors = set()
        self.released_by = None
        self.released_at = 0.
        self.held = False
        self.owner = None
        self.epoch = self.revision = 1
        self.epoch_first_revision = self.revision
        self.deadline = 0.

    @staticmethod
    def valid_bond(action, frame_a, frame_b):
        return (action == 'clear' and frame_a == frame_b == '-') or (
            action == 'set' and all(valid_field_pose(frame) and
                all(abs(float(v)) <= 64 for v in frame.split(',', 3)[:3]) for frame in (frame_a, frame_b)))

    def handoff(self, owner, now):
        self.released_by = self.owner.cart_identity if self.owner and owner is None else None
        self.released_at = now
        self.owner = owner
        self.held = False
        self.epoch += 1
        self.revision += 1
        self.epoch_first_revision = self.revision
        self.deadline = now + 1.5
        self.stamp = 0

    def closest_to(self, player, peers):
        if not player.pos or time.monotonic()-player.pos_at > 1.8:
            return True
        center = tuple(map(float, self.pose.split(',', 3)[:3]))
        dist = math.dist(center, tuple(map(float, player.pos)))
        for peer in peers:
            if peer is player or not peer.pos or time.monotonic()-peer.pos_at > 1.8:
                continue
            other = math.dist(center, tuple(map(float, peer.pos)))
            if other < 4.5 and other+.25 < dist:
                return False
        return True

    def agrees(self, pose):
        a, b = tuple(map(float, self.pose.split(','))), tuple(map(float, pose.split(',')))
        # trace(A^T B) = 1 + 2 cos(angle) for rotations.
        return (math.dist(a[:3], b[:3]) <= .10 and
                sum(x*y for x, y in zip(a[3:], b[3:])) >= 1 + 2*math.cos(math.radians(5)))


class Room(PersonalCampState):
    def __init__(self, name, password, state_path, world_host='', *, host_authority=False, persist_campaign=False, challenges=False):
        self.name, self.password = name, password
        self.challenge_mode = challenges
        self.players = []
        self.marks = {}   # player name: ((x, y, z), time), the newest marker of each
        self.log = collections.deque(maxlen=LOG_KEEP)   # the last events, for a newcomer
        self.state_path = state_path
        self.state = {'tiers': {}, 'best': {}, 'slots': {}}
        self.enemy_life = {}
        self.field_actors = {}
        self.placed_carts = {}
        self.cart_bonds = {}  # ordered pair -> revision, action, local frames, optional non-main body selectors
        self.cart_settled = {}
        self.cart_saved_serial = self.cart_change_serial = self.file_serial = 0
        self.cart_writer = None
        self.cart_wake = asyncio.Event()
        self.cart_finishing = False
        self.revive_serial = 0
        self.campaign_flags = {}
        self.world_empty_at = None
        self.configured_world_host = clean(world_host, 24).strip()
        if host_authority and not self.configured_world_host:
            raise ValueError('Host authority requires an explicit world host.')
        self.host_authority = host_authority
        self.world_host = self.configured_world_host
        self.personal = PersonalCamp(self.configured_world_host)
        self.personal_slots = {}
        self.native_personal_rows = ()
        self.local_world_host = False
        self.local_ips = {'127.0.0.1', *local_addresses()}
        self.persist_campaign = bool(persist_campaign and state_path and host_authority and self.configured_world_host)
        self.pending_campaign = {}
        self.campaign_retry = None
        if state_path and state_path.is_file():
            try:
                saved = json.loads(state_path.read_text(encoding='utf-8'))
                if isinstance(saved, dict):
                    self.state.update(saved)
                else:
                    self.challenge_mode = False
            except ValueError:
                self.challenge_mode = False

        rooms = self.state.get('room_achievements_v1', {})
        accounts = rooms.get(self.name, {}) if isinstance(rooms, dict) else None
        if not isinstance(accounts, dict) or any(type(v) is not int or not 0 <= v < 1 << len(ROOM_ACHIEVEMENTS)
                                                  for v in accounts.values()):
            self.challenge_mode = False  # unknown receipts cannot safely be awarded a second time

        if self.persist_campaign:
            record = self.campaign_record()
            self.restore_cart_record(record.get('placed_props_v1'))
            for key, mask in CAMPAIGN_MASKS.items():
                value = record.get(key)
                if (isinstance(value, list) and len(value) == 2 and all(type(i) is int for i in value)
                        and 0 < value[0] <= mask.bit_count()+1 and 0 <= value[1] <= mask
                        and value[0] <= value[1].bit_count()+1):
                    self.campaign_flags[key] = tuple(value)

        self.restore_personal()

    def campaign_record(self, create=False, *, state=None):
        node = self.state if state is None else state
        for key in ('campaigns_v1', self.name, self.configured_world_host.casefold()):
            if not isinstance(node.get(key), dict):
                if not create:
                    return {}
                node[key] = {}
            node = node[key]
        return node

    def prepare_save(self, state, durable):
        tmp = None
        try:
            with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=self.state_path.parent,
                                             prefix='.' + self.state_path.name + '.', suffix='.tmp', delete=False) as f:
                tmp = Path(f.name)
                json.dump(state, f, ensure_ascii=False, indent=1)
                if durable:
                    f.flush()
                    os.fsync(f.fileno())
            return tmp
        except BaseException:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
            raise

    def save(self, *, durable=False, state=None):
        if self.state_path:
            tmp = self.prepare_save(self.state if state is None else state, durable)
            try:
                os.replace(tmp, self.state_path)
                self.file_serial += 1
            finally:
                tmp.unlink(missing_ok=True)

    def resume_world(self, player, address):
        empty_at, self.world_empty_at = self.world_empty_at, None
        if empty_at is not None and time.monotonic() - empty_at >= WORLD_REJOIN_GRACE:
            self.enemy_life.clear()
            self.field_actors.clear()
            self.reset_cart_world()
            if not self.persist_campaign:
                self.campaign_flags.clear()
            self.world_host = self.configured_world_host
            self.local_world_host = False
        local = address in self.local_ips
        if (player.field_enabled and not self.configured_world_host and
                (not self.world_host or (local and not self.local_world_host))):
            self.world_host = player.name
            self.local_world_host = local
            print(f'World host: {self.world_host}', flush=True)

    def is_world_host(self, player):
        return bool(self.world_host) and player.name.casefold() == self.world_host.casefold()

    def accepts_world_change(self, player):
        return not self.host_authority or self.is_world_host(player)

    def restore_cart_record(self, saved):
        if not isinstance(saved, dict):
            return
        placements, bonds = saved.get('placements'), saved.get('joints')
        if (not isinstance(placements, dict) or len(placements) > PlacedCart.MAX_ROOM_CARTS or
                not isinstance(bonds, dict) or len(bonds) > PlacedCart.MAX_ROOM_BONDS):
            return
        for key, value in placements.items():
            if (re.fullmatch('[0-9a-f]{16}', key) and key not in ('0'*16, 'f'*16)
                    and isinstance(value, list) and len(value) == 2 and all(isinstance(s, str) for s in value)
                    and re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,62}', value[0]) and valid_field_pose(value[1])):
                self.cart_settled[key] = tuple(value)
        neighbors = collections.Counter()
        for pair, value in bonds.items():
            keys = pair.split(':')
            if (len(keys) != 2 or keys[0] >= keys[1]
                    or not all(k in self.cart_settled and neighbors[k] < PlacedCart.MAX_BOND_NEIGHBORS for k in keys)
                    or not isinstance(value, list) or len(value) not in (4,6) or type(value[0]) is not int
                    or not 0 < value[0] <= 0xffffffff or not all(isinstance(s, str) for s in value[1:4])
                    or not all(type(v) is int and 0 <= v <= 6 for v in value[4:])
                    or not PlacedCart.valid_bond(*value[1:4])):
                continue
            self.cart_bonds[tuple(keys)] = tuple(value[:4] if not any(value[4:]) else value)
            neighbors.update(keys)
        self.reset_cart_world()

    def reset_cart_world(self):
        self.placed_carts.clear()
        if not self.persist_campaign:
            self.cart_bonds.clear()
            return
        for key, (kind, pose) in self.cart_settled.items():
            cart = self.placed_carts[key] = PlacedCart(pose, kind)
            cart.changed = True
        for a,b in self.cart_bonds:
            self.placed_carts[a].bond_neighbors.add(b)
            self.placed_carts[b].bond_neighbors.add(a)

    def checkpoint_carts(self, *keys, topology=False):
        if not self.persist_campaign:
            return
        changed = topology
        for key in keys:
            cart = self.placed_carts[key]
            if cart.changed and self.cart_settled.get(key) != (cart.kind, cart.pose):
                self.cart_settled[key] = (cart.kind, cart.pose)
                changed = True
        if changed:
            self.cart_change_serial += 1
            if self.cart_writer is None:
                self.cart_writer = asyncio.create_task(self.write_cart_checkpoints())

    async def write_cart_checkpoints(self):
        from copy import deepcopy
        delay = 1.
        failures = 0
        try:
            while self.cart_saved_serial != self.cart_change_serial:
                try:
                    await asyncio.wait_for(self.cart_wake.wait(), delay)
                except asyncio.TimeoutError:
                    pass
                self.cart_wake.clear()
                # Serialize a frozen version. A temple, loot or other room save may
                # replace the same file while the checkpoint writes its temporary file.
                serial, file_serial = self.cart_change_serial, self.file_serial
                data = {'placements': dict(self.cart_settled),
                        'joints': {':'.join(keys): value for keys, value in self.cart_bonds.items()}}
                draft = deepcopy(self.state)
                self.campaign_record(create=True, state=draft)['placed_props_v1'] = data
                try:
                    tmp = await asyncio.to_thread(self.prepare_save, draft, True)
                    try:
                        if self.file_serial != file_serial:
                            delay = .1
                            continue
                        os.replace(tmp, self.state_path)
                        self.file_serial += 1
                        self.campaign_record(create=True)['placed_props_v1'] = data
                        self.cart_saved_serial = serial
                    finally:
                        tmp.unlink(missing_ok=True)
                    failures = 0
                    delay = 1.
                except OSError:
                    failures += 1
                    if self.cart_finishing and failures >= 3:
                        raise
                    delay = min(5., max(.25, 2. * delay)) if not self.cart_finishing else .25
        finally:
            self.cart_writer = None

    async def finish_cart_checkpoints(self):
        if not self.persist_campaign:
            return
        # A server shutdown can precede sticky leases' ordinary disconnect callbacks.
        self.checkpoint_carts(*(key for key, cart in self.placed_carts.items() if cart.owner))
        if self.cart_writer is not None:
            self.cart_finishing = True
            self.cart_wake.set()
            try:
                await self.cart_writer
            finally:
                self.cart_finishing = False

    async def cart_snapshot(self, key, peers):
        cart = self.placed_carts[key]
        messages = []
        now = time.monotonic()
        preview = cart.changed and (cart.owner is None or now - cart.preview_at >= .25)
        for peer in list(peers):
            binding = peer.cart_bindings.get(key)
            if binding:
                role = 'self' if cart.owner is peer else 'peer' if cart.owner else 'free'
                if peer.prop_enabled:
                    msg = line('CART_FRAME', key, binding[0], cart.epoch, cart.revision, role, cart.pose,
                               cart.stamp, cart.velocity)
                else:
                    msg = line('CART_STATE', key, binding[0], cart.epoch, cart.revision, role, cart.pose)
                messages.append((peer, msg))
            elif preview and peer.prop_enabled:
                messages.append((peer, line('CART_STORED', key, cart.kind, cart.revision, cart.pose)))
        if preview:
            cart.preview_at = now
        for peer, message in messages:
            await self.send(peer, message)

    def cart_bond_packet(self, player, a, b):
        if not player.bonds_enabled or a not in player.cart_bindings or b not in player.cart_bindings:
            return None
        state = self.cart_bonds.get((a,b), (0, 'clear', '-', '-'))
        endpoints = (a, player.cart_bindings[a][0], b, player.cart_bindings[b][0])
        bodies = state[4:] or (0, 0)
        if player.bonds_enabled == 2:
            return line('CART_BOND2_STATE', *endpoints, *state[:4], *bodies)
        # A legacy peer can remove its old main-to-main edge, without seeing a secondary one.
        projection = (state[0], 'clear', '-', '-') if any(bodies) else state[:4]
        return line('CART_BOND_STATE', *endpoints, *projection)

    async def replay_cart_bonds(self, player, keys):
        if not player.bonds_enabled:
            return
        pairs = set()
        for key in keys:
            cart = self.placed_carts.get(key)
            if cart:
                pairs.update(tuple(sorted((key, other))) for other in cart.bond_neighbors
                             if other in player.cart_bindings)
        for a, b in sorted(pairs):
            packet = self.cart_bond_packet(player, a, b)
            if packet:
                await self.send(player, packet)

    def owns_connected_cart(self, player, ends, now):
        # Ultrahand can hold A while the touching rigid bodies on the build are B and C.
        # Traverse only this connection's bound, acknowledged members and confirmed live edges.
        pending = list(ends)
        visited = set()
        while pending:
            key = pending.pop()
            binding = player.cart_bindings.get(key)
            if key in visited or not binding:
                continue
            visited.add(key)
            cart = self.placed_carts.get(key)
            if not cart:
                continue
            if cart.owner is player and now < cart.deadline:
                return True
            if cart.owner is not None or binding[1] != cart.revision:
                continue
            if cart.released_by is player.cart_identity and now - cart.released_at <= 1.5:
                return True
            for other in cart.bond_neighbors:
                pair = tuple(sorted((key, other)))
                if other in player.cart_bindings and other not in visited and self.cart_bonds[pair][1] == 'set':
                    pending.append(other)
        return False

    async def set_cart_bond(self, player, fields):
        typed = fields[0] == 'CART_BOND2'
        if not player.bonds_enabled or typed != (player.bonds_enabled == 2) or len(fields) != (15 if typed else 13):
            return
        _, a, token_a, epoch_a, rev_a, b, token_b, epoch_b, rev_b, expected, action, frame_a, frame_b = fields[:13]
        if typed and not all(len(v) == 1 and v in '0123456' for v in fields[13:]):
            return
        body_a, body_b = map(int, fields[13:]) if typed else (0, 0)
        if a == b or a not in player.cart_bindings or b not in player.cart_bindings:
            return
        if a > b:
            a, b = b, a
            token_a, token_b = token_b, token_a
            epoch_a, epoch_b = epoch_b, epoch_a
            rev_a, rev_b = rev_b, rev_a
            frame_a, frame_b = frame_b, frame_a
            body_a, body_b = body_b, body_a
        pair = a, b
        current = self.cart_bonds.get(pair, (0, 'clear', '-', '-'))
        now = time.monotonic()
        authorized = False
        for key, token, epoch, revision in ((a,token_a,epoch_a,rev_a), (b,token_b,epoch_b,rev_b)):
            cart = self.placed_carts.get(key)
            load, acknowledged = player.cart_bindings[key]
            if (not cart or token != load or epoch != str(cart.epoch) or
                    not re.fullmatch('[1-9][0-9]{0,9}', revision) or
                    not cart.epoch_first_revision <= int(revision) <= cart.revision):
                break
            if cart.owner is player and now < cart.deadline:
                authorized = True
            elif cart.owner is None and acknowledged == cart.revision:
                if cart.released_by is player.cart_identity and now - cart.released_at <= 1.5:
                    authorized = True
            else:
                break
        else:
            frames_valid = PlacedCart.valid_bond(action, frame_a, frame_b)
            has_space = pair in self.cart_bonds or (
                len(self.cart_bonds) < PlacedCart.MAX_ROOM_BONDS and
                all(len(self.placed_carts[key].bond_neighbors) < PlacedCart.MAX_BOND_NEIGHBORS for key in pair))
            bodies = body_a, body_b
            current_bodies = current[4:] or (0, 0)
            exact_clear = action != 'clear' or (current[1] == 'set' and bodies == current_bodies)
            compatible = typed or current[1] != 'set' or not any(current_bodies)
            target = (action, frame_a, frame_b) + (bodies if any(bodies) else ())
            if not authorized and typed and expected == str(current[0]) and frames_valid:
                authorized = self.owns_connected_cart(player, pair, now)
            if (authorized and expected == str(current[0]) and frames_valid and has_space and exact_clear
                    and compatible and current[0] < 0xffffffff and current[1:] != target):
                # Commit before yielding. Preserve exact body identity on a clear and its subsequent replay.
                self.cart_bonds[pair] = (current[0] + 1, *target)
                for key, other in ((a,b), (b,a)):
                    self.placed_carts[key].bond_neighbors.add(other)
                    self.placed_carts[key].changed = True
                self.checkpoint_carts(a, b, topology=True)
                for peer in self.players[:]:
                    packet = self.cart_bond_packet(peer, a, b)
                    if packet:
                        await self.send(peer, packet)
                return
        packet = self.cart_bond_packet(player, a, b)
        if packet:
            await self.send(player, packet)

    async def cart_leave(self, player, key):
        player.cart_bindings.pop(key, None)
        cart = self.placed_carts.get(key)
        if cart and cart.owner is player:
            moving = any(abs(float(v)) > .08 for v in cart.velocity.split(','))
            successor = next((peer for peer in self.players if peer is not player and peer.prop_enabled
                              and key in peer.cart_bindings), None) if moving else None
            cart.handoff(successor, time.monotonic())
            self.checkpoint_carts(key)
            await self.cart_snapshot(key, self.players)
        if cart and not cart.changed and not any(key in peer.cart_bindings for peer in self.players):
            self.placed_carts.pop(key, None)

    async def cart_message(self, player, fields):
        if not self.host_authority or not player.field_enabled:
            return
        if player.prop_enabled and fields in (['CART_BONDS', 'bond1'], ['CART_BONDS', 'bond2']):
            player.bonds_enabled = 2 if fields[1] == 'bond2' else 1
            await self.send(player, line('CART_BONDS_READY', fields[1]))
            await self.replay_cart_bonds(player, player.cart_bindings)
            return
        if fields[0] in ('CART_BOND', 'CART_BOND2'):
            await self.set_cart_bond(player, fields)
            return
        if fields == ['CART_ENABLE', 'cart1']:
            player.cart_enabled = True
            await self.send(player, line('CART_READY', 'cart1'))
            return
        if fields == ['CART_ENABLE', 'prop2']:
            player.cart_enabled = player.prop_enabled = True
            await self.send(player, line('CART_READY', 'prop2'))
            changed = sorted(((k,c) for k,c in self.placed_carts.items() if c.changed),
                             key=lambda row: row[1].preview_at, reverse=True)
            for key, cart in changed[:64]:
                await self.send(player, line('CART_STORED', key, cart.kind, cart.revision, cart.pose))
            await self.send(player, line('CART_FEATURE', 'recall1'))
            await self.send(player, line('CART_FEATURE', 'bond2'))
            return
        if not player.cart_enabled or len(fields) < 3:
            return
        op, key, token, *args = fields
        if (not re.fullmatch('[0-9a-f]{16}', key) or key in ('0'*16, 'f'*16) or
                not re.fullmatch('[1-9][0-9]{0,9}', token) or int(token) > 0xffffffff):
            return
        cart = self.placed_carts.get(key)
        now = time.monotonic()
        if cart and cart.owner and now >= cart.deadline:
            cart.handoff(None, now)
            self.checkpoint_carts(key)
            await self.cart_snapshot(key, self.players)
        binding = player.cart_bindings.get(key)
        if op == 'CART_BIND' and len(args) in (1, 2) and valid_field_pose(args[0]):
            kind = args[1] if len(args) == 2 else 'SpObj_Cart_A_01'
            if (len(args) == 2 and (not player.prop_enabled or not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,62}', kind))
                    or cart and cart.kind != kind):
                return
            if not binding and len(player.cart_bindings) >= (64 if player.prop_enabled else 16):
                return
            if binding and binding[0] != token:
                await self.cart_leave(player, key)
                cart = self.placed_carts.get(key)
            if not binding or binding[0] != token:
                player.cart_bindings[key] = (token, 0)
            if cart is None:
                if (not player.prop_enabled and not self.is_world_host(player)) or len(self.placed_carts) >= PlacedCart.MAX_ROOM_CARTS:
                    return
                self.placed_carts[key] = PlacedCart(args[0], kind)
                await self.cart_snapshot(key, self.players)
            else:
                await self.cart_snapshot(key, [player])
            if not binding or binding[0] != token:
                await self.replay_cart_bonds(player, (key,))
            return
        if not binding or binding[0] != token:
            return
        if op == 'CART_LEAVE' and not args:
            await self.cart_leave(player, key)
            return
        if not cart or len(args) < 2:
            return
        if op in ('CART_STEP', 'CART_SLEEP') and player.prop_enabled:
            if (len(args) not in (4,5) or (len(args)==5 and args[4] not in ('0','1')) or cart.owner is not player or args[0] != str(cart.epoch)
                    or not re.fullmatch('[1-9][0-9]{0,14}', args[1]) or int(args[1]) <= cart.stamp
                    or (cart.stamp and int(args[1]) - cart.stamp < 35)
                    or not valid_field_pose(args[2])):
                return
            speeds = args[3].split(',')
            if len(speeds) != 6 or any(not FIELD_VALUE.fullmatch(v) or abs(float(v)) > 512 for v in speeds):
                return
            cart.pose, cart.velocity, cart.stamp = args[2], args[3], int(args[1])
            cart.held = len(args)==5 and args[4]=='1'
            cart.changed = True
            if op == 'CART_SLEEP':
                cart.velocity = '0,0,0,0,0,0'
                cart.handoff(None, now)
                self.checkpoint_carts(key)
            else:
                cart.deadline = now + 1.5
                cart.revision += 1
            await self.cart_snapshot(key, self.players)
            return
        if op == 'CART_RECALL' and player.prop_enabled and len(args) == 2:
            # A moving owner's next frame may already be in flight when the other player selects Recall.
            revision = int(args[1]) if re.fullmatch('[1-9][0-9]{0,9}', args[1]) else 0
            if (args[0] != str(cart.epoch) or not cart.epoch_first_revision <= revision <= cart.revision
                    or cart.held or cart.owner is player or not player.pos or now - player.pos_at > 1.8
                    or (cart.owner is None and binding[1] != cart.revision)):
                await self.cart_snapshot(key, [player])
                return
            cart.handoff(player, now)
            cart.changed = cart.held = True
            cart.velocity = '0,0,0,0,0,0'
            await self.cart_snapshot(key, self.players)
            return
        if op == 'CART_GRAB' and player.prop_enabled and cart.owner is not None and cart.owner is not player:
            revision = int(args[1]) if len(args) == 2 and re.fullmatch('[1-9][0-9]{0,9}', args[1]) else 0
            if (args[0] == str(cart.epoch) and cart.epoch_first_revision <= revision <= cart.revision and
                    not cart.held and player.pos and now - player.pos_at < 1.8 and
                    math.dist(tuple(map(float, player.pos)), tuple(map(float, cart.pose.split(',',3)[:3]))) < 14):
                cart.handoff(player, now)
                cart.held = True
            await self.cart_snapshot(key, self.players)
            return
        if args[:2] != [str(cart.epoch), str(cart.revision)]:
            await self.cart_snapshot(key, [player])
            return
        if op == 'CART_ACK' and len(args) == 3 and valid_field_pose(args[2]) and cart.agrees(args[2]):
            player.cart_bindings[key] = (token, cart.revision)
            return
        if op == 'CART_TAKE' and len(args) == 2 and cart.owner is None and binding[1] == cart.revision:
            if player.prop_enabled and not cart.closest_to(player, (p for p in self.players if key in p.cart_bindings)):
                await self.cart_snapshot(key,[player])
                return
            cart.changed = True
            cart.handoff(player, now)
        elif op in ('CART_MOVE', 'CART_REST') and len(args) == 3 and cart.owner is player and valid_field_pose(args[2]):
            cart.pose = args[2]
            cart.changed = True
            cart.velocity = '0,0,0,0,0,0'
            if op == 'CART_REST':
                cart.handoff(None, now)
                self.checkpoint_carts(key)
            else:
                cart.deadline = now + 1.5
                cart.revision += 1
        else:
            await self.cart_snapshot(key, [player])
            return
        await self.cart_snapshot(key, self.players)


    async def send(self, p, data):
        try:
            p.writer.write(data)
            await asyncio.wait_for(p.writer.drain(), 5)
        except (OSError, asyncio.TimeoutError):
            pass

    async def broadcast(self, data, skip=None):
        for p in list(self.players):
            if p is not skip and p.name:
                await self.send(p, data)

    async def publish_environment(self, player, fields):
        if (not self.host_authority or not player.field_enabled or not self.is_world_host(player) or
                any(not part.isascii() or not part.isdecimal() or len(part) > 8 for part in fields[:5])):
            return
        day, centiseconds, previous, current, blend = map(int, fields[:5])
        if day > 1000000 or centiseconds >= 8640000 or previous > 11 or current > 11 or blend > 1000:
            return
        if 11 in (previous, current) and (previous != current or blend != 0):
            return
        scoped = None
        if len(fields) == 7:
            zone, origin = fields[5:]
            if not player.scoped_weather or not zone.isascii() or not zone.isdecimal() or len(zone) > 6 or int(zone) > 196607:
                return
            try:
                xyz = [float(v) for v in origin.split(',')]
            except ValueError:
                return
            if len(xyz) != 3 or not all(abs(v) <= 100000 for v in xyz):
                return
            scoped = line('ENVIRONMENT', day, centiseconds, previous, current, blend, zone,
                          ','.join(f'{v:.1f}' for v in xyz))
        now = time.monotonic()
        if now - player.environment_at < .035:
            return
        player.environment_at = now
        clock = line('ENVIRONMENT', day, centiseconds, 11, 11, 0)
        for peer in self.players[:]:
            if peer is not player and peer.field_enabled:
                await self.send(peer, scoped if scoped and peer.scoped_weather else clock)

    async def relay_native_input(self, player, parts):
        if not player.native_inputs or self.is_world_host(player) or len(parts) not in (4, 5):
            return
        contact = parts[4:]
        parts = parts[:4]
        if contact and (not self.host_authority or not re.fullmatch(r'[0-9a-f]{16}', contact[0]) or
                        contact[0] in ('0000000000000000', 'ffffffffffffffff')):
            return
        if any(not token.isascii() or len(token) > 10 or not token.lstrip('-').isdigit() for token in parts):
            return
        try:
            sequence, x, z, buttons = map(int, parts)
        except ValueError:
            return
        if not (player.native_sequence < sequence <= 2147483647 and
                -1024 <= x <= 1024 and -1024 <= z <= 1024 and 0 <= buttons <= 0xffffff):
            return
        now = time.monotonic()
        if now - player.native_input_at < .018:
            return
        host = next((p for p in self.players if p.native_inputs and self.is_world_host(p)), None)
        if host is None:
            return
        if (x or z) and not getattr(player, 'logged_native_input', False):
            player.logged_native_input = True
            print(f'Native guest input from {player.name} to {host.name}', flush=True)
        player.native_input_at, player.native_sequence = now, sequence
        await self.send(host, line('GUEST_INPUT', player.name, sequence, x, z, buttons, *contact))

    async def relay_personal_host_item(self, player, parts):
        # Private material-set trial: only our opted-in local host can author a canonical manifest.
        if not self.host_authority or not player.native_inputs or not self.is_world_host(player) or len(parts)!=6:
            return
        index,total,kind,*pos=parts
        if any(not s.isascii() or not s.isdecimal() or len(s)>2 for s in (index,total,kind)):
            return
        index,total,kind=map(int,(index,total,kind))
        if not (0 <= index < total <= 12 and 0 <= kind < 3) or not all(FIELD_VALUE.fullmatch(p) for p in pos):
            return
        life=self.enemy_life.get(CAMP)
        if life is None or life.life!=0:
            return
        if self.personal_blocked or self.native_personal_rows:
            return
        if self.personal_slots and next(iter(self.personal_slots.values()))[0]!=total:
            return
        self.personal_slots[index]=(total,kind,*pos)
        if len(self.personal_slots)!=total:
            return
        rows=tuple(self.personal_slots[i] for i in range(total))
        names=('Item_Enemy_132','Item_Enemy_135','Item_Enemy_136')
        if not self.personal.publish(self.configured_world_host,CAMP,life,';'.join(
                ':'.join((names[row[1]],*row[2:])) for row in rows)):
            return
        if not self.save_personal(rows, life.revision):
            return
        self.native_personal_rows=rows
        print("Personal camp manifest:", rows, flush=True)
        for peer in self.players[:]:
            if peer is not player and peer.native_inputs:
                await self.personal_send(peer)

    async def personal_send(self, peer):
        if not self.personal_replay_ready(peer):
            return
        rows=self.personal.items.snapshot(peer.name.lower())
        for i,row in enumerate(self.native_personal_rows):
            await self.send(peer,line('PERSONAL_ITEM', i,*row,int(rows[i].spent)))

    async def private_personal_pickup(self, player, parts):
        if not self.host_authority or not player.native_inputs or len(parts)!=4:
            return
        slot,*point=parts
        if not slot.isascii() or not slot.isdecimal() or len(slot)>2 or not all(FIELD_VALUE.fullmatch(p) for p in point):
            return
        slot=int(slot)
        rows=self.personal.items.snapshot(player.name.lower())
        if not 0<=slot<len(rows):
            return
        row=rows[slot]
        if self.record_personal_pickup(player.name.lower(), row, tuple(map(float, point))):
            await self.send(player,line('PERSONAL_ACK',slot))
            if not row.spent:
                print("Personal acquisition:",player.name,row.key,row.kind,flush=True)

    async def relay_native_state(self, player, parts):
        if not player.native_inputs or not self.is_world_host(player) or len(parts) not in (5, 8):
            return
        name, serial, *data = parts[:5]
        if not serial.isascii() or len(serial) > 10 or not serial.isdecimal() or not 0 < int(serial) <= 2147483647:
            return
        try:
            point = tuple(float(value) for value in data)
        except ValueError:
            return
        if not all(math.isfinite(v) and abs(v) <= limit for v, limit in zip(point, (6000, 5000, 6000))):
            return
        guest = next((p for p in self.players if p is not player and p.native_inputs and p.name == name), None)
        tail = parts[5:]
        if tail:
            if any(not v.isascii() or not v.isdecimal() or len(v) > 10 for v in tail):
                return
            generation, hp, maximum = map(int, tail)
            if not 0 < generation <= 2147483647 or not 0 <= hp <= maximum <= 200 or not maximum:
                return
        if guest:
            await self.send(guest, line('GUEST_STATE', serial, *(f'{v:.3f}' for v in point), *tail))

    async def bind_life(self, player, key, kind, life, maximum):
        if (not player.life_enabled or not LIFE_KEY.fullmatch(key) or not LIFE_CLASS.fullmatch(kind) or
                not life.isascii() or not life.isdecimal() or len(life) > 6 or
                not maximum.isascii() or not maximum.isdecimal() or len(maximum) > 6):
            return
        hp, cap = int(life), int(maximum)
        if not 0 <= hp <= cap <= 100000 or cap == 0:
            return
        state = self.enemy_life.get(key)
        first = state is None
        can_write = self.accepts_world_change(player)
        if first:
            if not can_write:
                if key in player.life_waiting or len(player.life_waiting) < LIFE_TARGETS:
                    player.life_waiting[key] = kind, cap
                return
            if len(self.enemy_life) >= LIFE_TARGETS:
                return
            state = self.enemy_life[key] = EnemyLife(kind, hp, cap)
        if state.kind != kind or state.maximum != cap:
            return
        player.life_targets.add(key)
        if first and self.host_authority:
            for peer in self.players:
                if peer.life_waiting.pop(key, None) == (kind, cap):
                    peer.life_targets.add(key)
            await self.broadcast_life(key, state)
        elif can_write and hp < state.life:
            # A native hit may have landed before this actor was first visible to the room adapter.
            state.life = hp
            state.revision += 1
            await self.broadcast_life(key, state)
        else:
            await self.send(player, state.packet(key))

    async def damage_life(self, player, key, sequence, damage):
        if (not player.life_enabled or key not in player.life_targets or not self.accepts_world_change(player) or
                not sequence.isascii() or not sequence.isdecimal() or len(sequence) > 10 or
                not damage.isascii() or not damage.isdecimal() or len(damage) > 6):
            return
        state = self.enemy_life[key]
        event, amount = int(sequence), int(damage)
        if not player.life_sequence < event <= 0xffffffff or not 0 < amount <= state.maximum:
            return
        player.life_sequence = event
        state.life = max(0, state.life - amount)
        state.revision += 1
        await self.broadcast_life(key, state)

    async def broadcast_life(self, key, state):
        packet = state.packet(key)
        for peer in list(self.players):
            if key in peer.life_targets:
                await self.send(peer, packet)

    async def claim_field(self, player, key, kind=''):
        if (not player.field_enabled or len(key) != 16 or kind not in ('', 'colgera', 'queen-gibdo') or
                (key not in player.field_targets and key not in player.field_waiting and
                 len(player.field_targets) + len(player.field_waiting) >= FIELD_TARGETS)):
            return
        if kind == 'colgera':
            if not any(f'{key}-{phase}1' in player.life_targets for phase in (1, 2)):
                return
        elif key not in player.life_targets:
            return
        elif kind == 'queen-gibdo' and self.enemy_life[key].kind != QUEEN_GIBDO_CLASS:
            return
        state = self.field_actors.get(key)
        can_write = self.accepts_world_change(player)
        if state is None:
            if not can_write:
                player.field_waiting[key] = kind
                return
            if len(self.field_actors) >= LIFE_TARGETS:
                return
            state = self.field_actors[key] = FieldActor(kind)
        if state.boss != kind:
            return
        arrived = key not in player.field_targets
        player.field_targets.add(key)
        if state.field_owner is None and can_write:
            state.change_owner(player, time.monotonic())
            if self.host_authority:
                for peer in self.players[:]:
                    if peer.field_waiting.pop(key, None) == kind:
                        peer.field_targets.add(key)
                    if peer is not player and key in peer.field_targets:
                        await self.send(peer, state.field_role(key, peer))
        elif arrived and self.is_world_host(player) and state.field_owner is not player:
            state.host_arrival = player
        await self.send(player, state.field_role(key, player))
        if (state.field_owner is not player and state.field_transform and
                time.monotonic() - state.field_at < .3):
            await self.send(player, state.field_packet(key, player, self.players))

    async def release_field(self, player, key):
        player.field_waiting.pop(key, None)
        if key not in player.field_targets:
            return
        player.field_targets.remove(key)
        state = self.field_actors.get(key)
        if state is None:
            return
        if state.host_arrival is player:
            state.host_arrival = None
        if state.field_owner is not player:
            if not (self.host_authority and self.is_world_host(player) and state.field_owner is not None):
                return
        peers = [peer for peer in self.players if key in peer.field_targets]
        preferred = next((peer for peer in peers if self.is_world_host(peer)), None)
        if preferred is None and peers and not self.host_authority:
            preferred = peers[0]
        state.change_owner(preferred, time.monotonic())
        for peer in peers:
            await self.send(peer, state.field_role(key, peer))

    def can_take_combat(self, player, state, now, applied):
        owner = state.field_owner
        if state.boss or not player.focus_enabled or not owner or not owner.focus_enabled:
            return False
        if now - max(state.field_at, state.owner_since) >= FIELD_LEASE:
            return self.is_world_host(player)
        # Only a nearby client that has applied this enemy may take over its native AI. Health
        # and progression still use the designated host. Never change simulators during a swing.
        if (not applied or state.field_revision - applied > 12 or not state.field_transform
                or now - state.field_at > .35 or now - state.owner_since < 1.25
                or not player.pos or not owner.pos or max(now-player.pos_at, now-owner.pos_at) > 1.6):
            return False
        command = state.field_animation[0] if state.field_animation else ''
        if any(action in command for action in ('Attack', 'Shoot', 'Throw', 'Charge')):
            return False
        enemy = tuple(map(float, state.field_transform.split(',', 3)[:3]))
        near = math.dist(enemy, tuple(map(float, player.pos)))
        far = math.dist(enemy, tuple(map(float, owner.pos)))
        return near < 13 and far > 17 and far - near > 8 and not (state.focus and state.focus[0] is player)

    async def keep_field(self, player, key, epoch='', applied=''):
        if key not in player.field_targets:
            return
        state = self.field_actors[key]
        now = time.monotonic()
        if state.field_owner is player:
            return
        ready = (epoch == str(state.field_epoch) and applied.isascii() and applied.isdecimal() and len(applied) <= 10
                 and 0 < int(applied) <= state.field_revision)
        if self.host_authority:
            if not self.can_take_combat(player, state, now, int(applied) if ready else 0):
                return
        else:
            host_ready = state.host_arrival is player and self.is_world_host(player) and ready
            if not host_ready and now - max(state.owner_since, state.field_at) < FIELD_LEASE:
                return
        # A game still loading or a stalled connection may keep its socket open without any fresh poses.
        state.change_owner(player, now)
        for peer in list(self.players):
            if key in peer.field_targets:
                await self.send(peer, state.field_role(key, peer))

    async def publish_field(self, player, key, epoch, transform, *animation, focus=None, stamp=None):
        if key not in player.field_targets:
            return
        state = self.field_actors[key]
        now = time.monotonic()
        if (state.boss or state.field_owner is not player or epoch != str(state.field_epoch)
                or not valid_field_pose(transform)):
            return
        if animation and (not FIELD_ANIMATION.fullmatch(animation[0]) or not FIELD_VALUE.fullmatch(animation[1])
                          or not 0 <= float(animation[1]) <= 20000):
            return
        if focus is not None:
            who, point = focus
            if not player.focus_enabled or who not in ('none', 'self', 'peer', 'point'):
                return
            if who == 'none':
                if point != '-':
                    return
            else:
                xyz = point.split(',')
                if len(xyz) != 3 or not all(FIELD_VALUE.fullmatch(v) and abs(float(v)) <= 10000 for v in xyz):
                    return
            peers = [p for p in self.players if p.name and p is not player]
            victim = player if who == 'self' else peers[0] if who == 'peer' and len(peers) == 1 else None
            focus = (victim, point)
        if not state.accept_tick(player, now, stamp):
            return
        state.focus = focus
        state.field_animation = animation
        await self.forward_field(player, key, state, now, transform)

    async def publish_boss(self, player, key, epoch, phase, action, transforms, stamp=None):
        if key not in player.field_targets:
            return
        state = self.field_actors[key]
        now = time.monotonic()
        if (not state.boss or state.field_owner is not player or epoch != str(state.field_epoch)
                or phase not in ('1', '2') or int(phase) < state.phase):
            return
        pieces = transforms.split(';')
        if len(pieces) != 10 or not valid_field_pose(pieces[0]):
            return
        if state.boss == 'colgera':
            if (f'{key}-{phase}1' not in player.life_targets or action not in ('0', '76', '133', '138') or
                    any(piece != '-' and not valid_field_pose(piece) for piece in pieces[1:])):
                return
        elif action != '0' or any(piece != '-' for piece in pieces[1:]):
            return
        if not state.accept_tick(player, now, stamp):
            return
        state.phase, state.action = int(phase), int(action)
        await self.forward_field(player, key, state, now, transforms)

    async def forward_field(self, player, key, state, now, transform):
        state.field_at = now
        state.field_transform = transform
        state.field_revision += 1
        for peer in list(self.players):
            if peer is not player and key in peer.field_targets:
                await self.send(peer, state.field_packet(key, peer, self.players))

    async def update_revival(self, player, state, nonce, position):
        if (not player.revive_enabled or state not in ('off', 'up', 'down')
                or not nonce.isascii() or not nonce.isdecimal() or len(nonce) > 10):
            return
        serial = int(nonce)
        if serial > 0xffffffff or (state == 'down') != (serial != 0):
            return
        values = position.split(',')
        if len(values) != 3 or not all(FIELD_VALUE.fullmatch(value) for value in values):
            return
        coordinates = tuple(map(float, values))
        if any(abs(value) > 10000 for value in coordinates):
            return
        now = time.monotonic()
        changed = player.revive_state != state or player.revive_nonce != serial
        if not changed and now - player.revive_at < .12:
            return
        if changed:
            player.revive_start = now
            player.revive_granted = False
            if state == 'down':
                self.revive_serial += 1
                player.revive_token = self.revive_serial
            else:
                player.revive_token = 0
        player.revive_state, player.revive_nonce = state, serial
        player.revive_position, player.revive_at = coordinates, now
        packet = line('RSTATE', player.slot, state, player.revive_token, position)
        for peer in self.players[:]:
            if peer.revive_enabled and peer is not player:
                await self.send(peer, packet)

    async def revive(self, helper, slot, token):
        if not helper.revive_enabled or helper.revive_state != 'up':
            return
        victim = next((p for p in self.players if p is not helper and str(p.slot) == slot), None)
        now = time.monotonic()
        if (victim is None or victim.revive_state != 'down' or victim.revive_granted
                or token != str(victim.revive_token) or now - victim.revive_start >= REVIVE_WINDOW
                or now - min(helper.revive_at, victim.revive_at) >= REVIVE_FRESH
                or math.dist(helper.revive_position, victim.revive_position) > REVIVE_REACH):
            return
        victim.revive_granted = True
        await self.send(victim, line('RGO', victim.revive_nonce))

    async def update_campaign(self, player, name, value):
        if (not player.campaign_enabled or name not in CAMPAIGN_MASKS or
                not value.isascii() or not value.isdecimal()):
            return
        if len(value) > 10 or int(value) & ~CAMPAIGN_MASKS[name]:
            return
        revision, flags = self.pending_campaign.get(name, self.campaign_flags.get(name, (0, 0)))
        observed = int(value)
        if self.host_authority and not self.is_world_host(player):
            # A guest can finish a new terminal once the host has established this temple's campaign.
            # Carry the baseline across native reloads within this session to avoid importing old save bits.
            previous = player.campaign_observed.get(name, observed)
            player.campaign_observed[name] = previous | observed
            if not revision or not any(p.campaign_enabled and self.is_world_host(p) for p in self.players):
                return
            observed &= ~previous
        merged = flags | observed
        if revision and merged == flags:
            if name not in self.pending_campaign:
                await self.send(player, line('CFLAG', name, revision, flags))
            return
        self.pending_campaign[name] = (revision + 1, merged)
        if self.campaign_retry is not None:
            return
        try:
            committed = self.commit_campaign()
        except OSError as error:
            print(f'Campaign save delayed: {error}', flush=True)
            self.campaign_retry = asyncio.create_task(self.retry_campaign())
            return
        await self.announce_campaign(committed)

    def commit_campaign(self):
        pending = self.pending_campaign
        if self.persist_campaign and pending:
            from copy import deepcopy
            # Other room saves and HELLO replays must see only the last successful replacement.
            draft = deepcopy(self.state)
            saved = {name: list(state) for name, state in pending.items()}
            self.campaign_record(create=True, state=draft).update(saved)
            self.save(durable=True, state=draft)
            self.campaign_record(create=True).update(saved)
        self.campaign_flags.update(pending)
        self.pending_campaign = {}
        return pending

    async def announce_campaign(self, committed):
        for name, state in committed.items():
            for peer in self.players[:]:
                if peer.campaign_enabled:
                    await self.send(peer, line('CFLAG', name, *state))

    async def retry_campaign(self):
        delay = .25
        try:
            while self.pending_campaign:
                await asyncio.sleep(delay)
                try:
                    committed = self.commit_campaign()
                except OSError:
                    delay = min(5., 2 * delay)
                    continue
                delay = .25
                await self.announce_campaign(committed)
        finally:
            self.campaign_retry = None

    async def finish_campaign(self):
        try:
            await self.finish_cart_checkpoints()
        finally:
            await self.finish_temples()

    async def finish_temples(self):
        retry = self.campaign_retry
        if retry is not None:
            retry.cancel()
            await asyncio.gather(retry, return_exceptions=True)
        for delay in (0., .25, 1.):
            if not self.pending_campaign:
                return
            if delay:
                await asyncio.sleep(delay)
            try:
                self.commit_campaign()
            except OSError:
                if delay == 1.:
                    raise

    async def event(self, kind, text, player='', n='', total='', skip=None):
        """An EVENT line to everyone (kind, the text, the player, the step, the total, unix time), kept for newcomers."""
        fields = (kind, text, player, str(n), str(total), str(int(time.time())))
        self.log.append(fields)
        await self.broadcast(line('EVENT', *fields), skip=skip)

    async def send_log(self, p):
        """The kept events to a newcomer, marked as past (its game lists them without notices)."""
        for fields in self.log:
            await self.send(p, line('EVENT', *fields, 'old'))

    def roster(self):
        """ROSTER count (name place stats...)..., then SLOTS count (name slot)...: the games colour each player by slot."""
        named = [p for p in self.players if p.name]
        out = ['ROSTER', str(len(named))]
        for p in named:
            out += [p.name, p.place] + [str(p.stats[k]) for k in STATS]
        slots = ['SLOTS', str(len(named))]
        for p in named:
            slots += [p.name, str(p.slot)]
        return line(*out) + line(*slots)

    def free_slot(self, name):
        """The slot for a player joining: the one they had last time when it is free, else the lowest free one; None
        when all four are taken."""
        taken = {p.slot for p in self.players if p.name}
        last = self.state.setdefault('slots', {}).get(name.lower())
        if isinstance(last, int) and 0 <= last < MAX_PLAYERS and last not in taken:
            return last
        return next((k for k in range(MAX_PLAYERS) if k not in taken), None)

    def challenge_receipts(self):
        return self.state.get('room_achievements_v1', {}).get(self.name, {})

    def challenge_total(self):
        return sum(mask.bit_count() for mask in self.challenge_receipts().values())

    def challenge_lines(self):
        if not self.challenge_mode:
            return line('CHALLENGES', 0) + line('CHALLENGE', 'off', 0, 0, '')
        total = self.challenge_total()
        tier = sum(total >= target for target in CHALLENGE_TARGETS)
        tracks = line('CHALLENGES', 1, 'achievements', total, tier, *CHALLENGE_TARGETS)
        if tier == len(CHALLENGE_TARGETS):
            return tracks + line('CHALLENGE', 'done', 0, 0, 'Todos os desafios do grupo foram concluídos!')
        target = CHALLENGE_TARGETS[tier]
        return tracks + line('CHALLENGE', 'achievements', total, target, f'Juntos, {target} conquistas multijogador')

    async def earn_challenges(self, player, value):
        if not self.challenge_mode or not re.fullmatch('[1-9][0-9]{0,2}', value):
            return
        mask = int(value)
        if mask >= 1 << len(ROOM_ACHIEVEMENTS):
            return
        accounts = self.challenge_receipts()
        name = player.name.lower()
        held = accounts.get(name, 0)
        if mask & ~held:
            prior = self.challenge_total()
            rooms = self.state.get('room_achievements_v1', {})
            updated = {**rooms, self.name: {**accounts, name: held | mask}}
            try:
                self.save(durable=True, state={**self.state, 'room_achievements_v1': updated})
            except OSError:
                return  # the client retries unacknowledged bits, including after a reconnect
            self.state['room_achievements_v1'] = updated
            total = prior + (mask & ~held).bit_count()
            for rank, target in enumerate(CHALLENGE_TARGETS):
                if prior < target <= total:
                    await self.event('challenge', f'Desafio do grupo concluído: {TIERS[rank]} de conquistas ({target})!')
            await self.broadcast(self.challenge_lines())
        await self.send(player, line('CHALLENGE_ACK', mask))

    async def progress_changed(self, *, save_slot=False):
        if save_slot:
            self.save()
        await self.broadcast(self.roster())


async def handle(room, reader, writer):
    p = Player(writer)
    peer = writer.get_extra_info('peername')
    sock = writer.get_extra_info('socket')
    if sock is not None:   # each line out at once: positions and voice frames are small and come every 20-50 ms
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
    if len(room.players) >= MAX_CONNECTIONS:
        writer.write(line('ERROR', 'full', 'A sala estÃ¡ cheia (no mÃ¡ximo 4 jogadores).'))
        writer.close()
        return
    room.players.append(p)
    try:
        while True:
            raw = await asyncio.wait_for(reader.readline(), 120)   # the game pings every 30 s
            if not raw:
                break
            if len(raw) > MAX_LINE:
                break
            f = raw.decode('utf-8', 'replace').rstrip('\r\n').split('\t')
            kind = f[0]
            p.last = time.time()
            if kind == 'HELLO' and len(f) >= 4 and not p.name:
                version, name, password = f[1], clean(f[2]).strip()[:24], f[3]
                if version != str(PROTOCOL):
                    await room.send(p, line('ERROR', 'version', 'VersÃ£o do jogo diferente da sala: atualize o jogo.'))
                    break
                if room.password and password != room.password:
                    await room.send(p, line('ERROR', 'password', 'Senha da sala errada.'))
                    break
                if not name or any(q.name.lower() == name.lower() for q in room.players):
                    await room.send(p, line('ERROR', 'name', 'Esse nome jÃ¡ estÃ¡ na sala ou estÃ¡ vazio.'))
                    break
                slot = room.free_slot(name)
                if slot is None:
                    await room.send(p, line('ERROR', 'full', 'A sala estÃ¡ cheia: no mÃ¡ximo 4 jogadores, como em Four Swords.'))
                    break
                p.name, p.slot = name, slot
                p.life_enabled = len(f) >= 5 and f[4] == LIFE_CAPABILITY
                p.field_enabled = p.life_enabled and len(f) >= 6 and f[5] == FIELD_CAPABILITY
                p.revive_enabled = p.life_enabled and len(f) >= 7 and f[6] == REVIVE_CAPABILITY
                p.campaign_enabled = p.life_enabled and len(f) >= 8 and f[7] == CAMPAIGN_CAPABILITY
                p.native_inputs = p.field_enabled and len(f) >= 9 and f[8] == "nativeinput1"
                if p.life_enabled:
                    room.resume_world(p, peer[0])
                save_slot = room.state['slots'].get(name.lower()) != slot
                room.state['slots'][name.lower()] = slot
                welcome = ('achievement1',) if room.challenge_mode else ()
                await room.send(p, line('WELCOME', str(PROTOCOL), room.name, *welcome))
                if p.native_inputs:
                    await room.send(p, line('GUEST_ROLE', 'host' if room.is_world_host(p) else 'guest'))
                    room.personal.items.register(name.lower())
                    if not room.is_world_host(p):
                        await room.personal_send(p)
                if p.life_enabled:
                    await room.send(p, line('WORLD', LIFE_CAPABILITY))
                if p.field_enabled:
                    await room.send(p, line('WORLD', FIELD_CAPABILITY))
                    if room.host_authority:
                        await room.send(p, line('ENV_ROLE', 'host' if room.is_world_host(p) else 'guest'))
                if p.revive_enabled:
                    await room.send(p, line('WORLD', REVIVE_CAPABILITY))
                if p.campaign_enabled:
                    await room.send(p, line('WORLD', CAMPAIGN_CAPABILITY))
                    for flag, state in list(room.campaign_flags.items()):
                        await room.send(p, line('CFLAG', flag, *state))
                await room.send_log(p)
                await room.event('join', f'{name} entrou na sala.', name, skip=p)
                for q in room.players:   # where everyone stands and their markers, for the newcomer
                    if q is not p and q.name and q.pos:
                        await room.send(p, line('POS', q.name, *q.pos))
                for q in room.players:   # and what everyone wears, for their figures
                    if q is not p and q.name and q.look:
                        await room.send(p, line('LOOK', q.name, *q.look))
                for q in room.players:   # and who has the duel on
                    if q is not p and q.name and q.duel:
                        await room.send(p, line('DUEL', q.name, '1'))
                for q in room.players:   # and where everyone stands in the quests
                    if q is not p and q.name and q.quests:
                        await room.send(p, line('QUESTS', q.name, q.quests, limit=3000))
                for who, (mark, at) in room.marks.items():
                    if time.time() - at < 15 * 60:
                        await room.send(p, line('MARK', who, *mark))
                await room.progress_changed(save_slot=save_slot)
                await room.send(p, room.challenge_lines())
                print(f'{time.strftime("%H:%M:%S")} {name} entrou ({peer[0]}) na vaga {slot + 1}', flush=True)
            elif not p.name:
                break
            elif kind.startswith('CART_'):
                await room.cart_message(p, f)
            elif kind == 'ENVIRONMENT' and len(f) in (6, 8):
                await room.publish_environment(p, f[1:])
            elif kind == 'ENV_ENABLE' and f[1:] == ['climate1'] and p.field_enabled:
                p.scoped_weather = True
                await room.send(p, line('ENV_READY', 'climate1'))
            elif kind == 'GUEST_INPUT':
                await room.relay_native_input(p, f[1:])
            elif kind == 'PERSONAL_TAKEN':
                await room.private_personal_pickup(p,f[1:])
            elif kind == 'PERSONAL_HOST':
                await room.relay_personal_host_item(p,f[1:])
            elif kind == 'GUEST_STATE':
                await room.relay_native_state(p, f[1:])
            elif kind == 'WBIND' and len(f) == 5:
                await room.bind_life(p, *f[1:])
            elif kind == 'WDAMAGE' and len(f) == 4:
                await room.damage_life(p, *f[1:])
            elif kind == 'WCLAIM' and len(f) in (2, 3):
                await room.claim_field(p, *f[1:])
            elif kind == 'WKEEP' and len(f) in (2, 4):
                await room.keep_field(p, *f[1:])
            elif kind == 'WFOCUS_ENABLE' and f[1:] == ['focus1'] and p.field_enabled:
                p.focus_enabled = True
                await room.send(p, line('WORLD', 'focus1'))
            elif kind == 'WTIME_ENABLE' and f[1:] == ['ticks1'] and p.field_enabled:
                p.timed_field = True
                await room.send(p, line('WORLD', 'ticks1'))
            elif kind == 'WRELEASE' and len(f) == 2:
                await room.release_field(p, f[1])
            elif kind == 'WPOSE' and len(f) in (4, 6):
                await room.publish_field(p, *f[1:])
            elif kind == 'WFOCUS' and len(f) in (8, 9):
                if f[4] != '-' or f[5] == '0':
                    await room.publish_field(p, *f[1:4], *(f[4:6] if f[4] != '-' else ()), focus=f[6:8],
                                             stamp=f[8] if len(f) == 9 else None)
            elif kind == 'WBOSS' and len(f) in (6, 7):
                await room.publish_boss(p, *f[1:])
            elif kind == 'RSTAT' and len(f) == 4:
                await room.update_revival(p, *f[1:])
            elif kind == 'RHELP' and len(f) == 3:
                await room.revive(p, *f[1:])
            elif kind == 'CFLAG' and len(f) == 3:
                await room.update_campaign(p, *f[1:])
            elif kind == 'CHALLENGE_EARN' and len(f) == 2:
                await room.earn_challenges(p, f[1])
            elif kind == 'STATUS' and len(f) >= 2 + len(STATS):
                p.place = clean(f[1])[:60]
                before = dict(p.stats)
                for k, v in zip(STATS, f[2:2 + len(STATS)]):
                    try:
                        p.stats[k] = max(0, min(100000, int(float(v))))
                    except ValueError:
                        pass
                if p.stats_known:   # the first STATUS is where they stand, not something they did
                    for k, (one, many) in PROGRESS.items():
                        n = p.stats[k] - before[k]
                        if 0 < n <= 50:
                            await room.event(k, (one if n == 1 else many).format(p=p.name, n=n, t=p.stats[k]), p.name,
                                             n, p.stats[k])
                p.stats_known = True
                await room.progress_changed()
            elif kind == 'POS' and len(f) >= 4 and p.name:   # the player's position, to everyone else
                # x, y, z in metres, then (newer games) the way they face in radians, their clock in ms and the name
                # of the animation their Link plays; the newcomer gets only the place, since the clock means nothing
                # to them yet
                # then their whole rotation (a quaternion "x,y,z,w") and the voice clips their Link started (PV000_02,...)
                try:
                    position = tuple(float(v) for v in f[1:4])
                    anim = f[6][:63] if len(f) > 6 and f[6].replace('_', '').replace(':', '').replace('.', '').isalnum() \
                        and f[6].isascii() else ''   # Name or Name:frame
                    sfx = f[8][:70] if len(f) > 8 and f[8].replace('_', '').replace(',', '').isalnum() and f[8].isascii() else ''
                    quat = ','.join(f'{float(v):.4f}' for v in f[7].split(',')) if len(f) > 7 and f[7].count(',') == 3 else ''
                    # their Link's real body pose (runtime/link_figure.c link_body_encode: base64url, a fixed length)
                    body = f[9] if len(f) > 9 and len(f[9]) <= 1024 and f[9].isascii() and \
                        f[9].replace('-', '').replace('_', '').isalnum() else ''
                    # what their Link carries (runtime/net_mp.c gear_text: "actor:qx,qy,qz,qw,x,y,z" per item, '|')
                    gear = f[10] if len(f) > 10 and len(f[10]) <= 1000 and GEAR_FIELD.fullmatch(f[10]) else ''
                    extra = [f'{float(f[4]):.3f}' if len(f) > 4 and f[4] else '',
                             str(int(f[5])) if len(f) > 5 and f[5] else '', anim,
                             quat, sfx, body, gear]
                    while extra and not extra[-1]:   # an older game's line stays as short as it came
                        extra.pop()
                except ValueError:
                    continue
                p.pos = tuple(f'{v:.2f}' for v in position)
                p.pos_at = time.monotonic() if all(math.isfinite(v) and abs(v) <= 10000 for v in position) else 0.
                base = anim.split(':')[0]
                if base != p.anim:   # an animation began: one the log tells (a death, a fast travel)
                    for prefixes, ev, text, wait in ANIM_EVENTS:
                        if base.startswith(prefixes) and not p.anim.startswith(prefixes) and \
                                time.time() - p.anim_at.get(ev, 0) >= wait:
                            p.anim_at[ev] = time.time()
                            await room.event(ev, text.format(p=p.name), p.name)
                    p.anim = base
                await room.broadcast(line('POS', p.name, *p.pos, *extra, limit=1024) if any(extra) else
                                     line('POS', p.name, *p.pos), skip=p)
            elif kind == 'DUEL' and len(f) >= 2 and p.name:   # the duel on or off in a player's game, to everyone else
                p.duel = f[1] == '1'
                await room.broadcast(line('DUEL', p.name, '1' if p.duel else '0'), skip=p)
            elif kind == 'QUESTS' and len(f) >= 2 and p.name:   # where a player stands in the quests, to everyone else
                # quest:step pairs of numbers (the game's quest list, tools/item_names.py --quests), comma-separated
                if len(f[1]) <= 3000 and all(c in '0123456789:,' for c in f[1]):
                    p.quests = f[1]
                    await room.broadcast(line('QUESTS', p.name, p.quests, limit=3000), skip=p)
            elif kind == 'LOOK' and len(f) >= 4 and p.name:   # the armor a player wears, to everyone else
                p.look = tuple(v if v.startswith('Armor_') and v.replace('_', '').isalnum() else '' for v in
                               (clean(x)[:47] for x in f[1:4]))
                await room.broadcast(line('LOOK', p.name, *p.look), skip=p)
            elif kind == 'MARK' and len(f) >= 4 and p.name:   # a marker, to everyone (its player sees it too)
                try:
                    mark = tuple(f'{float(v):.1f}' for v in f[1:4])
                except ValueError:
                    continue
                room.marks[p.name] = (mark, time.time())
                await room.broadcast(line('MARK', p.name, *mark))
            elif kind == 'VOICE' and len(f) >= 2 and p.name:   # a 20 ms Opus frame, base64: to everyone else
                b64 = ''.join(c for c in f[1][:600] if c.isascii() and (c.isalnum() or c in '+/='))   # line() would cut it at 500
                await room.broadcast(f'VOICE\t{p.name}\t{b64}\n'.encode('utf-8'), skip=p)
            elif kind == 'CHAT' and len(f) >= 2 and f[1].strip():
                await room.broadcast(line('CHAT', p.name, clean(f[1])[:300]))
            elif kind == 'ACH' and len(f) >= 4:   # ACH id name rarity, relayed with the player's name in front
                await room.broadcast(line('ACH', p.name, clean(f[1])[:40], clean(f[2])[:80], clean(f[3])[:16]), skip=p)
            elif kind == 'ACT' and len(f) >= 3 and p.name:   # something the player's game saw them do
                # item <actor>: an item got for the first time (its "IsGet.<actor>" flag); a few a second at most
                now = time.time()
                p.acts = [t for t in p.acts if now - t < 5]
                if f[1] == 'item' and len(f[2]) <= 60 and f[2].isascii() and f[2].replace('_', '').isalnum() and \
                        len(p.acts) < 10:
                    p.acts.append(now)
                    text = f'{p.name} ganhou o poder {POWERS[f[2]]}.' if f[2] in POWERS else \
                        f'{p.name} pegou {f[2]} pela primeira vez.'
                    await room.event('item', text, p.name, f[2])
                # hit <attacker> <quarter hearts> / duel <attacker>: a friend's strike took life from this player, or
                # would have taken the last of it (the duel won: their life came back full); block <attacker>: the
                # player's raised shield stopped it
                elif f[1] in ('hit', 'duel', 'block') and len(f) >= 3 and len(p.acts) < 10 and \
                        any(q.name == f[2] and q is not p for q in room.players):
                    p.acts.append(now)
                    if f[1] == 'hit':
                        q = f[3] if len(f) > 3 and f[3].isdigit() else '0'
                        await room.event('hit', f'{f[2]} acertou {p.name}.', f[2], f'{p.name}:{q}')
                    elif f[1] == 'block':
                        await room.event('block', f'{p.name} defendeu o golpe de {f[2]}.', p.name, f[2])
                    else:
                        await room.event('duel', f'{f[2]} venceu {p.name} no duelo!', f[2], p.name)
                # quest <quest> <step> <the step it left>: a quest's step changed (its Step_<quest> enum): from
                # NotReady or Ready (offered) it began, at Complete it is done
                elif f[1] == 'quest' and len(f) >= 5 and len(p.acts) < 10 and all(
                        len(x) <= 64 and x.isascii() and x.replace('_', '').isalnum() for x in f[2:5]):
                    p.acts.append(now)
                    text = (f'{p.name} concluiu a missÃ£o {f[2]}.' if f[3] == 'Complete' else
                            f'{p.name} comeÃ§ou a missÃ£o {f[2]}.' if f[4] in ('NotReady', 'Ready') else
                            f'{p.name} avanÃ§ou na missÃ£o {f[2]} ({f[3]}).')
                    await room.event('quest', text, p.name, f'{f[2]}:{f[3]}:{f[4]}')
            elif kind == 'PING':
                await room.send(p, line('PONG'))
    except (asyncio.TimeoutError, ConnectionError, OSError):
        pass
    finally:
        if p.revive_enabled and p.revive_state != 'off':
            await room.update_revival(p, 'off', '0', '0.0,0.0,0.0')
        room.players.remove(p)
        for key in list(p.cart_bindings):
            await room.cart_leave(p, key)
        if not room.players and room.cart_writer is not None:
            room.cart_wake.set()
        if p.life_enabled and not any(q.life_enabled for q in room.players):
            room.world_empty_at = time.monotonic()
        for key in sorted(p.field_targets):
            await room.release_field(p, key)
        writer.close()
        if p.name:
            print(f'{time.strftime("%H:%M:%S")} {p.name} saiu', flush=True)
            await room.event('leave', f'{p.name} saiu da sala.', p.name)
            await room.broadcast(room.roster())


def local_addresses():
    out = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            out.add(info[4][0])
    except OSError:
        pass
    return sorted(a for a in out if not a.startswith('127.'))


async def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--bind', default='0.0.0.0', help='address to listen on (default: all IPv4 interfaces)')
    ap.add_argument('--port', type=int, default=5577)
    ap.add_argument('--password', default='')
    ap.add_argument('--name', default='Sala de Hyrule')
    ap.add_argument('--world-host', default='', help='player name preferred for shared enemy simulation')
    ap.add_argument('--host-authority', action='store_true', help='give the designated host control of world changes')
    ap.add_argument('--challenges', action='store_true', help='enable group tiers for new multiplayer achievements')
    ap.add_argument('--state', type=Path,
                    help='challenge state file (default %%APPDATA%%/TotK Recomp/mp_room.json); an explicit path also '
                         'saves temple progress for this room and designated authoritative host')
    args = ap.parse_args()
    if args.host_authority and not clean(args.world_host, 24).strip():
        ap.error('--host-authority requires --world-host')
    state = args.state or Path(os.environ.get('APPDATA', Path.home())) / 'TotK Recomp' / 'mp_room.json'
    state.parent.mkdir(parents=True, exist_ok=True)
    room = Room(args.name, args.password, state, args.world_host, host_authority=args.host_authority,
                persist_campaign=args.state is not None, challenges=args.challenges)
    server = await asyncio.start_server(lambda r, w: handle(room, r, w), host=args.bind, port=args.port)
    print(f'Servidor Multijogador "{args.name}" na porta {args.port}' + (' (com senha)' if args.password else ''))
    for a in local_addresses() if args.bind == '0.0.0.0' else [args.bind]:
        print(f'  na sua rede (ou na VPN, como Radmin/Tailscale/ZeroTier): {a}:{args.port}')
    print('Deixe esta janela aberta enquanto jogam. Ctrl+C fecha a sala.', flush=True)
    try:
        async with server:
            await server.serve_forever()
    finally:
        try:
            await room.finish_campaign()
        finally:
            await room.finish_personal()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
