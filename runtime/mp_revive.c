#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cfg.h"
#include "host.h"
#include "mp_revive.h"
#include "platform/platform.h"

enum { PEERS = 4, DOWN_MS = 20000, HOLD_MS = 1000, PROTECT_MS = 3000, PEER_MS = 1250, NATIVE_MS = 750,
       SEND_MS = 240, EXPIRY_RETRY_MS = 2200 };
enum { LIFE_OWNER = 24, LIFE_EXT = 424, LIFE_CONDITION = 4656, LIFE_CURRENT = 6192 };
enum { OFF, UP, DOWN };

static PlatMutex revive_lock = PLAT_MUTEX_INIT;
static const char *const modes[] = {"off", "up", "down"};
static int ready, input_mode, confirm_consumed;
static uint64_t player_life, confirm_at;
static uint32_t serial;

static struct {
    uint64_t actor, life, seen, until, protected_until, expiry_at;
    uint32_t generation, nonce, grant;
    int hp, max, down_condition;
    float pos[3];
} player;

static struct {
    uint64_t at;
    uint32_t token;
    int state;
    float pos[3];
} peers[PEERS];

static uint64_t hold_at, attempt_at, status_at;
static uint32_t held_token;
static int status_mode;

static uint64_t pointer(uint64_t address) {
    uint64_t value = 0;
    return plat_mem_read(address, &value, sizeof value) ? value : 0;
}

static float distance2(const float a[3], const float b[3]) {
    float x = a[0] - b[0], y = a[1] - b[1], z = a[2] - b[2];
    return x*x + y*y + z*z;
}

static uint32_t integer(const char *text) {
    if (!*text || strspn(text, "0123456789") != strlen(text)) return 0;
    unsigned long long value = strtoull(text, NULL, 10);
    return value <= UINT32_MAX ? (uint32_t)value : 0;
}

static int parse_pos(float out[3], const char *text) {
    for (unsigned i = 0; i < 3; i++) {
        char *end;
        out[i] = strtof(text, &end);
        if (end == text || *end != (i < 2 ? ',' : 0) || !isfinite(out[i]) || fabsf(out[i]) > 10000.f)
            return 0;
        text = end + 1;
    }
    return 1;
}

const char *mp_revive_capability(void) {
    const char *value = rt_game_version == 121 ? cfg_get("TOTK_MP_REVIVE") : NULL;
    return value && !strcmp(value, "1") ? "revive1" : "";
}

void mp_revive_message(int count, char *const *fields) {
    if (!*mp_revive_capability()) return;
    if (count == 2 && !strcmp(fields[0], "WORLD") && !strcmp(fields[1], "revive1")) {
        __atomic_store_n(&ready, 1, __ATOMIC_RELEASE);
        rt_log("world: room accepted teammate revives");
        return;
    }
    if (!__atomic_load_n(&ready, __ATOMIC_ACQUIRE)) return;
    if (count == 2 && !strcmp(fields[0], "RGO")) {
        uint32_t nonce = integer(fields[1]);
        plat_mutex_lock(&revive_lock);
        if (nonce && nonce == player.nonce && plat_now_ms() < player.until) player.grant = nonce;
        plat_mutex_unlock(&revive_lock);
    }
    if (count != 5 || strcmp(fields[0], "RSTATE") || fields[1][0] < '0' || fields[1][0] >= '0' + PEERS ||
        fields[1][1]) return;
    unsigned slot = (unsigned)(fields[1][0] - '0');
    int mode = OFF;
    while (mode <= DOWN && strcmp(fields[2], modes[mode])) mode++;
    uint32_t token = integer(fields[3]);
    float pos[3];
    if (mode > DOWN || (mode == DOWN) != (token != 0) || !parse_pos(pos, fields[4])) return;
    plat_mutex_lock(&revive_lock);
    peers[slot].at = plat_now_ms();
    peers[slot].state = mode;
    peers[slot].token = token;
    memcpy(peers[slot].pos, pos, sizeof pos);
    plat_mutex_unlock(&revive_lock);
}

