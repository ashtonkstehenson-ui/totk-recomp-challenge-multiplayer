"""Run the native glue adapter on a CPU fixture. Optionally fingerprint the private 1.2.1 main."""
import argparse
from bisect import bisect_right
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


CHECK = r'''
#include <assert.h>
#include <stdarg.h>
#include "mp_prop_bonds.h"
#ifdef MPB_LIFTED
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#endif
void f_70006d8f70(Cpu *);
void f_70006a28cc(Cpu *);
void f_7002ac520c(Cpu *);
void f_70015a78c4(Cpu *);
void f_700068aac4(Cpu *);
void f_7000656be0(Cpu *);
volatile int g_fnprof;
void fnprof_hit(uint64_t address,uint64_t lr,uint64_t x0) {(void)address;(void)lr;(void)x0;}
void rt_dispatch(Cpu *cpu) {(void)cpu;assert(!"fixture should never resolve a dynamic extension controller");}
#endif

const int rt_game_version = 121;
static unsigned char mem[0x40000];
static int enabled, incomplete, bad_node, stale_after_scan, changed_getter, changed_resolver;
static uint64_t missing_list_body;
static unsigned added, removed, scans;
static const MpFieldActor a={0x1000,11}, b={0x5000,22}, c={0x9000,33};
static const uint64_t ab=0x12000, ac=0x13000, duplicate=0x14000;
static unsigned wanted_role[2];
static const MpPropBond pivots = {.frame={
    {0,-1,0,1.25f, 1,0,0,-.75f, 0,0,1,2},
    {1,0,0,1.5f, 0,0,-1,-2, 0,1,0,.25f}
}};
static void u64(uint64_t at, uint64_t v) {memcpy(mem+at,&v,sizeof v);}
static void u32(uint64_t at, uint32_t v) {memcpy(mem+at,&v,sizeof v);}
static uint64_t get(uint64_t at) {uint64_t v;memcpy(&v,mem+at,8);return v;}
static uint64_t body(MpFieldActor actor) {return actor.actor+0x3000;}
static uint64_t rigid(MpFieldActor actor,unsigned slot) {return body(actor)+0x300*slot;}
static uint64_t receiver(MpFieldActor actor) {return actor.actor+0x2200;}
static void endpoint(MpFieldActor actor) {
    uint64_t start=actor.actor, table=start+0x700, physics=start+0x1000, entity=start+0x1400;
    u32(start+0x10,actor.generation); u32(start+0x24,4);
    u64(start+0x370,start+0x500); u64(start+0x588,start+0x41);
    u64(start+0x228,table); u64(table+0x50,physics); u64(physics+0x20,entity);
    u64(entity+0x150,body(actor)); u64(table+0x480,receiver(actor)); u64(receiver(actor)+0x18,start);
    u64(entity+0xd8,start+0x1800);u64(start+0x1818,start+0x1900);u64(table+0x288,start+0x2000);
    u64(body(actor)+0x110,start+0x2800);u32(start+0x2828,actor.generation);
    u32(body(actor)+0x150,actor.generation+1);u64(body(actor)+0x70,start+0x2a00);
    u32(entity+0x18,1);u64(entity+0x20,start+0x1a00);u64(start+0x1a00,start+0x1a20);
    u64(start+0x1a28,start+0x1a60);u32(start+0x1a70,3);u64(start+0x1a78,start+0x1b00);
    u32(entity+0xe8,3);u64(entity+0xf0,start+0x1c00);
    for(unsigned slot=0;slot<3;++slot) {
        mem[entity+0x108+slot]=(uint8_t)slot;u32(start+0x1c00+slot*20,slot);
        u32(start+0x1c08+slot*20,slot);u64(start+0x1b08+slot*24,rigid(actor,slot));
        u64(rigid(actor,slot)+0x110,start+0x2800);u32(rigid(actor,slot)+0x150,0x31+slot);
        u64(rigid(actor,slot)+0x70,start+0x2a00);
    }
}
static void edge(uint64_t joint, uint64_t first, uint64_t second, const MpPropBond *frames) {
    uint64_t config=joint+0x300;
    u64(joint,MPB_BASE+0x45e3640);u32(joint+0x10,8);mem[joint+0xec]=1;
    u64(joint+0xc0,joint+0x200);u64(joint+0x100,first);u64(joint+0x108,second);
    u64(joint+0x38,config);u64(config,MPB_BASE+0x45f3f80);
    memcpy(mem+config+0x70,frames->frame,sizeof frames->frame);
}
static const struct { unsigned offset; uint64_t words; } code[] = {
    {0x6d8f70,UINT64_C(0xaa0003e991040008)}, {0x6aaed4,UINT64_C(0xf9000bf5a9bd7bfd)},
    {0x120abcc,UINT64_C(0xa9014ff4a9be7bfd)}, {0x120ac04,UINT64_C(0xa9014ff4a9be7bfd)},
    {0x15a78c4,UINT64_C(0xa90d7bfdd104c3ff)}, {0x68aac4,UINT64_C(0xa9037bfdd10183ff)},
    {0x2ac520c,UINT64_C(0x394020083dc00020)}, {0x656be0,UINT64_C(0xa9017bfdd100c3ff)},
    {0x45f3fc8,MPB_BASE+0x2ac520c},
    {0x471dcb0,0x28000}
};
int plat_mem_read(uint64_t at, void *out, size_t len) {
    if (at < sizeof mem && len <= sizeof mem-at) {memcpy(out,mem+at,len);return 1;}
    if (!enabled || len!=8) return 0;
    for (unsigned i=0;i<sizeof code/sizeof code[0];++i)
        if (at==MPB_BASE+code[i].offset) {memcpy(out,&code[i].words,8);return 1;}
    return 0;
}
static void unused_guest(Cpu *cpu) {(void)cpu;}
GuestFn rt_dispatch_lookup(uint64_t address) {(void)address;return unused_guest;}
static int closef(float x,float y) {return fabsf(x-y)<0.0001f;}
static void verify_inverse(const float *frame,const float *inverse) {
    // Independently compose the transmitted local frame with the native constructor input.
    for (int i=0;i<3;++i) for (int j=0;j<4;++j) {
        float sum=j==3 ? frame[4*i+3] : 0;
        for (int k=0;k<3;++k) sum+=frame[4*i+k]*inverse[4*k+j];
        assert(closef(sum,(float)(i==j)));
    }
}
#ifdef MPB_LIFTED
// Stand-ins for the engine's allocator, actor registry, locks and message service.
// The command bodies, active flag test, first endpoint getter, and frame math are stock.
static struct {
    uint8_t actor[0x400], peer[0x200], tag[0x40], table[0x300], entity[0x170],
            phive[0x50], receiver[0x30], holder[0x30], combined[0x30], group[0x90],
            body[3][0x180], joint[0x120], descriptor[0xc0];
    unsigned activated, sent, erased;
} stock;
static void assign_ptr(void *base, size_t off, const void *value) {
    uintptr_t bits=(uintptr_t)value;memcpy((uint8_t *)base+off,&bits,sizeof bits);
}
void f_7002b17290(Cpu *c) {memcpy((void *)(uintptr_t)c->x[0],(const void *)(uintptr_t)c->x[1],c->x[2]);}
void f_70006aba10(Cpu *c) {
    assert(c->x[0]==(uintptr_t)stock.holder);memcpy(stock.descriptor,(void *)(uintptr_t)c->x[1],0xc0);
    uintptr_t bodies[2];memcpy(bodies,stock.descriptor+0x10,16);
    assert(bodies[0]==(uintptr_t)stock.body[wanted_role[0]] && bodies[1]==(uintptr_t)stock.peer);
    assign_ptr(stock.joint,0x100,stock.body[wanted_role[0]]);assign_ptr(stock.joint,0x108,stock.peer);
    c->x[0]=(uintptr_t)stock.joint;
}
void f_7000e4e2ec(Cpu *c) {
    assert(c->x[0]==(uintptr_t)stock.joint && stock.joint[0xec]==1);
    stock.joint[0x10]=8;stock.activated++;
}
void f_7002b17270(Cpu *c) {assert(c->x[0]==(uintptr_t)(stock.joint+0x18));}
void f_7002b17280(Cpu *c) {assert(c->x[0]==(uintptr_t)(stock.joint+0x18));}
void f_70009ee828(Cpu *c) {assert(c->x[0]==(uintptr_t)(stock.tag+0x18));c->x[0]=1;}
void f_7000753530(Cpu *c) {assign_ptr((void *)(uintptr_t)c->x[8],0,stock.actor);}
void f_7001656c54(Cpu *c) {
    assert(c->x[0]==(uintptr_t)(stock.actor+0x378));
    uint32_t payload[2];uintptr_t joint;
    memcpy(payload,(void *)(uintptr_t)c->x[2],8);memcpy(&joint,(void *)(uintptr_t)c->x[3],8);
    assert(payload[1]==0x2051000c && joint==(uintptr_t)stock.joint);stock.sent++;
}
void f_7000e4c930(Cpu *c) {assert(c->x[0]==(uintptr_t)stock.joint);stock.erased++;}
void f_7000f85448(Cpu *c) {(void)c;}

static void stock_frames(Cpu *cpu, const uint64_t arg[8]) {
    memset(&stock,0,sizeof stock);
    // A single local GOT page supplies the identity bottom row read by the stock setter.
    void *address=(void *)(uintptr_t)(MPB_BASE+0x4610000);
#ifdef _WIN32
    assert(VirtualAlloc(address,0x20000,MEM_COMMIT|MEM_RESERVE,PAGE_READWRITE)==address);
#else
    assert(mmap(address,0x20000,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0)==address);
#endif
    _Alignas(16) uint8_t constant[0x240]={0}, config[0xd0]={0}, havok[0xf0]={0}, stack[0x600]={0};
    const float bottom[4]={0,0,0,1};memcpy(constant+0x230,bottom,16);
    assign_ptr(address,0x9498,constant);assign_ptr(address,0x1e508,(const void *)(uintptr_t)arg[5]);
    assign_ptr(address,0x1e1b8,"");assign_ptr(config,0x40,havok);
    assign_ptr(stock.receiver,0x18,stock.actor);assign_ptr(stock.actor,0x228,stock.table);
    assign_ptr(stock.table,0x50,stock.phive);assign_ptr(stock.table,0x288,stock.combined);
    assign_ptr(stock.combined,0x20,stock.group);assign_ptr(stock.receiver,0x28,stock.group);
    assign_ptr(stock.phive,0x20,stock.entity);assign_ptr(stock.entity,0xd8,stock.holder);
    assign_ptr(stock.holder,0x18,stock.holder);
    // Stock native body resolver follows the actor's authored controller/slot arrays,
    // including the axis, wheel and steering roles used by the SwitchWheel fixture.
    uint64_t controllers[1], group[2]={0}, pack[4]={0}, records[9]={0};
    MpbAlias aliases[3]={{0},{.role=1,.slot=1},{.role=2,.slot=2}};
    controllers[0]=(uintptr_t)group;group[1]=(uintptr_t)pack;pack[2]=3;pack[3]=(uintptr_t)records;
    assign_ptr(stock.entity,0x20,controllers);stock.entity[0x18]=1;
    assign_ptr(stock.entity,0xf0,aliases);stock.entity[0xe8]=3;
    assign_ptr(stock.entity,0x150,stock.body[0]);
    for(unsigned i=0;i<3;++i) {
        stock.entity[0x108+i]=(uint8_t)i;records[3*i+1]=(uintptr_t)stock.body[i];
        assign_ptr(stock.body[i],0x110,stock.tag);
    }
    cpu->sp=(uintptr_t)(stack+sizeof stack);
    // Check all seven stock selectors. Unconfigured selectors must not alias Main.
    for(unsigned i=0;i<7;++i) {
        cpu->x[0]=(uintptr_t)stock.entity;cpu->x[1]=i;f_7000656be0(cpu);
        assert(cpu->x[0]==(i<3 ? (uintptr_t)stock.body[i] : 0));
    }
    cpu->x[0]=(uintptr_t)stock.receiver;cpu->x[1]=arg[1];cpu->x[2]=(uintptr_t)stock.peer;
    cpu->x[3]=arg[3];cpu->x[4]=arg[4];cpu->x[5]=arg[5];cpu->x[6]=0;
    f_70015a78c4(cpu);   // builds the native descriptor, tags the joint and calls both registrations
    uintptr_t installed_group;
    memcpy(&installed_group,stock.joint+0x118,sizeof installed_group);
    assert(stock.activated==1 && installed_group==(uintptr_t)(stock.group+0x68));
    cpu->x[0]=(uintptr_t)config;cpu->x[1]=(uintptr_t)(stock.descriptor+0x20);
    cpu->x[2]=(uintptr_t)(stock.descriptor+0x50);
    f_7002ac520c(cpu);
    for(unsigned side=0;side<2;++side) {
        float matrix[12], solver[16];memcpy(matrix,config+0x70+48*side,48);memcpy(solver,havok+0x40+64*side,64);
        for(unsigned row=0;row<4;++row) for(unsigned col=0;col<4;++col) {
            float expected=row==3 ? bottom[col] : pivots.frame[side][4*row+col];
            if (row<3) assert(closef(matrix[4*row+col],expected));
            assert(closef(solver[4*col+row],expected));
        }
    }
    cpu->x[0]=(uintptr_t)(stock.actor+0x378);cpu->x[1]=(uintptr_t)stock.joint;cpu->x[2]=1;cpu->x[3]=1;
    f_700068aac4(cpu);
    assert(stock.sent==1 && stock.erased==1);
#ifdef _WIN32
    assert(VirtualFree(address,0,MEM_RELEASE));
#else
    assert(!munmap(address,0x20000));
#endif
}
#endif
uint64_t rt_call(Cpu *cpu,uint64_t address,int argc,...) {
    va_list va;uint64_t arg[8]={0};
    va_start(va,argc);for(int i=0;i<argc;++i)arg[i]=va_arg(va,uint64_t);va_end(va);
    cpu->x[20]++;cpu->v[3]++; // even callee-saved registers must survive the outer game hook
    switch (address-MPB_BASE) {
    case 0x6d8f70: {
#ifdef MPB_LIFTED
        assert(argc==1);cpu->x[0]=arg[0];f_70006d8f70(cpu);
#else
        MpbList *l=(void *)(uintptr_t)arg[0];
        assert(argc==1);l->capacity=64;l->entries=(uintptr_t)l->order;
#endif
        break;
    }
    case 0x6aaed4: {
        MpbList *l=(void *)(uintptr_t)arg[1];
        assert(argc==2);scans++;
        for (uint64_t joint=ab;joint<=duplicate;joint+=0x1000) {
            if (joint==ab && missing_list_body==arg[0]) continue;
            if (!get(joint) || (get(joint+0x100)!=arg[0] && get(joint+0x108)!=arg[0])) continue;
            l->nodes[l->count]=joint;l->order[l->count]=(uintptr_t)&l->nodes[l->count];l->count++;
        }
        if (incomplete) l->count=64;
        if (bad_node) {l->count=1;l->order[0]=(uintptr_t)l->order;}
        if (stale_after_scan) u32(b.actor+0x10,23);
        break;
    }
    case 0x120abcc: assert(argc==1);return get(arg[0]+0x100);
    case 0x120ac04: assert(argc==1);return changed_getter ? 0 : get(arg[0]+0x108);
    case 0x656be0: {
        assert(argc==2 && arg[1]<3);
        if (changed_resolver) return 0;
        MpFieldActor actor = arg[0]==a.actor+0x1400 ? a : b;
        assert(arg[0]==actor.actor+0x1400);
        return rigid(actor,(unsigned)arg[1]);
    }
    case 0x15a78c4: {
        assert(argc==7 && arg[0]==receiver(a) && arg[1]==wanted_role[0] &&
               arg[2]==rigid(b,wanted_role[1]) && arg[6]==0);
        for(unsigned j=0;j<2;++j)verify_inverse(pivots.frame[j],(float *)(uintptr_t)arg[3+j]);
        const float *common=(const float *)(uintptr_t)arg[5];
        for(int i=0;i<12;i++)assert(common[i]==(i==0 || i==5 || i==10));
#ifdef MPB_LIFTED
        stock_frames(cpu,arg);
#endif
        edge(ab,rigid(a,wanted_role[0]),rigid(b,wanted_role[1]),&pivots);added++;break;
    }
    case 0x68aac4:
        assert(argc==4 && arg[0]==a.actor+0x378 && arg[1]==ab && arg[2]==1 && arg[3]==1);
        u64(ab,0);removed++;break;
    default: assert(0);
    }
    return 0;
}
int main(void) {
    Cpu cpu={0}; cpu.x[20]=91;cpu.v[3]=44;rt_fpcr_sync(&cpu);Cpu saved=cpu;
    MpPropBond out={0}, reverse={0};
    memcpy(reverse.frame[1],pivots.frame[0],48);memcpy(reverse.frame[0],pivots.frame[1],48);
    assert(!mp_prop_bonds_available()); enabled=1;assert(mp_prop_bonds_available());
    endpoint(a);endpoint(b);endpoint(c);u64(0x280c8,0x29000);u64(0x290f8,0x2a000);
    edge(ac,body(c),body(a),&pivots);
    assert(mp_prop_bond_read(&cpu,a,b,&out)==0);
    assert(mp_prop_bond_apply(&cpu,a,b,NULL)==1);
    // A settling joint on another identified prop does not block the missing pair.
    u32(ac+0x10,0);
    assert(mp_prop_bond_read(&cpu,a,b,&out)==0);
    u32(ac+0x10,8);
    assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==0 && added==1);
    assert(mp_prop_bond_read(&cpu,b,a,&out)==1 && !memcmp(&out,&reverse,sizeof out));
    assert(mp_prop_bond_apply(&cpu,b,a,&reverse)==1 && added==1);
    missing_list_body=body(a);
    assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==-1);
    u32(ab+0x10,0);
    assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==-1);
    missing_list_body=0;
    assert(mp_prop_bond_read(&cpu,a,b,&out)==-1 && mp_prop_bond_read(&cpu,b,a,&out)==-1);
    assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==-1 && mp_prop_bond_apply(&cpu,b,a,NULL)==-1);
    u64(ab+0x108,0);
    assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==-1 && mp_prop_bond_apply(&cpu,b,a,&reverse)==-1);
    assert(added==1 && !removed);
    u64(ab+0x108,body(b));u32(ab+0x10,8);
    out=reverse;out.frame[1][3]+=0.5f;
    assert(mp_prop_bond_apply(&cpu,b,a,&out)==-1 && removed==0);
    out=reverse;out.frame[0][5]=NAN;assert(mp_prop_bond_apply(&cpu,b,a,&out)==-1);
    assert(mp_prop_bond_read(&cpu,a,c,&out)==1);
    edge(duplicate,body(b),body(a),&reverse);
    assert(mp_prop_bond_apply(&cpu,b,a,NULL)==-1 && removed==0);u64(duplicate,0);
    u64(ab+0x300,0x1234);assert(mp_prop_bond_apply(&cpu,a,b,NULL)==-1);u64(ab+0x300,MPB_BASE+0x45f3f80);
    u32(ab+0xf4,1);assert(mp_prop_bond_apply(&cpu,a,b,NULL)==-1);u32(ab+0xf4,0);
    mem[ab+0xec]=0;assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==-1);mem[ab+0xec]=1;
    changed_getter=1;assert(mp_prop_bond_apply(&cpu,a,b,NULL)==-1);changed_getter=0;
    stale_after_scan=1;assert(mp_prop_bond_apply(&cpu,a,b,NULL)==-1);stale_after_scan=0;u32(b.actor+0x10,22);
    assert(mp_prop_bond_apply(&cpu,b,a,NULL)==0 && removed==1);
    assert(mp_prop_bond_read(&cpu,a,c,&out)==1 && mp_prop_bond_read(&cpu,a,b,&out)==0);
    u64(receiver(a)+0x28,0x600);u64(receiver(b)+0x28,0x600);
    assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==-1); // zero/unavailable native body rotations
    edge(duplicate,body(b),body(c),&pivots); // the two sides of triangle A-C-B already exist
    MpPropBond roles=pivots;roles.body[0]=1;roles.body[1]=2;
    float world[2][12];
    for(unsigned e=0;e<2;++e) {
        mpb_inverse(pivots.frame[e],world[e]); // both authored pivots should land on world identity
        memcpy(mem+rigid(e ? b:a,roles.body[e])+0x98,world[e],48);
    }
    wanted_role[0]=1;wanted_role[1]=2;
    world[0][3]+=1.f;memcpy(mem+rigid(a,1)+0x98,world[0],48);
    assert(mp_prop_bond_apply(&cpu,a,b,&roles)==-1); // do not force a one-metre closure
    world[0][3]-=1.f;memcpy(mem+rigid(a,1)+0x98,world[0],48);
    changed_resolver=1;assert(mp_prop_bond_apply(&cpu,a,b,&roles)==-1);changed_resolver=0;
    u64(a.actor+0x1400+0x128,0x21000);assert(mp_prop_bond_apply(&cpu,a,b,&roles)==-1);
    u64(a.actor+0x1400+0x128,0);
    assert(mp_prop_bond_apply(&cpu,a,b,&roles)==0 && added==2);
    assert(mp_prop_bond_read(&cpu,b,a,&out)==1 && out.body[0]==2 && out.body[1]==1 &&
           !memcmp(reverse.frame,out.frame,sizeof out.frame));
    assert(mp_prop_bond_apply(&cpu,a,b,&roles)==1 && mp_prop_bond_apply(&cpu,a,b,&pivots)==-1);
    // Two authored selectors can point to one rigid body. Publish and accept its lowest selector.
    u32(a.actor+0x1400+0xe8,4);mem[a.actor+0x1400+0x108+3]=3;
    u32(a.actor+0x1c00+3*20,3);u32(a.actor+0x1c08+3*20,1);
    MpPropBond alias=roles;alias.body[0]=3;
    assert(mp_prop_bond_read(&cpu,a,b,&out)==1 && out.body[0]==1 && mp_prop_bond_apply(&cpu,a,b,&alias)==-1);
    assert(mpb_apply_checked(&cpu,a,b,NULL,&pivots)==-1 && removed==1);
    assert(mpb_apply_checked(&cpu,a,b,NULL,&roles)==0 && removed==2);
    assert(mp_prop_bond_read(&cpu,a,c,&out)==1 && mp_prop_bond_read(&cpu,c,b,&out)==1);
    u64(duplicate,0);u64(receiver(b)+0x28,0);
    roles.body[0]=8;assert(mp_prop_bond_apply(&cpu,a,b,&roles)==-1);
    roles.body[0]=6;assert(mp_prop_bond_apply(&cpu,a,b,&roles)==-1);
    wanted_role[0]=wanted_role[1]=0;
    uint64_t secondary=0x22000;u64(secondary+0x110,0x23000);u32(0x23028,b.generation);
    edge(duplicate,body(a),secondary,&pivots);
    assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==-1 && mp_prop_bond_apply(&cpu,b,a,&reverse)==-1);
    u64(duplicate,0);
    // A pair of unaliased controller bodies is still examined before declaring the actors unconnected.
    for(unsigned side=0;side<2;++side) {
        MpFieldActor x=side ? b:a;uint64_t extra=rigid(x,3);
        u32(x.actor+0x1a70,4);u64(x.actor+0x1b08+3*24,extra);
        u64(extra+0x110,x.actor+0x2800);u32(extra+0x150,0x34);
    }
    edge(duplicate,rigid(a,3),rigid(b,3),&pivots);
    assert(mp_prop_bond_read(&cpu,a,b,&out)==-1 && mp_prop_bond_read(&cpu,b,a,&out)==-1);u64(duplicate,0);
    incomplete=1;assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==-1);incomplete=0;
    bad_node=1;assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==-1);bad_node=0;
    u32(body(b)+0x150,UINT32_MAX);assert(mp_prop_bond_apply(&cpu,a,b,&pivots)==-1);
    assert(added==2 && removed==2 && scans>12 && !memcmp(&cpu,&saved,sizeof cpu));
    return 0;
}
'''


