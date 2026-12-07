#include "can-protocol.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

int main(void)
{
    uint8_t frame[FUT_CAN_BYTES] = { 1, 254, 1, 0, 0x88, 0x13, 0x2c, 0x01 };
    struct can_monitor monitor = { 0 };
    assert(!can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 10, 11));
    assert(strcmp(can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 110, 111), "can-duplicate") == 0);
    frame[1] = 253;
    assert(strcmp(can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 110, 111), "can-out-of-order") == 0);
    frame[1] = 0;
    assert(strcmp(can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 110, 111), "can-sequence-gap") == 0);
    frame[1] = 255;
    assert(!can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 110, 111));
    frame[1] = 0;
    assert(!can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 210, 211));
    assert(monitor.accepted == 3 && monitor.sequence == 0);

    frame[1] = 1;
    assert(strcmp(can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 511, 511), "can-stale") == 0);
    assert(strcmp(can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 211, 512), "can-stale") == 0);
    assert(strcmp(can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 211, 210), "can-stale") == 0);
    assert(strcmp(can_accept(&monitor, FUT_CAN_ID + 1, sizeof frame, frame, 310, 310), "can-malformed") == 0);
    assert(strcmp(can_accept(&monitor, FUT_CAN_ID, 7, frame, 310, 310), "can-malformed") == 0);
    frame[3] = 1;
    assert(strcmp(can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 310, 310), "can-malformed") == 0);
    frame[3] = 0;
    frame[2] = 0;
    assert(strcmp(can_accept(&monitor, FUT_CAN_ID, sizeof frame, frame, 310, 310), "can-unhealthy") == 0);
    assert(monitor.accepted == 3 && monitor.sequence == 0);
    puts("PASS SocketCAN payload, addressing, sequence and freshness checks");
    return 0;
}
