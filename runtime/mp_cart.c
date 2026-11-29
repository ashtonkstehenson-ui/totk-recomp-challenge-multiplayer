// Native map-placed physics props in 1.2.1. The room identifies each by its placement hash and type.
// Each client resolves the placement against its own loaded actors and physics world.
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "host.h"
#include "input.h"
#include "mp_cart.h"
#include "mp_motion.h"
#include "net_mp.h"
#include "platform/platform.h"

enum { CART_SLOTS = 64, LOCAL_TIMEOUT = 900, SEND_MS = 50, REST_MS = 700, POSE_HISTORY = 12 };
enum { CART_UNBOUND, CART_FREE, CART_SELF, CART_PEER };
typedef struct { uint64_t at; float pose[12], rotation[4]; } PropPose;
typedef struct {
    uint64_t key, seen, sampled, sent, moving, reply_due;
    uint64_t received;
    uint64_t group, released_at;
    MpFieldActor local;
    char kind[64];
    uint32_t token, epoch, revision, preview_revision, sampled_epoch;
    uint64_t recall_retry_at;
    int role, confirmed, ack_sent, close_enough, holding, recalling, ambiguous, peer_near, contact;
    float target[12], pose[12], motion_anchor[12];
    float velocity[6], target_velocity[6], sent_pose[12];
} Cart;

typedef struct {
    PropPose samples[POSE_HISTORY];
    unsigned head, count;
    MpMotionClock clock;
} CartHistory;

static PlatMutex cart_lock = PLAT_MUTEX_INIT;
static Cart carts[CART_SLOTS];
// Network history stays in its slot while the game thread copies live body bindings.
static CartHistory histories[CART_SLOTS];
// Recently moved placements the room knows about before this client loads its native actors.
static struct StoredProp {
    uint64_t key, at;
    uint32_t revision;
    char kind[64];
    float pose[12];
} stored[CART_SLOTS];
static uint32_t next_token;
static unsigned cursor;
static int prefer_bond = 1;
static int enabled, props_enabled, recall_enabled;
static const uint64_t force_matrix = 0x70006ba86cull, main_body = 0x7001346e94ull;
static const uint64_t motion_type = 0x70006ab438ull, change_motion = 0x7000e8be30ull;
static const uint64_t linear_velocity = 0x7000acc874ull, angular_velocity = 0x7000acc65cull;
enum { PHIVE_KEYFRAMED = 1, PHIVE_DYNAMIC = 2 };

// These entries belong to the game thread. A room disconnect cannot strand a body in keyframed mode.
static struct {
    Cart binding;
    uint64_t body;
} driven[CART_SLOTS];
static unsigned driven_count;
static void bonds_reset(void);
static void bonds_tick(Cpu *cpu, const Cart *local, unsigned count, uint64_t now);

static Cart *find_cart(uint64_t key) {
    for (unsigned i = 0; i < CART_SLOTS; i++)
        if (carts[i].key == key) return &carts[i];
    return NULL;
}

static int near_pose(const float a[12], const float b[12], float metres, float rotation_error) {
    float distance2 = 0, rotation2 = 0;
    for (unsigned i = 0; i < 3; i++) distance2 += (a[i]-b[i]) * (a[i]-b[i]);
    for (unsigned i = 3; i < 12; i++) rotation2 += (a[i]-b[i]) * (a[i]-b[i]);
    // Squared Frobenius distance between rotations equals 8 sin^2(angle/2).
    return distance2 <= metres*metres && rotation2 <= rotation_error;
}

int mp_cart_kind(const char *name) {
    if (!strcmp(name, "SpObj_Cart_A_01")) return 1;
    if (!__atomic_load_n(&props_enabled, __ATOMIC_ACQUIRE)) return 0;
    return (!strncmp(name,"SpObj_",6) && !strstr(name,"Capsule") && !strstr(name,"_Static")) ||
           !strncmp(name,"AsbObj_Wood",11) || !strncmp(name,"AsbObj_WhiteWood",16) ||
           (!strncmp(name,"Obj_Tree",8) && (strstr(name,"FallenTree") || strstr(name,"_Trunk"))) ||
           !strncmp(name,"Obj_FireWoodBundle",18);
}

