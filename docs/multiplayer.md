# Multiplayer

Up to four friends play side by side, each in their own world, as the four Links of Four Swords: a room shares
everyone's progress, their achievement unlocks, a text chat and a voice chat, keeps group challenges the players reach
together, and shows each friend in the world as a Link whose hair is their room colour (green, red, blue, purple).
By default each game keeps its own world and campaign progress.

Rooms open once the prologue is over: the game joins only after Link has woken on the Great Sky Island in the newest
save (the flag `SageOfSky_IsOpenShutterInWakeUpRoom`, read by `runtime/achievements.c` with the other save figures;
`runtime/net_mp.c` `room_unlocked`). Until then the tab says so (state `MP_LOCKED`); a new game started later leaves
the room again.

The private 1.2.1 preview can open the room during the opening cave with `TOTK_MP_PROLOGUE=1`.

## Playing

1. One player opens the room on the launcher's *Multijogador* tab (`launcher/src-tauri/src/room.rs`, which runs the
   release's `tools/mp_server.py` and lists the addresses to share: home network, Radmin, Tailscale, ZeroTier), or
   with the *Servidor Multijogador* shortcut the setup puts in the install folder and the Start menu (the same script
   in a console window). The tab shows only for a release that has the server. The same tab sets the game's name,
   address and password and tests whether a room answers. Friends in
   another house reach it through a VPN that joins the machines (Radmin VPN, Tailscale, ZeroTier) or a forwarded TCP
   port (5577 by default). The same script runs on any server with Python 3.10 or later:
   `python3 mp_server.py --port 5577 --password SECRET --name "My room"`.
2. Every player opens the menu (F1) on the *Multiplayer* tab, sets a name, the server (`address:port`) and the room's
   password, and presses *Connect*. The page shows the room's four slots in their colours with who holds each. The settings are `mp`, `mp_server`, `mp_name` and `mp_password` in `totk.ini`.
3. The tab lists the players with their shrines, lightroots, towers, Korok seeds, hearts and achievements, the group
   challenge with its progress, and the chat. Chat lines, friends' unlocks and the room's events also show at the
   bottom left of the screen for a few seconds; a friend's unlock shows its icon when this install has that
   achievement. A player's own chat lines show in the chat, without a notice.
4. In the game, the chat key (T by default) opens a chat box at the bottom left: Enter sends and goes back to the game,
   Esc closes it, and the game gets no keys meanwhile. Voice chat is on by default: hold the push-to-talk key (V) to
   talk, or set the microphone to open. Who is talking shows at the top left. The settings are on the *Sound* tab:
   `mp_chat_key` (`t`, `y`, `enter`, `off`), `mp_voice` (0/1), `mp_voice_mode` (`push`, `open`), `mp_voice_key` (`v`,
   `b`, `g`, `h`, `capslock`) and `mp_voice_vol` (0 to 200 %). The push-to-talk key also reaches the game, so it should
   be one the controls leave free; headphones keep the game and the friends' voices out of the microphone.

## Voice

`runtime/voice.c`. A thread of its own opens the default microphone through SDL3 while the game is in a room with voice
on, and reads it in 20 ms frames (48 kHz mono). With push to talk the microphone is paused while the key is up and its
buffer is cleared when the key goes down; with the open microphone a frame is sent while its level is over about
-38 dBFS and for 400 ms after. Frames are Opus (VOIP, 24 kbit/s, about 64 bytes) and wait in a queue of 32 that the
connection's thread empties every 10 ms. Each friend's frames are decoded into a one-second ring; SDL's audio thread
(`runtime/audio_mixer.c` `sdl_pull`) mixes a ring once 60 ms are buffered and stops when it runs dry, so a late frame
costs a short gap rather than a growing delay. A friend counts as talking for 400 ms after their last frame.

Changing the room's settings reconnects; other settings, the voice's among them, leave the connection alone.

Progress is what each game's newest save holds, read after every save with the achievements (`runtime/achievements.c`
`ach_stats`, from the `S` lines `tools/achievements.py` compiles), so it changes when the game saves.

## Protocol

UTF-8 text over TCP, one message per line, fields separated by tabs; a tab or line break inside a field is sent as a
space. Nothing is encrypted or authenticated beyond the room's password: rooms are for friends.

