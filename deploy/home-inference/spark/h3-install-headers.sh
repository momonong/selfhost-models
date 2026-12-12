#!/usr/bin/env bash
# Provide matching Python headers for Triton's local C extension build on Spark.
set -euo pipefail
umask 077

[[ $(hostname) == spark-server && $(uname -m) == aarch64 && $(id -un) == morris ]]
runtime=/home/morris/.local/share/momonong-selfhost/h3/runtime
header_root=$runtime/python-build
version=$(dpkg-query -W -f='${Version}' python3.12-minimal)
if [[ -r /usr/include/python3.12/Python.h ]]; then
    printf 'System Python %s headers are available.\n' "$version"
    exit 0
fi

exec 9>"$runtime/python-headers.lock"
flock -n 9
if [[ ! -e $header_root ]]; then
    scratch=$(mktemp -d "$runtime/.python-headers-XXXXXXXX")
    trap 'rm -rf -- "$scratch"' EXIT
    (
        cd "$scratch"
        apt-get -o Acquire::Retries=2 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 \
            download "libpython3.12-dev=$version"
    )
    archive=("$scratch"/libpython3.12-dev_*_arm64.deb)
    [[ ${#archive[@]} -eq 1 && -f ${archive[0]} ]]
    [[ $(dpkg-deb -f "${archive[0]}" Version) == "$version" ]]
    [[ $(dpkg-deb -f "${archive[0]}" Architecture) == arm64 ]]
    mkdir "$scratch/unpack" "$scratch/headers"
    dpkg-deb -x "${archive[0]}" "$scratch/unpack"
    mv -- "$scratch/unpack/usr/include" "$scratch/headers/include"
    printf '%s\n' "$version" > "$scratch/headers/version"
    sha256sum "${archive[0]}" | awk '{print $1}' > "$scratch/headers/archive.sha256"
    mv -T -- "$scratch/headers" "$header_root"
fi

[[ $(<"$header_root/version") == "$version" ]]
printf '#include <Python.h>\n' | gcc -x c -fsyntax-only \
    -I "$header_root/include/python3.12" -I "$header_root/include" -
printf 'Private Python headers %s archive %s\n' "$version" "$(<"$header_root/archive.sha256")"
