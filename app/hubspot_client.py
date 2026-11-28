"""Thin HubSpot CRM v3 API client (RR-7).

Only the two calls this task needs: upsert a contact, and attach a note to
one. Docs consulted live (fetched this session, not from training-data
memory):

- https://developers.hubspot.com/docs/api/private-apps
  Auth scheme: a private-app access token, sent as a standard OAuth-style
  bearer token — ``Authorization: Bearer <token>``. HubSpot's hosted docs
  don't enumerate the exact scope names needed for contacts/notes on that
  page (it points at a separate scopes-reference page for that), so the
  private app backing ``HUBSPOT_ACCESS_TOKEN`` needs to be created with
  CRM contacts read/write and CRM objects (notes/engagements) read/write
  scopes granted in the HubSpot dashboard; this client doesn't assert that
  itself beyond whatever HubSpot's own 401/403 response for a token missing
  scope would surface.

- https://developers.hubspot.com/docs/api/crm/contacts
  ``POST /crm/v3/objects/contacts/batch/upsert`` is HubSpot's own documented
  create-or-update-by-unique-identifier mechanism: each input carries
  ``id`` (the identifier's value) + ``idProperty`` (which property that is)
  + ``properties`` to write. "If the contacts already exist, they'll be
  updated and if the contacts don't exist, they'll be created" — this is
  the defense-in-depth layer described in the task: a second call from the
  same returning lead (different ``call_id``, same person) updates the one
  HubSpot contact instead of creating a duplicate, which the action_log
  keyed-by-call-id idempotency layer alone can't provide. Email is called
  out as "the primary unique identifier to avoid duplicate contacts" and is
  preferred as ``idProperty`` whenever the lead gave one; phone is used as a
  fallback ``idProperty`` when there's no email, since it's the only other
  identifying field this schema captures. Phone can't be an ``idProperty``
  though: a live test returned 400 "Unable to perform update/upsert by
  non-unique 0-1 property phone". So the phone fallback is search-then-write
  instead: ``POST /crm/v3/objects/contacts/search`` for an exact phone match,
  then ``PATCH`` that contact or ``POST`` a new one. HubSpot's search index
  lags writes by a few seconds, so two syncs for the same phone within that
  window can still create two contacts; acceptable for this demo.
  The docs also note upserts keyed on ``email`` fully replace (not merge)
  the ``properties`` payload ("partial upserts are not supported when using
  email as the idProperty"), which is fine here since every sync always
  sends the lead's full current name/phone/email together.

- https://developers.hubspot.com/docs/api/crm/notes
  ``POST /crm/v3/objects/notes`` with a ``properties.hs_note_body`` (the
  note text) + ``properties.hs_timestamp`` (required; sets the note's
  timeline position), plus an ``associations`` entry linking it to the
  contact. This is HubSpot's idiomatic place for call-summary-style
  free text — not a custom contact property, which would need its own
  one-time Properties-API setup this demo's no-live-account scope can't
  exercise or verify.

- https://developers.hubspot.com/docs/api/crm/associations
  Default association type IDs: **202** is "Note to Contact" under the
  ``HUBSPOT_DEFINED`` category — used below for the note's
  ``associations`` entry (the note is the "from" object, the contact the
  "to" object, matching the direction this client creates them in).

No live HubSpot account is available to actually exercise this against —
per the task's verification approach, the real request/response shapes
above come only from what the docs state, not from having run this against
a sandbox. ``HubSpotClient`` takes an injectable ``http`` object (anything
exposing ``.post(path, json=..., headers=...) -> response`` with
``.status_code``/``.json()``/``.text``) so tests can verify the exact
request shapes built here without a real token or network call.
"""

from __future__ import annotations

from datetime import datetime, timezone

API_BASE = "https://api.hubapi.com"

# https://developers.hubspot.com/docs/api/crm/associations — "Note to Contact"
# under the HUBSPOT_DEFINED category.
NOTE_TO_CONTACT_ASSOCIATION_TYPE_ID = 202


