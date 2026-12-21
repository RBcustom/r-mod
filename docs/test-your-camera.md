# Test R Mod on your EOS R camera

This guide is for owners of **any EOS R camera other than the original EOS R5**, such as an R6, R7, R8 or R5 Mark II. It is also for an R5 on firmware other than `2.2.1`. It takes about 10 minutes.

## What a test is today

**There are no mods for your camera yet, and nothing runs on it.** You choose your camera in the app and send a short report. The reports show which cameras people are waiting for.

Why not? The mods change exact places inside the R5's firmware. Your camera has different firmware, so it needs its own version. The camera steps in the app (copying the firmware and turning on BootDisk) were also written for the R5 and stay closed for your camera until a developer has checked them.

> [!CAUTION]
> Never put an EOS R5 mod (`autoexec.bin`) in another camera, and don't change your camera's firmware for this.

## 1. Open the app

The app you can download (0.1.1) can't do this yet, so start the newest version yourself:

1. Install [Python](https://www.python.org/downloads/) 3.11 or newer.
2. Download [R Mod as a ZIP](https://github.com/WhiteAvocad0/r-mod/archive/refs/heads/main.zip) and unpack it.
3. Open a terminal in the unpacked `r-mod-main` folder and type:

   | Computer | Command |
   | --- | --- |
   | Mac or Linux | `python3 tools/gui/app.py` |
   | Windows | `py tools\gui\app.py` |

If it says that Tkinter is missing, see [how to start the app](gui.md#launch).

Press **Start setup**.

![The first screen of R Mod Assistant, with the Start setup button](images/assistant-welcome.png)

## 2. Choose your camera

1. Choose your **camera** from the list. If it isn't there, choose **Other EOS R camera**.
2. Type its **firmware version**. In the camera's menu, it is under **Setup → Firmware**.
3. Read the note. If you agree, tick **I understand, and I want to help.**
4. Press **Continue**.

![Step 1 with an EOS R6 Mark II chosen and the box ticked](images/assistant-other-camera.png)

## 3. Go past the next steps

Press **Continue** on the next three screens. There is nothing to do there:

- **Copy camera firmware** and **Enable card startup** say that they aren't ready for your camera yet.
- **Choose your mods** shows what exists for the R5.

## 4. Send your report

1. Leave the answers as they are, because nothing ran on your camera.
2. If you like, write in the comment which mod you want most. If you chose **Other EOS R camera**, write the model too. Leave out your name, email address and serial number.
3. Open **What will be sent** to see the whole report.
4. Press **Send report**. You get a number such as `RM-7KQ3XM2D`. Keep it in case you want the report deleted.

![Step 5 with the report shown before it is sent](images/assistant-report.png)

The report holds your camera model, firmware version, computer system, app version and answers. It never holds photos, files, serial numbers or your name. [More about the report](gui.md#step-8-tell-us-how-it-went).

## What happens next

Each camera needs its own version of the mods, and that takes a developer with that camera. A report doesn't promise a version for your model.

Can you program, or do you want to help with a version for your camera? Read the [porting guide](porting.md).
