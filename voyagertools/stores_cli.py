#!/usr/bin/env python3
"""
Module: voyagertools/stores_cli.py
Purpose: Add a shared folder of the storage server to the 3D store settings
         from a terminal on this machine, with the same checks as Add place
         in the Stores pane (stores_pane.add_place): the folder's volume is
         found, the driver's write test must pass on it, and only then is it
         saved at the end of its list. Without --apply nothing is tested or
         saved: the command says what it found and the sentence that applies it.
Inputs:  the store settings file places3d.json through the path library
         layout3d; the driver's login for the volume search and the write test.
Outputs: one save of places3d.json through layout3d.save_settings, signed
         with the initials given; lines on standard output. Exit 0 done or
         dry run, 1 refused, 2 bad arguments.

Run from the clone root with the desktop's interpreter:
    python -m voyagertools.stores_cli add-place --share <name> --role finished --reserve-gb 1000 --initials LO
    python -m voyagertools.stores_cli add-place ... --apply --confirm "Add <name> to the finished list."
"""
from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Sequence

from . import stores_pane

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_BAD_ARGUMENTS = 2
INITIALS_PATTERN = re.compile(r"^[A-Z]{2,4}\Z")
LINE_INITIALS = "Initials are two to four letters."
LINE_DRY_RUN = "Dry run: nothing was tested or saved."


def confirm_sentence(share: str, role: str) -> str:
    """The sentence --confirm must carry, word for word, before a place is saved."""
    return f"Add {share} to the {role} list."


def _initials(value: str) -> str:
    """The initials upper-cased; a StoresError when they are not two to four letters."""
    clean = value.strip().upper() if isinstance(value, str) else ""
    if not INITIALS_PATTERN.fullmatch(clean):
        raise stores_pane.StoresError(LINE_INITIALS)
    return clean


def _parser() -> argparse.ArgumentParser:
    """The command line: one action, add-place."""
    parser = argparse.ArgumentParser(prog="python -m voyagertools.stores_cli", description=__doc__.split("\n\n")[0])
    actions = parser.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add-place", help="add a shared folder to a store's list")
    add.add_argument("--share", required=True, help="the shared folder's name as DSM shows it")
    add.add_argument("--role", required=True, choices=stores_pane.SERVER_ROLES, help="the list it joins")
    add.add_argument("--reserve-gb", required=True, type=int, help="room in GB always left free on it")
    add.add_argument("--initials", required=True, help="who saves, two to four letters")
    add.add_argument("--apply", action="store_true", help="test the folder and save it")
    add.add_argument("--confirm", default="", help="the sentence the dry run prints")
    return parser


def add_place_command(args, say: Callable[[str], None]) -> int:
    """Dry run or apply of add-place; every refusal is one sentence and saves nothing."""
    try:
        initials = _initials(args.initials)
        share, role = stores_pane._share(args.share), stores_pane._role(args.role)
        stores_pane._reserve_gb(args.reserve_gb)
        sentence = confirm_sentence(share, role)
        if not args.apply:
            found = stores_pane.add_place(share, args.reserve_gb, role, initials, dry_run=True)
            say(found["line"])
            say(f'{LINE_DRY_RUN} To save it, repeat with --apply --confirm "{sentence}"')
            return EXIT_OK
        if args.confirm != sentence:
            say(f'Nothing was saved: --confirm must be exactly "{sentence}"')
            return EXIT_REFUSED
        answer = stores_pane.add_place(share, args.reserve_gb, role, initials)
    except stores_pane.StoresError as exc:
        say(f"Refused: {exc}")
        return EXIT_REFUSED
    except (ImportError, OSError, RuntimeError) as exc:
        # The path library turns its own write failure into a refusal, so any of these happened before the save.
        why = " ".join(str(exc).split())[:300] or type(exc).__name__
        say(f"The command stopped ({type(exc).__name__}: {why}); nothing was saved.")
        return EXIT_REFUSED
    say(f"{answer['line']} Its write test passed on {answer['root']}; saved by {initials}.")
    return EXIT_OK


def main(argv: Sequence[str] | None = None, say: Callable[[str], None] = print) -> int:
    """Parse the command line and run the action; returns the exit code."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return EXIT_OK if exc.code == 0 else EXIT_BAD_ARGUMENTS
    return add_place_command(args, say)


if __name__ == "__main__":
    sys.exit(main())
