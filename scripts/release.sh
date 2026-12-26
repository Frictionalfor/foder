#!/usr/bin/env bash
# Foder release helper — bumps version (optional), tags vX.Y.Z, and pushes
# to origin to trigger .github/workflows/release.yml.
#
# Usage:
#   ./scripts/release.sh                 # tag current version from pyproject.toml
#   ./scripts/release.sh 0.2.1           # bump version, commit, tag, and push
#   ./scripts/release.sh 0.2.1 --dry-run # preview actions without modifying git
#   ./scripts/release.sh --dry-run       # preview tagging current version

set -euo pipefail

DRY_RUN=false
NEW_VERSION=""

for arg in "$@"; do
  case "$arg" in
    --dry-run|-n)
      DRY_RUN=true
      ;;
    --help|-h)
      sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    -*)
      echo "Error: unknown flag '$arg'" >&2
      exit 1
      ;;
    *)
      if [[ -n "$NEW_VERSION" ]]; then
        echo "Error: multiple version arguments provided ('$NEW_VERSION' and '$arg')" >&2
        exit 1
      fi
      NEW_VERSION="${arg#v}"
      ;;
  esac
done

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

CURRENT_VERSION="$(python3 -c '
import pathlib, tomllib
data = tomllib.loads(pathlib.Path("pyproject.toml").read_text(encoding="utf-8"))
print(data["project"]["version"])
')"

TARGET_VERSION="${NEW_VERSION:-$CURRENT_VERSION}"

if ! [[ "$TARGET_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$ ]]; then
  echo "Error: invalid semantic version '$TARGET_VERSION' (expected X.Y.Z)" >&2
  exit 1
fi

TAG="v${TARGET_VERSION}"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"

echo "Release target : $TAG"
echo "Current version: $CURRENT_VERSION"
echo "Current branch : $BRANCH"
echo "Dry run        : $DRY_RUN"

if [[ "$DRY_RUN" == false ]]; then
  if [[ "$BRANCH" != "main" ]]; then
    echo "Error: releases must be created from 'main' (currently on '$BRANCH')." >&2
    exit 1
  fi
  if [[ -n "$(git status --porcelain)" ]]; then
    echo "Error: working tree is not clean. Commit or stash changes first." >&2
    exit 1
  fi
  git fetch origin main --tags
  LOCAL_SHA="$(git rev-parse HEAD)"
  REMOTE_SHA="$(git rev-parse origin/main)"
  if [[ "$LOCAL_SHA" != "$REMOTE_SHA" ]]; then
    echo "Error: local 'main' ($LOCAL_SHA) differs from 'origin/main' ($REMOTE_SHA)." >&2
    exit 1
  fi
fi

if git rev-parse -q --verify "refs/tags/${TAG}" >/dev/null; then
  echo "Error: tag '${TAG}' already exists." >&2
  exit 1
fi

if [[ "$TARGET_VERSION" != "$CURRENT_VERSION" ]]; then
  echo "Updating version files: $CURRENT_VERSION -> $TARGET_VERSION"
  if [[ "$DRY_RUN" == true ]]; then
    echo "  [dry-run] would update pyproject.toml, install.sh, install.ps1"
  else
    python3 - "$TARGET_VERSION" <<'PY'
import pathlib, re, sys

ver = sys.argv[1]

def replace_once(path_str: str, pattern: str, replacement: str) -> None:
    p = pathlib.Path(path_str)
    text = p.read_text(encoding="utf-8")
    new_text, count = re.subn(pattern, replacement, text, count=1, flags=re.MULTILINE)
    if count != 1:
        raise SystemExit(f"Error: expected 1 match in {path_str}, found {count}")
    p.write_text(new_text, encoding="utf-8")

replace_once("pyproject.toml", r'^version\s*=\s*"[^"]+"', f'version = "{ver}"')
replace_once("install.sh", r'^FODER_VERSION="[^"]+"', f'FODER_VERSION="{ver}"')
replace_once("install.ps1", r'^\$FODER_VERSION\s*=\s*"[^"]+"', f'$FODER_VERSION = "{ver}"')
PY
    git add pyproject.toml install.sh install.ps1
    git commit -m "chore(release): bump version to ${TAG}"
  fi
else
  echo "Version unchanged ($CURRENT_VERSION); skipping version bump."
fi

if [[ "$DRY_RUN" == true ]]; then
  echo "  [dry-run] would create annotated tag '${TAG}'"
  echo "  [dry-run] would push 'main' and '${TAG}' to origin"
  echo "  [dry-run] GitHub Actions (.github/workflows/release.yml) will verify, build, and publish the release"
  exit 0
fi

git tag -a "$TAG" -m "Release ${TAG}"

if [[ "$TARGET_VERSION" != "$CURRENT_VERSION" ]]; then
  git push origin main
fi
git push origin "$TAG"

echo ""
echo "✓ Pushed tag ${TAG}. GitHub Actions will build and publish the release:"
echo "  https://github.com/Frictionalfor/foder/actions/workflows/release.yml"
