#!/usr/bin/env bash
# pull DIR: put the files of the multilang-state branch into DIR (empty when the branch does not exist)
# push DIR: replace the branch with one fresh commit of DIR, so its history never grows
set -euo pipefail
BRANCH=multilang-state
DIR="$2"
case "$1" in
  pull)
    mkdir -p "$DIR"
    if git ls-remote --exit-code --heads origin "$BRANCH" >/dev/null; then
      git fetch -q --depth 1 origin "$BRANCH"
      git archive FETCH_HEAD | tar -x -C "$DIR"
    elif [ $? -ne 2 ]; then
      echo "could not ask GitHub for the state branch"; exit 1
    fi ;;
  push)
    export GIT_INDEX_FILE="$(mktemp -u)"
    ROOT="$(git rev-parse --absolute-git-dir)"
    (cd "$DIR" && git --git-dir="$ROOT" --work-tree=. add -A -f .)
    TREE=$(git write-tree)
    unset GIT_INDEX_FILE
    COMMIT=$(git -c user.name="tmdb-arabic-feeder[bot]" -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
      commit-tree "$TREE" -m "state: all languages [skip ci]")
    for i in 1 2 3 4 5; do
      git push -q -f origin "$COMMIT:refs/heads/$BRANCH" && exit 0
      sleep $((i * 5))
    done
    exit 1 ;;
esac
