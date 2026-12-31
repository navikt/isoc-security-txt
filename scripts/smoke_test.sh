#!/usr/bin/env bash
# Smoke tests for the security.txt image and for the deployed URLs.
#
#   scripts/smoke_test.sh container http://127.0.0.1:8080
#       Full test of a running container: the two files are served unchanged with the
#       right headers, and everything else is 404 (or 405 for other methods).
#
#   scripts/smoke_test.sh live .nais/prod.yaml [--with-redirects]
#       Every ingress URL in the manifest serves the same file as this commit.
#       --with-redirects also follows every Canonical URL in security.txt that is not an
#       ingress (subdomains that redirect to us, option a in README.md), and checks that
#       it ends at the same content.
#
# Exit code 0 when everything passes. Failures are listed at the end.
set -euo pipefail

SECURITY_TXT=well-known/security.txt
GPG_KEY=well-known/gpg-key.txt
failures=()
passes=0

fail() { failures+=("$1"); echo "FAIL: $1"; }
pass() { passes=$((passes + 1)); echo "ok:   $1"; }

# fetch URL [curl args...] -> sets STATUS, HEADERS (file), BODY (file)
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fetch() {
  local url="$1"; shift
  STATUS="$(curl -sS --path-as-is --max-time 15 -o "$TMP/body" -D "$TMP/headers" \
    -w '%{http_code}' "$@" "$url" 2>"$TMP/err" || true)"
  BODY="$TMP/body"
  HEADERS="$TMP/headers"
}
header() {  # header NAME -> value of the last occurrence (case-insensitive), CR stripped
  grep -i "^$1:" "$HEADERS" | tail -1 | cut -d: -f2- | sed -e 's/^ *//' -e 's/\r$//'
}

expect_file() {  # expect_file URL LOCALFILE [curl args...]
  local url="$1" file="$2"; shift 2
  fetch "$url" "$@"
  [[ "$STATUS" == 200 ]] || { fail "$url: status $STATUS, expected 200"; return; }
  cmp -s "$BODY" "$file" || { fail "$url: content differs from $file in this commit"; return; }
  local ct; ct="$(header Content-Type)"
  [[ "$ct" == "text/plain; charset=utf-8" ]] || { fail "$url: Content-Type '$ct'"; return; }
  [[ -n "$(header Strict-Transport-Security)" ]] || { fail "$url: no Strict-Transport-Security"; return; }
  pass "$url serves $file"
}

expect_status() {  # expect_status CODE URL DESCRIPTION [curl args...]
  local code="$1" url="$2" desc="$3"; shift 3
  fetch "$url" "$@"
  if [[ "$STATUS" != "$code" ]]; then fail "$desc: status $STATUS, expected $code"; return; fi
  pass "$desc -> $code"
}

