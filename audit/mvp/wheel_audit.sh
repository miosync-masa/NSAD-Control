#!/usr/bin/env bash
# From the NSAD-Control root, set PYTHON to Python 3.13 with pip.
set -euo pipefail
python=${PYTHON:-.venv/bin/python}
source_repo=${1:?Path to an NSAD checkout}
data=$(mktemp -d)
trap 'rm -rf "$data"' EXIT
commit=cc892877e63a3080b7bddf575c0b965f155cbbb3
expected=df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0
epoch=$(git -C "$source_repo" show -s --format=%ct "$commit")
git -C "$source_repo" archive -o "$data/nsad.tar" "$commit"
cp deploy/wheel-build-requirements.txt "$data/requirements.txt"
"$python" -m pip download --require-hashes -r "$data/requirements.txt" -d "$data" >&2
chmod a+rx "$data"
chmod a+r "$data"/*
image=python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
for cell in '0 077' '12345 002' '12345 077'; do
  read -r uid mask <<< "$cell"
  docker run --rm --network none --user "$uid:$uid" \
    --mount "type=bind,src=$data,dst=/input,readonly" \
    -e SOURCE_DATE_EPOCH="$epoch" -e TZ=UTC -e LC_ALL=C -e PYTHONHASHSEED=0 \
    "$image" sh -ec '
      printf "uid=%s caller_umask=%s " "$(id -u)" "$1"
      umask "$1"
      python -m venv /tmp/build-env
      /tmp/build-env/bin/pip -q install --no-index --find-links /input --require-hashes -r /input/requirements.txt
      # Independent tree export and permission normalisation from Git archive.
      # This does not invoke NSAD-Control build_nsad_wheel.py.
      umask 022
      mkdir /tmp/tree
      tar --no-same-owner --same-permissions -xf /input/nsad.tar -C /tmp/tree
      find /tmp/tree -type d -exec chmod 755 {} +
      find /tmp/tree -type f -perm /111 -exec chmod 755 {} +
      find /tmp/tree -type f ! -perm /111 -exec chmod 644 {} +
      /tmp/build-env/bin/python -m build --wheel --no-isolation /tmp/tree -o /tmp/wheel >&2
      sha256sum /tmp/wheel/*.whl | tee /tmp/digest
      grep -q "^$2 " /tmp/digest
    ' audit "$mask" "$expected"
done
