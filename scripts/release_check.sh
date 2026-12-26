#!/usr/bin/env bash
# Usage: release_check.sh REPOSITORY COMMIT_OR_TAG [LOCAL_WHEELHOUSE]
# Supply the declared build dependencies as local wheels; no index is contacted.
# TMPDIR selects the private scratch parent. Python 3.11+, venv, Node, tmux and an account that is not root
# are required.
# Exit status: 0 only for a verified commit; 3 when every check that ran is green but required tests did
# not run (NOT VERIFIED); any other status is a refusal or a failed check. The last lines count the skipped
# Python tests.
# PARLOR_TERMS names the deployment vocabulary list; the default is guard/terms.txt in a local
# REPOSITORY. The list is git-ignored, so a clone never carries it, and no release is verified
# without the vocabulary scan.
set -euo pipefail
umask 077

if [[ $# -lt 2 || $# -gt 3 ]]; then
    echo 'Usage: release_check.sh REPOSITORY COMMIT_OR_TAG [LOCAL_WHEELHOUSE]' >&2
    exit 2
fi
repository=$1
revision=$2
wheelhouse=${3:-/usr/share/python-wheels}
[[ -d "$wheelhouse" ]] || { echo 'Local wheelhouse directory is required' >&2; exit 2; }
wheelhouse=$(cd -- "$wheelhouse" && pwd)
terms=${PARLOR_TERMS:-$repository/guard/terms.txt}
if [[ ! -f "$terms" ]] || ! grep -q '[^[:space:]]' -- "$terms"; then
    echo 'Deployment vocabulary list is required: put it at guard/terms.txt in REPOSITORY or name it in PARLOR_TERMS' >&2
    exit 2
fi
terms=$(cd -- "$(dirname -- "$terms")" && pwd)/$(basename -- "$terms")
# Without tmux, or as root, main tests skip instead of failing.
for command in git python3 node tmux; do
    command -v "$command" >/dev/null || { echo "Required command: $command" >&2; exit 2; }
done
if [[ $(id -u) -eq 0 ]]; then
    echo 'Run the release check from an account that is not root' >&2
    exit 2
fi
work=$(mktemp -d "${TMPDIR:-/var/tmp}/parlor-release.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# Keep test socket paths short; each test owns its temporary-directory cleanup.
export TMPDIR="${TMPDIR:-/var/tmp}" PYTHONDONTWRITEBYTECODE=1
# The vocabulary scan must run here, so its opt-out never reaches the release tests. The list is
# copied into the checkout below, so the caller's PARLOR_TERMS must not reach them either: the
# release tests run this script with lists of their own and would read the caller's instead.
unset PYTHONPATH PYTHONHOME PARLOR_NO_TERMS PARLOR_TERMS
export PIP_CONFIG_FILE=/dev/null PIP_NO_INDEX=1 PIP_DISABLE_PIP_VERSION_CHECK=1
export RELEASE_CHECK_WHEELHOUSE="$wheelhouse"

git clone --quiet --no-checkout --no-local -- "$repository" "$work/source"
source_dir="$work/source"
tag=none
if git -C "$source_dir" show-ref --verify --quiet "refs/tags/$revision"; then
    commit=$(git -C "$source_dir" rev-parse --verify --end-of-options "refs/tags/$revision^{commit}")
    tag=$revision
elif [[ "$revision" =~ ^[[:xdigit:]]{7,64}$ ]]; then
    commit=$(git -C "$source_dir" rev-parse --verify --end-of-options "$revision^{commit}")
else
    echo 'Expected an existing tag or an unambiguous commit ID; branches are not release snapshots' >&2
    exit 2
fi
git -C "$source_dir" checkout --quiet --detach "$commit"
[[ $(git -C "$source_dir" rev-parse HEAD) == "$commit" ]]
if [[ "$tag" == none ]]; then
    tag=$(git -C "$source_dir" tag --points-at HEAD | paste -sd ',' -)
    tag=${tag:-none}
fi
# The version of the package and the tag name one release: v0.3.0-beta.1 is version 0.3.0-beta.1.
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$source_dir/pyproject.toml" | head -n 1)
if [[ "$revision" =~ ^v[0-9]+\.[0-9]+\.[0-9] && "$revision" != "v$version" ]]; then
    echo "The tag is $revision, and pyproject.toml has the version $version" >&2
    exit 1
fi
python3 -m venv "$work/venv"
python="$work/venv/bin/python"
if git -C "$source_dir" ls-files --error-unmatch -- guard/terms.txt >/dev/null 2>&1; then
    echo 'The snapshot tracks guard/terms.txt; the vocabulary list must stay out of the repository' >&2
    exit 1
fi
"$python" -m pip install --no-index --no-cache-dir --find-links "$wheelhouse" "$source_dir"
# The tests read the list from the checkout, the place a developer keeps it.
mkdir -p -- "$source_dir/guard"
cp -- "$terms" "$source_dir/guard/terms.txt"
(
    cd -- "$source_dir"
    "$python" -m unittest discover -s tests -v 2>&1 | tee "$work/unit.log"
    # A release is verified only when the vocabulary scan ran against the list and passed.
    grep -q '^test_product_has_no_deployment_vocabulary .* \.\.\. ok$' "$work/unit.log" || {
        echo 'The deployment vocabulary scan did not run and pass' >&2
        exit 1
    }
    shopt -s nullglob
    js_tests=()
    has_playwright=false
    if node -e "require.resolve('playwright')" >/dev/null 2>&1; then
        has_playwright=true
        touch "$work/has-playwright"
    fi
    for test_file in tests/test_*.js; do
        # Discover browser dependencies instead of maintaining a filename list.
        if [[ "$has_playwright" == false ]] && grep -q 'playwright' "$test_file"; then
            printf 'Not run (browser required): %s\n' "$test_file"
        else
            js_tests+=("$test_file")
        fi
    done
    [[ ${#js_tests[@]} -gt 0 ]] || { echo 'No JavaScript checks found' >&2; exit 1; }
    for test_file in "${js_tests[@]}"; do node "$test_file"; done
    # The page has one folder level; nullglob drops a pattern that matches nothing.
    for asset in parlor_room/web/*.js parlor_room/web/*/*.js; do node --input-type=module --check < "$asset"; done
)
# Run outside the source tree so the page check uses the installed distribution.
cd -- "$work"
"$python" - "$source_dir/example.config.json" "$source_dir/parlor_room/web" <<'PY'
import http.client
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from parlor_room.assets import scan

config = json.loads(Path(sys.argv[1]).read_text())
with socket.socket() as reservation:
    reservation.bind(("127.0.0.1", 0))
    port = reservation.getsockname()[1]
config.update(binds=["127.0.0.1"], port=port, clients=["127.0.0.1/32"],
              hosts=[f"127.0.0.1:{port}"], access_file=str(Path.cwd() / "access.json"), sessions=[])
# The example's room opens with the server, so its files move into this folder. Its agents are not there.
for room in config.get("rooms", []):
    room.update(database=str(Path.cwd() / f"{room['id']}.sqlite3"), member_socket=str(Path.cwd() / f"{room['id']}.sock"))
if "wake_ledger" in config:
    config["wake_ledger"] = str(Path.cwd() / "wake-ledger.jsonl")
config_path = Path("example.config.json")
config_path.write_text(json.dumps(config))
process = subprocess.Popen([str(Path(sys.executable).with_name("parlor-room")), "serve", str(config_path)])
try:
    deadline = time.monotonic() + 10
    while True:
        if process.poll() is not None:
            raise RuntimeError("Installed server exited before the page check")
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        try:
            connection.request("GET", "/")
            response = connection.getresponse()
            response.read()
            if response.status != 200:
                raise RuntimeError(f"Page returned HTTP {response.status}")
            if process.poll() is not None:
                raise RuntimeError("Installed server exited during the page check")
            print("Installed page: HTTP 200", flush=True)
            for room in config.get("rooms", []):
                if not Path(room["member_socket"]).is_socket():
                    raise RuntimeError(f"The installed server did not open the room {room['id']}")
                print(f"Installed room: {room['id']} is open", flush=True)
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise RuntimeError("Installed server did not answer within 10 seconds") from None
            time.sleep(0.05)
        finally:
            connection.close()
    # The installed table is scanned from the installed web folder, so a file left out of the wheel would just be
    # missing from it. Ask for every route the snapshot's own web folder holds instead.
    for route in scan(Path(sys.argv[2])):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request("GET", route)
            response = connection.getresponse()
            response.read()
            if response.status != 200:
                raise RuntimeError(f"Asset {route} returned HTTP {response.status}")
            print(f"Installed asset: {route} HTTP 200", flush=True)
        finally:
            connection.close()
finally:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
PY
# Count all Python skips, including tests that only run on another platform.
# unittest ends a green run with "OK" or, for example, "OK (skipped=2)".
skipped=$(sed -n 's/^OK (.*skipped=\([0-9][0-9]*\).*)$/\1/p' "$work/unit.log" | tail -n 1)
printf 'Skipped tests: %s\n' "${skipped:-0}"
if grep -Fq " ... skipped 'requires non-root tmux" "$work/unit.log"; then
    printf 'NOT VERIFIED: tmux-dependent Python tests did not run.\nChecked commit: %.12s\n' "$commit"
    exit 3
fi
# Use the Playwright result from the directory where the browser specs ran.
if [[ -f "$work/has-playwright" ]]; then
    printf 'Verified commit: %.12s\nVerified tag: %s\n' "$commit" "$tag"
else
    printf 'NOT VERIFIED: the browser tests did not run, because Node finds no playwright.\nChecked commit: %.12s\n' "$commit"
    exit 3
fi