| From | Message | Fields |
|---|---|---|
| game | `HELLO` | protocol (`1`), name, password |
| game | `STATUS` | place (empty for now), shrines, lightroots, towers, Korok seeds, hearts, achievements |
| game | `CHAT` | text |
| game | `ACH` | achievement id, name, rarity |
| game | `VOICE` | an Opus frame, base64 (20 ms of 48 kHz mono) |
| game | `POS` | x, y, z: the player's position in metres (centimetres given), yaw: the way Link faces (radians from +z towards +x, empty when unread), t: the game's clock in ms, anim: the animation Link plays (1.2.1 and 1.4.3, empty when unread), quat, sfx, body: his real body pose (1.2.1 and 1.4.3, base64url, empty when unread), gear: what he carries (1.2.1 and 1.4.3, per item `actor@bone:entries`, `|` between items); while moving, turning or changing animation, else each second (one each 50 ms at most) |
| game | `DUEL` | `1` or `0`: the duel on or off in this game |
| game | `MARK` | x, y, z: a marker where the player stands |
| game | `ACT` | `item`, actor: an item Link got for the first time (1.2.1 and 1.4.3, its `IsGet.<actor>` flag); `quest`, quest, step, the step it left: a quest's step changed (1.2.1 and 1.4.3, its `Step_<quest>` enum); `hit`, attacker, quarter hearts / `duel`, attacker / `block`, attacker: a friend's duel strike hit, won or was stopped by the shield; a few a second at most |
| game | `QUESTS` | quest:step pairs of numbers, comma-separated: the quests under way or done (their place in `profile/quests.tsv`, the step's place among NotReady, the quest's steps, Complete); when it changes, every 2 s at most |
| game | `PING` | (every 2 s: the round trip to its `PONG` is the ping shown over the friends' list; the room drops a game silent for 120 s) |
| room | `WELCOME` | protocol, room name |
| room | `ERROR` | code (`version`, `password`, `name`, `full`), text |
| room | `ROSTER` | count, then per player: name, place and the six figures of `STATUS` |
| room | `SLOTS` | count, then per player: name, slot (0 green, 1 red, 2 blue, 3 purple); right after each `ROSTER` |
| room | `CHAT` | player, text |
| room | `ACH` | player, achievement id, name, rarity |
| room | `VOICE` | player, the frame as received (to everyone but its sender) |
| room | `POS` | player, x, y, z, yaw, t, anim, quat, sfx, body, gear (to everyone else; the last place alone to a player who joins) |
| room | `DUEL` | player, `1` or `0` (to everyone else; everyone's to a player who joins) |
| room | `MARK` | player, x, y, z (to everyone, its player too; markers under 15 minutes old to a player who joins) |
| room | `QUESTS` | player, their list (to everyone else; everyone's to a player who joins) |
| room | `EVENT` | kind (`join`, `leave`, `challenge`, `shrines`, `lightroots`, `towers`, `koroks`, `hearts`, `death`, `warp`, `chest`, `item`, `quest`, `hit`, `duel`, `block`; an `item` event's step is the actor, a `quest` event's quest:step:the step it left), text (Portuguese), player, step, total, unix time, and `old` on the last 60 events a player gets when they join |
| room | `CHALLENGES` | count, then per track: figure, the room's total, tiers reached, four targets |
| room | `CHALLENGE` | figure (or `done`), the room's total, target, text (the closest tier, for older games) |
| room | `PONG` | |

A room holds four players (`MAX_PLAYERS`); a fifth gets `ERROR full`. Each player gets a slot when they join: the
one they had last time when it is free, else the lowest free one (kept in the room's state by name). The slot picks
the player's colour in every game: their name, dots, chat lines and their figure's hair (`runtime/ui/menu.cpp`
`kSlotCol`). Games ignore message kinds they do not know, so an older game in a newer room just keeps colours from
the name.

Group challenges are off by default. Start the room with `--challenges` to enable an achievement track with
team targets of 1, 3, 6 and 10. Each player can contribute once per newly unlocked multiplayer achievement for
joining a room, joining a trio, sending chat messages, using voice, spending time in a group, meeting nearby
or placing markers. The client takes its baseline on joining and sends new unlocks until the room acknowledges
them. The room stores receipts by room and case-insensitive player name in its state file. Keep the same nickname
after reconnecting to retain that identity. Pending receipts survive a network reconnect to the same room while
the game stays open. Restarting the game discards any receipt the room has yet to acknowledge.

All six absolute save statistics remain visible on the roster. Old saves, changes in save totals, previously
unlocked achievements, ordinary achievement notifications and group-tier unlocks contribute zero points.
Joining an enabled room also treats previously completed team tiers as a baseline for local tier achievements.
The shrine, lightroot, tower, Korok and heart tracks need individual gameplay evidence before they can award
credit. The optional third-party TKMM Challenge Mode mod has its own settings.

## Multiplayer achievements

The game counts what happens in rooms (`runtime/net_mp.c`): rooms joined, the most players together, chat lines sent,
seconds of voice sent, minutes in a room with friends, friends' unlocks seen, its own unlocks with friends in the room,
and the group tiers reached. The counters live in `<profile>/achievements-mp.tsv`; achievements over them (condition
kind `mp`, `tools/achievements.py` presets `mp_*`) unlock at once, stay outside the platinum and count for 100 %. The
default set has eleven.

`runtime/net_mp.c` runs the game's side on a thread of its own: it connects, sends `STATUS` after each evaluated save
and `ACH` for each unlock (`ach_take_net_unlock`), relays the menu's chat, pings, and reconnects every 5 s after a lost
connection. A refusal (`ERROR`) stops the retries until the settings change or *Connect* is pressed again.

## Presence

`runtime/frame_rate.c` `game_player_pos` reads the player's position from the game: the scene the main module points
to, its resident actors (component 13), the one named `Player`, its position at +0x2b4 (the walk MacNativeGames
documents for each version). x is east, y up, z south, in metres, as the game's map shows them (it prints -z). The
game sends it in `POS` lines with the way Link faces (`game_player_pose`: the third column of the actor's rotation at
+0x2c0) and its own clock, and keeps its friends' by name for six seconds. Of each friend the last 24 places are kept
(`net_mp.c` `place_at`): a friend is shown 90 ms behind their newest place, between the two real places around that
moment on their clock (the offset to it follows the quickest delivery), so the figure takes the path they took, up a
slope or over a jump, instead of a guess that cuts through the ground. Past the newest place it goes on along the
last step for at most 200 ms, then stands. Both the game and the room turn Nagle's algorithm off (`TCP_NODELAY`): with
it a small line waits until the one before is acknowledged, which Windows delays up to 200 ms, and positions and voice
frames would come in bursts.

On 1.2.1 and 1.4.3 a `POS` line carries what Link does, read from the game (see `runtime/frame_rate.c` and the
research probe `runtime/anim_probe.c`, `TOTK_ANIM_PROBE`):

- his whole rotation as a quaternion (`game_player_quat`, the actor's 3x3 at +0x2c0): a back flip or a side jump turns
  the actor over, which angles about each axis cannot carry past 90 degrees;
- the animation he plays and its frame (`game_player_anim`): the animation player at `[[[actor+0x238]+0xc8]+0x110]`
  on 1.2.1 and `[[[actor+0x238]+0xc8]+0x118]` on 1.4.3,
  its first slot's FSKA at +0x80 (blended layers follow every 0xb0) and that slot's frame at +0x58. The game starts some
  animations past their first frame and plays them at its own pace, so the figure plays the frames the friend's game
  shows rather than counting its own;
- the voice clips he starts on 1.4.3 (`game_player_voices`): his sound link handles, four a block in blocks reached from
  +0x608, point at the asset calls of the game's `SLink2` file, whose key names are the clips of `Player_Voice`
  (`PV000_02`);
- his body as the game draws it (`game_player_body`): the model unit `[actor+0x238]` holds the body's model
  (`Link_RaulSkin`) at +0x3e0. The model's skinning palette is at `[+0x4b0]+0x8` on 1.2.1 and `[+0x458]+0x8`
  on 1.4.3. Each `matrix_to_bone` entry is a row-major 3x4. Smooth entries store the bone's pose times its inverse bind.
  Rigid entries store the pose itself. It is the final pose: the layers blended (the shield held up, the bow drawn), the rag doll,
  the feet set on the ground. The palette is in world axes about a render origin on a 10 m grid near Link; the game
  takes it into Link's actor space and sends the rotations of 58 entries (spine, arms, hands, head, waist, belts, legs;
  not the face) as int16 quaternions with the translations of `Spine_1` and `Waist` (`link_figure.c`
  `link_body_encode`, 636 characters).

A game sends a line every 50 ms while it knows the frame. With a body pose the figure takes those bones from it
(`link_figure_pose_body`): tools/link_figure.py writes which figure bone each palette entry moves (`PALM` in
link-figure.bin), the rotations go on the figure's own bind, and the bones the body's palette lacks (the Zonai forearm,
whose model has a palette of its own, and the hair) keep the animation's local transforms under them. Without one (an
older game, another version) the figure plays the animation as below. The figure (`ui/menu.cpp` `figure_animate`) plays that
animation; it keeps the speed-picked gait for the game's turning leans (`*_Curve*`) and ignores its pose and face
layers (`A_Pose_*`, `Face_*`, `Voice_*`), which the game blends over another animation and which lead the slot now and
then. Link's root bone carries the animation's own motion, which the game applies to the actor: the figure holds the
root where its curves start (`link_figure.c` `pose_worlds`) and adds only the turn the actor did not make
(`link_figure_root_yaw`). Knocked down, Link tumbles as a rag doll that no animation describes; while the game shows
its one-frame `Rolldown_*` reference the figure lies as the matching getting-up animation begins.

What Link wears is read live too (`game_player_armor`: the model parts listed at `[actor+0x168]+0x2e0`) and sent in
`LOOK` lines when it changes; another game version sends what its last save holds.

The room keeps a log (`tools/mp_server.py` `Room.event`): who joined and left, the group's challenges, a player's
figures going up between two `STATUS` lines (a shrine, a lightroot, a tower, Korok seeds, heart containers; the figures
come from the evaluated save, so these follow the game's saves) and what their Link's animation in `POS` lines shows
(`Nml_Die*` and `Swim_Die`: died; `WarpHeightIn`: fast travel; `Nml_Get*`, Link holding up what a chest gave: opened a
chest), and the items a player's game says they got for the first time (`ACT item`; a power when the actor is one of
`POWERS`: Ultrahand, Recall, Autobuild, the camera). Items show by the name the game gives them in the menu's language (English, Brazilian
Portuguese or Russian; `profile/item-names.tsv`, which the installer reads from the game's texts with
`tools/item_names.py`). A newer game words the kinds it knows in the menu's
language (`net_mp.c` `event_text`) and lists them, with friends' unlocks, on the Multiplayer tab's Log page
(`ui/menu.cpp` `mp_page_log`); the past events a newcomer gets show there without notices.

On 1.2.1 and 1.4.3 the game reads its bool flags while it runs (`runtime/game_flags.c`, found with the research probe
`runtime/gmd.c`). A global of the main module leads to the flag manager's bool table and its hash map (hash % capacity,
linear probing). Each flag is 24 bytes, with its value at byte 22. Flag names are MurmurHash3 (x86, 32 bits, seed 0)
of names such as `IsGet.<actor>`, set the first time Link gets that actor's item; the game hashes every actor of its
RomFS so (`game_flag_item`). A watcher thread keeps the changes for the room's thread, a reload's burst of hundreds as
one mark. `TOTK_FLAG_LOG=1` logs every change, the other value tables' too, to `<profile>/flag-log.tsv`.

Players follow the story together without sharing it: each keeps their own save, and the room shows where each
stands. The game's quests are listed in its RomFS (`RSDB/Challenge`, the quest table, with each quest's steps; titles
in `ChallengeMsg/Info_<quest>.msbt`), which the installer turns into `profile/quests.tsv` (`tools/item_names.py
--quests`). A quest's progress is the enum flag `Step_<quest>` (the manager's enum table, 56-byte entries, the value at
+28: the hash of the step's name): NotReady, Ready (offered, not taken), its steps, Complete. Once a second the game
reads them all; a quest leaving NotReady or Ready is begun, a step further moved on, Complete done (`ACT quest`, the
Log), and its whole list goes in `QUESTS` lines for the Quests page, where each player has a column (`ui/menu.cpp`
`mp_page_quests`): the quests in three sections (the main story, side quests, the rest), each with a bar per player
in their colour and the adventure log's text at this game's step, or at the furthest friend's (`profile/quest-steps.tsv`,
the text the game's log shows at each step).

