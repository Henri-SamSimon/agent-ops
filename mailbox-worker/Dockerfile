# Isolated mailbox worker: Herdr + Claude Code + the watcher loop.
#
# Deliberately minimal. No Docker socket, no ports, no shared volumes with
# anything else on the host. The only state that persists is /home/worker,
# which holds the repo and the Claude credentials.

FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      git \
      jq \
      ripgrep \
      procps \
      less \
      tini \
  && rm -rf /var/lib/apt/lists/*

# Non-root from here on. uid 1000 keeps file ownership sane if you ever
# bind-mount instead of using the named volume.
RUN useradd --create-home --uid 1000 --shell /bin/bash worker

USER worker
WORKDIR /home/worker
ENV HOME=/home/worker
ENV PATH=/home/worker/.local/bin:/home/worker/bin:/usr/local/bin:/usr/bin:/bin

# Both tools install to $HOME/.local/bin as an unprivileged user and both
# self-update, so upgrade them from inside the running container
# (herdr update / claude update) rather than by rebuilding this image —
# the named volume shadows /home/worker, so a rebuild alone changes nothing.
RUN curl -fsSL https://herdr.dev/install.sh | sh
RUN curl -fsSL https://claude.ai/install.sh | bash

# Scripts live outside the volume so a rebuild DOES pick up changes to them.
COPY --chown=worker:worker start-worker.sh mailbox-watcher.sh /opt/worker/
USER root
RUN chmod +x /opt/worker/start-worker.sh /opt/worker/mailbox-watcher.sh
USER worker

ENV MAILBOX_REPO=/home/worker/mailbox-repo
ENV MAILBOX_AGENT=claude-worker
ENV MAILBOX_WATCHER=/opt/worker/mailbox-watcher.sh

# tini reaps the processes Herdr spawns; without it zombies accumulate.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/opt/worker/start-worker.sh"]
