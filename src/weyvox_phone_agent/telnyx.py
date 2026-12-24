"""Setting up the phone line in the person's own Telnyx account, so that they do not have to.

The API key is used here and nowhere else. Calls do not need it: the line signs in with its own name and password.
"""

from __future__ import annotations

import logging
import re
import secrets
import string

import httpx2

from .errors import ServiceError
from .texts import t

log = logging.getLogger(__name__)

API = "https://api.telnyx.com/v2"
NAME = "Weyvox Phone Agent"  # how the connection and the profile are called in the person's Telnyx account
ONCE, MONTHLY = 1.0, 1.0  # what an American number costs in US dollars; the page says so before one is bought


class Telnyx:
    def __init__(self, key: str, http: httpx2.AsyncClient | None = None, api: str = API) -> None:
        self._key, self._api = key, api
        self._http = http or httpx2.AsyncClient(timeout=20.0)

    async def __aenter__(self) -> Telnyx:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._http.aclose()

    async def _request(self, method: str, path: str, body: dict | None = None, **params: object) -> dict:
        try:
            response = await self._http.request(
                method, self._api + path, json=body, params=params, headers={"Authorization": f"Bearer {self._key}"}
            )
        except httpx2.HTTPError as error:
            raise ServiceError(
                t("{service} cannot be reached. Check the internet connection.", service="Telnyx")
            ) from error
        if response.status_code >= 400:
            raise ServiceError.http("Telnyx", response.status_code, response.content)
        return response.json() if response.content else {}

    async def balance(self) -> dict:
        data = (await self._request("GET", "/balance"))["data"]
        return {
            "amount": data.get("available_credit") or data.get("balance"),
            "currency": data.get("currency") or "USD",
        }

    async def numbers(self) -> list[dict]:
        """The numbers of the account that can carry calls."""
        found, page = [], 1
        while page <= 20:
            answer = await self._request("GET", "/phone_numbers", **{"page[number]": page, "page[size]": 100})
            found += [
                {
                    "id": item["id"],
                    "number": item["phone_number"],
                    "connection_id": item.get("connection_id") or "",
                    "connection_name": item.get("connection_name") or "",
                    "active": item.get("status") == "active",
                }
                for item in answer.get("data") or []
            ]
            if page >= (answer.get("meta") or {}).get("total_pages", 1):
                break
            page += 1
        return found

    async def american_numbers(self) -> tuple[list[str], bool]:
        """American numbers for calls at the usual price, and whether Telnyx keeps them from this account.

        Which countries an account may order from depends on where it was opened and on its level. Of the other numbers
        Telnyx hides some digits.
        """
        search = {
            "filter[country_code]": "US",
            "filter[phone_number_type]": "local",
            "filter[features][]": "voice",
            "filter[limit]": 20,
        }
        answer = await self._request("GET", "/available_phone_numbers", **search)
        found, hidden = [], False
        for item in answer.get("data") or []:
            cost = item.get("cost_information") or {}
            if not re.fullmatch(r"\+1\d{10}", item["phone_number"]):
                hidden = True
            elif cost and float(cost["upfront_cost"]) <= ONCE and float(cost["monthly_cost"]) <= MONTHLY:
                found.append(item["phone_number"])
        return found, hidden and not found

    async def order(self, number: str, connection_id: str) -> None:
        """Buy a number for a connection."""
        order = await self._request(
            "POST",
            "/number_orders",
            {"phone_numbers": [{"phone_number": number}], "connection_id": connection_id, "customer_reference": NAME},
        )
        if (order.get("data") or {}).get("status") == "failure":
            raise ServiceError(t("Telnyx could not complete the order of the number."))

    async def create_line(self, countries: list[str], daily_limit: float) -> dict:
        """A spending limit and a connection to sign in to. Undone if a step fails."""
        username = "phoneagent" + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(16))
        password = secrets.token_urlsafe(32)
        profile_id, profile_before = await self._create_profile(_limits(countries, daily_limit))
        try:
            connection = await self._request(
                "POST",
                "/credential_connections",
                {
                    "active": True,
                    "connection_name": f"{NAME} {username[-4:]}",
                    "user_name": username,
                    "password": password,
                    "sip_uri_calling_preference": "disabled",  # only the phone network can call, not anybody with SIP
                    "encrypted_media": "SRTP",
                    "dtmf_type": "RFC 2833",
                    "noise_suppression": "inbound",
                    "inbound": {
                        "ani_number_format": "+E.164",
                        "dnis_number_format": "+e164",
                        "codecs": ["G711U", "G711A"],
                    },
                    "outbound": {"outbound_voice_profile_id": profile_id},
                },
            )
            connection_id = connection["data"]["id"]
        except (ServiceError, KeyError):
            await self.remove_line({"profile_id": profile_id, "profile_before": profile_before})
            raise
        return {
            "connection_id": connection_id,
            "profile_id": profile_id,
            "profile_before": profile_before,
            "username": username,
            "password": password,
        }

    async def _create_profile(self, limits: dict) -> tuple[str, dict]:
        """A trial account may have only one profile, and Telnyx has already made it. If nothing uses it, take that one and
        remember how it was."""
        path = "/outbound_voice_profiles"
        try:
            return (await self._request("POST", path, {"name": NAME, **limits}))["data"]["id"], {}
        except ServiceError as error:
            if error.status not in (400, 403, 409, 422):
                raise
            profiles = (await self._request("GET", path))["data"]
            if len(profiles) != 1 or profiles[0].get("connections_count"):
                raise
        await self._request("PATCH", f"{path}/{profiles[0]['id']}", limits)
        return profiles[0]["id"], {name: profiles[0].get(name) for name in limits}

    async def set_limits(self, profile_id: str, countries: list[str], daily_limit: float) -> None:
        await self._request("PATCH", f"/outbound_voice_profiles/{profile_id}", _limits(countries, daily_limit))

    async def move_number(self, number_id: str, connection_id: str) -> None:
        await self._request("PATCH", f"/phone_numbers/{number_id}", {"connection_id": connection_id})

    async def remove_line(self, line: dict) -> None:
        """Remove what `create_line` made. The number itself stays in the account."""
        if line.get("connection_id"):
            await self._delete(f"/credential_connections/{line['connection_id']}")
        profile = f"/outbound_voice_profiles/{line['profile_id']}"
        if not line.get("profile_before"):
            await self._delete(profile)
            return
        try:
            await self._request("PATCH", profile, line["profile_before"])
        except ServiceError as error:  # no reason to keep the line
            log.warning("the limits of the profile could not be put back: %s", error)

    async def _delete(self, path: str) -> None:
        try:
            await self._request("DELETE", path)
        except ServiceError as error:
            if error.status != 404:
                raise


def _limits(countries: list[str], daily_limit: float) -> dict:
    return {
        "whitelisted_destinations": countries,
        "daily_spend_limit": f"{daily_limit:.2f}",
        "daily_spend_limit_enabled": True,
        "concurrent_call_limit": 1,
    }
