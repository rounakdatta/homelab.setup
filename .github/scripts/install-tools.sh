#!/usr/bin/env bash
# Puts tools the workflows need into ~/.local/bin, each in one fixed version and checked against
# its checksum: whatever runs here can deploy, and bw is given the vault's password.
#   install-tools.sh helm kustomize bw
set -euo pipefail
bin=~/.local/bin
mkdir -p "$bin"
[ -z "${GITHUB_PATH:-}" ] || echo "$bin" >> "$GITHUB_PATH"

get() {  # tool, checksum, address, its name in the archive
  local archive
  archive=$(mktemp)
  curl -fsSL --retry 3 -o "$archive" "$3"
  echo "$2  $archive" | sha256sum --check --quiet
  case $3 in
    *.zip) unzip -p "$archive" "$4" ;;
    *) tar -xzOf "$archive" "$4" ;;
  esac > "$bin/$1"
  chmod +x "$bin/$1"
  rm "$archive"
}

helm() { get helm 966bed9b1e0dda11268f59bd7268c3cd3e308b37b070546e1d78a02526ff63f2 https://get.helm.sh/helm-v3.19.1-linux-amd64.tar.gz linux-amd64/helm; }
kustomize() { get kustomize 3669470b454d865c8184d6bce78df05e977c9aea31c30df3c669317d43bcc7a7 https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv5.4.3/kustomize_v5.4.3_linux_amd64.tar.gz kustomize; }
bw() { get bw c03ed7f6612a39e9850b53db9154358e301679a162b06f31acd428be3fa6bd88 https://github.com/bitwarden/clients/releases/download/cli-v2026.11.2/bw-oss-linux-2026.11.2.zip bw; }
actionlint() { get actionlint 8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8 https://github.com/rhysd/actionlint/releases/download/v1.7.12/actionlint_1.7.12_linux_amd64.tar.gz actionlint; }

for tool; do "$tool" & done
for _; do wait -n; done
