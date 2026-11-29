"""Run the native campaign protocol against in-memory temple progress."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

RUNTIME = Path(__file__).resolve().parents[1] / 'runtime'
HARNESS = r'''
#include <assert.h>
#include "mp_campaign.c"

const int rt_game_version = 121;
static unsigned local_bits, writes, publishes;
static int sharing = 1, loaded = 1;
static Temple *current;
static const char *dialog = "";
static uint32_t quest_step;

const char *cfg_get(const char *key) {
    assert(!strcmp(key, "TOTK_MP_CAMPAIGN"));
    return sharing ? "1" : "0";
}
void rt_log(const char *fmt, ...) {(void)fmt;}
uint32_t game_flag_hash(const char *name) {
    uint32_t h = 2166136261u;
    while (*name) h = (h ^ (unsigned char)*name++) * 16777619u;
    return h;
}
int menu_ui_open(const char *layout) {return !strcmp(layout, dialog);}
int game_player_pos(float xyz[3]) {
    xyz[0] = current->x; xyz[1] = (current->low + current->high) / 2; xyz[2] = current->z;
    return loaded;
}
int game_enum_get(uint32_t hash, uint32_t *value) {
    assert(hash == game_flag_hash(current->quest)); *value = quest_step; return 1;
}
static int merge(unsigned add, uint32_t *bits) {
    if (add) writes++;
    *bits = local_bits |= add;
    return 1;
}
int game_bool_array_merge(uint32_t hash, unsigned count, uint32_t add, uint32_t *bits) {
    assert(current->array && hash == game_flag_hash(current->array) && count == 5);
    return merge(add, bits);
}
int game_terminal_merge(const uint32_t flags[4], uint32_t counter, uint32_t complete, uint32_t add, uint32_t *bits) {
    for (int i=0; i<4; i++) assert(flags[i] == game_flag_hash(current->flags[i]));
    assert(counter == game_flag_hash(current->counter));
    assert(complete == (current->complete ? game_flag_hash(current->complete) : 0));
    return merge(add, bits);
}
static void join(void) {
    char *fields[] = {"WORLD","campaign1"}; mp_campaign_message(2,fields);
}
static void receive(char *revision, char *value) {
    char *fields[] = {"CFLAG",(char *)current->key,revision,value}; mp_campaign_message(4,fields);
}
static void poll(uint64_t now, int sends) {
    char out[128], expected[128]; int result = mp_campaign_next(out, now);
    assert(result == sends);
    if (result) {
        snprintf(expected, sizeof expected, "CFLAG\t%s\t%u\n", current->key, local_bits);
        assert(!strcmp(out, expected)); publishes++;
    }
}
int main(void) {
    for (unsigned i=0; i < sizeof temples/sizeof temples[0]; i++) {
        mp_campaign_closed();
        current = &temples[i]; quest_step = game_flag_hash(current->puzzle_step);
        local_bits = 1; writes = publishes = 0; sharing = loaded = 1; dialog = "";
        receive("10","8"); poll(1000,0);  // a previous connection cannot apply an early frame
        join(); receive("1","2");
        for (int d=0; d<3; d++) {
            const char *dialogs[] = {"MessageDialog_00","MessageDemo_00","EventFade_00"};
            dialog = dialogs[d]; poll(1500+250*d,0); assert(local_bits==1 && writes==0);
        }
        dialog=""; sharing=0; poll(2500,0);
        receive("2","6"); poll(2750,0); assert(local_bits==1 && writes==0);
        sharing=1; loaded=0; poll(3000,0); loaded=1;
        quest_step=game_flag_hash("OtherQuestStep"); poll(3250,0); assert(writes==0);
        quest_step=game_flag_hash(current->puzzle_step); poll(3500,1);
        assert(local_bits==7 && writes==1);
        receive("2","6"); receive("1","2"); receive("3","0"); poll(3750,0);
        assert(local_bits==7 && writes==1 && publishes==1);

        // A newer room revision restores the union after loading an earlier checkpoint.
        local_bits=1; receive("4","7"); poll(4000,0);
        assert(local_bits==7 && writes==2);
        mp_campaign_closed();
        local_bits=8; join(); receive("1","2"); poll(4500,1);
        assert(local_bits==10 && writes==3); // different room, smaller revision; keep local locks
        mp_campaign_closed();
        local_bits=8; receive("5","15"); poll(5000,0); assert(local_bits==8);
    }
    puts("Four temple clients passed event deferral, opt-out, reconnect, stale updates and duplicate merge checks.");
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default=shutil.which('clang') or shutil.which('cc') or 'clang')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='mp-campaign-') as temp:
        source = Path(temp) / 'check.c'
        source.write_text(HARNESS)
        exe = source.with_suffix('.exe' if os.name == 'nt' else '')
        subprocess.run([args.cc, '-std=c11', '-O2', '-I', str(RUNTIME), str(source),
                        '-o', str(exe), *([] if os.name == 'nt' else ['-lm'])], check=True)
        subprocess.run([str(exe)], check=True)


if __name__ == '__main__':
    main()
