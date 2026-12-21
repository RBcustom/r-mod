# How it works

A technical overview for developers. All addresses belong to the original Canon EOS R5 on firmware `2.2.1`. The plain-language version is in [getting-started.md](getting-started.md#how-it-works).

## `shutter-feedback` Boot, Handoff, and Audio Flow

```mermaid
flowchart TD
    A["Camera BootDisk Flag Enabled + Native Card Markers"] -->|"Loads autoexec.bin to staging"| B["autoexec.bin Staging at 0x00800000"]
    B --> C["ML Image Check: Footer 0xE12FFF13 and Whole-Image 32-bit LE XOR == 0"]
    C -->|"Checks pass"| D["R5 2.2.1 ROM Guard at 0xE0100000: u32 Sum == 0x22C94093 over 65536 Words"]
    C -->|"Checks fail"| X["Guard Failure: WFI Park; Camera Startup May Hang"]
    D -->|"ROM mismatch"| X
    D -->|"Guard passed: secondary cores"| E["Secondary Cores Poll RAM Slot 0xDFFC4FA0 for 0xE0100001"]
    D -->|"Guard passed: primary core"| F["Copy Resident to 0x001994B0 + BSS + 4096B Stack; Signal 0xDFFC4FA0"]
    F --> G["Patched Startup Copy + create_wrapper: CamIF 0xE0005B79 / 0xE000D077, Shrink UserPool >= 524304B Free, Call 0xE027DC79"]
    G --> H["init_wrapper Calls Original Canon Init Thumb 0xE010021F"]
    H --> I["Check Context CPSR/0x100C/0x102C; Play Startup WAV via SE_BeepStart Thumb 0xE08B1971"]
    I -->|"Poll 0xE07F14DB / Sleep 20ms 0xE07F1703; Skip B:/R5AUD001.TXT"| J["Register Diagnostic Observer: register_slave 0xE07F1FCB, ACK 0xE07F2575, DebugMsg 0xE080A2D5"]
    J -->|"Property 0x12000003 Diagnostic Only"| K["Create & Start Worker Task: create 0xE047E975 / start 0xE047EA9F (4096B Stack, Priority 19)"]
    K --> L["Worker Sleeps 20ms (0xE07F1703); context = [0x0001259C], count = [context + 0x1A14]"]
    L -->|"Positive Counter Delta in Same Context"| M["Play Shutter WAV via Same Stock API SE_BeepStart Thumb 0xE08B1971 (Busy/Coalesced Shots Drop)"]
```

## `xpan-crop` Drawing, File, and Playback Pipeline

For `--profile xpan-crop`, the primary/secondary boot handoff places resident code at `0x001994B0` and constructs a build-dependent private MMU `TTBR1` root (`22` 4 KiB pages, `40` code patches, `10` L2 tables, `143` witness pages; `23/41/10/145` with either record indicator option) and routes aspect `7` (`16:9` -> `XPan`, `512:189`) across property `0x80040054`, menu vector `0xE38F614C`, Q label `0xE0B5D22C`, live framing `0xE20CFC64`, JPEG/RAW crop (`0xE0CD98DA`, `0xE017B61C`, `0xE098FB2C`), playback Main/tags/cache (`0xE0334E4C`, `0xE03141E4`, `0xE07732BE`, `O+0x34==0`), `fit` (`0xE0710D04`), native `Trim` (`0xE078DE84`), `guide` (`0xE06CBFD6` -> bail `0xE06CC061`), and the automatic-review fix (authority `0xE054C530`, outline `0xE0A956FE`, review descriptor `0xE063FBEE`). The opt-in record indicator adds one counter-only hook at `GUI_SetRecordingState` (`0xE07C6FBC`) and a worker step that submits a generated start and/or stop cue through `SE_BeepStart`. See the complete diagram and invariants in **[xpan.md](xpan.md)** and typed table in **[addresses.md](addresses.md)**.
