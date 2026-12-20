#!/usr/bin/env python3
"""
Collect downloads that no *arr app ever claimed into /data/content/misc.

A download that imported cleanly is hardlinked into the library, so it has two
or more links. One that was never categorised — wrong name, no matching entry,
a manual grab — keeps exactly one, and sits in downloads/complete where it is
easy to lose.

This gives those a second home under misc/ so they can be found by hand. It is
NOT a Plex library; do not point Plex at it.

It **hardlinks** rather than moves, deliberately:

  - moving breaks the torrent, which matters on private trackers;
  - a hardlink costs no disk at all, both names point at the same bytes;
  - when qBittorrent later removes the torrent and its content at the
    inactivity limit, the misc link keeps the data alive. The file survives
    in misc instead of vanishing.

It also means reclaim.py sees two links and leaves the file alone, which is
the behaviour we want once something has been deliberately kept.

    misc-sort.py            show what would be collected
    misc-sort.py --apply    do it
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from arrlib import queued_paths, is_queued          # noqa: E402

SRC = Path("/data/content/downloads/complete")
DST = Path("/data/content/misc")
MIN_SIZE = 50 * 1024 * 1024      # ignore samples, nfos, screenshots
SETTLE = 2 * 3600                # leave very recent downloads alone


def main():
    apply = "--apply" in sys.argv
    queued = queued_paths()
    DST.mkdir(parents=True, exist_ok=True)

    # inodes already present in misc, so re-runs do not duplicate
    have = {p.stat().st_ino for p in DST.rglob("*") if p.is_file()}

    collected, skipped_q, skipped_new, already = [], 0, 0, 0
    for p in sorted(SRC.rglob("*")):
        if not p.is_file() or p.stat().st_size < MIN_SIZE:
            continue
        st = p.stat()
        if st.st_nlink > 1 and st.st_ino not in have:
            continue                       # already in a library
        if st.st_ino in have:
            already += 1
            continue
        if is_queued(p, queued):
            skipped_q += 1
            continue
        if st.st_mtime > time.time() - SETTLE:
            skipped_new += 1
            continue
        collected.append((st.st_size, p))

    for size, p in sorted(collected, reverse=True):
        target = DST / p.relative_to(SRC)
        print(f"  {size/1e9:6.2f} GB  {p.relative_to(SRC)}")
        if apply:
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                os.link(p, target)

    total = sum(c[0] for c in collected) / 1e9
    print(f"\n  {len(collected)} files, {total:.1f} GB "
          f"{'collected into' if apply else 'would be collected into'} {DST}")
    print(f"  {already} already there · {skipped_q} queued · {skipped_new} too recent")
    if collected and apply:
        print("\n  Hardlinked, so they still seed and use no extra space.")


if __name__ == "__main__":
    main()
