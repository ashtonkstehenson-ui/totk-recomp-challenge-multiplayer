// Room-owned health for native 1.2.1 actors. A hit is proposed when the game is about to subtract damage.
// The room orders hits and returns a health target. Each game subtracts the difference through Life::preCalc.
// Colgera's weak points drive its native health, phase switch and defeat. Its parent health is never written here.
#include <inttypes.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cfg.h"
#include "host.h"
#include "input.h"
#include "mp_revive.h"
#include "mp_cart.h"
#include "mp_world.h"
#include "mp_world_field.h"
#include "platform/platform.h"

enum { TARGETS = 256, SENDS = 1024, NODES = 8192, MAX_HP = 100000, SCAN_MS = 200, EXPIRE_MS = 1000,
       CORE_SETTLE_MS = 2400, CORE_INTERVAL_MS = 900, CORE_WAIT_MS = 4500, MIDPOINT_SETTLE_MS = 1000,
       FIELD_RADIUS = 110, LIFE_RADIUS = 200 };
enum { ACTOR_ID = 0x10, ACTOR_NAME = 0x18, ACTOR_STATE = 0x24, ACTOR_COMPONENTS = 0x228, ACTOR_POS = 0x2b4,
       ACTOR_PLACEMENT = 0x370, LIFE_PART = 0x2f8, LIFE_OWNER = 24, LIFE_EXT = 424, LIFE_CONDITION = 4656,
       LIFE_CURRENT = 6192, LIFE_MAX = 6200 };

typedef struct {
    uint64_t instance;
    unsigned phase, part;
} LifeKey;

typedef struct {
    uint64_t actor, life;
    uint32_t generation, kind;
    int hp, max, requires_hud, field_movement;
} NativeLife;

typedef struct {
    NativeLife native;
    LifeKey key;
    uint64_t seen, midpoint_at;
    unsigned revision;
    int wanted, active;
} Target;

typedef struct {
    LifeKey key;
    uint32_t kind, sequence;
    int health, maximum, damage;
} Send;

static PlatMutex world_lock = PLAT_MUTEX_INIT;
static Target targets[TARGETS];
static Send sends[SENDS];
static unsigned first, sending;
static uint32_t sequence;
static uint64_t scan_at, life_filter;
static int ready;
static int hook_ready;

static struct {
    uint64_t instance, phase_at, core_at;
    NativeLife boss;
    int core_hp, active;
    unsigned phase;
    uint32_t part_generation[9];
} wind;

static int read_at(uint64_t address, void *out, size_t size) { return address && plat_mem_read(address, out, size); }

static uint64_t pointer(uint64_t address) {
    uint64_t value = 0;
    return read_at(address, &value, sizeof value) ? value : 0;
}

static uint32_t word(uint64_t address) {
    uint32_t value = 0;
    return read_at(address, &value, sizeof value) ? value : 0;
}

static uint32_t kind_hash(const char *name) {
    uint32_t hash = 2166136261u;
    for (; *name; name++) hash = (hash ^ (uint8_t)*name) * 16777619u;
    return hash;
}

static int key_equal(LifeKey a, LifeKey b) { return a.instance == b.instance && a.phase == b.phase && a.part == b.part; }

static void print_key(char text[24], LifeKey key) {
    if (key.phase) snprintf(text, 24, "%016" PRIx64 "-%u%u", key.instance, key.phase, key.part);
    else snprintf(text, 24, "%016" PRIx64, key.instance);
}

static int parse_key(LifeKey *key, const char *text) {
    size_t n = strlen(text);
    if (n != 16 && n != 19) return 0;
    for (size_t i = 0; i < 16; i++)
        if (!((text[i] >= '0' && text[i] <= '9') || (text[i] >= 'a' && text[i] <= 'f'))) return 0;
    *key = (LifeKey){strtoull(text, NULL, 16), 0, 0};
    if (n == 19) {
        if (text[16] != '-' || text[17] < '1' || text[17] > '2' || text[18] < '1' || text[18] > '9') return 0;
        key->phase = (unsigned)(text[17] - '0'), key->part = (unsigned)(text[18] - '0');
    }
    return key->instance && key->instance != UINT64_MAX;
}

