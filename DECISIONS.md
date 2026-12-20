# Decisions and gotchas

Why the stack is shaped this way, and the things that actually went wrong while
building it. Most entries exist because the obvious approach failed.

---

## Architecture

### Everything downloads through gluetun; Plex does not

The eight containers under `network_mode: service:gluetun` have no network
interface of their own. If the VPN drops they lose connectivity entirely rather
than falling back to the default route — they fail closed, which is the point.

Plex is deliberately on the host network with your real ISP address. Putting it
behind the VPN breaks GDM local discovery, forces remote access through Plex's
relay, and adds latency to every stream. It serves your own media; there is
nothing to hide.

**Consequence you will hit constantly:** containers sharing gluetun's namespace
address each other as `localhost`. Anything outside reaches them as `gluetun`.
`10.0.0.22` does not work from inside — that address is on the far side of the
tunnel.

### Watchtower excludes the gluetun group

Recreating gluetun destroys the network namespace its eight children are
attached to. Watchtower brings them back in the wrong order, with no network.
Compose understands the dependency graph; Watchtower does not. Hence the
`com.centurylinklabs.watchtower.enable=false` labels and `update.sh`.

`containrrr/watchtower` is unmaintained (last release 2024). Using the
`nickfedor/watchtower` fork — same env vars, drop-in.

### One filesystem, so imports hardlink

`/data/content` is a single mount. Radarr imports by hardlink: instant, no extra
disk, and the torrent keeps seeding the same blocks. Split downloads and media
across two mounts and hardlinking fails *silently* — every import becomes a copy
and you store everything twice.

`links=2` on a library file is the proof it is working.

---

## Kids libraries: three attempts

### Attempt 1 — automatic by content rating. Abandoned.

Sort by Radarr/Sonarr `certification`, mirror anything rated PG-13 or below.

Failed on metadata quality, not logic. **Bluey returns no certification at all**
from TVDB, so the most obviously child-appropriate show on television was
excluded. **Sheriff Country is TV-14**, so a police procedural was included. No
threshold fixes data that is simply wrong or missing.

### Attempt 2 — manual tag, hardlink mirror. Abandoned.

Tag `kids` in Radarr/Sonarr; hardlink tagged titles into `movies-kids`.

Worked correctly and cost no disk, but a kids title appeared in **both**
libraries by design. Parents saw it in Films, kids in Kids Movies, one copy on
disk. Rejected because the duplication wasn't wanted.

It also ran into Plex's empty-library protection (below).

### Attempt 3 — move between root folders. Current.

`kids-route.py` changes a title's **root folder** through the API with
`moveFiles=true`. Radarr/Sonarr perform the move and keep tracking the title.

**Never move an *arr-managed file yourself.** The app marks the title missing and
re-downloads it. Routing through the API is the whole trick.

A move within one filesystem is a rename, so the inode is preserved and the
hardlink qBittorrent seeds from stays valid. Verified: 53 files still `links=2`
after the migration.

Selection is the union of: requested in Seerr by an account in
`kids-users.txt`, or tagged `kids` in the app — minus anything tagged
`not-kids`.

The exclusion tag exists because the union alone is one-way. A title pulled in
by a Seerr request cannot be removed by untagging: the request is what
marks it, so the next run moves it straight back. Without `not-kids` the only
escapes were deleting the request or removing the account from
`kids-users.txt`.

---

## Things that broke

### Seerr "Tag Requests" is incompatible with current Radarr

Enabling it generates tags of the form `1 - username`. Radarr rejects any
label containing spaces:

```
"errorMessage": "Allowed characters a-z, 0-9 and -"
```

The failure is not cosmetic — the tag is created *before* the movie is added, so
**every request fails to reach Radarr** and sits at PROCESSING forever. Leave the
setting off. `kids-route.py` reads requesters from the Seerr API instead,
joining on `externalServiceId`.

### Plex Home managed users cannot use Seerr

They have no plex.tv login — no username, no email, no password — so Plex OAuth
has nothing to authenticate and Import Plex Users returns an empty list. Not a
bug and not fixable by configuration.

