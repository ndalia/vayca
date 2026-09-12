"""Small Cloud Run Jobs trigger used by the hosted Agent Lab."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)
RUN_API_URL = "https://run.googleapis.com/v2"


class WorkerTriggerError(RuntimeError):
    """The durable job exists, but its short-lived worker could not be started."""


class CloudRunJobLauncher:
    """Trigger one Cloud Run Job execution with the service identity."""

    def __init__(
        self,
        *,
        project_id: str,
        region: str,
        job_name: str,
        timeout_seconds: float = 10.0,
        token_url: str = METADATA_TOKEN_URL,
        api_url: str = RUN_API_URL,
    ) -> None:
        self.project_id = project_id
        self.region = region
        self.job_name = job_name
        self.timeout_seconds = timeout_seconds
        self.token_url = token_url
        self.api_url = api_url.rstrip("/")

    @classmethod
    def from_settings(cls, settings: Any) -> CloudRunJobLauncher | None:
        project_id = str(getattr(settings, "agent_lab_worker_project_id", "") or "").strip()
        region = str(getattr(settings, "agent_lab_worker_region", "") or "").strip()
        job_name = str(getattr(settings, "agent_lab_worker_job_name", "") or "").strip()
        if not project_id or not region or not job_name:
            return None
        return cls(project_id=project_id, region=region, job_name=job_name)

    async def _access_token(self) -> str:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(
                    self.token_url,
                    headers={"Metadata-Flavor": "Google"},
                )
                response.raise_for_status()
                body = response.json()
                token = body.get("access_token") if isinstance(body, dict) else None
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise WorkerTriggerError("worker identity token unavailable") from exc
        if not isinstance(token, str) or not token:
            raise WorkerTriggerError("worker identity token unavailable")
        return token

    async def __call__(self) -> dict[str, str]:
        token = await self._access_token()
        path = "/projects/{}/locations/{}/jobs/{}:run".format(
            quote(self.project_id, safe=""),
            quote(self.region, safe=""),
            quote(self.job_name, safe=""),
        )
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    f"{self.api_url}{path}",
                    headers={"Authorization": f"Bearer {token}"},
                    json={},
                )
                response.raise_for_status()
                body = response.json()
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise WorkerTriggerError("worker job could not be started") from exc
        operation = body.get("name") if isinstance(body, dict) else None
        result = {"status": "started", "job_name": self.job_name}
        if isinstance(operation, str) and operation:
            result["operation"] = operation
        return result


__all__ = ["CloudRunJobLauncher", "WorkerTriggerError"]
