# Extra subjects from your own R6 Mark III firmware

Trains, planes, horses, the *Auto* subject and the learned tracker use detection models that Canon made for the EOS R6 Mark III. They are Canon's, so they are not in this project, not in the program and not in any release. You make the files yourself, on your own computer. Everything else in the mod works without them.

**Experimental.** These models were not made for the EOS R5. They were tried on one camera. The mod reads them from the card at every start; the camera's own firmware is not changed. Without the card the camera is as before.

## What you need

- An EOS R5 with firmware 2.2.1 that has the mod already.
- Canon's update file for the EOS R6 Mark III, **version 1.1.2** (`R6311200.FIR`). Search the web for "EOS R6 Mark III firmware update 1.1.2". The tool checks the file and refuses every other version and any file that was changed.
- The key that opens Canon's update file: 32 characters. It is not in this project. It is in the public code of [CrazyLantern](https://github.com/UUhiteCat/R52-Setsuna), a mod for the EOS R5 Mark II: [this line](https://github.com/UUhiteCat/R52-Setsuna/blob/15073a928653cd58d128e083e5e609a6b3a80233/tools/fw132_fir.py#L18). There are two keys on that line. You need the second one: the 32 characters between the quotes after `2:`. Please don't post the key in the issues here.
- Windows 10 or 11.

Check for yourself whether Canon's terms and the law where you live allow this.

## With the program

Open *R5 mod card*, press **Add** next to *Extra subjects from the R6 Mark III*, choose the update file and fill in the key. The ten files are made and checked, and go on the card together with the mod. Your key is kept on your own computer (`key.txt` in the folder *R5 focus stacking* in your user folder), so you fill it in once. Nothing is sent anywhere.

## With Python

```
python tools/subject_files.py R6311200.FIR OUTPUT_DIR --key KEYFILE
```

`KEYFILE` is a text file with the 32 characters. Copy the files `R5AF13.BIN` to `R5AF22.BIN` to the card, next to `AUTOEXEC.BIN`.

The tool only saves files that are exactly like the tested ones. Please don't share them, or a card with them.

Thanks to the people behind [CrazyLantern](https://github.com/UUhiteCat/R52-Setsuna), whose public work shows how Canon's update files are opened. They are not involved in this project; please don't send them questions about it.
