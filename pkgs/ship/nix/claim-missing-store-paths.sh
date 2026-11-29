#!/run/current-system/sw/bin/bash
# Run as root at image build, after the system is in /nix/store.
#
# The agent may add new entries to /nix/store (single-user Nix). Software in
# the image refers to store paths that are not in it: placeholders nixpkgs
# leaves when it strips references (/nix/store/eeee…-bzip2-1.0.8/lib in
# Python's sysconfig LDFLAGS), build-time paths, examples in docs. Root
# compiling a C extension or running a tool that looks there would load what
# the agent planted under such a name. Claim every referenced but missing
# store path now as an empty root-owned directory, register it (placeholder
# hash) and root it, so the agent cannot create it and `nix store gc` leaves
# it alone.
set -euo pipefail

re='/nix/store/[a-z0-9]{32}-[A-Za-z0-9+._?=-]{1,200}'
db=/nix/var/nix/db/db.sqlite
roots=/nix/var/nix/gcroots/claimed
list=$(mktemp)
sql=$(mktemp)

grep -rhaoE "$re" /nix/store 2>/dev/null | sort -u | while read -r path; do
    [ -e "$path" ] || [ -L "$path" ] || echo "$path"
done > "$list"

mkdir -p "$roots"
zero=$(printf '%064d' 0)
now=$(date +%s)
echo "BEGIN;" > "$sql"
claimed=0
while read -r path; do
    mkdir -m 755 "$path" 2>/dev/null || continue
    claimed=$((claimed + 1))
    # Names Nix can parse are registered and rooted, so `nix store gc` leaves
    # them. The nixpkgs placeholders (eeee… is not a nix32 hash) cannot be;
    # gc reports failing to remove them and goes on.
    [[ "$path" =~ ^/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}- ]] || continue
    echo "INSERT OR IGNORE INTO ValidPaths (path, hash, registrationTime, narSize) VALUES ('$path', 'sha256:$zero', $now, 0);" >> "$sql"
    ln -sfn "$path" "$roots/${path#/nix/store/}"
done < "$list"
echo "COMMIT;" >> "$sql"
sqlite3 -init /dev/null "$db" < "$sql"
rm -f "$list" "$sql"
echo "claimed $claimed referenced but missing store paths"
