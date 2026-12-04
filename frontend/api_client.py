"""Client de l'API FastAPI : le dashboard ne lit les données que par ce module."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

import requests

from data_pipeline.config import env_float, env_str

DEFAULT_API_URL = "http://localhost:8000"


class ApiError(RuntimeError):
    """API injoignable ou réponse en erreur."""


@dataclass(frozen=True)
class Filters:
    """Filtres du dashboard, envoyés tels quels à l'API (les valeurs ``None`` sont omises)."""

    battery_min: float | None = None
    battery_max: float | None = None
    range_min: float | None = None
    range_max: float | None = None
    available: bool | None = None
    vehicle_type: str | None = None

    def params(self) -> dict[str, Any]:
        return {
            key: (str(value).lower() if isinstance(value, bool) else value)
            for key, value in asdict(self).items()
            if value is not None
        }


class ApiClient:
    def __init__(self, base_url: str, timeout: float = 10.0, session: Any = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = session or requests.Session()

    @classmethod
    def from_env(cls) -> ApiClient:
        return cls(env_str("API_URL", DEFAULT_API_URL), env_float("API_TIMEOUT", 10.0))

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}/api{path}"
        try:
            response = self.session.get(url, params=params, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ApiError(f"API injoignable ({url}) : {exc}") from exc
        if response.status_code != 200:
            raise ApiError(f"Erreur {response.status_code} sur {path} : {response.text[:200]}")
        return response.json()

    def health(self) -> dict[str, Any]:
        """État de l'API ; ne lève pas d'erreur (sert à l'affichage de l'état)."""
        try:
            response = self.session.get(f"{self.base_url}/api/health", timeout=self.timeout)
            return response.json()
        except (requests.RequestException, ValueError):
            return {"status": "injoignable"}

    def kpis(self, filters: Filters) -> dict[str, Any]:
        return self._get("/kpis", filters.params())

    def vehicles(self, filters: Filters, limit: int = 10_000) -> dict[str, Any]:
        return self._get("/vehicles", {**filters.params(), "limit": limit})

    def vehicle(self, vehicle_id: str) -> dict[str, Any]:
        return self._get(f"/vehicles/{quote(vehicle_id, safe='')}")

    def vehicle_history(self, vehicle_id: str) -> dict[str, Any]:
        return self._get(f"/vehicles/{quote(vehicle_id, safe='')}/history")

    def distributions(self, filters: Filters) -> dict[str, Any]:
        return self._get("/stats/distributions", filters.params())

    def history(self, since: datetime, until: datetime) -> dict[str, Any]:
        return self._get("/history", {"since": since.isoformat(), "until": until.isoformat()})
