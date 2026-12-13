#!/bin/sh
set -eu
case "${SIMULATOR_API_KEY:-}" in
  ""|REPLACE*|*PLACEHOLDER*|*[!a-zA-Z0-9_-]*) echo 'A base64url/hex private control key is required' >&2; exit 1;;
esac
[ "${#SIMULATOR_API_KEY}" -ge 32 ] || { echo 'Control key must be at least 32 characters' >&2; exit 1; }
