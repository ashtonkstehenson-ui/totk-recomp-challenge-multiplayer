#ifndef TOTK_MP_REVIVE_H
#define TOTK_MP_REVIVE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum { MP_REVIVE_HIDDEN, MP_REVIVE_HELP, MP_REVIVE_DOWNED };

const char *mp_revive_capability(void);
void mp_revive_message(int count, char *const *fields);
void mp_revive_closed(void);
void mp_revive_seen(uint64_t life, uint64_t actor, uint32_t generation, int hp, int max,
                    const float pos[3], uint64_t now);
void mp_revive_life_step(uint64_t life);
int mp_revive_next(char out[128], uint64_t now);
void mp_revive_input(uint64_t *buttons, int32_t *lx, int32_t *ly);
int mp_revive_hint(unsigned *seconds);
int mp_revive_peer_downed(int slot);

#ifdef __cplusplus
}
#endif

#endif