static int local_cart(const Cart *cart) {
    char name[64];
    size_t length = strlen(cart->kind) + 1;
    uint64_t actor = cart->local.actor, name_at, placement, key;
    uint32_t id, state;
    return actor && plat_mem_read(actor + 0x10, &id, sizeof id) && id == cart->local.generation &&
           plat_mem_read(actor + 0x24, &state, sizeof state) && state == 4 &&
           plat_mem_read(actor + 0x18, &name_at, sizeof name_at) && name_at &&
           plat_mem_read(name_at, name, length) && !memcmp(name, cart->kind, length) &&
           plat_mem_read(actor + 0x370, &placement, sizeof placement) && placement &&
           plat_mem_read(placement + 0x88, &key, sizeof key) && key == cart->key;
}

static void read_matrix(float pose[12], const float m[12]) {
    for (unsigned i = 0; i < 3; i++) {
        pose[i] = m[4*i+3];
        memcpy(pose + 3+3*i, m + 4*i, 3*sizeof(float));
    }
}

static void stop_body(Cpu *cpu, uint64_t body) {
    float zero[3] = {0};
    rt_call(cpu, linear_velocity, 2, body, (uint64_t)(uintptr_t)zero);
    rt_call(cpu, angular_velocity, 2, body, (uint64_t)(uintptr_t)zero);
}

static void force_pose(Cpu *cpu, uint64_t actor, const float pose[12]) {
    float matrix[12];
    for (unsigned i = 0; i < 3; i++) {
        memcpy(matrix + 4*i, pose + 3 + 3*i, 3*sizeof(float));
        matrix[4*i+3] = pose[i];
    }
    rt_call(cpu, force_matrix, 3, actor, (uint64_t)(uintptr_t)matrix, (uint64_t)0);
}

static void drive_body(Cpu *cpu, const Cart *cart, uint64_t body) {
    for (unsigned i = 0; i < driven_count; i++)
        if (driven[i].binding.token == cart->token && driven[i].body == body) {
            driven[i].binding.received = cart->received;
            memcpy(driven[i].binding.target_velocity, cart->target_velocity, sizeof cart->target_velocity);
            return;
        }
    if (driven_count == CART_SLOTS || rt_call(cpu, motion_type, 1, body) != PHIVE_DYNAMIC) return;
    stop_body(cpu, body);
    rt_call(cpu, change_motion, 2, body, (uint64_t)PHIVE_KEYFRAMED);
    driven[driven_count].binding = *cart;
    driven[driven_count++].body = body;
}

static void release_bodies(Cpu *cpu, const Cart *local, unsigned count) {
    for (unsigned i = 0; i < driven_count;) {
        unsigned j = 0;
        while (j < count && !(local[j].token == driven[i].binding.token &&
               (local[j].preview_revision || local[j].role == CART_PEER ||
                (local[j].role == CART_FREE && (!local[j].confirmed || local[j].peer_near))))) j++;
        if (j < count) { i++; continue; }
        if (local_cart(&driven[i].binding) &&
            rt_call(cpu, main_body, 1, driven[i].binding.local.actor) == driven[i].body &&
            rt_call(cpu, motion_type, 1, driven[i].body) == PHIVE_KEYFRAMED) {
            const Cart *state = &driven[i].binding;
            for (unsigned k = 0; k < count; k++) {
                if (local[k].token != state->token) continue;
                state = &local[k];
                if (state->role == CART_SELF && !state->holding) force_pose(cpu, state->local.actor, state->target);
                break;
            }
            rt_call(cpu, change_motion, 2, driven[i].body, (uint64_t)PHIVE_DYNAMIC);
            // A local ability drives the motion from here. The previous owner's velocities can
            // point in the opposite direction to the native Recall trajectory.
            if (state->role != CART_SELF || !state->holding) {
                if (mp_motion_age(plat_now_ms(), state->received) < 550) {
                    rt_call(cpu, linear_velocity, 2, driven[i].body, (uint64_t)(uintptr_t)state->target_velocity);
                    rt_call(cpu, angular_velocity, 2, driven[i].body, (uint64_t)(uintptr_t)(state->target_velocity+3));
                } else stop_body(cpu, driven[i].body);
            }
        }
        driven[i] = driven[--driven_count];
    }
}

