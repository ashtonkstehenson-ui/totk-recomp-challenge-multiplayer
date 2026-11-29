// 1.2.1 fixed Ultrahand glue between two locally bound placements' authored physics bodies.
// Game-thread calls only, except for the read-only capability probe. Never retain a joint pointer.
#ifndef TOTK_MP_PROP_BONDS_H
#define TOTK_MP_PROP_BONDS_H

#include <math.h>
#include <stdint.h>
#include <string.h>
#include "host.h"
#include "mp_world_field.h"
#include "platform/platform.h"

typedef struct {
    float frame[2][12];    // body-local, row-major 3x4 in argument order
    uint8_t body[2];       // stock Phive AliasEntity selectors, zero selects Main
} MpPropBond;

#define MPB_BASE UINT64_C(0x7000000000)
enum {
    MPB_LIST_INIT = 0x6d8f70, MPB_LIST_BODY = 0x6aaed4,
    MPB_FIRST_BODY = 0x120abcc, MPB_SECOND_BODY = 0x120ac04,
    MPB_CONNECT = 0x15a78c4, MPB_REMOVE = 0x68aac4, MPB_RESOLVE = 0x656be0,
    MPB_JOINT_VTABLE = 0x45e3640, MPB_CONFIG_VTABLE = 0x45f3f80,
    MPB_CONFIG_SET_FRAMES = 0x2ac520c
};

static inline int mp_prop_bonds_available(void) {
    static int verified;
    static const struct { unsigned rva; uint64_t instructions; } checks[] = {
        {MPB_LIST_INIT, UINT64_C(0xaa0003e991040008)}, {MPB_LIST_BODY, UINT64_C(0xf9000bf5a9bd7bfd)},
        {MPB_FIRST_BODY, UINT64_C(0xa9014ff4a9be7bfd)}, {MPB_SECOND_BODY, UINT64_C(0xa9014ff4a9be7bfd)},
        {MPB_CONNECT, UINT64_C(0xa90d7bfdd104c3ff)}, {MPB_REMOVE, UINT64_C(0xa9037bfdd10183ff)},
        {MPB_RESOLVE, UINT64_C(0xa9017bfdd100c3ff)},
        {MPB_CONFIG_SET_FRAMES, UINT64_C(0x394020083dc00020)}
    };
    if (rt_game_version != 121) return 0;
    if (__atomic_load_n(&verified, __ATOMIC_ACQUIRE)) return 1;
    for (unsigned i = 0; i < sizeof checks / sizeof checks[0]; ++i) {
        uint64_t address = MPB_BASE + checks[i].rva, instructions;
        if (!rt_dispatch_lookup(address) || !plat_mem_read(address, &instructions, sizeof instructions) ||
            instructions != checks[i].instructions) return 0;
    }
    uint64_t setter;
    if (!plat_mem_read(MPB_BASE + MPB_CONFIG_VTABLE + 0x48, &setter, sizeof setter) ||
        setter != MPB_BASE + MPB_CONFIG_SET_FRAMES) return 0;
    __atomic_store_n(&verified, 1, __ATOMIC_RELEASE);
    return 1;
}

static inline uint64_t mpb_ptr(uint64_t address) {
    uint64_t value = 0;
    return address && plat_mem_read(address, &value, sizeof value) ? value : 0;
}

typedef struct {
    uint64_t receiver, body, group, placement, entity, role[7], scan[8];
    unsigned count;
    int complete;
} MpbEndpoint;

static inline int mpb_owner(uint64_t body, uint32_t *id) {
    // QueryConnectedByBondConstraint resolves BodyUserTag+0x18 as an ActorLink,
    // then compares its generation at +0x10 with the game actor's ID (0x6805b4).
    uint64_t tag = mpb_ptr(body + 0x110);
    return tag && plat_mem_read(tag + 0x28, id, sizeof *id) && *id != UINT32_MAX;
}

static inline int mpb_role(const MpbEndpoint *ep, uint64_t body) {
    if (body) for (unsigned i = 0; i < 7; ++i) if (ep->role[i] == body) return (int)i;
    return -1;
}

