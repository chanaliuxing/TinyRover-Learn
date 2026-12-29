#!/bin/sh
# Build only a small synthetic diagnostic. No firmware, service or device.
set -eu
cd "$(dirname "$0")"
d=$(mktemp -d)
trap 'rm -f "$d/world.h" "$d/probe"; rmdir "$d"' EXIT
# Leave the accepted test unchanged. Inject a single simulator hook between
# Gate's decision and Car's integration. Exclude every suite and its main.
awk '
/^static World room\(/ { done=1; exit }
$0=="  void one() {" { print "  void one(void (*hook)(World&) = nullptr) {"; signature++; next }
{ print }
$0=="    step();" { print "    if (hook) hook(*this);"; call++ }
END { if (!done || signature!=1 || call!=1) exit 1 }
' roam.cpp > "$d/world.h"
nice -n 15 clang++ -std=c++17 -O0 -I. -I"$d" roam_duty.cc -o "$d/probe"
nice -n 15 "$d/probe"
