# security.txt on NAIS

Nav's shared [`security.txt`](https://www.rfc-editor.org/rfc/rfc9116) (RFC 9116) and the OpenPGP public key for vulnerability reports, served from a minimal nginx container on NAIS:

* `https://www.nav.no/.well-known/security.txt`
* `https://www.nav.no/.well-known/gpg-key.txt`
* the same on `https://nav.no`, and on every subdomain that opts in ([Using this security.txt for your team](#using-this-securitytxt-for-your-team))

One file for all of Nav means one place to keep the contact details, the key and the expiry date up to date. Teams point to it instead of keeping their own copy.

Contact [`Team ISOC`](https://teamkatalog.nav.no/team/7efbfb23-b200-4507-9153-736e7fbcf8da):
* Slack: #soc
* E-mail: soc@nav.no

## Documentation

| Document | Content |
|----------|---------|
| [README.md](README.md) | This page: what the repository does, how teams use it, how `Expires` and the key are kept valid |
| [workflows-and-tests.md](workflows-and-tests.md) | Every workflow and test, the thresholds, tool pinning, Slack notifications, signed commits |
| [auto-update.md](auto-update.md) | The GitHub App, and how new base images are merged and deployed without a person |
| [repo-setup.md](repo-setup.md) | One-time setup of the repository, step by step with `gh` commands |

## What the service does

The image is the Chainguard nginx image with one config file and the two files from `well-known/`. There is no build step.

| Request | Response |
|---------|----------|
| `GET`/`HEAD /.well-known/security.txt` | `200`, `well-known/security.txt`, `text/plain; charset=utf-8` |
| `GET`/`HEAD /.well-known/gpg-key.txt` | `200`, `well-known/gpg-key.txt`, `text/plain; charset=utf-8` |
| `/isalive`, `/isready` | `200 OK` (NAIS probes; not reachable through the ingresses) |
| Any other path | `404 Not Found` (plain text) |
| Any other method | `405 Method Not Allowed` (plain text) |

Every response has `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'`, `Referrer-Policy: no-referrer` and an `X-Request-Id`. The `Server` header has no version.

The NAIS ingresses route **only the two exact file paths** to this app, never the whole `/.well-known/` directory. Other apps keep their own files under `/.well-known/` on the same hosts. A request for any other path on those hosts never reaches this container.

> **HSTS:** `nav.no` is on the HSTS preload list. The value in `nginx/nginx.conf` (`max-age=63072000; includeSubDomains; preload`) must not be weaker than what the nav.no frontend sends. Compare with `curl -sI https://www.nav.no/ | grep -i strict-transport`.

### Logging

Every request is logged as one JSON object per line, for investigations. NAIS ships the log to the log platform, where every field can be searched. Each entry has:
* the direct peer address and port (normally the ingress controller)
* `X-Forwarded-For`, `X-Original-Forwarded-For`, `X-Real-IP`, `Forwarded`, `Via` and `X-Proxied-By`, raw as received
* the request line with the query string, the host, the method, the status and the sizes
* the user agent, the referer, the `Accept*` headers
* the request id, `X-Cloud-Trace-Context` and `traceparent`, for following a request through the ingress logs

`Cookie` and `Authorization` are never logged, because browsers send nav.no session cookies to these URLs too. Clients can forge the forwarding headers, so trust only the entry the ingress added (the right-most `X-Forwarded-For` entry). The health checks are not logged.

The log contains personal data (IP addresses, user agents). Its purpose is security investigations. Retention and access follow the NAIS log platform. Make sure this processing is in the team's record of processing activities.

## How changes reach prod

All changes go through pull requests to `main`, with signed commits and green checks. Changes from people need one approval from `isoc`. A merge deploys to dev, then to prod, and the live URLs are verified after each step.

New base image digests are the only exception: they are merged and deployed every night without a person, but only if the image is signed by Chainguard and every check passes. See [auto-update.md](auto-update.md).

## Using this security.txt for your team

Do you run `xyz.nav.no` and want Nav's `security.txt` there, without maintaining your own? There are two ways. Both need a pull request to **this** repository that adds the line below to `well-known/security.txt`:

```
Canonical: https://xyz.nav.no/.well-known/security.txt
```

RFC 9116 says that a `security.txt` applies only to the host it was fetched from. If that URL is not in a `Canonical` field, the content should not be trusted. The `Canonical` line is what makes the file valid for your host.

### a. Redirect from your own app

Your app answers `GET https://xyz.nav.no/.well-known/security.txt` with a `301` (or `308`) to `https://www.nav.no/.well-known/security.txt`. nginx example:

```nginx
location = /.well-known/security.txt {
    return 301 https://www.nav.no/.well-known/security.txt;
}
```

* Redirect exactly this one path to exactly this URL, over HTTPS. Never build the target from the request: that would be an open redirect.
* RFC 9116 allows the redirect. Researchers follow it, and check that it stays within the organisation.
* The daily check follows your redirect and posts to Slack if it breaks. Only your team can fix it.

Use this when your app is **not** on NAIS prod-gcp (on-prem, another platform, a vendor), or when you want to keep all routing for your host in your own app.

### b. An ingress for your host in this repository

In the same pull request, add your host to `.nais/prod.yaml`:

```yaml
  ingresses:
    # ...
    - https://xyz.nav.no/.well-known/security.txt
```

This app then serves the file directly on your host. There is no redirect, and the file is verified after every deploy.

* Only `security.txt`. The `Encryption` field points to the key on `www.nav.no`.
* The host must be on a NAIS ingress domain in prod-gcp that researchers can reach: `nav.no` or `ansatt.nav.no`. Hosts under `intern.nav.no` are only reachable through naisdevice.
* NAIS routes the longest matching path. If your app has the ingress `https://xyz.nav.no` (path `/`), this app wins for that one file, and all your other paths stay yours. If your app already has an ingress for `/.well-known/security.txt`, remove it first.
* Someone from the team that owns the host must approve the pull request, because it changes routing on their host.

Use this when your app runs on NAIS prod-gcp. It is the preferred option.

### For both options

* Only public hosts. The `Canonical` lines are public and list every host.
* The PR check rejects an ingress that is not exactly one of the two file paths (so this app can never take over another path on your host), and an ingress without a matching `Canonical`. The daily check catches a `Canonical` URL that no longer serves the file.
* To stop, remove the `Canonical` line (and the ingress, for b) in a pull request.
* Do **not** copy the file into your own app. A copy is not updated when `Expires`, the contact or the key changes.

## Keeping security.txt valid

The thresholds are in [`config/security-txt.env`](config/security-txt.env): renewal starts at **60** days left, and deploys are blocked at **30** days left.

### Expires

RFC 9116 requires `Expires` and recommends a date less than a year ahead. It makes sure someone looks at the content regularly.

1. When fewer than 60 days are left, the daily check opens the pull request **Extend security.txt Expires to …**. The new date is the current `Expires` (or today, if that is later) plus 300 days. It is always less than a year ahead, and stays the same from day to day.
2. Slack (#isoc-gitops) gets a message, and reminders at 30, 14, 7, 3 and 1 days left.
3. A person goes through the checklist in the pull request (contact, `Canonical`, key, URLs), approves and merges. The merge deploys the new date.
4. If fewer than 30 days are left, every deploy fails, including the nightly base image update, until the pull request is merged.

To change `Expires` or anything else by hand, edit `well-known/security.txt` in a pull request. The `security.txt` check tells you if something is wrong.

### The OpenPGP key

`well-known/gpg-key.txt` holds **only the public key** of `soc@nav.no`, ASCII-armored:

```bash
gpg --armor --export soc@nav.no > well-known/gpg-key.txt
```

The checks require exactly one public key, a valid encryption subkey, and no secret key material. Use Ed25519/Cv25519 or RSA 3072+, and give the key an expiry date that is extended every year. The private key never goes into this repository, GitHub secrets or a CI job. It stays with the SOC.

Until a real key is committed, the placeholder file makes the checks fail on purpose.

### Extending the OpenPGP key

When fewer than 60 days are left, the daily check opens the issue **OpenPGP key for security.txt expires …** and posts to Slack. A bot cannot extend a key, so the key holder runs:

```bash
FPR=<fingerprint from the issue>
gpg --quick-set-expire "$FPR" 1y          # primary key
gpg --quick-set-expire "$FPR" 1y '*'      # all subkeys
gpg --armor --export "$FPR" > well-known/gpg-key.txt
```

Commit (signed), open a pull request, get an approval and merge. The fingerprint stays the same, so nothing else changes. Close the issue when *Verify prod* is green. A new key (a new fingerprint) works the same way: replace the file and check that `Encryption` still points to it.

### Signing (optional, off by default)

RFC 9116 recommends signing `security.txt` with OpenPGP. This repository does not sign by default:

* Signing in CI would put a private key in GitHub. If the same key also decrypts vulnerability reports, a leak exposes those reports.
* Signing by hand means every renewal of `Expires` needs the key holder.
* The file is served over HTTPS from `nav.no`, which already shows where it comes from.

If you want a signature, the key holder signs by hand, and the checks verify it against `gpg-key.txt`:

```bash
gpg --local-user soc@nav.no --clearsign --output well-known/security.txt security.txt.unsigned
```

The daily check never edits a signed file. It fails and asks for a manual renewal instead.

## Files

| Path | Content |
|------|---------|
| `Dockerfile`, `.dockerignore` | Chainguard nginx + config + the two files |
| `nginx/nginx.conf` | The whole nginx configuration, including the log format |
| `well-known/` | The served files |
| `config/security-txt.env` | Expiry thresholds, read by the checks and all workflows |
| `.nais/` | NAIS manifests (dev, prod) and owner |
| `scripts/` | Checks and tests (see [workflows-and-tests.md](workflows-and-tests.md)), pinned Python tools |
| `tools/` | Pinned Go tools (actionlint) |
| `.github/` | Workflows, Dependabot, CODEOWNERS |

## References

| Name | Link |
|------|------|
| RFC 9116 – security.txt | [rfc-editor.org](https://www.rfc-editor.org/rfc/rfc9116) |
| securitytxt.org | [securitytxt.org](https://securitytxt.org/) |
| sectxt validator | [DigitalTrustCenter/sectxt](https://github.com/DigitalTrustCenter/sectxt) |
| Chainguard nginx | [images.chainguard.dev](https://images.chainguard.dev/directory/image/nginx/overview) |
| NAIS environments and domains | [doc.nais.io](https://doc.nais.io/workloads/reference/environments/) |
| HSTS preload status | [hstspreload.org](https://hstspreload.org/?domain=nav.no) |
