#define _GNU_SOURCE
#include "can-socket.h"
#include "health.h"

#include <errno.h>
#include <linux/can.h>
#include <linux/can/raw.h>
#include <net/if.h>
#include <poll.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static int close_failed(int fd)
{
    int failure = errno;
    close(fd);
    errno = failure;
    return -1;
}

static int bind_interface(int fd, const char *interface)
{
    unsigned index = if_nametoindex(interface);
    if (index == 0)
        return close_failed(fd);
    struct sockaddr_can address = { .can_family = AF_CAN, .can_ifindex = (int)index };
    if (bind(fd, (struct sockaddr *)&address, sizeof address) != 0)
        return close_failed(fd);
    return fd;
}

static int open_socket(void)
{
    return socket(PF_CAN, SOCK_RAW | SOCK_CLOEXEC | SOCK_NONBLOCK, CAN_RAW);
}

int fut_can_open(const char *interface)
{
    int fd = open_socket();
    return fd < 0 ? -1 : bind_interface(fd, interface);
}

int fut_can_receiver(const char *interface)
{
    int fd = open_socket();
    if (fd < 0)
        return -1;
    const struct can_filter filter = {
        .can_id = FUT_CAN_ID, .can_mask = CAN_SFF_MASK | CAN_EFF_FLAG | CAN_RTR_FLAG,
    };
    int enabled = 1;
    if (setsockopt(fd, SOL_CAN_RAW, CAN_RAW_FILTER, &filter, sizeof filter) != 0 ||
        setsockopt(fd, SOL_SOCKET, SO_TIMESTAMPNS, &enabled, sizeof enabled) != 0)
        return close_failed(fd);
    return bind_interface(fd, interface);
}

static uint64_t milliseconds(struct timespec when)
{
    return (uint64_t)when.tv_sec * 1000 + (uint64_t)when.tv_nsec / 1000000;
}

static const char *receive(int fd, struct can_monitor *monitor)
{
    struct can_frame frame;
    struct iovec vector = { .iov_base = &frame, .iov_len = sizeof frame };
    union {
        struct cmsghdr alignment;
        char buffer[CMSG_SPACE(sizeof(struct timespec))];
    } control;
    struct msghdr message = {
        .msg_iov = &vector, .msg_iovlen = 1, .msg_control = control.buffer, .msg_controllen = sizeof control.buffer,
    };
    ssize_t received = recvmsg(fd, &message, 0);
    if (received < 0)
        return "can-socket";
    if (received != (ssize_t)sizeof frame || (message.msg_flags & (MSG_TRUNC | MSG_CTRUNC)))
        return "can-malformed";
    struct timespec now;
    if (clock_gettime(CLOCK_REALTIME, &now) != 0)
        return "can-clock";
    for (struct cmsghdr *item = CMSG_FIRSTHDR(&message); item; item = CMSG_NXTHDR(&message, item)) {
        if (item->cmsg_level == SOL_SOCKET && item->cmsg_type == SCM_TIMESTAMPNS &&
            item->cmsg_len == CMSG_LEN(sizeof(struct timespec))) {
            struct timespec arrived;
            memcpy(&arrived, CMSG_DATA(item), sizeof arrived);
            return can_accept(monitor, frame.can_id, frame.can_dlc, frame.data, milliseconds(arrived), milliseconds(now));
        }
    }
    return "can-timestamp";
}

const char *fut_can_read(int fd, struct can_monitor *monitor)
{
    int64_t started = monotonic_ms();
    if (started < 0)
        return "can-clock";
    int64_t overall = started + FUT_CAN_TOTAL_MS;
    int64_t deadline = started + FUT_CAN_START_MS;

    while (monitor->accepted < FUT_CAN_REQUIRED) {
        if (wait_io(fd, POLLIN, deadline) != 0) {
            if (errno != ETIMEDOUT)
                return "can-socket";
            return monitor->accepted == 0 ? "can-startup-timeout" : "can-gap-timeout";
        }
        const char *failure = receive(fd, monitor);
        if (failure != NULL)
            return failure;
        int64_t now = monotonic_ms();
        if (now < 0)
            return "can-clock";
        if (now >= overall)
            return "can-window-timeout";
        /* A late frame can arrive and be classified as stale before the silence deadline. */
        deadline = now + FUT_CAN_GAP_DEADLINE_MS;
        if (deadline > overall)
            deadline = overall;
    }
    return NULL;
}
