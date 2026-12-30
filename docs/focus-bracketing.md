# Focus bracketing with flash, and other shooting extras

`--focus-bracket mechanical` lets the original EOS R5 (firmware `2.2.1`) take focus stacks with flash, straight from the camera. The same option adds a settings page and a few shortcuts. It needs the `extras` profile and can't be combined with the XPan crop or custom sounds.

Tested on two EOS R5 bodies. It is experimental: use a spare card and back up your photos. Read [Before you start](../README.md#before-you-start) first.

Looking for a button or a setting? See the [quick guide](quick-guide.md).

## What you get

| Feature | What it does |
| --- | --- |
| **Focus stacks with flash** | Canon's focus bracketing with the mechanical shutter, electronic 1st curtain or electronic shutter. Each photo waits until the flash is ready again. |
| **Stack while you hold the button** | Set *Number of shots* to 999. The stack ends when you let go, or when the focus reaches the far end. |
| **Stacks from A to B** | Focus on one end, press RATE, focus on the other end and press the shutter. The camera takes the number of photos you set, evenly spread between the two, whichever end comes first. Tested in a camera with one lens, an EF 24-105mm on the adapter: four stacks of nine photos. |
| **Start in front of the focus** | Focus on the main subject and let the stack begin 1 to 10 steps nearer to the camera, for a leg or an antenna that sticks out towards the lens. Worked in a first test in a camera. |
| **Time per photo** | From 1 to 15 seconds from one photo of a stack to the next, for a flash that needs rest or a subject that must stop moving. Not tested in a camera yet. |
| **Flash with the electronic shutter** | For single photos and focus stacks, with a flash on manual power, at 1/50 or slower. Off until you turn it on. |
| **Frame rate of Low-speed continuous** | Canon's own rate, 1 to 12, or 15 photos a second. |
| **RATE and trash buttons** | Choose what each one does while you take photos: next shutter mode, subject to detect, focus bracketing on or off, exposure simulation, zebras, next AF method, one of 26 Canon functions, or nothing extra. A short and a long press each have their own job. |
| **Zebras for photos** | Seven looks, in live view. |
| **Long electronic exposures** | Up to 30 seconds with the electronic shutter. Canon stops at 0.5 second. |
| **Shutter speeds past 30 seconds** | In M the shutter speed dial goes on after 30 seconds: 60, 90, 120, 180, 240, 300, 480, 600, 720 and 900. The camera uses Canon's own Bulb mode and *Bulb timer* for it, so you press the button once. Off until you turn it on. Worked in a first test in a camera. |
| **Electronic 1/16000** | One stop shorter than Canon's limit, with the electronic shutter in M and Tv. Off until you turn it on. |
| **Zone AF on the eye** | Zone AF focuses on one point: on an eye if one is inside the frame, else in the middle. Off unless chosen. Worked in a first test in a camera. |
| **Viewfinder eye sensor** | Less sensitive in seven steps, so the camera switches to the viewfinder only when something is nearer. Not tested in a camera yet. |
| **IBIS or lens only** | Use only the stabiliser in the lens, or only the one in the camera. Camera only works in one camera; lens only not proven yet. |
| **High-resolution shot** | Save the nine frames of an IBIS High-resolution shot as JPEG or RAW + JPEG, with or without Canon's merged photo. The flash can fire in every frame. |
| **Star on 1st photo** | The first photo of every focus stack gets one star, so you find each stack quickly. |
| **Size of Zone AF** | 3 to 15 columns and 3 to 13 rows instead of Canon's 9 x 9. 3 x 3 was tried in a camera. |
| **Pre-continuous shooting** | The camera shoots before the full press and keeps only the last photos: 20, or the last 0.5 to 2 seconds. In Canon's shooting menu, as on the EOS R6 Mark III. [More](#autofocus-and-pre-continuous-shooting) |
| **Faster electronic bursts** | About 25, 31 or 35 photos a second. |
| **Subject tracking over the whole picture** | In Servo the focus starts at your AF area and then follows the subject everywhere. In Canon's AF menu. |
| **Left or right eye** | Choose which eye gets the focus, for people and animals. |
| **R6 Mark III autofocus models** | *Auto*, which looks for people, animals and vehicles at the same time and picks the subject by itself; horses, trains and planes; and AI tracking of things without a name. These are Canon's own models, run by the R5's autofocus chip. Only with files you make [from your own EOS R6 Mark III firmware](subject-files.md). |
| **Canon Log 2** | In Canon's own Canon Log menu, for movies. Matches in Cinema Gamut. |
| **Movies past 30 minutes** | A new file every 28 minutes, nothing lost in between. Also RAW. |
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

- **With a window:** run R Mod Assistant from this repository with `python3 tools/gui/app.py`. Leave out XPan, or choose it together with the crop ratio set in the camera, and tick **Focus bracketing with flash**. The ready-made Assistant from the original R Mod project doesn't have this option.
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

`--shutter-count both` is optional. For the XPan crop in the same build use `--profile xpan-crop --crop-ratio camera` instead of `--profile extras`; the settings page switches it on and off.

## Settings page

![The settings page of version 150, with its six tabs. A drawing, not a photo.](images/focus-settings-tabs.png)

In the Setup menu select **Firmware** and press **INFO**. The settings are on six tabs: **Keys**, **Shutter**, **Focus**, **Stacks**, **Extras** and **Other**. Turn the main dial or tap a tab to change it. Press up and down or turn another dial to choose a line. Press SET, left or right, or tap the line, to change it. MENU goes back.

On the four lines for the RATE and trash buttons, SET or a tap opens a page with a picture for every job, like Canon's Customize buttons. The name of the selected one is at the top. Press SET or tap a picture to choose it; MENU goes back without a change.

| Line | What it does | At first |
| --- | --- | --- |
| RATE, short press | Its job while you take photos | Shutter mode |
| RATE, long press | The job when you hold it for half a second | Off |
| Trash, short press | Its job while you take photos | Subject to detect |
| Trash, long press | The job when you hold it for half a second | R5 mod settings |
| Subject icon | Shows the subject on the screen | Enable |
| ISO dial to Auto | See above | Enable |
| Elec. shutter 30 s | See above | Enable |
| Format keeps mod | See above | Enable |
| Flash with ES | See below | Disable |
| ES flash delay | When the flash fires with the electronic shutter, see below | 0.0 ms |
| Low-speed rate | The highest rate of Low-speed continuous | Stock |
| Zebras | The look of the zebras | Off |
| ES up to 1/16000 | See below | Disable |
| Shutter past 30 s | *Up to 900 s*: turn the shutter speed dial on after 30 seconds in M. The camera changes to B with Canon's *Bulb timer* and shows the seconds; turn back below 60 and it is in M at 30 seconds again. In B with C1 to C3, turning back ends at BULB without a timer. Not in Tv | Disable |
| Focus stack | *A to B with RATE*: while focus bracketing is on, the RATE button marks point A, where the lens is focused now, and does nothing else. The icon for focus bracketing appears in place of the subject's icon and blinks at every mark. Then focus on the other end, B, and take the stack. *Number of shots* is the total: the photos are spread evenly from B to A, and *Focus increment* does not count. With 999 it is the other way round: the steps are Canon's *Focus increment*, as many as it takes. A very short way can take fewer photos than chosen. The steps are worked out once, before the first photo. You can focus as often as you like in between. The mod notes the lens positions of the last stacks in `R5FPS.CFG`, for finding faults. A stays for the next stack. Mark it again after zooming, changing the lens, or when the camera was off or asleep. Without a mark a stack is as before | Number of shots |
| Start before focus | *1 step* to *10 steps*: before the first photo the camera moves the focus that many steps nearer, and the stack runs from there. One step is Canon's *Focus increment*. *Number of shots* stays the same, so with 3 steps and 10 shots the fourth photo is where you focused. The lens stays where the last photo was, as Canon has it, so focus again before the next stack. Not used in a stack from A to B | Disable |
| Time per photo | The time from one photo of a stack to the next, at least. The camera may need longer | Canon |
| Keep bracketing on | Canon switches focus bracketing off with the camera. With this it is on again after the next start, if you left it on | Disable |
| Star on 1st photo | One star for the first photo of every focus stack, written by the camera in the RAW, JPEG or HEIF file, so you find each stack in Lightroom or on the camera. A stack that you stop early has its star too | Disable |
| Sound with ES | A short sound for each photo with the electronic shutter: *Shutter*, *Click* or *Beep*. Not while a movie is recorded. In a fast burst some photos have no sound of their own. | Off |
| Next face in Servo | While you hold focus and the autofocus follows a face or an eye, also while filming, pushing the joystick left or right moves on to the next one. For both eyes, Canon's *Eye detection* must be on. In video the joystick then works as *Direct AF point selection*, whatever is set for movies in Canon's *Customize buttons*; that setting itself is not changed. | Off |
| Focal length | Shows the lens's focal length in live view, on the screen and in the viewfinder, while Canon's exposure information is shown. It follows the zoom ring. | Off |
| ES burst speed | *Canon (20 fps)*, *25 fps*, *30 fps* or *Max, no view* for bursts with the electronic shutter in the High-speed drive modes. Live view then runs only before every second photo (*25 fps*), every fourth (*30 fps*) or not at all between photos (*Max, no view*). Without it the picture in the viewfinder stands still and the focus does not follow. In the camera, with an EF 24-105mm f/4L IS II at 1/1000 and manual focus, it took 25, about 31 and about 35 photos/s after the first photo; the spacing at *30 fps* is uneven (20 to 40 ms). Servo on a moving subject is not tested yet. Needs about 1/500 or faster. If the camera is not ready in time, it takes the next photo a little later. The buffer fills sooner. With a flash it stays at 8 fps. *5 fps, smooth* and *8 fps, smooth* are slower, with normal live view between the photos; not tested in a camera yet. |
| Pre-capture | The same setting as *Pre-cont. shooting* in Canon's Shooting menu, with the *Full press* choices added at the end. Canon's menu always sets the half press. Only the last 0.5, 1, 1.5 or 2 seconds of a burst are saved. *Full press*: hold the shutter button fully down for as long as you like; the photos of that last time are saved when you let go. *Half press*: the camera already takes photos while you hold the button half down, without Canon's white border and without the mod's sound; press fully and the last seconds are saved, together with everything until you let go. Let go without a full press and nothing is saved. Older photos are deleted while the burst goes on, most of them before the camera develops them. For the electronic shutter in the High-speed drive modes, with one format on one card; RAW + JPEG as separate files and recording to both cards are saved as usual. Half press does nothing extra in movies and focus stacks. Holding half down takes photos all the time: it uses the battery and warms the camera. Photos that are thrown away don't count as shutter releases. A few photos more or less than the time says are normal, and file numbers have gaps. With large RAW files 2 s may not fit in the camera's memory. | Disable |
| Camera / IBIS unit | Shows two of the camera's own temperature sensors in degrees C: the body, and the stabiliser that carries the sensor. Canon reads them every 5 seconds; press any key on the line to read again. It only shows them: Canon's heat protection is not changed. Not tested in a camera yet. | (shows only) |
| Movies past 30 min | Removes the 29:59 limit, at every normal frame rate including 59.94p. The camera starts a new file while it keeps recording, the way it does by itself at 4 GB on small cards. Each file is up to 28 minutes; put them one after another in your video program. Canon's message about 4 GB does not appear for these files. High frame rates keep Canon's own limit. RAW (only in Canon's menu while *Movie digital IS* is off) can be up to 1:59:59, if card and heat allow it: 8K RAW at 25p takes about 590 GB for 30 minutes. The camera can still stop because of heat, card or battery. Before you start, the screen shows at most 59:59, because it has no place for hours. The change of files worked in a first test in a camera (Full HD 25p, 4K 50p and 8K RAW 25p, no picture lost between two files), and a movie of 33:57 that was not RAW; a RAW movie past 28 minutes has not been tried yet, so use it first on a movie you can afford to lose. | Off |
| XPan crop (16:9) | Only in a build with the XPan crop. *Enable*: Canon's 16:9 becomes the [XPan crop](xpan.md) with its five presets. *Disable*: 16:9 is Canon's own again. Photos already taken stay as they are. Not tested together with this option in a camera yet. | Off |
| High-res: save 9 | For an IBIS High-resolution shot: the camera also saves the nine frames it merges, not only the merged photo. *RAW + JPEG* gives each frame a RAW file too. Choose it first, then switch the High-resolution shot off and on. The merged photo is always a JPEG | Disable |
| High-res: no merge | The camera does not merge the nine frames: it is ready again as soon as they are on the card, and you merge them on a computer. Only does something together with *High-res: save 9*. In a camera, with RAW + JPEG and flash, a new shot started every 3 seconds instead of about 10 | Disable |
| IBIS (camera) | The stabiliser in the camera, apart from the one in the lens. *With lens switch* is Canon's way: the lens's IS switch turns both on or off. *Off* with the lens's switch on: only the lens. *On* with the lens's switch off: only the camera. Canon still turns it off for bulb and the High-resolution shot. If nothing changes, move the lens's switch once. *On* with the lens's switch off works in one camera (EF 24-105 at 1/10 s); that *Off* leaves only the lens is not proven yet | With lens switch |
| Zone AF width | Columns of the AF area *Zone AF* | 9 (Canon) |
| Zone AF height | Rows of the AF area *Zone AF* | 9 (Canon) |
| Zone AF on eye | One point instead of the whole zone: on an eye inside the frame, else in the middle. The frame on the screen stays where it is; the small square shows the point. Set *Subject to detect* to what you photograph. Eye detection must be on in Canon's menu | Disable |
| Viewfinder sensor | How much higher the sensor's reading must be before the viewfinder takes over: 1.25 to 8 times. Too high and it no longer switches by itself; choose a lower step on the screen | Canon |
| Sensor / limit | Only shown: the reading and the limit at the last key press | |
| Zone eyes seen | Only counted, in *Zone AF*: eye inside the frame / eye found / all. SET starts again | |

Jobs to choose from: Subject to detect, Zebras, Off, Focus bracketing, Shutter mode, Mech. / Electronic, Expo. simulation and Next AF method, then Canon's own functions: Eye detection, AF point to center, Move AF point, Peaking, Focus guide, Touch & drag AF, Touch shutter, Magnify, ISO speed, Drive mode, White balance, Picture Style, Auto Lighting Optimizer, Image quality, Crop/aspect ratio, Flash settings, Card/folder, Create folder, Shooting mode, Dial functions, Viewfinder/screen, Eco mode, Max. brightness, Wi-Fi/Bluetooth, Quick Control and Playback, and last R5 mod settings, this page. Functions that work only while a button is held, such as AF start or AE lock, are not in the list.

When a button has a job for a long press, that job starts after half a second, while you still hold the button. Its short press then acts when you let go. So trash now acts when you let go, because holding it opens **R5 mod settings**: Canon's menu comes up with this page on top, and MENU goes back to Canon's menu. Set the long press to Off to have the old way back. **Next AF method** takes only the methods that Canon's *Limit AF methods* leaves on. Canon's Customize buttons screen is not changed. The long presses, and Canon's functions are not fully tested in a camera yet.

Both buttons keep Canon's job in playback and menus. The choices are saved in `R5FPS.CFG` on the card. Wait about a second after a change before you switch the camera off.

## Autofocus and pre-continuous shooting

These settings are in Canon's own menus, where the EOS R6 Mark III has them. They act with the shutter button and with AF-ON.

| Where | Line | What it does |
| --- | --- | --- |
| By itself | High-speed continuous + with Wi-Fi on | Canon limits the mechanical burst when Wi-Fi is on. With the mod it can reach 12 photos a second there too, if the battery is good enough. Below 10 °C, and with a weak battery, Canon's limits stay |
| Shooting menu | Pre-cont. shooting | While you hold the button half down the camera takes photos and keeps throwing the oldest away. The full press keeps the last ones. The icon PRE shows while it fills. Electronic shutter and High-speed drive modes |
| Shooting menu | Pre-cont. speed | Its own speed before the full press; after it, full speed |
| Shooting menu | Pre-cont. start delay | 0.2, 0.5 or 1 second, so that a short, accidental half press takes nothing |
| AF menu | Whole area tracking Servo AF | The focus starts at your AF area and follows the subject over the whole picture |
| AF menu | Eye detection | Auto, Right eye or Left eye |
| AF menu | Limit subject to detect | Tick the subjects that your button goes through |
| AF menu | Subject to detect | Five choices with the extra files: people, animals (with horses), vehicles (with trains and planes), none, and Auto. *Auto* looks for all of them at once: each has its white frame before you focus, the camera picks one by itself, and the arrows go from one to the next. Once the autofocus runs, it stays with that subject |
| Customize buttons | Pre-cont. shooting, Track whole area, Subject | Three more functions for almost any button |

Photos that pre-continuous shooting throws away don't count as shutter releases. The camera gets warmer and the battery empties faster while it runs.

**R6 III autofocus** on the settings page switches everything that needs the extra files: the subjects, *Auto* and the learned tracker. It says *Enable* when all of it runs, or what is missing. Without the files nothing changes. This part is new and was tried in one camera only.

If the camera stops with an error while the tracker runs, the mod tries to save where it happened as `R5TRK4.BIN` on the card. It holds addresses and times, no photos. Send it with your report.

## Canon Log 2

Choose **C-Log2** in Canon's Canon Log settings. The files are labelled C-Log2, so an editor picks the right conversion. Use the colour space **Cinema Gamut**: measured on a chart, greys and pure colours were within 6 of 1,023 steps of Canon's formula. In BT.2020 the pure colours are not right. Only 4K 25p was measured. The camera does not get more dynamic range from it, and highlights clip about 0.2 stop higher than with C-Log3.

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

The sensor is read line by line in 16.9 ms, so all lines see the flash only at 1/50 or slower. The mod keeps the camera at that limit. It also lets the flash fire with Canon's *IBIS High-resolution shot*: once for each of its nine frames, so use low power. At high flash power use 1/40 or slower. Without a flash that is attached and switched on, the setting does nothing, so it can stay on.

**ES flash delay** moves the flash: left, right and the dials step 0.1 ms, from -1.0 to +5.0 ms; SET or a tap goes on to the next preset (0, +0.5, +1, +1.5, +2, +3, +4, +5, -0.5 ms). A dark band at the bottom means that the light comes too early for the last lines: raise the delay until it is gone, at 1/40 or 1/30. At 1/50 there is room for about 2 ms only, and the mod goes no further than the exposure allows. A dark band at the top means too late, or a flash that burns too long. Not tested in a camera yet.

In a focus stack the exposure starts 2 ms later than in a normal photo, and the mod moves the flash with it. So the same delay suits both: at 1/50 and 0.0 ms a Godox AD200 with an X2T trigger gave no band in either.

Tested with a Godox V100 on low power. Other flashes and radio triggers may not fire. A Godox X2T trigger fires with high-speed sync on. With *Enable for X2T* it fires without that too (tested with an X2T-C on firmware V1.4). Leave it on *Enable* for other flashes.

## Electronic shutter up to 1/16000

1. Set **ES up to 1/16000** to **Enable** on the settings page.
2. Go to another shutter mode and back to electronic once, or switch the camera off and on. The camera only then looks up its limit again.
3. In M or Tv, turn the dial past 1/8000.

The automatic modes stay at 1/8000. With the other shutters the time goes back to 1/8000. It halves the light, not the 16.9 ms the read-out takes, so fast subjects bend as much as before. Don't use exposure bracketing with it: that has not been checked.

## Known limits

- Use manual flash power. The stacks have no pre-flash, so E-TTL can't measure.
- After a very quick tap, a stack of 999 can keep running. Press the button and let go once more to stop it.
- *Low level format* removes the mod. The card then has to be prepared again.
- Don't delete `AUTOEXEC.BIN` alone from a prepared card: the camera may not start with that card in it.
- If the camera freezes, take out the battery and the card, then start without the card.

## How it works

The mod changes no firmware. It maps patched copies of 45 of Canon's code pages from memory, with 61 small patches, as the rest of R Mod does. The patches are listed with their reasons in [`focus_bracket.h`](../src/experimental/xpan/focus_bracket.h). The build merges Canon's own step lists for a normal photo and for focus bracketing, read from your firmware copy.

`tools/check_focus_bracket.py` runs the built code together with Canon's code on your computer, in a small ARM emulator, and compares the result with the unmodified camera. It needs your firmware copy and the Python package `capstone`:

```sh
python3 tools/check_focus_bracket.py build/my-r5-focus --rom /path/to/eos-r5-221-rom.bin
```

It doesn't model the lens, the sensor or the flash, so passing it doesn't replace a test in a camera.

The Windows program is made from a finished build with `tools/make_mod_card.py`, and tested with `tools/check_mod_card.py`.

## Credits

Developed by [RBcustom](https://github.com/RBcustom) together with Claude, Anthropic's AI assistant, which wrote most of the code. It is built on [R Mod](https://github.com/WhiteAvocad0/r-mod) by WhiteAvocad0 and contributors, who did the work of starting the camera from the card, and the shutter count. The idea of using Canon's own change of files for movies past 30 minutes comes from WhiteAvocad0, who tried it in an R5. The R Mod project, [sedirk](https://github.com/sedirk/canon-r5-video-firmware) and [simoneluconi](https://github.com/simoneluconi/magiclantern-eosr) worked out where the limits are; the code here is our own.
