"""Exercise multiplayer LOOK delivery, reconnect and remote mesh selection on the CPU."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from mp_field_motion_check import RUNTIME, function


READER = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
static int rt_game_version;
#define RT_V143 (rt_game_version >= 143)
static const uint32_t hashes[3]={0xc88d0a1eu,0x632017b5u,0x94ce9bbfu};
static const char *names[8]={"Armor_001_Head","Armor_001_Upper","Armor_001_Lower",
    "Armor_999_Head","Armor_Default_Upper","Armor_Default_Lower","Armor_1043_Upper","Armor_1044_Lower"};
static int32_t slots[3];
static int actor_available, unreadable, indices_read, change_index, generation_reads, change_actor;
static uint64_t player_actor(void) {return actor_available ? 0x1000 : 0;}
static int game_int_array_get(uint32_t hash,int i,int32_t *value) {
    assert(rt_game_version==121 && i==0);
    for(int k=0;k<3;k++) if(hash==hashes[k]) {
        *value=slots[k];
        if (indices_read++>=3 && change_index && !k) *value=7;
        return unreadable!=k;
    }
    assert(0);return 0;
}
static int game_str_array_get(uint32_t hash,int i,char out[64]) {
    assert(rt_game_version==121 && hash==0x754e8549u);
    if (i<0 || i>=8 || !names[i]) return 0;
    snprintf(out,64,"%s",names[i]);return 1;
}
static uint64_t read_ptr(uint64_t at) {
    assert(RT_V143);
    if(at==0x1168) return 0x2000;
    if(at==0x22e0) return 0x3000;
    for(unsigned i=0;i<3;i++) {
        if(at==0x3020+0x18*i) return 0x4000+0x100*i;
        if(at==0x4018+0x100*i) return 0x5000+0x100*i;
    }
    return 0;
}
static int read_guest(uint64_t at,void *out,size_t n) {
    if (rt_game_version==121 && at==0x1010 && n==4) {
        uint32_t gen=17 + (generation_reads++ && change_actor);memcpy(out,&gen,4);return 1;
    }
    for(unsigned i=0;i<3;i++) if(RT_V143 && at==0x5000+0x100*i && n==48) {
        snprintf(out,n,"%s",names[i]);return 1;
    }
    return 0;
}
@@READER@@
static void reset(int version) {
    rt_game_version=version;actor_available=1;unreadable=-1;indices_read=0;change_index=0;
    generation_reads=0;change_actor=0;slots[0]=0;slots[1]=1;slots[2]=2;
}
void check_armor_reader(void) {
    char out[3][48]={{0}}, previous[3][48];
    reset(121);
    assert(game_player_armor(out) && !strcmp(out[0],names[0]) && !strcmp(out[1],names[1]) && !strcmp(out[2],names[2]));
    slots[0]=-1;slots[1]=6;slots[2]=7;
    assert(game_player_armor(out) && !*out[0] && !strcmp(out[1],names[6]) && !strcmp(out[2],names[7]));
    memcpy(previous,out,sizeof out);
    slots[0]=0;unreadable=2;
    assert(!game_player_armor(out) && !memcmp(out,previous,sizeof out));
    unreadable=-1; slots[1]=8;assert(!game_player_armor(out));slots[1]=-2;assert(!game_player_armor(out));
    slots[1]=2;assert(!game_player_armor(out)); // a lower item was observed during an upper-slot swap
    const char *valid=names[1];slots[1]=1;names[1]="";assert(!game_player_armor(out));
    names[1]="Armor_bad\tname_Upper";assert(!game_player_armor(out));names[1]=valid;
    change_index=1;indices_read=0;assert(!game_player_armor(out));change_index=0;
    change_actor=1;generation_reads=0;assert(!game_player_armor(out));change_actor=0;
    actor_available=0;assert(!game_player_armor(out) && !memcmp(out,previous,sizeof out));actor_available=1;
    slots[0]=3;slots[1]=4;slots[2]=5;assert(game_player_armor(out) && !*out[0] && !*out[1] && !*out[2]);
    slots[0]=slots[1]=slots[2]=-1;assert(game_player_armor(out) && !*out[0] && !*out[1] && !*out[2]);
    reset(110);assert(!game_player_armor(out) && !indices_read);
    reset(143);assert(game_player_armor(out) && !indices_read && !strcmp(out[0],names[0]) &&
                     !strcmp(out[1],names[1]) && !strcmp(out[2],names[2]));
}
int sample_live_outfit(int stage,char out[3][48]) {
    reset(121);
    slots[0]=slots[1]=slots[2]=-1;
    if (stage==0) actor_available=0;
    if (stage==2) unreadable=1;
    if (stage==3) {slots[1]=6;slots[2]=7;}
    return game_player_armor(out);
}
'''


HARNESS = r'''
#include "net_mp.h"
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef PRIVATE_FIGURE
#include "host.h"
#include "platform/platform.h"
static RtConfig config;
const RtConfig *rt_config(void) {return &config;}
void rt_log(const char *fmt, ...) {(void)fmt;}
void plat_mutex_lock(PlatMutex *m) {(void)m;}
void plat_mutex_unlock(PlatMutex *m) {(void)m;}
uint8_t *plat_file_read(const char *path,uint64_t *len) {
    FILE *file=fopen(path,"rb");if (!file) return NULL;
    assert(fseek(file,0,SEEK_END)==0);long size=ftell(file);assert(size>0);rewind(file);
    uint8_t *data=malloc((size_t)size);assert(data && fread(data,1,(size_t)size,file)==(size_t)size);
    fclose(file);*len=(uint64_t)size;return data;
}
#else
typedef int PlatMutex;
static void plat_mutex_lock(PlatMutex *lock) {(void)lock;}
static void plat_mutex_unlock(PlatMutex *lock) {(void)lock;}
#define rt_log(...) ((void)0)
#endif
static PlatMutex lock;
static int live_reads, sends, stage;
static uint64_t now;
static const char bare_names[3][48]={"Armor_999_Head","Armor_Default_Upper","Armor_Default_Lower"};
static const char dressed[3][48]={"","Armor_1043_Upper","Armor_1044_Lower"};
static const char empty[3][48]={{0}};
static MpPlayer player;
static const LinkFigure *bare_mesh, *dressed_mesh, *unknown_mesh;
static char mesh_look[3][48];
void check_armor_reader(void);
int sample_live_outfit(int stage,char out[3][48]);
static unsigned cfg_version(void) {return 1;}
static uint64_t plat_now_ms_test(void) {return now;}
static int game_player_armor_test(char out[3][48]) {
    live_reads++;
    return sample_live_outfit(stage,out);
}
static unsigned ach_look_test(char out[3][64]) {
    for(int i=0;i<3;i++)strcpy(out[i],dressed[i]);
    return 9;
}
@@LOOK_TABLE@@
@@FIELD@@
static void packet(char *line) {
    @@SPLIT@@
    @@RECEIVE@@
    assert(0);
}
typedef int Sock;
static int send_all(Sock socket,const char *buf,size_t n) {
    assert(socket==1 && n>=8 && n<190 && !memcmp(buf,"LOOK\t",5) && buf[n-1]=='\n');
    char line[200]="LOOK\tGuest";   // relay prefixes the sender's name
    memcpy(line+10,buf+4,n-5);line[10+n-5]=0;
    sends++;packet(line);return 1;
}
@@SERIALIZE@@
static void remote_snapshot(MpPlayer *p) {
    @@SNAPSHOT@@
}
static const LinkFigure *assemble(const char look[3][48],const char gear[LF_GEAR][48],int overlay) {
    memcpy(mesh_look,look,sizeof mesh_look);
#ifdef PRIVATE_FIGURE
    return link_figure_dressed_gear(look,gear,overlay);
#else
    static LinkFigure fake[3];(void)gear;(void)overlay;
    return &fake[look[0][0] ? 1 : (look[1][0] ? 2 : 0)];
#endif
}
static const LinkFigure *remote_mesh(const MpPlayer p,int gbuf) {
    static const char no_gear[LF_GEAR][48]={{0}};
    bool attachments=false,gear_off=false;
    @@SELECT@@
    return figure;
}
static void check_frame(int expected_has_look,const char expected[3][48]) {
    remote_snapshot(&player);
    assert(player.has_look==expected_has_look);
    const LinkFigure *mesh=remote_mesh(player,0);
    assert(mesh);
    for(unsigned i=0;i<3;++i) assert(!strcmp(mesh_look[i],expected[i]));
    if (!expected_has_look) {unknown_mesh=mesh;return;}
    if (!memcmp(expected,bare_names,sizeof bare_names)) {
        if (bare_mesh) assert(mesh==bare_mesh);
        bare_mesh=mesh;
    } else dressed_mesh=mesh;
}
static void session(int rejoined) {
    @@RESET@@
    @@SENDER_STATE@@
    int s=1, alive=1;
    check_frame(0,empty);
    int steps=rejoined ? 1 : 5;
    for(int t=0;t<steps;t++) {
        static const uint64_t times[]={2100,3100,4100,5100,6100};
        now=rejoined ? 6110 : times[t];
        stage=rejoined ? 4 : t;
        int before_reads=live_reads, before_sends=sends;
        @@SEND@@
        assert(live_reads==before_reads+1);
        if (stage==2) assert(sends==before_sends); // a failed read must keep the last live outfit
        else assert(sends==before_sends+1);
        check_frame(1,(stage==0 || stage==3) ? dressed : bare_names);
    }
}
int main(int argc,char **argv) {
#ifdef PRIVATE_FIGURE
    assert(argc==2);config.profile=argv[1];
#else
    (void)argc;(void)argv;
#endif
    check_armor_reader();
    strcpy(player.name,"Guest");
    session(0);session(1);
    assert(bare_mesh && dressed_mesh && unknown_mesh && bare_mesh!=dressed_mesh && bare_mesh!=unknown_mesh);
#ifdef PRIVATE_FIGURE
    assert(unknown_mesh==link_figure() && bare_mesh->overlay_rgba && dressed_mesh->overlay_rgba);
    assert(bare_mesh->ntris && dressed_mesh->ntris && bare_mesh->ntris!=dressed_mesh->ntris);
    // The world-geometry rendering path uses a second cache and an atlas instead of overlay colors.
    const LinkFigure *world_bare=remote_mesh(player,1);
    assert(world_bare && world_bare!=unknown_mesh && world_bare->albedo && world_bare->ntris==bare_mesh->ntris);
    printf("Real library triangle counts: fallback %u, dressed %u, explicit bare %u (both render modes).\n",
           unknown_mesh->ntris,dressed_mesh->ntris,bare_mesh->ntris);
#endif
    return 0;
}
'''


def part(text, start, end):
    idx = text.index(start)
    return text[idx:text.index(end, idx)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default=shutil.which('clang') or shutil.which('cc') or 'clang')
    parser.add_argument('--profile', type=Path, help='optional private profile with link-armor.bin and link-figure.bin')
    parser.add_argument('--zstd-include', type=Path, help='optional zstd include directory')
    parser.add_argument('--zstd-lib', help='optional explicit zstd library path')
    args = parser.parse_args()
    net = (RUNTIME/'net_mp.c').read_text()
    frame = (RUNTIME/'frame_rate.c').read_text()
    menu = (RUNTIME/'ui/menu.cpp').read_text()
    sender = part(net, 'char live[3][48] =', 'for (int idx; alive && (idx = ach_take_net_unlock())')
    fragments = {
        'LOOK_TABLE': part(net, 'static struct { char name[MP_NAME_MAX]; char look', ';\n') + ';',
        'FIELD': function(net, 'static void field('),
        'SERIALIZE': function(net, 'static int send_line(Sock s, int nfields, const char *const *fields) {'),
        'SPLIT': part(net[net.index('static void on_line('):], 'char *f[', 'f[n++] = p + 1;') + 'f[n++] = p + 1;',
        'RECEIVE': part(net, 'if (!strcmp(f[0], "LOOK")', 'if (!strcmp(f[0], "MARK")'),
        'RESET': part(net, 'memset(friend_look, 0, sizeof friend_look)', ';') + ';',
        'SNAPSHOT': part(net, 'memset(p->look, 0, sizeof p->look)', '\n    }\n'),
        'SELECT': (part(menu, 'static const char bare[3][48]', 'if (!figure) figure = lf;')
                   .replace('link_figure_dressed_gear(', 'assemble(')),
        'SENDER_STATE': part(net, 'unsigned sent_gen = 0, sent_look', 'char settings['),
        'SEND': sender.replace('plat_now_ms()', 'plat_now_ms_test()').replace(
            'game_player_armor(', 'game_player_armor_test(').replace('ach_look(', 'ach_look_test('),
    }
    code = HARNESS
    for name, chunk in fragments.items():
        code = code.replace('@@' + name + '@@', chunk)
    with tempfile.TemporaryDirectory(prefix='mp-remote-look-') as temp:
        source = Path(temp)/'check.c'
        reader = Path(temp)/'reader.c'
        exe = Path(temp)/('check.exe' if os.name=='nt' else 'check')
        source.write_text(code, encoding='utf-8')
        reader.write_text(READER.replace('@@READER@@', function(frame,'static int pouch_armor(') + '\n' +
                                          function(frame,'int game_player_armor(')), encoding='utf-8')
        cmd = [args.cc, '-std=c11', '-O1', '-I', str(RUNTIME), str(source), str(reader)]
        if args.profile:
            cmd.extend(['-DPRIVATE_FIGURE', str(RUNTIME/'link_figure.c'), str(RUNTIME/'tex_astc.c')])
            if args.zstd_include:
                cmd.extend(['-I', str(args.zstd_include)])
                if (args.zstd_include/'vma').is_dir():
                    cmd.extend(['-I', str(args.zstd_include/'vma')])
            cmd.append(args.zstd_lib or '-lzstd')
        if os.name != 'nt':
            cmd.append('-lm')
        subprocess.run([*cmd, '-o', str(exe)], check=True)
        subprocess.run([str(exe), *([str(args.profile)] if args.profile else [])], check=True)
    print('Passed saved-to-live empty LOOK, live outfit swaps, and immediate reconnect appearance checks.')


if __name__ == '__main__':
    main()
