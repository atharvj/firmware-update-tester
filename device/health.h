#ifndef FUT_HEALTH_H
#define FUT_HEALTH_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define APP_SOCKET "/run/fut-app.sock"
#define APP_PID_FILE "/run/fut-app.pid"
#define APP_TIMEOUT_MS 2000
#define NONCE_LENGTH 16

int64_t monotonic_ms(void);
int wait_io(int fd, short events, int64_t deadline);
int read_line(int fd, char *line, size_t capacity, int64_t deadline);
int write_all(int fd, const char *text, size_t length, int64_t deadline);
int read_value(const char *path, char *value, size_t capacity);
bool decimal_range(const char *text, long minimum, long maximum);
bool valid_release(const char *text);
bool valid_nonce(const char *text);
bool valid_reply(const char *reply, const char *nonce, const char *release);
char boot_slot(char *cmdline);
bool matching_root(char slot, const char *device);
int mount_device(const char *mountpoint, char *device, size_t capacity);
int check_storage(const char *directory);

#endif
