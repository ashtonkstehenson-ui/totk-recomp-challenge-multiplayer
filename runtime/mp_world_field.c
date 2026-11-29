#include <inttypes.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "dispatch.h"
#include "host.h"
#include "link_figure.h"
#include "mp_motion.h"
#include "mp_world_field.h"
#include "net_mp.h"
#include "platform/platform.h"

enum { CAPACITY = 32, ACTOR_TIMEOUT = 950, POSE_TIMEOUT = 550, SEND_MS = 65, APPLY_MS = 14,
       STANDBY_MS = 260, KEEP_MS = 350, SAMPLE_COUNT = 8, PLAYBACK_DELAY_MS = 90 };
enum { ACTOR_GENERATION = 0x10, ACTOR_STATE = 0x24, ACTOR_POSE = 0x2b4, BODY_FLAGS = 0x68, AI_PAUSE = 0x80 };

typedef MpFieldActor Actor;

enum { FOCUS_LEGACY, FOCUS_NONE, FOCUS_SELF, FOCUS_PEER, FOCUS_POINT };
static const char *const focus_names[] = {"", "none", "self", "peer", "point"};
typedef struct { int kind; float point[3]; } Focus;

typedef struct {
    char command[64];
    float frame;
    uint64_t cue;
} Animation;

typedef struct {
    uint64_t at;
    float pose[12], rotation[4];
    Animation animation;
    Focus focus;
    unsigned part_mask;
    float parts[MP_BOSS_PARTS][12], part_rot[MP_BOSS_PARTS][4];
} MotionSample;

typedef struct {
    uint64_t key, seen, sent, received, kept;
    Actor actor;
    uint32_t epoch, revision, applied_revision;
    int present, defeated, claimed, owner, awaiting_restore;
    float pose[12], last_sent[12];
    Animation animation, last_animation;
    Focus focus, last_focus;
    MotionSample samples[SAMPLE_COUNT];
    MpMotionClock clock;
    unsigned head, count;
    MpBossKind boss;
    unsigned phase, stream_phase, action, part_mask;
    Actor parts[MP_BOSS_PARTS];
    float part_pose[MP_BOSS_PARTS][12];
} Target;

typedef struct {
    Actor actor;
    uint64_t body;
    unsigned motion;
    uint64_t animation_cue;
    uint64_t drift_since;
    int focus_applied;
} Follower;

static PlatMutex field_lock = PLAT_MUTEX_INIT;
static Target targets[CAPACITY];
static Follower followers[CAPACITY];
static unsigned next_target;
static int hook_ready, room_ready, player_active, applying;
static int focus_ready, timed_ready;
static Actor peer_actor;
static Follower driven_peer;
static Actor active_peer;
static float active_peer_matrix[12];
static uint64_t peer_pose_at;
static uint64_t apply_at, position_filter, animation_filter, focus_filter, boss_controller;
static const uint64_t pause_name = 0x3209ec56;
static _Thread_local int room_animation_command, room_focus_command;

static int valid_actor(Actor actor) {
    uint32_t generation, state;
    return actor.actor && plat_mem_read(actor.actor + ACTOR_GENERATION, &generation, sizeof generation) &&
           generation == actor.generation && plat_mem_read(actor.actor + ACTOR_STATE, &state, sizeof state) && state == 4;
}

static uint64_t pointer(uint64_t address) {
    uint64_t value;
    return plat_mem_read(address, &value, sizeof value) ? value : 0;
}

static int matching_actor(Actor a, Actor b) { return a.actor == b.actor && a.generation == b.generation; }

void mp_field_peer_seen(Actor actor) {
    plat_mutex_lock(&field_lock);
    peer_actor = actor;
    plat_mutex_unlock(&field_lock);
}

int mp_field_drives_peer(uint64_t actor, uint32_t generation) {
    plat_mutex_lock(&field_lock);
    int active = actor && matching_actor(active_peer, (Actor){actor, generation});
    plat_mutex_unlock(&field_lock);
    return active;
}

// Enemies resolve an actual process link to the other Link's body. Drive that same body from
// the visible Link's interpolation clock so native perception, aiming and collision agree.
static int drive_peer(Cpu *c, Actor actor, uint64_t now, float matrix[12]) {
    int track = actor.actor && valid_actor(actor) && mp_pair_matrix(now, matrix);
    uint64_t body = track ? rt_call(c, 0x7001346e94ull, 1, actor.actor) : 0;
    if (driven_peer.body && (!matching_actor(driven_peer.actor, actor) || driven_peer.body != body)) {
        if (valid_actor(driven_peer.actor) && driven_peer.motion != 1 &&
            rt_call(c, 0x7001346e94ull, 1, driven_peer.actor.actor) == driven_peer.body)
            rt_call(c, 0x7000e8be30ull, 2, driven_peer.body, (uint64_t)driven_peer.motion);
        driven_peer = (Follower){0};
    }
    if (!body) return 0;
    if (!driven_peer.body) {
        unsigned motion = (unsigned)rt_call(c, 0x70006ab438ull, 1, body);
        if (motion > 2) return 0;
        if (motion != 1) {
            const float zero[3] = {0};
            if (motion == 2) {
                rt_call(c, 0x7000acc874ull, 2, body, (uint64_t)(uintptr_t)zero);
                rt_call(c, 0x7000acc65cull, 2, body, (uint64_t)(uintptr_t)zero);
            }
            rt_call(c, 0x7000e8be30ull, 2, body, (uint64_t)1);
        }
        driven_peer = (Follower){.actor = actor, .body = body, .motion = motion};
    }
    rt_call(c, 0x70006ba86cull, 3, actor.actor, (uint64_t)(uintptr_t)matrix, (uint64_t)0);
    return 1;
}

// The main combat target is slot zero of the 1.2.1 Target component. Equipment and alert slots
// can name different actors at the same time. Resolve the main slot's native process link.
static uint64_t combat_component(Actor enemy) {
    uint64_t components = valid_actor(enemy) ? pointer(enemy.actor + 0x228) : 0;
    return components ? pointer(components + 0x4b0) : 0;
}