void mp_cart_reset(void) {
    plat_mutex_lock(&cart_lock);
    __atomic_store_n(&enabled, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&props_enabled, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&recall_enabled, 0, __ATOMIC_RELEASE);
    bonds_reset();
    memset(carts, 0, sizeof carts);
    memset(stored, 0, sizeof stored);
    plat_mutex_unlock(&cart_lock);
}

void mp_cart_seen(uint64_t key, MpFieldActor local, const char *kind, uint64_t now) {
    if (!key || key == UINT64_MAX || strlen(kind) >= sizeof carts[0].kind || !__atomic_load_n(&enabled, __ATOMIC_ACQUIRE)) return;
    plat_mutex_lock(&cart_lock);
    Cart *cart = find_cart(key);
    if (!cart) cart = find_cart(0);
    if (cart) {
        if (cart->key && cart->seen == now && cart->local.actor != local.actor) {
            cart->ambiguous = 1;
        } else {
            if (!cart->key || cart->ambiguous || cart->local.actor != local.actor ||
                cart->local.generation != local.generation) {
                if (++next_token == 0) ++next_token;
                histories[cart-carts] = (CartHistory){0};
                *cart = (Cart){.key = key, .local = local, .token = next_token};
                memcpy(cart->kind, kind, strlen(kind)+1);
                for (unsigned i = 0; i < CART_SLOTS; i++) {
                    if (stored[i].key != key || strcmp(stored[i].kind, kind)) continue;
                    memcpy(cart->target, stored[i].pose, sizeof cart->target);
                    cart->preview_revision = stored[i].revision;
                    stored[i].key = 0;
                    break;
                }
            }
            cart->seen = now;
        }
    }
    plat_mutex_unlock(&cart_lock);
}

static void playback_pose(const Cart *cart, uint64_t now, float result[12]) {
    const CartHistory *history = &histories[cart-carts];
    if (cart->role != CART_PEER || !history->count) {
        memcpy(result, cart->target, sizeof cart->target);
        return;
    }
    uint64_t at = mp_motion_time(&history->clock, now, 75);
    unsigned slot = (history->head + POSE_HISTORY - history->count) % POSE_HISTORY;
    const PropPose *a = &history->samples[slot];
    for (unsigned n = 1; n < history->count && at > a->at; n++) {
        slot = (slot+1) % POSE_HISTORY;
        const PropPose *b = &history->samples[slot];
        if (at < b->at) {
            mp_pose_blend(a->pose, a->rotation, b->pose, b->rotation,
                          (float)(at-a->at)/(float)(b->at-a->at), result);
            return;
        }
        a = b;
    }
    memcpy(result, a->pose, sizeof a->pose);
}

static uint64_t pointer_at(uint64_t at) {
    uint64_t value = 0;
    return plat_mem_read(at, &value, sizeof value) ? value : 0;
}

