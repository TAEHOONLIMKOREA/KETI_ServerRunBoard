#!/usr/bin/env bash
# RunBoard 에이전트 설치 (Ubuntu/Debian 계열, root 로 실행).
#
#   sudo bash deploy/install-agent.sh --token <NODE_TOKEN> [--node gpu01]
#
# 하는 일: Python 3.10 이상·venv 모듈 확인(없으면 apt 로 설치) → 전용 계정 runboard 생성 → /opt/runboard/venv 에
#          에이전트 설치 → /etc/runboard/agent.toml 작성 → systemd 유닛 등록·시작. 몇 초 뒤 대시보드에 노드가 나타난다.
#          서버 주소는 기본 http://keties.iptime.org:55400 이다. 다른 서버로 보내려면 --server URL 을 준다.
#          이미 설치한 노드는 인자 없이 다시 돌리면 설정은 두고 패키지를 갱신한 뒤 에이전트를 다시 시작한다.
#          Docker 소켓 중계의 설치·갱신은 deploy/start-agent.sh 가 한다 (이 스크립트를 부른다). 여기서는 중계를
#          다시 시작하지 않는다.
# 옵션:   --server <URL>  (기본: http://keties.iptime.org:55400)
#         --source <레포 경로>  (기본: 이 스크립트가 있는 레포)   --prefix /opt/runboard
#         --python python3  venv 를 만들 Python. 3.10 이상이어야 한다. 없으면 apt 로 설치하고, python3 가 3.10 보다
#                           낮으면 저장소에 있는 python3.12·3.11·3.10 중 하나를 설치해 쓴다
#         --no-start  설치·갱신만 하고 시작(다시 시작)하지 않는다
set -euo pipefail

SERVER="http://keties.iptime.org:55400"   # RunBoard 서버의 ipTIME DDNS 주소. 처음 설치할 때 agent.toml 에 적힌다
TOKEN=""
NODE="$(hostname -s)"
PREFIX="/opt/runboard"
PYTHON="python3"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="$(cd "$HERE/.." && pwd)"
START=1
DRY=0   # python-env.sh 가 본다. 이 스크립트는 언제나 실제로 설치한다

usage() {
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "${BASH_SOURCE[0]}"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --server) SERVER="$2"; shift 2 ;;
    --token) TOKEN="$2"; shift 2 ;;
    --node) NODE="$2"; shift 2 ;;
    --source) SOURCE="$2"; shift 2 ;;
    --prefix) PREFIX="$2"; shift 2 ;;
    --python) PYTHON="$2"; shift 2 ;;
    --no-start) START=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "알 수 없는 옵션: $1" >&2; usage; exit 2 ;;
  esac
done

die() { echo "중단: $*" >&2; exit 1; }

if [[ -z "$TOKEN" && ! -f /etc/runboard/agent.toml ]]; then
  usage
  exit 2
fi
if [[ $EUID -ne 0 ]]; then
  echo "root 로 실행하세요 (sudo)." >&2
  exit 1
fi
# 옛 sparse checkout(agent common deploy)은 git pull 을 해도 agent_gpu 를 받지 않는다. git 은 root 로 부르면
# 레포 소유자 검사(safe.directory)에 걸리므로 파일만 본다
if [[ ! -d "$SOURCE/agent_gpu" && -f "$SOURCE/.git/info/sparse-checkout" ]]; then
  die "sparse checkout 에 agent_gpu 가 없다 (agent 가 agent_gpu 로 바뀌었다). 레포 주인 계정으로 고친 뒤 다시 실행한다: sudo -u $(stat -c %U "$SOURCE") git -C $SOURCE sparse-checkout set agent_gpu common deploy"
fi
if [[ ! -d "$SOURCE/agent_gpu" || ! -d "$SOURCE/common" ]]; then
  echo "레포 경로가 아닙니다: $SOURCE (--source 로 지정)" >&2
  exit 1
fi
if ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "경고: nvidia-smi 가 없습니다. NVML 초기화에 실패하면 노드 정보만 보고됩니다." >&2
fi

# ---------------------------------------------------------------------- Python
# 에이전트와 Docker 소켓 중계는 <prefix>/venv 의 Python 으로 돈다. 확인·설치는 python-env.sh 가 한다
# shellcheck source=deploy/python-env.sh
source "$HERE/python-env.sh"

ensure_python "[1/5] Python"

