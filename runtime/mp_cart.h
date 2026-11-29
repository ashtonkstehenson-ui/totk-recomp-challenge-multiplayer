#pragma once

#include "cpu.h"
#include "mp_world_field.h"

void mp_cart_reset(void);
int mp_cart_kind(const char *name);
void mp_cart_seen(uint64_t placement, MpFieldActor local, const char *kind, uint64_t now);
void mp_cart_apply(Cpu *cpu);
int mp_cart_message(int count, char *const *fields);
int mp_cart_next(char out[MP_FIELD_PACKET], uint64_t now);
