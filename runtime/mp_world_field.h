#ifndef TOTK_MP_WORLD_FIELD_H
#define TOTK_MP_WORLD_FIELD_H

#include <stddef.h>
#include <stdint.h>

enum { MP_FIELD_PACKET = 1800, MP_BOSS_PARTS = 9 };

int mp_pose_valid(const float pose[12]);
int mp_pose_parse(float pose[12], const char *text);
int mp_pose_format(char *out, size_t size, const float pose[12]);

typedef struct {
    uint64_t actor;
    uint32_t generation;
} MpFieldActor;

typedef enum { MP_BOSS_COLGERA, MP_BOSS_QUEEN_GIBDO } MpBossKind;

void mp_field_init(void);
const char *mp_field_capability(void);
void mp_field_player_active(int active);
void mp_field_peer_seen(MpFieldActor actor);
int mp_field_drives_peer(uint64_t actor, uint32_t generation);
void mp_field_seen(uint64_t key, uint64_t actor, uint32_t generation, int alive, uint64_t now);
void mp_field_boss_seen(uint64_t key, MpBossKind kind, MpFieldActor actor, unsigned phase,
                        const MpFieldActor parts[MP_BOSS_PARTS], int active, uint64_t now);
void mp_field_message(int count, char *const *fields);
int mp_field_next(char out[MP_FIELD_PACKET], uint64_t now);
void mp_field_closed(void);

#endif
