// Actors made by the game itself next to Link: engine::actor::ActorMgr::requestCreateActorAsync, the call
// the game places its own actors with, called from the present (nvnQueuePresentTexture, between frames). A test switch
// for now: TOTK_SPAWN=<actor>@<seconds>[~<metres>][,...] asks for that actor in front of Link (3 m unless given) once the
// world clock passes that many seconds (an enemy that hits him, a blast that knocks him down, for the combat research),
// and logs his animation and life over the next 6 s.
//
// Facts used (MacNativeGames' NativeTOTK, MIT, actor_spawn.c; addresses mapped from 1.0.0's public symbols): the call is
// main+0x599670 and ActorMgr::sInstance main+0x3ad7450; the call's first seven instructions are checked before it is
// made. Its shape: bool (ActorMgr *, const SafeString &name (one pointer to the name), const CreateArg &, watcher, priority
// (High = 1), pre_actor, actor_file, function, bool, Result *, PreActor **out): eleven arguments, the last three on
// the stack. CreateArg is 0x98 bytes: position, a row-major rotation, scale, an empty name, the blackboard's init info
// (an empty bb::InitInfo<32>, 0x1918 bytes) at +0x58 and which of the transform's parts to use at +0x90.
// The 1.2.1 addresses and the optional blackboard were checked against the matching ABI in
// afiaka87/totk-mods, NativeActor::create, and the user's 1.2.1 main module.
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cfg.h"
#include "host.h"
#include "mp_world_clock.h"
#include "mp_cart.h"
#include "platform/platform.h"

static const uint64_t kMain = 0x7000000000ull;
static const uint32_t kEntry[7] = {0xa9ba7bfd, 0xa9016ffc, 0x910003fd, 0xa90267fa, 0xa9035ff8, 0xa90457f6, 0xa9054ff4};
static const uint32_t kEntry121[] = {0xa9ba7bfd, 0xa9016ffc};

typedef struct {
    float position[3], rotation[9], scale[3];
    uint32_t pad_3c;
    const char *name;              // "" (a SafeString)
    uint8_t b48[8], b50[4];
    uint32_t pad_54;
    void *blackboard, *blackboard_60, *parent, *dependent, *creator, *creator_rtti, *instance_heap;
    uint8_t transform_flags;       // 1 position, 2 rotation, 4 scale
    uint8_t pad_91[7];
} CreateArg;
_Static_assert(sizeof(CreateArg) == 0x98, "CreateArg is 0x98 bytes");
_Static_assert(__builtin_offsetof(CreateArg, blackboard) == 0x58, "the blackboard at +0x58");
_Static_assert(__builtin_offsetof(CreateArg, transform_flags) == 0x90, "the flags at +0x90");

typedef struct { int32_t size; uint32_t pad; void *params; int32_t count; uint32_t pad2; uint8_t buffer[32][0xc8]; } BlackboardInit;
_Static_assert(sizeof(BlackboardInit) == 0x1918, "bb::InitInfo<32> is 0x1918 bytes");

static struct { char name[64]; double at, dist; int done; } want[8];
static double watch_until;   // a spawn's effect on Link logged until then (world seconds)
static char watch_anim[64];
static int watch_life = -1;
static int nwant = -1;

static void parse(void) {
    nwant = 0;
    const char *e = cfg_get("TOTK_SPAWN");
    for (const char *p = e; p && *p && nwant < 8;) {
        const char *at = strchr(p, '@'), *end = strchr(p, ',');
        if (!at || (end && end < at)) break;
        size_t n = (size_t)(at - p);
        if (n >= sizeof want[0].name) break;
        memcpy(want[nwant].name, p, n), want[nwant].name[n] = 0;
        const char *tilde = strchr(at, '~');   // ~<metres>: how far in front of Link (default 3)
        want[nwant].at = atof(at + 1), want[nwant].done = 0;
        want[nwant].dist = tilde && (!end || tilde < end) ? atof(tilde + 1) : 3.0;
        nwant++;
        p = end ? end + 1 : NULL;
    }
}

