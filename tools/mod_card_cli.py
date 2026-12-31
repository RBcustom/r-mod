"""R5 mod card without the window: the same steps and checks as mod_card.py, from a terminal (Mac or Windows).

usage: python3 tools/mod_card_cli.py COMMAND ...      (Windows: py tools\\mod_card_cli.py, as administrator)

  cards                 the SD cards that can be used
  setup CARD            set up a camera for the first time: does the current step of five, then says what to do in the camera
  back                  one setup step back
  card CARD             put the mod on a card, or update it, for a camera that is set up already (--firmware FILE: another copy)
  files FOLDER          only the files AUTOEXEC.BIN and R5AF13..22.BIN, into a folder (a new card also needs the boot markers: use card)
  subjects UPDATE KEY   the extra subjects from your own R6 Mark III update 1.1.2; KEY is a text file with the 32 characters
  update                look for a newer version on GitHub

CARD is the card's folder on a Mac, like /Volumes/EOS_DIGITAL, or its drive letter on Windows, like E.
The mod comes from update.r5 of the latest release, checked like in the program (mod_card_online.py). Progress, the
firmware copy and the backups of the cards' boot areas are in the folder "R5 focus stacking" in your user folder, the
same as the program's, so the two can be used in turn.
"""
import argparse
import sys
from pathlib import Path

import mod_card
import mod_card_online as online


def latest():
    """The newest version we have: the last one fetched, or the one in the latest release."""
    saved = mod_card.HOME / "update.r5"
    try:
        recipe = online.opened(saved.read_bytes())
    except (OSError, online.Offline):
        data = online.download()
        recipe = online.opened(data)
        mod_card.HOME.mkdir(parents=True, exist_ok=True)
        saved.write_bytes(data)
    return online.Updates(mod_card.HOME, recipe)


def ask(question):
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def show(step, texts=mod_card.TEXT):
    title, text, _ = texts[step]
    print(f"\n=== {title} ===\n{text}\n")


def chosen(card):
    """The card as mod_card.py names it, if it is one that can be used."""
    card = card.rstrip(":\\").upper() if len(card.rstrip(":\\")) == 1 else str(Path(card))
    cards = mod_card.removable()
    if card not in cards:
        why = getattr(mod_card.CARDS, "why", "") or "Put in a card that was formatted in the camera."
        raise SystemExit(f"{card} is not a card that can be used. Cards: {', '.join(cards) or 'none'}\n{why}")
    return card


def ejected(card):
    print("You can take the card out now." if mod_card.eject(card) else "Now eject the card before you take it out.")


def needs_program(recipe):
    if recipe["needs"] > mod_card.PROGRAM:
        raise SystemExit(f"Version {recipe['version']} needs a newer copy of this program. Download it from {online.RELEASES}")


def run_setup(args, recipe):
    guide = mod_card.Guide(recipe=recipe)
    step = guide.step
    if step == "done":
        show("done")
        print("The camera is set up. Another card: the command card. To do step 5 again: the command back.")
        return
    if step == "start":
        show("start")
        if ask("I understand, start?"):
            guide.do("")
            show(guide.step)
            print("Then give the same command again, with the card.")
        return
    if not args.card:
        show(step)
        raise SystemExit("Name the card, like: setup /Volumes/EOS_DIGITAL (Mac) or setup E (Windows).")
    card = chosen(args.card)
    print(mod_card.describe(card))
    if step == "enable" and not ask("The camera step after this switches on a setting that stays on for good. Continue?"):
        return
    if step in ("script", "mod") and not ask("Write to this card?"):
        return
    if step in ("script", "enable", "mod") and mod_card.MAC:
        print("Your Mac asks for your password, because the card is written directly.")
    try:
        guide.do(card)
    except mod_card.Problem as e:
        raise SystemExit(f"That did not work.\n{e}")
    if step in ("script", "enable", "mod"):
        ejected(card)
    show(guide.step)


def run_back(args, recipe):
    guide = mod_card.Guide(recipe=recipe)
    guide.back()
    print("Now:", mod_card.TEXT[guide.step][0])


def run_card(args, recipe):
    needs_program(recipe)
    guide = mod_card.ModOnly(recipe=recipe)
    if args.firmware:
        guide.firmware = Path(args.firmware)
    card = chosen(args.card)
    kind, version = guide.on_card(card)
    text, button = (x.format(v=recipe["version"], c=version) for x in mod_card.FOUND[kind])
    print(mod_card.describe(card), "\n" + text)
    if recipe.get("subjects"):
        print("Extra subjects from the R6 Mark III:", "ready, they go on the card." if guide.subjects() else "not added (you can do without).")
    if not ask(f"{button}?"):
        return
    try:
        guide.do(card)
    except mod_card.Problem as e:
        raise SystemExit(f"That did not work.\n{e}")
    ejected(card)
    show("done", mod_card.TEXT_MOD_ONLY)


def run_files(args, recipe):
    needs_program(recipe)
    guide = mod_card.ModOnly(recipe=recipe)
    firmware = Path(args.firmware) if args.firmware else guide.firmware
    if not firmware.is_file():
        raise SystemExit(f"There is no firmware copy at {firmware}. The camera makes one in step 2 of setup.")
    rom = firmware.read_bytes()
    try:
        mod_card.check_firmware(rom, recipe)
        image = mod_card.build(rom, recipe)
    except mod_card.Problem as e:
        raise SystemExit(str(e))
    out = Path(args.folder)
    out.mkdir(parents=True, exist_ok=True)
    (out / "AUTOEXEC.BIN").write_bytes(image)
    guide.subjects_to(out)
    print(f"Version {recipe['version']} is in {out}" + (", with the extra subjects." if guide.subjects() else "."))
    print("A card that has the mod already can take these files. A new card also needs Canon's boot markers: use the command card.")
    print("Please don't share these files: they contain Canon's code.")


def run_subjects(args, recipe):
    guide = mod_card.Guide(recipe=recipe)
    try:
        guide.make_subjects(args.update, Path(args.key).read_text())
    except mod_card.Problem as e:
        raise SystemExit(str(e))
    print(f"The extra files are ready in {guide.home / 'subject files'}. The commands setup, card and files put them on the card.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("cards")
    sub.add_parser("setup").add_argument("card", nargs="?", default="")
    sub.add_parser("back")
    p = sub.add_parser("card")
    p.add_argument("card")
    p.add_argument("--firmware", help="a firmware copy (gang1NN.bin) other than the one the program keeps")
    p = sub.add_parser("files")
    p.add_argument("folder")
    p.add_argument("--firmware")
    p = sub.add_parser("subjects")
    p.add_argument("update")
    p.add_argument("key")
    sub.add_parser("update")
    args = ap.parse_args()
    if args.command == "cards":
        cards = mod_card.removable()
        print("\n".join(mod_card.describe(c) for c in cards) or "No card. " + getattr(mod_card.CARDS, "why", ""))
        return
    try:
        updates = latest()
        if args.command == "update":
            newer = updates.check()
            print(f"Version {updates.recipe['version']}: " + ("new, downloaded and checked." if newer else "this is the latest."))
            return
    except online.Offline as e:
        raise SystemExit(str(e))
    print(f"R5 mod card, version {updates.recipe['version']}")
    {"setup": run_setup, "back": run_back, "card": run_card, "files": run_files, "subjects": run_subjects}[args.command](args, updates.recipe)


if __name__ == "__main__":
    sys.exit(main())
