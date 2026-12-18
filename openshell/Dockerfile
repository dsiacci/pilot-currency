FROM python:3.12-slim

RUN groupadd -r sandbox \
    && useradd -r -g sandbox -m -d /sandbox -s /bin/bash sandbox \
    && mkdir -p /sandbox /agent /pilot-data

COPY scripts /pilot-data/scripts
COPY examples /pilot-data/examples
COPY SKILL.md /pilot-data/SKILL.md

# Deliberately grant standard Unix read/write permissions to the sandbox user
# on /pilot-data/examples so that OpenShell's Landlock LSM policy
# (not Unix chmod) is demonstrably the layer blocking logbook writes.
RUN chown -R sandbox:sandbox /sandbox /agent /pilot-data \
    && chmod -R u+rwX /pilot-data/examples

WORKDIR /sandbox
USER sandbox
