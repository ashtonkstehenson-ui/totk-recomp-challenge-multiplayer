// Game-thread/room bridge for Ultrahand bonds between two locally loaded placements.
// Included by mp_cart.c so both protocol generations share its lock and native bindings.
#pragma once
#include "mp_prop_bonds.h"

typedef struct {
    uint32_t token[2], revision;
    uint64_t next_probe, next_apply, retry_at, missing_at;
    int room_set, synchronized, pending, pending_set, sent, installed_known;
    MpPropBond room, outgoing, installed;
#ifdef MP_CART_BOND_DIAGNOSTICS
    uint64_t trace_signature[2];
#endif
} CartBond;

static CartBond bonds[CART_SLOTS*(CART_SLOTS-1)/2];
static uint64_t bond_pending[CART_SLOTS];  // bits index the second endpoint's cart slot
static unsigned bond_cursor;
static int bonds_requested, bonds_enabled, bond2_offered;

static void bonds_reset(void) {  // under cart_lock
    memset(bonds, 0, sizeof bonds);
    memset(bond_pending, 0, sizeof bond_pending);
    bonds_requested = bond2_offered = 0;
    __atomic_store_n(&bonds_enabled, 0, __ATOMIC_RELEASE);
}

// Endpoints are always passed in placement-key order. The table size depends only on loaded slots.
static CartBond *bond_for(const Cart *a, const Cart *b) {
    unsigned x = (unsigned)(a-carts), y = (unsigned)(b-carts);
    unsigned hi = x > y ? x : y, lo = x > y ? y : x;
    CartBond *edge = &bonds[hi*(hi-1)/2 + lo];
    if (edge->token[0] != a->token || edge->token[1] != b->token) {
        bond_pending[x] &= ~(UINT64_C(1) << y);
        bond_pending[y] &= ~(UINT64_C(1) << x);
        *edge = (CartBond){.token={a->token,b->token}};
    }
    return edge;
}

static void mark_bond(CartBond *edge, const Cart *a, const Cart *b, int pending) {
    uint64_t bit = UINT64_C(1) << (b-carts);
    if (pending) bond_pending[a-carts] |= bit;
    else bond_pending[a-carts] &= ~bit;
    edge->pending = pending;
}

static int bond_agrees(const MpPropBond *a, const MpPropBond *b) {
    if (a->body[0] != b->body[0] || a->body[1] != b->body[1]) return 0;
    for (unsigned e = 0; e < 2; e++) {
        float x[12], y[12];
        read_matrix(x, a->frame[e]);
        read_matrix(y, b->frame[e]);
        if (!near_pose(x,y,.015f,.0025f)) return 0;
    }
    return 1;
}

static int owns_bond_group(const Cart *a, const Cart *b, uint64_t now) {
    if (__atomic_load_n(&bonds_enabled,__ATOMIC_ACQUIRE)!=2 || (!a->group && !b->group)) return 0;
    for (unsigned i=0; i<CART_SLOTS; i++) {
        const Cart *c=&carts[i];
        if (!c->key || c->ambiguous || !c->group || (c->group!=a->group && c->group!=b->group) ||
            !c->sampled || c->sampled_epoch!=c->epoch || mp_motion_age(now,c->sampled)>=250) continue;
        if (c->role==CART_SELF || (c->role==CART_FREE && c->ack_sent && c->released_at &&
                                   mp_motion_age(now,c->released_at)<1400)) return 1;
    }
    return 0;
}

static int bond_writer(const Cart *a, const Cart *b, uint64_t now, int owns_group) {
    int owner = owns_group;
    const Cart *ends[] = {a,b};
    for (unsigned i=0; i<2; i++) {
        const Cart *c = ends[i];
        if (c->role == CART_SELF) owner = 1;
        else if (c->role != CART_FREE || !c->ack_sent) return 0;
        else if (c->released_at && mp_motion_age(now,c->released_at) < 1400) owner = 1;
    }
    return owner;
}

static int read_bond_frame(float frame[12], const char *text) {
    float p[12];
    if (!mp_pose_parse(p,text) || fabsf(p[0])>64 || fabsf(p[1])>64 || fabsf(p[2])>64) return 0;
    for (unsigned i=0; i<3; i++) {
        memcpy(frame+4*i,p+3+3*i,3*sizeof(float));
        frame[4*i+3]=p[i];
    }
    return 1;
}

