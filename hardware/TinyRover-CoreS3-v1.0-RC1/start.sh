#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
if [ ! -f .venv/.ready ]; then
 .venv/bin/python -m pip install -r requirements.txt
 touch .venv/.ready
fi
exec .venv/bin/python host/station.py "$@"
