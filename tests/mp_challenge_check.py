"""Compile the room challenge packet handlers with disposable native achievement state."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


STUBS = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "achievements.h"
typedef int Sock;
static int mask, multiplayer = 127, packets;
static unsigned sent;
static int legacy_tiers, new_tiers;
void ach_mp_max(const char *name,double value) {
    assert(!strcmp(name,"tiers")); legacy_tiers=(int)value;
}
void ach_mp_add(const char *name,double value) {
    assert(!strcmp(name,"tiers")); new_tiers+=(int)value;
}
static int send_line(Sock socket, int count, const char *const *fields) {
    assert(socket == 1 && count == 2 && !strcmp(fields[0], "CHALLENGE_EARN"));
    sent = (unsigned)atoi(fields[1]);
    packets++;
    return 1;
}
'''
CASES = r'''
int ach_find(const char *id) {
    for (unsigned i=0; i<sizeof challenge_ids/sizeof *challenge_ids; ++i)
        if (!strcmp(id,challenge_ids[i])) return (int)i;
    return -1;
}
int ach_get(int i, AchView *a) {
    if (i < 0) return 0;
    a->multiplayer = (multiplayer >> i) & 1;
    a->unlocked = (mask >> i) & 1;
    return 1;
}
int main(void) {
    char *old[] = {"WELCOME","1","Room"};
    char *enabled[] = {"WELCOME","1","Room","achievement1"};
    char *ack[] = {"CHALLENGE_ACK","8"};
    challenge.server="localhost:5577";
    mask=2;  // an old local unlock, possibly still queued on the ordinary ACH channel
    assert(!challenge_message(3,old,"Guest"));
    challenge_tiers(2); assert(legacy_tiers==2);
    mask |= 4;
    assert(challenge_poll(1,10) && !packets);
    assert(!challenge_message(4,enabled,"Guest"));
    assert(challenge_poll(1,20) && !packets);
    challenge_tiers(2); challenge_tiers(2);
    assert(!new_tiers);
    challenge_tiers(3); challenge_tiers(1); challenge_tiers(3);
    assert(new_tiers==1);
    mask |= 8;
    multiplayer &= ~16;
    mask |= 16;  // a save-based definition with the same id cannot qualify
    assert(challenge_poll(1,1020) && packets==1 && sent==8);
    assert(challenge_poll(1,2020) && packets==2 && sent==8);
    challenge_capture(); challenge.enabled=0;
    mask |= 32;  // unlocked before a later WELCOME
    assert(!challenge_message(4,enabled,"Guest"));
    assert(challenge_poll(1,3000) && packets==3 && sent==8);
    challenge_tiers(4); assert(new_tiers==1);
    assert(challenge_message(2,ack,"Guest"));
    assert(challenge_poll(1,4000) && packets==3);
    mask |= 64;
    challenge_capture();
    enabled[2]="Other room";
    assert(!challenge_message(4,enabled,"Guest"));
    assert(challenge_poll(1,5000) && packets==3);
    return 0;
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    runtime = Path(__file__).resolve().parents[1] / "runtime"
    parser.add_argument("--source", type=Path, default=runtime / "net_mp.c")
    parser.add_argument("--cc", default=shutil.which("clang") or "cc")
    args = parser.parse_args()
    net = args.source.read_text(encoding="utf8")
    helpers = net[net.index("static const char *const challenge_ids"):net.index("// One line from the room.")]
    assert net.index("challenge_message(n, f, me)") < net.index('ach_mp_add("rooms", 1)')
    assert "if (!challenge_poll(s, plat_now_ms())) break;" in net
    assert "challenge_capture();" in net[net.index("static void session("):]
    with tempfile.TemporaryDirectory(prefix="mp-challenge-") as directory:
        path = Path(directory) / "check.c"
        exe = path.with_suffix(".exe" if os.name == "nt" else "")
        path.write_text(STUBS + helpers + CASES, encoding="utf8")
        subprocess.run([args.cc, "-std=c11", "-O2", "-I", str(runtime), str(path), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)
    print("Native challenge handshake, old unlock exclusion, new unlock, retry, reconnect and room switch passed.")


if __name__ == "__main__":
    main()
