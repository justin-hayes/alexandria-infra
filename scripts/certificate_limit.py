#!/usr/bin/env python3
"""Check the Let's Encrypt limit for the Gateway's wildcard certificate.

Every new cluster requests that certificate, and Let's Encrypt allows five per
exact set of names, restoring one every 34 hours. The count comes from Cert
Spotter, and only counts if it includes the certificate that the Gateway serves.

Exits 0 if a certificate is available, 1 if none is, and 2 if it cannot tell.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from verify_platform import (
    GATEWAY_ADDRESS,
    GATEWAY_ROUTE_HOST,
    GATEWAY_ROUTE_HTTPS_PORT,
    SPLIT_DNS_DOMAIN,
    WILDCARD_CERTIFICATE_DNS_NAME,
)


CERT_SPOTTER_URL = "https://api.certspotter.com/v1/issuances"
ISSUER_CAA_DOMAIN = "letsencrypt.org"
LIMIT = 5
RESTORE_INTERVAL = timedelta(hours=34)
# Let's Encrypt dates a certificate about an hour before it issues it.
BACKDATING = timedelta(hours=1)
TIMEOUT = 30.0


class CannotTell(Exception):
    """There is no usable answer, which is never the same as a count of zero."""


@dataclass(frozen=True)
class Certificate:
    # Cert Spotter documents a null cert_sha256 for some certificates from 2027,
    # and these three fields as the way to compare certificates instead.
    pubkey_sha256: str
    names: frozenset[str]
    not_after: datetime


@dataclass(frozen=True)
class Issuance:
    certificate: Certificate
    not_before: datetime


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("time without a zone")
    return parsed


def fetch_page(after: str | None) -> list[Any]:
    query = [
        ("domain", SPLIT_DNS_DOMAIN),
        ("include_subdomains", "true"),
        ("expand", "dns_names"),
        ("expand", "issuer.caa_domains"),
    ]
    if after is not None:
        query.append(("after", after))
    url = f"{CERT_SPOTTER_URL}?{urllib.parse.urlencode(query)}"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as response:
            page = json.load(response)
    except urllib.error.HTTPError as error:
        raise CannotTell(f"Cert Spotter answered HTTP {error.code}") from error
    except ValueError as error:
        raise CannotTell("Cert Spotter did not answer with JSON") from error
    except Exception as error:
        raise CannotTell(f"Cert Spotter: {type(error).__name__}") from error
    if not isinstance(page, list):
        raise CannotTell("Cert Spotter did not answer with a list")
    return page


def _counted_issuance(entry: dict[str, Any]) -> Issuance | None:
    names = entry["dns_names"]
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError("dns_names is not a list of names")
    if set(names) != {WILDCARD_CERTIFICATE_DNS_NAME}:
        return None
    # Null means that Cert Spotter does not know the issuer, so the certificate
    # may count: refuse to guess.
    caa_domains = entry["issuer"]["caa_domains"]
    if (
        not isinstance(caa_domains, list)
        or not caa_domains
        or not all(isinstance(domain, str) for domain in caa_domains)
    ):
        raise ValueError("the issuer is unknown")
    if ISSUER_CAA_DOMAIN not in caa_domains:
        return None
    return Issuance(
        Certificate(
            entry["pubkey_sha256"].lower(), frozenset(names), _parse_time(entry["not_after"])
        ),
        _parse_time(entry["not_before"]),
    )


def listed_issuances() -> list[Issuance]:
    """Every listed certificate that counts toward the limit, revoked or not."""
    issuances = []
    seen: set[str] = set()
    after = None
    while page := fetch_page(after):
        for entry in page:
            try:
                after = entry["id"]
                if not isinstance(after, str) or not after or after in seen:
                    raise ValueError("id is missing or repeated")
                seen.add(after)
                issuance = _counted_issuance(entry)
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                raise CannotTell(
                    f"Cert Spotter listed a malformed certificate ({error})"
                ) from error
            if issuance is not None:
                issuances.append(issuance)
    return issuances


def served_certificate() -> Certificate:
    """The verified certificate that the Gateway serves."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        with socket.create_connection(
            (GATEWAY_ADDRESS, GATEWAY_ROUTE_HTTPS_PORT), timeout=TIMEOUT
        ) as raw:
            with context.wrap_socket(raw, server_hostname=GATEWAY_ROUTE_HOST) as tls:
                details = tls.getpeercert()
                der = tls.getpeercert(binary_form=True)
    except OSError as error:
        raise CannotTell(
            f"the Gateway serves no trusted certificate ({type(error).__name__})"
        ) from error
    try:
        pem = subprocess.run(
            ["openssl", "x509", "-inform", "DER", "-noout", "-pubkey"],
            input=der,
            capture_output=True,
            check=True,
            timeout=TIMEOUT,
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise CannotTell(
            f"openssl cannot read the Gateway's certificate ({type(error).__name__})"
        ) from error
    public_key = base64.b64decode(b"".join(pem.splitlines()[1:-1]))
    return Certificate(
        hashlib.sha256(public_key).hexdigest(),
        frozenset(value for _, value in details["subjectAltName"]),
        datetime.fromtimestamp(
            ssl.cert_time_to_seconds(details["notAfter"]), timezone.utc
        ),
    )


def availability(starts: list[datetime], now: datetime) -> tuple[int, datetime]:
    """Replay the issuances: how many are available, and when one next is.

    `full_at` is when all five are available again. Each certificate moves it 34
    hours later. It is never more than five intervals ahead, because Let's
    Encrypt had one available when it issued the certificate.

    Cert Spotter omits expired certificates. That hides nothing that still counts
    while every certificate lives longer than the 170 hours in which all five are
    restored, which holds unless the Issuer requests the short-lived profile.
    """
    full_at = datetime.min.replace(tzinfo=timezone.utc)
    for start in sorted(starts):
        issued = start + BACKDATING
        full_at = min(max(full_at, issued) + RESTORE_INTERVAL, issued + LIMIT * RESTORE_INTERVAL)
    missing = max(full_at - now, timedelta())
    # Rounded up: a partly restored certificate is not available.
    available = max(LIMIT + (-missing // RESTORE_INTERVAL), 0)
    return available, full_at - (LIMIT - 1) * RESTORE_INTERVAL


def check() -> int:
    served = served_certificate()
    issuances = listed_issuances()
    now = datetime.now(timezone.utc)
    if not any(issuance.certificate.not_after > now for issuance in issuances):
        raise CannotTell(
            f"Cert Spotter lists no unexpired certificate for {WILDCARD_CERTIFICATE_DNS_NAME}"
        )
    if served not in [issuance.certificate for issuance in issuances]:
        raise CannotTell("Cert Spotter does not list the certificate that the Gateway serves")
    if any(issuance.not_before > now for issuance in issuances):
        raise CannotTell("a listed certificate starts in the future; check this clock")
    available, next_at = availability([issuance.not_before for issuance in issuances], now)
    print(f"{available} of {LIMIT} certificates available")
    if available:
        return 0
    print(f"next certificate available at {next_at.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}")
    return 1


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args(argv)
    try:
        return check()
    except CannotTell as error:
        print(f"error: cannot tell: {error}", file=sys.stderr)
    except Exception as error:
        # A traceback would exit 1, which means that none is available.
        print(f"error: cannot tell: unexpected {type(error).__name__}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