typedef struct {
    int32_t role, controller, slot, unused;
    uint8_t character, padding[3];
} MpbAlias;
_Static_assert(sizeof(MpbAlias) == 0x14, "1.2.1 AliasEntity record");

static inline int mpb_catalog(MpbEndpoint *ep, uint32_t generation) {
    // The native selector (0x656be0) uses +0xe8/+0xf0 for the alias definitions and the
    // seven bytes at +0x108 to index them. Resolve static controller/rigid-body slots only.
    enum { CONTROLLERS = 16, BODIES = 32 };
    uint64_t entity = ep->entity, groups[CONTROLLERS], physical[BODIES], special, external;
    int32_t group_count, alias_count;
    uint8_t index[7];
    MpbAlias aliases[7] = {0};
    if (!plat_mem_read(entity + 0x18, &group_count, 4) || group_count < 0 || group_count > CONTROLLERS ||
        !plat_mem_read(entity + 0xe8, &alias_count, 4) || alias_count < 0 || alias_count > 64 ||
        !plat_mem_read(entity + 0x108, index, sizeof index) ||
        !plat_mem_read(entity + 0x10, &special, 8) || !plat_mem_read(entity + 0x128, &external, 8)) return 0;
    ep->role[0] = ep->body;
    uint64_t table = mpb_ptr(entity + 0xf0);
    for (int i = 1; i < 7; ++i) {
        if (index[i] >= alias_count) continue;
        if (!table || !plat_mem_read(table + sizeof(MpbAlias)*index[i], &aliases[i], sizeof(MpbAlias))) return 0;
    }
    unsigned count = 0;
    if (group_count) {
        uint64_t list = mpb_ptr(entity + 0x20);
        if (!list || !plat_mem_read(list, groups, 8u * (unsigned)group_count)) return 0;
    }
    for (int g = 0; g < group_count; ++g) {
        uint64_t pack = groups[g] ? mpb_ptr(groups[g] + 8) : 0;
        int32_t slots;
        if (!pack || !plat_mem_read(pack + 0x10, &slots, 4) || slots < 0 ||
            (unsigned)slots > BODIES - count) return 0;
        uint64_t records = mpb_ptr(pack + 0x18);
        if (slots && !records) return 0;
        for (int k = 0; k < slots; ++k) {
            uint64_t body = mpb_ptr(records + 0x18u*(unsigned)k + 8);
            if (!body) return 0;
            physical[count++] = body;
            for (int i = 1; i < 7; ++i)
                if (aliases[i].role == i && !aliases[i].character && aliases[i].controller == g &&
                    aliases[i].slot == k) ep->role[i] = body;
        }
    }
    // The character-controller and dynamically supplied additional-controller paths are
    // distinct in the native lookup. Never guess a dynamic provider's vtable or stable ID.
    if (special) {
        uint64_t pack = mpb_ptr(special + 8);
        uint64_t body = pack ? mpb_ptr(pack + 0x18) : 0;
        if (!body || count == BODIES) return 0;
        physical[count++] = body;
        for (int i = 1; i < 7; ++i)
            if (aliases[i].role == i && aliases[i].character) ep->role[i] = body;
    }
    ep->complete = !external && count > 0;
    for (int i = 0; i < 7; ++i) {
        uint64_t body = ep->role[i];
        uint32_t owner, registered;
        if (i && aliases[i].role == i && !body) ep->complete = 0;
        if (body && (!mpb_owner(body, &owner) || owner != generation ||
            !plat_mem_read(body + 0x150, &registered, 4) || registered == UINT32_MAX)) return 0;
        if (body && mpb_role(ep, body) == i) ep->scan[ep->count++] = body;
    }
    // Unaliased controller bodies still matter when proving absence, for example a wing's
    // additional NavMeshCut body. Never transmit their pointer or substitute the main body.
    for (unsigned i = 0; i < count; ++i) {
        uint64_t body = physical[i];
        unsigned j = 0;
        while (j < ep->count && ep->scan[j] != body) ++j;
        if (j != ep->count) continue;
        uint32_t owner, registered;
        if (j == sizeof ep->scan / sizeof ep->scan[0] || !mpb_owner(body, &owner) || owner != generation ||
            !plat_mem_read(body + 0x150, &registered, 4) || registered == UINT32_MAX) ep->complete = 0;
        else ep->scan[ep->count++] = body;
    }
    return 1;
}