Options were a real Plex account per child (an email each, invited as a friend)
or a **local Seerr account**. Local won: no extra Plex accounts, and the
Seerr and Plex identities don't need to match because routing keys off the
Seerr user.

### Plex refuses to purge a library that has gone completely empty

Deleted files stayed in the Kids libraries. Ordinary scan, forced deep scan and
Empty Trash all did nothing, with `autoEmptyTrash=1` and the folders mounted and
readable.

This is deliberate: a library that scans as entirely empty is assumed to be an
unmounted drive, not a deletion. Fix is to delete and recreate the section, or
keep at least one title in it.

### Paths pasted without clearing the field

Two separate instances, both silent:

```
Session\DefaultSavePath=/config/Downloads/    /data/downloads/complete
InterDir=    ${MainDir}/incomplete
```

qBittorrent treated the first as one path. NZBGet treated the second as
*relative* because of the leading spaces, and created a directory literally named
with four spaces containing a nested `data/downloads/incomplete` tree.

Clear the field before typing. Both apps rewrite their config on exit, so stop
the container before editing config files by hand.

### DNS fails intermittently under download load

Seerr logged `getaddrinfo EAI_AGAIN plex.tv` and `EAI_AGAIN
…plex.direct`, breaking Plex scans and the plex.tv user lookup at random.

Measured, at 282 Mbit/s inbound:

| resolver | 1 try | 3 tries |
|---|---|---|
| router 10.0.0.1 | 4 failures / 40 | 0 / 20 |
| cloudflare 1.1.1.1 | 7 failures / 40 | — |

Cloudflare failing *more* than the router ruled out a bad upstream: outbound UDP
is simply lossy while the link is saturated, and DNS has no delivery guarantee.
No interface errors, no conntrack pressure.

It only surfaced on **cache misses** — systemd-resolved answers cached names in
1ms — which is why it looked random. Alpine's musl resolver is less forgiving
than glibc's, which is why Seerr was hit hardest.

Fixed with `dns_opt: timeout:2, attempts:5` plus a second nameserver on the
bridge containers. 40/40 under identical load afterwards. Containers behind
gluetun use gluetun's own resolver and were never affected.

### Every torrent stalled at 0% after a gluetun reconnect

Symptom: eight torrents "stalled with no connections", zero bytes, nothing in
`downloads/incomplete`, 8 kbit/s on the wire. VPN healthy, disk fine, tracker
reachable from inside gluetun.

The tracker tab was the only place the real cause was visible:

```
https://aither.cc/announce/…   Not working   timed out
  127.0.0.1:64723              Unreachable
  [::1]:64723                  Unreachable
  172.18.0.5:64723             Not working   timed out
```

qBittorrent had no interface binding, so it announced from `172.18.0.5` —
gluetun's **bridge** address. gluetun's policy routing has:

```
100:  from 172.18.0.5 lookup 200
```

Anything sourced from that address leaves via `eth0`, where gluetun's firewall
drops it. The tunnel was never broken: `ip route get 1.1.1.1` resolved to `tun0`
correctly, and a request made *by gluetun itself* reached the tracker fine. Only
qBittorrent's bound socket took the wrong path.

Fixed with `Session\Interface=tun0` / `Session\InterfaceName=tun0`.

Two traps worth remembering:

**It starts after a reconnect, not at first run.** The exit IP had moved
(`184.75.208.66` → `.26`). Everything worked before that, so it presents as the
trackers having gone down.

**The evidence points at the wrong culprit.** All the stalled torrents came from
one private tracker and all the completed ones from another, which looks
conclusively like an indexer problem. It was not: private torrents have DHT and
PeX disabled, so with announces failing they have no fallback and show zero
peers, while the other tracker's downloads had merely finished *before* the
reconnect. The first diagnosis here — that a small tracker had no seeders for
30 GB 4K remuxes — was wrong, and fitted the visible pattern perfectly.

This was also a **leak**: unbound, qBittorrent could send peer traffic from the
bridge address, outside the tunnel. Binding by interface name closes that and
acts as a kill switch — no `tun0`, no binding, no traffic.

