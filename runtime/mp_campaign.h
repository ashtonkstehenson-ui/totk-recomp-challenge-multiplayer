#ifndef TOTK_MP_CAMPAIGN_H
#define TOTK_MP_CAMPAIGN_H

#include <stdint.h>

const char *mp_campaign_capability(void);
void mp_campaign_message(int count, char *const *fields);
int mp_campaign_next(char out[128], uint64_t now);
void mp_campaign_closed(void);

#endif