static inline int mpb_endpoint(MpFieldActor actor, MpbEndpoint *out) {
    *out = (MpbEndpoint){0};
    uint32_t id, state, registered, owner;
    uint64_t table, physics, entity, placement;
    if (!actor.actor || !plat_mem_read(actor.actor + 0x10, &id, sizeof id) ||
        id != actor.generation || !plat_mem_read(actor.actor + 0x24, &state, sizeof state) || state != 4) return 0;
    placement = mpb_ptr(actor.actor + 0x370);
    table = mpb_ptr(actor.actor + 0x228);
    if (!placement || !table || !(out->placement = mpb_ptr(placement + 0x88)) ||
        out->placement == UINT64_MAX || !(physics = mpb_ptr(table + 0x50)) ||
        !(entity = mpb_ptr(physics + 0x20)) || !(out->body = mpb_ptr(entity + 0x150)) ||
        !(out->receiver = mpb_ptr(table + 0x480)) || mpb_ptr(out->receiver + 0x18) != actor.actor ||
        !plat_mem_read(out->receiver + 0x28, &out->group, sizeof out->group) ||
        !plat_mem_read(out->body + 0x150, &registered, sizeof registered) || registered == UINT32_MAX ||
        !mpb_owner(out->body, &owner) || owner != id) return 0;
    out->entity = entity;
    return mpb_catalog(out, id);
}

static inline int mpb_valid_frame(const float m[12]) {
    for (unsigned i = 0; i < 12; ++i)
        if (!isfinite(m[i]) || (i % 4 == 3 && fabsf(m[i]) > 128.f)) return 0;
    for (unsigned r = 0; r < 3; ++r)
        for (unsigned s = r; s < 3; ++s) {
            float dot = 0.f;
            for (unsigned k = 0; k < 3; ++k) dot += m[4*r+k] * m[4*s+k];
            if (fabsf(dot - (float)(r == s)) > 0.002f) return 0;
        }
    float det = m[0]*(m[5]*m[10]-m[6]*m[9]) - m[1]*(m[4]*m[10]-m[6]*m[8]) +
                m[2]*(m[4]*m[9]-m[5]*m[8]);
    return det > 0.998f && det < 1.002f;
}

static inline void mpb_inverse(const float m[12], float out[12]) {
    // Invert the actual 3x3, including the small rounding error in a serialized rotation.
    float a=m[0], b=m[1], c=m[2], d=m[4], e=m[5], f=m[6], g=m[8], h=m[9], i=m[10];
    float adj[9] = {e*i-f*h, c*h-b*i, b*f-c*e, f*g-d*i, a*i-c*g, c*d-a*f,
                    d*h-e*g, b*g-a*h, a*e-b*d};
    float det = a*adj[0] + b*adj[3] + c*adj[6];
    for (unsigned r=0; r<3; ++r) {
        for (unsigned k=0; k<3; ++k) out[4*r+k] = adj[3*r+k] / det;
        out[4*r+3] = -(out[4*r]*m[3] + out[4*r+1]*m[7] + out[4*r+2]*m[11]);
    }
}

typedef struct {
    uint32_t count, capacity;
    uint64_t entries, next, start, nodes[64], order[64];
} MpbList;
_Static_assert(sizeof(MpbList) == 0x420 && offsetof(MpbList, order) == 0x220, "stock constraint list");

typedef struct {
    MpPropBond value;
    uint64_t joint;
    int reversed, seen;
} MpbMatch;

