#!/usr/bin/env bash
# Publish stats.json (plus the tiny Pages index) to the gh-pages branch.
# Uses the checkout's existing git credentials. Does not print remotes or secrets.
set -euo pipefail

STATS_JSON=${1:?path to stats.json}
SITE_DIR=${2:?path to the site directory}
PREVIOUS_JSON=${3:-}
KEEPALIVE_DAYS=${KEEPALIVE_DAYS:-45}

export GIT_TERMINAL_PROMPT=0

cd "$(git rev-parse --show-toplevel)"

# Git may print a remote URL that contains a token. Keep those lines out of the log.
git_quietly() {
  local log status
  log=$(mktemp)
  if "$@" >"$log" 2>&1; then
    rm -f "$log"
    return 0
  else
    status=$?
    sed -E \
      -e 's#x-access-token:[^@[:space:]]+#x-access-token:***#g' \
      -e 's#ghp_[A-Za-z0-9]+#***#g' \
      -e 's#github_pat_[A-Za-z0-9_]+#***#g' \
      "$log"
    rm -f "$log"
    return "$status"
  fi
}

python3 - "$STATS_JSON" "$PREVIOUS_JSON" <<'PY'
import json, sys
path, previous_path = sys.argv[1], sys.argv[2]
raw = open(path, encoding="utf-8").read()
if len(raw) > 4000 or "@" in raw:
    sys.exit("refusing to publish stats.json")
data = json.loads(raw)
allowed = {"jobs_completed", "homes_served", "updated_at", "reviews"}
if set(data) - allowed:
    sys.exit("refusing to publish unexpected stats fields")
for key in ("jobs_completed", "homes_served"):
    if type(data.get(key)) is not int or data[key] < 1:
        sys.exit("refusing to publish invalid counts")
if previous_path:
    previous = json.loads(open(previous_path, encoding="utf-8").read())
    for key in ("jobs_completed", "homes_served"):
        if key in previous and data[key] < previous[key]:
            sys.exit("refusing to publish a lower count")
    old_reviews = previous.get("reviews") or {}
    new_reviews = data.get("reviews") or {}
    for city, block in old_reviews.items():
        if city not in new_reviews:
            sys.exit("refusing to drop review fields")
        if new_reviews[city].get("count", -1) < block.get("count", 0):
            sys.exit("refusing to publish a lower review count")
print("publish check ok")
PY

tree=""
cleanup() {
  if [ -n "$tree" ]; then
    git worktree remove --force "$tree" >/dev/null 2>&1 || rm -rf "$tree"
  fi
}
trap cleanup EXIT

tree=$(mktemp -d)
rmdir "$tree"

if git_quietly git ls-remote --exit-code --heads origin gh-pages; then
  git_quietly git fetch --quiet --depth=1 origin gh-pages
  git worktree add -q --detach "$tree" FETCH_HEAD
else
  git worktree add -q --orphan -b gh-pages "$tree"
fi

find "$tree" -mindepth 1 -maxdepth 1 ! -name '.git' -exec rm -rf {} +
cp "$STATS_JSON" "$tree/stats.json"
cp "$SITE_DIR/index.html" "$tree/index.html"
cp "$SITE_DIR/.nojekyll" "$tree/.nojekyll"

git -C "$tree" add -A
commit_as() {
  git -C "$tree" \
    -c user.name="github-actions[bot]" \
    -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
    commit "$@"
}

if git -C "$tree" diff --cached --quiet; then
  if ! git -C "$tree" rev-parse --verify HEAD >/dev/null 2>&1; then
    echo "Nothing to publish."
    exit 0
  fi
  age_days=$(( ( $(date +%s) - $(git -C "$tree" log -1 --format=%ct) ) / 86400 ))
  echo "Published stats already match. Last gh-pages commit: ${age_days} days ago."
  if [ "$age_days" -ge "$KEEPALIVE_DAYS" ]; then
    commit_as --allow-empty -m "Keep the scheduled stats update enabled"
    git_quietly git -C "$tree" push origin HEAD:gh-pages
    echo "Committed keepalive so the schedule stays enabled."
  fi
  exit 0
fi

message=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("Update live stats: %d jobs, %d homes" % (d["jobs_completed"], d["homes_served"]))' "$STATS_JSON")
commit_as -m "$message"
git_quietly git -C "$tree" push origin HEAD:gh-pages
echo "Published stats.json to gh-pages."
