# shellcheck shell=bash
# 공용: venv 를 만들 Python 3.10 이상과 venv 모듈을 준비하고(ensure_python), 레포의 패키지를 venv 에 설치한다
# (pip_install). install-agent.sh·start-storage-agent.sh 가 source 한다.
# 에이전트는 <prefix>/venv 의 Python 으로 돈다. 3.10 이상(common·agent_gpu·agent_storage 의 requires-python)이고
# venv 모듈이 있어야 한다. Debian·Ubuntu 는 venv 가 쓰는 ensurepip 을 python3.X-venv 패키지로 따로 둔다.
# 부르는 쪽이 정한다: die, PYTHON (--python 값. ensure_python 이 실제로 쓸 Python 으로 바꾼다).
# DRY=1 이면 apt-get·pip 으로 설치하지 않고 보여 주기만 한다. 설치할 것이 있으면 그 뒤 확인은 실제 실행에서 한다
MIN_PY=3.10
APT_UPDATED=0

# "3.10" 꼴. 없거나 실행이 안 되면 빈 문자열
py_version() { "$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true; }
py_ok() { "$1" -c "import sys; sys.exit(sys.version_info < (${MIN_PY%.*}, ${MIN_PY#*.}))" 2>/dev/null; }
has_venv() { "$1" -c 'import venv, ensurepip' 2>/dev/null; }

apt_update_once() {
  if (( APT_UPDATED )); then return 0; fi
  APT_UPDATED=1
  command -v apt-get >/dev/null 2>&1 \
    || die "apt-get 이 없어 자동 설치를 못 한다 (Ubuntu·Debian 전용). Python $MIN_PY 이상과 venv 모듈을 직접 설치하고 --python 으로 지정한다"
  if (( ${DRY:-0} )); then
    echo "      (dry-run) apt-get update"
    return 0
  fi
  echo "      apt-get update"
  # 죽은 저장소(옛 PPA 등)가 있어도 받은 목록으로 계속한다
  apt-get update -qq || echo "      경고: apt-get update 가 일부 실패했다. 있는 패키지 목록으로 계속한다"
}
# 저장소에서 설치할 수 있는 패키지인가 (시험 실행)
apt_installable() { apt-get install -s -qq "$1" >/dev/null 2>&1; }
apt_install() {
  apt_update_once
  if (( ${DRY:-0} )); then
    echo "      (dry-run) apt-get install $*"
    return 0
  fi
  echo "      apt-get install $*"
  # 다른 apt 가 잠금을 잡고 있으면(unattended-upgrades 등) 최대 120초 기다린다
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq -o DPkg::Lock::Timeout=120 "$@"
}

# ensure_python <단계 이름>
ensure_python() {
  echo "$1"
  local v
  v="$(py_version "$PYTHON")"
  if [[ -z "$v" ]]; then
    echo "      $PYTHON 이 없다"
    # python3·python3.11 같은 이름은 apt 패키지 이름이기도 하다. 경로로 지정했으면 설치할 수 없다
    if [[ "$PYTHON" == */* ]]; then die "--python $PYTHON 이 없다. 설치한 뒤 다시 실행한다"; fi
    apt_install "$PYTHON" || die "$PYTHON 을 apt 로 설치하지 못했다. 저장소에 없으면 직접 설치하고 --python 으로 지정한다"
    (( ${DRY:-0} )) && return 0
    v="$(py_version "$PYTHON")"
    [[ -n "$v" ]] || die "$PYTHON 을 설치했지만 실행되지 않는다"
  fi
  if ! py_ok "$PYTHON"; then
    echo "      $PYTHON 은 $v 라 $MIN_PY 이상이 아니다"
    [[ "$PYTHON" == "python3" ]] || die "--python 에는 $MIN_PY 이상을 지정한다"
    local cand found=""
    apt_update_once
    for cand in python3.12 python3.11 python3.10; do
      if apt_installable "$cand"; then found="$cand"; break; fi
    done
    [[ -n "$found" ]] || die "apt 저장소에 Python $MIN_PY 이상이 없다 (Ubuntu 20.04 등). deadsnakes PPA 를 추가하고(add-apt-repository ppa:deadsnakes/ppa) 다시 실행하거나, 직접 설치한 Python 을 --python 으로 지정한다"
    apt_install "$found" "$found-venv" || die "$found 를 apt 로 설치하지 못했다"
    PYTHON="$found"
    (( ${DRY:-0} )) && return 0
    v="$(py_version "$PYTHON")"
    if [[ -z "$v" ]] || ! py_ok "$PYTHON"; then die "$PYTHON 을 설치했지만 쓸 수 없다 (${v:-실행되지 않는다})"; fi
  fi
  if ! has_venv "$PYTHON"; then
    echo "      $PYTHON 에 venv 모듈(ensurepip)이 없다"
    apt_install "python$v-venv" || die "python$v-venv 를 apt 로 설치하지 못했다"
    (( ${DRY:-0} )) && return 0
    has_venv "$PYTHON" || die "python$v-venv 를 설치했지만 $PYTHON 에서 venv 모듈을 쓸 수 없다"
  fi
  echo "      $PYTHON $v, venv 모듈 있음"
}

# pip_install <pip> <패키지 디렉터리>…: 임시 사본에서 빌드해 설치한다. pip 은 패키지 디렉터리 안에서 빌드하므로
# 레포에 build/·*.egg-info 가 (root 로 돌면 root 소유로) 남고, 다음 설치는 build/lib 를 다시 묶어 소스에서 지운
# 모듈까지 설치한다. 사본에서는 전에 레포에 남은 build/·*.egg-info 를 지운다. 사본은 실패해도 지운다
pip_install() {
  local pip="$1"
  shift
  if (( ${DRY:-0} )); then
    echo "      (dry-run) $pip install --quiet --upgrade $* (임시 사본에서)"
    return 0
  fi
  (
    # pip_install … || die … 로 부르면 set -e 가 꺼지므로 단계마다 멈춘다. mktemp 가 실패한 채 계속하면 사본
    # 경로가 비어 / 에 복사하고 /*/build 를 지운다
    copy="$(mktemp -d)" || exit
    trap 'rm -rf "$copy"' EXIT
    cp -r "$@" "$copy/" || exit
    rm -rf "$copy"/*/build "$copy"/*/*.egg-info || exit
    pkgs=()
    for dir in "$@"; do pkgs+=("$copy/$(basename "$dir")"); done
    "$pip" install --quiet --upgrade "${pkgs[@]}"
  )
}