### `docker compose up -d` recreates containers Watchtower has updated

A full `up -d` after a compose edit recreated plex, dozzle and watchtower even
though `docker compose config` rendered byte-identical before and after. The
tell was image age: all three had images newer than the original pull;
seerr and unpackerr, whose images had not changed, were untouched.

Watchtower had replaced them. It recreates a container with the new image, but
the result no longer matches compose's own record of it, so compose takes it
back on the next full `up`. Harmless — config is in volumes — but it restarts
Plex mid-stream. Use `up -d <service>` for targeted changes.

### Radarr renames files but not folders

Changing `movieFolderFormat` and running the rename command renames files only.
Folders are recomputed when a title *moves*, so re-assert each title's existing
root folder with `moveFiles=true` to pick up the new folder names.

Sonarr additionally had **season folders disabled**, leaving every episode loose
in the series directory. `seasonFolder=true` applies to new imports only; a
`RenameSeries` pass afterwards relocates existing files.

### qui + qBittorrent 5.x: "status code: 204: unexpected status code"

qui connected to qBittorrent and reported `login error; status code: 204`.
It reads as an auth failure and is not one.

qBittorrent 5.2.3 answers `/api/v2/auth/login` with **204 No Content** on
success. qui v0.3.0 only accepts `200 Ok.`, so a perfectly good login looks
like an error. Proof that the credentials were fine: the same endpoint returns
`401 Unauthorized` for deliberately wrong ones, and `403` for an unauthenticated
API call — so 204 could only mean accepted.

Fixed by running qui v1.x. Do not pin below v1.

**Finding the right tag needed two corrections.** `GET /v2/<repo>/tags/list`
is paginated: the default page returned 100 tags whose highest semver was
v0.3.0, which is how qui got written off as an early v0.x project. Asking for
`?n=1000` gave v1.23.0. Even that was short — qui's own startup log then
announced v1.36.1. When a registry tag list sets the version expectation, page
it fully, and prefer what the application reports about itself.

### Lidarr speaks /api/v1, the others /api/v3

`reclaim.py` guarded itself by reading the *arr queues, so it would never
delete a download awaiting import. It only asked Radarr and Sonarr. Querying
Lidarr the same way returns **404**, which parses as an empty queue rather than
an error — so a Lidarr download sitting at links == 1 would have been read as an
orphan and deleted, exactly the failure the queue check existed to prevent.

Never triggered only because the music library is empty.

Both scripts now share `scripts/arrlib.py`, which records the API version per
app and **exits** rather than returning a partial answer if any queue cannot be
read. A guard that silently covers two apps out of three is worse than no
guard, because it reads as safe.

### A stale ghcr.io credential looks exactly like a private registry

`docker pull ghcr.io/autobrr/qui` failed with `error from registry: denied` on
every tag, for a month. The obvious reading — the package is private, or needs a
GitHub PAT — was wrong, and it blocked installing qui twice.

Walking the pull chain by hand with `curl` and an anonymous token showed the
registry serving everything happily:

```
tags/list            200
manifest (index)     200
manifest (amd64)     200
config blob          200
docker pull          denied        <- even by digest
```

The registry was never refusing. `~/.docker/config.json` holds an `auths` entry
for `ghcr.io`, so the Docker client sent that credential instead of pulling
anonymously, and GHCR rejected it. Anything needing no auth at all fails, while
`curl` succeeds because it never sees the token.

Pulled with an isolated empty config, which leaves the real one untouched:

```bash
mkdir -p /tmp/anon-docker && printf '{}' > /tmp/anon-docker/config.json
DOCKER_CONFIG=/tmp/anon-docker docker pull ghcr.io/autobrr/qui:v0.3.0
```

**The credential was deliberately not removed**: `ghcr.io/docwrightio/*` images
on this host may depend on it. The proper fix is to `docker login ghcr.io` with
a current PAT, or `docker logout ghcr.io` if nothing private is needed. Until
then, any anonymous ghcr.io pull — including `docker compose pull` for qui and
flaresolverr — needs the `DOCKER_CONFIG` workaround.

