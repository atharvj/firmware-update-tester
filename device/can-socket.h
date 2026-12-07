#ifndef FUT_CAN_SOCKET_H
#define FUT_CAN_SOCKET_H

#include "can-protocol.h"

int fut_can_open(const char *interface);
int fut_can_receiver(const char *interface);
const char *fut_can_read(int fd, struct can_monitor *monitor);

#endif
