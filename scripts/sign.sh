#!/usr/bin/env bash
# sign.sh ZIP VERSION OUT: writes OUT, the signed statement of what the newest
# direct.zip is. The private key (PEM) comes from LIST_SIGNING_KEY.
set -euo pipefail
zip=$1 version=$2 out=$3
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
(umask 077 && printf '%s\n' "${LIST_SIGNING_KEY:?is not set}" > "$work/key")

size=$(($(wc -c < "$zip")))
hash=$(openssl dgst -sha256 -r "$zip" | cut -d' ' -f1)
printf '{"version":"%s","size":%s,"sha256":"%s"}' "$version" "$size" "$hash" > "$work/payload"
{ printf 'undoor.routing-rules.v1\0'; cat "$work/payload"; } > "$work/message"
openssl pkeyutl -sign -rawin -inkey "$work/key" -in "$work/message" -out "$work/signature"

# An app knows only the keys in keys/. Signed with any other, every app would
# refuse the update, so stop here instead.
for key in "$root"/keys/*.pem; do
    if openssl pkeyutl -verify -rawin -pubin -inkey "$key" -in "$work/message" -sigfile "$work/signature" >/dev/null 2>&1; then
        printf '{"payload":"%s","signature":"%s"}\n' \
            "$(openssl base64 -A -in "$work/payload")" "$(openssl base64 -A -in "$work/signature")" > "$out"
        exit 0
    fi
done
echo "sign.sh: the signing key is not one of keys/" >&2
exit 1
