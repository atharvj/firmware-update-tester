# Architecture

## Boot and verification

1. [The host runner](../scripts/boot-smoke.py) verifies a pinned Alpine virtual ISO by SHA-256, extracts the ARM64 kernel from its EFI wrapper, and appends a small init script to Alpine's initramfs. The added cpio archive starts on a four-byte boundary as required by Linux. [Linux ARM64 boot protocol](https://www.kernel.org/doc/html/latest/arch/arm64/booting.html) · [Linux initramfs format](https://docs.kernel.org/driver-api/early-userspace/buffer-format.html)
2. QEMU boots the kernel directly on the ARM `virt` board. HVF uses the Apple Silicon host CPU's virtualization support. TCG translates guest instructions in software. Both modes expose the PL011 UART, which the guest sees as `ttyAMA0`. [QEMU ARM virt](https://www.qemu.org/docs/master/system/arm/virt.html) · [QEMU accelerators](https://www.qemu.org/docs/master/system/introduction.html#virtualisation-accelerators)
3. Linux runs [the init script](../images/alpine/smoke-init) as PID 1. The script reads a fresh challenge from the serial console and replies with the challenge, the kernel identity from `uname`, and the boot ID from procfs. The host checks the reply against the boot banner and waits for Linux's power-down message and a successful QEMU exit.

The serial channel works before guest networking comes up. The smoke test verifies boot and communication with trusted local images. It uses a RAM-backed filesystem and leaves persistent storage and board-specific hardware behavior outside its scope.

## Proposed update integration

Buildroot is the candidate for generating the reference image because it supplies an ARM64 QEMU configuration and a RAUC package. Yocto/OpenEmbedded is also supported upstream through `meta-rauc` and is relevant for teams that already use its layers. [Buildroot ARM64 QEMU configuration](https://github.com/buildroot/buildroot/blob/master/configs/qemu_aarch64_virt_defconfig) · [Buildroot RAUC package](https://github.com/buildroot/buildroot/blob/master/package/rauc/Config.in) · [meta-rauc](https://github.com/rauc/meta-rauc)

The proposed guest uses two bootable root filesystems with RAUC writing signed updates to the inactive slot. U-Boot is the first bootloader candidate because it documents ARM64 `virt` support and persistent emulated flash for its environment. An integration test must first verify that U-Boot and Linux can read and write the same boot state across a guest restart. Barebox is an alternative with a built-in boot chooser. [U-Boot QEMU ARM](https://docs.u-boot.org/en/latest/board/emulation/qemu-arm.html) · [RAUC bootloader integration](https://rauc.readthedocs.io/en/latest/integration.html#interfacing-with-the-bootloader) · [Barebox ARM64 QEMU](https://www.barebox.org/doc/latest/boards/aarch64-qemu-virt.html)

Before launching a slot, the bootloader needs to persist the remaining attempt count. Guest userspace can mark the slot good once its health checks pass. Validation should compare the booted root device, RAUC slot, and version across real reboots. Fault tests should inject failures after confirming the installation phase. Virtual interruption covers the QEMU guest and storage configuration. Physical power-loss tolerance requires hardware tests. [RAUC reference](https://rauc.readthedocs.io/en/latest/reference.html)

## License scope

Project code is [MIT-licensed](../LICENSE). QEMU runs as a separate process. The Linux kernel and BusyBox come from the upstream Alpine image and retain their upstream licenses. [QEMU license](https://github.com/qemu/qemu/blob/master/COPYING) · [Linux license](https://github.com/torvalds/linux/blob/master/COPYING) · [BusyBox license](https://busybox.net/license.html)
