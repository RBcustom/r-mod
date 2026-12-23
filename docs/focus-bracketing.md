# Focus bracketing with flash, and other shooting extras

`--focus-bracket mechanical` lets the original EOS R5 (firmware `2.2.1`) take focus stacks with flash, straight from the camera. The same option adds a settings page and a few shortcuts. It needs the `extras` profile and can't be combined with the XPan crop or custom sounds.

Tested on two EOS R5 bodies. It is experimental: use a spare card and back up your photos. Read [Before you start](../README.md#before-you-start) first.

## What you get

| Feature | What it does |
| --- | --- |
| **Focus stacks with flash** | Canon's focus bracketing with the mechanical shutter, electronic 1st curtain or electronic shutter. Each photo waits until the flash is ready again. |
| **Stack while you hold the button** | Set *Number of shots* to 999. The stack ends when you let go, or when the focus reaches the far end. |
| **Flash with the electronic shutter** | For single photos and focus stacks, with a flash on manual power, at 1/50 or slower. Off until you turn it on. |
| **Frame rate of Low-speed continuous** | Canon's own rate, 1 to 12, or 15 photos a second. |
| **RATE and trash buttons** | Choose what each one does while you take photos: next shutter mode, subject to detect, focus bracketing on or off, exposure simulation, zebras, or nothing extra. |
| **Zebras for photos** | Seven looks, in live view. |
| **Long electronic exposures** | Up to 30 seconds with the electronic shutter. Canon stops at 0.5 second. |
| **Icons** | MS (mechanical) and 1st (1st curtain) next to Canon's own ES, and a person, dog, car or OFF for the subject to detect. |
| **ISO dial to Auto** | One more click below the lowest ISO sets ISO to Auto. |
| **Format card keeps the mod** | *Format card* erases the photos on the card with the mod and keeps the mod. |

## Install it with the Windows program

You need the original EOS R5 with firmware `2.2.1`, Windows 10 or 11, an SD card of 4 to 32 GB that may be erased, a full battery and about 15 minutes.

1. Download `R5-mod-card.zip` from [Releases](https://github.com/RBcustom/r-mod/releases) and unpack it.
2. Start **R5 mod card**. Windows may say it doesn't know the program, because it isn't signed. Choose **More info**, **Run anyway**. It asks for administrator rights, because it writes the card's boot markers directly.
3. Choose **Set up a camera for the first time** and follow the five steps. Your camera saves a copy of its firmware on the card, and the program checks that the mod fits it. Then it asks before it prepares the step that turns on BootDisk. **That camera setting stays on for good.**

After that you can put the mod on more cards, also larger ones. To update a card that already has the mod, just put it in the computer: its photos stay, and no firmware copy is needed.

When there is a new version of the mod, the program gets it from this repository's releases and checks its signature. You only need to download the program again when it says so. It holds no Canon code: the missing pieces come from your camera's firmware copy, and the result must match the tested version exactly. Don't share that copy or a finished card, because they contain Canon's code.

## Build it yourself

You need your own firmware copy and a prepared card. The [Getting started guide](getting-started.md) explains both. There are two ways to build:

- **With a window:** run R Mod Assistant from this repository with `python3 tools/gui/app.py`. Leave out XPan and tick **Focus bracketing with flash**. The ready-made Assistant from the original R Mod project doesn't have this option.
- **With a command:**

  ```sh
  python3 tools/build.py \
    --profile extras \
    --focus-bracket mechanical \
    --shutter-count both \
    --rom /path/to/eos-r5-221-rom.bin \
    --toolchain /path/to/arm-none-eabi-15.2.1/bin \
    --output build/my-r5-focus
  ```

`--shutter-count both` is optional.

## Settings page

In the Setup menu select **Firmware** and press **INFO**. Turn a dial or press up and down to choose a line. Press SET, left or right, or tap the line, to change it. MENU goes back.

| Line | What it does | At first |
| --- | --- | --- |
| RATE button | Its job while you take photos | Shutter mode |
| Trash button | Its job while you take photos | Subject to detect |
| Subject icon | Shows the subject on the screen | Enable |
| ISO dial to Auto | See above | Enable |
| Elec. shutter 30 s | See above | Enable |
| Format keeps mod | See above | Enable |
| Flash with ES | See below | Disable |
| Low-speed rate | The highest rate of Low-speed continuous | Stock |
| Zebras | The look of the zebras | Off |

Both buttons keep Canon's job in playback and menus. The choices are saved in `R5FPS.CFG` on the card. Wait about a second after a change before you switch the camera off.

## Take a focus stack with flash

1. Turn on **Focus bracketing** in Canon's Shooting menu. The number of shots and the size of the steps are set there too.
2. Choose the **mechanical** shutter or **electronic 1st curtain**. The **electronic** shutter works too: first turn on *Flash with ES*, [see below](#flash-with-the-electronic-shutter).
3. Set the flash to **manual power** and the shutter speed to 1/200 or slower, or 1/50 or slower with the electronic shutter. Wait for its ready light.
4. Focus on the nearest part and press the shutter button.

The drive mode sets the highest speed. Up to 7.5 photos a second were measured with 1st curtain, High-speed continuous + and small focus steps. Low flash power helps, because the flash is ready sooner.

With the mechanical shutter and 1st curtain every photo counts as a shutter actuation. A stack with the electronic shutter is silent and doesn't use the shutter. One of 16 photos at 1/50 had flash on every photo, at about 6.3 photos a second.

## Flash with the electronic shutter

1. Set **Flash with ES** to **Enable** on the settings page.
2. Set the flash to manual power. Second-curtain sync doesn't work here.
3. Use P, Tv, Av, M or Fv, or a custom mode based on one of them.

The sensor is read line by line in 16.9 ms, so all lines see the flash only at 1/50 or slower. The mod keeps the camera at that limit. At high flash power use 1/40 or slower. Set it back to Disable when you don't use flash.

Tested with a Godox V100 on low power. Other flashes and radio triggers may not fire.

## Known limits

- Use manual flash power. The stacks have no pre-flash, so E-TTL can't measure.
- After a very quick tap, a stack of 999 can keep running. Press the button and let go once more to stop it.
- *Low level format* removes the mod. The card then has to be prepared again.
- Don't delete `AUTOEXEC.BIN` alone from a prepared card: the camera may not start with that card in it.
- If the camera freezes, take out the battery and the card, then start without the card.

## How it works

The mod changes no firmware. It maps patched copies of 29 of Canon's code pages from memory, with 37 small patches, as the rest of R Mod does. The patches are listed with their reasons in [`focus_bracket.h`](../src/experimental/xpan/focus_bracket.h). The build merges Canon's own step lists for a normal photo and for focus bracketing, read from your firmware copy.

`tools/check_focus_bracket.py` runs the built code together with Canon's code on your computer, in a small ARM emulator, and compares the result with the unmodified camera. It needs your firmware copy and the Python package `capstone`:

```sh
python3 tools/check_focus_bracket.py build/my-r5-focus --rom /path/to/eos-r5-221-rom.bin
```

It doesn't model the lens, the sensor or the flash, so passing it doesn't replace a test in a camera.

The Windows program is made from a finished build with `tools/make_mod_card.py`, and tested with `tools/check_mod_card.py`.

## Credits

Developed by [RBcustom](https://github.com/RBcustom) together with Claude, Anthropic's AI assistant, which wrote most of the code. It is built on [R Mod](https://github.com/WhiteAvocad0/r-mod) by WhiteAvocad0 and contributors, who did the work of starting the camera from the card, and the shutter count.
