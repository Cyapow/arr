# arr

Self-hosted media stack on `alien-server` (10.0.0.22). Fourteen containers, all
download traffic forced through AirVPN, Plex deliberately outside the tunnel.

- **[SETUP.md](SETUP.md)** — build the whole thing from a bare Ubuntu box
- **[DECISIONS.md](DECISIONS.md)** — why it is shaped this way, and the things
  that bit us on the way here. Read this before changing anything structural.

## Before you copy this

**`10.0.0.22` is this server's LAN address, not a standard.** Most home networks
use `192.168.0.x` or `192.168.1.x`. All three network values live in `.env` and
nowhere else:

```
LAN_IP=10.0.0.22          # the server       ip -4 addr show
LAN_SUBNET=10.0.0.0/24    # the LAN          usually 192.168.1.0/24
LAN_DNS=10.0.0.1          # the router       ip route | grep default
```

`docker-compose.yml` and every script read them from there. The only other
places the address appears are two settings applied inside apps — Plex's
`allowedNetworks` and Seerr's Plex server address — which SETUP.md covers.

Published ports bind to `LAN_IP` rather than `0.0.0.0` on purpose: it keeps the
web UIs off any other interface. Give the server a static lease — if the address
changes, the ports stop binding and containers fail to start.

## Layout

```
gluetun ─┬─ qbittorrent  nzbget                 downloaders
         ├─ radarr  sonarr  lidarr  prowlarr    indexer + library managers
         └─ bazarr  flaresolverr                subtitles, cloudflare solver

arr bridge ── seerr  arr-dashboard  qui  unpackerr  dozzle  watchtower

host network ── plex
```

The eight containers under `gluetun` share its network namespace. They have no
interface of their own, so if the VPN drops they lose the network entirely —
they fail closed rather than falling back to the default route.

**This is the single most important thing to know when configuring them:** they
reach each other on `localhost`, never by container name. Anything *outside* the
tunnel reaches them at the hostname `gluetun`.

| | |
|---|---|
| Inside the tunnel, talking to a sibling | `localhost:7878` |
| Outside the tunnel (Seerr), talking in | `gluetun:7878` |
| Seerr → Plex | `10.0.0.22:32400` |
| Anything → the LAN | `10.0.0.22:<port>` |

## Web UIs

| Service | URL | Tunnel |
|---|---|---|
| qBittorrent | http://10.0.0.22:8080 | yes |
| NZBGet | http://10.0.0.22:6789 | yes |
| Prowlarr | http://10.0.0.22:9696 | yes |
| Radarr | http://10.0.0.22:7878 | yes |
| Sonarr | http://10.0.0.22:8989 | yes |
| Lidarr | http://10.0.0.22:8686 | yes |
| Bazarr | http://10.0.0.22:6767 | yes |
| FlareSolverr | http://10.0.0.22:8191 | yes |
| Plex | http://10.0.0.22:32400/web | no — deliberate |
| Seerr | http://10.0.0.22:5055 | no |
| arr-dashboard | http://10.0.0.22:3000 | no |
| qui (qBittorrent UI) | http://10.0.0.22:7476 | no |
| Maintainerr | http://10.0.0.22:6246 | no |
| Dozzle (logs) | http://10.0.0.22:8888 | no |

## Storage

Everything lives under one mount (`/dev/sda1`, 2.6T) so imports **hardlink**
instead of copying. An import is instant, costs no extra disk, and the torrent
keeps seeding the same blocks.

| Host | In containers | Plex library |
|---|---|---|
| `/data/content/movies` | `/data/movies` | Films |
| `/data/content/series` | `/data/series` | TV Programmes |
| `/data/content/music` | `/data/music` | Music |
| `/data/content/movies-kids` | `/data/movies-kids` | Kids Movies |
| `/data/content/series-kids` | `/data/series-kids` | Kids TV |
| `/data/content/downloads` | `/data/downloads` | — |

Verify hardlinking is working at any time — a healthy library shows `links=2`
(library + seeding torrent):

```bash
find /data/content/movies -name '*.mkv' -printf '%n %p\n' | head
```

A `1` means Radarr copied instead of linked, and you are storing everything twice.

## Kids routing

A title belongs to the Kids libraries if **either** it was requested in
Seerr by an account listed in `scripts/kids-users.txt`, **or** it carries
the `kids` tag in Radarr/Sonarr — **unless** it carries `not-kids`, which always
wins.

| Want | Do |
|---|---|
| Move something into the kids libraries | tag it `kids` |
| Get something out, that a kid requested | tag it `not-kids` |

`not-kids` is the only way to override a Seerr request. Removing the `kids`
tag cannot undo one, because the request itself is what marks the title.

`scripts/kids-route.py` runs every 10 minutes from cron and moves titles between
root folders to match. It never touches files itself — it changes a title's root
folder through the API with `moveFiles=true` and lets Radarr/Sonarr do the move,
so they keep tracking it. Content lives in exactly one library.

```bash
scripts/kids-route.py --status     # where everything currently lives
scripts/kids-route.py -n           # preview, change nothing
scripts/kids-route.py              # apply
```