The lesson: when a registry says `denied`, check whether the client is sending
credentials before concluding the image is private.

### Deleting a download by link count can kill a pending import

`links == 1` means no other path references the file, which usually means the
library copy is gone and the download is an orphan. It also describes a download
that has **finished but not yet been imported** — there is no library hardlink
yet because Radarr has not made one.

Deleting two of those (Self/less, The Cycle) left Radarr stuck on *"qBittorrent
is reporting missing files"* at 0%, with the films back in the missing list. The
fix was to remove the queue entries with `blocklist=false` (the releases were
fine — we deleted them) and re-search.

`scripts/reclaim.py` now asks both apps what is in their queues and refuses to
touch those paths, and aborts entirely if either queue cannot be read rather
than guessing.

Two more traps in the same job:

- **qBittorrent holds seeded files open**, so the kernel does not release the
  space on unlink. Deleting 208 GB freed 186 GB; the rest arrived only after
  `docker compose restart qbittorrent`. Removing the torrent in qBittorrent
  instead frees it immediately.
- **`BT_backup` keeps stale `.fastresume` files** for torrents qBittorrent has
  already removed, so counting files there overstates what is loaded — it read
  28 when the UI showed 12. A restart rewrites the directory and clears them.
  The UI is authoritative; the directory is not.

### Jellyseerr became Seerr (October 2026)

The project was renamed upstream. `fallenbagel/jellyseerr` reports its version as
literally `2.7.3-deprecated` and stops there; the successor is
`seerr-team/seerr`, currently v3.5.0.

Migration is genuinely automatic — point the new image at the same config
directory and it converts in place. All 104 requests, both user accounts and
both *arr connections carried over untouched. Three things are not automatic:

- **It runs as `node` (uid 1000), not root.** Jellyseerr ran as root and had left
  19 root-owned files in the config directory, including the sqlite database.
  Without `chown -R 1000:1000` the new container cannot write and fails on boot.
- **The image ships no init process.** `init: true` in compose, or zombie
  processes accumulate.
- **The Plex server setting reverted** to the `plex.direct` hostname with SSL,
  undoing the switch to a literal IP. That hostname is exactly what produced the
  intermittent `EAI_AGAIN` scan failures, so it had to be re-applied after
  migrating. Worth re-checking any setting you had deliberately changed.

The official docs give the image as `ghcr.io/seerr-team/seerr:latest`, which did
not resolve; `seerr/seerr:latest` on Docker Hub does, and carries
`org.opencontainers.image.source = github.com/seerr-team/seerr`, so provenance
checks out.

v3.5.0 also changed the library API: `GET /settings/plex/library` no longer
accepts `sync` or `enable` parameters. Use `POST /settings/plex/library/sync`
and `PUT /settings/plex/library/{id}` instead.

### Seerr API quirks

- `PUT /settings/radarr/{id}` fails with 400 if `id` is in the body
- `POST /settings/plex` rejects `name`, `machineId` and `libraries` as read-only
  — send only `ip`, `port`, `useSsl`
- After deleting and recreating Plex libraries, Seerr keeps the **old
  section ids** until `GET /settings/plex/library?sync=true`. It silently scans
  nothing in the meantime.

### Careful with `preventSearch`

Used to suppress downloads while testing request routing. A crashed script left
it enabled, and the next cleanup faithfully restored that wrong value — Radarr
accepted requests but never searched. If requests sit with no download activity,
check it.

---

## Deliberate trade-offs

**arr-dashboard is pinned and excluded from Watchtower** — unlike the other
bridge containers. Its release history includes upgrades that require a manual
database migration (v2.20.0 needed `db:push`), so an unattended 04:00 update
could leave it broken until someone noticed. The media path is unaffected either
way; it is a read-and-control UI, not part of the download pipeline.

It reaches qBittorrent only through autobrr/qui as a "federated peer". qui is
now installed (step 14), so torrents are visible too.

