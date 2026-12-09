import logging
from functools import wraps
from typing import Dict, List

import requests

from config import DEBUG_LOCAL_TEST, I14Y_USER_AGENT, PROXIES


logger = logging.getLogger("harvester.common")

REQUEST_TIMEOUT = 60

# Keys of I14Y's IopConceptInputModel; the GET payload has more (id, system, ...).
CONCEPT_INPUT_KEYS = (
    "codeListEntryDefaultSortProperty",
    "codeListEntryValueType",
    "codeListEntryValueMaxLength",
    "conformsTo",
    "conceptType",
    "description",
    "identifiers",
    "keywords",
    "name",
    "publisher",
    "replaces",
    "responsibleDeputy",
    "responsiblePerson",
    "tenant",
    "themes",
    "validFrom",
    "validTo",
    "version",
)


class ConceptIdMissingError(ValueError):
    """The concept was created but the response carried no usable id."""


def _log_api_error(e: requests.HTTPError) -> None:
    response = getattr(e, "response", None)
    status_code = response.status_code if response is not None else "?"
    body = response.text if response is not None else str(e)
    logger.warning("API error: %s - %.500s", status_code, body)


def reauth_if_token_expired(func):
    """Re-authenticate and retry once if the token is expired (HTTP 401)."""

    @wraps(func)
    def wrap_func(self, *args, **kwargs):
        try:
            return func(self, *args, **kwargs)
        except requests.HTTPError as e:
            if getattr(e, "response", None) is None or e.response.status_code != 401:
                _log_api_error(e)
                raise
        self.api_token = self.get_access_token()
        try:
            return func(self, *args, **kwargs)
        except requests.HTTPError as e:
            _log_api_error(e)
            raise

    return wrap_func


def apply_local_debug_settings(session: requests.Session) -> None:
    if DEBUG_LOCAL_TEST:
        session.verify = False
        session.proxies = PROXIES


