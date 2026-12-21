# Experimental `xpan-crop` Architecture (`2.71:1` XPan Preview & Output)

> [!WARNING]
> **Experimental Source Preview — Original Canon EOS R5 Firmware `2.2.1` Only**
> - `--profile xpan-crop` is **silent by default (no audio)** and disables added shutter playback (`play_shutter = 0`, zero PCM assets or `puff` linked). The headless control/report worker remains active; Canon's own Beep setting is unchanged. The only sounds it can add are the opt-in [movie record indicator](#4-opt-in-movie-record-indicator---record-indicator) cues (`--record-indicator` and `--record-stop-indicator`, both off by default).
> - **Evidence boundary:** Private prior candidate `466ca8fe` (`source_id=c9f06053c82fdfe3`) had user-confirmed immediate black bars on rear LCD landscape first-open playback (`DbgRA127`), live LCD/EVF framing bars, Quick Control `"XPan"` label, `8192x3024` Large JPEG and `8192x5464` CR3 crop `(0, 1220, 8192, 3024)` output, and normal photos without errors.
> - **Private `4838eb81` (`source_id=427bb28d5d188f6b`) normal ▶ playback was reported working in the owner's four-case session on 17 November 2026** (`device in {0, 1}`, `orientation in {0, 2}`, effective `rotation r7 == 0`). Returned diagnostics support projection and guide suppression.
> - **Automatic post-shot review:** the profile now carries the review fix (§3). On private lab build `a7e92a3d` the owner reported, on 18 November 2026, immediate XPan bars with the 16:9 outline hidden for XPan shots only, a stock review for Full-frame shots and bursts, and normal EVF bars. Older builds without the fix (including public `18f2c774`) show the 16:9 outline first. The public `xpan-crop` + `ding` build (`05e9612`) passed a short owner check of this review behaviour on 18 November 2026.
> - **JPEG-only (RAW off) automatic review ([#31](https://github.com/WhiteAvocad0/r-mod/issues/31)): fixed.** The profile steers this review onto Canon's aspect-correct route (§3.1). On 23 November 2026 the owner checked the public release-candidate image `e2e7048d`, which has the same code as this version, on a 128 GB card. A fresh-boot check gave two correct JPEG-only XPan reviews, and a full repeat of a long session ended with three correct ones. One JPEG-only review late in the first long session was stretched; that has not been reproduced and remains an open observation (§3.1). M/S JPEG, bursts and the EVF review keep the stretched stock review.
> - **RAW-only XPan automatic review: bars from the first frame.** A RAW-only XPan shot used to show an unbarred 3:2 frame and get its bars about 0.3 s later at Quick Review; the gate now also counts any RAW bit as XPan (§3.2). Camera evidence is from private lab build-40 on 23 November 2026; the public image with this change has not been checked on a camera, and RAW + M/S JPEG, cRAW and the EVF review were not exercised.

---

## 1. Crop Geometry & Menu Replacement

- **Replaces `16:9` (no extra menu slot):** Hooks Canon's `PROP_IMAGE_ASPECT_RATIO` (`0x80040054`) aspect slot `7` (`16:9`) in live framing, saved JPEG/RAW metadata, playback masking, and the Quick Control (`Q`) / menu indicator.
- **Exact aspect ratio:** `512:189` (`~2.70899:1`), a pixel-aligned approximation of the XPan film frame's `65:24` ratio.
- **Large JPEG output:** `8192 x 3024` pixels (`8192 * 189 / 512 = 3024`).
- **CR3 RAW output:** Full sensor `8192 x 5464` logical canvas with centered crop box `(x=0, y=1220, w=8192, h=3024)` recorded in RAW/IFD crop metadata.
- **Unverified / uncovered qualities & modes:** Other still qualities (M/S/C-RAW and other RAW/JPEG combinations), continuous burst, and movie mode are not certified and require separate test coverage.

### Stored Crop Tags

The relevant MakerNote is **`0x009a` AspectInfo**, five unsigned 32-bit words: `(aspect, width, height, left, top)`. Returned XPan RAW files contain `[7,8192,3024,0,1220]`; the physically cropped JPEGs contain `[7,8192,3024,0,0]`. These match the native playback classifier in `playback_box.c`.

In ExifTool, query **`CroppedImageLeft` / `CroppedImageTop`** for this structure. **`CropTopMargin` belongs to the separate `0x0098` CropInfo structure**; a value of 0 in RAW or 352 in JPEG is not the AspectInfo crop origin. The JPEG CropInfo value was also present in the stock 16:9 comparison. See [ExifTool 13.55's Canon definitions](https://github.com/exiftool/exiftool/blob/13.55/lib/Image/ExifTool/Canon.pm#L7163-L7198). The Canon aspect enum remains 7, so a metadata reader may label it 16:9 even though the stored dimensions carry the wide crop. Third-party RAW-editor crop handling has not been validated.


---

## 2. R5 `2.2.1` End-to-End Pipeline & Addresses

```mermaid
flowchart TD
    Boot["Boot Handoff @ 0x001994B0<br/>22 Patched 4K Pages, 40 Hooks, 10 L2 Tables, 143 Witnesses"] -->|"Replaces 16:9 (aspect = 7)"| Prop["Aspect Property 0x80040054<br/>Menu Vector 0xE3500000 / 0xE38F614C (getter 0xE026AF47)<br/>Q Label 0xE0B5D22C (item 52, str 271 -> 'XPan')"]
    Prop -->|"Live Framing Table 0xE20CFC64"| Live["Live LCD & EVF Framing Bars<br/>frame_native @ 0xE07C3DAA.. / 0xE07F671E / 0xE0392184"]
    Prop -->|"Capture Output"| Saved["Saved Crop & EXIF/IFD<br/>JPEG 0xE0CD98DA / 0xE0CD986C (8192x3024)<br/>ROI 0xE017B61C, AspectRect 0xE098FB2C (0,1220,8192,3024)"]
    Saved -->|"Playback Metadata"| Main["Playback Main 0xE0334E4C & Tags 0xE03141E4 / 0xE0318FD0<br/>Typed IFD [0x44F86000, 0x45003000), O+0x34==0 Ready Guard<br/>Cache 0xE07732BE"]
    Main -->|"Unique Caller 0xE07110FD"| Fit["fit Hook @ 0xE0710D04<br/>Admits dev in {0,1}, ori in {0,2}, r7==0, drawmode==0, cat!=13, clear==0<br/>Owned 184B fit scope + 40B playback_mask_view"]
    Fit -->|"512:189 Unrotated ROI"| Trim["Native Trim Render @ 0xE078DE84 -> 0xE078D2AE -> 0xE05E06A6<br/>LCD 1024x682 (3:2) / EVF 1600x1066 on 1600x1200 (4:3)"]
    Fit -->|"Caller 0xE075B2DF"| Guide["guide Hook @ 0xE06CBFD6<br/>Rechecks device, ori, r7==0, epochs, published ready snapshots, native getters"]
    Guide -->|"Admitted XPan Candidate"| Bail["Branch to Bail @ 0xE06CC061<br/>Skips Stock 16:9 Outline @ 0xE073FBC0"]
    Guide -->|"Declined / Raced"| Stock["Replay Original @ 0xE06CBFE1<br/>Stock Canon Guide & Output Preserved"]
```

### Key Runtime Safety Invariants

1. **No Global Viewport or Direct VRAM Writes:** `fit` (`0xE0710D04`) only updates the caller's `[sp+8]` unrotated source ROI (`[0, 1220, 8192, 3024]` for selector `0`, scaled proportionally for selectors `1` and `2`). Canon's native `GRAPHICS_DrawOneImageForTrimImage` (`0xE078DE84`) handles destination LCD (`1024x682`) and EVF (`1600x1200` / `1600x1066` trim) rendering without stretching.
2. **Playback Readiness & Private View Key:**
   - `playback_native.c` validates `O+0x34 == 0` (`imageState == 0` ready guard) on `MAIN_END` and `CACHE` before admitting a file's `[7, 8192, 3024, 0, 1220]` (RAW) or `[7, 8192, 3024, 0, 0]` (JPEG) crop tuple, avoiding false positives from failed/pending image handles.
   - `ifd_memory.c` admits typed IFD handles in `[0x44F86000, 0x45003000)` with verified L1 supersections (`0x44054402` / `0x45054402`) without weakening generic `frame_memory_data_span` (`< 0x40000000`).
   - `playback_mask_view` (`40` bytes, 8-byte aligned, seqlock-protected) binds `(ready_revision, object_revision, cache_revision, category, device, orientation, rotation=0)`. Any LCD/EVF switch, orientation change, rotation change, or object/cache epoch change between `fit` and `guide` (`0xE06CBFD6`) invalidates the candidate and restores stock behavior.
3. **Admitted vs. Declined Playback Views:**
   - **Admitted (`r7 == 0`, `drawmode == 0`, `category != 13`, `clear_color == 0`):**
     - `(device=0, orientation=0)`: Rear LCD landscape — **hardware-confirmed in prior `466ca8fe` (`DbgRA127`)**
     - `(device=0, orientation=2)`: Rear LCD portrait (Auto-Rotate Off / Computer-Only, effective `r7 == 0`) — **reported working in the owner's normal ▶ session on private `4838eb81`**
     - `(device=1, orientation=0)`: EVF landscape — **reported working in the owner's normal ▶ session on private `4838eb81`**
     - `(device=1, orientation=2)`: EVF portrait (effective `r7 == 0`) — **reported working in the owner's normal ▶ session on private `4838eb81`**
   - **Declined:** `device >= 2` (HDMI/external), `orientation not in {0, 2}` (`1`, `3`, `0x5a`, etc.), active auto-rotation (`r7 != 0`), `drawmode != 0`, `category == 13`, non-black clear color, `O+0x34 != 0`, and legacy `16:9` files.

---

## 3. Hardware Follow-Up and Automatic Post-Shot Review

On 17 November 2026, the owner reported that the instructed four-case first-open normal ▶ session worked: rear-LCD landscape and portrait, then EVF portrait and landscape, plus Full-frame/display-switch checks. This is an aggregate visual report, not an instrumented per-case latency measurement. The returned payload was the exact private `4838eb81` image, not public `18f2c774`.

All four complete playback reports show crop projection and guide suppression. Three first-view reports are complete; one is incomplete at the log ring boundary, so its missing detail remains unknown. Two additional portrait RAW/JPEG pairs were returned, with JPEG dimensions 8192×3024 and full RAW dimensions 8192×5464.

**Automatic post-shot review is a separate path from normal ▶ playback.** Without the fix, the rear LCD shows Canon's 16:9 outline first and XPan bars about one second later (owner report on the `4838eb81` reference, not instrumented). The public `xpan-crop` profile now includes the fix below by default; there is no option to turn it off.

```mermaid
flowchart LR
    Job["scsVramDevelopComplete handler<br/>0xE054C530 (xpan_authority)"] -->|"per shot: JobID, aspect, flags"| Latest["latest-authority seqlock"]
    Start["_DrawAspectLine 0xE0A956FE<br/>SR Undisp redraw (review start)"] -->|"exactly one new event?"| Claim["per-review claim<br/>XPan = aspect 7 and<br/>(flags & 0x101 or flags & 0xF00000)"]
    Latest --> Claim
    Claim -->|"fresh XPan claim"| Hide["outline H/V words zeroed<br/>(this call only)"]
    Claim -->|"fresh XPan claim"| Crop["review descriptor 0xE063FBEE<br/>{0,0,0,0,1024,682} or {0,53,0,53,1024,576}<br/>-> {0,152,0,152,1024,378}"]
    Claim -->|"full frame, burst, stale, none"| Stock["stock review unchanged"]
```

- **Authority (passive).** `xpan_authority` observes the handler that logs `scsVramDevelopComplete(JobID)` and then permits the simple review. It validates the Job handle signature `0xE2083738`, then reads JobID `[obj+0x3C0]`, aspect `[obj+0x14C0]` and image-type flags `[obj+0x19F0]` inside admitted RAM spans, and publishes them as the single latest record.
- **Gate.** The review starts at the SR Undisp redraw (`Background_Draw` caller `0xE0A957CB` from `0xE05FDF6D`, SR flag `[0x17268] == 1`, display `0`, force `1`). That review claims the newest event only if exactly one event arrived since the previous review. A burst gives `MULTIPLE` and the stock review. The claim is XPan only for aspect `7` with a Large JPEG (`flags & 0x101`) or any RAW bit (`flags & 0xF00000`, §3.2). A newer event during the review revokes it; leaving SR closes it.
- **Outline.** For an admitted XPan claim, a matching rear-LCD call (GUI aspect `[[0x171DC]+0x18C0] == 7`, Canon's own decision H=1/V=0) gets its two caller-local decision words zeroed, so Canon takes its own no-line path. The 10-byte prologue is replayed exactly.
- **Descriptor crop.** At the completed `0xE063FBEE` copy for caller `0xE063BECF`, an active, kind-0, 1024x682 descriptor with exactly the full-source tuple (any RAW shot) or exactly Canon's stock 16:9 letterbox tuple `{0,53,0,53,1024,576}` (JPEG only) gets three words changed, giving the centred `512:189` band (378 of 682 rows). Any other descriptor, and every refused gate decision, leaves it untouched.
- **Diagnostics.** Decisions are kept as `.bss` counters only. No report rows are emitted and the lab's per-decision diagnostic records are not ported.
- **Scope and limits.** Verified on the private lab build only (see the evidence note above). Bursts deliberately keep the stock review (no bars), and an in-review redraw after a newer shot falls back to stock. Other qualities and modes follow the same unverified/declined list as playback. The public `xpan-crop` + `ding` build passed a short owner check on 18 November 2026.

### 3.1 JPEG-only review ([#31](https://github.com/WhiteAvocad0/r-mod/issues/31))

With RAW off, the simple review (SR) shows the bars, then Canon's Quick Review (QR) redraws the saved `8192x3024` JPEG through the playback fit (`0xE0710D04`, caller `0xE071106E`, category `7`, selector `0`) and leaves it stock (result `0`, region `{0,0,0,0}`). The caller then picks its draw route from its 5th argument, kept in `r8`:

- `r8 == 1` (`0xE0711116 cmp.w r8,#1`): `0xE078DDC8`, whose renderer places the decoded buffer by Canon's five-class aspect table (3:2, 4:3, 16:9, 1.896:1, 1:1). A `2.71:1` buffer lands in the 1:1 row, which is the vertical stretch. This route also caps the decode at about 4 MB (`2048x756` was observed).
- otherwise: `0xE078DD3E`, which draws the whole decoded buffer aspect-correct inside the review viewport, the route the RAW + JPEG review takes.

The fix, in three parts that need no new hook, page or witness:

1. **Letterbox.** The review crop above also accepts Canon's 16:9 tuple of the JPEG-only review, so SR shows the same XPan band.
2. **Review token.** Each applied crop records which review it was for: a letterbox crop keeps the gate claim's ordinal, a full-source crop clears it. The SR flag has already closed the claim when QR draws, so the fit asks `xpan_review_gate_event_current` instead. It admits only while that shot is still the newest authority event, a Job of aspect `7` with a Large JPEG and no RAW bit (`flags & 0xF00000 == 0`). The check only reads. The token lasts for that shot's QR redraws and ends at the next shot.
3. **Route.** The fit admits exactly that QR call: frame and view checks as for RAW_L, selector `0`, category `7`, object and cache `JPEG_L [7,8192,3024,0,0]`, `8192x3024`, plus the token. Canon's native getters refuse a region for a JPEG that is already the crop, so the store is never made and fit still returns Canon's `0`. When Canon's result is `0`, the stock region is all zero, the object and view are unchanged, and the caller's `r8` is `1`, `fit_end` writes `0` into the `r8` word of our own trampoline frame (`scope + 184 + 8 + 4*8`). `restore_cpu` reloads it, and the caller takes `0xE078DD3E`. Nothing else is written. `r8` is read only at `0xE0711116` and restored by the caller's own `ldmia` at `0xE071115C`; these three words (`0xE071107C`, `0xE0711116`, `0xE071115C`) are pinned in `playback-mask-hooks.json` and lie in the fingerprinted guard page `0xE0711000`.

**Evidence boundary.** The public release-candidate image `e2e7048d` (`--record-indicator ding --record-stop-indicator dong --screenshot rate`) was owner-checked on a 128 GB card on 23 November 2026. Every object of this version's build with those options compiles to the same code; only the source digest text differs. This exact image was not separately camera-run.

- **First session:** everything else worked, but one JPEG-only XPan review, late in a long session, was stretched. It has not been reproduced since. It remains an open observation.
- **Fresh-boot check:** two JPEG-only XPan photos, both reviewed correctly.
- **Full repeat of the long session:** boot, a movie, two 3:2 photos, screenshots with the automatic INFO, a joystick cancel, RATE in ▶, two quick RAW+L XPan photos, then three JPEG-only XPan photos. The owner reported everything working.

Private lab builds 37 (`6b8da720`) and 39 carry the same fix plus logging. Their logs on the owner's camera showed the steered draw route on every JPEG-only XPan review, after screenshots, after two RAW+L XPan photos and in movie mode; build-37 also logged an `8192x3024` decode. The public port drops the lab's diagnostic recorders. Other option combinations are hardware-untested with this change.

**Expected to stay stretched (stock review):**

- **M and S JPEG** XPan without RAW: the gate needs a Large JPEG or a RAW bit, so there is no claim, no letterbox and no token.
- **Bursts:** more than one new shot per review gives `MULTIPLE` and the stock review.
- **EVF review:** the EVF review descriptor is not the cropped kind, so it never arms the token (untested on a camera).
- Any review the gate refuses, and a QR redraw after a newer shot.

### 3.2 RAW-only review

**Before.** The gate counted only a Large JPEG (`flags & 0x101`) as XPan. A RAW-only XPan Job carries only RAW bits (Canon's RAW decoder `0xE058B386` emits `0x100000`, `0x200000`, `0x400000` or `0x800000`; the JPEG decoder `0xE058B562` emits values below `0x10000`), so its review opened `NOT_XPAN`. Canon's simple review then showed the full sensor at 3:2 with no bars and possibly its 16:9 outline. The bars arrived only at Quick Review, about 0.3 s later, from the playback fit's existing RAW_L region (`[7,8192,3024,0,1220]`, the CR3 display image, admitted without the gate). That was a late letterbox, not a stretch.

**Fix (always on in `xpan-crop`, no option, no new hook, page or witness).** The gate's XPan test is now aspect `7` and (`flags & 0x101` or `flags & 0xF00000`). The RAW test is Canon's own: at `0xE0840D84` the SR descriptor code loads `[CF0+0xD00]` and `0xE0840D88 tst.w r0,#0xF00000` forces selector `0`, the full 3:2 tuple `{0,0,0,0,1024,682}`, for any RAW bit. The review crop already accepts that tuple and stores the band `{0,152,0,152,1024,378}`, which matches the Quick Review region (`1220/5464 x 682 = 152`). So the outline is hidden and the band shows from the first SR frame, then Quick Review keeps it through the unchanged RAW_L fit.

- **Unchanged:** aspect `7` is still required, the single-shot claim, `MULTIPLE`, `STALE` and close rules, the crop, the fit and the 60-byte profile.
- **JPEG review token unchanged.** `xpan_review_gate_event_current` keeps its own test (aspect `7`, a Large JPEG bit, no RAW bit), so a RAW claim never arms the JPEG-only route of §3.1. A full-tuple crop also clears the token. These are two independent locks.
- **Also newly banded at SR (by design):** cRAW and RAW + M/S JPEG XPan shots, since any RAW bit counts and their reviews show the RAW display image. An aspect-7 shot with only an M/S JPEG bit stays `NOT_XPAN`.
- **Host tests:** `tests/test_xpan_raw_review.py` runs the real gate, authority and crop against fake memory: each RAW bit and RAW + other JPEG bits are claimed and banded; RAW-only at other aspects and aspect 7 without a Large JPEG or RAW bit stay stock; the token refuses every RAW bit; bursts and newer events behave as before. `python3 -B tests/test_xpan_raw_review.py --mutations` counts a mutation as caught only when a test assertion fails.

**Evidence boundary.** On 23 November 2026 the owner ran private lab build-40, which carries the same gate change plus lab diagnostics. RAW + L XPan and JPEG-only XPan reviews stayed correct, two RAW-only XPan shots showed the bars from the first frame with no delay, and a RAW-only 3:2 shot kept the stock review. The public image with this change has not been checked on a camera. RAW + M/S JPEG, cRAW and the EVF review were not exercised on a camera. The on-camera flags value of a RAW-only Job was not recorded; the RAW bit values come from the ROM decoder. If an aspect-7 RAW Job's CR3 tuple were ever not `[7,8192,3024,0,1220]`, Quick Review would stay 3:2 after a banded SR frame: a brief mismatch, not a fault (not observed).

### 3.3 Preview and thumbnail in the JPEG ([#34](https://github.com/WhiteAvocad0/r-mod/issues/34))

An XPan JPEG carries two small copies of the picture: a preview (MPF, 1920×1080 in stock `16:9`) and a 160×120 thumbnail. File browsers, some phone apps and the camera's own grid view show these instead of the photo. Up to v0.4.0-preview.1 the lower third of both held old memory.

**Cause (Canon's code).** Canon makes both from one 1920×1080 picture. A resize step fills that picture from the photo, reading the stock `16:9` height of 4608 rows (or the same part of a quarter-size copy). The XPan crop fills only 3024 of them, so the small picture holds the photo in its first 708 rows and old memory below.

Canon has two complete sets of these steps (path table `0xE20BF084`). On the owner's R5 the JPEG of a RAW+JPEG photo used the first set, and JPEG-only photos did not.

| Step | First set | Second set |
|---|---|---|
| Resize the photo into the small picture | `0xE0CD95EA` | `0xE01672AC` |
| Small picture into the thumbnail | `0xE0CD870A` | `0xE0CD89E8` |
| Small picture into the preview JPEG | `0xE0CD8C50` | `0xE0CD8D50` |

**Fix (always on in `xpan-crop`).** The same three changes in both sets:

- **Resize:** nothing changes, but the mod notes which small picture holds an XPan photo (Large, with the photo's aspect code 7, exactly what the crop itself requires). A stock photo in the same memory clears the note.
- **Preview:** the encoder gets a copy of its `16:9` settings with the real height, so the preview is **1920×704**, the photo's own shape.
- **Thumbnail:** the resize reads 696 rows and writes 58 rows from row 31. Canon clears only its own bars (rows 0–14 and 105–119), so the mod clears rows 15–30 and 89–104, 10 KB in Canon's thumbnail buffer, through the memory window Canon opens at power-on. If that window or buffer isn't as expected, the thumbnail stays as Canon makes it.

**Not touched.** The full-size JPEG, the RAW, and the preview inside a CR3. HDR shooting modes use a different encoder and were not looked at.

**Evidence.** Two earlier versions ran on the owner's R5 on 16 December 2026 and were never released:

- `8b076e41` drew bars into the small picture. RAW+JPEG came out right; JPEG-only photos, a burst included, were unchanged.
- `f68191f4` changed the first set's readers. The RAW+JPEG preview was 1920×704 and right, but its thumbnail had white bars, and JPEG-only photos were unchanged.

The version here covers both sets and clears the bars. Each step was started from Canon's own path table in an emulator, with the linked mod on top: both sets, every path kind and buffer, other sizes and ratios, and a burst with stock photos in it.

Image `1fedc1c0` then ran on the owner's R5 on 16 December 2026. One RAW+JPEG XPan photo, one JPEG-only XPan photo and a burst of 10 (JPEG only, Continuous Low) all had a 1920×704 preview and a thumbnail with 31 black rows above and below, both showing the same picture as the photo. A `3:2` photo in between kept its stock 1620×1080 preview. The owner reported the grid view correct. The scene was soft, with little detail. Not checked with this version: High-speed Continuous, HDR modes, other cameras. Photos taken with an older version keep their broken previews, because those are saved in the file.

### 3.4 Ratio set in the camera (`--crop-ratio camera`)

Opt-in, off by default. **Passed an owner check on one R5 on 20 December 2026 (image `e3e81f4a`).** How to build and use it: [usage.md](usage.md#crop-ratio-set-in-the-camera---crop-ratio).

There are five presets, each a ratio and a name. At the first start they are XPan 2.71, 2.99, 4.00, 2.00 and 2.39 to 1.

**Choosing one.** Press **INFO** for the next preset: in the Quick Control (`Q`) screen with live view, with XPan chosen at the aspect ratio item, or in the menu page Cropping/aspect ratio on the XPan row. The label or the line of text on the page shows the name and the ratio. The XPan button itself shows the ratio (`2.34`); at 2.71 it keeps the word XPan.

**Changing one.** On that menu row, press the trash button. Canon's on-screen keyboard opens, and the text changes the preset in use:

| You type | Result |
| --- | --- |
| `21:9 Cinema` | ratio and name |
| `21:9` | new ratio, no name (shown as "Crop") |
| `Cinema` | new name, same ratio |

The ratio can be `65:24`, `21:9` or `2.39`. A name starts with a letter and has up to 8 characters. Finish with MENU or OK. Ratios from 1.79:1 to 4:1 are taken, to the nearest 16 rows; for anything else, or while a photo is being saved, the preset stays and the line says so once. `Busy (n)` gives the reason: 1 the presets are not read yet, 2 recording, 3 a photo in work, 4 a photo being processed in the camera, 5 another task was changing them.

**After power-off.** The presets and the one in use are kept in `RMOD.CFG` (512 bytes) in the root of the SD card. It is written two seconds after the last change, when the camera is idle, and read once, about 5 seconds after the start. Until then the ratio is 2.71:1 and the presets can't be changed. Delete the file to get the first five back. The presets belong to the card, not to the camera.

- **Geometry.** The width stays 8192 and the crop stays centred. A height is a multiple of 16 from 2048 (4.00:1) to 4592 (1.78:1); 4608 is Canon's own `16:9`. One `struct crop_geometry` holds what the hooks need for a height (`crop_ratio.c`).
- **One photo, one ratio.** The hooks run at different moments of a photo, so the whole set changes with one store, and only while Canon's job state (`0xA0D4`, `0xA0D8`) is `0`. It is nonzero from the start of a photo until its file is written, for a burst until the last one. Recording and the GUI develop state block a change too. An INFO press while the camera is busy does nothing.
- **Live view** asks for its rows again for every frame, so nothing has to be redrawn by the mod.
- **Playback** reads the ratio from each file's own AspectInfo, so photos of different ratios can be mixed. The automatic review uses the ratio the photo was developed with.
- **Key and label.** In the Q screen, one hook at its event handler `0xE0B44620`. Canon does nothing with INFO on this item, and every event still goes to Canon. Canon redraws a label only when its string id changes, so the mod clears the id Canon keeps (`0x3C260`) and calls that screen's own refresh.
- **Buttons.** The XPan picture is one entry of the mod's picture table (`menu_native.c`). Canon looks the entry up for every draw (`0xE026AD98`), so the mod draws the digits into a slot behind the table and points the entry at it (`crop_icon.c`). Six slots for five presets: stepping never writes a slot again, and the one in use is never written. The Quick Control screen draws a button again only when its state changed, so the mod sets the kept state of the aspect item (`0x3C424`, 12 words) and of the XPan option (`0x192070`, 9 entries) to Canon's own "hidden" before the refresh. The info screen without live view keeps a state too (`0x22364`) and is drawn before the presets are read, so every change clears that word as well. In the menu it calls the page's own function for that row (`0xE0BC5FDE`) and the dialog's drawing (`0xE07C8328`), which Canon calls only after its own events.
- **Keyboard.** A keyboard type tells Canon which setting the text belongs to. The mod opens type 17 (`0xE09AE492`), which belongs to none: Canon's store function `0xE09B1096` only writes a line to its debug log for it. A hook there copies the text before Canon frees it; a hook at the page's callback `0xE0BC6284` opens the keyboard, reads the copy when the page is on top again, and takes INFO on the XPan row (the page itself does nothing with INFO). The text line comes through the string getter the Q label already uses. Everything else on the page goes on to Canon unchanged.
- **Stored presets.** The mod's worker task does both, never Canon's GUI task. A file that isn't exactly the mod's (size, magic, version, sum, valid heights and names) is ignored and left alone. If a photo is in work when the file is read, its presets wait. After a failed write the mod tries again only at the next change. The file calls are those of `--screenshot`. The file is `RMOD`, version `2`, `struct crop_settings` (the preset in use, then five times a 16-bit height and 10 bytes of name) and a sum in the last word.
- **Evidence.** Image `e5e28cba` (the INFO steps only) on the owner's R5, 17 December 2026: five steps with bars and label on the screen and in the viewfinder, RAW+JPEG at 4.00, 2.00 and 2.99 (a burst of 10, with INFO pressed while it was saving), JPEG only at 2.39, and a 3:2 control. All 14 photos had the right size, RAW crop, preview and thumbnail. In the grid, Canon shows lines for any RAW photo and the thumbnail's bars for a JPEG, at 2.71 too. Image `1ceb3091` (typed ratio, not stored), the same day: text line, trash, keyboard, `21:9` with bars and label, `1:1` refused with its message, a JPEG-only photo at 1.85 with the right size, preview and thumbnail, half-press and power-off with the keyboard open, 2.71:1 at the next start, the artist text in the photos unchanged. Later that day the same image took two photos at 2.34 (8192×3504, one of them RAW+JPEG) with the right size, RAW crop, preview and thumbnail. Image `7889a750` (ratio kept), the same day: a typed 2.34 and a 2.39 chosen with INFO were both back after power-off, a photo taken straight after the start was 2.71 and one nine seconds later 2.39, and a power-off right after a change gave no error. That image lost the typed ratio when INFO was pressed before the file was read (found in the card's `RMOD.CFG`). The presets replaced the typed sixth ratio after that, and no change is taken before the file is read. Image `073c0609` (five presets with names) on 20 December 2026: steps 1 to 5 with INFO, `21:9 Cinema` and the name `Panorama` alone, both readable in full in the menu and the Quick Control screen, both back after power-off with INFO pressed straight after the start, and a RAW+JPEG photo of 8192×3504 with the same RAW crop. Its menu line changed only after leaving the page, and the XPan button kept the word XPan. Image `21713527` (ratio on the button) the same day: the menu line, its picture and the Quick Control button follow INFO and a typed ratio, and 2.71 shows XPan again. After power-off the button showed XPan until live view was opened. A preset at 1.85 was then reported to refuse typed ratios. `16:9` was one of them, which is outside the range; whether a ratio inside the range was refused too is not known. The menu now gives its reason and also takes a text that arrives after the page. Image `e3e81f4a` the same day: on that preset `2.39` was taken, `16:9` refused with its message and `1.85` taken; the button showed 1.85 after power-off without live view; a RAW+JPEG photo of 8192×4432 had the right RAW crop, preview and thumbnail.
- **Limits.** Photos taken at another ratio show without the XPan bars in playback of a build without this option. Processing a RAW in the camera after changing the ratio was not looked at.

## 4. Opt-In Movie Record Indicator (`--record-indicator`)

`--record-indicator {off,ding,chirp2,2k150loud}` adds issue [#14](https://github.com/WhiteAvocad0/r-mod/issues/14)'s start cue on the Movie REC press, and `--record-stop-indicator {off,dong}` its stop cue once per ended take. They are independent and both default to `off`. Both can also be built without the XPan crop, with `--profile extras` (see [usage.md](usage.md#extras-without-xpan---profile-extras)). With both `off`, none of the parts below is linked and admission checks exactly the default pages; either one links all of them except the other cue's buffer. Usage, cues and the evidence boundary are in [docs/usage.md](usage.md#movie-record-indicator---record-indicator).

```mermaid
flowchart LR
    Press["handleMovieButton<br/>BL 0xE0B0B87E (LR 0xE0B0B883)"] -->|"r0 = 1"| Hook["rec_state_entry @ 0xE07C6FBC<br/>reads old RecState [0x16DD4]<br/>old 0 -> new 1: rec_press_seq++<br/>2 -> 3 from LR 0xE0B0BD2D: take confirmed<br/>-> 0 after a confirmed take: rec_stop_seq++"]
    Idle["any GUI_SetRecordingState(0)<br/>(14 ROM idle callers)"] -->|"r0 = 0"| Hook
    Hook -->|"replays 8-byte prologue"| Orig["GUI_SetRecordingState resumes 0xE07C6FC5"]
    Worker["XPan worker, every 20 ms"] --> Step["rec_tone_step<br/>publish once, one cue pending or in flight,<br/>preflight, submit, observe"]
    Step -->|"start: SE id 2, AudioCtrl in {1,4,5}<br/>stop: SE id 2, RecState 0, AudioCtrl in {1,4}"| Beep["SE_BeepStart 0xE08B1971"]
```

- **Hook (counter only).** The 8-byte `GUI_SetRecordingState` prologue `10b5 0446 0346 0321` has no PC-relative instruction and no interior branch target. The hook increments two counters (REC presses, ended takes) and keeps one latch: a take is confirmed by the normal start `2 -> 3` from LR `0xE0B0BD2D` and ends at the next idle (`0`) set from any caller, once. It touches no audio. Its page (`0xE07C6000`) and two guard pages (`0xE0A98000`, the RecState accessor; `0xE0B0B000`, the movie-button callers) are admitted through `record_indicator_code_fingerprints` in `config/xpan_target_contract.json` and checked again at boot as source witnesses.
- **Cue buffers.** `tone_gen_fill` renders each selected cue once on the first worker tick into its own 32-byte-aligned BSS buffer (`rec_tone_cues` lists them; an unselected cue is all zero). Every buffer is cleaned before any descriptor pointer is set, and nothing is written again. Any fault leaves every pointer at 0.
- **Submission.** The preflight is a port of `audio.S`'s readiness and dependency checks with one change: AudioCtrl states 1, 4 and 5 are admitted (5 is audio recording). SE id 2 skips the PCM worker's "Movie Playing" gate. A busy speaker or another AudioCtrl state is retried for up to 10 ticks; then the cue is dropped. A start cue still pending outside RecState `{1, 2, 3}` is dropped and never replayed. The stop cue is submitted only while RecState is `0` and only in AudioCtrl states 1 and 4: its own retry mask always waits out state 5 (the record path) within the same 10 ticks.
- **One cue at a time.** Only one cue is pending or in flight. Events that arrive while a cue is observed are counted and dropped, never queued. An ended take drops a pending start cue, and a new press drops a pending stop cue; when both land in one tick the newer press wins. Without a start cue the worker never reads the press counter, and without a stop cue it never reads the ended-take counter.
- **Observation.** The step follows ABeep's phase and recognises its own buffer by pointer and byte count: settled, stopped (cut by a Canon sound), rejected (confirmed on a second tick) or timeout after 25 ticks. A timeout disables further cues until power-off.
- **Capacity.** With either or both cues the build has `41` hooks, `23` pages, `10` L2 tables and `145` source witnesses. The default build has `40/22/10/143`. Each selected cue reserves its own buffer (24,000 bytes for `ding` or `dong`); the linked check refuses an image below Canon's heap floor.

Not ported from the private lab build: the 2-cue A/B start rotation, the `request`/`confirmed` start triggers, per-attempt before/after report rows and the movie-limit diagnostic. Changed from it: the stop cue may be selected without a start cue, and it always waits out AudioCtrl state 5 (the lab build did so only with the `press` and `request` triggers).

## 4b. Opt-In One-Press Screenshot (`--screenshot`)

`--screenshot {off,rate}` (default `off`) adds issue [#15](https://github.com/WhiteAvocad0/r-mod/issues/15)'s one-press screenshot: RATE in ▶ saves a 2400×1600 JPEG of the whole screen through Canon's own Resize job and JPEG encoder; RATE in live view or a menu saves the screen and makes the JPEG in ▶, through an INFO press the camera posts 2 s after ▶ opens (or INFO by hand), and an XPan photo is replaced by the last good photo of the session. It adds three hooks (GUI dispatch `0xE04A8028`, ShtVfxEncJpg_Encode `0xE0CCB284`, INDEV_DevelopEnd `0xE0549258`), whose pages and the pages of every Canon function the feature calls are admitted through `screenshot_code_fingerprints` only when it is selected. A screenshot build has `37` hooks, `23` pages and `11` L2 tables (`38/24/11` with the record indicator); with `off`, none of it is linked. Use, sounds, files and the evidence boundary are in [docs/screenshot.md](screenshot.md).

## 5. Build-Time ROM Derivation & Diagnostic Verification

`python3 tools/build.py --profile xpan-crop` embeds **no Canon ROM pages or binaries** in the repository. Instead, `tools/contracts.py` (`admit_xpan_rom_with_provenance`) first verifies:

- Exact `64 MiB` dump size and `0xE0100000..0xE0140000` word-sum `0x22C94093`
- All `25` base R5 `2.2.1` code fingerprints + `7` startup patch opcodes
- All `156` XPan 4 KiB code/table pages, `3` boot MMU table slices (`0xE0000080`, `0xE0003800`, `0xE0004840`), `40` hook windows (plus `3` pages and `1` hook with `--record-indicator` and/or `--record-stop-indicator`, and `25` pages and `3` hooks with `--screenshot rate`), the `3,360`-byte framing table (`0xE20CFC64`), and the `968`-byte stock menu vector resource (`0xE38F614C`)

Only after those immutable checks pass does the builder derive into `--output`:
- `target-page.bin` (`0xE0100000` virgin boot shadow page)
- `frame-row/frame_row_constants.h` (projected `1600/2439` display rows from `0xE20CFC64`)
- `menu-vector.bin` (`680`-byte `"XPan"` OpenVG resource combining stock `0xE38F614C` timeline/style envelope with clean-room `xpan_font.json`)
- `feature-targets.h` / `feature-config.h` (page checksums and `40` hook patches, `41` with the indicator)

After building, you can optionally export and verify all host C models and ELF layouts against your build directory:

```sh
python3 src/experimental/xpan/tools/make_q_label_runtime_contract.py build/my-r5-xpan
```

Diagnostic KUWA RAM exports (`DbgRA*.bin`, `262,144` bytes) from developer sessions can be decoded offline against `build/my-r5-xpan/framing-runtime-contract.json`:

```sh
python3 src/experimental/xpan/tools/playback_log.py path/to/DbgRA001.bin --contract build/my-r5-xpan/framing-runtime-contract.json
```
