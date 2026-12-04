#define _POSIX_C_SOURCE 200809L
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#endif
#include "health.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define CHECK(condition) do { \
    if (!(condition)) { \
        fprintf(stderr, "%s:%d: failed: %s\n", __FILE__, __LINE__, #condition); \
        exit(1); \
    } \
} while (0)

static void test_release(void)
{
    CHECK(valid_release("1.0.0"));
    CHECK(valid_release("22.8.9"));
    CHECK(!valid_release("1.0"));
    CHECK(!valid_release("1..0"));
    CHECK(!valid_release("1.0.0.extra"));
    CHECK(!valid_release("2.3.4\n"));
}

static void test_slot(void)
{
    char valid[] = "root=PARTUUID=x rauc.slot=B rw";
    char duplicate[] = "rauc.slot=A rauc.slot=B";
    char invalid[] = "rauc.slot=BB";
    char missing[] = "root=x";
    CHECK(boot_slot(valid) == 'B');
    CHECK(boot_slot(duplicate) == '?');
    CHECK(boot_slot(invalid) == '?');
    CHECK(boot_slot(missing) == '?');
    CHECK(matching_root('A', "vda2"));
    CHECK(matching_root('B', "vda3"));
    CHECK(!matching_root('B', "vda2"));
    CHECK(!matching_root('?', "vda3"));
}

static void test_reply(void)
{
    const char nonce[] = "0123456789abcdef";
    CHECK(valid_nonce(nonce));
    CHECK(!valid_nonce("0123456789abcdeg"));
    CHECK(valid_reply("PONG 0123456789abcdef 2.0.0 123", nonce, "2.0.0"));
    CHECK(!valid_reply("PONG 0123456789abcdef 1.0.0 123", nonce, "2.0.0"));
    CHECK(!valid_reply("PONG 0123456789abcdef 2.0.0 123", "aaaaaaaaaaaaaaaa", "2.0.0"));
    CHECK(!valid_reply("PONG 0123456789abcdef 2.0.0 999999999999999999999", nonce, "2.0.0"));
    CHECK(!valid_reply("PONG 0123456789abcdef 2.0.0 123 extra", nonce, "2.0.0"));
}

static void test_line(void)
{
    int pair[2];
    char line[8];
    CHECK(socketpair(AF_UNIX, SOCK_STREAM, 0, pair) == 0);
    CHECK(write_all(pair[0], "OK", 2, monotonic_ms() + 500) == 0);
    CHECK(write_all(pair[0], "\n", 1, monotonic_ms() + 500) == 0);
    CHECK(read_line(pair[1], line, sizeof line, monotonic_ms() + 500) == 0);
    CHECK(strcmp(line, "OK") == 0);
    close(pair[0]);
    CHECK(read_line(pair[1], line, sizeof line, monotonic_ms() + 500) == -1);
    CHECK(errno == EPIPE);
    close(pair[1]);
}

static void test_invalid_line(void)
{
    int pair[2];
    char line[5];
    CHECK(socketpair(AF_UNIX, SOCK_STREAM, 0, pair) == 0);
    CHECK(write_all(pair[0], "aa\0bb\n", 6, monotonic_ms() + 500) == 0);
    CHECK(read_line(pair[1], line, sizeof line, monotonic_ms() + 500) == -1);
    CHECK(errno == EPROTO);
    CHECK(read_line(pair[1], line, sizeof line, monotonic_ms() + 500) == 0);
    CHECK(strcmp(line, "bb") == 0);
    CHECK(write_all(pair[0], "bbbbbbbb\n", 9, monotonic_ms() + 500) == 0);
    CHECK(read_line(pair[1], line, sizeof line, monotonic_ms() + 500) == -1);
    CHECK(errno == EMSGSIZE);
    close(pair[0]);
    close(pair[1]);
}

static void test_socket_timeout(void)
{
    int pair[2];
    char line[8];
    CHECK(socketpair(AF_UNIX, SOCK_STREAM, 0, pair) == 0);
    int64_t deadline = monotonic_ms() + 35;
    CHECK(read_line(pair[1], line, sizeof line, deadline) == -1);
    CHECK(errno == ETIMEDOUT && monotonic_ms() >= deadline);
    close(pair[0]);
    close(pair[1]);
}

static void test_storage(void)
{
    char template[] = "./fut-storage-test-XXXXXX";
    CHECK(mkdtemp(template) != NULL);
    CHECK(check_storage(template) == 0);
    CHECK(rmdir(template) == 0);
    CHECK(check_storage(template) < 0);
    CHECK(errno == ENOENT);
}

int main(void)
{
    struct {
        const char *name;
        void (*run)(void);
    } tests[] = {
        { "release validation", test_release },
        { "slot and mounted root matching", test_slot },
        { "heartbeat protocol validation", test_reply },
        { "line and EOF handling", test_line },
        { "malformed and oversized lines", test_invalid_line },
        { "socket deadline", test_socket_timeout },
        { "persistent storage I/O and cleanup", test_storage },
    };
    for (size_t i = 0; i < sizeof tests / sizeof tests[0]; ++i) {
        tests[i].run();
        printf("PASS %s\n", tests[i].name);
    }
    return 0;
}
