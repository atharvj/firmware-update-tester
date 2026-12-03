# Architecture and feasibility

## Runtime on Apple Silicon

| Approach | Assessment |
| --- | --- |
| Native ARM64 QEMU `virt` + HVF | Preferred for local runs. The guest and host use ARM64. HVF uses CPU virtualization while QEMU provides the guest devices. |
| QEMU `virt` + TCG | Tested fallback. QEMU translates guest CPU instructions in software. It can run on a standard Linux runner without access to a hardware accelerator. CI runtime and availability still need validation. |
| x86 guest + QEMU | Cross-architecture execution on this Mac requires TCG. Useful for reproducing an x86 integration, at the cost of emulation overhead and separate artifacts. |
| Apple Virtualization framework or containers | Apple's higher-level VM API would change the requested QEMU runtime. A build container can provide a Linux build environment, but processes in a container share its Linux kernel and cannot exercise an independent boot chain. |

QEMU's ARM `virt` board is a generic virtual platform with PL011 UART, virtio, and PCI. It does not reproduce the SoC or flash behavior of any physical board. HVF and TCG were exercised explicitly with different CPU options. [QEMU ARM virt](https://www.qemu.org/docs/master/system/arm/virt.html) · [QEMU accelerators](https://www.qemu.org/docs/master/system/introduction.html#virtualisation-accelerators) · [Apple Hypervisor framework](https://developer.apple.com/documentation/hypervisor)

## Guest image tooling

| Option | Benefit | Cost or limitation |
| --- | --- | --- |
| Alpine virtual ISO | Small, published ARM64 kernel and initramfs. A pinned archive reproduces the smoke test without a Linux build environment. | Milestone 1 uses Alpine's early userspace. Custom disk layout, kernel options, and RAUC integration still need to be built. |
| Buildroot | Upstream ARM64 QEMU defconfig and a RAUC package. It can generate a toolchain, kernel, root filesystem and bootloader from a pinned configuration. | Plan a local Linux build environment on the Mac. Buildroot rebuilds require local CPU, download cache and build storage. Validate the actual footprint and choose a job cap before committing to a build workflow. |
| Yocto/OpenEmbedded | `meta-rauc`, reusable layers, and useful board support when a product already uses Yocto. | More setup and cache pressure for this single small guest. Yocto cites 140 GB for its example `core-image-sato` build, compared with around 22 GiB free on this Mac at inspection. That is an example workload, with smaller builds possible. |

Start with Alpine for the smoke test. Select Buildroot as the candidate for the complete reference image. Start from the upstream `qemu_aarch64_virt_defconfig` and pin a release once the local Linux builder fits the storage budget. Measure the footprint with one build and one guest before planning concurrency. [Alpine downloads](https://alpinelinux.org/downloads/) · [Buildroot manual](https://buildroot.org/downloads/manual/manual.pdf) · [ARM64 QEMU defconfig](https://github.com/buildroot/buildroot/blob/master/configs/qemu_aarch64_virt_defconfig) · [Buildroot RAUC package](https://github.com/buildroot/buildroot/blob/master/package/rauc/Config.in) · [Yocto system requirements](https://docs.yoctoproject.org/current/ref-manual/system-requirements.html) · [meta-rauc](https://github.com/rauc/meta-rauc)

## RAUC and bootloader path for Milestone 2

| Bootloader | Fit for ARM64 `virt` |
| --- | --- |
| U-Boot | First candidate. Upstream documents ARM64 `virt`, virtio storage, and a persistent emulated flash environment. RAUC's U-Boot backend uses persisted slot order and remaining-attempt counters. Project code will still need U-Boot selection logic and Linux access to the same environment. |
| Barebox | RAUC recommends Barebox's built-in bootchooser, which already manages priority and attempts. Upstream documents ARM64 `virt` support. The integration needs a state backend and a device tree configuration compatible with Linux's `barebox-state`. |
| UEFI plus GRUB | RAUC's GRUB example is a useful reference for the slot and boot-success contract. The example runs on x86. The ARM64 UEFI, GRUB, and writable environment path would require its own validation. |

For the first A/B experiment, boot U-Boot from QEMU firmware and attach a virtual disk with two ext4 root filesystems. Give each filesystem its own kernel. Configure RAUC with matching slot boot names, a trusted development certificate, and a kernel command line that identifies the chosen slot and root device. Before attempting rollback, verify that U-Boot's flash environment survives a VM restart and that Linux can read and write the same environment with correctly configured tooling. A boot attempt must be persisted before trying the slot. A failed environment write is a test failure. [U-Boot QEMU ARM](https://docs.u-boot.org/en/latest/board/emulation/qemu-arm.html) · [RAUC bootloader integration](https://rauc.readthedocs.io/en/latest/integration.html#interfacing-with-the-bootloader) · [Barebox ARM64 QEMU](https://www.barebox.org/doc/latest/boards/aarch64-qemu-virt.html)

Build a signed RAUC verity bundle and provide the guest kernel and userspace capabilities for bundle mounting and verification. Capture the active root mount, kernel command line, RAUC status, and version before an install and after a real reboot. Keep attempt state on each device's own backing storage. A failed-health reboot, watchdog strategy, and boot-attempt exhaustion are follow-on tests. [RAUC reference](https://rauc.readthedocs.io/en/latest/reference.html) · [RAUC worked examples](https://rauc.readthedocs.io/en/latest/examples.html)

## Existing tooling

- RAUC already ships a QEMU runner for exercising its own code in a VM. Its documented simulated target supports install and status inspection and the target setup in the helper skips real slot-switch reboots. RAUC separately documents an x86 QEMU/GRUB A/B system example. This project's intended workflow is an ARM64 Apple Silicon reference device with an end-to-end install, a phase-aware interruption, and observable recovery. The smoke test establishes the VM and serial foundation for that workflow. [RAUC contributing guide](https://rauc.readthedocs.io/en/latest/contributing.html) · [RAUC QEMU test runner](https://github.com/rauc/rauc/blob/master/qemu-test) · [RAUC worked examples](https://rauc.readthedocs.io/en/latest/examples.html)
- Mender offers a separate updater with QEMU-based evaluation and Yocto integrations. It is relevant if a team already ships Mender Artifacts. This project will first design its guest and fault workflow around RAUC's bundle and bootloader interfaces. [Mender evaluation guide](https://docs.mender.io/get-started/preparation) · [Mender Yocto demo build](https://docs.mender.io/operating-system-updates-yocto-project/build-for-demo)

## License scope

The repository's Python and shell code use MIT. The host starts QEMU as a separate process. The guest uses kernel and userspace files extracted from the official Alpine ISO. QEMU, Linux, BusyBox, and other Alpine packages retain their upstream terms. RAUC is a separately licensed LGPL component considered for the next milestone. The repository ships no upstream binaries. If future releases distribute guest images, retain the relevant package notices and satisfy the source obligations for the components in the exact build. Buildroot's legal-info output is a starting point for that review. [QEMU license](https://github.com/qemu/qemu/blob/master/COPYING) · [Linux license](https://github.com/torvalds/linux/blob/master/COPYING) · [BusyBox license](https://busybox.net/license.html) · [RAUC license](https://github.com/rauc/rauc) · [Buildroot manual](https://buildroot.org/downloads/manual/manual.pdf)