static int parse_word(const char *text, int base, unsigned *out) {
    if (!((*text >= '0' && *text <= '9') || (base == 16 && *text >= 'a' && *text <= 'f'))) return 0;
    char *end;
    unsigned long long value = strtoull(text, &end, base);
    if (*end || value > UINT32_MAX) return 0;
    *out = (unsigned)value;
    return 1;
}

static uint64_t filter_bit(uint64_t life) { return 1ull << (((life >> 3) ^ (life >> 13) ^ (life >> 21)) & 63); }

static int enqueue(Send message) {
    if (sending == SENDS) return 0;
    sends[(first + sending) % SENDS] = message;
    sending++;
    return 1;
}

static Target *find_target(LifeKey key) {
    for (unsigned i = 0; i < TARGETS; i++)
        if (key_equal(targets[i].key, key)) return &targets[i];
    return NULL;
}

static void bind_target(LifeKey key, NativeLife native, int active, uint64_t now) {
    Target *target = find_target(key);
    if (!target) {
        for (unsigned i = 0; i < TARGETS; i++) {
            if (targets[i].key.instance && now - targets[i].seen <= EXPIRE_MS) continue;
            target = &targets[i];
            if (!enqueue((Send){.key = key, .kind = native.kind, .health = native.hp, .maximum = native.max})) return;
            *target = (Target){.key = key};
            break;
        }
    }
    if (!target) return;
    if (target->native.kind && (target->native.kind != native.kind || target->native.max != native.max)) return;
    if (target->native.generation != native.generation) target->midpoint_at = 0;
    target->native = native;
    target->seen = now;
    target->active = active;
    if (native.field_movement && target->revision)
        mp_field_seen(key.instance, native.actor, native.generation, native.hp > 0, now);
    if (!key.phase && target->revision && key.instance == 0x8c2e82a7d12f2460ull &&
        native.kind == kind_hash("Enemy_DungeonBoss_Gerudo")) {
        unsigned phase = native.hp > native.max / 2 ? 1 : 2;
        mp_field_boss_seen(key.instance, MP_BOSS_QUEEN_GIBDO, (MpFieldActor){native.actor, native.generation}, phase,
                            NULL, active && native.hp > 0, now);
    }
}

static int read_life(NativeLife *out, uint64_t actor, const char *name) {
    uint64_t components = pointer(actor + ACTOR_COMPONENTS);
    uint64_t life = components ? pointer(components + LIFE_PART) : 0;
    if (!life || pointer(life + LIFE_OWNER) != actor) return 0;
    uint64_t cell = pointer(life + LIFE_CURRENT), cap = pointer(life + LIFE_MAX);
    uint32_t hp = 0, max = 0;
    if (!cell || !cap || !read_at(cell + 8, &hp, sizeof hp) || !read_at(cap + 8, &max, sizeof max) ||
        !max || max > MAX_HP || hp > max) return 0;
    *out = (NativeLife){.actor = actor, .life = life, .generation = word(actor + ACTOR_ID), .kind = kind_hash(name),
                        .hp = (int)hp, .max = (int)max};
    return 1;
}

static int part_type(const char *name) {
    if (!strcmp(name, "Obj_ThinFilmBoard_WeakPoint_DungeonBoss_Rito")) return 0;
    if (!strcmp(name, "Obj_ThinFilmBoard_WeakPoint_UpCover_DungeonBoss_Rito")) return 1;
    if (!strcmp(name, "Obj_ThinFilmBoard_WeakPoint_DownCover_DungeonBoss_Rito")) return 2;
    return -1;
}

static int direct_boss_type(const char *name) {
    return !strcmp(name, "Enemy_DungeonBoss_Zora") || !strcmp(name, "Enemy_DungeonBoss_Goron") ||
           !strcmp(name, "Enemy_DungeonBoss_Gerudo");
}

