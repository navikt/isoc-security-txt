#!/usr/bin/env bash
# Post a message to Slack through an incoming webhook.
#
#   SLACK_WEBHOOK_URL=https://hooks.slack.com/services/... scripts/notify_slack.sh "text"
#
# The text is sent as data (built with jq), never interpreted by the shell.
# Without SLACK_WEBHOOK_URL the script prints the message and exits 0, so a missing
# webhook never breaks a workflow. A failed post is a warning, not an error.
set -euo pipefail

text="${1:?message text}"

if [[ -z "${SLACK_WEBHOOK_URL:-}" ]]; then
  echo "::notice::SLACK_WEBHOOK_URL is not set, Slack message not sent: ${text%%$'\n'*}"
  exit 0
fi
if [[ ! "$SLACK_WEBHOOK_URL" =~ ^https://hooks\.slack\.com/ ]]; then
  echo "::warning::SLACK_WEBHOOK_URL is not a Slack webhook URL, message not sent"
  exit 0
fi

payload="$(jq -n --arg text "$text" '{text: $text, unfurl_links: false, unfurl_media: false}')"
if ! curl -sS --fail --proto '=https' --max-time 15 -H 'Content-Type: application/json' \
     --data-binary "$payload" "$SLACK_WEBHOOK_URL" > /dev/null; then
  echo "::warning::Could not post to Slack"
fi
