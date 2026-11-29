"""Compile and run the field enemy playback regression without a game dump."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


RUNTIME = Path(__file__).resolve().parents[1] / 'runtime'
HARNESS = r'''
static void record(Target *target, uint64_t at, float x, float yaw, float frame) {
    const float angle = yaw * 0.0174532925199433f;
    float c = cosf(angle), s = sinf(angle);
    float pose[12] = {x,0,0, c,0,s, 0,1,0, -s,0,c};
    memcpy(target->pose, pose, sizeof pose);
    target->animation.frame = frame;
    push_motion(target, at);
}

int main(void) {
    // The observer read the clock one millisecond before the game and room threads updated this actor.
    Target incoming = {.present=1, .claimed=1, .seen=1001, .received=1001};
    assert(loaded_target(&incoming, 1000) && fresh_follower(&incoming, 1000));
    assert(fresh_follower(&incoming, 1001 + POSE_TIMEOUT));
    assert(!fresh_follower(&incoming, 1002 + POSE_TIMEOUT));
    assert(loaded_target(&incoming, 1001 + ACTOR_TIMEOUT));
    assert(!loaded_target(&incoming, 1002 + ACTOR_TIMEOUT));
    incoming.received = 0;
    assert(!fresh_follower(&incoming, 1000));
    incoming.present = 0;
    assert(!loaded_target(&incoming, 1000));
    Target target = {0};
    Animation animation;
    Focus focus;
    float pose[12];
    target.animation.cue = 1;
    target.focus.kind = FOCUS_SELF;
    record(&target, 1000, 0, 170, 2);
    target.focus.point[0] = 2;
    record(&target, 1064, 6.4f, -170, 10);
    sample_motion(&target, 1032 + PLAYBACK_DELAY_MS, pose, &animation, &focus);
    assert(fabsf(pose[0] - 3.2f) < .0001f && pose[3] < -.9999f && mp_pose_valid(pose));
    assert(animation.frame == 6 && focus.kind == FOCUS_SELF && focus.point[0] == 1);

    // Coalesced packets replace the last sample. A changed victim and attack take effect together.
    record(&target, 1064, 6.6f, -168, 10);
    assert(target.count == 2);
    target.focus.kind = FOCUS_PEER;
    target.animation.cue = 2;
    record(&target, 1128, 8, -160, 1);
    sample_motion(&target, 1096 + PLAYBACK_DELAY_MS, pose, &animation, &focus);
    assert(animation.cue == 1 && animation.frame == 10 && focus.kind == FOCUS_SELF);
    sample_motion(&target, 1128 + PLAYBACK_DELAY_MS, pose, &animation, &focus);
    assert(animation.cue == 2 && focus.kind == FOCUS_PEER);

    record(&target, 1192, 60, 0, 4);
    assert(target.count == 1);
    sample_motion(&target, 1192, pose, NULL, NULL);
    assert(pose[0] == 60);
    record(&target, 1992, 59, 10, 5);
    assert(target.count == 1);
    for (unsigned i = 1; i <= 20; i++) record(&target, 1992 + i*65, 59 + i*.26f, 10, 5+i);
    assert(target.count == SAMPLE_COUNT);
    for (uint64_t at = 1992 + 19*65; at <= 1992 + 20*65; at += 8) {
        sample_motion(&target, at + PLAYBACK_DELAY_MS, pose, NULL, NULL);
        assert(fabsf(pose[0] - (59 + (at-1992)*.004f)) < .0001f);
    }
    target.defeated = 1;
    sample_motion(&target, 3200, pose, NULL, NULL);
    assert(pose[0] == target.pose[0]);
    // Two packets delivered in the same network read retain distinct sender poses and times.
    Target boss = {0};
    boss.phase = 1;
    boss.part_mask = 1;
    for (unsigned i = 0; i < 5; i++) {
        float part[12] = { 2.f*i,0,2, 1,0,0, 0,1,0, 0,0,1 };
        memcpy(boss.part_pose[0], part, sizeof part);
        uint64_t arrival = 9000 + (i == 2 ? 3 : i)*65;
        mp_motion_stamp(&boss.clock, 1000+i*65, arrival);
        record(&boss, 1000+i*65, (float)i, 0, (float)i);
    }
    uint64_t at = mp_motion_time(&boss.clock, 9260, 90);
    assert(at > 1000 && at < 1260);
    assert(sample_piece(&boss, 9260, 0, pose, NULL, NULL));
    assert(fabsf(pose[0]-2.f*(at-1000)/65.f) < .001f);
    assert(!sample_piece(&boss, 9260, 1, pose, NULL, NULL));
    // A late correction to a previously stamped pose cannot make the follower replay earlier frames.
    at = mp_motion_time(&boss.clock, 9290, 90);
    assert(sample_piece(&boss, 9290, 0, pose, NULL, NULL));
    float before = pose[0];
    mp_motion_stamp(&boss.clock, 1260, 9290);
    record(&boss, 1260, 4, 0, 4);
    assert(mp_motion_time(&boss.clock, 9290, 90) == at);
    assert(sample_piece(&boss, 9290, 0, pose, NULL, NULL) && fabsf(pose[0] - before) < .001f);
    puts("Field enemy playback passed.");
}
'''


def function(source, signature):
    start = source.index(signature)
    return source[start:source.index('\n}', start) + 2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default=shutil.which('clang') or shutil.which('cc') or 'clang')
    args = parser.parse_args()
    field = (RUNTIME / 'mp_world_field.c').read_text()
    figure = (RUNTIME / 'link_figure.c').read_text()
    code = ['#include <assert.h>\n#include <math.h>\n#include <stdio.h>\n#include <string.h>\n#include "mp_world_field.h"',
            function(figure, 'static void quat_of'), function(figure, 'static void mat_of'),
            '#define link_figure_quat_of quat_of\n#define link_figure_mat_of mat_of',
            (RUNTIME/'mp_motion.h').read_text().replace('#include "link_figure.h"', '').replace('#pragma once', ''),
            field[field.index('enum { CAPACITY'):field.index('static PlatMutex')],
            'static int player_active = 1;', function(field, 'static int loaded_target('),
            function(field, 'static int fresh_follower('), function(field, 'static void push_motion'),
            function(field, 'static int sample_piece'),
            function(field, 'static void sample_motion'),
            function(field, 'int mp_pose_valid'), HARNESS]
    with tempfile.TemporaryDirectory(prefix='field-motion-') as directory:
        path = Path(directory) / 'check.c'
        exe = path.with_suffix('.exe' if os.name == 'nt' else '')
        path.write_text('\n'.join(code))
        libraries = [] if os.name == 'nt' else ['-lm']
        subprocess.run([args.cc, '-std=c11', '-O2', '-I', str(RUNTIME), str(path), '-o', str(exe), *libraries], check=True)
        subprocess.run([str(exe)], check=True)


if __name__ == '__main__':
    main()
