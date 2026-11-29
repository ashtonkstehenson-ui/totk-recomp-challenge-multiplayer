#pragma once

#include "cpu.h"

enum { MP_WORLD_CLOCK_PACKET = 128 };

void mp_world_clock_reset(void);
int mp_world_clock_message(int count, char *const *fields);
int mp_world_clock_packet(char out[MP_WORLD_CLOCK_PACKET], uint64_t now);
void mp_world_clock_apply(Cpu *c);
