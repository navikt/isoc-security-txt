# Automatic base image updates

This repository merges and deploys new base images without a person. This document explains how that works, why it is safe enough, and what the GitHub App `isoc-security-txt-bot` does. The commands for the one-time setup are in [repo-setup.md](repo-setup.md).

## What is automatic, and what is not

| Change | Who opens the PR | Merged by | Deployed |
|--------|------------------|-----------|----------|
| New digest of `cgr.dev/chainguard/nginx:latest` | Digestabot, as the App | **The App, when every check is green** | Automatically, dev then prod |
| New `Expires` | Daily check, as the App | A person, after review | Automatically |
| GitHub Actions, Python and Go tools | Dependabot | A person, after review | Only if a deployed file changes |
| Anything else | A person | Another person, after review | Automatically |

Only one kind of change skips the review: a diff that replaces the sha256 digest on the `FROM` line, and nothing else.

## Why a base image update is safe to merge without review

Chainguard rebuilds its images every day with the latest security fixes. The tag `latest` stays the same, the digest changes. The `Dockerfile` pins the digest, so a new image only reaches prod through a pull request.

A digest pull request is merged only when all of these hold:

| Control | Where | Stops |
|---------|-------|-------|
| The diff changes only the digest on `FROM` lines: same image, same tag, no other line, no other file | *Digest PR guard* (`scripts/verify_digest_pr.sh`), required check | Anything else smuggled into the PR |
| The PR comes from the branch `update-digests` in this repository, is authored by the App, targets `main` and changes only `Dockerfile` | Merge step in `digestabot.yaml` | Merging the wrong PR |
| Only the App can create or push to `update-digests` | Ruleset `update-digests: bot only` | Someone else changing the PR after it was checked |
| The new image is signed by Chainguard's release workflow | `cosign verify` in *Build and smoke test*, required check | A moved tag, a tampered or unsigned image |
| The image builds, serves exactly the two files, answers 404/405 to everything else, and logs correctly | *Build and smoke test*, required check | A broken image |
| `security.txt`, the key and the workflows are still valid | *security.txt*, *Lint*, required checks | Deploying an expired file |
| Every commit is signed and verified | Ruleset `main: checks` (`required_signatures`) and *Signed commits* | Unsigned commits on `main` |
| Exactly the checked commit is merged | `gh pr merge --match-head-commit` | A push between the check and the merge |
| The required checks are enforced again on merge, and the App cannot skip them | Ruleset `main: checks`, no bypass | A bug in the merge step |
| Dev must deploy and serve the new files before prod is touched | `main.yaml`: *Verify dev* before *Deploy to prod* | A broken rollout reaching prod |

The content is two public text files. If an update still breaks something, *Verify prod* fails, Slack gets a message, and a revert of the merge commit deploys the previous image.

## The flow

```
02:13 UTC  digestabot.yaml (environment "bot", main only)
   │  App token (contents + pull requests: write, this repository only)
   ├─ Digestabot: new digest? ── no ──► done
   │       │ yes
   │       ▼
   │   PR "Update base image digests" on branch update-digests
   │   (signed commit, authored by isoc-security-txt-bot[bot])
   │       │
   │       ▼  pr-check.yaml starts, because the PR was opened by an App
   │   Lint · security.txt · Build and smoke test (cosign) · Digest PR guard · Signed commits
   │
   ├─ Check the PR (branch, base, author, files)
   ├─ Wait for all checks (max ~35 min)
   ├─ All green? ── no ──► PR stays open, Slack (#isoc-gitops), a person takes over
   │       │ yes
   │       ▼
   └─ gh pr merge --merge --match-head-commit <sha>   (merge commit signed by GitHub)
           │
           ▼  push to main by the App starts main.yaml
   check ─► build ─► deploy dev ─► verify dev ─► deploy prod ─► verify prod ─► Slack
```

## The GitHub App

### Why an App, and not GITHUB_TOKEN

Pull requests, pushes and merges made with the workflow's own `GITHUB_TOKEN` start no other workflows. GitHub does this to prevent loops. With `GITHUB_TOKEN`:
* the PR check would not run on the digest pull request, so it could never be merged safely
* the merge would not start `main.yaml`, so nothing would be deployed

Events made with a GitHub App's token start workflows as usual. A Personal Access Token would work too, but it is tied to a person, has wider access, and expires with that person's account. An App belongs to the organisation and is installed on this repository only.

### What the App can do

| | |
|-|-|
| Owner | The `navikt` organisation (an org owner creates it) |
| Installed on | `navikt/isoc-security-txt` only |
| Repository permissions | Contents: read and write · Pull requests: read and write · Metadata: read (mandatory) |
| Organisation permissions | None |
| Webhook | Off |
| Tokens | Short-lived (1 hour), created per run by `actions/create-github-app-token`, limited again in the workflow to *contents* and *pull requests* |

