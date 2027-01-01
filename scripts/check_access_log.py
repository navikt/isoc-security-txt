#!/usr/bin/env python3
"""Check the nginx access log written during the container smoke test.

    docker logs security-txt 2>&1 | scripts/check_access_log.py

Run after `scripts/smoke_test.sh container`, which sends a marker request. Checks:
  1. Every access log line is one valid JSON object with all the expected fields.
  2. The marker request is logged with its source IP, forwarding headers, user agent,
     referer, query string and request id, exactly as sent.
  3. The Cookie and Authorization values of the marker request are not in the log.
  4. The NAIS health checks are not logged.

Standard library only. Exit code 0 when every check passes.
"""

from __future__ import annotations

import json
import sys

REQUIRED_FIELDS = {
    "@timestamp", "log_type", "message", "request_id", "client_ip", "client_port",
    "x_forwarded_for", "x_original_forwarded_for", "x_real_ip", "forwarded", "via",
    "x_proxied_by", "x_forwarded_proto", "x_forwarded_host", "x_forwarded_port",
    "x_request_id", "x_cloud_trace_context", "traceparent", "host", "http_host", "method",
    "request", "request_uri", "uri", "query_string", "protocol", "status", "bytes_sent",
    "body_bytes_sent", "request_length", "request_time", "user_agent", "referer", "accept",
    "accept_language", "accept_encoding", "content_type", "content_length", "connection",
    "connection_requests", "server_addr",
}
NUMERIC_FIELDS = {"status", "bytes_sent", "body_bytes_sent", "request_length",
                  "request_time", "connection_requests"}
# Must match the marker request in scripts/smoke_test.sh
MARKER = {
    "user_agent": 'smoke-test-marker "quoted" agent',
    "x_forwarded_for": "203.0.113.7, 198.51.100.1",
    "x_real_ip": "203.0.113.7",
    "forwarded": "for=203.0.113.7;proto=https",
    "via": "1.1 smoke-test-proxy",
    "x_proxied_by": "smoke-test-proxy",
    "x_forwarded_proto": "https",
    "x_request_id": "smoke-test-request-id-1",
    "request_id": "smoke-test-request-id-1",
    "referer": "https://example.test/smoke",
    "request_uri": "/.well-known/security.txt?marker=1",
    "query_string": "marker=1",
    "method": "GET",
    "status": 200,
}
CANARY = "LOG-LEAK-CANARY"


def main() -> int:
    text = sys.stdin.read()
    errors: list[str] = []

    if CANARY in text:
        errors.append("The Cookie or Authorization value of the marker request is in the log")

    entries = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.startswith("{"):
            continue  # nginx error log lines (start-up notices) are plain text
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"Line {n} is not valid JSON ({exc}): {line[:120]}")
            continue
        missing = REQUIRED_FIELDS - entry.keys()
        if missing:
            errors.append(f"Line {n} is missing fields: {', '.join(sorted(missing))}")
        for f in NUMERIC_FIELDS & entry.keys():
            if not isinstance(entry[f], (int, float)):
                errors.append(f"Line {n}: {f} is not a number: {entry[f]!r}")
        entries.append(entry)

    if len(entries) < 10:
        errors.append(f"Only {len(entries)} access log entries found, expected the smoke test's requests")

    markers = [e for e in entries if e.get("user_agent") == MARKER["user_agent"]]
    if len(markers) != 1:
        errors.append(f"Expected 1 log entry for the marker request, found {len(markers)}")
    else:
        m = markers[0]
        for k, v in MARKER.items():
            if m.get(k) != v:
                errors.append(f"Marker entry: {k} is {m.get(k)!r}, expected {v!r}")
        if not m.get("client_ip"):
            errors.append("Marker entry: client_ip is empty")

    if any(e.get("uri") in ("/isalive", "/isready") for e in entries):
        errors.append("Health check requests are logged")

    print(f"{len(entries)} access log entries checked")
    for e in errors:
        print(f"ERROR: {e}")
    if not errors:
        print("Access log OK: valid JSON, all fields, marker request complete, no cookie or token")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
