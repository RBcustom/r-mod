# R Mod Assistant (prototype)

> [!WARNING]
> **Prototype.** This is [issue #16](https://github.com/WhiteAvocad0/r-mod/issues/16): a step-by-step setup wizard. It builds `autoexec.bin` on your computer and can write the two boot markers onto a card you formatted in the camera (macOS only; the exFAT path was verified on the owner's Mac and camera, FAT32 is untested). Then it copies `autoexec.bin` to the card. It runs the same builder and checks as the [command line](usage.md#4-build-offline). Every build is a public repackaged build and is **hardware-untested**. Follow the steps in the Assistant. The Help menu includes the guides for reference. You use this at your own risk.

R Mod Assistant is a desktop window that guides an owner of an original Canon EOS R5 on firmware `2.2.1` through everything, one step at a time, without a terminal. Owners of any other EOS R camera (or an R5 on other firmware) can use it to [help test](#testing-on-another-camera): the mods are built for the R5 `2.2.1` only. In steps 2 and 3 it can prepare a `<= 32 GB` FAT32 SDHC Canon Basic card for you to run in the camera to make a read-only ROM dump or enable/disable BootDisk, and verify the returned files by readback (macOS gets one-click raw `SCRIPT` boot-sector marking through `authopen`; other systems can stage `extend.m` and `script.req` onto a card that already carries `SCRIPT` at `0x1F0`). On a Mac the assistant can also make a camera-formatted SD card bootable for `autoexec.bin` ([step 6](#step-6-get-your-card-ready)); elsewhere you need an already bootable card.

Choose **English**, **简体中文** or **Español** from the language menu in the upper-right corner. The assistant switches immediately, keeps your place, and remembers the language the next time you open it.

## Download the app

There is a ready-made, **unsigned** app for macOS and Windows on the repository's [Releases](https://github.com/WhiteAvocad0/r-mod/releases) page (prereleases tagged `app-v<version>`). It is an untested prototype like the rest of the assistant. On Linux, [launch it from source](#launch).

| Computer | Download |
|---|---|
| Mac with Apple Silicon | `R-Mod-Assistant-<version>-macos-arm64.dmg` |
| Intel Mac | `R-Mod-Assistant-<version>-macos-x86_64.dmg` |
| Windows 10 or 11 (64-bit, x64) | `R-Mod-Assistant-<version>-windows-x64.zip` |

`SHA256SUMS.txt` on the same page lists each file's SHA-256.

Packages built from version 0.2.0 include xPack GNU Arm Embedded GCC 15.2.1-1.1, unmodified (see [Licences and source code](#licences-and-source-code)). The build step checks it automatically and works offline. Versions 0.1.x and [source checkouts](#launch) require a separately installed compiler. Supply your own camera’s ROM dump for every version.

### macOS

1. Open the `.dmg` and drag **R Mod Assistant** onto **Applications**.
2. Open it from Applications. Because the app isn't signed with an Apple Developer ID or notarized, macOS first says it can't verify the app:
   - **macOS 15 or later:** click **Done**, open **System Settings > Privacy & Security**, scroll to the message about R Mod Assistant and click **Open Anyway**, then confirm.
   - **macOS 14 or earlier:** Control-click (or right-click) the app, choose **Open**, then **Open** again.

   You only do this once per version. Advanced: `xattr -dr com.apple.quarantine "/Applications/R Mod Assistant.app"` removes the download mark instead; only do that for a `.dmg` you downloaded from this repository.
3. macOS may ask for access to the removable volume when you choose your SD card.

### Windows

1. Right-click the `.zip` and choose **Extract All...**, for example into your Documents folder. Run the app from the extracted **R Mod Assistant** folder, not from inside the zip, and keep its `_internal` folder next to `R Mod Assistant.exe`.
2. Open **R Mod Assistant.exe**. Because the app isn't signed with a code-signing certificate, Microsoft Defender SmartScreen may say *Windows protected your PC*: click **More info**, then **Run anyway**. Windows remembers this for that copy of the app.
3. Leave the extracted app folder together. It contains the compiler and the files GCC uses to build your mod.
4. **Card preparation is macOS only.** Writing a card's boot markers ([step 6](#step-6-get-your-card-ready)) and the one-click Canon Basic cards in steps 2 and 3 are offered on a Mac only. On Windows, prepare the card on a Mac first, choose *My card is already ready* in step 6, then put the mod on that card in [part 2 of step 6](#part-2-put-the-mod-on-the-card).

The Windows app has been checked by its CI self-test on GitHub's `windows-latest` runner, and on one Windows 11 PC (15 December 2026), where it was built, passed the same self-test and its window was timed and resized. A real build with a ROM and the copy to a card haven't been tried on Windows.

### Licences and source code

The included compiler is **xPack GNU Arm Embedded GCC 15.2.1-1.1** (GCC 15.2.1, Binutils 2.45, Newlib 4.5.0, GDB 16.3), which xPack builds from Arm GNU Toolchain 15.2.Rel1 sources. It is **unmodified**: every file of xPack's official archive for your computer is included byte for byte, and the app adds only licence notices. The packager checks this for every package.

- **Licences.** GCC, Binutils and GDB are licensed under the GNU GPL version 3 or later. GCC's runtime libraries carry the GCC Runtime Library Exception, and Newlib and newlib-nano have their own licences. Each component's licence texts are in the `Licenses/GNU Arm toolchain` folder of the `.dmg` or `.zip`, and inside the app in `arm-toolchain/distro-info` (`licenses` from xPack, `R5-notices` from this project). `THIRD-PARTY-NOTICE.txt` there names the toolchain, version, the exact archive and its SHA-256.
- **Source code.** Each release page that offers a package with the compiler also offers its complete source code:
  - `arm-gnu-toolchain-src-snapshot-15.2.rel1.tar.xz`, Arm's source package for 15.2.Rel1 (about 342 MiB, SHA-256 `06f4e5792b566a771c300ac6f46c3422e23e34f4e3a5d44a8cb5594ead6fb82e`, the value Arm publishes). It holds GCC, Newlib, Binutils and GDB.
  - `xpack-15.2.1-1.1-corresponding-source.tar` (about 519 MiB, SHA-256 `1c1183fe067b958296aed1aa12365e10721bc64e6bb201adead7863afc91e488`). It holds xPack's build scripts and patches and every other component's source, with a `MANIFEST.tsv`, and is also kept on the [`toolchain-src-xpack-15.2.1-1.1`](https://github.com/WhiteAvocad0/r-mod/releases/tag/toolchain-src-xpack-15.2.1-1.1) release.

  See [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md#source-code-of-the-bundled-toolchain).
- **Microsoft files (Windows).** The Windows package includes `vcruntime140.dll` and `vcruntime140_1.dll`, Microsoft Visual C++ redistributable files distributed under the Visual Studio redistribution terms. A notice is in `Licenses/GNU Arm toolchain`.

### What is different from running it from source

- New build folders go to `R5-builds` in your home folder (`~/R5-builds` on macOS, `%USERPROFILE%\R5-builds` on Windows), because the app's own folder isn't meant to change. Saved progress is the same `~/.r5-build-assistant/wizard.json`, so the app and a checkout share it.
- The app carries this repository's tracked files from the tagged commit byte for byte (`Read me first.txt` and, on macOS, `R5SourceCommit` in `Contents/Info.plist` name the commit), plus Python, Tcl/Tk and the host-specific compiler. It runs the same builder and checks, so a build from the app has the same source manifest as a command-line build of that commit.
- On Windows, the programs the app starts (GCC, PowerShell, the builder) run without a console window.

### Building the app yourself

Each package is built by the `desktop-app` GitHub Actions workflow, which also starts the built app with `--self-test` (it opens the wizard, checks the bundled compiler, compiles and links a small test program without camera firmware, and checks the builder entry point; on Windows it runs from the unzipped folder). To build it yourself on a Mac or a Windows PC, use a Python `3.11` or newer with Tkinter (python.org) and a clean checkout:

```sh
python3 -m pip install -r packaging/requirements.txt
python3 packaging/build_app.py --self-test
```

The packager fetches the pinned xPack archive for the target machine and checks its SHA-256. After building the app it checks that every file of that archive is still in the app unchanged. To build with an existing archive, pass `--toolchain-archive FILE`. Users of the packaged app can build their mod offline.

It writes the app under `build/desktop-app/dist/` and `build/desktop-app/R-Mod-Assistant-<version>-<macos|windows>-<arch>.<dmg|zip>`. The version is `VERSION` in [`tools/gui/bundle.py`](../tools/gui/bundle.py).

## Launch

```sh
python3 tools/gui/app.py
```

It needs **Python 3.11 or newer with Tkinter**. No other installs are needed, and it runs on macOS (Intel and Apple Silicon), Windows and Linux.

- **macOS and Windows:** the installers from <https://www.python.org/downloads/> include Tkinter.
- **Homebrew Python on macOS** has no Tkinter until you install the matching `python-tk` formula, for example `brew install python-tk@3.13`.
- **Linux:** install your distribution's `python3-tk` package.

If Tkinter is missing, the assistant prints these hints and exits. The command-line builder works without Tkinter.

## What it does

*Screenshot, described:* the app opens on a welcome screen with two choices, **Set up for the first time** (or **Continue setup**, with the step you stopped at) and **Update my card** (once steps 1 to 3 are done), and a short "What you'll need" list.

The setup window has a light sidebar on the left: the app's mark and name, a *Prototype* caption, "Step N of 8" with a thin progress line, and the eight steps in five groups (*Get started*, *One-time camera setup*, *Make your mod*, *Put it on your camera*, *Help other owners*). The current step is a white row with a filled ink number; a finished step shows a tick, a later step an outlined number, and a locked step is greyed out. Steps where you take the card to the camera (2, 3 and 7) carry a vermilion dot and **Camera visit**, and the step's own heading repeats it. At the bottom of the sidebar are **Get your screenshots** (the [Screenshots](#screenshots) tool), the link to switch paths (**Update my card instead** or **Show all steps**) and the note *Progress saves automatically.* The top bar names the part of the setup you are in, with **Language** and **Help** on the right. The current step fills the middle, with short side notes and **Technical details** in a narrow column on its right (below the step in a narrow window). At the bottom are **Back**, a short note saying what is still needed, and **Continue** (**Finish** on the last step).

The window uses the system font (SF Pro on macOS, Segoe UI on Windows, Cantarell, Ubuntu or DejaVu Sans on Linux) on a warm off-white background, with near-black text and buttons, lists with hairline dividers instead of boxed cards, and ink checkboxes with a white tick. One vermilion colour marks progress, camera visits, cautions and keyboard focus; nothing else is coloured. On macOS, Windows and GNOME it starts in the desktop's light or dark appearance; set `R5_ASSISTANT_APPEARANCE=light` or `dark` to choose one yourself. The fonts, colours and spacing are defined in [`tools/gui/theme.py`](../tools/gui/theme.py).

Each step opens on the current task. Additional instructions, equipment lists and technical details expand in place. The two camera workflows keep the computer, camera and returned-card actions on separate screens.

**Continue** works only when the step's check passes (or the step was skipped); on *Choose your mods*, pressing **Continue** is what confirms your choice. On the last step, *Tell us how it went*, the button reads **Finish**; the report is optional, so **Finish** always works there and then says what to do next. **Back** always works. Clicking a step in the list jumps to it, unless it is locked; clicking a locked step shows, next to **Continue**, what must be finished first.

**Progress is saved** in `~/.r5-build-assistant/wizard.json` after every change, so you can close the window and continue later. On reopening, anything that can be checked again is checked again before it counts: the ROM, the WAV files, the toolchain, and whether the last build still matches its `build.json`. A copy to the card counts only for the same, still-verified build. The file holds paths and your confirmations, never ROM or card data. Progress saved by the earlier nine-step version reopens on the step that took over its work (Build tools on *Build your mod*, Prepare the boot card and Copy on *Get your card ready*).

**Returning owners:** once the one-time steps (1 to 3) are done, the welcome screen and the sidebar offer **Update my card**. The short path is *Choose your mods*, *Build your mod* and *Get your card ready*. The card is got ready again because formatting it in the camera removes its markers; **Get this card ready** writes nothing when they are still there, and **My card is already ready** skips it. **Show all steps** in the sidebar returns to the full setup from any step.

### Step 1. Your camera

Choose your camera from the list (every EOS R model, or *Other EOS R camera*) and type the firmware version shown in the camera's Setup menu; the step shows how to find it. An **EOS R5** with **2.2.1** says *Tested: the mods are built for this camera.* and you can continue. Any other camera or firmware says *Untested on this camera* and opens [test mode](#testing-on-another-camera). **What will I need for setup?** lists the equipment for the full setup.

This is your own statement. The ROM check in step 2 verifies the firmware itself, and only an R5 `2.2.1` copy can be built.

### Step 2. ROM dump (one time)

The wizard calls this step **Copy camera firmware**. It remembers your place if you close the window while the card is in the camera.

1. **At your computer**, back up the photos on your camera-formatted FAT32 SDHC card (32 GB or smaller). Insert it in the Mac’s built-in slot and choose **Find my SD card**. Select the card, then **Prepare this card**. Check the named card before confirming. The Assistant checks the SCRIPT marker and verifies the FAT32 volume before it copies the scripts. If verification stops here, keep the card in the Mac and follow the [verification recovery steps](#card-verification-on-macos). For an existing script-marked card, open **Which SD card can I use?** for the folder staging option.
2. **At your camera**, follow the on-screen checklist. Keep it open until you have returned the card to the computer.
3. **Back at your computer**, choose **Import and check firmware copy** and select the returned card. The Assistant saves a private copy locally and checks it with the builder. **Continue** becomes available after verification.

If you already have the firmware file from your own camera, choose **I already have a firmware copy**. If you already ran the camera step, choose **I’m returning with a card from the camera**. Both routes are available on Windows and Linux too.

### Step 3. Enable BootDisk (one time)

**Enable card startup** explains the persistent BootDisk setting. Read the acknowledgement before preparing a card. Select the small camera-formatted card and confirm the named device. After preparation, follow the camera checklist. Return the card to your computer and choose **Check the returned card**. The Assistant verifies the setting from the returned files.

For an earlier setup, expand **My camera already starts from a card**. Checking an existing firmware copy can verify the setting. Confirming a previous check yourself records an owner confirmation. If step 2 already verified the setting, continue straight to the feature choices.

**Other card options and recovery** contains staging for a script-marked card and the hardware-untested disable operation. The camera-side action always runs in the camera when you use the prepared card.

### Step 4. Choose your mods

*Screenshot, described:* one list with a checkbox per mod, all at the same level: **XPan panorama**, **Screenshot button** (`--screenshot rate`), **Sound when recording starts** with a small menu (Ding, Chirp, Beep), **Sound when recording stops** (Dong), **Shutter count in the menu** (`--shutter-count`) with a small menu (Total, Total + mechanical) and **Custom startup and shutter sounds**. Tick only what you want. Each row says **Tested** or, in vermilion, **Not tested yet**, from the status in [`config/features.json`](../config/features.json); the full test notes are in `BUILD-CONTENTS.txt`. Ticking a start sound begins with the tested choice (Ding); untick and tick it again and it keeps the last one you chose.

The app picks the build from your ticks:

- XPan, with any extras you ticked: `--profile xpan-crop`.
- The screenshot button, recording sounds and shutter count without XPan: `--profile extras`, which leaves out all of the XPan code. That build ran on the developer's R5 on 16 December 2026 ([what was checked](usage.md#extras-without-xpan---profile-extras)).
- Custom sounds: `--profile shutter-feedback`. It is a separate build, so ticking it unticks the other mods and the other way round. Private lab estimates suggest XPan and custom sounds together would exceed the camera's free memory.

Ding was tested on the REC press on a private lab build with XPan. Chirp ran in a private A/B trial with the same trigger, and Beep (the 2 kHz tone) ran on an earlier private build with a different trigger, so both are marked as not tested yet. Dong was tested together with the ding; without a start cue it has not run on hardware. If you untick everything, **Continue** waits until you tick a mod.

With custom sounds ticked, two rows appear for **Startup sound (WAV)** and **Shutter sound (WAV)**, each with **Choose…**. Each WAV is checked by the builder's own WAV admission, which needs 48 kHz mono 16-bit PCM. A check mark then shows its length, for example "WAV accepted: 48 kHz mono 16-bit, 300 ms, 28,800 bytes embedded." An error message gives the reason the WAV was refused. [usage.md](usage.md#3-convert-your-audio-clips) has an `ffmpeg` command to convert clips.

### Step 5. Build your mod

*In your mod* lists what the next build contains, with a **Change** link back to step 4. Choose **Build my mod**. The result says **Your mod is ready** once the file is built and double-checked; the side column then shows the file name, its SHA-256 and the memory left, with **Show the build folder** and **What's in this build**. **Build log** and **Build folder** expand below.

The compiler is checked by itself. In the packaged app the included compiler passes the check and never shows. When running from a source checkout or using an older 0.1.x app, the assistant searches for an existing GNU Arm 15.2.1 toolchain; if none passes, a **Compiler** section appears on this step. Unpack [xPack GNU Arm Embedded GCC 15.2.1-1.1](https://github.com/xpack-dev-tools/arm-none-eabi-gcc-xpack/releases/tag/v15.2.1-1.1) and choose its `bin` folder. The check covers the compiler version and the `arm-none-eabi` target. Experienced users can choose a compatible compiler there too.

How the build works:

- The output folder must be new, so after each build the box shows a fresh folder for the next one; the result box names where the build went. By default it's `build/gui-<profile>[-<cue>][-<stop cue>]-<date>-<time>` inside the repository, which git ignores.
- **Build** runs `python3 tools/build.py ...` with the selected arguments in a separate process. The log shows each step (for example `gcc observer.o`, `ld handoff.elf`). The first line is the exact command, so you can repeat it in a terminal.
- On success, the side column shows `autoexec.bin` and its SHA-256, which the assistant recalculates and checks against `build.json`. It also shows a memory line, for example "Canon memory left after this build: 907,256 bytes (safety floor 524,304; margin 382,952 bytes)." The bar shows the remaining Canon memory as a share of the pool.
- It also writes `BUILD-CONTENTS.txt` in the output folder: a plain-language list of the profile, options and their status, the WAVs used, the image's SHA-256, the memory margin, the `source_manifest_sha256` to quote in test reports, and what the build does *not* include.
- If the builder refuses, a red result box headed "Build refused or failed" shows its last error line.

### Step 6. Get your card ready

**Switch to the card you take photos with now.** If the small card used to copy the firmware is still in the computer, eject it and insert your photo card. This step accepts SDHC and SDXC cards, including SDXC cards larger than 32 GB. It has two parts on one page: first the card gets its boot markers, then the mod goes on it. The side column says that each change can be undone (**Undo the last change**, **Restore from a backup…**) and how formatting affects the card.

#### Part 1. Get the card ready

On a Mac, click **Look for cards** and check the card’s name and capacity before choosing **Get this card ready**. Once it is done, this part shrinks to *This card is ready for the mod.* with **Get another card ready**.


> [!CAUTION]
> **Card preparation is available on macOS with a built-in SD card slot.** The assistant backs up the boot sectors before asking for confirmation. See the [SDXC verification notes](sdxc.md) for test details.

*Screenshot, described:* a numbered *Before you start* list (copy your photos, format only in the camera, use the built-in SD slot). Below it are a **Look for cards** button with a drop-down of the cards found, the chosen card's details (model, size, filesystem, volume name, mount state, device), and a "Not offered:" line naming every other disk with its reason. Then come the **Get this card ready** button, a progress bar while a card operation runs, a "Next:" list, the result headline and a box with its details. **Undo the last change** and **Restore from a backup…** are in the side column.

This step writes the two Canon boot markers (`EOS_DEVELOP`, `BOOTDISK`) so that a camera whose BootDisk setting is already enabled loads `autoexec.bin` from the card. It does not enable BootDisk and never writes the camera. If your card is already prepared, **My card is already ready** skips this part.

1. **Use a card formatted in the camera.** If the card needs formatting, copy your photos and videos to your computer first, then format it in the camera. Formatting erases the card and removes its boot markers. A card that is already camera-formatted can go straight into the reader.
2. **Choose the card.** **Look for cards** lists only cards in an SD card slot (macOS reports the *Secure Digital* protocol). The card must be removable, ejectable, physical media with 512-byte sectors and an MBR with exactly one FAT32 or exFAT partition, writable, and between 2 GB and 2 TiB. The disk macOS runs from, internal disks, disk images, system media, partitions mounted outside `/Volumes` and USB devices are refused with their reason. That includes USB card readers, because macOS can't tell them from other USB drives. An unmounted card is still listed (marked *not mounted*), so a half-written card can be undone.
3. **Get this card ready.** One button does the rest:
   - **Read and back up, automatically.** The assistant checks that it is still the chosen card and unmounts its partition (`diskutil unmount diskNsM`; it never ejects). macOS's authorization window opens for read-only access to the card's whole-disk device, through `authopen` (see below). The assistant reads the 512-byte MBR and the partition's first 24 sectors (12,288 bytes). It checks that the partition start agrees between the MBR, macOS's report and the boot sector itself, the boot sector's own geometry, and the exFAT boot checksums. It saves `mbr.bin`, `boot-area.bin` and `manifest.json` to a new folder, `~/R5-card-backups/<date>-<time>-<microseconds>-<FAT32|exFAT>-<serial>-before-marking/`, and reads them back to compare. A backup folder is never reused (a `-2` suffix avoids any collision) and never deleted by the assistant. The backup path appears in the result details.
   - **Already prepared?** If the markers are already present, the Assistant verifies the volume before reporting **Already prepared: nothing to write**. This check also runs when you reopen the Assistant and choose **Get this card ready** again.
   - **Confirm.** Otherwise one dialog names the card from that read, for example "Prepare EOS_DIGITAL (126.9 GB exFAT SD card)?", with the model, the device, the sectors to write and the backup folder. The card stays unmounted while the dialog is open, so nothing on the Mac can change its boot sectors between the read and the write. **Cancel** mounts it again and reports *Cancelled. Nothing was written.*
   - **Write and verify.** After **OK** the assistant checks that the confirmed read is still the current one and that it is still the same card. macOS's authorization window opens again, this time for read/write access. The assistant writes only if the MBR, the whole 24-sector boot area and the target sectors still hash to the values from the read. Otherwise it reports *refused. Nothing was written*. It writes the sectors in the planned order with a flush after each, and reads back the whole boot area and the MBR. The assistant compares every written byte, checks that the MBR is unchanged and that the boot area validates with the markers present, runs `diskutil verifyVolume diskNsM` and mounts the card again. It records the outcome in `result-<time>.json` in the backup folder.

   On FAT32 one sector is written. `EOS_DEVELOP` replaces the boot-sector volume label field at byte 71 (`0x47`); Finder's volume name, which lives in the root directory, doesn't change. `BOOTDISK` goes at byte 92 (`0x5C`). The backup boot sector is left unchanged, as on the lab card that booted. Disk Utility can report a difference between the primary and backup boot sectors. The Assistant requires the volume check to pass. exFAT uses different offsets: `BOOTDISK` at byte 122 and `EOS_DEVELOP` at byte 130 of both boot regions, plus both checksum sectors. That makes four sectors, 12, 23, 0 and 11: the backup region first, and a region with a currently invalid checksum before the other. Every intermediate state keeps at least one valid exFAT boot region.
4. **Undo or restore.** **Undo the last change** reads the card first, then uses the newest backup taken before its markers were written (`...-before-marking`, never `...-before-restore`) whose MBR and boot-area bytes outside the markers match the card as read, so it can't pick another card's backup or a half-marked state. **Restore from a backup…** uses a backup folder you choose; its files are checked against its manifest. Both work like getting the card ready: read (also from an unmounted, half-written or unmountable card, identified by its disk and partition, not by a mount), an automatic backup of the current state (`...-before-restore`), one confirmation dialog, then write and verify. The card must be the backed-up one: same size, partition, slot and model, the same MBR, and every boot-area byte outside the marker ranges unchanged. The exFAT `VolumeFlags` and `PercentInUse` bytes are exempt and kept as they are now. Each marker range must hold either the original or the prepared bytes.
5. **Report.** The result says *done and verified*, *Already prepared*, *Cancelled. Nothing was written*, *refused. Nothing was written* (for example after the card changed since it was read) or *not written* (for example if the card was removed). Otherwise it says which sectors were written, and which were *possibly written* (a write that was started but not confirmed), what failed, and the backup to undo from. A hanging `diskutil` never loses the report. The card is mounted again in every case, or you're told to reinsert it.

Only one card operation runs at a time. While one runs, or while the confirmation is open, [putting the mod on the card](#part-2-put-the-mod-on-the-card) is blocked, and the other way round.

**What runs, exactly (macOS).** As you: `diskutil info -plist /`, `diskutil list -plist physical` and `diskutil info -plist diskN` / `diskNsM` to find and re-check cards, then `diskutil unmount diskNsM`, `diskutil mount diskNsM` and `diskutil verifyVolume diskNsM`. Every `diskutil` call has a timeout.

Raw access uses macOS's own `authopen`, the method Raspberry Pi Imager uses. **No code runs as root**, and the assistant never sees your password. For each step the assistant starts:

```text
/usr/libexec/authopen -stdoutpipe -o 0 /dev/rdiskN     # read step  (open(2) flags O_RDONLY)
/usr/libexec/authopen -stdoutpipe -o 2 /dev/rdiskN     # write step (open(2) flags O_RDWR)
```

`authopen` asks macOS for the right to open exactly that whole-disk device (`sys.openfile.readonly./dev/rdiskN` or `sys.openfile.readwrite./dev/rdiskN`). macOS shows its own authorization window. `authopen` then opens only that device and passes the open file descriptor back to the assistant over a UNIX socket (`SCM_RIGHTS`); its standard output is one end of a socket pair. The assistant then checks the descriptor:

- it must be a character device whose device number (`st_rdev`) equals that of `/dev/rdiskN` for the card you chose (diskutil identity is re-checked too);
- its access mode must be the one requested.

All reads and writes happen in the assistant's own process on that descriptor, at absolute offsets: the MBR at byte 0 and the boot area at the partition start. The descriptor is always closed at the end of the step. The partition start must agree three ways: the MBR entry's LBA × 512, diskutil's `PartitionMapPartitionOffset`, and the boot sector's own field (exFAT PartitionOffset at byte 64, FAT32 HiddenSectors at byte 28, in sectors). Any disagreement is refused.

Writes keep the rules the earlier root helper enforced:

- only single 512-byte sectors chosen from partition sectors 0, 11, 12 and 23 (the only sectors any plan touches), at most four, written in the planned order;
- and only if the MBR, the whole 24-sector boot area and the target sectors still hash to the values from the planning read.

Each sector is flushed with `F_FULLFSYNC` (falling back to `fsync` where the device doesn't support it). Then the target sectors, the whole boot area and the MBR are read back. A sector whose write was started but not confirmed is reported as *possibly written*. The MBR is only ever read. For the lab's 128 GB exFAT layout the four writes go to partition sectors 12, 23, 0 and 11; for FAT32 it is sector 0.

**What macOS grants.** The right covers only the one device named, for one open. The authorization window is macOS's own and names `authopen`, not this assistant.

**Residual limit.** Malware already running as you could show its own fake password window or change the assistant itself. These checks can't protect against that.

**Windows and Linux:** **Look for cards** lists cards on a best-effort basis (PowerShell `Get-Disk` / `lsblk`), **untested**. Preparing a card is offered on macOS only.

#### Part 2. Put the mod on the card

*Screenshot, described:* a path box with **Choose card folder...**, a report (folder, drive size, whether a `DCIM` folder exists, any existing `autoexec.bin`, plus warnings), a confirmation checkbox that appears only with warnings, and the **Put the mod on the card** button once a card folder is selected. It works once part 1 is done (or skipped). If the card from part 1 is mounted, its folder is chosen and checked for you.

This is only for a card that is **already bootable**. Choose the card's top folder, for example `/Volumes/EOS_DIGITAL` on a Mac, `E:\` on Windows, or the card's mount folder on Linux. Then:

1. The built `autoexec.bin` must still match `build.json` and pass the image-format check.
2. The folder is checked. The copy is **refused** if the folder is the Windows system drive (from `%SystemDrive%`, usually `C:\`) or the Windows folder, a system folder such as `/`, `/usr` or `/Volumes` itself, or your home folder or a folder that contains it. It is also refused if the folder isn't writable, has more than one spelling of `autoexec.bin`, or has an `autoexec.bin` that isn't a regular file. A removable drive root such as `E:\`, `/Volumes/EOS_DIGITAL`, `/media/<you>/<card>` or `/run/media/<you>/<card>` is allowed. The copy **asks for confirmation** if the folder isn't the root of a drive, has no `DCIM` folder, or the drive size is unusual for an SD card (under 2 GB or over 2 TB). The confirmation covers only the warnings you were shown: a new warning found at copy time stops the copy.
3. An existing `autoexec.bin`, found in any upper/lower-case spelling, is copied first to `card-backup/` inside the build folder **on your computer** and read back. If it's already identical to the new build, nothing is written.
4. The new file is written to a temporary `R5GUI-XXXXXXXX.TMP` on the card, read back and compared. It is then renamed to `AUTOEXEC.BIN`, or to the existing file's spelling.
5. The final file is read back and its SHA-256 compared with `build.json`. If they differ, you're told where the backup is and not to use the card.
6. For a build with the **One-press screenshot**, the empty folder `DCIM/R5SHOTS` that the camera writes screenshots into is created inside the card's existing `DCIM` folder. A folder that is already there, and everything in it, is left alone; with no `DCIM` folder nothing is created and you're told to take one photo first (the camera then makes `DCIM`) and create the folder yourself.
7. You're told to eject the card using your operating system (Finder eject, "Safely Remove Hardware", or your file manager).

The copy step **never** formats or partitions a card, never opens a raw disk, never writes boot sectors, and never deletes anything except its own temporary file from the current copy. Temporary files left by an interrupted earlier copy are reported and left alone.

### Step 7. Try it on your camera

*Screenshot, described:* a *First test* checklist with a count ("2 of 6"):
- eject the card from the computer;
- with the camera off, only this card inserted (no CFexpress card, no cables);
- turn the camera on: it should start as usual;
- take a normal photo;
- try your new mods;
- wait for the card light to go out before turning the camera off.

The side column says what to do *If the camera freezes* (take out the battery, then the SD card, and turn the camera on without the card). The step is locked until this build is on the card. **Continue** works once every item is ticked. Never upload your ROM, photos or card images.

### Step 8. Tell us how it went

Four questions with one-click answers (did the steps work, did the camera start normally afterwards, did it freeze, did it show an error) and an optional comment; the step asks you not to include your name, email address or serial number. **What will be sent** shows the whole report in plain words before anything leaves the computer. **Send report** sends it to `reports.rcount.app` and shows its number (for example `RM-7KQ3XM2D`); quote it in an issue if you want it deleted. **Copy report** puts it on the clipboard, and the side column links the public GitHub form for anyone who prefers that.

The report holds your answers, the app version, the computer's system name (for example *macOS 26.2*), the camera model and firmware you chose, which steps finished, the size of your ROM copy and the mods you built. It never holds the ROM, a hash of the ROM (the copy contains per-camera settings, so a hash would single out one camera), photos, serial numbers, file paths, names or email addresses. The service keeps no IP addresses. Its code is in [`services/reports`](../services/reports/README.md).

### Testing on another camera

For a short guide with pictures, see [Test R Mod on your EOS R camera](test-your-camera.md).

Choosing any camera other than an EOS R5 on `2.2.1` opens test mode and shows *Untested on your camera*:

- There are no mods for your camera yet, so the camera steps add nothing to it.
- Nobody has tried these steps on your camera. What happens is unknown.
- The firmware-copy card calls Canon's `SaveAllRomImageToFile()` to read the camera's firmware onto the SD card without writing inside the camera; on an unknown camera it may do nothing, save a different file, or fail.
- The card-startup card calls Canon's `EnableBootDisk()` and `SaveAllRomImageToFile()` to write the permanent BootDisk setting inside the camera and save firmware to the card; on an unknown camera its effect is unverified and turning it off hasn't been tested.
- The camera may freeze. Take out the battery, then the SD card, to recover.
- Card startup is a permanent change inside the camera. Turning it off again hasn't been tested.
- A repair by Canon can't be ruled out.
- You can skip these steps and still send a report.
- R Mod isn't made or supported by Canon. Whether to test is your choice.

Ticking **I understand, and I want to test on my camera.** enables **Continue**; choosing another camera or firmware asks again. The path is then five steps: *Your camera*, *Copy camera firmware*, *Enable card startup*, *Choose your mods* (every mod is listed as *Not built for your camera yet*, and none can be ticked) and *Tell us how it went*. There is no build, card or **Update my card** path, because the builder accepts only a verified R5 `2.2.1` ROM: each camera needs its own version of the mods.

Both one-time camera steps are open in test mode (`OTHER_CAMERA_READY` in `tools/gui/wizard.py`), with differences from the R5 `2.2.1` path:

- **Skip this step** is always available on both camera steps, so nobody gets stuck before the report.
- **Copy camera firmware (`ROM`)**: the card script calls only Canon's named `SaveAllRomImageToFile()` procedure (no hardcoded R5 addresses and no flash writes). Returned `gang1NN.bin` dumps or chosen files from `1 MiB` to `256 MiB` are saved privately with SHA-256 readback, `extend.m` and `script.req` are removed from the card, and the copy is marked **not checked** (`verified: False`). Unchecked copies can never be used to build.
- **Enable card startup (`BOOTDISK`)**: the card script calls Canon's named `EnableBootDisk()` followed by `SaveAllRomImageToFile()` (no hardcoded R5 addresses; `DisableBootDisk()` is hardware-untested everywhere). The app never reads R5 `2.2.1`'s fixed BootInfo offset (`0x3FF8004`) on another camera: it saves the returned copy, removes the script files, byte-compares against Step 2's copy if available, and records the result as **unverified** (sent as `unknown` in the report).

See the [porting guide](porting.md#3-opening-the-apps-camera-steps-to-other-cameras) for details and hardware-verification boundaries.

### What this tool cannot do

Step 1's **Technical details** lists what is out of scope. The assistant never changes the camera by itself: the ROM dump and BootDisk steps prepare a Canon Basic card that you run yourself in the camera, and verify the returned files by readback. It doesn't format or partition cards, write the MBR, write anything except the planned boot-sector markers (`SCRIPT` at `0x1F0` on FAT32 in steps 2–3, or `EOS_DEVELOP`/`BOOTDISK` in [Get your card ready](#step-6-get-your-card-ready)), write the camera's firmware or NVRAM directly, download the toolchain, or test anything on the camera. See [Getting started → Step 2](getting-started.md#step-2-check-the-one-time-prerequisites).

## Screenshots

> [!NOTE]
> **The camera saves these files with the One-press screenshot option** (`--screenshot rate`, [docs/screenshot.md](screenshot.md), [issue #15](https://github.com/WhiteAvocad0/r-mod/issues/15)). Its JPEG screenshots are ordinary photos and need no conversion; this tool turns the on-screen display files (`SS_nnnnn.YCA`) into PNG.

A screenshot build also saves what the camera's screen shows as `DCIM/R5SHOTS/SS_nnnnn.YCA` on the SD card. The camera's own ▶ playback can't show these files, so this tool turns them into ordinary PNG pictures on your computer. It isn't one of the setup steps: open it from **Screenshots** in the sidebar's *Tools* section or from the button on step 1. **← Back to setup** returns to the step you were on.

*Screenshot, described:* the eyebrow says *Tool · Not part of setup* above the heading *Screenshots*. A note says which build saves these files. Below are two path boxes: **Choose card or folder...** for where the screenshots are, and **Change...** for where the PNG files go, each with a status line. Then come the **Convert to PNG** button and **Open output folder**, a progress bar while it runs, and a result box with one line per file.

1. Put the card in your computer, or copy its `R5SHOTS` folder to it. Choose the card's top folder (for example `/Volumes/EOS_DIGITAL`), its `DCIM` folder, the `R5SHOTS` folder itself, or a folder that holds a copied `R5SHOTS`. The status line says how many `SS_*.YCA` files it found and whether they're on a camera card.
2. The PNG files go to `~/Pictures/R5 screenshots/<today's date>` unless you choose another folder. The folder must be on your computer: a folder on the card, inside the folder you chose, or the home folder or a system folder is refused.
3. Press **Convert to PNG**. The result says how many were converted, how many were already converted, and which files couldn't be converted and why. **Open output folder** opens the folder. Eject the card before you remove it.

What it does and doesn't do:
- It **only reads** the card and the folder you chose. It never writes, renames or deletes anything there.
- It **never overwrites** a file. A screenshot already converted into the same output folder (same name, size and contents, recorded in `.r5-screenshots.json` there) is skipped. If a different `SS_nnnnn.png` is already there, for example after the card was formatted and the numbers started again, the new picture is saved as `SS_nnnnn-<8 hex digits>.png` next to it.
- Each file must be exactly what the lab build writes: an `R5SS` header (version 3 with a 512-byte header, or the older 32-byte versions 1 and 2), the `UYVA` layout (4:2:2 YCbCr with alpha), and the rear LCD's 1024×682 or the viewfinder's 1600×1200 layer, with a file size that adds up. Anything else is refused and listed, and the other files are still converted.
- The picture is the camera's on-screen display layer only (menus, shooting and playback information). The live image under it isn't saved, so those areas show the colour the layer stores there. The colours use the BT.601 matrix at full range, which is what the lab used, and alpha isn't used. On the lab's seven sample files the PNGs are byte-for-byte the same as the lab converter's.

The same conversion works without the window, using only the Python standard library:

```sh
python3 tools/screenshots.py /Volumes/EOS_DIGITAL "$HOME/Pictures/R5 screenshots/copy"
```

The first argument is the card's top folder, `DCIM`, `R5SHOTS` or a folder holding a copy; the second is the output folder (created if needed). `--limited-range` treats the colours as limited range (16-235) and `--matrix 709` uses BT.709; neither is needed for the lab build's files. It exits with 1 if any file wasn't converted, and with 2 if the folder or the output was refused.

## One feature list for the builder and the assistant

[`config/features.json`](../config/features.json) is the single feature manifest. It lists the profiles, the WAV inputs each profile requires or forbids, opt-in options with their choices and the profiles they need, and a status for each feature (verified on a private lab build, hardware-untested public build, or experimental). [`tools/features.py`](../tools/features.py) loads and checks it.

`tools/build.py` builds its `--profile`, `--startup-wav`, `--shutter-wav`, `--record-indicator` and `--record-stop-indicator` arguments and its selection rules from this file, and refuses to start if the start or stop cue choices disagree with the cue owner (`tone_ref.py`). The assistant builds its checklist from the same file, so it can't offer a combination the builder would refuse. The host tests check this for every combination the window can produce.

Adding an option takes more than a manifest entry: the builder must implement it, and `check_feature_catalog` in `tools/build.py` lists what it implements.

## Known limitations

- **Prototype.** Checked by host tests, and on macOS (Apple Silicon, Python 3.11 with Tk 9.0) by a scripted run of the real window: a real-ROM build, then a copy to an ordinary temporary folder. The card preparation had its own scripted run of the real window, with the device calls replaced by image files. It hasn't been tried on Windows, Linux or a real card.
- The window's look (fonts, colours, light and dark) is checked by host tests that build every step in a hidden window (macOS, Tk 9.0). It hasn't been looked at on Windows or Linux, and it doesn't follow an appearance change while it is open.
- **Screenshots: host-tested only.** The conversion was checked against the lab's seven sample files on the owner's Mac; the window's Screenshots tool was checked by host tests with synthetic files, not with a card. In a small window the sidebar gives way to a **Steps** menu, which also opens the Screenshots tool.
- No memory estimate *before* building: the margin is reported from `build.json` after a build.
- The final read-back may come from the operating system's cache rather than the card itself. Ejecting properly flushes the card.
- Copying needs a build from the current session; it can't pick an older build folder.
- **Desktop app: unsigned.** The macOS app has only PyInstaller's ad-hoc signature, so Gatekeeper asks once per version, and Windows SmartScreen may warn about the Windows app (see [Download the app](#download-the-app)). Their CI self-tests run on GitHub's macOS 15 (Intel), latest macOS (Apple Silicon) and latest Windows runners; neither app has been tried on other systems, and GitHub's last Intel macOS runner image is announced to be retired in 2027. The Windows app has not built `autoexec.bin` with a real toolchain and ROM yet.
- The assistant verifies whether BootDisk is enabled or disabled only when you give it the camera's returned `16 KiB` BootInfo dump (`gang200.bin` or `gang201.bin` from `0xE8004000`, offset `+0x04`); without a returned dump it records only your manual confirmation.
- **Canon Basic ROM dump and BootDisk steps.** An owner reported that step 2 reached sector read-back on a 16 GB FAT32 card, then macOS returned `-69846` when starting volume verification. The recovery path still needs confirmation on a real card. The Canon Basic card preparation (`SCRIPT` at FAT32 `0x1F0`, `script.req`, `extend.m`) and `gang200.bin`/`gang201.bin` BootInfo readback verifier are tested on synthetic FAT32 images and lab-derived fixtures. `EnableBootDisk()` and `SaveAllRomImageToFile()` match the script used to capture the reference camera's `gang100.bin`/`gang200.bin`/`gang101.bin`/`gang201.bin`, whereas the `DisableBootDisk()` script (`0xE0B38D74`) is derived from ROM disassembly and is **hardware-untested**. Canon Basic requires a `<= 32 GB` FAT32 SDHC card; `> 32 GB` SDXC exFAT cards are refused for Canon Basic even though they work for native `autoexec.bin` booting in step 6.
- **Prepare card: verified for exFAT on one Mac and camera only.** On 18 November 2026 the owner's Mac (macOS 27.3) prepared a camera-formatted 128 GB exFAT card through `authopen`. The read-back and `diskutil verifyVolume` passed, a second Prepare said *Already prepared*, and the camera booted it. FAT32 cards, other Macs and macOS versions, Windows and Linux are untested. The host tests use image files only: synthetic FAT32 and exFAT boot areas (including ones rebuilt from the lab cards' recorded geometry that reproduce the lab's recorded hashes and checksums), plus `fsck_msdos` on a real FAT32 image file.
- Only the Mac's built-in SD slot is offered. USB card readers are refused.
- "Camera-formatted" is checked from the boot sectors, not proven. A FAT32 card formatted on a computer usually has boot code where the markers go and is refused. An exFAT card formatted by macOS looks the same as a camera-formatted one and is accepted, which is why the warning says to format in the camera.
- Each Prepare or Undo opens macOS's authorization window twice (once to read, once to write) unless nothing needs writing. Whether macOS remembers the first authorization for the second is not known yet.
- Still to observe: `authopen`'s exit status and message when its window is cancelled, and whether Disk Utility flags the unmarked FAT32 backup boot sector. On the owner's Mac a root shell started by `osascript` was denied raw access to the card, which is why the assistant uses `authopen`.

## Troubleshooting

- **"Fixed build profile refuses ambient overrides"**: your environment sets a variable such as `CFLAGS` or `PYTHONPATH`. Start the assistant from a shell without it.
- **"The output folder already exists"**: choose another folder; the builder never reuses one.
- **ROM refused**: the ROM isn't an exact R5 `2.2.1` dump, or it's damaged. This is a safety check working.
- **Getting the card ready is refused** ("unexpected bytes where BOOTDISK goes", "geometry mismatch", "not an MBR partition table"): format the card in the camera and try again. These checks protect cards the tool doesn't understand.
- **"refused. Nothing was written" / "changed since it was read, or it is another card"**: the MBR or boot sectors differ from the read the plan was made from (the card was swapped, reinserted or changed). Nothing was written; press Prepare again.
- **Password prompt or confirmation cancelled**: nothing was written, and the card is mounted again.
- **"authopen could not open /dev/rdiskN"**: macOS refused access to the device; the message gives authopen's own reason. Nothing was written.
- **The card won't mount after a failed write**: it is still listed (*not mounted*). Choose it and press **Undo**.

### Card verification on macOS

If `diskutil verifyVolume` reports **Error starting file system verification** (`-69846`) after the marker bytes have been checked, macOS has not examined the filesystem yet. The Assistant remounts the selected card, checks its identity and tries verification once more. The retry reads the volume without rewriting any marker sectors.

If the check still cannot start, or the card needs to be remounted, the Assistant can offer to **Retry verification**. Follow any prompt to reinsert the same card, then choose **Retry**. The Assistant reads the boot sectors again. In steps 2 and 3 it copies the setup files only after the volume passes verification and it confirms the card’s mount folder. Wait for the camera instructions before removing the card. If you reopen the Assistant, select the same card and start preparation again. It verifies the volume even when the markers are already present.

If the filesystem check runs and reports an error, read the diagnostic in the result and check the card with Disk Utility’s First Aid. A sector read-back mismatch is a separate failure. Keep the card out of the camera and use **Undo** with the backup identified in the report.