int game_actor_create_async(Cpu *c, const char *name, const float position[3], const float rotation[9], uint64_t *request) {
    int v121 = rt_game_version == 121;
    if ((!v121 && !RT_V143) || !name || !*name || (request && (!v121 || *request))) return -1;
    for (int i = 0; i < 3; i++) if (!isfinite(position[i])) return -1;
    for (int i = 0; rotation && i < 9; i++) if (!isfinite(rotation[i])) return -1;
    uint64_t create = v121 ? 0xab92cc : 0x599670, actor_mgr = v121 ? 0x4722920 : 0x3ad7450;
    const uint32_t *expected = v121 ? kEntry121 : kEntry;
    size_t entry_size = v121 ? sizeof kEntry121 : sizeof kEntry;
    uint32_t entry[7];
    uint64_t mgr = 0;
    if (!plat_mem_read(kMain + create, entry, entry_size) || memcmp(entry, expected, entry_size)) {
        rt_log("spawn: requestCreateActorAsync signature does not match game version %d", rt_game_version);
        return -1;
    }
    if (!plat_mem_read(kMain + actor_mgr, &mgr, sizeof mgr) || !mgr) return 0;
    static CreateArg arg;
    static BlackboardInit bb;
    static const char *name_ref;
    memset(&arg, 0, sizeof arg), memset(&bb, 0, sizeof bb);
    memcpy(arg.position, position, sizeof arg.position);
    if (rotation) memcpy(arg.rotation, rotation, sizeof arg.rotation);
    else arg.rotation[0] = arg.rotation[4] = arg.rotation[8] = 1;
    arg.scale[0] = arg.scale[1] = arg.scale[2] = 1;
    arg.name = "";
    bb.size = 32, bb.params = bb.buffer;
    arg.blackboard = v121 ? NULL : &bb;
    arg.transform_flags = 1 | 2 | 4;
    name_ref = name;
    static uint32_t result;
    static uint64_t pre_actor;
    result = 0, pre_actor = 0;
    // the last three arguments on the guest's stack, 16-byte aligned below its pointer
    Cpu saved = *c;
    uint64_t base = (saved.sp - 64) & ~15ull;
    uint64_t stack_args[3] = {0, (uint64_t)(uintptr_t)&result, (uint64_t)(uintptr_t)&pre_actor};   // bool, Result *, out
    memcpy((void *)(uintptr_t)base, stack_args, sizeof stack_args);
    c->sp = base;
    uint64_t ok = rt_call(c, kMain + create, 8, mgr, (uint64_t)(uintptr_t)&name_ref, (uint64_t)(uintptr_t)&arg,
                          (uint64_t)(uintptr_t)request, (uint64_t)1, (uint64_t)0, (uint64_t)0, (uint64_t)0);
    *c = saved;
    rt_fpcr_sync(c);
    rt_log("spawn: %s at %.1f %.1f %.1f: %s (result %u, pre-actor %#llx)", name, arg.position[0], arg.position[1],
           arg.position[2], (ok & 1) ? "requested" : "refused", result, (unsigned long long)pre_actor);
    return (ok & 1) ? 1 : -1;
}

// 1 when the actor wakes, 0 while it loads, -1 when loading fails. The caller keeps the handle alive while pending.
int game_actor_load_poll(Cpu *c, uint64_t *request) {
    if (rt_game_version != 121 || !request || !*request) return -1;
    static const struct { uint64_t address; uint32_t first, second; } entries[] = {
        {0xfc128c, 0xf9400008, 0xb5000068},
        {0x1116550, 0xf9400008, 0xb5000068},
        {0x158b5b8, 0xf9400008, 0xb5000068},
        {0xec9c2c, 0xa9bd7bfd, 0xf9000bf5},
        {0xab91a8, 0xd10143ff, 0xa9037bfd},
        {0x9de880, 0xa9bc7bfd, 0xf9000bf7},
    };
    static int checked;
    if (!checked) {
        checked = 1;
        for (size_t i = 0; i < sizeof entries / sizeof entries[0]; i++) {
            uint32_t code[2];
            if (!plat_mem_read(kMain + entries[i].address, code, sizeof code) ||
                code[0] != entries[i].first || code[1] != entries[i].second) {
                checked = -1;
                rt_log("spawn: 1.2.1 actor load signature differs at %#llx",
                       (unsigned long long)entries[i].address);
                break;
            }
        }
    }
    if (checked < 0) return -1;
    Cpu saved = *c;
    const uint64_t handle = (uint64_t)(uintptr_t)request;
    int status = 0;
    if (rt_call(c, kMain + 0xfc128c, 1, handle) & 1) {
        struct { uint64_t vtable, data; uint32_t instance, flags; } link = {0, 0, UINT32_MAX, 0};
        _Static_assert(sizeof link == 0x18, "1.2.1 actor link size");
        uint64_t native_link = (uint64_t)(uintptr_t)&link;
        status = rt_call(c, kMain + 0xec9c2c, 4, handle, native_link, (uint64_t)1, (uint64_t)0) & 1 ? 1 : -1;
        if (link.instance != UINT32_MAX) rt_call(c, kMain + 0x9de880, 1, native_link);
    } else if ((rt_call(c, kMain + 0x1116550, 1, handle) & 1) ||
               (rt_call(c, kMain + 0x158b5b8, 1, handle) & 1)) {
        if (rt_call(c, kMain + 0xab91a8, 2, handle, (uint64_t)0) & 1) status = -1;
    }
    *c = saved;
    rt_fpcr_sync(c);
    return status;
}

