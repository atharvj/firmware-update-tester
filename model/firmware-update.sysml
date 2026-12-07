package FirmwareUpdate {
    private import ScalarValues::*;
    private import Views::*;

    port def Serial;
    port def BlockDevice;
    port def BootState;
    port def LocalSocket;
    port def CanFrames;

    part bench {
        part controller {
            doc /* Python drives QEMU and checks serial, disk digests and Linux boot identity. */
            port console: Serial;
        }
        part updateMedia {
            doc /* Read-only ext4 holds signed RAUC verity bundles, including negative fixtures. */
            port bundle: BlockDevice;
        }
        part qemu {
            doc /* ARM64 virt guest with no network interface and disposable disk and flash copies. */
            port serial: ~Serial;
            part installer {
                doc /* RAUC authenticates the manifest and reads dm-verity data before activating the inactive slot. */
                port bundle: ~BlockDevice;
                port inactiveRoot: BlockDevice;
                port activation: BootState;
            }
            part bootloader {
                doc /* U-Boot selects a slot, loads its kernel, records an attempt and passes the PARTUUID to Linux. */
                port policy: BootState;
                port rootA: BlockDevice;
                port rootB: BlockDevice;
            }
            part flash {
                doc /* Emulated NOR holds BOOT_ORDER and the remaining attempt counters across restarts. */
                port linux: ~BootState;
                port firmware: ~BootState;
                port confirmation: ~BootState;
            }
            part slotA {
                doc /* ROOT_A on /dev/vda2 holds the known-good Linux 1.0.0 kernel and root filesystem. */
                port boot: ~BlockDevice;
            }
            part slotB {
                doc /* ROOT_B on /dev/vda3 receives the candidate kernel and root filesystem. */
                port boot: ~BlockDevice;
                port update: ~BlockDevice;
            }
            part persistentData {
                doc /* DATA on /dev/vda4 is shared across boots, separate from the A/B root filesystems. */
                port filesystem: ~BlockDevice;
            }
            part healthService {
                doc /* The C service checks identity, storage and a live application reply before RAUC mark-good. */
                port storage: BlockDevice;
                port appProbe: LocalSocket;
                port canInput: ~CanFrames;
                port confirm: BootState;
            }
            part application {
                doc /* The C test application answers a fresh challenge over a local Unix socket. */
                port heartbeat: ~LocalSocket;
            }
            part virtualCan {
                doc /* Linux vcan0 carries classical CAN datagrams within the guest via SocketCAN. */
                port publisher: ~CanFrames;
                port subscriber: CanFrames;
            }
            part telemetryPeer {
                doc /* The C peer publishes periodic sensor data, sequence and explicit health status. */
                port messages: CanFrames;
            }
            connection canTransmit connect telemetryPeer.messages to virtualCan.publisher;
            connection canReceive connect virtualCan.subscriber to healthService.canInput;
            connection activateSlot connect installer.activation to flash.linux;
            connection selectSlot connect bootloader.policy to flash.firmware;
            connection loadA connect bootloader.rootA to slotA.boot;
            connection loadB connect bootloader.rootB to slotB.boot;
            connection installB connect installer.inactiveRoot to slotB.update;
            connection checkData connect healthService.storage to persistentData.filesystem;
            connection heartbeat connect healthService.appProbe to application.heartbeat;
            connection confirmBoot connect healthService.confirm to flash.confirmation;
        }
        connection hostConsole connect controller.console to qemu.serial;
        connection bundleInput connect updateMedia.bundle to qemu.installer.bundle;
    }

    item def StartInstall;
    item def TrustAccepted;
    item def StartWrite;
    item def BundleRejected;
    item def WriteInterrupted;
    item def InstallCommitted;
    item def StartCandidate;
    item def BootConfirmed;
    item def HealthRejected;
    item def CanRequired;
    item def CanRejected;
    item def AttemptsRemain;
    item def AttemptsExhausted;
    item def KernelUnavailable;
    item def RecoverA;
    item def CandidateHung;
    item def ExternalReset;

    state def UpdateLifecycle {
        doc /* Reference upgrade from A to B. Events describe observed boundaries, not a guest simulator. */
        entry; then healthyA;
        state healthyA;
        state checkingBundle;
        state preWrite;
        state writingB;
        state rejected;
        state interrupted;
        state bPending;
        state checkingB;
        state checkingCan;
        state healthyB;
        state retryingB;
        state fallingBack;
        state awaitingReset;

        transition request first healthyA accept StartInstall then checkingBundle;
        transition acceptSignature first checkingBundle accept TrustAccepted then preWrite;
        transition rejectSignature first checkingBundle accept BundleRejected then rejected;
        transition rejectData first preWrite accept BundleRejected then rejected;
        transition keepAAfterRejection first rejected accept RecoverA then healthyA;
        transition cutBeforeWrite first preWrite accept WriteInterrupted then interrupted;
        transition startWriting first preWrite accept StartWrite then writingB;
        transition cutVirtualMachine first writingB accept WriteInterrupted then interrupted;
        transition restartAfterCut first interrupted accept RecoverA then healthyA;
        transition activate first writingB accept InstallCommitted then bPending;
        transition restartCommitted first bPending accept WriteInterrupted then bPending;
        transition selectB first bPending accept StartCandidate then checkingB;
        transition missingKernel first bPending accept KernelUnavailable then fallingBack;
        transition markGood first checkingB accept BootConfirmed then healthyB;
        transition checkCan first checkingB accept CanRequired then checkingCan;
        transition confirmCan first checkingCan accept BootConfirmed then healthyB;
        transition rejectCan first checkingCan accept CanRejected then retryingB;
        transition badHealth first checkingB accept HealthRejected then retryingB;
        transition retry first retryingB accept AttemptsRemain then checkingB;
        transition exhaust first retryingB accept AttemptsExhausted then fallingBack;
        transition mountA first fallingBack accept RecoverA then healthyA;
        transition noUserspace first checkingB accept CandidateHung then awaitingReset;
        transition resumeAfterReset first awaitingReset accept ExternalReset then retryingB;
    }

    requirement <'FUT-001'> trustedActivation {
        doc /* A signed compatible update shall change the digest of inactive B, set boot order B A and boot Linux 2.0.0 from vda3. */
        attribute candidatePartition: Integer;
        require constraint { candidatePartition == 3 }
    }
    requirement <'FUT-002'> untrustedSigner {
        doc /* The untrusted signer shall be rejected with a certificate diagnostic, with equal before and after B digests and boot environments. */
        attribute installAccepted: Boolean;
        require constraint { installAccepted == false }
    }
    requirement <'FUT-003'> corruptPayload {
        doc /* With a valid signature and modified verity data, RAUC shall report corruption, preserve B's digest and return to healthy A. */
        attribute installAccepted: Boolean;
        require constraint { installAccepted == false }
    }
    requirement <'FUT-004'> incompleteWrite {
        doc /* A QEMU cut before writing or in the early or late write window shall boot healthy A, preserve its data marker and leave B without a complete update. */
        attribute completeUpdate: Boolean;
        require constraint { completeUpdate == false }
    }
    requirement <'FUT-005'> committedUpdate {
        doc /* After successful activation, a QEMU cut before reboot shall leave B matching the entire signed root filesystem and boot healthy 2.0.0 from B. */
        attribute observedPartition: Integer;
        require constraint { observedPartition == 3 }
    }
    requirement <'FUT-006'> healthyConfirmation {
        doc /* Each of three successive Linux 2.0.0 boots on B shall pass the application probe and restore B's persistent attempt counter to three. */
        attribute attemptsAfterConfirmation: Integer;
        require constraint { attemptsAfterConfirmation == 3 }
    }
    requirement <'FUT-007'> failedApplication {
        doc /* For a startup exit or heartbeat timeout, B shall record remaining attempts 2, 1 and 0 across three unsuccessful boots and then boot healthy A. */
        attribute unsuccessfulBoots: Integer;
        require constraint { unsuccessfulBoots == 3 }
    }
    requirement <'FUT-008'> dataPersistence {
        doc /* The byte-for-byte data marker on vda4 shall survive a healthy upgrade, application failure, heartbeat timeout and both injected boot faults. */
        attribute markerPreserved: Boolean;
        require constraint { markerPreserved == true }
    }
    requirement <'FUT-009'> unavailableData {
        doc /* If only B cannot mount shared DATA, all three B health checks shall report data-mount failure and withhold confirmation. Linux shall then return to healthy A. */
        attribute unsuccessfulBoots: Integer;
        require constraint { unsuccessfulBoots == 3 }
    }
    requirement <'FUT-010'> unavailableKernel {
        doc /* If B lacks its kernel, U-Boot shall report a failed load and select healthy A in the same boot without decrementing B's attempt counter. */
        attribute candidateAttempts: Integer;
        require constraint { candidateAttempts == 3 }
    }
    requirement <'FUT-011'> autonomousReset {
        doc /* A candidate that hangs before Linux userspace shall be reset without controller intervention within 60 seconds so its boot budget can progress. This watchdog requirement is deferred. */
        attribute resetDelaySeconds: Real;
        require constraint { resetDelaySeconds <= 60.0 }
    }

    requirement <'FUT-012'> validCanConfirmation {
        doc /* With CAN enabled, each confirmed candidate boot shall accept four fresh, consecutive healthy frames including sequence wrap. */
        attribute healthyFrames: Integer;
        require constraint { healthyFrames == 4 }
    }
    requirement <'FUT-013'> rejectCanFault {
        doc /* A silent, delayed, malformed, duplicate, out-of-order or unhealthy peer shall prevent RAUC confirmation within 1700 ms of the gate starting. Unrelated CAN identifiers shall not count. */
        attribute gateDelayMilliseconds: Integer;
        require constraint { gateDelayMilliseconds <= 1700 }
    }
    requirement <'FUT-014'> recoverCanAfterRollback {
        doc /* After three failed CAN gates on B, U-Boot shall select A, which shall verify CAN and application health and preserve DATA. */
        attribute failedBoots: Integer;
        require constraint { failedBoots == 3 }
    }

    satisfy validCanConfirmation by bench.qemu.healthService;
    satisfy validCanConfirmation by bench.qemu.virtualCan;
    satisfy rejectCanFault by bench.qemu.healthService;
    satisfy recoverCanAfterRollback by bench.qemu.bootloader;
    satisfy recoverCanAfterRollback by bench.qemu.healthService;
    satisfy recoverCanAfterRollback by bench.qemu.persistentData;
    satisfy trustedActivation by bench.qemu.installer;
    satisfy trustedActivation by bench.qemu.bootloader;
    satisfy untrustedSigner by bench.qemu.installer;
    satisfy corruptPayload by bench.qemu.installer;
    satisfy incompleteWrite by bench.qemu.installer;
    satisfy incompleteWrite by bench.qemu.bootloader;
    satisfy committedUpdate by bench.qemu.flash;
    satisfy committedUpdate by bench.qemu.bootloader;
    satisfy healthyConfirmation by bench.qemu.healthService;
    satisfy failedApplication by bench.qemu.healthService;
    satisfy failedApplication by bench.qemu.bootloader;
    satisfy dataPersistence by bench.qemu.persistentData;
    satisfy unavailableData by bench.qemu.healthService;
    satisfy unavailableData by bench.qemu.bootloader;
    satisfy unavailableKernel by bench.qemu.bootloader;

    verification SignedInstall {
        subject tested;
        objective { verify trustedActivation; verify untrustedSigner; }
    }
    verification VerityRejection {
        subject tested;
        objective { verify corruptPayload; }
    }
    verification PreWriteInterruption {
        subject tested;
        objective { verify incompleteWrite; }
    }
    verification EarlyWriteInterruption {
        subject tested;
        objective { verify incompleteWrite; }
    }
    verification LateWriteInterruption {
        subject tested;
        objective { verify incompleteWrite; }
    }
    verification CommittedInterruption {
        subject tested;
        objective { verify committedUpdate; }
    }
    verification HealthyUpgrade {
        subject tested;
        objective { verify healthyConfirmation; verify dataPersistence; }
    }
    verification StartupFailure {
        subject tested;
        objective { verify failedApplication; verify dataPersistence; }
    }
    verification HeartbeatTimeout {
        subject tested;
        objective { verify failedApplication; verify dataPersistence; }
    }
    verification MissingDataMount {
        subject tested;
        objective { verify unavailableData; verify dataPersistence; }
    }
    verification MissingKernel {
        subject tested;
        objective { verify unavailableKernel; verify dataPersistence; }
    }

    verification CanHealthy {
        subject tested;
        objective { verify validCanConfirmation; }
    }
    verification CanMissing {
        subject tested;
        objective { verify rejectCanFault; verify recoverCanAfterRollback; }
    }
    verification CanInvalid {
        subject tested;
        objective { verify rejectCanFault; verify recoverCanAfterRollback; }
    }
    verification CanDuplicate {
        subject tested;
        objective { verify rejectCanFault; verify recoverCanAfterRollback; }
    }
    verification CanOutOfOrder {
        subject tested;
        objective { verify rejectCanFault; verify recoverCanAfterRollback; }
    }
    verification CanDelayed {
        subject tested;
        objective { verify rejectCanFault; verify recoverCanAfterRollback; }
    }
    verification CanUnhealthy {
        subject tested;
        objective { verify rejectCanFault; verify recoverCanAfterRollback; }
    }
    verification CanOtherId {
        subject tested;
        objective { verify rejectCanFault; verify recoverCanAfterRollback; }
    }
    verification CanShortFrame {
        subject tested;
        objective { verify rejectCanFault; verify recoverCanAfterRollback; }
    }

    view architecture {
        expose bench;
        render asInterconnectionDiagram;
    }
    view lifecycle : StandardViewDefinitions::StateTransitionView {
        expose UpdateLifecycle;
    }
}
