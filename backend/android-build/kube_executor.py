"""Kubernetes Job executor for untrusted Android/Gradle builds."""
from __future__ import annotations

import os
from typing import Any


class BuildExecutorError(RuntimeError):
    pass


class ExecutorNotConfigured(BuildExecutorError):
    pass


class KubernetesBuildExecutor:
    def __init__(self, batch_api=None, core_api=None):
        self.batch_api = batch_api
        self.core_api = core_api
        self._configuration_error = None
        self._readiness_error = "Kubernetes executor has not completed its readiness checks."

    @property
    def readiness_error(self) -> str:
        return self._readiness_error

    @property
    def namespace(self) -> str:
        return os.getenv("ANDROID_BUILD_K8S_NAMESPACE", "appam-builds")

    @property
    def pvc_name(self) -> str:
        return os.getenv("ANDROID_BUILD_PVC_NAME", "appam-android-build-data")

    @property
    def worker_image(self) -> str:
        return os.getenv(
            "ANDROID_BUILD_WORKER_IMAGE",
            "ghcr.io/itmahdik/appam-android-builder:feat-appam-platform-foundation",
        )

    @property
    def timeout_seconds(self) -> int:
        return int(os.getenv("ANDROID_BUILD_TIMEOUT_SECONDS", "1800"))

    @property
    def image_pull_secret(self) -> str | None:
        value = os.getenv("ANDROID_BUILD_IMAGE_PULL_SECRET", "").strip()
        return value or None

    def _load_clients(self) -> None:
        if self.batch_api is not None and self.core_api is not None:
            return
        try:
            from kubernetes import client, config
            try:
                config.load_incluster_config()
            except Exception:
                if os.getenv("APP_ENV", "development").lower() == "production":
                    raise
                config.load_kube_config()
            self.batch_api = client.BatchV1Api()
            self.core_api = client.CoreV1Api()
            self._configuration_error = None
        except Exception as exc:
            self._configuration_error = exc
            raise ExecutorNotConfigured(
                "Kubernetes executor is not configured. Deploy the Android Build controller in a cluster."
            ) from exc

    def is_configured(self) -> bool:
        """Verify actual worker prerequisites rather than non-empty env values."""
        try:
            self._load_clients()
            if not self.pvc_name or not self.worker_image:
                self._readiness_error = (
                    "ANDROID_BUILD_PVC_NAME and ANDROID_BUILD_WORKER_IMAGE are required."
                )
                return False
            claim = self.core_api.read_namespaced_persistent_volume_claim(
                name=self.pvc_name,
                namespace=self.namespace,
            )
            phase = getattr(getattr(claim, "status", None), "phase", None)
            if phase != "Bound":
                self._readiness_error = (
                    f"Build data PVC is not Bound (current phase: {phase or 'unknown'})."
                )
                return False
            access_modes = set(getattr(getattr(claim, "spec", None), "access_modes", None) or [])
            if "ReadWriteMany" not in access_modes:
                self._readiness_error = (
                    "Build data PVC must support ReadWriteMany for the API and isolated workers."
                )
                return False
            if self.image_pull_secret:
                self.core_api.read_namespaced_secret(
                    name=self.image_pull_secret,
                    namespace=self.namespace,
                )
            self._readiness_error = ""
            self._configuration_error = None
            return True
        except Exception as exc:
            self._readiness_error = (
                "Kubernetes cannot verify the Build data PVC or worker image-pull secret."
            )
            self._configuration_error = exc
            return False

    def build_job(self, build_id: str, variant: str) -> Any:
        from kubernetes import client

        if variant != "debug":
            raise BuildExecutorError("Only signed debug APK builds are supported in this release.")
        if not self.pvc_name:
            raise ExecutorNotConfigured("ANDROID_BUILD_PVC_NAME is required.")
        job_name = f"appam-build-{build_id.replace('-', '')[:20]}"
        labels = {
            "app.kubernetes.io/name": "appam-android-build",
            "appam.io/build-id": build_id,
            "appam.io/worker": "true",
        }
        worker = client.V1Container(
            name="gradle",
            image=self.worker_image,
            image_pull_policy=os.getenv("ANDROID_BUILD_IMAGE_PULL_POLICY", "Always"),
            command=["/usr/local/bin/appam-build-worker"],
            args=["--source", "/workspace/source", "--output", "/workspace/output", "--variant", variant],
            env=[
                client.V1EnvVar(name="ANDROID_HOME", value="/opt/android-sdk"),
                client.V1EnvVar(name="ANDROID_SDK_ROOT", value="/opt/android-sdk"),
                client.V1EnvVar(name="GRADLE_USER_HOME", value="/tmp/gradle"),
                client.V1EnvVar(name="HOME", value="/tmp/home"),
                client.V1EnvVar(name="CI", value="true"),
            ],
            resources=client.V1ResourceRequirements(
                requests={"cpu": "1", "memory": "2Gi", "ephemeral-storage": "2Gi"},
                limits={"cpu": "2", "memory": "4Gi", "ephemeral-storage": "4Gi"},
            ),
            security_context=client.V1SecurityContext(
                allow_privilege_escalation=False,
                read_only_root_filesystem=True,
                run_as_non_root=True,
                run_as_user=10001,
                capabilities=client.V1Capabilities(drop=["ALL"]),
                seccomp_profile=client.V1SeccompProfile(type="RuntimeDefault"),
            ),
            volume_mounts=[
                client.V1VolumeMount(name="workspace", mount_path="/workspace", sub_path=build_id),
                client.V1VolumeMount(name="scratch", mount_path="/tmp"),
            ],
        )
        pod = client.V1PodSpec(
            restart_policy="Never",
            service_account_name="default",
            automount_service_account_token=False,
            host_network=False,
            host_pid=False,
            host_ipc=False,
            image_pull_secrets=(
                [client.V1LocalObjectReference(name=self.image_pull_secret)]
                if self.image_pull_secret else None
            ),
            security_context=client.V1PodSecurityContext(
                run_as_non_root=True,
                run_as_user=10001,
                run_as_group=10001,
                fs_group=10001,
                seccomp_profile=client.V1SeccompProfile(type="RuntimeDefault"),
            ),
            containers=[worker],
            volumes=[
                client.V1Volume(
                    name="workspace",
                    persistent_volume_claim=client.V1PersistentVolumeClaimVolumeSource(
                        claim_name=self.pvc_name,
                    ),
                ),
                client.V1Volume(
                    name="scratch",
                    empty_dir=client.V1EmptyDirVolumeSource(size_limit="4Gi"),
                ),
            ],
            termination_grace_period_seconds=10,
        )
        return client.V1Job(
            api_version="batch/v1",
            kind="Job",
            metadata=client.V1ObjectMeta(name=job_name, labels=labels),
            spec=client.V1JobSpec(
                completions=1,
                parallelism=1,
                backoff_limit=0,
                active_deadline_seconds=self.timeout_seconds,
                ttl_seconds_after_finished=86400,
                template=client.V1PodTemplateSpec(
                    metadata=client.V1ObjectMeta(labels=labels),
                    spec=pod,
                ),
            ),
        )

    def submit(self, build_id: str, variant: str) -> str:
        self._load_clients()
        job = self.build_job(build_id, variant)
        try:
            self.batch_api.create_namespaced_job(namespace=self.namespace, body=job)
        except Exception as exc:
            raise BuildExecutorError("Kubernetes could not schedule the Gradle build job.") from exc
        return job.metadata.name

    def inspect(self, job_name: str) -> dict[str, str]:
        self._load_clients()
        try:
            job = self.batch_api.read_namespaced_job(name=job_name, namespace=self.namespace)
        except Exception as exc:
            status = getattr(exc, "status", None)
            if status == 404:
                return {"state": "not_found", "reason": "Build Job no longer exists."}
            raise BuildExecutorError("Could not read Android build job status.") from exc
        job_status = job.status
        if getattr(job_status, "succeeded", 0):
            return {"state": "succeeded", "reason": ""}
        conditions = getattr(job_status, "conditions", None) or []
        for condition in conditions:
            if condition.status == "True" and condition.type == "Failed":
                reason = condition.reason or condition.message or "Gradle build failed."
                state = "timed_out" if reason == "DeadlineExceeded" else "failed"
                return {"state": state, "reason": str(reason)[:500]}
        if getattr(job_status, "active", 0):
            return {"state": "running", "reason": ""}
        return {"state": "queued", "reason": ""}

    def logs(self, job_name: str) -> str:
        self._load_clients()
        try:
            pods = self.core_api.list_namespaced_pod(
                namespace=self.namespace,
                label_selector=f"batch.kubernetes.io/job-name={job_name}",
            )
            if not pods.items:
                return "Build worker pod is not available yet."
            pod_name = pods.items[0].metadata.name
            return self.core_api.read_namespaced_pod_log(
                name=pod_name, namespace=self.namespace, container="gradle",
                tail_lines=500, timestamps=True,
            )
        except Exception as exc:
            raise BuildExecutorError("Could not retrieve Android build logs.") from exc

    def cancel(self, job_name: str) -> None:
        self._load_clients()
        try:
            from kubernetes import client
            self.batch_api.delete_namespaced_job(
                name=job_name,
                namespace=self.namespace,
                body=client.V1DeleteOptions(propagation_policy="Background"),
            )
        except Exception as exc:
            status = getattr(exc, "status", None)
            if status == 404:
                return
            raise BuildExecutorError("Could not cancel Android build job.") from exc
