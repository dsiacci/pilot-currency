FROM python:3.12-slim

RUN groupadd -r sandbox \
    && useradd -r -g sandbox -m -d /sandbox -s /bin/bash sandbox \
    && mkdir -p /sandbox /agent/pilot-currency

COPY scripts /agent/pilot-currency/scripts
COPY examples /agent/pilot-currency/examples
COPY SKILL.md /agent/pilot-currency/SKILL.md

# Deliberately grant standard Unix read/write permissions to the sandbox user
# on /agent/pilot-currency/examples so that OpenShell's Landlock LSM policy
# (not Unix chmod) is demonstrably the layer blocking logbook writes.
RUN chown -R sandbox:sandbox /sandbox /agent/pilot-currency \
    && chmod -R u+rwX /agent/pilot-currency/examples

WORKDIR /sandbox
USER sandbox