static Actor combat_victim(uint64_t component, unsigned char *kind) {
    Actor victim = {0};
    *kind = 0;
    if (!component || !plat_mem_read(component + 0x10a, kind, 1) || *kind != 2) return victim;
    uint64_t record = pointer(component + 0x38);
    uint32_t linked;
    if (!record || !plat_mem_read(component + 0x40, &victim.generation, 4) ||
        !plat_mem_read(record + 0x48, &linked, 4) || linked != victim.generation) return (Actor){0};
    victim.actor = pointer(record + 0x40);
    return valid_actor(victim) ? victim : (Actor){0};
}

static Focus read_focus(Actor enemy) {
    uint64_t component = combat_component(enemy);
    unsigned char kind;
    Actor victim = combat_victim(component, &kind);
    Focus focus = {.kind = FOCUS_NONE};
    if (victim.actor) {
        if (!plat_mem_read(component + 0x48, focus.point, sizeof focus.point)) return focus;
        focus.kind = victim.actor == game_player_actor() ? FOCUS_SELF :
                     matching_actor(victim, active_peer) ? FOCUS_PEER : FOCUS_POINT;
    } else if (kind == 1 && plat_mem_read(component + 0xc0, focus.point, sizeof focus.point)) {
        focus.kind = FOCUS_POINT;
    }
    for (unsigned i = 0; i < 3; i++)
        if (!isfinite(focus.point[i]) || fabsf(focus.point[i]) > 10000.f) return (Focus){.kind = FOCUS_NONE};
    return focus;
}

static int parse_focus(Focus *focus, const char *name, const char *point) {
    for (int kind = FOCUS_NONE; kind <= FOCUS_POINT; kind++)
        if (!strcmp(name, focus_names[kind])) focus->kind = kind;
    if (!focus->kind) return 0;
    if (focus->kind == FOCUS_NONE) return !strcmp(point, "-");
    for (unsigned i = 0; i < 3; i++) {
        char *end;
        float v = strtof(point, &end);
        if (end == point || *end != (i < 2 ? ',' : '\0') || !isfinite(v) || fabsf(v) > 10000.f) return 0;
        focus->point[i] = v;
        point = end + 1;
    }
    return 1;
}

static uint64_t filter_bit(uint64_t actor) { return 1ull << (((actor >> 3) ^ (actor >> 14)) & 63); }

static int loaded_target(const Target *target, uint64_t now) {
    return target->present && mp_motion_age(now, target->seen) <= ACTOR_TIMEOUT;
}

static int fresh_follower(const Target *target, uint64_t now) {
    return __atomic_load_n(&player_active, __ATOMIC_ACQUIRE) && loaded_target(target, now) && !target->owner &&
           target->received && mp_motion_age(now, target->received) <= POSE_TIMEOUT && target->phase == target->stream_phase;
}

static Target *find_target(uint64_t key) {
    for (unsigned i = 0; i < CAPACITY; i++)
        if (targets[i].key == key) return &targets[i];
    return NULL;
}

static void push_motion(Target *target, uint64_t now) {
    unsigned slot = target->head;
    if (target->count) {
        unsigned last = (slot + SAMPLE_COUNT - 1) % SAMPLE_COUNT;
        const MotionSample *prior = &target->samples[last];
        float dx = target->pose[0] - prior->pose[0], dy = target->pose[1] - prior->pose[1];
        float dz = target->pose[2] - prior->pose[2];
        // A warp or a fresh stream starts at its destination. Do not cross intervening collision.
        if (now < prior->at || now - prior->at > STANDBY_MS + SEND_MS || dx*dx + dy*dy + dz*dz > 144.f)
            target->count = 0;
        else if (now == prior->at) {
            slot = last;
            target->count--;
        }
    }
    MotionSample *sample = &target->samples[slot];
    sample->at = now;
    memcpy(sample->pose, target->pose, sizeof sample->pose);
    sample->animation = target->animation;
    sample->focus = target->focus;
    mp_pose_quat(sample->pose, sample->rotation);
    sample->part_mask = target->part_mask;
    for (unsigned i = 0; i < MP_BOSS_PARTS; i++) {
        if (!(sample->part_mask & (1u << i))) continue;
        memcpy(sample->parts[i], target->part_pose[i], sizeof sample->parts[i]);
        mp_pose_quat(sample->parts[i], sample->part_rot[i]);
    }
    target->head = (slot + 1) % SAMPLE_COUNT;
    if (target->count < SAMPLE_COUNT) target->count++;
}

// Sample both native transform writers and the animation at the same point on the received path.
static int sample_piece(const Target *target, uint64_t now, int piece, float pose[12], Animation *animation, Focus *focus) {
    uint64_t at = mp_motion_time(&target->clock, now, PLAYBACK_DELAY_MS);
    unsigned index = (target->head + SAMPLE_COUNT - target->count) % SAMPLE_COUNT;
    if (!target->count || target->defeated) {
        if (piece >= 0 && !(target->part_mask & (1u << piece))) return 0;
        memcpy(pose, piece >= 0 ? target->part_pose[piece] : target->pose, sizeof target->pose);
        if (animation) *animation = target->animation;
        if (focus) *focus = target->focus;
        return 1;
    }
    const MotionSample *a = &target->samples[index], *b = a;
    for (unsigned n = 1; n < target->count && at > a->at; n++) {
        index = (index + 1) % SAMPLE_COUNT;
        b = &target->samples[index];
        if (at < b->at) break;
        a = b;
    }
    if (piece >= 0 && !(a->part_mask & (1u << piece))) return 0;
    const float *first = piece >= 0 ? a->parts[piece] : a->pose;
    memcpy(pose, first, sizeof a->pose);
    if (animation) *animation = a->animation;
    if (focus) *focus = a->focus;
    if (a == b || (piece >= 0 && !(b->part_mask & (1u << piece)))) return 1;
    float u = (float)(at - a->at) / (float)(b->at - a->at);
    mp_pose_blend(first, piece >= 0 ? a->part_rot[piece] : a->rotation,
                  piece >= 0 ? b->parts[piece] : b->pose, piece >= 0 ? b->part_rot[piece] : b->rotation, u, pose);
    if (animation && animation->cue == b->animation.cue && b->animation.frame >= animation->frame)
        animation->frame += (b->animation.frame - animation->frame) * u;
    if (focus && focus->kind == b->focus.kind && (focus->kind == FOCUS_SELF || focus->kind == FOCUS_PEER))
        for (unsigned i = 0; i < 3; i++) focus->point[i] += (b->focus.point[i] - focus->point[i]) * u;
    return 1;
}