Combat groundwork (1.4.3, `runtime/frame_rate.c`): Link's life is a count of quarter hearts at `[actor+0x600]+0x248`,
`+0x298`, found by making an enemy hit him (`runtime/actor_spawn.c`, `TOTK_SPAWN=<actor>@<seconds>`, which asks the
game's `ActorMgr::requestCreateActorAsync` for an actor in front of him) while `anim_probe.c` (`TOTK_ANIM_PROBE=life`)
kept the words that followed the GameData flag `PlayerStatus.Life`. That flag only mirrors the life: the game writes it
as the life changes and never reads it back. `game_player_life_set` writes the life itself, and the hearts follow
(`TOTK_LIFE_SET` tests it).

Enable `mp_duel` on both clients to spar. It is off by default, and a `DUEL` line tells the room when a player opts in.
On 1.2.1, the practice duel uses three separate hearts per player. When one player's duel hearts reach zero, the room
announces the winner and refills the defeated player's duel hearts after 1.2 seconds. Story health and saves are
independent of those duel hearts.

A strike begins when the friend's animation in
their `POS` lines is an attack (`Sword_Attack`, `Lsword_Attack`, `Spear_Attack`, `Sword_Blunt_Attack`; a charged one
twice, from the air half again); 150 ms on it hits when they stand within reach (1.9 m for a sword, 2.4 m for a
two-handed one, 2.8 m for a spear), at most 2 m above or below, facing Link. Link's raised shield (a `*_Guard*` layer
of his animation, `frame_rate.c` `game_player_anim_layers`) toward the friend stops it (`ACT block`). On 1.4.3, a hit goes
through the game's own damage step (`runtime/hit_hook.c`, the patch set `hithook`): Link's damage step
(main+0x2f9910) gathers the attacks that touched him into a hit list and hands it to main+0x315dd4, which turns each
record into damage, the reaction animation and the knock-back; the patch replaces that call with a host function that
adds a record built like an enemy's (a Chuchu's, read with `TOTK_ANIM_PROBE=lifewatch`, which watches the life word
with the debug registers) for the strike's quarter hearts and direction, then makes the call. No attacker object is
needed. The step runs for every actor of the player's kind on job threads at once, so the record goes in only on the
call for Link (`x19`). A strike that would take the last quarter leaves one, the life comes back full 1.2 s later and
the room is told the friend won (`ACT duel`): nobody really dies. `TOTK_HIT_TEST=<seconds>` strikes Link from 1.5 m at
those world times.

