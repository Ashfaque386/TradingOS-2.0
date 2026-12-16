#!/bin/sh
# Postgres's archive_command (the container entrypoint turns it on): called as the postgres user for
# each finished WAL segment, with the segment's path (%p) and file name (%f).
#
# A segment is stored gzipped (`<name>.gz`): archive_timeout closes a 16 MB segment every five
# minutes even when only a few kilobytes were written, and uncompressed that filled 20 GB in five
# days; gzipped such a segment is about 200 KB. Other files (backup history, timeline history) are
# small and stored as they are. restore_pitr.py's restore_command reads either form.
#
# Written under a temporary name, flushed and renamed, so the archive never holds half a file.
# A file already archived is never overwritten: the same content again is success (Postgres retries
# after a crash between copy and acknowledgement), different content is a failure Postgres reports
# and retries, since two different segments under one name means something is badly wrong.
#
# Group-readable (the archive volume's group is the API's user), so the backend can measure, copy
# off the machine and prune it.
set -eu

ARCHIVE="${WAL_ARCHIVE_DIR:-/app/wal_archive}"
source_path="$1"
name="$2"

case "$name" in
    [0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F])
        compress=1 ;;
    *)
        compress=0 ;;
esac

# Already there, in either form (a segment archived before compression began is plain)?
for existing in "$ARCHIVE/$name.gz" "$ARCHIVE/$name"; do
    [ -f "$existing" ] || continue
    case "$existing" in
        *.gz) gzip -dc "$existing" | cmp -s "$source_path" - && exit 0 ;;
        *) cmp -s "$source_path" "$existing" && exit 0 ;;
    esac
    echo "archive-wal: $name is already archived with different content" >&2
    exit 1
done

if [ "$compress" = 1 ]; then
    target="$ARCHIVE/$name.gz"
    gzip -1 -c "$source_path" > "$target.partial"
else
    target="$ARCHIVE/$name"
    cp "$source_path" "$target.partial"
fi
chmod 0640 "$target.partial"
sync "$target.partial"
mv "$target.partial" "$target"