static inline int mpb_scan(Cpu *cpu, const MpbEndpoint ep[2], const MpFieldActor actors[2],
                           unsigned side, uint64_t source, MpbMatch *match) {
    // The game's own traversal (0x164f8cc) copies at most 64 handles under the body's lock.
    _Alignas(16) MpbList list = {0};
    uint64_t list_addr = (uint64_t)(uintptr_t)&list;
    rt_call(cpu, MPB_BASE + MPB_LIST_INIT, 1, list_addr);
    rt_call(cpu, MPB_BASE + MPB_LIST_BODY, 2, source, list_addr);
    if (list.capacity != 64 || list.count >= list.capacity ||
        list.entries != (uint64_t)(uintptr_t)list.order) return -1;
    uint64_t nodes = (uint64_t)(uintptr_t)list.nodes;
    for (unsigned i = 0; i < list.count; ++i) {
        uint64_t node = list.order[i];
        if (node < nodes || node >= nodes + sizeof list.nodes || ((node - nodes) & 7u)) return -1;
        uint64_t joint = list.nodes[(node - nodes) / 8], bodies[2];
        uint32_t flags;
        uint8_t glue;
        if (!joint || !plat_mem_read(joint + 0x10, &flags, sizeof flags) ||
            !plat_mem_read(joint + 0xec, &glue, sizeof glue)) return -1;
        // The stock query skips inactive constraints. A tagged glue joint can already be
        // listed while its active bit is transitioning. Treat the matching pair as unknown
        // until that finishes so a retry cannot install a duplicate or clear a live joint.
        if (!(flags & 8) && !glue) continue;
        // The unlocked pair is only a filter. Confirm an actual match with both locked native getters.
        if (!plat_mem_read(joint + 0x100, bodies, sizeof bodies)) return -1;
        int order = bodies[1] == source;
        if (bodies[order] != source) return -1;
        uint64_t peer = bodies[!order];
        int peer_role = mpb_role(&ep[!side], peer);
        if (peer_role < 0) {
            uint32_t owner;
            if (glue && (!peer || !mpb_owner(peer, &owner) || owner == actors[!side].generation)) return -1;
            continue;
        }
        int role = mpb_role(&ep[side], source);
        int reversed = order != (int)side; // whether the joint's first native body belongs to actor B
        uint32_t kind;
        if (role < 0 || !(flags & 8) || !glue || mpb_ptr(joint) != MPB_BASE + MPB_JOINT_VTABLE ||
            !mpb_ptr(joint + 0xc0) || !plat_mem_read(joint + 0xf4, &kind, sizeof kind) || kind == 1 ||
            (match->seen & (1 << side))) return -1;
        match->seen |= 1 << side;
        if (match->joint) {
            if (match->joint != joint || match->reversed != reversed ||
                match->value.body[side] != role || match->value.body[!side] != peer_role) return -1;
            continue;
        }
        if (rt_call(cpu, MPB_BASE + MPB_FIRST_BODY, 1, joint) != bodies[0] ||
            rt_call(cpu, MPB_BASE + MPB_SECOND_BODY, 1, joint) != bodies[1]) return -1;
        uint64_t config = mpb_ptr(joint + 0x38);
        // 0xf73acc invokes the fixed config setter with desc+0x20/+0x50.
        // 0x2ac520c caches these 3x4 matrices at +0x70/+0xa0 and sets the Havok atoms.
        if (!config || mpb_ptr(config) != MPB_BASE + MPB_CONFIG_VTABLE ||
            !plat_mem_read(config + 0x70, match->value.frame[reversed], 48) ||
            !plat_mem_read(config + 0xa0, match->value.frame[!reversed], 48) ||
            !mpb_valid_frame(match->value.frame[0]) || !mpb_valid_frame(match->value.frame[1])) return -1;
        match->joint = joint;
        match->reversed = reversed;
        match->value.body[side] = (uint8_t)role;
        match->value.body[!side] = (uint8_t)peer_role;
    }
    return 0;
}