static int field_movement_type(const char *name) {
    static const char *const families[] = {
        "Enemy_Bokoblin_Boss_", "Enemy_Bokoblin_", "Enemy_Moriblin_", "Enemy_Horablin_", "Enemy_Lizalfos_"
    };
    for (unsigned i = 0; i < sizeof families / sizeof families[0]; i++) {
        size_t length = strlen(families[i]);
        if (strncmp(name, families[i], length)) continue;
        const char *rank = name + length;
        return !strcmp(rank, "Junior") || !strcmp(rank, "Middle") || !strcmp(rank, "Senior") || !strcmp(rank, "Dark");
    }
    return 0;
}

static int by_generation(const void *a, const void *b) {
    uint32_t x = ((const NativeLife *)a)->generation, y = ((const NativeLife *)b)->generation;
    return (x > y) - (x < y);
}

static void bind_wind(NativeLife boss, uint64_t instance, NativeLife parts[3][3], const unsigned count[3],
                      int active, uint64_t now) {
    unsigned phase = boss.hp > boss.max / 2 ? 1 : 2;
    if (wind.boss.generation != boss.generation || wind.instance != instance) memset(&wind, 0, sizeof wind);
    wind.boss = boss;
    if (wind.phase != phase) {
        // The game renews the same parts after the phase cutscene. Retire the old bindings before they can apply.
        for (unsigned i = 0; i < TARGETS; i++)
            if (targets[i].key.instance == instance && targets[i].key.phase != phase)
                targets[i].native.life = 0, targets[i].seen = 0;
        if (count[0] != 3 || count[1] != 3 || count[2] != 3) return;
        for (unsigned type = 0; type < 3; type++) {
            qsort(parts[type], 3, sizeof parts[type][0], by_generation);
            for (unsigned i = 0; i < 3; i++)
                if (!parts[type][i].hp) return;
        }
        wind.instance = instance, wind.phase = phase;
        wind.phase_at = 0;
        wind.core_hp = 0;
        for (unsigned type = 0; type < 3; type++)
            for (unsigned i = 0; i < 3; i++) wind.part_generation[type * 3 + i] = parts[type][i].generation;
        rt_log("world: Colgera phase %u parts bound at %016" PRIx64 " (%d/%d)", phase, instance, boss.hp, boss.max);
    }
    wind.active = active;
    if (active && !wind.phase_at) wind.phase_at = now;
    MpFieldActor field_parts[MP_BOSS_PARTS] = {0};
    for (unsigned type = 0; type < 3; type++) {
        if (count[type] > 3) continue;
        for (unsigned i = 0; i < count[type]; i++) {
            NativeLife part = parts[type][i];
            for (unsigned j = type * 3; j < (type + 1) * 3; j++) {
                if (wind.part_generation[j] == part.generation) {
                    bind_target((LifeKey){instance, phase, j + 1}, part, active, now);
                    if (part.hp) field_parts[j] = (MpFieldActor){part.actor, part.generation};
                    break;
                }
            }
        }
    }
    mp_field_boss_seen(instance, MP_BOSS_COLGERA, (MpFieldActor){boss.actor, boss.generation}, phase,
                        field_parts, active, now);
}

