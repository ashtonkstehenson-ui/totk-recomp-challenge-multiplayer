// The 1.2.1 host's clock and current weather, applied through the guest's native world manager.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "dispatch.h"
#include "host.h"
#include "mp_world_clock.h"
#include "platform/platform.h"

enum { ENV_OFF, ENV_SOURCE, ENV_FOLLOWER };
enum {
    SECONDS_PER_DAY = 86400, ENV_SEND_MS = 50, ENV_LIFETIME_MS = 600, MAX_DAY = 1000000,
    WEATHER_TYPES = 11, WEATHER_NONE = WEATHER_TYPES, WEATHER_SCALE = 1000, WEATHER_APPLY_MS = 50
};

typedef struct {
    float seconds;
    uint32_t day;
} WorldClock;

typedef struct {
    uint32_t previous, current;
    float blend;
} WorldWeather;

typedef struct {
    WorldClock clock;
    WorldWeather weather;
    int zone;
    float origin[3];
} WorldEnvironment;

_Static_assert(sizeof(WorldClock) == 8, "1.2.1 world clock pair");
_Static_assert(sizeof(WorldWeather) == 12, "1.2.1 weather transition");

static PlatMutex environment_lock = PLAT_MUTEX_INIT;
static int role, scoped_weather;
static uint64_t next_send, sample_at;
static WorldEnvironment newest;
static double seconds_per_real_second;
static uint64_t applied_world, next_weather_apply;
static const WorldWeather no_weather = {WEATHER_NONE, WEATHER_NONE, 0};
static const uint64_t set_weather_pc = 0x7001e0c858ull;
static const uint64_t clear_weather_pc = 0x7001e0c8dcull;

static uint64_t read_pointer(uint64_t address) {
    uint64_t value = 0;
    return address && plat_mem_read(address, &value, sizeof value) ? value : 0;
}

static uint64_t native_environment(uint64_t *world) {
    if (rt_game_version != 121) return 0;
    // ExecuteWmSetWorldBaseParamForTimeline uses this instance and WorldInfo interface.
    *world = read_pointer(0x70046cdf78ull);
    uint64_t environment = *world ? read_pointer(*world + 0xd0) : 0;
    return read_pointer(environment) == 0x70043ef230ull ? environment : 0;
}

static uint64_t native_clock(uint64_t environment, WorldClock *clock) {
    uint64_t state = environment ? read_pointer(environment + 0x10) : 0;
    if (read_pointer(state) != 0x70043f0500ull) return 0;
    // The normal time getter has a separate bank for timeline overrides.
    uint8_t mode;
    if (!plat_mem_read(state + 0xa, &mode, 1) || (mode & 2) ||
        !plat_mem_read(state + 0x28, clock, sizeof *clock) ||
        !isfinite(clock->seconds) || clock->seconds < 0 || clock->seconds >= SECONDS_PER_DAY ||
        clock->day > MAX_DAY)
        return 0;
    return state + 0x28;
}

static WorldWeather native_weather(uint64_t environment) {
    // Select the climate layer the same way as HoldWmCheckCurrentIconWeather.
    float layers[2];
    if (!environment || !plat_mem_read(environment + 0xf4, layers, sizeof layers) ||
        !isfinite(layers[0]) || !isfinite(layers[1]))
        return no_weather;
    uint64_t layer = read_pointer(environment + (layers[1] > .5f ? 0x250 : layers[0] > .5f ? 0x240 : 0x248));
    WorldWeather weather;
    if (read_pointer(layer) != 0x70043eecb8ull || !plat_mem_read(layer + 0x40, &weather, sizeof weather) ||
        weather.previous >= WEATHER_TYPES || weather.current >= WEATHER_TYPES ||
        !isfinite(weather.blend) || weather.blend < 0.f || weather.blend > 1.f)
        return no_weather;
    return weather;
}

// SeqQueryGetClimateOutdoor reads the outdoor climate at WorldInfo + 0x10c. The
// weather manager has separate surface, sky and underground layers. Roofed interiors
// keep their own effects even when a player outdoors is directly above them.
static int outdoor_zone(uint64_t environment) {
    uint64_t actor = game_player_actor(), table = actor ? read_pointer(actor + 0x228) : 0;
    uint64_t info = table ? read_pointer(table + 0x518) : 0;
    uint32_t flags, climate;
    float layers[2];
    if (!environment || !info || !plat_mem_read(info + 0x30, &flags, 4) || (flags & (1u << 18)) ||
        !plat_mem_read(environment + 0x10c, &climate, 4) || climate > 65535 ||
        !plat_mem_read(environment + 0xf4, layers, sizeof layers) ||
        !isfinite(layers[0]) || !isfinite(layers[1])) return -1;
    return (int)climate * 3 + (layers[1] > .5f ? 2 : layers[0] > .5f ? 1 : 0);
}

