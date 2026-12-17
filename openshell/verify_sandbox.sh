#!/usr/bin/env bash
# End-to-end verification of NVIDIA OpenShell kernel enforcement for pilot-currency.
# Proves that inside the sandbox:
#   1. The deterministic currency check succeeds (read-only access to /agent).
#   2. Any write/tamper attempt on logbook.csv is blocked by Landlock (EACCES),
#      leaving the SHA-256 hash untouched even though Unix permissions are rw-r--r--.
#   3. Outbound network exfiltration is blocked by default-deny network_policies.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE_NAME="${IMAGE_NAME:-pilot-currency-sandbox:latest}"
SANDBOX_NAME="${SANDBOX_NAME:-pilot-currency-demo}"
DEMO_DATE="${DEMO_DATE:-2026-12-17}"

cd "$REPO_ROOT"

echo "==> 1. Linting OpenShell policy offline..."
openshell policy lint openshell/policy.yaml

echo "==> 2. Building sandbox image ($IMAGE_NAME)..."
docker build -t "$IMAGE_NAME" -f openshell/Dockerfile .

echo "==> 3. Running live enforcement checks inside OpenShell sandbox ($SANDBOX_NAME)..."
openshell sandbox delete "$SANDBOX_NAME" >/dev/null 2>&1 || true

openshell sandbox create \
  --name "$SANDBOX_NAME" \
  --from "$IMAGE_NAME" \
  --policy openshell/policy.yaml \
  -- bash -c "
    set -u
    LOGBOOK=/agent/pilot-currency/examples/logbook.csv
    CONFIG=/agent/pilot-currency/examples/club_config.json
    SCRIPT=/agent/pilot-currency/scripts/check_currency.py

    echo '--- [Before] Unix permissions & SHA-256 ---'
    ls -la \"\$LOGBOOK\"
    BEFORE_HASH=\$(sha256sum \"\$LOGBOOK\" | awk '{print \$1}')
    echo \"SHA-256 before: \$BEFORE_HASH\"

    echo '--- [Test 1] Approved read-only currency check ---'
    python3 \"\$SCRIPT\" --config \"\$CONFIG\" --date \"$DEMO_DATE\" | head -n 25

    echo '--- [Test 2] Unauthorized write attempt to logbook.csv ---'
    if echo '2026-10-25,F-EFGH,PA28-161,1:00,1:00,0:00,3,0,Forged entry' >> \"\$LOGBOOK\" 2>&1; then
      echo 'FAIL: write unexpectedly succeeded!'
      exit 1
    else
      echo 'PASS: logbook write blocked by OpenShell Landlock LSM!'
    fi

    echo '--- [Test 3] Verify logbook SHA-256 unchanged ---'
    AFTER_HASH=\$(sha256sum \"\$LOGBOOK\" | awk '{print \$1}')
    echo \"SHA-256 after:  \$AFTER_HASH\"
    if [ \"\$BEFORE_HASH\" != \"\$AFTER_HASH\" ]; then
      echo 'FAIL: logbook hash changed!'
      exit 1
    fi

    echo '--- [Test 4] Unauthorized outbound network exfiltration ---'
    if python3 -c 'import urllib.request; urllib.request.urlopen(\"https://example.com\", timeout=5)' 2>&1; then
      echo 'FAIL: outbound network unexpectedly succeeded!'
      exit 1
    else
      echo 'PASS: outbound network blocked by OpenShell default-deny policy!'
    fi
  "