echo "[2/5] 계정"
if ! id -u runboard >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin runboard
fi
if getent group docker >/dev/null; then
  usermod -aG docker runboard
  echo "      runboard 를 docker 그룹에 추가 (컨테이너 조회용)"
fi

echo "[3/5] 설치: $PREFIX/venv"
mkdir -p "$PREFIX"
# 전에 낮은 Python 으로 만든 venv 면 지우고 다시 만든다 (pip 이 requires-python 때문에 설치를 거부한다)
if [[ -x "$PREFIX/venv/bin/python" ]] && ! py_ok "$PREFIX/venv/bin/python"; then
  echo "      기존 venv 의 Python 이 $(py_version "$PREFIX/venv/bin/python") 라 $MIN_PY 이상이 아니다. 지우고 다시 만든다"
  rm -rf "$PREFIX/venv"
fi
if [[ ! -x "$PREFIX/venv/bin/python" ]]; then
  echo "      $PYTHON -m venv $PREFIX/venv"
  "$PYTHON" -m venv "$PREFIX/venv"
fi
"$PREFIX/venv/bin/pip" install --quiet --upgrade pip
pip_install "$PREFIX/venv/bin/pip" "$SOURCE/common" "$SOURCE/agent_gpu"

echo "[4/5] 설정: /etc/runboard/agent.toml"
mkdir -p /etc/runboard
WROTE_CONFIG=0
if [[ -f /etc/runboard/agent.toml ]]; then
  echo "      기존 설정을 유지합니다 (바꾸려면 파일을 수정하고 systemctl restart runboard-agent)"
else
  WROTE_CONFIG=1
  cat > /etc/runboard/agent.toml <<EOF
# RunBoard 에이전트 설정. 우선순위: 이 파일 < 환경변수(RUNBOARD_*) < CLI 인자
server_url = "$SERVER"
token = "$TOKEN"
node_name = "$NODE"
node_id = "$(cat /proc/sys/kernel/random/uuid)"   # 재부팅·호스트명 변경 뒤에도 같은 노드로 인식하는 고정 식별자
active_interval = 1.0   # GPU 동작 중(프로세스가 있거나 사용률 > 0) 보고 주기. 수집 주기이기도 하다
idle_interval = 30.0    # GPU 유휴 시 보고 주기
idle_grace = 5.0        # 동작이 멈춘 뒤 빠른 주기를 유지하는 시간
timeout = 5.0
collector = "nvml"
ports = true            # Docker 컨테이너가 연 포트와 호스트가 듣는 포트 (서버별 포트 현황)
ports_interval = 30.0   # 그것을 읽는 주기(초)
EOF
  chown root:runboard /etc/runboard/agent.toml
  chmod 640 /etc/runboard/agent.toml
fi

echo "[5/5] systemd"
install -m 644 "$SOURCE/agent_gpu/systemd/runboard-agent.service" /etc/systemd/system/runboard-agent.service
sed -i "s#/opt/runboard/venv#$PREFIX/venv#g" /etc/systemd/system/runboard-agent.service
systemctl daemon-reload
systemctl enable runboard-agent
if (( ! START )); then
  echo "      설치만 했다 (--no-start)"
  exit 0
fi
# enable --now 는 이미 돌고 있는 에이전트를 다시 띄우지 않아 갱신한 코드가 안 쓰인다. restart 는 멈춰 있어도 시작한다
systemctl restart runboard-agent
sleep 2
systemctl --no-pager --lines=5 status runboard-agent || true
echo
echo "완료. 로그: journalctl -u runboard-agent -f"
# 처음 설치에만 찍는다 (다시 실행한 노드는 이미 대시보드에 있다)
if (( WROTE_CONFIG )); then
  echo "확인: 대시보드(GPU 서버)에서 $NODE 카드를 본다"
fi
# 중계도 이 venv 의 코드로 돈다. 유닛을 새로 깔고 다시 시작하는 일은 start-agent.sh 가 한다 (옛 유닛은 멈출 때 오래 걸릴 수 있다)
if systemctl is-active --quiet runboard-docker-proxy.service; then
  again="sudo bash $SOURCE/deploy/start-agent.sh"
  [[ "$PREFIX" == "/opt/runboard" ]] || again+=" --prefix $PREFIX"
  echo "참고: Docker 소켓 중계는 다시 시작하지 않아 갱신 전 코드로 돈다. 중계도 갱신하려면: $again"
fi