## Seeding

Torrents are removed with their files after **10 days** of seeding
(`GlobalMaxSeedingMinutes=14400`, `ShareLimitAction=RemoveWithContent`).

Only safe because imports are hardlinked — the removal drops the
`downloads/complete` path and the library copy survives. Verify with the
`links=2` check above before changing anything about hardlinking.

## Collections

`autoCollectionThreshold=2` is set on both movie libraries, so Plex groups a
franchise once two or more of its films are present. One film is not a
collection — nothing appears until the second arrives.

Radarr → Movies → **Collections** knows the full franchise from TMDb; monitoring
one adds and searches for every missing entry.

## If every download stalls at 0%

Check qBittorrent → any torrent → **Trackers** tab. If the announce endpoints
show `172.18.0.x` or `127.0.0.1` as "Unreachable"/"timed out", qBittorrent has
lost its VPN interface binding — usually after a gluetun reconnect.

```ini
Session\Interface=tun0
Session\InterfaceName=tun0
```

Full explanation in [DECISIONS.md](DECISIONS.md).

## Known gaps

**`MULTi` releases with a non-English default audio track force a transcode on
every client**, including ones that direct play the video fine. Moana arrived as
a German `MULTi` release with `Deutsch` flagged as track 1; selecting English
then trips *"selected audio stream is not the first audio stream"* and Plex
transcodes. Fix is a Radarr custom format scoring `MULTi` / `NORDiC` / `German`
releases down so English-first releases win. Not yet done.

**The PS5 Plex app cannot direct play HEVC**, so every 4K title transcodes on it.
Nothing to fix server-side — it's the app. An Apple TV direct plays them all.

## Downloads nothing claimed

```bash
scripts/misc-sort.py           # show what no *arr app ever imported
scripts/misc-sort.py --apply   # collect it into /data/content/misc
```

A download that imported cleanly is hardlinked into the library, so it has two
or more links. One that was never categorised keeps exactly one and sits
forgotten in `downloads/complete`. This gives those a second home under
`misc/`, findable by hand.

It **hardlinks**, it does not move: moving breaks the torrent, a hardlink costs
nothing, and when qBittorrent later removes the torrent at the inactivity limit
the misc link keeps the data alive. It also means `reclaim.py` then sees two
links and leaves the file alone — keeping something is the way to protect it
from cleanup.

`misc/` is deliberately **not** a Plex library.

## Deleting a title from inside Plex

Plex has had no plugin framework since 2018, so the delete cannot live in Plex's
own UI. Maintainerr gets close: it watches a Plex collection and acts on
whatever you put in it.

**In Plex: open the title, Add to Collection, pick `Remove from Server`.**

Within ~15 minutes Maintainerr imports it, and within ~30 more the collection
handler deletes:

| | |
|---|---|
| Radarr / Sonarr | `DELETE /movie/{id}?deleteFiles=true` — record, files and folder |
| qBittorrent | the matching download |
| Seerr | the request **and** the media record (`forceSeerr`) |

Changed your mind? Take it back out of the collection before the handler runs.
Removing ends membership only — no files are touched.

One collection per library, because Plex collections cannot span libraries:

```
Films           lib 1   movie   plexId 1135
Kids Movies     lib 8   movie   plexId 1137
TV Programmes   lib 2   show    plexId 1138
Kids TV                         none yet — the library is empty, and a custom
                                collection cannot be created without one item
```

Each is a rule group with **no rules**, using Maintainerr's `Custom collection`
option so Maintainerr links to the Plex collection rather than owning it.
Nothing is ever added automatically; the collection only ever holds what you
put there. `deleteAfterDays` is `0`, so an item is eligible at the next handler
run rather than after a waiting period.

```
rules handler      */5  * * * *    notices what you added in Plex
collection handler */10 * * * *    acts on it
```

Worst case is therefore about 15 minutes from Plex to deleted, and that window
is also the only undo: take the title back out of the collection before the
handler runs and nothing happens to it.

### Where you can actually do this

`Add to Collection` is a Plex **web/desktop** feature. The Plex apps on Apple
TV, iOS and Android mostly do not offer it, so the Plex-side flow is a
desktop-browser one in practice.

From a phone, use Maintainerr's own UI instead — it is a web page, so it works
in a phone browser:

```
http://10.0.0.22:6246  ->  Overview  ->  Select items  ->  Add to collection
```

Same collections, same deletion, no dependency on what the Plex client exposes.

Plex also **hides empty collections**, so `Remove from Server` is invisible
until something is in it. Do not work around that by creating a collection of
the same name in Plex: Maintainerr links by stored id, not by name, so a
same-named collection you make yourself is wired to nothing and will silently
never delete anything. See `DECISIONS.md`.

Do not delete the title in Plex first. Adding it to the collection **is** the
delete, and Maintainerr clears it out of Plex as part of the job. Deleting it
by hand first leaves nothing to add, and puts you back to a missing file that
Radarr has to notice on its own.

Impatient? Skip both schedules:

