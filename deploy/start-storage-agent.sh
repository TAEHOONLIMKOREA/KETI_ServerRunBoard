#!/usr/bin/env bash
# RunBoard 스토리지 에이전트 시작 (스토리지 서버, Ubuntu/Debian, root 로 실행). 몇 번을 다시 돌려도 된다.
#
#   sudo bash deploy/start-storage-agent.sh --token <등록 토큰> [--node nas01]   # 서버는 기본 http://keties.iptime.org:55400
#   sudo bash deploy/start-storage-agent.sh                 # 이미 설치한 노드: 갱신하고 다시 시작
#   sudo bash deploy/start-storage-agent.sh --dry-run       # 무엇을 할지 보여 주기만 한다 (root 가 아니어도 된다)
#
# 순서  1) Python 3.10 이상·venv 모듈 확인 (없으면 apt 로 설치)
#       2) smartctl 이 없으면 smartmontools 설치 (디스크 SMART 상태·온도)
#       3) <prefix>/venv 에 에이전트 설치·갱신
#       4) /etc/runboard/storage-agent.toml 작성 (root 만 읽는다). 이미 있으면 그대로 둔다
#       5) systemd 유닛 runboard-storage-agent 등록, 다시 시작
# 옵션  --node 이름        노드 이름 (기본: 짧은 호스트명)
#       --server URL       다른 서버로 보낼 때
#       --prefix 경로      설치 위치 (기본: /opt/runboard-storage)
#       --python python3   venv 를 만들 Python. 3.10 이상이어야 한다
#       --no-smart         SMART 를 읽지 않는다 (smartmontools 를 설치하지 않고 설정에 smart = false)
#       설정 파일이 이미 있으면 --token·--node·--server·--no-smart 는 설정을 바꾸지 않는다
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="$(cd "$HERE/.." && pwd)"
SERVER="http://keties.iptime.org:55400"   # RunBoard 서버의 ipTIME DDNS 주소. 처음 설치할 때 storage-agent.toml 에 적힌다
TOKEN=""
NODE="$(hostname -s)"
PREFIX="/opt/runboard-storage"
PYTHON="python3"
SMART=1
DRY=0
CONFIG="/etc/runboard/storage-agent.toml"
UNIT="runboard-storage-agent"

usage() {
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "${BASH_SOURCE[0]}"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --token) TOKEN="$2"; shift 2 ;;
    --node) NODE="$2"; shift 2 ;;
    --server) SERVER="$2"; shift 2 ;;
    --prefix) PREFIX="$2"; shift 2 ;;
    --python) PYTHON="$2"; shift 2 ;;
    --no-smart) SMART=0; shift ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "알 수 없는 옵션: $1" >&2; usage; exit 2 ;;
  esac
done

die() { echo "중단: $*" >&2; exit 1; }

# --dry-run 이면 바꾸는 명령은 실행하지 않고 보여 준다
run() {
  if (( DRY )); then echo "      (dry-run) $*"; else "$@"; fi
}

if [[ $EUID -ne 0 ]]; then
  (( DRY )) || die "root 로 실행하세요 (sudo)."
fi
# GPU 노드처럼 sparse checkout 으로 받은 레포에는 agent_storage 가 없다. git 은 root 로 부르면 레포 소유자
# 검사(safe.directory)에 걸리므로 파일만 본다
if [[ ! -d "$SOURCE/agent_storage" && -f "$SOURCE/.git/info/sparse-checkout" ]]; then
  dirs="agent_storage common deploy"
  # 같은 레포로 GPU 에이전트도 설치했으면 그것도 남긴다 (agent 는 agent_gpu 의 옛 이름)
  if [[ -d "$SOURCE/agent_gpu" || -d "$SOURCE/agent" ]]; then dirs="agent_gpu $dirs"; fi
  die "sparse checkout 에 agent_storage 가 없다. 레포 주인 계정으로 고친 뒤 다시 실행한다: sudo -u $(stat -c %U "$SOURCE") git -C $SOURCE sparse-checkout set $dirs"
fi
if [[ ! -d "$SOURCE/agent_storage" || ! -d "$SOURCE/common" ]]; then
  die "레포 경로가 아니다: $SOURCE (agent_storage·common 이 없다)"