static int bond_message(int n, char *const *f) {
    if (!strcmp(f[0],"CART_FEATURE") && n==2 && !strcmp(f[1],"bond2")) {
        plat_mutex_lock(&cart_lock);
        if (__atomic_load_n(&props_enabled,__ATOMIC_ACQUIRE)) bond2_offered=1;
        plat_mutex_unlock(&cart_lock);
        return 1;
    }
    if (!strcmp(f[0],"CART_BONDS_READY")) {
        plat_mutex_lock(&cart_lock);
        if (bonds_requested == 1 && n == 2 && !strcmp(f[1],"bond1"))
            __atomic_store_n(&bonds_enabled, 1, __ATOMIC_RELEASE);
        if (bonds_requested == 2 && n == 2 && !strcmp(f[1],"bond2") &&
            __atomic_load_n(&bonds_enabled,__ATOMIC_ACQUIRE) != 2) {
            // A legacy projection at the same revision can hide a secondary-body joint.
            memset(bonds,0,sizeof bonds);
            memset(bond_pending,0,sizeof bond_pending);
            __atomic_store_n(&bonds_enabled,2,__ATOMIC_RELEASE);
        }
        plat_mutex_unlock(&cart_lock);
        return 1;
    }
    int typed = !strcmp(f[0],"CART_BOND2_STATE");
    if (!typed && strcmp(f[0],"CART_BOND_STATE")) return 0;
    if (n != (typed ? 11 : 9) || __atomic_load_n(&bonds_enabled,__ATOMIC_ACQUIRE) != (typed ? 2 : 1)) return 1;
    uint32_t ta,tb,rev=0;
    MpPropBond shape = {0};
    if (typed) {
        for (unsigned i=0; i<2; i++) {
            if (strlen(f[9+i]) != 1 || f[9+i][0] < '0' || f[9+i][0] > '6') return 1;
            shape.body[i]=(uint8_t)(f[9+i][0]-'0');
        }
    }
    int set = !strcmp(f[6],"set");
    if (strlen(f[1])!=16 || strlen(f[3])!=16 || strcmp(f[1],f[3])>=0 ||
        strspn(f[1],"0123456789abcdef")!=16 || strspn(f[3],"0123456789abcdef")!=16 ||
        !number(f[2],&ta) || !number(f[4],&tb) || (strcmp(f[5],"0") && !number(f[5],&rev)) ||
        (set ? (!rev || !read_bond_frame(shape.frame[0],f[7]) || !read_bond_frame(shape.frame[1],f[8]))
             : (strcmp(f[6],"clear") || strcmp(f[7],"-") || strcmp(f[8],"-")))) return 1;
    plat_mutex_lock(&cart_lock);
    Cart *a=find_cart(strtoull(f[1],NULL,16)), *b=find_cart(strtoull(f[3],NULL,16));
    if (a && b && a->token==ta && b->token==tb) {
        CartBond *edge=bond_for(a,b);
        if (rev>edge->revision || (rev==edge->revision && edge->pending && edge->sent)) {
            // An echoed local edit is already applied. Preserve subsequent edits made while it was in flight.
            edge->synchronized = edge->pending && edge->pending_set==set && (!set || bond_agrees(&edge->outgoing,&shape));
            edge->revision=rev;
            edge->room_set=set;
            edge->room=shape;
            edge->next_probe=edge->next_apply=edge->missing_at=0;
            edge->retry_at=rev ? 0 : plat_now_ms()+450;
            edge->sent=0;
            mark_bond(edge,a,b,0);
        }
    }
    plat_mutex_unlock(&cart_lock);
    return 1;
}

typedef struct { Cart a,b; uint32_t revision; } BondProbe;

#ifdef MP_CART_BOND_DIAGNOSTICS
static void trace_bond(CartBond *edge, const Cart *a, const Cart *b, int action, int result,
                       const MpPropBond *actual, int matches) {
    const char *flag=getenv("FIELD_TEST_BONDS");
    if (!flag || strcmp(flag,"1") || (!edge->revision && result<=0 && !edge->pending)) return;
    unsigned x=actual ? actual->body[0] : 7, y=actual ? actual->body[1] : 7;
    uint64_t signature=1u + (unsigned)(result+2) + ((unsigned)(matches+1)<<3) + (x<<5) + (y<<8)
            + ((uint64_t)edge->revision<<16) + ((unsigned)action<<11);
    unsigned phase=(unsigned)(action!=0);
    if (edge->trace_signature[phase]==signature) return;
    edge->trace_signature[phase]=signature;
    rt_log("bond QA: %s %016" PRIx64 "/%u %016" PRIx64 "/%u roles=%d,%d rev=%u room=%s bodies=%u,%u result=%d native=%d,%d matched=%d",
           action==0?"read":action==1?"add":action==2?"remove":"replace-remove",
           a->key,a->token,b->key,b->token,a->role,b->role,edge->revision,edge->room_set?"set":"clear",
           (unsigned)edge->room.body[0],(unsigned)edge->room.body[1],result,
           actual?(int)x:-1,actual?(int)y:-1,matches);
}
#else
#define trace_bond(...) ((void)0)
#endif

