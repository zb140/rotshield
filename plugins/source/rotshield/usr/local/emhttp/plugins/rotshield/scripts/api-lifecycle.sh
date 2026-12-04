#!/bin/bash
# Reconcile the optional API extension without touching other vendor packages.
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
payload_version=0.2.0
target="$nodes/$name"
payload="$root/usr/local/emhttp/plugins/rotshield/api"
config="$root/boot/config/plugins/dynamix.my.servers/configs/api.json"
vendor="$root/usr/local/share/dynamix.unraid.net/config/vendor_archive.json"
cli="$root/usr/local/bin/unraid-api"
pm2="$nodes/pm2/bin/pm2"
node="$root/usr/local/bin/node"
pm2_home="$root/var/log/.pm2"
proc="${root}/proc"
[[ -f $home/package.json && -d $nodes && -x $cli ]] || exit 0
[[ $mode != install || -f $payload/package.json ]] || exit 0
for cmd in jq tar xz flock timeout; do command -v "$cmd" >/dev/null || {
    echo "RotShield API: missing $cmd" >&2
    exit 1
}; done
exec 9>"$home/.rotshield-api.lock"
flock -x 9
[[ -f $vendor && -f $config ]] || {
    echo 'RotShield API: missing configuration' >&2
    exit 1
}
archive_path=$(jq -er '.vendor_store_path | strings | select(startswith("/") and length > 1)' "$vendor") || exit 1
case "$archive_path" in *'/../'* | *'/./'* | *'//'*)
    echo 'RotShield API: unsafe archive path' >&2
    exit 1
    ;;