fi
[[ "$PREFIX" == /* ]] || die "--prefix 는 절대 경로로 준다: $PREFIX"
if [[ ! -f "$CONFIG" ]]; then
  if [[ -z "$TOKEN" ]]; then
    usage
    die "처음 설치에는 --token 이 필요하다"
  fi
  # 에이전트가 시작할 때 거르는 규칙과 같다. 영문 범위는 로캘과 상관없이 ASCII 로 본다 (en_US 에서는 Ä 도 A-Z 다)
  ( LC_ALL=C; [[ "$NODE" =~ ^[A-Za-z0-9._-]{1,64}$ ]] ) || die "--node 는 영문·숫자·._- 로 64자까지다: $NODE"
  # 설정 파일의 "…" 안에 그대로 쓴다
  if [[ "$TOKEN$SERVER" == *[\"\\[:cntrl:]]* ]]; then
    die "--token·--server 에 따옴표·역슬래시·제어 문자는 쓸 수 없다"
  fi
fi
SMART_VALUE=true
(( SMART )) || SMART_VALUE=false

# ---------------------------------------------------------------------- Python
# shellcheck source=deploy/python-env.sh
source "$HERE/python-env.sh"

ensure_python "[1/5] Python"

echo "[2/5] smartmontools"
if (( ! SMART )); then
  echo "      건너뜀 (--no-smart)"
elif command -v smartctl >/dev/null 2>&1; then
  ver="$(smartctl --version 2>/dev/null | awk 'NR == 1 { print $2 }' || true)"
  echo "      smartctl ${ver:-있음}"
  # JSON 출력(-j)은 7.0 부터다. 그보다 낮으면 에이전트가 SMART 를 읽지 못한다고 보고한다
  if [[ "$ver" =~ ^[0-6]\. ]]; then echo "      경고: smartctl $ver 은 7.0 보다 낮아 SMART 를 읽지 못한다"; fi
else
  echo "      smartctl 이 없다"
  command -v apt-get >/dev/null 2>&1 \
    || die "apt-get 이 없어 smartmontools 를 설치하지 못한다. 직접 설치하거나 --no-smart 로 실행한다"
  # 권장 패키지까지 받으면 메일 서버(postfix)가 따라올 수 있다
  apt_install --no-install-recommends smartmontools \
    || die "smartmontools 를 apt 로 설치하지 못했다. 직접 설치하거나 --no-smart 로 실행한다"
fi

echo "[3/5] 설치: $PREFIX/venv"
make_venv=1
if [[ -x "$PREFIX/venv/bin/python" ]]; then
  if py_ok "$PREFIX/venv/bin/python"; then
    make_venv=0
  else
    # 전에 낮은 Python 으로 만든 venv 다 (pip 이 requires-python 때문에 설치를 거부한다)
    echo "      기존 venv 의 Python 이 $(py_version "$PREFIX/venv/bin/python") 라 $MIN_PY 이상이 아니다. 지우고 다시 만든다"
    run rm -rf "$PREFIX/venv"
  fi
fi
if (( make_venv )); then
  (( DRY )) || echo "      $PYTHON -m venv $PREFIX/venv"
  run "$PYTHON" -m venv "$PREFIX/venv"
fi
run "$PREFIX/venv/bin/pip" install --quiet --upgrade pip
pip_install "$PREFIX/venv/bin/pip" "$SOURCE/common" "$SOURCE/agent_storage"

echo "[4/5] 설정: $CONFIG"
WROTE_CONFIG=0
if [[ -f "$CONFIG" ]]; then
  echo "      기존 설정을 유지합니다 (바꾸려면 파일을 수정하고 systemctl restart $UNIT)"
elif (( DRY )); then
  echo "      (dry-run) 새로 쓴다 (root 만 읽는 600): server_url = $SERVER, node_name = $NODE, smart = $SMART_VALUE, 새 node_id"
else
  WROTE_CONFIG=1
  # 디렉터리는 GPU 에이전트 설정(agent.toml)과 같이 쓴다. umask 077 은 토큰이 든 파일에만 건다
  mkdir -p "$(dirname "$CONFIG")"
  (
    umask 077
    cat > "$CONFIG" <<EOF
# RunBoard 스토리지 에이전트 설정. 우선순위: 이 파일 < 환경변수(RUNBOARD_*) < CLI 인자
server_url = "$SERVER"
token = "$TOKEN"
node_name = "$NODE"
node_id = "$(cat /proc/sys/kernel/random/uuid)"   # 재부팅·호스트명 변경 뒤에도 같은 노드로 인식하는 고정 식별자
interval = 10.0             # 수집·보고 주기(초)
timeout = 5.0
collector = "system"
smart = $SMART_VALUE        # SMART(smartctl) 로 디스크 상태·온도를 읽는다
smart_interval = 1800.0     # 디스크마다 SMART 를 한 번씩 읽는 주기(초)
dir_usage_paths = []        # du 로 사용량을 잴 디렉터리. glob 을 쓸 수 있다. 예: ["/data/*"]
dir_usage_interval = 21600.0   # du 한 바퀴가 끝난 뒤 다음 바퀴까지(초)
exclude_mounts = []         # 보고하지 않을 마운트 위치 (glob)
containers = true           # Docker 컨테이너 현황. Docker 소켓이 없으면 건너뛴다
docker_socket = "/var/run/docker.sock"
containers_interval = 30.0  # 컨테이너 목록·상태를 읽는 주기(초)
docker_df_interval = 3600.0 # Docker 디스크 사용량(이미지·볼륨·빌드 캐시)을 잰 뒤 다음까지(초)
ports = true                # 호스트가 듣는 포트 (서버별 포트 현황)
ports_interval = 30.0       # 듣는 포트를 읽는 주기(초)
EOF
  )
  chmod 600 "$CONFIG"
fi

echo "[5/5] systemd"
run install -m 644 "$SOURCE/agent_storage/systemd/$UNIT.service" "/etc/systemd/system/$UNIT.service"
run sed -i "s#/opt/runboard-storage/venv#$PREFIX/venv#g" "/etc/systemd/system/$UNIT.service"
run systemctl daemon-reload
run systemctl enable "$UNIT"
# enable --now 는 이미 돌고 있는 에이전트를 다시 띄우지 않아 갱신한 코드가 안 쓰인다. restart 는 멈춰 있어도 시작한다
run systemctl restart "$UNIT"
if (( ! DRY )); then
  sleep 2
  systemctl --no-pager --lines=5 status "$UNIT" || true
fi
echo
echo "완료. 로그: journalctl -u $UNIT -f"
if (( WROTE_CONFIG )); then
  echo "확인: 대시보드(스토리지)에서 $NODE 카드를 본다"
fi
