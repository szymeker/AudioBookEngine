#!/bin/sh
set -eu

engine_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "$engine_dir/audiobook" studio "$@"