void mp_world_poll(uint64_t now) {
    if (!__atomic_load_n(&ready, __ATOMIC_ACQUIRE) || now < scan_at) return;
    scan_at = now + SCAN_MS;
    float me[3];
    if (!game_player_pos(me)) {
        mp_revive_seen(0, 0, 0, 0, 0, NULL, now);
        mp_field_player_active(0);
        return;
    }
    NativeLife local = {0};
    uint64_t actor = game_player_actor();
    if (actor && word(actor + ACTOR_STATE) == 4) read_life(&local, actor, "Player");
    mp_revive_seen(local.life, local.actor, local.generation, local.hp, local.max, me, now);
    mp_field_player_active(local.hp > 0);
    const uint64_t manager = pointer(0x7004722268ull);
    const uint64_t table = manager ? pointer(manager + 0x2d0) : 0;
    if (!table) return;
    struct { LifeKey key; NativeLife life; } placed[TARGETS];
    NativeLife parts[3][3] = {0}, boss = {0};
    MpFieldActor peer = {0};
    unsigned peer_count = 0;
    unsigned count[3] = {0}, nplaced = 0;
    uint64_t boss_instance = 0;
    unsigned visited = 0;
    int direct_boss_loaded = 0;
    for (unsigned i = 0; i < 32 && visited < NODES; i++) {
        uint64_t head = table + i * 0x18;
        uint64_t node = pointer(head);
        for (; node && node != head && visited < NODES; visited++) {
            uint64_t actor = pointer(node + 0x10), next = pointer(node);
            if (node == next) break;
            node = next;
            if (!actor || word(actor + ACTOR_STATE) != 4) continue;
            char name[72] = {0};
            if (!read_at(pointer(actor + ACTOR_NAME), name, sizeof name - 1)) continue;
            if (!strcmp(name, "CoopLinkProbe")) {
                if (peer.actor != actor) {
                    peer = (MpFieldActor){actor, word(actor + ACTOR_ID)};
                    peer_count++;
                }
                continue;
            }
            if (mp_cart_kind(name)) {
                uint64_t placement = pointer(actor + ACTOR_PLACEMENT);
                float pos[3];
                if (placement && read_at(actor + ACTOR_POS, pos, sizeof pos)) {
                    float x=pos[0]-me[0], y=pos[1]-me[1], z=pos[2]-me[2];
                    if (x*x + y*y + z*z < FIELD_RADIUS * FIELD_RADIUS)
                        mp_cart_seen(pointer(placement + 0x88), (MpFieldActor){actor, word(actor + ACTOR_ID)}, name, now);
                }
                continue;
            }
            int type = part_type(name);
            int colgera = !strcmp(name, "Enemy_DungeonBoss_Rito");
            int direct_boss = direct_boss_type(name);
            if (type < 0 && !colgera && !direct_boss &&
                (strncmp(name, "Enemy_", 6) || !strncmp(name, "Enemy_DungeonBoss_", 18))) continue;
            NativeLife life;
            if (!read_life(&life, actor, name)) continue;
            if (type >= 0) {
                if (count[type] > 3) continue;
                int duplicate = 0;
                for (unsigned j = 0; j < count[type]; j++) duplicate |= parts[type][j].actor == actor;
                if (!duplicate) {
                    if (count[type] < 3) parts[type][count[type]] = life;
                    count[type]++;
                }
                continue;
            }
            uint64_t place = pointer(actor + ACTOR_PLACEMENT), key = place ? pointer(place + 0x88) : 0;
            if (!key || key == UINT64_MAX) continue;
            if (colgera) {
                if (!boss.actor || boss.actor == actor) boss = life, boss_instance = key;
                else boss_instance = 0;
                continue;
            }
            float pos[3];
            if (nplaced == TARGETS || !read_at(actor + ACTOR_POS, pos, sizeof pos)) continue;
            float x = pos[0] - me[0], y = pos[1] - me[1], z = pos[2] - me[2];
            float distance = x*x + y*y + z*z;
            if (!(distance < LIFE_RADIUS * LIFE_RADIUS)) continue;
            life.requires_hud = direct_boss;
            life.field_movement = distance < FIELD_RADIUS * FIELD_RADIUS && field_movement_type(name);
            direct_boss_loaded |= direct_boss;
            placed[nplaced].key = (LifeKey){key, 0, 0};
            placed[nplaced++].life = life;
        }
    }
    const int battle = ((boss_instance && boss.hp) || direct_boss_loaded) && menu_ui_open("BossLife_00");
    mp_field_peer_seen(peer_count == 1 ? peer : (MpFieldActor){0});
    plat_mutex_lock(&world_lock);
    for (unsigned i = 0; i < nplaced; i++)
        bind_target(placed[i].key, placed[i].life, !placed[i].life.requires_hud || battle, now);
    wind.active = 0;
    if (boss_instance && boss.hp) bind_wind(boss, boss_instance, parts, count, battle, now);
    uint64_t filter = 0;
    for (unsigned i = 0; i < TARGETS; i++)
        if (targets[i].native.life && now - targets[i].seen <= EXPIRE_MS) filter |= filter_bit(targets[i].native.life);
    __atomic_store_n(&life_filter, filter, __ATOMIC_RELEASE);
    plat_mutex_unlock(&world_lock);
}

