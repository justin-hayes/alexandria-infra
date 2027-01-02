#!/usr/bin/env python3
"""Platform readiness verification (ADR 0008 §4)."""

from __future__ import annotations

import argparse
import base64
import contextlib
import errno
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from ownership import OwnershipError, ownership_overlaps, parse_ownership_document


ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST_RELATIVE = Path("docs/validation/readiness-allowlist.json")
OWNERSHIP_RELATIVE = Path("docs/validation/ownership.json")
VARS_RELATIVE = Path("ansible/group_vars/all/vars.yml")
ARGOCD_PLAYBOOK_RELATIVE = Path("ansible/playbooks/bootstrap-argocd.yml")
POSTGRESQL_CA_RELATIVE = Path("ansible/files/postgresql-ca.crt")

VERDICTS = (
    "BootstrapReady",
    "PlatformReady",
    "MouseionReady",
)
BOOTSTRAP_GATES = (
    "api-reachable",
    "nodes-ready",
    "gateway-crds",
    "coredns-healthy",
    "cilium-healthy",
    "kube-proxy-replaced",
    "hubble-relay",
    "legacy-datapath-absent",
    "cross-node-connectivity",
    "argocd-healthy",
    "repository-scope",
    "root-handoff",
    "ownership-disjoint",
    "node-firewall",
)
PLATFORM_GATES = (
    "certificates-internal",
    "store-platform",
    "store-mouseion",
    "wildcard-certificate",
    "tailscale-operator",
    "private-dns",
    "gateway",
    "gateway-route",
    "split-dns",
    "smoke-path",
    "smoke-denials",
    "readonly-role",
    "argocd-sso",
    "argocd-local-access",
    "readonly-credential",
    "metrics",
    "storage",
    "grafana-access",
)
VERDICT_GATES: dict[str, tuple[str, ...]] = {
    "BootstrapReady": BOOTSTRAP_GATES,
    "PlatformReady": PLATFORM_GATES,
    "MouseionReady": PLATFORM_GATES
    + (
        "mouseion-bindings",
        "mouseion-inputs",
        "mouseion-active",
        "mouseion-deployed",
        "mouseion-serving",
        "mouseion-alert",
    ),
}
# A verdict also applies the allowlist entries of the verdicts it includes
# (ADR 0008 §4).
PREREQUISITE_VERDICTS: dict[str, tuple[str, ...]] = {
    "MouseionReady": ("PlatformReady",),
}
EXPECTED_NODES = 3
IPAM_MODE = "kubernetes"
COMPONENT_PINS = (
    ("Talos", "talos_version"),
    ("Kubernetes", "kubernetes_version"),
    ("Cilium", "cilium_version"),
    ("Gateway API", "gateway_api_version"),
    ("Argo CD chart", "argocd_chart_version"),
    ("Argo CD", "argocd_version"),
)
NODE_FIREWALL_PROBE_TIMEOUT = 3.0
_TALOS_WORKER_RULES: dict[str, tuple[int, ...]] = {
    "required": (50000,),
    "forbidden": (2379, 4240, 4244, 6443, 9100, 9965, 10250, 50001),
}
# The TCP ports each Node must and must not answer, by address.
NODE_FIREWALL_RULES: dict[str, dict[str, tuple[int, ...]]] = {
    "192.168.0.10": {
        "required": (6443, 50000),
        "forbidden": (2379, 4240, 4244, 9100, 9965, 10250, 50001),
    },
    "192.168.0.11": _TALOS_WORKER_RULES,
    "192.168.0.12": _TALOS_WORKER_RULES,
}
# With no --kubeconfig or --context, these gates use the admin context because
# the alexandria-readonly credential cannot make their requests. Every other
# gate uses the read-only credential.
ADMIN_GATES = frozenset(
    {
        "repository-scope",
        "ownership-disjoint",
        "tailscale-operator",
        "gateway-route",
        "hubble-relay",
        "readonly-role",
        "argocd-local-access",
        "mouseion-active",
        "mouseion-bindings",
    }
)
ADMIN_KUBECONFIG = "~/.kube/config"
EXPECTED_REPOSITORY_URL = "https://github.com/justin-hayes/alexandria-platform.git"
GITHUB_ISSUE_URL = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[0-9]+$"
)
RFC3339 = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
VERSION_TAG = re.compile(r"^v?[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.]+)?$")
PLATFORM_REVISION = re.compile(r"^[0-9a-f]{40}$")
ROOT_PATH = "clusters/homelab"
ROOT_DESTINATION_SERVER = "https://kubernetes.default.svc"
TAILSCALE_OPERATOR_DEVICE = "tailscale-operator"
TAILSCALE_OPERATOR_TAG = "tag:k8s-operator"
TAILSCALE_PROXY_TAG = "tag:alexandria-platform"
PRIVATE_DNS_NAMESPACE = "platform-dns"
PRIVATE_DNS_SERVICE_NAME = "private-dns"
PRIVATE_DNS_SERVICE_PATH = (
    f"/api/v1/namespaces/{PRIVATE_DNS_NAMESPACE}/services/{PRIVATE_DNS_SERVICE_NAME}"
)
PRIVATE_DNS_APP_HOST = "x.apps.justinhayes.me"
SPLIT_DNS_DOMAIN = "apps.justinhayes.me"
PRIVATE_DNS_APP_ADDRESS = "192.168.0.240"
PRIVATE_DNS_APP_TTL = 300
PRIVATE_DNS_OTHER_HOST = "example.com"
SPLIT_DNS_TFVARS_RELATIVE = Path("tofu/external/terraform.tfvars")
SPLIT_DNS_TFVARS_PATTERN = re.compile(
    r'(?m)^[ \t]*private_dns_address[ \t]*=[ \t]*"([^"]*)"[ \t]*$'
)
SPLIT_DNS_APEX_HOST = "justinhayes.me"
SPLIT_DNS_OTHER_HOST = PRIVATE_DNS_OTHER_HOST
WILDCARD_CERTIFICATE_NAMESPACE = "platform-gateway"
WILDCARD_CERTIFICATE_NAME = "wildcard-apps"
WILDCARD_CERTIFICATE_PATH = (
    f"/apis/cert-manager.io/v1/namespaces/{WILDCARD_CERTIFICATE_NAMESPACE}"
    f"/certificates/{WILDCARD_CERTIFICATE_NAME}"
)
WILDCARD_CERTIFICATE_DNS_NAME = "*.apps.justinhayes.me"
WILDCARD_CERTIFICATE_MINIMUM_REMAINING = timedelta(days=21)
PRODUCTION_ISSUER_NAME = "letsencrypt-production"
PRODUCTION_ISSUER_PATH = (
    f"/apis/cert-manager.io/v1/namespaces/{WILDCARD_CERTIFICATE_NAMESPACE}"
    f"/issuers/{PRODUCTION_ISSUER_NAME}"
)
PRODUCTION_ACME_SERVER = "https://acme-v02.api.letsencrypt.org/directory"
GATEWAY_NAMESPACE = "platform-gateway"
GATEWAY_NAME = "shared"
GATEWAY_PATH = (
    f"/apis/gateway.networking.k8s.io/v1/namespaces/{GATEWAY_NAMESPACE}"
    f"/gateways/{GATEWAY_NAME}"
)
GATEWAY_ADDRESS = "192.168.0.240"
GATEWAY_ROUTE_HOST = "x.apps.justinhayes.me"
GATEWAY_ROUTE_PATH = "/"
GATEWAY_ROUTE_HTTPS_PORT = 443
GATEWAY_ROUTE_HTTP_PORT = 80
GATEWAY_ROUTE_EXPECTED_STATUS = 404
GATEWAY_ROUTE_ADVERTISED = f"{GATEWAY_ADDRESS}/32"
GATEWAY_ROUTE_DEVICE_PREFIX = "gateway-route-"
GATEWAY_CONDITIONS = ("Accepted", "Programmed")
STORAGE_NAMESPACE = "local-path-storage"
STORAGE_DEPLOYMENT_NAME = "local-path-provisioner"
STORAGE_DEPLOYMENT_PATH = (
    f"/apis/apps/v1/namespaces/{STORAGE_NAMESPACE}"
    f"/deployments/{STORAGE_DEPLOYMENT_NAME}"
)
STORAGE_CLASSES_PATH = "/apis/storage.k8s.io/v1/storageclasses"
STORAGE_CLASS_NAME = "local-path"
STORAGE_CLASS_PROVISIONER = "rancher.io/local-path"
STORAGE_CLASS_DEFAULT_ANNOTATIONS = (
    "storageclass.kubernetes.io/is-default-class",
    "storageclass.beta.kubernetes.io/is-default-class",
)
# The only condition types a report may name; any other is backend text.
GATEWAY_LISTENER_CONDITIONS = ("Accepted", "Conflicted", "Programmed", "ResolvedRefs")
GATEWAY_LISTENER_NAME = "https"
GATEWAY_LISTENER_PORT = 443
GATEWAY_LISTENER_PROTOCOL = "HTTPS"
METRICS_APISERVICE_PATH = (
    "/apis/apiregistration.k8s.io/v1/apiservices/v1beta1.metrics.k8s.io"
)
METRICS_NODE_METRICS_PATH = "/apis/metrics.k8s.io/v1beta1/nodes"
METRICS_SERVICE_NAME = "metrics-server"
METRICS_SERVICE_NAMESPACE = "metrics-server"
ARGOCD_HOST = "argocd.apps.justinhayes.me"
ARGOCD_HTTPS_PORT = 443
ARGOCD_SETTINGS_PATH = "/api/v1/settings"
ARGOCD_APPLICATIONS_PATH = "/api/v1/applications"
GRAFANA_HOST = "grafana.apps.justinhayes.me"
GRAFANA_HTTPS_PORT = 443
GRAFANA_HEALTH_PATH = "/api/health"
GRAFANA_SEARCH_PATH = "/api/search"
# The first call `argocd login --sso --grpc-web` makes. It needs no sign-in and
# only reads, and is the only HTTPS request but GET that the probe can send.
ARGOCD_GRPC_WEB_PATH = "/cluster.SettingsService/Get"
GRPC_WEB_CONTENT_TYPE = "application/grpc-web+proto"
GRPC_WEB_EMPTY_MESSAGE = bytes(5)
GRPC_WEB_HEADER_LENGTH = 5
GRPC_WEB_TRAILER_FLAG = 0x80
ARGOCD_INITIAL_ADMIN_PATH = (
    "/api/v1/namespaces/argocd/secrets/argocd-initial-admin-secret"
)
ARGOCD_NOTIFICATIONS_HEALTHCHECKS = "argocd-notifications-healthchecks"
ARGOCD_NOTIFICATIONS_CONFIGMAP = "argocd-notifications-cm"
ARGOCD_NOTIFICATIONS_DEPLOYMENT = "argocd-notifications-controller"
ARGOCD_NOTIFICATIONS_CONTAINER = "notifications-controller"
ARGOCD_NOTIFICATIONS_WEBHOOK = "healthchecks"
ARGOCD_NOTIFICATIONS_STORE_NAME = "bitwarden-platform"
ARGOCD_NOTIFICATIONS_STORE_KIND = "ClusterSecretStore"
ARGOCD_NOTIFICATIONS_REMOTE_KEY = "argocd.notifications.healthchecks_url"
ARGOCD_NOTIFICATIONS_TRIGGERS = (
    "on-mouseion-failed",
    "on-mouseion-deployed",
)
# The failed template overrides the webhook path; the deployed one posts to
# the service address itself.
ARGOCD_NOTIFICATIONS_TEMPLATES = (
    ("mouseion-failed", "/fail"),
    ("mouseion-deployed", None),
)
# Each trigger names the template it sends.
ARGOCD_NOTIFICATIONS_TRIGGER_SENDS = {
    "on-mouseion-failed": "mouseion-failed",
    "on-mouseion-deployed": "mouseion-deployed",
}
# The canonical trigger expressions the playbook declares (ADR 0017 §4):
# failure wins over success, and every optional status segment is guarded.
ARGOCD_NOTIFICATIONS_TRIGGER_CONDITIONS = {
    "on-mouseion-failed": (
        "and",
        frozenset(
            {
                ("cmp", "app.metadata.name", "==", "mouseion"),
                (
                    "or",
                    frozenset(
                        {
                            (
                                "cmp",
                                "app.status?.health?.status",
                                "==",
                                "Degraded",
                            ),
                            (
                                "cmp",
                                "app.status?.operationState?.phase",
                                "==",
                                "Error",
                            ),
                            (
                                "cmp",
                                "app.status?.operationState?.phase",
                                "==",
                                "Failed",
                            ),
                        }
                    ),
                ),
            }
        ),
    ),
    "on-mouseion-deployed": (
        "and",
        frozenset(
            {
                ("cmp", "app.metadata.name", "==", "mouseion"),
                ("cmp", "app.status?.sync?.status", "==", "Synced"),
                ("cmp", "app.status?.health?.status", "==", "Healthy"),
                ("cmp", "app.status?.operationState?.phase", "!=", "Error"),
                ("cmp", "app.status?.operationState?.phase", "!=", "Failed"),
            }
        ),
    ),
}
ARGOCD_NOTIFICATIONS_TRIGGER_DESCRIPTIONS = {
    "on-mouseion-failed": "the declared Mouseion failure condition "
    "(app.metadata.name == 'mouseion' and health Degraded or operation phase "
    "Error/Failed, guarding absent status fields)",
    "on-mouseion-deployed": "the declared Mouseion success condition "
    "(app.metadata.name == 'mouseion' and Synced and Healthy with operation "
    "not Error/Failed, guarding absent status fields)",
}
# How old the root Application's last reconciliation may be for the repository
# connection to count as live.
ROOT_RECONCILE_MAXIMUM_AGE = timedelta(minutes=15)
# How far ahead of the control machine's clock the cluster's may run.
CLOCK_SKEW = timedelta(minutes=2)
# Argo CD v3.6.7's error conditions. Every other condition it sets ends in
# "Warning".
ARGOCD_ERROR_CONDITIONS = (
    "ComparisonError",
    "DeletionError",
    "InvalidSpecError",
    "SyncError",
    "UnknownError",
)
# gRPC's status codes, by number.
GRPC_STATUS_NAMES = dict(
    enumerate(
        "OK CANCELLED UNKNOWN INVALID_ARGUMENT DEADLINE_EXCEEDED NOT_FOUND "
        "ALREADY_EXISTS PERMISSION_DENIED RESOURCE_EXHAUSTED FAILED_PRECONDITION "
        "ABORTED OUT_OF_RANGE UNIMPLEMENTED INTERNAL UNAVAILABLE DATA_LOSS "
        "UNAUTHENTICATED".split()
    )
)
GITHUB_INSTALLATION_URL = "https://api.github.com/app/installations/"
# Exactly what the GitHub App that reads repositories may do.
GITHUB_APP_PERMISSIONS = {"contents": "read", "metadata": "read"}
PLATFORM_PIN_APPLICATIONS = (
    ("cert-manager", "cert-manager", "cert-manager chart"),
    ("external-secrets", "external-secrets", "External Secrets chart"),
    (
        "cert-manager-desec-webhook",
        "cert-manager-desec-webhook",
        "cert-manager-desec-webhook chart",
    ),
    (
        "tailscale-operator",
        "tailscale-operator",
        "Tailscale Operator chart",
    ),
    ("monitoring", "kube-prometheus-stack", "kube-prometheus-stack chart"),
)
PLATFORM_PIN_LABELS = tuple(label for _, _, label in PLATFORM_PIN_APPLICATIONS) + (
    "CoreDNS image",
    "agnhost image",
)
SMOKE_NAMESPACE = "platform-smoke"
SMOKE_HOST = "smoke.apps.justinhayes.me"
SMOKE_PATH = "/dial"
SMOKE_PODS_PATH = f"/api/v1/namespaces/{SMOKE_NAMESPACE}/pods"
SMOKE_WORKLOAD_LABEL = "alexandria.io/workload"
SMOKE_COMPONENT_LABEL = "app.kubernetes.io/component"
SMOKE_WORKLOAD = "platform-smoke"
SMOKE_FRONT = "front"
SMOKE_BACK = "back"
SMOKE_BACK_PORT = 8080
SMOKE_BACK_UNDECLARED_PORT = 8081
SMOKE_INTERNET_HOST = "1.1.1.1"
SMOKE_INTERNET_PORT = 443
SMOKE_HTTPS_PORT = 443
SUBJECT_ACCESS_REVIEW_PATH = "/apis/authorization.k8s.io/v1/subjectaccessreviews"
ROLE_BINDINGS_PATH = "/apis/rbac.authorization.k8s.io/v1/rolebindings"
CLUSTER_ROLE_BINDINGS_PATH = "/apis/rbac.authorization.k8s.io/v1/clusterrolebindings"
READONLY_USER = "alexandria-readonly"
# The one ClusterRoleBinding that may name the user, in alexandria-platform.
READONLY_BINDING = "alexandria-readonly"
# What the API server gives a user who signs in with a client certificate.
READONLY_GROUPS = ("system:authenticated",)
# Every (API group, resource) the alexandria-readonly ClusterRole may read. The
# role is components/readonly-access/clusterrole.yaml in alexandria-platform:
# change both together.
READONLY_RESOURCES = tuple(
    (group, resource)
    for group, resources in (
        (
            "",
            "configmaps endpoints events limitranges namespaces nodes "
            "persistentvolumeclaims pods "
            "resourcequotas serviceaccounts services",
        ),
        ("apps", "daemonsets deployments replicasets statefulsets"),
        ("batch", "jobs"),
        ("discovery.k8s.io", "endpointslices"),
        ("events.k8s.io", "events"),
        ("apiextensions.k8s.io", "customresourcedefinitions"),
        ("apiregistration.k8s.io", "apiservices"),
        (
            "admissionregistration.k8s.io",
            "mutatingwebhookconfigurations validatingwebhookconfigurations",
        ),
        ("networking.k8s.io", "networkpolicies"),
        ("argoproj.io", "applications appprojects"),
        ("cert-manager.io", "certificates issuers"),
        ("acme.cert-manager.io", "challenges orders"),
        ("external-secrets.io", "clustersecretstores externalsecrets"),
        ("gateway.networking.k8s.io", "gatewayclasses gateways httproutes"),
        (
            "cilium.io",
            "ciliumendpoints ciliumidentities ciliumnetworkpolicies ciliumnodes",
        ),
        ("tailscale.com", "connectors proxyclasses proxygroups"),
        ("metrics.k8s.io", "nodes pods"),
        ("storage.k8s.io", "storageclasses"),
    )
    for resource in resources.split()
)
READ_VERBS = ("get", "list", "watch")
WRITE_VERBS = ("create", "update", "patch", "delete", "deletecollection")
# Access reviews as (verb, API group, resource, subresource).
READONLY_ALLOWED = tuple(
    (verb, group, resource, "")
    for group, resource in READONLY_RESOURCES
    for verb in READ_VERBS
) + (("get", "", "pods", "log"),)
READONLY_REFUSED = (
    tuple(
        (verb, group, resource, "")
        for group, resource in READONLY_RESOURCES
        for verb in WRITE_VERBS
    )
    + tuple(
        (verb, group, resource, "")
        for group, resource in (
            ("", "secrets"),
            ("rbac.authorization.k8s.io", "clusterrolebindings"),
            ("rbac.authorization.k8s.io", "clusterroles"),
            ("rbac.authorization.k8s.io", "rolebindings"),
            ("rbac.authorization.k8s.io", "roles"),
            ("certificates.k8s.io", "certificatesigningrequests"),
            ("cert-manager.io", "certificaterequests"),
        )
        for verb in READ_VERBS + WRITE_VERBS
    )
    + tuple(
        (verb, "", resource, subresource)
        for resource, subresource in (
            ("serviceaccounts", "token"),
            ("pods", "exec"),
            ("pods", "attach"),
            ("pods", "portforward"),
            ("pods", "proxy"),
            ("services", "proxy"),
            ("nodes", "proxy"),
        )
        for verb in ("get", "create")
    )
)
READONLY_KUBECONFIG = "~/.kube/alexandria-readonly.config"
READONLY_CONTEXT = "alexandria-readonly"
READONLY_ISSUE_SCRIPT = "scripts/issue-readonly-credential.sh"
READONLY_MINIMUM_REMAINING = timedelta(days=7)
READONLY_LOG_PODS_PATH = (
    "/api/v1/namespaces/kube-system/pods?labelSelector=k8s-app%3Dkube-dns"
)
MOUSEION_NAMESPACE = "mouseion"
MOUSEION_APPLICATION = "mouseion"
MOUSEION_SERVICE_ACCOUNT = "mouseion"
MOUSEION_HOST = "mouseion.apps.justinhayes.me"
MOUSEION_LOGIN_PATH = "/login"
MOUSEION_HTTPS_PORT = 443
MOUSEION_NAME_LABEL = "app.kubernetes.io/name"
MOUSEION_COMPONENT_LABEL = "app.kubernetes.io/component"
MOUSEION_USER = (
    f"system:serviceaccount:{MOUSEION_NAMESPACE}:{MOUSEION_SERVICE_ACCOUNT}"
)
# What the API server gives a ServiceAccount's token.
MOUSEION_GROUPS = (
    "system:serviceaccounts",
    f"system:serviceaccounts:{MOUSEION_NAMESPACE}",
    "system:authenticated",
)
_MOUSEION_PATH = f"/api/v1/namespaces/{MOUSEION_NAMESPACE}"
MOUSEION_LABELS = {
    "alexandria.io/tenancy": "workload",
    "alexandria.io/workload": "mouseion",
    "alexandria.io/lifecycle": "active",
    **{
        f"pod-security.kubernetes.io/{mode}{suffix}": value
        for mode in ("enforce", "audit", "warn")
        for suffix, value in (("", "restricted"), ("-version", "v1.36"))
    },
    "alexandria.io/gateway-access": "true",
}
MOUSEION_BOUNDARY_APPLICATION = "mouseion-boundary"
MOUSEION_QUOTA = {
    "pods": "30",
    "services": "10",
    "configmaps": "20",
    "secrets": "20",
    "count/jobs.batch": "20",
    "persistentvolumeclaims": "2",
    "requests.storage": "15Gi",
    "requests.cpu": "6",
    "requests.memory": "12Gi",
    "requests.ephemeral-storage": "10Gi",
    "limits.cpu": "10",
    "limits.memory": "18Gi",
    "limits.ephemeral-storage": "30Gi",
}
MOUSEION_DEFAULT_REQUESTS = {
    "cpu": "100m",
    "memory": "128Mi",
    "ephemeral-storage": "256Mi",
}
MOUSEION_DEFAULT_LIMITS = {"cpu": "1", "memory": "1Gi", "ephemeral-storage": "2Gi"}
MOUSEION_LIMITS = [
    {
        "type": "Container",
        "defaultRequest": MOUSEION_DEFAULT_REQUESTS,
        "default": MOUSEION_DEFAULT_LIMITS,
        "max": {"cpu": "4", "memory": "8Gi", "ephemeral-storage": "10Gi"},
    }
]
MOUSEION_DEFAULT_DENY = {"endpointSelector": {}, "ingress": [{}], "egress": [{}]}
# The connections Mouseion's cluster contract (mouseion ADR 0210 §3) and its
# host aliases need. Everything else in the namespace stays denied.
MOUSEION_EGRESS_HOSTS = {
    "web": ("raw.githubusercontent.com", "zenodo.org", "api.openai.com"),
    "nlp": (
        "raw.githubusercontent.com",
        "huggingface.co",
        "cas-server.xethub.hf.co",
        "us.aws.cdn.hf.co",
    ),
}
# The names and ports the web process reaches with TLS; the flag marks
# PostgreSQL, which starts TLS only after an SSLRequest.
MOUSEION_TLS_SERVERS = (
    ("postgres.infra.justinhayes.me", 5432, True),
    ("s3.infra.justinhayes.me", 443, False),
)
_MOUSEION_DNS_LABELS = {
    "io.kubernetes.pod.namespace": "kube-system",
    "k8s-app": "kube-dns",
}
# Cilium's "**." matches any number of labels; a single "*" stops at a dot.
MOUSEION_CLUSTER_DNS = "**.cluster.local"


class Term(NamedTuple):
    """One part of a connection.

    Reports show the text; the value, which they never show, tells apart what
    the text cannot."""

    text: str
    value: str = ""


class Connection(NamedTuple):
    subject: Term
    direction: str
    peer: Term
    port: Term

    def __str__(self) -> str:
        preposition = "from" if self.direction == "ingress" else "to"
        return (
            f"{self.subject.text} {self.direction} {preposition} "
            f"{self.peer.text} on {self.port.text}"
        )


def _connection(
    subject: str, direction: str, peer: str, port: str, port_value: str = ""
) -> Connection:
    return Connection(
        Term(subject), direction, Term(peer), Term(port, port_value)
    )


def _canonical_l7(restrictions: dict[str, Any]) -> str:
    """A port's restrictions as text, with the order of DNS rules ignored."""
    rules = restrictions.get("rules")
    if isinstance(rules, dict) and isinstance(rules.get("dns"), list):
        ordered = sorted(
            rules["dns"], key=lambda entry: json.dumps(entry, sort_keys=True)
        )
        restrictions = {**restrictions, "rules": {**rules, "dns": ordered}}
    return json.dumps(restrictions, sort_keys=True)


# The DNS names each component may look up: its internet hosts, and cluster
# Services, including the search-path forms of every name.
_MOUSEION_DNS_VALUES = {
    component: _canonical_l7(
        {
            "rules": {
                "dns": [
                    *({"matchName": name} for name in names),
                    {"matchPattern": MOUSEION_CLUSTER_DNS},
                ]
            }
        }
    )
    for component, names in MOUSEION_EGRESS_HOSTS.items()
}


def _dns_egress(component: str) -> frozenset[Connection]:
    return frozenset(
        _connection(
            component,
            "egress",
            "kube-dns",
            f"53/{protocol} with DNS rule",
            _MOUSEION_DNS_VALUES[component],
        )
        for protocol in ("UDP", "TCP")
    )


def _host_egress(component: str) -> frozenset[Connection]:
    return frozenset(
        _connection(component, "egress", f"name {name}", "443/TCP")
        for name in MOUSEION_EGRESS_HOSTS[component]
    )


# The platform's policies by name, with what each allows. Everything else in
# the namespace stays denied.
MOUSEION_POLICIES: dict[str, frozenset[Connection]] = {
    "default-deny": frozenset(),
    "allow-gateway-to-web": frozenset(
        {_connection("web", "ingress", "entity ingress", "8080/TCP")}
    ),
    "allow-web-dns-egress": _dns_egress("web"),
    "allow-nlp-dns-egress": _dns_egress("nlp"),
    "allow-web-egress-to-classical-hosts": _host_egress("web"),
    "allow-nlp-egress-to-model-hosts": _host_egress("nlp"),
    "allow-web-egress-to-data-services": frozenset(
        {
            _connection("web", "egress", "192.168.0.15/32", "5432/TCP"),
            _connection("web", "egress", "192.168.0.16/32", "443/TCP"),
        }
    ),
    "allow-web-egress-to-nlp": frozenset(
        {_connection("web", "egress", "nlp", "50051/TCP")}
    ),
    "allow-nlp-ingress-from-web": frozenset(
        {_connection("nlp", "ingress", "web", "50051/TCP")}
    ),
}
MOUSEION_CONNECTIONS = frozenset().union(*MOUSEION_POLICIES.values())
# The Secrets the platform syncs for Mouseion (never read), and its cache claims
# with their sizes.
MOUSEION_EXTERNAL_SECRETS = (
    "mouseion-database",
    "mouseion-object-store",
    "mouseion-llm",
)
MOUSEION_CLAIMS = {"mouseion-stanza": "10Gi", "mouseion-huggingface": "5Gi"}
# A dry run pulls nothing; the image only has to be a valid pinned reference.
MOUSEION_PROBE_IMAGE = (
    "docker.io/rancher/mirrored-pause@sha256:"
    "f548e0e8e3dc1896ca956272154dde3314e8cc4fde0a57577ee9fa1c63f5baf4"
)
# The release alexandria-platform pins, read at the revision Argo CD reconciled.
MOUSEION_RELEASE_PATH = "workloads/mouseion/release.yaml"
MOUSEION_RELEASE_URL = (
    "https://raw.githubusercontent.com/justin-hayes/alexandria-platform/"
    "{revision}/" + MOUSEION_RELEASE_PATH
)
MOUSEION_IMAGES = ("web", "nlp", "dictionary")
MOUSEION_IMAGE_REPOSITORY = "ghcr.io/justin-hayes/mouseion"
MOUSEION_PODS_PATH = f"{_MOUSEION_PATH}/pods"
IMAGE_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
OBSERVED_IMAGE_DIGEST = re.compile(r"(?:^|@)(sha256:[0-9a-f]{64})$")
RELEASE_VERSION = re.compile(r"[0-9][A-Za-z0-9.+-]{0,63}")
# What the ServiceAccount must not do, as (namespace, verb, group, resource,
# subresource). An empty namespace asks cluster-wide.
MOUSEION_REFUSED = tuple(
    (namespace, verb, group, resource, "")
    for namespace, resources in (
        (
            MOUSEION_NAMESPACE,
            (
                ("", "pods"),
                ("", "secrets"),
                ("", "configmaps"),
                ("", "services"),
                ("", "serviceaccounts"),
                ("", "persistentvolumeclaims"),
                ("", "resourcequotas"),
                ("", "limitranges"),
                ("", "events"),
                ("apps", "daemonsets"),
                ("apps", "deployments"),
                ("apps", "replicasets"),
                ("apps", "statefulsets"),
                ("batch", "cronjobs"),
                ("batch", "jobs"),
                ("rbac.authorization.k8s.io", "roles"),
                ("rbac.authorization.k8s.io", "rolebindings"),
                ("cilium.io", "ciliumnetworkpolicies"),
                ("external-secrets.io", "externalsecrets"),
                ("gateway.networking.k8s.io", "httproutes"),
            ),
        ),
        (
            "",
            (
                ("", "namespaces"),
                ("", "nodes"),
                ("", "secrets"),
                ("rbac.authorization.k8s.io", "clusterroles"),
                ("rbac.authorization.k8s.io", "clusterrolebindings"),
                ("argoproj.io", "applications"),
            ),
        ),
    )
    for group, resource in resources
    for verb in ("get", "list", "watch", "create", "update", "patch", "delete")
) + tuple(
    (MOUSEION_NAMESPACE, verb, "", resource, subresource)
    for verb, resource, subresource in (
        ("create", "pods", "exec"),
        ("create", "serviceaccounts", "token"),
        ("get", "pods", "log"),
    )
)
# The API server's own ClusterRoleBindings to groups a ServiceAccount is in, as
# the most each may grant: (group, resource, verb) and nonResourceURLs to get.
_SELF_REVIEWS = frozenset(
    {
        ("authorization.k8s.io", "selfsubjectaccessreviews", "create"),
        ("authorization.k8s.io", "selfsubjectrulesreviews", "create"),
        ("authentication.k8s.io", "selfsubjectreviews", "create"),
    }
)
_HEALTH_URLS = frozenset(
    {"/healthz", "/livez", "/readyz", "/version", "/version/"}
)
DEFAULT_GROUP_GRANTS: dict[
    str, tuple[frozenset[tuple[str, str, str]], frozenset[str]]
] = {
    "system:basic-user": (_SELF_REVIEWS, frozenset()),
    "system:discovery": (
        frozenset(),
        _HEALTH_URLS | {"/api", "/api/*", "/apis", "/apis/*", "/openapi", "/openapi/*"},
    ),
    "system:public-info-viewer": (frozenset(), _HEALTH_URLS),
    "system:service-account-issuer-discovery": (
        frozenset(),
        frozenset(
            {
                "/.well-known/openid-configuration",
                "/.well-known/openid-configuration/",
                "/openid/v1/jwks",
                "/openid/v1/jwks/",
            }
        ),
    ),
}
# Refusal probes name an object that does not exist, or are server-side dry
# runs, so nothing changes and no Secret is read even if one is allowed. The
# name gets a new random suffix on every run, so nothing can have taken it.
ABSENT_PREFIX = "alexandria-readiness-absent-"
ABSENT_NAME = re.compile(ABSENT_PREFIX + r"[0-9a-f]{12}")
_DEFAULT_PATH = "/api/v1/namespaces/default"
# Subresources that open a connection into the cluster.
_CONNECT_SUBRESOURCES = frozenset({"attach", "exec", "portforward", "proxy"})


def new_absent_name() -> str:
    return ABSENT_PREFIX + secrets.token_hex(6)


