from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import socket
import ssl
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/certificate_limit.py"
SPEC = importlib.util.spec_from_file_location("certificate_limit", SCRIPT)
limit = importlib.util.module_from_spec(SPEC)
sys.modules["certificate_limit"] = limit
SPEC.loader.exec_module(limit)

WILDCARD = "*.apps.justinhayes.me"
NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def rfc3339(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def entry(number: int, age: timedelta, **changed: object) -> dict:
    """A listed certificate that starts `age` ago."""
    start = NOW - age
    return {
        "id": str(number),
        "cert_sha256": f"{number:064x}",
        "pubkey_sha256": f"{number + 1000:064x}",
        "dns_names": [WILDCARD],
        "issuer": {"friendly_name": "Let's Encrypt", "caa_domains": ["letsencrypt.org"]},
        "not_before": rfc3339(start),
        "not_after": rfc3339(start + timedelta(days=90)),
        "revoked": False,
        **changed,
    }


def served(listed: dict) -> limit.Certificate:
    return limit.Certificate(
        listed["pubkey_sha256"],
        frozenset(listed["dns_names"]),
        datetime.fromisoformat(listed["not_after"]),
    )


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


class CertificateLimitTests(unittest.TestCase):
    def run_check(
        self, *pages: object, gateway: object = None
    ) -> tuple[int, str, str]:
        """Run the check with these pages, then the empty page that ends them."""
        self.requests: list[dict[str, list[str]]] = []
        answers = iter([*pages, []])

        def urlopen(url: str, timeout: float) -> io.BytesIO:
            self.assertTrue(url.startswith("https://api.certspotter.com/v1/issuances?"))
            self.requests.append(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query))
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, bytes):
                return io.BytesIO(answer)
            return io.BytesIO(json.dumps(answer).encode())

        if gateway is None:
            gateway = served(pages[0][-1])
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(limit.urllib.request, "urlopen", urlopen),
            mock.patch.object(limit, "served_certificate", return_value=gateway),
            mock.patch.object(limit, "datetime", FixedClock),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = limit.main([])
        return code, out.getvalue(), err.getvalue()

    def assert_cannot_tell(self, result: tuple[int, str, str], reason: str) -> None:
        code, out, err = result
        self.assertEqual(code, 2, out + err)
        self.assertEqual(out, "")
        self.assertIn("cannot tell", err)
        self.assertIn(reason, err)

    def test_available_certificates_are_counted(self) -> None:
        for name, ages, available in (
            ("one just issued", [HOUR], 4),
            ("four just issued", [HOUR] * 4, 1),
            ("restored after 34 hours, one hour late", [35 * HOUR], 5),
            ("not restored a minute earlier", [35 * HOUR - timedelta(minutes=1)], 4),
            ("never more than five", [90 * HOUR * 10, HOUR], 4),
            ("restored between issuances", [103 * HOUR] * 5 + [HOUR], 2),
        ):
            with self.subTest(name):
                page = [entry(n, age) for n, age in enumerate(ages)]
                code, out, err = self.run_check(page)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(out, f"{available} of 5 certificates available\n")

    def test_the_time_of_the_next_certificate_is_printed(self) -> None:
        # Oldest first, whatever the order of the list.
        ages = [2 * HOUR, 11 * HOUR, 6 * HOUR, 5 * HOUR, 4 * HOUR]
        page = [entry(n, age) for n, age in enumerate(ages)]
        code, out, err = self.run_check(page)
        self.assertEqual((code, err), (1, ""))
        # The first was issued 10 hours ago, so one is restored in 24.
        self.assertEqual(
            out,
            "0 of 5 certificates available\n"
            "next certificate available at 2026-12-30T12:00:00Z\n",
        )

    def test_one_is_available_from_the_printed_time_on(self) -> None:
        starts = [NOW - HOUR] * 5
        available, next_at = limit.availability(starts, NOW)
        self.assertEqual((available, next_at), (0, NOW + 34 * HOUR))
        self.assertEqual(limit.availability(starts, next_at)[0], 1)
        self.assertEqual(
            limit.availability(starts, next_at - timedelta(seconds=1))[0], 0
        )

    def test_the_wait_never_exceeds_34_hours(self) -> None:
        # Renewals can be exempt from the limit, so more than five can be listed.
        available, next_at = limit.availability([NOW - HOUR] * 8, NOW)
        self.assertEqual((available, next_at), (0, NOW + 34 * HOUR))

    def test_an_empty_or_expired_list_is_not_a_count_of_zero(self) -> None:
        current = entry(1, HOUR)
        self.assert_cannot_tell(
            self.run_check(gateway=served(current)), "no unexpired certificate"
        )
        expired = entry(1, timedelta(days=91))
        self.assert_cannot_tell(self.run_check([expired]), "no unexpired certificate")

    def test_a_failed_request_stops(self) -> None:
        def http_error(code: int) -> urllib.error.HTTPError:
            error = urllib.error.HTTPError("https://x", code, "", None, None)
            self.addCleanup(error.close)
            return error

        listed = entry(1, HOUR)
        for reason, answer in (
            ("HTTP 429", http_error(429)),
            ("HTTP 503", http_error(503)),
            ("URLError", urllib.error.URLError("unreachable")),
            ("TimeoutError", TimeoutError()),
        ):
            with self.subTest(reason):
                self.assert_cannot_tell(
                    self.run_check(answer, gateway=served(listed)), reason
                )
        # Also after a page that alone would have given a count.
        self.assert_cannot_tell(self.run_check([listed], http_error(429)), "HTTP 429")

    def test_malformed_data_stops(self) -> None:
        good = entry(1, HOUR)
        missing = entry(2, HOUR)
        del missing["not_before"]
        for name, page in (
            ("not JSON", b"<html>"),
            ("not a list", {"code": "rate_limited"}),
            ("not an object", [good, "x"]),
            ("a missing field", [good, missing]),
            ("no id", [good, entry(2, HOUR, id=None)]),
            ("a repeated id", [good, good]),
            ("no names", [good, entry(2, HOUR, dns_names=None)]),
            ("no public key", [good, entry(2, HOUR, pubkey_sha256=None)]),
            ("a bad time", [good, entry(2, HOUR, not_after="soon")]),
            ("a time without a zone", [good, entry(2, HOUR, not_before="2026-12-29T01:00:00")]),
            ("an unknown issuer", [good, entry(2, HOUR, issuer={"caa_domains": None})]),
            ("a bad issuer", [good, entry(2, HOUR, issuer={"caa_domains": [None]})]),
            ("no issuer domain", [good, entry(2, HOUR, issuer={"caa_domains": []})]),
        ):
            with self.subTest(name):
                self.assert_cannot_tell(
                    self.run_check(page, gateway=served(good)), "Cert Spotter"
                )

    def test_a_certificate_from_the_future_stops(self) -> None:
        self.assert_cannot_tell(self.run_check([entry(1, -HOUR)]), "clock")

    def test_every_page_is_read(self) -> None:
        first = [entry(1, HOUR), entry(2, HOUR)]
        second = [entry(3, HOUR)]
        code, out, _ = self.run_check(first, second, gateway=served(second[0]))
        self.assertEqual((code, out), (0, "2 of 5 certificates available\n"))
        self.assertEqual(
            [request.get("after") for request in self.requests], [None, ["2"], ["3"]]
        )
        for request in self.requests:
            self.assertEqual(request["domain"], ["apps.justinhayes.me"])
            self.assertEqual(request["include_subdomains"], ["true"])
            self.assertEqual(request["expand"], ["dns_names", "issuer.caa_domains"])

    def test_the_served_certificate_must_be_listed(self) -> None:
        listed = entry(1, HOUR)
        for name, other in (
            ("key", entry(2, HOUR)),
            ("names", {**listed, "dns_names": [WILDCARD, "justinhayes.me"]}),
            ("expiry", {**listed, "not_after": rfc3339(NOW + timedelta(days=30))}),
        ):
            with self.subTest(name):
                self.assert_cannot_tell(
                    self.run_check([listed], gateway=served(other)),
                    "does not list the certificate that the Gateway serves",
                )

    def test_other_names_and_issuers_are_ignored_and_revoked_ones_count(self) -> None:
        other_issuer = {"friendly_name": "Other", "caa_domains": ["ca.example"]}
        code, out, _ = self.run_check(
            [
                entry(1, HOUR, dns_names=["x.apps.justinhayes.me"]),
                entry(2, HOUR, dns_names=[WILDCARD, "apps.justinhayes.me"]),
                entry(3, HOUR, issuer=other_issuer),
                entry(4, HOUR, revoked=True),
                entry(5, HOUR),
            ]
        )
        self.assertEqual((code, out), (0, "3 of 5 certificates available\n"))

    def test_a_null_cert_sha256_is_accepted(self) -> None:
        code, out, _ = self.run_check([entry(1, HOUR, cert_sha256=None)])
        self.assertEqual((code, out), (0, "4 of 5 certificates available\n"))

    def test_an_unexpected_error_does_not_exit_1(self) -> None:
        err = io.StringIO()
        with (
            mock.patch.object(limit, "served_certificate", side_effect=RuntimeError),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(limit.main([]), 2)
        self.assertIn("unexpected RuntimeError", err.getvalue())


class ServedCertificateTests(unittest.TestCase):
    def test_an_unreachable_gateway_stops(self) -> None:
        err = io.StringIO()
        with (
            mock.patch.object(
                limit.socket, "create_connection", side_effect=ConnectionRefusedError
            ) as connect,
            mock.patch.object(limit.urllib.request, "urlopen") as urlopen,
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(limit.main([]), 2)
        self.assertEqual(connect.call_args.args, (("192.168.0.240", 443),))
        self.assertIn("the Gateway serves no trusted certificate", err.getvalue())
        urlopen.assert_not_called()

    def test_the_served_certificate_is_read_and_verified(self) -> None:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
        start = datetime.now(timezone.utc).replace(microsecond=0) - HOUR
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(1)
            .not_valid_before(start)
            .not_valid_after(start + timedelta(days=90))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(WILDCARD)]), False)
            .sign(key, hashes.SHA256())
        )
        pem = certificate.public_bytes(serialization.Encoding.PEM)
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with tempfile.NamedTemporaryFile() as file:
            file.write(pem)
            file.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            file.flush()
            server_context.load_cert_chain(file.name)
        trusting = ssl.create_default_context(cadata=pem.decode())

        def read(context: ssl.SSLContext) -> limit.Certificate:
            client, server = socket.socketpair()

            def serve() -> None:
                with server, contextlib.suppress(OSError):
                    server.settimeout(30)
                    server_context.wrap_socket(server, server_side=True).close()

            thread = threading.Thread(target=serve)
            thread.start()
            try:
                with (
                    mock.patch.object(
                        limit.socket, "create_connection", return_value=client
                    ),
                    mock.patch.object(
                        limit.ssl, "create_default_context", return_value=context
                    ),
                ):
                    return limit.served_certificate()
            finally:
                client.close()
                thread.join()

        public_key = key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        self.assertEqual(
            read(trusting),
            limit.Certificate(
                hashlib.sha256(public_key).hexdigest(),
                frozenset({WILDCARD}),
                start + timedelta(days=90),
            ),
        )
        with self.assertRaisesRegex(limit.CannotTell, "no trusted certificate"):
            read(ssl.create_default_context())


if __name__ == "__main__":
    unittest.main()
