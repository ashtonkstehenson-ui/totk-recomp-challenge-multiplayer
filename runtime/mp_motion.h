#pragma once

#include <math.h>
#include <stdint.h>
#include <string.h>
#include "link_figure.h"

// Remote timestamps are relative to the sending machine's monotonic clock. Estimate the
// least-delayed offset and absorb bursts by changing playback speed, without rewinding time.
typedef struct {
    uint64_t arrival, source;
    double floor, jitter, play, speed;
} MpMotionClock;

// A producer may publish its sample after the observer reads the clock but before it acquires the lock.
static inline uint64_t mp_motion_age(uint64_t now, uint64_t sampled) {
    return now > sampled ? now - sampled : 0;
}

static inline uint64_t mp_motion_time(const MpMotionClock *clock, uint64_t now, unsigned fallback_delay) {
    if (!clock->source) return now > fallback_delay ? now - fallback_delay : 0;
    double at = clock->play + (now > clock->arrival ? now - clock->arrival : 0) * clock->speed;
    return at > 0 ? (uint64_t)at : 0;
}

static inline void mp_motion_stamp(MpMotionClock *clock, uint64_t source, uint64_t now) {
    if (!source) { *clock = (MpMotionClock){0}; return; }
    // The pose buffer replaces same-stamp corrections in place. Their later delivery
    // says nothing about the sender's advancing clock.
    if (source == clock->source) return;
    double offset = (double)now - (double)source;
    if (!clock->source || source < clock->source || source - clock->source > 1500 || now < clock->arrival) {
        *clock = (MpMotionClock){.arrival=now, .source=source, .floor=offset, .jitter=35,
                                 .play=(double)source-130, .speed=1};
        return;
    }
    double elapsed = (double)(now - clock->arrival);
    clock->play += elapsed * clock->speed;
    clock->arrival = now;
    clock->source = source;
    clock->floor = fmin(offset, clock->floor + elapsed * .0003);
    clock->jitter = fmin(155., fmax(offset - clock->floor, clock->jitter - elapsed * .0015));
    double error = (double)now - clock->floor - 95. - clock->jitter - clock->play;
    clock->speed = 1. + fmax(-.18, fmin(.12, error / 380.));
}

static inline void mp_pose_quat(const float pose[12], float quat[4]) {
    float m[12] = {0};
    for (unsigned i = 0; i < 3; i++) memcpy(m + 4*i, pose + 3 + 3*i, 3*sizeof(float));
    link_figure_quat_of(m, quat);
}

static inline void mp_pose_blend(const float a[12], const float qa[4], const float b[12],
                                 const float qb[4], float u, float result[12]) {
    float dot = 0, norm = 0, quat[4], m[12];
    for (unsigned i = 0; i < 3; i++) result[i] = a[i] + (b[i] - a[i])*u;
    for (unsigned i = 0; i < 4; i++) dot += qa[i]*qb[i];
    for (unsigned i = 0; i < 4; i++) {
        quat[i] = (1.f-u)*qa[i] + (dot < 0 ? -u : u)*qb[i];
        norm += quat[i]*quat[i];
    }
    norm = sqrtf(norm);
    for (unsigned i = 0; i < 4; i++) quat[i] /= norm;
    link_figure_mat_of(quat, m);
    for (unsigned i = 0; i < 3; i++) memcpy(result + 3 + 3*i, m + 4*i, 3*sizeof(float));
}
