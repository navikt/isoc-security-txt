# Workflows and tests

This document describes every workflow and test in the repository, how they are configured, and what they need. The one-time setup commands are in [repo-setup.md](repo-setup.md). The automatic merge of base images is explained in [auto-update.md](auto-update.md).

## Overview

| Workflow | File | Trigger | Permissions | Environment | Secrets and variables |
|----------|------|---------|-------------|-------------|-----------------------|
| PR check | `pr-check.yaml` | Pull request to `main`, manual | `contents: read` (+ `pull-requests: read` in *Signed commits*) | – | – |
| Build and deploy | `main.yaml` | Push to `main` (deploy-relevant paths), manual | `contents: read`, `id-token: write` in build/deploy jobs | `dev`, `prod` | `NAIS_WORKLOAD_IDENTITY_PROVIDER`, `NAIS_MANAGEMENT_PROJECT_ID`, `SLACK_WEBHOOK_URL` |
| Image digest update | `digestabot.yaml` | Nightly 02:13 UTC, manual | `contents: read` (the App token does the writing) | `bot` | `BOT_CLIENT_ID`, `BOT_PRIVATE_KEY`, `SLACK_WEBHOOK_URL` |
| Daily check | `daily-check.yaml` | Daily 05:37 UTC, manual | `contents: read`, `issues: write` in *Key expiry issue* | `bot` (only *Propose a new Expires*) | `BOT_CLIENT_ID`, `BOT_PRIVATE_KEY`, `SLACK_WEBHOOK_URL` |
| Dependabot | `.github/dependabot.yml` | Daily (actions), weekly (pip, gomod) | – | – | – |

Every workflow starts with `permissions: {}`, and each job asks only for what it needs. Every action is pinned to a full commit SHA. Values from GitHub contexts are passed to scripts as environment variables, never written into the script, so a branch name or commit message cannot inject commands. `zizmor` checks this on every pull request.

Run any workflow by hand with `gh workflow run <file> [--ref <branch>]`, and follow it with `gh run watch`.

## PR check (`pr-check.yaml`)

Runs on every pull request to `main`. It pushes and deploys nothing. **All five jobs are required status checks** in the ruleset `main: checks`. A pull request cannot be merged, by a person or by the App, until all five are green.