const char *mp_world_capability(void) {
    const char *value = rt_game_version == 121 ? cfg_get("TOTK_MP_WORLD") : NULL;
    return hook_ready && value && !strcmp(value, "1") ? "life1" : "";
}

void mp_world_message(int count, char *const *fields) {
    if (!*mp_world_capability()) return;
    if (count == 2 && !strcmp(fields[0], "WORLD") && !strcmp(fields[1], "life1")) {
        __atomic_store_n(&ready, 1, __ATOMIC_RELEASE);
        rt_log("world: room accepted enemy health synchronization");
        return;
    }
    LifeKey key;
    if (count != 6 || strcmp(fields[0], "WLIFE") || !parse_key(&key, fields[1])) return;
    unsigned kind, revision, hp, cap;
    if (!parse_word(fields[2], 16, &kind) || !parse_word(fields[3], 10, &revision) ||
        !parse_word(fields[4], 10, &hp) || !parse_word(fields[5], 10, &cap)) return;
    plat_mutex_lock(&world_lock);
    Target *target = find_target(key);
    if (target && kind == target->native.kind && cap == (unsigned)target->native.max && hp <= cap && revision > target->revision) {
        target->revision = revision;
        target->wanted = (int)hp;
    }
    plat_mutex_unlock(&world_lock);
}

void mp_world_closed(void) {
    __atomic_store_n(&ready, 0, __ATOMIC_RELEASE);
    plat_mutex_lock(&world_lock);
    __atomic_store_n(&life_filter, 0, __ATOMIC_RELEASE);
    memset(targets, 0, sizeof targets);
    memset(&wind, 0, sizeof wind);
    first = sending = sequence = 0;
    scan_at = 0;
    plat_mutex_unlock(&world_lock);
}

int mp_world_next(char out[128]) {
    plat_mutex_lock(&world_lock);
    if (!sending) {
        plat_mutex_unlock(&world_lock);
        return 0;
    }
    Send send = sends[first];
    first = (first + 1) % SENDS;
    sending--;
    plat_mutex_unlock(&world_lock);
    char key[24];
    print_key(key, send.key);
    if (send.damage)
        snprintf(out, 128, "WDAMAGE\t%s\t%" PRIu32 "\t%d\n", key, send.sequence, send.damage);
    else
        snprintf(out, 128, "WBIND\t%s\t%08" PRIx32 "\t%d\t%d\n", key, send.kind, send.health, send.maximum);
    return 1;
}

// Colgera consumes one weak-point break per native Life update. Wait for its HP to reflect
// the break before replaying the next one from the room, especially when a client joins in phase two.
static int permit_break(LifeKey key, uint64_t now) {
    if (!key.phase) return 1;
    if (!wind.active || key.instance != wind.instance || key.phase != wind.phase ||
        now - wind.phase_at < CORE_SETTLE_MS ||
        pointer(wind.boss.life + LIFE_OWNER) != wind.boss.actor ||
        word(wind.boss.actor + ACTOR_ID) != wind.boss.generation) return 0;
    if (key.part > 3) return 1;
    uint64_t cell = pointer(wind.boss.life + LIFE_CURRENT);
    int hp = cell ? (int)word(cell + 8) : 0;
    if (hp <= 0 || hp > wind.boss.max) return 0;
    if (wind.core_hp && (now - wind.core_at < CORE_INTERVAL_MS ||
                         (hp >= wind.core_hp && now - wind.core_at < CORE_WAIT_MS))) return 0;
    wind.core_at = now;
    wind.core_hp = hp;
    return 1;
}