container_tests() {
  local base="${1%/}"

  # Wait for nginx to start
  curl -fsS --retry 15 --retry-connrefused --retry-delay 1 -o /dev/null "$base/isalive"

  expect_status 200 "$base/isalive" "GET /isalive"
  expect_status 200 "$base/isready" "GET /isready"

  expect_file "$base/.well-known/security.txt" "$SECURITY_TXT"
  expect_file "$base/.well-known/gpg-key.txt" "$GPG_KEY"
  expect_status 200 "$base/.well-known/security.txt" "HEAD security.txt" --head

  # Headers on a served file
  fetch "$base/.well-known/security.txt"
  check() {  # check DESCRIPTION CONDITION-RESULT
    if [[ "$2" == yes ]]; then pass "$1"; else fail "$1"; fi
  }
  yes_if() { if "$@"; then echo yes; else echo no; fi; }
  check "X-Content-Type-Options: nosniff" "$(yes_if [ "$(header X-Content-Type-Options)" = nosniff ])"
  check "Content-Security-Policy: default-src 'none'" \
    "$(yes_if grep -q "^default-src 'none'" <<< "$(header Content-Security-Policy)")"
  check "Server header is 'nginx' without version (was '$(header Server)')" \
    "$(yes_if [ "$(header Server)" = nginx ])"
  check "Cache-Control: max-age=3600 (was '$(header Cache-Control)')" \
    "$(yes_if [ "$(header Cache-Control)" = "max-age=3600" ])"

  # Everything else is a plain 404
  local p
  for p in / /index.html /.well-known /.well-known/ /.well-known/foo \
           /.well-known/security.txt/ /.well-known/security.txt.bak /.well-known/SECURITY.TXT \
           /.well-known/gpg-key.txt/x /security.txt /gpg-key.txt \
           /.well-known/../etc/passwd /.well-known/%2e%2e/%2e%2e/etc/passwd \
           /etc/nginx/nginx.conf /nginx.conf /srv/well-known/.well-known/security.txt \
           /.git/config /.env /isalive/../.well-known/foo /server-status /metrics; do
    fetch "$base$p"
    if [[ "$STATUS" == 404 && "$(cat "$BODY")" == "Not Found" ]]; then
      if [[ -n "$(header Strict-Transport-Security)" ]]; then
        pass "GET $p -> plain 404"
      else
        fail "GET $p: 404 without security headers"
      fi
    elif [[ "$STATUS" == 400 ]] && ! grep -qE 'nginx/[0-9]' "$BODY"; then
      pass "GET $p -> 400 without version (invalid URI, rejected by nginx)"
    else
      fail "GET $p: status $STATUS, body '$(head -c 80 "$BODY")', expected plain 404"
    fi
  done

  # Only GET and HEAD
  local m
  for m in POST PUT DELETE PATCH OPTIONS TRACE; do
    expect_status 405 "$base/.well-known/security.txt" "$m security.txt" -X "$m"
  done
  head -c 10240 /dev/zero > "$TMP/large"
  expect_status 405 "$base/.well-known/security.txt" "POST with a 10 kB body" \
    -X POST --data-binary "@$TMP/large"

  # Logging marker: a request with the headers a proxy chain adds, plus a cookie and an
  # Authorization header that must NOT be logged. scripts/check_access_log.py then
  # checks the container log for this request (see pr-check.yaml).
  fetch "$base/.well-known/security.txt?marker=1" \
    -A 'smoke-test-marker "quoted" agent' \
    -H 'X-Forwarded-For: 203.0.113.7, 198.51.100.1' \
    -H 'X-Real-IP: 203.0.113.7' \
    -H 'Forwarded: for=203.0.113.7;proto=https' \
    -H 'Via: 1.1 smoke-test-proxy' \
    -H 'X-Proxied-By: smoke-test-proxy' \
    -H 'X-Forwarded-Proto: https' \
    -H 'X-Request-ID: smoke-test-request-id-1' \
    -H 'Referer: https://example.test/smoke' \
    -H 'Cookie: session=LOG-LEAK-CANARY' \
    -H 'Authorization: Bearer LOG-LEAK-CANARY'
  if [[ "$STATUS" == 200 && "$(header X-Request-Id)" == smoke-test-request-id-1 ]]; then
    pass "logging marker request sent, X-Request-Id echoed"
  else
    fail "logging marker request: status $STATUS, X-Request-Id '$(header X-Request-Id)'"
  fi
  fetch "$base/.well-known/security.txt" -H 'X-Request-ID: bad id with spaces'
  if [[ "$(header X-Request-Id)" =~ ^[0-9a-f]{32}$ ]]; then
    pass "invalid X-Request-ID replaced by nginx's own id"
  else
    fail "invalid X-Request-ID was echoed: '$(header X-Request-Id)'"
  fi

  # Error bodies must not reveal the server or its version (TRACE is rejected by nginx
  # itself, before the configuration is applied).
  fetch "$base/does-not-exist"
  if grep -qi 'nginx' "$BODY"; then fail "404 body mentions nginx"; else pass "404 body does not mention nginx"; fi
  fetch "$base/.well-known/security.txt" -X TRACE
  if grep -qi 'nginx' "$BODY"; then fail "TRACE body mentions nginx"; else pass "TRACE body does not mention nginx"; fi
}

live_tests() {
  local manifest="$1" with_redirects="${2:-}"
  local -a ingresses
  # The list items under "  ingresses:" (same rule as manifest_ingresses() in
  # check_security_txt.py).
  mapfile -t ingresses < <(awk '
    /^  ingresses:/ { f = 1; next }
    f && /^    - https:\/\// { print $2; next }
    f && /^  [A-Za-z]/ { f = 0 }' "$manifest")
  [[ ${#ingresses[@]} -gt 0 ]] || { fail "no ingresses found in $manifest"; return; }

  local url file
  for url in "${ingresses[@]}"; do
    case "$url" in
      */.well-known/security.txt) file="$SECURITY_TXT" ;;
      */.well-known/gpg-key.txt)  file="$GPG_KEY" ;;
      *) fail "$url: unexpected ingress"; continue ;;
    esac
    # No redirects: an ingress must serve the file itself.
    expect_file "$url" "$file" --proto '=https'
  done

  if [[ "$with_redirects" == --with-redirects ]]; then
    local canon
    while read -r canon; do
      [[ " ${ingresses[*]} " == *" $canon "* ]] && continue
      # Option a: the subdomain redirects. Follow at most 3 redirects, HTTPS only.
      fetch "$canon" --proto '=https' --proto-redir '=https' --location --max-redirs 3
      if [[ "$STATUS" == 200 ]] && cmp -s "$BODY" "$SECURITY_TXT"; then
        pass "$canon redirects to the current security.txt"
      else
        fail "$canon: status $STATUS or content differs (expected a redirect to the current security.txt)"
      fi
    done < <(sed -n -E 's/^Canonical:[[:space:]]*(https:\/\/[^[:space:]]+).*/\1/Ip' "$SECURITY_TXT")
  fi
}

case "${1:-}" in
  container) container_tests "${2:?base URL}" ;;
  live)      live_tests "${2:?manifest}" "${3:-}" ;;
  *) echo "usage: $0 container <base-url> | live <manifest> [--with-redirects]" >&2; exit 2 ;;
esac

echo
echo "$passes passed, ${#failures[@]} failed"
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  {
    echo "### Smoke test ($1)"
    echo
    echo "$passes passed, ${#failures[@]} failed"
    for f in "${failures[@]}"; do echo "- ❌ $f"; done
  } >> "$GITHUB_STEP_SUMMARY"
fi
[[ ${#failures[@]} -eq 0 ]]
