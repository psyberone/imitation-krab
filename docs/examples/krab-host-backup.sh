#!/bin/sh

# Reference host-owned backup wrapper. This file is not installed or invoked by
# Krab. Copy it to an operator-controlled path, review it, and configure the
# public age recipient files and absolute directories below through the
# scheduler environment.

set -eu
umask 077

: "${KRAB_COMPOSE_DIR:?set KRAB_COMPOSE_DIR to the directory containing compose.yaml}"
: "${KRAB_DB_BACKUP_DIR:?set KRAB_DB_BACKUP_DIR to an off-volume host directory}"
: "${KRAB_PEPPER_BACKUP_DIR:?set KRAB_PEPPER_BACKUP_DIR to a separately protected directory}"
: "${KRAB_DB_AGE_RECIPIENT_FILE:?set KRAB_DB_AGE_RECIPIENT_FILE}"
: "${KRAB_PEPPER_AGE_RECIPIENT_FILE:?set KRAB_PEPPER_AGE_RECIPIENT_FILE}"

KRAB_BACKUP_KEEP=${KRAB_BACKUP_KEEP:-14}
case "$KRAB_BACKUP_KEEP" in
    ''|*[!0-9]*)
        printf '%s\n' "KRAB_BACKUP_KEEP must be a positive integer" >&2
        exit 2
        ;;
esac
if [ "$KRAB_BACKUP_KEEP" -lt 1 ]; then
    printf '%s\n' "KRAB_BACKUP_KEEP must be at least 1" >&2
    exit 2
fi

for required_tool in docker age cmp; do
    if ! command -v "$required_tool" >/dev/null 2>&1; then
        printf 'required command not found: %s\n' "$required_tool" >&2
        exit 2
    fi
done

for absolute_path in \
    "$KRAB_COMPOSE_DIR" \
    "$KRAB_DB_BACKUP_DIR" \
    "$KRAB_PEPPER_BACKUP_DIR" \
    "$KRAB_DB_AGE_RECIPIENT_FILE" \
    "$KRAB_PEPPER_AGE_RECIPIENT_FILE"
