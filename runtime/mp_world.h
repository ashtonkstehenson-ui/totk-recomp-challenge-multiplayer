#ifndef TOTK_MP_WORLD_H
#define TOTK_MP_WORLD_H

#include <stdint.h>

// The room thread owns the wire. Only the native Life step may alter game damage.
void mp_world_init(void);
const char *mp_world_capability(void);
void mp_world_message(int count, char *const *fields);
void mp_world_closed(void);
void mp_world_poll(uint64_t now);
int mp_world_next(char out[128]);
void mp_world_life_step(uint64_t life);

#endif
