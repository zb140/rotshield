#!/bin/bash
# Optional Unraid API integration. Test roots must never resolve to the real host.
set -Eeuo pipefail
mode=${1:?expected install or remove}
[[ $mode == install || $mode == remove ]] || exit 2
root=${ROTSHIELD_API_TEST_ROOT:-}
if [[ -n $root ]]; then
    [[ $root == /* && $root != / && -d $root ]] || exit 2
    root=${root%/}
fi
home="$root/usr/local/unraid-api"
nodes="$home/node_modules"
name=unraid-api-plugin-rotshield
target="$nodes/$name"
payload="$root/usr/local/emhttp/plugins/rotshield/api"
config="$root/boot/config/plugins/dynamix.my.servers/configs/api.json"
vendor="$root/usr/local/share/dynamix.unraid.net/config/vendor_archive.json"
cli="$root/usr/local/bin/unraid-api"
[[ -f $home/package.json && -d $nodes && -x $cli ]] || exit 0
if [[ $mode == install && ! -f $payload/package.json ]]; then exit 0; fi
command -v jq >/dev/null || {
    echo 'RotShield API: jq is required' >&2
    exit 1
}
[[ -f $vendor && -f $config ]] || {
    echo 'RotShield API: missing vendor or API configuration' >&2
    exit 1
}
version=$(jq -er '.api_version | strings | select(test("^[0-9A-Za-z._-]+$"))' "$vendor")
archive="$root/boot/config/plugins/dynamix.my.servers/node_modules-for-v${version}.tar.xz"
expected=$(jq -er '.vendor_store_path | strings' "$vendor")
[[ $expected == "/boot/config/plugins/dynamix.my.servers/node_modules-for-v${version}.tar.xz" ]] || {
    echo 'RotShield API: unexpected vendor archive path' >&2
    exit 1
}
[[ ! -L $home/package.json && ! -L $config && ! -L $archive ]] || {
    echo 'RotShield API: refusing symlinked state file' >&2
    exit 1
}
if [[ $mode == install ]]; then
    jq -e --arg n "$name" '.name == $n and (.main | type == "string")' "$payload/package.json" >/dev/null
    [[ -f $payload/dist/index.js ]] || exit 1
fi
jq -e 'type == "object" and ((.peerDependencies // {}) | type == "object") and ((.peerDependenciesMeta // {}) | type == "object")' "$home/package.json" >/dev/null
jq -e 'type == "object" and ((.plugins // []) | type == "array")' "$config" >/dev/null
status=$("$cli" status) || {
    echo 'RotShield API: cannot determine service status' >&2
    exit 1
}
case "$status" in
'') running=false ;;
*online*) running=true ;;
*)
    echo 'RotShield API: unrecognized service status' >&2
    exit 1
    ;;
esac
# Avoid flash writes and service interruption when already reconciled.
if [[ $mode == install ]] && [[ -d $target && ! -L $target ]] && diff -qr "$payload" "$target" >/dev/null &&
    jq -e --arg n "$name" '.peerDependencies[$n] == "*" and .peerDependenciesMeta[$n].optional == true' "$home/package.json" >/dev/null &&
    jq -e --arg n "$name" '[.plugins[]? | select(. == $n)] | length == 1' "$config" >/dev/null &&
    [[ -f $archive ]] && tar -xJO -f "$archive" "node_modules/$name/package.json" 2>/dev/null | cmp -s - "$payload/package.json" &&
    tar -xJO -f "$archive" "node_modules/$name/dist/index.js" 2>/dev/null | cmp -s - "$payload/dist/index.js" &&
    { [[ ! -f $payload/dist/index.d.ts ]] || tar -xJO -f "$archive" "node_modules/$name/dist/index.d.ts" 2>/dev/null | cmp -s - "$payload/dist/index.d.ts"; }; then
    exit 0
fi
if [[ $mode == remove && ! -e $target && ! -L $target ]] &&
    jq -e --arg n "$name" '(.peerDependencies[$n] == null) and (.peerDependenciesMeta[$n] == null)' "$home/package.json" >/dev/null &&
    jq -e --arg n "$name" '[.plugins[]? | select(. == $n or startswith($n + "@"))] | length == 0' "$config" >/dev/null &&
    { [[ ! -f $archive ]] || ! tar -tJf "$archive" | grep -q "^node_modules/$name/"; }; then exit 0; fi
work=$(mktemp -d "$home/.rotshield-api.XXXXXXXX")
chmod 700 "$work"
cp -p "$home/package.json" "$work/package.json"
cp -p "$config" "$work/api.json"
if [[ -e $archive ]]; then cp -p "$archive" "$work/archive"; fi
had_target=false
if [[ -e $target || -L $target ]]; then had_target=true; fi
stopped=false
changed=false
target_changed=false
committed=false
atomic_copy() {
    local src=$1 dest=$2 tmp
    tmp=$(mktemp "${dest}.rotshield.XXXXXXXX")
    cp -p "$src" "$tmp" && mv -fT "$tmp" "$dest" || {
        rm -f "$tmp"
        return 1
    }
}
rollback() {
    local rc=$?
    trap - EXIT
    rm -f "$work/header"
    if ! $committed; then
        echo 'RotShield API: rolling back failed operation' >&2
        if $changed; then
            if $target_changed; then
                rm -rf "$target"
                if $had_target && [[ -e $work/target || -L $work/target ]]; then mv -T "$work/target" "$target" || echo "RotShield API: target recovery retained at $work/target" >&2; fi
            fi
            atomic_copy "$work/package.json" "$home/package.json" || echo "RotShield API: restore $work/package.json manually" >&2
            atomic_copy "$work/api.json" "$config" || echo "RotShield API: restore $work/api.json manually" >&2
            if [[ -f $work/archive ]]; then atomic_copy "$work/archive" "$archive" || echo "RotShield API: restore $work/archive manually" >&2; else rm -f "$archive"; fi
        fi
        if $stopped; then "$cli" start >/dev/null || echo 'RotShield API: failed to restart prior service' >&2; fi
        echo "RotShield API: recovery files retained at $work" >&2
    else
        rm -rf "$work"
    fi
    exit "$rc"
}
trap rollback EXIT
# Prepare replacements before stopping the service.
if [[ $mode == install ]]; then
    cp -a "$payload" "$work/new-target"
    jq --arg n "$name" '.peerDependencies = ((.peerDependencies // {}) + {($n): "*"}) | .peerDependenciesMeta = ((.peerDependenciesMeta // {}) + {($n): {"optional": true}})' "$work/package.json" >"$work/new-package"
    jq --arg n "$name" '.plugins = (((.plugins // []) | map(select(. != $n and (startswith($n + "@") | not)))) + [$n])' "$work/api.json" >"$work/new-api"
else
    jq --arg n "$name" 'del(.peerDependencies[$n], .peerDependenciesMeta[$n])' "$work/package.json" >"$work/new-package"
    jq --arg n "$name" 'if .plugins then .plugins |= map(select(. != $n and (startswith($n + "@") | not))) else . end' "$work/api.json" >"$work/new-api"
fi
chmod --reference="$home/package.json" "$work/new-package"
chmod --reference="$config" "$work/new-api"
if $running; then
    stopped=true
    "$cli" stop >/dev/null
fi
changed=true
if $had_target; then mv -T "$target" "$work/target"; fi
target_changed=true
if [[ $mode == install ]]; then mv -T "$work/new-target" "$target"; fi
atomic_copy "$work/new-package" "$home/package.json"
atomic_copy "$work/new-api" "$config"
# Reconcile against the vendor archive, not the potentially incomplete live tree.
mkdir "$work/archive-tree"
if [[ -f $archive ]]; then
    tar -xJf "$archive" -C "$work/archive-tree" --exclude="node_modules/$name" --exclude="node_modules/$name/*"
else
    cp -a "$nodes" "$work/archive-tree/node_modules"
    rm -rf "$work/archive-tree/node_modules/$name"
fi
[[ -d $work/archive-tree/node_modules && ! -L $work/archive-tree/node_modules ]] || exit 1
if [[ $mode == install ]]; then cp -a "$payload" "$work/archive-tree/node_modules/$name"; fi
# Create alongside the original so a failed compression cannot destroy it.
tmp_archive=$(mktemp "${archive}.rotshield.XXXXXXXX")
if ! XZ_OPT=-5 tar -cJf "$tmp_archive" -C "$work/archive-tree" node_modules; then
    rm -f "$tmp_archive"
    exit 1
fi
if ! tar -tJf "$tmp_archive" >/dev/null; then
    rm -f "$tmp_archive"
    exit 1
fi
mv -fT "$tmp_archive" "$archive"
if $running; then
    "$cli" start >/dev/null
    # An API key is optional. Never place it in a process argument or log.
    credentials="$root/boot/config/plugins/dynamix.my.servers/myservers.cfg"
    key=''
    if [[ -f $credentials ]]; then key=$(sed -n 's/^apikey="\([^"]*\)"$/\1/p' "$credentials" | sed -n '1p'); fi
    if [[ -n $key ]] && command -v curl >/dev/null; then
        printf 'x-api-key: %s\n' "$key" >"$work/header"
        chmod 600 "$work/header"
        ok=false
        for ((i = 0; i < ${ROTSHIELD_API_ATTEMPTS:-20}; i++)); do
            if [[ $mode == install ]]; then
                response=$(curl -fsS --max-time 2 --header "@$work/header" --header 'Content-Type: application/json' --data '{"query":"query { rotshield { __typename } }"}' http://127.0.0.1/graphql 2>/dev/null || true)
                if jq -e '.data.rotshield.__typename == "RotShieldStatus" and (.errors == null)' <<<"$response" >/dev/null 2>&1; then
                    ok=true
                    break
                fi
            else
                response=$(curl -fsS --max-time 2 --header "@$work/header" --header 'Content-Type: application/json' --data '{"query":"query { __type(name: \"Query\") { fields { name } } }"}' http://127.0.0.1/graphql 2>/dev/null || true)
                if jq -e '.data.__type.fields | type == "array" and all(.[]; .name != "rotshield")' <<<"$response" >/dev/null 2>&1; then
                    ok=true
                    break
                fi
            fi
            sleep "${ROTSHIELD_API_INTERVAL:-1}"
        done
        $ok || {
            "$cli" stop >/dev/null || true
            exit 1
        }
    else
        echo 'RotShield API: GraphQL readiness not verified (no local API key or curl)' >&2
    fi
    stopped=false
fi
committed=true