static void sample_motion(const Target *target, uint64_t now, float pose[12], Animation *animation, Focus *focus) {
    sample_piece(target, now, -1, pose, animation, focus);
}

void mp_field_seen(uint64_t key, uint64_t actor, uint32_t generation, int alive, uint64_t now) {
    if (!__atomic_load_n(&room_ready, __ATOMIC_ACQUIRE) || !__atomic_load_n(&player_active, __ATOMIC_ACQUIRE)) return;
    plat_mutex_lock(&field_lock);
    Target *target = find_target(key);
    if (!target && alive) target = find_target(0);
    Actor native = {actor, generation};
    if (target && (alive || matching_actor(target->actor, native))) {
        if (!matching_actor(target->actor, native) || (alive && target->defeated)) {
            target->count = 0;
            target->clock = (MpMotionClock){0};
            target->received = target->applied_revision = 0;
            target->animation = (Animation){0};
            target->focus = (Focus){0};
            target->awaiting_restore = 0;
        }
        target->key = key;
        target->actor = native;
        target->seen = now;
        target->present = 1;
        target->defeated = !alive;
    }
    plat_mutex_unlock(&field_lock);
}

void mp_field_boss_seen(uint64_t key, MpBossKind kind, Actor actor, unsigned phase,
                        const Actor parts[MP_BOSS_PARTS], int active, uint64_t now) {
    if (!__atomic_load_n(&room_ready, __ATOMIC_ACQUIRE) || !__atomic_load_n(&player_active, __ATOMIC_ACQUIRE)) return;
    plat_mutex_lock(&field_lock);
    Target *target = find_target(key);
    if (!target && active) target = find_target(0);
    if (target) {
        if (target->phase != phase || !matching_actor(target->actor, actor)) {
            target->count = 0;
            target->clock = (MpMotionClock){0};
        }
        target->key = key;
        target->actor = actor;
        target->seen = now;
        target->present = active;
        target->boss = kind;
        target->phase = phase;
        if (parts) memcpy(target->parts, parts, sizeof target->parts);
    }
    plat_mutex_unlock(&field_lock);
}

static uint64_t read_controller(Actor actor) {
    uint64_t components = pointer(actor.actor + 0x228);
    return components ? pointer(components + 0x158) : 0;
}

static int boss_action(unsigned action) {
    return action == 76 || action == 133 || action == 138;   // fly, warp rush, spread shot
}

static unsigned request_action(const uint32_t *request) {
    return request[10] == 0x11c ? request[19] : request[10];
}

static unsigned current_action(Actor actor) {
    uint64_t bsa = read_controller(actor);
    uint64_t slot = bsa ? pointer(bsa + 0x1f0) : 0;
    uint32_t args[20];
    if (!slot || !plat_mem_read(slot, args, sizeof args)) return 0;
    unsigned action = request_action(args);
    return boss_action(action) ? action : 0;
}

int mp_pose_valid(const float pose[12]) {
    for (unsigned i = 0; i < 12; i++)
        if (!isfinite(pose[i]) || fabsf(pose[i]) > (i < 3 ? 10000.f : 1.02f)) return 0;
    for (unsigned a = 3; a < 12; a += 3) {
        float norm = pose[a]*pose[a] + pose[a+1]*pose[a+1] + pose[a+2]*pose[a+2];
        if (norm < .8836f || norm > 1.1236f) return 0;
        for (unsigned b = a + 3; b < 12; b += 3) {
            float dot = pose[a]*pose[b] + pose[a+1]*pose[b+1] + pose[a+2]*pose[b+2];
            if (fabsf(dot) > .07f) return 0;
        }
    }
    const float *r = pose + 3;
    float determinant = r[0]*(r[4]*r[8] - r[5]*r[7]) - r[1]*(r[3]*r[8] - r[5]*r[6]) +
                        r[2]*(r[3]*r[7] - r[4]*r[6]);
    return determinant >= .85f;
}

static int read_pose(float pose[12], Actor actor) {
    return valid_actor(actor) && plat_mem_read(actor.actor + ACTOR_POSE, pose, 12 * sizeof *pose) &&
           valid_actor(actor) && mp_pose_valid(pose);
}

