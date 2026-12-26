# The training image plus a compiler, so the firmware's own Gate.h runs in the simulator.
# Build Dockerfile.donkey first and tag it tinyrover-donkey-replay:checked.
FROM tinyrover-donkey-replay:checked
RUN apt-get update && apt-get install -y --no-install-recommends g++ && rm -rf /var/lib/apt/lists/*
ENTRYPOINT []
