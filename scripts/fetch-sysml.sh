#!/bin/sh
# Install only the checksum-pinned OpenSysML executable in the project cache.
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
version=v0.13.0
case "$(uname -s)-$(uname -m)" in
    Darwin-arm64)
        member=sysml-darwin-arm64
        sha=6396c8a76f4dc6fb6844573b17db931855b4e5fa13f615f132096209269a1f3a
        ;;
    Linux-x86_64)
        member=sysml-linux-amd64
        sha=d62166d9d2757c5a0e7e0ce589d44e922f96b0ad71e211a7d56aa4fdce161740
        ;;
    *)
        printf 'Use the upstream OpenSysML %s executable for this platform and set FUT_SYSML.\n' "$version" >&2
        exit 2
        ;;
esac

dest=$root/.work/tools/opensysml-$version
mkdir -p "$dest"
if [ ! -x "$dest/sysml" ]; then
    stage=$(mktemp -d "$dest/.download.XXXXXX")
    trap 'rm -rf "$stage"' EXIT
    trap 'exit 1' HUP INT TERM
    archive=$stage/$member.tar.gz
    curl -fLsS --proto '=https' --proto-redir '=https' --retry 2 --max-time 120 \
        "https://github.com/Open-MBEE/OpenSysML/releases/download/$version/$member.tar.gz" -o "$archive"
    printf '%s  %s\n' "$sha" "$archive" | shasum -a 256 -c >&2
    tar -xzf "$archive" -C "$stage" "$member"
    install -m 755 "$stage/$member" "$stage/sysml"
    mv "$stage/sysml" "$dest/sysml"
fi
printf '%s\n' "$dest/sysml"