static int shared_weather(const WorldEnvironment *target, int zone, const float pos[3]) {
    if (zone < 0 || zone != target->zone) return 0;
    float dx = pos[0] - target->origin[0], dy = pos[1] - target->origin[1], dz = pos[2] - target->origin[2];
    return dx*dx + dy*dy + dz*dz <= 200.f*200.f;
}

static int read_origin(const char *p, float out[3]) {
    for (int i = 0; i < 3; i++) {
        char *end;
        out[i] = strtof(p, &end);
        if (end == p || !isfinite(out[i]) || fabsf(out[i]) > 100000.f || *end != (i == 2 ? 0 : ',')) return 0;
        p = end + 1;
    }
    return 1;
}

static int weather_hook_valid(uint64_t pc, uint32_t first, uint32_t second) {
    uint32_t code[2];
    return rt_dispatch_lookup(pc) && plat_mem_read(pc, code, sizeof code) && code[0] == first && code[1] == second;
}

static void apply_weather(Cpu *c, uint64_t world, uint64_t environment, WorldWeather target, uint64_t now) {
    if (applied_world && applied_world != world) {
        applied_world = 0;
        next_weather_apply = 0;
    }
    if (target.current == WEATHER_NONE) {
        if (applied_world && weather_hook_valid(clear_weather_pc, 0xa9be7bfd, 0xa9014ff4)) {
            Cpu saved = *c;
            rt_call(c, clear_weather_pc, 1, world);
            *c = saved;
            rt_fpcr_sync(c);
        }
        applied_world = 0;
        return;
    }
    if (now < next_weather_apply) return;
    next_weather_apply = now + WEATHER_APPLY_MS;
    WorldWeather local = native_weather(environment);
    if (local.previous == target.previous && local.current == target.current &&
        fabsf(local.blend - target.blend) < .025f)
        return;
    if (!weather_hook_valid(set_weather_pc, 0xfc1c0fe8, 0xa9017bfd)) return;
    // Feed the game's weather transition request, which updates lighting and effects on its next native tick.
    Cpu saved = *c;
    uint32_t blend;
    memcpy(&blend, &target.blend, sizeof blend);
    c->v[0] = blend;
    rt_call(c, set_weather_pc, 3, world, (uint64_t)target.previous, (uint64_t)target.current);
    *c = saved;
    rt_fpcr_sync(c);
    applied_world = world;
}

static void reset_clock_sample(void) {
    next_send = 0;
    plat_mutex_lock(&environment_lock);
    sample_at = 0;
    seconds_per_real_second = 0;
    plat_mutex_unlock(&environment_lock);
}

void mp_world_clock_reset(void) {
    __atomic_store_n(&role, ENV_OFF, __ATOMIC_RELEASE);
    __atomic_store_n(&scoped_weather, 0, __ATOMIC_RELEASE);
    reset_clock_sample();
}

static int bounded_integer(const char *text, unsigned cap, unsigned *result) {
    size_t length = strlen(text);
    if (!length || length > 8 || strspn(text, "0123456789") != length) return 0;
    unsigned long number = strtoul(text, NULL, 10);
    if (number > cap) return 0;
    *result = (unsigned)number;
    return 1;
}

