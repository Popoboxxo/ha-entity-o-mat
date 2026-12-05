#!/usr/bin/env bash
# Build the shared Home Assistant 2026.11 E2E instance.
#
#   scripts/e2e/setup_instance.sh [BASE_DIR]
#
# BASE_DIR defaults to /home/hermes/ha-test.  The directory is created if
# missing; an existing configuration is never overwritten.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
BASE="${1:-/home/hermes/ha-test}"
UV="${UV:-${HOME}/.local/bin/uv}"
HA_VERSION="${HA_VERSION:-2026.11.0}"
PYTHON_BIN="${PYTHON_BIN:-/usr/bin/python3.14}"

if [[ ! -x "${UV}" ]]; then
  echo "uv not found at ${UV} (set UV=/path/to/uv)" >&2
  exit 1
fi
if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "python interpreter not found at ${PYTHON_BIN}" >&2
  exit 1
fi

mkdir -p "${BASE}/config/custom_components"

if [[ ! -x "${BASE}/venv/bin/python" ]]; then
  echo "==> creating venv (${PYTHON_BIN})"
  "${UV}" venv --python "${PYTHON_BIN}" "${BASE}/venv"
fi

echo "==> installing homeassistant==${HA_VERSION}"
"${UV}" pip install --python "${BASE}/venv/bin/python" "homeassistant==${HA_VERSION}"

# Without the built frontend Home Assistant starts in recovery mode and does
# not load custom integrations (the config flow would be unavailable).
echo "==> installing home-assistant-frontend"
"${UV}" pip install --python "${BASE}/venv/bin/python" home-assistant-frontend

# Service descriptions validate every base component; without these optional
# packages /api/services answers 500 in a minimal install.
echo "==> installing optional base-component dependencies"
"${UV}" pip install --python "${BASE}/venv/bin/python" \
  numpy hassil home-assistant-intents ha-ffmpeg av aiohasupervisor \
  gazetteer-matcher mutagen pyspeex-noise PyTurboJPEG \
  rf-protocols infrared-protocols pymicro-vad

echo "==> linking custom component"
ln -sfn "${REPO_ROOT}/custom_components/entity_o_mat" \
  "${BASE}/config/custom_components/entity_o_mat"

echo "==> installing E2E statistics driver"
rm -rf "${BASE}/config/custom_components/e2e_driver"
cp -r "${SCRIPT_DIR}/driver_component/e2e_driver" \
  "${BASE}/config/custom_components/e2e_driver"

if [[ ! -f "${BASE}/config/configuration.yaml" ]]; then
  echo "==> writing configuration.yaml from template"
  sed "s#__BASE__#${BASE}#g" \
    "${SCRIPT_DIR}/configuration.template.yaml" \
    > "${BASE}/config/configuration.yaml"
else
  echo "==> keeping existing configuration.yaml"
fi

cat <<EOF

Instance ready.

Start it with:
  ${BASE}/venv/bin/hass --config ${BASE}/config --skip-pip --ignore-os-check \\
      --log-file ${BASE}/ha.log --log-no-color

Then run the E2E check:
  ${BASE}/venv/bin/python ${REPO_ROOT}/scripts/e2e/run_e2e.py

Note: the entity_o_mat config entry is created by the runner through the
regular WebSocket config flow on first use.
EOF