| Job | Steps |
|-----|-------|
| **Lint** | `hadolint` on the `Dockerfile` (fails on warnings, including an unpinned base image) · `actionlint` on all workflows (syntax, expressions, embedded shell via shellcheck) · `zizmor` on `.github/` (workflow security: injection, permissions, credentials, unpinned actions) · `shellcheck` on `scripts/*.sh` · no private key block (`-----BEGIN … PRIVATE KEY`) anywhere in the repository |
| **security.txt** | `scripts/check_security_txt.py --manifest .nais/prod.yaml --ingress-manifest .nais/dev.yaml` (see [the check script](#scriptscheck_security_txtpy)) |
| **Build and smoke test** | `cosign verify` of the base image against Chainguard's release workflow identity · `docker build` · run with NAIS-like restrictions (non-root, read-only root file system, `/tmp` only, no capabilities, 64 MiB) · `scripts/smoke_test.sh container` · `scripts/check_access_log.py` on the container log |
| **Digest PR guard** | On the branch `update-digests` only: `scripts/verify_digest_pr.sh` (only the digest on `FROM` lines changed). Other pull requests pass. |
| **Signed commits** | Every commit in the pull request has a verified signature (see [Signed commits](#signed-commits)) |

## Build and deploy (`main.yaml`)

Runs when a push to `main` changes a file the deploy depends on: `Dockerfile`, `.dockerignore`, `nginx/**`, `well-known/**`, `.nais/dev.yaml`, `.nais/prod.yaml`, `config/**`, the scripts the workflow runs, or the workflow itself. Updates of lint tools do not start a deploy.

```
Check security.txt ─► Build and push image ─► Deploy to dev ─► Verify dev ─► Deploy to prod ─► Verify prod
                                                                                              └─► Slack (always)
```

| Job | Does |
|-----|------|
| Check security.txt | Same as the PR check job. Run again because time has passed since the PR: `Expires` and the key must still have at least `BLOCK_DAYS` left. |
| Build and push image | `nais/docker-build-push`: builds, pushes to Nav's registry (GAR), signs the image and attaches an SBOM. One image for both environments. |
| Deploy to dev | `nais/deploy` with `.nais/dev.yaml` to dev-gcp. Waits for the rollout. |
| Verify dev | `scripts/smoke_test.sh live .nais/dev.yaml`: every dev ingress serves the files from this commit. Retries 6 times, 20 s apart, while the ingress updates. |
| Deploy to prod | The same image to prod-gcp. No manual approval. Runs only if *Verify dev* passed. |
| Verify prod | `scripts/smoke_test.sh live .nais/prod.yaml`, with the same retries |
| Slack | The result of every job, the commit, the image and a link to the run. No message when a newer run cancelled this one. |

`concurrency` cancels an older run when a newer one starts, so an outdated image is never promoted to prod. The environments `dev` and `prod` only allow `main`.

## Image digest update (`digestabot.yaml`)

Every night, Digestabot opens or updates the pull request **Update base image digests** when Chainguard has published a new image. The workflow waits for the checks and merges it. The full description is in [auto-update.md](auto-update.md).

## Daily check (`daily-check.yaml`)

| Job | Does |
|-----|------|
| Check expiry | `check_security_txt.py --report-only` (with both manifests): reports the days left on `Expires` and on the key, and decides from `config/security-txt.env` whether to renew. Fails only on structural errors (an invalid file, a missing key). |
| Check live URLs | `smoke_test.sh live .nais/prod.yaml --with-redirects`: every prod ingress, and every `Canonical` URL that is not an ingress (subdomains that redirect to us), returns exactly the `security.txt` in `main`. |
| Propose a new Expires | If `Expires` has fewer than `RENEW_DAYS` left: opens or updates the PR **Extend security.txt Expires to …** as the App, with a signed commit. A person must review and merge it. Never edits a signed file. |
| Key expiry issue | If the key has fewer than `RENEW_DAYS` left: opens the issue **OpenPGP key for security.txt expires …**, or updates the existing one (label `gpg-key-expiry`). |
| Slack | Only when a person needs to act. See [Slack notifications](#slack-notifications). |

The `Expires` PR is opened by the App, not with `GITHUB_TOKEN`, so the PR checks run on it.

## Dependabot (`.github/dependabot.yml`)

Opens pull requests for new versions of everything pinned in the repository (see [Tool pinning](#tool-pinning-and-updates)). New releases wait 7 days (cooldown) before Dependabot proposes them, except security updates. Dependabot signs its commits, so they pass the signature rule. A person reviews and merges every Dependabot pull request.

## Tests and checks

### `scripts/check_security_txt.py`

Used by the PR check, `main.yaml` and the daily check. Python, with the validator [sectxt](https://github.com/DigitalTrustCenter/sectxt) from the Dutch Digital Trust Center.

| Area | Fails when |
|------|-----------|
| RFC 9116 | sectxt reports an error, or `Expires` is more than a year ahead (`long_expiry`). Other recommendations are warnings. |
| Expires | There is not exactly one `Expires`, it is not RFC 3339, or it has fewer than `BLOCK_DAYS` left (not with `--report-only`) |
| File | Larger than 32 KiB, not UTF-8, or contains `PRIVATE KEY` |
| Key | Not exactly one public key block, a secret key, more than one key, revoked or expired, no valid encryption (sub)key, or the encryption key has fewer than `BLOCK_DAYS` left (not with `--report-only`). Warnings: no expiry date, DSA/Elgamal, RSA below 3072 bits, no user ID matching the `Contact` address. |
| Signature | `security.txt` is clearsigned, but the signature is not a valid signature by the key in `gpg-key.txt` |
| Ingresses (`--manifest`, `--ingress-manifest`) | An ingress is not exactly `https://<host>/.well-known/security.txt` or `https://<host>/.well-known/gpg-key.txt`: a host root, a directory, another file, a sub-path such as `/minside/.well-known/…`, `http://`, a port, a query string or a trailing slash. Also: an ingress listed twice, a manifest that cannot be parsed as one NAIS `Application` with `spec.ingresses`, or an ingress list not written as a plain block list (`    - https://…`, one per line), which `smoke_test.sh` depends on. This makes sure the app can never take a path away from another app. |
| Prod manifest only (`--manifest`) | A `…/security.txt` ingress has no matching `Canonical`, or the `Encryption` URL is not an ingress |

In GitHub Actions it writes annotations, a summary table, and step outputs (`expires_days`, `key_expires_days`, `renew_expires`, `renew_key`, `new_expires`, …) that the daily check uses.

### `scripts/smoke_test.sh`

| Mode | Used by | Checks |
|------|---------|--------|
| `container <base-url>` | PR check | The two files byte for byte, `Content-Type`, `HEAD`, the security headers, `Server` without a version, `Cache-Control`. 21 other paths, including path traversal, `.git`, `.env`, config files and `/metrics`, give a plain 404. `POST`, `PUT`, `DELETE`, `PATCH`, `OPTIONS`, `TRACE` and a 10 kB body give 405. Error bodies do not mention nginx. A valid `X-Request-ID` is echoed, an invalid one is replaced. Sends the logging marker request. |
| `live <manifest>` | `main.yaml`, daily check | Every ingress URL in the manifest returns the file from this commit over HTTPS, without a redirect, with `Content-Type` and HSTS |
| `live <manifest> --with-redirects` | Daily check | Also every `Canonical` URL that is not an ingress, following at most 3 HTTPS-only redirects |

### `scripts/check_access_log.py`

Reads the container log after the smoke test (PR check). Fails when:
* an access log line is not valid JSON, misses a field, or has a non-numeric value in a numeric field
* the marker request is missing, or any of its source IP, `X-Forwarded-For`, `X-Real-IP`, `Forwarded`, `Via`, `X-Proxied-By`, `X-Forwarded-Proto`, request id, referer, query string or user agent (with quotes) is not logged exactly as sent
* the marker's `Cookie` or `Authorization` value appears anywhere in the log
* a health check is logged

### `scripts/verify_digest_pr.sh`

Fails unless `Dockerfile` is the only changed file, and every changed line is a `FROM image:tag@sha256:…` line that is identical to the old one except for the digest.

### Signed commits

**Enforced** by the rule *Require signed commits* (`required_signatures`) in the ruleset `main: checks`, with no bypass. GitHub then checks every commit that enters `main`, including the commits on the head branch of a pull request.

**Checked early** by the job *Signed commits*, which lists unsigned commits with the reason GitHub gives.

Who signs:

| Commit | Signed by |
|--------|-----------|
| Merge commit from *Merge pull request* (web, `gh pr merge`) | GitHub |
| Digestabot and `Expires` PRs | GitHub (created through the API by the App, with `sign-commits`) |
| Dependabot | GitHub |
| Edits in the GitHub web editor | GitHub |
| Commits from your machine | You: set up commit signing once |

Only *merge commits* are allowed (`repo-setup.md`). Rebase merging would create new, unsigned commits.

To sign with your SSH key (once per machine):

```bash
git config --global gpg.format ssh
git config --global user.signingkey ~/.ssh/id_ed25519.pub
git config --global commit.gpgsign true
gh ssh-key add ~/.ssh/id_ed25519.pub --type signing --title "commit signing"
```

GPG keys work too: [GitHub docs](https://docs.github.com/en/authentication/managing-commit-signature-verification). To sign commits already on your branch and update the pull request:

```bash
git rebase --exec 'git commit --amend --no-edit -S' origin/main
git push --force-with-lease
```

## Configuration

### Thresholds: `config/security-txt.env`

| Name | Default | Meaning |
|------|---------|---------|
| `BLOCK_DAYS` | 30 | The PR check and `main.yaml` fail when `Expires` or the key has fewer days left |
| `RENEW_DAYS` | 60 | The daily check opens the `Expires` PR or the key issue below this |
| `EXTEND_DAYS` | 300 | New `Expires` = max(today, current `Expires`) + this |

The script refuses a file where `BLOCK_DAYS ≥ RENEW_DAYS`, or where `RENEW_DAYS + EXTEND_DAYS ≥ 365` (`Expires` must stay less than a year ahead). `RENEW_DAYS` is higher than `BLOCK_DAYS` so that a team has time to merge the PR before deploys stop. With one threshold, the nightly deploy would be blocked the same day the PR opened.

The thresholds are a file in the repository, not GitHub variables: a change goes through a reviewed pull request, a GitHub variable can be changed by any admin without review.

### Secrets and variables

| Name | Type | Scope | Used by |
|------|------|-------|---------|
| `SLACK_WEBHOOK_URL` | Secret | Repository (or organisation, see below) | `main.yaml`, `digestabot.yaml`, `daily-check.yaml` |
| `BOT_PRIVATE_KEY` | Secret | Environment `bot` | `digestabot.yaml`, `daily-check.yaml` |
| `BOT_CLIENT_ID` | Variable | Environment `bot` | `digestabot.yaml`, `daily-check.yaml` |
| `NAIS_WORKLOAD_IDENTITY_PROVIDER` | Secret | Organisation (provided by NAIS) | `main.yaml` |
| `NAIS_MANAGEMENT_PROJECT_ID` | Variable | Organisation (provided by NAIS) | `main.yaml` |

**Should the Slack webhook be a GitHub variable?** No. Keep it as a **secret**, defined once:
* The webhook URL is a credential. Anyone who has it can post to #isoc-gitops. Secrets are encrypted and masked in logs. Variables are plain text, shown in logs, and readable by everyone with read access to the repository.
* It is already defined in one place. Every workflow passes the same secret to `scripts/notify_slack.sh` as an environment variable, and that script is the only code that talks to Slack. Changing the webhook means changing one secret.
* If more ISOC repositories post to #isoc-gitops, an organisation owner can make it an **organisation secret** limited to those repositories. Then there is one place to rotate it. The workflows need no change, because a repository secret and an organisation secret are read the same way.
* The channel is part of the webhook. It is not a setting in the workflows.

Non-secret settings that affect security (thresholds) are kept in `config/security-txt.env` instead of variables, for the review reason above.

## Slack notifications

All messages go to **#isoc-gitops** through one incoming webhook.

| Workflow | When | Message |
|----------|------|---------|
| `main.yaml` | Every run that is not cancelled | ✅ deployed to prod, or ❌ deploy failed, with the result of each job, the commit, the image and a link |
| `digestabot.yaml` | When the digest PR could not be merged | ❌ with the PR number and a link |
| `daily-check.yaml` | A check fails, a live URL is wrong, the `Expires` PR or key issue is opened, a reminder at 30, 14, 7, 3 and 1 days left, every day once expired | One message listing what needs attention |

Without `SLACK_WEBHOOK_URL`, the workflows print the message in the log and continue. A failed post is a warning, never a failed workflow.

### Setting up the webhook

1. Create the channel **#isoc-gitops** in Slack, if it does not exist.
2. Go to <https://api.slack.com/apps> → *Create New App* → *From scratch*. Name: `isoc-gitops`, workspace: Nav. Nav's workspace may need an admin to approve the app.
3. *Incoming Webhooks* → turn on → *Add New Webhook to Workspace* → choose **#isoc-gitops** → *Allow*.
4. Copy the webhook URL (`https://hooks.slack.com/services/…`). Store it only in GitHub:
   ```bash
   gh secret set SLACK_WEBHOOK_URL --repo navikt/isoc-security-txt   # paste the URL when asked
   ```
5. Test: `gh workflow run daily-check.yaml`. If nothing needs attention it posts nothing, so test the webhook once by hand:
   ```bash
   SLACK_WEBHOOK_URL='<url>' scripts/notify_slack.sh "Test from isoc-security-txt"
   ```

`scripts/notify_slack.sh` only sends to `https://hooks.slack.com/…`, builds the JSON with `jq` (so the text cannot break the payload), turns off link previews, and never fails the workflow.

If the webhook leaks, delete it in the Slack app (*Incoming Webhooks* → *Remove*), create a new one and update the secret.

## Tool pinning and updates

Every tool that checks or builds something is pinned, and updated through a pull request:

| Tool | Pinned in | Pinned how | Updated by |
|------|-----------|------------|------------|
| GitHub Actions (checkout, nais/*, peter-evans, create-github-app-token, Digestabot, …) | `.github/workflows/*.yaml` | Full commit SHA | Dependabot (`github-actions`) |
| hadolint | Inside `hadolint/hadolint-action` | Image digest in the action | Dependabot, via the action |
| cosign | Inside `sigstore/cosign-installer` | Default cosign release of the pinned action version | Dependabot, via the action |
| zizmor, shellcheck | `scripts/requirements-lint.txt` | Version + sha256 hashes, wheels only | Dependabot (`pip`) |
| sectxt and its dependencies | `scripts/requirements.txt` | Version + sha256 hashes, wheels only | Dependabot (`pip`) |
| actionlint | `tools/go.mod`, `tools/go.sum` | Version + module hashes, verified against the Go checksum database | Dependabot (`gomod`) |
| nginx base image | `Dockerfile` | Digest (`latest@sha256:…`) | Digestabot, nightly ([auto-update.md](auto-update.md)) |
| Runner image `ubuntu-24.04` (docker, gh, jq, curl, gpg, python3, go) | – | Not pinnable | GitHub |

To update a Python tool by hand, edit the `.in` file and regenerate the `.txt` with the `pip-compile` command at the top of the `.in` file. To update actionlint by hand: `cd tools && go get -tool github.com/rhysd/actionlint/cmd/actionlint@<version> && go mod tidy`.

## Running the tests locally

```bash
# Image + smoke test + access log
docker build --tag security-txt:local .
docker run -d --name security-txt -p 127.0.0.1:8080:8080 \
  --user 1069:1069 --read-only --tmpfs /tmp:rw,size=16m,mode=1777 \
  --cap-drop ALL --security-opt no-new-privileges security-txt:local
scripts/smoke_test.sh container http://127.0.0.1:8080
docker logs security-txt 2>&1 | scripts/check_access_log.py
docker rm -f security-txt

# security.txt, key and manifest
python3 -m venv .venv
.venv/bin/pip install --require-hashes --only-binary :all: -r scripts/requirements.txt
.venv/bin/python scripts/check_security_txt.py --manifest .nais/prod.yaml

# Lint
.venv/bin/pip install --require-hashes --only-binary :all: -r scripts/requirements-lint.txt
.venv/bin/zizmor .github/ && .venv/bin/shellcheck scripts/*.sh
go -C tools tool actionlint -shellcheck "$PWD/.venv/bin/shellcheck" "$PWD"/.github/workflows/*.yaml
```