static int valid_animation(const Animation *animation) {
    const char *name = animation->command;
    if ((!(*name >= 'A' && *name <= 'Z') && !(*name >= 'a' && *name <= 'z')) ||
        !(animation->frame >= 0 && animation->frame <= 20000)) return 0;
    return strspn(name, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_") == strlen(name);
}

static uint64_t animation_model(Actor actor) {
    const uint64_t components = pointer(actor.actor + 0x228);
    const uint64_t anim = components ? pointer(components + 0x40) : 0;
    const uint64_t unit = anim ? pointer(anim + 0x18) : 0;
    return unit ? pointer(unit + 0x18) : 0;
}

static int blocks_local_animation(uint64_t model) {
    if (!model || room_animation_command ||
        !(__atomic_load_n(&animation_filter, __ATOMIC_ACQUIRE) & filter_bit(model))) return 0;
    uint64_t now = plat_now_ms();
    int blocked = 0;
    plat_mutex_lock(&field_lock);
    for (unsigned i = 0; i < CAPACITY; i++) {
        const Target *target = &targets[i];
        if (!target->phase && !target->defeated && target->applied_revision && target->animation.command[0] &&
            fresh_follower(target, now) && valid_actor(target->actor) &&
            animation_model(target->actor) == model) {
            uint64_t components = pointer(target->actor.actor + 0x228);
            uint64_t life = components ? pointer(components + 0x2f8) : 0;
            uint64_t cell = life ? pointer(life + 6192) : 0;
            uint32_t hp = 0;
            blocked = cell && pointer(life + 24) == target->actor.actor &&
                      plat_mem_read(cell + 8, &hp, sizeof hp) && hp > 0;
            break;
        }
    }
    plat_mutex_unlock(&field_lock);
    return blocked;
}

static void native_animation_request(Cpu *c) {
    c->x[16] = (uint32_t)c->x[2] == 0 && blocks_local_animation(c->x[0]);
}

static int read_animation(Animation *animation, Actor actor) {
    const uint64_t model = animation_model(actor);
    uint32_t controllers;
    // Index zero is the body command. Lizalfos also have secondary controllers for local layers.
    if (!model || !plat_mem_read(model + 0x18, &controllers, sizeof controllers) || !controllers || controllers > 32) return 0;
    uint64_t entries = pointer(model + 0x20), entry = entries ? pointer(entries) : 0;
    uint64_t name = entry ? pointer(entry + 0x10) : 0;
    *animation = (Animation){0};
    return name && plat_mem_read(name, animation->command, sizeof animation->command - 1) &&
           plat_mem_read(entry + 0xf8, &animation->frame, sizeof animation->frame) &&
           pointer(entry + 0x10) == name && valid_animation(animation);
}

static int parse_animation(Animation *animation, const char *name, const char *frame) {
    size_t length = strlen(name);
    if (length >= sizeof animation->command - 1) return 0;
    char *end;
    animation->frame = strtof(frame, &end);
    if (end == frame || *end) return 0;
    memcpy(animation->command, name, length + 1);
    return valid_animation(animation);
}

int mp_pose_parse(float pose[12], const char *text) {
    for (unsigned i = 0; i < 12; i++) {
        char *end;
        pose[i] = strtof(text, &end);
        if (end == text || *end != (i < 11 ? ',' : '\0')) return 0;
        text = end + 1;
    }
    return mp_pose_valid(pose);
}

static int parse_boss_poses(float root[12], float parts[MP_BOSS_PARTS][12], unsigned *mask, char *text) {
    *mask = 0;
    for (unsigned piece = 0; piece <= MP_BOSS_PARTS; piece++) {
        char *separator = strchr(text, ';');
        if (!!separator != (piece < MP_BOSS_PARTS)) return 0;
        if (separator) *separator = 0;
        if (!piece) {
            if (!mp_pose_parse(root, text)) return 0;
        } else if (strcmp(text, "-")) {
            if (!mp_pose_parse(parts[piece - 1], text)) return 0;
            *mask |= 1u << (piece - 1);
        }
        if (separator) text = separator + 1;
    }
    return 1;
}

static uint64_t parse_key(const char *text) {
    if (strlen(text) != 16 || strspn(text, "0123456789abcdef") != 16) return 0;
    return strtoull(text, NULL, 16);
}

static uint32_t parse_number(const char *text) {
    if (!*text || strspn(text, "0123456789") != strlen(text)) return 0;
    uint64_t value = strtoull(text, NULL, 10);
    return value <= UINT32_MAX ? (uint32_t)value : 0;
}

const char *mp_field_capability(void) { return hook_ready ? "field1" : ""; }

void mp_field_message(int count, char *const *fields) {
    if (!hook_ready) return;
    if (count == 2 && !strcmp(fields[0], "WORLD") && !strcmp(fields[1], "ticks1")) {
        plat_mutex_lock(&field_lock);
        timed_ready = 1;
        plat_mutex_unlock(&field_lock);
        return;
    }
    if (count == 2 && !strcmp(fields[0], "WORLD") && !strcmp(fields[1], "focus1")) {
        plat_mutex_lock(&field_lock);
        focus_ready = 1;
        plat_mutex_unlock(&field_lock);
        return;
    }
    if (count == 2 && !strcmp(fields[0], "WORLD") && !strcmp(fields[1], "field1")) {
        __atomic_store_n(&room_ready, 1, __ATOMIC_RELEASE);
        rt_log("world: room accepted field enemy movement");
        return;
    }
    uint64_t stamp = 0;
    if ((count == 10 && !strcmp(fields[0], "WFOCUS")) || (count == 8 && !strcmp(fields[0], "WBOSS"))) {
        const char *text = fields[--count];
        if (!*text || strlen(text) > 15 || strspn(text,"0123456789") != strlen(text) ||
            !(stamp = strtoull(text, NULL, 10))) return;
    }
    int role = count == 4 && !strcmp(fields[0], "WROLE");
    int focused = count == 9 && !strcmp(fields[0], "WFOCUS");
    int update = focused || ((count == 5 || count == 7) && !strcmp(fields[0], "WPOSE"));
    int boss = count == 7 && !strcmp(fields[0], "WBOSS");
    if (!role && !update && !boss) return;
    uint64_t key = parse_key(fields[1]);
    uint32_t epoch = parse_number(fields[2]), revision = role ? 0 : parse_number(fields[3]);
    float pose[12];
    float parts[MP_BOSS_PARTS][12] = {{0}};
    unsigned phase = 0, action = 0, part_mask = 0;
    Animation animation = {0};
    Focus focus = {0};
    if (!key || !epoch || (role && strcmp(fields[3], "1") && strcmp(fields[3], "0")) || (!role && !revision)) return;
    if (update && (!mp_pose_parse(pose, fields[4]) ||
        ((count == 7 || (focused && strcmp(fields[5], "-"))) && !parse_animation(&animation, fields[5], fields[6])) ||
        (focused && (!parse_focus(&focus, fields[7], fields[8]) ||
                     (!strcmp(fields[5], "-") && strcmp(fields[6], "0"))))))
        return;
    if (boss) {
        if (strcmp(fields[4], "1") && strcmp(fields[4], "2")) return;
        phase = (unsigned)(fields[4][0] - '0');
        action = parse_number(fields[5]);
        if ((!boss_action(action) && strcmp(fields[5], "0")) || !parse_boss_poses(pose, parts, &part_mask, fields[6]))
            return;
    }
    plat_mutex_lock(&field_lock);
    Target *target = find_target(key);
    if (target && target->claimed) {
        if (role && epoch > target->epoch) {
            target->epoch = epoch;
            target->owner = fields[3][0] == '1';
            target->awaiting_restore = target->owner && target->applied_revision && !target->phase;
            target->revision = target->applied_revision = 0;
            target->received = 0;
            target->count = 0;
            target->clock = (MpMotionClock){0};
            target->sent = 0;
            target->animation = (Animation){0};
            target->focus = (Focus){0};
            rt_log("world: field actor %016" PRIx64 " epoch %u (%s)", key, epoch, target->owner ? "owner" : "follower");
        } else if (!role && (!focused || focus_ready) && boss == (target->phase != 0) && !target->owner && epoch == target->epoch &&
                   revision > target->revision &&
                   (!boss || (phase >= target->phase && (target->boss == MP_BOSS_COLGERA || (!action && !part_mask))))) {
            memcpy(target->pose, pose, sizeof pose);
            if (animation.command[0]) {
                animation.cue = target->animation.cue;
                if (strcmp(animation.command, target->animation.command) ||
                    animation.frame + 3.f < target->animation.frame)
                    animation.cue = ((uint64_t)epoch << 32) | revision;
            }
            target->animation = animation;
            target->focus = focus;
            if (target->stream_phase != phase || !!target->clock.source != !!stamp) target->count = 0;
            target->stream_phase = phase;
            target->action = action;
            target->part_mask = part_mask;
            if (boss) memcpy(target->part_pose, parts, sizeof parts);
            target->revision = revision;
            target->received = plat_now_ms();
            mp_motion_stamp(&target->clock, stamp, target->received);
            push_motion(target, stamp ? stamp : target->received);
        }
    }
    plat_mutex_unlock(&field_lock);
}

void mp_field_closed(void) {
    __atomic_store_n(&room_ready, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&player_active, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&position_filter, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&animation_filter, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&focus_filter, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&boss_controller, 0, __ATOMIC_RELEASE);
    plat_mutex_lock(&field_lock);
    focus_ready = timed_ready = 0;
    peer_actor = (Actor){0};
    active_peer = (Actor){0};
    memset(targets, 0, sizeof targets);
    next_target = 0;
    plat_mutex_unlock(&field_lock);
}

void mp_field_player_active(int active) {
    __atomic_store_n(&player_active, active, __ATOMIC_RELEASE);
}

int mp_pose_format(char *out, size_t space, const float pose[12]) {
    return snprintf(out, space, "%.4f,%.4f,%.4f,%.4f,%.4f,%.4f,%.4f,%.4f,%.4f,%.4f,%.4f,%.4f",
                    pose[0], pose[1], pose[2], pose[3], pose[4], pose[5], pose[6], pose[7], pose[8],
                    pose[9], pose[10], pose[11]);
}

static int format_boss(char out[MP_FIELD_PACKET], const Target *target, const float root[12]) {
    unsigned action = target->boss == MP_BOSS_COLGERA ? current_action(target->actor) : 0;
    int written = snprintf(out, MP_FIELD_PACKET, "WBOSS\t%016" PRIx64 "\t%" PRIu32 "\t%u\t%u\t",
                           target->key, target->epoch, target->phase, action);
    if (written <= 0 || written >= MP_FIELD_PACKET) return 0;
    written += mp_pose_format(out + written, MP_FIELD_PACKET - (size_t)written, root);
    for (unsigned piece = 0; piece < MP_BOSS_PARTS; piece++) {
        if (written >= MP_FIELD_PACKET - 3) return 0;
        out[written++] = ';';
        float pose[12];
        if (read_pose(pose, target->parts[piece]))
            written += mp_pose_format(out + written, MP_FIELD_PACKET - (size_t)written, pose);
        else out[written++] = '-';
    }
    if (written >= MP_FIELD_PACKET - 1) return 0;
    out[written++] = '\n';
    out[written] = 0;
    return written;
}

int mp_field_next(char out[MP_FIELD_PACKET], uint64_t now) {
    if (!__atomic_load_n(&room_ready, __ATOMIC_ACQUIRE)) return 0;
    plat_mutex_lock(&field_lock);
    int written = 0;
    int active = __atomic_load_n(&player_active, __ATOMIC_ACQUIRE);
    for (unsigned step = 0; step < CAPACITY; step++) {
        Target *target = &targets[next_target++ % CAPACITY];
        if (!target->key) continue;
        if (!active || !loaded_target(target, now)) {
            if (target->claimed) written = snprintf(out, MP_FIELD_PACKET, "WRELEASE\t%016" PRIx64 "\n", target->key);
            memset(target, 0, sizeof *target);
        } else if (!target->claimed || (!target->epoch && now - target->sent > ACTOR_TIMEOUT)) {
            const char *kind = target->boss == MP_BOSS_COLGERA ? "\tcolgera" : "\tqueen-gibdo";
            written = snprintf(out, MP_FIELD_PACKET, "WCLAIM\t%016" PRIx64 "%s\n", target->key,
                               target->phase ? kind : "");
            target->claimed = 1;
            target->sent = now;
        } else if (target->epoch && !target->owner && now - target->kept >= KEEP_MS && valid_actor(target->actor)) {
            if (target->applied_revision && fresh_follower(target, now))
                written = snprintf(out, MP_FIELD_PACKET, "WKEEP\t%016" PRIx64 "\t%" PRIu32 "\t%" PRIu32 "\n",
                                   target->key, target->epoch, target->applied_revision);
            else
                written = snprintf(out, MP_FIELD_PACKET, "WKEEP\t%016" PRIx64 "\n", target->key);
            target->kept = now;
        } else if (target->owner && !target->awaiting_restore && now - target->sent >= SEND_MS) {
            float pose[12];
            if (!read_pose(pose, target->actor)) continue;
            if (target->phase) {
                written = format_boss(out, target, pose);
                if (written && timed_ready) {
                    written--;
                    written += snprintf(out + written, MP_FIELD_PACKET - (size_t)written, "\t%" PRIu64 "\n", now);
                }
                target->sent = now;
                if (written) break;
                continue;
            }
            Animation animation = {0};
            if (!read_animation(&animation, target->actor)) animation = (Animation){0};
            Focus focus = focus_ready ? read_focus(target->actor) : (Focus){0};
            if (now - target->sent < STANDBY_MS && !memcmp(target->last_sent, pose, sizeof pose) &&
                !memcmp(&focus, &target->last_focus, sizeof focus) &&
                !strcmp(animation.command, target->last_animation.command) && animation.frame == target->last_animation.frame)
                continue;
            written = snprintf(out, MP_FIELD_PACKET, "%s\t%016" PRIx64 "\t%" PRIu32 "\t",
                               focus_ready ? "WFOCUS" : "WPOSE", target->key, target->epoch);
            if (written > 0 && written < MP_FIELD_PACKET)
                written += mp_pose_format(out + written, MP_FIELD_PACKET - (size_t)written, pose);
            if (written > 0 && written < MP_FIELD_PACKET) {
                size_t space = MP_FIELD_PACKET - (size_t)written;
                if (focus_ready) {
                    char point[64] = "-";
                    if (focus.kind != FOCUS_NONE)
                        snprintf(point, sizeof point, "%.3f,%.3f,%.3f", focus.point[0], focus.point[1], focus.point[2]);
                    if (animation.command[0])
                        written += snprintf(out + written, space, "\t%s\t%.3f", animation.command, animation.frame);
                    else written += snprintf(out + written, space, "\t-\t0");
                    if (written > 0 && written < MP_FIELD_PACKET)
                        written += snprintf(out + written, MP_FIELD_PACKET - (size_t)written, "\t%s\t%s",
                                            focus_names[focus.kind], point);
                    if (written > 0 && written < MP_FIELD_PACKET) {
                        if (timed_ready)
                            written += snprintf(out + written, MP_FIELD_PACKET - (size_t)written, "\t%" PRIu64 "\n", now);
                        else written += snprintf(out + written, MP_FIELD_PACKET - (size_t)written, "\n");
                    }
                } else if (animation.command[0])
                    written += snprintf(out + written, space, "\t%s\t%.3f\n", animation.command, animation.frame);
                else
                    written += snprintf(out + written, space, "\n");
            }
            target->sent = now;
            memcpy(target->last_sent, pose, sizeof pose);
            target->last_animation = animation;
            target->last_focus = focus;
        }
        if (written) break;
    }
    plat_mutex_unlock(&field_lock);
    return written > 0 && written < MP_FIELD_PACKET;
}

static void restore(Cpu *c, Follower *follower) {
    if (valid_actor(follower->actor)) {
        uint64_t component = follower->focus_applied ? combat_component(follower->actor) : 0;
        if (component) rt_call(c, 0x7000ed8330ull, 2, component, (uint64_t)0);
        rt_call(c, 0x70007fc9e0ull, 2, follower->actor.actor, pause_name);
        uint64_t body = rt_call(c, 0x7001346e94ull, 1, follower->actor.actor);
        if (body && body == follower->body && follower->motion != 2)
            rt_call(c, 0x7000e8be30ull, 2, body, (uint64_t)follower->motion);
    }
    memset(follower, 0, sizeof *follower);
}

static Follower *follow(Cpu *c, Actor actor) {
    Follower *free = NULL;
    for (unsigned i = 0; i < CAPACITY; i++) {
        if (matching_actor(followers[i].actor, actor)) return &followers[i];
        if (!followers[i].actor.actor && !free) free = &followers[i];
    }
    if (!free || !valid_actor(actor)) return NULL;
    uint64_t body = rt_call(c, 0x7001346e94ull, 1, actor.actor), flags;
    if (!body || !plat_mem_read(body + BODY_FLAGS, &flags, sizeof flags) || (flags & 0x100)) return NULL;
    unsigned motion = flags & 0x40 ? 0 : (flags & 0x80 ? 1 : 2);
    rt_call(c, 0x70008aa77cull, 3, actor.actor, pause_name, (uint64_t)AI_PAUSE);
    if (motion != 2) rt_call(c, 0x7000e8be30ull, 2, body, (uint64_t)2);
    *free = (Follower){.actor = actor, .body = body, .motion = motion};
    return free;
}

static void apply_focus(Cpu *c, Follower *follower, const Focus *focus, Actor peer, uint64_t stack) {
    if (focus->kind == FOCUS_LEGACY && !follower->focus_applied) return;
    uint64_t component = combat_component(follower->actor);
    if (!component) return;
    unsigned char current_kind;
    Actor current = combat_victim(component, &current_kind);
    if (focus->kind <= FOCUS_NONE) {
        if (current_kind) rt_call(c, 0x7000ed8330ull, 2, component, (uint64_t)0);
        follower->focus_applied = 0;
        return;
    }
    uint64_t actor = focus->kind == FOCUS_SELF ? game_player_actor() :
                     focus->kind == FOCUS_PEER && valid_actor(peer) ? peer.actor : 0;
    uint64_t info = component + 0x28;
    c->sp = stack;
    if (actor) {
        // OneShotTargetSetFromActor takes a process link and its native update options. Acquire and
        // release the temporary link with the game's helpers so actor deletion can invalidate it.
        if (current.actor != actor || follower->focus_applied != focus->kind) {
            struct {
                uint64_t vtable, record;
                uint32_t generation;
                uint8_t enabled, flags[3];
            } link = {.generation = UINT32_MAX, .enabled = 1};
            // The room supplies the observed coordinates. Asking the follower's own perception to
            // update this slot can replace a remote target with the local player during a swing.
            struct { uint8_t update[4]; uint32_t sense; } options = {0};
            memcpy((void *)(uintptr_t)stack, &link, sizeof link);
            memcpy((void *)(uintptr_t)(stack + 32), &options, sizeof options);
            if (!rt_call(c, 0x7000809eccull, 3, stack, actor, (uint64_t)0)) return;
            room_focus_command = 1;
            rt_call(c, 0x70006d9d44ull, 3, info, stack, stack + 32);
            room_focus_command = 0;
            rt_call(c, 0x70009de880ull, 1, stack);
            if (combat_victim(component, &current_kind).actor != actor) return;
        }
        // The paused observer's perception can retain an older point even with the correct actor
        // linked. QueryTargetGetTargetPosActor reads this position from the main slot.
        memcpy((void *)(uintptr_t)(info + 0x20), focus->point, sizeof focus->point);
        follower->focus_applied = focus->kind;
        return;
    }
    // A client without a native actor for that participant can still aim at the authoritative point.
    if (current_kind == 1) {
        // Keep the live positional slot while the player moves. Recreating it for each new point
        // clears it briefly, which can drop the enemy's aim in the middle of an attack.
        memcpy((void *)(uintptr_t)(info + 0x98), focus->point, sizeof focus->point);
        follower->focus_applied = FOCUS_POINT;
        return;
    }
    const float rotation[9] = {1,0,0,0,1,0,0,0,1};
    const float offset[3] = {0};
    memcpy((void *)(uintptr_t)stack, focus->point, sizeof focus->point);
    memcpy((void *)(uintptr_t)(stack + 16), rotation, sizeof rotation);
    memcpy((void *)(uintptr_t)(stack + 64), offset, sizeof offset);
    rt_call(c, 0x700103b1a8ull, 4, info, stack, stack + 16, stack + 64);
    follower->focus_applied = FOCUS_POINT;
}

static void native_target_request(Cpu *c) {
    uint64_t slot = c->x[17];
    c->x[16] = 0;
    if (room_focus_command || !(__atomic_load_n(&focus_filter, __ATOMIC_ACQUIRE) & filter_bit(slot))) return;
    uint64_t now = plat_now_ms();
    Actor actor = {0}, peer;
    Focus focus = {0};
    plat_mutex_lock(&field_lock);
    peer = active_peer;
    for (unsigned i = 0; i < CAPACITY; i++) {
        const Target *target = &targets[i];
        if (target->phase || target->defeated || !target->focus.kind || !target->applied_revision ||
            !fresh_follower(target, now)) continue;
        uint64_t component = combat_component(target->actor);
        if (component && slot == component + 0x28) {
            float pose[12];
            sample_motion(target, now, pose, NULL, &focus);
            actor = target->actor;
            break;
        }
    }
    plat_mutex_unlock(&field_lock);
    if (!focus.kind) return;
    // Some native perception paths clear or replace the slot before calling this setter. Finish
    // their request with the room target on this tick, including an explicit positional target.
    Cpu prior = *c;
    Follower current = {.actor = actor, .focus_applied = focus.kind};
    apply_focus(c, &current, &focus, peer, (prior.sp - 128) & ~15ull);
    *c = prior;
    c->x[16] = 1;
}

static void apply_animation(Cpu *c, Follower *follower, const Animation *animation, uint64_t stack, uint64_t now) {
    if (!animation->command[0]) return;
    Animation local;
    if (!read_animation(&local, follower->actor)) return;
    int new_cue = follower->animation_cue != animation->cue;
    follower->animation_cue = animation->cue;
    if (!strcmp(local.command, animation->command)) {
        if (fabsf(local.frame - animation->frame) < 4.f) {
            follower->drift_since = 0;
            return;
        }
        // Allow a local loop boundary to catch up. Re-seek a sustained phase error, including
        // two swings using the same AS name on opposite sides of an ownership change.
        if (!new_cue) {
            if (!follower->drift_since) follower->drift_since = now;
            if (now - follower->drift_since < 130) return;
        }
    }
    follower->drift_since = 0;
    struct {
        uint64_t actor, name;
        uint32_t index;
        float speed, frame, blend;
        uint64_t flags, action;
    } request = {follower->actor.actor, stack + 48, 0, 1.f, animation->frame, -1.f, 0, 0};
    _Static_assert(sizeof request == 48, "1.2.1 AS command arguments");
    memcpy((void *)(uintptr_t)stack, &request, sizeof request);
    memcpy((void *)(uintptr_t)request.name, animation->command, strlen(animation->command) + 1);
    c->sp = stack;
    room_animation_command = 1;
    rt_call(c, 0x70006b4fd0ull, 2, stack, (uint64_t)0);
    room_animation_command = 0;
}

static void apply(Cpu *c) {
    if (__atomic_exchange_n(&applying, 1, __ATOMIC_ACQUIRE)) return;
    uint64_t now = plat_now_ms();
    if (now < apply_at) {
        __atomic_store_n(&applying, 0, __ATOMIC_RELEASE);
        return;
    }
    apply_at = now + APPLY_MS;
    struct { Actor actor; float pose[12]; Animation animation; Focus focus; } desired[CAPACITY];
    unsigned count = 0;
    struct { uint64_t key; uint32_t epoch; } promoting[CAPACITY];
    unsigned promotions = 0;
    Actor local_ai[CAPACITY];
    unsigned local_ai_count = 0;
    uint64_t filter = 0, animation_models = 0, focus_slots = 0, controller = 0;
    plat_mutex_lock(&field_lock);
    Actor peer = focus_ready && __atomic_load_n(&player_active, __ATOMIC_ACQUIRE) ? peer_actor : (Actor){0};
    for (unsigned i = 0; i < CAPACITY; i++) {
        Target *target = &targets[i];
        if (peer.actor && target->present && !target->phase && !target->defeated && !fresh_follower(target, now))
            local_ai[local_ai_count++] = target->actor;
        if (target->awaiting_restore) {
            promoting[promotions].key = target->key;
            promoting[promotions++].epoch = target->epoch;
        }
        if (!fresh_follower(target, now)) continue;
        if (target->phase || target->defeated) {
            // A defeated actor keeps applying the room's root while its own death effect runs.
            if (!valid_actor(target->actor)) continue;
            filter |= filter_bit(target->actor.actor);
            if (target->boss == MP_BOSS_COLGERA) controller = read_controller(target->actor);
            for (unsigned piece = 0; piece < MP_BOSS_PARTS; piece++)
                if (target->parts[piece].actor && (target->part_mask & (1u << piece)))
                    filter |= filter_bit(target->parts[piece].actor);
            continue;
        }
        desired[count].actor = target->actor;
        sample_motion(target, now, desired[count].pose, &desired[count].animation, &desired[count].focus);
        count++;
    }
    plat_mutex_unlock(&field_lock);
    Cpu prior = *c;
    float peer_matrix[12];
    if (!drive_peer(c, peer, now, peer_matrix)) {
        // The native actor may outlive its room participant. Release only enemies still targeting
        // that specific actor, which the local game can otherwise keep pursuing after departure.
        for (unsigned i = 0; i < local_ai_count; i++) {
            uint64_t component = combat_component(local_ai[i]);
            unsigned char kind;
            if (matching_actor(combat_victim(component, &kind), peer))
                rt_call(c, 0x7000ed8330ull, 2, component, (uint64_t)0);
        }
        peer = (Actor){0};
    }
    plat_mutex_lock(&field_lock);
    active_peer = peer;
    if (peer.actor) {
        memcpy(active_peer_matrix, peer_matrix, sizeof active_peer_matrix);
        peer_pose_at = now;
        filter |= filter_bit(peer.actor);
    }
    plat_mutex_unlock(&field_lock);
    for (unsigned i = 0; i < CAPACITY; i++) {
        Follower *follower = &followers[i];
        if (!follower->actor.actor) continue;
        unsigned k = 0;
        while (k < count && !matching_actor(follower->actor, desired[k].actor)) k++;
        if (k == count) restore(c, follower);
    }
    if (promotions) {
        // A promoted client first releases the replayed target and resumes native AI on the game
        // thread. Publishing earlier can send the previous owner's target back under the new epoch.
        plat_mutex_lock(&field_lock);
        for (unsigned i = 0; i < promotions; i++) {
            Target *target = find_target(promoting[i].key);
            if (target && target->epoch == promoting[i].epoch) target->awaiting_restore = 0;
        }
        plat_mutex_unlock(&field_lock);
    }
    for (unsigned i = 0; i < count; i++) {
        Actor actor = desired[i].actor;
        if (!valid_actor(actor)) continue;
        Follower *follower = follow(c, actor);
        if (!follower) continue;
        filter |= filter_bit(actor.actor);
        uint64_t stack = (prior.sp - 128) & ~15ull;
        memcpy((void *)(uintptr_t)stack, desired[i].pose, sizeof desired[i].pose);
        c->sp = stack;
        rt_call(c, 0x7000e8daf0ull, 3, actor.actor, stack, (uint64_t)0);
        rt_call(c, 0x7000e655d8ull, 3, actor.actor, stack + 3 * sizeof(float), (uint64_t)0);
        apply_focus(c, follower, &desired[i].focus, peer, stack);
        if (desired[i].focus.kind) {
            uint64_t component = combat_component(actor);
            if (component) focus_slots |= filter_bit(component + 0x28);
        }
        apply_animation(c, follower, &desired[i].animation, stack, now);
        if (desired[i].animation.command[0]) {
            uint64_t model = animation_model(actor);
            if (model) animation_models |= filter_bit(model);
        }
        c->sp = prior.sp;
    }
    *c = prior;
    __atomic_store_n(&position_filter, filter, __ATOMIC_RELEASE);
    __atomic_store_n(&animation_filter, animation_models, __ATOMIC_RELEASE);
    __atomic_store_n(&focus_filter, focus_slots, __ATOMIC_RELEASE);
    __atomic_store_n(&boss_controller, controller, __ATOMIC_RELEASE);
    __atomic_store_n(&applying, 0, __ATOMIC_RELEASE);
}

static void actor_update(Cpu *c) {
    apply(c);
    memcpy(&c->x[0], (const void *)(uintptr_t)(c->x[0] + 0xa8), sizeof c->x[0]);
}

static const float *follower_pose(const Target *target, uint64_t actor, uint64_t now, float sampled[12]) {
    if (target->actor.actor == actor && valid_actor(target->actor)) {
        sample_motion(target, now, sampled, NULL, NULL);
        return sampled;
    }
    if (!target->phase) return NULL;
    for (unsigned piece = 0; piece < MP_BOSS_PARTS; piece++) {
        Actor part = target->parts[piece];
        if (part.actor == actor && valid_actor(part) && sample_piece(target, now, (int)piece, sampled, NULL, NULL))
            return sampled;
    }
    return NULL;
}

static int copy_commit(Cpu *c) {
    uint64_t actor = c->x[17];
    if (!(__atomic_load_n(&position_filter, __ATOMIC_ACQUIRE) & filter_bit(actor))) return 0;
    uint64_t now = plat_now_ms();
    int replaced = 0;
    plat_mutex_lock(&field_lock);
    if (active_peer.actor == actor && peer_pose_at && mp_motion_age(now, peer_pose_at) < 90 && valid_actor(active_peer)) {
        memcpy((void *)(uintptr_t)c->x[21], active_peer_matrix, sizeof active_peer_matrix);
        plat_mutex_unlock(&field_lock);
        return 1;
    }
    for (unsigned i = 0; i < CAPACITY; i++) {
        Target *target = &targets[i];
        if (!fresh_follower(target, now)) continue;
        float sampled[12];
        const float *pose = follower_pose(target, actor, now, sampled);
        if (!pose) continue;
        float matrix[12] = {pose[3], pose[4], pose[5], pose[0],
                            pose[6], pose[7], pose[8], pose[1],
                            pose[9], pose[10], pose[11], pose[2]};
        memcpy((void *)(uintptr_t)c->x[21], matrix, sizeof matrix);
        if (actor == target->actor.actor) target->applied_revision = target->revision;
        replaced = 1;
        break;
    }
    plat_mutex_unlock(&field_lock);
    return replaced;
}

static void boss_request(Cpu *c) {
    uint32_t *request = (uint32_t *)(uintptr_t)c->sp;
    c->x[8] = request[18];
    if (request[18] || !c->x[17] || c->x[17] != __atomic_load_n(&boss_controller, __ATOMIC_ACQUIRE) ||
        !boss_action(request_action(request))) return;
    uint64_t now = plat_now_ms();
    plat_mutex_lock(&field_lock);
    for (unsigned i = 0; i < CAPACITY; i++) {
        const Target *target = &targets[i];
        if (!target->phase || target->boss != MP_BOSS_COLGERA || !target->action ||
            !fresh_follower(target, now) || !valid_actor(target->actor) ||
            read_controller(target->actor) != c->x[17]) continue;
        if (request[10] == 0x11c) request[19] = target->action;
        else request[10] = target->action;
        break;
    }
    plat_mutex_unlock(&field_lock);
}

static void move_commit(Cpu *c) {
    uint32_t x = (uint32_t)(c->v[0] >> 96);
    if (copy_commit(c)) memcpy(&x, (const void *)(uintptr_t)(c->x[21] + 12), sizeof x);
    c->v[0] = x;
}

static void load_commit(Cpu *c) {
    copy_commit(c);
    uint32_t x;
    memcpy(&x, (const void *)(uintptr_t)(c->x[21] + 12), sizeof x);
    c->v[0] = x;
}

void mp_field_init(void) {
    if (rt_game_version != 121) return;
    int patch = rt_patch_set("world_field");
    uint8_t *page = rt_patch_page();
    if (patch < 0 || !page || !rt_patch_enabled(patch)) return;
    rt_register_host((uint64_t)(uintptr_t)(page + 0xf50), actor_update);
    rt_register_host((uint64_t)(uintptr_t)(page + 0xf48), move_commit);
    rt_register_host((uint64_t)(uintptr_t)(page + 0xf4c), load_commit);
    rt_register_host((uint64_t)(uintptr_t)(page + 0xf54), boss_request);
    rt_register_host((uint64_t)(uintptr_t)(page + 0xf58), native_animation_request);
    rt_register_host((uint64_t)(uintptr_t)(page + 0xf5c), native_target_request);
    hook_ready = 1;
}
