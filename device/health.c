#define _POSIX_C_SOURCE 200809L
#include "health.h"

#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static const char digits[] = "0123456789";

int64_t monotonic_ms(void)
{
    struct timespec now;

    if (clock_gettime(CLOCK_MONOTONIC, &now) < 0)
        return -1;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

int wait_io(int fd, short events, int64_t deadline)
{
    struct pollfd request = { .fd = fd, .events = events };

    for (;;) {
        int64_t now = monotonic_ms();
        if (now < 0)
            return -1;
        int64_t remaining = deadline - now;
        if (remaining <= 0) {
            errno = ETIMEDOUT;
            return -1;
        }
        int result = poll(&request, 1, remaining > INT_MAX ? INT_MAX : (int)remaining);
        if (result > 0)
            return 0;
        if (result < 0 && errno != EINTR)
            return -1;
    }
}

int read_line(int fd, char *line, size_t capacity, int64_t deadline)
{
    size_t used = 0;

    while (used + 1 < capacity) {
        if (wait_io(fd, POLLIN, deadline) < 0)
            return -1;
        ssize_t count = read(fd, line + used, 1);
        if (count == 0) {
            errno = EPIPE;
            return -1;
        }
        if (count < 0) {
            if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)
                continue;
            return -1;
        }
        if (line[used] == '\n') {
            line[used] = '\0';
            return 0;
        }
        if (line[used] == '\0') {
            errno = EPROTO;
            return -1;
        }
        ++used;
    }
    errno = EMSGSIZE;
    return -1;
}

int write_all(int fd, const char *text, size_t length, int64_t deadline)
{
    while (length > 0) {
        if (wait_io(fd, POLLOUT, deadline) < 0)
            return -1;
        ssize_t count = write(fd, text, length);
        if (count < 0) {
            if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)
                continue;
            return -1;
        }
        if (count == 0) {
            errno = EIO;
            return -1;
        }
        text += count;
        length -= (size_t)count;
    }
    return 0;
}

int read_value(const char *path, char *value, size_t capacity)
{
    if (capacity < 2 || capacity > INT_MAX) {
        errno = EINVAL;
        return -1;
    }
    FILE *file = fopen(path, "r");
    if (file == NULL)
        return -1;

    bool valid = fgets(value, (int)capacity, file) != NULL;
    if (valid) {
        size_t length = strcspn(value, "\n");
        valid = value[length] == '\n' || (feof(file) && length < capacity - 1);
        value[length] = '\0';
    }
    if (fclose(file) != 0)
        return -1;
    if (!valid) {
        errno = EINVAL;
        return -1;
    }
    return 0;
}

bool decimal_range(const char *text, long minimum, long maximum)
{
    if (*text == '\0' || text[strspn(text, digits)] != '\0')
        return false;
    errno = 0;
    long number = strtol(text, NULL, 10);
    return errno == 0 && number >= minimum && number <= maximum;
}

bool valid_release(const char *text)
{
    for (int field = 0; field < 3; ++field) {
        size_t length = strspn(text, digits);
        if (length == 0 || length > 9 || text[length] != (field == 2 ? '\0' : '.'))
            return false;
        text += length + (field != 2);
    }
    return true;
}

bool valid_nonce(const char *text)
{
    return strlen(text) == NONCE_LENGTH && strspn(text, "0123456789abcdef") == NONCE_LENGTH;
}

bool valid_reply(const char *reply, const char *nonce, const char *release)
{
    char prefix[64];
    int length = snprintf(prefix, sizeof prefix, "PONG %s %s ", nonce, release);
    return length > 0 && (size_t)length < sizeof prefix &&
        strncmp(reply, prefix, (size_t)length) == 0 &&
        decimal_range(reply + length, 101, 200);
}

char boot_slot(char *cmdline)
{
    char slot = '?';
    char *next;

    for (char *token = strtok_r(cmdline, " \t", &next); token != NULL;
         token = strtok_r(NULL, " \t", &next)) {
        if (strncmp(token, "rauc.slot=", 10) != 0)
            continue;
        if (slot != '?' || (strcmp(token, "rauc.slot=A") != 0 &&
                            strcmp(token, "rauc.slot=B") != 0))
            return '?';
        slot = token[10];
    }
    return slot;
}

bool matching_root(char slot, const char *device)
{
    return (slot == 'A' && strcmp(device, "vda2") == 0) ||
           (slot == 'B' && strcmp(device, "vda3") == 0);
}

int mount_device(const char *mountpoint, char *device, size_t capacity)
{
    FILE *mounts = fopen("/proc/self/mountinfo", "r");
    if (mounts == NULL)
        return -1;
    char *line = NULL;
    size_t line_capacity = 0;
    unsigned major = 0;
    unsigned minor = 0;
    bool found = false;

    while (getline(&line, &line_capacity, mounts) >= 0) {
        char path[128];
        if (sscanf(line, "%*u %*u %u:%u %*s %127s", &major, &minor, path) == 3 &&
            strcmp(path, mountpoint) == 0) {
            found = true;
            break;
        }
    }
    free(line);
    fclose(mounts);
    if (!found) {
        errno = ENODEV;
        return -1;
    }

    char link[64];
    char target[256];
    snprintf(link, sizeof link, "/sys/dev/block/%u:%u", major, minor);
    ssize_t length = readlink(link, target, sizeof target - 1);
    if (length < 0)
        return -1;
    target[length] = '\0';
    const char *name = strrchr(target, '/');
    if (name == NULL || strlen(name + 1) >= capacity || (size_t)length == sizeof target - 1) {
        errno = EINVAL;
        return -1;
    }
    strcpy(device, name + 1);
    return 0;
}

int check_storage(const char *directory)
{
    char path[256];
    int length = snprintf(path, sizeof path, "%s/.fut-health-XXXXXX", directory);
    if (length < 0 || (size_t)length >= sizeof path) {
        errno = ENAMETOOLONG;
        return -1;
    }

    int fd = mkstemp(path);
    if (fd < 0)
        return -1;
    errno = 0;
    const char data[] = "fut-storage-check";
    char readback[sizeof data];
    bool valid = write(fd, data, sizeof data) == (ssize_t)sizeof data &&
        fsync(fd) == 0 && lseek(fd, 0, SEEK_SET) == 0 &&
        read(fd, readback, sizeof readback) == (ssize_t)sizeof readback &&
        memcmp(data, readback, sizeof data) == 0;
    int failure = valid ? 0 : (errno == 0 ? EIO : errno);
    if (close(fd) < 0 && failure == 0)
        failure = errno;
    if (unlink(path) < 0 && failure == 0)
        failure = errno;
    if (failure != 0) {
        errno = failure;
        return -1;
    }
    return 0;
}