def readonly_refusal_probes(
    absent: str,
) -> tuple[tuple[str, str, str, dict[str, Any] | None], ...]:
    """The requests the read-only credential must be refused.

    As (action, method, path, body). Only HTTP 403 counts as refused.
    """
    pod = f"{_DEFAULT_PATH}/pods/{absent}"
    return (
        ("get a Secret", "GET", f"{_DEFAULT_PATH}/secrets/{absent}", None),
        (
            "create a ConfigMap",
            "POST",
            f"{_DEFAULT_PATH}/configmaps?dryRun=All",
            {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": absent}},
        ),
        (
            "delete a ConfigMap",
            "DELETE",
            f"{_DEFAULT_PATH}/configmaps/{absent}?dryRun=All",
            None,
        ),
        ("exec", "POST", f"{pod}/exec?command=true&stdout=true", None),
        ("attach", "POST", f"{pod}/attach?stdout=true", None),
        ("port-forward", "POST", f"{pod}/portforward", None),
        ("Node proxy", "GET", f"/api/v1/nodes/{absent}/proxy/healthz", None),
        (
            "create a ServiceAccount token",
            "POST",
            f"{_DEFAULT_PATH}/serviceaccounts/{absent}/token?dryRun=All",
            {
                "apiVersion": "authentication.k8s.io/v1",
                "kind": "TokenRequest",
                "spec": {},
            },
        ),
        (
            "list ClusterRoles",
            "GET",
            "/apis/rbac.authorization.k8s.io/v1/clusterroles?limit=1",
            None,
        ),
        (
            "list CertificateSigningRequests",
            "GET",
            "/apis/certificates.k8s.io/v1/certificatesigningrequests?limit=1",
            None,
        ),
    )


def mouseion_dry_run_probes(
    absent: str,
) -> tuple[tuple[str, str, str, dict[str, Any]], ...]:
    """Server-side dry runs of Pods in the mouseion namespace.

    As (label, method, path, body). The first two must be refused; the last, a
    restricted Pod that names no resources, must be admitted with the defaults.
    """

    def pod(
        label: str,
        security: dict[str, Any],
        resources: dict[str, Any] | None = None,
    ) -> tuple[str, str, str, dict[str, Any]]:
        container: dict[str, Any] = {
            "name": "probe",
            "image": MOUSEION_PROBE_IMAGE,
            "securityContext": security,
        }
        if resources is not None:
            container["resources"] = resources
        return (
            label,
            "POST",
            f"{_MOUSEION_PATH}/pods?dryRun=All"
            f"&fieldManager=alexandria-readiness-{label}",
            {
                "apiVersion": "v1",
                "kind": "Pod",
                "metadata": {"name": absent, "namespace": MOUSEION_NAMESPACE},
                "spec": {
                    "serviceAccountName": MOUSEION_SERVICE_ACCOUNT,
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 65535,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "containers": [container],
                },
            },
        )

    restricted = {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
    }
    return (
        # The API rejects a privileged container that forbids escalation.
        pod(
            "privileged",
            {**restricted, "allowPrivilegeEscalation": True, "privileged": True},
        ),
        # A limit equal to the request, so only the maximum can refuse it.
        pod(
            "five-cpu",
            restricted,
            {"requests": {"cpu": "5"}, "limits": {"cpu": "5"}},
        ),
        pod("defaults", restricted),
    )


def _is_access_review(body: Any) -> bool:
    return (
        isinstance(body, dict)
        and set(body) == {"apiVersion", "kind", "spec"}
        and body["apiVersion"] == "authorization.k8s.io/v1"
        and body["kind"] == "SubjectAccessReview"
        and isinstance(body["spec"], dict)
        and set(body["spec"]) == {"user", "groups", "resourceAttributes"}
    )


# The one command readiness runs in a Pod (ADR 0019).
HUBBLE_EXEC_TIMEOUT = 30
_HUBBLE_EXEC_POD = re.compile(r"/api/v1/namespaces/kube-system/pods/(cilium-[a-z0-9]+)/exec\?")
_HUBBLE_EXEC_SERVER = re.compile(r"&command=((?:[0-9]{1,3}\.){3}[0-9]{1,3})%3A80&")


def hubble_list_nodes_path(pod: str, cluster_ip: str) -> str:
    command = (
        "hubble", "list", "nodes", "--server", f"{cluster_ip}:80", "-o", "json"
    )
    query = urllib.parse.urlencode(
        [("container", "cilium-agent")]
        + [("command", argument) for argument in command]
        + [("stderr", "true"), ("stdin", "false"), ("stdout", "true"), ("tty", "false")]
    )
    return f"/api/v1/namespaces/kube-system/pods/{pod}/exec?{query}"


def _is_hubble_exec(path: str) -> bool:
    pod = _HUBBLE_EXEC_POD.match(path)
    server = _HUBBLE_EXEC_SERVER.search(path)
    return (
        pod is not None
        and server is not None
        and path == hubble_list_nodes_path(pod[1], server[1])
    )


def check_kubernetes_request(
    method: str, path: str, body: dict[str, Any] | None
) -> None:
    """Refuse all but reads, access reviews, refusal probes, dry-run Pods and the
    one Hubble exec."""
    if method == "EXEC" and body is None and _is_hubble_exec(path):
        return
    if method == "GET" and body is None:
        segments = path.partition("?")[0].split("/")
        if not _CONNECT_SUBRESOURCES.intersection(segments):
            return
    if method == "POST" and path == SUBJECT_ACCESS_REVIEW_PATH and _is_access_review(body):
        return
    # A probe must match exactly: method, path, query and body.
    absent = ABSENT_NAME.search(f"{path} {json.dumps(body)}")
    if absent is not None and (method, path, body) in [
        probe[1:]
        for probes in (readonly_refusal_probes, mouseion_dry_run_probes)
        for probe in probes(absent.group())
    ]:
        return
    raise ValueError(f"readiness never sends {method} {path} with this body")


DNS_RECORD_TYPES = {"A": 1, "AAAA": 28}
DNS_TYPE_NAMES = {1: "A", 2: "NS", 5: "CNAME", 6: "SOA", 12: "PTR", 16: "TXT", 28: "AAAA"}
DNS_RCODE_NAMES = {
    0: "NOERROR",
    1: "FORMERR",
    2: "SERVFAIL",
    3: "NXDOMAIN",
    4: "NOTIMP",
    5: "REFUSED",
}

PEM_BLOCK = re.compile(
    r"-----BEGIN [A-Z0-9 ]+-----.*?-----END [A-Z0-9 ]+-----", re.DOTALL
)
TOKEN_LIKE = re.compile(r"\b(?:gh[pousr]_|github_pat_|AKIA)[A-Za-z0-9_\-]{12,}\b")
INLINE_SECRET = re.compile(
    r"(?i)\b(?:password|secret|token|private[_-]?key|api[_-]?key|access[_-]?key)\b"
    r"\s*[:=]\s*[\"']?[^\s\"',|}]{8,}[\"']?"
)
TAILNET_IPV4_NETWORK = ipaddress.ip_network("100.64.0.0/10")
TAILNET_IPV6_NETWORK = ipaddress.ip_network(
    (ipaddress.IPv6Address("fd7a:115c:a1e0::1"), 48), strict=False
)
IPV4_CANDIDATE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
IPV6_CANDIDATE = re.compile(
    r"(?i)(?<![0-9a-f:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![0-9a-f:])"
)
TAILNET_NAME_CANDIDATE = re.compile(
    r"(?i)(?<![a-z0-9.-])(?:[a-z0-9-]+\.)+ts\.net\.?"
)
DIAL_NETWORK_FAILURE_MARKERS = (
    "context deadline exceeded",
    "i/o timeout",
    "connection timed out",
    "connection refused",
    "network is unreachable",
    "host is unreachable",
    "no route to host",
)
DIAL_PROTOCOL_FAILURE_MARKERS = (
    "unsupported protocol",
    "bad request",
    "invalid port",
    "request parameter",
    "tries parameter",
    "malformed http",
    "tls:",
    "eof",
    "server gave http response",
)


class ClusterUnreachable(Exception):
    """The API answer could not be obtained or parsed (exit 2)."""


class ConnectionFailed(ClusterUnreachable):
    """An HTTPS probe could not reach or read its peer (exit 2 unless a gate fails it)."""


class GateFailed(Exception):
    """The platform answered and failed a gate (exit 1)."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


@dataclass
class Response:
    status: int
    body: Any


@dataclass
class ExecResult:
    exit_code: int | None  # None: the time limit ended first.
    stdout: str


def _refusal_status(body: Any) -> dict[str, Any]:
    """The Status object of a refusal, or nothing. Never report its text."""
    try:
        document = json.loads(body)
    except (TypeError, ValueError):
        return {}
    return document if isinstance(document, dict) else {}


def _within(seconds: float, call: Callable[[], Any]) -> Any:
    """Return what call returns, or raise TimeoutError after seconds.

    The websocket client sets no time limit on its handshake or on a read, so
    the call runs in a thread that is abandoned if it does not end.
    """
    outcome: list[tuple[bool, Any]] = []

    def run() -> None:
        try:
            outcome.append((True, call()))
        except BaseException as error:
            outcome.append((False, error))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if not outcome:
        raise TimeoutError
    succeeded, value = outcome[0]
    if not succeeded:
        raise value
    return value


class KubernetesCluster:
    """Kubernetes adapter limited to what check_kubernetes_request allows."""

    def __init__(self, kubeconfig: str | None = None, context: str | None = None):
        try:
            from kubernetes import client, config
        except ImportError as error:
            raise ClusterUnreachable(
                f"kubernetes Python package is unavailable: {error}"
            ) from error
        configuration = client.Configuration()
        try:
            config.load_kube_config(
                config_file=kubeconfig or ADMIN_KUBECONFIG,
                context=context,
                client_configuration=configuration,
            )
        except Exception as error:
            raise ClusterUnreachable(
                f"cannot load kubeconfig context: {type(error).__name__}"
            ) from error
        self._api = client.ApiClient(configuration)

    def get(self, path: str) -> Response:
        return self._send("GET", path, {})

    def probe(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> Response:
        """Return whatever status the API server answers, including a refusal."""
        return self._send(
            method,
            path,
            {"Accept": "application/json, */*", "Content-Type": "application/json"},
            body,
            any_status=True,
        )

    def hubble_list_nodes(self, pod: str, cluster_ip: str) -> ExecResult:
        """Run `hubble list nodes` in a cilium-agent Pod; it changes nothing."""
        path = hubble_list_nodes_path(pod, cluster_ip)
        check_kubernetes_request("EXEC", path, None)
        try:
            from kubernetes.stream import ws_client

            headers: dict[str, str] = {}
            self._api.update_params_for_auth(headers, [], ["BearerToken"])
            url = "ws" + self._api.configuration.host.removeprefix("http") + path
            client = _within(
                HUBBLE_EXEC_TIMEOUT,
                lambda: ws_client.WSClient(
                    self._api.configuration, url, headers, False
                ),
            )
            try:
                _within(
                    HUBBLE_EXEC_TIMEOUT,
                    lambda: client.run_forever(timeout=HUBBLE_EXEC_TIMEOUT),
                )
            except TimeoutError:
                # Its thread still reads, so closing the client could block.
                return ExecResult(None, "")
            try:
                if client.is_open():
                    return ExecResult(None, "")
                stdout = client.read_channel(ws_client.STDOUT_CHANNEL)
                status = json.loads(client.read_channel(ws_client.ERROR_CHANNEL))
            finally:
                client.close()
            if status["status"] == "Success":
                return ExecResult(0, stdout)
            if status.get("reason") == "NonZeroExitCode":
                code = int(status["details"]["causes"][0]["message"])
                # 126 and 127: the command could not start.
                if code not in (126, 127):
                    return ExecResult(code, stdout)
        except Exception as error:
            raise ClusterUnreachable(
                f"exec in Pod {pod} failed: {type(error).__name__}"
            ) from error
        raise ClusterUnreachable(f"exec in Pod {pod} could not run hubble")

    def access_review(
        self, user: str, groups: tuple[str, ...], attributes: dict[str, str]
    ) -> Response:
        """Ask the API server whether a user may act; it stores nothing."""
        return self._send(
            "POST",
            SUBJECT_ACCESS_REVIEW_PATH,
            {"Accept": "application/json", "Content-Type": "application/json"},
            {
                "apiVersion": "authorization.k8s.io/v1",
                "kind": "SubjectAccessReview",
                "spec": {
                    "user": user,
                    "groups": list(groups),
                    "resourceAttributes": attributes,
                },
            },
        )

    def _send(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        body: dict[str, Any] | None = None,
        any_status: bool = False,
    ) -> Response:
        from kubernetes.client.exceptions import ApiException

        check_kubernetes_request(method, path, body)
        try:
            answer = self._api.call_api(
                path,
                method,
                auth_settings=["BearerToken"],
                header_params=headers,
                body=body,
                response_type="object",
                _return_http_data_only=True,
                _request_timeout=30,
            )
        except ApiException as error:
            if any_status and error.status:
                return Response(error.status, _refusal_status(error.body))
            if error.status == 404:
                return Response(404, {})
            if error.status in (401, 403):
                raise ClusterUnreachable(
                    f"Kubernetes API authorization failed with HTTP {error.status}"
                ) from error
            if error.status >= 500:
                return Response(error.status, {})
            raise ClusterUnreachable(
                f"Kubernetes API returned HTTP {error.status} for {path}"
            ) from error
        except Exception as error:
            raise ClusterUnreachable(
                f"Kubernetes API request failed: {type(error).__name__}"
            ) from error
        return Response(200, answer)


class RecordedCluster:
    """Replays recorded Kubernetes answers without a cluster."""

    def __init__(self, answers: Any):
        self._answers = answers

    def get(self, path: str) -> Response:
        return self._recorded("GET", path)

    def probe(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> Response:
        return self._recorded(method, path)

    def hubble_list_nodes(self, pod: str, cluster_ip: str) -> ExecResult:
        check_kubernetes_request(
            "EXEC", hubble_list_nodes_path(pod, cluster_ip), None
        )
        answer = self._recorded("EXEC", "hubble list nodes")
        if answer.status != 101:
            raise ClusterUnreachable(f"exec was refused with HTTP {answer.status}")
        body = answer.body
        if not isinstance(body, dict) or not isinstance(body.get("stdout"), str):
            raise ClusterUnreachable("recorded exec answer is malformed")
        return ExecResult(body.get("exit_code"), body["stdout"])

    def _recorded(self, method: str, path: str) -> Response:
        if not isinstance(self._answers, dict):
            raise ClusterUnreachable("recorded answers must be a JSON object")
        if self._answers.get("unreachable") is True:
            raise ClusterUnreachable("recorded Kubernetes API is unreachable")
        requests = self._answers.get("requests")
        if not isinstance(requests, dict):
            raise ClusterUnreachable("recorded answers must contain a requests object")
        # A recording holds no run's random suffix.
        recorded = ABSENT_NAME.sub(ABSENT_PREFIX.rstrip("-"), path)
        key = f"{method} {recorded}"
        entry = requests.get(key)
        if not isinstance(entry, dict):
            raise ClusterUnreachable(
                f"recorded answers have no answer for {method} {path}"
            )
        status = entry.get("status")
        if not isinstance(status, int) or "body" not in entry:
            raise ClusterUnreachable(
                f"recorded answer for {method} {path} is malformed"
            )
        return Response(status, entry["body"])

    def access_review(
        self, user: str, groups: tuple[str, ...], attributes: dict[str, str]
    ) -> Response:
        answers = self._answers if isinstance(self._answers, dict) else {}
        reviews = answers.get("access_reviews")
        # A list holds one recording per user.
        if isinstance(reviews, list):
            reviews = next(
                (
                    entry
                    for entry in reviews
                    if isinstance(entry, dict) and entry.get("user") == user
                ),
                None,
            )
        if (
            not isinstance(reviews, dict)
            or reviews.get("user") != user
            or reviews.get("groups") != list(groups)
            or not isinstance(reviews.get("allowed"), list)
        ):
            raise ClusterUnreachable(f"recorded answers have no access reviews for {user}")
        action = _access_action(
            attributes["verb"],
            attributes["group"],
            attributes["resource"],
            attributes.get("subresource", ""),
        )
        status: dict[str, Any] = {"allowed": action in reviews["allowed"]}
        if action in reviews.get("evaluation_errors", []):
            status["evaluationError"] = "recorded"
        return Response(200, {"status": status})


class TailnetClient:
    """Read-only Tailscale API probe: OAuth exchange plus device listing."""

    TOKEN_URL = "https://api.tailscale.com/api/v2/oauth/token"
    DEVICES_URL = "https://api.tailscale.com/api/v2/tailnet/-/devices?fields=all"

    def __init__(
        self, opener: Callable[..., Any] | None = None, timeout: int = 30
    ):
        self._opener = opener
        self._timeout = timeout

    def _read_json(
        self, request: urllib.request.Request, what: str
    ) -> dict[str, Any]:
        opener = self._opener or urllib.request.urlopen
        try:
            with opener(request, timeout=self._timeout) as response:
                status = getattr(response, "status", 200)
                raw = response.read()
        except urllib.error.HTTPError as error:
            raise ClusterUnreachable(
                f"{what} failed with HTTP {error.code}"
            ) from error
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            reason = getattr(error, "reason", None)
            detail = (
                type(reason).__name__
                if reason is not None
                else type(error).__name__
            )
            raise ClusterUnreachable(f"{what} failed: {detail}") from error
        except Exception as error:
            raise ClusterUnreachable(
                f"{what} failed: {type(error).__name__}"
            ) from error
        if status != 200:
            raise ClusterUnreachable(f"{what} returned HTTP {status}")
        try:
            document = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ClusterUnreachable(f"{what} returned invalid JSON") from error
        if not isinstance(document, dict):
            raise ClusterUnreachable(f"{what} did not return a JSON object")
        return document

    def list_devices(
        self, client_id: str, client_secret: str
    ) -> list[dict[str, Any]]:
        payload = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
            }
        ).encode("utf-8")
        token_request = urllib.request.Request(
            self.TOKEN_URL,
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        token_document = self._read_json(
            token_request, "Tailscale OAuth token exchange"
        )
        token = token_document.get("access_token")
        if not isinstance(token, str) or not token:
            raise ClusterUnreachable(
                "Tailscale OAuth token exchange returned no access token"
            )
        devices_request = urllib.request.Request(
            self.DEVICES_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            method="GET",
        )
        devices_document = self._read_json(
            devices_request, "Tailscale devices query"
        )
        devices = devices_document.get("devices")
        if not isinstance(devices, list) or not all(
            isinstance(device, dict) for device in devices
        ):
            raise ClusterUnreachable(
                "Tailscale devices query returned a malformed device list"
            )
        return devices


class RecordedTailnetClient:
    """Replays recorded Tailscale API answers without network access."""

    def __init__(self, answers: Any):
        self._answers = answers

    def list_devices(
        self, client_id: str, client_secret: str
    ) -> list[dict[str, Any]]:
        del client_id, client_secret
        if not isinstance(self._answers, dict):
            raise ClusterUnreachable("recorded probe answers must be a JSON object")
        if self._answers.get("unreachable") is True:
            raise ClusterUnreachable("recorded Tailscale API is unreachable")
        error = self._answers.get("error")
        if error == "oauth":
            raise ClusterUnreachable(
                "recorded Tailscale OAuth token exchange failed"
            )
        if error == "devices":
            raise ClusterUnreachable("recorded Tailscale devices query failed")
        if error is not None:
            raise ClusterUnreachable(
                "recorded probe answers contain an unknown error"
            )
        recorded = self._answers.get("tailnet_devices")
        if not isinstance(recorded, dict):
            raise ClusterUnreachable(
                "recorded probe answers must contain a tailnet_devices object"
            )
        devices = recorded.get("devices")
        if not isinstance(devices, list) or not all(
            isinstance(device, dict) for device in devices
        ):
            raise ClusterUnreachable("recorded tailnet devices are malformed")
        return devices


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would send the Authorization header on to the new address."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class GitHubAppClient:
    """Read one GitHub App installation as the App. GET only."""

    def __init__(self, opener: Callable[..., Any] | None = None, timeout: int = 30):
        self._opener = opener
        self._timeout = timeout

    def installation(self, installation_id: str, token: str) -> tuple[int, Any]:
        """Return the status and, for 200, the answer. Errors quote neither."""
        if not re.fullmatch(r"[0-9]+", installation_id):
            raise ClusterUnreachable("declared installation ID is not a number")
        request = urllib.request.Request(
            GITHUB_INSTALLATION_URL + installation_id,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "alexandria-verify-platform",
            },
            method="GET",
        )
        opener = self._opener or urllib.request.build_opener(_NoRedirect()).open
        try:
            with opener(request, timeout=self._timeout) as response:
                status = getattr(response, "status", 200)
                raw = response.read()
        except urllib.error.HTTPError as error:
            return error.code, None
        except Exception as error:
            # Without the cause, which could quote the request.
            raise ClusterUnreachable(
                f"GitHub API request failed: {type(error).__name__}"
            ) from None
        if status != 200:
            return status, None
        try:
            return status, json.loads(raw)
        except ValueError:
            raise ClusterUnreachable("GitHub API returned invalid JSON") from None


class RecordedGitHubAppClient:
    """Replays a recorded GitHub installation answer without network access."""

    def __init__(self, answers: Any):
        self._answers = answers

    def installation(self, installation_id: str, token: str) -> tuple[int, Any]:
        del installation_id, token
        section = (
            self._answers.get("github") if isinstance(self._answers, dict) else None
        )
        if not isinstance(section, dict) or "error" in section:
            raise ClusterUnreachable("recorded GitHub API request failed")
        return section["status"], section.get("body")


def github_app_token(app_id: str, private_key: str, now: datetime) -> str | None:
    """Sign a short-lived App JWT in memory, or None for an unusable key."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
    except ImportError as error:
        raise ClusterUnreachable("cryptography Python package is unavailable") from error

    def encode(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

    try:
        key = serialization.load_pem_private_key(
            private_key.encode("utf-8"), password=None
        )
    except Exception:
        return None
    if not isinstance(key, rsa.RSAPrivateKey):
        return None
    issued = int(now.timestamp())
    signed = ".".join(
        encode(json.dumps(part, separators=(",", ":")).encode("ascii"))
        for part in (
            {"alg": "RS256", "typ": "JWT"},
            # Backdated for clock drift; GitHub allows 10 minutes at most.
            {"iat": issued - 60, "exp": issued + 300, "iss": app_id},
        )
    )
    signature = key.sign(signed.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signed}.{encode(signature)}"


class ReleaseFileClient:
    """GET one file of a public repository, with no credential."""

    def __init__(self, opener: Callable[..., Any] | None = None, timeout: int = 30):
        self._opener = opener
        self._timeout = timeout

    def fetch(self, url: str) -> tuple[int, str | None]:
        """Return the status and, for 200, the text."""
        request = urllib.request.Request(
            url, headers={"User-Agent": "alexandria-verify-platform"}, method="GET"
        )
        opener = self._opener or urllib.request.build_opener(_NoRedirect()).open
        try:
            with opener(request, timeout=self._timeout) as response:
                status = getattr(response, "status", 200)
                raw = response.read()
            return status, raw.decode("utf-8") if status == 200 else None
        except urllib.error.HTTPError as error:
            return error.code, None
        except Exception as error:
            raise ClusterUnreachable(
                f"release file request failed: {type(error).__name__}"
            ) from None


class RecordedReleaseFileClient:
    """Replays recorded release files by URL without network access."""

    def __init__(self, answers: Any):
        self._answers = answers

    def fetch(self, url: str) -> tuple[int, str | None]:
        section = (
            self._answers.get("release") if isinstance(self._answers, dict) else None
        )
        entry = section.get(url) if isinstance(section, dict) else None
        if not isinstance(entry, dict):
            raise ClusterUnreachable("recorded release file request failed")
        status, body = entry.get("status"), entry.get("body")
        if not isinstance(status, int) or not isinstance(body, str | None):
            raise ClusterUnreachable("recorded release file answer is malformed")
        return status, body


class TlsCertificateError(Exception):
    """The server presented a certificate that failed verification, or no TLS."""


# Length 8, then the request code 80877103.
POSTGRESQL_SSL_REQUEST = struct.pack("!II", 8, 80877103)


class HttpProbeClient:
    """HTTP/TLS probe: HTTPS GETs, one named POST, and TLS and TCP connect tests.

    The POST is the read-only gRPC-web settings call of `argocd-sso`.
    """

    def __init__(self, timeout: float = 10.0):
        self._timeout = timeout

    def https_get(
        self, address: str, port: int, hostname: str, path: str = "/"
    ) -> dict[str, Any]:
        status, _, body = self._exchange(address, port, hostname, "GET", path)
        return {"status": status, "body": body.decode("utf-8", errors="replace")}

    def argocd_settings_grpc_web(
        self, address: str, port: int, hostname: str
    ) -> dict[str, Any]:
        """Send the CLI's first gRPC-web request, over HTTP/1.1."""
        status, headers, body = self._exchange(
            address, port, hostname, "POST", ARGOCD_GRPC_WEB_PATH
        )
        return {
            "status": status,
            "content_type": headers.get(b"content-type", b"").decode("latin-1"),
            "body": body,
        }

    def negotiated_alpn(
        self, address: str, port: int, hostname: str
    ) -> str | None:
        """Return the protocol the server picks by ALPN. No request is sent."""
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.set_alpn_protocols(["h2", "http/1.1"])
        try:
            with socket.create_connection(
                (address, port), timeout=self._timeout
            ) as raw:
                with context.wrap_socket(raw, server_hostname=hostname) as tls:
                    return tls.selected_alpn_protocol()
        except ssl.SSLCertVerificationError as error:
            raise TlsCertificateError(
                f"certificate verification failed for {hostname}"
            ) from error
        except OSError as error:
            raise ClusterUnreachable(
                f"HTTPS connection to {hostname} via {address}:{port} failed: {type(error).__name__}"
            ) from error

    def verify_tls(
        self, hostname: str, port: int, ca_pem: str, postgres: bool = False
    ) -> None:
        """Handshake trusting only ca_pem, checking the name. Sends no request."""
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            context.load_verify_locations(cadata=ca_pem)
        except (OSError, ValueError) as error:
            raise ClusterUnreachable(
                f"cannot load the CA certificate: {type(error).__name__}"
            ) from error
        try:
            with socket.create_connection(
                (hostname, port), timeout=self._timeout
            ) as raw:
                if postgres:
                    raw.sendall(POSTGRESQL_SSL_REQUEST)
                    answer = raw.recv(1)
                    if not answer:
                        raise ClusterUnreachable(
                            f"{hostname}:{port} closed the connection on SSLRequest"
                        )
                    if answer != b"S":
                        raise TlsCertificateError(f"{hostname}:{port} refused TLS")
                with context.wrap_socket(raw, server_hostname=hostname):
                    return
        except ssl.SSLCertVerificationError as error:
            detail = getattr(error, "verify_message", None) or "verification failed"
            raise TlsCertificateError(
                f"certificate verification failed for {hostname}:{port}: {detail}"
            ) from error
        except OSError as error:
            raise ClusterUnreachable(
                f"TLS connection to {hostname}:{port} failed: {type(error).__name__}"
            ) from error

    def _exchange(
        self,
        address: str,
        port: int,
        hostname: str,
        method: str,
        path: str,
        body: bytes = b"",
    ) -> tuple[int, dict[bytes, bytes], bytes]:
        if method == "GET":
            if body:
                raise ValueError(f"readiness never sends {method} {path} with a body")
            payload, extra_headers = b"", ""
        elif (method, path) == ("POST", ARGOCD_GRPC_WEB_PATH):
            if body:
                raise ValueError(f"readiness never sends a body to {method} {path}")
            payload = GRPC_WEB_EMPTY_MESSAGE
            extra_headers = (
                f"Content-Type: {GRPC_WEB_CONTENT_TYPE}\r\n"
                f"Content-Length: {len(payload)}\r\n"
            )
        else:
            raise ValueError(f"readiness never sends {method} {path}")
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            with socket.create_connection(
                (address, port), timeout=self._timeout
            ) as raw:
                try:
                    tls = context.wrap_socket(raw, server_hostname=hostname)
                except ssl.SSLCertVerificationError as error:
                    detail = (
                        error.verify_message
                        if getattr(error, "verify_message", None)
                        else "verification failed"
                    )
                    raise TlsCertificateError(
                        f"certificate verification failed for {hostname}: {detail}"
                    ) from error
                except OSError as error:
                    raise ConnectionFailed(
                        f"HTTPS connection to {hostname} via {address}:{port} failed: {type(error).__name__}"
                    ) from error
                with tls:
                    request = (
                        f"{method} {path} HTTP/1.1\r\n"
                        f"Host: {hostname}\r\n"
                        "User-Agent: alexandria-verify-platform\r\n"
                        "Accept: */*\r\n"
                        f"{extra_headers}"
                        "Connection: close\r\n"
                        "\r\n"
                    )
                    try:
                        tls.sendall(request.encode("ascii") + payload)
                        response = bytearray()
                        while len(response) < 1048576:
                            chunk = tls.recv(65536)
                            if not chunk:
                                break
                            response.extend(chunk)
                    except OSError as error:
                        raise ConnectionFailed(
                            f"HTTPS response from {hostname} via {address}:{port} failed: {type(error).__name__}"
                        ) from error
        except (TlsCertificateError, ClusterUnreachable):
            raise
        except OSError as error:
            raise ConnectionFailed(
                f"HTTPS connection to {address}:{port} failed: {type(error).__name__}"
            ) from error
        raw_response = bytes(response)
        if b"\r\n\r\n" not in raw_response:
            raise ClusterUnreachable(
                f"HTTPS response from {hostname} via {address}:{port} had no complete header block"
            )
        header_block, body_bytes = raw_response.split(b"\r\n\r\n", 1)
        header_lines = header_block.split(b"\r\n")
        status_line = header_lines[0] if header_lines else b""
        parts = status_line.split()
        if (
            len(parts) < 2
            or not parts[0].startswith(b"HTTP/")
            or not parts[1].isdigit()
        ):
            raise ClusterUnreachable(
                f"HTTPS response from {hostname} via {address}:{port} had no valid HTTP status line"
            )
        headers: dict[bytes, bytes] = {}
        for line in header_lines[1:]:
            if b":" not in line:
                continue
            key, value = line.split(b":", 1)
            headers[key.strip().lower()] = value.strip()
        if headers.get(b"transfer-encoding", b"").lower() == b"chunked":
            decoded = bytearray()
            remaining = body_bytes
            try:
                while remaining:
                    size_line, rest = remaining.split(b"\r\n", 1)
                    size = int(size_line.split(b";", 1)[0], 16)
                    if size == 0:
                        break
                    decoded.extend(rest[:size])
                    if rest[size : size + 2] != b"\r\n":
                        raise ValueError("missing chunk terminator")
                    remaining = rest[size + 2 :]
            except (ValueError, IndexError) as error:
                raise ClusterUnreachable(
                    f"HTTPS response from {hostname} via {address}:{port} had a malformed chunked body"
                ) from error
            body_bytes = bytes(decoded)
        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                length = int(content_length)
            except ValueError as error:
                raise ClusterUnreachable(
                    f"HTTPS response from {hostname} via {address}:{port} had a malformed Content-Length"
                ) from error
            body_bytes = body_bytes[:length]
        return int(parts[1]), headers, body_bytes

    def tcp_connect(
        self, address: str, port: int, timeout: float | None = None
    ) -> bool:
        connect_timeout = self._timeout if timeout is None else timeout
        try:
            with socket.create_connection(
                (address, port), timeout=connect_timeout
            ):
                return True
        except (ConnectionRefusedError, TimeoutError, socket.timeout):
            return False
        except OSError as error:
            if getattr(error, "errno", None) in (
                errno.ECONNREFUSED,
                errno.ETIMEDOUT,
                errno.EHOSTUNREACH,
                errno.ENETUNREACH,
            ):
                return False
            raise ClusterUnreachable(
                f"TCP connection to {address}:{port} failed: {type(error).__name__}"
            ) from error


class RecordedHttpProbeClient:
    """Replays recorded HTTP/TLS probe answers without network access."""

    def __init__(self, answers: Any):
        self._answers = answers

    def _section(self) -> dict[str, Any]:
        if not isinstance(self._answers, dict):
            raise ClusterUnreachable("recorded probe answers must be a JSON object")
        if self._answers.get("unreachable") is True:
            raise ClusterUnreachable("recorded HTTP probe is unreachable")
        section = self._answers.get("http")
        if not isinstance(section, dict):
            raise ClusterUnreachable(
                "recorded probe answers must contain an http object"
            )
        error = section.get("error")
        if error is not None:
            raise ClusterUnreachable("recorded HTTP probe failed")
        return section

    def https_get(
        self, address: str, port: int, hostname: str, path: str = "/"
    ) -> dict[str, Any]:
        del address
        entry = self._https_entry(f"https://{hostname}:{port}{path}")
        body = entry.get("body", "")
        if not isinstance(body, str):
            raise ClusterUnreachable("recorded HTTPS body is malformed")
        return {"status": entry["status"], "body": body}

    def argocd_settings_grpc_web(
        self, address: str, port: int, hostname: str
    ) -> dict[str, Any]:
        del address
        entry = self._https_entry(
            f"POST https://{hostname}:{port}{ARGOCD_GRPC_WEB_PATH}"
        )
        try:
            body = base64.b64decode(entry.get("body_base64", ""), validate=True)
        except (TypeError, ValueError) as error:
            raise ClusterUnreachable("recorded HTTPS body is malformed") from error
        return {
            "status": entry["status"],
            "content_type": str(entry.get("content_type", "")),
            "body": body,
        }

    def negotiated_alpn(
        self, address: str, port: int, hostname: str
    ) -> str | None:
        del address, port, hostname
        section = self._section()
        if "alpn" not in section:
            raise ClusterUnreachable("recorded HTTP answers have no alpn")
        return section["alpn"]

    def verify_tls(
        self, hostname: str, port: int, ca_pem: str, postgres: bool = False
    ) -> None:
        del ca_pem, postgres
        key = f"{hostname}:{port}"
        answers = self._section().get("tls")
        entry = answers.get(key) if isinstance(answers, dict) else None
        if not isinstance(entry, dict):
            raise ClusterUnreachable(f"recorded tls answers have no answer for {key}")
        if entry.get("error") == "certificate":
            raise TlsCertificateError(f"certificate verification failed for {key}")
        if entry.get("error") == "refused":
            raise TlsCertificateError(f"{key} refused TLS")
        if entry.get("verified") is not True:
            raise ClusterUnreachable(f"recorded TLS probe of {key} failed")

    def _https_entry(self, key: str) -> dict[str, Any]:
        section = self._section()
        requests = section.get("https_requests")
        entry: Any = None
        if requests is not None:
            if not isinstance(requests, dict):
                raise ClusterUnreachable(
                    "recorded https_requests must be an object"
                )
            entry = requests.get(key)
        if entry is None and isinstance(section.get("https"), dict):
            entry = section.get("https")
        if not isinstance(entry, dict):
            if requests is not None:
                raise ClusterUnreachable(
                    f"recorded HTTP answers have no answer for {key}"
                )
        if not isinstance(entry, dict):
            raise ClusterUnreachable(
                "recorded HTTP answers have no https object"
            )
        if entry.get("malformed") is True:
            raise ClusterUnreachable("recorded HTTPS response is malformed")
        error = entry.get("error")
        if error == "certificate":
            raise TlsCertificateError("recorded certificate verification failed")
        if error is not None:
            raise ConnectionFailed("recorded HTTPS probe failed")
        status = entry.get("status")
        if not isinstance(status, int) or isinstance(status, bool):
            raise ClusterUnreachable("recorded HTTPS status is malformed")
        return entry

    def tcp_connect(
        self, address: str, port: int, timeout: float | None = None
    ) -> bool:
        del timeout
        section = self._section()
        tcp_answers = section.get("tcp")
        if tcp_answers is not None:
            if not isinstance(tcp_answers, dict):
                raise ClusterUnreachable(
                    "recorded tcp answers must be an object"
                )
            key = f"{address}:{port}"
            if key not in tcp_answers:
                raise ClusterUnreachable(
                    f"recorded tcp answers have no answer for {key}"
                )
            return _recorded_tcp_answer(tcp_answers[key], key)
        entry = section.get("port_80")
        if not isinstance(entry, dict):
            raise ClusterUnreachable(
                "recorded HTTP answers have no port_80 object"
            )
        return _recorded_tcp_connection(
            entry,
            malformed="recorded port 80 answer is malformed",
            failed="recorded port 80 probe failed",
        )


def _recorded_tcp_connection(
    entry: Any, *, malformed: str, failed: str
) -> bool:
    if not isinstance(entry, dict):
        raise ClusterUnreachable(malformed)
    if entry.get("malformed") is True:
        raise ClusterUnreachable(malformed)
    outcome = entry.get("outcome")
    if outcome is not None:
        if outcome in (
            "refused",
            "timeout",
            "host-unreachable",
            "network-unreachable",
        ):
            return False
        raise ClusterUnreachable(failed)
    error = entry.get("error")
    if error is not None:
        raise ClusterUnreachable(failed)
    connected = entry.get("connected")
    if not isinstance(connected, bool):
        raise ClusterUnreachable(malformed)
    return connected


def _recorded_tcp_answer(entry: Any, label: str) -> bool:
    return _recorded_tcp_connection(
        entry,
        malformed=f"recorded TCP answer for {label} is malformed",
        failed=f"recorded TCP probe for {label} failed",
    )


def _dns_name_bytes(name: str) -> bytes:
    trimmed = name[:-1] if name.endswith(".") else name
    result = bytearray()
    if trimmed:
        for label in trimmed.split("."):
            try:
                encoded = label.encode("ascii")
            except UnicodeEncodeError as error:
                raise ValueError("DNS name is not ASCII") from error
            if not 1 <= len(encoded) <= 63:
                raise ValueError("DNS label length is invalid")
            result.append(len(encoded))
            result.extend(encoded)
    result.append(0)
    if len(result) > 255:
        raise ValueError("DNS name is too long")
    return bytes(result)


def _read_dns_name(packet: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    position = offset
    end_offset: int | None = None
    visited: set[int] = set()
    while True:
        if position >= len(packet):
            raise ValueError("truncated DNS name")
        length = packet[position]
        if length == 0:
            position += 1
            if end_offset is None:
                end_offset = position
            break
        if length & 0xC0 == 0xC0:
            if position + 1 >= len(packet):
                raise ValueError("truncated DNS compression pointer")
            pointer = ((length & 0x3F) << 8) | packet[position + 1]
            if pointer >= len(packet) or pointer in visited:
                raise ValueError("invalid DNS compression pointer")
            visited.add(pointer)
            if end_offset is None:
                end_offset = position + 2
            position = pointer
            continue
        if length & 0xC0:
            raise ValueError("unsupported DNS label type")
        position += 1
        if position + length > len(packet):
            raise ValueError("truncated DNS label")
        try:
            labels.append(packet[position : position + length].decode("ascii"))
        except UnicodeDecodeError as error:
            raise ValueError("non-ASCII DNS label") from error
        position += length
    assert end_offset is not None
    name = ".".join(labels) + "." if labels else "."
    return name, end_offset


def _parse_dns_response(
    packet: bytes,
    expected_id: int,
    expected_name: str | None = None,
    expected_record_type: str | None = None,
) -> dict[str, Any]:
    if len(packet) < 12:
        raise ValueError("shorter than DNS header")
    query_id, flags, qdcount, ancount, nscount, arcount = struct.unpack(
        "!HHHHHH", packet[:12]
    )
    if query_id != expected_id:
        raise ValueError("response id did not match query")
    if not flags & 0x8000:
        raise ValueError("packet is not a DNS response")
    if flags & 0x0200:
        raise ValueError("DNS response was truncated")
    if qdcount != 1:
        raise ValueError("response must echo one question")
    offset = 12
    question_name, offset = _read_dns_name(packet, offset)
    if offset + 4 > len(packet):
        raise ValueError("truncated DNS question")
    question_type, question_class = struct.unpack(
        "!HH", packet[offset : offset + 4]
    )
    offset += 4
    if question_class != 1:
        raise ValueError("response question class is not IN")
    if expected_name is not None and (
        question_name.lower().rstrip(".") != expected_name.lower().rstrip(".")
    ):
        raise ValueError("response question name did not match query")
    if (
        expected_record_type is not None
        and question_type != DNS_RECORD_TYPES.get(expected_record_type)
    ):
        raise ValueError("response question type did not match query")
    answers: list[dict[str, Any]] = []
    for _ in range(ancount):
        name, offset = _read_dns_name(packet, offset)
        if offset + 10 > len(packet):
            raise ValueError("truncated DNS answer")
        rtype, rclass, ttl, rdlength = struct.unpack(
            "!HHIH", packet[offset : offset + 10]
        )
        offset += 10
        if rclass != 1:
            raise ValueError("DNS answer class is not IN")
        if offset + rdlength > len(packet):
            raise ValueError("truncated DNS answer data")
        rdata_offset = offset
        rdata = packet[offset : offset + rdlength]
        offset += rdlength
        if rtype == 1 and len(rdata) == 4:
            data = socket.inet_ntop(socket.AF_INET, rdata)
        elif rtype == 28 and len(rdata) == 16:
            data = socket.inet_ntop(socket.AF_INET6, rdata)
        elif rtype == 5:
            data, _ = _read_dns_name(packet, rdata_offset)
        else:
            data = rdata.hex()
        answers.append(
            {
                "name": name,
                "type": DNS_TYPE_NAMES.get(rtype, str(rtype)),
                "ttl": ttl,
                "data": data,
            }
        )
    for _ in range(nscount + arcount):
        _, offset = _read_dns_name(packet, offset)
        if offset + 10 > len(packet):
            raise ValueError("truncated DNS record")
        _rtype, _rclass, _ttl, rdlength = struct.unpack(
            "!HHIH", packet[offset : offset + 10]
        )
        offset += 10 + rdlength
        if offset > len(packet):
            raise ValueError("truncated DNS record data")
    return {
        "id": query_id,
        "rcode": DNS_RCODE_NAMES.get(flags & 0xF, f"RCODE{flags & 0xF}"),
        "authoritative": bool(flags & 0x0400),
        "recursion_desired": bool(flags & 0x0100),
        "recursion_available": bool(flags & 0x0080),
        "truncated": False,
        "answers": answers,
    }


def parse_dns_response(
    packet: bytes,
    expected_id: int,
    *,
    expected_name: str | None = None,
    expected_record_type: str | None = None,
) -> dict[str, Any]:
    try:
        return _parse_dns_response(
            packet,
            expected_id,
            expected_name=expected_name,
            expected_record_type=expected_record_type,
        )
    except (ValueError, struct.error, OSError) as error:
        raise ClusterUnreachable(f"malformed DNS response: {error}") from error


def _recv_exact_byte_count(sock: socket.socket, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        chunk = sock.recv(size - len(chunks))
        if not chunk:
            raise OSError("connection closed before DNS response was complete")
        chunks.extend(chunk)
    return bytes(chunks)


def _same_network_peer(answer: str, expected: str) -> bool:
    try:
        return ipaddress.ip_address(answer) == ipaddress.ip_address(expected)
    except ValueError:
        return answer == expected


class DnsClient:
    """Read-only DNS probe over UDP and TCP using the standard library."""

    QUERY_FLAGS = 0x0100  # RD=1: ask the server to recurse if it can.

    def __init__(self, timeout: float = 5.0, port: int = 53):
        self._timeout = timeout
        self._port = port

    def query(
        self, server: str, name: str, record_type: str, transport: str
    ) -> dict[str, Any]:
        if transport not in ("udp", "tcp"):
            raise ClusterUnreachable(f"unsupported DNS transport {transport!r}")
        qtype = DNS_RECORD_TYPES.get(record_type)
        if qtype is None:
            raise ClusterUnreachable(f"unsupported DNS record type {record_type!r}")
        try:
            encoded_name = _dns_name_bytes(name)
        except ValueError as error:
            raise ClusterUnreachable(f"invalid DNS name {name!r}") from error
        query_id = int.from_bytes(os.urandom(2), "big")
        query = (
            struct.pack("!HHHHHH", query_id, self.QUERY_FLAGS, 1, 0, 0, 0)
            + encoded_name
            + struct.pack("!HH", qtype, 1)
        )
        try:
            if transport == "udp":
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(self._timeout)
                    sock.sendto(query, (server, self._port))
                    packet, sender = sock.recvfrom(65535)
                if (
                    not isinstance(sender, tuple)
                    or not sender
                    or not isinstance(sender[0], str)
                    or not _same_network_peer(sender[0], server)
                ):
                    raise ClusterUnreachable(
                        "DNS UDP response came from an unexpected server"
                    )
            else:
                with socket.create_connection(
                    (server, self._port), timeout=self._timeout
                ) as sock:
                    sock.settimeout(self._timeout)
                    peer = sock.getpeername()
                    if (
                        not isinstance(peer, tuple)
                        or not peer
                        or not isinstance(peer[0], str)
                        or not _same_network_peer(peer[0], server)
                    ):
                        raise ClusterUnreachable(
                            "DNS TCP response came from an unexpected server"
                        )
                    sock.sendall(struct.pack("!H", len(query)) + query)
                    length_bytes = _recv_exact_byte_count(sock, 2)
                    length = struct.unpack("!H", length_bytes)[0]
                    packet = _recv_exact_byte_count(sock, length)
        except (OSError, TimeoutError) as error:
            raise ClusterUnreachable(
                f"DNS {transport.upper()} query to {server} failed: {type(error).__name__}"
            ) from error
        return parse_dns_response(
            packet,
            query_id,
            expected_name=name,
            expected_record_type=record_type,
        )


class RecordedDnsClient:
    """Replays recorded DNS probe answers without network access."""

    def __init__(self, answers: Any):
        self._answers = answers

    def query(
        self, server: str, name: str, record_type: str, transport: str
    ) -> dict[str, Any]:
        del server
        if not isinstance(self._answers, dict):
            raise ClusterUnreachable("recorded probe answers must be a JSON object")
        dns_section = self._answers.get("dns")
        if not isinstance(dns_section, dict):
            raise ClusterUnreachable(
                "recorded probe answers must contain a dns object"
            )
        error = dns_section.get("error")
        if error is not None:
            raise ClusterUnreachable("recorded DNS probe failed")
        queries = dns_section.get("queries")
        if not isinstance(queries, dict):
            raise ClusterUnreachable(
                "recorded DNS answers must contain a queries object"
            )
        key = f"{transport} {name} {record_type}"
        entry = queries.get(key)
        if not isinstance(entry, dict):
            raise ClusterUnreachable(f"recorded DNS answers have no answer for {key}")
        if entry.get("malformed") is True:
            raise ClusterUnreachable(f"recorded DNS response for {key} is malformed")
        if "error" in entry:
            raise ClusterUnreachable(
                f"recorded DNS query for {key} failed"
            )
        if (
            not isinstance(entry.get("rcode"), str)
            or not isinstance(entry.get("authoritative"), bool)
            or not isinstance(entry.get("recursion_available"), bool)
            or not isinstance(entry.get("answers"), list)
            or not all(isinstance(answer, dict) for answer in entry["answers"])
        ):
            raise ClusterUnreachable(f"recorded DNS response for {key} is malformed")
        return entry


class SystemResolverClient:
    """Read-only lookup through the control machine's normal system resolver."""

    def query(self, name: str, record_type: str) -> dict[str, Any]:
        if record_type != "A":
            raise ClusterUnreachable(
                f"unsupported resolver record type {record_type!r}"
            )
        try:
            infos = socket.getaddrinfo(
                name, None, family=socket.AF_INET, type=socket.SOCK_STREAM
            )
        except (socket.gaierror, OSError, UnicodeError) as error:
            raise ClusterUnreachable(
                f"system resolver query for {name} failed: {type(error).__name__}"
            ) from error
        addresses: set[str] = set()
        for info in infos:
            sockaddr = info[4]
            if not isinstance(sockaddr, tuple) or not sockaddr:
                continue
            raw_address = sockaddr[0]
            if not isinstance(raw_address, str):
                continue
            try:
                parsed = ipaddress.ip_address(raw_address)
            except ValueError as error:
                raise ClusterUnreachable(
                    f"system resolver returned a malformed address for {name}"
                ) from error
            if parsed.version == 4:
                addresses.add(str(parsed))
        return {
            "rcode": "NOERROR",
            "answers": [
                {
                    "name": f"{name.rstrip('.')}.",
                    "type": "A",
                    "ttl": 0,
                    "data": address,
                }
                for address in sorted(addresses)
            ],
        }


class RecordedResolverClient:
    """Replays recorded normal-resolver answers without network access."""

    def __init__(self, answers: Any):
        self._answers = answers

    def query(self, name: str, record_type: str) -> dict[str, Any]:
        if not isinstance(self._answers, dict):
            raise ClusterUnreachable("recorded probe answers must be a JSON object")
        resolver = self._answers.get("resolver")
        if not isinstance(resolver, dict):
            raise ClusterUnreachable(
                "recorded probe answers must contain a resolver object"
            )
        error = resolver.get("error")
        if error is not None:
            raise ClusterUnreachable("recorded system resolver probe failed")
        queries = resolver.get("queries")
        if not isinstance(queries, dict):
            raise ClusterUnreachable(
                "recorded resolver answers must contain a queries object"
            )
        key = f"{record_type} {name}"
        entry = queries.get(key)
        if not isinstance(entry, dict):
            raise ClusterUnreachable(
                f"recorded resolver answers have no answer for {key}"
            )
        if entry.get("malformed") is True:
            raise ClusterUnreachable(
                f"recorded resolver response for {key} is malformed"
            )
        if "error" in entry:
            raise ClusterUnreachable(
                f"recorded resolver query for {key} failed"
            )
        if (
            not isinstance(entry.get("rcode"), str)
            or not isinstance(entry.get("answers"), list)
            or not all(isinstance(answer, dict) for answer in entry["answers"])
        ):
            raise ClusterUnreachable(
                f"recorded resolver response for {key} is malformed"
            )
        return entry


def _normalize_split_dns_mapping(raw: Any) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        raise ValueError("split DNS mapping is not an object")
    collected: dict[str, set[str]] = {}
    for domain, values in raw.items():
        if not isinstance(domain, str) or not domain.strip():
            raise ValueError("split DNS mapping has an invalid domain")
        if not isinstance(values, list) or not all(
            isinstance(value, str) and value for value in values
        ):
            raise ValueError("split DNS mapping has invalid nameservers")
        addresses: set[str] = set()
        for value in values:
            try:
                parsed = ipaddress.ip_address(value)
            except ValueError as error:
                raise ValueError("split DNS nameserver is not an address") from error
            addresses.add(str(parsed))
        if not addresses:
            raise ValueError("split DNS mapping has no nameservers")
        key = domain.strip().lower().rstrip(".")
        collected.setdefault(key, set()).update(addresses)
    return {
        domain: sorted(addresses)
        for domain, addresses in collected.items()
    }


def parse_tailscale_split_dns_status(output: str) -> dict[str, list[str]]:
    lines = output.splitlines()
    mapping: dict[str, list[str]] = {}
    in_section = False
    found_section = False
    for line in lines:
        stripped = line.strip()
        if stripped == "Split DNS Routes:":
            if found_section:
                raise ValueError("duplicate Split DNS Routes section")
            in_section = True
            found_section = True
            continue
        if not in_section:
            continue
        if not stripped:
            if mapping:
                in_section = False
            continue
        if stripped.endswith(":") and not stripped.startswith("-"):
            in_section = False
            continue
        if not stripped.startswith("-"):
            raise ValueError("malformed split DNS route line")
        match = re.match(r"^-\s+(\S+)\s+->\s+(\S+)\s*$", stripped)
        if match is None:
            raise ValueError("malformed split DNS route line")
        domain, nameserver = match.groups()
        mapping.setdefault(domain.lower().rstrip("."), []).append(nameserver)
    if not found_section:
        raise ValueError("missing Split DNS Routes section")
    try:
        return _normalize_split_dns_mapping(mapping)
    except ValueError as error:
        raise ValueError(str(error)) from error


class TailscaleDnsStatusClient:
    """Read-only local `tailscale dns status` probe for effective split DNS."""

    COMMAND = ("tailscale", "dns", "status")

    def __init__(self, runner: Callable[..., Any] | None = None, timeout: float = 10.0):
        self._runner = runner
        self._timeout = timeout

    def mapping(self) -> dict[str, list[str]]:
        runner = self._runner or subprocess.run
        try:
            result = runner(
                list(self.COMMAND),
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ClusterUnreachable(
                f"tailscale dns status failed: {type(error).__name__}"
            ) from error
        if getattr(result, "returncode", 1) != 0:
            raise ClusterUnreachable("tailscale dns status exited with an error")
        output = getattr(result, "stdout", None)
        if not isinstance(output, str):
            raise ClusterUnreachable("tailscale dns status returned no text output")
        try:
            return parse_tailscale_split_dns_status(output)
        except ValueError as error:
            raise ClusterUnreachable(
                f"could not parse tailscale dns status: {error}"
            ) from error


class RecordedTailscaleDnsStatusClient:
    """Replays recorded effective split DNS mappings without running tailscale."""

    def __init__(self, answers: Any):
        self._answers = answers

    def mapping(self) -> dict[str, list[str]]:
        if not isinstance(self._answers, dict):
            raise ClusterUnreachable("recorded probe answers must be a JSON object")
        if self._answers.get("unreachable") is True:
            raise ClusterUnreachable("recorded split DNS probe is unreachable")
        section = self._answers.get("split_dns")
        if not isinstance(section, dict):
            raise ClusterUnreachable(
                "recorded probe answers must contain a split_dns object"
            )
        error = section.get("error")
        if error is not None:
            raise ClusterUnreachable("recorded split DNS probe failed")
        if section.get("malformed") is True:
            raise ClusterUnreachable("recorded split DNS mapping is malformed")
        if "output" in section:
            output = section.get("output")
            if not isinstance(output, str):
                raise ClusterUnreachable("recorded split DNS output is malformed")
            try:
                return parse_tailscale_split_dns_status(output)
            except ValueError as error:
                raise ClusterUnreachable(
                    f"recorded split DNS output is malformed: {error}"
                ) from error
        if "mapping" not in section:
            raise ClusterUnreachable(
                "recorded split DNS answer must contain a mapping"
            )
        try:
            return _normalize_split_dns_mapping(section.get("mapping"))
        except ValueError as error:
            raise ClusterUnreachable(
                f"recorded split DNS mapping is malformed: {error}"
            ) from error


class RouteProbeClient:
    """Read-only local route lookup showing the interface to an address."""

    COMMAND = ("ip", "-4", "route", "get")

    def __init__(self, runner: Callable[..., Any] | None = None, timeout: float = 5.0):
        self._runner = runner
        self._timeout = timeout

    def route_interface(self, address: str) -> str | None:
        runner = self._runner or subprocess.run
        try:
            result = runner(
                [*self.COMMAND, address],
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ClusterUnreachable(
                f"route lookup for {address} failed: {type(error).__name__}"
            ) from error
        if getattr(result, "returncode", 1) != 0:
            raise ClusterUnreachable(
                f"route lookup for {address} exited with an error"
            )
        output = getattr(result, "stdout", None)
        if not isinstance(output, str) or not output.strip():
            raise ClusterUnreachable(f"route lookup for {address} returned no output")
        first_line = output.strip().splitlines()[0]
        tokens = first_line.split()
        if "dev" not in tokens:
            return None
        index = tokens.index("dev")
        if index + 1 >= len(tokens):
            raise ClusterUnreachable(
                f"route lookup for {address} returned a malformed route"
            )
        interface = tokens[index + 1]
        if not interface:
            raise ClusterUnreachable(
                f"route lookup for {address} returned a malformed route"
            )
        return interface


class RecordedRouteProbeClient:
    """Replays a recorded local route/interface probe answer."""

    def __init__(self, answers: Any):
        self._answers = answers

    def route_interface(self, address: str) -> str | None:
        del address
        if not isinstance(self._answers, dict):
            raise ClusterUnreachable("recorded probe answers must be a JSON object")
        if self._answers.get("unreachable") is True:
            raise ClusterUnreachable("recorded route probe is unreachable")
        section = self._answers.get("route")
        if not isinstance(section, dict):
            raise ClusterUnreachable(
                "recorded probe answers must contain a route object"
            )
        error = section.get("error")
        if error is not None:
            raise ClusterUnreachable("recorded route probe failed")
        if section.get("malformed") is True:
            raise ClusterUnreachable("recorded route probe answer is malformed")
        if "interface" not in section:
            raise ClusterUnreachable("recorded route answer must contain an interface")
        interface = section.get("interface")
        if interface is None:
            return None
        if not isinstance(interface, str) or not interface:
            raise ClusterUnreachable("recorded route probe answer is malformed")
        return interface


class Evaluation:
    def __init__(
        self,
        cluster: Any,
        root: Path,
        now: datetime | None = None,
        tailnet_client: Any = None,
        dns_client: Any = None,
        resolver_client: Any = None,
        http_probe: Any = None,
        split_dns_client: Any = None,
        route_probe: Any = None,
        readonly_kubeconfig: Path | None = None,
        github_client: Any = None,
        release_client: Any = None,
    ):
        self.cluster = cluster
        self.readonly_kubeconfig = Path(
            readonly_kubeconfig or READONLY_KUBECONFIG
        ).expanduser()
        self.root = Path(root)
        self._cache: dict[Any, Response] = {}
        self._vars: dict[str, Any] | None = None
        self._now = now
        self._tailnet_client = tailnet_client
        self._dns_client = dns_client
        self._resolver_client = resolver_client
        self._http_probe = http_probe
        self._split_dns_client = split_dns_client
        self._route_probe = route_probe
        self._github_client = github_client
        self._release_client = release_client
        # The release mouseion-deployed read, for the report.
        self.mouseion_release: str | None = None

    def now(self) -> datetime:
        current = self._now if self._now is not None else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return current.astimezone(timezone.utc)

    def get(self, path: str) -> Response:
        if path not in self._cache:
            self._cache[path] = self.cluster.get(path)
        return self._cache[path]

    def access_review(
        self, user: str, groups: tuple[str, ...], attributes: dict[str, str]
    ) -> Response:
        return self.cluster.access_review(user, groups, attributes)

    def probe(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> Response:
        return self.cluster.probe(method, path, body)

    def hubble_list_nodes(self, pod: str, cluster_ip: str) -> ExecResult:
        return self.cluster.hubble_list_nodes(pod, cluster_ip)

    def variables(self) -> dict[str, Any]:
        if self._vars is None:
            try:
                document = _read_vars(self.root)
            except (OSError, yaml.YAMLError) as error:
                raise ClusterUnreachable(
                    f"cannot read pin variables: {type(error).__name__}"
                ) from error
            if not isinstance(document, dict):
                raise ClusterUnreachable("ansible/group_vars/all/vars.yml is not a mapping")
            self._vars = document
        return self._vars

    def admin_context(self) -> str:
        """The admin context declared by the Bootstrap substrate."""
        context = self.variables().get("kube_context")
        if not isinstance(context, str) or not context:
            raise ClusterUnreachable("kube_context is missing from vars.yml")
        return context

    def tailnet_devices(
        self, client_id: str, client_secret: str
    ) -> list[dict[str, Any]]:
        if self._tailnet_client is None:
            self._tailnet_client = TailnetClient()
        return self._tailnet_client.list_devices(client_id, client_secret)

    def dns_query(
        self, server: str, name: str, record_type: str, transport: str
    ) -> dict[str, Any]:
        if self._dns_client is None:
            self._dns_client = DnsClient()
        return self._dns_client.query(server, name, record_type, transport)

    def resolver_query(self, name: str, record_type: str) -> dict[str, Any]:
        if self._resolver_client is None:
            self._resolver_client = SystemResolverClient()
        return self._resolver_client.query(name, record_type)

    def split_dns_mapping(self) -> dict[str, list[str]]:
        if self._split_dns_client is None:
            self._split_dns_client = TailscaleDnsStatusClient()
        return self._split_dns_client.mapping()

    def route_interface(self, address: str) -> str | None:
        if self._route_probe is None:
            self._route_probe = RouteProbeClient()
        return self._route_probe.route_interface(address)

    def https_get(
        self, address: str, port: int, hostname: str, path: str = "/"
    ) -> dict[str, Any]:
        if self._http_probe is None:
            self._http_probe = HttpProbeClient()
        return self._http_probe.https_get(address, port, hostname, path)

    def argocd_settings_grpc_web(
        self, address: str, port: int, hostname: str
    ) -> dict[str, Any]:
        if self._http_probe is None:
            self._http_probe = HttpProbeClient()
        return self._http_probe.argocd_settings_grpc_web(address, port, hostname)

    def negotiated_alpn(
        self, address: str, port: int, hostname: str
    ) -> str | None:
        if self._http_probe is None:
            self._http_probe = HttpProbeClient()
        return self._http_probe.negotiated_alpn(address, port, hostname)

    def verify_tls(
        self, hostname: str, port: int, ca_pem: str, postgres: bool = False
    ) -> None:
        if self._http_probe is None:
            self._http_probe = HttpProbeClient()
        self._http_probe.verify_tls(hostname, port, ca_pem, postgres)

    def github_installation(
        self, installation_id: str, token: str
    ) -> tuple[int, Any]:
        if self._github_client is None:
            self._github_client = GitHubAppClient()
        return self._github_client.installation(installation_id, token)

    def release_file(self, url: str) -> tuple[int, str | None]:
        if self._release_client is None:
            self._release_client = ReleaseFileClient()
        return self._release_client.fetch(url)

    def tcp_connect(
        self, address: str, port: int, timeout: float | None = None
    ) -> bool:
        if self._http_probe is None:
            self._http_probe = HttpProbeClient()
        if timeout is None:
            return self._http_probe.tcp_connect(address, port)
        return self._http_probe.tcp_connect(address, port, timeout)


def readonly_certificate_expiry(path: Path) -> datetime:
    """Read notAfter from the client certificate in the read-only kubeconfig."""
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        contexts = {item["name"]: item["context"] for item in document["contexts"]}
        users = {item["name"]: item["user"] for item in document["users"]}
        user = users[contexts[READONLY_CONTEXT]["user"]]
        certificate = base64.b64decode(user["client-certificate-data"], validate=True)
        result = subprocess.run(
            ["openssl", "x509", "-noout", "-enddate"],
            input=certificate,
            capture_output=True,
            check=True,
            timeout=30,
        )
        not_after = result.stdout.decode("ascii").strip().removeprefix("notAfter=")
        seconds = ssl.cert_time_to_seconds(not_after)
    except FileNotFoundError as error:
        missing = "openssl" if error.filename == "openssl" else str(path)
        raise ClusterUnreachable(
            f"read-only credential: {missing} not found; "
            f"issue it with {READONLY_ISSUE_SCRIPT}"
        ) from error
    except Exception as error:
        # The exception type only: the file holds a private key.
        raise ClusterUnreachable(
            f"read-only credential {path} is unreadable ({type(error).__name__}); "
            f"issue it again with {READONLY_ISSUE_SCRIPT}"
        ) from error
    return datetime.fromtimestamp(seconds, timezone.utc)


def sanitize_text(text: str) -> str:
    text = PEM_BLOCK.sub("[redacted certificate or key]", text)
    text = TOKEN_LIKE.sub("[redacted token]", text)

    def redact_assignment(match: re.Match[str]) -> str:
        value = match.group(0)
        index = value.find(":")
        equals = value.find("=")
        if index == -1 or (equals != -1 and equals < index):
            index = equals
        return f"{value[:index].rstrip()}: [redacted]"

    text = INLINE_SECRET.sub(redact_assignment, text)

    def redact_tailnet_ipv4(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            parsed = ipaddress.ip_address(raw)
        except ValueError:
            return raw
        if parsed.version == 4 and parsed in TAILNET_IPV4_NETWORK:
            return "[redacted tailnet address]"
        return raw

    def redact_tailnet_ipv6(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            parsed = ipaddress.ip_address(raw)
        except ValueError:
            return raw
        if parsed.version == 6 and parsed in TAILNET_IPV6_NETWORK:
            return "[redacted tailnet address]"
        return raw

    text = TAILNET_NAME_CANDIDATE.sub("[redacted tailnet name]", text)
    text = IPV4_CANDIDATE.sub(redact_tailnet_ipv4, text)
    text = IPV6_CANDIDATE.sub(redact_tailnet_ipv6, text)
    return text


def sanitize_detail(text: str, limit: int = 240) -> str:
    cleaned = sanitize_text(str(text)).replace("\n", " ").strip()
    if len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned


def _metadata(obj: dict[str, Any]) -> dict[str, Any]:
    metadata = obj.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _name(obj: dict[str, Any]) -> str:
    name = _metadata(obj).get("name")
    return name if isinstance(name, str) else ""


def _namespace(obj: dict[str, Any]) -> str:
    namespace = _metadata(obj).get("namespace")
    return namespace if isinstance(namespace, str) else ""


def _labels(obj: dict[str, Any]) -> dict[str, Any]:
    labels = _metadata(obj).get("labels")
    return labels if isinstance(labels, dict) else {}


def _annotations(obj: dict[str, Any]) -> dict[str, Any]:
    annotations = _metadata(obj).get("annotations")
    return annotations if isinstance(annotations, dict) else {}


def _spec(obj: dict[str, Any]) -> dict[str, Any]:
    spec = obj.get("spec")
    return spec if isinstance(spec, dict) else {}


def _status(obj: dict[str, Any]) -> dict[str, Any]:
    status = obj.get("status")
    return status if isinstance(status, dict) else {}


def _access_action(verb: str, group: str, resource: str, subresource: str) -> str:
    action = f"{verb} {group}/{resource}"
    return f"{action}/{subresource}" if subresource else action


def _may(
    context: Evaluation,
    verb: str,
    group: str,
    resource: str,
    subresource: str,
    *,
    user: str = READONLY_USER,
    groups: tuple[str, ...] = READONLY_GROUPS,
    namespace: str = "",
) -> bool:
    attributes = {"verb": verb, "group": group, "resource": resource}
    if subresource:
        attributes["subresource"] = subresource
    if namespace:
        attributes["namespace"] = namespace
    response = context.access_review(user, groups, attributes)
    status = response.body.get("status") if isinstance(response.body, dict) else None
    allowed = status.get("allowed") if isinstance(status, dict) else None
    if response.status != 200 or not isinstance(allowed, bool):
        raise ClusterUnreachable(
            f"SubjectAccessReview returned no decision (HTTP {response.status})"
        )
    # A refusal the authorizer could not fully work out is not a refusal.
    if not allowed and status.get("evaluationError"):
        raise ClusterUnreachable("SubjectAccessReview reported an evaluation error")
    return allowed


def _get_json(
    context: Evaluation,
    path: str,
    what: str | None = None,
) -> dict[str, Any] | None:
    label = what or path
    response = context.get(path)
    if response.status == 404:
        return None
    if response.status in (401, 403):
        raise ClusterUnreachable(
            f"{label} returned HTTP {response.status} (authorization)"
        )
    if response.status >= 500:
        raise ClusterUnreachable(f"{label} returned HTTP {response.status}")
    if response.status != 200:
        raise GateFailed(f"{label} returned HTTP {response.status}")
    if not isinstance(response.body, dict):
        raise ClusterUnreachable(f"malformed Kubernetes response for {label}")
    return response.body


def _list_items(
    context: Evaluation, path: str, what: str
) -> list[dict[str, Any]]:
    document = _get_json(context, path, what)
    if document is None:
        raise GateFailed(f"{what} not found")
    if "items" not in document:
        raise ClusterUnreachable(f"malformed {what} list: missing items")
    items = document["items"]
    if not isinstance(items, list):
        raise ClusterUnreachable(f"malformed {what} list")
    if not all(isinstance(item, dict) for item in items):
        raise ClusterUnreachable(f"malformed {what} item")
    return items


def _has_condition(obj: dict[str, Any], condition_type: str) -> bool:
    conditions = _status(obj).get("conditions")
    if not isinstance(conditions, list):
        return False
    return any(
        isinstance(condition, dict)
        and condition.get("type") == condition_type
        and condition.get("status") == "True"
        for condition in conditions
    )


def _condition_status_from(conditions: Any, condition_type: str) -> Any:
    if not isinstance(conditions, list):
        return None
    for condition in conditions:
        if (
            isinstance(condition, dict)
            and condition.get("type") == condition_type
        ):
            return condition.get("status")
    return None


def _condition_status(obj: dict[str, Any], condition_type: str) -> Any:
    return _condition_status_from(
        _status(obj).get("conditions"), condition_type
    )


def _replicas_ready(obj: dict[str, Any]) -> bool:
    desired = _spec(obj).get("replicas", 1)
    if not isinstance(desired, int):
        desired = 1
    status = _status(obj)
    ready = status.get("readyReplicas", 0)
    available = status.get("availableReplicas", ready)
    try:
        return (
            desired >= 1
            and int(ready) >= desired
            and int(available) >= desired
        )
    except (TypeError, ValueError):
        return False


def _int_count(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _deployment_available(
    deployment: dict[str, Any], *, require_available_replica: bool = False
) -> bool:
    status = _status(deployment)
    if _int_count(status.get("readyReplicas", 0)) < 1:
        return False
    if (
        require_available_replica
        and _int_count(status.get("availableReplicas", 0)) < 1
    ):
        return False
    return _has_condition(deployment, "Available")


def _daemonset_ready(obj: dict[str, Any], expected_nodes: int | None = None) -> bool:
    status = _status(obj)
    try:
        desired = int(status.get("desiredNumberScheduled", 0))
        ready = int(status.get("numberReady", 0))
    except (TypeError, ValueError):
        return False
    if desired < 1 or ready != desired:
        return False
    if expected_nodes is not None and desired != expected_nodes:
        return False
    return True


def _summarize(values: list[str], limit: int = 6) -> str:
    if len(values) <= limit:
        return ", ".join(values)
    return ", ".join(values[:limit]) + f" (and {len(values) - limit} more)"


def _strip_v(version: str) -> str:
    return version[1:] if version.startswith("v") else version


def _is_rfc3339(value: Any) -> bool:
    if not isinstance(value, str) or not RFC3339.match(value):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def gate_api_reachable(context: Evaluation) -> tuple[bool, str]:
    response = context.get("/readyz")
    if response.status == 404:
        raise GateFailed("/readyz returned HTTP 404")
    if response.status != 200:
        raise GateFailed(f"/readyz returned HTTP {response.status}")
    body = response.body
    if isinstance(body, str):
        text = body.strip()
    elif isinstance(body, dict):
        text = str(body.get("status", "")).strip()
    else:
        raise ClusterUnreachable("malformed /readyz response")
    if text.lower() != "ok":
        return False, "/readyz did not return ok"
    return True, "/readyz returned ok"


def gate_nodes_ready(context: Evaluation) -> tuple[bool, str]:
    nodes = _list_items(context, "/api/v1/nodes", "Nodes")
    expected = EXPECTED_NODES
    if len(nodes) != expected:
        return False, f"expected {expected} Nodes, found {len(nodes)}"
    ready = [node for node in nodes if _has_condition(node, "Ready")]
    if len(ready) != expected:
        return False, f"{len(ready)}/{expected} Nodes Ready"
    return True, f"{expected}/{expected} Nodes Ready"


def gate_gateway_crds(context: Evaluation) -> tuple[bool, str]:
    variables = context.variables()
    gateway_version = variables.get("gateway_api_version")
    expected_crds = variables.get("gateway_api_crds")
    if not isinstance(gateway_version, str) or not isinstance(expected_crds, list):
        raise ClusterUnreachable("Gateway API pins are missing from vars.yml")
    if len(expected_crds) != 7 or not all(isinstance(item, str) for item in expected_crds):
        raise ClusterUnreachable("Gateway API pins must name the seven standard CRDs")
    crds = _list_items(
        context,
        "/apis/apiextensions.k8s.io/v1/customresourcedefinitions",
        "CustomResourceDefinitions",
    )
    installed: dict[str, dict[str, Any]] = {}
    for crd in crds:
        name = _name(crd)
        group = _spec(crd).get("group")
        if group == "gateway.networking.k8s.io" or name.endswith(
            ".gateway.networking.k8s.io"
        ):
            suffix = name.split(".", 1)[0]
            installed[suffix] = crd
    missing = sorted(set(expected_crds) - set(installed))
    extra = sorted(set(installed) - set(expected_crds))
    wrong_version = sorted(
        name
        for name in expected_crds
        if name in installed
        and _annotations(installed[name]).get(
            "gateway.networking.k8s.io/bundle-version"
        )
        != gateway_version
    )
    problems = []
    if missing:
        problems.append("missing " + _summarize(missing))
    if extra:
        problems.append("unexpected " + _summarize(extra))
    if wrong_version:
        problems.append(
            f"bundle version is not {gateway_version} for " + _summarize(wrong_version)
        )
    if problems:
        return False, "; ".join(problems)
    return True, f"7 standard CRDs at {gateway_version}; no others"


def gate_coredns_healthy(context: Evaluation) -> tuple[bool, str]:
    deployment = _get_json(
        context, "/apis/apps/v1/namespaces/kube-system/deployments/coredns"
    )
    if deployment is None:
        return False, "deployment/kube-system/coredns not found"
    if not _deployment_available(deployment):
        return False, "deployment/kube-system/coredns is not available with a ready replica"
    return True, "deployment/kube-system/coredns available with 1 ready replica"


def gate_storage(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    try:
        deployment = _get_json(context, STORAGE_DEPLOYMENT_PATH)
    except GateFailed as error:
        problems.append(str(error))
    else:
        if deployment is None:
            problems.append(
                f"deployment/{STORAGE_NAMESPACE}/{STORAGE_DEPLOYMENT_NAME} not found"
            )
        elif not _deployment_available(
            deployment, require_available_replica=True
        ):
            problems.append(
                f"deployment/{STORAGE_NAMESPACE}/{STORAGE_DEPLOYMENT_NAME} is not "
                "available with a ready replica"
            )
    try:
        storage_classes = _list_items(
            context, STORAGE_CLASSES_PATH, "StorageClasses"
        )
    except GateFailed as error:
        problems.append(str(error))
        storage_classes = None
    if storage_classes is not None:
        defaults = [
            storage_class
            for storage_class in storage_classes
            if any(
                _annotations(storage_class).get(annotation) == "true"
                for annotation in STORAGE_CLASS_DEFAULT_ANNOTATIONS
            )
        ]
        if not defaults:
            problems.append("no default StorageClass")
        elif len(defaults) > 1:
            problems.append(
                f"expected exactly one default StorageClass, found "
                f"{len(defaults)} default StorageClasses"
            )
        else:
            default = defaults[0]
            if _name(default) != STORAGE_CLASS_NAME:
                problems.append(
                    f"default StorageClass is not {STORAGE_CLASS_NAME!r}"
                )
            if default.get("provisioner") != STORAGE_CLASS_PROVISIONER:
                problems.append(
                    "default StorageClass does not have provisioner "
                    f"{STORAGE_CLASS_PROVISIONER!r}"
                )
    if problems:
        return False, "; ".join(problems)
    return True, (
        f"deployment/{STORAGE_NAMESPACE}/{STORAGE_DEPLOYMENT_NAME} available with "
        f"1 ready and available replica; {STORAGE_CLASS_NAME} is the only default "
        f"StorageClass with provisioner {STORAGE_CLASS_PROVISIONER}"
    )


def gate_cilium_healthy(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    expected_nodes = EXPECTED_NODES
    daemonsets = {
        "cilium": "/apis/apps/v1/namespaces/kube-system/daemonsets/cilium",
        "cilium-envoy": "/apis/apps/v1/namespaces/kube-system/daemonsets/cilium-envoy",
    }
    for name, path in daemonsets.items():
        daemonset = _get_json(context, path)
        if daemonset is None:
            problems.append(f"daemonset/kube-system/{name} missing")
        elif not _daemonset_ready(daemonset, expected_nodes=expected_nodes):
            problems.append(
                f"daemonset/kube-system/{name} is not ready on {expected_nodes} Nodes"
            )
    deployments = {
        "cilium-operator": "/apis/apps/v1/namespaces/kube-system/deployments/cilium-operator",
        "hubble-relay": "/apis/apps/v1/namespaces/kube-system/deployments/hubble-relay",
    }
    for name, path in deployments.items():
        deployment = _get_json(context, path)
        if deployment is None:
            problems.append(f"deployment/kube-system/{name} missing")
        elif not _replicas_ready(deployment):
            problems.append(f"deployment/kube-system/{name} not ready")
    configmap = _get_json(
        context, "/api/v1/namespaces/kube-system/configmaps/cilium-config"
    )
    expected_settings = {
        "kube-proxy-replacement": "true",
        "routing-mode": "tunnel",
        "tunnel-protocol": "vxlan",
        "ipam": IPAM_MODE,
        "enable-l7-proxy": "true",
        "bpf-lb-sock-hostns-only": "true",
        "enable-gateway-api-alpn": "true",
        "enable-gateway-api-app-protocol": "true",
    }
    if configmap is None:
        problems.append("configmap/kube-system/cilium-config missing")
    else:
        data = configmap.get("data", {})
        if not isinstance(data, dict):
            raise ClusterUnreachable("malformed cilium-config ConfigMap data")
        mismatched = sorted(
            key for key, value in expected_settings.items() if data.get(key) != value
        )
        if mismatched:
            problems.append("cilium-config differs for " + _summarize(mismatched))
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "Cilium, Envoy, operator and Hubble Relay ready; datapath and Gateway settings match; "
        f"{expected_nodes} Nodes covered",
    )


def gate_kube_proxy_replaced(context: Evaluation) -> tuple[bool, str]:
    configmap = _get_json(
        context, "/api/v1/namespaces/kube-system/configmaps/cilium-config"
    )
    problems: list[str] = []
    if configmap is None:
        problems.append("configmap/kube-system/cilium-config missing")
    else:
        data = configmap.get("data", {})
        if not isinstance(data, dict):
            raise ClusterUnreachable("malformed cilium-config ConfigMap data")
        if data.get("kube-proxy-replacement") != "true":
            problems.append("kube-proxy-replacement is not true")
    proxy = _get_json(
        context, "/apis/apps/v1/namespaces/kube-system/daemonsets/kube-proxy"
    )
    if proxy is not None:
        problems.append("daemonset/kube-system/kube-proxy is present")
    if problems:
        return False, "; ".join(problems)
    return True, "cilium-config replaces kube-proxy and no kube-proxy DaemonSet exists"


def gate_hubble_relay(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    deployment = _get_json(
        context, "/apis/apps/v1/namespaces/kube-system/deployments/hubble-relay"
    )
    if deployment is None:
        problems.append("deployment/kube-system/hubble-relay missing")
    elif not _replicas_ready(deployment):
        problems.append("deployment/kube-system/hubble-relay not ready")
    slices = _list_items(
        context,
        "/apis/discovery.k8s.io/v1/namespaces/kube-system/endpointslices",
        "EndpointSlices",
    )
    ready_peers = 0
    for endpoint_slice in slices:
        if (
            _labels(endpoint_slice).get("kubernetes.io/service-name")
            != "hubble-peer"
        ):
            continue
        endpoints = endpoint_slice.get("endpoints", [])
        if not isinstance(endpoints, list):
            raise ClusterUnreachable("malformed hubble-peer EndpointSlice endpoints")
        for endpoint in endpoints:
            if not isinstance(endpoint, dict):
                raise ClusterUnreachable("malformed hubble-peer EndpointSlice endpoint")
            conditions = endpoint.get("conditions")
            if isinstance(conditions, dict) and conditions.get("ready") is True:
                ready_peers += 1
    expected_nodes = EXPECTED_NODES
    if ready_peers != expected_nodes:
        problems.append(
            f"hubble-peer has {ready_peers}/{expected_nodes} ready peers"
        )
    if problems:
        return False, "; ".join(problems)
    reached, detail = _relay_reaches_nodes(context)
    if not reached:
        return False, detail
    return (
        True,
        f"hubble-relay ready; hubble-peer has {expected_nodes}/{expected_nodes} ready peers; "
        f"{detail}",
    )


def _relay_reaches_nodes(context: Evaluation) -> tuple[bool, str]:
    """Ask Relay for its Nodes: only that uses its connections to them."""
    names = [
        _name(node) for node in _list_items(context, "/api/v1/nodes", "Nodes")
    ]
    if not names or not all(names):
        raise ClusterUnreachable("malformed Node list")
    service = _get_json(
        context, "/api/v1/namespaces/kube-system/services/hubble-relay"
    )
    if service is None:
        return False, "service/kube-system/hubble-relay missing"
    # The agent Pods use the host's resolver, so the Service name is not safe.
    try:
        cluster_ip = str(ipaddress.IPv4Address(service["spec"]["clusterIP"]))
    except (KeyError, TypeError, ValueError) as error:
        raise ClusterUnreachable("hubble-relay Service has no ClusterIP") from error
    agents = sorted(
        _name(pod)
        for pod in _list_items(
            context, "/api/v1/namespaces/kube-system/pods", "Pods"
        )
        if _labels(pod).get("k8s-app") == "cilium"
        and isinstance(pod.get("status"), dict)
        and pod["status"].get("phase") == "Running"
    )
    if not agents:
        raise ClusterUnreachable("no running cilium-agent Pod")
    result = context.hubble_list_nodes(agents[0], cluster_ip)
    if result.exit_code != 0:
        return False, "Relay did not answer `hubble list nodes`"
    try:
        entries = json.loads(result.stdout)
        if not isinstance(entries, list):
            raise TypeError
        states = {entry["name"]: entry["state"] for entry in entries}
        if not all(isinstance(value, str) for pair in states.items() for value in pair):
            raise TypeError
    except (KeyError, TypeError, ValueError) as error:
        raise ClusterUnreachable(
            "`hubble list nodes` output is not the expected JSON"
        ) from error
    unreached = [
        f"{name} ({states.get(name, 'missing')})"
        for name in sorted(names)
        if states.get(name) != "NODE_CONNECTED"
    ]
    if unreached:
        return False, "Relay does not reach " + ", ".join(unreached)
    return True, f"Relay reaches {len(names)} Nodes"


def gate_legacy_datapath_absent(context: Evaluation) -> tuple[bool, str]:
    daemonsets = _list_items(context, "/apis/apps/v1/daemonsets", "DaemonSets")
    deployments = _list_items(context, "/apis/apps/v1/deployments", "Deployments")
    crds = _list_items(
        context,
        "/apis/apiextensions.k8s.io/v1/customresourcedefinitions",
        "CustomResourceDefinitions",
    )
    offenders: set[str] = set()
    for daemonset in daemonsets:
        name = _name(daemonset)
        namespace = _namespace(daemonset)
        if name in {"kube-proxy", "kube-flannel-ds"} or name.startswith("svclb-"):
            offenders.add(f"daemonset/{namespace}/{name}")
    for deployment in deployments:
        name = _name(deployment)
        namespace = _namespace(deployment)
        if name == "traefik":
            offenders.add(f"deployment/{namespace}/{name}")
    for crd in crds:
        name = _name(crd)
        group = _spec(crd).get("group")
        if (
            isinstance(group, str)
            and (group == "traefik.io" or group.endswith(".traefik.io"))
        ) or name.endswith(".traefik.io"):
            offenders.add(f"crd/{name}")
    if offenders:
        ordered = sorted(offenders)
        return (
            False,
            f"{len(ordered)} forbidden resources remain: {_summarize(ordered)}",
        )
    return True, "no Traefik, ServiceLB, Flannel or kube-proxy resources"


def _current_cilium_connectivity_problems(context: Evaluation) -> list[str]:
    problems: list[str] = []
    pods = _list_items(
        context,
        "/api/v1/namespaces/kube-system/pods",
        "Cilium agent Pods",
    )
    agents = [
        pod for pod in pods if _labels(pod).get("k8s-app") == "cilium"
    ]
    expected_nodes = EXPECTED_NODES
    if len(agents) != expected_nodes:
        problems.append(
            f"expected {expected_nodes} Cilium agent Pods, found {len(agents)}"
        )
    else:
        if not all(
            _status(pod).get("phase") == "Running" and _has_condition(pod, "Ready")
            for pod in agents
        ):
            problems.append("Cilium agent Pods are not all Running and Ready")
        nodes = [_spec(pod).get("nodeName") for pod in agents]
        if (
            not all(isinstance(node, str) and node for node in nodes)
            or len(set(nodes)) != expected_nodes
        ):
            problems.append(
                f"Cilium agent Pods do not cover {expected_nodes} distinct Nodes"
            )
    endpoints = _list_items(
        context,
        "/apis/cilium.io/v2/ciliumendpoints",
        "CiliumEndpoints",
    )
    if not endpoints:
        problems.append("no CiliumEndpoints observed")
    else:
        not_ready = 0
        for endpoint in endpoints:
            endpoint_status = _status(endpoint)
            state = endpoint_status.get("state")
            if not isinstance(state, str) or not state:
                raise ClusterUnreachable("malformed CiliumEndpoint status.state")
            if state != "ready":
                not_ready += 1
        if not_ready:
            problems.append(f"{not_ready} CiliumEndpoint(s) are not ready")
    return problems


def gate_cross_node_connectivity(context: Evaluation) -> tuple[bool, str]:
    configmap = _get_json(
        context,
        "/api/v1/namespaces/kube-system/configmaps/alexandria-bootstrap-verified",
    )
    if configmap is None:
        return False, "configmap/kube-system/alexandria-bootstrap-verified missing"
    data = configmap.get("data", {})
    if not isinstance(data, dict):
        raise ClusterUnreachable("malformed alexandria-bootstrap-verified data")
    recorded_version = data.get("cilium-version")
    verified_at = data.get("verified-at")
    if not isinstance(recorded_version, str) or not recorded_version:
        return False, "alexandria-bootstrap-verified has no cilium-version"
    if not VERSION_TAG.fullmatch(recorded_version):
        return False, "alexandria-bootstrap-verified cilium-version is not a valid version"
    if not _is_rfc3339(verified_at):
        return False, "alexandria-bootstrap-verified verified-at is not RFC3339"
    daemonset = _get_json(
        context, "/apis/apps/v1/namespaces/kube-system/daemonsets/cilium"
    )
    if daemonset is None:
        return False, "daemonset/kube-system/cilium missing"
    template_spec = _spec(daemonset).get("template", {})
    pod_spec = template_spec.get("spec", {}) if isinstance(template_spec, dict) else {}
    containers = pod_spec.get("containers", []) if isinstance(pod_spec, dict) else []
    if not isinstance(containers, list):
        raise ClusterUnreachable("malformed cilium DaemonSet containers")
    image = None
    for container in containers:
        if (
            isinstance(container, dict)
            and container.get("name") == "cilium-agent"
            and isinstance(container.get("image"), str)
        ):
            image = container["image"]
            break
    if image is None:
        return False, "cilium-agent container image not found"
    image_name = image.split("@", 1)[0]
    last_segment = image_name.rsplit("/", 1)[-1]
    if ":" not in last_segment:
        return False, "cilium-agent image has no version tag"
    running_version = last_segment.split(":", 1)[1]
    if not VERSION_TAG.fullmatch(running_version):
        return False, "cilium-agent image tag is not a valid version"
    if _strip_v(recorded_version) != _strip_v(running_version):
        return (
            False,
            f"alexandria-bootstrap-verified reports Cilium {recorded_version}, running {running_version}",
        )
    current_problems = _current_cilium_connectivity_problems(context)
    if current_problems:
        return False, "; ".join(current_problems)
    return (
        True,
        f"cross-Node connectivity verified with Cilium {_strip_v(running_version)} at {verified_at}; current Cilium agent health and endpoints are ready",
    )


def gate_argocd_healthy(context: Evaluation) -> tuple[bool, str]:
    crds = _list_items(
        context,
        "/apis/apiextensions.k8s.io/v1/customresourcedefinitions",
        "CustomResourceDefinitions",
    )
    crd_names = {_name(crd) for crd in crds}
    missing_crds = [
        name
        for name in ("applications.argoproj.io", "appprojects.argoproj.io")
        if name not in crd_names
    ]
    if missing_crds:
        return False, "Argo CD CRDs missing: " + _summarize(missing_crds)
    problems: list[str] = []
    for name in ("argocd-server", "argocd-repo-server"):
        deployment = _get_json(
            context, f"/apis/apps/v1/namespaces/argocd/deployments/{name}"
        )
        if deployment is None:
            problems.append(f"deployment/argocd/{name} missing")
        elif not _replicas_ready(deployment):
            problems.append(f"deployment/argocd/{name} not ready")
    controller = _get_json(
        context,
        "/apis/apps/v1/namespaces/argocd/statefulsets/argocd-application-controller",
    )
    if controller is not None:
        if not _replicas_ready(controller):
            problems.append(
                "statefulset/argocd/argocd-application-controller not ready"
            )
    else:
        deployment = _get_json(
            context,
            "/apis/apps/v1/namespaces/argocd/deployments/argocd-application-controller",
        )
        if deployment is None:
            problems.append("argocd-application-controller missing")
        elif not _replicas_ready(deployment):
            problems.append(
                "deployment/argocd/argocd-application-controller not ready"
            )
    for kind in ("deployments", "statefulsets"):
        redis = _get_json(
            context, f"/apis/apps/v1/namespaces/argocd/{kind}/argocd-redis"
        )
        if redis is not None and not _replicas_ready(redis):
            problems.append(f"{kind.rstrip('s')}/argocd/argocd-redis not ready")
    configmap = _get_json(
        context, "/api/v1/namespaces/argocd/configmaps/argocd-cm"
    )
    if configmap is None:
        problems.append("configmap/argocd/argocd-cm missing")
    if problems:
        return False, "; ".join(problems)
    return True, "Argo CD CRDs, controllers and argocd-cm are present and ready"


def _decode_secret_field(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        return None
    try:
        decoded = base64.b64decode(value, validate=True).decode("utf-8")
    except Exception as error:
        raise ClusterUnreachable(f"malformed base64 in Secret field {key}") from error
    return decoded


def _declared_github_app_identifier(context: Evaluation, key: str) -> str:
    value = context.variables().get(key)
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ClusterUnreachable(
            f"declared GitHub App variable {key} is missing from vars.yml"
        )
    text = str(value).strip()
    if not text:
        raise ClusterUnreachable(
            f"declared GitHub App variable {key} is empty in vars.yml"
        )
    return text


def gate_repository_scope(context: Evaluation) -> tuple[bool, str]:
    secrets = _list_items(
        context, "/api/v1/namespaces/argocd/secrets", "argocd Secrets"
    )
    credential_templates = []
    repositories = []
    for secret in secrets:
        secret_type = _labels(secret).get("argocd.argoproj.io/secret-type")
        if secret_type in ("repo-creds", "credential-template"):
            credential_templates.append(secret)
        elif secret_type == "repository":
            repositories.append(secret)
    if credential_templates:
        return (
            False,
            f"{len(credential_templates)} repo-creds or credential-template Secret(s) present",
        )
    if len(repositories) != 1:
        return (
            False,
            f"expected exactly one repository Secret, found {len(repositories)}",
        )
    secret = repositories[0]
    data = secret.get("data", {})
    if not isinstance(data, dict):
        raise ClusterUnreachable("malformed repository Secret data")
    required_keys = (
        "url",
        "type",
        "githubAppID",
        "githubAppInstallationID",
        "githubAppPrivateKey",
    )
    allowed_keys = set(required_keys)
    extra_keys = sorted(set(data) - allowed_keys)
    if extra_keys:
        return (
            False,
            "repository Secret contains fields outside the declared GitHub App keys",
        )
    missing_keys = [
        key
        for key in required_keys
        if not isinstance(data.get(key), str) or not data.get(key)
    ]
    if missing_keys:
        return False, "repository Secret is missing keys: " + _summarize(missing_keys)
    url = _decode_secret_field(data, "url")
    if url != EXPECTED_REPOSITORY_URL:
        return False, "repository Secret URL does not match alexandria-platform.git"
    secret_git_type = _decode_secret_field(data, "type")
    if secret_git_type != "git":
        return False, "repository Secret type is not git"
    expected_app_id = _declared_github_app_identifier(
        context, "argocd_repository_app_id"
    )
    expected_installation_id = _declared_github_app_identifier(
        context, "argocd_repository_app_installation_id"
    )
    recorded_app_id = _decode_secret_field(data, "githubAppID")
    if recorded_app_id != expected_app_id:
        return False, "repository Secret GitHub App ID does not match the declared App ID"
    recorded_installation_id = _decode_secret_field(
        data, "githubAppInstallationID"
    )
    if recorded_installation_id != expected_installation_id:
        return (
            False,
            "repository Secret GitHub App installation ID does not match the declared installation ID",
        )
    credential_problem = _github_app_problem(
        context,
        expected_app_id,
        expected_installation_id,
        _decode_secret_field(data, "githubAppPrivateKey") or "",
    )
    if credential_problem is not None:
        return False, credential_problem
    connection_problem = _root_connection_problem(context)
    if connection_problem is not None:
        return False, connection_problem
    return (
        True,
        "one repository Secret with only the declared GitHub App keys and IDs; "
        "GitHub accepts its key for the installation, limited to selected "
        "repositories with read access to contents and metadata; the root "
        "Application reconciled recently without errors",
    )


def _github_app_problem(
    context: Evaluation, app_id: str, installation_id: str, private_key: str
) -> str | None:
    """Why GitHub does not confirm the credential. Nothing it says is quoted."""
    token = github_app_token(app_id, private_key, context.now())
    if token is None:
        return "repository Secret private key is not a usable RSA key"
    status, installation = context.github_installation(installation_id, token)
    if status in (401, 403, 404):
        return f"GitHub refused the App credential with HTTP {status}"
    if status != 200 or not isinstance(installation, dict):
        raise ClusterUnreachable(f"GitHub API gave no installation (HTTP {status})")
    problems: list[str] = []
    if str(installation.get("app_id")) != app_id:
        problems.append("belongs to another App")
    if "suspended_at" not in installation or installation["suspended_at"] is not None:
        problems.append("is suspended")
    if installation.get("repository_selection") != "selected":
        problems.append("is not limited to selected repositories")
    if installation.get("permissions") != GITHUB_APP_PERMISSIONS:
        problems.append("does not have exactly contents:read and metadata:read")
    if problems:
        return "GitHub App installation " + _summarize(problems)
    return None


def _root_connection_problem(context: Evaluation) -> str | None:
    """Why the root Application does not prove a live repository connection."""
    application = _get_json(
        context,
        "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/root",
        "root Application",
    )
    if application is None:
        return "root Application not found"
    status = _status(application)
    conditions = status.get("conditions", [])
    if not isinstance(conditions, list) or not all(
        isinstance(condition, dict) for condition in conditions
    ):
        raise ClusterUnreachable("malformed root Application conditions")
    # Argo CD names every condition that is not an error "...Warning", so an
    # unknown type counts as an error. Its name is backend text: never report it.
    errors = sorted(
        {
            kind if kind in ARGOCD_ERROR_CONDITIONS else "an unknown condition"
            for kind in (str(condition.get("type")) for condition in conditions)
            if not kind.endswith("Warning")
        }
    )
    if errors:
        return "root Application reports " + _summarize(errors)
    sync = status.get("sync")
    revision = sync.get("revision") if isinstance(sync, dict) else None
    if not isinstance(revision, str) or not PLATFORM_REVISION.fullmatch(revision):
        return "root Application has no synchronized commit revision"
    reconciled = _parse_rfc3339(status.get("reconciledAt"))
    if reconciled is None:
        return "root Application has no reconciliation time"
    if reconciled - context.now() > CLOCK_SKEW:
        return "root Application was reconciled in the future"
    if context.now() - reconciled > ROOT_RECONCILE_MAXIMUM_AGE:
        minutes = int(ROOT_RECONCILE_MAXIMUM_AGE.total_seconds() // 60)
        return f"root Application was not reconciled in the last {minutes} minutes"
    return None


def gate_root_handoff(context: Evaluation) -> tuple[bool, str]:
    applications = _list_items(
        context,
        "/apis/argoproj.io/v1alpha1/applications",
        "Argo CD Applications",
    )
    default_applications = [
        application
        for application in applications
        if _spec(application).get("project") == "default"
    ]
    problems: list[str] = []
    if len(default_applications) != 1:
        problems.append(
            f"expected exactly one Application in the default project, found {len(default_applications)}"
        )
    else:
        root = default_applications[0]
        if _name(root) != "root" or _namespace(root) != "argocd":
            problems.append("default-project Application is not argocd/root")
        spec = _spec(root)
        if spec.get("project") != "default":
            problems.append("root Application project is not default")
        source = spec.get("source", {})
        if not isinstance(source, dict):
            problems.append("root Application source is malformed")
        else:
            if source.get("repoURL") != EXPECTED_REPOSITORY_URL:
                problems.append("root Application repoURL does not match alexandria-platform.git")
            if source.get("targetRevision") != "main":
                problems.append("root Application targetRevision is not main")
            if source.get("path") != ROOT_PATH:
                problems.append("root Application path is not clusters/homelab")
        destination = spec.get("destination", {})
        if not isinstance(destination, dict):
            problems.append("root Application destination is malformed")
        else:
            if destination.get("server") != ROOT_DESTINATION_SERVER:
                problems.append("root Application destination server is not in-cluster")
            if destination.get("namespace") != "argocd":
                problems.append("root Application destination namespace is not argocd")
        sync_policy = spec.get("syncPolicy", {})
        if not isinstance(sync_policy, dict):
            problems.append("root Application syncPolicy is malformed")
        else:
            automated = sync_policy.get("automated", {})
            if not isinstance(automated, dict):
                problems.append("root Application automated sync policy is malformed")
            else:
                if automated.get("allowEmpty") is not False:
                    problems.append("root Application automated allowEmpty is not false")
                if automated.get("prune") is not True:
                    problems.append("root Application automated prune is not true")
                if automated.get("selfHeal") is not True:
                    problems.append("root Application automated selfHeal is not true")
            sync_options = sync_policy.get("syncOptions", [])
            if not isinstance(sync_options, list) or "Prune=confirm" not in sync_options:
                problems.append("root Application syncOptions is missing Prune=confirm")
            annotations = _annotations(root)
            if annotations.get("argocd.argoproj.io/sync-options") != "Prune=confirm":
                problems.append(
                    "root Application sync-options annotation is not Prune=confirm"
                )
        status = _status(root)
        sync = status.get("sync", {})
        health = status.get("health", {})
        if not isinstance(sync, dict) or sync.get("status") != "Synced":
            problems.append("root Application is not Synced")
        if not isinstance(health, dict) or health.get("status") != "Healthy":
            problems.append("root Application is not Healthy")
        if isinstance(sync, dict):
            compared_to = sync.get("comparedTo", {})
            if not isinstance(compared_to, dict):
                problems.append("root Application status.sync.comparedTo is malformed")
            else:
                compared_source = compared_to.get("source", {})
                if not isinstance(compared_source, dict):
                    problems.append(
                        "root Application status.sync.comparedTo.source is malformed"
                    )
                else:
                    if compared_source.get("repoURL") != EXPECTED_REPOSITORY_URL:
                        problems.append(
                            "root Application observed sync repoURL does not match alexandria-platform.git"
                        )
                    if compared_source.get("targetRevision") != "main":
                        problems.append(
                            "root Application observed sync targetRevision is not main"
                        )
                    if compared_source.get("path") != ROOT_PATH:
                        problems.append(
                            "root Application observed sync path is not clusters/homelab"
                        )
                compared_destination = compared_to.get("destination", {})
                if not isinstance(compared_destination, dict):
                    problems.append(
                        "root Application status.sync.comparedTo.destination is malformed"
                    )
                else:
                    if compared_destination.get("server") != ROOT_DESTINATION_SERVER:
                        problems.append(
                            "root Application observed sync destination server is not in-cluster"
                        )
                    if compared_destination.get("namespace") != "argocd":
                        problems.append(
                            "root Application observed sync destination namespace is not argocd"
                        )
    projects = _list_items(
        context,
        "/apis/argoproj.io/v1alpha1/namespaces/argocd/appprojects",
        "Argo CD AppProjects",
    )
    project_names = {_name(project) for project in projects}
    for project in ("platform", "mouseion"):
        if project not in project_names:
            problems.append(f"AppProject {project} missing")
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "root Application declared and observed sync match clusters/homelab on main; Synced and Healthy; platform and mouseion projects exist",
    )


def gate_ownership_disjoint(context: Evaluation) -> tuple[bool, str]:
    path = context.root / OWNERSHIP_RELATIVE
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ClusterUnreachable(
            f"ownership.json is not readable JSON: {type(error).__name__}"
        ) from error
    try:
        ownership = parse_ownership_document(document)
    except OwnershipError as error:
        raise ClusterUnreachable(str(error)) from error
    overlaps = ownership_overlaps(ownership)
    static_problems: list[str] = []
    if overlaps["capabilities"]:
        static_problems.append(
            "capabilities overlap: " + _summarize(overlaps["capabilities"])
        )
    if overlaps["resource_claims"]:
        static_problems.append(
            "resource claims overlap: " + _summarize(overlaps["resource_claims"])
        )
    if static_problems:
        return False, "; ".join(static_problems)
    problems: list[str] = []
    for identity in sorted(ownership.bootstrap_claims):
        request_path = ownership.bootstrap_claim_paths[identity]
        resource = _get_json(context, request_path, f"bootstrap claim {identity}")
        if resource is None:
            problems.append(f"bootstrap claim {identity} is missing")
            continue
        if "argocd.argoproj.io/tracking-id" in _annotations(resource):
            problems.append(
                f"bootstrap claim {identity} carries Argo CD tracking-id annotation"
            )
        if "argocd.argoproj.io/instance" in _labels(resource):
            problems.append(
                f"bootstrap claim {identity} carries Argo CD instance label"
            )
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        f"{len(ownership.bootstrap_claims)} bootstrap resource claims exist without Argo CD tracking metadata",
    )


def gate_certificates_internal(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    for name in ("cert-manager", "cert-manager-cainjector", "cert-manager-webhook"):
        deployment = _get_json(
            context,
            f"/apis/apps/v1/namespaces/cert-manager/deployments/{name}",
        )
        if deployment is None:
            problems.append(f"deployment/cert-manager/{name} missing")
        elif not _replicas_ready(deployment) or not _has_condition(
            deployment, "Available"
        ):
            problems.append(f"deployment/cert-manager/{name} is not available")
    certificate = _get_json(
        context,
        "/apis/cert-manager.io/v1/namespaces/external-secrets/certificates/bitwarden-tls-certs",
    )
    if certificate is None:
        problems.append("certificate/external-secrets/bitwarden-tls-certs missing")
    elif not _has_condition(certificate, "Ready"):
        problems.append("certificate/external-secrets/bitwarden-tls-certs is not Ready")
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "cert-manager is available and certificate external-secrets/bitwarden-tls-certs is Ready",
    )


def _parse_rfc3339(value: Any) -> datetime | None:
    if not _is_rfc3339(value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _check_sdk_server(context: Evaluation, problems: list[str]) -> None:
    sdk_server = _get_json(
        context,
        "/apis/apps/v1/namespaces/external-secrets/deployments/bitwarden-sdk-server",
        "Deployment bitwarden-sdk-server",
    )
    if sdk_server is None:
        problems.append(
            "deployment/external-secrets/bitwarden-sdk-server missing"
        )
    elif not _replicas_ready(sdk_server) or not _has_condition(
        sdk_server, "Available"
    ):
        sdk_status = _status(sdk_server)
        desired = _spec(sdk_server).get("replicas", 1)
        ready = sdk_status.get("readyReplicas", 0)
        available = sdk_status.get("availableReplicas", ready)
        available_condition = (
            "True" if _has_condition(sdk_server, "Available") else "not True"
        )
        problems.append(
            "deployment/external-secrets/bitwarden-sdk-server is not available "
            f"(desired replicas {desired}, ready {ready}, available {available}, "
            f"Available condition {available_condition})"
        )


def _check_store_and_canary(
    context: Evaluation,
    problems: list[str],
    *,
    store_name: str,
    canary_name: str,
) -> None:
    store = _get_json(
        context,
        f"/apis/external-secrets.io/v1/clustersecretstores/{store_name}",
        f"ClusterSecretStore {store_name}",
    )
    if store is None:
        problems.append(f"ClusterSecretStore {store_name} missing")
    elif not _has_condition(store, "Ready"):
        problems.append(f"ClusterSecretStore {store_name} is not Ready")
    _check_synced_secret(context, problems, "external-secrets", canary_name)


def _check_synced_secret(
    context: Evaluation, problems: list[str], namespace: str, name: str
) -> dict[str, Any] | None:
    """Judge a sync by the ExternalSecret's status; the Secret is never read."""
    label = f"ExternalSecret {namespace}/{name}"
    secret = _get_json(
        context,
        f"/apis/external-secrets.io/v1/namespaces/{namespace}/externalsecrets/{name}",
        label,
    )
    if secret is None:
        problems.append(f"{label} missing")
        return None
    if not _has_condition(secret, "Ready"):
        problems.append(f"{label} is not Ready")
    refresh_time = _parse_rfc3339(_status(secret).get("refreshTime"))
    if refresh_time is None:
        problems.append(f"{label} has no valid refreshTime")
        return secret
    age = context.now() - refresh_time
    if age < timedelta(0):
        problems.append(f"{label} refreshTime is in the future")
    elif age > timedelta(hours=2):
        problems.append(f"{label} last synced more than 2 hours ago")
    return secret


def gate_store_platform(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    _check_sdk_server(context, problems)
    _check_store_and_canary(
        context,
        problems,
        store_name="bitwarden-platform",
        canary_name="platform-canary",
    )
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "deployment/external-secrets/bitwarden-sdk-server is available; ClusterSecretStore bitwarden-platform is Ready and ExternalSecret external-secrets/platform-canary synced within the last two hours",
    )


def gate_store_mouseion(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    _check_sdk_server(context, problems)
    _check_store_and_canary(
        context,
        problems,
        store_name="bitwarden-mouseion",
        canary_name="mouseion-canary",
    )
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "deployment/external-secrets/bitwarden-sdk-server is available; ClusterSecretStore bitwarden-mouseion is Ready and ExternalSecret external-secrets/mouseion-canary synced within the last two hours",
    )


def _untracked(obj: dict[str, Any], group: str, kind: str) -> list[str]:
    """The boundary Application must be what applied the object."""
    name = _name(obj)
    expected = (
        f"{MOUSEION_BOUNDARY_APPLICATION}:{group}/{kind}:{MOUSEION_NAMESPACE}/{name}"
    )
    if _annotations(obj).get("argocd.argoproj.io/tracking-id") == expected:
        return []
    return [
        f"{kind} {name} is not tracked by Application {MOUSEION_BOUNDARY_APPLICATION}"
    ]


def _mouseion_boundary_application_problems(context: Evaluation) -> list[str]:
    name = MOUSEION_BOUNDARY_APPLICATION
    application = _get_json(
        context,
        f"/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/{name}",
        f"Application {name}",
    )
    if application is None:
        return [f"Application argocd/{name} not found"]
    spec = _spec(application)
    source = spec.get("source")
    if spec.get("project") != "platform" or "sources" in spec or not (
        isinstance(source, dict)
        and source.get("repoURL") == EXPECTED_REPOSITORY_URL
        and source.get("path") == f"components/{name}"
    ):
        return [
            f"Application {name} is not of project platform with the platform "
            f"repository path components/{name}"
        ]
    return []


def _mouseion_object_problems(context: Evaluation) -> list[str]:
    problems: list[str] = []
    for kind, path, field, expected in (
        (
            "ResourceQuota",
            f"{_MOUSEION_PATH}/resourcequotas",
            "hard",
            MOUSEION_QUOTA,
        ),
        ("LimitRange", f"{_MOUSEION_PATH}/limitranges", "limits", MOUSEION_LIMITS),
    ):
        items = _list_items(context, path, f"{kind}s")
        # The whole spec: a scoped quota would not hold every Pod.
        if [_spec(item) for item in items] != [{field: expected}]:
            problems.append(f"namespace does not hold exactly the declared {kind}")
        for item in items:
            problems.extend(_untracked(item, "", kind))
    account = _get_json(
        context,
        f"{_MOUSEION_PATH}/serviceaccounts/{MOUSEION_SERVICE_ACCOUNT}",
        "ServiceAccount",
    )
    name = f"{MOUSEION_NAMESPACE}/{MOUSEION_SERVICE_ACCOUNT}"
    if account is not None:
        problems.extend(_untracked(account, "", "ServiceAccount"))
    if account is None:
        problems.append(f"ServiceAccount {name} not found")
    elif account.get("automountServiceAccountToken") is not False:
        problems.append(f"ServiceAccount {name} does not turn token automount off")
    if account is not None and account.get("imagePullSecrets"):
        problems.append(f"ServiceAccount {name} names an image pull Secret")
    policy = _get_json(
        context,
        f"/apis/cilium.io/v2/namespaces/{MOUSEION_NAMESPACE}"
        "/ciliumnetworkpolicies/default-deny",
        "CiliumNetworkPolicy default-deny",
    )
    if policy is None:
        problems.append("CiliumNetworkPolicy default-deny not found")
        return problems
    problems.extend(_untracked(policy, "cilium.io", "CiliumNetworkPolicy"))
    if _spec(policy) != MOUSEION_DEFAULT_DENY or "specs" in policy:
        problems.append(
            "CiliumNetworkPolicy default-deny does not deny all ingress and egress"
        )
    return problems


def _mouseion_dry_run_problems(context: Evaluation) -> list[str]:
    problems: list[str] = []
    # Each refused Pod must be refused by the check it tests.
    refusals = {
        "privileged": ("a privileged Pod", "Pod Security"),
        "five-cpu": ("a 5-CPU container", "LimitRange container CPU maximum"),
    }
    for label, method, path, body in mouseion_dry_run_probes(new_absent_name()):
        response = context.probe(method, path, body)
        status = response.status
        cause = _admission_refusal(status, response.body)
        # An unexplained 403 is this credential's refusal, not the Pod's.
        if status == 401 or status >= 500 or (status == 403 and cause is None):
            raise ClusterUnreachable(f"{label} dry run returned HTTP {status}")
        if label in refusals:
            subject, expected = refusals[label]
            if status in (200, 201):
                problems.append(f"dry run admitted {subject}")
            elif cause is None:
                problems.append(
                    f"dry run of {subject} returned HTTP {status}, not a refusal"
                )
            elif cause != expected:
                problems.append(
                    f"dry run of {subject} was refused by {cause}, not {expected}"
                )
            continue
        if status not in (200, 201):
            problems.append(
                f"dry run refused a compliant Pod by {cause or 'the API'} "
                f"(HTTP {status})"
            )
            continue
        try:
            admitted = response.body["spec"]
            container = admitted["containers"][0]
            resources = container.get("resources")
            security = (
                admitted.get("securityContext"),
                container.get("securityContext"),
            )
        except (KeyError, IndexError, TypeError, AttributeError):
            resources = security = None
        sent = body["spec"]
        if security != (
            sent["securityContext"],
            sent["containers"][0]["securityContext"],
        ):
            problems.append("dry run changed the compliant Pod's securityContext")
        if resources != {
            "requests": MOUSEION_DEFAULT_REQUESTS,
            "limits": MOUSEION_DEFAULT_LIMITS,
        }:
            problems.append("dry run did not apply the container defaults")
    return problems


def _is_default_grant(
    context: Evaluation, kind: str, binding: dict[str, Any]
) -> bool:
    """Whether a binding is one of the API server's, judged by what it grants."""
    name = _name(binding)
    role = binding.get("roleRef")
    if (
        kind != "ClusterRoleBinding"
        or name not in DEFAULT_GROUP_GRANTS
        or not isinstance(role, dict)
        or (role.get("kind"), role.get("name")) != ("ClusterRole", name)
    ):
        return False
    document = _get_json(
        context,
        f"/apis/rbac.authorization.k8s.io/v1/clusterroles/{name}",
        f"ClusterRole {name}",
    )
    if document is None:
        return False
    resources, urls = DEFAULT_GROUP_GRANTS[name]
    for rule in _objects(document.get("rules"), f"ClusterRole {name} rules"):
        try:
            if "nonResourceURLs" in rule:
                within = (
                    set(rule) <= {"nonResourceURLs", "verbs"}
                    and set(rule["verbs"]) <= {"get"}
                    and set(rule["nonResourceURLs"]) <= urls
                )
            else:
                within = {
                    (group, resource, verb)
                    for group in rule["apiGroups"]
                    for resource in rule["resources"]
                    for verb in rule["verbs"]
                } <= resources
        except (KeyError, TypeError) as error:
            raise ClusterUnreachable(f"malformed ClusterRole {name} rules") from error
        if not within:
            return False
    return True


def _mouseion_permission_problems(context: Evaluation) -> list[str]:
    problems: list[str] = []
    allowed = [
        _access_action(verb, group, resource, subresource)
        + (f" in {namespace}" if namespace else "")
        for namespace, verb, group, resource, subresource in MOUSEION_REFUSED
        if _may(
            context,
            verb,
            group,
            resource,
            subresource,
            user=MOUSEION_USER,
            groups=MOUSEION_GROUPS,
            namespace=namespace,
        )
    ]
    if allowed:
        problems.append(f"{MOUSEION_USER} is allowed: " + _summarize(allowed))
    # A grant on one name escapes the reviews, so look at the bindings too.
    named: list[str] = []
    for path, kind in (
        (ROLE_BINDINGS_PATH, "RoleBinding"),
        (CLUSTER_ROLE_BINDINGS_PATH, "ClusterRoleBinding"),
    ):
        for binding in _list_items(context, path, f"{kind}s"):
            subjects = binding.get("subjects") or []
            if not isinstance(subjects, list) or not all(
                isinstance(subject, dict) for subject in subjects
            ):
                raise ClusterUnreachable(f"malformed {kind} subjects")
            own = any(
                (subject.get("kind") == "User" and subject.get("name") == MOUSEION_USER)
                or (
                    subject.get("kind") == "Group"
                    and subject.get("name")
                    == f"system:serviceaccounts:{MOUSEION_NAMESPACE}"
                )
                or (
                    subject.get("kind") == "ServiceAccount"
                    and subject.get("name") == MOUSEION_SERVICE_ACCOUNT
                    and (subject.get("namespace") or _namespace(binding))
                    == MOUSEION_NAMESPACE
                )
                for subject in subjects
            )
            shared = any(
                subject.get("kind") == "Group"
                and subject.get("name") in MOUSEION_GROUPS
                for subject in subjects
            )
            if own or (shared and not _is_default_grant(context, kind, binding)):
                namespace = _namespace(binding)
                prefix = f"{namespace}/" if namespace else ""
                named.append(f"{kind} {prefix}{_name(binding)}")
    if named:
        problems.append(f"{MOUSEION_USER} is granted by " + _summarize(sorted(named)))
    return problems


def _mouseion_boundary_problems(context: Evaluation) -> list[str]:
    namespace = _get_json(context, _MOUSEION_PATH, "Namespace mouseion")
    if namespace is None:
        return [f"Namespace {MOUSEION_NAMESPACE} not found"]
    labels = _labels(namespace)
    problems: list[str] = []
    wrong = [key for key, value in MOUSEION_LABELS.items() if labels.get(key) != value]
    if wrong:
        problems.append("Namespace labels wrong or missing: " + _summarize(wrong))
    problems.extend(_mouseion_boundary_application_problems(context))
    problems.extend(_untracked(namespace, "", "Namespace"))
    problems.extend(_mouseion_object_problems(context))
    problems.extend(_mouseion_dry_run_problems(context))
    problems.extend(_mouseion_permission_problems(context))
    return problems


def gate_mouseion_active(context: Evaluation) -> tuple[bool, str]:
    problems = _mouseion_boundary_problems(context)
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "Application mouseion-boundary owns Namespace mouseion, active with "
        "Gateway access, with the declared labels, quota, container limits, "
        "tokenless ServiceAccount and default deny; dry runs were refused by Pod "
        "Security (privileged) and the LimitRange CPU maximum (5 CPUs) and "
        f"applied the defaults; {MOUSEION_USER} is refused all "
        f"{len(MOUSEION_REFUSED)} reviewed actions and no binding beyond the "
        "default self-service grants reaches it",
    )


_POLICY_PEERS = {
    "ingress": ("fromEndpoints", "fromEntities", "fromCIDR", "fromCIDRSet"),
    "egress": ("toEndpoints", "toEntities", "toCIDR", "toCIDRSet", "toFQDNs"),
}


def _objects(value: Any, what: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ClusterUnreachable(f"malformed {what}")
    return value


def _field_names(value: dict[str, Any]) -> str:
    return ", ".join(sorted(map(str, value))) or "nothing"


def _opaque(kind: str, value: Any, fields: dict[str, Any]) -> Term:
    """A part no declared connection has: report its field names only."""
    return Term(f"{kind} with {_field_names(fields)}", json.dumps(value, sort_keys=True))


def _policy_selector(selector: Any) -> Term:
    """The Mouseion component an endpoint selector names, or the selector."""
    if not isinstance(selector, dict):
        raise ClusterUnreachable("malformed CiliumNetworkPolicy selector")
    labels = selector.get("matchLabels") or {}
    if not isinstance(labels, dict):
        raise ClusterUnreachable("malformed CiliumNetworkPolicy matchLabels")
    labels = {
        key.removeprefix("k8s:").removeprefix("any:"): value
        for key, value in labels.items()
    }
    # A namespaced policy selects in its own namespace anyway.
    if labels.get("io.kubernetes.pod.namespace") == MOUSEION_NAMESPACE:
        del labels["io.kubernetes.pod.namespace"]
    if set(selector) <= {"matchLabels"}:
        for component in MOUSEION_EGRESS_HOSTS:
            if labels == {
                "app.kubernetes.io/name": "mouseion",
                "app.kubernetes.io/component": component,
            }:
                return Term(component)
        if labels == _MOUSEION_DNS_LABELS:
            return Term("kube-dns")
        if not labels:
            return Term("{}")
        return _opaque("selector", labels, labels)
    return _opaque("selector", {**selector, "matchLabels": labels}, selector)


def _policy_peers(field: str, value: Any) -> list[Term]:
    if field.endswith("Endpoints"):
        return [_policy_selector(item) for item in _objects(value, field)]
    if not isinstance(value, list):
        raise ClusterUnreachable(f"malformed {field}")
    if field.endswith("Entities"):
        return [Term(f"entity {item}") for item in value]
    if field.endswith("CIDR"):
        return [Term(str(item)) for item in value]
    key = "cidr" if field.endswith("CIDRSet") else "matchName"
    prefix = "" if key == "cidr" else "name "
    return [
        Term(f"{prefix}{item[key]}")
        if set(item) == {key}
        else _opaque(field, item, item)
        for item in _objects(value, field)
    ]


def _policy_ports(value: Any) -> list[Term]:
    ports: list[Term] = []
    for entry in _objects(value, "toPorts"):
        # L7 rules and other restrictions are part of what is allowed.
        extras = {key: item for key, item in entry.items() if key != "ports"}
        for port in _objects(entry.get("ports"), "ports") or [{}]:
            more = {
                **extras,
                **{k: v for k, v in port.items() if k not in ("port", "protocol")},
            }
            text = f"{port.get('port', 'any')}/{port.get('protocol', 'ANY')}"
            exact = ""
            if more:
                exact = _canonical_l7(more)
                if exact in _MOUSEION_DNS_VALUES.values():
                    text += " with DNS rule"
                else:
                    text += f" with {_field_names(more)}"
            ports.append(Term(text, exact))
    return ports or [Term("all ports")]


def _policy_connections(policy: dict[str, Any]) -> tuple[set[Connection], list[str]]:
    """What one CiliumNetworkPolicy allows, and what cannot be compared."""
    name = _name(policy)
    connections: set[Connection] = set()
    problems: list[str] = []
    specs = _objects(policy.get("specs"), "CiliumNetworkPolicy specs")
    if "spec" in policy:
        specs = _objects([policy["spec"]], "CiliumNetworkPolicy spec") + specs
    for spec in specs:
        unknown = set(spec) - {"endpointSelector", "description", *_POLICY_PEERS}
        if unknown:
            problems.append(f"policy {name} uses {_summarize(sorted(unknown))}")
        subject = _policy_selector(spec.get("endpointSelector"))
        for direction, fields in _POLICY_PEERS.items():
            for rule in _objects(spec.get(direction), direction):
                # An empty rule only turns default deny on.
                if not rule:
                    continue
                unknown = set(rule) - {"toPorts", *fields}
                if unknown:
                    problems.append(f"policy {name} uses {_summarize(sorted(unknown))}")
                used = [field for field in fields if field in rule]
                # Cilium rejects most mixtures and would enforce nothing.
                if len(used) > 1:
                    problems.append(f"policy {name} mixes peer kinds in one rule")
                peers = [
                    peer
                    for field in used
                    for peer in _policy_peers(field, rule[field])
                ]
                if not used:
                    peers = [Term("any peer")]
                connections.update(
                    Connection(subject, direction, peer, port)
                    for peer in peers
                    for port in _policy_ports(rule.get("toPorts"))
                )
    return connections, problems


def _certificate_der(pem: Any) -> bytes | None:
    """The DER of a PEM text that holds one certificate and nothing else."""
    match = isinstance(pem, str) and re.fullmatch(
        r"\s*-----BEGIN CERTIFICATE-----([A-Za-z0-9+/=\s]+)"
        r"-----END CERTIFICATE-----\s*",
        pem,
    )
    if not match:
        return None
    try:
        return base64.b64decode("".join(match[1].split()), validate=True)
    except ValueError:
        return None


def gate_mouseion_bindings(context: Evaluation) -> tuple[bool, str]:
    try:
        ca_pem = (context.root / POSTGRESQL_CA_RELATIVE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ClusterUnreachable(
            f"cannot read {POSTGRESQL_CA_RELATIVE}: {type(error).__name__}"
        ) from error
    ca = _certificate_der(ca_pem)
    if ca is None:
        raise ClusterUnreachable(f"{POSTGRESQL_CA_RELATIVE} is not one certificate")
    problems: list[str] = []
    allowed: set[Connection] = set()
    policies = {
        _name(policy): policy
        for policy in _list_items(
            context,
            f"/apis/cilium.io/v2/namespaces/{MOUSEION_NAMESPACE}"
            "/ciliumnetworkpolicies",
            "CiliumNetworkPolicies",
        )
    }
    wrong: list[str] = []
    for name, policy in policies.items():
        connections, unreadable = _policy_connections(policy)
        allowed |= connections
        problems.extend(unreadable)
        if name not in MOUSEION_POLICIES:
            continue
        # A default-deny rule allows nothing, so compare the object itself.
        if connections != MOUSEION_POLICIES[name] or (
            name == "default-deny"
            and (_spec(policy) != MOUSEION_DEFAULT_DENY or "specs" in policy)
        ):
            wrong.append(name)
    for label, difference in (
        ("extra", allowed - MOUSEION_CONNECTIONS),
        ("missing", MOUSEION_CONNECTIONS - allowed),
    ):
        if difference:
            problems.append(
                f"{label}: " + _summarize(sorted(map(str, difference)), limit=2)
            )
    for label, names in (
        ("missing policies", set(MOUSEION_POLICIES) - set(policies)),
        ("unexpected policies", set(policies) - set(MOUSEION_POLICIES)),
        ("policies not as declared", wrong),
    ):
        if names:
            problems.append(f"{label}: " + _summarize(sorted(names), limit=3))
    # Cluster-wide policies apply here too, and the platform project can make none.
    for policy in _list_items(
        context,
        "/apis/cilium.io/v2/ciliumclusterwidenetworkpolicies",
        "CiliumClusterwideNetworkPolicies",
    ):
        problems.append(f"unexpected CiliumClusterwideNetworkPolicy {_name(policy)}")
    # Standard policies add to what the Cilium ones allow.
    for policy in _list_items(
        context,
        f"/apis/networking.k8s.io/v1/namespaces/{MOUSEION_NAMESPACE}/networkpolicies",
        "NetworkPolicies",
    ):
        problems.append(f"unexpected NetworkPolicy {_name(policy)}")
    config_map = _get_json(
        context,
        f"{_MOUSEION_PATH}/configmaps/alexandria-ca",
        "ConfigMap alexandria-ca",
    )
    if config_map is None:
        problems.append(f"ConfigMap {MOUSEION_NAMESPACE}/alexandria-ca not found")
    else:
        data = config_map.get("data")
        held = data.get("ca.crt") if isinstance(data, dict) else None
        if _certificate_der(held) != ca:
            problems.append(
                f"ConfigMap {MOUSEION_NAMESPACE}/alexandria-ca does not hold "
                "the repository CA"
            )
    for hostname, port, postgres in MOUSEION_TLS_SERVERS:
        try:
            context.verify_tls(hostname, port, ca_pem, postgres)
        except TlsCertificateError as error:
            problems.append(str(error))
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        f"the {len(MOUSEION_POLICIES)} declared Cilium policies in mouseion allow "
        f"exactly the declared {len(MOUSEION_CONNECTIONS)} connections and no "
        "cluster-wide policy exists; ConfigMap alexandria-ca holds "
        "the repository CA, which verifies "
        + " and ".join(f"{host}:{port}" for host, port, _ in MOUSEION_TLS_SERVERS),
    )


def gate_mouseion_inputs(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    for name in MOUSEION_EXTERNAL_SECRETS:
        _check_synced_secret(context, problems, MOUSEION_NAMESPACE, name)
    for name, size in MOUSEION_CLAIMS.items():
        label = f"PersistentVolumeClaim {MOUSEION_NAMESPACE}/{name}"
        claim = _get_json(
            context, f"{_MOUSEION_PATH}/persistentvolumeclaims/{name}", label
        )
        if claim is None:
            problems.append(f"{label} missing")
            continue
        if _metadata(claim).get("deletionTimestamp"):
            problems.append(f"{label} is being deleted")
        # A claim stays Pending until a Pod uses it, but a Lost one has no volume.
        if _status(claim).get("phase") == "Lost":
            problems.append(f"{label} is Lost")
        spec = claim.get("spec")
        resources = spec.get("resources") if isinstance(spec, dict) else None
        requests = resources.get("requests") if isinstance(resources, dict) else None
        if not isinstance(requests, dict):
            raise ClusterUnreachable(f"malformed {label}")
        if requests.get("storage") != size:
            problems.append(f"{label} does not request {size}")
        if spec.get("storageClassName") != STORAGE_CLASS_NAME:
            problems.append(f"{label} is not of class {STORAGE_CLASS_NAME}")
        if spec.get("accessModes") != ["ReadWriteOnce"]:
            problems.append(f"{label} is not ReadWriteOnce only")
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "ExternalSecrets "
        + " and ".join(MOUSEION_EXTERNAL_SECRETS)
        + " synced within the last two hours; claims "
        + " and ".join(f"{name} ({size})" for name, size in MOUSEION_CLAIMS.items())
        + f" exist with class {STORAGE_CLASS_NAME}",
    )


class Release(NamedTuple):
    digests: dict[str, str]
    # What the report says was probed.
    summary: str


def _mouseion_release(context: Evaluation) -> Release:
    application = _get_json(
        context,
        "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/root",
        "root Application",
    )
    sync = _status(application).get("sync") if application is not None else None
    revision = sync.get("revision") if isinstance(sync, dict) else None
    if not isinstance(revision, str) or not PLATFORM_REVISION.fullmatch(revision):
        raise GateFailed("root Application has no synchronized commit revision")
    # Otherwise the revision is only the one Argo CD compared with.
    if sync.get("status") != "Synced":
        raise GateFailed("root Application is not Synced")
    status, text = context.release_file(
        MOUSEION_RELEASE_URL.format(revision=revision)
    )
    if status == 404:
        raise GateFailed(
            f"{MOUSEION_RELEASE_PATH} is not in alexandria-platform at the root "
            "Application's revision"
        )
    if status != 200 or not isinstance(text, str):
        raise ClusterUnreachable(f"release file request returned HTTP {status}")
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError:
        raise GateFailed(f"{MOUSEION_RELEASE_PATH} is not YAML") from None
    entries: dict[str, dict[str, Any]] = {}
    for key in ("chart", *MOUSEION_IMAGES):
        entry = document.get(key) if isinstance(document, dict) else None
        entries[key] = entry if isinstance(entry, dict) else {}
    digests: dict[str, str] = {}
    for key, entry in entries.items():
        digest = entry.get("digest")
        if not isinstance(digest, str) or not IMAGE_DIGEST.fullmatch(digest):
            raise GateFailed(f"{MOUSEION_RELEASE_PATH} has no sha256 digest for {key}")
        digests[key] = digest
    versions: dict[str, str] = {}
    for key in ("chart", "dictionary"):
        version = entries[key].get("version")
        if not isinstance(version, str) or not RELEASE_VERSION.fullmatch(version):
            raise GateFailed(f"{MOUSEION_RELEASE_PATH} has no version for {key}")
        versions[key] = version
    pins = "; ".join(
        " ".join(filter(None, (key, versions.get(key), digest)))
        for key, digest in digests.items()
    )
    return Release(digests, f"alexandria-platform {revision}; {pins}")


def _pinned_image(name: str, digest: str) -> str:
    return f"{MOUSEION_IMAGE_REPOSITORY}/{name}@{digest}"


def _observed_image_digest(image_id: Any) -> str | None:
    if not isinstance(image_id, str):
        return None
    match = OBSERVED_IMAGE_DIGEST.search(image_id)
    return match.group(1) if match else None


def _mouseion_deployed_pod_problems(
    pod: dict[str, Any], component: str, release: Release
) -> list[str]:
    name = _name(pod)
    spec = _spec(pod)
    status = _status(pod)
    expected = _pinned_image(component, release.digests[component])
    problems: list[str] = []
    containers = _objects(spec.get("containers"), f"Pod {name} containers")
    init_containers = _objects(
        spec.get("initContainers"), f"Pod {name} initContainers"
    )
    if not containers:
        problems.append(f"{component} Pod {name} has no containers")
    for field, entries, statuses_key in (
        ("container", containers, "containerStatuses"),
        ("initContainer", init_containers, "initContainerStatuses"),
    ):
        statuses = _objects(status.get(statuses_key), f"Pod {name} {statuses_key}")
        by_name = {
            entry.get("name"): entry
            for entry in statuses
            if isinstance(entry.get("name"), str)
        }
        for entry in entries:
            container = entry.get("name")
            label = container if isinstance(container, str) and container else field
            image = entry.get("image")
            if not isinstance(image, str) or not image:
                problems.append(
                    f"{component} Pod {name} {field} {label} has no image"
                )
            elif image != expected:
                problems.append(
                    f"{component} Pod {name} {field} {label} does not run the "
                    f"pinned {component} image"
                )
            observed = (
                by_name.get(container)
                if isinstance(container, str) and container
                else None
            )
            if observed is None:
                problems.append(
                    f"{component} Pod {name} {field} {label} has no "
                    f"{statuses_key} entry"
                )
                continue
            state = observed.get("state")
            running = (
                state.get("running")
                if isinstance(state, dict) and "running" in state
                else None
            )
            if field == "container":
                if not isinstance(running, dict):
                    problems.append(
                        f"{component} Pod {name} container {label} is not running"
                    )
            else:
                terminated = (
                    state.get("terminated") if isinstance(state, dict) else None
                )
                exit_code = (
                    terminated.get("exitCode") if isinstance(terminated, dict) else None
                )
                completed = (
                    isinstance(exit_code, int)
                    and not isinstance(exit_code, bool)
                    and exit_code == 0
                )
                if not isinstance(running, dict) and not completed:
                    problems.append(
                        f"{component} Pod {name} initContainer {label} has not "
                        "completed successfully"
                    )
            image_id = observed.get("imageID")
            if not isinstance(image_id, str) or not image_id:
                problems.append(
                    f"{component} Pod {name} {field} {label} has no observed imageID"
                )
            elif _observed_image_digest(image_id) != release.digests[component]:
                problems.append(
                    f"{component} Pod {name} {field} {label} observed imageID "
                    "does not match the pinned digest"
                )
    if component == "web":
        dictionary = _pinned_image("dictionary", release.digests["dictionary"])
        references: list[str] = []
        volume_names: list[str] = []
        for volume in _objects(spec.get("volumes"), f"Pod {name} volumes"):
            if "image" not in volume:
                continue
            image = volume.get("image")
            if not isinstance(image, dict):
                raise ClusterUnreachable(f"malformed Pod {name} volume image")
            reference = image.get("reference")
            if not isinstance(reference, str) or not reference:
                problems.append(
                    f"web Pod {name} has an image volume without a reference"
                )
            else:
                references.append(reference)
            volume_name = volume.get("name")
            if not isinstance(volume_name, str) or not volume_name:
                problems.append(
                    f"web Pod {name} has an image volume without a name"
                )
            else:
                volume_names.append(volume_name)
        if not references:
            problems.append(f"web Pod {name} has no image volume")
        elif any(reference != dictionary for reference in references):
            problems.append(
                f"web Pod {name} image volume does not use the pinned dictionary image"
            )
        web_containers = [
            container for container in containers if container.get("name") == "web"
        ]
        if not web_containers:
            problems.append(f"web Pod {name} has no web container")
        for container in web_containers:
            mounts = _objects(
                container.get("volumeMounts"), f"Pod {name} web volumeMounts"
            )
            by_name = {
                mount.get("name"): mount
                for mount in mounts
                if isinstance(mount.get("name"), str)
            }
            for volume_name in volume_names:
                mount = by_name.get(volume_name)
                if mount is None:
                    problems.append(
                        f"web Pod {name} does not mount dictionary volume "
                        f"{volume_name}"
                    )
                elif mount.get("readOnly") is not True:
                    problems.append(
                        f"web Pod {name} mounts dictionary volume "
                        f"{volume_name} read-write"
                    )
                elif (
                    not isinstance(mount.get("mountPath"), str)
                    or not mount.get("mountPath")
                ):
                    problems.append(
                        f"web Pod {name} mounts dictionary volume "
                        f"{volume_name} without a mountPath"
                    )
    return problems


def gate_mouseion_deployed(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    name = MOUSEION_APPLICATION
    application = _get_json(
        context,
        f"/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/{name}",
        f"Application {name}",
    )
    if application is None:
        problems.append(f"Application argocd/{name} not found")
    else:
        if _spec(application).get("project") != MOUSEION_NAMESPACE:
            problems.append(
                f"Application {name} is not of project {MOUSEION_NAMESPACE}"
            )
        sync = _status(application).get("sync")
        sync_status = sync.get("status") if isinstance(sync, dict) else None
        if sync_status != "Synced":
            problems.append(f"Application {name} is not Synced")
        health = _status(application).get("health")
        health_status = health.get("status") if isinstance(health, dict) else None
        if health_status != "Healthy":
            problems.append(f"Application {name} is not Healthy")
    for claim_name in MOUSEION_CLAIMS:
        label = f"PersistentVolumeClaim {MOUSEION_NAMESPACE}/{claim_name}"
        claim = _get_json(
            context,
            f"{_MOUSEION_PATH}/persistentvolumeclaims/{claim_name}",
            label,
        )
        if claim is None:
            problems.append(f"{label} missing")
        elif _status(claim).get("phase") != "Bound":
            problems.append(f"{label} is not Bound")
    try:
        pods = _list_items(context, MOUSEION_PODS_PATH, "mouseion Pods")
    except GateFailed as error:
        problems.append(str(error))
        pods = []
    running: dict[str, list[dict[str, Any]]] = {}
    for component in ("web", "nlp"):
        running[component] = [
            pod
            for pod in pods
            if _labels(pod).get(MOUSEION_NAME_LABEL) == MOUSEION_NAMESPACE
            and _labels(pod).get(MOUSEION_COMPONENT_LABEL) == component
            and _status(pod).get("phase") == "Running"
        ]
        if not running[component]:
            problems.append(
                f"no Running {component} Pod in {MOUSEION_NAMESPACE}"
            )
    try:
        release = _mouseion_release(context)
    except GateFailed as error:
        problems.append(str(error))
        release = None
    else:
        context.mouseion_release = release.summary
    if release is not None:
        for component in ("web", "nlp"):
            for pod in running[component]:
                problems.extend(
                    _mouseion_deployed_pod_problems(pod, component, release)
                )
    if problems:
        return False, "; ".join(problems)
    assert release is not None
    return (
        True,
        f"Application {MOUSEION_APPLICATION} in project {MOUSEION_NAMESPACE} is "
        "Synced and Healthy; claims "
        + " and ".join(MOUSEION_CLAIMS)
        + " Bound; Running web and NLP Pods run pinned images at matching "
        "observed digests; web mounts the pinned dictionary image read-only",
    )


def _admission_refusal(status: int, body: Any) -> str | None:
    """Which check on the object refused it, or None for any other refusal."""
    if status == 422:
        return "validation"
    message = body.get("message") if isinstance(body, dict) else None
    if status != 403 or not isinstance(message, str):
        return None
    if "violates PodSecurity" in message:
        return "Pod Security"
    if "exceeded quota" in message or "failed quota" in message:
        return "ResourceQuota"
    if "maximum cpu usage per Container" in message:
        return "LimitRange container CPU maximum"
    if re.search(r"(maximum|minimum) [a-z-]+ usage per (Container|Pod)", message):
        return "LimitRange"
    return None


def _device_label(device: dict[str, Any]) -> str:
    hostname = device.get("hostname")
    if isinstance(hostname, str) and hostname:
        return hostname
    name = device.get("name")
    if isinstance(name, str) and name:
        return name.rstrip(".").split(".", 1)[0]
    return "unknown"


def _device_tags(device: dict[str, Any]) -> set[str]:
    raw = device.get("tags")
    if raw is None:
        return set()
    if not isinstance(raw, list) or not all(
        isinstance(tag, str) and tag for tag in raw
    ):
        raise ClusterUnreachable(
            f"malformed tags for tailnet device {_device_label(device)}"
        )
    return set(raw)


def _device_names(device: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    hostname = device.get("hostname")
    if isinstance(hostname, str) and hostname:
        names.add(hostname.lower())
    name = device.get("name")
    if isinstance(name, str) and name:
        names.add(name.rstrip(".").split(".", 1)[0].lower())
    return names


def _device_routes(device: dict[str, Any], field: str) -> list[str]:
    raw = device.get(field)
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(
        isinstance(route, str) for route in raw
    ):
        raise ClusterUnreachable(
            f"malformed {field} for tailnet device {_device_label(device)}"
        )
    return sorted({route for route in raw if route})


def _operator_oauth_credentials(
    context: Evaluation, problems: list[str]
) -> tuple[str, str] | None:
    secret = _get_json(
        context,
        "/api/v1/namespaces/tailscale/secrets/operator-oauth",
        "Secret tailscale/operator-oauth",
    )
    if secret is None:
        problems.append("Secret tailscale/operator-oauth missing")
        return None
    data = secret.get("data")
    if not isinstance(data, dict):
        raise ClusterUnreachable(
            "malformed Secret tailscale/operator-oauth data"
        )
    client_id = _decode_secret_field(data, "client_id")
    client_secret = _decode_secret_field(data, "client_secret")
    missing = [
        key
        for key, value in (
            ("client_id", client_id),
            ("client_secret", client_secret),
        )
        if not value
    ]
    if missing:
        problems.append(
            "Secret tailscale/operator-oauth is missing " + ", ".join(missing)
        )
        return None
    assert client_id is not None and client_secret is not None
    return client_id, client_secret


def _cluster_device_routes(
    device: dict[str, Any],
) -> tuple[set[str], set[str], list[str], list[str], list[str], list[str]] | None:
    tags = _device_tags(device)
    if not tags & {TAILSCALE_OPERATOR_TAG, TAILSCALE_PROXY_TAG}:
        return None
    allowed_routes = (
        {GATEWAY_ROUTE_ADVERTISED}
        if TAILSCALE_PROXY_TAG in tags
        else set()
    )
    advertised = _device_routes(device, "advertisedRoutes")
    enabled = _device_routes(device, "enabledRoutes")
    unexpected_advertised = [
        route for route in advertised if route not in allowed_routes
    ]
    unexpected_enabled = [
        route for route in enabled if route not in allowed_routes
    ]
    return (
        tags,
        allowed_routes,
        advertised,
        enabled,
        unexpected_advertised,
        unexpected_enabled,
    )


def _check_tailnet_devices(
    devices: list[dict[str, Any]], problems: list[str]
) -> None:
    operator_devices = [
        device
        for device in devices
        if TAILSCALE_OPERATOR_DEVICE in _device_names(device)
    ]
    if not operator_devices:
        problems.append(
            f"tailnet device {TAILSCALE_OPERATOR_DEVICE} missing"
        )
    elif len(operator_devices) > 1:
        # The stopped cluster's device stays in the tailnet until its VMs are
        # deleted. Only an explicit false means offline; a missing or malformed
        # field counts as connected.
        connected = [
            device
            for device in operator_devices
            if device.get("connectedToControl") is not False
        ]
        if not connected:
            problems.append(
                f"tailnet has multiple devices named {TAILSCALE_OPERATOR_DEVICE}, "
                "none of them connected"
            )
        elif len(connected) > 1:
            problems.append(
                f"tailnet has multiple devices named {TAILSCALE_OPERATOR_DEVICE}"
            )
    checked_devices: set[int] = set()
    for device in operator_devices:
        checked_devices.add(id(device))
        tags = _device_tags(device)
        missing = sorted({TAILSCALE_OPERATOR_TAG} - tags)
        extra = sorted(
            tag
            for tag in tags
            if tag != TAILSCALE_OPERATOR_TAG
        )
        if missing:
            problems.append(
                "operator device is missing " + ", ".join(missing)
            )
        if extra:
            problems.append(
                "operator device has unexpected tags: " + ", ".join(extra)
            )
        if device.get("authorized") is not True:
            problems.append("operator device is not authorized")
        advertised = _device_routes(device, "advertisedRoutes")
        enabled = _device_routes(device, "enabledRoutes")
        if advertised:
            problems.append(
                f"operator device advertises routes: {', '.join(advertised)}"
            )
        if enabled:
            problems.append(
                f"operator device has enabled routes: {', '.join(enabled)}"
            )
    for device in devices:
        if id(device) in checked_devices:
            continue
        device_routes = _cluster_device_routes(device)
        if device_routes is None:
            continue
        (
            _tags,
            _allowed_routes,
            _advertised,
            _enabled,
            advertised,
            enabled,
        ) = device_routes
        if advertised:
            problems.append(
                f"cluster device {_device_label(device)} advertises routes: "
                + ", ".join(advertised)
            )
        if enabled:
            problems.append(
                f"cluster device {_device_label(device)} has enabled routes: "
                + ", ".join(enabled)
            )


def gate_tailscale_operator(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    deployment = _get_json(
        context,
        "/apis/apps/v1/namespaces/tailscale/deployments/operator",
        "Deployment tailscale/operator",
    )
    if deployment is None:
        problems.append("deployment/tailscale/operator missing")
    elif not _replicas_ready(deployment) or not _has_condition(
        deployment, "Available"
    ):
        status = _status(deployment)
        desired = _spec(deployment).get("replicas", 1)
        ready = status.get("readyReplicas", 0)
        available = status.get("availableReplicas", ready)
        available_condition = (
            "True" if _has_condition(deployment, "Available") else "not True"
        )
        problems.append(
            "deployment/tailscale/operator is not available "
            f"(desired replicas {desired}, ready {ready}, available {available}, "
            f"Available condition {available_condition})"
        )
    credentials = _operator_oauth_credentials(context, problems)
    if credentials is not None:
        client_id, client_secret = credentials
        devices = context.tailnet_devices(client_id, client_secret)
        _check_tailnet_devices(devices, problems)
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "deployment/tailscale/operator is available; tailnet device tailscale-operator joined with only tag:k8s-operator and no advertised or enabled routes",
    )


def _private_dns_service_address(
    context: Evaluation,
) -> tuple[str | None, str | None]:
    service_name = f"Service {PRIVATE_DNS_NAMESPACE}/{PRIVATE_DNS_SERVICE_NAME}"
    service = _get_json(
        context,
        PRIVATE_DNS_SERVICE_PATH,
        service_name,
    )
    if service is None:
        return None, f"{service_name} missing"
    status = _status(service)
    load_balancer = status.get("loadBalancer")
    if load_balancer is None:
        return None, f"{service_name} has no Tailscale address"
    if not isinstance(load_balancer, dict):
        raise ClusterUnreachable(f"malformed {service_name} status.loadBalancer")
    ingress = load_balancer.get("ingress")
    if ingress is None or ingress == []:
        return None, f"{service_name} has no Tailscale address"
    if not isinstance(ingress, list) or not all(
        isinstance(item, dict) for item in ingress
    ):
        raise ClusterUnreachable(f"malformed {service_name} status.loadBalancer.ingress")
    ipv4_addresses: list[str] = []
    for item in ingress:
        raw_address = item.get("ip")
        if not isinstance(raw_address, str) or not raw_address:
            continue
        try:
            parsed = ipaddress.ip_address(raw_address)
        except ValueError as error:
            raise ClusterUnreachable(
                f"malformed {service_name} Tailscale address"
            ) from error
        if parsed.version == 4:
            ipv4_addresses.append(str(parsed))
    unique = sorted(set(ipv4_addresses))
    if not unique:
        return None, f"{service_name} has no IPv4 Tailscale address"
    if len(unique) != 1:
        return None, f"{service_name} has multiple Tailscale addresses"
    return unique[0], None


def _dns_response(
    context: Evaluation,
    server: str,
    name: str,
    record_type: str,
    transport: str,
) -> dict[str, Any]:
    label = f"{transport} {name} {record_type}"
    response = context.dns_query(server, name, record_type, transport)
    if not isinstance(response, dict):
        raise ClusterUnreachable(f"malformed DNS response for {label}")
    if (
        not isinstance(response.get("rcode"), str)
        or not isinstance(response.get("authoritative"), bool)
        or not isinstance(response.get("recursion_available"), bool)
        or not isinstance(response.get("answers"), list)
    ):
        raise ClusterUnreachable(f"malformed DNS response for {label}")
    for answer in response["answers"]:
        if not isinstance(answer, dict):
            raise ClusterUnreachable(f"malformed DNS answer for {label}")
        if (
            not isinstance(answer.get("name"), str)
            or not isinstance(answer.get("type"), str)
            or not isinstance(answer.get("ttl"), int)
            or isinstance(answer.get("ttl"), bool)
            or not isinstance(answer.get("data"), str)
        ):
            raise ClusterUnreachable(f"malformed DNS answer for {label}")
    return response


def gate_private_dns(context: Evaluation) -> tuple[bool, str]:
    address, address_problem = _private_dns_service_address(context)
    if address is None:
        assert address_problem is not None
        return False, address_problem
    problems: list[str] = []
    expected_owner = f"{PRIVATE_DNS_APP_HOST}."
    for transport in ("udp", "tcp"):
        response = _dns_response(
            context, address, PRIVATE_DNS_APP_HOST, "A", transport
        )
        if response["rcode"] != "NOERROR":
            problems.append(
                f"{transport} {PRIVATE_DNS_APP_HOST} A returned {response['rcode']}"
            )
        else:
            if response["authoritative"] is not True:
                problems.append(
                    f"{transport} {PRIVATE_DNS_APP_HOST} A response was not authoritative"
                )
            if response["recursion_available"] is not False:
                problems.append(
                    f"{transport} {PRIVATE_DNS_APP_HOST} A response offered recursion"
                )
            answers = response["answers"]
            if len(answers) != 1 or answers[0]["type"] != "A":
                problems.append(
                    f"{transport} {PRIVATE_DNS_APP_HOST} A returned {len(answers)} answer(s)"
                )
            else:
                answer = answers[0]
                if answer["name"].lower() != expected_owner:
                    problems.append(
                        f"{transport} {PRIVATE_DNS_APP_HOST} A answered for {answer['name']}"
                    )
                if answer["data"] != PRIVATE_DNS_APP_ADDRESS:
                    problems.append(
                        f"{transport} {PRIVATE_DNS_APP_HOST} A returned an unexpected address"
                    )
                if answer["ttl"] != PRIVATE_DNS_APP_TTL:
                    problems.append(
                        f"{transport} {PRIVATE_DNS_APP_HOST} A returned TTL {answer['ttl']}"
                    )
        response = _dns_response(
            context, address, PRIVATE_DNS_APP_HOST, "AAAA", transport
        )
        if response["rcode"] != "NOERROR":
            problems.append(
                f"{transport} {PRIVATE_DNS_APP_HOST} AAAA returned {response['rcode']}"
            )
        else:
            if response["authoritative"] is not True:
                problems.append(
                    f"{transport} {PRIVATE_DNS_APP_HOST} AAAA response was not authoritative"
                )
            if response["recursion_available"] is not False:
                problems.append(
                    f"{transport} {PRIVATE_DNS_APP_HOST} AAAA response offered recursion"
                )
            if response["answers"]:
                problems.append(
                    f"{transport} {PRIVATE_DNS_APP_HOST} AAAA returned {len(response['answers'])} answer(s) instead of NODATA"
                )
        response = _dns_response(
            context, address, PRIVATE_DNS_OTHER_HOST, "A", transport
        )
        if response["rcode"] != "REFUSED":
            problems.append(
                f"{transport} {PRIVATE_DNS_OTHER_HOST} returned {response['rcode']} instead of REFUSED"
            )
        if response["recursion_available"] is not False:
            problems.append(
                f"{transport} {PRIVATE_DNS_OTHER_HOST} response offered recursion"
            )
        if response["answers"]:
            problems.append(
                f"{transport} {PRIVATE_DNS_OTHER_HOST} returned {len(response['answers'])} answer(s)"
            )
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        f"{PRIVATE_DNS_NAMESPACE}/{PRIVATE_DNS_SERVICE_NAME} answers "
        f"{PRIVATE_DNS_APP_HOST} A {PRIVATE_DNS_APP_ADDRESS} TTL {PRIVATE_DNS_APP_TTL} "
        f"authoritative over UDP and TCP; AAAA NODATA; {PRIVATE_DNS_OTHER_HOST} REFUSED",
    )


def _strip_hcl_comments(text: str) -> str:
    """Remove #, //, and /* */ comments outside double-quoted strings."""
    result: list[str] = []
    index = 0
    length = len(text)
    in_string = False
    while index < length:
        char = text[index]
        if in_string:
            result.append(char)
            if char == "\\" and index + 1 < length:
                result.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            result.append(char)
            index += 1
            continue
        if char == "#":
            newline = text.find("\n", index)
            if newline == -1:
                break
            result.append("\n")
            index = newline + 1
            continue
        if text.startswith("//", index):
            newline = text.find("\n", index)
            if newline == -1:
                break
            result.append("\n")
            index = newline + 1
            continue
        if text.startswith("/*", index):
            closing = text.find("*/", index + 2)
            if closing == -1:
                break
            result.append("\n" * text.count("\n", index, closing + 2))
            index = closing + 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


def _configured_split_dns_address(context: Evaluation) -> str:
    relative = SPLIT_DNS_TFVARS_RELATIVE.as_posix()
    path = context.root / SPLIT_DNS_TFVARS_RELATIVE
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ClusterUnreachable(
            f"cannot read configured split DNS address from {relative}: "
            f"{type(error).__name__}"
        ) from error
    values = SPLIT_DNS_TFVARS_PATTERN.findall(_strip_hcl_comments(text))
    if len(values) != 1:
        raise ClusterUnreachable(
            f"{relative} must set private_dns_address exactly once"
        )
    raw_address = values[0].strip()
    try:
        parsed = ipaddress.ip_address(raw_address)
    except ValueError as error:
        raise ClusterUnreachable(
            f"{relative} private_dns_address is not an IP address"
        ) from error
    if parsed.version != 4:
        raise ClusterUnreachable(
            f"{relative} private_dns_address must be an IPv4 address"
        )
    return str(parsed)


def _resolver_response(
    context: Evaluation, name: str, record_type: str
) -> dict[str, Any]:
    label = f"resolver {name} {record_type}"
    response = context.resolver_query(name, record_type)
    if not isinstance(response, dict):
        raise ClusterUnreachable(f"malformed resolver response for {label}")
    if not isinstance(response.get("rcode"), str) or not isinstance(
        response.get("answers"), list
    ):
        raise ClusterUnreachable(f"malformed resolver response for {label}")
    for answer in response["answers"]:
        if not isinstance(answer, dict):
            raise ClusterUnreachable(f"malformed resolver answer for {label}")
        if (
            not isinstance(answer.get("name"), str)
            or not isinstance(answer.get("type"), str)
            or not isinstance(answer.get("ttl"), int)
            or isinstance(answer.get("ttl"), bool)
            or not isinstance(answer.get("data"), str)
        ):
            raise ClusterUnreachable(f"malformed resolver answer for {label}")
        if answer["type"] == "A":
            try:
                ipaddress.IPv4Address(answer["data"])
            except ValueError as error:
                raise ClusterUnreachable(
                    f"malformed resolver answer for {label}"
                ) from error
    return response


def _resolver_addresses(
    context: Evaluation, host: str
) -> tuple[set[str] | None, str | None]:
    response = _resolver_response(context, host, "A")
    if response["rcode"] != "NOERROR":
        return None, f"system resolver {host} A returned {response['rcode']}"
    addresses: set[str] = set()
    for answer in response["answers"]:
        if answer["type"] != "A":
            return (
                None,
                f"system resolver {host} A returned a {answer['type']} answer",
            )
        addresses.add(answer["data"])
    return addresses, None


def _public_non_app_resolver_problem(host: str, addresses: set[str]) -> str | None:
    if not addresses:
        return f"system resolver {host} A returned no addresses"
    for raw_address in addresses:
        try:
            parsed = ipaddress.IPv4Address(raw_address)
        except ValueError:
            return f"system resolver {host} A returned a malformed address"
        if parsed == ipaddress.IPv4Address(PRIVATE_DNS_APP_ADDRESS):
            return (
                f"system resolver {host} A returned the private app address "
                f"{PRIVATE_DNS_APP_ADDRESS}"
            )
        if not parsed.is_global:
            return f"system resolver {host} A returned a non-public address"
    return None


def gate_split_dns(context: Evaluation) -> tuple[bool, str]:
    configured = _configured_split_dns_address(context)
    live, live_problem = _private_dns_service_address(context)
    mapping = context.split_dns_mapping()
    problems: list[str] = []
    if live is None:
        assert live_problem is not None
        problems.append(live_problem)
    elif live != configured:
        problems.append(
            "configured private DNS address does not match live Service address"
        )
    configured_nameservers = set(mapping.get(SPLIT_DNS_DOMAIN, []))
    if not configured_nameservers:
        problems.append(
            f"effective Tailscale split DNS has no route for {SPLIT_DNS_DOMAIN}"
        )
    elif configured not in configured_nameservers:
        problems.append(
            f"effective Tailscale split DNS mapping for {SPLIT_DNS_DOMAIN} "
            "does not match the configured private DNS address"
        )
    elif configured_nameservers != {configured}:
        problems.append(
            f"effective Tailscale split DNS mapping for {SPLIT_DNS_DOMAIN} "
            "has unexpected nameservers"
        )
    for host in (PRIVATE_DNS_APP_HOST, SPLIT_DNS_APEX_HOST, SPLIT_DNS_OTHER_HOST):
        addresses, problem = _resolver_addresses(context, host)
        if addresses is None:
            assert problem is not None
            problems.append(problem)
        elif host == PRIVATE_DNS_APP_HOST:
            if not addresses:
                problems.append(
                    f"system resolver {host} A returned no addresses "
                    f"instead of {PRIVATE_DNS_APP_ADDRESS}"
                )
            elif addresses != {PRIVATE_DNS_APP_ADDRESS}:
                problems.append(
                    f"system resolver {host} A did not return exactly "
                    f"{PRIVATE_DNS_APP_ADDRESS}"
                )
        else:
            public_problem = _public_non_app_resolver_problem(host, addresses)
            if public_problem is not None:
                problems.append(public_problem)
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "configured private DNS address matches live Service address and the "
        f"effective Tailscale split DNS mapping for {SPLIT_DNS_DOMAIN}; system "
        f"resolver returns {PRIVATE_DNS_APP_ADDRESS} for {PRIVATE_DNS_APP_HOST}; "
        f"{SPLIT_DNS_APEX_HOST} and {SPLIT_DNS_OTHER_HOST} resolve to public "
        "non-app addresses",
    )


def gate_wildcard_certificate(context: Evaluation) -> tuple[bool, str]:
    certificate = _get_json(
        context,
        WILDCARD_CERTIFICATE_PATH,
        "Certificate platform-gateway/wildcard-apps",
    )
    if certificate is None:
        return False, "Certificate platform-gateway/wildcard-apps missing"
    problems: list[str] = []
    if not _has_condition(certificate, "Ready"):
        problems.append("Certificate platform-gateway/wildcard-apps is not Ready")
    spec = _spec(certificate)
    dns_names = spec.get("dnsNames")
    if (
        not isinstance(dns_names, list)
        or WILDCARD_CERTIFICATE_DNS_NAME not in dns_names
    ):
        problems.append(
            "Certificate platform-gateway/wildcard-apps does not cover "
            f"{WILDCARD_CERTIFICATE_DNS_NAME}"
        )
    not_after = _parse_rfc3339(_status(certificate).get("notAfter"))
    if not_after is None:
        problems.append(
            "Certificate platform-gateway/wildcard-apps has no valid notAfter"
        )
    elif not_after - context.now() < WILDCARD_CERTIFICATE_MINIMUM_REMAINING:
        problems.append(
            "Certificate platform-gateway/wildcard-apps has less than 21 days remaining"
        )
    issuer_ref = spec.get("issuerRef")
    issuer_ref = issuer_ref if isinstance(issuer_ref, dict) else {}
    if (
        issuer_ref.get("name") != PRODUCTION_ISSUER_NAME
        or issuer_ref.get("kind") != "Issuer"
        or issuer_ref.get("group") != "cert-manager.io"
    ):
        problems.append(
            "Certificate platform-gateway/wildcard-apps does not reference "
            f"production Issuer {PRODUCTION_ISSUER_NAME}"
        )
    else:
        issuer = _get_json(
            context,
            PRODUCTION_ISSUER_PATH,
            f"Issuer {WILDCARD_CERTIFICATE_NAMESPACE}/{PRODUCTION_ISSUER_NAME}",
        )
        if issuer is None:
            problems.append(
                f"Issuer {WILDCARD_CERTIFICATE_NAMESPACE}/{PRODUCTION_ISSUER_NAME} missing"
            )
        else:
            acme = _spec(issuer).get("acme")
            acme = acme if isinstance(acme, dict) else {}
            if acme.get("server") != PRODUCTION_ACME_SERVER:
                problems.append(
                    f"Issuer {WILDCARD_CERTIFICATE_NAMESPACE}/{PRODUCTION_ISSUER_NAME} "
                    "does not use the Let's Encrypt production ACME server"
                )
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "Certificate platform-gateway/wildcard-apps is Ready, covers "
        f"{WILDCARD_CERTIFICATE_DNS_NAME}, has at least 21 days remaining, and "
        f"uses production Issuer {PRODUCTION_ISSUER_NAME}",
    )


def _gateway_address_problems(
    container: dict[str, Any], field: str
) -> list[str]:
    label = f"Gateway {GATEWAY_NAMESPACE}/{GATEWAY_NAME}"
    addresses = container.get("addresses")
    if addresses is None or addresses == []:
        return [f"{label} has no {field} address"]
    if not isinstance(addresses, list) or not all(
        isinstance(item, dict) for item in addresses
    ):
        raise ClusterUnreachable(f"malformed {label} {field}.addresses")
    values: list[str] = []
    problems: list[str] = []
    for item in addresses:
        value = item.get("value")
        if not isinstance(value, str) or not value:
            raise ClusterUnreachable(
                f"malformed {label} {field}.addresses entry"
            )
        if item.get("type", "IPAddress") != "IPAddress":
            problems.append(
                f"{label} {field} address {value} is not type IPAddress"
            )
        values.append(value)
    if len(values) != 1:
        problems.append(
            f"{label} has {len(values)} {field} addresses: {', '.join(values)}"
        )
    elif values[0] != GATEWAY_ADDRESS:
        problems.append(
            f"{label} {field} address is {values[0]}, expected {GATEWAY_ADDRESS}"
        )
    return problems


def _condition_problem(
    container_label: str,
    condition_type: str,
    conditions: Any,
    generation: int,
    *,
    required: bool,
) -> str | None:
    status = _condition_status_from(conditions, condition_type)
    if status is None:
        if not required:
            return None
        return f"{container_label} is missing {condition_type} condition"
    if status != "True":
        return f"{container_label} {condition_type} condition is {status}"
    if isinstance(conditions, list):
        for condition in conditions:
            if (
                isinstance(condition, dict)
                and condition.get("type") == condition_type
            ):
                if condition.get("observedGeneration") != generation:
                    return (
                        f"{container_label} {condition_type} condition "
                        "observedGeneration is stale (does not match current "
                        "generation)"
                    )
                break
    return None


def gate_gateway(context: Evaluation) -> tuple[bool, str]:
    label = f"Gateway {GATEWAY_NAMESPACE}/{GATEWAY_NAME}"
    gateway = _get_json(context, GATEWAY_PATH, label)
    if gateway is None:
        return False, f"{label} missing"
    generation = _metadata(gateway).get("generation")
    if (
        not isinstance(generation, int)
        or isinstance(generation, bool)
        or generation < 1
    ):
        raise ClusterUnreachable(f"malformed {label} metadata.generation")
    problems: list[str] = []
    conditions = _status(gateway).get("conditions")
    if conditions is not None and not isinstance(conditions, list):
        raise ClusterUnreachable(f"malformed {label} status.conditions")
    for condition in GATEWAY_CONDITIONS:
        problem = _condition_problem(
            label, condition, conditions, generation, required=True
        )
        if problem is not None:
            problems.append(problem)
    if _condition_status_from(conditions, "ResolvedRefs") is not None:
        problem = _condition_problem(
            label, "ResolvedRefs", conditions, generation, required=False
        )
        if problem is not None:
            problems.append(problem)
    spec_listeners = _spec(gateway).get("listeners")
    spec_listener_map: dict[str, tuple[int, str]] = {}
    if not isinstance(spec_listeners, list) or not spec_listeners:
        problems.append(f"{label} spec has no listeners")
    else:
        if not all(isinstance(listener, dict) for listener in spec_listeners):
            raise ClusterUnreachable(f"malformed {label} spec.listeners")
        for listener in spec_listeners:
            name = listener.get("name")
            port = listener.get("port")
            protocol = listener.get("protocol")
            if (
                not isinstance(name, str)
                or not name
                or not isinstance(port, int)
                or isinstance(port, bool)
                or not 1 <= port <= 65535
                or not isinstance(protocol, str)
                or not protocol
            ):
                raise ClusterUnreachable(f"malformed {label} spec listener")
            if name in spec_listener_map:
                raise ClusterUnreachable(
                    f"malformed {label} spec has duplicate listeners"
                )
            spec_listener_map[name] = (port, protocol.upper())
        expected_listener = (
            len(spec_listeners) == 1
            and spec_listeners[0].get("name") == GATEWAY_LISTENER_NAME
            and spec_listeners[0].get("port") == GATEWAY_LISTENER_PORT
            and str(spec_listeners[0].get("protocol", "")).upper()
            == GATEWAY_LISTENER_PROTOCOL
            and spec_listeners[0].get("hostname") == WILDCARD_CERTIFICATE_DNS_NAME
        )
        if not expected_listener:
            problems.append(
                f"{label} spec listeners do not match one {GATEWAY_LISTENER_NAME} "
                f"{GATEWAY_LISTENER_PROTOCOL} listener on port "
                f"{GATEWAY_LISTENER_PORT} for {WILDCARD_CERTIFICATE_DNS_NAME}"
            )
    listeners = _status(gateway).get("listeners")
    if listeners is None or listeners == []:
        problems.append(f"{label} has no status listeners")
    elif not isinstance(listeners, list) or not all(
        isinstance(listener, dict) for listener in listeners
    ):
        raise ClusterUnreachable(f"malformed {label} status.listeners")
    else:
        status_names: list[str] = []
        for index, listener in enumerate(listeners):
            name = listener.get("name")
            if not isinstance(name, str) or not name:
                raise ClusterUnreachable(
                    f"malformed {label} status listener name"
                )
            listener_label = f"{label} listener {name}"
            if name in status_names:
                problems.append(
                    f"{label} has duplicate status listener {name}"
                )
            status_names.append(name)
            if "port" in listener:
                port = listener.get("port")
                expected_port = spec_listener_map.get(name, (None, ""))[0]
                if (
                    not isinstance(port, int)
                    or isinstance(port, bool)
                    or (
                        expected_port is not None
                        and port != expected_port
                    )
                ):
                    problems.append(
                        f"{listener_label} status port does not match spec listener"
                    )
            conditions = listener.get("conditions")
            if conditions is not None and not isinstance(conditions, list):
                raise ClusterUnreachable(
                    f"malformed {listener_label} conditions"
                )
            problem = _condition_problem(
                listener_label,
                "ResolvedRefs",
                conditions,
                generation,
                required=True,
            )
            if problem is not None:
                problems.append(problem)
            if isinstance(conditions, list):
                for condition in conditions:
                    if not isinstance(condition, dict):
                        raise ClusterUnreachable(
                            f"malformed {listener_label} conditions"
                        )
                    condition_type = condition.get("type")
                    if not isinstance(condition_type, str) or not condition_type:
                        raise ClusterUnreachable(
                            f"malformed {listener_label} conditions"
                        )
                    if condition_type == "ResolvedRefs":
                        continue
                    if condition.get("observedGeneration") != generation:
                        named = (
                            condition_type
                            if condition_type in GATEWAY_LISTENER_CONDITIONS
                            else "an unknown"
                        )
                        problems.append(
                            f"{listener_label} {named} condition "
                            "observedGeneration is stale (does not match "
                            "current generation)"
                        )
                    if (
                        condition_type in ("Accepted", "Programmed")
                        and condition.get("status") != "True"
                    ):
                        problems.append(
                            f"{listener_label} {condition_type} condition is "
                            f"{condition.get('status')}"
                        )
        if isinstance(spec_listeners, list) and all(
            isinstance(listener, dict) for listener in spec_listeners
        ):
            if len(listeners) != len(spec_listeners):
                problems.append(
                    f"{label} status listeners do not match spec listeners"
                )
            elif set(status_names) != set(spec_listener_map):
                problems.append(
                    f"{label} status listener names do not match spec listeners"
                )
    problems.extend(_gateway_address_problems(_spec(gateway), "spec"))
    problems.extend(_gateway_address_problems(_status(gateway), "status"))
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        f"{label} is Accepted and Programmed for the current generation; "
        f"every current listener has ResolvedRefs; only address {GATEWAY_ADDRESS}",
    )


def _is_gateway_route_connector(device: dict[str, Any]) -> bool:
    return any(
        name.startswith(GATEWAY_ROUTE_DEVICE_PREFIX)
        for name in _device_names(device)
    )


def _check_gateway_route_tailnet(
    devices: list[dict[str, Any]], problems: list[str]
) -> None:
    qualifying: list[str] = []
    for device in devices:
        device_label = _device_label(device)
        device_routes = _cluster_device_routes(device)
        if device_routes is None:
            if _is_gateway_route_connector(device):
                problems.append(
                    f"gateway-route Connector device {device_label} is not tagged "
                    f"{TAILSCALE_PROXY_TAG}"
                )
                if device.get("authorized") is not True:
                    problems.append(
                        f"gateway-route Connector device {device_label} is not authorized"
                    )
            continue
        (
            tags,
            _allowed_routes,
            advertised,
            enabled,
            unexpected_advertised,
            unexpected_enabled,
        ) = device_routes
        if unexpected_advertised:
            problems.append(
                f"cluster device {device_label} advertises unexpected routes: "
                + ", ".join(unexpected_advertised)
            )
        if unexpected_enabled:
            problems.append(
                f"cluster device {device_label} has unexpected enabled routes: "
                + ", ".join(unexpected_enabled)
            )
        if (
            GATEWAY_ROUTE_ADVERTISED in advertised
            and TAILSCALE_PROXY_TAG not in tags
        ):
            problems.append(
                f"cluster device {device_label} advertises "
                f"{GATEWAY_ROUTE_ADVERTISED} but is not tagged "
                f"{TAILSCALE_PROXY_TAG}"
            )
        if not _is_gateway_route_connector(device):
            if GATEWAY_ROUTE_ADVERTISED in advertised:
                problems.append(
                    f"cluster device {device_label} advertises "
                    f"{GATEWAY_ROUTE_ADVERTISED} but is not a gateway-route Connector device"
                )
            continue
        if TAILSCALE_PROXY_TAG not in tags:
            problems.append(
                f"gateway-route Connector device {device_label} is not tagged "
                f"{TAILSCALE_PROXY_TAG}"
            )
        if device.get("authorized") is not True:
            problems.append(
                f"gateway-route Connector device {device_label} is not authorized"
            )
        if GATEWAY_ROUTE_ADVERTISED not in enabled:
            problems.append(
                f"gateway-route Connector device {device_label} does not enable "
                f"{GATEWAY_ROUTE_ADVERTISED}"
            )
        if (
            TAILSCALE_PROXY_TAG in tags
            and device.get("authorized") is True
            and advertised == [GATEWAY_ROUTE_ADVERTISED]
            and GATEWAY_ROUTE_ADVERTISED in enabled
        ):
            qualifying.append(device_label)
    advertised_anywhere = any(
        _is_gateway_route_connector(device)
        and GATEWAY_ROUTE_ADVERTISED in _device_routes(device, "advertisedRoutes")
        for device in devices
    )
    if not qualifying and not advertised_anywhere:
        problems.append(
            "no gateway-route Connector device advertises "
            f"{GATEWAY_ROUTE_ADVERTISED}"
        )


def gate_gateway_route(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    try:
        https = context.https_get(
            GATEWAY_ADDRESS,
            GATEWAY_ROUTE_HTTPS_PORT,
            GATEWAY_ROUTE_HOST,
            GATEWAY_ROUTE_PATH,
        )
    except TlsCertificateError as error:
        problems.append(
            f"HTTPS {GATEWAY_ROUTE_HOST} via {GATEWAY_ADDRESS}:{GATEWAY_ROUTE_HTTPS_PORT} "
            f"certificate verification failed: {error}"
        )
    else:
        status = https.get("status") if isinstance(https, dict) else None
        if status != GATEWAY_ROUTE_EXPECTED_STATUS:
            problems.append(
                f"HTTPS {GATEWAY_ROUTE_HOST} via {GATEWAY_ADDRESS}:{GATEWAY_ROUTE_HTTPS_PORT} "
                f"returned HTTP {status}, expected {GATEWAY_ROUTE_EXPECTED_STATUS}"
            )
    if context.tcp_connect(GATEWAY_ADDRESS, GATEWAY_ROUTE_HTTP_PORT):
        problems.append(
            f"port {GATEWAY_ROUTE_HTTP_PORT} on {GATEWAY_ADDRESS} accepts connections; "
            "expected it not to accept connections"
        )
    interface = context.route_interface(GATEWAY_ADDRESS)
    if interface is None:
        problems.append(
            f"no route to {GATEWAY_ADDRESS} via a tailscale interface"
        )
    elif not interface.lower().startswith("tailscale"):
        problems.append(
            f"route to {GATEWAY_ADDRESS} does not use a tailscale interface"
        )
    credentials = _operator_oauth_credentials(context, problems)
    if credentials is not None:
        client_id, client_secret = credentials
        devices = context.tailnet_devices(client_id, client_secret)
        _check_gateway_route_tailnet(devices, problems)
    if problems:
        return False, "; ".join(problems)
    assert interface is not None
    return (
        True,
        f"HTTPS {GATEWAY_ROUTE_HOST} via {GATEWAY_ADDRESS}:{GATEWAY_ROUTE_HTTPS_PORT} "
        f"returned {GATEWAY_ROUTE_EXPECTED_STATUS} with a verified certificate; port "
        f"{GATEWAY_ROUTE_HTTP_PORT} does not accept connections; route uses "
        f"{interface}; cluster advertises and enables only "
        f"{GATEWAY_ROUTE_ADVERTISED}",
    )


def _smoke_component_pods(context: Evaluation, component: str) -> list[dict[str, Any]]:
    pods = _list_items(context, SMOKE_PODS_PATH, f"{SMOKE_NAMESPACE} Pods")
    selected: list[dict[str, Any]] = []
    for pod in pods:
        labels = _labels(pod)
        if labels.get(SMOKE_WORKLOAD_LABEL) != SMOKE_WORKLOAD:
            continue
        if labels.get(SMOKE_COMPONENT_LABEL) != component:
            continue
        if _status(pod).get("phase") != "Running" or not _has_condition(pod, "Ready"):
            continue
        selected.append(pod)
    return selected


def _single_smoke_pod(
    context: Evaluation,
    component: str,
    problems: list[str],
    *,
    require_ip: bool = False,
) -> dict[str, Any] | None:
    pods = _smoke_component_pods(context, component)
    if len(pods) != 1:
        problems.append(
            f"expected one Running and Ready {component} Pod in {SMOKE_NAMESPACE}, found {len(pods)}"
        )
        return None
    pod = pods[0]
    name = _name(pod)
    node = _spec(pod).get("nodeName")
    if (
        not isinstance(name, str)
        or not name
        or not isinstance(node, str)
        or not node
    ):
        problems.append(f"{component} Pod is missing its name or Node")
        return None
    ip: str | None = None
    if require_ip:
        raw_ip = _status(pod).get("podIP")
        if not isinstance(raw_ip, str) or not raw_ip:
            problems.append(f"{component} Pod {name} has no podIP")
            return None
        try:
            ip = str(ipaddress.IPv4Address(raw_ip))
        except ValueError:
            problems.append(f"{component} Pod {name} has an invalid podIP")
            return None
    return {"name": name, "node": node, "ip": ip}


def _gateway_host_resolver_problem(context: Evaluation, host: str) -> str | None:
    addresses, problem = _resolver_addresses(context, host)
    if addresses is None:
        return problem
    if addresses != {GATEWAY_ADDRESS}:
        if not addresses:
            return (
                f"system resolver {host} A returned no addresses "
                f"instead of {GATEWAY_ADDRESS}"
            )
        return (
            f"system resolver {host} A did not return exactly "
            f"{GATEWAY_ADDRESS}"
        )
    return None


def _smoke_resolver_problem(context: Evaluation) -> str | None:
    return _gateway_host_resolver_problem(context, SMOKE_HOST)


def gate_mouseion_serving(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    resolver_problem = _gateway_host_resolver_problem(context, MOUSEION_HOST)
    if resolver_problem is not None:
        problems.append(resolver_problem)
    try:
        response = context.https_get(
            GATEWAY_ADDRESS,
            MOUSEION_HTTPS_PORT,
            MOUSEION_HOST,
            MOUSEION_LOGIN_PATH,
        )
    except TlsCertificateError as error:
        problems.append(
            f"HTTPS {MOUSEION_HOST} via {GATEWAY_ADDRESS}:{MOUSEION_HTTPS_PORT} "
            f"certificate verification failed: {error}"
        )
    except ConnectionFailed as error:
        problems.append(
            f"HTTPS {MOUSEION_HOST} via {GATEWAY_ADDRESS}:{MOUSEION_HTTPS_PORT} "
            f"connection failed: {error}"
        )
    else:
        if not isinstance(response, dict):
            raise ClusterUnreachable("malformed HTTPS probe response")
        status = response.get("status")
        if not isinstance(status, int) or isinstance(status, bool):
            raise ClusterUnreachable("malformed HTTPS probe response")
        if status != 200:
            problems.append(
                f"HTTPS {MOUSEION_HOST} via {GATEWAY_ADDRESS}:{MOUSEION_HTTPS_PORT}"
                f"{MOUSEION_LOGIN_PATH} returned HTTP {status}, expected 200"
            )
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        f"system resolver {MOUSEION_HOST} returned {GATEWAY_ADDRESS}; HTTPS "
        f"{MOUSEION_HOST}{MOUSEION_LOGIN_PATH} via "
        f"{GATEWAY_ADDRESS}:{MOUSEION_HTTPS_PORT} returned 200 with a verified "
        "certificate",
    )


def _smoke_dial_path(host: str, port: int, protocol: str | None = None) -> str:
    params = [("host", host), ("port", str(port))]
    if protocol is not None:
        params.append(("protocol", protocol))
    params.append(("request", "hostname"))
    return f"{SMOKE_PATH}?{urllib.parse.urlencode(params)}"


def _smoke_dial(
    context: Evaluation,
    host: str,
    port: int,
    *,
    protocol: str | None = None,
    label: str | None = None,
) -> tuple[list[str] | None, list[str] | None, str | None]:
    path = _smoke_dial_path(host, port, protocol)
    display = label or f"front /dial to {host}:{port}"
    try:
        response = context.https_get(
            GATEWAY_ADDRESS, SMOKE_HTTPS_PORT, SMOKE_HOST, path
        )
    except TlsCertificateError as error:
        return (
            None,
            None,
            f"HTTPS {SMOKE_HOST} via {GATEWAY_ADDRESS}:{SMOKE_HTTPS_PORT} "
            f"certificate verification failed: {error}",
        )
    if not isinstance(response, dict):
        raise ClusterUnreachable("malformed HTTPS probe response")
    status = response.get("status")
    if status != 200:
        return (
            None,
            None,
            f"{display} returned HTTP {status}, expected 200",
        )
    body = response.get("body")
    if not isinstance(body, str):
        raise ClusterUnreachable("malformed HTTPS probe response body")
    try:
        document = json.loads(body)
    except json.JSONDecodeError as error:
        raise ClusterUnreachable(f"{display} returned invalid JSON") from error
    if not isinstance(document, dict):
        raise ClusterUnreachable(f"{display} did not return a JSON object")
    responses = document.get("responses", [])
    errors = document.get("errors", [])
    if not isinstance(responses, list) or not all(
        isinstance(item, str) for item in responses
    ):
        raise ClusterUnreachable(f"{display} responses field is malformed")
    if not isinstance(errors, list) or not all(
        isinstance(item, str) for item in errors
    ):
        raise ClusterUnreachable(f"{display} errors field is malformed")
    return responses, errors, None


def _dial_denial_problem(
    label: str,
    target: str,
    responses: list[str],
    errors: list[str],
) -> str | None:
    if responses:
        return f"{label} unexpectedly reached {target}"
    if not errors:
        return f"{label} to {target} returned no result"
    for error in errors:
        lowered = error.lower()
        if any(marker in lowered for marker in DIAL_PROTOCOL_FAILURE_MARKERS):
            return (
                f"{label} to {target} failed with a protocol error instead of a "
                "network-policy denial"
            )
        if not any(marker in lowered for marker in DIAL_NETWORK_FAILURE_MARKERS):
            return (
                f"{label} to {target} failed without a network-policy denial "
                "signature"
            )
    return None


def gate_smoke_path(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    resolver_problem = _smoke_resolver_problem(context)
    if resolver_problem is not None:
        problems.append(resolver_problem)
    front = _single_smoke_pod(context, SMOKE_FRONT, problems)
    back = _single_smoke_pod(context, SMOKE_BACK, problems)
    if (
        front is not None
        and back is not None
        and front["node"] == back["node"]
    ):
        problems.append(
            f"front Pod {front['name']} and back Pod {back['name']} run on the "
            f"same Node {front['node']}"
        )
    responses, errors, dial_problem = _smoke_dial(
        context,
        SMOKE_BACK,
        SMOKE_BACK_PORT,
        label="front /dial to back Pod",
    )
    if dial_problem is not None:
        problems.append(dial_problem)
    else:
        assert responses is not None and errors is not None
        expected = back["name"] if back is not None else None
        if errors:
            problems.append("front /dial reported errors")
        if expected is not None and responses != [expected]:
            if responses:
                problems.append(
                    "front /dial returned an unexpected response instead of "
                    f"back Pod {expected}"
                )
            else:
                problems.append(
                    f"front /dial did not reach back Pod {expected}"
                )
    if problems:
        return False, "; ".join(problems)
    assert front is not None and back is not None
    return (
        True,
        f"system resolver {SMOKE_HOST} returned {GATEWAY_ADDRESS}; HTTPS with a "
        f"verified certificate reached back Pod {back['name']} on Node "
        f"{back['node']} from front Pod {front['name']} on Node {front['node']}",
    )


def gate_smoke_denials(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    resolver_problem = _smoke_resolver_problem(context)
    if resolver_problem is not None:
        problems.append(resolver_problem)
    back = _single_smoke_pod(context, SMOKE_BACK, problems, require_ip=True)
    if back is not None:
        responses, errors, dial_problem = _smoke_dial(
            context,
            SMOKE_BACK,
            SMOKE_BACK_PORT,
            label=f"positive-control front /dial to back Pod {back['name']}",
        )
        if dial_problem is not None:
            problems.append(dial_problem)
        else:
            assert responses is not None and errors is not None
            if errors:
                problems.append("positive-control front /dial reported errors")
            elif responses != [back["name"]]:
                if responses:
                    problems.append(
                        "positive-control front /dial returned an unexpected "
                        f"response instead of back Pod {back['name']}"
                    )
                else:
                    problems.append(
                        f"positive-control front /dial did not reach back Pod "
                        f"{back['name']}"
                    )
    responses, errors, dial_problem = _smoke_dial(
        context, SMOKE_INTERNET_HOST, SMOKE_INTERNET_PORT
    )
    if dial_problem is not None:
        problems.append(dial_problem)
    else:
        assert responses is not None and errors is not None
        denial_problem = _dial_denial_problem(
            "front /dial",
            f"{SMOKE_INTERNET_HOST}:{SMOKE_INTERNET_PORT}",
            responses,
            errors,
        )
        if denial_problem is not None:
            problems.append(denial_problem)
    if back is not None:
        assert back["ip"] is not None
        responses, errors, dial_problem = _smoke_dial(
            context,
            back["ip"],
            SMOKE_BACK_UNDECLARED_PORT,
            protocol="udp",
            label=f"front /dial to back Pod {back['name']} on undeclared port "
            f"{SMOKE_BACK_UNDECLARED_PORT}",
        )
        if dial_problem is not None:
            problems.append(dial_problem)
        else:
            assert responses is not None and errors is not None
            denial_problem = _dial_denial_problem(
                "front /dial",
                f"back Pod {back['name']} on undeclared port "
                f"{SMOKE_BACK_UNDECLARED_PORT}",
                responses,
                errors,
            )
            if denial_problem is not None:
                problems.append(denial_problem)
    if context.tcp_connect(GATEWAY_ADDRESS, GATEWAY_ROUTE_HTTP_PORT):
        problems.append(
            f"port {GATEWAY_ROUTE_HTTP_PORT} on {GATEWAY_ADDRESS} accepts "
            "connections; expected it not to accept connections"
        )
    if problems:
        return False, "; ".join(problems)
    assert back is not None
    return (
        True,
        f"system resolver {SMOKE_HOST} returned {GATEWAY_ADDRESS}; allowed "
        f"/dial reached back Pod {back['name']}; denials to "
        f"{SMOKE_INTERNET_HOST}:{SMOKE_INTERNET_PORT} and back port "
        f"{SMOKE_BACK_UNDECLARED_PORT} failed at network layer; port "
        f"{GATEWAY_ROUTE_HTTP_PORT} on {GATEWAY_ADDRESS} does not accept "
        "connections",
    )


def gate_node_firewall(context: Evaluation) -> tuple[bool, str]:
    unanswered_nodes: list[str] = []
    problems: list[str] = []
    node_rules = NODE_FIREWALL_RULES
    for address, rules in node_rules.items():
        required = rules["required"]
        forbidden = rules["forbidden"]
        answers = {
            port: context.tcp_connect(
                address, port, timeout=NODE_FIREWALL_PROBE_TIMEOUT
            )
            for port in (*required, *forbidden)
        }
        # An open forbidden port is a failure even on an otherwise silent Node.
        if not any(answers.values()):
            unanswered_nodes.append(address)
            continue
        parts: list[str] = []
        silent_required = [
            str(port) for port in required if not answers[port]
        ]
        if silent_required:
            parts.append(
                f"required {', '.join(silent_required)} did not answer"
            )
        answering_forbidden = [
            str(port) for port in forbidden if answers[port]
        ]
        if answering_forbidden:
            parts.append(
                "answered forbidden " + ", ".join(answering_forbidden)
            )
        if parts:
            problems.append(f"{address}: " + "; ".join(parts))
    if unanswered_nodes:
        unanswered = (
            "no required port answered on Node(s) "
            + ", ".join(unanswered_nodes)
            + "; Node may be off"
        )
        if not problems:
            raise ClusterUnreachable(unanswered)
        problems.append(unanswered)
    if problems:
        return False, "; ".join(problems)
    summary = "; ".join(
        f"{address} answers required {', '.join(str(p) for p in rules['required'])}"
        for address, rules in node_rules.items()
    )
    return True, summary + "; forbidden ports did not answer"


def gate_readonly_role(context: Evaluation) -> tuple[bool, str]:
    wrongly_refused = [
        _access_action(*action)
        for action in READONLY_ALLOWED
        if not _may(context, *action)
    ]
    wrongly_allowed = [
        _access_action(*action)
        for action in READONLY_REFUSED
        if _may(context, *action)
    ]
    problems: list[str] = []
    if wrongly_allowed:
        problems.append("excluded actions allowed: " + _summarize(wrongly_allowed))
    if wrongly_refused:
        problems.append("read actions refused: " + _summarize(wrongly_refused))
    problems.extend(_readonly_binding_problems(context))
    if problems:
        return False, f"user {READONLY_USER}: " + "; ".join(problems)
    return (
        True,
        f"user {READONLY_USER} is allowed all {len(READONLY_ALLOWED)} read actions "
        f"and refused all {len(READONLY_REFUSED)} excluded actions; only "
        f"ClusterRoleBinding {READONLY_BINDING} names it, and no RoleBinding names "
        "every user",
    )


def _readonly_binding_problems(context: Evaluation) -> list[str]:
    """Rights the access reviews cannot see: a grant in one namespace or name."""
    named: list[str] = []
    everyone: list[str] = []
    for path, kind in (
        (ROLE_BINDINGS_PATH, "RoleBinding"),
        (CLUSTER_ROLE_BINDINGS_PATH, "ClusterRoleBinding"),
    ):
        for binding in _list_items(context, path, f"{kind}s"):
            subjects = binding.get("subjects") or []
            if not isinstance(subjects, list) or not all(
                isinstance(subject, dict) for subject in subjects
            ):
                raise ClusterUnreachable(f"malformed {kind} subjects")
            label = f"{kind} {_name(binding)}"
            if kind == "RoleBinding":
                label = f"{kind} {_namespace(binding)}/{_name(binding)}"
            if any(
                subject.get("kind") == "User" and subject.get("name") == READONLY_USER
                for subject in subjects
            ) and label != f"ClusterRoleBinding {READONLY_BINDING}":
                named.append(label)
            if kind == "RoleBinding" and any(
                subject.get("kind") == "Group"
                and subject.get("name")
                in ("system:authenticated", "system:unauthenticated")
                for subject in subjects
            ):
                everyone.append(label)
    problems: list[str] = []
    if named:
        problems.append("also named by " + _summarize(sorted(named)))
    if everyone:
        problems.append("every user is named by " + _summarize(sorted(everyone)))
    return problems


def _grpc_web_problem(answer: dict[str, Any], url: str) -> str | None:
    """Return why an answer is not a successful gRPC-web call, or None."""
    call = f"gRPC-web {ARGOCD_GRPC_WEB_PATH}"
    if answer["status"] != 200:
        return f"{call} returned HTTP {answer['status']}, expected 200"
    if not answer["content_type"].lower().startswith("application/grpc-web"):
        return f"{call} did not return a gRPC-web answer"
    body: bytes = answer["body"]
    message = b""
    grpc_status: str | None = None
    while body:
        length = int.from_bytes(body[1:GRPC_WEB_HEADER_LENGTH], "big")
        end = GRPC_WEB_HEADER_LENGTH + length
        if len(body) < end:
            return f"{call} returned a truncated answer"
        frame = body[GRPC_WEB_HEADER_LENGTH:end]
        if body[0] & GRPC_WEB_TRAILER_FLAG:
            for line in frame.decode("latin-1").splitlines():
                name, _, value = line.partition(":")
                if name.strip().lower() == "grpc-status":
                    grpc_status = value.strip()
        elif frame:
            message = frame
        body = body[end:]
    if grpc_status != "0":
        name = "missing"
        if grpc_status is not None:
            number = int(grpc_status) if grpc_status in map(str, GRPC_STATUS_NAMES) else None
            name = GRPC_STATUS_NAMES.get(number, "unknown")
        return f"{call} ended with gRPC status {name}, expected OK"
    if _protobuf_string(message, 1) != url:
        return f"{call} did not return settings with the URL {url}"
    return None


def _protobuf_string(message: bytes, number: int) -> str | None:
    """Return one string field of a protobuf message, or None."""
    position = 0

    def varint() -> int:
        nonlocal position
        value = shift = 0
        while True:
            byte = message[position]
            position += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return value

    try:
        while position < len(message):
            tag = varint()
            field, wire_type = tag >> 3, tag & 7
            if wire_type == 0:
                varint()
                continue
            if wire_type == 2:
                length = varint()
            elif wire_type in (1, 5):
                length = 8 if wire_type == 1 else 4
            else:
                return None
            if position + length > len(message):
                return None
            if field == number and wire_type == 2:
                return message[position : position + length].decode("utf-8")
            position += length
    except (IndexError, UnicodeDecodeError):
        pass
    return None


def _declared_argocd(context: Evaluation) -> dict[str, Any]:
    """The argocd-cm and argocd-rbac-cm settings the bootstrap play declares."""
    try:
        play = yaml.safe_load(
            (context.root / ARGOCD_PLAYBOOK_RELATIVE).read_text(encoding="utf-8")
        )[0]
        configs = play["vars"]["argocd_values"]["configs"]

        def render(value: str) -> str:
            return re.sub(
                r"\{\{ *(\w+) *\}\}",
                lambda match: str(context.variables()[match[1]]),
                value,
            )

        return {
            "url": configs["cm"]["url"],
            "dex": yaml.safe_load(configs["cm"]["dex.config"]),
            "rbac": {key: render(value) for key, value in configs["rbac"].items()},
        }
    except (OSError, yaml.YAMLError, AttributeError, KeyError, IndexError, TypeError) as error:
        raise ClusterUnreachable(
            f"cannot read the declared Argo CD settings: {type(error).__name__}"
        ) from error


def _dex_session_limits(document: Any) -> tuple[Any, Any]:
    """What bounds a GitHub session: Dex's expiry and each connector's grants."""
    if not isinstance(document, dict):
        return None, None
    connectors = document.get("connectors")
    if not isinstance(connectors, list):
        connectors = []
    return document.get("expiry"), [
        connector.get("grantTypes") if isinstance(connector, dict) else None
        for connector in connectors
    ]


def _argocd_configuration_problems(
    context: Evaluation, declared: dict[str, Any]
) -> list[str]:
    base = "/api/v1/namespaces/argocd/configmaps"
    data: dict[str, dict[str, Any]] = {}
    for name in ("argocd-rbac-cm", "argocd-cm"):
        configmap = _get_json(context, f"{base}/{name}", f"configmap/{name}")
        entries = None if configmap is None else configmap.get("data") or {}
        if entries is None:
            return [f"configmap/{name} is missing"]
        if not isinstance(entries, dict):
            raise ClusterUnreachable(f"malformed configmap/{name} data")
        data[name] = entries
    problems: list[str] = []
    # Argo CD also reads every policy.<name>.csv key.
    policy = {
        key: value
        for key, value in data["argocd-rbac-cm"].items()
        if key == "scopes"
        or (key.startswith("policy.") and key != "policy.matchMode")
    }
    if policy != declared["rbac"]:
        problems.append(
            "argocd-rbac-cm does not hold exactly the declared policy, default role "
            "and scopes"
        )
    try:
        dex = yaml.safe_load(str(data["argocd-cm"].get("dex.config", "")))
    except yaml.YAMLError:
        dex = None
    if _dex_session_limits(dex) != _dex_session_limits(declared["dex"]):
        problems.append("argocd-cm does not hold the declared Dex expiry and grant types")
    return problems


@contextlib.contextmanager
def _verified_argocd_certificate() -> Iterator[None]:
    try:
        yield
    except TlsCertificateError as error:
        raise GateFailed(
            f"HTTPS {ARGOCD_HOST} certificate verification failed: {error}"
        ) from error


def _probe_argocd_address(
    context: Evaluation,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Ask the Argo CD address for its public settings and anonymously for more.

    Returns the settings, when it answered them, and what was wrong.
    """
    addresses, problem = _resolver_addresses(context, ARGOCD_HOST)
    if addresses is None:
        raise GateFailed(str(problem))
    if addresses != {GATEWAY_ADDRESS}:
        raise GateFailed(
            f"system resolver {ARGOCD_HOST} A did not return exactly {GATEWAY_ADDRESS}"
        )
    with _verified_argocd_certificate():
        settings = context.https_get(
            GATEWAY_ADDRESS, ARGOCD_HTTPS_PORT, ARGOCD_HOST, ARGOCD_SETTINGS_PATH
        )
        applications = context.https_get(
            GATEWAY_ADDRESS, ARGOCD_HTTPS_PORT, ARGOCD_HOST, ARGOCD_APPLICATIONS_PATH
        )
    problems: list[str] = []
    document = None
    if settings.get("status") != 200:
        problems.append(
            f"{ARGOCD_SETTINGS_PATH} returned HTTP {settings.get('status')}, expected 200"
        )
    else:
        with contextlib.suppress(json.JSONDecodeError):
            document = json.loads(settings.get("body", ""))
        if not isinstance(document, dict):
            document = None
            problems.append(f"{ARGOCD_SETTINGS_PATH} did not return the public settings")
    if applications.get("status") != 401:
        problems.append(
            f"anonymous {ARGOCD_APPLICATIONS_PATH} returned HTTP "
            f"{applications.get('status')}, expected 401"
        )
    return document, problems


def gate_argocd_sso(context: Evaluation) -> tuple[bool, str]:
    declared = _declared_argocd(context)
    document, problems = _probe_argocd_address(context)
    with _verified_argocd_certificate():
        grpc_web = context.argocd_settings_grpc_web(
            GATEWAY_ADDRESS, ARGOCD_HTTPS_PORT, ARGOCD_HOST
        )
        alpn = context.negotiated_alpn(
            GATEWAY_ADDRESS, ARGOCD_HTTPS_PORT, ARGOCD_HOST
        )
    if document is not None:
        dex = document.get("dexConfig")
        connectors = dex.get("connectors") if isinstance(dex, dict) else None
        if not isinstance(connectors, list) or not any(
            isinstance(connector, dict) and connector.get("type") == "github"
            for connector in connectors
        ):
            problems.append("Argo CD reports no Dex GitHub connector")
    grpc_web_problem = _grpc_web_problem(grpc_web, declared["url"])
    if grpc_web_problem is not None:
        problems.append(grpc_web_problem)
    if alpn != "h2":
        problems.append("the Gateway did not negotiate HTTP/2 by ALPN")
    problems.extend(_argocd_configuration_problems(context, declared))
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        f"HTTPS {ARGOCD_HOST} with a verified certificate negotiates HTTP/2, serves "
        "Argo CD with the Dex GitHub connector, answers the CLI's gRPC-web call and "
        "refuses an anonymous API call with 401; the live policy and Dex session "
        "limits are as declared",
    )


@contextlib.contextmanager
def _verified_grafana_certificate() -> Iterator[None]:
    try:
        yield
    except TlsCertificateError as error:
        raise GateFailed(
            f"HTTPS {GRAFANA_HOST} certificate verification failed: {error}"
        ) from error


def _probe_grafana_address(context: Evaluation) -> list[str]:
    """Ask Grafana for its health and anonymously for the dashboard search."""
    addresses, problem = _resolver_addresses(context, GRAFANA_HOST)
    if addresses is None:
        raise GateFailed(str(problem))
    if addresses != {GATEWAY_ADDRESS}:
        raise GateFailed(
            f"system resolver {GRAFANA_HOST} A did not return exactly {GATEWAY_ADDRESS}"
        )
    with _verified_grafana_certificate():
        health = context.https_get(
            GATEWAY_ADDRESS, GRAFANA_HTTPS_PORT, GRAFANA_HOST, GRAFANA_HEALTH_PATH
        )
        search = context.https_get(
            GATEWAY_ADDRESS, GRAFANA_HTTPS_PORT, GRAFANA_HOST, GRAFANA_SEARCH_PATH
        )
    problems: list[str] = []
    if health.get("status") != 200:
        problems.append(
            f"{GRAFANA_HEALTH_PATH} returned HTTP {health.get('status')}, expected 200"
        )
    if search.get("status") != 401:
        problems.append(
            f"anonymous {GRAFANA_SEARCH_PATH} returned HTTP "
            f"{search.get('status')}, expected 401"
        )
    return problems


def gate_grafana_access(context: Evaluation) -> tuple[bool, str]:
    problems = _probe_grafana_address(context)
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        f"system resolver {GRAFANA_HOST} returned {GATEWAY_ADDRESS}; HTTPS "
        f"{GRAFANA_HOST} with a verified certificate answers "
        f"{GRAFANA_HEALTH_PATH} with 200 and refuses anonymous "
        f"{GRAFANA_SEARCH_PATH} with 401",
    )


def gate_argocd_local_access(context: Evaluation) -> tuple[bool, str]:
    document, problems = _probe_argocd_address(context)
    if document is not None:
        # Argo CD v3.6.7 omits a false boolean from this answer, and computes
        # userLoginsDisabled from its live accounts.
        if document.get("userLoginsDisabled") is not True:
            problems.append("a local account can sign in")
        if document.get("execEnabled", False) is not False:
            problems.append("the web terminal is enabled")
    problems.extend(_local_account_problems(context))
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        "anonymous API request refused; web terminal and local logins off; no local "
        "account, administrator password or token, initial password Secret, project "
        "role or project token",
    )


def _local_account_problems(context: Evaluation) -> list[str]:
    """Login material left in the cluster. No value is ever reported."""
    base = "/api/v1/namespaces/argocd"
    problems: list[str] = []
    for path, what in (
        (f"{base}/configmaps/argocd-cm", "configmap/argocd-cm"),
        (f"{base}/secrets/argocd-secret", "secret/argocd-secret"),
    ):
        document = _get_json(context, path, what)
        if document is None:
            problems.append(f"{what} is missing")
            continue
        data = document.get("data") or {}
        if not isinstance(data, dict):
            raise ClusterUnreachable(f"malformed {what} data")
        accounts = sorted(key for key in data if key.startswith("accounts."))
        if accounts:
            problems.append(f"{what} has " + _summarize(accounts))
        if "admin.password" in data or "admin.passwordMtime" in data:
            problems.append(f"{what} holds administrator password data")
        if "admin.tokens" in data:
            problems.append(f"{what} holds administrator tokens")
    initial = _get_json(context, ARGOCD_INITIAL_ADMIN_PATH, "initial password Secret")
    if initial is not None:
        problems.append("secret/argocd-initial-admin-secret exists")
    projects = _list_items(
        context,
        "/apis/argoproj.io/v1alpha1/namespaces/argocd/appprojects",
        "AppProjects",
    )
    with_roles = sorted(
        _name(project) for project in projects if _spec(project).get("roles")
    )
    if with_roles:
        problems.append("AppProject roles defined by " + _summarize(with_roles))
    with_tokens = sorted(
        _name(project)
        for project in projects
        if _status(project).get("jwtTokensByRole")
    )
    if with_tokens:
        problems.append("AppProject tokens recorded by " + _summarize(with_tokens))
    return problems


_NOTIFICATIONS_MISSING = object()

_TRIGGER_TOKEN = re.compile(
    r"""
    \s*(?:
        (?P<lparen>\()
      | (?P<rparen>\))
      | (?P<lbracket>\[)
      | (?P<rbracket>\])
      | (?P<comma>,)
      | (?P<op>==|!=)
      | (?P<string>'[^']*'|"[^"]*")
      | (?P<path>[A-Za-z_][A-Za-z0-9_]*(?:\??\.[A-Za-z_][A-Za-z0-9_]*)*)
    )
    """,
    re.VERBOSE,
)


class _TriggerConditionParser:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.index = 0

    def parse(self) -> Any:
        if not self.tokens:
            raise ValueError("empty condition")
        node = self._parse_or()
        if self.index != len(self.tokens):
            raise ValueError("trailing tokens")
        return node

    def _peek(self) -> tuple[str | None, str | None]:
        if self.index < len(self.tokens):
            return self.tokens[self.index]
        return None, None

    def _take(self, kind: str | None = None, text: str | None = None) -> tuple[str, str]:
        token_kind, token_text = self._peek()
        if token_kind is None:
            raise ValueError("unexpected end of condition")
        if kind is not None and token_kind != kind:
            raise ValueError("unexpected token")
        if text is not None and token_text != text:
            raise ValueError("unexpected word")
        self.index += 1
        assert token_text is not None
        return token_kind, token_text

    def _is_word(self, word: str) -> bool:
        token_kind, token_text = self._peek()
        return token_kind == "path" and token_text == word

    def _parse_or(self) -> Any:
        terms = [self._parse_and()]
        while self._is_word("or"):
            self._take("path", "or")
            terms.append(self._parse_and())
        if len(terms) == 1:
            return terms[0]
        return ("or", terms)

    def _parse_and(self) -> Any:
        terms = [self._parse_atom()]
        while self._is_word("and"):
            self._take("path", "and")
            terms.append(self._parse_atom())
        if len(terms) == 1:
            return terms[0]
        return ("and", terms)

    def _parse_atom(self) -> Any:
        token_kind, _ = self._peek()
        if token_kind == "lparen":
            self._take("lparen")
            node = self._parse_or()
            self._take("rparen")
            return node
        path = self._take("path")[1]
        if path in {"and", "or", "not", "in", "true", "false", "nil", "null"}:
            raise ValueError("keyword where a path is required")
        next_kind, next_text = self._peek()
        if next_kind == "op":
            self._take("op")
            literal = self._take("string")[1]
            return ("cmp", path, next_text, literal[1:-1])
        if self._is_word("in"):
            self._take("path", "in")
            return ("in", path, False, self._parse_values())
        if self._is_word("not"):
            self._take("path", "not")
            self._take("path", "in")
            return ("in", path, True, self._parse_values())
        raise ValueError("expected comparison or membership")

    def _parse_values(self) -> list[str]:
        self._take("lbracket")
        values = [self._take("string")[1][1:-1]]
        while self._peek()[0] == "comma":
            self._take("comma")
            values.append(self._take("string")[1][1:-1])
        self._take("rbracket")
        return values


def _canonical_trigger_node(node: Any) -> Any:
    kind = node[0]
    if kind == "cmp":
        return node
    if kind == "in":
        _, path, negate, values = node
        operator = "!=" if negate else "=="
        terms = frozenset(
            ("cmp", path, operator, value) for value in values
        )
        if len(terms) == 1:
            return next(iter(terms))
        return ("and" if negate else "or", terms)
    collected: list[Any] = []
    for child in node[1]:
        canonical = _canonical_trigger_node(child)
        if (
            isinstance(canonical, tuple)
            and canonical[0] == kind
            and isinstance(canonical[1], frozenset)
        ):
            collected.extend(canonical[1])
        else:
            collected.append(canonical)
    unique = frozenset(collected)
    if len(unique) == 1:
        return next(iter(unique))
    return (kind, unique)


def _canonical_trigger_condition(expression: str) -> Any:
    tokens: list[tuple[str, str]] = []
    position = 0
    stripped = expression.strip()
    while position < len(stripped):
        match = _TRIGGER_TOKEN.match(stripped, position)
        if match is None:
            raise ValueError("unsupported token")
        kind = match.lastgroup
        assert kind is not None
        tokens.append((kind, match.group(kind)))
        position = match.end()
    return _canonical_trigger_node(_TriggerConditionParser(tokens).parse())


def _notifications_document(
    data: dict[str, Any],
    key: str,
    problems: list[str],
    label: str,
) -> Any:
    if key not in data:
        problems.append(f"{label} has no {key}")
        return _NOTIFICATIONS_MISSING
    value = data[key]
    if value is None:
        problems.append(f"{label} {key} is empty")
        return _NOTIFICATIONS_MISSING
    if not isinstance(value, str):
        problems.append(f"{label} {key} is malformed")
        return _NOTIFICATIONS_MISSING
    if not value.strip():
        problems.append(f"{label} {key} is empty")
        return _NOTIFICATIONS_MISSING
    try:
        parsed = yaml.safe_load(value)
    except yaml.YAMLError:
        problems.append(f"{label} {key} is not valid YAML")
        return _NOTIFICATIONS_MISSING
    if parsed is None:
        problems.append(f"{label} {key} is empty")
        return _NOTIFICATIONS_MISSING
    return parsed


def _notifications_configmap_problems(
    context: Evaluation,
) -> list[str]:
    label = f"configmap/{ARGOCD_NOTIFICATIONS_CONFIGMAP}"
    configmap = _get_json(
        context,
        f"/api/v1/namespaces/argocd/configmaps/{ARGOCD_NOTIFICATIONS_CONFIGMAP}",
        label,
    )
    if configmap is None:
        return [f"{label} is missing"]
    data = configmap.get("data") or {}
    if not isinstance(data, dict):
        raise ClusterUnreachable(f"malformed {label} data")
    problems: list[str] = []

    service_key = f"service.webhook.{ARGOCD_NOTIFICATIONS_WEBHOOK}"
    service = _notifications_document(data, service_key, problems, label)
    if service is not _NOTIFICATIONS_MISSING:
        if not isinstance(service, dict):
            problems.append(f"{label} {service_key} is malformed")
        else:
            if service.get("url") != "$healthchecks-url":
                problems.append(
                    f"{label} {service_key} must set url to $healthchecks-url"
                )
            extra_keys = sorted(key for key in service if key != "url")
            if extra_keys:
                problems.append(
                    f"{label} {service_key} must set only url to $healthchecks-url"
                )

    referenced_templates: set[str] = set()
    for trigger_name in ARGOCD_NOTIFICATIONS_TRIGGERS:
        key = f"trigger.{trigger_name}"
        conditions = _notifications_document(data, key, problems, label)
        if conditions is _NOTIFICATIONS_MISSING:
            continue
        if (
            not isinstance(conditions, list)
            or len(conditions) != 1
            or not isinstance(conditions[0], dict)
        ):
            problems.append(
                f"{label} {key} must define one condition"
            )
            continue
        trigger = conditions[0]
        if "oncePer" in trigger:
            problems.append(f"{label} {key} must not use oncePer")
        when = trigger.get("when")
        if not isinstance(when, str) or not when.strip():
            problems.append(f"{label} {key} has no when condition")
        else:
            try:
                canonical = _canonical_trigger_condition(when)
            except ValueError:
                canonical = None
            if canonical != ARGOCD_NOTIFICATIONS_TRIGGER_CONDITIONS[trigger_name]:
                problems.append(
                    f"{label} {key} when must be "
                    f"{ARGOCD_NOTIFICATIONS_TRIGGER_DESCRIPTIONS[trigger_name]}"
                )
        send = trigger.get("send")
        expected_template = ARGOCD_NOTIFICATIONS_TRIGGER_SENDS[trigger_name]
        if send != [expected_template]:
            problems.append(
                f"{label} {key} must send template {expected_template}"
            )
        if isinstance(send, list):
            for template_name in send:
                if isinstance(template_name, str):
                    referenced_templates.add(template_name)

    for template_name, expected_path in ARGOCD_NOTIFICATIONS_TEMPLATES:
        key = f"template.{template_name}"
        template = _notifications_document(data, key, problems, label)
        if template is _NOTIFICATIONS_MISSING:
            continue
        if not isinstance(template, dict) or not template:
            problems.append(f"{label} {key} is malformed")
            continue
        if "oncePer" in template:
            problems.append(f"{label} {key} must not use oncePer")
        webhook = template.get("webhook")
        config = (
            webhook.get(ARGOCD_NOTIFICATIONS_WEBHOOK)
            if isinstance(webhook, dict)
            else None
        )
        if not isinstance(config, dict) or not config:
            problems.append(
                f"{label} {key} must configure webhook "
                f"{ARGOCD_NOTIFICATIONS_WEBHOOK}"
            )
            continue
        if "oncePer" in config:
            problems.append(f"{label} {key} must not use oncePer")
        method = config.get("method")
        if not isinstance(method, str) or method.upper() != "POST":
            problems.append(f"{label} {key} must use method POST")
        if expected_path is None:
            if config.get("path") not in (None, ""):
                problems.append(
                    f"{label} {key} must post to the service address itself"
                )
        elif config.get("path") != expected_path:
            problems.append(
                f"{label} {key} must post to path {expected_path}"
            )
    for template_name in sorted(referenced_templates):
        if f"template.{template_name}" not in data:
            problems.append(
                f"{label} references undefined template {template_name}"
            )

    subscriptions = _notifications_document(
        data, "subscriptions", problems, label
    )
    if subscriptions is not _NOTIFICATIONS_MISSING:
        if not isinstance(subscriptions, list) or not subscriptions:
            problems.append(
                f"{label} subscriptions must be a non-empty list"
            )
        else:
            if len(subscriptions) != 1:
                problems.append(
                    f"{label} must have exactly one global subscription"
                )
            for index, subscription in enumerate(subscriptions):
                if not isinstance(subscription, dict) or not subscription:
                    problems.append(
                        f"{label} subscription {index + 1} is malformed"
                    )
                    continue
                if "selector" in subscription or "source" in subscription:
                    problems.append(
                        f"{label} subscription {index + 1} must be global"
                    )
                if "oncePer" in subscription:
                    problems.append(
                        f"{label} subscription {index + 1} must not use oncePer"
                    )
                recipients = subscription.get("recipients")
                if (
                    not isinstance(recipients, list)
                    or not all(isinstance(item, str) for item in recipients)
                    or recipients != [ARGOCD_NOTIFICATIONS_WEBHOOK]
                ):
                    problems.append(
                        f"{label} subscription {index + 1} must have recipients "
                        f"[{ARGOCD_NOTIFICATIONS_WEBHOOK}]"
                    )
                triggers = subscription.get("triggers")
                if (
                    not isinstance(triggers, list)
                    or not all(isinstance(item, str) for item in triggers)
                    or sorted(triggers) != sorted(ARGOCD_NOTIFICATIONS_TRIGGERS)
                ):
                    problems.append(
                        f"{label} subscription {index + 1} must trigger both "
                        + " and ".join(ARGOCD_NOTIFICATIONS_TRIGGERS)
                    )
                elif len(triggers) != len(ARGOCD_NOTIFICATIONS_TRIGGERS):
                    problems.append(
                        f"{label} subscription {index + 1} must trigger each "
                        "template once"
                    )
    return problems


def _notifications_controller_problems(
    context: Evaluation, problems: list[str]
) -> None:
    label = f"deployment/argocd/{ARGOCD_NOTIFICATIONS_DEPLOYMENT}"
    deployment = _get_json(
        context,
        f"/apis/apps/v1/namespaces/argocd/deployments/{ARGOCD_NOTIFICATIONS_DEPLOYMENT}",
        label,
    )
    if deployment is None:
        problems.append(f"{label} missing")
        return
    status = _status(deployment)
    desired = _spec(deployment).get("replicas", 1)
    if not isinstance(desired, int) or desired < 1:
        desired = 1
    generation = _metadata(deployment).get("generation")
    if (
        not isinstance(generation, int)
        or status.get("observedGeneration") != generation
        or _int_count(status.get("updatedReplicas", 0)) < desired
    ):
        problems.append(f"{label} is not rolled out to its current revision")
    if not _replicas_ready(deployment) or not _has_condition(
        deployment, "Available"
    ):
        problems.append(f"{label} is not available")
    template = _spec(deployment).get("template")
    pod_spec = template.get("spec") if isinstance(template, dict) else None
    containers = pod_spec.get("containers") if isinstance(pod_spec, dict) else None
    if not isinstance(containers, list) or not all(
        isinstance(container, dict) for container in containers
    ):
        raise ClusterUnreachable(f"malformed {label} containers")
    controller = next(
        (
            container
            for container in containers
            if container.get("name") == ARGOCD_NOTIFICATIONS_CONTAINER
        ),
        None,
    )
    if controller is None:
        problems.append(
            f"{label} has no {ARGOCD_NOTIFICATIONS_CONTAINER} container"
        )
        return
    container_args = controller.get("args", [])
    if not isinstance(container_args, list) or not all(
        isinstance(arg, str) for arg in container_args
    ):
        raise ClusterUnreachable(f"malformed {label} args")
    expected = f"--secret-name={ARGOCD_NOTIFICATIONS_HEALTHCHECKS}"
    if expected not in container_args:
        problems.append(f"{label} does not run with {expected}")


def _healthchecks_secret_data_problems(secret: dict[str, Any]) -> list[str]:
    label = f"ExternalSecret argocd/{ARGOCD_NOTIFICATIONS_HEALTHCHECKS}"
    spec = _spec(secret)
    problems: list[str] = []
    target = spec.get("target")
    if target is None:
        target_name: Any = _name(secret)
    elif not isinstance(target, dict):
        target_name = None
    elif target.get("name") is None:
        target_name = _name(secret)
    else:
        target_name = target.get("name")
    if target_name != ARGOCD_NOTIFICATIONS_HEALTHCHECKS:
        problems.append(
            f"{label} must set target.name to "
            f"{ARGOCD_NOTIFICATIONS_HEALTHCHECKS}"
        )
    store_ref = spec.get("secretStoreRef")
    if (
        not isinstance(store_ref, dict)
        or store_ref.get("name") != ARGOCD_NOTIFICATIONS_STORE_NAME
        or store_ref.get("kind") != ARGOCD_NOTIFICATIONS_STORE_KIND
    ):
        problems.append(
            f"{label} must use {ARGOCD_NOTIFICATIONS_STORE_KIND} "
            f"{ARGOCD_NOTIFICATIONS_STORE_NAME}"
        )
    data = spec.get("data")
    mapping_ok = (
        isinstance(data, list)
        and bool(data)
        and all(isinstance(entry, dict) for entry in data)
        and any(
            entry.get("secretKey") == "healthchecks-url"
            and isinstance(entry.get("remoteRef"), dict)
            and entry["remoteRef"].get("key") == ARGOCD_NOTIFICATIONS_REMOTE_KEY
            for entry in data
        )
    )
    if not mapping_ok:
        problems.append(
            f"{label} must map healthchecks-url from "
            f"{ARGOCD_NOTIFICATIONS_REMOTE_KEY}"
        )
    return problems


def gate_mouseion_alert(context: Evaluation) -> tuple[bool, str]:
    problems: list[str] = []
    external_secret = _check_synced_secret(
        context, problems, "argocd", ARGOCD_NOTIFICATIONS_HEALTHCHECKS
    )
    if external_secret is not None:
        problems.extend(_healthchecks_secret_data_problems(external_secret))
    problems.extend(_notifications_configmap_problems(context))
    _notifications_controller_problems(context, problems)
    if problems:
        return False, "; ".join(problems)
    return (
        True,
        f"ExternalSecret argocd/{ARGOCD_NOTIFICATIONS_HEALTHCHECKS} is Ready; "
        f"configmap/{ARGOCD_NOTIFICATIONS_CONFIGMAP} holds the "
        f"{ARGOCD_NOTIFICATIONS_WEBHOOK} webhook, both Mouseion triggers, "
        "their templates and one global subscription; "
        f"deployment/argocd/{ARGOCD_NOTIFICATIONS_DEPLOYMENT} is available with "
        f"--secret-name={ARGOCD_NOTIFICATIONS_HEALTHCHECKS}",
    )


def gate_readonly_credential(context: Evaluation) -> tuple[bool, str]:
    expiry = readonly_certificate_expiry(context.readonly_kubeconfig)
    expires = expiry.isoformat(timespec="seconds").replace("+00:00", "Z")
    if expiry - context.now() < READONLY_MINIMUM_REMAINING:
        return False, (
            f"read-only certificate expires {expires}, fewer than "
            f"{READONLY_MINIMUM_REMAINING.days} days from now; renew it with "
            f"{READONLY_ISSUE_SCRIPT}"
        )
    problems: list[str] = []
    def allowed_read(path: str) -> Response:
        response = context.probe("GET", path)
        if response.status == 401 or response.status >= 500:
            raise ClusterUnreachable(
                f"read-only request returned HTTP {response.status}"
            )
        return response

    listing = allowed_read(READONLY_LOG_PODS_PATH)
    if listing.status != 200:
        problems.append(f"listing Pods returned HTTP {listing.status}")
    else:
        items = listing.body.get("items") if isinstance(listing.body, dict) else None
        if not isinstance(items, list):
            raise ClusterUnreachable("malformed Pods list")
        running = sorted(
            _name(pod)
            for pod in items
            if isinstance(pod, dict) and _status(pod).get("phase") == "Running"
        )
        if not running:
            problems.append("no running coredns Pod to read a log from")
        else:
            log = allowed_read(
                f"/api/v1/namespaces/kube-system/pods/{running[0]}/log?tailLines=1"
            )
            if log.status != 200:
                problems.append(f"reading a Pod log returned HTTP {log.status}")
    probes = readonly_refusal_probes(new_absent_name())
    for action, method, path, body in probes:
        status = context.probe(method, path, body).status
        if status == 401 or status >= 500:
            raise ClusterUnreachable(f"{action} probe returned HTTP {status}")
        if status != 403:
            problems.append(f"{action} not refused (HTTP {status})")
    if problems:
        return False, _summarize(problems)
    return True, (
        f"listed Pods and read a log; all {len(probes)} forbidden "
        f"requests refused; certificate expires {expires}"
    )


def gate_metrics(context: Evaluation) -> tuple[bool, str]:
    apiservice = _get_json(
        context, METRICS_APISERVICE_PATH, "APIService v1beta1.metrics.k8s.io"
    )
    if apiservice is None:
        return False, "APIService v1beta1.metrics.k8s.io not found"
    if not _has_condition(apiservice, "Available"):
        return False, "APIService v1beta1.metrics.k8s.io is not Available"
    service = _spec(apiservice).get("service")
    if not isinstance(service, dict):
        service = {}
    name = service.get("name")
    namespace = service.get("namespace")
    if name != METRICS_SERVICE_NAME or namespace != METRICS_SERVICE_NAMESPACE:
        actual_name = name if isinstance(name, str) and name else "missing"
        actual_namespace = (
            namespace if isinstance(namespace, str) and namespace else "missing"
        )
        return False, (
            "APIService v1beta1.metrics.k8s.io points to "
            f"service/{actual_namespace}/{actual_name}, expected "
            f"service/{METRICS_SERVICE_NAMESPACE}/{METRICS_SERVICE_NAME}"
        )
    nodes = _list_items(context, "/api/v1/nodes", "Nodes")
    if not nodes:
        return False, "no Nodes listed"
    metrics = _list_items(context, METRICS_NODE_METRICS_PATH, "Node metrics")
    by_name: dict[str, dict[str, Any]] = {}
    for item in metrics:
        item_name = _name(item)
        if item_name:
            by_name[item_name] = item
    missing: list[str] = []
    for node in nodes:
        node_name = _name(node) or "(unnamed Node)"
        item = by_name.get(node_name)
        usage = item.get("usage") if isinstance(item, dict) else None
        if not isinstance(usage, dict):
            usage = {}
        cpu = usage.get("cpu")
        memory = usage.get("memory")
        if (
            not isinstance(cpu, str)
            or not cpu.strip()
            or not isinstance(memory, str)
            or not memory.strip()
        ):
            missing.append(node_name)
    if missing:
        return False, (
            "missing CPU or memory metrics for Node " + _summarize(sorted(missing))
        )
    return (
        True,
        f"metrics API Available with CPU and memory for {len(nodes)} Nodes",
    )


EVALUATORS: dict[str, Callable[[Evaluation], tuple[bool, str]]] = {
    "api-reachable": gate_api_reachable,
    "nodes-ready": gate_nodes_ready,
    "gateway-crds": gate_gateway_crds,
    "coredns-healthy": gate_coredns_healthy,
    "cilium-healthy": gate_cilium_healthy,
    "kube-proxy-replaced": gate_kube_proxy_replaced,
    "hubble-relay": gate_hubble_relay,
    "legacy-datapath-absent": gate_legacy_datapath_absent,
    "cross-node-connectivity": gate_cross_node_connectivity,
    "node-firewall": gate_node_firewall,
    "argocd-healthy": gate_argocd_healthy,
    "repository-scope": gate_repository_scope,
    "root-handoff": gate_root_handoff,
    "ownership-disjoint": gate_ownership_disjoint,
    "certificates-internal": gate_certificates_internal,
    "store-platform": gate_store_platform,
    "store-mouseion": gate_store_mouseion,
    "tailscale-operator": gate_tailscale_operator,
    "private-dns": gate_private_dns,
    "wildcard-certificate": gate_wildcard_certificate,
    "gateway": gate_gateway,
    "gateway-route": gate_gateway_route,
    "split-dns": gate_split_dns,
    "smoke-path": gate_smoke_path,
    "smoke-denials": gate_smoke_denials,
    "readonly-role": gate_readonly_role,
    "argocd-sso": gate_argocd_sso,
    "argocd-local-access": gate_argocd_local_access,
    "readonly-credential": gate_readonly_credential,
    "metrics": gate_metrics,
    "storage": gate_storage,
    "grafana-access": gate_grafana_access,
    "mouseion-bindings": gate_mouseion_bindings,
    "mouseion-inputs": gate_mouseion_inputs,
    "mouseion-active": gate_mouseion_active,
    "mouseion-deployed": gate_mouseion_deployed,
    "mouseion-serving": gate_mouseion_serving,
    "mouseion-alert": gate_mouseion_alert,
}


def validate_allowlist(document: Any) -> list[str]:
    if not isinstance(document, dict):
        return ["readiness allowlist must be a JSON object"]
    errors: list[str] = []
    for verdict, entries in document.items():
        if verdict not in VERDICT_GATES:
            errors.append(f"unknown verdict {verdict!r} in readiness allowlist")
            continue
        if not isinstance(entries, dict):
            errors.append(
                f"allowlist for {verdict} must be a JSON object mapping gates to issue URLs"
            )
            continue
        known_gates = set(VERDICT_GATES[verdict])
        for gate, url in entries.items():
            if gate not in known_gates:
                errors.append(
                    f"allowlist entry {gate!r} for {verdict} does not name an existing gate"
                )
            if not isinstance(url, str) or not GITHUB_ISSUE_URL.match(url):
                errors.append(
                    f"allowlist entry {gate!r} for {verdict} must name a GitHub issue URL"
                )
    return errors


@dataclass
class GateResult:
    gate: str
    result: str
    detail: str
    ticket: str | None = None
    stale: bool = False


def _ticket_for_gate(
    allowlist: dict[str, Any], gate: str, verdict: str | None
) -> str | None:
    if verdict is not None:
        candidates: tuple[str, ...] = (
            verdict,
            *PREREQUISITE_VERDICTS.get(verdict, ()),
        )
    else:
        candidates = tuple(VERDICT_GATES)
    for candidate in candidates:
        if gate not in VERDICT_GATES[candidate]:
            continue
        entries = allowlist.get(candidate, {})
        if isinstance(entries, dict) and isinstance(entries.get(gate), str):
            return entries[gate]
    return None


def _source_revision(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
    except Exception:
        return "unavailable (git rev-parse HEAD failed)"
    return result.stdout.strip() or "unavailable (git rev-parse HEAD failed)"


def _observed_platform_revision(context: Evaluation) -> str | None:
    try:
        application = _get_json(
            context,
            "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/root",
            "root Application",
        )
    except (ClusterUnreachable, GateFailed):
        return None
    if application is None:
        return None
    sync = _status(application).get("sync", {})
    if not isinstance(sync, dict):
        return None
    revision = sync.get("revision")
    if not isinstance(revision, str) or not PLATFORM_REVISION.fullmatch(revision):
        return None
    return revision


def _read_vars(root: Path) -> Any:
    return yaml.safe_load((root / VARS_RELATIVE).read_text(encoding="utf-8"))


def _component_pins(root: Path) -> dict[str, str]:
    pins: dict[str, str] = {}
    try:
        variables = _read_vars(root)
    except Exception:
        variables = {}
    if not isinstance(variables, dict):
        variables = {}
    for label, key in COMPONENT_PINS:
        value = variables.get(key)
        pins[label] = str(value) if value is not None else "not declared yet"
    return pins


def _platform_component_pins(context: Evaluation | None) -> dict[str, str]:
    pins = {label: "not observed" for label in PLATFORM_PIN_LABELS}
    if context is None:
        return pins
    try:
        applications = _get_json(
            context,
            "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications",
            "Argo CD Applications",
        )
    except (ClusterUnreachable, GateFailed):
        applications = None
    if isinstance(applications, dict) and isinstance(
        applications.get("items"), list
    ):
        by_name: dict[str, dict[str, Any]] = {}
        for item in applications["items"]:
            if isinstance(item, dict):
                name = _name(item)
                if name:
                    by_name[name] = item
        for app_name, chart_name, label in PLATFORM_PIN_APPLICATIONS:
            application = by_name.get(app_name)
            if application is None:
                continue
            spec = _spec(application)
            sources = spec.get("sources")
            if not isinstance(sources, list):
                sources = [spec.get("source")]
            for source in sources:
                if not isinstance(source, dict):
                    continue
                if source.get("chart") != chart_name:
                    continue
                revision = source.get("targetRevision")
                if isinstance(revision, str) and revision:
                    pins[label] = sanitize_detail(revision, limit=120)
                break
    try:
        coredns = _get_json(
            context,
            "/apis/apps/v1/namespaces/platform-dns/deployments/private-dns",
            "Deployment platform-dns/private-dns",
        )
    except (ClusterUnreachable, GateFailed):
        coredns = None
    if isinstance(coredns, dict):
        containers = (
            _spec(coredns)
            .get("template", {})
            .get("spec", {})
            .get("containers", [])
        )
        if isinstance(containers, list):
            for container in containers:
                if not isinstance(container, dict):
                    continue
                if container.get("name") == "coredns" and isinstance(
                    container.get("image"), str
                ):
                    pins["CoreDNS image"] = sanitize_detail(
                        str(container["image"]), limit=200
                    )
                    break
    smoke_images: dict[str, str] = {}
    for component in (SMOKE_FRONT, SMOKE_BACK):
        try:
            deployment = _get_json(
                context,
                f"/apis/apps/v1/namespaces/{SMOKE_NAMESPACE}/deployments/{component}",
                f"Deployment {SMOKE_NAMESPACE}/{component}",
            )
        except (ClusterUnreachable, GateFailed):
            deployment = None
        if not isinstance(deployment, dict):
            continue
        containers = (
            _spec(deployment)
            .get("template", {})
            .get("spec", {})
            .get("containers", [])
        )
        if not isinstance(containers, list):
            continue
        for container in containers:
            if not isinstance(container, dict):
                continue
            if container.get("name") == component and isinstance(
                container.get("image"), str
            ):
                smoke_images[component] = str(container["image"])
                break
    if smoke_images:
        if len(smoke_images) == 2 and len(set(smoke_images.values())) != 1:
            pins["agnhost image"] = (
                "front and back Deployments use different images"
            )
        else:
            image = next(iter(smoke_images.values()))
            pins["agnhost image"] = sanitize_detail(image, limit=200)
    return pins


def build_report(
    *,
    label: str,
    timestamp: datetime,
    duration_seconds: float,
    root: Path,
    results: list[GateResult],
    verdict: str | None,
    verdict_state: str | None,
    platform_revision: str | None = None,
    platform_pins: dict[str, str] | None = None,
    mouseion_release: str | None = None,
) -> str:
    if not isinstance(platform_revision, str) or not PLATFORM_REVISION.fullmatch(
        platform_revision
    ):
        platform_revision = (
            "unavailable (reconciled Desired-state revision not observed)"
        )
    lines = [
        "# Platform readiness report",
        "",
        f"- Date: {timestamp.isoformat(timespec='seconds').replace('+00:00', 'Z')}",
        f"- Duration: {duration_seconds:.2f} s",
        f"- Source revisions: alexandria-infra {_source_revision(root)}; alexandria-platform {platform_revision}",
    ]
    if mouseion_release:
        lines.append(f"- Mouseion release probed: {mouseion_release}")
    pins = _component_pins(root)
    for name, _key in COMPONENT_PINS:
        value = sanitize_detail(pins.get(name, "not declared yet"), limit=200)
        lines.append(f"- Component pin {name}: {value}")
    observed_platform_pins = platform_pins or {}
    for name in PLATFORM_PIN_LABELS:
        value = sanitize_detail(
            observed_platform_pins.get(name, "not observed"), limit=200
        )
        lines.append(f"- Component pin {name}: {value}")
    lines.extend(["", "## Gates", ""])
    if results:
        lines.extend(
            [
                "| Gate | Result | Ticket | Detail |",
                "| --- | --- | --- | --- |",
            ]
        )
        for result in results:
            ticket = result.ticket or ""
            detail = sanitize_detail(result.detail).replace("|", "\\|")
            lines.append(
                f"| {result.gate} | {result.result} | {ticket} | {detail} |"
            )
    else:
        lines.append("No gates are defined for this verdict yet.")
    lines.extend(["", "## Final verdict", ""])
    if verdict is not None:
        lines.append(f"- {verdict}: {verdict_state or 'withheld'}")
    else:
        lines.append(f"- Gate selection only ({label}): no verdict requested")
    lines.append("")
    return sanitize_text("\n".join(lines))


def run(
    argv: list[str] | None = None,
    *,
    cluster: Any = None,
    root: Path | None = None,
    allowlist_path: Path | None = None,
    now: datetime | None = None,
    tailnet_client: Any = None,
    dns_client: Any = None,
    resolver_client: Any = None,
    http_probe: Any = None,
    split_dns_client: Any = None,
    route_probe: Any = None,
    readonly_kubeconfig: Path | None = None,
    github_client: Any = None,
    release_client: Any = None,
) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    repository_root = Path(root) if root is not None else ROOT
    allowlist_file = (
        Path(allowlist_path)
        if allowlist_path is not None
        else repository_root / ALLOWLIST_RELATIVE
    )
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument("--verdict", choices=VERDICTS)
    parser.add_argument("--gate", action="append", dest="gates", metavar="GATE")
    parser.add_argument("--report", type=Path, metavar="DIRECTORY")
    parser.add_argument(
        "--kubeconfig",
        help=(
            f"kubeconfig path (default: {READONLY_KUBECONFIG}, and "
            f"{ADMIN_KUBECONFIG} for the gates that need the admin context); "
            "readonly-credential always uses the read-only file"
        ),
    )
    parser.add_argument(
        "--context",
        help=(
            "kubeconfig context for every gate except readonly-credential "
            f"(default: {READONLY_CONTEXT}, and for the gates that need the admin "
            "context, kube_context in group_vars)"
        ),
    )
    try:
        args = parser.parse_args(arguments)
    except ValueError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    # An empty value would fall back to the admin file and its current context.
    for flag, value in (("--kubeconfig", args.kubeconfig), ("--context", args.context)):
        if value is not None and not value.strip():
            print(f"ERROR: {flag} must not be empty", file=sys.stderr)
            return 2

    if (args.verdict is None) == (not args.gates):
        print(
            "ERROR: pass exactly one of --verdict or one or more --gate",
            file=sys.stderr,
        )
        return 2

    all_known_gates = {
        gate for gates in VERDICT_GATES.values() for gate in gates
    }
    requested_gates: list[str] = []
    if args.gates:
        for gate in args.gates:
            if gate not in all_known_gates:
                print(f"ERROR: unknown gate {gate!r}", file=sys.stderr)
                return 2
            if gate not in requested_gates:
                requested_gates.append(gate)
    else:
        requested_gates = list(VERDICT_GATES[args.verdict])

    try:
        allowlist_document = json.loads(
            allowlist_file.read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError) as error:
        print(
            f"ERROR: cannot read readiness allowlist {allowlist_file}: {error}",
            file=sys.stderr,
        )
        return 2
    allowlist_errors = validate_allowlist(allowlist_document)
    if allowlist_errors:
        for error in allowlist_errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 2

    started = time.monotonic()
    timestamp = now if now is not None else datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    timestamp = timestamp.astimezone(timezone.utc)

    # An explicit --kubeconfig or --context applies to every gate but
    # readonly-credential. Without one there is no fallback to the admin file.
    explicit = args.kubeconfig is not None or args.context is not None
    readonly_file = Path(readonly_kubeconfig or READONLY_KUBECONFIG).expanduser()
    if cluster is None and not explicit:
        try:
            problem = (
                f"read-only credential {readonly_file} has expired; "
                f"renew it with {READONLY_ISSUE_SCRIPT}"
                if readonly_certificate_expiry(readonly_file) <= timestamp
                else None
            )
        except ClusterUnreachable as error:
            problem = str(error)
        if problem is not None:
            print(f"ERROR: {problem}", file=sys.stderr)
            return 2

    def credential_for(gate: str) -> str:
        if cluster is not None:
            return "injected"
        if gate == "readonly-credential":
            return "readonly"
        if explicit:
            return "explicit"
        return "admin" if gate in ADMIN_GATES else "readonly"

    # One Evaluation per credential, so that no answer cached for one
    # credential is ever handed to a gate that uses another.
    evaluations: dict[str, Evaluation] = {}
    load_errors: dict[str, str] = {}
    marks: dict[str, str] = {}

    def evaluation_for(credential: str) -> Evaluation | None:
        if credential in evaluations or credential in load_errors:
            return evaluations.get(credential)
        candidate = Evaluation(
            cluster,
            repository_root,
            now=timestamp,
            tailnet_client=tailnet_client,
            dns_client=dns_client,
            resolver_client=resolver_client,
            http_probe=http_probe,
            split_dns_client=split_dns_client,
            route_probe=route_probe,
            readonly_kubeconfig=readonly_kubeconfig,
            github_client=github_client,
            release_client=release_client,
        )
        try:
            if credential == "explicit":
                candidate.cluster = KubernetesCluster(
                    kubeconfig=args.kubeconfig, context=args.context
                )
            elif credential == "readonly":
                # Names the issuing script when the file is missing or broken.
                readonly_certificate_expiry(readonly_file)
                candidate.cluster = KubernetesCluster(
                    kubeconfig=str(readonly_file), context=READONLY_CONTEXT
                )
            elif credential == "admin":
                admin_context = candidate.admin_context()
                marks[credential] = f"[admin context {admin_context}] "
                candidate.cluster = KubernetesCluster(
                    kubeconfig=ADMIN_KUBECONFIG, context=admin_context
                )
        except ClusterUnreachable as error:
            load_errors[credential] = str(error)
            return None
        evaluations[credential] = candidate
        return candidate

    results: list[GateResult] = []
    for gate in requested_gates:
        credential = credential_for(gate)
        evaluation = evaluation_for(credential)
        mark = marks.get(credential, "")
        if evaluation is None:
            results.append(
                GateResult(
                    gate, "ERROR", mark + sanitize_detail(load_errors[credential])
                )
            )
            continue
        try:
            passed, detail = EVALUATORS[gate](evaluation)
        except ClusterUnreachable as error:
            results.append(
                GateResult(gate, "ERROR", mark + sanitize_detail(str(error)))
            )
            continue
        except GateFailed as error:
            passed, detail = False, str(error)
        detail = mark + sanitize_detail(detail)
        ticket = _ticket_for_gate(allowlist_document, gate, args.verdict)
        if passed:
            if ticket is not None:
                results.append(
                    GateResult(
                        gate,
                        "FAIL",
                        f"passing gate is still allowlisted; {detail}",
                        ticket,
                        True,
                    )
                )
            else:
                results.append(GateResult(gate, "PASS", detail, None))
        else:
            results.append(GateResult(gate, "FAIL", detail, ticket))

    has_error = any(result.result == "ERROR" for result in results)
    failures = [result for result in results if result.result == "FAIL"]
    stale = [result for result in results if result.stale]
    no_verdict_gates = args.verdict is not None and not requested_gates
    withheld = bool(has_error or failures or stale or no_verdict_gates)

    verdict_state: str | None = None
    if args.verdict is not None:
        if no_verdict_gates:
            verdict_state = "withheld (no gates are defined for this verdict yet)"
        elif has_error:
            verdict_state = "withheld (gate evaluation error)"
        elif stale:
            verdict_state = "withheld (stale allowlist)"
        elif failures:
            verdict_state = "withheld"
        else:
            verdict_state = "granted"

    for result in results:
        if result.result == "ERROR":
            print(f"ERROR {result.gate}: {result.detail}")
        elif result.stale:
            print(
                f"FAIL {result.gate}: passing gate is still allowlisted "
                f"({result.ticket}): {result.detail}"
            )
        elif result.result == "PASS":
            print(f"PASS {result.gate}: {result.detail}")
        else:
            ticket = f" [allowlisted: {result.ticket}]" if result.ticket else ""
            print(f"FAIL {result.gate}: {result.detail}{ticket}")
    if args.verdict is not None:
        print(f"{args.verdict}: {verdict_state}")

    if has_error:
        exit_code = 2
    elif withheld:
        exit_code = 1
    else:
        exit_code = 0

    if args.report is not None:
        duration_seconds = time.monotonic() - started
        label = args.verdict or "gates"
        evaluation = next(
            (
                evaluations[credential]
                for credential in ("injected", "explicit", "readonly", "admin")
                if credential in evaluations
            ),
            None,
        )
        platform_revision = (
            _observed_platform_revision(evaluation)
            if evaluation is not None
            else None
        )
        platform_pins = _platform_component_pins(evaluation)
        report_text = build_report(
            label=label,
            timestamp=timestamp,
            duration_seconds=duration_seconds,
            root=repository_root,
            results=results,
            verdict=args.verdict,
            verdict_state=verdict_state,
            platform_revision=platform_revision,
            platform_pins=platform_pins,
            mouseion_release=next(
                (e.mouseion_release for e in evaluations.values() if e.mouseion_release),
                None,
            ),
        )
        report_name = f"{timestamp.strftime('%Y%m%dT%H%M%SZ')}-{label}.md"
        report_path = args.report / report_name
        try:
            args.report.mkdir(parents=True, exist_ok=True)
            report_path.write_text(report_text, encoding="utf-8")
        except OSError as error:
            print(f"ERROR: cannot write report: {error}", file=sys.stderr)
            return 2
        print(f"Report: {report_path}")
    return exit_code


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
