# Architecture

```mermaid
flowchart LR
    host[Python test controller] -->|QEMU lifecycle and serial| boot
    host -->|Read inactive slot bytes| b
    subgraph guest[ARM64 Linux guest in QEMU]
        bundle[Signed offline bundle] --> rauc[RAUC]
        rauc -->|Write inactive slot| b[Slot B]
        rauc -->|Activate after install| env[Persistent boot order and attempts]
        env --> boot[U-Boot]
        boot -->|Fallback| a[Slot A]
        boot -->|Attempt update| b
        a --> health[C boot health gate]
        peer[C telemetry peer] --> vcan[Linux virtual CAN]
        vcan -->|Optional communication check| health
        b --> health
        health -->|Healthy boot confirmed through RAUC| env
        health -->|Unhealthy guest requests reboot| boot
    end
```

The diagram shows an update from A to B. The controller observes real writes and boots. RAUC installs and activates the release, the C service decides whether to confirm the boot, and U-Boot uses the saved attempt budget to select the next slot. A separate data partition persists across both releases.

## Boot and verification

1. [The host runner](../scripts/boot-smoke.py) verifies a pinned Alpine virtual ISO by SHA-256, extracts the ARM64 kernel from its EFI wrapper, and appends a small init script to Alpine's initramfs. The added cpio archive starts on a four-byte boundary as required by Linux. [Linux ARM64 boot protocol](https://www.kernel.org/doc/html/latest/arch/arm64/booting.html) · [Linux initramfs format](https://docs.kernel.org/driver-api/early-userspace/buffer-format.html)
2. QEMU boots the kernel directly on the ARM `virt` board. HVF uses the Apple Silicon host CPU's virtualization support. TCG translates guest instructions in software. Both modes expose the PL011 UART, which the guest sees as `ttyAMA0`. [QEMU ARM virt](https://www.qemu.org/docs/master/system/arm/virt.html) · [QEMU accelerators](https://www.qemu.org/docs/master/system/introduction.html#virtualisation-accelerators)
3. Linux runs [the init script](../images/alpine/smoke-init) as PID 1. The script reads a fresh challenge from the serial console and replies with the challenge, the kernel identity from `uname`, and the boot ID from procfs. The host checks the reply against the boot banner and waits for Linux's power-down message and a successful QEMU exit.

The serial channel works before guest networking comes up. The smoke test verifies boot and communication with trusted local images. It uses a RAM-backed filesystem and leaves persistent storage and board-specific hardware behavior outside its scope.

## Update guest