### What the App is allowed to skip, and what not

| Rule | The App |
|------|---------|
| One approving review (ruleset `main: review`) | **May bypass**, and only when merging a pull request (bypass mode *pull request*). It cannot push to `main` directly. |
| Required checks and signed commits (ruleset `main: checks`) | Cannot bypass. Nobody can. |
| Push to `update-digests` (ruleset `update-digests: bot only`) | The only actor allowed |

A bypass applies to a whole ruleset, which is why the review rule and the check rule are two rulesets.

### Where the App's key lives

The App's private key is the secret `BOT_PRIVATE_KEY` in the GitHub **environment** `bot`, with `BOT_CLIENT_ID` as an environment variable. The environment only allows the branch `main`. So:
* only workflows on `main` can use the key, and every change to `main` is reviewed
* a workflow added on a branch, or in a pull request, cannot read it
* `digestabot.yaml` and the `extend-expiry` job in `daily-check.yaml` are the only jobs that use the environment

Rotate the key once a year, or immediately if it may have leaked:
1. App settings → *Private keys* → *Generate a private key*
2. `gh secret set BOT_PRIVATE_KEY --env bot --repo navikt/isoc-security-txt < new-key.pem`
3. Run `gh workflow run digestabot.yaml` and check that it works
4. Delete the old key in the App settings, and delete the `.pem` files locally

### Setting up the App

Summary (commands in [repo-setup.md](repo-setup.md#3-github-app)):
1. An org owner creates the App with the settings above, and installs it on this repository only.
2. The App's client ID goes into the variable `BOT_CLIENT_ID` and a private key into the secret `BOT_PRIVATE_KEY`, both in the environment `bot`.
3. The App's ID (a number) goes into the bypass list of the rulesets `main: review` and `update-digests: bot only`.
4. Test: `gh workflow run digestabot.yaml`. With no new digest, the run ends after Digestabot. To test the whole flow, see [Testing the flow](#testing-the-flow).

## What happens when something fails

| Failure | Effect | What to do |
|---------|--------|------------|
| A check fails on the digest PR | Not merged. Slack. | Open the PR, read the failed check. A failed `cosign verify` is a security event: do not merge, tell #soc. A failed smoke test is usually a breaking change in nginx: fix the config in a separate PR. |
| Checks still running after ~35 min | Not merged. Slack. | Look at the PR checks. The next night's run tries again. |
| *Verify dev* fails | Prod is not deployed. Slack. | Look at the run, then the app in NAIS Console (dev). |
| *Verify prod* fails | The new image is in prod. Slack. | Look at the run. If the image is at fault: revert the merge commit in a PR; the merge deploys the previous image. |
| `Expires` or the key has fewer than 30 days left | Every deploy fails, also digest updates | Merge the `Expires` PR, or extend the key ([README.md](README.md#keeping-securitytxt-valid)) |
| The App token fails | Nothing happens. Slack. | Check the App installation, `BOT_CLIENT_ID` and `BOT_PRIVATE_KEY` in the environment `bot` |

A digest PR that has been left open is updated by the next night's run. If the merge still fails, a person can review and merge the PR like any other.

## Testing the flow

The digest only changes when Chainguard publishes a new build, normally every day. To test the full flow at once, run `gh workflow run digestabot.yaml` and follow it with `gh run watch`. If Digestabot finds nothing, wait for tomorrow's run, or check the result in the morning (Actions tab and #isoc-gitops).

## Turning automatic merging off

* **Temporarily:** disable the workflow with `gh workflow disable digestabot.yaml`. Turn it back on with `gh workflow enable digestabot.yaml`.
* **Keep the PRs, merge by hand:** remove the step *Wait for all checks, then merge* from `digestabot.yaml`. The App still opens the PR and the checks still run. A person approves and merges.
* **Manual approval before prod:** add required reviewers to the environment `prod`. Nothing else changes.
* **Without an App** (if the organisation does not allow it): use `${{ github.token }}` in `digestabot.yaml` and remove the merge step. The PR checks then need someone to click *Approve and run workflows*, as in `isoc-cyberchef`.

## Remaining risks

These are accepted on purpose:
* A compromised Chainguard release pipeline could produce a validly signed, bad image. It would still have to pass the smoke test, and the image only serves two public files.
* A leaked App key lets someone merge a digest-only change. They would still need an image signed by Chainguard to pass the checks. Rotate the key at once if this is suspected.
* The GitHub-hosted runner image (`ubuntu-24.04`) is updated by GitHub, not pinned. It provides `docker`, `gh`, `jq`, `curl`, `gpg`, `python3` and `go`.