static MpFieldActor recall_target(void) {
    MpFieldActor none = {0};
    // SeqQueryIsReverseRecorderRewinding reads this bit only while time is running backwards.
    uint64_t state = pointer_at(0x70046cd480ull), flags;
    if (!state || !plat_mem_read(state + 0x610, &flags, sizeof flags) || !(flags & (1ull << 55))) return none;
    // QuerySpecialPowerIsRewindingByReverseRecorder reads mode 4 and the transmitter's target ActorLink.
    uint64_t player = game_player_actor(), table = player ? pointer_at(player + 0x228) : 0;
    uint64_t power = table ? pointer_at(table + 0x120) : 0;
    uint32_t mode, expected, generation, life, current;
    if (!power || !plat_mem_read(power + 0x420, &mode, 4) || mode != 4) return none;
    uint64_t entry = pointer_at(power + 0x2f8);
    if (!entry || !plat_mem_read(power + 0x300, &expected, 4) || expected == UINT32_MAX ||
        !plat_mem_read(entry + 0x48, &generation, 4) || generation != expected) return none;
    MpFieldActor target = {.actor = pointer_at(entry + 0x40)};
    if (!target.actor || !plat_mem_read(target.actor + 0x10, &target.generation, 4) ||
        !plat_mem_read(target.actor + 0x24, &life, 4) || life != 4 ||
        pointer_at(power + 0x2f8) != entry || pointer_at(entry + 0x40) != target.actor ||
        !plat_mem_read(power + 0x300, &current, 4) || current != expected ||
        !plat_mem_read(entry + 0x48, &generation, 4) || generation != expected) return none;
    return target;
}

static void sample_cart(Cpu *cpu, const Cart *copy, const float player[3], const float *peer, uint64_t now,
                        int holding, MpFieldActor recall) {
    if (!local_cart(copy)) return;
    Cpu saved = *cpu;
    uint64_t body = rt_call(cpu, main_body, 1, copy->local.actor);
    *cpu = saved;
    rt_fpcr_sync(cpu);
    uint64_t body_flags;
    float root[12], matrix[12], physical[12];
    if (!body || !plat_mem_read(body + 0x68, &body_flags, sizeof body_flags) || (body_flags & 0x100) ||
        !plat_mem_read(body + 0x98, matrix, sizeof matrix) ||
        !plat_mem_read(copy->local.actor + 0x2b4, root, sizeof root) || !local_cart(copy)) return;
    read_matrix(physical, matrix);
    if (!mp_pose_valid(root) || !mp_pose_valid(physical)) return;
    if (!copy->sampled) {
        unsigned motion = (unsigned)rt_call(cpu, motion_type, 1, body);
        *cpu = saved;
        rt_fpcr_sync(cpu);
        if (motion != PHIVE_DYNAMIC) return;
    }
    float speed[6] = {0};
    // Phive caches linear velocity at 0xf8 and angular at 0x104 on a live rigid body.
    if (!plat_mem_read(body + 0xf8, speed, sizeof speed)) return;
    for (unsigned i = 0; i < 6; i++) if (!isfinite(speed[i]) || fabsf(speed[i]) > 512.f) return;
    float dx = root[0]-player[0], dy = root[1]-player[1], dz = root[2]-player[2];
    int close = dx*dx + dy*dy + dz*dz < 144.f;
    uint64_t component=0, receiver=0, group=0, flags=0, group_flags=0;
    if (plat_mem_read(copy->local.actor+0x228, &component, 8) && component &&
        plat_mem_read(component+0x480, &receiver, 8) && receiver) {
        plat_mem_read(receiver+0x20, &flags, 8);
        if (plat_mem_read(receiver+0x28, &group, 8) && group) plat_mem_read(group+0x878, &group_flags, 8);
    }
    // The native SpecialPowerReceiver distinguishes the grabbed prop and its connected assembly.
    holding = holding && ((flags & (1ull << 16)) || (group_flags & 1));
    int recalling = recall.actor == copy->local.actor && recall.generation == copy->local.generation;
    holding |= recalling;
    float local_dist = sqrtf(dx*dx + dy*dy + dz*dz);
    int peer_near = 0;
    if (peer && !holding) {
        float px=root[0]-peer[3], py=root[1]-peer[7], pz=root[2]-peer[11];
        float peer_dist = sqrtf(px*px+py*py+pz*pz);
        peer_near = peer_dist < 4.5f && peer_dist+.25f < local_dist;
    }
    plat_mutex_lock(&cart_lock);
    Cart *cart = find_cart(copy->key);
    if (!cart || cart->token != copy->token || cart->ambiguous || cart->revision != copy->revision) {
        plat_mutex_unlock(&cart_lock);
        return;
    }
    if (!cart->sampled || !near_pose(cart->motion_anchor, root, .014f, .0006f)) {
        memcpy(cart->motion_anchor, root, sizeof root);
        cart->moving = now;
    }
    cart->sampled = now;
    cart->group = group;
    cart->sampled_epoch = cart->epoch;
    cart->close_enough = close && !peer_near;
    cart->holding = holding;
    cart->recalling = recalling;
    if (!recalling) cart->recall_retry_at = 0;
    cart->contact = !peer_near && local_dist < 2.75f;
    cart->peer_near = peer_near;
    memcpy(cart->pose, root, sizeof root);
    memcpy(cart->velocity, speed, sizeof speed);
    // The chassis and root must both reach the snapshot on a later native physics step.
    int agrees = near_pose(root, cart->target, .09f, .012f) && near_pose(physical, cart->target, .09f, .012f);
    int recovering = cart->preview_revision || (cart->role == CART_FREE && (!cart->confirmed || peer_near));
    int follow = cart->role == CART_PEER || recovering;
    float desired[12];
    playback_pose(cart, now, desired);
    int move = follow && (!near_pose(root, desired, .001f, .000002f) ||
                          !near_pose(physical, desired, .001f, .000002f));
    if (follow && agrees) cart->confirmed = 1;
    plat_mutex_unlock(&cart_lock);
    if ((copy->role == CART_PEER || (recovering && (move || peer_near))) && local_cart(copy)) {
        drive_body(cpu, copy, body);
        *cpu = saved;
        rt_fpcr_sync(cpu);
    }
    if (move && local_cart(copy)) {
        // ActorBase::forceSetMatrix hands the complete root transform to the actor's components.
        // The real cart stays in the simulation with its existing rigid bodies and contacts.
        force_pose(cpu, copy->local.actor, desired);
        *cpu = saved;
        rt_fpcr_sync(cpu);
    }
}

