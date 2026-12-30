# R Mod with focus stacking for flash

> [!NOTE]
> **This is a fork of [R Mod](https://github.com/WhiteAvocad0/r-mod)** by WhiteAvocad0 and contributors. It adds in-camera **focus stacking with flash** and other shooting extras for the original EOS R5 on firmware `2.2.1`. Developed by [RBcustom](https://github.com/RBcustom) together with Claude, Anthropic's AI assistant, which wrote most of the code. Tested on two EOS R5 bodies.

## What this fork adds

| Feature | What you get |
| --- | --- |
| **Focus stacking with flash** | Canon's focus bracketing with a flash on every photo, with the mechanical shutter, electronic 1st curtain or electronic shutter (at 1/50 or slower). |
| **Stacks from A to B** | Focus on one end, press RATE, focus on the other end and shoot. The camera spreads the number of photos you chose evenly between the two. New in 60. |
| **Start in front of the focus** | A stack can begin 1 to 10 steps nearer than where you focused. New in 60. |
| **Shutter speeds past 30 seconds** | In M, the shutter speed dial goes on to 900 seconds. New in 60. |
| **Stack while you hold the button** | Set the number of shots to 999 and let go when you have enough. |
| **Flash with the electronic shutter** | For single photos and focus stacks. Manual flash power, at 1/50 or slower. |
| **Your own frame rate** | 1 to 12, or 15 photos a second for Low-speed continuous. |
| **High-resolution shot with flash** | The flash fires in all nine frames of an IBIS High-resolution shot. The camera can save the nine frames as RAW, and skip its own merging. |
| **Lens or camera stabiliser alone** | Turn IBIS and the lens's IS on and off separately. New in 54, not tested in a camera yet. |
| **RATE and trash button jobs** | A short and a long press each: shutter mode, subject to detect, focus bracketing, zebras, next AF method and 26 Canon functions. |
| **Autofocus** | Your own size for Zone AF, Zone AF that focuses on the eye, and a less sensitive viewfinder sensor. |
| **More** | Zebras for photos, electronic exposures from 30 seconds to 1/16000, a star on the first photo of each stack, shutter and subject icons, ISO dial to Auto, and Format card that keeps the mod. |

You set all of this in the camera, on a settings page under Setup, **Firmware**, **INFO**.

![The mod's settings page in version 60, with five tabs; now there are six. A drawing, not a photo.](docs/images/focus-settings-tabs.png)

What changed: [Releases](https://github.com/RBcustom/r-mod/releases).

**[Quick guide](docs/quick-guide.md)**: what each button does and where to change it. **[Full guide](docs/focus-bracketing.md)**: use and limits.

**On Windows:** download `R5-mod-card.zip` from [Releases](https://github.com/RBcustom/r-mod/releases). The program sets up the camera and the card step by step. It holds no Canon code: it makes the mod with the firmware copy your own camera saves on the card. You can also [build it yourself](docs/focus-bracketing.md#build-it-yourself).

> [!WARNING]
> Experimental, and at your own risk. Setting up a camera turns on Canon's BootDisk setting, which stays on for good.

Report problems with these features [in this fork](https://github.com/RBcustom/r-mod/issues), not to the original project.

The rest of this page is from the original project.

---

# R Mod

**Unofficial mods for Canon EOS R cameras.** They add features Canon doesn't offer, such as an XPan panorama crop, screenshots and a shutter count in the menu.

R Mod is made for the whole EOS R system, but each camera needs its own version. **Only the original EOS R5 on firmware `2.2.1` works today.** [Help bring it to your camera](#which-cameras-work).

## What it can do

| Feature | What you get |
| --- | --- |
| **XPan crop** | A 2.71:1 panorama in live view, in playback and in the saved photo. The RAW file keeps the whole picture. It takes the place of Canon's 16:9. |
| **Crop presets** | Five crops of your own, each with a ratio from 1.79:1 to 4:1 and a name. Choose and change them in the camera. |
| **Screenshots** | Press RATE to save a picture of the camera's screen. |
| **Recording sounds** | A short sound when a movie starts and when it ends. |
| **Shutter count** | The camera's total number of shots, in the Setup menu (English menus only). |
| **Your own sounds** | Your own clips at startup and when you take a photo. This version hasn't been tested on a camera yet; an earlier private one worked. |

You choose which ones to include. Your own sounds are a separate build and can't be combined with the others.

How each one works: [user guide](docs/usage.md). What was tested: [test history](docs/evidence.md). What may come next: [ideas and research](docs/research.md) and the [open issues](https://github.com/WhiteAvocad0/r-mod/issues).

## Which cameras work

| Camera | Status |
| --- | --- |
| EOS R5, firmware `2.2.1` | Works. Tested on one camera. |
| EOS R5 on other firmware | Not yet |
| Every other EOS R camera, including the R5 C, R5 Mark II and R6 series | Not yet |

> [!CAUTION]
> Never use an R5 build on another camera or another firmware. Don't change your firmware to make it fit.

**Have another EOS R camera?** You can help:

- **Owners:** follow the [10-minute guide with pictures](docs/test-your-camera.md). You choose your camera in the app, optionally try or skip the camera setup steps, and send a short report, so we know which cameras people are waiting for.
- **Developers:** read the [porting guide](docs/porting.md), then open a [port request](https://github.com/WhiteAvocad0/r-mod/issues/new?template=port-request.yml).

## Before you start

- **This is experimental.** It can freeze the camera, show an error or lose files on the card. Use a spare card and back up your photos.
- **One step is permanent.** The camera's BootDisk setting has to be turned on once. It stays on, also after you format or remove the card.
- **There is no ready-made mod to download.** You build it on your computer from a copy of your own camera's firmware, because Canon's files can't be shared.
- **To go back to normal,** turn the camera off, take the card out and turn it on again. This worked on the test camera, but it can't be promised for every problem.

## Get started

Follow the **[Getting started guide](docs/getting-started.md)**. It goes from checking your camera to the first test.

There are two ways to build:

- **With a window:** [R Mod Assistant](docs/gui.md) for Mac and Windows leads you through every step. [Download version 0.2.0](https://github.com/WhiteAvocad0/r-mod/releases/tag/app-v0.2.0). It is a prototype.
- **With commands:** you need Python 3.11 or newer, the GNU Arm toolchain 15.2.1 and your firmware copy. For example, XPan with crop presets:

  ```sh
  python3 tools/build.py \
    --profile xpan-crop \
    --crop-ratio camera \
    --rom /path/to/eos-r5-221-rom.bin \
    --toolchain /path/to/arm-none-eabi-15.2.1/bin \
    --output build/my-r5-xpan
  ```

  The [user guide](docs/usage.md#4-build-offline) has the commands for every feature.

You can also let an AI assistant help you, with this [ready-made prompt](docs/agent-setup.md#the-prompt).

## Get help or report a test

- [Report an XPan test](https://github.com/WhiteAvocad0/r-mod/issues/new?template=xpan-test-report.yml)
- [Report any other R5 test](https://github.com/WhiteAvocad0/r-mod/issues/new?template=r5-test-report.yml)

Never upload firmware copies, photos or card images.

## For developers

You can run the tests without a camera or firmware copy. You only need Python and a C compiler:

```sh
git clone https://github.com/WhiteAvocad0/r-mod.git
cd r-mod
python3 -m unittest discover -s tests
```

- [How it works](docs/how-it-works.md)
- [XPan in detail](docs/xpan.md)
- [Screenshots in detail](docs/screenshot.md)
- [Address list](docs/addresses.md)
- [Large cards (SDXC)](docs/sdxc.md)
- [Porting guide](docs/porting.md)

## License

[GPL-2.0-or-later](LICENSE), without any warranty. See also the [third-party notices](THIRD_PARTY_NOTICES.md). R Mod is not made, supported or approved by Canon.
