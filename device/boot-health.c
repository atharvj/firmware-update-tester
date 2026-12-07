#define _GNU_SOURCE
#include "health.h"
#include "can-socket.h"

#include <errno.h>
#include <inttypes.h>
#include <limits.h>
#include <net/if.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/random.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

struct identity {
    char boot_id[40];
    char release[32];
    char root[16];
    char slot;
};

static const char *check_identity(struct identity *id)
{
    char cmdline[4096];
    if (read_value("/proc/sys/kernel/random/boot_id", id->boot_id, sizeof id->boot_id) != 0)
        return "boot-id";
    if (read_value("/etc/firmware-release", id->release, sizeof id->release) != 0 ||
        !valid_release(id->release))
        return "release";
    if (read_value("/proc/cmdline", cmdline, sizeof cmdline) != 0)
        return "cmdline";
    id->slot = boot_slot(cmdline);
    if (mount_device("/", id->root, sizeof id->root) != 0 ||
        !matching_root(id->slot, id->root))
        return "root-slot";
    char data[16];
    if (mount_device("/data", data, sizeof data) != 0 || strcmp(data, "vda4") != 0)
        return "data-mount";
    if (check_storage("/data") != 0)
        return "data-io";
    return NULL;
}

static pid_t spawn(char *const arguments[])
{
    pid_t pid = fork();
    if (pid == 0) {
        execv(arguments[0], arguments);
        perror(arguments[0]);
        _exit(127);
    }
    return pid;
}

static int wait_child(pid_t pid, int64_t deadline, int *status)
{
    while (monotonic_ms() < deadline) {
        pid_t result = waitpid(pid, status, WNOHANG);
        if (result > 0)
            return 0;
        if (result < 0 && errno != EINTR)
            return -1;
        poll(NULL, 0, 20);
    }
    errno = ETIMEDOUT;
    return -1;
}

static void stop_child(pid_t pid)
{
    int status;
    if (pid <= 0)
        return;
    if (kill(pid, SIGTERM) != 0 && errno == ESRCH) {
        (void)waitpid(pid, &status, WNOHANG);
        return;
    }
    if (wait_child(pid, monotonic_ms() + 250, &status) == 0 || errno == ECHILD)
        return;
    (void)kill(pid, SIGKILL);
    (void)wait_child(pid, monotonic_ms() + 250, &status);
}

static int connect_app(pid_t expected, int64_t deadline)
{
    int client = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (client < 0)
        return -1;
    struct sockaddr_un address = { .sun_family = AF_UNIX, .sun_path = APP_SOCKET };

    if (connect(client, (struct sockaddr *)&address, sizeof address) != 0) {
        if (errno != EINPROGRESS || wait_io(client, POLLOUT, deadline) != 0)
            goto fail;
        int error;
        socklen_t length = sizeof error;
        if (getsockopt(client, SOL_SOCKET, SO_ERROR, &error, &length) != 0)
            goto fail;
        if (error != 0) {
            errno = error;
            goto fail;
        }
    }
    struct ucred peer;
    socklen_t size = sizeof peer;
    if (getsockopt(client, SOL_SOCKET, SO_PEERCRED, &peer, &size) != 0)
        goto fail;
    if (peer.pid != expected) {
        errno = EPROTO;
        goto fail;
    }
    return client;

fail: {
        int failure = errno;
        close(client);
        errno = failure;
        return -1;
    }
}

static const char *check_app(pid_t expected, pid_t *child, const char *release)
{
    int64_t deadline = monotonic_ms() + APP_TIMEOUT_MS;
    int client = -1;
    while (monotonic_ms() < deadline) {
        int status;
        if (*child > 0 && waitpid(*child, &status, WNOHANG) == *child) {
            *child = 0;
            if (WIFEXITED(status))
                fprintf(stderr, "fut-health: application exited with status %d\n", WEXITSTATUS(status));
            else if (WIFSIGNALED(status))
                fprintf(stderr, "fut-health: application terminated by signal %d\n", WTERMSIG(status));
            return "application-exited";
        }
        client = connect_app(expected, deadline);
        if (client >= 0)
            break;
        if (errno != ENOENT && errno != ECONNREFUSED && errno != EAGAIN)
            return "application-connect";
        poll(NULL, 0, 20);
    }
    if (client < 0)
        return "startup-timeout";

    uint64_t challenge;
    const char *failure = NULL;
    char nonce[NONCE_LENGTH + 1];
    char request[32];
    char reply[80];
    if (getrandom(&challenge, sizeof challenge, GRND_NONBLOCK) != (ssize_t)sizeof challenge) {
        failure = "challenge";
    } else {
        snprintf(nonce, sizeof nonce, "%016" PRIx64, challenge);
        int size = snprintf(request, sizeof request, "PING %s\n", nonce);
        if (write_all(client, request, (size_t)size, deadline) != 0 ||
            read_line(client, reply, sizeof reply, deadline) != 0)
            failure = errno == ETIMEDOUT ? "heartbeat-timeout" : "heartbeat-io";
        else if (!valid_reply(reply, nonce, release))
            failure = "heartbeat-reply";
    }
    close(client);
    return failure;
}

static int write_pid(pid_t pid)
{
    FILE *file = fopen(APP_PID_FILE, "w");
    if (file == NULL)
        return -1;
    int written = fprintf(file, "%ld\n", (long)pid);
    int closed = fclose(file);
    return written > 0 && closed == 0 ? 0 : -1;
}

