#include "can-protocol.h"

static unsigned little_endian(const uint8_t bytes[2])
{
    return bytes[0] | ((unsigned)bytes[1] << 8);
}

const char *can_accept(struct can_monitor *monitor, uint32_t id, size_t length,
                       const uint8_t data[FUT_CAN_BYTES], uint64_t arrival_ms, uint64_t now_ms)
{
    if (id != FUT_CAN_ID || length != FUT_CAN_BYTES || data[0] != FUT_CAN_SCHEMA ||
        data[2] > 1 || data[3] != 0 || little_endian(data + 4) < 4500 ||
        little_endian(data + 4) > 5500 || little_endian(data + 6) > 850)
        return "can-malformed";
    if (arrival_ms > now_ms || now_ms - arrival_ms > FUT_CAN_GAP_MS ||
        (monitor->accepted != 0 &&
         (arrival_ms < monitor->last_arrival_ms || arrival_ms - monitor->last_arrival_ms > FUT_CAN_GAP_MS)))
        return "can-stale";
    if (data[2] == 0)
        return "can-unhealthy";
    if (monitor->accepted != 0) {
        uint8_t step = (uint8_t)(data[1] - monitor->sequence);
        if (step == 0)
            return "can-duplicate";
        if (step >= 128)
            return "can-out-of-order";
        if (step != 1)
            return "can-sequence-gap";
    }
    monitor->sequence = data[1];
    monitor->last_arrival_ms = arrival_ms;
    monitor->accepted++;
    return NULL;
}
