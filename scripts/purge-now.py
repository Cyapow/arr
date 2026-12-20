#!/usr/bin/env python3
"""
Run the Plex "Remove from Server" deletion immediately, instead of waiting.

Adding a title to the `Remove from Server` collection in Plex is the whole
delete: Maintainerr notices it on the next rule run and deletes it on the next
collection run. Those are scheduled, so the normal path takes a few minutes.
This does both right now.

    purge-now.py            show what is queued, delete nothing
    purge-now.py --apply    import from Plex, then delete

What `--apply` deletes, for every member of those collections:

    the media files, and the Radarr/Sonarr record and folder with them
    the matching download in qBittorrent
    the Seerr request and its media record

None of that is reversible. The dry run exists so you can see the list first;
to cancel something, take it back out of the collection in Plex.
"""

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from arrlib import HOST                      # noqa: E402

M = f"http://{HOST}:6246"


def call(path, body=None, method="GET"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(M + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.read().decode()
    except urllib.error.HTTPError as e:
        sys.exit(f"Maintainerr said HTTP {e.code}: {e.read().decode()[:300]}")
    except Exception as e:
        sys.exit(f"cannot reach Maintainerr at {M} ({e})")


def wait_for_rules(limit=180):
    """Rule runs are fire and forget, so poll rather than guess."""
    deadline = time.time() + limit
    while time.time() < deadline:
        time.sleep(3)
        st = json.loads(call("/api/rules/execute/status"))
        if not st.get("processingQueue") and not st.get("executingRuleGroupId"):
            return True
    return False


def members():
    out = []
    for c in json.loads(call("/api/collections")):
        page = json.loads(call(f"/api/collections/media/{c['id']}/content/1"))
        for it in page["items"]:
            title = (it.get("mediaData") or {}).get("title", "?")
            size = it.get("sizeBytes") or 0
            out.append((c, title, size))
    return out


def main():
    apply = "--apply" in sys.argv

    # Pull in anything added from Plex since the last scheduled run.
    call("/api/rules/execute", {}, "POST")
    if not wait_for_rules():
        sys.exit("the rule run did not finish in time -- nothing was deleted")

    queued = members()
    if not queued:
        print("  nothing in the Remove from Server collections")
        return

    for c, title, size in queued:
        print(f"  {'DELETING' if apply else 'would delete'}  {size/1e9:6.2f} GB  "
              f"{title}   (library {c['libraryId']})")
    total = sum(q[2] for q in queued) / 1e9

    if not apply:
        print(f"\n  {len(queued)} items, {total:.1f} GB. Re-run with --apply to delete them.")
        print("  To cancel one, remove it from the collection in Plex.")
        return

    call("/api/collections/handle", {}, "POST")
    print(f"\n  handler started on {len(queued)} items, {total:.1f} GB")
    print("  It is fire and forget -- watch Maintainerr's logs for the outcome:")
    print("      docker logs -f maintainerr")


if __name__ == "__main__":
    main()
