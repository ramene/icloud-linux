#!/usr/bin/env bash
# Tests for icloudctl's --config <dir> handling (s517): one account or one
# volume = one config/session/cache folder, applied to every subcommand. Uses
# the read-only `paths` subcommand so no venv, systemd or network is needed.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

fail() { echo "FAIL: $1"; exit 1; }
pass=0

# 1. --config <dir> re-roots every path under that one folder.
out="$(./icloudctl --config /vol/volA paths)"
for want in \
  "config_dir: /vol/volA" \
  "config_file: /vol/volA/config.yaml" \
  "env_file: /vol/volA/icloud.env" \
  "cache_dir: /vol/volA/cache" \
  "state_dir: /vol/volA/state"; do
  grep -qxF "$want" <<<"$out" || fail "--config missing line: $want"
done
pass=$((pass+1))

# 2. The --config=<dir> form works too.
out="$(./icloudctl --config=/vol/volB paths)"
grep -qxF "config_file: /vol/volB/config.yaml" <<<"$out" || fail "--config=form"
pass=$((pass+1))

# 3. Two volumes get two distinct folders (isolation).
a="$(./icloudctl --config /vol/a paths)"; b="$(./icloudctl --config /vol/b paths)"
[[ "$a" != "$b" ]] || fail "two volumes resolved to the same paths"
grep -qxF "config_dir: /vol/a" <<<"$a" || fail "volume a"
grep -qxF "config_dir: /vol/b" <<<"$b" || fail "volume b"
pass=$((pass+1))

# 4. Without --config, the defaults under \$HOME are used (unchanged behaviour).
out="$(./icloudctl paths)"
grep -qxF "config_file: $HOME/.config/icloud-linux/config.yaml" <<<"$out" || fail "default config path"
pass=$((pass+1))

# 5. --config as the final arg (no path follows) is rejected, nothing run.
if ./icloudctl --config >/dev/null 2>&1; then fail "--config with no path should error"; fi
pass=$((pass+1))

echo "ok: $pass config-path tests passed"
