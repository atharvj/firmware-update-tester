#define _POSIX_C_SOURCE 200809L
#include "health.h"

#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

static volatile sig_atomic_t stopping;

static void stop(int signum)
{
    (void)signum;
    stopping = 1;
}

static void handle_request(int client, long calibration)
{
    int64_t deadline = monotonic_ms() + 1000;
    char request[64];
    if (read_line(client, request, sizeof request, deadline) != 0 ||
        strncmp(request, "PING ", 5) != 0 || !valid_nonce(request + 5))
        return;

#if FUT_STALL
    fprintf(stderr, "fut-app: accepted request, stalled handler fixture\n");
    while (!stopping)
        poll(NULL, 0, 100);
#endif

    char reply[80];
    int length = snprintf(reply, sizeof reply, "PONG %s %s %ld\n",
                          request + 5, FUT_RELEASE, 100 + calibration);
    if (length > 0 && (size_t)length < sizeof reply && !stopping)
        (void)write_all(client, reply, (size_t)length, deadline);
}

int main(void)
{
    char config[32];
    if (read_value("/etc/fut-calibration", config, sizeof config) != 0 ||
        !decimal_range(config, 1, 100)) {
        fprintf(stderr, "fut-app: invalid calibration (expected an integer from 1 to 100)\n");
        return 2;
    }
    long calibration = strtol(config, NULL, 10);
    struct sigaction action = { .sa_handler = stop };
    sigemptyset(&action.sa_mask);
    if (sigaction(SIGTERM, &action, NULL) < 0 || signal(SIGPIPE, SIG_IGN) == SIG_ERR) {
        perror("fut-app: signals");
        return 1;
    }

    int listener = socket(AF_UNIX, SOCK_STREAM, 0);
    if (listener < 0) {
        perror("fut-app: socket");
        return 1;
    }
    struct sockaddr_un address = { .sun_family = AF_UNIX, .sun_path = APP_SOCKET };
    if (bind(listener, (struct sockaddr *)&address, sizeof address) < 0) {
        perror("fut-app: bind");
        close(listener);
        return 1;
    }
    int status = 0;
    if (listen(listener, 2) != 0) {
        perror("fut-app: listen");
        status = 1;
    }
    while (!stopping && status == 0) {
        if (wait_io(listener, POLLIN, monotonic_ms() + 250) < 0) {
            if (errno == ETIMEDOUT)
                continue;
            perror("fut-app: poll");
            status = 1;
            break;
        }
        int client = accept(listener, NULL, NULL);
        if (client >= 0) {
            handle_request(client, calibration);
            close(client);
        } else if (errno != EINTR) {
            perror("fut-app: accept");
            status = 1;
        }
    }
    close(listener);
    unlink(APP_SOCKET);
    return status;
}