void mp_revive_seen(uint64_t life, uint64_t actor, uint32_t generation, int hp, int max,
                    const float pos[3], uint64_t now) {
    if (!__atomic_load_n(&ready, __ATOMIC_ACQUIRE)) return;
    plat_mutex_lock(&revive_lock);
    if (life != player.life || actor != player.actor || generation != player.generation || hp <= 0) {
        player.nonce = player.grant = 0;
        player.until = player.protected_until = player.expiry_at = 0;
        __atomic_store_n(&input_mode, OFF, __ATOMIC_RELEASE);
    }
    player.life = life;
    player.actor = actor;
    player.generation = generation;
    player.seen = now;
    player.hp = hp;
    player.max = max;
    if (pos) memcpy(player.pos, pos, sizeof player.pos);
    __atomic_store_n(&player_life, life, __ATOMIC_RELEASE);
    plat_mutex_unlock(&revive_lock);
}

static void pending_damage(uint64_t life, int32_t damage, int conditional) {
    __atomic_store_n((int32_t *)(uintptr_t)(life + LIFE_EXT), conditional ? 0 : damage, __ATOMIC_RELAXED);
    __atomic_store_n((int32_t *)(uintptr_t)(life + LIFE_CONDITION), conditional ? damage : 0, __ATOMIC_RELAXED);
}

static int can_be_helped(uint64_t now) {
    for (unsigned i = 0; i < PEERS; i++)
        if (peers[i].state == UP && now - peers[i].at <= PEER_MS && distance2(player.pos, peers[i].pos) <= 14.f*14.f)
            return 1;
    return 0;
}

void mp_revive_life_step(uint64_t life) {
    if (!life || life != __atomic_load_n(&player_life, __ATOMIC_ACQUIRE)) return;
    uint64_t now = plat_now_ms();
    plat_mutex_lock(&revive_lock);
    uint64_t current = pointer(life + LIFE_CURRENT);
    uint32_t generation;
    int32_t hp;
    if (life != player.life || now - player.seen > NATIVE_MS || pointer(life + LIFE_OWNER) != player.actor ||
        !plat_mem_read(player.actor + 0x10, &generation, sizeof generation) || generation != player.generation ||
        !current || !plat_mem_read(current + 8, &hp, sizeof hp) || hp <= 0 || hp > player.max || player.max > 200) {
        plat_mutex_unlock(&revive_lock);
        return;
    }
    if (player.nonce) {
        if (now >= player.until || player.grant == player.nonce) {
            if (now < player.until) {
                int32_t restored = player.max < 12 ? player.max : 12;
                pending_damage(life, 0, 0);
                __atomic_store_n((int32_t *)(uintptr_t)(current + 8), restored, __ATOMIC_RELAXED);
                player.hp = restored;
                player.protected_until = now + PROTECT_MS;
                rt_log("world: teammate revived Link to %d quarters", restored);
            } else {
                if (!player.expiry_at) {
                    player.expiry_at = now;
                    rt_log("world: Link's revive window expired");
                }
                // A native state such as a damage reaction can defer the last hit. Give Life time to consume it.
                if (now - player.expiry_at < EXPIRY_RETRY_MS) {
                    pending_damage(life, hp, player.down_condition);
                    plat_mutex_unlock(&revive_lock);
                    return;
                }
                rt_log("world: the native actor survived the expired revive window");
            }
            player.nonce = player.grant = 0;
            player.until = player.expiry_at = 0;
            __atomic_store_n(&input_mode, OFF, __ATOMIC_RELEASE);
        } else {
            pending_damage(life, 0, 0);
        }
    } else if (now < player.protected_until) {
        pending_damage(life, 0, 0);
    } else {
        int32_t ext = __atomic_load_n((int32_t *)(uintptr_t)(life + LIFE_EXT), __ATOMIC_RELAXED);
        int32_t cond = __atomic_load_n((int32_t *)(uintptr_t)(life + LIFE_CONDITION), __ATOMIC_RELAXED);
        int64_t damage = (ext > 0 ? (int64_t)ext : 0) + (cond > 0 ? (int64_t)cond : 0);
        if (damage >= hp && can_be_helped(now)) {
            pending_damage(life, hp - 1, 0);
            player.down_condition = cond >= hp && ext < hp;
            if (!++serial) ++serial;
            player.nonce = serial;
            player.until = now + DOWN_MS;
            __atomic_store_n(&input_mode, DOWN, __ATOMIC_RELEASE);
            rt_log("world: Link downed with a teammate nearby");
        }
    }
    plat_mutex_unlock(&revive_lock);
}

