# Repository setup

One-time setup of `navikt/isoc-security-txt`, in order. Most steps are `gh` commands. A few must be done in a web UI (GitHub App, NAIS Console, Slack). What each setting is for is explained in [workflows-and-tests.md](workflows-and-tests.md) and [auto-update.md](auto-update.md).

## Before you start

| You need | For |
|----------|-----|
| `gh` logged in (`gh auth status`) as an admin of the repository. For the team access in step 7, also a maintainer of `nais-team-isoc` (scope `admin:org`) | Everything below |
| An owner of the `navikt` organisation | Creating and installing the GitHub App (step 3) |
| Access to team `isoc` in [NAIS Console](https://console.nav.cloud.nais.io) | Authorizing deploys (step 5) |
| Permission to add Slack apps (or a Slack admin) | The webhook (step 6) |
| The SOC's OpenPGP public key, and commit signing set up on your machine ([workflows-and-tests.md](workflows-and-tests.md#signed-commits)) | The first commit (step 2) |
| Go 1.25 or newer | Generating `tools/go.sum` (step 2) |

```bash
REPO=navikt/isoc-security-txt
```

## 1. Create the repository and pause Actions

```bash
gh repo create "$REPO" --public \
  --description "Nav's shared security.txt (RFC 9116), served from nginx on NAIS"

# No workflow may run before the setup is finished (the first push would deploy).
gh api -X PUT "repos/$REPO/actions/permissions" -F enabled=false
```

The repository can be public: everything in it is served publicly anyway, and it contains no secrets. Use `--internal` if you prefer.

## 2. First commit

```bash
tar -xzf isoc-security-txt.tar.gz && cd isoc-security-txt
git init -b main

# Pin actionlint: writes tools/go.sum (Dependabot keeps it updated afterwards)
(cd tools && go mod tidy)

# The real public key replaces the placeholder (the checks fail until you do this)
gpg --armor --export soc@nav.no > well-known/gpg-key.txt

git add -A
git commit -S -m "Initial commit"
git log --show-signature -1          # must say "Good signature"
git remote add origin "git@github.com:${REPO}.git"
git push -u origin main
```

Push before step 9: after that, `main` only accepts pull requests.

## 3. GitHub App

The App opens and merges the Digestabot pull requests, and opens the `Expires` pull request ([auto-update.md](auto-update.md#the-github-app)). An **organisation owner** creates it in the web UI:

1. <https://github.com/organizations/navikt/settings/apps/new>
   * **GitHub App name:** `isoc-security-txt-bot`
   * **Homepage URL:** `https://github.com/navikt/isoc-security-txt`
   * **Webhook:** uncheck *Active*
   * **Repository permissions:** *Contents*: Read and write · *Pull requests*: Read and write · *Metadata*: Read-only (set automatically). Nothing else.
   * **Organization and account permissions:** none
   * **Where can this GitHub App be installed?** *Only on this account*
2. *Create GitHub App*. On the App's page, note the **App ID** (a number) and the **Client ID** (`Iv23…`).
3. *Private keys* → *Generate a private key*. A `.pem` file is downloaded.
4. *Install App* → `navikt` → **Only select repositories** → `isoc-security-txt` → *Install*.

Store the values. The `.pem` file goes into GitHub and is then deleted:

```bash
APP_ID=<App ID from step 2>          # used in step 9
CLIENT_ID=<Client ID from step 2>
```

(The secrets themselves are stored in step 4, once the environment `bot` exists.)

## 4. Environments

`dev` and `prod` are used by the deploy jobs. `bot` holds the App's key. All three allow only `main`, so a workflow on another branch cannot deploy or read the key.

```bash
for env in dev prod bot; do
  gh api -X PUT "repos/$REPO/environments/$env" --input - <<'EOF'
{ "deployment_branch_policy": { "protected_branches": false, "custom_branch_policies": true } }
EOF
  gh api -X POST "repos/$REPO/environments/$env/deployment-branch-policies" \
    -f name=main -f type=branch
done

gh variable set BOT_CLIENT_ID --env bot --repo "$REPO" --body "$CLIENT_ID"
gh secret set BOT_PRIVATE_KEY --env bot --repo "$REPO" < ~/Downloads/isoc-security-txt-bot.*.private-key.pem
rm ~/Downloads/isoc-security-txt-bot.*.private-key.pem
```

There are no required reviewers on `prod`: a deploy goes to prod when dev is verified ([auto-update.md](auto-update.md#turning-automatic-merging-off) explains how to add an approval).

## 5. NAIS

In [NAIS Console](https://console.nav.cloud.nais.io) → team `isoc` → *Repositories*: authorize `navikt/isoc-security-txt` for deploy and for pushing images.

The organisation-level `NAIS_WORKLOAD_IDENTITY_PROVIDER` (secret) and `NAIS_MANAGEMENT_PROJECT_ID` (variable) are provided by NAIS. Check that the repository sees them:

```bash
gh api "repos/$REPO/actions/organization-secrets" --jq '.secrets[].name' | grep NAIS_
gh api "repos/$REPO/actions/organization-variables" --jq '.variables[].name' | grep NAIS_
```

Before the first prod deploy:
* Find out which app serves `https://www.nav.no/.well-known/security.txt` today (most likely the nav.no frontend), and agree with its owner. Two apps with the same exact path give undefined routing. If the other app only matches through `/`, this app wins automatically.
* Ask the NAIS team whether the apex `nav.no` can be an ingress host. If not, remove the two `https://nav.no/…` ingresses from `.nais/prod.yaml` and `Canonical: https://nav.no/…` from `well-known/security.txt`.

## 6. Slack webhook for #isoc-gitops

Create the webhook as described in [workflows-and-tests.md](workflows-and-tests.md#setting-up-the-webhook), then:

```bash
gh secret set SLACK_WEBHOOK_URL --repo "$REPO"     # paste the URL when asked
```

If other ISOC repositories post to the same channel, an organisation owner can store it once as an organisation secret instead:

```bash
gh secret set SLACK_WEBHOOK_URL --org navikt --visibility selected --repos isoc-security-txt,isoc-cyberchef
```

## 7. Repository settings

```bash
# Merge commits only: rebase merges would create unsigned commits, squash would hide
# the signed commits. Branches are deleted after merge. Auto-merge is not used.
gh repo edit "$REPO" \
  --enable-merge-commit --enable-squash-merge=false --enable-rebase-merge=false \
  --enable-auto-merge=false --delete-branch-on-merge \
  --enable-wiki=false --enable-projects=false --enable-discussions=false

# Team access (CODEOWNERS needs the team to have write access)
gh api -X PUT "orgs/navikt/teams/nais-team-isoc/repos/$REPO" -f permission=maintain

# Secret scanning with push protection, Dependabot alerts and security updates
gh api -X PATCH "repos/$REPO" --input - <<'EOF'
{ "security_and_analysis": {
    "secret_scanning": { "status": "enabled" },
    "secret_scanning_push_protection": { "status": "enabled" } } }
EOF
gh api -X PUT "repos/$REPO/vulnerability-alerts"
gh api -X PUT "repos/$REPO/automated-security-fixes"

# Actions: read-only token by default, and Actions may not create or approve pull
# requests (the App does that). Every action must be pinned to a full commit SHA.
gh api -X PUT "repos/$REPO/actions/permissions/workflow" \
  -f default_workflow_permissions=read -F can_approve_pull_request_reviews=false
gh api -X PUT "repos/$REPO/actions/permissions" \
  -F enabled=true -f allowed_actions=all -F sha_pinning_required=true
```

The last command also turns Actions back on. If `sha_pinning_required` is refused, remove that flag. The workflows are pinned anyway, and zizmor checks it.

## 8. Labels

Used by Digestabot, Dependabot and the daily check:

```bash
gh label create digestabot          --repo "$REPO" --color 0E8A16 --description "Base image digest update"
gh label create dependencies        --repo "$REPO" --color 0366D6 --description "Dependency update"
gh label create github-actions      --repo "$REPO" --color 000000 --description "GitHub Actions update"
gh label create python              --repo "$REPO" --color 3572A5 --description "Python tool update"
gh label create go                  --repo "$REPO" --color 00ADD8 --description "Go tool update"
gh label create security-txt-expiry --repo "$REPO" --color FBCA04 --description "security.txt Expires renewal"
gh label create gpg-key-expiry      --repo "$REPO" --color D93F0B --description "OpenPGP key about to expire"
```

## 9. Rulesets

Three rulesets. Read [auto-update.md](auto-update.md#what-the-app-is-allowed-to-skip-and-what-not) for why there are two on `main`. `integration_id` 15368 is GitHub Actions: only check results from Actions count, so a status with the same name set some other way cannot satisfy the rule.

```bash
# 1) main: checks – required checks, signed commits, no force push or deletion. NO bypass.
gh api -X POST "repos/$REPO/rulesets" --input - <<'EOF'
{
  "name": "main: checks",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
  "bypass_actors": [],
  "rules": [
    { "type": "deletion" },
    { "type": "non_fast_forward" },
    { "type": "required_signatures" },
    { "type": "required_status_checks",
      "parameters": {
        "strict_required_status_checks_policy": false,
        "do_not_enforce_on_create": false,
        "required_status_checks": [
          { "context": "Lint",                 "integration_id": 15368 },
          { "context": "security.txt",         "integration_id": 15368 },
          { "context": "Build and smoke test", "integration_id": 15368 },
          { "context": "Digest PR guard",      "integration_id": 15368 },
          { "context": "Signed commits",       "integration_id": 15368 }
        ] } }
  ]
}
EOF

# 2) main: review – a pull request with an approval from a code owner.
#    The App may bypass, only when merging a pull request.
gh api -X POST "repos/$REPO/rulesets" --input - <<EOF
{
  "name": "main: review",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
  "bypass_actors": [
    { "actor_id": ${APP_ID}, "actor_type": "Integration", "bypass_mode": "pull_request" }
  ],
  "rules": [
    { "type": "pull_request",
      "parameters": {
        "required_approving_review_count": 1,
        "dismiss_stale_reviews_on_push": true,
        "require_code_owner_review": true,
        "require_last_push_approval": true,
        "required_review_thread_resolution": false,
        "allowed_merge_methods": ["merge"]
      } }
  ]
}
EOF

# 3) update-digests: bot only – nobody but the App may create, push to or delete the
#    branch that is merged without review.
gh api -X POST "repos/$REPO/rulesets" --input - <<EOF
{
  "name": "update-digests: bot only",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["refs/heads/update-digests"], "exclude": [] } },
  "bypass_actors": [
    { "actor_id": ${APP_ID}, "actor_type": "Integration", "bypass_mode": "always" }
  ],
  "rules": [ { "type": "creation" }, { "type": "update" }, { "type": "deletion" } ]
}
EOF

gh api "repos/$REPO/rulesets" --jq '.[] | "\(.id)  \(.name)  \(.enforcement)"'
```

The first two use `~DEFAULT_BRANCH`, so they follow `main`. Note the quoted `'EOF'` in the first command and the unquoted `EOF` in the other two, where `${APP_ID}` must be expanded.

## 10. First pull request and deploy

```bash
git switch -c first-check
git commit -S --allow-empty -m "Run the PR check"
git push -u origin first-check
gh pr create --fill
gh pr checks --watch
```

All five checks must be green. A failed *Lint* about `tools/go.sum` or a failed *security.txt* about the key means step 2 was not completed.

Then approve (another team member), merge, and follow the deploy:

```bash
gh pr merge --merge          # after approval
gh run watch "$(gh run list --workflow main.yaml --limit 1 --json databaseId --jq '.[0].databaseId')"
curl -sS https://www.nav.no/.well-known/security.txt
```

An empty commit does not start `main.yaml` (no deploy path changed). For the first deploy run it by hand after the merge: `gh workflow run main.yaml`.

Finally, test the nightly and daily workflows once:

```bash
gh workflow run digestabot.yaml   && sleep 5 && gh run watch "$(gh run list --workflow digestabot.yaml   --limit 1 --json databaseId --jq '.[0].databaseId')"
gh workflow run daily-check.yaml  && sleep 5 && gh run watch "$(gh run list --workflow daily-check.yaml  --limit 1 --json databaseId --jq '.[0].databaseId')"
```

## Checklist

* [ ] Repository created, first commit signed and pushed, `tools/go.sum` and the real key included
* [ ] GitHub App created, installed on this repository only, `BOT_CLIENT_ID` and `BOT_PRIVATE_KEY` in environment `bot`, `.pem` deleted
* [ ] Environments `dev`, `prod`, `bot`, each limited to `main`
* [ ] NAIS Console: repository authorized for team `isoc`; NAIS org secret and variable visible
* [ ] Ingress ownership of `www.nav.no/.well-known/security.txt` agreed; apex `nav.no` confirmed or removed
* [ ] `SLACK_WEBHOOK_URL` set, test message seen in #isoc-gitops
* [ ] Merge commits only, auto-merge off, secret scanning + push protection, Dependabot alerts and security updates, Actions read-only, SHA pinning required
* [ ] Labels created
* [ ] Rulesets `main: checks`, `main: review` (App bypass), `update-digests: bot only` (App bypass) active
* [ ] First PR: all five checks green. First deploy: *Verify prod* green
* [ ] `digestabot.yaml` and `daily-check.yaml` run once without errors