**Seeding removed after 10 days, with content** — `RemoveWithContent` sounds
destructive and is not, *given hardlinks*: the downloads path and the library
path are the same inode, so removal drops one link and the library keeps the
data. This setting is load-bearing on hardlinking staying enabled. If someone
ever turns off *Use Hardlinks instead of Copy*, this quietly becomes a library
shredder for anything imported afterwards.

The limit is global — qBittorrent has no per-tracker share limits — so a private
tracker demanding longer than 10 days needs a per-torrent override.

**`GlobalMaxSeedingMinutes` does not mean ten calendar days.** It counts time
actually spent seeding, which accrues far more slowly: torrents added on
23 September had logged only 7.9 days of seeding time by 24 October. The limit
therefore never fired, nothing was reclaimed, and `/data` filled to 0 bytes
twice — once on 30 September and again on 24 October.

`GlobalMaxInactiveSeedingMinutes=10080` (7 days) was added alongside it. Inactivity
is the signal that actually matters — a torrent nobody has downloaded from in a
week is just holding disk — and it is measured in real elapsed time, so it fires
when you expect. Seven days also clears the usual 72-hour private-tracker
minimum before anything is removed.

**`TranscoderCanOnlyRemuxVideo=0`** — set to `1` initially, on the assumption
that every client here handles 4K natively. That assumption was wrong and it was
reverted.

The PlayStation Plex app cannot direct play HEVC, and 46 of 56 files in the
library are 4K HEVC. Every one of them failed on the PS5 with *"the server has
reached its configured limit for maximum simultaneous video transcodes"* — a
badly worded message, since no limit was reached; the transcode was forbidden.

Two lessons worth keeping:

- The setting is a **permission, not a mode**. At `0` Plex still prefers direct
  play and only transcodes as a last resort, so a capable client (Apple TV) is
  unaffected. There is no need to flip it back when a better client arrives.
- The error message points at the wrong thing entirely. When diagnosing, read
  the MDE lines in `Plex Media Server.log` — they name the real reason
  (`no direct play video profile exists for http/mkv/hevc`, `selected audio
  stream is not the first audio stream`).

**There is no such thing as 4K H.264.** UHD Blu-ray mandates HEVC, so a client
that cannot decode HEVC cannot play 4K at all — the library confirms it: 46 files
at 4K, all HEVC; 10 at 1080p, all H.264. "Grab an H.264 version instead" is only
ever a choice to drop to 1080p, and with it HDR. Codec is not the quality
variable here; resolution and dynamic range are.

**`4K + 1080p fallback` over stock `Ultra-HD`** — 2160p-only means titles with no
4K release are silently never grabbed. Remux-2160p excluded at 60–90 GB each;
2.6 TB holds roughly 70–100 4K films versus 400+ at 1080p.

**Kids content lives in exactly one library** — no duplication, at the cost of
kids' films not appearing in Films. The alternative (attempt 2) showed them in
both.

**Metadata ids in folder names** — `{imdb-…}` / `{tvdb-…}` are what guarantee
Plex never mismatches a remake. The previous `{Series Title}` folder format had
no year and genuinely collides.

## The Plex watchlist is a standing order, not a wish list

Deleting a title made it come back within minutes, and the obvious suspects
were all innocent: there are no Radarr or Sonarr import lists configured, and
Radarr's **"Add List Exclusion" does not help here** — exclusions block import
lists, while Seerr adds through the Radarr API directly and bypasses them.

The real path, read out of `config/seerr/settings.json` and its database:

```
jobs.plex-watchlist-sync   0 */3 * * * *     every three minutes
jobs.availability-sync     0 0 5 * * *       daily at 05:00
user_settings              watchlistSyncMovies=1, watchlistSyncTv=1
```

So: delete the file → `availability-sync` notices the media is gone and drops
Seerr's record → `plex-watchlist-sync` sees a watchlist entry with no matching
media → requests it again. The watchlist entry is the thing that re-arms it,
and nothing in the stack ever cleared one. 18 of the 19 entries on the list had
already been downloaded.

