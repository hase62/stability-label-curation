#!/usr/bin/env bash
set -euo pipefail
umask 077
base=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
export PATH="$HOME/.local/bin:$PATH"
[[ "$(id -un)" == thase && "$(hostname -s | tr A-Z a-z)" == tmduicugpu1 ]] || {
  echo "This authentication entry point targets thase@TMDUICUGPU1." >&2; exit 1;
}
for url in https://github.com https://api.github.com https://auth.openai.com; do
    curl -sSI --max-time 12 --connect-timeout 6 "$url" >/dev/null || {
        printf 'Cannot reach %s; check scoped institutional DNS/VPN and retry.\n' "$url" >&2; exit 1;
    }
done
mkdir -p "$HOME/.local/bin"
ready="$HOME/.local/share/el20-im30-tools/202612070056"
mkdir -p "$ready"
if ! command -v gh >/dev/null; then
    [[ -x "$ready/gh" ]] || tar -xOzf "$base/assets/gh_2.106.1_linux_amd64.tar.gz" gh_2.106.1_linux_amd64/bin/gh > "$ready/gh"
    chmod 700 "$ready/gh"
    [[ -e "$HOME/.local/bin/gh" ]] || ln -s "$ready/gh" "$HOME/.local/bin/gh"
fi
if ! codex login --help 2>/dev/null | grep -q -- --device-auth; then
    [[ -x "$ready/codex" ]] || tar -xOzf "$base/assets/codex-x86_64-unknown-linux-musl.tar.gz" codex-x86_64-unknown-linux-musl > "$ready/codex"
    chmod 700 "$ready/codex"
    [[ -e "$HOME/.local/bin/codex" ]] || ln -s "$ready/codex" "$HOME/.local/bin/codex"
fi
if ! gh auth status --hostname github.com >/dev/null 2>&1; then
    [[ -t 0 ]] || { echo 'GitHub authentication requires the account owner terminal.' >&2; exit 1; }
    gh auth login --hostname github.com --git-protocol https --web
fi
gh api --hostname github.com user --jq .login
if ! codex login status; then
    [[ -t 0 ]] || { echo 'Codex authentication requires the account owner terminal.' >&2; exit 1; }
    codex login --device-auth
fi
codex login status
