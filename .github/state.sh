#!/usr/bin/env bash
# Keeps seen_jobs.json (the jobs already handled) between runs, on a branch called "state".
# The branch only ever holds one commit, so the repo doesn't grow.
set -euo pipefail

case "${1:-}" in
  load)
    rc=0
    git ls-remote --exit-code --heads origin state > /dev/null || rc=$?
    if [ "$rc" -eq 0 ]; then
      git fetch --quiet --depth=1 origin state
      git show FETCH_HEAD:seen_jobs.json > seen_jobs.json
      echo "Loaded $(wc -c < seen_jobs.json) bytes of history"
    elif [ "$rc" -eq 2 ]; then # git's code for "no such branch"
      echo "No history yet: this run only records the jobs already open"
    else # GitHub unreachable: stop, or every open job would be recorded as already seen
      echo "::error::Could not read the saved history"
      exit 1
    fi
    ;;
  save)
    if [ ! -f seen_jobs.json ]; then
      echo "Nothing to save"
      exit 0
    fi
    export GIT_AUTHOR_NAME="github-actions[bot]" GIT_COMMITTER_NAME="github-actions[bot]"
    export GIT_AUTHOR_EMAIL="github-actions[bot]@users.noreply.github.com"
    export GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"
    blob=$(git hash-object -w --no-filters seen_jobs.json)
    tree=$(printf '100644 blob %s\tseen_jobs.json\n' "$blob" | git mktree)
    commit=$(git commit-tree "$tree" -m "Jobs already handled")
    git push --quiet --force origin "$commit:refs/heads/state"
    echo "Saved"
    ;;
  *)
    echo "usage: state.sh load|save"
    exit 2
    ;;
esac
