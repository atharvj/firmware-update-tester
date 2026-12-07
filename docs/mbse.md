# System model and requirements verification

The [SysML v2 model](../model/firmware-update.sysml) describes the controller, ARM64 QEMU guest, RAUC, U-Boot, writable boot environment, A/B roots, persistent data, and the C boot health check with an optional SocketCAN peer and virtual bus. Its state machine follows the reference A-to-B update through rejection, interruption, confirmed boot, retry, and fallback. Requirements have stable `FUT-NNN` identifiers and acceptance criteria. The `satisfy` and `verify` relationships connect them to components and verification cases.

![Model-generated interconnection diagram of the update bench](mbse-architecture.png)

## Run the checks

```sh
./scripts/fetch-sysml.sh
./firmware-test model check
./firmware-test model diagram --view lifecycle > lifecycle.mmd
./firmware-test prepare
./firmware-test run --all --discard-disks --output .work/requirements-run
./firmware-test verify .work/requirements-run/report.json
./firmware-test verify .work/requirements-run/report.json --format html > requirements.html
```

The installer pins the Apache-2.0 [OpenSysML v0.13.0](https://github.com/Open-MBEE/OpenSysML/releases/tag/v0.13.0) executable by SHA-256 for Apple Silicon macOS and x86-64 Linux. Set `FUT_SYSML` to a compatible pinned executable if needed. The diagram uses OpenSysML's interconnection renderer. The validator runs strict SysML v2 checks, then exports the semantic graph. [OpenSysML CLI](https://runtime.opensysml.org/reference/cli/)

The [procedure mapping](../model/verification.json) binds each modeled case to a real scenario and checks fields in its recorded results. For example, `FUT-007` requires both startup-exit and heartbeat-timeout cases, the B attempt sequence 2, 1, 0, and a healthy final boot on A. The gate reports **failed** for a failing trial or conflicting observation, **not run** for a missing scenario, **inconclusive** for missing evidence in an otherwise passing trial, and **uncovered** for an explicitly deferred requirement. An accidental coverage gap, missing requirement, or mismatched model link fails validation. `verify` exits 1 on failed evidence, 2 on incomplete evidence, and 0 when all covered requirements pass. Use `--strict-coverage` to make declared gaps fail the gate as well.

The HTML report includes the model and input report digests, scenario names, trial results, logged observations, and the checks used for each criterion. `FUT-012` checks CAN before confirmation, `FUT-013` checks observed faults and their detection bounds, and `FUT-014` checks boot attempt exhaustion, healthy CAN on A, and DATA preservation. The SysML state machine describes the design. The verdicts come from QEMU runs and recorded checks. The digests identify inputs and do not attest to their origin.

## Recorded verification

The complete Apple Silicon run on December 7, 2026 passed 37 guest trials with zero failures and reported two unsupported scenarios. The hosted Ubuntu run passed 18 guest trials with the released fixtures and reported three unsupported scenarios, including HVF. Both reports show 10 verified requirements and one uncovered watchdog requirement. The Mac DATA fault returned to healthy A after three failed B boots, with 16.565 seconds from the first failed selection through health confirmation. The missing-kernel trial reached A without starting Linux on B and retained B's three attempts. [Mac requirements report](https://github.com/atharvj/firmware-update-tester/releases/download/v0.3.0/requirements.html) · [Mac guest evidence](https://github.com/atharvj/firmware-update-tester/releases/download/v0.3.0/report.json) · [Hosted integration](https://github.com/atharvj/firmware-update-tester/actions/runs/47778315761)

## Failure mode and effects analysis

Severity **S** rates impact before mitigation from 1 (minor) to 5 (loss of service or persistent data). Occurrence **O** ranks assumed exposure for a deployed device from 1 (rare) to 5 (frequent). Detectability **D** rates the chance that existing checks miss the fault from 1 (normally detected) to 5 (no reliable automatic detection). The priority score is S × O × D. These are engineering estimates for review. Forced test outcomes do not measure field failure rates.

| Failure mode | Effect | S/O/D | Score | Mitigation and verification |
| --- | --- | --- | ---: | --- |
| Candidate hangs before userspace | No health-driven reboot. Device can stay unavailable with attempts remaining. | 5/2/5 | 50 | U-Boot records the attempt before handing off. The guest needs a watchdog or independent reset. **FUT-011 uncovered.** |
| Shared DATA device is damaged | Both slots can fail their storage checks. A/B cannot restore shared data. | 5/2/4 | 40 | The health gate detects mount or I/O errors. Recovery from storage damage is outside the reference design. |
| Boot environment becomes unreadable | Slot order or retry budget can be lost. | 5/2/4 | 40 | U-Boot saves counters in NOR. Tests check persistence across normal reboots and interruption, leaving flash corruption untested. |
| Candidate peer stops or sends invalid telemetry | Candidate may start its application but cannot communicate reliably. | 4/3/2 | 24 | The optional gate requires four fresh and consecutive healthy messages. **FUT-012/013/014** exercise valid traffic and single-slot faults over Linux vcan. |
| Shared CAN infrastructure is unavailable | Neither slot can confirm health. Rollback may leave the device unavailable. | 4/2/2 | 16 | Timeouts detect missing traffic. They cannot diagnose whether the bus or peer failed. The suite leaves shared-bus recovery unverified. |
| Candidate application exits or stops replying | Userspace boots but cannot provide the service. | 4/3/2 | 24 | Health gate withholds confirmation and requests reset. **FUT-007** covers both errors and exhaustion. |
| QEMU stops during inactive-slot write | Candidate image is incomplete. | 4/2/2 | 16 | RAUC activates the candidate only after installation; A remains usable. **FUT-004/005** cover pre-write, partial-write, and post-activation cuts. |
| Only the candidate omits or breaks DATA setup | Candidate cannot serve data and might otherwise confirm. | 4/2/2 | 16 | **FUT-009** disables only B's mount script after installation. All three B boots fail health, and A returns with the DATA marker intact. |
| B's kernel is missing | U-Boot cannot hand off to B. | 4/2/2 | 16 | **FUT-010** disables the kernel on B. U-Boot loads A in the same boot. It leaves B's counter unchanged, so future boots can retry the missing file. |
| Bundle has an untrusted signer | A release from the wrong source could be installed. | 5/2/1 | 10 | RAUC rejects the certificate and leaves B and boot state unchanged. **FUT-002**. |
| Verity-protected bundle bytes are damaged | Invalid data could make B unbootable. | 4/2/1 | 8 | dm-verity rejects altered data under a valid signature. No B writes are observed in **FUT-003**. |

The DATA and missing-kernel cases modify only the candidate root on a disposable guest disk. A missing DATA mount on B and failure of the shared DATA device have different effects. The new tests cover the former. The model and test suite cover virtual firmware and do not establish flash durability or hardware power-loss behavior.