static inline int mpb_query(Cpu *cpu, const MpFieldActor actors[2], MpbEndpoint ep[2], MpbMatch *match) {
    if (!mp_prop_bonds_available() || actors[0].actor == actors[1].actor ||
        actors[0].generation == actors[1].generation || !mpb_endpoint(actors[0], &ep[0]) ||
        !mpb_endpoint(actors[1], &ep[1]) || ep[0].body == ep[1].body ||
        ep[0].placement == ep[1].placement) return -1;
    // Direct edges must touch a body on each actor. At least one fully enumerated actor is
    // necessary to rule out a second (or unaliased) edge between this same pair.
    if (!ep[0].complete && !ep[1].complete) return -1;
    uint64_t system = mpb_ptr(MPB_BASE + 0x471dcb0);
    uint64_t manager = system ? mpb_ptr(system + 0xc8) : 0;
    if (!manager || !mpb_ptr(manager + 0xf8)) return -1;
    for (unsigned side = 0; side < 2; ++side)
        for (unsigned i = 0; i < ep[side].count; ++i)
            if (mpb_scan(cpu, ep, actors, side, ep[side].scan[i], match) < 0) return -1;
    for (unsigned i = 0; i < 2; ++i) {
        MpbEndpoint current;
        if (!mpb_endpoint(actors[i], &current) || current.body != ep[i].body ||
            current.receiver != ep[i].receiver || current.group != ep[i].group ||
            current.placement != ep[i].placement || current.entity != ep[i].entity ||
            current.complete != ep[i].complete || current.count != ep[i].count ||
            memcmp(current.role, ep[i].role, sizeof current.role) ||
            memcmp(current.scan, ep[i].scan, sizeof current.scan)) return -1;
    }
    if (match->joint && match->seen != 3) return -1; // one-sided registration or removal
    return match->joint != 0;
}

// -1 unknown/conflicting/unsupported, 0 no direct edge, 1 verified edge with both selectors and frames.
static inline int mp_prop_bond_read(Cpu *cpu, MpFieldActor a, MpFieldActor b, MpPropBond *out) {
    if (!cpu || !out) return -1;
    Cpu saved = *cpu;
    MpbEndpoint ep[2];
    MpbMatch match = {0};
    int result = mpb_query(cpu, (MpFieldActor[2]){a, b}, ep, &match);
    *cpu = saved;
    rt_fpcr_sync(cpu);
    if (result == 1) *out = match.value;
    return result;
}

static inline int mpb_connect_ready(MpFieldActor actor, const MpbEndpoint *ep) {
    uint64_t components = mpb_ptr(actor.actor + 0x228);
    uint64_t physics = components ? mpb_ptr(components + 0x50) : 0;
    uint64_t entity = physics ? mpb_ptr(physics + 0x20) : 0;
    uint64_t holder = entity ? mpb_ptr(entity + 0xd8) : 0;
    return holder && mpb_ptr(holder + 0x18) && mpb_ptr(components + 0x288) && mpb_ptr(ep->body + 0x70);
}

static inline int mpb_cycle_aligned(const uint64_t bodies[2], const MpPropBond *wanted) {
    float pivot[2][12];
    for (unsigned e = 0; e < 2; ++e) {
        float world[12];
        if (!plat_mem_read(bodies[e] + 0x98, world, sizeof world)) return 0;
        for (unsigned r = 0; r < 3; ++r)
            for (unsigned col = 0; col < 4; ++col) {
                float value = col == 3 ? world[4*r+3] : 0.f;
                for (unsigned k = 0; k < 3; ++k) value += world[4*r+k]*wanted->frame[e][4*k+col];
                if (!isfinite(value)) return 0;
                pivot[e][4*r+col] = value;
            }
        // Validate the rotation even when two equally broken body poses agree.
        float rotation[12];
        memcpy(rotation, pivot[e], sizeof rotation);
        rotation[3] = rotation[7] = rotation[11] = 0.f;
        if (!mpb_valid_frame(rotation)) return 0;
    }
    float distance2 = 0.f, rotation2 = 0.f;
    for (unsigned i = 0; i < 12; ++i) {
        float d = pivot[0][i] - pivot[1][i];
        if (i % 4 == 3) distance2 += d*d; else rotation2 += d*d;
    }
    // A fixed joint's two local frames describe the same world pose. Wait through streamed
    // catch-up rather than force an accumulated gap (>15 cm or ~8 degrees) around a rigid loop.
    return distance2 <= 0.0225f && rotation2 <= 0.04f;
}