void mp_cart_apply(Cpu *cpu) {
    if (!__atomic_load_n(&enabled, __ATOMIC_ACQUIRE) && !driven_count) return;
    float player[3];
    uint64_t now = plat_now_ms();
    Cart local[CART_SLOTS];
    unsigned count = 0;
    if (__atomic_load_n(&enabled, __ATOMIC_ACQUIRE) && game_player_pos(player)) {
        plat_mutex_lock(&cart_lock);
        for (unsigned i = 0; i < CART_SLOTS; i++) {
            Cart *cart = &carts[i];
            if (cart->key && !cart->ambiguous && mp_motion_age(now, cart->seen) < LOCAL_TIMEOUT)
                local[count++] = *cart;
        }
        plat_mutex_unlock(&cart_lock);
    }
    if (driven_count) {
        Cpu saved = *cpu;
        release_bodies(cpu, local, count);
        *cpu = saved;
        rt_fpcr_sync(cpu);
    }
    if (!count) return;
    int holding = input_camera_context() == INPUT_CAM_ULTRAHAND_OBJECT;
    float peer[12];
    const float *remote = mp_pair_matrix(now, peer) ? peer : NULL;
    MpFieldActor recall = {0};
    if (__atomic_load_n(&recall_enabled, __ATOMIC_ACQUIRE)) recall = recall_target();
    for (unsigned i = 0; i < count; i++) sample_cart(cpu, &local[i], player, remote, now, holding, recall);
    if (count >= 2) bonds_tick(cpu, local, count, now);
}

static int number(const char *text, uint32_t *out) {
    size_t n = strlen(text);
    if (!n || n > 10 || strspn(text, "0123456789") != n) return 0;
    unsigned long long value = strtoull(text, NULL, 10);
    if (!value || value > UINT32_MAX) return 0;
    *out = (uint32_t)value;
    return 1;
}

