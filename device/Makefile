CC ?= cc
BUILD ?= ../.work/device
RELEASE ?= 1.0.0
STALL ?= 0
CFLAGS ?= -O2
WARN = -std=c17 -Wall -Wextra -Wpedantic -Werror -Wconversion -Wshadow \
       -Wstrict-prototypes -Wmissing-prototypes -Wformat=2
CAN = can-protocol.c can-socket.c
CAN_HEADERS = can-protocol.h can-socket.h
SANITIZE = -g -O1 -fsanitize=address,undefined -fno-omit-frame-pointer

.PHONY: all test sanitize
all: $(BUILD)/fut-health $(BUILD)/fut-app $(BUILD)/fut-can-device

$(BUILD):
	mkdir -p "$@"

$(BUILD)/fut-health: boot-health.c health.c health.h $(CAN) $(CAN_HEADERS) | $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) boot-health.c health.c $(CAN) $(LDFLAGS) -o "$@"

$(BUILD)/fut-app: application.c health.c health.h | $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) -DFUT_RELEASE='"$(RELEASE)"' -DFUT_STALL=$(STALL) \
		application.c health.c $(LDFLAGS) -o "$@"

$(BUILD)/fut-can-device: can-device.c health.c health.h $(CAN) $(CAN_HEADERS) | $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) can-device.c health.c $(CAN) $(LDFLAGS) -o "$@"

$(BUILD)/can-unit: can-test.c can-protocol.c can-protocol.h | $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) can-test.c can-protocol.c $(LDFLAGS) -o "$@"

$(BUILD)/can-unit-sanitized: can-test.c can-protocol.c can-protocol.h | $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) $(SANITIZE) can-test.c can-protocol.c $(LDFLAGS) -o "$@"

$(BUILD)/health-unit: health-test.c health.c health.h | $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) health-test.c health.c $(LDFLAGS) -o "$@"

$(BUILD)/health-unit-sanitized: health-test.c health.c health.h | $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) $(SANITIZE) health-test.c health.c $(LDFLAGS) -o "$@"

test: $(BUILD)/health-unit $(BUILD)/can-unit
	"$(BUILD)/health-unit"
	"$(BUILD)/can-unit"

sanitize: $(BUILD)/health-unit-sanitized $(BUILD)/can-unit-sanitized
	"$(BUILD)/health-unit-sanitized"
	"$(BUILD)/can-unit-sanitized"
