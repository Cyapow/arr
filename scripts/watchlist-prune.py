#!/usr/bin/env python3
"""
Take things off the Plex watchlist once they are actually in the library.

Seerr runs `plex-watchlist-sync` every three minutes and will re-request
anything still on the watchlist that it cannot see in Radarr/Sonarr. So a
watchlist entry that is never cleared behaves like a standing order:

    delete the film  ->  availability-sync notices it is gone
                     ->  watchlist-sync sees an unmet watchlist entry
                     ->  Seerr requests it again, within three minutes

Clearing the entry once the download has landed closes that loop. It also
keeps the watchlist meaning "still want", rather than becoming a pile of
things already on the shelf.

What counts as "in the library":

  film    Radarr has a file for it.
  series  Sonarr has a file for every episode that has aired. A continuing
          show that is caught up therefore comes off the list; one still
          waiting on its first episodes stays on.

Only the account whose token the server holds is pruned -- the owner's
watchlist. Managed users and shared accounts each keep their own, and this
script cannot see those.

    watchlist-prune.py            show what would be removed
    watchlist-prune.py --apply    remove it
"""

import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from arrlib import ARR_DIR, APPS, HOST, api_key          # noqa: E402

PREFS = ARR_DIR / "config/plex/Library/Application Support/Plex Media Server/Preferences.xml"
DISCOVER = "https://discover.provider.plex.tv"

m = re.search(r'PlexOnlineToken="([^"]+)"', PREFS.read_text()) if PREFS.exists() else None
if not m:
    sys.exit(f"no PlexOnlineToken in {PREFS} -- is Plex claimed?")
TOKEN = m.group(1)

HEADERS = {
    "X-Plex-Token": TOKEN,
    "Accept": "application/json",
    # Plex wants a client identity on Discover calls; without one some
    # endpoints answer 401 rather than saying what is missing.
    "X-Plex-Product": "arr-housekeeping",
    "X-Plex-Client-Identifier": "arr-housekeeping",
}


def plex(path, method="GET"):
    req = urllib.request.Request(DISCOVER + path, headers=HEADERS, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
    return json.loads(body) if body.strip().startswith(b"{") else {}


def arr(app, path):
    port, ver = APPS[app]
    req = urllib.request.Request(f"http://{HOST}:{port}/api/{ver}{path}",
                                 headers={"X-Api-Key": api_key(app)})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def library_index():
    """external id -> (have_it, description), for everything the *arr apps track.

    Exits rather than returning half an index: a missing app would make items
    look absent from the library, and absent is the state that keeps them on
    the watchlist. Failing loudly is the safe direction here, but say so.
    """
    index = {}
    try:
        for mv in arr("radarr", "/movie"):
            have = bool(mv.get("hasFile"))
            for scheme, val in (("tmdb", mv.get("tmdbId")), ("imdb", mv.get("imdbId"))):
                if val:
                    index[f"{scheme}://{val}"] = (have, "in Radarr" if have else "no file yet")
        for sr in arr("sonarr", "/series"):
            st = sr.get("statistics") or {}
            aired, got = st.get("episodeCount", 0), st.get("episodeFileCount", 0)
            have = aired > 0 and got >= aired
            note = f"{got}/{aired} aired episodes"
            for scheme, val in (("tvdb", sr.get("tvdbId")), ("imdb", sr.get("imdbId"))):
                if val:
                    index[f"{scheme}://{val}"] = (have, note)
    except Exception as e:
        sys.exit(f"cannot read the library ({e}) -- refusing to touch the watchlist")
    return index


def watchlist():
    return plex("/library/sections/watchlist/all").get("MediaContainer", {}).get("Metadata", [])


def external_ids(rating_key):
    md = plex(f"/library/metadata/{rating_key}?includeGuids=1")
    items = md.get("MediaContainer", {}).get("Metadata") or [{}]
    return [g["id"] for g in items[0].get("Guid", [])]


def remove(rating_key):
    q = urllib.parse.urlencode({"ratingKey": rating_key})
    plex(f"/actions/removeFromWatchlist?{q}", method="PUT")


def main():
    apply = "--apply" in sys.argv
    index = library_index()

    items = watchlist()
    done, waiting, unknown = [], [], []
    for it in items:
        rk, title, typ = it.get("ratingKey"), it.get("title"), it.get("type")
        if not rk:
            unknown.append((title, "no ratingKey"))
            continue
        try:
            ids = external_ids(rk)
        except urllib.error.HTTPError as e:
            unknown.append((title, f"metadata HTTP {e.code}"))
            continue
        hit = next((index[i] for i in ids if i in index), None)
        if hit is None:
            unknown.append((title, "not tracked by Radarr/Sonarr"))
        elif hit[0]:
            done.append((rk, title, typ, hit[1]))
        else:
            waiting.append((title, hit[1]))

    for rk, title, typ, note in done:
        print(f"  {'removed' if apply else 'would remove'}  {typ:5}  {title}  ({note})")
        if apply:
            try:
                remove(rk)
            except urllib.error.HTTPError as e:
                print(f"      FAILED: HTTP {e.code} {e.reason}")

    print(f"\n  {len(items)} on the watchlist · "
          f"{len(done)} {'removed' if apply else 'ready to remove'} · "
          f"{len(waiting)} still waiting · {len(unknown)} not matched")
    for title, why in waiting + unknown:
        print(f"      kept: {title} ({why})")


if __name__ == "__main__":
    main()
