#!/bin/sh
# scripts/check-repo-forbidden-names.sh — shared forbidden-basename gate.
#
# The kit hooks (1.10.0) only ban a fixed secret/keystore/binary list. This
# repository also refuses nested `config.{json,yaml,yml}` (common secret
# carriers) and `*.crt`, `*.cer`, `*.der`, `*.log` files at any depth, compared
# case-insensitively by basename. Read one repository-relative path per line on
# stdin; print every offender to stderr and exit 1 if any matched, else 0.
#
# Usage: check-repo-forbidden-names.sh [prefix]
# `prefix` labels the messages (default `repo-hygiene`) so callers such as the
# pre-commit and pre-push hooks can say which gate refused.
set -e

prefix=${1:-repo-hygiene}
status=0

while IFS= read -r file; do
  if [ -z "$file" ]; then
    continue
  fi
  base=${file##*/}
  lower_base=$(printf '%s' "$base" | tr '[:upper:]' '[:lower:]')
  case "$lower_base" in
    config.yaml|config.yml|config.json|*.crt|*.cer|*.der|*.log)
      echo "$prefix: refusing forbidden config, certificate, or log file: $file" >&2
      status=1
      ;;
  esac
done

exit "$status"
