# Test R Mod on your EOS R camera

This guide is for owners of **any EOS R camera other than the original EOS R5**, such as an R6, R7, R8 or R5 Mark II. It is also for an R5 on firmware other than `2.2.1`. It takes about 10 minutes if you skip the two camera steps.

## What a test is today

**There are no mods for your camera yet.** You choose your camera in the app, optionally try the one-time setup steps (or skip them), and send a short report. The reports show which cameras people are waiting for and whether the setup steps worked.

Why are there no mods yet? The mods change exact places inside the R5's firmware. Your camera has different firmware, so it needs its own version. The two camera steps (copying the firmware and turning on BootDisk) are untested on your camera:

- **Copy camera firmware** runs Canon's named `SaveAllRomImageToFile()` script (read-only on the camera) and saves any returned copy (`1 MiB` to `256 MiB`) marked **not checked**.
- **Enable card startup (BootDisk)** runs Canon's named `EnableBootDisk()` script. It is a permanent camera setting, turning it off is untested, and the app cannot verify whether it worked on your camera (it only compares the returned copy against your earlier copy and records the result as unverified).
- You can press **Skip this step** on either step and still send a report without running anything on your camera.

> [!CAUTION]
> Never put an EOS R5 mod (`autoexec.bin`) in another camera, and don't change your camera's firmware for this.

## 1. Open the app

1. Download **R Mod Assistant 0.2.0** from the [release page](https://github.com/WhiteAvocad0/r-mod/releases/tag/app-v0.2.0). It is about 350 MB.

   | Computer | File |
   | --- | --- |
   | Mac with Apple Silicon | `R-Mod-Assistant-0.2.0-macos-arm64.dmg` |
   | Intel Mac | `R-Mod-Assistant-0.2.0-macos-x86_64.dmg` |
   | Windows 10 or 11 | `R-Mod-Assistant-0.2.0-windows-x64.zip` |

2. Open it. The app isn't signed, so your computer warns you the first time. Here is [how to open it](gui.md#download-the-app).

On Linux, [start it from the source code](gui.md#launch).

Press **Start setup**.

![The first screen of R Mod Assistant, with the Start setup button](images/assistant-welcome.png)

## 2. Choose your camera

1. Choose your **camera** from the list. If it isn't there, choose **Other EOS R camera**.
2. Type its **firmware version**. In the camera's menu, it is under **Setup → Firmware**.
3. Read the note carefully. If you agree, tick **I understand, and I want to test on my camera.**
4. Press **Continue**.

![Step 1 with an EOS R6 Mark II chosen and the box ticked](images/assistant-other-camera.png)

## 3. Try or skip the camera steps

- **Copy camera firmware**: optionally prepare a FAT32 SDHC card (32 GB or smaller), run it in your camera, and import the copy (saved as *not checked*), or press **Skip this step**.
- **Enable card startup**: optionally test the permanent BootDisk step (the app saves the returned copy and compares bytes against Step 2, without claiming it verified BootDisk), or press **Skip this step**.
- **Choose your mods**: shows what exists for the R5 (none can be ticked); press **Continue**.

## 4. Send your report

1. Answer the four questions based on what you tried (leave them as they are if you skipped both camera steps).
2. If you like, write in the comment which mod you want most. If you chose **Other EOS R camera**, write the model too. Leave out your name, email address and serial number.
3. Open **What will be sent** to see the whole report.
4. Press **Send report**. You get a number such as `RM-7KQ3XM2D`. Keep it in case you want the report deleted.

![Step 5 with the report shown before it is sent](images/assistant-report.png)

The report holds your camera model, firmware version, computer system, app version and answers. It never holds photos, files, serial numbers or your name. [More about the report](gui.md#step-8-tell-us-how-it-went).

## What happens next

Each camera needs its own version of the mods, and that takes a developer with that camera. A report doesn't promise a version for your model.

Can you program, or do you want to help with a version for your camera? Read the [porting guide](porting.md).
