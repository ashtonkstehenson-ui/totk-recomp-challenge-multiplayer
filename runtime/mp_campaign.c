// Replicate temple lock arrays while Link is at the corresponding native quest step.
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cfg.h"
#include "host.h"
#include "input.h"
#include "mp_campaign.h"

enum { POLL_MS = 250 };
typedef struct {
    const char *key, *name, *quest, *puzzle_step, *terminal_step;
    const char *array;
    const char *flags[4], *counter, *complete;
    float x, z, radius_x, radius_z, low, high;
    unsigned revision, room_locks, last_locks;
    int sent;
} Temple;

static Temple temples[] = {
    {.key = "wind-locks", .name = "Wind Temple", .quest = "Step_SageOfWind",
     .puzzle_step = "DungeonStart", .terminal_step = "BossBattle", .array = "LargeDungeonWind_Terminal_On",
     .x = -2859.5f, .z = -2992.5f, .radius_x = 205.f, .radius_z = 205.f, .low = 1450.f, .high = 1730.f},
    {.key = "fire-locks", .name = "Fire Temple", .quest = "Step_SageOfFire",
     .puzzle_step = "Dungeon", .terminal_step = "StartBossBattle", .array = "LargeDungeonFire_Terminal_On",
     .x = 1332.6f, .z = -2871.6f, .radius_x = 225.f, .radius_z = 230.f, .low = -780.f, .high = -480.f},
    {.key = "water-locks", .name = "Water Temple", .quest = "Step_SageOfZora",
     .puzzle_step = "TryOneTank", .terminal_step = "GoToBossArea",
     .flags = {"SageOfZora_CheckTerminal01", "SageOfZora_CheckTerminal02",
               "SageOfZora_CheckTerminal03", "SageOfZora_CheckTerminal04"},
     .counter = "SageOfZora_CheckTerminalNum",
     .x = 3509.8f, .z = -718.9f, .radius_x = 270.f, .radius_z = 270.f, .low = 1720.f, .high = 2060.f},
    {.key = "lightning-locks", .name = "Lightning Temple", .quest = "Step_SageOfGerudo",
     .puzzle_step = "DungeonStart",
     .flags = {"SageOfGerudo_PyramidDungeonTerminal1On", "SageOfGerudo_PyramidDungeonTerminal2On",
               "SageOfGerudo_PyramidDungeonTerminal3On", "SageOfGerudo_PyramidDungeonTerminal4On"},
     .counter = "SageOfGerudo_PyramidSwitchCount", .complete = "SageOfGerudo_PyramidAllSwitchOn",
     .x = -4479.9f, .z = 3650.2f, .radius_x = 200.f, .radius_z = 200.f, .low = 40.f, .high = 280.f},
};

static uint64_t poll_at;
static int ready;

const char *mp_campaign_capability(void) {
    const char *value = rt_game_version == 121 ? cfg_get("TOTK_MP_CAMPAIGN") : NULL;
    return value && !strcmp(value, "1") ? "campaign1" : "";
}

static int parse(const char *text, unsigned *out) {
    if (!*text || strspn(text, "0123456789") != strlen(text)) return 0;
    unsigned long long value = strtoull(text, NULL, 10);
    if (value > UINT32_MAX) return 0;
    *out = (unsigned)value;
    return 1;
}

void mp_campaign_message(int count, char *const *fields) {
    if (count == 2 && !strcmp(fields[0], "WORLD") && !strcmp(fields[1], "campaign1")) {
        if (!*mp_campaign_capability()) return;
        ready = 1;
        rt_log("world: room accepted shared campaign progress");
        return;
    }
    unsigned incoming, locks;
    if (!ready || count != 4 || strcmp(fields[0], "CFLAG") ||
        !parse(fields[2], &incoming) || !parse(fields[3], &locks)) return;
    for (unsigned i = 0; i < sizeof temples / sizeof temples[0]; i++) {
        Temple *temple = &temples[i];
        if (strcmp(fields[1], temple->key)) continue;
        unsigned mask = temple->array ? 31 : 15;
        if (locks <= mask && incoming > temple->revision && (locks & temple->room_locks) == temple->room_locks) {
            temple->revision = incoming;
            temple->room_locks = locks;
        }
        return;
    }
}

static int read_locks(const Temple *temple, uint32_t add, uint32_t *bits) {
    if (add && (menu_ui_open("MessageDemo_00") || menu_ui_open("MessageDialog_00") || menu_ui_open("EventFade_00")))
        return 0;
    if (temple->array) return game_bool_array_merge(game_flag_hash(temple->array), 5, add, bits);
    uint32_t flags[4];
    for (unsigned i = 0; i < 4; i++) flags[i] = game_flag_hash(temple->flags[i]);
    return game_terminal_merge(flags, game_flag_hash(temple->counter),
                               temple->complete ? game_flag_hash(temple->complete) : 0, add, bits);
}

int mp_campaign_next(char out[128], uint64_t now) {
    if (!ready || now < poll_at) return 0;
    poll_at = now + POLL_MS;
    // Keep the negotiated room snapshot current, but touch native progress only while sharing is enabled.
    if (!*mp_campaign_capability()) return 0;
    float pos[3];
    if (!game_player_pos(pos)) return 0;
    for (unsigned i = 0; i < sizeof temples / sizeof temples[0]; i++) {
        Temple *temple = &temples[i];
        if (!(fabsf(pos[0] - temple->x) < temple->radius_x && fabsf(pos[2] - temple->z) < temple->radius_z &&
              pos[1] > temple->low && pos[1] < temple->high)) continue;
        uint32_t step;
        if (!game_enum_get(game_flag_hash(temple->quest), &step) ||
            (step != game_flag_hash(temple->puzzle_step) &&
             (!temple->terminal_step || step != game_flag_hash(temple->terminal_step)))) return 0;
        uint32_t local;
        if (!read_locks(temple, 0, &local)) return 0;
        if ((local | temple->room_locks) != local) {
            uint32_t merged;
            if (!read_locks(temple, temple->room_locks, &merged)) return 0;
            rt_log("world: %s native locks %02x -> %02x", temple->name, local, merged);
            local = merged;
        }
        if (temple->sent && local == temple->last_locks) return 0;
        int size = snprintf(out, 128, "CFLAG\t%s\t%u\n", temple->key, local);
        temple->last_locks = local;
        temple->sent = 1;
        return size > 0 && size < 128;
    }
    return 0;
}

void mp_campaign_closed(void) {
    poll_at = ready = 0;
    for (unsigned i = 0; i < sizeof temples / sizeof temples[0]; i++) {
        Temple *temple = &temples[i];
        temple->revision = temple->room_locks = temple->last_locks = temple->sent = 0;
    }
}