What Link carries is sent too (`runtime/game_gear.c`, the `POS` line's gear field): the weapon, shield and bow he
has equipped (the GameData pouch: `Pouch.<Weapon|Shield|Bow>.EquipIndex` is the slot in use, an int array, and
`Pouch.<kind>.Content.Name` its actor, a String64 array; `game_flags.c` reads both tables), and the arrow while a
layer of his animation is `Bow_Attack_Charge`. Each item is an actor whose model object (its name at `+0x90`, the
model file's, which the actor's pack's ModelInfo gives: `Weapon_Sword_168`, the Wooden Stick, shows
`Weapon_Sword_103`) has a skinning palette at `[+0x4b0]+0x8` on 1.2.1 and `[+0x458]+0x8` on 1.4.3. It holds the
item's pose for this frame, in the hand or on the back. A background search finds the object by its name in the heap
and keeps it while it matches. The search runs only while someone else is in the room, pauses between
stretches of memory, waits twice as long after each search that finds nothing (up to a minute), and compares places
modulo the 10 m grid the game draws each model about (an item's render origin can be a cell away from the body's); a
search that ran again and again for that reason cost 0.5.0 a third of its frame rate in a room. `TOTK_MP_GEAR=0` turns
the gear off, `ab` in the B blocks of `TOTK_AB`; `TOTK_FIGURE_GEAR=0` draws figures without it. The palette's entries go in the field relative to the bone the item
hangs from (the right or left wrist or the upper back, whichever is nearest), so the figure's own bone carries it: a
bow's string bends by its own entries. `profile/link-armor.bin` holds the weapons' models too (the installer's
`link_figure` step).

The ping over the friends' list is the round trip of a `PING` (every 2 s) to its `PONG`.

## Shared enemy health preview

The private 1.2.1 test build can opt in with `TOTK_MP_WORLD=1` and a compatible room server. The room binds enemy life by
map instance and accepts each damage event once per connection. Hits that arrive during binding are queued in the same
order. Each client applies the room's health target through native Life, so native death reactions and associated
events can run in each game. Colgera registers its weak
points under the dungeon actor's map identity, with separate records for each phase. The game derives boss damage and
defeat from those weak points.

The preview covers placed field enemies with native Life components, Colgera's vulnerable parts, and native health for
Mucktorok, Marbled Gohma, and Queen Gibdo. In those three fights, room damage is delivered while the local game shows
its native boss health bar. A returning player reaches the native midpoint before the room applies damage below half.
The room keeps enemy health for up to two minutes after everyone disconnects. Temple locks can also be saved across server restarts as described under Temple progress.

For the private field movement test, enable `TOTK_MP_WORLD_FIELD=1` alongside shared health on both clients. The first
compatible player on the server's computer is preferred as the world host. Set `--world-host "Player name"` when
starting the room to designate a particular host. A guest can temporarily drive a loaded enemy before the host arrives.
When the host loads that enemy and applies its current transform, the guest starts following the host. Both players can
damage the same enemy. Another player can take over if the owner unloads the enemy, disconnects, or stops sending
poses. A follower restores its local AI and original physics mode when updates expire.

Field enemies now play their position, rotation and animation on a shared 90 ms playback delay. In a two-player
`--host-authority` room, the server can move a field enemy's AI to the nearer player between attacks. The client taking
over must already have applied that enemy's current stream. The designated host continues to control enemy health.
The simulator reads the main combat target from the game's Target component. Each observer resolves a player target
to its local Link or the other player's native actor when available. The packet also carries the observed target
position for clients that can represent it only as a point. This applies to the four standard ranks of Bokoblins,
Boss Bokoblins, Moblins, Horriblins and Lizalfos.

The Colgera preview sends the boss and nine part poses together. The follower applies them when its native encounter
reaches the same phase and has its native boss HUD open. The current owner action selects fly, rush, or spread-shot
requests in the game's scheduler. The client waits for the native HUD after a phase cutscene and replays weak-point
breaks in sequence. Hazards, collision, and shared campaign progress still need verification before release.
Queen Gibdo's Lightning Temple root uses the same phase gate and ownership transfer. Attack timing and hazards need
their own synchronization.

| Sender | Message | Fields |
| --- | --- | --- |
| Game | `WCLAIM` | Instance key, with `colgera` or `queen-gibdo` for the corresponding loaded encounter |
| Game | `WKEEP` | Instance key of a live follower. Optional ownership epoch and applied revision confirm that the arriving host applied the current pose. |
| Game | `WRELEASE` | Instance key |
| Room | `WROLE` | Instance key, ownership epoch, owner flag |
| Owner | `WPOSE` | Instance key, ownership epoch, 3 position values and 9 rotation values, optional animation and frame |
| Room | `WPOSE` | Instance key, ownership epoch, revision, transform, optional animation and frame |
| Game | `WFOCUS_ENABLE` | `focus1` after the room confirms `field1`. The room acknowledges with `WORLD focus1`. |
| Owner | `WFOCUS` | Instance key, epoch, transform, animation, frame, target identity, observed target position |
| Room | `WFOCUS` | Instance key, epoch, revision, transform, animation, frame, recipient-relative target identity and observed position |
| Owner | `WBOSS` | Instance key, ownership epoch, native phase, action, boss and part transforms |
| Room | `WBOSS` | Instance key, ownership epoch, revision, native phase, action, boss and part transforms |

Clients offer `field1` after `life1` in `HELLO`. The room confirms it with `WORLD field1`. The room accepts transforms
from the current owner and the follower checks the epoch and revision before applying them.

### Teammate recovery preview

In a 1.2.1 preview room, enable `TOTK_MP_REVIVE=1` and `TOTK_MP_WORLD=1` on both clients. A lethal hit leaves Link
downed for 20 seconds when a teammate in the room can help. The teammate gets a revive prompt within 3 m and holds A
for one second. The room confirms who can apply the revive. Link recovers up to three hearts on the same native actor
and gets three seconds to move away. An expired window takes Link to the normal Game Over screen.

### Temple progress preview

With `TOTK_MP_CAMPAIGN=1` and `TOTK_MP_WORLD=1` on both clients, the room merges Wind, Fire, Water, and Lightning Temple locks separately.
A player receives the locks when the corresponding temple is loaded and the quest is at the lock or terminal step.
The native temple uses the shared locks to open the boss route. Water and Lightning also update their terminal
counters. Each player uses their own native story prompts. Incoming lock changes wait while a local dialog or event fade is open.

In a room started with `--host-authority` and `--world-host`, the host establishes each temple's progress. After a guest's first observation in that temple, new terminal completions can advance the room while its host is present. Giving the server an explicit `--state` file saves those locks for the room name and configured host across restarts. With the default state path, temple locks expire after the room has been empty for two minutes.

### Ultrahand attachments in the 1.2.1 preview

Clients supporting placed props and fixed joints can share attachments between identifiable map placements. The room records both attachment frames and the native body selected on each actor. This distinguishes a wheel's moving body from its chassis. On rejoin, the client waits for both local bodies before applying the joint. Detaching one pair leaves other pairs alone. Joint creation and removal use the game's physics routines.

In a designated host's room with an explicit `--state` file, settled placements and joint edits are checkpointed together. The room also checkpoints the last accepted placement when its owner leaves. A fresh session restores those placements at rest, then negotiates ownership with the clients that load them.

The adapter can close a fixed-joint loop when both endpoints have a complete body list and the two attachment frames agree in world space. Secondary body selection and closed loops have CPU regression coverage. A two-window test confirmed that the guest recreated a cart-to-wheel joint on the wheel's moving body. Grabbing the attached assembly again can fail. Autobuild creations without a stable placement identity remain outside this implementation.

Friends show on the game's own minimap and in the world (`runtime/ui/menu.cpp` `radar_draw`, setting `mp_radar`).
The overlay takes the game's camera from the G-buffer pass (`runtime/vk_exec_draw.c` `cam_take`: the 2368-byte block
at vertex uniform 1, whose layout MacNativeGames documents) and projects world positions on the window
(`runtime/gfx_present.c` `gfx_world_to_screen`). In the world a friend is a see-through Link-like figure of our own drawing
(`draw_figure`) with name and distance (`world_tags`); behind the scene it fades to a faint outline and keeps its name.
The depth test (`runtime/vk_occl.c`) copies the G-buffer depth under three points of each figure (feet, chest, head)
once that pass is done, reads it back when the submission completes, and compares the scene's distance with the
friend's; it runs only while friends are drawn (`TOTK_SPEED_PROBE=1` logs it, with the player's own chest as a check); on the minimap (`minimap_dots`) a dot with their initial, hollow with an arrow when in another layer, and
markers are diamonds. The minimap turns with the camera and shows about 1 m per pixel of a 1440-row picture, its centre
0.1819 and 0.1667 picture heights from the right and bottom edges (measured by walking a known distance on 1.4.3). A
list at the top right gives each friend's distance and layer. The layer comes from the height (`mp_layer`:
sky over 900 m, depths under -200 m). The mark key (`mp_mark_key`, G) sends a `MARK`; each player has one, for 15
minutes. The player cards show each friend's layer and distance. Two multiplayer achievements count meetings (within
30 m in the same layer) and markers.