class HubSpotError(RuntimeError):
    """Raised when HubSpot's API returns a non-2xx response."""


class HubSpotClient:
    """Bearer-token HubSpot CRM v3 client for contact upsert + note creation.

    Real usage constructs this with a ``requests``/``httpx``-style HTTP
    client; tests pass a stub recording calls instead (see
    ``tests/test_hubspot_sync.py``).
    """

    def __init__(self, access_token: str, *, http=None):
        self._token = access_token
        self._http = http or self._default_http()

    @staticmethod
    def _default_http():
        import httpx

        return httpx.Client(base_url=API_BASE, timeout=10.0)

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    def _post(self, path: str, body: dict) -> dict:
        response = self._http.post(path, json=body, headers=self._headers())
        if response.status_code >= 300:
            raise HubSpotError(f"HubSpot {path} failed: {response.status_code} {response.text}")
        return response.json()

    def _request(self, method: str, path: str, body: dict) -> dict:
        response = self._http.request(method, path, json=body, headers=self._headers())
        if response.status_code >= 300:
            raise HubSpotError(f"HubSpot {path} failed: {response.status_code} {response.text}")
        return response.json()

    def _find_contact_by_phone(self, phone: str) -> str | None:
        body = {
            "filterGroups": [{"filters": [{"propertyName": "phone", "operator": "EQ", "value": phone}]}],
            "properties": ["phone"],
            "limit": 1,
        }
        results = self._post("/crm/v3/objects/contacts/search", body).get("results", [])
        return results[0]["id"] if results else None

    def upsert_contact(
        self,
        *,
        email: str | None,
        phone: str | None,
        name: str | None,
    ) -> str:
        """Create-or-update one contact, keyed on email (preferred) or phone.

        Email uses HubSpot's batch upsert. Phone has no unique index in
        HubSpot, so it's an exact-match search followed by update or create.

        Returns the HubSpot contact id. Raises ``HubSpotError`` if neither
        ``email`` nor ``phone`` is given — there's no identifier to upsert on.
        """
        if not email and not phone:
            raise HubSpotError("cannot upsert a HubSpot contact with neither email nor phone")

        properties: dict[str, str] = {}
        if email:
            properties["email"] = email
        if phone:
            properties["phone"] = phone
        if name:
            # HubSpot has no single "full name" contact property — split
            # best-effort on the first space. Good enough for this demo's
            # single free-text `name` field; a real deployment collecting
            # first/last separately wouldn't need this.
            first, _, last = name.partition(" ")
            properties["firstname"] = first
            if last:
                properties["lastname"] = last

        if not email:
            # Phone isn't a unique property in HubSpot, so it can't key a
            # batch upsert (see module docstring): search, then update or create.
            existing_id = self._find_contact_by_phone(phone)
            if existing_id:
                self._request("PATCH", f"/crm/v3/objects/contacts/{existing_id}", {"properties": properties})
                return existing_id
            return self._post("/crm/v3/objects/contacts", {"properties": properties})["id"]

        body = {"inputs": [{"id": email, "idProperty": "email", "properties": properties}]}
        data = self._post("/crm/v3/objects/contacts/batch/upsert", body)
        return data["results"][0]["id"]

    def create_note(self, *, contact_id: str, body_text: str, timestamp: datetime | None = None) -> str:
        """Create a Note engagement and associate it with ``contact_id``.

        Returns the created note's HubSpot id.
        """
        ts = timestamp or datetime.now(timezone.utc)
        body = {
            "properties": {
                "hs_timestamp": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "hs_note_body": body_text,
            },
            "associations": [
                {
                    "to": {"id": contact_id},
                    "types": [
                        {
                            "associationCategory": "HUBSPOT_DEFINED",
                            "associationTypeId": NOTE_TO_CONTACT_ASSOCIATION_TYPE_ID,
                        }
                    ],
                }
            ],
        }
        data = self._post("/crm/v3/objects/notes", body)
        return data["id"]
