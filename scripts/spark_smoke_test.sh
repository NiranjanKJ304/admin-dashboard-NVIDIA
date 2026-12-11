#!/usr/bin/env bash
set -euo pipefail

# Campus GPU Lab - NVIDIA DGX Spark Smoke Test
# Usage:
#   ./scripts/spark_smoke_test.sh [student_container_name]
#
# Checks:
#   1. Host GPU discovery via nvidia-smi -L
#   2. Docker + NVIDIA Container Toolkit GPU attachment (by actual GPU UUID)
#   3. Live student workspace container (non-root, no Docker socket, nvidia-smi -L, PyTorch cuda:0)

IMAGE_NAME="${SPARK_WORKSPACE_IMAGE:-campus-gpu-lab/workspace-spark:latest}"
TARGET_CONTAINER="${1:-}"

echo "=== [1/4] Checking Host GPU on DGX Spark ==="
uname -m
nvidia-smi -L
GPU_UUID="$(nvidia-smi -L | sed -n 's/^GPU [0-9]*: .* (UUID: \(GPU-[^)]*\)).*/\1/p' | head -n1)"
if [[ -z "${GPU_UUID}" ]]; then
  echo "ERROR: Could not parse a physical GPU UUID from nvidia-smi -L" >&2
  exit 1
fi
echo "Discovered Spark GPU UUID: ${GPU_UUID}"

echo ""
echo "=== [2/4] Checking NVIDIA Container Toolkit + Docker GPU Access ==="
if ! docker image inspect "${IMAGE_NAME}" >/dev/null 2>&1; then
  echo "Workspace image '${IMAGE_NAME}' not found locally. Build with:"
  echo "  docker compose -f docker-compose.yml -f docker-compose.spark.yml build workspace-image"
  exit 1
fi

docker run --rm \
  --entrypoint "" \
  --user 1000:100 \
  --cap-drop=ALL \
  --security-opt=no-new-privileges:true \
  --gpus "\"device=${GPU_UUID}\"" \
  "${IMAGE_NAME}" \
  bash -lc '
    set -euo pipefail
    echo "Container UID: $(id -u)"
    nvidia-smi -L
    python3 -c "
import torch
assert torch.cuda.is_available(), \"CUDA is not available in Spark container\"
assert torch.cuda.device_count() == 1, f\"Expected 1 GPU, saw {torch.cuda.device_count()}\"
x = torch.randn(1024, 1024, device=\"cuda:0\")
y = x @ x.T
torch.cuda.synchronize()
print(\"PyTorch cuda:0 OK:\", torch.cuda.get_device_name(0), \"checksum=\", float(y.sum().item()))
"
  '

echo ""
echo "=== [3/4] Locating Live Student JupyterLab Workspace Container ==="
if [[ -z "${TARGET_CONTAINER}" ]]; then
  TARGET_CONTAINER="$(docker ps --filter "label=campus.managed=true" --format "{{.Names}}" | head -n1 || true)"
fi

if [[ -z "${TARGET_CONTAINER}" ]]; then
  echo "No active student workspace container found."
  echo "Start a student session in Campus GPU Lab UI and re-run:"
  echo "  ./scripts/spark_smoke_test.sh <container-name>"
  exit 0
fi

echo "Testing active student container: ${TARGET_CONTAINER}"

echo ""
echo "=== [4/4] Verifying Security + nvidia-smi -L + PyTorch cuda:0 Inside Student Workspace ==="
docker exec "${TARGET_CONTAINER}" bash -lc '
  set -euo pipefail
  uid="$(id -u)"
  if [[ "$uid" == "0" ]]; then
    echo "ERROR: Student container must not run as root!" >&2
    exit 1
  fi
  if [[ -e /var/run/docker.sock ]]; then
    echo "ERROR: Docker socket must not be mounted inside student container!" >&2
    exit 1
  fi
  echo "Non-root UID verified: $uid (no docker.sock)"
  nvidia-smi -L
  python3 -c "
import torch
assert torch.cuda.is_available(), \"CUDA unavailable inside student workspace\"
x = torch.randn(1024, 1024, device=\"cuda:0\")
y = x @ x.T
torch.cuda.synchronize()
print(\"Workspace cuda:0 computation passed:\", torch.cuda.get_device_name(0), \"mean=\", float(y.mean().item()))
"
'

echo ""
echo "ALL DGX SPARK SMOKE CHECKS PASSED."