#include "mp_cart_bonds.h"

static void store_prop(char *const *f) {
    uint32_t revision;
    float pose[12];
    if (!__atomic_load_n(&props_enabled, __ATOMIC_ACQUIRE) || strlen(f[1]) != 16 ||
        strspn(f[1], "0123456789abcdef") != 16 || strlen(f[2]) >= sizeof stored[0].kind ||
        !mp_cart_kind(f[2]) || !number(f[3], &revision) || !mp_pose_parse(pose, f[4])) return;
    uint64_t key = strtoull(f[1], NULL, 16);
    if (!key || key == UINT64_MAX) return;
    plat_mutex_lock(&cart_lock);
    Cart *cart = find_cart(key);
    if (cart) {
        if (!cart->revision && revision >= cart->preview_revision && !strcmp(cart->kind, f[2])) {
            memcpy(cart->target, pose, sizeof pose);
            cart->preview_revision = revision;
        }
    } else {
        struct StoredProp *slot = &stored[0];
        for (unsigned i = 0; i < CART_SLOTS; i++) {
            if (stored[i].key == key) { slot = &stored[i]; break; }
            if (!stored[i].key || (slot->key && stored[i].at < slot->at)) slot = &stored[i];
        }
        if (slot->key != key || revision >= slot->revision) {
            slot->key = key;
            slot->at = plat_now_ms();
            slot->revision = revision;
            memcpy(slot->kind, f[2], strlen(f[2])+1);
            memcpy(slot->pose, pose, sizeof pose);
        }
    }
    plat_mutex_unlock(&cart_lock);
}

