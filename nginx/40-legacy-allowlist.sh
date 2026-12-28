#!/bin/sh
set -euf

OUT_FILE="${OUT_FILE:-/etc/nginx/snippets/legacy_allow.conf}"
mkdir -p "$(dirname "$OUT_FILE")"

# Strip surrounding quotes if present and split on commas or whitespace
entries=$(printf '%s' "${LEGACY_ALLOWED_IPS:-}" | tr -d "\"'" | tr ',\t\r\n' '    ')

# Strip CR/LF and optional surrounding quotes from the monitoring token
token=$(printf '%s' "${LEGACY_MONITOR_TOKEN:-}" | tr -d '\r\n')
case "$token" in
    \"*\") token=${token#\"}; token=${token%\"} ;;
    \'*\') token=${token#\'}; token=${token%\'} ;;
esac

ip_count=0
{
    echo "# Generated at container startup from LEGACY_ALLOWED_IPS and LEGACY_MONITOR_TOKEN"
    echo "geo \$legacy_ip_allowed {"
    echo "    default 0;"
    for entry in $entries; do
        if [ "$entry" = "all" ]; then
            echo "    0.0.0.0/0 1;"
            echo "    ::/0 1;"
        else
            printf '    %s 1;\n' "$entry"
        fi
        ip_count=$((ip_count + 1))
    done
    echo "}"
    echo ""
    echo "map \$http_x_monitor_token \$legacy_token_allowed {"
    echo "    default 0;"
    if [ -n "$token" ]; then
        escaped_token=$(printf '%s' "$token" | sed 's/\\/\\\\/g; s/"/\\"/g; s/^~/\\~/')
        printf '    "%s" 1;\n' "$escaped_token"
    fi
    echo "}"
    echo ""
    echo "map \"\$legacy_ip_allowed:\$legacy_token_allowed\" \$legacy_allowed {"
    echo "    \"0:0\" 0;"
    echo "    default 1;"
    echo "}"
} > "$OUT_FILE"

token_status="not configured"
if [ -n "$token" ]; then
    token_status="configured"
fi

if [ "$ip_count" -eq 0 ] && [ -z "$token" ]; then
    echo "40-legacy-allowlist.sh: WARNING: LEGACY_ALLOWED_IPS and LEGACY_MONITOR_TOKEN are both empty; all restricted legacy endpoints will return 403"
else
    echo "40-legacy-allowlist.sh: configured $ip_count IP rule(s), X-Monitor-Token $token_status"
fi