// NULL requests removal of this exact edge; an existing edge with different pivots is a conflict.
// 0 after issuing the stock command: only a later read of the real joint can acknowledge it.
static inline int mpb_apply_checked(Cpu *cpu, MpFieldActor a, MpFieldActor b,
                                    const MpPropBond *wanted, const MpPropBond *expected) {
    if (!cpu || (wanted && (wanted->body[0] >= 7 || wanted->body[1] >= 7 ||
        !mpb_valid_frame(wanted->frame[0]) || !mpb_valid_frame(wanted->frame[1])))) return -1;
    Cpu saved = *cpu;
    MpbEndpoint ep[2];
    MpbMatch match = {0};
    MpFieldActor actors[2] = {a, b};
    int result = mpb_query(cpu, actors, ep, &match);
    if (result == 1 && expected) {
        for (unsigned e=0; e<2; ++e)
            if (match.value.body[e] != expected->body[e] ||
                memcmp(match.value.frame[e], expected->frame[e], sizeof expected->frame[e])) result = -1;
    }
    if (result == 1 && wanted) {
        if (memcmp(match.value.body, wanted->body, sizeof wanted->body)) result = -1;
        for (unsigned side=0; side<2; ++side)
            for (unsigned i=0; i<12; ++i)
                if (fabsf(match.value.frame[side][i] - wanted->frame[side][i]) > 0.001f) result = -1;
    } else if (result == 1) {
        // OneShotCombinedActorRemoveBond (0x1e97a70) sends the selected constraint only.
        rt_call(cpu, MPB_BASE + MPB_REMOVE, 4, actors[match.reversed].actor + 0x378, match.joint,
                UINT64_C(1), UINT64_C(1));
        result = 0;
    } else if (result == 0 && wanted) {
        uint64_t bodies[2] = {ep[0].role[wanted->body[0]], ep[1].role[wanted->body[1]]};
        int cycle = ep[0].group && ep[0].group == ep[1].group;
        if (!mpb_connect_ready(a, &ep[0]) || mpb_role(&ep[0], bodies[0]) != wanted->body[0] ||
            mpb_role(&ep[1], bodies[1]) != wanted->body[1] || !mpb_ptr(bodies[0] + 0x70) ||
            !mpb_ptr(bodies[1] + 0x70) || (cycle && (!ep[0].complete || !ep[1].complete ||
            !mpb_cycle_aligned(bodies, wanted)))) result = -1;
        else if (rt_call(cpu, MPB_BASE + MPB_RESOLVE, 2, ep[0].entity, (uint64_t)wanted->body[0]) != bodies[0] ||
                 rt_call(cpu, MPB_BASE + MPB_RESOLVE, 2, ep[1].entity, (uint64_t)wanted->body[1]) != bodies[1]) result = -1;
        else {
            static const float identity[12] = {1,0,0,0, 0,1,0,0, 0,0,1,0};
            float input[2][12];
            mpb_inverse(wanted->frame[0], input[0]);
            mpb_inverse(wanted->frame[1], input[1]);
            // 0x15a78c4 builds the stock fixed-glue descriptor, creates the Phive joint, marks
            // +0xec and registers it with CombinedActor. Its 0x6a28cc stores inv(input)*common.
            rt_call(cpu, MPB_BASE + MPB_CONNECT, 7, ep[0].receiver, (uint64_t)wanted->body[0], bodies[1],
                    (uint64_t)(uintptr_t)input[0], (uint64_t)(uintptr_t)input[1],
                    (uint64_t)(uintptr_t)identity, UINT64_C(0));
        }
    } else if (result == 0) result = 1;
    *cpu = saved;
    rt_fpcr_sync(cpu);
    return result;
}

static inline int mp_prop_bond_apply(Cpu *cpu, MpFieldActor a, MpFieldActor b, const MpPropBond *wanted) {
    return mpb_apply_checked(cpu, a, b, wanted, NULL);
}

#endif