do
    case "$absolute_path" in
        /*) ;;
        *)
            printf 'path must be absolute: %s\n' "$absolute_path" >&2
            exit 2
            ;;
    esac
    case "$absolute_path" in
        *:*)
            printf 'path must not contain a colon: %s\n' "$absolute_path" >&2
            exit 2
            ;;
    esac
done

if [ "$KRAB_DB_BACKUP_DIR" = "$KRAB_PEPPER_BACKUP_DIR" ]; then
    printf '%s\n' "database and pepper backup directories must differ" >&2
    exit 2
fi
if [ ! -f "$KRAB_COMPOSE_DIR/compose.yaml" ]; then
    printf '%s\n' "compose.yaml was not found in KRAB_COMPOSE_DIR" >&2
    exit 2
fi
for protected_dir in "$KRAB_DB_BACKUP_DIR" "$KRAB_PEPPER_BACKUP_DIR"; do
    if [ ! -d "$protected_dir" ] || [ -L "$protected_dir" ]; then
        printf 'backup directory must be an existing non-symlink directory: %s\n' \
            "$protected_dir" >&2
        exit 2
    fi
    chmod 0700 "$protected_dir"
done
for recipient_file in \
    "$KRAB_DB_AGE_RECIPIENT_FILE" \
    "$KRAB_PEPPER_AGE_RECIPIENT_FILE"
do
    if [ ! -f "$recipient_file" ] || [ -L "$recipient_file" ] || \
        [ ! -r "$recipient_file" ]; then
        printf 'recipient file must be a readable non-symlink file: %s\n' \
            "$recipient_file" >&2
        exit 2
    fi
done
if cmp -s "$KRAB_DB_AGE_RECIPIENT_FILE" \
    "$KRAB_PEPPER_AGE_RECIPIENT_FILE"; then
    printf '%s\n' "database and pepper backups require distinct recipients" >&2
    exit 2
fi

compose() {
    docker compose \
        --project-directory "$KRAB_COMPOSE_DIR" \
        --file "$KRAB_COMPOSE_DIR/compose.yaml" \
        "$@"
}

log() {
    printf '%s imitation-krab-backup %s\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

compose config --quiet

run_id="$(date -u +%Y%m%dT%H%M%SZ)-$$"
lock_dir="$KRAB_DB_BACKUP_DIR/.krab-backup.lock"
if ! mkdir "$lock_dir"; then
    printf 'another backup may be running; lock exists: %s\n' "$lock_dir" >&2
    exit 1
fi

db_stage="$KRAB_DB_BACKUP_DIR/.krab-staging-$run_id"
pepper_stage="$KRAB_PEPPER_BACKUP_DIR/.krab-staging-$run_id"
db_partial="$KRAB_DB_BACKUP_DIR/.krab-$run_id.db.age.partial"
pepper_partial="$KRAB_PEPPER_BACKUP_DIR/.krab-$run_id.pepper.age.partial"
marker_partial="$KRAB_DB_BACKUP_DIR/.krab-$run_id.complete.partial"
db_final="$KRAB_DB_BACKUP_DIR/krab-$run_id.db.age"
pepper_final="$KRAB_PEPPER_BACKUP_DIR/krab-$run_id.pepper.age"
marker_final="$KRAB_DB_BACKUP_DIR/krab-$run_id.complete"

on_exit() {
    exit_status=$?
    trap - 0 1 2 15
    for partial in "$db_partial" "$pepper_partial" "$marker_partial"; do
        if [ -e "$partial" ]; then
            log "removing incomplete artifact $partial" >&2
            rm -f "$partial" || :
        fi
    done
    for stage in "$db_stage" "$pepper_stage"; do
        if [ -d "$stage" ]; then
            log "removing plaintext staging directory $stage" >&2
            rm -rf "$stage" || :
        fi
    done
    rmdir "$lock_dir" 2>/dev/null || :
    if [ "$exit_status" -eq 0 ]; then
        log "completed run $run_id"
        command -v logger >/dev/null 2>&1 && \
            logger -t imitation-krab-backup "completed run $run_id" || :
    else
        log "FAILED run $run_id with exit $exit_status" >&2
        command -v logger >/dev/null 2>&1 && \
            logger -t imitation-krab-backup \
                "FAILED run $run_id with exit $exit_status" || :
    fi
    exit "$exit_status"
}
trap on_exit 0
trap 'exit 2' 1 2 15

mkdir "$db_stage" "$pepper_stage"
host_system=$(uname -s)
if [ "$host_system" = "Linux" ]; then
    if [ "$(id -u)" -ne 0 ]; then
        printf '%s\n' \
            "the Linux reference recipe must run as root for UID 10001 bind-mount access" >&2
        exit 2
    fi
    chown 10001:10001 "$db_stage" "$pepper_stage"
    chmod 0700 "$db_stage" "$pepper_stage"
else
    # Docker Desktop maps these dedicated, parent-protected staging paths into
    # its VM. Write/execute permission lets the non-root Krab container create
    # the snapshot without making the parent backup directories listable.
    chmod 0733 "$db_stage" "$pepper_stage"
fi

log "creating verified SQLite snapshot for run $run_id"
compose --profile admin run --rm --no-deps -T \
    --volume "$db_stage:/var/lib/imitation-krab/export:rw" \
    krab-admin admin backup \
    "/var/lib/imitation-krab/export/krab-$run_id.db"

log "copying matching pepper into separate plaintext staging"
compose --profile admin run --rm --no-deps -T \
    --volume "$pepper_stage:/var/lib/imitation-krab/export:rw" \
    --env "KRAB_BACKUP_RUN_ID=$run_id" \
    --entrypoint /bin/sh \
    krab-admin -ceu '
        test -f "$KRAB_PEPPER_FILE"
        cp "$KRAB_PEPPER_FILE" \
            "/var/lib/imitation-krab/export/pepper-$KRAB_BACKUP_RUN_ID.key"
        chmod 0600 \
            "/var/lib/imitation-krab/export/pepper-$KRAB_BACKUP_RUN_ID.key"
    '

db_plain="$db_stage/krab-$run_id.db"
pepper_plain="$pepper_stage/pepper-$run_id.key"
for plaintext in "$db_plain" "$pepper_plain"; do
    if [ ! -f "$plaintext" ] || [ -L "$plaintext" ]; then
        printf 'expected plaintext artifact was not created: %s\n' "$plaintext" >&2
        exit 1
    fi
done
for destination in \
    "$db_partial" "$pepper_partial" "$marker_partial" \
    "$db_final" "$pepper_final" "$marker_final"
do
    if [ -e "$destination" ]; then
        printf 'refusing to overwrite backup artifact: %s\n' "$destination" >&2
        exit 1
    fi
done

log "encrypting database snapshot"
age --encrypt \
    --recipients-file "$KRAB_DB_AGE_RECIPIENT_FILE" \
    --output "$db_partial" \
    "$db_plain"
log "encrypting pepper with its separate recipient"
age --encrypt \
    --recipients-file "$KRAB_PEPPER_AGE_RECIPIENT_FILE" \
    --output "$pepper_partial" \
    "$pepper_plain"
chmod 0600 "$db_partial" "$pepper_partial"
mv "$pepper_partial" "$pepper_final"
mv "$db_partial" "$db_final"
printf 'run_id=%s\ndatabase=%s\npepper=%s\n' \
    "$run_id" "${db_final##*/}" "${pepper_final##*/}" >"$marker_partial"
chmod 0600 "$marker_partial"
mv "$marker_partial" "$marker_final"
log "published complete encrypted pair $run_id"

prune_complete_pairs() (
    set -- "$KRAB_DB_BACKUP_DIR"/krab-*.complete
    if [ ! -e "$1" ]; then
        exit 0
    fi
    pair_count=$#
    while [ "$pair_count" -gt "$KRAB_BACKUP_KEEP" ]; do
        old_marker=$1
        marker_name=${old_marker##*/}
        old_run_id=${marker_name#krab-}
        old_run_id=${old_run_id%.complete}
        old_db="$KRAB_DB_BACKUP_DIR/krab-$old_run_id.db.age"
        old_pepper="$KRAB_PEPPER_BACKUP_DIR/krab-$old_run_id.pepper.age"
        if [ ! -f "$old_db" ] || [ ! -f "$old_pepper" ]; then
            printf 'retention stopped at incomplete pair: %s\n' "$old_run_id" >&2
            exit 1
        fi
        log "retention deleting pepper artifact $old_pepper"
        rm "$old_pepper"
        log "retention deleting database artifact $old_db"
        rm "$old_db"
        log "retention deleting completion marker $old_marker"
        rm "$old_marker"
        shift
        pair_count=$((pair_count - 1))
    done
)

prune_complete_pairs