static int room_damage(Target *target, int hp, uint64_t now) {
    if (target->wanted >= hp || !target->active || !permit_break(target->key, now)) return 0;
    if (target->native.requires_hud) {
        int midpoint = target->native.max / 2;
        // Give the native encounter time to open its midpoint event before applying lower room health.
        if (hp > midpoint && target->wanted <= midpoint) {
            target->midpoint_at = now;
            return hp - midpoint;
        }
        if (target->midpoint_at && now - target->midpoint_at < MIDPOINT_SETTLE_MS) return 0;
    }
    return hp - target->wanted;
}

void mp_world_life_step(uint64_t life) {
    if (!(__atomic_load_n(&life_filter, __ATOMIC_ACQUIRE) & filter_bit(life))) return;
    plat_mutex_lock(&world_lock);
    Target *target = NULL;
    uint64_t now = plat_now_ms();
    for (unsigned i = 0; i < TARGETS; i++) {
        if (targets[i].native.life == life && now - targets[i].seen <= EXPIRE_MS) {
            target = &targets[i];
            break;
        }
    }
    if (target && pointer(life + LIFE_OWNER) == target->native.actor &&
        word(target->native.actor + ACTOR_ID) == target->native.generation) {
        uint64_t cell = pointer(life + LIFE_CURRENT);
        int32_t hp = cell ? (int32_t)word(cell + 8) : -1;
        if (hp > 0 && hp <= target->native.max) {
            int32_t *external = (int32_t *)(uintptr_t)(life + LIFE_EXT);
            int32_t *condition = (int32_t *)(uintptr_t)(life + LIFE_CONDITION);
            int32_t ext = __atomic_load_n(external, __ATOMIC_RELAXED), cond = __atomic_load_n(condition, __ATOMIC_RELAXED);
            int64_t amount = (ext > 0 ? (int64_t)ext : 0) + (cond > 0 ? (int64_t)cond : 0);
            if (amount > target->native.max) amount = target->native.max;
            // WBIND is already queued. A hit can land while its first room revision is in flight.
            int queued = amount && enqueue((Send){.key = target->key, .sequence = sequence + 1, .damage = (int)amount});
            if (queued) {
                sequence++;
                if (!target->revision) {
                    char key[24];
                    print_key(key, target->key);
                    rt_log("world: queued damage for %s before room confirmation", key);
                }
            }
            if (target->revision && (!amount || queued)) {
                int delta = room_damage(target, hp, now);
                __atomic_store_n(external, delta, __ATOMIC_RELAXED);
                __atomic_store_n(condition, 0, __ATOMIC_RELAXED);
                if (delta > 0) {
                    char key[24];
                    print_key(key, target->key);
                    rt_log("world: native health %s %d->%d/%d (room revision %u)", key, hp, hp - delta,
                           target->native.max, target->revision);
                }
            } else if (queued && (!target->active || !permit_break(target->key, now))) {
                __atomic_store_n(external, 0, __ATOMIC_RELAXED);
                __atomic_store_n(condition, 0, __ATOMIC_RELAXED);
            }
        }
    }
    plat_mutex_unlock(&world_lock);
}

static void world_life_hook(Cpu *c) {
    uint64_t life = c->x[11];
    mp_revive_life_step(life);
    mp_world_life_step(life);
    memcpy(&c->x[11], (const void *)(uintptr_t)(life + LIFE_CURRENT), sizeof c->x[11]);
}

void mp_world_init(void) {
    if (rt_game_version != 121) return;
    int patch = rt_patch_set("world_life");
    uint8_t *page = rt_patch_page();
    if (patch >= 0 && page) {
        rt_register_host((uint64_t)(uintptr_t)(page + 0xf40), world_life_hook);
        hook_ready = rt_patch_enabled(patch);
    }
#ifdef TOTK_WORLD_TRIAL
    // The private link-time probe runs the same adapter without changing the installed guest objects.
    hook_ready = 1;
#endif
}
