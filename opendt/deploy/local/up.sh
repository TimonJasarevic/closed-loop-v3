#!/usr/bin/env bash
# A local stand-in for the FNS cluster: kind (Kubernetes nodes as Docker containers) running FNS's
# own image-batch application and observer, unchanged. For developing and testing the closed loop
# without the course machines; NOT the FNS cluster (decision D11 in docs/DECISIONS.md).
#
#   deploy/local/up.sh            create the cluster (idempotent: reuses an existing one)
#   deploy/local/down.sh          delete it
#
# Settings (environment): WORKERS (3), SLOTS per worker (2), CONTINUUM (../continuum),
# KIND_NODE_IMAGE (kind's default). Needs Docker, kind and kubectl on PATH.
#
# What matches FNS: the adapter, observer and worker images and manifest (built from our Continuum
# checkout), the packing scheduler profile, metrics-server v0.7.2 with --kubelet-insecure-tls (as in
# FNS's student_demo.py prepare), the control plane tainted against Jobs. What differs: workers are
# containers sharing this machine's CPUs; kube-reserved leaves C = SLOTS + 1 CPUs allocatable per
# worker, so as on FNS the sampler's C-1 rule gives SLOTS slots, and Kubernetes fits exactly SLOTS
# one-CPU Jobs (the kindnet Pod requests 0.1 CPU, like FNS's system Pods use the spare); no Prometheus, so
# task records have no CPU fragments ("degraded_no_samples"); no endpoint VM (deploy/local/load.sh).
set -euo pipefail
cd "$(dirname "$0")/../.."
REPO=$(pwd)
NAME=fns-local
WORKERS=${WORKERS:-3}
SLOTS=${SLOTS:-2}
CONTINUUM=${CONTINUUM:-$REPO/../continuum}
STATE="$HOME/.fns-local"  # outside OneDrive and without spaces: kind mounts from here
mkdir -p "$STATE" secrets
winpath() { if command -v cygpath >/dev/null; then cygpath -m "$1"; else echo "$1"; fi; }

if kind get clusters 2>/dev/null | grep -qx "$NAME"; then
  echo "Cluster $NAME exists; reusing it (deploy/local/down.sh to start over)"
else
  cpus=$(docker info --format '{{.NCPU}}')
  reserved=$((cpus * 1000 - (SLOTS + 1) * 1000))
  [ "$reserved" -gt 0 ] || { echo "Docker has $cpus CPUs: too few for $SLOTS slots"; exit 1; }
  cp deploy/local/fns-scheduler.yaml "$STATE/fns-scheduler.yaml"
  {
    echo "kind: Cluster"
    echo "apiVersion: kind.x-k8s.io/v1alpha4"
    echo "name: $NAME"
    echo "nodes:"
    echo "  - role: control-plane"
    echo "    extraMounts:"
    echo "      - hostPath: $(winpath "$STATE/fns-scheduler.yaml")"
    echo "        containerPath: /etc/kubernetes/fns-scheduler.yaml"
    echo "        readOnly: true"
    echo "    kubeadmConfigPatches:"
    echo "      - |"
    echo "        kind: ClusterConfiguration"
    echo "        scheduler:"
    echo "          extraArgs:"
    echo "            - name: config"
    echo "              value: /etc/kubernetes/fns-scheduler.yaml"
    echo "          extraVolumes:"
    echo "            - name: fns-scheduler"
    echo "              hostPath: /etc/kubernetes/fns-scheduler.yaml"
    echo "              mountPath: /etc/kubernetes/fns-scheduler.yaml"
    echo "              readOnly: true"
    echo "              pathType: File"
    for _ in $(seq "$WORKERS"); do
      echo "  - role: worker"
      echo "    kubeadmConfigPatches:"
      echo "      - |"
      echo "        kind: JoinConfiguration"
      echo "        nodeRegistration:"
      echo "          kubeletExtraArgs:"
      echo "            - name: kube-reserved"
      echo "              value: cpu=${reserved}m"
    done
  } > "$STATE/kind-config.yaml"
  echo "Creating $NAME: 1 control plane, $WORKERS workers with $SLOTS slots each ($cpus CPUs seen)"
  kind create cluster --config "$(winpath "$STATE/kind-config.yaml")" \
    ${KIND_NODE_IMAGE:+--image "$KIND_NODE_IMAGE"} --wait 180s
fi
kubectl config use-context "kind-$NAME" >/dev/null

echo "Building FNS's images from $CONTINUUM"
docker build -q -f "$CONTINUUM/application/image_batch/docker/adapter.Dockerfile" \
  -t continuum/image-batch-adapter:fns-v1 "$CONTINUUM"
docker build -q -f "$CONTINUUM/application/image_batch/docker/worker.Dockerfile" \
  -t continuum/image-batch-worker:fns-v1 "$CONTINUUM"
docker build -q -f "$CONTINUUM/application/image_batch/docker/endpoint.Dockerfile" \
  -t continuum/image-batch-endpoint:fns-v1 "$CONTINUUM"
kind load docker-image --name "$NAME" \
  continuum/image-batch-adapter:fns-v1 continuum/image-batch-worker:fns-v1

echo "metrics-server v0.7.2 (as FNS's prepare)"
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/download/v0.7.2/components.yaml
if ! kubectl -n kube-system get deployment metrics-server -o jsonpath='{.spec.template.spec.containers[0].args}' \
    | grep -q kubelet-insecure-tls; then
  kubectl -n kube-system patch deployment metrics-server --type=json \
    -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
fi
kubectl -n kube-system rollout status deployment/metrics-server --timeout=180s

echo "FNS adapter and observer (FNS's manifest, unchanged)"
kubectl apply -f "$CONTINUUM/application/image_batch/manifests/adapter.yaml"
kubectl -n fns-demo rollout status deployment/image-batch-adapter --timeout=300s

# Our containers reach the API server on the kind Docker network (compose override joins it);
# kubectl on this machine uses its own context.
kind get kubeconfig --name "$NAME" --internal > secrets/kubeconfig
kubectl get nodes -o custom-columns=NAME:.metadata.name,CPU:.status.allocatable.cpu,TAINTS:.spec.taints[*].key
echo
echo "Ready. Kubeconfig for our stack: secrets/kubeconfig (gitignored)."
echo "Next: deploy/local/load.sh to send image batches; docker compose ... -f deploy/local/compose.yml up"