```bash
scripts/purge-now.py           # import from Plex, list what is queued
scripts/purge-now.py --apply   # delete it now
```

It runs the rules, waits for them to finish, then starts the collection
handler. The dry run is the last look you get at the list, and it marks
excluded members as `protected` rather than pretending they are due.

The same two steps by hand, in Maintainerr's UI, in this order:

```
Rules page       ->  Run Rules           imports what you added in Plex
Collections page ->  Handle Collections  runs the action on what is due
```

`Handle Collections` on its own will not pick up something you just added in
Plex — it acts on current members, it does not go looking. `Run Rules` never
deletes anything, so it is always safe to press.

**Maintainerr has no authentication.** Anything that can reach
`http://10.0.0.22:6246` gets a one-click button that deletes media from Plex,
Radarr/Sonarr and Seerr. It is bound to the LAN address only — do not proxy or
port-forward it.

### The anchor

Each collection holds one permanent title, protected by a Maintainerr
exclusion. Without it the collection empties itself, Plex hides empty
collections, and there is nothing left to add titles to. The exclusion has been
tested against a live armed handler run: the anchor was absent from the delete
list while nine other members were processed.

Do not remove the anchor, and do not remove its exclusion. If you do, it is
deleted on the next handler run like anything else.

### Hiding it from the library

The anchor makes the collection visible, which is the point — but it then sits
in the library view next to real collections. Plex's per-collection
**Collection Mode** hides it while leaving its items visible:

```bash
# -1 library default · 0 hide collection · 1 hide items · 2 show both
curl -X PUT "http://10.0.0.22:32400/library/metadata/<ratingKey>/prefs?collectionMode=0"      -H "X-Plex-Token: $PLEX_TOKEN"
```

Set to `0` on all three. Note the endpoint: the section-level
`PUT /library/sections/{id}/all?type=18&collectionMode=0` returns success and
changes nothing — it has to be the collection's own `/prefs`, and a `GET` on
that path 404s even though `PUT` works.

### Why it is built this way

Three things had to be discovered by testing, none of them obvious:

- **A bare collection does not work.** Created through `POST /api/collections`
  it has no `mediaServerId`, so nothing you do in Plex ever reaches it. It has
  to be a rule group with `manualCollection: true`.
- **The link is created, not adopted.** Make a collection in Plex with the
  right name and Maintainerr ignores it — the rule group has to be created
  while that Plex collection already exists, which means seeding it with one
  item first.
- **Order matters.** An item sitting in the collection *before* the rule group
  is linked gets removed by the first sync, because Maintainerr pushes its own
  membership outwards. An item added *after* linking is imported as a manual
  member (`isManual: true`) and kept. That is the whole difference between the
  feature working and silently doing nothing.

Telemetry is off, both in the stored settings and by `TELEMETRY: "off"` in the
compose file, which overrides the stored value whatever it says.

## Keeping the watchlist from re-requesting

```bash
scripts/watchlist-prune.py             # show what is already in the library
scripts/watchlist-prune.py --apply     # take it off the Plex watchlist
```

Seerr's `plex-watchlist-sync` runs **every three minutes** and re-requests
anything on the watchlist it cannot find in Radarr/Sonarr. A watchlist entry
that is never cleared is therefore a standing order, not a wish:

```
delete the film  ->  availability-sync (05:00) notices it is gone
                 ->  watchlist-sync sees an unmet watchlist entry
                 ->  Seerr requests it again, within three minutes
```

That is why deleted titles come back. Clearing the entry once the download has
landed closes the loop, and keeps the watchlist meaning *still want* rather
than becoming a list of things already on the shelf.

A film clears when Radarr has a file. A series clears when Sonarr has every
episode that has **aired**, so a caught-up continuing show comes off the list
while one still waiting on its first episodes stays on.

Only the owner's watchlist — that is the token the server holds. Managed users
each keep their own, which this cannot see.

## Reclaiming disk

```bash
scripts/reclaim.py             # show what would go
scripts/reclaim.py --apply     # delete it
docker compose restart qbittorrent   # release the freed space
```

Deletes completed downloads that nothing else references. It skips anything in the
Radarr, Sonarr **or Lidarr** queues — a finished-but-not-yet-imported download
looks identical to an orphan, and deleting it strands the import. To keep
something instead, hardlink it into `misc/` first with `misc-sort.py`.

The restart is not optional: qBittorrent holds seeded files open, so the kernel
will not release the space until it lets go.

## Day to day

```bash
./vpn-check.sh                     # confirm the tunnel, prove nothing leaks
./update.sh                        # update gluetun + the 8 behind it
docker compose logs -f <service>   # or use Dozzle
```

Watchtower updates plex, seerr, unpackerr and dozzle nightly at 04:00. arr-dashboard is pinned and excluded — see DECISIONS.md. The nine under
gluetun are excluded on purpose — see DECISIONS.md.

A full `docker compose up -d` will **recreate anything Watchtower has updated
since compose last touched it** — the image changed underneath, so compose no
longer recognises the container as its own. Harmless, but it restarts Plex.
Prefer `docker compose up -d <service>` for targeted changes.