Buildroot generates the reference image using its ARM64 QEMU board configuration and RAUC package. A separate AArch64 Linux builder provides a native build host on Apple Silicon. Yocto/OpenEmbedded has upstream RAUC support through `meta-rauc` and is an option for projects that already use its layers. [Buildroot ARM64 QEMU configuration](https://github.com/buildroot/buildroot/blob/master/configs/qemu_aarch64_virt_defconfig) · [Buildroot RAUC package](https://github.com/buildroot/buildroot/blob/master/package/rauc/Config.in) · [meta-rauc](https://github.com/rauc/meta-rauc)

QEMU starts U-Boot as firmware. U-Boot executes `boot.scr` from the boot partition, picks a slot using `BOOT_ORDER` and the slot's remaining attempts, and loads the kernel within that slot's filesystem. Before handing off, U-Boot saves the decremented count to emulated NOR flash and passes the slot's GPT PARTUUID and RAUC boot name on the Linux command line. Linux accesses the same flash using the MTD driver and libubootenv. Barebox's built-in boot chooser is an alternative. U-Boot's documented persistent QEMU flash environment provides a route to sharing boot state with Linux here. [U-Boot QEMU ARM](https://docs.u-boot.org/en/latest/board/emulation/qemu-arm.html) · [RAUC bootloader integration](https://rauc.readthedocs.io/en/latest/integration.html#interfacing-with-the-bootloader) · [Barebox ARM64 QEMU](https://www.barebox.org/doc/latest/boards/aarch64-qemu-virt.html)

### Storage layout

| Storage | Size | Contents |
| --- | ---: | --- |
| `/dev/vda1` (`BOOT`) | 16 MiB | ext4 with the U-Boot script |
| `/dev/vda2` (`ROOT_A`) | 96 MiB | Factory ext4 v1 root filesystem with its kernel |
| `/dev/vda3` (`ROOT_B`) | 96 MiB | Initially empty, written by RAUC with the v2 ext4 root filesystem and kernel |
| `/dev/vda4` (`DATA`) | 16 MiB | ext4 mounted at `/data` for state shared by both releases |
| Second QEMU pflash bank | 64 MiB | U-Boot environment in its first 256 KiB sector |
| `/dev/vdb` | 96 MiB | Read-only ext4 with the test bundles for the selected fixture |

Linux concatenates both flash banks into `/dev/mtd0`. The environment location in [`fw_env.config`](../buildroot/board/overlay/etc/fw_env.config) is offset `0x04000000`, with environment and erase sizes of `0x40000`. The harness reads attempt counts from both boot stages and tests a Linux-written variable that U-Boot prints on the next start.

RAUC accepts verity bundles from local media and trusts the development certificate installed in the guest. The signed manifest authenticates the verity root hash. Linux's device mapper verifies the bundle data as RAUC reads it. RAUC writes the inactive root partition and updates boot order and attempts with its U-Boot backend. [RAUC reference](https://rauc.readthedocs.io/en/latest/reference.html) · [RAUC verity format](https://rauc.readthedocs.io/en/latest/advanced.html)

### Boot confirmation and recovery

On the health-enabled image, BusyBox init starts the C health service after mounting persistent data. The service compares the root device in Linux's mount table with U-Boot's selected slot and reads the release from the mounted filesystem. It writes, syncs, reads, and removes a temporary file on the data partition to verify storage access.

The service starts the demo application and waits up to two seconds for a response on a Unix domain socket. It checks the Linux socket peer PID, a fresh challenge, the application's release, and a calibrated reading. Only after those checks pass does it invoke `rauc status mark-good`, which restores the boot attempt budget. The application continues running after confirmation. Firmware can also require a healthy SocketCAN stream before RAUC confirmation. [SocketCAN gate](socketcan.md) · [RAUC boot confirmation](https://rauc.readthedocs.io/en/latest/using.html#marking-a-boot-as-successful-or-failed)

An application startup failure or heartbeat timeout leaves the attempt count as U-Boot recorded it. The guest init script requests a normal Linux reboot. With B selected for three failed boots, U-Boot records 2, then 1, then 0 attempts left. It skips B and boots A on the next restart. The host observes the unhealthy boots and fallback over serial. It can query the recovered system after boot confirmation. This path covers failures that reach the health service during Linux startup. Recovery from a kernel or hardware hang requires a watchdog. Physical power-loss behavior is outside the test scope.

### Phase-aware interruption

The interruption fixture adds a system pre-install handler. RAUC calls it after verifying and mounting the bundle and before the slot installer runs. The before-write control holds that handler while QEMU is terminated. The early and late cases wait for RAUC to emit its copy progress for `rootfs.1` and then inspect the raw inactive partition. QEMU uses a 12 MiB/s write limit and write-through caching to make the windows observable. [RAUC system handlers](https://rauc.readthedocs.io/en/latest/using.html#system-based-customization-handlers) · [QEMU drive options](https://www.qemu.org/docs/master/system/invocation.html)

Before boot, the harness seeds one 4 KiB marker in each MiB of slot B in the disposable disk copy. It compares those blocks with the signed payload image's corresponding hashes while the install runs. After SIGKILL, it checks the actual sample window and the SHA-256 of the entire slot. Early and late cuts must differ from both the prepared slot and the complete payload. The post-install cut requires RAUC exit 0, B activated, A still running, and a full image match. The harness then starts QEMU with the same disk and flash files and checks the running system and data marker.

The corruption fixture changes one byte of the SquashFS payload and retains the original signed manifest. RAUC verifies the signature before dm-verity rejects the modified data. The suite reports network interruption and insufficient storage as unsupported. The reference guest receives bundles on a read-only attached disk, and the reference image occupies a fixed preallocated slot.

## License scope

Project code is [MIT-licensed](../LICENSE). QEMU runs as a separate process. The Linux kernel and BusyBox come from the upstream Alpine image and retain their upstream licenses. [QEMU license](https://github.com/qemu/qemu/blob/master/COPYING) · [Linux license](https://github.com/torvalds/linux/blob/master/COPYING) · [BusyBox license](https://busybox.net/license.html)
