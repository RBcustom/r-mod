<img src="docs/images/logo.svg" alt="Logo of the R5 mod: a lens aperture inside a computer chip" width="140">

# R5 mod: R6 Mark III autofocus, C-Log2 and a lot more for the original EOS R5

**Free mod for the original Canon EOS R5 with firmware `2.2.1`.** It runs from the memory card, and most of it sits in Canon's own menus.

**[Download](https://github.com/RBcustom/r-mod/releases/latest)** · **[☕ Buy me a coffee](https://buymeacoffee.com/rbcustom)** · **[Quick guide: buttons and settings](docs/quick-guide.md)** · **[Full guide](docs/focus-bracketing.md)** · **[Get the R6 Mark III subjects](docs/subject-files.md)** · **[Report a problem](https://github.com/RBcustom/r-mod/issues)**

> [!WARNING]
> **Extremely experimental, and at your own risk.** You may lose photos or damage your camera, and nobody here takes responsibility for that. Setting up a camera turns on Canon's BootDisk setting, which **stays on for good**. Only for the original R5 on firmware `2.2.1`, not for the R5 Mark II or R5 C.

## The highlights

- **The autofocus of the EOS R6 Mark III.** The R5's autofocus chip runs Canon's own detection and tracking models from the R6 Mark III
- **Pre-continuous shooting.** The camera already shoots before you press the button fully
- **Canon Log 2,** in Canon's own Canon Log menu
- **12 photos a second with Wi-Fi on,** and up to about 35 with the electronic shutter
- **Movies past 30 minutes,** also in 8K RAW
- **Focus stacking with flash,** or between two points you choose

## It looks like Canon made it

Real photos of the screen of an original R5 with version 150. These are Canon's own menus, with the new lines in them:

| | |
| --- | --- |
| ![Subject to detect with People, Animals, Vehicles, None and the new choice Auto](docs/images/menu-subject-auto.jpg)<br>**Auto** in *Subject to detect* | ![AF menu, tab 5, with the new lines Whole area tracking and Limit subject to detect](docs/images/menu-af5-tracking-limit.jpg)<br>**Whole area tracking** and **Limit subject to detect** in the AF menu |
| ![Shooting menu, tab 6, with the new lines Pre-cont. shooting, Pre-cont. speed and Pre-cont. start delay](docs/images/menu-shoot6-pre-continuous.jpg)<br>**Pre-continuous shooting** in the Shooting menu | ![Customize buttons, AF point button set to the new function Pre-cont. shooting](docs/images/menu-button-pre-continuous.jpg)<br>**Pre-continuous shooting** on a button |
| ![Customize buttons, AF point button set to the new function Start/stop whole area AF tracking](docs/images/menu-button-tracking.jpg)<br>**Whole area tracking** on a button | All new lines and what you can choose: [see the list](#in-canons-own-menus) |

**While you shoot**, the screen shows the subject the camera looks for, **PRE** while pre-continuous shooting fills, and the focal length of your lens:

![Shooting screen of the R5 with the new focal length 24mm, the Auto subject icon and the PRE icon](docs/images/screen-auto-pre-lens.jpg)

Every subject has its own icon, and the focal length follows your zoom:

![The subject icons Auto, People, Animals, Vehicles and None next to the focal length, and Auto again at 50mm](docs/images/screen-subject-icons.jpg)

## All features

### Autofocus

| Feature | What you get | Where |
| --- | --- | --- |
| **Auto subject detection** * | Looks for people, animals and vehicles at the same time, and picks the subject by itself | AF menu |
| **Horses, trains and planes** * | New subjects, on top of Canon's people, dogs, cats, birds, cars and motorbikes | AF menu |
| **AI tracking** * | Learns the look of something the camera has no name for, and finds it again | By itself |
| **Whole area tracking Servo AF** | Starts at your own AF point or zone and follows the subject over the whole picture | AF menu |
| **Left or right eye** | For people and animals | AF menu |
| **Limit subject to detect** | Your button only goes through the subjects you use | AF menu |
| **Next face or eye** | With the joystick, while you hold focus, also while filming | Mod, *Keys* |
| **Zone AF your way** | Your own width and height, and focus on an eye inside the frame | Mod, *Focus* |

\* Needs files that you make once from Canon's firmware update for the R6 Mark III: [how it works](docs/subject-files.md). They are Canon's, so they are not in the download. Everything else works without them.

### Speed and timing

| Feature | What you get | Where |
| --- | --- | --- |
| **Pre-continuous shooting** | Hold the button half down: the camera shoots and keeps the last 20 photos, or the last 0.5 to 2 seconds, once you press fully. Needs the electronic shutter and a High-speed drive mode. With its own speed and start delay | Shooting menu |
| **12 photos a second with Wi-Fi on** | Canon slows High-speed continuous + down when Wi-Fi is on. With a good battery it now keeps its full speed | By itself |
| **Faster electronic bursts** | About 25, 31 or 35 photos a second; Canon stops at 20. The live picture then updates less often | Mod, *Extras* |
| **Your own Low-speed rate** | 1 to 12, or 15 photos a second | Mod, *Stacks* |

### Video

| Feature | What you get | Where |
| --- | --- | --- |
| **Canon Log 2** | Use it with Cinema Gamut. Greys and pure colours measured within 6 of 1,023 steps of Canon's formula, in 4K 25p. No extra dynamic range | Canon Log menu |
| **Movies past 30 minutes** | A new file every 28 minutes, nothing lost in between, also RAW | Mod, *Extras* |

### Focus stacks

| Feature | What you get | Where |
| --- | --- | --- |
| **Stacks with flash** | Canon's focus bracketing with a flash on every photo, with the mechanical, 1st curtain or electronic shutter | Focus bracketing |
| **From A to B** | Focus on one end, press RATE, focus on the other end and shoot | Mod, *Stacks* |
| **Start before the focus** | Begin 1 to 10 steps nearer | Mod, *Stacks* |
| **Stack while you hold the button** | Set the number of shots to 999 and let go when you have enough | Focus bracketing |
| **Time per photo** | 1 to 15 seconds, for a flash that needs rest. Not tested in a camera yet | Mod, *Stacks* |
| **Find and keep** | A star on the first photo of each stack, and focus bracketing that stays on after a restart | Mod, *Stacks* |

### Shutter, flash and stabiliser

| Feature | What you get | Where |
| --- | --- | --- |
| **Shutter speeds from 1/16000 to 15 minutes** | 1/16000 with the electronic shutter, and past 30 seconds on the dial in M | Mod, *Shutter* |
| **Flash with the electronic shutter** | Manual flash power, at 1/50 or slower | Mod, *Shutter* |
| **High-resolution shot with flash** | Flash in all nine frames. Save the nine frames as RAW, and skip Canon's merging | Mod, *Other* |
| **Lens or camera stabiliser alone** | Only the camera's works; only the lens's is not proven yet | Mod, *Shutter* |

### Buttons and screen

| Feature | What you get | Where |
| --- | --- | --- |
| **RATE and trash buttons** | 37 jobs to choose from, for a short and a long press each | Mod, *Keys* |
| **New jobs for almost any button** | Pre-continuous shooting, whole area tracking and the subject | Customize buttons |
| **Zebras for photos** | Seven looks | Mod, *Focus* |
| **On the screen** | Icons for the subject and the shutter mode, and the focal length | Mod, *Focus* |
| **Sound with the electronic shutter** | Shutter, click or beep | Mod, *Extras* |
| **Small things** | One more click of the ISO dial for Auto, a less sensitive viewfinder sensor, and *Format card* that keeps the mod | Mod, *Keys* and *Other* |

## Where you set it

### In Canon's own menus

The biggest new features are in the camera's normal screens, looking like Canon put them there:

| Canon's screen | New line or choice | You can choose |
| --- | --- | --- |
| **AF menu** | Subject to detect | *Auto* is new. *Animals* now has horses, *Vehicles* has trains and planes * |
| **AF menu, tab 5** | Whole area tracking Servo AF (the menu shows *Whole area tracking S*) | On or off |
| **AF menu** | Eye detection | Auto, Right eye, Left eye or Disable |
| **AF menu, tab 5** | Limit subject to detect | Tick the subjects that your button goes through |
| **Shooting menu, tab 6** | Pre-cont. shooting | Off, 20 shots, or 0.5, 1, 1.5 or 2 seconds. Only with the electronic shutter and a High-speed drive mode |
| **Shooting menu, tab 6** | Pre-cont. speed | As burst, or 5, 10, 15, 20 or 25 photos a second |
| **Shooting menu, tab 6** | Pre-cont. start delay | Off, 0.2, 0.5 or 1 second |
| **Canon Log settings** | C-Log2 | Next to Canon's own choices, with its own C-Log2 badge on the screen |
| **Customize buttons for shooting** | Pre-cont. shooting | Put it on almost any button |
| **Customize buttons for shooting** | Start/stop whole area AF tracking | Put it on almost any button |
| **Customize buttons for shooting** | Direct select of sub to detect | Put it on almost any button |
| **Focus bracketing** | Flash and every shutter mode | Canon's own page, but the flash fires, and 999 shots means "until you let go" |
| **Live view and viewfinder** | New icons | The subject that is followed, PRE while pre-continuous shooting fills, MS and 1st for the shutter mode, and the focal length of your lens |

\* With the [extra files](docs/subject-files.md).

### On the mod's own page

Everything else is on one page with six tabs. Hold the **trash button** for half a second, or go to Canon's Setup menu, select **Firmware** and press **INFO**. This is how it starts:

![The mod's settings page in version 150 with its six tabs. A drawing, not a photo.](docs/images/focus-settings-tabs.png)

*R6 III autofocus* says what is missing until the extra files are on the card. What each line does: [quick guide](docs/quick-guide.md).

## Install it (Windows 10 or 11)

1. Download `R5-mod-card.zip` from [Releases](https://github.com/RBcustom/r-mod/releases/latest), unpack it and start **R5 mod card**. Windows may say it doesn't know the program, because it isn't signed: choose **More info**, **Run anyway**.
2. **First time:** choose **Set up a camera for the first time**. You need an SD card of 4 to 32 GB that may be erased, a full battery and about 15 minutes.
3. **Already have the mod?** Put your card in the computer and update it. Photos and settings stay.

The program holds no Canon code: it makes the mod with the firmware copy your own camera saves on the card. Don't share that copy or a finished card. You can also [build it yourself](docs/focus-bracketing.md#build-it-yourself).

## Before you start

- **It can freeze the camera, show an error or lose files on the card.** Use a spare card and back up your photos. If it freezes, take out the battery and the card, then start without the card.
- **One step is permanent.** BootDisk has to be turned on once, and stays on, also after you format or remove the card.
- **To go back to normal,** turn the camera off, take the card out and turn it on again.
- **Pre-continuous shooting uses the battery faster, and long 8K RAW gets hot.** Canon's heat protection is not changed.
- **How much is tested:** the focus stacking was tried on two R5 bodies. The new features since version 60 were tried on one, the autofocus partly on pictures on a screen.
- **Not in it:** 40 fps with autofocus, low light AF and *Register people priority* of the R6 Mark III. The Windows program also has no XPan crop, because the new autofocus needs the memory.

## Where it comes from

This is a fork of **[R Mod](https://github.com/WhiteAvocad0/r-mod)** by WhiteAvocad0 and contributors, and would not exist without it. Their XPan crop, screenshots, recording sounds and other guides are on [their front page](docs/original-r-mod.md). The two have grown too far apart to merge, so please report problems with this version [here](https://github.com/RBcustom/r-mod/issues), not to them.

Made by [RBcustom](https://github.com/RBcustom) together with Claude, Anthropic's AI assistant, which wrote most of the code. Thanks to [CrazyLantern](https://github.com/UUhiteCat/R52-Setsuna) for showing how Canon's update files are opened.

## Support

The mod is free and stays free. If it helped you get a shot, you can [buy me a coffee](https://buymeacoffee.com/rbcustom).

## License

[GPL-2.0-or-later](LICENSE), without any warranty. See also the [third-party notices](THIRD_PARTY_NOTICES.md). Not made, supported or approved by Canon.
