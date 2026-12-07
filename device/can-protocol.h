#ifndef FUT_CAN_PROTOCOL_H
#define FUT_CAN_PROTOCOL_H

#include <stddef.h>
#include <stdint.h>

enum {
    FUT_CAN_ID = 0x321, FUT_CAN_BYTES = 8, FUT_CAN_SCHEMA = 1,
    FUT_CAN_PERIOD_MS = 100, FUT_CAN_GAP_MS = 300, FUT_CAN_START_MS = 600,
    FUT_CAN_GAP_DEADLINE_MS = 525, FUT_CAN_TOTAL_MS = 1700, FUT_CAN_REQUIRED = 4,
};

struct can_monitor {
    unsigned accepted;
    uint8_t sequence;
    uint64_t last_arrival_ms;
};

/* Return a diagnostic reason for a frame that must prevent boot confirmation. */
const char *can_accept(struct can_monitor *monitor, uint32_t id, size_t length,
                       const uint8_t data[FUT_CAN_BYTES], uint64_t arrival_ms, uint64_t now_ms);

#endif
