#!/bin/sh
set -euf

OUT_FILE="/etc/nginx/snippets/legacy_allow.conf"
mkdir -p "$(dirname "$OUT_FILE")"

# Strip surrounding quotes if present and split on commas or whitespace
entries=$(printf '%s' "${LEGACY_ALLOWED_IPS:-}" | tr -d "\"'" | tr ',\t\r\n' '    ')

count=0
{
    echo "# Generated at container startup from LEGACY_ALLOWED_IPS"
    for entry in $entries; do
        echo "allow $entry;"
        count=$((count + 1))
    done
    echo "deny all;"
} > "$OUT_FILE"

if [ "$count" -eq 0 ]; then
    echo "40-legacy-allowlist.sh: WARNING: LEGACY_ALLOWED_IPS is empty; all restricted legacy endpoints will return 403"
else
    echo "40-legacy-allowlist.sh: configured $count allow rule(s) for legacy endpoints"
fi