int mp_cart_message(int count, char *const *f) {
    if (bond_message(count, f)) return 1;
    if (!strcmp(f[0], "CART_FEATURE")) {
        if (count == 2 && !strcmp(f[1], "recall1") && __atomic_load_n(&props_enabled, __ATOMIC_ACQUIRE))
            __atomic_store_n(&recall_enabled, 1, __ATOMIC_RELEASE);
        return 1;
    }
    if (!strcmp(f[0], "CART_STORED")) {
        if (count == 5) store_prop(f);
        return 1;
    }
    if (!strcmp(f[0], "CART_READY")) {
        uint32_t signature[2];
        int props = count == 2 && !strcmp(f[1], "prop2");
        if (count == 2 && (props || !strcmp(f[1], "cart1")) && rt_game_version == 121 &&
            rt_dispatch_lookup(main_body) && rt_dispatch_lookup(force_matrix) && rt_dispatch_lookup(motion_type) &&
            rt_dispatch_lookup(change_motion) && rt_dispatch_lookup(linear_velocity) && rt_dispatch_lookup(angular_velocity) &&
            plat_mem_read(force_matrix, signature, sizeof signature) &&
            signature[0] == 0xa9bd7bfd && signature[1] == 0xf9000bf5) {
            __atomic_store_n(&enabled, 1, __ATOMIC_RELEASE);
            if (props) __atomic_store_n(&props_enabled, 1, __ATOMIC_RELEASE);
        }
        return 1;
    }
    int frame = !strcmp(f[0], "CART_FRAME");
    if (!frame && strcmp(f[0], "CART_STATE")) return 0;
    uint32_t token, epoch, revision;
    float pose[12];
    float speed[6] = {0};
    uint64_t stamp = 0;
    if (count != (frame ? 9 : 7) || strlen(f[1]) != 16 || strspn(f[1], "0123456789abcdef") != 16 ||
        !number(f[2], &token) || !number(f[3], &epoch) || !number(f[4], &revision) ||
        !mp_pose_parse(pose, f[6])) return 1;
    if (frame) {
        if (!__atomic_load_n(&props_enabled, __ATOMIC_ACQUIRE) || !*f[7] || strlen(f[7]) > 15 ||
            strspn(f[7], "0123456789") != strlen(f[7])) return 1;
        stamp = strtoull(f[7], NULL, 10);
        const char *p = f[8];
        for (unsigned i = 0; i < 6; i++) {
            char *end;
            speed[i] = strtof(p, &end);
            if (p == end || *end != (i==5 ? 0 : ',') || !isfinite(speed[i]) || fabsf(speed[i]) > 512.f) return 1;
            p = end+1;
        }
    }
    int role = !strcmp(f[5], "self") ? CART_SELF : !strcmp(f[5], "peer") ? CART_PEER :
               !strcmp(f[5], "free") ? CART_FREE : CART_UNBOUND;
    if (!role) return 1;
    uint64_t key = strtoull(f[1], NULL, 16);
    plat_mutex_lock(&cart_lock);
    Cart *cart = find_cart(key);
    if (cart && cart->token == token && revision >= cart->revision && epoch >= cart->epoch) {
        if (cart->revision != revision) {
            CartHistory *history = &histories[cart-carts];
            uint64_t now = plat_now_ms();
            if (cart->epoch != epoch || cart->role != role || mp_motion_age(now, cart->received) > 550 ||
                !near_pose(cart->target, pose, 16.f, 9.f)) {
                history->count = 0;
                history->clock = (MpMotionClock){0};
            }
            if (cart->role != role || !cart->revision)
                rt_log("cart: %016" PRIx64 " load %u epoch %u rev %u %s at %.2f %.2f %.2f",
                       key, token, epoch, revision, f[5], pose[0], pose[1], pose[2]);
            cart->confirmed = cart->ack_sent = 0;
            cart->preview_revision = 0;
            if (cart->role == CART_SELF && role == CART_FREE) cart->released_at = now;
            else if (role != CART_FREE) cart->released_at = 0;
            cart->role = role;
            cart->epoch = epoch;
            cart->revision = revision;
            cart->received = now;
            memcpy(cart->target, pose, sizeof pose);
            memcpy(cart->target_velocity, speed, sizeof speed);
            if (role == CART_PEER) {
                unsigned last = (history->head + POSE_HISTORY - 1) % POSE_HISTORY;
                uint64_t at = stamp ? stamp : now;
                if (history->count && (at < history->samples[last].at || !!history->clock.source != !!stamp)) history->count = 0;
                if (history->count && history->samples[last].at == at) {
                    history->head = last;
                    history->count--;
                }
                mp_motion_stamp(&history->clock, stamp, now);
                PropPose *sample = &history->samples[history->head];
                sample->at = at;
                memcpy(sample->pose, pose, sizeof sample->pose);
                mp_pose_quat(pose, sample->rotation);
                history->head = (history->head+1) % POSE_HISTORY;
                if (history->count < POSE_HISTORY) history->count++;
            }
        }
        cart->reply_due = 0;
    }
    plat_mutex_unlock(&cart_lock);
    return 1;
}

