#!/bin/sh
set -eu

stage=${1:-/textures}
manifest=${2:-/surface-sources.json}
endpoint=http://texture-store:9000
bucket=astroverse-textures

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

# The stager uses the release manifest to produce this content-addressed tree.
# Check every input before creating a bucket or changing object metadata.
expected_keys=$(jq -er '
    if (.objects | type) == "array" then .objects[] else error("Invalid texture objects") end
    | .surface.url
    | if type == "string" and test("^/planet-textures/[0-9a-f]{64}/[a-z0-9-]+[.]jpg$")
      then ltrimstr("/planet-textures/")
      else error("Invalid texture URL") end
' "$manifest") || fail "Cannot read pinned texture keys from $manifest"
set -- "$stage"/*/*.jpg
seen=
staged_keys=
for texture do
    [ -f "$texture" ] || fail "Missing staged texture: $texture"
    key=${texture#"$stage"/}
    digest=${key%/*}
    filename=${key##*/}
    body=${filename%.jpg}
    case "$digest" in
        ''|*[!0123456789abcdef]*) fail "Invalid staged digest: $key" ;;
    esac
    [ "${#digest}" -eq 64 ] || fail "Invalid staged digest: $key"
    case "$body" in
        ''|*[!abcdefghijklmnopqrstuvwxyz0123456789-]*) fail "Invalid staged body ID: $key" ;;
    esac
    case " $seen " in
        *" $body "*) fail "Duplicate staged body: $body" ;;
    esac
    seen="$seen $body"
    checksum=$(sha256sum "$texture")
    [ "${checksum%% *}" = "$digest" ] || fail "Staged texture checksum mismatch: $key"
    staged_keys="$staged_keys$key
"
done
expected_sorted=$(printf '%s\n' "$expected_keys" | LC_ALL=C sort)
staged_sorted=$(printf '%s' "$staged_keys" | LC_ALL=C sort)
[ "$staged_sorted" = "$expected_sorted" ] || fail 'Staged texture keys do not match the release manifest'

: "${RUSTFS_ACCESS_KEY:?Set the local RustFS access key}"
: "${RUSTFS_SECRET_KEY:?Set the local RustFS secret key}"
export AWS_ACCESS_KEY_ID="$RUSTFS_ACCESS_KEY"
export AWS_SECRET_ACCESS_KEY="$RUSTFS_SECRET_KEY"
export AWS_EC2_METADATA_DISABLED=true
export AWS_REQUEST_CHECKSUM_CALCULATION=when_required
export AWS_CONFIG_FILE="/tmp/astroverse-texture-aws-$$"
trap 'rm -f "$AWS_CONFIG_FILE"' EXIT
printf '[default]\nregion = us-east-1\ns3 =\n    addressing_style = path\n' > "$AWS_CONFIG_FILE"

s3() {
    aws --endpoint-url "$endpoint" --no-cli-pager s3api "$@"
}

if head_result=$(s3 head-bucket --bucket "$bucket" 2>&1); then
    :
else
    head_status=$?
    case "$head_result" in
        *'An error occurred (404) when calling the HeadBucket operation:'*)
            s3 create-bucket --bucket "$bucket" >/dev/null
            ;;
        *)
            printf '%s\n' "$head_result" >&2
            exit "$head_status"
            ;;
    esac
fi

for texture do
    s3 put-object --bucket "$bucket" --key "${texture#"$stage"/}" --body "$texture" \
        --content-type image/jpeg --cache-control 'public, max-age=31536000, immutable' >/dev/null
done

# Browsers read through nginx without storage credentials.
policy='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":"*","Action":"s3:GetObject","Resource":"arn:aws:s3:::astroverse-textures/*"}]}'
s3 put-bucket-policy --bucket "$bucket" --policy "$policy" >/dev/null
printf 'Published %s textures to %s\n' "$#" "$bucket"
