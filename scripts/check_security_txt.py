#!/usr/bin/env python3
"""Check security.txt and the OpenPGP public key served next to it.

Checks:
  1. security.txt follows RFC 9116, using the sectxt validator
     (https://github.com/DigitalTrustCenter/sectxt). Errors fail. "Expires more than a
     year ahead" (long_expiry) also fails. Other recommendations are warnings.
  2. Expires is at least BLOCK_DAYS days ahead.
  3. gpg-key.txt contains exactly one OpenPGP PUBLIC key, and no private key material.
  4. The key is not revoked or expired, has a usable encryption key, and the encryption
     key stays valid at least BLOCK_DAYS days ahead.
  5. If security.txt is signed (clearsigned), the signature is valid and made by that key.
  6. Every ingress in the NAIS manifests (--manifest, --ingress-manifest) is
     https://<host>/.well-known/security.txt or https://<host>/.well-known/gpg-key.txt,
     exactly. For the prod manifest, the ingresses also match Canonical and Encryption.

Thresholds (BLOCK_DAYS, RENEW_DAYS, EXTEND_DAYS) come from config/security-txt.env.

Exit code 0 if every check passes, 1 otherwise. With --report-only the expiry checks
(2 and 4) never fail; the numbers are only reported. The daily workflow uses this, and
the outputs renew_expires, renew_key and new_expires, to decide whether to open a pull
request or an issue.

When GITHUB_OUTPUT / GITHUB_STEP_SUMMARY are set (GitHub Actions), the results are also
written there, and problems are shown as annotations.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from sectxt import Parser

SIGNED_HEADER = "-----BEGIN PGP SIGNED MESSAGE-----"
PUBLIC_KEY_HEADER = "-----BEGIN PGP PUBLIC KEY BLOCK-----"
MAX_FILE_SIZE = 32 * 1024
# sectxt recommendations that are treated as errors / ignored.
REC_AS_ERROR = {"long_expiry"}
REC_IGNORED = {"not_signed"}  # signing is optional in this repo, see README.md
# OpenPGP public key algorithm ids (RFC 4880 / RFC 9580)
ALGO_NAMES = {"1": "RSA", "2": "RSA-E", "3": "RSA-S", "16": "Elgamal", "17": "DSA",
              "18": "ECDH", "19": "ECDSA", "22": "EdDSA", "25": "X25519", "27": "Ed25519"}
WEAK_ALGOS = {"16", "17"}
CONFIG_KEYS = ("BLOCK_DAYS", "RENEW_DAYS", "EXTEND_DAYS")


def load_config(path: Path) -> dict[str, int]:
    """Read KEY=integer lines from the thresholds file and check that they fit together."""
    cfg: dict[str, int] = {}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"([A-Z_]+)=([0-9]{1,3})", line)
        if not m or m.group(1) not in CONFIG_KEYS:
            raise SystemExit(f"{path}:{n}: expected one of {', '.join(CONFIG_KEYS)}=<days>")
        cfg[m.group(1)] = int(m.group(2))
    missing = [k for k in CONFIG_KEYS if k not in cfg]
    if missing:
        raise SystemExit(f"{path}: missing {', '.join(missing)}")
    if not 0 < cfg["BLOCK_DAYS"] < cfg["RENEW_DAYS"]:
        raise SystemExit(f"{path}: BLOCK_DAYS must be > 0 and < RENEW_DAYS")
    if cfg["RENEW_DAYS"] + cfg["EXTEND_DAYS"] >= 365:
        raise SystemExit(f"{path}: RENEW_DAYS + EXTEND_DAYS must be < 365 "
                         "(RFC 9116: Expires less than a year ahead)")
    return cfg


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    values: dict[str, str] = field(default_factory=dict)
    expires_at: dt.datetime | None = None

    def error(self, msg: str, file: str | None = None) -> None:
        self.errors.append(msg)
        _annotate("error", msg, file)

    def warning(self, msg: str, file: str | None = None) -> None:
        self.warnings.append(msg)
        _annotate("warning", msg, file)


def _annotate(level: str, msg: str, file: str | None) -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    # Workflow commands: escape the characters GitHub treats specially.
    msg = msg.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    loc = f" file={file}" if file else ""
    print(f"::{level}{loc}::{msg}")


def _now() -> dt.datetime:
    override = os.environ.get("CHECK_NOW")  # for tests only, RFC 3339
    if override:
        return dt.datetime.fromisoformat(override.replace("Z", "+00:00"))
    return dt.datetime.now(dt.timezone.utc)


def _days_until(when: dt.datetime) -> float:
    return (when - _now()).total_seconds() / 86400


def _read_text(path: Path, report: Report) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        report.error(f"Cannot read {path}: {exc}", str(path))
        return None
    if len(raw) > MAX_FILE_SIZE:
        report.error(f"{path} is {len(raw)} bytes, larger than {MAX_FILE_SIZE}", str(path))
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        report.error(f"{path} is not valid UTF-8", str(path))
        return None
    if "PRIVATE KEY" in text:
        report.error(f"{path} contains PRIVATE KEY material. Remove it and rotate the key.",
                     str(path))
        return None
    return text


def _gpg(home: str, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["gpg", "--homedir", home, "--batch", "--no-tty", "--no-auto-key-retrieve",
         "--no-autostart", *args],
        input=stdin, capture_output=True, check=False,
    )


# ---------------------------------------------------------------------------
# security.txt
# ---------------------------------------------------------------------------

def check_security_txt(path: Path, min_days: int, report_only: bool, report: Report) -> str | None:
    text = _read_text(path, report)
    if text is None:
        return None
    file = str(path)

    parser = Parser(text.encode("utf-8"), recommend_unknown_fields=True, is_local=True)
    for err in parser.errors:
        report.error(f"RFC 9116: {err['code']}: {err['message']}"
                     + (f" (line {err['line']})" if err.get("line") else ""), file)
    for rec in parser.recommendations:
        if rec["code"] in REC_IGNORED:
            continue
        msg = f"RFC 9116 recommendation: {rec['code']}: {rec['message']}"
        if rec["code"] in REC_AS_ERROR:
            report.error(msg, file)
        else:
            report.warning(msg, file)
    for note in parser.notifications:
        report.warning(f"RFC 9116 note: {note['code']}: {note['message']}", file)

    signed = text.lstrip().startswith(SIGNED_HEADER)
    report.values["signed"] = "true" if signed else "false"

    expires = re.findall(r"^Expires:[ \t]*(\S+)[ \t]*\r?$", text, flags=re.MULTILINE | re.IGNORECASE)
    if len(expires) != 1:
        report.error("security.txt must have exactly one Expires field", file)
        return text
    report.values["expires"] = expires[0]
    try:
        when = dt.datetime.fromisoformat(expires[0].replace("Z", "+00:00"))
        if when.tzinfo is None:
            raise ValueError("no time zone")
    except ValueError:
        report.error(f"Expires is not an RFC 3339 date and time: {expires[0]}", file)
        return text
    days = _days_until(when)
    report.values["expires_days"] = str(int(days))
    if days < min_days and not report_only:
        report.error(f"Expires {expires[0]} is {int(days)} days ahead, the minimum is "
                     f"{min_days}. Extend it (see README.md).", file)
    report.expires_at = when

    enc = re.findall(r"^Encryption:[ \t]*(\S+)", text, flags=re.MULTILINE | re.IGNORECASE)
    if not any(u.startswith("https://") and u.endswith("/.well-known/gpg-key.txt") for u in enc):
        report.warning("No Encryption field points to https://…/.well-known/gpg-key.txt", file)
    return text


# ---------------------------------------------------------------------------
# OpenPGP key
# ---------------------------------------------------------------------------

def _epoch(value: str) -> dt.datetime | None:
    if not value:
        return None
    if value.isdigit():
        return dt.datetime.fromtimestamp(int(value), dt.timezone.utc)
    # ISO 8601 basic format (gpg with --fixed-list-mode may use it in some versions)
    return dt.datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=dt.timezone.utc)


def check_key(path: Path, min_days: int, report_only: bool, security_txt: str | None,
              report: Report) -> None:
    text = _read_text(path, report)
    if text is None:
        return
    file = str(path)
    if text.count(PUBLIC_KEY_HEADER) != 1:
        report.error(f"{path} must contain exactly one '{PUBLIC_KEY_HEADER}'", file)
        return

    with tempfile.TemporaryDirectory() as home:
        os.chmod(home, 0o700)
        res = _gpg(home, "--with-colons", "--fixed-list-mode", "--with-fingerprint",
                   "--show-keys", str(path))
        if res.returncode != 0:
            report.error(f"gpg cannot read {path}: {res.stderr.decode(errors='replace').strip()}",
                         file)
            return
        records = [line.split(":") for line in res.stdout.decode().splitlines()]

        if any(r[0] in ("sec", "ssb") for r in records):
            report.error(f"{path} contains a secret key. Remove it and rotate the key.", file)
            return
        primaries = [r for r in records if r[0] == "pub"]
        if len(primaries) != 1:
            report.error(f"{path} must contain exactly one public key, found {len(primaries)}",
                         file)
            return

        # Group records: pub + its fpr/uid, sub + its fpr
        keys: list[dict] = []
        uids: list[str] = []
        for r in records:
            if r[0] in ("pub", "sub"):
                keys.append({"type": r[0], "validity": r[1], "length": r[2], "algo": r[3],
                             "created": r[5], "expires": r[6], "caps": r[11], "fpr": ""})
            elif r[0] == "fpr" and keys and not keys[-1]["fpr"]:
                keys[-1]["fpr"] = r[9]
            elif r[0] == "uid" and r[1] not in ("r", "e"):
                uids.append(r[9])
        primary = keys[0]
        report.values["key_fingerprint"] = primary["fpr"]

        now = _now()

        def usable(k: dict) -> bool:
            exp = _epoch(k["expires"])
            return k["validity"] not in ("r", "e", "i", "d") and (exp is None or exp > now)

        if not usable(primary):
            report.error(f"The key {primary['fpr']} is revoked or expired", file)
            return

        for k in keys:
            if k["algo"] in WEAK_ALGOS:
                report.warning(f"Key {k['fpr']} uses {ALGO_NAMES.get(k['algo'], k['algo'])}, "
                               "which is outdated. Use Ed25519/Cv25519 or RSA 3072+.", file)
            elif k["algo"] in ("1", "2", "3") and k["length"].isdigit() and int(k["length"]) < 3072:
                report.warning(f"Key {k['fpr']} is RSA {k['length']}. Use RSA 3072+ or "
                               "Ed25519/Cv25519 for the next key.", file)

        # Lowercase capability letters belong to the (sub)key itself.
        enc_keys = [k for k in keys if "e" in k["caps"] and usable(k)]
        if not enc_keys:
            report.error("The key has no valid encryption (sub)key. Researchers cannot "
                         "encrypt reports to it.", file)
            return

        # The encryption capability ends when the best encryption subkey or the
        # primary key expires, whichever comes first.
        def exp_or_max(k: dict) -> dt.datetime:
            return _epoch(k["expires"]) or dt.datetime.max.replace(tzinfo=dt.timezone.utc)

        best_enc = max(enc_keys, key=exp_or_max)
        effective = min(exp_or_max(primary), exp_or_max(best_enc))
        if effective.year == dt.MAXYEAR:
            report.values["key_expires"] = "never"
            report.warning("The key never expires. A key with an expiry date (extended "
                           "every year) limits the damage if it is lost.", file)
        else:
            days = _days_until(effective)
            report.values["key_expires"] = effective.strftime("%Y-%m-%dT%H:%M:%SZ")
            report.values["key_expires_days"] = str(int(days))
            if days < min_days and not report_only:
                report.error(f"The encryption key expires {report.values['key_expires']}, "
                             f"{int(days)} days ahead. The minimum is {min_days}. "
                             "Extend the expiry date (see README.md).", file)

        contacts = re.findall(r"^Contact:[ \t]*mailto:(\S+)", security_txt or "",
                              flags=re.MULTILINE | re.IGNORECASE)
        if contacts and not any(c.lower() in u.lower() for c in contacts for u in uids):
            report.warning(f"No user ID on the key matches a Contact address ({', '.join(contacts)})",
                           file)

        # Signed security.txt: verify with exactly this key.
        if security_txt and security_txt.lstrip().startswith(SIGNED_HEADER):
            imp = _gpg(home, "--import", str(path))
            if imp.returncode != 0:
                report.error("Cannot import the key to verify the signature", file)
                return
            ver = _gpg(home, "--status-fd", "1", "--verify", stdin=security_txt.encode())
            status = ver.stdout.decode(errors="replace")
            m = re.search(r"^\[GNUPG:\] VALIDSIG \S+ .* ([0-9A-F]{40})$", status, re.MULTILINE)
            if ver.returncode != 0 or not m or m.group(1) != primary["fpr"]:
                report.error("security.txt is signed, but the signature is not a valid "
                             f"signature by {primary['fpr']}. Sign it again (see README.md).",
                             "well-known/security.txt")
            else:
                report.values["signature"] = "valid"


# ---------------------------------------------------------------------------
# NAIS manifest vs. security.txt
# ---------------------------------------------------------------------------

# The only paths this app serves. An ingress for anything else could take a path away
# from another app on the same host (NAIS routes the longest matching path).
ALLOWED_INGRESS_PATHS = ("/.well-known/security.txt", "/.well-known/gpg-key.txt")


def manifest_ingresses(path: Path) -> list[str]:
    """The ingress URLs in a NAIS manifest (spec.ingresses), parsed as YAML.

    Raises ValueError when the file is not a single NAIS Application, or when
    spec.ingresses is missing or not a list of strings. A manifest that cannot be read
    must fail the check, never pass it with zero ingresses.
    """
    docs = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d is not None]
    if len(docs) != 1 or not isinstance(docs[0], dict):
        raise ValueError("expected exactly one YAML document")
    doc = docs[0]
    if doc.get("kind") != "Application":
        raise ValueError(f"expected kind: Application, found {doc.get('kind')!r}")
    ingresses = (doc.get("spec") or {}).get("ingresses")
    if not isinstance(ingresses, list) or not ingresses:
        raise ValueError("spec.ingresses is missing, empty or not a list")
    if not all(isinstance(u, str) for u in ingresses):
        raise ValueError("every item in spec.ingresses must be a URL string")
    return ingresses


def ingress_problem(url: str) -> str | None:
    """Why an ingress URL is not allowed for this app, or None if it is."""
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        return "is not a valid URL"
    if u.scheme != "https":
        return "must use https://"
    if not u.hostname or u.username or u.password or port is not None:
        return "must be https://<host>/<path>, without user, password or port"
    if u.query or u.fragment or url.endswith(("?", "#")):
        return "must not have a query string or fragment"
    if u.path not in ALLOWED_INGRESS_PATHS:
        return ("must have exactly the path " + " or ".join(ALLOWED_INGRESS_PATHS)
                + f", not {u.path or '/'!r}")
    return None


def check_ingresses(path: Path, report: Report) -> list[str] | None:
    """Every ingress routes exactly one of the two files, from the root of its host."""
    file = str(path)
    try:
        ingresses = manifest_ingresses(path)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        report.error(f"Cannot read the ingresses in {path}: {exc}", file)
        return None
    for url in ingresses:
        problem = ingress_problem(url)
        if problem:
            report.error(f"Ingress {url} {problem}. This app may only receive its own two "
                         "files, so it can never take a path away from another app.", file)
    # scripts/smoke_test.sh reads the same list without a YAML parser (awk), so the
    # list must be written in the one layout it understands.
    text = path.read_text(encoding="utf-8")
    block = re.search(r"^  ingresses:\n((?:    - .*\n|[ \t]*#.*\n|[ \t]*\n)+)", text, re.MULTILINE)
    simple = re.findall(r"^    - (\S+)", block.group(1), re.MULTILINE) if block else []
    if simple != ingresses:
        report.error("Write spec.ingresses as a block list: '  ingresses:' followed by one "
                     "'    - https://…' line per ingress (scripts/smoke_test.sh depends on it)",
                     file)
    dupes = sorted({u for u in ingresses if ingresses.count(u) > 1})
    for url in dupes:
        report.error(f"Ingress {url} is listed more than once", file)
    return ingresses


def check_manifest(path: Path, security_txt: str | None, report: Report) -> None:
    """Ingress rules, plus: prod ingresses match Canonical and Encryption in security.txt."""
    ingresses = check_ingresses(path, report)
    if ingresses is None or security_txt is None:
        return
    file = str(path)
    canonical = set(re.findall(r"^Canonical:[ \t]*(\S+)", security_txt,
                               flags=re.MULTILINE | re.IGNORECASE))
    for url in ingresses:
        if urlsplit(url).path == "/.well-known/security.txt" and url not in canonical:
            report.error(f"Ingress {url} has no matching 'Canonical: {url}' in security.txt",
                         "well-known/security.txt")
    enc = re.findall(r"^Encryption:[ \t]*(\S+)", security_txt, flags=re.MULTILINE | re.IGNORECASE)
    for url in enc:
        if url.startswith("https://") and url not in ingresses:
            report.error(f"Encryption {url} is not an ingress in {path}", file)
    redirected = sorted(canonical - set(ingresses))
    if redirected:
        report.values["canonical_not_ingress"] = " ".join(redirected)


# ---------------------------------------------------------------------------

def write_github(report: Report) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            for k, v in report.values.items():
                fh.write(f"{k}={v}\n")
            fh.write(f"ok={'true' if not report.errors else 'false'}\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("### security.txt check\n\n| | |\n|---|---|\n")
            for k, v in report.values.items():
                fh.write(f"| {k} | `{v}` |\n")
            fh.write(f"| result | {'✅ passed' if not report.errors else '❌ failed'} |\n\n")
            for e in report.errors:
                fh.write(f"- ❌ {e}\n")
            for w in report.warnings:
                fh.write(f"- ⚠️ {w}\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--security-txt", type=Path, default=Path("well-known/security.txt"))
    ap.add_argument("--key", type=Path, default=Path("well-known/gpg-key.txt"))
    ap.add_argument("--config", type=Path, default=Path("config/security-txt.env"),
                    help="thresholds file (default config/security-txt.env)")
    ap.add_argument("--report-only", action="store_true",
                    help="report expiry days, do not fail on them")
    ap.add_argument("--manifest", type=Path, default=None,
                    help="prod NAIS manifest: ingress rules, and ingresses must match "
                         "Canonical/Encryption in security.txt")
    ap.add_argument("--ingress-manifest", type=Path, action="append", default=[],
                    help="other NAIS manifest (e.g. dev): ingress rules only. Repeatable.")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    args = ap.parse_args()

    cfg = load_config(args.config)
    min_days = cfg["BLOCK_DAYS"]

    report = Report()
    txt = check_security_txt(args.security_txt, min_days, args.report_only, report)
    check_key(args.key, min_days, args.report_only, txt, report)
    if args.manifest:
        check_manifest(args.manifest, txt, report)
    for m in args.ingress_manifest:
        check_ingresses(m, report)

    # Decisions for the daily workflow.
    renew = cfg["RENEW_DAYS"]
    report.values["block_days"] = str(min_days)
    report.values["renew_days"] = str(renew)
    exp_days = report.values.get("expires_days")
    key_days = report.values.get("key_expires_days")
    report.values["renew_expires"] = str(exp_days is not None and int(exp_days) < renew).lower()
    report.values["renew_key"] = str(key_days is not None and int(key_days) < renew).lower()
    if report.expires_at is not None:
        now = _now()
        new = max(report.expires_at, now) + dt.timedelta(days=cfg["EXTEND_DAYS"])
        report.values["new_expires"] = new.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    write_github(report)

    if args.json:
        print(json.dumps({"ok": not report.errors, "errors": report.errors,
                          "warnings": report.warnings, **report.values}, indent=2))
    else:
        for k, v in report.values.items():
            print(f"{k}: {v}")
        for w in report.warnings:
            print(f"WARNING: {w}")
        for e in report.errors:
            print(f"ERROR: {e}")
        print("OK" if not report.errors else "FAILED")
    return 0 if not report.errors else 1


if __name__ == "__main__":
    sys.exit(main())