def check_main(main, source):
    sys.path.insert(0, str(source / 'recomp'))
    from nso import Nso
    image = Nso(str(main))
    regions = [(0x6d8f70, 0x1dc), (0x6aaed4, 0x70), (0x164f8cc, 0xb0),
               (0xf73460, 0xa8), (0xf73acc, 0x18), (0x2ac520c, 0xec),
               (0x1e97a14, 0x78), (0x68aac4, 0xd0), (0x15a78c4, 0x188),
               (0x6a28cc, 0x120), (0x120abcc, 0x70)]
    digest = sha256(b''.join(image.image[a:a + size] for a, size in regions)).hexdigest()
    assert image.build_id == '9b4e43650501a4d4489b4bbfdb740f26af3cf850'
    assert digest == '0dc0a25e1a843db13f809b462be01aa91dbcd5e8f9705e3ee39a7f501b16d4d7'
    secondary = image.image[0x656be0:0x656d34] + image.image[0x13c58c0:0x13c58d4]
    assert sha256(secondary).hexdigest() == '0a5e983843a019ceca28251dd19bf3b51eee677701d837457b4bef338cb9891f'
    rel = {k: value for k, kind, _, value in image.relocs if kind == 1027}
    assert rel[0x45f3fc8] == 0x2ac520c and rel[0x462e038] == 0x471dcb0
    print('Verified the private 1.2.1 method fingerprints and native relocations.')


