# Porting & Contribution Guide

This project currently supports **original Canon EOS R5 firmware `2.2.1` only**. Other EOS R5 firmware versions and other camera models (EOS R5 C, EOS R5 Mark II, EOS R6, EOS R6 Mark II, EOS R6 Mark III) are **unsupported** and require independent, target-specific ports.

> [!IMPORTANT]
> **Read-Only Recon First — Never Cross-Flash**
> Never invite users to test or cross-flash an EOS R5 `2.2.1` binary onto another camera model or firmware version, and never port addresses by guessing offsets from another ROM.

> [!NOTE]
> **Volunteer reports.** Owners of other cameras can choose their camera in R Mod Assistant's [test mode](gui.md#testing-on-another-camera), agree to test, and send a short report (no ROM, no ROM hash, no personal details) to the maintainer's report service ([`services/reports`](../services/reports/README.md)). Those reports show which cameras are waiting; they are not port evidence by themselves.

---

## 1. Required Target-Specific Evidence for a New Port

A valid port to a new firmware version or model (such as an R6-family camera) must provide independently verified, target-specific evidence for every layer below:

1. **ROM Provenance & Immutable Code Fingerprints**:
   - Acquired read-only ROM dump provenance (text digests / sanitized bounds only — never upload ROM or `.FIR` binaries).
   - Target-specific `FW_MAIN_START` additive word-sum guard (`FW_SIGNATURE` over `FW_SIGNATURE_WORDS`) and exact startup instruction bytes at every patch offset (`M['patches']`), allowing per-camera settings variance outside immutable code without bypassing code validation.
2. **Handoff, `UserPool`, Stack, and Cache Coherency**:
   - Verified `FW_AUTOEXEC_BASE` staging address, `FW_SECONDARY_SLOT` multi-core hold mailbox, and `FW_RESIDENT_BASE` / `FW_USER_START` / `FW_USER_LENGTH` / `FW_OBJECTS_START` / `FW_MINIMUM_USER_LEFT` pool bounds.
   - Verified `FW_CAMIF_FIXUP`, `FW_CAMIF_STATUS`, `FW_INIT_FACTORY`, `FW_CANON_INIT`, `FW_CACHE_CLEAN`, `FW_CACHE_INVALIDATE`, and `FW_BZERO` Thumb entry points and calling conventions.
   - Preserved Canon init-task stack for scheduling calls (`witness` / `audio_attempt` / `observer_start` / `sound_boot_start_worker`), limiting the private stack to early `CamIF` polling.
3. **Stock Audio Descriptors & Readiness Slots**:
   - Verified `SE_BeepStart` (`AUDIO_BEEP_START`), `AUDIO_STATE_QUERY`, `sleep_ms`, 64-byte descriptor layout (`OutSel`), 32-byte DMA alignment, and read-only readiness slots (`AUDIO_SINGLETON_SLOT`, `AudioCtrl`, `AudioIC`, output context, ICU cache kind/init, and `VAIF`/`AK` parameter slots).
4. **Release Counter & Positive-Delta Semantics**:
   - Verified `OBSERVER_COUNTER_CONTEXT_SLOT` + `counter_field_offset` from target disassembly.
   - Strict separation between **baseline initialization** and **capture advance**: initial reads, null/unobserved contexts, context-pointer changes, and counter resets (`val < baseline_val`) must **only** re-seed the baseline and must never trigger audio.
5. **Owned Raw Task IDs, Preemption Flags, and Cleanup**:
   - Verified non-asserting `create_task` / `start_task` / `delete_task` cores and failure sentinels (`raw_id == -1` failure check vs valid high-bit opaque `u32` handles).
   - Separate per-call `*_return_observed` flags so worker preemption inside `start_task` cannot be misread as an observed `-1` return.
   - Cleanup (`delete_task`) restricted strictly to failed `start_task` on a newly owned task; fault latching and non-blocking callback isolation (no audio submission, waiting, or FIO inside property-observer callbacks).
6. **State Cleanup & Busy Policy**:
   - Resetting shared audio observation state (`audio_state` words) on every playback attempt so startup state never leaks into shutter attempts.
   - Explicit busy/coalesced drop policy without queued delayed playback.

---

## 2. Contribution Boundaries

- **Do not upload** Canon ROM dumps, `.FIR` updates, private/copyrighted audio clips (such as Windows XP or Mambo), personal photos (`.CR3` / `.JPG`), or raw SD card images.
- **Allowed in issues and PRs**: Source changes, host unit tests (running without private lab paths or copyrighted assets), sanitized memory bounds, and text SHA-256 digests (`build.json` / `source_manifest_sha256` / ROM digest text).
- **No automatic binary releases**: Do not add CI workflows that build or publish `autoexec.bin` releases or embed Canon bytes.
- **No compatibility promises**: Filing a port request does not promise that a model or firmware version is compatible or will be supported.

---

## 3. Opening the App's Camera Steps to Other Cameras

R Mod Assistant's *Copy camera firmware* (`ROM`) and *Enable card startup* (`BOOTDISK`) steps each have a switch in `OTHER_CAMERA_READY` (`tools/gui/wizard.py`). Both switches are currently open in test mode behind the honest consent warning and a **Skip this step** button, with the following safeguards and limits:

1. **Address-free Canon Basic scripts (`tools/cardprep/cbasic.py`):** All three scripts call only Canon's named event procedures (`SaveAllRomImageToFile()`, `EnableBootDisk()`, `DisableBootDisk()`) with no hardcoded R5 addresses or raw memory pokes. `DUMP_SCRIPT` makes no flash/NVRAM write calls. On an untested camera, exact camera-side behavior (whether the procedure is registered, what filenames/sizes it writes, whether `EnableBootDisk()` touches only one flag, and whether `DisableBootDisk()` exists or works) remains **hardware-untested** until observed on that model/firmware.
2. **Unchecked firmware copies in test mode:** In test mode, returned `gang1NN.bin` dumps and picked files between `1 MiB` and `256 MiB` are accepted and saved privately with SHA-256 readback, marked **not checked** (`verified: False`), and `extend.m` / `script.req` are removed from the card. `tools/build.py` and `AssistantState.blockers()` remain strictly EOS R5 `2.2.1`-only and always refuse unchecked copies.
3. **No R5 fixed BootInfo reads on other cameras:** `cbasic.inspect_bootinfo()` (which checks R5 `2.2.1` fingerprints and `BOOTINFO_OFFSET + 0x04` at `0x3FF8004`) is never called in test mode. Instead, `cbasic.inspect_untested_dump()` saves the returned copy, removes the script files, optionally byte-compares against Step 2's copy, and records state `unverified` (reported as `unknown` in the report).
4. **No cross-model builds:** Turning BootDisk on adds no mods until an independent port exists for that camera model and firmware version. Never build or run an R5 `2.2.1` `autoexec.bin` on another camera.
