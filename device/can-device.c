#define _POSIX_C_SOURCE 200809L
#include "can-socket.h"

#include <errno.h>
#include <linux/can.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

enum mode { NORMAL, MISSING, INVALID, DUPLICATE, OUT_OF_ORDER, DELAYED, UNHEALTHY, OTHER_ID, SHORT };

static int sleep_ms(long duration)
{
    struct timespec wait = { .tv_sec = duration / 1000, .tv_nsec = (duration % 1000) * 1000000 };
    while (nanosleep(&wait, &wait) != 0) {
        if (errno != EINTR)
            return -1;
    }
    return 0;
}

int main(int argc, char *argv[])
{
    const char *const modes[] = {
        "normal", "missing", "invalid", "duplicate", "out-of-order", "delayed", "unhealthy", "other-id", "short",
    };
    size_t mode = 0;
    if (argc == 3) {
        while (mode < sizeof modes / sizeof modes[0] && strcmp(argv[2], modes[mode]) != 0)
            mode++;
    }
    if (argc < 2 || argc > 3 || mode == sizeof modes / sizeof modes[0]) {
        fprintf(stderr, "Usage: %s INTERFACE [normal|missing|invalid|duplicate|out-of-order|delayed|unhealthy|other-id|short]\n", argv[0]);
        return 2;
    }
    int fd = fut_can_open(argv[1]);
    if (fd < 0) {
        perror("fut-can-device: open");
        return 1;
    }
    /* Starting near wrap exercises 255 -> 0 on every healthy boot. */
    struct can_frame frame = { .can_id = FUT_CAN_ID, .can_dlc = FUT_CAN_BYTES,
                               .data = { FUT_CAN_SCHEMA, 254, 1, 0, 0x88, 0x13, 0x2c, 0x01 } };
    if (mode == INVALID)
        frame.data[3] = 1;
    if (mode == UNHEALTHY)
        frame.data[2] = 0;
    if (mode == OTHER_ID)
        frame.can_id++;
    if (mode == SHORT)
        frame.can_dlc--;
    printf("FUT_CAN_PEER mode=%s\n", modes[mode]);
    fflush(stdout);
    long interval = mode == DELAYED ? FUT_CAN_GAP_MS + 100 : FUT_CAN_PERIOD_MS;
    unsigned count = 0;
    for (;;) {
        if (mode != MISSING) {
            if (write(fd, &frame, sizeof frame) != (ssize_t)sizeof frame) {
                perror("fut-can-device: send");
                break;
            }
            if (count < 2) {
                printf("FUT_CAN_TX id=%03x dlc=%u seq=%u\n", (unsigned)frame.can_id,
                       (unsigned)frame.can_dlc, (unsigned)frame.data[1]);
                fflush(stdout);
                count++;
            }
        }
        if (sleep_ms(interval) != 0) {
            perror("fut-can-device: interval");
            break;
        }
        if (mode == OUT_OF_ORDER)
            frame.data[1]--;
        else if (mode != DUPLICATE)
            frame.data[1]++;
        frame.data[6] = (uint8_t)(0x2c + frame.data[1] % 5);
    }
    close(fd);
    return 1;
}
