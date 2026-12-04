#!/bin/sh
# Postgres's archive_command (container-entrypoint.sh turns it on): called as the postgres user for
# each finished WAL segment, with the segment's path (%p) and file name (%f).
#
# Copied under a temporary name, flushed and renamed, so the archive never holds half a segment.
# A segment already archived is never overwritten: the same file again is success (Postgres retries
# after a crash between copy and acknowledgement), a different one is a failure Postgres reports and
# retries, since two different segments under one name means something is badly wrong.
#
# Group-readable (the archive volume's group is the API's user), so the backend can measure, copy
# off the machine and prune it.
set -eu

ARCHIVE="${WAL_ARCHIVE_DIR:-/app/wal_archive}"
source_path="$1"
name="$2"
target="$ARCHIVE/$name"

if [ -f "$target" ]; then
    if cmp -s "$source_path" "$target"; then
        exit 0
    fi
    echo "archive-wal: $name is already archived with different content" >&2
    exit 1
fi

cp "$source_path" "$target.partial"
chmod 0640 "$target.partial"
sync "$target.partial"
mv "$target.partial" "$target"