The host shares the clock across locations on 1.2.1. Two clients that support climate-aware weather
also share outdoor weather within 200 m in the same climate and world layer. Elsewhere the guest's
world manager selects the local weather.

## Figures

On 1.2.1, remote avatars use the overlay. It draws Link and carried equipment with colors sampled from
the models' material textures and a ground shadow. On 1.4.3, the G-buffer renderer is the default. Both paths use the same room position
and pose data.

The G-buffer renderer draws each friend as a textured, animated Link. The game's lighting, shadows and fog apply to
these figures (`runtime/vk_figure.c`, `docs/maxwell.md` section 9). Both renderers use `profile/link-figure.bin`, built
at install time from the player's own RomFS
(`installer/steps.py` `link_figure`, `tools/link_figure.py`): the parts' `.bfres.mc` models through McSharp's
MeshCodec decoder (the release's `bin/mcsharp`), the textures from TexToGo, and the curves of all 1560 of Link's
skeletal animations (`Player_Animation`, about 35 MB), which the runtime evaluates at the frame it shows. Without it
friends show as outlines.

Their sounds come from the game too: `profile/link-sounds.bin` (`installer/steps.py` `link_sounds`,
`tools/link_sounds.py`) holds Link's footsteps on grass, soil and stone, jumps and landings, sword swings, drawing and
sheathing, climbing, swimming, the paraglider, the roll and his 337 voice clips, decoded from the RomFS's BARS files
(DSP ADPCM). `ui/menu.cpp` `figure_sounds` plays a step when a figure's ankle comes down to the ground (it rests at
0.12 m in every gait), the other sounds as their animations start, and each voice clip the friend's game names, from
the friend's side and quieter with the distance (silent beyond 50 m); `runtime/friend_sfx.c` mixes them over the
game's output.