static const char *check_can(void)
{
    char interface[IF_NAMESIZE + 1];
    if (read_value("/etc/fut-can.conf", interface, sizeof interface) != 0)
        return errno == ENOENT ? NULL : "can-config";

    int64_t started = monotonic_ms();
    if (started < 0)
        return "can-clock";
    struct can_monitor monitor = { 0 };
    struct rusage before = { 0 }, after = { 0 };
    (void)getrusage(RUSAGE_SELF, &before);
    const char *failure = NULL;
    int fd = fut_can_receiver(interface);
    pid_t source = 0;
    char mode[20];
    if (fd < 0) {
        perror("fut-health: SocketCAN interface");
        failure = "can-interface";
    } else if (read_value("/etc/fut-can-source", mode, sizeof mode) == 0) {
        /* The test peer sends its first frame only after the receiver is ready. */
        char *arguments[] = { "/usr/bin/fut-can-device", interface, mode, NULL };
        source = spawn(arguments);
        if (source < 0)
            failure = "can-source";
    } else if (errno != ENOENT) {
        failure = "can-config";
    }
    if (failure == NULL)
        failure = fut_can_read(fd, &monitor);

    int64_t elapsed = monotonic_ms() - started;
    (void)getrusage(RUSAGE_SELF, &after);
    int64_t cpu_us = (int64_t)(after.ru_utime.tv_sec - before.ru_utime.tv_sec +
        after.ru_stime.tv_sec - before.ru_stime.tv_sec) * 1000000 +
        after.ru_utime.tv_usec - before.ru_utime.tv_usec +
        after.ru_stime.tv_usec - before.ru_stime.tv_usec;
    printf("FUT_CAN result=%s reason=%s frames=%u last_seq=%u elapsed_ms=%" PRId64
           " cpu_us=%" PRId64 " peak_rss_kib=%ld\n",
           failure == NULL ? "ok" : "fail", failure == NULL ? "none" : failure,
           monitor.accepted, (unsigned)monitor.sequence, elapsed, cpu_us, after.ru_maxrss);
    fflush(stdout);
    if (fd >= 0)
        close(fd);
    stop_child(source);
    return failure;
}

static const char *confirm_boot(void)
{
    char *arguments[] = { "/usr/bin/rauc", "status", "mark-good", NULL };
    pid_t rauc = spawn(arguments);
    int status;
    if (rauc < 0)
        return "mark-good-spawn";
    if (wait_child(rauc, monotonic_ms() + 5000, &status) < 0) {
        stop_child(rauc);
        return "mark-good-wait";
    }
    return WIFEXITED(status) && WEXITSTATUS(status) == 0 ? NULL : "mark-good-failed";
}

static void log_result(bool boot, const struct identity *id, const char *failure, int64_t started)
{
    struct rusage usage = { 0 };
    (void)getrusage(RUSAGE_SELF, &usage);
    int64_t cpu_us = (int64_t)(usage.ru_utime.tv_sec + usage.ru_stime.tv_sec) * 1000000 +
        usage.ru_utime.tv_usec + usage.ru_stime.tv_usec;
    printf("%s result=%s reason=%s slot=%c root=%s release=%s boot_id=%s "
           "elapsed_ms=%" PRId64 " cpu_us=%" PRId64 " peak_rss_kib=%ld\n",
           boot ? "FUT_HEALTH" : "FUT_PROBE",
           failure == NULL ? "ok" : "fail", failure == NULL ? "none" : failure,
           id->slot, id->root, id->release, id->boot_id,
           monotonic_ms() - started, cpu_us, usage.ru_maxrss);
    fflush(stdout);
}

int main(int argc, char *argv[])
{
    if (argc != 2 || (strcmp(argv[1], "boot") != 0 && strcmp(argv[1], "probe") != 0)) {
        fprintf(stderr, "Usage: %s {boot|probe}\n", argv[0]);
        return 2;
    }
    bool boot = strcmp(argv[1], "boot") == 0;
    int64_t started = monotonic_ms();
    struct identity id = { .boot_id = "unknown", .release = "unknown", .root = "unknown", .slot = '?' };
    pid_t child = 0;
    pid_t expected = 0;
    const char *failure = started < 0 ? "clock" : check_identity(&id);
    if (failure == NULL && signal(SIGPIPE, SIG_IGN) == SIG_ERR)
        failure = "signals";
    if (failure == NULL && boot) {
        char *arguments[] = { "/usr/bin/fut-app", NULL };
        child = spawn(arguments);
        expected = child;
        if (child < 0)
            failure = "application-spawn";
    } else if (failure == NULL) {
        char pid[32];
        if (read_value(APP_PID_FILE, pid, sizeof pid) != 0 || !decimal_range(pid, 1, INT_MAX))
            failure = "application-pid";
        else
            expected = (pid_t)strtol(pid, NULL, 10);
    }

    if (failure == NULL)
        failure = check_app(expected, &child, id.release);
    if (failure == NULL && boot)
        failure = check_can();
    if (failure == NULL && boot) {
        int status;
        pid_t state = waitpid(child, &status, WNOHANG);
        if (state != 0) {
            if (state > 0 || errno == ECHILD)
                child = 0;
            failure = "application-exited";
        } else if (write_pid(child) != 0) {
            failure = "application-pid";
        } else {
            failure = confirm_boot();
        }
    }
    if (failure != NULL && boot) {
        stop_child(child);
        unlink(APP_PID_FILE);
    }
    log_result(boot, &id, failure, started);
    return failure == NULL ? 0 : 1;
}
