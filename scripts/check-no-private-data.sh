#!/usr/bin/env bash
# Fail if staged (default) or tracked (--all) files look like private state,
# DBs, secrets, archives, or vendored runtimes. Matching is case-insensitive
# and uses NUL-separated, unquoted paths so non-ASCII names are checked too.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
shopt -s nocasematch

mode=staged
[[ "${1:-}" == "--all" ]] && mode=all

files=()
if [[ $mode == all ]]; then
  while IFS= read -r -d '' f; do files+=("$f"); done < <(git -c core.quotepath=off ls-files -z)
else
  while IFS= read -r -d '' f; do files+=("$f"); done < <(git -c core.quotepath=off diff --cached --name-only -z --diff-filter=ACMR)
fi
if [[ ${#files[@]} -eq 0 ]]; then
  echo "check-no-private-data: no $mode files"
  exit 0
fi

bad=()
for f in "${files[@]}"; do
  base="${f##*/}"
  if [[ "$base" == offline-memory.js ]]; then bad+=("$f"); continue; fi
  if [[ "$base" == router.local.json ]]; then bad+=("$f"); continue; fi
  if [[ "$base" == assets.local.json || "$base" == asset-relocation.json ]]; then bad+=("$f"); continue; fi
  if [[ "$f" =~ (^|/)state(/|$) ]]; then bad+=("$f"); continue; fi
  if [[ "$base" =~ ^\.env($|\.) ]] && [[ ! "$base" =~ \.example$ ]]; then bad+=("$f"); continue; fi
  if [[ "$base" =~ \.(db|sqlite|sqlite3)($|[.-]) ]]; then bad+=("$f"); continue; fi
  if [[ "$base" =~ (-journal|-wal|-shm)$ ]]; then bad+=("$f"); continue; fi
  if [[ "$base" =~ \.(rar|pem|key|p12|pfx|jsonl|bundle)$ ]]; then bad+=("$f"); continue; fi
  if [[ "$base" =~ token.*\.txt$ ]]; then bad+=("$f"); continue; fi
  if [[ "$f" =~ (^|/)runtime/python313(/|$) ]]; then bad+=("$f"); continue; fi
  if [[ "$f" =~ (^|/)models(/|$) ]]; then bad+=("$f"); continue; fi
  if [[ "$f" =~ (^|/)test-data(/|$) ]]; then bad+=("$f"); continue; fi
  if [[ "$f" == *ConversationMemory-* ]]; then bad+=("$f"); continue; fi
  if [[ "$f" =~ (^|/)(__pycache__|node_modules)(/|$) ]]; then bad+=("$f"); continue; fi
  if [[ "$base" =~ \.zip$ ]] && [[ "$f" != visualization/* ]]; then bad+=("$f"); continue; fi
done

if [[ ${#bad[@]} -gt 0 ]]; then
  echo "ERROR: private/large/runtime paths ($mode):" >&2
  printf '  %s\n' "${bad[@]}" | sort -u >&2
  echo "Remove from index with: git rm --cached -- <path>" >&2
  exit 1
fi
echo "check-no-private-data: ok ($mode, ${#files[@]} files)"
exit 0