int mp_world_clock_message(int count, char *const *fields) {
    if (!strcmp(fields[0], "ENV_READY")) {
        if (count == 2 && !strcmp(fields[1], "climate1"))
            __atomic_store_n(&scoped_weather, 1, __ATOMIC_RELEASE);
        return 1;
    }
    if (!strcmp(fields[0], "ENV_ROLE")) {
        if (count == 2 && rt_game_version == 121) {
            int next = !strcmp(fields[1], "host") ? ENV_SOURCE :
                       !strcmp(fields[1], "guest") ? ENV_FOLLOWER : ENV_OFF;
            reset_clock_sample();
            __atomic_store_n(&role, next, __ATOMIC_RELEASE);
            if (next) rt_log("world: environment role %s", fields[1]);
        }
        return 1;
    }
    if (strcmp(fields[0], "ENVIRONMENT")) return 0;
    unsigned day, centiseconds, previous, current, blend;
    if ((count != 6 && count != 8) || __atomic_load_n(&role, __ATOMIC_ACQUIRE) != ENV_FOLLOWER ||
        !bounded_integer(fields[1], MAX_DAY, &day) ||
        !bounded_integer(fields[2], SECONDS_PER_DAY * 100 - 1, &centiseconds) ||
        !bounded_integer(fields[3], WEATHER_NONE, &previous) ||
        !bounded_integer(fields[4], WEATHER_NONE, &current) ||
        !bounded_integer(fields[5], WEATHER_SCALE, &blend) ||
        ((previous == WEATHER_NONE || current == WEATHER_NONE) &&
         (previous != current || blend != 0)))
        return 1;

    WorldEnvironment incoming = {.clock = {(float)centiseconds * .01f, day}, .weather = no_weather, .zone = -1};
    if (count == 8) {
        unsigned zone;
        if (!bounded_integer(fields[6], 3*65535+2, &zone) || !read_origin(fields[7], incoming.origin)) return 1;
        incoming.zone = (int)zone;
        incoming.weather = (WorldWeather){previous, current, (float)blend / WEATHER_SCALE};
    }
    uint64_t now = plat_now_ms();
    plat_mutex_lock(&environment_lock);
    uint64_t elapsed = now - sample_at;
    double advance = ((double)incoming.clock.day - newest.clock.day) * SECONDS_PER_DAY +
                     incoming.clock.seconds - newest.clock.seconds;
    seconds_per_real_second = 0;
    if (sample_at && elapsed && elapsed <= ENV_LIFETIME_MS && advance >= 0 && advance <= elapsed * .15)
        seconds_per_real_second = 1000 * advance / elapsed;
    newest = incoming;
    sample_at = now;
    plat_mutex_unlock(&environment_lock);
    return 1;
}

int mp_world_clock_packet(char out[MP_WORLD_CLOCK_PACKET], uint64_t now) {
    if (__atomic_load_n(&role, __ATOMIC_ACQUIRE) != ENV_SOURCE || now < next_send)
        return 0;
    next_send = now + ENV_SEND_MS;
    float local[3];
    WorldClock clock;
    uint64_t world, environment = native_environment(&world);
    if (!game_player_pos(local) || !native_clock(environment, &clock)) return 0;
    unsigned centiseconds = (unsigned)floor((double)clock.seconds * 100);
    int zone = __atomic_load_n(&scoped_weather, __ATOMIC_ACQUIRE) ? outdoor_zone(environment) : -1;
    if (zone >= 0 && fabsf(local[0]) <= 100000.f && fabsf(local[1]) <= 100000.f && fabsf(local[2]) <= 100000.f) {
        WorldWeather w = native_weather(environment);
        return snprintf(out, MP_WORLD_CLOCK_PACKET, "ENVIRONMENT\t%u\t%u\t%u\t%u\t%u\t%d\t%.1f,%.1f,%.1f\n",
                        clock.day, centiseconds, w.previous, w.current, (unsigned)lroundf(w.blend * WEATHER_SCALE),
                        zone, local[0], local[1], local[2]);
    }
    return snprintf(out, MP_WORLD_CLOCK_PACKET, "ENVIRONMENT\t%u\t%u\t%u\t%u\t0\n",
                    clock.day, centiseconds, WEATHER_NONE, WEATHER_NONE);
}

void mp_world_clock_apply(Cpu *c) {
    int current_role = __atomic_load_n(&role, __ATOMIC_ACQUIRE);
    if (current_role != ENV_FOLLOWER && !applied_world) return;
    WorldEnvironment target;
    double predict = 0;
    uint64_t now = plat_now_ms();
    plat_mutex_lock(&environment_lock);
    int fresh = sample_at && now >= sample_at && now - sample_at <= ENV_LIFETIME_MS;
    target = newest;
    if (fresh) predict = seconds_per_real_second * fmin(.075, (double)(now - sample_at) * .001);
    plat_mutex_unlock(&environment_lock);
    uint64_t world, environment = native_environment(&world);
    if (!environment) return;
    if (!fresh || __atomic_load_n(&role, __ATOMIC_ACQUIRE) != ENV_FOLLOWER) {
        apply_weather(c, world, environment, no_weather, now);
        return;
    }
    float player[3];
    if (!game_player_pos(player)) return;
    WorldClock local;
    uint64_t address = native_clock(environment, &local);
    if (!address) return;
    apply_weather(c, world, environment,
                  shared_weather(&target, outdoor_zone(environment), player) ? target.weather : no_weather, now);
    target.clock.seconds += (float)predict;
    if (target.clock.seconds >= SECONDS_PER_DAY) {
        if (target.clock.day == MAX_DAY) return;
        target.clock.seconds -= SECONDS_PER_DAY;
        target.clock.day++;
    }
    if (target.clock.day == local.day && fabsf(target.clock.seconds - local.seconds) <= 1.f) return;
    uint64_t bits;
    memcpy(&bits, &target.clock, sizeof bits);
    __atomic_store_n((uint64_t *)(uintptr_t)address, bits, __ATOMIC_RELAXED);
}
