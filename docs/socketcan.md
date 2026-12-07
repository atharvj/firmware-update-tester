# SocketCAN boot verification

Run a signed update and watch the new slot fail its CAN gate, exhaust its boot attempts, and return to a healthy slot A.

```sh
./firmware-test prepare --release v0.4.0 --output .work/reference-can
./firmware-test demo can --reference .work/reference-can --discard-disks --output .work/can-demo
./firmware-test report .work/can-demo/report.json
```

`firmware-test list` groups the CAN scenarios. Use `run can-healthy` to confirm B over three reboots, or use an individual `can-*` scenario to exercise a fault. Pass the same `--reference` directory to each command that starts a guest. In a fresh checkout, you can use the default reference path with `./firmware-test prepare`.

## Frame format

The C peer sends a standard 11-bit classical CAN frame with ID `0x321` and DLC 8 every 100 ms on Linux `vcan0`.

| Byte | Value |
| --- | --- |
| 0 | Protocol version, currently `1` |
| 1 | Sequence, incrementing by one modulo 256 |
| 2 | Application status, `0` unhealthy or `1` healthy |
| 3 | Reserved, must be zero |
| 4–5 | Simulated supply in millivolts, unsigned little-endian, accepted range 4500–5500 |
| 6–7 | Simulated temperature in tenths of a degree Celsius, unsigned little-endian, accepted range 0–850 |

## Gate and configuration

The C health service still verifies the root, DATA, and Unix-socket application response. If `/etc/fut-can.conf` exists, its first line names the SocketCAN interface the service must also check before `rauc status mark-good`. Include or omit the file in each firmware slot to enable or disable this check. For an independently provisioned peer, bring the named interface up before the health service starts.

The [validation results](validation.md#socketcan-boot-verification) include detection and recovery times for all eight fault modes.

The test runner writes `vcan0` into this file and sets `/etc/fut-can-source` on the disposable fixture's root partitions. With both files present, init creates the virtual link and the health service launches the C test peer after binding its receive socket. The peer runs for the boot check. After the signed bundle is installed, the runner configures B with the selected peer mode. It leaves A configured for normal communication and observes recovery without changing U-Boot state.

- Accept four consecutive healthy frames, including the fixture's sequence wrap `254, 255, 0, 1`. Only the expected standard data-frame ID reaches the gate. Other traffic does not extend the deadline.
- Wait up to 600 ms for the first frame. Reject an invalid length or payload, explicit unhealthy status, or incorrect sequence. Kernel receive timestamps reject frames queued for more than 300 ms or arriving more than 300 ms apart. The receiver allows up to 525 ms after the last accepted frame to distinguish a late arrival from silence. The overall receive window is capped at 1700 ms.
- A failed gate withholds boot confirmation. Guest init reboots and U-Boot consumes the remaining attempts. A successful gate still requires RAUC confirmation.

JSON reports show per-boot frame counts, status, elapsed detection time, receive-gate CPU time, and the health process's peak RSS. Raw serial logs identify the peer mode and first transmitted frames. The recovery timer runs from the first B boot selection to A's health confirmation. CPU excludes the peer process. Code and build versions are listed in [setup](build-and-test.md).

This is software-in-the-loop testing over classical virtual CAN. The boot gate checks a short communication window. It does not authenticate peers or continuously supervise the bus. CAN FD, arbitration, electrical faults, and physical or hardware-in-the-loop validation are outside the scope. [Linux SocketCAN and vcan](https://docs.kernel.org/networking/can.html)
