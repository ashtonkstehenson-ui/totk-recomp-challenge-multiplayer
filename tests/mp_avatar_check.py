"""Exercise the multiplayer avatar, equipment and climate decisions without a renderer."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from mp_field_motion_check import RUNTIME, function


STUBS = r'''
#include "net_mp.h"
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static int rt_game_version, failed;
static const char *setting;
static const char *cfg_get(const char *key) { (void)key; return setting; }
#define rt_log(...) ((void)0)
const LinkFigure *link_figure(void) { static LinkFigure figure; return &figure; }
static uint8_t memory[0x9000];
static int rd(uint64_t p, void *value, size_t n) {
    if (!p || p > sizeof memory || n > sizeof memory-p) return 0;
    memcpy(value, memory+p, n);
    return 1;
}
static void u32(unsigned p, uint32_t v) { memcpy(memory+p, &v, 4); }
static void u64(unsigned p, uint64_t v) { memcpy(memory+p, &v, 8); }
typedef int Sock;
static MpView view;
static int lock, duel_enabled, events, shield_up;
static char last_event[12];
static void plat_mutex_lock(int *m) {(void)m;}
static void plat_mutex_unlock(int *m) {(void)m;}
static int cfg_bool(const char *key) {(void)key; return duel_enabled;}
static int32_t plat_xchg32(int32_t *v, int32_t value) {int32_t old=*v; *v=value; return old;}
static int send_line(Sock s, int n, const char *const *f) {
    (void)s; assert(n>=3 && !strcmp(f[0],"ACT")); snprintf(last_event,sizeof last_event,"%s",f[1]); events++; return 1;
}
static int game_player_pose(float pos[3], float *yaw) {
    pos[0]=pos[1]=0; pos[2]=1; *yaw=3.14159265f; return 1;
}
static int game_player_anim_layers(char out[][64], int n) {
    assert(n>0); strcpy(out[0],shield_up?"Shield_Guard":"Nml_Wait"); return 1;
}
static int game_player_life(int *life,int *max) {(void)life;(void)max;assert(0);return 0;}
static int game_player_life_set(int life) {(void)life;assert(0);return 0;}
static int hit_hook_strike(const float p[3],int q) {(void)p;(void)q;assert(0);return 0;}
static GameGear observed[LF_GEAR];
static int game_player_gear(GameGear *out, int n) { memcpy(out, observed, n*sizeof *out); return n; }
int link_gear_anchor(const float *pal, int n, const float item[12], float inv[12]) {
    (void)pal; (void)n; memset(inv, 0, 12*sizeof *inv); return (int)item[3];
}
void link_figure_mul34(const float *a, const float *b, float *out) { (void)a; memcpy(out,b,12*sizeof *b); }
void link_figure_quat_of(const float *m, float q[4]) { (void)m; q[0]=q[1]=q[2]=0; q[3]=1; }
'''
CASES = r'''
static void owner(void) {
    Equipped found[8];
    u64(0x1228, 0x2000); u64(0x2230, 0x3000);
    u64(0x3028, 0x4000); u32(0x3030, 55); u32(0x4048, 55); u64(0x4040, 0x5000);
    u64(0x5228, 0x6000); u64(0x6208, 0x7000); u64(0x5238, 0x8000); u64(0x83e0, 0x100);
    memory[0x73d0]=1; u32(0x73d4,2);
    assert(equipped_models(0x1000, found)==1 && found[0].model==0x100 && found[0].sheathed);
    u32(0x73d4,1); assert(equipped_models(0x1000,found)==1 && !found[0].sheathed);
    u32(0x73d4,4); assert(equipped_models(0x1000,found)==0);
    u32(0x73d4,1); u32(0x4048,56); assert(equipped_models(0x1000,found)==0);
    u32(0x4048,55); u32(0x5024,9); assert(equipped_models(0x1000,found)==0);
}
static void sample(int t, const char *name, int mount, float x) {
    float p[3],v[3],y,q[4],f[3]; char anim[MP_ANIM_MAX]; int have=0; LinkBody body;
    const PosSample *s=place_at(0,t+POS_DELAY_MS,p,v,&y,anim,q,f,&body,&have);
    assert(!strcmp(s->gear[0],name) && have && body.gear_anchor[0]==mount);
    assert(fabsf(body.gear_t[0][0][0]-x)<.001f);
}
static void swaps(void) {
    friend_pos[0].n=friend_pos[0].head=2;
    PosSample *a=&friend_pos[0].ring[0], *b=&friend_pos[0].ring[1];
    a->t=100; b->t=150; a->has_body=b->has_body=1;
    a->body.gear_n[0]=b->body.gear_n[0]=1;
    a->body.gear_anchor[0]=b->body.gear_anchor[0]=2;
    a->body.gear_t[0][0][0]=2; b->body.gear_t[0][0][0]=8;
    strcpy(a->gear[0],"Stick"); strcpy(b->gear[0],"Sword");
    sample(124,"Stick",2,2); sample(125,"Sword",2,8);
    strcpy(b->gear[0],"Stick"); sample(125,"Stick",2,5);
    b->gear[0][0]=0; b->body.gear_n[0]=0; b->body.gear_anchor[0]=0; b->body.gear_t[0][0][0]=0;
    sample(125,"",0,0); sample(200,"",0,0); b->has_body=0; sample(149,"Stick",2,2);
}
static void round_trip(void) {
    char wire[1000], names[LF_GEAR][48]; LinkBody out={0}; float pal[12]={0};
    strcpy(observed[0].model,"Weapon_Sword_168"); observed[0].n=1;
    observed[0].sheathed=1; observed[0].m[0][3]=LF_ANCHOR_WRIST_R;
    gear_text(wire,sizeof wire,pal,1); assert(!wire[0]);
    observed[0].m[0][3]=LF_ANCHOR_BACK;
    gear_text(wire,sizeof wire,pal,1); gear_parse(wire,names,&out);
    assert(!strcmp(names[0],"Weapon_Sword_168") && out.gear_anchor[0]==LF_ANCHOR_BACK);
    observed[0].sheathed=0; observed[0].m[0][3]=LF_ANCHOR_WRIST_R;
    gear_text(wire,sizeof wire,pal,1); gear_parse(wire,names,&out);
    assert(names[0][0] && out.gear_anchor[0]==LF_ANCHOR_WRIST_R);
    observed[0].n=0; gear_text(wire,sizeof wire,pal,1); assert(!wire[0]);
    gear_parse("Weapon_Sword_168|||NormalArrow",names,&out); assert(!names[0][0]&&!names[3][0]);
    strcpy(observed[2].model,"Weapon_Bow_107"); observed[2].n=1;
    strcpy(observed[3].model,"NormalArrow"); observed[2].m[0][3]=LF_ANCHOR_WRIST_L;
    gear_text(wire,sizeof wire,pal,1); gear_parse(wire,names,&out); assert(names[2][0]&&names[3][0]);
    observed[2].m[0][3]=LF_ANCHOR_BACK;
    gear_text(wire,sizeof wire,pal,1); gear_parse(wire,names,&out); assert(names[2][0]&&!names[3][0]);
}
static void illumination(void) {
    const float view[]={1,0,0,5, 0,1,0,7, 0,0,1,9};
    const float turned[]={0,0,1,12, 0,1,0,3, -1,0,0,8};
    float a[3], b[3];
    assert(world_sun(a,view,(float[]){-1,-2,0}));
    assert(world_sun(b,turned,(float[]){0,-2,1}));
    for (int i=0;i<3;i++) assert(fabsf(a[i]-b[i])<.00001f);
    assert(a[1]>a[0] && fabsf(a[0]*a[0]+a[1]*a[1]-1)<.0001f);
    assert(!world_sun(a,view,(float[]){0,0,0}) && !world_sun(a,view,(float[]){NAN,0,0}));
    WorldEnvironment w={.zone=27};
    assert(read_origin("1.0,2.0,3.0",w.origin) && shared_weather(&w,27,w.origin));
    assert(!shared_weather(&w,28,w.origin) && !shared_weather(&w,-1,w.origin));
    assert(!shared_weather(&w,27,(float[]){3601,2,3}));
    assert(!read_origin("1,2,nan",b) && !read_origin("1,2",b) && !read_origin("1,2,3,4",b));
}
static void sparring(void) {
    memset(friend_pos,0,sizeof friend_pos);
    strcpy(friend_pos[0].name,"Guest"); friend_pos[0].n=friend_pos[0].head=1;
    PosSample *s=&friend_pos[0].ring[0]; strcpy(s->anim,"Sword_Attack_S1");
    s->q[3]=1; s->frame=10; s->t=friend_pos[0].at_ms=1000;
    strcpy(view.players[0].name,"Guest"); view.nplayers=1; duel_enabled=1;
    assert(duel_tick(0,1000) && !events);
    set_duel("Guest",1);
    assert(duel_tick(0,1010) && !events);
    assert(duel_tick(0,1220) && !events);   // unchanged attack retained in the display buffer
    s->t=friend_pos[0].at_ms=1250;
    assert(duel_tick(0,1250) && events==1 && !strcmp(last_event,"hit") && practice_duel_life==8);
    assert(duel_tick(0,1300) && events==1);
    view.nplayers=0; prune_duels();
    assert(!duel_on("Guest") && !sw[0].name[0]);
    view.nplayers=1; s->t=friend_pos[0].at_ms=1400;
    assert(duel_tick(0,1400) && events==1 && practice_duel_life==12);
    set_duel("Guest",1); shield_up=1;
    assert(duel_tick(0,1400) && events==1);
    s->t=friend_pos[0].at_ms=1600;
    assert(duel_tick(0,1600) && events==2 && !strcmp(last_event,"block") && practice_duel_life==12);
    set_duel("Guest",0); assert(!duel_on("Guest") && !sw[0].name[0]);
}
int main(int argc, char **argv) {
    assert(argc==4); rt_game_version=atoi(argv[1]); setting=strcmp(argv[2],"default")?argv[2]:NULL;
    assert(gfx_figures_wanted()==atoi(argv[3]));
    owner(); swaps(); round_trip(); illumination();
    if (rt_game_version==121) sparring();
    return 0;
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default=shutil.which('clang') or shutil.which('cc') or 'clang')
    cc = parser.parse_args().cc
    gear, header, figure, net, vk, draw, clock = [(RUNTIME/name).read_text() for name in
        ('game_gear.c', 'host.h', 'link_figure.c', 'net_mp.c', 'vk_figure.c', 'vk_exec_draw.c', 'mp_world_clock.c')]
    typedef = header[header.index('typedef struct { char model[48];'):].split('} GameGear;',1)[0]+'} GameGear;'
    code = [STUBS.replace('static GameGear observed', typedef+'\nstatic GameGear observed'),
            function(gear,'static uint64_t rd_ptr('),
            gear[gear.index('typedef struct { uint64_t model;'):gear.index("// Link's frame:")],
            net[net.index('enum { POS_STALE_MS'):net.index("// Friends' armor")],
            function(figure,'void link_body_lerp('),
            net[net.index('static void sample_quat('):net.index('int mp_pair_matrix(')],
            function(net,'static void field('),
            net[net.index('static struct { char name[MP_NAME_MAX]; int on; } friend_duel'):
                net.index('// Standard rooms open')],
            function(net,'static void gear_text('), function(net,'static void gear_parse('),
            function(vk,'int gfx_figures_wanted('), function(draw,'static int world_sun('),
            clock[clock.index('typedef struct {'):clock.index('_Static_assert')],
            function(clock,'static int shared_weather('),function(clock,'static int read_origin('),CASES]
    with tempfile.TemporaryDirectory(prefix='mp-avatar-') as directory:
        path = Path(directory) / 'check.c'
        exe = path.with_suffix('.exe' if os.name=='nt' else '')
        path.write_text('\n'.join(code))
        subprocess.run([cc,'-std=c11','-O2','-I',str(RUNTIME),str(path),'-o',str(exe),
                        *([] if os.name=='nt' else ['-lm'])],check=True)
        for version, setting, expected in [(121,'default',0),(121,'1',0),(121,'0',0),
                                            (143,'0',0),(143,'1',1),(143,'default',1)]:
            subprocess.run([str(exe),str(version),setting,str(expected)],check=True)
    print('Avatar gear, pose, climate, scene lighting selection, and practice duel reconnect and hit checks passed.')


if __name__=='__main__':
    main()
