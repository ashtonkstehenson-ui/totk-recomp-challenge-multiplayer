"""Exercise the actual prop client against a mock native rigid body on the CPU."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from mp_field_motion_check import RUNTIME, function


# Only the game's native constraint adapter is replaced. The room protocol and game-thread
# decision code are copied from the production source into the compiler's quoted-include path.
MOCK_BOND_HEADER = r'''
#pragma once
typedef struct { float frame[2][12]; uint8_t body[2]; } MpPropBond;
static int mp_prop_bonds_available(void);
static int mp_prop_bond_read(Cpu *cpu, MpFieldActor a, MpFieldActor b, MpPropBond *out);
static int mp_prop_bond_apply(Cpu *cpu, MpFieldActor a, MpFieldActor b, const MpPropBond *shape);
static int mpb_apply_checked(Cpu *cpu, MpFieldActor a, MpFieldActor b, const MpPropBond *shape, const MpPropBond *expected);
'''


SHIM = r'''
#include <assert.h>
#include <stdarg.h>
#include "mp_cart.c"

const int rt_game_version = 121;
static uint8_t memory[0x12000];
static const uint64_t actor_at=0x1000, body_at=0x3000;
static const uint64_t recall_state=0x4000, player_at=0x4800, table_at=0x5200, power_at=0x6200, entry_at=0x7200;
static uint64_t tick=1000, motion=PHIVE_DYNAMIC;
static unsigned forced, velocity_writes;
static const uint32_t signature[]={0xa9bd7bfd,0xf9000bf5};

void rt_log(const char *fmt, ...) {(void)fmt;}
void plat_mutex_lock(PlatMutex *m) {(void)m;}
void plat_mutex_unlock(PlatMutex *m) {(void)m;}
uint64_t plat_now_ns(void) {return tick*1000000;}
uint64_t game_player_actor(void) {return player_at;}
int game_player_pos(float p[3]) {p[0]=40; p[1]=p[2]=0; return 1;}
int input_camera_context(void) {return 0;}
int mp_pair_matrix(uint64_t now, float matrix[12]) {(void)now; (void)matrix; return 0;}
int plat_mem_read(uint64_t at, void *out, size_t n) {
    if (at==0x70046cd480ull && n==sizeof recall_state) {memcpy(out,&recall_state,n); return 1;}
    if (at==force_matrix && n==sizeof signature) {memcpy(out,signature,n); return 1;}
    if (!at || at>sizeof memory || n>sizeof memory-at) return 0;
    memcpy(out,memory+at,n); return 1;
}
static void set_u32(uint64_t at, uint32_t value) {memcpy(memory+at,&value,sizeof value);}
static void set_u64(uint64_t at, uint64_t value) {memcpy(memory+at,&value,sizeof value);}
static void empty_call(Cpu *c) {(void)c;}
GuestFn rt_dispatch_lookup(uint64_t pc) {(void)pc; return empty_call;}
uint64_t rt_call(Cpu *c, uint64_t pc, int n, ...) {
    (void)c;
    va_list args;
    va_start(args,n);
    uint64_t subject=va_arg(args,uint64_t), result=0;
    if (pc==main_body) {assert(subject==actor_at); result=body_at;}
    else if (pc==force_matrix) {
        assert(subject==actor_at);
        float *m=(float *)(uintptr_t)va_arg(args,uint64_t), root[12];
        read_matrix(root,m);
        memcpy(memory+actor_at+0x2b4,root,sizeof root);
        memcpy(memory+body_at+0x98,m,sizeof root);
        forced++;
    } else {
        assert(subject==body_at);
        if (pc==motion_type) result=motion;
        else if (pc==change_motion) motion=va_arg(args,uint64_t);
        else {
            assert(pc==linear_velocity || pc==angular_velocity);
            velocity_writes++;
            uint64_t vector=va_arg(args,uint64_t);
            memcpy(memory+body_at+(pc==linear_velocity ? 0xf8 : 0x104),(void *)(uintptr_t)vector,3*sizeof(float));
        }
    }
    va_end(args);
    return result;
}
'''

BOND_CASES = r'''
static int adapter_available, native_present[3][3], applied[3][3], inspected[3][3];
static MpPropBond native_shapes[3][3];
static Cart *placements[3];
static const char *keys[] = {"1000000000000001","2000000000000002","3000000000000003"};
static const char *frame_a = "1.2500,2.5000,3.7500,0.0000,-1.0000,0.0000,1.0000,0.0000,0.0000,0.0000,0.0000,1.0000";
static const char *frame_b = "-3.7500,-2.5000,-1.2500,1.0000,0.0000,0.0000,0.0000,0.0000,-1.0000,0.0000,1.0000,0.0000";
static const MpPropBond native_shape = { .frame={
    {0,-1,0,1.25f,1,0,0,2.5f,0,0,1,3.75f},
    {1,0,0,-3.75f,0,0,-1,-2.5f,0,1,0,-1.25f},
}};
static int adapter_index(MpFieldActor a) {
    for (int i=0;i<3;i++)
        if (placements[i] && placements[i]->local.actor==a.actor && placements[i]->local.generation==a.generation) return i;
    assert(0 && "stale actor passed to bond adapter");
    return -1;
}
static int mp_prop_bonds_available(void) {return adapter_available;}
static int mp_prop_bond_read(Cpu *cpu, MpFieldActor a, MpFieldActor b, MpPropBond *out) {
    (void)cpu; int i=adapter_index(a),j=adapter_index(b);
    assert(i<j); inspected[i][j]++;
    if (native_present[i][j]>0) *out=native_shapes[i][j];
    return native_present[i][j];
}
static int mp_prop_bond_apply(Cpu *cpu, MpFieldActor a, MpFieldActor b, const MpPropBond *shape) {
    (void)cpu; int i=adapter_index(a),j=adapter_index(b);
    assert(i<j);
    if (shape && native_present[i][j]) return memcmp(shape,&native_shapes[i][j],sizeof *shape) ? -1 : 1;
    applied[i][j]++;
    native_present[i][j]=shape!=NULL;
    if (shape) native_shapes[i][j]=*shape;
    return 1;
}
static int mpb_apply_checked(Cpu *cpu, MpFieldActor a, MpFieldActor b, const MpPropBond *shape, const MpPropBond *expected) {
    MpPropBond current;
    if (mp_prop_bond_read(cpu,a,b,&current)!=1 || memcmp(expected,&current,sizeof current)) return -1;
    return mp_prop_bond_apply(cpu,a,b,shape);
}
static void start_bonds(void) {
    char packet[MP_FIELD_PACKET];
    char *ready[]={"CART_READY","prop2"}, *bonds_ready[]={"CART_BONDS_READY","bond1"};
    mp_cart_reset(); mp_cart_message(2,ready);
    mp_cart_message(2,bonds_ready);
    assert(!bonds_enabled);
    assert(mp_cart_next(packet,tick) && !strcmp(packet,"CART_BONDS\tbond1\n"));
    mp_cart_message(2,bonds_ready);
    assert(bonds_enabled);
    // Distinct native actor handles and native placement data. Install higher keys in lower slots.
    for (int i=2;i>=0;i--) {
        uint64_t key=strtoull(keys[i],NULL,16), actor=0x8000+0x1000*i, placement=0xf000+0x100*i;
        uint32_t generation=20+i;
        set_u32(actor+0x10,generation); set_u32(actor+0x24,4); set_u64(actor+0x18,0x400);
        set_u64(actor+0x370,placement); set_u64(placement+0x88,key);
        mp_cart_seen(key,(MpFieldActor){actor,generation},"SpObj_Cart_A_01",tick);
        Cart *p=placements[i]=find_cart(key);
        assert(p && local_cart(p));
        p->group=7; p->role=CART_FREE; p->ack_sent=1; p->epoch=p->sampled_epoch=2;
        p->revision=6; p->sampled=tick; p->reply_due=tick+100000;
    }
}
static void bond_tick(Cpu *cpu) {
    Cart loaded[3];
    tick+=120;
    for (int i=0;i<3;i++) {
        placements[i]->seen=placements[i]->sampled=tick;
        loaded[i]=*placements[i];
    }
    for (unsigned i=0;i<3;i++) bonds_tick(cpu,loaded,3,tick);  // at most one native pair per game tick
}
static void receive_joint(int last, unsigned token_a, unsigned token_b, unsigned rev, int set) {
    char ta[16],tb[16],r[16];
    snprintf(ta,sizeof ta,"%u",token_a); snprintf(tb,sizeof tb,"%u",token_b); snprintf(r,sizeof r,"%u",rev);
    char *f[]={"CART_BOND_STATE",(char*)keys[0],ta,(char*)keys[last],tb,r,set?"set":"clear",
               (char*)(set?frame_a:"-"),(char*)(set?frame_b:"-")};
    assert(mp_cart_message(9,f));
}
static void state_for(int last, unsigned rev, int set) {
    receive_joint(last,placements[0]->token,placements[last]->token,rev,set);
}
static void expect_local_joint(unsigned rev, int set) {
    char expected[MP_FIELD_PACKET], packet[MP_FIELD_PACKET];
    snprintf(expected,sizeof expected,"CART_BOND\t%s\t%u\t2\t6\t%s\t%u\t2\t6\t%u\t%s\t%s\t%s\n",
             keys[0],placements[0]->token,keys[1],placements[1]->token,rev,set?"set":"clear",
             set?frame_a:"-",set?frame_b:"-");
    assert(mp_cart_next(packet,tick) && !strcmp(packet,expected));
    assert(!mp_cart_next(packet,tick));   // retry interval suppresses duplicates before an acknowledgement
}
static void exercise_bonds(Cpu *cpu) {
    char packet[MP_FIELD_PACKET];
    adapter_available=1;
    start_bonds();
    placements[0]->role=CART_SELF;
    native_present[0][1]=1; native_shapes[0][1]=native_shape;
    bond_tick(cpu);
    expect_local_joint(0,1);
    state_for(1,1,1);   // echoed set must not apply an already present joint
    bond_tick(cpu);
    assert(applied[0][1]==0 && !mp_cart_next(packet,tick));
    native_present[0][1]=-1;
    unsigned reads=inspected[0][1];
    for (int i=0;i<4;i++) {
        bond_tick(cpu);
        assert(!mp_cart_next(packet,tick));
    }
    assert(inspected[0][1]>reads && !applied[0][1]);   // unreadable list cannot mean detached
    native_present[0][1]=0;
    bond_tick(cpu); assert(!mp_cart_next(packet,tick));
    bond_tick(cpu); expect_local_joint(1,0);
    state_for(1,2,0);
    bond_tick(cpu); assert(!mp_cart_next(packet,tick));
    native_present[0][1]=1; native_shapes[0][1]=native_shape;
    bond_tick(cpu); expect_local_joint(2,1);
    state_for(1,3,1); bond_tick(cpu);
    assert(!applied[0][1]);

    unsigned old_a=placements[0]->token, old_b=placements[1]->token;
    native_present[0][1]=0;
    start_bonds();  // new native load tokens, and no authority on this connection
    receive_joint(1,old_a,old_b,90,1);
    receive_joint(1,placements[0]->token,old_b,91,1);
    bond_tick(cpu); assert(!native_present[0][1]);
    state_for(1,3,1); state_for(2,8,1);
    bond_tick(cpu);
    assert(native_present[0][1] && native_present[0][2]);
    assert(applied[0][1]==1 && applied[0][2]==1);
    assert(!memcmp(&native_shapes[0][1],&native_shape,sizeof native_shape));
    state_for(1,2,0); state_for(1,3,1); bond_tick(cpu);
    assert(applied[0][1]==1 && native_present[0][1]);
    // Group membership can already have changed while the old list still reports the constraint.
    placements[1]->group=0;
    state_for(1,4,0); bond_tick(cpu);
    assert(!native_present[0][1] && applied[0][1]==2 && native_present[0][2] && applied[0][2]==1);
    state_for(1,4,0); bond_tick(cpu);
    assert(applied[0][1]==2);
    state_for(1,5,1); bond_tick(cpu);
    assert(native_present[0][1] && applied[0][1]==3);
    assert(native_present[0][2] && applied[0][2]==1 && !applied[1][2]);
    bond_tick(cpu);   // observe the original pivots before the next room update
    const char *original=frame_a; frame_a=frame_b;
    state_for(1,6,0); state_for(1,7,1); bond_tick(cpu);
    assert(!native_present[0][1] && native_present[0][2]);
    for (int i=0; i<7; i++) bond_tick(cpu);
    assert(applied[0][1]==5 && native_present[0][1]);
    assert(!memcmp(native_shapes[0][1].frame[0],native_shape.frame[1],sizeof native_shape.frame[1]));
    // A previously unseen local joint between the same endpoints must survive a conflicting replay.
    native_shapes[0][1].frame[0][3]+=5;
    frame_a=original; state_for(1,8,1); bond_tick(cpu);
    assert(applied[0][1]==5 && native_present[0][1] && applied[0][2]==1);
    assert(!mp_cart_next(packet,tick));
    mp_cart_reset();
}
static void typed_state(int i, int j, unsigned rev, int set, char *body_a, char *body_b) {
    char ta[16],tb[16],revision[16];
    snprintf(ta,sizeof ta,"%u",placements[i]->token);
    snprintf(tb,sizeof tb,"%u",placements[j]->token);
    snprintf(revision,sizeof revision,"%u",rev);
    char *fields[]={"CART_BOND2_STATE",(char*)keys[i],ta,(char*)keys[j],tb,revision,set?"set":"clear",
                    (char*)(set?frame_a:"-"),(char*)(set?frame_b:"-"),body_a,body_b};
    assert(mp_cart_message(11,fields));
}

static void exercise_typed_bonds(Cpu *cpu) {
    char packet[MP_FIELD_PACKET], expected[MP_FIELD_PACKET];
    memset(native_present,0,sizeof native_present);
    memset(applied,0,sizeof applied);
    start_bonds();
    placements[0]->role=CART_SELF;
    native_present[0][1]=1;
    native_shapes[0][1]=native_shape;
    native_shapes[0][1].body[0]=2; native_shapes[0][1].body[1]=3;
    bond_tick(cpu);
    assert(!mp_cart_next(packet,tick));  // a secondary joint cannot be described to a bond1 room
    char *feature[]={"CART_FEATURE","bond2"}, *ready[]={"CART_BONDS_READY","bond2"};
    mp_cart_message(2,feature);
    assert(mp_cart_next(packet,tick) && !strcmp(packet,"CART_BONDS\tbond2\n"));
    mp_cart_message(2,ready);
    assert(bonds_enabled==2);
    bond_tick(cpu);
    snprintf(expected,sizeof expected,"CART_BOND2\t%s\t%u\t2\t6\t%s\t%u\t2\t6\t0\tset\t%s\t%s\t2\t3\n",
             keys[0],placements[0]->token,keys[1],placements[1]->token,frame_a,frame_b);
    assert(mp_cart_next(packet,tick) && !strcmp(packet,expected));
    typed_state(0,1,1,1,"2","3");
    // A is held locally while the game connects free members B and C of that assembly.
    native_present[1][2]=1;
    native_shapes[1][2]=native_shape;
    native_shapes[1][2].body[0]=6; native_shapes[1][2].body[1]=2;
    bond_tick(cpu);
    snprintf(expected,sizeof expected,"CART_BOND2\t%s\t%u\t2\t6\t%s\t%u\t2\t6\t0\tset\t%s\t%s\t6\t2\n",
             keys[1],placements[1]->token,keys[2],placements[2]->token,frame_a,frame_b);
    assert(mp_cart_next(packet,tick) && !strcmp(packet,expected));
    typed_state(1,2,1,1,"6","2");
    placements[0]->role=CART_FREE;
    typed_state(0,2,1,1,"1","0");
    bond_tick(cpu);
    assert(native_present[0][1] && native_present[0][2] && native_present[1][2]);
    assert(native_shapes[0][2].body[0]==1 && native_shapes[1][2].body[0]==6 && native_shapes[1][2].body[1]==2);
    typed_state(0,1,2,0,"7","3");     // unsupported selector and downgraded packet cannot clear the edge
    state_for(1,9,0);
    bond_tick(cpu);
    assert(native_present[0][1] && bond_for(placements[0],placements[1])->revision==1);
    typed_state(0,1,2,0,"4","3");     // different body pair on these actors
    bond_tick(cpu);
    assert(native_present[0][1]);
    typed_state(0,1,3,0,"2","3");
    bond_tick(cpu);
    assert(!native_present[0][1] && native_present[0][2] && native_present[1][2]);
    typed_state(0,1,4,1,"0","6");
    bond_tick(cpu);
    assert(native_present[0][1] && native_shapes[0][1].body[1]==6);
    bond_tick(cpu);
    placements[0]->role=CART_SELF;
    native_present[0][1]=0;
    bond_tick(cpu); bond_tick(cpu);
    snprintf(expected,sizeof expected,"CART_BOND2\t%s\t%u\t2\t6\t%s\t%u\t2\t6\t4\tclear\t-\t-\t0\t6\n",
             keys[0],placements[0]->token,keys[1],placements[1]->token);
    assert(mp_cart_next(packet,tick) && !strcmp(packet,expected));
    mp_cart_reset();
}

'''


CASES = r'''
int main(void) {
    Cpu cpu={0};
    uint64_t key=0x1122334455667788ull, name_at=0x400, placement=0x2000;
    uint32_t generation=9, state=4;
    char *kind="SpObj_Cart_A_01", *id="1122334455667788";
    char *origin="2,0,0,1,0,0,0,1,0,0,0,1", *moved="8,0,0,1,0,0,0,1,0,0,0,1";
    float root[12], matrix[12]={1,0,0,2,0,1,0,0,0,0,1,0};
    assert(mp_pose_parse(root,origin));
    memcpy(memory+actor_at+0x10,&generation,4); memcpy(memory+actor_at+0x24,&state,4);
    memcpy(memory+actor_at+0x18,&name_at,8); strcpy((char *)memory+name_at,kind);
    memcpy(memory+actor_at+0x370,&placement,8); memcpy(memory+placement+0x88,&key,8);
    memcpy(memory+actor_at+0x2b4,root,sizeof root); memcpy(memory+body_at+0x98,matrix,sizeof matrix);

    char *ready[]={"CART_READY","prop2"};
    char *hint[]={"CART_STORED",id,kind,"9",moved};
    char *stale[]={"CART_STORED",id,kind,"8",origin};
    mp_cart_reset();
    mp_cart_message(2,ready);
    mp_cart_message(5,hint);
    mp_cart_message(5,stale);
    mp_cart_seen(key,(MpFieldActor){actor_at,generation},kind,tick);
    Cart *cart=find_cart(key);
    assert(cart && cart->preview_revision==9 && cart->revision==0);
    mp_cart_message(5,stale);
    mp_cart_apply(&cpu);
    assert(forced==1 && motion==PHIVE_KEYFRAMED);
    assert(plat_mem_read(body_at+0x98,matrix,sizeof matrix) && matrix[3]==8);
    char out[MP_FIELD_PACKET];
    assert(mp_cart_next(out,tick) && !strncmp(out,"CART_BIND\t",10) && strstr(out,"\t2.0000,"));
    assert(!mp_cart_next(out,++tick));   // waiting for the room, no claim or acknowledgement

    char *frame[]={"CART_FRAME",id,"1","2","10","free",moved,"0","0,0,0,0,0,0"};
    mp_cart_message(9,frame);
    assert(cart->revision==10 && !cart->preview_revision);
    mp_cart_message(5,stale);
    mp_cart_apply(&cpu);
    assert(mp_cart_next(out,tick) && !strncmp(out,"CART_ACK\t",9) && strstr(out,"\t8.0000,"));
    mp_cart_apply(&cpu);
    assert(motion==PHIVE_DYNAMIC && !driven_count);

    // Disconnect during a preview returns the native body to dynamic physics on the next tick.
    mp_cart_reset();
    mp_cart_message(2,ready);
    mp_cart_seen(key,(MpFieldActor){actor_at,generation},kind,++tick);
    mp_cart_message(5,stale);
    mp_cart_apply(&cpu);
    assert(forced==2 && motion==PHIVE_KEYFRAMED);
    mp_cart_reset();
    mp_cart_apply(&cpu);
    assert(motion==PHIVE_DYNAMIC && !driven_count);
    // A distant player selects one actively rewinding actor. Cursor mode, a recycled handle,
    // a different target, and a dead actor must never produce an ownership request.
    tick+=100;
    mp_cart_message(2,ready);
    char *feature[]={"CART_FEATURE","recall1"};
    mp_cart_message(2,feature);
    mp_cart_seen(key,(MpFieldActor){actor_at,generation},kind,tick);
    cart=find_cart(key);
    char token[12];
    snprintf(token,sizeof token,"%u",cart->token);
    mp_cart_apply(&cpu);
    assert(mp_cart_next(out,tick) && !strncmp(out,"CART_BIND\t",10));
    char *peer_frame[]={"CART_FRAME",id,token,"3","11","peer",moved,"1100","4,0,0,0,0,1"};
    mp_cart_message(9,peer_frame);
    set_u64(player_at+0x228,table_at); set_u64(table_at+0x120,power_at);
    set_u32(power_at+0x420,4); set_u64(power_at+0x2f8,entry_at);
    set_u32(power_at+0x300,55); set_u32(entry_at+0x48,55); set_u64(entry_at+0x40,actor_at);
    assert(!recall_target().actor);
    set_u64(recall_state+0x610,1ull<<55);
    set_u32(power_at+0x420,3); assert(!recall_target().actor);
    set_u32(power_at+0x420,4); set_u32(entry_at+0x48,56); assert(!recall_target().actor);
    set_u32(entry_at+0x48,55); set_u32(actor_at+0x24,9); assert(!recall_target().actor);
    set_u32(actor_at+0x24,4);
    const uint64_t other_actor=0x7800;
    set_u32(other_actor+0x10,generation+1); set_u32(other_actor+0x24,4); set_u64(entry_at+0x40,other_actor);
    mp_cart_apply(&cpu);
    assert(motion==PHIVE_KEYFRAMED && !cart->recalling && !mp_cart_next(out,tick));
    // The game sampled now before locking, while the scan thread recorded a newer seen time.
    mp_cart_seen(key,(MpFieldActor){actor_at,generation},kind,tick+2);
    mp_cart_apply(&cpu);
    assert(driven_count==1 && motion==PHIVE_KEYFRAMED && !mp_cart_next(out,tick));
    set_u64(entry_at+0x40,actor_at);
    assert(recall_target().actor==actor_at && recall_target().generation==generation);
    mp_cart_apply(&cpu);
    assert(!cart->close_enough && cart->recalling && mp_cart_next(out,tick));
    assert(!strncmp(out,"CART_RECALL\t",12));
    peer_frame[4]="12"; peer_frame[7]="1150"; mp_cart_message(9,peer_frame);
    assert(!mp_cart_next(out,++tick));      // an ordinary stream frame cannot bypass the request cooldown
    char *own_frame[]={"CART_FRAME",id,token,"4","13","self",moved,"0","4,0,0,0,0,1"};
    mp_cart_message(9,own_frame);
    tick+=100; assert(!mp_cart_next(out,tick)); // old role's sample cannot be published in epoch 4
    unsigned writes_before=velocity_writes, force_before=forced;
    mp_cart_apply(&cpu);
    assert(motion==PHIVE_DYNAMIC && !driven_count && forced==force_before && velocity_writes==writes_before);
    peer_frame[4]="99"; mp_cart_message(9,peer_frame);
    assert(cart->role==CART_SELF && cart->epoch==4 && cart->revision==13);
    // Mock the next native rewind step. Both the published position and velocity must come from it.
    float backwards=-3, rewound=6;
    memcpy(memory+body_at+0xf8,&backwards,sizeof backwards);
    memcpy(memory+body_at+0x98+3*sizeof(float),&rewound,sizeof rewound);
    memcpy(memory+actor_at+0x2b4,&rewound,sizeof rewound);
    mp_cart_apply(&cpu);
    assert(mp_cart_next(out,tick) && !strncmp(out,"CART_STEP\t",10) && strstr(out,"\t6.0000,"));
    assert(strstr(out,"\t-3.0000,0.0000,0.0000,0.0000,0.0000,0.0000\t1\n"));
    set_u64(recall_state+0x610,0);
    mp_cart_apply(&cpu); assert(!cart->recalling && !cart->holding);
    exercise_bonds(&cpu);
    exercise_typed_bonds(&cpu);
    return 0;
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default=shutil.which('clang') or shutil.which('cc') or 'clang')
    cc = parser.parse_args().cc
    field = (RUNTIME/'mp_world_field.c').read_text()
    figure = (RUNTIME/'link_figure.c').read_text()
    parts = [SHIM, *(function(field, 'int '+fn+'(') for fn in ('mp_pose_valid','mp_pose_parse','mp_pose_format')),
             function(figure, 'static void quat_of('), function(figure, 'static void mat_of('),
             'void link_figure_quat_of(const float *m, float q[4]) {quat_of(m,q);}',
             'void link_figure_mat_of(const float q[4], float *m) {mat_of(q,m);}', BOND_CASES, CASES]
    with tempfile.TemporaryDirectory(prefix='mp-cart-') as directory:
        root = Path(directory)
        for name in ('mp_cart.c','mp_cart_bonds.h'):
            shutil.copyfile(RUNTIME/name,root/name)
        (root/'mp_prop_bonds.h').write_text(MOCK_BOND_HEADER)
        source = root/'check.c'
        exe = source.with_suffix('.exe' if os.name=='nt' else '')
        source.write_text('\n'.join(parts))
        subprocess.run([cc,'-std=c11','-O2','-I',str(RUNTIME),str(source),'-o',str(exe),
                        *([] if os.name=='nt' else ['-lm'])],check=True)
        subprocess.run([str(exe)],check=True)
    print('Native prop preload, physical acknowledgement, disconnect, Recall handoff and typed fixed-joint synchronization checks passed.')


if __name__=='__main__':
    main()
