#!/usr/bin/env bash
# 检查的入口。默认用本机的 Python（<root>/.venv，或 VIZ_CI_PYTHON 指定的解释器）；
# 设了 VIZ_CI_IMAGE 时改在那个镜像里跑，镜像要自带 /opt/viz-venv 和 /opt/ms-playwright。
#
# usage: ci/run.sh [--root PATH] [--only TARGET[,TARGET]] [--base REF]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
USAGE="usage: ci/run.sh [--root PATH] [--only TARGET[,TARGET]] [--base REF]"

# 可选的本地设置，不进 git。
if [ -f "$HERE/env.local" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$HERE/env.local"
  set +a
fi

# 退出码 2 = 参数或环境错误，和检查失败（1）分开。
usage_error() {
  echo "error: $1" >&2
  echo "$USAGE" >&2
  exit 2
}

run_in_image() {
  local root="$HERE/.." prev="" arg common
  for arg in "$@"; do
    [ "$prev" = "--root" ] && root="$arg"
    prev="$arg"
  done
  root="$(cd "$root" 2>/dev/null && pwd -P)" || usage_error "--root is not a directory"
  command -v docker >/dev/null 2>&1 || usage_error "VIZ_CI_IMAGE is set but docker is missing"
  docker image inspect "$VIZ_CI_IMAGE" >/dev/null 2>&1 || usage_error "no image $VIZ_CI_IMAGE"

  local -a options=(-v "$root:$root")
  [ "$root" = "$(dirname "$HERE")" ] || options+=(-v "$(dirname "$HERE"):$(dirname "$HERE"):ro")
  # worktree 的 git 数据在检出目录之外，不挂进去就没法比较改动。
  if common="$(git -C "$root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)"; then
    case "$common" in "$root"/*) ;; *) options+=(-v "$common:$common:ro") ;; esac
  fi
  # 以当前用户运行，结果文件才归当前用户。rootless podman 要用 keep-id。
  if docker version 2>/dev/null | grep -q "Podman Engine"; then
    options+=(--userns=keep-id)
  else
    options+=("--user=$(id -u):$(id -g)")
  fi
  exec docker run --rm --init "${options[@]}" -w "$root" \
    -e VIZ_CI_IN_CONTAINER=1 -e HOME=/tmp/viz-ci-home -e GIT_OPTIONAL_LOCKS=0 \
    -e "VIZ_CI_JOBS=${VIZ_CI_JOBS:-}" -e "VIZ_CI_TIMEOUT=${VIZ_CI_TIMEOUT:-}" \
    -e "GITHUB_BASE_REF=${GITHUB_BASE_REF:-}" \
    "$VIZ_CI_IMAGE" /bin/bash "$HERE/run.sh" "$@"
}

if [ -z "${VIZ_CI_IN_CONTAINER:-}" ] && [ -n "${VIZ_CI_IMAGE:-}" ]; then
  run_in_image "$@"
fi

if [ -n "${VIZ_CI_IN_CONTAINER:-}" ]; then
  launcher="${VIZ_CI_PYTHON:-/opt/viz-venv/bin/python}"
else
  launcher="${VIZ_CI_PYTHON:-python3}"
fi
exec nice -n 19 "$launcher" "$HERE/runner.py" "$@"
