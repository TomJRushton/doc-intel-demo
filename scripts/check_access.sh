#!/usr/bin/env bash
# Quick pre-flight check for the bootstrap. Prints PASS/FAIL per item.
set -u
ok()   { printf "PASS  %s\n" "$1"; }
fail() { printf "FAIL  %s\n" "$1"; }

for bin in terraform aws databricks gh git; do
  command -v "$bin" >/dev/null && ok "$bin installed" || fail "$bin not installed"
done

tfv=$(terraform version -json 2>/dev/null | sed -n 's/.*"terraform_version": *"\([^"]*\)".*/\1/p')
[[ -n "$tfv" ]] && printf "INFO  terraform %s (need >= 1.10)\n" "$tfv"

aws sts get-caller-identity >/dev/null 2>&1 && ok "AWS credentials work" || fail "AWS credentials (run aws configure / aws sso login)"
gh auth status >/dev/null 2>&1 && ok "GitHub CLI logged in" || fail "GitHub CLI (run gh auth login)"
databricks account workspaces list >/dev/null 2>&1 \
  && ok "Databricks account-level access" \
  || fail "Databricks account access (run: databricks auth login --host https://accounts.cloud.databricks.com --account-id <id>)"