def lift_fixture(directory):
    """Extract the stock command and frame routines into the temporary test translation unit."""
    chunks = sorted(directory.glob('main_[0-9]*.c'))
    cache = {}
    first_def = re.compile(r'^void f_([0-9a-f]+)\(Cpu \*c\) \{')

    def first_address(i):
        if i not in cache:
            with chunks[i].open() as source:
                cache[i] = next(int(m[1], 16) for line in source if (m := first_def.match(line)))
        return cache[i]

    functions = []
    for address in (0x70009aeccc, 0x70006a28cc, 0x7002ac520c, 0x70006d8f70,
                    0x70015a78c4, 0x700120abcc, 0x7000fb51f8, 0x700068aac4, 0x7000656be0, 0x70013c58c0):
        i = bisect_right(range(len(chunks)), address, key=first_address) - 1
        definition = f'void f_{address:x}(Cpu *c) {{'
        body = chunks[i].read_text().split(definition, 1)[1].split('\nvoid f_', 1)[0].rstrip()
        assert body.endswith('}'), f'incomplete generated function at {address:x}'
        functions.append(definition + body)
    code = '\n'.join(functions)
    calls = sorted(set(re.findall(r'(f_[0-9a-f]+)\(c\)', code)))
    return '#define RT_VLOCALS 1\n#include "simd.h"\n' + '\n'.join(f'void {fn}(Cpu *);' for fn in calls) + '\n' + code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default=shutil.which('clang') or shutil.which('cc') or 'clang')
    parser.add_argument('--main', type=Path, help='optional private 1.2.1 main NSO')
    parser.add_argument('--generated', type=Path, help='optional private directory of 1.2.1 main_NNNN.c files')
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    if args.main:
        check_main(args.main, source)
    with tempfile.TemporaryDirectory(prefix='mp-prop-bond-') as tmp:
        c_file = Path(tmp) / 'fixture.c'
        exe = Path(tmp) / ('fixture.exe' if os.name == 'nt' else 'fixture')
        objects = []
        if args.generated:
            native = Path(tmp) / 'native.c'
            native.write_text(lift_fixture(args.generated), encoding='utf-8')
            obj = native.with_suffix('.o')
            subprocess.run([args.cc, '-std=gnu11', '-O1', '-march=x86-64-v2', '-I', str(source/'runtime'),
                            '-c', str(native), '-o', str(obj)], check=True)
            objects.extend(['-DMPB_LIFTED', str(obj)])
        c_file.write_text(CHECK, encoding='utf-8')
        subprocess.run([args.cc, '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-O1',
                        '-I', str(source / 'runtime'), str(c_file), *objects, '-o', str(exe),
                        *([] if os.name == 'nt' else ['-lm'])], check=True)
        subprocess.run([str(exe)], check=True)
    print('Passed native glue adapter CPU checks for secondary endpoints, cyclic builds, selective removal and conflicts.')
    if args.generated:
        print('Executed ten stock routines including body selection, group registration, glue creation and selective removal, '
              'frame construction and both Havok frame writes against mocked engine services.')


if __name__ == '__main__':
    main()