static int spawn_near_player(Cpu *c, const char *name, float distance) {
    uint64_t actor = game_player_actor();
    float position[3], rotation[9];
    if (!actor || !plat_mem_read(actor + 0x2b4, position, sizeof position) ||
        !plat_mem_read(actor + 0x2c0, rotation, sizeof rotation))
        return 0;

    float x = rotation[2], z = rotation[8], length = hypotf(x, z);
    if (!(length > 1e-3f)) x = 0, z = 1, length = 1;
    position[0] += distance * x / length;
    position[1] += 0.5f;
    position[2] += distance * z / length;
    return game_actor_create_async(c, name, position, NULL, NULL);
}

void actor_spawn_tick(Cpu *c) {
    mp_world_clock_apply(c);
    mp_cart_apply(c);
    static double gear_at;   // TOTK_GEAR_LOG=1 (research): what Link carries and where, once a second
    double t = (double)frame_step_world_us() / 1e6;
    if (t > gear_at + 1 && cfg_get("TOTK_GEAR_LOG") && *cfg_get("TOTK_GEAR_LOG") == '1') {
        gear_at = t;
        GameGear g[4];
        char anim[64];
        float fr;
        int n = game_player_gear(g, 4);
        if (!game_player_anim(anim, sizeof anim, &fr)) anim[0] = 0;
        char lay[8][64], all[600] = "";
        int nl = game_player_anim_layers(lay, 8);
        for (int i = 0; i < nl; i++) snprintf(all + strlen(all), sizeof all - strlen(all), " %s", lay[i]);
        rt_log("gear: %.1f s layers:%s", t, all);
        for (int i = 0; i < n; i++) {
            if (!g[i].model[0] || !g[i].n) continue;
            const float *matrix = g[i].m[0];
            rt_log("gear: %.1f s %s: %s at %.2f %.2f %.2f, x axis %.2f %.2f %.2f", t, anim, g[i].model,
                   matrix[3], matrix[7], matrix[11], matrix[0], matrix[4], matrix[8]);
        }
    }
    if (nwant < 0) parse();
    if (!nwant || (!RT_V143 && rt_game_version != 121)) return;
    double now = (double)frame_step_world_us() / 1e6;
    for (int i = 0; i < nwant; i++)
        if (!want[i].done && now >= want[i].at && (want[i].done = spawn_near_player(c, want[i].name, (float)want[i].dist) != 0)) {
            watch_until = now + 6, watch_anim[0] = 0, watch_life = -1;
            const char *god = cfg_get("TOTK_SPAWN_LIFE");   // research: Link's life set to this first, so a blast shows its reaction, not a death
            if (god && *god) game_player_life_set(atoi(god));
        }
    if (now < watch_until) {   // what the spawn did to Link: his animation and life as they change
        char anim[64];
        float frame;
        int life = -1, max_life;
        if (!game_player_anim(anim, sizeof anim, &frame)) anim[0] = 0;
        game_player_life(&life, &max_life);
        if (strcmp(anim, watch_anim) || life != watch_life) {
            rt_log("spawn: %.2f s Link %s, life %d", now, anim, life);
            snprintf(watch_anim, sizeof watch_anim, "%s", anim), watch_life = life;
        }
    }
}
