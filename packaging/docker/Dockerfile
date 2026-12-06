# dopeIPTV's server mode in a container (docs/DOCKER.md).
#
# What runs is the official Linux build itself: release.yml's docker job
# unpacks that run's .deb into bundle/ beside this file before it builds, so
# the image holds the very files the AppImage and the .deb hold - the app
# knows it for an official build by their signed manifest
# (core/build_check.py), and the FFmpeg built for those packages comes with
# it. Started as `dopeiptv --server`: no window, no X, no GPU, nothing of Qt
# but its core (headless.py).
#
# The base is pinned by its digest (AGENTS.md rule 10); a newer one is a
# change of this line, made on purpose.
ARG BASE=debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
FROM ${BASE}

LABEL org.opencontainers.image.source="https://github.com/slimture/dopeIPTV" \
      org.opencontainers.image.title="dopeIPTV server" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

# tini is process 1: it hands `docker stop`'s SIGTERM to the app - which ends
# every recording, then the server, then the buffers (headless.py) - and
# reaps the converters the app starts. ca-certificates: the system's
# authorities beside the bundle's own, for what the bundle leaves to them.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates tini \
 && rm -rf /var/lib/apt/lists/*

COPY bundle/opt/dopeiptv /opt/dopeiptv

# A user of its own, never root. Its settings - every login, the sync code,
# the tokens - stay in /config, 0700 (core/settings_files.py narrows them
# again at every start).
RUN useradd --uid 1000 --user-group --no-create-home --home-dir /config \
        --shell /usr/sbin/nologin dopeiptv \
 && mkdir -p /config /cache /recordings \
 && chown dopeiptv:dopeiptv /config /cache /recordings \
 && chmod 0700 /config /cache

# DOPEIPTV_RECORDINGS: the recordings go to the volume while no folder is
# chosen (core/recording.py). Nothing turns off an update check here: the
# server has none - a new image is the update.
ENV HOME=/config \
    XDG_CONFIG_HOME=/config \
    XDG_DATA_HOME=/config/data \
    XDG_CACHE_HOME=/cache \
    QT_QPA_PLATFORM=offscreen \
    DOPEIPTV_RECORDINGS=/recordings

# dopeiptvctl, the server's API from inside the container (dopeiptv/ctl.py):
# docker exec dopeiptv dopeiptvctl pair new
RUN printf '#!/bin/sh\nexec /opt/dopeiptv/dopeiptv --ctl "$@"\n' > /usr/local/bin/dopeiptvctl \
 && chmod 0755 /usr/local/bin/dopeiptvctl

USER dopeiptv
VOLUME ["/config", "/cache", "/recordings"]
# The server's own port (services/home_server.py DEFAULT_PORT) and the
# HDHomeRun discovery Plex, Jellyfin and Emby look for (core/hdhr.py).
EXPOSE 3675/tcp 3676/tcp 65001/udp
STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini", "--", "/opt/dopeiptv/dopeiptv", "--server"]