void mp_revive_input(uint64_t *buttons, int32_t *lx, int32_t *ly) {
    int mode = __atomic_load_n(&input_mode, __ATOMIC_ACQUIRE);
    int pressed = (*buttons & 1) != 0;
    if (!pressed) __atomic_store_n(&confirm_consumed, 0, __ATOMIC_RELAXED);
    if (mode == DOWN) {
        *buttons = 0;
        *lx = *ly = 0;
    } else if (mode == UP) {
        __atomic_store_n(&confirm_at, pressed ? plat_now_ms() : 0, __ATOMIC_RELEASE);
        __atomic_store_n(&confirm_consumed, pressed, __ATOMIC_RELAXED);
        *buttons &= ~1ull;
    } else if (__atomic_load_n(&confirm_consumed, __ATOMIC_RELAXED)) {
        *buttons &= ~1ull;
    }
}

static int help_slot(uint64_t now) {
    float closest = 3.f*3.f;
    int slot = -1;
    for (unsigned i = 0; i < PEERS; i++) {
        if (peers[i].state != DOWN || now - peers[i].at > PEER_MS) continue;
        float d = distance2(player.pos, peers[i].pos);
        if (d <= closest) slot = (int)i, closest = d;
    }
    return slot;
}

int mp_revive_next(char out[128], uint64_t now) {
    if (!__atomic_load_n(&ready, __ATOMIC_ACQUIRE)) return 0;
    plat_mutex_lock(&revive_lock);
    int mode = player.life && player.hp && now - player.seen <= NATIVE_MS ? (player.nonce ? DOWN : UP) : OFF;
    int helping = mode == UP ? help_slot(now) : -1;
    __atomic_store_n(&input_mode, mode == DOWN ? DOWN : (helping >= 0 ? UP : OFF), __ATOMIC_RELEASE);
    uint32_t token = helping >= 0 ? peers[helping].token : 0;
    uint64_t pressed = __atomic_load_n(&confirm_at, __ATOMIC_ACQUIRE);
    if (!token || !pressed || (pressed <= now && now - pressed > 175)) hold_at = 0;
    else if (!hold_at || token != held_token) hold_at = now;
    held_token = token;
    int written = 0;
    if (hold_at && now - hold_at >= HOLD_MS && now - attempt_at >= 600) {
        written = snprintf(out, 128, "RHELP\t%d\t%" PRIu32 "\n", helping, token);
        attempt_at = now;
    } else if (mode != status_mode || now - status_at >= SEND_MS) {
        const float *pos = player.pos;
        written = snprintf(out, 128, "RSTAT\t%s\t%" PRIu32 "\t%.3f,%.3f,%.3f\n", modes[mode],
                           mode == DOWN ? player.nonce : 0, pos[0], pos[1], pos[2]);
        status_mode = mode;
        status_at = now;
    }
    plat_mutex_unlock(&revive_lock);
    return written > 0 && written < 128;
}

int mp_revive_hint(unsigned *seconds) {
    int mode = __atomic_load_n(&input_mode, __ATOMIC_ACQUIRE);
    if (mode == DOWN) {
        uint64_t now = plat_now_ms();
        plat_mutex_lock(&revive_lock);
        *seconds = player.until > now ? (unsigned)((player.until - now + 999) / 1000) : 0;
        plat_mutex_unlock(&revive_lock);
    }
    return mode;
}

int mp_revive_peer_downed(int slot) {
    if (slot < 0 || slot >= PEERS || !__atomic_load_n(&ready, __ATOMIC_ACQUIRE)) return 0;
    plat_mutex_lock(&revive_lock);
    int down = peers[slot].state == DOWN && plat_now_ms() - peers[slot].at <= PEER_MS;
    plat_mutex_unlock(&revive_lock);
    return down;
}

void mp_revive_closed(void) {
    __atomic_store_n(&ready, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&player_life, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&input_mode, OFF, __ATOMIC_RELEASE);
    __atomic_store_n(&confirm_at, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&confirm_consumed, 0, __ATOMIC_RELAXED);
    plat_mutex_lock(&revive_lock);
    memset(&player, 0, sizeof player);
    memset(peers, 0, sizeof peers);
    hold_at = status_at = attempt_at = 0;
    status_mode = OFF;
    held_token = 0;
    plat_mutex_unlock(&revive_lock);
}