static void check_bond(Cpu *cpu, const BondProbe *work, uint64_t now) {
    if (!local_cart(&work->a) || !local_cart(&work->b)) return;
    MpPropBond native={0}, desired={0};
    Cpu saved=*cpu;
    int present=mp_prop_bond_read(cpu,work->a.local,work->b.local,&native);
    *cpu=saved;
    rt_fpcr_sync(cpu);
    int apply=0, add=0, replacing=0;
    plat_mutex_lock(&cart_lock);
    Cart *a=find_cart(work->a.key), *b=find_cart(work->b.key);
    if (a && b && a->token==work->a.token && b->token==work->b.token &&
        a->epoch==work->a.epoch && b->epoch==work->b.epoch && !a->ambiguous && !b->ambiguous) {
        CartBond *edge=bond_for(a,b);
        if (edge->revision==work->revision) {
            int agrees=present==edge->room_set && (!present || bond_agrees(&native,&edge->room));
            trace_bond(edge,a,b,0,present,present==1?&native:NULL,agrees);
            if (present<0 || (present && __atomic_load_n(&bonds_enabled,__ATOMIC_ACQUIRE)==1 &&
                              (native.body[0] || native.body[1]))) {
                plat_mutex_unlock(&cart_lock);
                return;  // Ambiguous or unsupported native data cannot establish a detach.
            }
            if (!present) edge->installed_known=0;
            if (present || agrees) edge->missing_at=0;
            if (agrees) {
                if (present) {
                    edge->installed=native;
                    edge->installed_known=1;
                }
                edge->synchronized=1;
                if (!edge->sent) mark_bond(edge,a,b,0);
            } else if ((edge->synchronized || !edge->revision) && bond_writer(a,b,now,owns_bond_group(a,b,now))) {
                if (!present && !edge->missing_at) edge->missing_at=now;
                if (!edge->sent && (present || mp_motion_age(now,edge->missing_at)>=100)) {
                    edge->outgoing=present ? native : edge->room;
                    edge->pending_set=present;
                    mark_bond(edge,a,b,1);
                }
            } else if (edge->revision && now>=edge->next_apply) {
                mark_bond(edge,a,b,0);
                edge->sent=edge->synchronized=0;
                add=edge->room_set;
                // A tombstone names the disconnected body pair. A different direct edge may
                // have appeared between the same actors while this replay was in flight.
                apply=add || (present && native.body[0]==edge->room.body[0] && native.body[1]==edge->room.body[1]);
                if (!apply) edge->synchronized=1;
                desired=edge->room;
                // A clear and reattach may arrive between two physics ticks. Replace only
                // a joint whose old pivots we actually observed matching the room.
                replacing=add && present && edge->installed_known && bond_agrees(&native,&edge->installed);
                edge->next_apply=now+700;
            }
        }
    }
    plat_mutex_unlock(&cart_lock);
    if (apply && local_cart(&work->a) && local_cart(&work->b)) {
        // Apply exactly this pair, and measure the result again on a later physics tick.
        int result;
        if (replacing || !add) result=mpb_apply_checked(cpu,work->a.local,work->b.local,NULL,&native);
        else result=mp_prop_bond_apply(cpu,work->a.local,work->b.local,&desired);
        (void)result;
#ifdef MP_CART_BOND_DIAGNOSTICS
        plat_mutex_lock(&cart_lock);
        a=find_cart(work->a.key); b=find_cart(work->b.key);
        if (a && b && a->token==work->a.token && b->token==work->b.token)
            trace_bond(bond_for(a,b),a,b,replacing?3:add?1:2,result,present?&native:NULL,-1);
        plat_mutex_unlock(&cart_lock);
#endif
        *cpu=saved;
        rt_fpcr_sync(cpu);
    }
}