Seerr cannot do this itself — there is no `removeFromWatchlist` anywhere in its
build. Plex's own auto-removal fires on *watched*, not on *available*. Hence
`scripts/watchlist-prune.py`, against `discover.provider.plex.tv`:

| | |
|---|---|
| list | `GET /library/sections/watchlist/all` |
| external ids | `GET /library/metadata/{ratingKey}?includeGuids=1` |
| remove | `PUT /actions/removeFromWatchlist?ratingKey=…` |

Two things that cost time:

- **`metadata.provider.plex.tv` answers 404 for the watchlist.** It lives on
  `discover.provider.plex.tv`. The error (`Section 'watchlist' not found!`)
  reads like an account problem rather than a wrong host.
- **`?includeFields=title,type,year` strips `ratingKey`**, which then makes
  every metadata lookup 404. Ask for fewer fields and you lose the identifier
  you need to act on the item.

A series clears only when Sonarr holds every **aired** episode, not every
episode: otherwise no continuing show would ever come off the list.

It prunes the owner's watchlist only — the token in `Preferences.xml`. Managed
users each have their own, invisible from the server, so a kids account can
still re-request on its own.

## Radarr was not unmonitoring deleted films; Sonarr was

```
radarr  autoUnmonitorPreviouslyDownloadedMovies   = False
sonarr  autoUnmonitorPreviouslyDownloadedEpisodes = True
```

Monitored means "Radarr's job is to have this". A monitored film whose file has
gone is simply wanted, so the next search grabs it again. Sonarr had the
equivalent setting on, which is exactly why deleted episodes stayed deleted and
deleted films did not. Now on in both. It fires on rescan, so a deletion made
by hand waits for the next disk scan; one made through Radarr/Sonarr or
Maintainerr is immediate.

## A delete button in Plex, via Maintainerr

Plex has had no plugin framework since 2018, so there is nothing to write a
plugin against. Maintainerr gets there another way: it owns the membership of a
Plex collection, so adding a title to that collection from inside Plex is the
trigger.

Three findings, each of which took a test to establish, and any of which left
the feature silently doing nothing:

- **A collection created through `POST /api/collections` is useless here.** It
  has no `mediaServerId`, so it is not associated with anything in Plex and no
  amount of activity in Plex reaches it. It must be a rule group created
  through `POST /api/rules` with `manualCollection: true` and a
  `manualCollectionName` — the `Custom collection` option, which makes
  Maintainerr link to a collection rather than own and delete one.
- **Maintainerr will not adopt a collection that already exists in Plex.**
  Creating `Remove from Server` in Plex by hand and then making the rule group
  leaves `mediaServerId: null`. The Plex collection has to exist at the moment
  the rule group is created, which means seeding it with one title first, and
  `POST /api/rules` answers `500 Failed to create collection` if it does not.
- **Order decides the outcome.** An item in the collection *before* the link
  exists is removed by the first rule run, because the sync pushes Maintainerr's
  membership outwards — the log says `Synced collection ... with media server`
  either way. An item added *after* the link is imported as
  `isManual: true, manualMembershipSource: "local"` and kept. Identical log
  line, opposite result.

A rule group with no rules never adds anything by itself, so the collection
only ever holds what a person put there.

Two near-misses while setting this up, both worth remembering:

- Disarming a collection by `PUT /api/collections` with the body wrapped as
  `{"collection": {...}}` fails validation — it takes the object bare. The
  failure was visible only because the response was printed; a test then ran
  against a live `Delete` action.
- Creating the remaining rule groups seeded each collection with a real title,
  and arming them immediately afterwards left Coraline and Cape Fear sitting in
  armed delete collections with `deleteAfterDays: 0`. The handler runs every 30
  minutes. Verify `GET /api/collections/media/count` is `0` before arming
  anything.

`deleteAfterDays: 0` means eligible at the next handler run, not instant, and
the handler cron was tightened from 12 hours to 30 minutes so the whole path
takes about 45 minutes rather than a day.

