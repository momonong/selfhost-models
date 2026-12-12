#!/usr/bin/env bash
# Install only in Spark's existing per-user Selfhost directory. No CUDA kernels run here.
set -euo pipefail
umask 077

[[ $(hostname) == spark-server && $(uname -m) == aarch64 && $(id -un) == morris ]]
revision=ed3df0df89c03f5e3b94059277983993ba68a7f6
runtime=/home/morris/.local/share/momonong-selfhost/h3/runtime
source_dir=$runtime/comfy-$revision
venv=$runtime/venv
if (( $# != 0 && $# != 2 )); then
    printf 'usage: %s [official-archive SHA256]\n' "$0" >&2
    exit 2
fi
mkdir -p "$runtime"
exec 9>"$runtime/install.lock"
flock -n 9

if [[ ! -f $source_dir/main.py ]]; then
    scratch=$(mktemp -d "$runtime/.source-XXXXXXXX")
    trap 'rm -rf -- "$scratch"' EXIT
    if (( $# == 2 )); then
        archive=$(realpath -e -- "$1")
        [[ $2 =~ ^[a-f0-9]{64}$ && $(sha256sum "$archive" | awk '{print $1}') == "$2" ]]
    else
        archive=$scratch/comfy.tar.gz
        curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
            --connect-timeout 15 --max-time 900 --retry 1 --output "$archive" \
            "https://codeload.github.com/Comfy-Org/ComfyUI/tar.gz/$revision"
    fi
    mkdir "$scratch/source"
    tar -xzf "$archive" --strip-components=1 --no-same-owner --no-same-permissions -C "$scratch/source"
    test -f "$scratch/source/main.py"
    sha256sum "$archive" | awk '{print $1}' > "$scratch/source/.archive-sha256"
    mv -T -- "$scratch/source" "$source_dir"
fi

if [[ ! -x $venv/bin/python ]]; then
    python3 -m venv "$venv"
fi
pip=($venv/bin/python -m pip --disable-pip-version-check --timeout 30 --retries 2)
"${pip[@]}" install --only-binary=:all: --index-url https://download.pytorch.org/whl/cu130 \
    'torch==2.14.1+cu130' 'torchvision==0.29.1+cu130'
"${pip[@]}" install --only-binary=:all: --index-url https://pypi.org/simple -r "$source_dir/requirements.txt"
"${pip[@]}" check
"${pip[@]}" freeze > "$runtime/requirements-installed.txt"
printf 'ComfyUI %s archive %s\n' "$revision" "$(<"$source_dir/.archive-sha256")"