static void bonds_tick(Cpu *cpu, const Cart *local, unsigned count, uint64_t now) {
    if (!__atomic_load_n(&bonds_enabled,__ATOMIC_ACQUIRE)) return;
    Cart *active[CART_SLOTS];
    BondProbe work;  // A full secondary-body read can traverse both actors' native lists.
    unsigned char owned_group[CART_SLOTS]={0};
    unsigned n=0, tasks=0;
    plat_mutex_lock(&cart_lock);
    for (unsigned i=0; i<count; i++) {
        Cart *c=find_cart(local[i].key);
        if (c && c->token==local[i].token && !c->ambiguous && c->revision && c->sampled &&
            c->sampled_epoch==c->epoch && mp_motion_age(now,c->sampled)<250) active[n++]=c;
    }
    for (unsigned i=0; i<n; i++)
        owned_group[i]=(unsigned char)owns_bond_group(active[i],active[i],now);
    for (unsigned i=0; !tasks && i<n*n; i++) {
        unsigned slot=bond_cursor++%(n*n);
        Cart *a=active[slot/n], *b=active[slot%n];
        if (a->key>=b->key) continue;
        CartBond *edge=bond_for(a,b);
        if (now<edge->next_probe || (!edge->revision && !edge->pending &&
            (!a->group || a->group!=b->group || !bond_writer(a,b,now,owned_group[slot/n] || owned_group[slot%n])))) continue;
        if (!edge->room_set && !edge->pending && (!edge->revision || edge->synchronized) &&
            (!a->group || a->group!=b->group)) continue;
        edge->next_probe=now+110;
        work=(BondProbe){*a,*b,edge->revision};
        tasks=1;
    }
    plat_mutex_unlock(&cart_lock);
    if (tasks) check_bond(cpu,&work,now);
}

static int bond_next(char out[MP_FIELD_PACKET], uint64_t now) {  // under cart_lock
    if (!bonds_requested && __atomic_load_n(&props_enabled,__ATOMIC_ACQUIRE)) {
        bonds_requested=mp_prop_bonds_available() ? 1 : -1;
        if (bonds_requested==1) {
            snprintf(out,MP_FIELD_PACKET,"CART_BONDS\tbond1\n");
            return 1;
        }
    }
    int protocol=__atomic_load_n(&bonds_enabled,__ATOMIC_ACQUIRE);
    if (!protocol) return 0;
    if (protocol==1 && bond2_offered && bonds_requested==1) {
        bonds_requested=2;
        snprintf(out,MP_FIELD_PACKET,"CART_BONDS\tbond2\n");
        return 1;
    }
    for (unsigned i=0; i<CART_SLOTS; i++) {
        for (uint64_t mask=bond_pending[i]; mask; mask&=mask-1) {
            unsigned j=(unsigned)__builtin_ctzll(mask);
            Cart *a=&carts[i], *b=&carts[j];
            if (!a->key || !b->key || a->key>=b->key) {
                bond_pending[i]&=~(UINT64_C(1)<<j);
                continue;
            }
            CartBond *edge=bond_for(a,b);
            if (!edge->pending) continue;
            if (a->ambiguous || b->ambiguous || !bond_writer(a,b,now,owns_bond_group(a,b,now)) ||
                mp_motion_age(now,a->seen)>=LOCAL_TIMEOUT || mp_motion_age(now,b->seen)>=LOCAL_TIMEOUT) {
                mark_bond(edge,a,b,0);
                edge->sent=0;
                continue;
            }
            if (now<edge->retry_at) continue;
            char frames[2][220]={"-","-"};
            if (edge->pending_set) {
                for (unsigned e=0; e<2; e++) {
                    float pose[12];
                    read_matrix(pose,edge->outgoing.frame[e]);
                    mp_pose_format(frames[e],sizeof frames[e],pose);
                }
            }
            char selectors[8]="";
            if (protocol==2) {
                snprintf(selectors,sizeof selectors,"\t%u\t%u",
                         (unsigned)edge->outgoing.body[0],(unsigned)edge->outgoing.body[1]);
            }
            snprintf(out,MP_FIELD_PACKET,"%s\t%016" PRIx64 "\t%u\t%u\t%u\t%016" PRIx64
                     "\t%u\t%u\t%u\t%u\t%s\t%s\t%s%s\n",protocol==2?"CART_BOND2":"CART_BOND",
                     a->key,a->token,a->epoch,a->revision,b->key,b->token,b->epoch,b->revision,
                     edge->revision,edge->pending_set?"set":"clear",frames[0],frames[1],selectors);
            edge->sent=1;
            edge->retry_at=now+600;
            return 1;
        }
    }
    return 0;
}