Telemetry defaults to **on** and is not settable through `POST /api/settings`
— that route silently keeps the old value. It needs `POST /api/settings/telemetry`
with `{"enabled": false}`, and `TELEMETRY: "off"` is set in the compose file as
well, which overrides the stored value whatever it says.

Kids TV has no collection: the library is empty, and a custom collection cannot
be created without a title to seed it with. Add one when that library has content.

## Maintainerr masks secrets in `GET /api/settings`, so read-modify-write destroys them

Changing the job schedules by reading the settings, editing two fields and
posting the object back silently replaced the Plex token and the Seerr API key
with their masks:

```
stored token length: 9   (zUT...ttZ)
real token length:  20
stored seerr key:    9   real: 68
```

The next call failed with `Invalid API key`, and `GET /api/media-server/libraries`
returned `[]`, which in turn made `POST /api/rules` fail with
`502 No libraries could be read from the media server`. Nothing in the response
to the write said anything had been lost — it answered `Success`.

Secrets must be restored through their own routes, which take the real value:
`POST /api/settings/plex/token` and `POST /api/settings/seerr`. Never echo
`plex_auth_token` or `seerr_api_key` back from a `GET`. The Radarr and Sonarr
routes return real keys and are safe to round-trip.

## The Plex collection link is by id, not by name

Deleting the Plex collection and making a new one with the same name does
**not** re-link it. Maintainerr kept the stored `mediaServerId` of a collection
that no longer existed, imported nothing, and reported no error. Tested
directly: stored `1135` stayed `1135` after the collection was recreated as
`1139`, with the rule group disarmed throughout.

This matters because Plex hides empty collections. A collection that empties
itself is therefore invisible in Plex, and recreating it by typing the name
produces a second collection that looks right and is wired to nothing.

## Three downloads of one film is the profile working, not a fault

I Play Rocky was grabbed three times. The indexer's own publish times settle
what happened:

```
03:40:02  WEBDL-1080p  playWEB   grabbed 03:58, 18 min old
04:04:24  WEBDL-2160p  CHORTLE   grabbed 04:28, 24 min old
12:45:49  WEBDL-2160p  Kitsune   grabbed 13:03 next day, a REPACK
```

The 4K was published **24 minutes after** the 1080p. Nothing better existed
when Radarr grabbed, so it took the best available and upgraded as soon as the
4K appeared. All three came in by `releaseSource: Rss` — Radarr reacting to new
uploads, not searching.

Three settings drive this, and all three are deliberately left alone:

- **`torrentDelay = 0`** on both apps. Radarr grabs the instant a match appears,
  so for a new release it will often take a 1080p minutes before the 4K is
  posted. A delay of 60–120 minutes would collapse that into a single 4K grab;
  the cost is new releases landing hours later. `bypassIfHighestQuality` is
  already `true`, so a Bluray-2160p would never wait.
- **`cutoff = Bluray-2160p`** on `4K + 1080p fallback`, with
  `upgradeAllowed = true`. Nothing short of a 4K Blu-ray ever satisfies it, so
  34 of 90 films stay under active upgrade search — including 18 already in
  4K WEB-DL. This is the churn. A cutoff of `WEB 2160p` would stop it without
  affecting 1080p→4K upgrades, since a 1080p file is below either cutoff.
- **`downloadPropersAndRepacks = preferAndUpgrade`**. A REPACK of something
  already held is re-fetched. That was the third download.

The allowed list is correct and needs no change: ordered worst to best, Radarr
takes the best that exists and falls back to 1080p when no 4K is published.
"Always 4K, 1080p if there isn't one" is already the behaviour.

One ordering wart worth knowing: `Remux-1080p` ranks **below** `HDTV-2160p`, so
a near-lossless disc rip can be replaced by a broadcast 4K capture purely on
resolution. Twelve 20–31 GB remuxes are exposed to that.

Left over from this: an 18.15 GB `I.Play.Rocky...CHORTLE` download wedged in the
Radarr queue as `importBlocked` — *"Not a quality revision upgrade for existing
movie file(s)"*. It lost to the REPACK, can never import, and will not clear
itself.
