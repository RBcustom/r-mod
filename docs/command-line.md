# R5 mod card from the command line

Everything the program *R5 mod card* does, without its window: for a Mac without the app, for scripts, or when the window does not start. It is the same code (`tools/mod_card.py`, and `tools/mod_card_mac.py` on a Mac), so the same checks protect the card and the camera.

You need Python 3.10 or newer and this repository. Nothing else.

```
python3 tools/mod_card_cli.py cards
python3 tools/mod_card_cli.py setup /Volumes/EOS_DIGITAL
```

On Windows: `py tools\mod_card_cli.py setup E`, in a terminal that runs as administrator.

## Commands

| Command | What it does |
|---|---|
| `cards` | The SD cards that can be used. |
| `setup CARD` | Set up a camera for the first time. Each time it does the current step of five, then says what to do in the camera. Give the same command again after each camera step. Steps 1 to 4 need a card of 4 to 32 GB. |
| `back` | One setup step back. |
| `card CARD` | Put the mod on a new card, or update a card that has it. For a camera that is set up already. Don't format a card that has the mod: photos and settings stay. |
| `files FOLDER` | Only the files `AUTOEXEC.BIN` and `R5AF13.BIN` to `R5AF22.BIN`, into a folder. Enough for a card that has the mod already; a new card also needs Canon's boot markers, so use `card` for that. |
| `subjects R6311200.FIR KEYFILE` | The extra subjects from your own R6 Mark III update ([subject-files.md](subject-files.md)). |
| `update` | Look for a newer version on GitHub. |

`CARD` is the card's folder on a Mac (`/Volumes/EOS_DIGITAL`) or its drive letter on Windows (`E`).

The mod comes from `update.r5` in the latest release, checked like in the program. Progress, the firmware copy and the backups of the cards' boot areas are kept in the folder *R5 focus stacking* in your user folder, the same as the program's, so you can use the program and the command line in turn.

On a Mac, writing the card's boot area asks for your password in Apple's own window (`authopen`), as in the program.

Please don't share the firmware copy, the subject files or a finished card: they contain Canon's code.