static int packet(Cart *cart, char out[MP_FIELD_PACKET], uint64_t now) {
    const char *op;
    int version = 1, pose = 0;
    if (cart->ambiguous || mp_motion_age(now, cart->seen) >= LOCAL_TIMEOUT) {
        snprintf(out, MP_FIELD_PACKET, "CART_LEAVE\t%016" PRIx64 "\t%u\n", cart->key, cart->token);
        memset(cart, 0, sizeof *cart);
        return 1;
    }
    if (!cart->sampled || mp_motion_age(now, cart->sampled) > 500 || now < cart->reply_due) return 0;
    // A grant or handoff can arrive between game ticks. Wait until the game thread measures
    // the new owner's physical state before publishing or attempting another handoff.
    if (cart->sampled_epoch != cart->epoch) return 0;
    if (!cart->revision || cart->reply_due || (cart->role == CART_PEER && mp_motion_age(now, cart->sent) >= 700)) {
        op = "CART_BIND";
        version = 0;
        pose = 1;
        cart->reply_due = now + 700;
    } else if (cart->role == CART_FREE && cart->confirmed && !cart->ack_sent) {
        // Send the measured pose, never echo the room's commanded transform as an acknowledgement.
        if (!near_pose(cart->pose, cart->target, .09f, .012f)) {
            cart->confirmed = 0;
            return 0;
        }
        op = "CART_ACK";
        pose = cart->ack_sent = 1;
    } else if (cart->recalling && (cart->role == CART_PEER || (cart->role == CART_FREE && cart->ack_sent))) {
        if (now < cart->recall_retry_at) return 0;
        op = "CART_RECALL";
        cart->recall_retry_at = now + 250;
    } else if (cart->role == CART_PEER && cart->holding && __atomic_load_n(&props_enabled, __ATOMIC_ACQUIRE)) {
        op = "CART_GRAB";
        cart->reply_due = now + 500;
    } else if (cart->role == CART_FREE && cart->ack_sent && cart->close_enough &&
               (cart->holding || cart->contact || !near_pose(cart->pose, cart->target, .11f, .018f))) {
        op = "CART_TAKE";
        cart->reply_due = now + 500;
    } else if (cart->role == CART_SELF && mp_motion_age(now, cart->sent) >= SEND_MS) {
        int resting = !cart->holding && !cart->contact && mp_motion_age(now, cart->moving) > REST_MS;
        int stream = __atomic_load_n(&props_enabled, __ATOMIC_ACQUIRE);
        if (!resting && mp_motion_age(now, cart->sent) < 260 && near_pose(cart->pose, stream ? cart->sent_pose : cart->target, .005f, .00008f)) return 0;
        if (stream) {
            int n = snprintf(out, MP_FIELD_PACKET, "%s\t%016" PRIx64 "\t%u\t%u\t%" PRIu64 "\t",
                             resting ? "CART_SLEEP" : "CART_STEP", cart->key, cart->token, cart->epoch, now);
            n += mp_pose_format(out+n, MP_FIELD_PACKET-n, cart->pose);
            snprintf(out+n, MP_FIELD_PACKET-n, "\t%.4f,%.4f,%.4f,%.4f,%.4f,%.4f\t%d\n",
                     cart->velocity[0], cart->velocity[1], cart->velocity[2],
                     cart->velocity[3], cart->velocity[4], cart->velocity[5], cart->holding);
            memcpy(cart->sent_pose, cart->pose, sizeof cart->pose);
            cart->sent = now;
            if (resting) cart->reply_due = now + 500;
            return 1;
        }
        op = resting ? "CART_REST" : "CART_MOVE";
        pose = 1;
        cart->reply_due = now + 500;
    } else return 0;
    int n = snprintf(out, MP_FIELD_PACKET, "%s\t%016" PRIx64 "\t%u", op, cart->key, cart->token);
    if (version) n += snprintf(out+n, MP_FIELD_PACKET-n, "\t%u\t%u", cart->epoch, cart->revision);
    if (pose) {
        out[n++] = '\t';
        n += mp_pose_format(out+n, MP_FIELD_PACKET-n, cart->pose);
    }
    if (!version && __atomic_load_n(&props_enabled, __ATOMIC_ACQUIRE))
        n += snprintf(out+n, MP_FIELD_PACKET-n, "\t%s", cart->kind);
    out[n++] = '\n';
    out[n] = 0;
    cart->sent = now;
    return 1;
}

int mp_cart_next(char out[MP_FIELD_PACKET], uint64_t now) {
    if (!__atomic_load_n(&enabled, __ATOMIC_ACQUIRE)) return 0;
    int sent = 0;
    plat_mutex_lock(&cart_lock);
    if (prefer_bond) sent = bond_next(out, now);
    for (unsigned n = 0; !sent && n < CART_SLOTS; n++) {
        Cart *cart = &carts[cursor++ % CART_SLOTS];
        if (cart->key) sent = packet(cart, out, now);
    }
    if (!sent && !prefer_bond) sent = bond_next(out, now);
    if (sent) prefer_bond = !prefer_bond;
    plat_mutex_unlock(&cart_lock);
    return sent;
}
