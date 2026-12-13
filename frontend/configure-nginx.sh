#!/bin/sh
set -eu

origin=${ASTROVERSE_TEXTURE_ORIGIN:-}
if [ -n "$origin" ]; then
    case "$origin" in
        *[!a-zA-Z0-9:/._-]*) echo 'Invalid character in ASTROVERSE_TEXTURE_ORIGIN' >&2; exit 1 ;;
    esac
    pattern='https://'
    if [ "${ASTROVERSE_TEXTURE_ALLOW_HTTP:-}" = 1 ]; then
        pattern='https?://'
    fi
    if ! printf '%s\n' "$origin" | grep -Eq "^${pattern}[a-zA-Z0-9]([a-zA-Z0-9.-]*[a-zA-Z0-9])?(:[0-9]{1,5})?(/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)*$"; then
        echo 'Invalid ASTROVERSE_TEXTURE_ORIGIN: expected an HTTPS origin and optional object prefix without a trailing slash' >&2
        exit 1
    fi
fi

physics=backend:8000
if [ "${ASTROVERSE_SPLIT_API:-}" = 1 ]; then
    physics=physics:8000
fi

{
    printf 'set $texture_origin "%s";\n' "$origin"
    printf 'set $physics_upstream %s;\n' "$physics"
} > /tmp/astroverse-gateway.conf
