"""The gate of the cron job regime-inbox-ask: hand the model one question from the GitHub inbox, or keep it asleep.

Hermes runs this before the model (a job with --script): what it prints becomes the prompt's context, and a last line
{"wakeAgent": false} skips the run, so an idle pass costs no tokens. It prints the first mode ask item the owner merged
and nobody took (the same checks as inbox_run.py: origin/main, a pull request merged on GitHub, unchanged, not expired),
after claiming it, so a run that fails is not repeated: if no answer was written within two hours or the box restarted,
inbox_run.py reports the item as interrupted. While the claim cannot be put on GitHub the question waits. One question
at a time. It never fails: on an error the model stays asleep, the reason goes to ops/logs/inbox.log, and inbox_run.py
says when a question has waited for half an hour.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inbox_lib as lib  # noqa: E402
import recover  # noqa: E402

ASLEEP = '{"wakeAgent": false}'

PROMPT = """INBOX ITEM {id}: {title}
Approved by the owner: pull request {pr}, merged on GitHub in {merge}.

--- the item starts here ---
{body}
--- the item ends here ---

How to answer:
1. Work from {root}. ops/RUNBOOK.md holds. Do what the item asks and nothing beyond it.
2. Write the answer as Markdown into the file {answer} with your file tool. Say what you found, with the numbers and
   files behind it, what you could not do, and what you changed. No key, token or secret.
3. Run: sh scripts/py scripts/outbox_write.py {id}
   It checks and masks the text, puts it on GitHub as outbox/{id}.md and has the Telegram line posted. Do not write into
   outbox/ or run git for the answer yourself. If it prints a line starting FAIL, do what the line says.
4. End with exactly [SILENT]. Nothing you reply is posted; only what step 3 takes is read.
"""


def log(text: str) -> None:
    path = recover.ROOT / "ops" / "logs" / "inbox.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as out:
        out.write(f"== {lib.stamp()} gate: {text}\n")


def next_question() -> str:
    """The prompt for the next question, claimed; '' when there is none."""
    tip, down = lib.github_tip()
    if down:
        return ""
    if any(lib.claim_info(d)["mode"] == "ask" and not lib.final(d) for d in lib.claims()):
        return ""  # one at a time
    if tip != lib.known_tip():
        with lib.git_lock(10) as had:
            if not had or lib.fetch():
                return ""
        tip = lib.known_tip()
    items, _, _ = lib.scan(tip)
    line = lib.main_line(tip) if items else None
    for item_id, raw in sorted(items.items()):
        try:
            verdict, _, item = lib.judge(tip, item_id, raw, line)
        except Exception as exc:  # noqa: BLE001 - one item that cannot be judged must not stop the ones after it
            log(f"{item_id}: {type(exc).__name__}: {lib.short(exc)}")
            continue
        if verdict == "wait":
            return ""  # GitHub does not answer: it would not for the next one either
        if verdict != "ready" or item["mode"] != "ask":
            continue  # inbox_run.py answers the refused and the expired
        d = lib.claim(item_id, {**item, "file": lib.file_id(raw)})
        with lib.git_lock(20) as had:
            bad = lib.publish_claim(d) if had else lib.BUSY
        if bad:
            log(f"{item_id} waits, its claim is not on GitHub: {bad}")
            return ""
        lib.begin(d)
        return PROMPT.format(id=item_id, title=item["title"], pr=item["pr"], merge=item["merge"][:10], body=item["body"],
                             root=recover.ROOT, answer=f"ops/inbox_state/{item_id}/answer.md")
    return ""


def main() -> int:
    text = ""
    lock = None
    try:
        lib.load_mask()
        lock = lib.wait_lock(lib.lock_path("inbox.lock"), 75)  # inbox_run.py holds it for a pass, mostly under a minute
        text = next_question() if lock else ""
    except Exception as exc:  # noqa: BLE001 - a gate that fails would wake the model to report it
        log(f"{type(exc).__name__}: {lib.short(exc)}")
    finally:
        if lock is not None:
            lock.close()
    print(text or ASLEEP)
    return 0


if __name__ == "__main__":
    sys.exit(main())