esac
archive="$root$archive_path"
[[ $(realpath -m -- "$archive") == "$root/"* ]] || {
    echo 'RotShield API: unsafe archive path' >&2
    exit 1
}
[[ ! -e $archive || -f $archive ]] || {
    echo 'RotShield API: archive is not a regular file' >&2
    exit 1
}
[[ -d ${archive%/*} ]] || {
    echo 'RotShield API: archive directory missing' >&2
    exit 1
}
[[ ! -L $home/package.json && ! -L $config && ! -L $archive && ! -L $target ]] || {
    echo 'RotShield API: refusing symlinked state' >&2
    exit 1
}
if [[ $mode == install ]]; then
    jq -e '.api_version == "4.37.5"' "$vendor" >/dev/null || {
        echo 'RotShield API: unsupported API version' >&2
        exit 1
    }
fi
jq -e 'type == "object" and ((.peerDependencies // {}) | type == "object") and ((.peerDependenciesMeta // {}) | type == "object")' "$home/package.json" >/dev/null
jq -e 'type == "object" and ((.plugins // []) | type == "array" and all(.[]; type == "string"))' "$config" >/dev/null
if [[ $mode == install ]]; then
    jq -e --arg n "$name" --arg v "$payload_version" '.name == $n and .version == $v and .main == "dist/index.js" and .unraid.apiVersion == "1" and .unraid.adapter == "nestjs"' "$payload/package.json" >/dev/null || {
        echo 'RotShield API: unsupported payload metadata' >&2
        exit 1
    }
    [[ -f $payload/dist/index.js && -f $payload/dist/index.d.ts ]] || exit 1
    [[ $(find "$payload" -mindepth 1 -printf '%P\n' | LC_ALL=C sort) == $'dist\ndist/index.d.ts\ndist/index.js\npackage.json' ]] || {
        echo 'RotShield API: unexpected payload files' >&2
        exit 1
    }
    [[ ! -L $payload/package.json && ! -L $payload/dist && ! -L $payload/dist/index.js && ! -L $payload/dist/index.d.ts ]] || exit 1
    for dep in @nestjs/common @nestjs/graphql @unraid/shared; do
        [[ -f $nodes/$dep/package.json ]] || {
            echo "RotShield API: missing host dependency $dep" >&2
            exit 1
        }
    done
fi
if [[ -e $target ]]; then
    [[ -d $target && -f $target/package.json ]] && jq -e --arg n "$name" '.name == $n' "$target/package.json" >/dev/null || {
        echo 'RotShield API: refusing unowned live payload' >&2
        exit 1
    }
fi
work=$(mktemp -d "$home/.rotshield-api.XXXXXXXX")
committed=false
changed=false
stopped=false
candidate_started=false
live_changed=false
package_changed=false
config_changed=false
archive_changed=false
archive_existed=false
[[ ! -f $archive ]] || archive_existed=true
cleanup() {
    rc=$?
    trap - EXIT
    if ! $committed && $candidate_started; then
        if ! api_cli 30 stop >/dev/null 2>&1; then
            echo 'RotShield API: candidate stop failed; recovery files retained and rollback not attempted' >&2
            echo "RotShield API: recovery files retained at $work" >&2
            exit "$rc"
        fi
    fi
    if ! $committed && $changed; then
        echo 'RotShield API: rolling back failed operation' >&2
        if $live_changed; then
            rm -rf "$target"
            if [[ -e $work/old-target ]]; then mv -T "$work/old-target" "$target" || echo "RotShield API: restore $work/old-target manually" >&2; fi
        fi
        if $package_changed; then atomic_copy "$work/old-package" "$home/package.json" || echo "RotShield API: restore $work/old-package manually" >&2; fi
        if $config_changed; then atomic_copy "$work/old-config" "$config" || echo "RotShield API: restore $work/old-config manually" >&2; fi
        if $archive_changed; then
            if $archive_existed; then
                atomic_copy "$work/old-archive" "$archive" || echo "RotShield API: restore $work/old-archive manually" >&2
            else rm -f "$archive"; fi
        fi
    fi
    if ! $committed && $stopped; then
        if ! api_cli 30 start >/dev/null 2>&1 || ! wait_online; then
            echo 'RotShield API: failed to verify restart of prior service' >&2
        fi
    fi
    if $committed || ! $changed; then rm -rf "$work"; else echo "RotShield API: recovery files retained at $work" >&2; fi
    exit "$rc"
}
trap cleanup EXIT
atomic_copy() {
    local tmp
    tmp=$(mktemp "${2}.rotshield.XXXXXXXX")
    cp -p "$1" "$tmp" && mv -fT "$tmp" "$2" || {
        rm -f "$tmp"
        return 1
    }
}
api_cli() {
    local limit=$1
    shift
    PM2_HOME="$pm2_home" PM2_DISCRETE_MODE=true PATH="$root/usr/local/bin:$PATH" timeout "$limit" "$node" "$cli" "$@"
}
service_state() {
    local json process pid executable script
    local -a args
    # Do not let the PM2 client create a daemon during cold boot. A missing
    # home is safe only when procfs shows no PM2 or API process either.
    if [[ ! -e $pm2_home && ! -L $pm2_home ]]; then
        [[ -d $proc && -r $proc ]] || {
            echo 'RotShield API: ambiguous PM2 state' >&2
            return 1
        }
        for process in "$proc"/[0-9]*; do
            [[ -d $process ]] || continue
            args=()
            if ! mapfile -d '' -t args <"$process/cmdline" 2>/dev/null; then
                [[ ! -d $process ]] && continue
                echo 'RotShield API: ambiguous PM2 state' >&2
                return 1
            fi
            executable=${args[0]:-}
            script=${args[1]:-}
            # PM2 titles carry their own home; do not confuse another daemon
            # or a diagnostic command mentioning an API path with this API.
            if [[ $executable == PM2*"God Daemon"*"(/var/log/.pm2)"* ]] ||
                [[ ${executable##*/} == unraid-api ]] ||
                { [[ ${executable##*/} == node || ${executable##*/} == nodejs ]] &&
                    [[ $script == /usr/local/bin/unraid-api || $script == /usr/local/unraid-api/dist/*.js || $script == /usr/local/unraid-api/node_modules/pm2/bin/pm2 ]]; }; then
                echo 'RotShield API: ambiguous PM2 state' >&2
                return 1
            fi
        done
        echo 'RotShield API: PM2 environment uninitialized; preparing offline' >&2
        echo stopped
        return 0
    fi
    if [[ ! -d $pm2_home || ! -r $pm2_home/pm2.pid || ! -S $pm2_home/rpc.sock || ! -S $pm2_home/pub.sock ]]; then
        echo 'RotShield API: ambiguous PM2 state' >&2
        return 1
    fi
    pid=$(cat "$pm2_home/pm2.pid")
    args=()
    if [[ ! $pid =~ ^[1-9][0-9]*$ ]] || ! kill -0 "$pid" 2>/dev/null ||
        ! mapfile -d '' -t args <"$proc/$pid/cmdline" 2>/dev/null ||
        [[ ${args[0]:-} != PM2*"God Daemon"*"(/var/log/.pm2)"* ]]; then
        echo 'RotShield API: ambiguous PM2 state' >&2
        return 1
    fi
    json=$(PM2_HOME="$pm2_home" PM2_DISCRETE_MODE=true PATH="$root/usr/local/bin:$PATH" timeout 5 "$node" "$pm2" jlist 2>/dev/null) || {
        echo 'RotShield API: PM2 query failed' >&2
        return 1
    }
    jq -er '
        if type != "array" or (all(.[]; type == "object" and (.name | type == "string")) | not) then error("invalid")
        else [ .[] | select(.name == "unraid-api") ] |
            if length == 0 then "stopped"
            elif length != 1 then error("duplicate")
            elif .[0].pm2_env.status == "stopped" then "stopped"
            elif .[0].pm2_env.status == "online" and (.[0].pid | type == "number" and . > 0 and . == floor) then "online:\(.[0].pid)"
            else error("unknown") end
        end' <<<"$json" 2>/dev/null || {
        echo 'RotShield API: invalid or ambiguous PM2 response' >&2
        return 1
    }
}
wait_online() {
    local state i stable=0 previous=''
    for ((i = 0; i < ${ROTSHIELD_API_ATTEMPTS:-20}; i++)); do
        if state=$(service_state) && [[ $state == online:* ]]; then
            if [[ $state == "$previous" ]]; then ((stable += 1)); else stable=1; fi
            previous=$state
            ((stable < 2)) || return 0
        else
            stable=0
            previous=''
        fi
        sleep "${ROTSHIELD_API_INTERVAL:-1}"
    done
    return 1
}
validate_tar() {
    local file=$1 list=$2
    tar --ignore-zeros -tf "$file" >"$list" || return 1
    # Only a node_modules tree is a valid vendor archive, with no traversal.
    awk 'BEGIN { root=0 } { p=$0; sub(/^\.\//, "", p); if (p == "node_modules" || p == "node_modules/") root=1; if (p !~ /^node_modules(\/|$)/ || p ~ /(^|\/)\.\.(\/|$)/ || p ~ /(^|\/)\.(\/|$)/ || p ~ /\/\//) exit 1 } END { if (!root) exit 1 }' "$list"
}
# Never extract untrusted archive paths; preserve unrelated tar records.
if $archive_existed; then
    xz -dc -- "$archive" >"$work/vendor.tar"
else
    tar -cf "$work/vendor.tar" -C "$home" --exclude="node_modules/$name" --exclude="node_modules/$name/*" node_modules
fi
validate_tar "$work/vendor.tar" "$work/list" || {
    echo 'RotShield API: invalid vendor archive' >&2
    exit 1
}
if grep -Eq "^([.]/)?node_modules/$name(/|$)" "$work/list"; then
    tar -xOf "$work/vendor.tar" "node_modules/$name/package.json" >"$work/archive-package" || {
        echo 'RotShield API: unowned archive entry' >&2
        exit 1
    }
    jq -e --arg n "$name" '.name == $n' "$work/archive-package" >/dev/null || {
        echo 'RotShield API: unowned archive payload' >&2
        exit 1
    }
    archive_present=true
else archive_present=false; fi
live_need=false
package_need=false
config_need=false
archive_need=false
if [[ $mode == install ]]; then
    [[ -d $target ]] && diff -qr "$payload" "$target" >/dev/null || live_need=true
    jq -e --arg n "$name" --arg v "$payload_version" '.peerDependencies[$n] == $v and .peerDependenciesMeta[$n].optional == true' "$home/package.json" >/dev/null || package_need=true
    jq -e --arg n "$name" '[.plugins[]? | select(. == $n or startswith($n + "@"))] == [$n]' "$config" >/dev/null || config_need=true
    if ! $archive_present; then archive_need=true; else
        expected_entries=$(printf '%s\n' "node_modules/$name" "node_modules/$name/dist" "node_modules/$name/dist/index.d.ts" "node_modules/$name/dist/index.js" "node_modules/$name/package.json" | LC_ALL=C sort)
        actual_entries=$(awk -v prefix="node_modules/$name" '{ sub(/^\.\//, ""); sub(/\/$/, ""); if ($0 == prefix || index($0, prefix "/") == 1) print }' "$work/list" | LC_ALL=C sort)
        [[ $actual_entries == "$expected_entries" ]] || archive_need=true
        for file in package.json dist/index.js dist/index.d.ts; do
            tar -xOf "$work/vendor.tar" "node_modules/$name/$file" 2>/dev/null | cmp -s - "$payload/$file" || archive_need=true
        done
    fi
else
    [[ ! -e $target ]] || live_need=true
    jq -e --arg n "$name" '((.peerDependencies // {}) | has($n) | not) and ((.peerDependenciesMeta // {}) | has($n) | not)' "$home/package.json" >/dev/null 2>&1 || package_need=true
    jq -e --arg n "$name" '[.plugins[]? | select(. == $n or startswith($n + "@"))] | length == 0' "$config" >/dev/null || config_need=true
    $archive_present && archive_need=true
fi
if ! $live_need && ! $package_need && ! $config_need && ! $archive_need; then
    committed=true
    exit 0
fi
if $archive_need; then
    if $archive_present; then tar --delete -f "$work/vendor.tar" "node_modules/$name"; fi
    if [[ $mode == install ]]; then
        mkdir -p "$work/add/node_modules"
        cp -a "$payload" "$work/add/node_modules/$name"
        tar -rf "$work/vendor.tar" -C "$work/add" "node_modules/$name"
    fi
    xz -c "$work/vendor.tar" >"$work/new-archive"
    xz -dc -- "$work/new-archive" >"$work/check.tar"
    validate_tar "$work/check.tar" "$work/check-list" || {
        echo 'RotShield API: invalid candidate archive' >&2
        exit 1
    }
    if [[ $mode == install ]]; then
        actual_entries=$(awk -v prefix="node_modules/$name" '{ sub(/^\.\//, ""); sub(/\/$/, ""); if ($0 == prefix || index($0, prefix "/") == 1) print }' "$work/check-list" | LC_ALL=C sort)
        expected_entries=$(printf '%s\n' "node_modules/$name" "node_modules/$name/dist" "node_modules/$name/dist/index.d.ts" "node_modules/$name/dist/index.js" "node_modules/$name/package.json" | LC_ALL=C sort)
        [[ $actual_entries == "$expected_entries" ]] || {
            echo 'RotShield API: unexpected candidate entries' >&2
            exit 1
        }
        for file in package.json dist/index.js dist/index.d.ts; do
            tar -xOf "$work/check.tar" "node_modules/$name/$file" | cmp -s - "$payload/$file" || {
                echo 'RotShield API: candidate payload mismatch' >&2
                exit 1
            }
        done
    elif grep -Eq "^([.]/)?node_modules/$name(/|$)" "$work/check-list"; then
        echo 'RotShield API: candidate still contains extension' >&2
        exit 1
    fi
    if $archive_existed; then reference=$archive; else reference=$config; fi
    chown --reference="$reference" "$work/new-archive"
    chmod --reference="$reference" "$work/new-archive"
fi
if $package_need; then
    if [[ $mode == install ]]; then
        jq --arg n "$name" --arg v "$payload_version" '.peerDependencies = ((.peerDependencies // {}) + {($n): $v}) | .peerDependenciesMeta = ((.peerDependenciesMeta // {}) + {($n): {"optional": true}})' "$home/package.json" >"$work/new-package"
    else jq --arg n "$name" 'del(.peerDependencies[$n], .peerDependenciesMeta[$n])' "$home/package.json" >"$work/new-package"; fi
    chown --reference="$home/package.json" "$work/new-package"
    chmod --reference="$home/package.json" "$work/new-package"
fi
if $config_need; then
    if [[ $mode == install ]]; then
        jq --arg n "$name" '.plugins = (((.plugins // []) | map(select(. != $n and (startswith($n + "@") | not)))) + [$n])' "$config" >"$work/new-config"
    else jq --arg n "$name" 'if .plugins then .plugins |= map(select(. != $n and (startswith($n + "@") | not))) else . end' "$config" >"$work/new-config"; fi
    chown --reference="$config" "$work/new-config"
    chmod --reference="$config" "$work/new-config"
fi
if $live_need && [[ $mode == install ]]; then cp -a "$payload" "$work/new-target"; fi
running=false
if $live_need || $package_need || $config_need; then
    status=$(service_state) || {
        echo 'RotShield API: cannot determine service status' >&2
        exit 1
    }
    if [[ $status == online:* ]]; then
        running=true
    elif [[ $status == stopped ]]; then
        :
    else
        echo 'RotShield API: unknown service status' >&2
        exit 1
    fi
fi
$package_need && cp -p "$home/package.json" "$work/old-package"
$config_need && cp -p "$config" "$work/old-config"
if $archive_need && $archive_existed; then cp -p "$archive" "$work/old-archive"; fi
if $running; then
    stopped=true
    api_cli 30 stop >/dev/null
fi
changed=true
if $live_need; then
    if [[ -e $target ]]; then mv -T "$target" "$work/old-target"; fi
    live_changed=true
    if [[ $mode == install ]]; then mv -T "$work/new-target" "$target"; fi
fi
if $package_need; then
    atomic_copy "$work/new-package" "$home/package.json"
    package_changed=true
fi
if $config_need; then
    atomic_copy "$work/new-config" "$config"
    config_changed=true
fi
if $archive_need; then
    atomic_copy "$work/new-archive" "$archive"
    archive_changed=true
fi
if $running; then
    candidate_started=true
    api_cli 30 start >/dev/null
    ok=false
    stable=0
    previous=''
    reason='PID stabilization failure'
    for ((i = 0; i < ${ROTSHIELD_API_ATTEMPTS:-20}; i++)); do
        if ! status=$(service_state) || [[ $status != online:* ]]; then
            reason='service-state failure'
        elif ! list=$(api_cli 5 plugins list 2>/dev/null); then
            reason='plugin-list command failure'
        elif ! { { [[ $mode == install ]] && grep -Eq "(^|[^[:alnum:]_.@/-])${name}@0\\.2\\.0([^[:alnum:]_.@/-]|$)" <<<"$list"; } ||
            { [[ $mode == remove ]] && ! grep -Eq "(^|[^[:alnum:]_.@/-])${name}(@[^[:space:]\"']+)?([^[:alnum:]_.@/-]|$)" <<<"$list"; }; }; then
            reason='registration/version mismatch'
        else
            reason='PID stabilization failure'
            if [[ $status == "$previous" ]]; then ((stable += 1)); else stable=1; fi
            previous=$status
            if ((stable >= 2)); then
                ok=true
                break
            fi
            sleep "${ROTSHIELD_API_INTERVAL:-1}"
            continue
        fi
        stable=0
        previous=''
        sleep "${ROTSHIELD_API_INTERVAL:-1}"
    done
    if ! $ok; then
        echo "RotShield API: activation verification failed: $reason" >&2
        exit 1
    fi
    candidate_started=false
    stopped=false
elif $live_need || $package_need || $config_need; then
    echo 'RotShield API: changes prepared; service was not running, activation not verified' >&2
fi
committed=true
