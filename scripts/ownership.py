"""Shared ownership declaration parsing and overlap detection.

Both the credential-free repository validator and the live readiness command
interpret docs/validation/ownership.json through this module so their claim
validation and overlap checks cannot drift apart.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


CLAIM_KIND_PLURALS = {
    "ConfigMap": "configmaps",
    "Secret": "secrets",
    "Namespace": "namespaces",
    "Service": "services",
    "Application": "applications",
    "AppProject": "appprojects",
}
CLAIM_API_VERSION = re.compile(
    r"^(?:v[0-9]+(?:[a-z0-9]+)?|[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?/v[0-9]+(?:[a-z0-9]+)?)$"
)
CLAIM_SEGMENT = re.compile(r"^[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?$")


class OwnershipError(ValueError):
    """The ownership declaration is malformed or cannot be interpreted."""


@dataclass(frozen=True)
class Ownership:
    bootstrap: tuple[str, ...]
    reconciled: tuple[str, ...]
    bootstrap_claims: tuple[str, ...]
    reconciled_claims: tuple[str, ...]
    bootstrap_claim_paths: dict[str, str]
    reconciled_claim_paths: dict[str, str]


def _string_list(document: dict[str, Any], key: str, label: str) -> tuple[str, ...]:
    value = document.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise OwnershipError(f"ownership.json {label} must be a list of strings")
    return tuple(value)


def claim_to_path(identity: Any) -> str:
    """Validate a resource claim identity and return its Kubernetes GET path."""
    if not isinstance(identity, str):
        raise OwnershipError("resource claim must be a string")
    if not identity:
        raise OwnershipError("resource claim must not be empty")
    parts = identity.split("/")
    if len(parts) < 4:
        raise OwnershipError(
            "claim must be <apiVersion>/<Kind>/<namespace>/<name>"
        )
    api_version = "/".join(parts[:-3])
    kind, namespace, name = parts[-3:]
    if not api_version or not kind or not name:
        raise OwnershipError(
            "claim must include apiVersion, kind, namespace and name"
        )
    if not CLAIM_API_VERSION.fullmatch(api_version):
        raise OwnershipError(f"unsupported resource claim apiVersion {api_version!r}")
    plural = CLAIM_KIND_PLURALS.get(kind)
    if plural is None:
        raise OwnershipError(f"unsupported resource claim kind {kind!r}")
    if not CLAIM_SEGMENT.fullmatch(name):
        raise OwnershipError(f"invalid resource claim name {name!r}")
    if kind == "Namespace":
        if namespace:
            raise OwnershipError("Namespace resource claims use an empty namespace")
        return f"/api/v1/namespaces/{name}"
    if not namespace:
        raise OwnershipError(f"{kind} resource claims must name a namespace")
    if not CLAIM_SEGMENT.fullmatch(namespace):
        raise OwnershipError(f"invalid resource claim namespace {namespace!r}")
    base = "/api/v1" if api_version == "v1" else f"/apis/{api_version}"
    return f"{base}/namespaces/{namespace}/{plural}/{name}"


def parse_ownership_document(document: Any) -> Ownership:
    """Validate an ownership declaration and return its parsed form."""
    if not isinstance(document, dict):
        raise OwnershipError("ownership.json must be a JSON object")
    bootstrap = _string_list(document, "bootstrap", "bootstrap")
    reconciled = _string_list(document, "reconciled", "reconciled")
    resource_claims = document.get("resource_claims", {})
    if not isinstance(resource_claims, dict):
        raise OwnershipError("ownership.json resource_claims must be a JSON object")
    bootstrap_claims = _string_list(
        resource_claims, "bootstrap", "resource_claims.bootstrap"
    )
    reconciled_claims = _string_list(
        resource_claims, "reconciled", "resource_claims.reconciled"
    )
    for claim in (*bootstrap_claims, *reconciled_claims):
        try:
            claim_to_path(claim)
        except OwnershipError as error:
            raise OwnershipError(f"malformed resource claim {claim!r}: {error}") from error
    return Ownership(
        bootstrap=bootstrap,
        reconciled=reconciled,
        bootstrap_claims=bootstrap_claims,
        reconciled_claims=reconciled_claims,
        bootstrap_claim_paths={
            claim: claim_to_path(claim) for claim in bootstrap_claims
        },
        reconciled_claim_paths={
            claim: claim_to_path(claim) for claim in reconciled_claims
        },
    )


def ownership_overlaps(ownership: Ownership) -> dict[str, list[str]]:
    """Return sorted capability and resource-claim overlaps."""
    return {
        "capabilities": sorted(set(ownership.bootstrap) & set(ownership.reconciled)),
        "resource_claims": sorted(
            set(ownership.bootstrap_claims) & set(ownership.reconciled_claims)
        ),
    }
