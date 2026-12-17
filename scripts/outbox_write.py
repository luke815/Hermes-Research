"""Put the model's answer to a mode ask inbox item on GitHub as outbox/<id>.md.

  sh scripts/py scripts/outbox_write.py <id>              the answer is ops/inbox_state/<id>/answer.md
  sh scripts/py scripts/outbox_write.py <id> --file PATH  another file inside the repository, not in outbox/

The model writes a text file; this script does the rest, so no model runs git for it: it checks that the item was
handed to the model by inbox_gate.py and has no answer yet, masks keys, commits outbox/<id>.md on top of origin/main and
pushes it (scripts/inbox_lib.py publish). inbox_run.py posts the Telegram line on its next pass, and pushes the answer
if GitHub or a running recover was in the way here. outbox/ in this checkout is only a copy that a merge brings, so a
text written there is refused, and put back before main is merged (recover.restore_outbox). Prints one OK or FAIL line.
An answer that comes after the item was reported as interrupted is still taken, and says so.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inbox_commands  # noqa: E402  safe_path
import inbox_lib as lib  # noqa: E402

MAX_ANSWER = 300_000  # characters


def write(item_id: str, file: str) -> str:
    """The OK line; ValueError with what to do otherwise. The caller holds inbox.lock."""
    d = lib.state_dir() / item_id
    c = lib.claim_info(d)
    if not lib.ID.fullmatch(item_id) or c["mode"] != "ask" or not lib.taken(d):
        raise ValueError(f"{item_id} is not a question that was handed to you; nothing is written")
    end = lib.final(d)
    late = end.get("status") == "interrupted"
    if end and not late:
        raise ValueError(f"{item_id} already has its answer ({lib.outbox_path(item_id)}); stop here")
    if file:
        instead = f"write the answer to ops/inbox_state/{item_id}/answer.md and run this again without --file"
        try:
            path = inbox_commands.safe_path(file)
        except inbox_commands.Refused as exc:
            raise ValueError(f"{exc}; {instead}") from None
        if lib.recover.ROOT.resolve() / lib.OUTBOX in path.parents:
            raise ValueError(f"{lib.OUTBOX}/ is written by this script only; {instead}")
    else:
        path = d / "answer.md"
    if not path.is_file():
        raise ValueError(f"there is no file {file or path.relative_to(lib.recover.ROOT)}; write the answer there, then "
                         "run this again")
    text = lib.printable(path.read_text(encoding="utf-8", errors="replace")).strip()
    if not text:
        raise ValueError("the answer is empty; write it, then run this again")
    blind = lib.load_mask()
    if blind:
        raise ValueError(f"{blind}; tell the owner")
    if len(text) > MAX_ANSWER:
        text = lib.mask(text)[:MAX_ANSWER] + f"\n\n(cut here: the answer was over {MAX_ANSWER:,} characters)"
    if late:
        text = "This answer came after the item had been reported as interrupted.\n\n" + text
    lib.finish(d, "answered", {}, text, "answered" + (", late" if late else ""))
    with lib.git_lock(30) as had:
        bad = lib.push_final(d) if had else lib.BUSY
    where = lib.outbox_path(item_id)
    return f"OK   {where} is on GitHub" if not bad else f"OK   {where} is saved; the next inbox pass pushes it ({bad})"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("id")
    ap.add_argument("--file", default="")
    a = ap.parse_args(argv)
    lock = lib.wait_lock(lib.lock_path("inbox.lock"), 120)
    if lock is None:
        print("FAIL the inbox is busy; run this again in a minute")
        return 3
    try:
        print(write(a.id, a.file))
        return 0
    except (ValueError, OSError) as exc:
        print(f"FAIL {lib.short(exc, 400)}")
        return 1
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
