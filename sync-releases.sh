#!/bin/sh
# sync-releases.sh - mirror the latest GitHub release of slimture/dopeIPTV
# into public/files/ and render the site's pages from it.
#
# The site is static: there is no PHP anywhere in it. What index.php,
# help/index.php, 404.php and sitemap.php did on every request is done here,
# once per run, for every language (site/render.jq); nginx picks the
# language per request (the content server's nginx file). What dl.php
# counted per request is read back from nginx's log of /dl.php here.
#
# From /etc/crontab, as the site's own user, every 15 minutes (the server's runbook):
#   0,15,30,45 * * * * iptv /bin/sh /usr/local/www/iptv/sync-releases.sh >> /var/log/iptv-sync.log 2>&1
# and, in between, only the newest test build (nightly.json), so the app's
# Test builds channel has a new one within five minutes:
#   5,10,20,25,35,40,50,55 * * * * iptv /bin/sh /usr/local/www/iptv/sync-releases.sh nightly >> /var/log/iptv-sync.log 2>&1
#
# Needs FreeBSD's fetch(1), sha256(1) and md5(1), and jq. GitHub's API is
# asked unauthenticated: twice a full run, once a test-build run - 16 calls
# an hour of the 60 allowed (the admin page's Builds tab asks too, at most
# every two minutes while it is open).
#
# Exit status: 0 - the pages are current (also while a release is still
# being built: they keep the release before it). 1 - GitHub or a download
# failed, or a page did not render: every page is left exactly as it was.

set -eu
umask 022
# /etc/crontab's PATH leaves out /usr/local/bin, where jq is.
PATH=$PATH:/usr/local/bin
export PATH

BASE=${IPTV_BASE:-$(cd "$(dirname "$0")" && pwd)}
PUB=$BASE/public
SITE=$BASE/site
FILES=$PUB/files
REL=$PUB/releases.json
COUNTS=$BASE/downloads.json
REVIEWS=${IPTV_REVIEWS:-$BASE/reviews.json}
DL_LOG=${IPTV_DOWNLOAD_LOG:-/var/log/nginx/iptv.dope.rs-dl-counts.log}
LOG_STATE=$BASE/.downloads-log.state
REPO=slimture/dopeIPTV
UA=dopeiptv-site-sync
# The donation service's Python (its rc script), for the release check.
PY=${IPTV_PYTHON:-/usr/local/bin/python3}
[ -x "$PY" ] || PY=python3
TAB=$(printf '\t')
US=$(printf '\037')   # field separator that is not whitespace: empty fields stay fields

say() { printf '[sync] %s\n' "$*" >&2; }
# Whether version $1 is lower than $2 (numbers between the dots compared
# as numbers). Anything that is not such a version is never lower.
older() {
    jq -en --arg a "$1" --arg b "$2" \
        '($a | split(".") | map(tonumber)) < ($b | split(".") | map(tonumber))' >/dev/null 2>&1
}
# A release older than the one the site has is never taken by itself: a
# list stays signed for good, so someone with GitHub's release rights but
# not the key could publish an old release again as the newest. Set by
# hand to take one all the same - a release withdrawn on GitHub, the one
# before it the latest again:  IPTV_ALLOW_OLDER=1 sh sync-releases.sh
ALLOW_OLDER=${IPTV_ALLOW_OLDER:-0}

# ---- One sync at a time ------------------------------------------------------
# The cron fires every 15 minutes, and a release lands in the minutes someone
# is most likely to run this by hand. Two runs downloading into the same
# files is how an installer once came out interleaved. A second run leaves
# quietly: the work is idempotent and the one already running is doing it.
LOCK=$BASE/.sync.lock
running() {
    pid=$(cat "$LOCK/pid" 2>/dev/null || true)
    [ -n "$pid" ] && ps -p "$pid" -o command= 2>/dev/null | grep -q sync-releases
}
if ! mkdir "$LOCK" 2>/dev/null; then
    # Run by hand (a terminal), as a deploy does: wait for the one running,
    # then render with the files just copied in - leaving at once kept the
    # pages that run had rendered from the old ones. Cron leaves, as ever.
    if running && [ -t 2 ]; then
        say "another sync is running - waiting for it to finish (at most 15 min)"
        waited=0
        while running && [ "$waited" -lt 900 ]; do
            sleep 2
            waited=$((waited + 2))
        done
    fi
    if running; then
        say "another sync is already running - nothing to do"
        exit 0
    fi
    # Left behind by a run that was killed - or by the PHP sync, whose lock
    # was a plain file of this name.
    rm -rf "$LOCK"
    if ! mkdir "$LOCK" 2>/dev/null; then
        say "another sync is already running - nothing to do"
        exit 0
    fi
fi
echo $$ > "$LOCK/pid"
rm -rf "$BASE"/.sync.??????    # a killed run's scratch directory
TMP=$(mktemp -d "$BASE/.sync.XXXXXX")
trap 'rm -rf "$TMP" "$LOCK"' EXIT
trap 'exit 1' HUP INT TERM

mkdir -p "$FILES"

