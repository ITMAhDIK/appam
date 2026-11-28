#!/usr/bin/env bash
set -euo pipefail

NODE_NAME="${1:-}"
if [[ -z "$NODE_NAME" ]]; then
  echo "Usage: $0 <exact-kubernetes-node-name>" >&2
  exit 2
fi
if ! command -v kubectl >/dev/null 2>&1; then
  echo "kubectl is required and must point to the intended production cluster." >&2
  exit 2
fi
kubectl get node "$NODE_NAME" >/dev/null

NAMESPACE="appam-kvm-probe"
POD_NAME="appam-kvm-probe-${RANDOM}${RANDOM}"
cleanup() {
  kubectl delete namespace "$NAMESPACE" --ignore-not-found --wait=false >/dev/null 2>&1 || true
}
trap cleanup EXIT

kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
kubectl label namespace "$NAMESPACE" pod-security.kubernetes.io/enforce=privileged --overwrite

OVERRIDES="$(cat <<JSON
{
  "apiVersion": "v1",
  "spec": {
    "nodeName": "$NODE_NAME",
    "restartPolicy": "Never",
    "containers": [{
      "name": "probe",
      "image": "busybox:1.36",
      "command": ["sh", "-ec", "test -c /dev/kvm && test -r /dev/kvm && test -w /dev/kvm && echo KVM_DEVICE_ACCESS_OK"],
      "securityContext": {"privileged": true},
      "volumeMounts": [{"name": "kvm", "mountPath": "/dev/kvm"}]
    }],
    "volumes": [{
      "name": "kvm",
      "hostPath": {"path": "/dev/kvm", "type": "CharDevice"}
    }]
  }
}
JSON
)"

kubectl run "$POD_NAME" --namespace "$NAMESPACE" --image=busybox:1.36 \
  --restart=Never --overrides="$OVERRIDES"
if ! kubectl wait --namespace "$NAMESPACE" --for=jsonpath='{.status.phase}'=Succeeded \
  "pod/$POD_NAME" --timeout=180s; then
  kubectl describe pod "$POD_NAME" --namespace "$NAMESPACE" || true
  kubectl logs "$POD_NAME" --namespace "$NAMESPACE" || true
  echo "KVM verification failed. Node has not been labelled." >&2
  exit 1
fi
kubectl logs "$POD_NAME" --namespace "$NAMESPACE"

kubectl label node "$NODE_NAME" appam.io/kvm=true --overwrite
kubectl taint node "$NODE_NAME" appam.io/kvm=true:NoSchedule --overwrite

echo "Verified /dev/kvm and labelled node: $NODE_NAME"
echo "The Android Runtime Deployment can now be scheduled on this node."
