#!/usr/bin/env bash
# Deployolja/upgradeli az alkalmazást
# hasznalat: ./deploy.sh
set -euo pipefail

RELEASE_NAME="wr750f-webapp"
NAMESPACE="wr750f"
CHART_PATH="./helm/wr750fHW"

#1 - check hogy van-e helm
if ! command -v helm >/dev/null 2>&1; then
  echo "Hiba: a helm nincs telepítve." >&2
  exit 1
fi
#install ha nem létezik a release / upgrade egyébként
if helm status "${RELEASE_NAME}" --namespace "${NAMESPACE}" >/dev/null 2>&1; then
  echo ">>> Release '${RELEASE_NAME}' létezik a '${NAMESPACE} névtérben' - upgrading"
else
  echo ">>> Release '${RELEASE_NAME}' nem létezik a '${NAMESPACE} névtérben' - installing"
fi

#Namespace létrehozása 
helm upgrade --install "${RELEASE_NAME}" "${CHART_PATH}" \
  --namespace "${NAMESPACE}" \
  --create-namespace

#Release mutatása
helm status "${RELEASE_NAME}" -n "${NAMESPACE}"
