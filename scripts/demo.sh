#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
exec "$root/firmware-test" run interrupt-early-write --trials 1 "$@"