class CommonI14YAPI:
    """Token management and common I14Y API calls."""

    def __init__(self, api_params: Dict[str, str]):
        """
        api_params: client_key, client_secret, api_get_token_url, api_base_url, organization_id
        """
        try:
            self.api_base_url = api_params["api_base_url"]
            self.organization = api_params["organization_id"]
            self.api_get_token_url = api_params["api_get_token_url"]
            self.client_key = api_params["client_key"]
            self.client_secret = api_params["client_secret"]
        except (KeyError, TypeError):
            raise Exception(
                "api_params must contain: client_key, client_secret, "
                "api_get_token_url, api_base_url, organization_id"
            )
        self.session = requests.Session()
        apply_local_debug_settings(self.session)
        self.api_token = self.get_access_token()

    def get_access_token(self) -> str:
        response = self.session.post(
            self.api_get_token_url,
            data={"grant_type": "client_credentials"},
            auth=(self.client_key, self.client_secret),
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code >= 400:
            raise Exception(f"Failed to get token: HTTP {response.status_code} - {response.text[:500]}")
        return "Bearer " + response.json()["access_token"]

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": self.api_token, "Accept": "application/json", "User-Agent": I14Y_USER_AGENT}

    def _put_concept_property(self, concept_id: str, path: str, params: Dict[str, str], field: str,
                              value: str) -> None:
        url = f"{self.api_base_url}/concepts/{concept_id}/{path}"
        try:
            response = self.session.put(url, params=params, headers=self._headers(), timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
        except requests.HTTPError as e:
            # I14Y answers 405 when the value is already set, but also for other refusals.
            if e.response is None or e.response.status_code != 405:
                raise
            if self.get_concept(concept_id).get(field) != value:
                raise

    @reauth_if_token_expired
    def list_concepts(self, identifier: str, publisher: str, page_size: int = 100) -> List[Dict]:
        url = f"{self.api_base_url}/concepts"
        concepts, seen, page = [], set(), 1
        while True:
            params = {
                "conceptIdentifier": identifier,
                "publisherIdentifier": publisher,
                "page": page,
                "pageSize": page_size,
            }
            response = self.session.get(url, params=params, headers=self._headers(), timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            data = response.json()["data"]
            # Also stop on a repeated page, in case the API clamps out-of-range pages to the last one.
            if not data or all(c["id"] in seen for c in data):
                return concepts
            seen.update(c["id"] for c in data)
            concepts += data
            if len(data) < page_size:
                return concepts
            page += 1

    @reauth_if_token_expired
    def create_concept(self, payload: Dict) -> str:
        response = self.session.post(
            f"{self.api_base_url}/concepts", json={"data": payload}, headers=self._headers(), timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        body = response.json()
        concept_id = body.get("data") if isinstance(body, dict) else body
        if not isinstance(concept_id, str) or not concept_id:
            raise ConceptIdMissingError(f"Expected a concept id from concept creation, got: {str(body)[:200]}")
        return concept_id

    @reauth_if_token_expired
    def delete_concept(self, concept_id: str) -> None:
        response = self.session.delete(
            f"{self.api_base_url}/concepts/{concept_id}", headers=self._headers(), timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()

    def add_codelist_entries(self, concept_id: str, entries: List[Dict], batch_size: int = 500) -> None:
        # Re-auth is per batch so a 401 mid-upload never resends earlier batches.
        for start in range(0, len(entries), batch_size):
            self._post_entries_batch(concept_id, entries[start : start + batch_size])

    @reauth_if_token_expired
    def _post_entries_batch(self, concept_id: str, batch: List[Dict]) -> None:
        url = f"{self.api_base_url}/concepts/{concept_id}/codelist-entries"
        response = self.session.post(url, json={"data": batch}, headers=self._headers(), timeout=REQUEST_TIMEOUT)
        if response.status_code == 400:
            # I14Y explains validation errors in the body, which raise_for_status drops.
            logger.error("I14Y rejected %d entries: %s", len(batch), response.text[:2000])
        response.raise_for_status()

    @reauth_if_token_expired
    def export_codelist_entries(self, concept_id: str) -> List[Dict]:
        response = self.session.get(
            f"{self.api_base_url}/concepts/{concept_id}/codelist-entries/exports/Json",
            headers=self._headers(),
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        body = response.json()
        return body["data"] if isinstance(body, dict) else body

    @reauth_if_token_expired
    def delete_codelist_entries(self, concept_id: str) -> None:
        response = self.session.delete(
            f"{self.api_base_url}/concepts/{concept_id}/codelist-entries",
            headers=self._headers(),
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()

    @reauth_if_token_expired
    def set_registration_status(self, concept_id: str, status: str) -> None:
        self._put_concept_property(concept_id, "registration-status", {"status": status}, "registrationStatus", status)

    @reauth_if_token_expired
    def set_publication_level(self, concept_id: str, level: str) -> None:
        self._put_concept_property(concept_id, "publication-level", {"level": level}, "publicationLevel", level)

    @reauth_if_token_expired
    def set_locked(self, concept_id: str, locked: bool) -> None:
        response = self.session.put(
            f"{self.api_base_url}/concepts/{concept_id}/locked",
            params={"locked": "true" if locked else "false"},
            headers=self._headers(),
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()

    @reauth_if_token_expired
    def get_concept(self, concept_id: str) -> Dict:
        response = self.session.get(
            f"{self.api_base_url}/concepts/{concept_id}", headers=self._headers(), timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        return response.json()["data"]

    def set_valid_to(self, concept_id: str, valid_to: str) -> None:
        """Set validTo on an unlocked concept; this client cannot unlock."""
        current = self.get_concept(concept_id)
        body = {k: current[k] for k in CONCEPT_INPUT_KEYS if k in current}
        body["publisher"] = {"identifier": current["publisher"]["identifier"]}
        if body.get("tenant"):
            body["tenant"] = {"identifier": body["tenant"]["identifier"]}
        else:
            body.pop("tenant", None)
        # Contacts come back with read-only fields; send them in the shape create accepts.
        for key in ("responsiblePerson", "responsibleDeputy"):
            if body.get(key):
                body[key] = {"email": body[key]["email"]}
        body["validTo"] = valid_to
        self._put_concept(concept_id, body)

    @reauth_if_token_expired
    def _put_concept(self, concept_id: str, body: Dict) -> None:
        response = self.session.put(
            f"{self.api_base_url}/concepts/{concept_id}", json={"data": body}, headers=self._headers(), timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