# ---- Download counts -------------------------------------------------------------
# dl.php counted a download per request; nginx now answers /dl.php itself,
# in a log of its own, and the count is taken from that log with dl.php's
# rules: a plain GET that was sent on to the file (302), from a browser -
# not the app updating itself, not something that says it is a robot or
# names nothing. That log holds the request line, the answer and that kind
# alone (nginx's iptv_dl_count: no address, no time, no browser's name); a
# line of the log of before (nginx's combined) is read too, by its browser.
# The log is read from where the last run stopped, the end of the file it
# was rotated into included. Counted before GitHub is asked, so a run GitHub
# fails still counts.
inode() { ls -i "$1" | awk '{ print $1 }'; }
count_downloads() {
    if [ ! -e "$DL_LOG" ]; then
        say "no download log at $DL_LOG yet - counts unchanged"
        return 0
    fi
    if [ ! -r "$DL_LOG" ]; then
        say "cannot read $DL_LOG - counts unchanged"
        return 0
    fi
    old_ino="" old_off=0
    if [ -r "$LOG_STATE" ]; then
        read -r old_ino old_off < "$LOG_STATE" || true
    fi
    case $old_off in ''|*[!0-9]*) old_off=0 ;; esac
    ino=$(inode "$DL_LOG")
    : > "$TMP/log.new"
    if [ -n "$old_ino" ] && [ "$ino" != "$old_ino" ]; then
        # Rotated since the last run: first what was left of the old file,
        # which newsyslog keeps uncompressed as .0 (the P flag, the server's runbook).
        if [ -f "$DL_LOG.0" ] && [ "$(inode "$DL_LOG.0")" = "$old_ino" ]; then
            tail -c +$((old_off + 1)) "$DL_LOG.0" >> "$TMP/log.new"
        fi
        old_off=0
    fi
    size=$(wc -c < "$DL_LOG" | tr -d ' ')
    [ "$size" -ge "$old_off" ] || old_off=0
    : > "$TMP/log.cur"
    # Nothing new is the usual case, and FreeBSD's head refuses -c 0.
    if [ "$size" -gt "$old_off" ]; then
        tail -c +$((old_off + 1)) "$DL_LOG" | head -c $((size - old_off)) > "$TMP/log.cur"
    fi
    # A line nginx is still writing waits for the next run.
    if [ -s "$TMP/log.cur" ] && [ "$(tail -c 1 "$TMP/log.cur" | od -An -c | tr -d ' ')" != '\n' ]; then
        sed '$d' "$TMP/log.cur" > "$TMP/log.cur2"
        mv -f "$TMP/log.cur2" "$TMP/log.cur"
    fi
    off=$((old_off + $(wc -c < "$TMP/log.cur" | tr -d ' ')))
    cat "$TMP/log.cur" >> "$TMP/log.new"

    # The request line is field 2 between double quotes; after it the
    # answer and the kind (the counter's log), or the answer, the size and,
    # as field 6, the browser's name (combined, before; nginx writes a quote
    # inside a value as \x22).
    awk -F '"' '
        $2 ~ /^GET \/dl\.php\?/ && $3 ~ /^ 302 / {
            if ($3 ~ /^ 302 [a-z]+ *$/) {
                kind = $3; sub(/^ 302 /, "", kind); sub(/ *$/, "", kind)
                # The app fetching its own update: counted by
                # stats_collect.py as an update, not here as a download.
                if (kind != "browser") next
            } else {
                ua = tolower($6)
                if (ua == "" || ua == "-") next
                if (ua ~ /^dopeiptv\//) next
                if (ua ~ /bot|crawl|spider|slurp|preview|facebookexternalhit|whatsapp|telegram|discord|skype|embed|monitor|scan/) next
            }
            split($2, req, " ")
            q = req[2]; sub(/^[^?]*\?/, "", q)
            n = split(q, args, "&"); name = ""
            for (i = 1; i <= n; i++) if (args[i] ~ /^f=/) { name = substr(args[i], 3); break }
            sub(/.*\//, "", name)
            if (name != "") count[name]++
        }
        END { for (k in count) printf "%s\t%d\n", k, count[k] }' "$TMP/log.new" > "$TMP/counted.tsv"

    if [ -s "$TMP/counted.tsv" ]; then
        old=$COUNTS
        if [ ! -s "$old" ]; then
            old=/dev/null
        elif ! jq -e 'type == "object"' "$old" >/dev/null 2>&1; then
            # Never start the counts over: they go back years.
            say "$COUNTS is not a JSON object - counts left alone until it is fixed"
            return 0
        fi
        # A name is a key of its own only when the site knows it: counted
        # before, a file mirrored here, or the newest test build's. nginx
        # sends any name shaped like a test build's on to GitHub, so a
        # made-up one would have been a key here for good; it is summed
        # under "other" instead, and the total stays what was downloaded.
        (cd "$FILES" 2>/dev/null && ls -A) | jq -R . | jq -s . > "$TMP/files.json"
        known_nightly=$PUB/nightly.json
        [ -s "$known_nightly" ] && jq -e 'type == "object"' "$known_nightly" >/dev/null 2>&1 \
            || known_nightly=/dev/null
        jq -n --indent 4 --slurpfile old "$old" --rawfile new "$TMP/counted.tsv" \
            --slurpfile files "$TMP/files.json" --slurpfile nightly "$known_nightly" '
            ($old[0] // {}) as $was
            | ([($files[0] // [])[] | strings]
               + [($nightly[0] // {}) | .assets? // [] | .[]? | .name? | strings]
               | map({(.): true}) | add // {}) as $here
            | reduce ($new | split("\n")[] | select(. != "") | split("\t")) as [$k, $n]
                ($was; (if ($was | has($k)) or $here[$k] then $k else "other" end) as $key
                       | .[$key] = ((.[$key] // 0) + ($n | tonumber)))' > "$TMP/downloads.json"
        cp "$TMP/downloads.json" "$COUNTS.part"
        mv -f "$COUNTS.part" "$COUNTS"
        say "counted $(awk -F "$TAB" '{ s += $2 } END { print s }' "$TMP/counted.tsv") download(s)"
    fi
    echo "$ino $off" > "$LOG_STATE.part"
    mv -f "$LOG_STATE.part" "$LOG_STATE"
}
# A release's SHA256SUMS and SHA256SUMS.sig (signed with dopeIPTV's key by
# release.yml / nightly.yml) from GitHub, into <out> and <out>.sig - empty
# when the release has none. $1 is the release's JSON from GitHub's API.
fetch_signed() {
    : > "$2"; : > "$2.sig"
    for f in SHA256SUMS SHA256SUMS.sig; do
        u=$(jq -r --arg f "$f" '.assets[]? | select(.name == $f) | .browser_download_url // empty' "$1" 2>/dev/null | head -1)
        o=$2
        [ "$f" = SHA256SUMS.sig ] && o=$2.sig
        if [ -n "$u" ] && ! fetch -q -T 60 --user-agent="$UA" -o "$o" "$u" 2>/dev/null; then
            : > "$o"
            say "could not fetch $f of $(jq -r '.tag_name // "?"' "$1")"
        fi
    done
}

# ---- The newest test build (not shown anywhere) ------------------------------------
# nightly.json, the same shape as releases.json, for the app's "Test builds"
# channel: it asks the site and fetches through /dl.php like a release,
# so its updates are counted too. Nothing is mirrored - nginx's /dl.php
# sends a test build's file on to GitHub (the content server's nginx file)
# - and no page links it. A failure here leaves the last one in place.
# The newest is the highest version: GitHub's created_at is the date of the
# commit a release was made from, the same for two builds of one commit.
# Taken only when its SHA256SUMS is signed with dopeIPTV's key and names
# its installers by its own version (donate/release_sums.py), and never
# below the test build here (ALLOW_OLDER): a test build that is not,
# however high its number, is passed over for the next one down.
NIGHTLY=$PUB/nightly.json
NIGHTLIES='[.[]? | select(.prerelease and (.draft | not)
             and ((.tag_name // "") | test("^nightly-[0-9]+(\\.[0-9]+){3}$")))]
    | sort_by(.tag_name | sub("^nightly-"; "") | split(".") | map(tonumber)) | reverse | .[:5][]'
write_nightly() {
if fetch -q -T 30 --user-agent="$UA" -o "$TMP/releases-list.json" \
        "https://api.github.com/repos/$REPO/releases?per_page=20" 2>/dev/null; then
    jq -c "$NIGHTLIES" "$TMP/releases-list.json" > "$TMP/nightlies.jsonl" 2>/dev/null || : > "$TMP/nightlies.jsonl"
    n_here=$(jq -r '.version // empty' "$NIGHTLY" 2>/dev/null || true)
    : > "$TMP/newest-nightly.json"
    while IFS= read -r one; do
        printf '%s\n' "$one" > "$TMP/nightly-try.json"
        nv=$(jq -r '.tag_name | sub("^nightly-"; "")' "$TMP/nightly-try.json")
        if [ -n "$n_here" ] && older "$nv" "$n_here" && [ "$ALLOW_OLDER" != 1 ]; then
            say "test build $nv is older than $n_here here - nightly.json left as it is"
            break
        fi
        fetch_signed "$TMP/nightly-try.json" "$TMP/n-sums"
        if ! why=$("$PY" -I "$BASE/donate/release_sums.py" "$TMP/n-sums" "$TMP/n-sums.sig" "$nv" 2>&1); then
            say "test build $nv: ${why:-its checksum list could not be checked} - passed over"
            continue
        fi
        cp "$TMP/nightly-try.json" "$TMP/newest-nightly.json"
        break
    done < "$TMP/nightlies.jsonl"
    jq --indent 4 --rawfile sums "$TMP/n-sums" --rawfile sumsig "$TMP/n-sums.sig" '
        .
        | {version: (.tag_name | sub("^nightly-"; "")),
           published_at: (.published_at // null),
           notes: (.body // "" | tostring | .[:20000]),
           html_url: (.html_url // ""),
           assets: [.assets[]? | select((.state // "uploaded") == "uploaded")
                    | (.name // "" | split("/") | last) as $name | select($name != "")
                    | {name: $name, size: (.size // 0),
                       sha256: ((.digest // "") | sub("^sha256:"; "")),
                       url: ("/dl.php?f=" + ($name | @uri))}],
           sha256sums: $sums, sha256sums_sig: $sumsig}' \
        "$TMP/newest-nightly.json" > "$TMP/nightly.json" 2>/dev/null || : > "$TMP/nightly.json"
    if jq -e '.version | type == "string"' "$TMP/nightly.json" >/dev/null 2>&1; then
        if ! cmp -s "$TMP/nightly.json" "$NIGHTLY" 2>/dev/null; then
            cp "$TMP/nightly.json" "$NIGHTLY.part" && mv -f "$NIGHTLY.part" "$NIGHTLY"
            say "wrote nightly.json for test build $(jq -r .version "$NIGHTLY")"
        fi
    fi
else
    say "could not list GitHub's releases - nightly.json left as it is"
fi
}
if [ "${1:-}" = nightly ]; then         # only that, between the full runs
    write_nightly
    exit 0
fi
count_downloads
write_nightly

# ---- The latest release --------------------------------------------------------
# In a subshell of its own: when GitHub does not answer or a release is half
# mirrored, it gives up (exit 1) and the release already here stays - and
# the pages are still rendered below, from that release, so the site's own
# files (a deploy) never wait for GitHub. Nothing it sets is needed after
# it: what the pages read is in files ($REL, $FILES).
set +e
(
set -e
trap - EXIT HUP INT TERM    # its end must not clear the lock and $TMP
API=$TMP/latest.json
if ! fetch -q -T 30 --user-agent="$UA" -o "$API" \
        "https://api.github.com/repos/$REPO/releases/latest"; then
    say "could not get the latest release from GitHub - keeping the site as it is"
    exit 1
fi
if ! jq -e '.tag_name | type == "string" and length > 0' "$API" >/dev/null 2>&1; then
    say "unexpected API payload; keeping the site as it is"
    exit 1
fi
# A version number and nothing else: the tag goes into the pages, the file
# names and releases.json, so a tag that is anything more is never used.
if ! jq -e '.tag_name | test("^v?[0-9]+(\\.[0-9]+){1,3}$")' "$API" >/dev/null 2>&1; then
    say "the latest release's tag is not a version number; keeping the site as it is"
    exit 1
fi
version=$(jq -r '.tag_name | sub("^v+"; "")' "$API")
rel_here=$(jq -r '.version // empty' "$REL" 2>/dev/null || true)
if [ -n "$rel_here" ] && older "$version" "$rel_here" && [ "$ALLOW_OLDER" != 1 ]; then
    say "v$version is older than v$rel_here, the release here - keeping the site as it is (IPTV_ALLOW_OLDER=1 takes it)"
    exit 1
fi

# ---- Completeness gate -------------------------------------------------------------
# A finished release carries all three desktop platforms. GitHub attaches the
# assets one CI job at a time, and a run that lands mid-build would replace a
# complete mirror with the fast jobs' files and prune the rest. Only assets
# GitHub calls uploaded count; while a platform is missing, the release
# before it stays on the site.
missing=$(jq -r '
    [.assets[]? | select((.state // "uploaded") == "uploaded")
     | .name // "" | split("/") | last | ascii_downcase] as $n
    | [if any($n[]; endswith(".appimage") or endswith(".deb")
              or endswith(".rpm") or endswith(".flatpak")) then empty else "Linux" end,
       if any($n[]; endswith(".dmg") or endswith(".pkg")) then empty else "macOS" end,
       if any($n[]; endswith(".exe") or endswith(".msi")
              or (endswith(".zip") and contains("win"))) then empty else "Windows" end,
       if any($n[]; . == "sha256sums.sig") then empty else "signed checksums" end]
    | join("+")' "$API")

if [ -n "$missing" ]; then
    say "v$version incomplete (missing $missing); still building - keeping the current release, retry next run"
else
    # ---- The signed checksum list ------------------------------------------------
    # SHA256SUMS signed with dopeIPTV's release key (release.yml, the key in
    # donate/release_sums.py as in the app's core/update_keys.py), checked
    # before anything is fetched: only a file on that list, with that
    # checksum, goes out - so a release published by someone without the key
    # never reaches the site, as the app never installs one. And the list
    # this release's: every installer on it named for $version, so an old
    # release's list under a new tag stays out too.
    fetch_signed "$API" "$TMP/gh-sums"
    if ! why=$("$PY" -I "$BASE/donate/release_sums.py" "$TMP/gh-sums" "$TMP/gh-sums.sig" "$version" 2>&1); then
        say "v$version: ${why:-the checksum list could not be checked} - keeping the site as it is"
        exit 1
    fi

    # ---- Mirror the installers ---------------------------------------------------
    # Only what end users install: the wheel and the source tarball are left
    # on GitHub. Fetched when missing, a different size, or when GitHub's
    # digest is not the one the last SHA256SUMS recorded: a published
    # release's file can be rebuilt (1.4.4's .dmg files were, signed and
    # notarised), and the new one need not differ in size. (The parentheses around `... as $l | ...` matter:
    # jq 1.8 would bind the whole `and` to $l - see site/render.jq.)
    jq -r '
        .assets[]? | select((.state // "uploaded") == "uploaded")
        | (.name // "" | split("/") | last) as $name
        | select($name != "" and (($name | ascii_downcase) as $l
                 | any(".dmg", ".appimage", ".deb", ".rpm", ".flatpak", ".pkg",
                       ".exe", ".msi", ".zip"; . as $e | $l | endswith($e))))
        | [$name, (.size // -1 | tostring), (.browser_download_url // ""),
           (.digest // "")] | join("\u001f")' "$API" > "$TMP/assets.tsv"

    failed=""
    : > "$TMP/mirrored.tsv"
    while IFS=$US read -r name size url digest; do
        dest=$FILES/$name
        have=-1
        [ -f "$dest" ] && have=$(wc -c < "$dest" | tr -d ' ')
        # The checksum the signed list gives it - none, and it does not go out.
        want=$(awk -v n="$name" '$2 == n || $2 == "*" n { print $1; exit }' "$TMP/gh-sums")
        if [ -z "$want" ]; then
            say "$name is not on the signed checksum list"
            failed="$failed $name"
            continue
        fi
        case $digest in
            sha256:*) if [ "${digest#sha256:}" != "$want" ]; then
                          say "$name: GitHub's checksum is not the signed one"
                          failed="$failed $name"
                          continue
                      fi ;;
        esac
        had=""
        [ -f "$FILES/SHA256SUMS" ] && had=$(awk -v n="$name" '$2 == n { print $1; exit }' "$FILES/SHA256SUMS")
        # A file here that no list here names is read once to know what it is.
        [ -z "$had" ] && [ "$have" = "$size" ] && had=$(sha256 -q "$dest")
        if [ "$have" != "$size" ] || [ "$had" != "$want" ]; then
            printf '[sync] fetching %s (%s bytes) ... ' "$name" "$size" >&2
            part=$dest.part.$$
            if ! fetch -q -T 1800 --user-agent="$UA" -o "$part" "$url"; then
                rm -f "$part"
                echo "FAILED" >&2
                failed="$failed $name"
                continue
            fi
            # Against the signed checksum, while the bytes are in hand: a
            # truncated or changed download must never go out advertised
            # with the right checksum.
            if [ "$(sha256 -q "$part")" != "$want" ]; then
                rm -f "$part"
                echo "CORRUPT (sha256 mismatch)" >&2
                failed="$failed $name"
                continue
            fi
            if ! mv -f "$part" "$dest"; then
                rm -f "$part"
                echo "FAILED (could not put it in place)" >&2
                failed="$failed $name"
                continue
            fi
            echo "done" >&2
        else
            say "$name already current"
        fi
        printf '%s\t%s\n' "$name" "$want" >> "$TMP/mirrored.tsv"
    done < "$TMP/assets.tsv"

    # A download that failed is a half-built release too: keep what is
    # published and try again next run, rather than list one installer short.
    if [ -n "$failed" ]; then
        say "v$version: asset(s) failed to mirror (${failed# }) - keeping the site as it is, retry next run"
        exit 1
    fi

    # A standard SHA256SUMS, so `sha256sum -c SHA256SUMS` works.
    awk -F "$TAB" '$2 != "" { print $2 "  " $1 }' "$TMP/mirrored.tsv" > "$TMP/SHA256SUMS"
    if [ -s "$TMP/SHA256SUMS" ]; then
        cp "$TMP/SHA256SUMS" "$FILES/SHA256SUMS.part"
        mv -f "$FILES/SHA256SUMS.part" "$FILES/SHA256SUMS"
        printf 'SHA256SUMS\t\n' >> "$TMP/mirrored.tsv"
    fi

    # Whatever the latest release does not name goes.
    for f in "$FILES"/*; do
        [ -f "$f" ] || [ -L "$f" ] || continue
        b=${f##*/}
        if ! cut -f1 "$TMP/mirrored.tsv" | grep -qxF -- "$b"; then
            rm -f "$f"
            say "pruned stale $b"
        fi
    done

    # The release's checksum list and its signature by dopeIPTV's key (in
    # $TMP/gh-sums, checked above) go into releases.json: the app installs
    # an update only with that signature (dopeiptv/core/selfupdate.py,
    # signed_asset).

    # releases.json, the release the pages are rendered from, in the shape
    # and layout the PHP sync wrote it.
    synced=$(date -u +%Y-%m-%dT%H:%M:%S+00:00)
    jq -j --indent 4 -a --arg synced "$synced" --rawfile mirrored "$TMP/mirrored.tsv" \
        --rawfile sums "$TMP/gh-sums" --rawfile sumsig "$TMP/gh-sums.sig" '
        def human: . as $b | ["B", "KB", "MB", "GB"] as $u
            | {v: $b, i: 0} | until(.v < 1024 or .i >= 3; .v /= 1024 | .i += 1)
            | "\((.v * 10 | round) / 10) \($u[.i])";
        def classify($name):
            ($name | ascii_downcase) as $n
            | ($n | contains("arm") or contains("aarch64")) as $arm
            | if $n | endswith(".dmg") then
                ["macOS · .dmg", (if $arm then "Apple Silicon (M-series)" else "Intel" end), "🍎"]
              elif $n | endswith(".appimage") then
                ["Linux · AppImage", (if $arm then "ARM64 · portable" else "x86_64 · portable" end), "🐧"]
              elif $n | endswith(".deb") then
                ["Linux · .deb", "Debian / Ubuntu" + (if $arm then " (ARM64)" else "" end), "🐧"]
              elif $n | endswith(".rpm") then ["Linux · .rpm", "Fedora / RHEL", "🐧"]
              elif $n | endswith(".flatpak") then ["Flatpak", "Flathub · all distros", "📦"]
              elif $n | endswith(".pkg") then ["macOS · .pkg", "installer", "🍎"]
              elif ($n | endswith(".exe")) or ($n | endswith(".msi")) then ["Windows", "installer", "🪟"]
              elif $n | endswith(".zip") then
                (if $n | contains("win")
                 then ["Windows · portable", (if $arm then "ARM64" else "x64" end) + " · unzip &amp; run", "🪟"]
                 else ["Archive", "zip", "📦"] end)
              else [$name, "", "📦"] end;
        # Capped: a landing page section, not an archive.
        def cap($max):
            if utf8bytelength <= $max then .
            else reduce explode[] as $c ({out: [], n: 0};
                    (if $c < 128 then 1 elif $c < 2048 then 2
                     elif $c < 65536 then 3 else 4 end) as $w
                    | if .n + $w > $max then . else .out += [$c] | .n += $w end)
                 | (.out | implode) + "\n\n…" end;
        ($mirrored | split("\n") | map(select(. != "") | split("\t")
                                      | {key: .[0], value: .[1]}) | from_entries) as $sha
        | {version: (.tag_name | sub("^v+"; "")),
           published_at: (.published_at // null),
           notes: (.body // "" | tostring | cap(20000)),
           html_url: (.html_url // "https://github.com/slimture/dopeIPTV/releases"),
           assets: [.assets[]? | select((.state // "uploaded") == "uploaded")
                    | (.name // "" | split("/") | last) as $name
                    | select($sha | has($name) and ($name | startswith("SHA256SUMS") | not))
                    | classify($name) as [$label, $sub, $icon]
                    | (.size // 0 | human) as $size
                    | {label: $label,
                       sub: (if $sub != "" then $sub + " · " + $size else $size end),
                       icon: $icon, url: ("/files/" + ($name | @uri)),
                       name: $name, sha256: $sha[$name], size: (.size // 0)}],
           sha256sums: $sums, sha256sums_sig: $sumsig,
           synced_at: $synced}' "$API" > "$TMP/releases.json"
    cp "$TMP/releases.json" "$REL.part"
    mv -f "$REL.part" "$REL"
    say "wrote releases.json for v$version with $(jq '.assets | length' "$REL") asset(s)"
fi
)
release_rc=$?
set -e
if [ "$release_rc" -ne 0 ]; then
    say "the pages are rendered from the release already here"
fi

# ---- The pages -----------------------------------------------------------------------
# Every page in every language, into a staging directory first; only once
# all of them rendered do they replace the published ones, each by a rename
# in its own directory, so a visitor never sees a page half written. A page
# that did not change is left alone (its date and ETag with it).
OUT=$TMP/out
mkdir -p "$OUT"

# English and every language with a translation file, in the switcher's order.
codes=en
for c in $(jq -r '.names | keys_unsorted[] | select(. != "en")' "$SITE/i18n.json"); do
    if [ -f "$SITE/lang/$c.json" ]; then codes="$codes $c"; fi
done
avail=$(for c in $codes; do echo "$c"; done | jq -R . | jq -cs .)

# CSS and JS as the pages were rendered with them: a copy of each under its
# content hash (public/assets/style.<hash>.css), linked from the pages. A
# deploy copies the new style.css in at once, but the pages still out link
# the copy they were made with until their replacements go out below, in
# the same moment - before, the old pages got the new CSS (one release's
# cards drawn with the next one's styles) until a sync rendered them, and a
# browser could keep that mix for a year under the old address. nginx
# caches *.css and *.js for good, which a hash in the name makes true.
ASSETS=$PUB/assets
mkdir -p "$ASSETS"
snapshot() {  # snapshot /name.ext: the copy's address, made if it is new
    src=$PUB$1
    [ -f "$src" ] || { printf '%s' "$1"; return 0; }
    base=${1#/}
    tmp=$ASSETS/.${base}.$$
    cp "$src" "$tmp"
    h=$(md5 -q "$tmp" | cut -c1-10)
    name=${base%.*}.$h.${base##*.}
    if [ -f "$ASSETS/$name" ]; then rm -f "$tmp"; else mv -f "$tmp" "$ASSETS/$name"; fi
    printf '/assets/%s' "$name"
}
asset_urls=$(for p in /style.css /nav.js /app.js /help.js /features.js /events.js /transparency.js /player.js /apple-way.js; do
    printf '%s\t%s\n' "$p" "$(snapshot "$p")"
done | jq -R 'split("\t") | {key: .[0], value: .[1]}' | jq -cs from_entries)
# The app's pictures, per language: public/screenshots/<lang>/<name>.webp,
# listed as "<lang>/<name>" (render.jq falls back to English).
screenshots=$(cd "$PUB/screenshots" 2>/dev/null && for f in */*.webp; do
    [ -f "$f" ] && echo "${f%.webp}"
done | jq -R . | jq -cs .)
# One version for the app's pictures (here, public/help-shots/ and the Apple
# app's and the Android app's in public/apple/shots/, android/shots/): their names and sizes, so a picture
# replaced on a deploy gets a new address at once - nginx lets browsers keep
# a .webp a week. The release's version alone stayed the same, and the old
# pictures stayed on screen.
pics_v=$( (cd "$PUB" && find screenshots help-shots apple/shots android/shots -type f -name '*.webp' \
    -exec ls -ln {} + 2>/dev/null) | awk '{print $5, $NF}' | sort | md5 -q | cut -c1-10)
sums=""
[ -f "$FILES/SHA256SUMS" ] && sums=1
year=$(date +%Y)
newest=$(ls -t "$SITE/templates/help.html" "$SITE/templates/features.html" \
    "$SITE/features.json" "$SITE"/lang/*.json | head -1)
help_mtime=$(date -r "$newest" +%s)
rel=$REL
[ -s "$rel" ] && jq -e 'type == "object"' "$rel" >/dev/null 2>&1 || rel=/dev/null
counts=$COUNTS
[ -s "$counts" ] && jq -e 'type == "object"' "$counts" >/dev/null 2>&1 || counts=/dev/null
# What people say (the front page's #reviews): the reviews an admin let the
# site show, and the average over every one kept - donate/reviews.py writes
# it whenever one comes in or is marked (REVIEWS_JSON there). Read at every
# sync, so a review shown or hidden is on the page within 15 minutes; none,
# or one that is not an object, is no review (an invitation alone).
reviews=$REVIEWS
[ -s "$reviews" ] && jq -e 'type == "object"' "$reviews" >/dev/null 2>&1 || reviews=/dev/null
# Where each feature picture shows its feature, per language (tools/
# site_screenshots.py measures it in the app): the spot the picture zooms to.
spots=$SITE/spots.json
[ -s "$spots" ] && jq -e 'type == "object"' "$spots" >/dev/null 2>&1 || spots=/dev/null
# Privacy, behind the scenes (/transparency/): the code it shows
# (site/transparency.json, tools/transparency.py) and the languages its words
# are written in (site/transparency/<lang>.html; the English for the rest).
tpfile=$SITE/transparency.json
[ -s "$tpfile" ] && jq -e 'type == "object"' "$tpfile" >/dev/null 2>&1 || tpfile=/dev/null
tplangs=$( (cd "$SITE/transparency" 2>/dev/null && for f in *.html; do
    [ -f "$f" ] && echo "${f%.html}"
done) | jq -R . | jq -cs .)

# The support page's tip - the tip dialog (SUPPORT_TIPS=on) or a tip's
# Payment Link, on dopeIPTV's own Stripe account - with the amount the page
# names: the server's, never git's, in /usr/local/etc/iptv-site.conf (the
# server's runbook, "Support"). Lines KEY=value, read here, never run.
# Until one of them is set the site invites to nothing (site/render.jq).
# SUPPORT_MONTHLY_*, SUPPORT_SPONSORS_URL and SUPPORT_PORTAL_URL are read
# no longer: a tip is the one way (November 2026).
SITE_CONF=${IPTV_SITE_CONF:-/usr/local/etc/iptv-site.conf}
conf() {  # conf KEY: its value in $SITE_CONF, or nothing
    [ -r "$SITE_CONF" ] || return 0
    sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$SITE_CONF" | tail -1 \
        | sed -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}
https_or_nothing() {  # an address that is not https:// is left out
    case $1 in https://*) printf '%s' "$1" ;; *) ;; esac
}
tips=$(conf SUPPORT_TIPS)
tip_url=$(https_or_nothing "$(conf SUPPORT_TIP_URL)")
tip_hint=$(conf SUPPORT_TIP_HINT)

render() {  # render PAGE LANG TEMPLATE OUTFILE [BODY [BODY_LANG]]
    mkdir -p "${4%/*}"
    tr=$SITE/lang/$2.json
    jq -n -j -f "$SITE/render.jq" \
        --arg page "$1" --arg lang "$2" --arg year "$year" --arg sums "$sums" \
        --arg pics_v "$pics_v" \
        --arg tips "$tips" --arg tip_url "$tip_url" --arg tip_hint "$tip_hint" \
        --argjson avail "$avail" --argjson asset_urls "$asset_urls" \
        --argjson screenshots "$screenshots" --argjson help_mtime "$help_mtime" \
        --slurpfile site "$SITE/i18n.json" --slurpfile helpfile "$SITE/help.json" \
        --slurpfile featfile "$SITE/features.json" \
        --slurpfile fmt "$SITE/formats.json" --slurpfile legal "$SITE/legal.json" \
        --slurpfile en "$SITE/lang/en.json" --slurpfile tr "$tr" \
        --slurpfile rel "$rel" --slurpfile dl "$counts" --slurpfile spots "$spots" \
        --slurpfile plfile "$SITE/player.json" --slurpfile tpfile "$tpfile" --argjson tplangs "$tplangs" --arg blang "${6:-}" \
        --slurpfile apple "$SITE/apple.json" --slurpfile android "$SITE/android.json" --slurpfile reviews "$reviews" \
        --rawfile tpl "$3" --rawfile navtpl "$SITE/templates/nav.html" \
        --rawfile body "${5:-/dev/null}" > "$4"
}
# The legal pages (site/legal.json): written in Swedish, which governs, and
# English; every other language gets the English text in its own header and
# footer (render.jq page_legal, which picks the language by the same rule).
legal_pages=$(jq -r '.pages[]' "$SITE/legal.json")
# The legal set's pages at an address of their own (legal.json's apps and
# paths): the privacy policy of the app for Apple's devices, /apple/privacy/.
legal_apps=$(jq -r '(.apps // [])[]' "$SITE/legal.json")
legal_langs=$(jq -r '.text | keys[]' "$SITE/legal.json")
for c in $codes; do
    render index "$c" "$SITE/templates/index.html" "$OUT/i18n/$c/index.html"
    render help "$c" "$SITE/templates/help.html" "$OUT/i18n/$c/help/index.html"
    render features "$c" "$SITE/templates/features.html" "$OUT/i18n/$c/features/index.html"
    # The home server's own page, for whoever searches for one.
    render server "$c" "$SITE/templates/server.html" "$OUT/i18n/$c/server/index.html"
    # dopeIPTV for iPhone, iPad and Apple TV, apart from the computer app.
    render apple "$c" "$SITE/templates/apple.html" "$OUT/i18n/$c/apple/index.html"
    # dopeIPTV for Android, an app of its own as well.
    render android "$c" "$SITE/templates/android.html" "$OUT/i18n/$c/android/index.html"
    # Its support, the Support URL App Store Connect is given.
    render apple-support "$c" "$SITE/templates/apple-support.html" "$OUT/i18n/$c/apple/support/index.html"
    # FFmpeg's source as the LGPL asks, the address its acknowledgements
    # link to (its files in public/apple/source/<version>/, apple.json's source).
    render apple-source "$c" "$SITE/templates/apple-source.html" "$OUT/i18n/$c/apple/source/index.html"
    # The player, to try and in numbers (site/player.json).
    render player "$c" "$SITE/templates/player.html" "$OUT/i18n/$c/player/index.html"
    b=en
    [ -f "$SITE/player/$c.html" ] && b=$c
    render player-tech "$c" "$SITE/templates/player-tech.html" \
        "$OUT/i18n/$c/player/tech/index.html" "$SITE/player/$b.html" "$b"
    render 404 "$c" "$SITE/templates/404.html" "$OUT/i18n/$c/404.html"
    if [ "$tpfile" != /dev/null ] && [ -f "$SITE/transparency/en.html" ]; then
        b=en
        [ -f "$SITE/transparency/$c.html" ] && b=$c
        render transparency "$c" "$SITE/templates/transparency.html" \
            "$OUT/i18n/$c/transparency/index.html" "$SITE/transparency/$b.html" "$b"
    fi
    written=en
    for l in $legal_langs; do
        if [ "$l" = "$c" ]; then written=$c; fi
    done
    for p in $legal_pages; do
        tpl=$SITE/templates/legal.html
        # The support page has a form of its own: the ways to give at the
        # top, its rules folded below them.
        [ -f "$SITE/templates/$p.html" ] && tpl=$SITE/templates/$p.html
        # The payment terms are the support page's rules as a page of
        # their own: one text, two forms (legal.json's source).
        src=$(jq -r --arg p "$p" '.source[$p] // $p' "$SITE/legal.json")
        render "$p" "$c" "$tpl" "$OUT/i18n/$c/$p/index.html" \
            "$SITE/legal/$written/$src.html"
    done
    for p in $legal_apps; do
        path=$(jq -r --arg p "$p" '.paths[$p]' "$SITE/legal.json")
        render "$p" "$c" "$SITE/templates/legal.html" "$OUT/i18n/$c${path}index.html" \
            "$SITE/legal/$written/$p.html"
    done
done
render sitemap en /dev/null "$OUT/i18n/sitemap.xml"

changed=0
: > "$TMP/changed"
for f in $(cd "$OUT" && find . -type f | sort); do
    f=${f#./}
    dest=$PUB/$f
    if [ -f "$dest" ] && cmp -s "$OUT/$f" "$dest"; then
        continue
    fi
    mkdir -p "${dest%/*}"
    cp "$OUT/$f" "${dest%/*}/.${dest##*/}.$$"
    mv -f "${dest%/*}/.${dest##*/}.$$" "$dest"
    changed=$((changed + 1))
    printf '%s\n' "$f" >> "$TMP/changed"
done
say "pages: $changed of $(cd "$OUT" && find . -type f | wc -l | tr -d ' ') updated"

# The pages that changed, told to search engines (IndexNow: Bing and the
# others it hands them to; donate/indexnow.py). Their addresses alone, each
# at most once a day; it never fails the sync. INDEXNOW=off in the site's
# conf, or IPTV_INDEXNOW=off, turns it off.
indexnow=$(conf INDEXNOW)
if [ "${IPTV_INDEXNOW:-${indexnow:-on}}" != off ] && [ -f "$BASE/donate/indexnow.py" ]; then
    "$PY" -I "$BASE/donate/indexnow.py" --base "$BASE" --changed "$TMP/changed" || true
fi

# Copies no page has linked for two weeks go; the ones the pages link now
# stay, however old.
keep=$(printf '%s' "$asset_urls" | jq -r '.[]' | sed -n 's#^/assets/##p')
find "$ASSETS" -type f -name '*.*.*' -mtime +14 | while IFS= read -r f; do
    b=${f##*/}
    if ! printf '%s\n' "$keep" | grep -qxF -- "$b"; then
        rm -f "$f"
        say "pruned old $b"
    fi
done
