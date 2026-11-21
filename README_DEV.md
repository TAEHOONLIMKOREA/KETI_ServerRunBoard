# KETI Server RunBoard 개발·운영 문서

RunBoard 는 연구실 GPU 서버의 GPU 를 누가 어떤 작업으로 쓰고 있는지 한 화면에 보여 주는 대시보드다. GPU 노드마다 도는 에이전트가 GPU 지표·프로세스·실행 계정·컨테이너 정보를 서버로 보내고, 서버가 프로세스를 작업으로 묶고 소유자를 판정해 웹 화면과 API 로 보여 준다. 스토리지 노드의 에이전트는 볼륨·디스크·RAID·ZFS 상태를 보내고, 서버가 건강을 판정해 스토리지 대시보드로 보여 준다. 화면은 관리자가 승인한 계정으로 로그인해서 보고, 계정마다 볼 수 있는 서버는 관리자가 정한 그룹으로 정해진다. 노드마다 웹 SSH 터미널을 연다.

이 문서는 개발자·운영자용이다. 개요와 사용 방법, 주의사항은 [README.md](README.md) 에 있다. 사내용(KETI 내부) 문서이며 2026-11-18 의 코드를 기준으로 지금의 동작만 적는다. 그림은 `docs/img/` 에 있고 다시 그리는 방법은 10장 '그림' 에 있다.

## 목차

1. [구성과 데이터 흐름](#1-구성과-데이터-흐름)
2. [에이전트](#2-에이전트)
3. [서버 동작](#3-서버-동작)
4. [설정](#4-설정)
5. [데이터베이스](#5-데이터베이스)
6. [API](#6-api)
7. [웹 화면](#7-웹-화면)
8. [명령줄](#8-명령줄)
9. [배포와 운영](#9-배포와-운영)
10. [개발](#10-개발)
11. [알려진 한계](#11-알려진-한계)

## 1. 구성과 데이터 흐름

![전체 구성. GPU 노드와 스토리지 노드의 에이전트가 서버로 보고하고, 로그인한 브라우저가 서버의 판정 결과를 읽는다. 터미널은 브라우저에서 서버까지 WebSocket, 서버에서 노드까지 SSH 다](docs/img/architecture.svg)

| 구성 요소 | 위치 | 하는 일 |
|---|---|---|
| 보고 스키마 | `common/` (`runboard-common`) | GPU 보고(`NodeReport`, `schemas.py`)와 스토리지 보고(`StorageReport`, `storage.py`)의 pydantic 모델. 에이전트는 보내기 전에, 서버는 받은 뒤에 같은 모델로 검증한다 |
| GPU 에이전트 | `agent_gpu/` (`runboard-agent`) | NVML·`/proc`·Docker 에서 GPU 노드 상태를 모아 서버로 보낸다. Docker 소켓 중계(`runboard-agent docker-proxy`)도 이 패키지다. 파이썬 패키지 이름은 `runboard_agent` 다 |
| 스토리지 에이전트 | `agent_storage/` (`runboard-storage-agent`) | `/proc`·`/sys`·statvfs 와 smartctl·zpool·du 로 볼륨·디스크·RAID·ZFS 풀·NIC·디렉터리 사용량을 모아 서버로 보낸다 |
| 서버 | `server/` (`runboard-server`) | FastAPI 프로세스 하나. GPU 보고로 작업·세션을 추적하고 소유자를 판정한다. 스토리지 보고로 건강을 판정하고 5분 이력을 쌓는다. 로그인 계정과 세션(`accounts.py`), 서버별 권한(`access.py`), 노드 터미널(`terminal/`, asyncssh)도 맡는다. 최신 상태는 메모리에, 샘플·집계·작업·세션·등록 정보·공지·스토리지 이력·계정·그룹·터미널 접속 정보는 PostgreSQL 에 둔다 |
| 웹 | `web/` | React 화면: 로그인, GPU 서버·스토리지 대시보드와 상세, 메뉴얼, 관리, 내 정보, 터미널 창(xterm.js). 빌드 결과를 서버가 `/` 에서 내보낸다 |
| 배포 | `deploy/` | 서버 compose 파일, 서버 설정 예시, 에이전트 설치 스크립트(`start-agent.sh`·`install-agent.sh`·`start-storage-agent.sh`, 공용 `python-env.sh`) |

에이전트는 사실만 보낸다. GPU 에이전트는 지표·프로세스·실행 계정·컨테이너를 보내고 작업의 유형과 소유자는 서버가 판정한다. 스토리지 에이전트는 용량·디스크·어레이의 값을 보내고 건강과 뱃지는 서버가 정한다.

### 용어

| 용어 | 뜻 |
|---|---|
| 노드 | 에이전트가 도는 서버 하나. 종류(`kind`)가 둘이다: GPU 노드(`gpu`), 스토리지 노드(`storage`) |
| GPU 노드 | GPU 에이전트가 도는 GPU 서버. 웹 메뉴의 `GPU 서버` |
| 스토리지 노드 | 스토리지 에이전트가 도는 저장 서버 (NAS, 파일 서버). 웹 메뉴의 `스토리지` |
| 식별자 | 서버가 노드를 구분하는 키. 에이전트의 `node_id`, 없으면 호스트명. API 경로와 화면 주소에 쓴다. 종류마다 따로라 GPU 노드와 스토리지 노드의 식별자는 겹칠 수 있다 |
| 호스트명 | 에이전트가 보고한 노드 이름(`node_name`). 기본은 그 서버의 호스트명이고 설치 스크립트는 `hostname -s` 를 적는다 |
| 화면 이름 | 화면에 크게 보이는 이름. 처음 본 순서대로 GPU 노드는 `Server_1`, `Server_2` …, 스토리지 노드는 `Storage_1`, `Storage_2` … 를 붙이고 관리 화면에서 바꾼다. 두 종류를 통틀어 겹치지 않는다 |
| 작업 | GPU 를 쓰는 프로세스의 묶음. 컨테이너 하나, 또는 프로세스 그룹 하나 |
| 세션 | 프로세스 하나가 GPU 하나를 쓴 관측 구간. 작업은 세션의 묶음 |
| 실행 계정 | 프로세스를 실행한 Linux 계정. 사실일 뿐 소유자와 같지 않다 |
| 소유자 | 서버가 규칙으로 판정한 작업의 주인. 판정하지 못하면 소유자 미확인 |
| 사용자 | 작업 소유자로 등록한 사람. 이름은 호스트 계정명이고 다른 계정명은 별칭으로 둔다. 로그인 계정과 따로다 |
| 공용 서비스 | Ollama·vLLM 처럼 여럿이 같이 쓰는 상주 프로세스. 관리 화면에 등록하고 담당자를 둔다 |
| 등록 정보 | 사용자(별칭 포함)와 공용 서비스. DB 에 두고 관리 화면에서 고친다 |
| 연결 상태 | 노드의 보고가 제때 오는지: 정상, 지연, 비활성화 |
| 미확인 세션 | 노드가 비활성화됐거나 서버가 막 재시작해 지금도 도는지 모르는 세션 |
| 빈 GPU | 열린 세션이 없는 GPU. 대시보드의 `FREE` |
| 용량 행 | 스토리지 카드와 이력의 한 줄. ZFS 가 아닌 볼륨 하나, 또는 ZFS 풀 하나 |
| 건강 | 상태 판정. 스토리지 노드와 그 용량 행·디스크·어레이는 양호·주의·위험, GPU 는 양호·온도 경고·수집 오류 |
| 계정 | 웹에 로그인하는 계정. 아이디·이름·소속·이메일(선택)과 역할을 DB 에 둔다 |
| 역할 | 계정의 권한: 대기자(가입한 뒤 승인 전), 이용자, 관리자 |
| 그룹 | 서버를 함께 보유하는 단위(팀, 과제). 관리자가 만들고 구성원(계정)과 서버(노드)·수준을 정한다. 이용자는 자기 그룹과 '전체' 그룹의 서버만 본다 |
| '전체' 그룹 | 처음부터 있는 그룹. 승인된 계정 모두가 구성원이다. 모두에게 보일 서버를 넣는다 |
| 수준 | 그룹이 노드에 갖는 권한. 보기(`view`: 대시보드·상세·이력), 사용(`use`: 보기 + 터미널) |
| 미배정 | 어느 그룹에도 없는 노드. 관리자만 본다. 처음 보고한 노드는 미배정이다 |
| 로그인 세션 | 로그인 한 번에 받는 토큰. 요청마다 `Authorization: Session <토큰>` 헤더로 보낸다. GPU 의 세션과 다르다 |
| 등록 토큰 | 에이전트가 보고할 때 쓰는 공용 토큰(`auth.shared_token`). 로그인과 상관없다 |
| 터미널 | 노드 카드의 터미널 버튼이 여는 창. 서버를 거쳐 노드에 SSH 로 로그인한다 |
| 호스트 키 등록 | 관리자가 노드의 SSH 호스트 키를 서버에 적어 두는 일. 서버는 등록한 키를 내는 노드에만 접속한다 |

### 데이터 흐름

![보고 한 건의 처리 순서(GPU·스토리지), 10초마다 도는 tick, 로그인한 브라우저의 조회](docs/img/data-flow.svg)

1. GPU 수집. GPU 에이전트는 1초마다 NVML 로 GPU 지표와 GPU 를 쓰는 프로세스를 읽고, 프로세스마다 `/proc` 에서 실행 계정·명령어·프로세스 그룹·컨테이너 ID 를, Docker API 에서 컨테이너 이름·이미지·라벨을 붙인다.
2. GPU 보고. 노드의 지금 상태 전체를 JSON 한 건으로 `POST /api/v1/report` 에 보낸다. 동작 중이면 1초, 유휴면 30초마다. 실패한 보고는 다시 보내지 않는다.
3. 스토리지 수집·보고. 스토리지 에이전트는 10초마다 `/proc`·`/sys`·statvfs 로 볼륨·디스크·NIC·md 를 읽고, 워커 스레드가 따로 돌린 smartctl·zpool·du 의 마지막 결과를 붙여 `POST /api/v1/storage/report` 에 보낸다.
4. 수신. 서버는 에이전트 토큰을 확인하고 메모리의 최신 상태를 바꾼다. GPU 보고에서는 처음 본 프로세스의 유형·소유자를 판정해 작업·세션을 만들고, 연속 두 번의 보고에서 빠진 프로세스의 세션을 끝낸다. 스토리지 보고는 마지막 보고를 통째로 바꾸고 5분 버킷에 더한다.
5. tick. 10초마다 GPU 다음 스토리지 순으로 돈다. 연결 상태를 판정하고, 비활성화 노드의 세션을 미확인으로 바꾸고, 변경을 저장하고, 5분 집계·보존 정리·닫힌 스토리지 버킷 저장을 한다.
6. 조회. 브라우저는 로그인해서 받은 토큰을 `Authorization: Session` 헤더로 보낸다 (서버는 토큰의 계정 조회를 5초 캐시한다). GPU 화면은 1초, 스토리지 화면은 5초마다 조회 API 를 부르고, 조회 API 는 메모리만 읽는다. 응답에는 그 계정이 볼 수 있는 노드의 것만 담는다 (3장 '서버별 권한'). 이력 차트만 1분마다 DB 의 5분 집계·버킷을 읽는다.
7. 터미널. 터미널 창은 서버와 WebSocket 을 열고, 서버가 노드에 SSH 로 비밀번호 로그인해 셸을 브라우저와 잇는다. 서버는 관리자가 등록한 호스트 키를 내는 노드에만 접속하고 비밀번호를 저장하지 않는다.

### 주기와 시간 기준

| 항목 | 값 (기본) | 내용 | 바꾸는 곳 |
|---|---|---|---|
| GPU 수집 | 1초 | GPU 에이전트가 NVML·`/proc`·Docker 를 읽는 간격. GPU 가 놀 때도 같다 | GPU 에이전트 `active_interval` |
| GPU 보고 (동작 중) | 1초 | GPU 하나라도 프로세스가 있거나 사용률이 0 보다 크다 | GPU 에이전트 `active_interval` |
| GPU 보고 (유휴) | 30초 | 모든 GPU 에 프로세스가 없고 사용률이 0 이거나 값이 없다 | GPU 에이전트 `idle_interval` |
| 빠른 보고 유지 | 5초 | 동작이 멈춘 뒤에도 이 시간 동안은 1초마다 보고한다 | GPU 에이전트 `idle_grace` |
| 스토리지 수집·보고 | 10초 | 스토리지 에이전트가 볼륨·디스크·NIC·md 를 읽고 보고하는 간격. 보고 주기(`report_interval_s`)도 이 값이고 zpool·zfs 명령도 이 간격으로 돈다 | 스토리지 에이전트 `interval` |
| SMART | 1800초 | 디스크마다 smartctl 을 한 번씩 도는 간격 | 스토리지 에이전트 `smart_interval` |
| 디렉터리 사용량 | 21600초 | du 한 바퀴가 끝난 뒤 다음 바퀴까지 | 스토리지 에이전트 `dir_usage_interval` |
| 보고 재시도 | 2·4·8·16·32초, 그 뒤 60초 | 보고가 실패한 뒤 기다리는 시간. 스토리지 에이전트는 기다림이 끝난 뒤의 다음 주기에 보낸다 | 고정 |
| 컨테이너 조회 캐시 | 60초 | 같은 컨테이너의 이름·이미지·라벨을 다시 묻지 않는다. Docker 재연결도 60초 | 고정 |
| 샘플 저장 | 30초 | 노드마다 마지막 저장 뒤 이만큼 지난 보고에서 GPU 샘플과 노드·GPU 행을 쓴다. 스토리지 노드 행(마지막 보고)도 같은 간격이다 | `server.persist_interval_s` |
| tick | 10초 | 연결 판정, 미확인 전이, 변경 저장, 5분 집계, 보존 정리, 닫힌 스토리지 버킷 저장 | 고정 |
| 5분 집계 | 5분 구간 | 구간이 끝나고 60초가 더 지난 뒤의 tick 이 집계한다 | 기다림은 `thresholds.clock_skew_max_s` |
| 스토리지 5분 버킷 | 5분 구간 | 다음 구간의 보고가 오면 쓴다. 보고가 끊긴 노드는 구간이 끝나고 60초가 더 지난 뒤의 tick 이 쓴다 | 기다림은 `thresholds.clock_skew_max_s` |
| 보존 정리 | 1시간 | 서버가 시작할 때 한 번, 그 뒤 1시간마다 | 기간은 `server.retention` |
| 지연 | 보고 주기 + 15초 | 동작 중 GPU 노드 16초, 유휴 GPU 노드 45초, 스토리지 노드 25초 | `thresholds.delayed_s` |
| 비활성화 | 보고 주기 + 30초 | 동작 중 GPU 노드 31초, 유휴 GPU 노드 60초, 스토리지 노드 40초. GPU 노드의 열린 세션은 다음 tick 에 미확인 | `thresholds.offline_s` |
| 미확인 세션 종료 | 24시간 | 마지막으로 보인 뒤 이 시간이 지난 미확인 세션을 tick 이 끝낸다 | `thresholds.offline_close_after_s` |
| 로그인 유지 | 14일, 최대 30일 | 마지막으로 쓴 뒤 14일이 지나거나 로그인한 뒤 30일이 지나면 로그인 세션이 끝난다 | `auth.session_days`, `auth.session_max_days` |
| 터미널 세션 확인 | 30초 | 열린 터미널이 로그인 세션을 다시 본다. 로그아웃·역할 변경 같은 알림은 바로 본다 | 고정 |
| 웹 조회 (GPU) | 1초 | 헤더·공지 배너, GPU 대시보드, 전체 GPU 표, 노드·사용자·작업 상세. 탭이 가려지면 멈춘다 | 고정 |
| 웹 조회 (스토리지) | 5초 | 스토리지 화면의 헤더·공지 배너, 스토리지 대시보드·상세 | 고정 |
| 웹 이력 조회 | 60초 | 노드 상세·스토리지 상세의 이력 차트 | 고정 |

- 보고 주기는 에이전트가 보고에 적은 `report_interval_s` 다. GPU 에이전트는 동작 중 1초·유휴 30초를, 스토리지 에이전트는 `interval`(10초)을 적는다. 서버는 여기에 `delayed_s`·`offline_s` 를 더하므로 30초마다 보고하는 유휴 노드가 지연으로 보이지 않는다.
- 화면의 연결 상태는 조회할 때마다 계산하고, 세션을 미확인으로 바꾸는 일은 tick 이 한다. 그래서 비활성화로 보인 뒤 세션이 미확인이 되기까지 최대 10초 걸린다.

## 2. 에이전트

에이전트는 노드마다 도는 수집기다. GPU 노드에는 GPU 에이전트(`runboard-agent`, `agent_gpu/`)가 `runboard` 계정의 systemd 서비스로 돌고, 스토리지 노드에는 스토리지 에이전트(`runboard-storage-agent`, `agent_storage/`)가 root 의 systemd 서비스로 돈다. 두 패키지는 따로 설치하고 서로 가져다 쓰지 않으며 `common/` 의 보고 스키마만 같이 쓴다. 한 머신에 둘 다 깔아도 된다.

스토리지 에이전트는 이 장 끝의 '스토리지 에이전트' 에 있고, 그 앞의 절은 GPU 에이전트(`runboard-agent run`)다. GPU 에이전트의 설치는 9장 'GPU 노드 설치', 설정 키는 4장 '에이전트 설정', 명령줄 옵션은 8장 'runboard-agent' 에 있다.

### 수집하는 것

| 범위 | 항목 | 출처 |
|---|---|---|
| 노드 | 이름(`name`), 식별자(`node_id`) | 설정. 이름의 기본값은 호스트명 |
| 노드 | IP | `10.255.255.255` 로 가는 경로의 출발 주소. 패킷은 보내지 않는다 |
| 노드 | 부팅 ID | `/proc/sys/kernel/random/boot_id`. 재부팅마다 바뀐다 |
| 노드 | 드라이버·CUDA 버전, CPU 사용률, RAM | NVML, psutil |
| GPU | 번호, UUID, 모델, 메모리 사용·전체, 사용률(GPU·메모리), 온도, 전력, 전력 한도, MIG 여부 | NVML |
| 프로세스 | PID, 종류(`C` 연산, `G` 그래픽, `C+G`), GPU 메모리, SM 사용률 | NVML |
| 프로세스 | 실행 계정·uid, 부모 PID, 시작 시각, 명령어 | psutil (`/proc`) |
| 프로세스 | 프로세스 그룹(pgid), 컨테이너 ID | `getpgid`, `/proc/<pid>/cgroup` (Linux 만) |
| 프로세스 | 컨테이너 이름·이미지·라벨 | Docker API |
| 포트 | Docker 컨테이너 전부의 이름·이미지·상태·네트워크·`runboard.` 라벨·compose 프로젝트·서비스·호스트 포트 | Docker API (`ports_interval` 마다, 아래 '포트 현황') |
| 포트 | 호스트가 듣는 포트의 주소·포트·프로토콜·계정 | `/proc/net/tcp`·`tcp6`·`udp`·`udp6` (〃) |

- 프로세스는 NVML 의 연산·그래픽 프로세스 목록을 PID 로 합친 것이다. PID 는 호스트 기준이므로 에이전트는 호스트에서 돌거나 컨테이너라면 `--pid=host` 로 돈다.
- 메모리는 MiB 로 보낸다. SM 사용률은 지원하지 않는 GPU·드라이버에서 비어 있고, 그때 `process_util` 항목이 `NOT_SUPPORTED` 로 보고된다.
- 프로세스 그룹은 서버가 작업을 묶는 키다. torchrun 이나 DataLoader 워커처럼 그룹을 공유하면 한 작업이 된다. 컨테이너 안 프로세스는 컨테이너 ID 로 묶인다.
- 컨테이너 ID 는 `/proc/<pid>/cgroup` 의 64자리 hex 다 (Docker cgroup v1·v2, containerd·Kubernetes, Podman 경로). Docker 클라이언트는 Docker SDK 의 환경변수(`DOCKER_HOST` 등)를 따르고, 없으면 `/var/run/docker.sock` 에 붙는다. 컨테이너의 환경변수는 읽지 않는다.
- Linux 가 아니면 프로세스 그룹과 컨테이너는 비워서 보낸다.

### 명령어의 비밀값 가리기

명령어는 인자를 공백으로 이어 붙인 뒤 비밀값을 `***` 로 바꾸고 200자로 자른다. 읽을 권한이 없으면 빈 문자열을 보내고 `cmdline` 항목을 `NO_PERMISSION` 으로 보고한다.

- 가리는 키워드 (대소문자 무시): `token`, `password`·`passwd`, `pwd`, `secret`, `credential(s)`, `api_key`·`api-key`·`apikey`, `access_key`, `private_key`, 단어 앞에 오는 `key`. 이름이 키워드로 끝나고 뒤에 `=`·`:`·공백이 오면 그다음 값을 가린다 (`--token=abc`, `HF_TOKEN=abc`, `--wandb-key=abc`). `--tokenizer`, `--keyframe` 는 그대로 둔다.
- 가리지 못하는 것: `-pSECRET` 처럼 옵션에 붙여 쓴 값, `--pass`·`DB_PASS`·`--auth` 처럼 목록에 없는 이름, `Authorization: Bearer ...`. 비밀값은 인자 대신 파일이나 환경변수로 넘긴다.

### 보고 주기

![GPU 에이전트의 주기. 수집은 늘 1초, 보고는 동작 중 1초·유휴 30초, 실패하면 2·4·8…60초 뒤 재시도](docs/img/agent-cadence.svg)

- 사용률도 보는 것은 프로세스 목록을 얻지 못하는 환경에서도 동작을 놓치지 않기 위해서다. 유휴 노드에서 작업이 시작되면 다음 수집(1초 안)에 바로 보고한다.
- 보고마다 `report_interval_s` 에 다음 보고까지의 최대 간격을 적는다. 동작 중이면 `active_interval`, 아니면 (빠른 보고를 유지하는 동안에도) `idle_interval` 이다.

### 실패 처리

값을 읽지 못하면 null 을 보내고 이유를 보고의 `errors` 에 적는다 (범위 `scope`, 항목 `item`, 코드 `code`, 메시지). 코드는 `NOT_SUPPORTED`(GPU·드라이버가 주지 않는다), `NO_PERMISSION`, `NOT_FOUND`, `ERROR` 다. 예외로 GPU 메모리를 읽지 못하면 전체 메모리는 0 이고, CUDA 버전·MIG 여부·IP·실행 계정은 읽지 못해도 `errors` 에 적지 않는다.

| 범위 | 항목 | 뜻 |
|---|---|---|
| `node` | `nvml_init` | NVML 을 초기화하지 못했다 (드라이버 없음·불일치). GPU 없이 노드 정보만 보내고 다음 수집 때 다시 초기화한다 |
| `node` | `driver_version`, `device_count` | 드라이버 버전, GPU 수를 읽지 못했다 |
| `gpu:<번호>` | `device` | 그 GPU 를 읽지 못해 보고에서 빠졌다 |
| `gpu:<번호>` | `memory`, `utilization`, `temperature`, `power`, `power_limit` | 그 값이 null 이다 |
| `gpu:<번호>` | `processes_C`, `processes_G` | 연산·그래픽 프로세스 목록을 읽지 못했다 |
| `gpu:<번호>` | `process_util` | 프로세스별 SM 사용률을 읽지 못했다. 보통 `NOT_SUPPORTED` |
| `gpu:<번호>/pid:<PID>` | `process` | 수집하는 사이 프로세스가 끝났다(`ERROR`) 또는 읽을 권한이 없다(`NO_PERMISSION`) |
| `gpu:<번호>/pid:<PID>` | `cmdline` | 명령어를 읽을 권한이 없다 |
| `gpu:<번호>/pid:<PID>` | `container` | Docker 에 붙지 못했다(`NO_PERMISSION`), Docker 에 없는 컨테이너(`NOT_FOUND`), 그 밖의 조회 실패(`ERROR`). 컨테이너 ID 만 보낸다 |

- 서버는 이 목록을 노드 카드의 `수집 오류 N` 뱃지와 노드 상세의 '수집 오류·미지원 항목' 상자로 보여 주고 GPU 건강 판정에 쓴다 (3장 'GPU 상태와 뱃지').
- 컨테이너 조회 결과는 실패해도 60초 캐시하므로 `container` 항목은 실제로 조회한 보고에만 들어간다.
- 보고 실패(연결 실패, 시간 초과, 200·202·204 가 아닌 응답)는 위 그림대로 기다렸다가 그때의 최신 상태를 보낸다. 수집 자체가 예외로 끝나면 `수집 실패` 와 스택을 로그에 남기고 1초 뒤 다시 한다.

### 노드 이름과 식별자

- 보고의 `name` 은 설정의 `node_name`(기본 호스트명), `node_id` 는 설정했을 때만 들어간다. 서버는 `node_id` 가 있으면 그것을, 없으면 `name` 을 식별자로 쓴다 (3장 '노드 식별과 등록').
- `install-agent.sh` 는 처음 설치할 때 UUID 를 만들어 `/etc/runboard/agent.toml` 의 `node_id` 에 적고, 다시 실행해도 파일이 있으면 그대로 둔다. 그래서 재부팅하거나 호스트명이 바뀌어도 같은 노드다. `agent.toml` 을 지우고 다시 설치하면 새 노드로 등록되므로, 같은 노드로 이으려면 옛 `node_id` 를 다시 적는다.
- 직접 정하려면 `agent.toml` 의 `node_id`, 환경변수 `RUNBOARD_NODE_ID`, 명령줄 `--node-id` 를 쓴다. 컨테이너 에이전트에는 호스트의 `/etc/machine-id` 를 넘긴다.
- 노드 이름은 영문·숫자·`.`·`_`·`-` 로 1~64자, 식별자는 여기에 `:` 를 더해 64자 이하다. 설정을 읽을 때는 검사하지 않으므로, 틀리면 에이전트가 떠 있는 채 1초마다 `수집 실패` 를 남긴다.

### 가짜 수집기

`--fake`(또는 `collector = "fake"`)는 GPU 없이 서버와 웹을 개발할 때 쓰는 수집기다. 서버 테스트도 이 보고를 픽스처로 쓴다. 모델은 `NVIDIA A100 80GB PCIe (fake)`, 드라이버 `550.54.15`, CUDA `12.4` 다.

| GPU | 내용 | 판정 (예시 등록 정보 기준) |
|---|---|---|
| 0, 1 | 컨테이너 `taehoon_torch` 안의 DDP 학습 2프로세스. root, 라벨 `runboard.owner=taehoon`, `runboard.project=pbf-defect`, `runboard.job=seg-train` | 컨테이너 작업 하나, 소유자 taehoon (라벨) |
| 2 | 호스트 계정 `minsu` 의 Jupyter 커널. 메모리만 잡고 사용률 0% | 개인, minsu (계정명), 낮은 활동 |
| 3 | `ollama serve` (계정 `ollama`). 사용률 낮고 프로세스별 사용률 미지원 | 공용 서비스 ollama, 담당자 taehoon. 낮은 활동·수집 오류 뱃지 |
| 4 | 90초마다 40초 동안 나타나는 짧은 작업 (계정 `taehoon`) | 개인, taehoon. 세션 종료 확인용 |
| 5 | 호스트 계정 `jihye` 의 학습과 DataLoader 워커 (같은 pgid) | 개인 작업 하나에 세션 둘 |
| 6 | 컨테이너 `stoic_lovelace` 안의 root 프로세스. 라벨 없음 | 컨테이너, 소유자 미확인 |
| 7 | 프로세스 없음 | 빈 GPU |

예시 등록 정보는 사용자 `taehoon`(표시 이름 `임태훈`, 별칭 `th`)·`minsu`(`김민수`)·`jihye`, 공용 서비스 `ollama`(실행 계정 `ollama`, 담당자 `taehoon`)다 (10장 '로컬에서 돌려 보기').

- `--fake-gpus N` 은 앞에서부터 N 개만 만든다 (최대 8). `--no-churn` 은 GPU 4 의 짧은 작업을 끈다. `--fake-boot-id` 를 바꾸면 재부팅처럼 보인다.
- 노드를 여러 개 띄우려면 `--node` 만 다르게 한다. GPU UUID·부팅 ID·IP(`10.0.0.<10 + 이름 끝 숫자>`)는 노드 이름에서 정해진다. GPU 가 4개 이상이면 `gpu:3` 의 `process_util` `NOT_SUPPORTED` 가 늘 들어 있다.
- 프로세스 시작 시각이 고정된 기준 시각(2025-10-16 00:00 UTC) 근처라서 화면의 경과 시간이 1년 넘게 나온다.
- 포트 현황(`FakePortSource`)은 컨테이너 `taehoon_torch`(6006), `vllm-qwen`(8000), `triton-bench`(8001-8003 → 8000-8002, `runboard.owner=jihye`), `redis-cache`(127.0.0.1:6379), `minsu_lab`(멈춤, 8888 을 잡아 둔 채), `label-studio`(8080, `minsu`), `monitoring-grafana-1`(3000, compose `monitoring`), `dcgm-exporter`(호스트 네트워크), `stoic_lovelace`(포트 없음)와, 호스트의 sshd(22)·systemd-resolved(127.0.0.53:53)·`minsu` 의 Jupyter(8890)·dcgm-exporter(9400)·ollama(127.0.0.1:11434)다. 도는 컨테이너의 포트마다 root 가 듣는다 (docker-proxy). 노드 번호(이름 끝 숫자, 없으면 1)마다 컨테이너가 다르다: 1 은 `label-studio`·grafana 를 뺀 전부, 2 는 `vllm-qwen`·`triton-bench`·`minsu_lab`·Jupyter 대신 `label-studio`, 3 은 `triton-bench`·`redis-cache`·`minsu_lab`·Jupyter 대신 grafana 다. 노드 이름이 다르면 컨테이너 ID 가 다르다.

### Docker 소켓 중계

Docker 는 누가 컨테이너를 만들었는지 기록하지 않고, 컨테이너 안 프로세스는 대개 root 로 돈다. 그래서 GPU 노드의 Docker 소켓 앞에 중계(`runboard-agent docker-proxy`)를 두어 컨테이너를 만들 때 만든 계정을 라벨로 붙인다. 설치와 걷어내기는 `deploy/start-agent.sh` 가 한다 (9장 'GPU 노드 설치').

![Docker 소켓 중계. 사용자 소켓 → 중계 → 진짜 소켓 → dockerd](docs/img/docker-proxy.svg)

| 소켓 | 경로 | 소유·권한 | 받는 쪽 |
|---|---|---|---|
| 사용자 소켓 | `/run/docker.sock` (`/var/run/docker.sock`) | root:docker 0660 | 중계 (`runboard-docker-proxy.socket`) |
| 진짜 소켓 | `/run/runboard-docker/docker.sock` | root:root 0600, 폴더 0700 | dockerd (`docker.socket` drop-in) |

- 사용자는 `docker`·`docker compose` 를 그대로 쓰고 컨테이너 이름도 그대로다. 이름이 없는 uid 는 `uid:<n>` 으로 적는다.
- 사용자 소켓을 컨테이너에 마운트하는 것은 막지 않는다. docker 권한은 사실상 root 권한이라 작정한 우회까지 막지는 못한다. 중계의 목적은 평소 사용을 정확히 남기는 것이다.
- 중계의 `--owner-label` 은 서버의 `owner.label_owner` 와 같아야 한다 (둘 다 기본 `runboard.owner`). `runboard.launcher` 는 이름을 바꿀 수 없다.
- 중계를 멈추거나 다시 시작하면(`SIGTERM`) 새 연결을 받지 않고 2초 기다린 뒤 남은 연결을 양쪽 모두 끊는다. 오래 열린 연결(`docker attach`, `exec -it`, `logs -f`, BuildKit 빌드)과 2초 안에 끝나지 않은 요청은 오류로 끝나고 컨테이너는 계속 돈다. 10초 안에 끝나지 않으면 systemd 가 강제로 끝낸다.

### 포트 현황

서버별 포트 현황(3장 '포트 현황', 7장 '포트')을 위해 두 에이전트가 같은 것을 모은다. Docker 컨테이너가 호스트에 연 포트와 호스트가 듣는 포트다. Docker 응답 해석과 `/proc/net` 읽기는 `common/runboard_common/dockerjson.py`·`listen.py` 에 한 벌 있고 두 에이전트가 같이 쓴다.

| 항목 | 읽는 법 |
|---|---|
| 컨테이너 목록 | Docker API `GET /containers/json?all=1`. 멈춘 것도 넣는다. 이름(앞의 `/` 를 뗀다), 이미지, 상태(`State.Status`), 네트워크 방식(`HostConfig.NetworkMode`), `runboard.` 로 시작하는 라벨(16개까지), compose 프로젝트·서비스(`com.docker.compose.project`·`service` 라벨) |
| 컨테이너가 연 포트 | 도는 컨테이너는 목록의 `Ports` 중 `PublicPort` 가 있는 것 (주소, 호스트 포트, 컨테이너 포트, 프로토콜). 멈춘·재시작 중인 컨테이너는 `Ports` 가 비므로 `GET /containers/{id}/json` 의 `HostConfig.PortBindings` (다시 시작하면 묶을 포트). 주소가 비면 `0.0.0.0`, 호스트 포트가 비었거나(Docker 가 고른다) 범위면 뺀다. Dockerfile 의 `EXPOSE` 만 있고 호스트 포트가 없는 것은 넣지 않는다 |
| 호스트가 듣는 포트 | `/proc/net/tcp`·`tcp6` 의 LISTEN(`0A`) 소켓, `/proc/net/udp`·`udp6` 의 상대가 없는(`07`, 상대 포트 0) 소켓 (`ss -tuln` 과 같다). 주소·포트·프로토콜·uid 와 그 uid 의 계정 이름. 같은 (주소, 포트, 프로토콜)은 한 번 |
| 듣는 프로세스 | root 로 도는 에이전트(스토리지)만. 소켓 inode 를 `/proc/<pid>/fd` 에서 찾아 PID, 이름(`/proc/<pid>/comm`. 인자는 없다), 그 프로세스의 컨테이너(cgroup 의 64자 ID) |

- 환경변수·명령줄(`Config.Env`·`Cmd`)은 비밀값이 들 수 있어 보고에 싣지 않는다. 라벨도 `runboard.` 로 시작하는 것만 싣는다. 서버의 `owner.label_owner` 를 `runboard.` 로 시작하지 않는 이름으로 바꾸면 포트 표에서 소유자 라벨이 보이지 않는다.
- `/proc/net` 은 에이전트의 네트워크 네임스페이스(호스트)만 보인다. 브리지 네트워크 컨테이너 안에서 듣는 포트는 보이지 않고, Docker 가 연 호스트 포트(`docker-proxy`)와 호스트 네트워크 컨테이너(`--network host`)의 포트는 보인다. userland proxy 를 끈 Docker 는 `docker-proxy` 가 없어 듣는 포트에 나오지 않지만 컨테이너 목록으로 보인다. 자기 IP 를 갖는 네트워크(macvlan·ipvlan)의 컨테이너는 호스트 포트를 쓰지 않으므로 나오지 않는다.
- IPv4 대응 IPv6 주소는 Python 판본과 상관없이 `::ffff:127.0.0.1` 처럼 적는다.
- `/proc/net/tcp` 나 `udp` 를 읽지 못하면 `node` `ports` `ERROR` 를 남긴다. `tcp6`·`udp6` 은 IPv6 를 끈 커널에 없으므로 오류가 아니다.
- 보고 한도: 컨테이너 256개, 컨테이너마다 포트 256·라벨 16개, 보고 한 건의 포트 합(컨테이너 포트 + 듣는 포트) 2048개. 컨테이너 포트를 먼저 채우고 남는 만큼 듣는 포트를 싣는다. 넘으면 자르고 알린다 (스토리지는 `limit`, GPU 는 `ports` 항목의 `NOT_SUPPORTED`). 서버는 이 상한을 넘는 보고를 422 로 거절한다.

GPU 에이전트 (`agent_gpu/runboard_agent/collector/ports.py`·`containers.py`):

- 따로 도는 스레드가 `ports_interval`(30초)마다 읽는다. 보고 루프는 1초마다 수집하지만 포트는 보고마다 싣지 않는다. 아직 보내지 않은 새 스냅숏이 있으면 다음에 보내는 보고 하나에 `containers`·`listen_ports` 로 싣고, 그 보고를 보내는 데 성공하면 보낸 것으로 친다. 실패하면 다음 보고에 다시 싣는다. 그 밖의 보고는 두 필드가 null(이번 보고에서 읽지 않음)이다.
- 컨테이너는 이미 쓰는 `docker` 패키지의 저수준 API 로 읽고, 멈춘 컨테이너만 상세를 더 읽는다. Docker 소켓 중계를 지나도 조회는 그대로 통한다. 소켓(`/var/run/docker.sock`)도 `DOCKER_HOST` 도 없으면 Docker 가 없는 노드로 보고 듣는 포트만 보낸다 (`containers` null, 오류 없음). 붙지 못하거나 실패하면 `containers` 는 null 이고 `node` `docker` `ERROR`(권한이면 `NO_PERMISSION`)를 남긴다. 컨테이너 목록의 JSON 이 1 MiB 를 넘으면 그 뒤 컨테이너는 라벨을 빼고, 1.25 MiB 를 넘으면 그 뒤를 뺀다.
- 에이전트는 비root(`runboard` 계정)라 다른 계정의 `/proc/<pid>/fd` 를 읽지 못한다. 듣는 포트는 계정까지만 보내고, 호스트 네트워크 컨테이너의 포트도 어느 컨테이너인지 모른다.
- 포트 현황의 오류는 모두 항목이 `docker`·`ports` 다. 서버는 이것을 GPU 의 수집 오류(뱃지·건강)에 넣지 않고 포트 현황에 따로 보인다.
- `--once` 는 먼저 한 번 읽고 그 보고에 싣는다. `ports = false` 면 읽지 않는다.

스토리지 에이전트는 컨테이너를 상태·자원과 함께 보고마다 싣고(아래 '컨테이너'), 듣는 포트는 `ports` 워커가 `ports_interval` 마다 읽은 가장 최근 것을 보고마다 싣는다.

### 스토리지 에이전트

스토리지 에이전트(`runboard-storage-agent run`)는 스토리지 노드에서 systemd 서비스 `runboard-storage-agent` 로 돈다. 계정은 root 다. smartctl 이 디스크에 명령을 보내고(`CAP_SYS_RAWIO`·`CAP_SYS_ADMIN`) du 가 모든 디렉터리를 읽어야(`CAP_DAC_READ_SEARCH`) 하기 때문이다. 유닛은 `ProtectSystem=strict`·`ProtectHome=read-only`·`PrivateTmp` 로 파일시스템 쓰기를 막고 `NoNewPrivileges` 등을 건다. 의존 패키지는 `runboard-common`·httpx·psutil(Python 3.10 은 tomli 도)뿐이고 GPU 에이전트(`runboard_agent`)를 가져다 쓰지 않는다. 설치는 9장 '스토리지 노드 설치', 설정 키는 4장 '스토리지 에이전트 설정', 명령줄 옵션은 8장 'runboard-storage-agent' 에 있다.

#### 스토리지 수집 항목

| 범위 | 항목 | 출처 |
|---|---|---|
| 노드 | 이름(`name`), 식별자(`node_id`) | 설정. 이름의 기본값은 짧은 호스트명 (첫 `.` 앞) |
| 노드 | IP, 부팅 ID | GPU 에이전트와 같은 방식 (`10.255.255.255` 로 가는 경로의 출발 주소, `/proc/sys/kernel/random/boot_id`) |
| 노드 | OS, 커널, 가동 시간, 1분 부하 | `/etc/os-release` 의 `PRETTY_NAME`, `/proc/sys/kernel/osrelease`, `/proc/uptime`, `/proc/loadavg` |
| 노드 | CPU 사용률, RAM | psutil |
| 볼륨 | 마운트 위치, 장치, 종류, 전체·사용·남은 바이트, inode 전체·사용, 읽기 전용 | `/proc/self/mountinfo`, statvfs |
| 디스크 | 이름, 모델, 시리얼(NVMe 만), 크기, 회전 여부(HDD·SSD) | `/sys/block/<디스크>`. 모델·시리얼은 SMART 값이 있으면 그것 |
| 디스크 | 읽기·쓰기 바이트/초와 IOPS, 바쁜 비율 | `/proc/diskstats` |
| 디스크 | SMART 판정, 온도, 사용 시간, 재할당 섹터(ATA 5)·보류 섹터(ATA 197)·NVMe 미디어 오류 | smartctl. 온도는 SMART 에 없으면 sysfs hwmon |
| 어레이 (md) | 이름, RAID 수준, 상태, 정상 여부, 크기, 구성 장치, 고장 장치, 진행 작업과 진행률 | `/sys/block/md*/md` |
| 어레이 (ZFS) | 풀 이름, 구성 형태, health, 정상 여부, 쓸 수 있는 크기·사용량, 구성 장치, 고장 장치, scrub·resilver 진행률 | `zpool list`, `zfs list`, `zpool status` |
| NIC | 이름, 링크 속도, 연결 여부, 수신·송신 바이트/초 | `/sys/class/net/<이름>` |
| 디렉터리 | 경로, 사용량, 잰 시각, 오류 | du (설정한 경로만) |
| 컨테이너 | 이름, ID, 이미지, 상태, 건강 검사, 만든·시작·끝난 시각, 종료 코드, 메모리 부족 종료, 재시작 횟수·정책, 네트워크, compose 프로젝트·서비스, `runboard.` 라벨, 호스트 포트, 마운트 | Docker API (아래 '컨테이너') |
| 컨테이너 | CPU 사용률, 메모리 사용·한도, 디스크 읽기·쓰기 속도 | cgroup v2 (`cpu.stat`·`memory.current`·`memory.stat`·`memory.max`·`io.stat`) |
| Docker | 버전, API 버전, 이미지·컨테이너 쓰기 층·볼륨·빌드 캐시가 쓴 용량 | `GET /version`, `GET /system/df` |
| 포트 | 호스트가 듣는 포트, 듣는 프로세스와 그 컨테이너 | `/proc/net`, `/proc/<pid>/fd` (위 '포트 현황') |

- 속도는 직전 수집과의 차이를 그 사이 시간으로 나눈 값이다. 첫 수집과 카운터가 줄어든 때(장치 재연결)는 null 이다. 디스크 섹터는 장치의 블록 크기와 상관없이 512 바이트로 센다. 바쁜 비율은 장치가 I/O 를 처리한 시간(`io_ticks`)의 비율이고 100% 에서 자른다.
- 볼륨의 사용은 `f_blocks − f_bfree`, 남은 것은 일반 계정이 쓸 수 있는 양(`f_bavail`, df 의 Avail)이다. inode 는 파일시스템이 알려 줄 때(`f_files` > 0)만 보낸다. ZFS 볼륨의 장치는 데이터셋 이름(`tank/data`)이다. 마운트 위치의 8진 이스케이프(`\040` 등)는 풀어서 보낸다.
- SATA 디스크의 sysfs 모델명은 16자로 잘려 있고 시리얼이 없다. SMART 를 읽으면 SMART 의 모델명·시리얼이 sysfs 값을 덮는다.
- NIC 의 링크 속도가 0 이하이거나 읽히지 않으면(링크가 내려가 있으면) null 이다. 연결 여부는 `operstate` 로 보고, 그것이 `unknown` 이면 `carrier` 로 본다.

#### 빼는 것과 읽기 전용

| 대상 | 보내는 것 | 빼는 것 |
|---|---|---|
| 볼륨 | 종류가 `ext2`·`ext3`·`ext4`·`xfs`·`btrfs`·`zfs`·`f2fs`·`jfs`·`reiserfs`·`bcachefs`·`fuseblk`·`exfat` 인 로컬 파일시스템 | 그 밖의 종류(nfs·cifs·`fuse.*` 같은 네트워크 파일시스템, tmpfs·overlay·vfat 등), `/boot/efi` 와 그 아래, `/snap/`·`/var/snap/`·`/run/`·`/var/lib/docker/`·`/var/lib/containerd/`·`/var/lib/kubelet/` 아래, `exclude_mounts` 에 맞는 곳, ZFS 스냅숏(`.zfs/snapshot`), 앞서 나온 장치(major:minor)를 다시 마운트한 것 |
| 디스크 | `sd*`·`hd*`·`vd*`·`xvd*`·`nvme<N>n<M>`·`mmcblk<N>` | 파티션, md·dm·loop 장치, NVMe 경로 장치(`nvme0c0n1`), `mmcblk0boot0`, 크기가 0 인 장치(빈 카드 리더) |
| NIC | `/sys/class/net/<이름>/device` 가 있는 물리 인터페이스 (bond·team 의 구성원 포함) | bond·team 묶음, 브리지, VLAN, `lo`, veth, docker |

- 네트워크 파일시스템은 다른 노드의 용량이고, 응답 없는 마운트의 statvfs 는 끝나지 않는다. `fuseblk`(ntfs-3g 등)는 statfs 를 사용자 공간 데몬이 답하므로 도우미 스레드에서 부르고 5초만 기다린다. 넘으면 그 볼륨을 빼고 `volume:<마운트>` `statvfs` `ERROR` `응답 없음` 을 적으며, 그 호출이 끝날 때까지 그 마운트에는 새 스레드를 띄우지 않는다.
- 같은 장치는 처음 나온 마운트만 보낸다. bind 마운트와 `PrivateTmp` 의 `/tmp` 가 이렇게 빠진다. `exclude_mounts` 는 대소문자를 가리는 fnmatch glob 이고 `*` 가 `/` 도 넘는다 (`/tank*` 는 `/tank/data` 도 뺀다).
- bond·team 묶음의 트래픽은 구성원의 합이라 둘 다 넣으면 두 번 센다. 그래서 구성원만 넣는다.
- 읽기 전용은 파일시스템 자체의 옵션으로만 판정한다: mountinfo 의 super options 첫 값이 `ro` 다. 마운트별 옵션과 statvfs 의 플래그는 보지 않는다. systemd 유닛의 `ProtectSystem=strict` 아래에서는 모든 마운트가 마운트별로는 읽기 전용으로 보이기 때문이다. 같은 까닭으로 `psutil.disk_partitions` 를 쓰지 않고 mountinfo 를 직접 읽는다.

#### 워커와 외부 명령

보고 루프는 `/proc`·`/sys` 와 로컬 파일시스템의 statvfs 만 읽고 외부 명령과 Docker 를 기다리지 않는다. 외부 명령과 Docker API 요청은 데몬 워커 스레드에서만 돌고, 루프는 워커마다 가장 최근 결과를 쓴다.

| 워커 | 명령 | 주기 | 시간 제한 |
|---|---|---|---|
| `smart` | `smartctl --version`, 디스크마다 `smartctl -j -i -H -A -n standby <장치>` (한 번에 하나) | `smart_interval`(1800초)마다 한 바퀴. 바퀴가 시작한 때부터 잰다 | 명령마다 30초 |
| `zpool` | `zpool list -Hp -o name,health`, `zfs list -Hp -o name,used,avail -d 0`, `zpool status` | `interval`(10초)마다 | 명령마다 15초 |
| `du` | 경로마다 `nice -n19 ionice -c3 du -sx -B1 -- <경로>` (한 번에 하나) | 한 바퀴가 끝나고 `dir_usage_interval`(21600초) 뒤. `dir_usage_paths` 가 비면 돌지 않는다 | 경로마다 1800초 |
| `docker` | Docker API `GET /version`, `GET /containers/json?all=1`, 컨테이너마다 `GET /containers/{id}/json` (명령이 아니라 소켓 요청) | `containers_interval`(30초)마다. `containers = false` 면 없다 | 요청마다 10초, 한 바퀴 60초 |
| `docker-df` | `GET /system/df` | 한 바퀴가 끝나고 `docker_df_interval`(3600초) 뒤 | 120초 |
| `ports` | `/proc/net` 과 `/proc/<pid>/fd` 읽기 (위 '포트 현황') | `ports_interval`(30초)마다. `ports = false` 면 없다 | 없다 |

- 워커는 에이전트가 시작하자마자 첫 바퀴를 돈다. 그 결과가 나오기 전의 보고에는 디스크의 SMART 값·온도와 ZFS 풀이 없고 디렉터리 사용량은 null 이다.
- 명령은 `LC_ALL=C` 로 돌려 출력이 번역되지 않게 하고, PATH 에 `/usr/local/sbin`·`/usr/sbin`·`/sbin` 을 더한다.
- 시간 제한을 넘긴 명령은 죽이고 5초 더 기다린다. 그래도 끝나지 않으면(끊을 수 없는 디스크 I/O 에 걸린 D 상태) 그 프로세스가 끝날 때까지 그 워커는 새 명령을 띄우지 않는다. 같은 장치에 매달린 프로세스가 쌓이지 않게 하려는 것이다.
- smart·zpool 워커의 명령 하나가 시간 제한의 3배(smartctl 90초, zpool 45초)를 넘게 돌고 있으면 루프는 지난 값을 그대로 보내고 `node` `smart`(또는 `zpool`) `ERROR` `응답 없음` 을 붙인다. du 는 3배(5400초)를 넘으면 그 경로의 `error` 를 `응답 없음` 으로 보낸다.
- 워커의 예외는 `<워커> 워커 실패` 와 스택을 로그에 남기고 다음 주기에 다시 돈다.
- `--once` 는 워커를 띄우지 않고 SMART·zpool·Docker 목록·듣는 포트를 한 바퀴씩 먼저 돈 뒤 한 번 보고한다. du 와 Docker 디스크 사용량은 돌지 않는다.

#### SMART

- SATA·SAS 는 `/dev/sdX` 에, NVMe 는 컨트롤러 `/dev/nvmeX` 에 한 번 묻고 그 이름공간(`nvmeXnY`)들에 같은 값을 쓴다. 가상 디스크(`vd*`·`xvd*`)와 `mmcblk*` 은 묻지 않고 오류도 남기지 않는다.
- `-n standby` 는 잠든(스핀다운) 디스크를 깨우지 않는다. 잠든 디스크는 지난 값을 그대로 두고 오류도 없다. hwmon 온도도 읽지 않는다 (`drivetemp` 는 디스크에 명령을 보낸다).
- smartctl 의 종료 코드는 비트마스크다. 고장 판정·기준 이하 속성·오류 기록 비트(3~7)가 서 있어도 JSON 은 온전하므로 종료 코드와 상관없이 JSON 을 읽는다.
- 읽는 값: `smart_status.passed`(SMART 판정 `passed`·`failed`), `temperature.current`, `power_on_time.hours`, ATA 속성 5·197 의 raw 값, NVMe `media_errors`, 모델명·시리얼.
- `smart_status` 가 없으면 `disk:<이름>` `smart` 에 smartctl 의 첫 메시지를 적는다. 코드는 메시지에 `Permission denied` 가 있으면 `NO_PERMISSION`, SMART 를 지원하지 않으면(`smart_support.available` 이 false, `Unknown USB bridge`, megaraid, `Unsupported`) `NOT_SUPPORTED`, 나머지는 `ERROR` 다. 시간 초과는 `ERROR` `시간 초과` 이고 지난 값은 그대로 둔다.
- smartctl 이 없거나 7.0 보다 오래돼 JSON 출력(`-j`)이 없으면 디스크마다 적지 않고 `node` `smart` `NOT_SUPPORTED` 하나만 적는다 (`smartctl 이 없다`, `smartctl 6.6 은 JSON 출력이 없다. 7.0 이상이 필요하다`).
- `smart = false` 면 smartctl 을 돌리지 않고 SMART 오류도 없다. 온도는 그때도 hwmon 에서 읽는다.
- SMART 에 온도가 없으면 sysfs hwmon 온도를 쓴다 (NVMe 는 컨트롤러의 hwmon, SATA 는 `drivetemp` 모듈이 있을 때).
- 디스크 하나를 읽을 때마다 결과를 바꿔 끼우므로 바퀴가 도는 동안에도 끝난 디스크의 값이 보인다. 주기 1800초는 smartd 와 같다. 더 자주 읽으면 쉬는 디스크가 잠들지 못한다.

#### md 와 ZFS

md 는 `/sys/block/mdX/md` 를 읽는다 (`/proc/mdstat` 은 읽지 않는다).

| 값 | 읽는 법 |
|---|---|
| RAID 수준 | `md/level`. Intel IMSM·DDF 컨테이너(`container`)는 배열이 아니라서 뺀다 |
| 구성 장치, 고장 장치 | `md/dev-*` 의 이름(`sdb1` 등). 그중 `state` 에 `faulty` 가 있는 것이 고장이다. 예비 장치는 고장이 아니다 |
| 상태 | `md/degraded` 가 0 보다 크면 `degraded`, 아니면 `md/array_state` (`clean`, `active` …) |
| 정상 여부 | `degraded` 가 0 이고 고장 장치가 없고 `array_state` 가 `inactive`·`suspended`·`clear`·`broken` 이 아니다. raid0·linear 는 `degraded` 파일이 없어 0 으로 본다 |
| 크기 | `/sys/block/mdX/size` × 512 |
| 진행 작업 | `md/sync_action` 의 `resync`·`recover`(→ `recovery`)·`check`·`repair`·`reshape`. `idle`·`frozen` 은 없음이다. 진행률은 `md/sync_completed` 의 `끝낸 섹터 / 전체` 다 |

ZFS 는 zpool 워커가 읽는다.

| 값 | 읽는 법 |
|---|---|
| 풀 목록과 상태 | `zpool list -Hp -o name,health`. 상태는 health 그대로다 (`ONLINE`, `DEGRADED` …) |
| 크기·사용량 | `zfs list -Hp -o name,used,avail -d 0` 의 풀 루트 데이터셋. 사용 = used, 크기 = used + avail (쓸 수 있는 용량). `zpool list` 의 size·alloc 은 raidz 패리티까지 센 원시 용량이라 쓰지 않는다 |
| 구성 장치, 고장 장치 | `zpool status` 의 맨 끝(leaf) vdev 이름. 상태가 `ONLINE` 이 아닌 것이 고장이다. 예비(spares)는 넣지 않는다 |
| RAID 수준 | 최상위 데이터 vdev 의 종류(`mirror`, `raidz1`~`raidz3`, `draid<N>`. 뒤의 `-N` 을 뗀다)가 모두 같으면 그것, 디스크를 바로 붙였으면 `stripe`, 섞여 있으면 `mixed` |
| 정상 여부 | health 가 `ONLINE` 이고 고장 장치가 없다 |
| 진행 작업 | `scan:` 줄이 `in progress` 인 `scrub`·`resilver` 와 그 `NN.NN% done` |

- zpool 이 없거나 출력이 `no pools available`·`modules are not loaded` 면 풀이 없는 것으로 보고 오류를 남기지 않는다.
- 명령이 실패하면 지난 값을 그대로 두고 `node` `zpool` `ERROR` `<명령>: <사유>` 를 적는다.

#### 디렉터리 사용량

`dir_usage_paths` 에 적은 디렉터리만 du 로 잰다. 큰 디렉터리는 한 번에 수십 분 걸리므로 긴 주기를 따로 두고 잰 시각(`measured_ts`)을 같이 보낸다.

- 경로는 절대 경로다. glob 은 실제 디렉터리로만 펼친다 (심볼릭 링크·파일은 뺀다). glob 이 아닌 경로를 설정 순서대로 먼저 넣고, 남은 자리를 glob 마다 정렬한 결과로 채워 200개까지 잰다. 다 넣지 못한 glob 은 `node` `limit` `NOT_SUPPORTED` `<패턴>: N개 중 M개만 잰다` 로, 256자를 넘는 경로는 `경로가 256자를 넘어 재지 않는다: …` 로 알린다.
- glob 이 아닌 경로가 디렉터리가 아니면 du 를 돌리지 않고 `error` 에 `없는 경로다`·`디렉터리가 아니다`·`심볼릭 링크라 재지 않는다` 를 적는다.
- 사용량은 du 출력 마지막 줄의 첫 숫자다. 종료 코드가 1(일부 항목을 못 읽었거나 도중에 사라졌다)이어도 값은 쓰고 stderr 첫 줄을 `error` 에 적는다. 숫자가 없으면 사용량은 null 이다. 1800초를 넘기면 `시간 초과` 다.
- `-x` 라 다른 파일시스템으로 넘어가지 않는다. `ionice -c3` 는 우선순위를 따르는 I/O 스케줄러(bfq 등)에서만 효과가 있다 (NVMe 기본 `none` 에서는 없다).
- 다시 잴 때까지 지난 바퀴의 값을 그대로 보낸다. 첫 바퀴에서 아직 재지 않은 경로는 사용량이 null 이다.
- du 의 문제는 그 디렉터리의 `error` 에만 적고 보고의 `errors` 에는 넣지 않는다 (노드 건강을 올리지 않는다). 경로를 뺀 것만 `errors` 의 `node` `limit` 이다.

#### 컨테이너

`containers = true`(기본)면 Docker 소켓(`docker_socket`, 기본 `/var/run/docker.sock`)에 httpx 로 붙어 컨테이너 전부(멈춘 것 포함)를 읽는다 (`agent_storage/runboard_storage_agent/collector/containers.py`). 이름·이미지·상태·포트·라벨은 위 '포트 현황' 과 같고, 스토리지 노드는 여기에 상태와 자원을 더 보낸다.

| 값 | 읽는 법 |
|---|---|
| 건강 검사 | `State.Health.Status` (`starting`·`healthy`·`unhealthy`). 검사가 없으면 null |
| 시각 | 만든 시각(목록의 `Created`), `State.StartedAt`·`FinishedAt` (`0001-01-01` 은 null) |
| 종료 코드, 메모리 부족 종료 | `State.ExitCode`(끝난 적이 있고 지금 돌지 않을 때만), `State.OOMKilled` |
| 재시작 | `RestartCount`(재시작 정책으로 다시 띄운 횟수), `HostConfig.RestartPolicy.Name` |
| 마운트 | 목록의 `Mounts`: 종류, 호스트 경로(볼륨은 `/var/lib/docker/volumes/<이름>/_data`), 컨테이너 안 경로, 볼륨 이름, 읽기 전용. 32개까지이고 경로가 256자를 넘는 것은 뺀다 |
| CPU | `cpu.stat` 의 `usage_usec` 차이. 코어 하나를 100% 로 본다 (`docker stats` 와 같다) |
| 메모리 | `memory.current` 에서 `memory.stat` 의 `inactive_file` 을 뺀 값 (`docker stats` 와 같다). 한도는 `memory.max` 이고 `max` 면 null |
| 디스크 | `io.stat` 의 장치별 `rbytes`·`wbytes` 합의 차이 |

- cgroup 디렉터리는 systemd 드라이버(`/sys/fs/cgroup/system.slice/docker-<ID>.scope`), cgroupfs 드라이버(`/sys/fs/cgroup/docker/<ID>`) 순으로 보고, 없으면 주 프로세스의 `/proc/<pid>/cgroup` 경로에서 ID 가 든 마디까지 쓴다. cgroup v1 은 읽지 않는다 (자원이 null).
- 목록은 `docker` 워커가 30초마다 읽고, 자원은 보고 루프가 보고마다(10초) cgroup 파일을 읽어 직전 보고와의 차이로 낸다. 첫 보고와 카운터가 줄어든 때(컨테이너를 다시 띄웠다)는 null 이다. 도는(`running`·`paused`) 컨테이너만 자원이 있다.
- Docker 디스크 사용량은 볼륨마다 크기를 재느라 느리므로 `docker-df` 워커가 따로 잰다. 이미지는 `LayersSize`(겹치는 층은 한 번), 쓰기 층은 `SizeRw` 합, 볼륨은 크기를 아는 것(`UsageData.Size` 0 이상)의 합, 빌드 캐시는 공유하지 않는 것의 합이다. 실패하면 지난 값을 두고 `node` `docker_df` `ERROR` 를 남긴다.
- Docker 소켓이 없으면 Docker 가 없는 서버로 보고 `containers`·`docker` 를 null 로 보낸다 (오류 없음). 한 번 있던 소켓이 없어지면(데몬이 멈췄다) `node` `docker` `ERROR` `Docker 소켓이 없어졌다` 다.
- 소켓에 붙지 못하거나(권한이면 `NO_PERMISSION`), 요청 하나가 10초 안에 끝나지 않거나, 한 바퀴가 60초를 넘으면 그 바퀴를 버리고 `containers` 를 null 로, `node` `docker` 오류를 보낸다. 지난 목록을 그대로 보내지 않는다. 멈춘 데몬의 컨테이너가 도는 것으로 보이지 않게 하려는 것이다. 서버는 이때 감시 대상을 모두 확인하지 못한 것으로 본다 (3장 '건강과 뱃지').
- 첫 바퀴가 끝나기 전의 보고는 `containers` 가 null 이다. 목록과 상세 사이에 지워진 컨테이너(404)는 뺀다. 상세만 실패한 컨테이너는 목록의 값(이름·이미지·상태·포트)으로 보내고 오류를 하나 남긴다.
- 컨테이너 목록의 JSON 이 1 MiB 를 넘으면 그 뒤 컨테이너는 마운트·라벨을 빼고, 1.25 MiB 를 넘으면 그 뒤 컨테이너를 뺀다 (보고 본문 상한 2 MiB). `limit` 으로 알린다.

#### 보고와 실패 처리

- `interval`(10초)마다 수집하고 보고한다. GPU 에이전트 같은 동작 중·유휴 구분은 없고, 보고의 `report_interval_s` 는 `interval` 이다. 보고는 늘 노드 전체 상태 한 건(`StorageReport`)이다.
- 보고 실패(연결 실패, 시간 초과, 200·202·204 가 아닌 응답)는 GPU 에이전트처럼 2·4·8·16·32초, 그 뒤 60초를 기다린다. 기다리는 동안에도 주기마다 수집하고 보내지 않는다. 기다림이 끝난 뒤의 첫 주기에 그때의 최신 상태를 보낸다. 실패한 보고는 다시 보내지 않는다.
- 로그는 첫 실패와 10회마다 `보고 실패 (N회, 다음 재시도 Ns 후): …` 이고, 401·403 이면 사유가 `인증 실패 HTTP 401: 토큰을 확인하라` 다. 다시 붙으면 `서버 연결 복구 (실패 N회 후)` 를 남긴다.
- 수집 자체가 예외로 끝나면 `수집 실패` 와 스택을 로그에 남기고 `interval` 뒤 다시 한다.

값을 읽지 못하면 null 을 보내고 이유를 `errors` 에 적는다. 범위는 `node`·`volume:<마운트>`·`disk:<이름>`·`array:<이름>`·`net:<이름>`·`container:<이름>`, 코드는 `ERROR`·`NO_PERMISSION`·`NOT_SUPPORTED` 다.

| 범위 | 항목 | 뜻 |
|---|---|---|
| `node` | `mountinfo`, `diskstats` | `/proc/self/mountinfo` 나 `/proc/diskstats` 를 읽지 못했다. 볼륨이나 디스크 속도가 없다 |
| `node` | `smart` | smartctl 이 없거나 7.0 보다 오래됐다(`NOT_SUPPORTED`), smartctl 이 응답하지 않는다(`ERROR` `응답 없음`) |
| `node` | `zpool` | zpool·zfs 명령이 실패했거나 응답하지 않는다 |
| `node` | `limit` | 보고 한도 때문에 항목을 빼거나 잘랐다 (`NOT_SUPPORTED`) |
| `node` | `docker` | Docker 에 붙지 못했거나 응답이 없다, 소켓이 없어졌다 (`ERROR`, `NO_PERMISSION`). `containers` 는 null |
| `node` | `docker_df` | Docker 디스크 사용량을 재지 못했다 (지난 값을 둔다) |
| `node` | `ports` | `/proc/net/tcp`·`udp` 를 읽지 못했다 |
| `volume:<마운트>` | `statvfs` | 용량을 읽지 못해 그 볼륨이 빠졌다 (`NO_PERMISSION`, `ERROR`) |
| `disk:<이름>` | `smart` | 그 디스크의 SMART 를 읽지 못했다 (위 'SMART') |
| 항목의 범위 | `validation` | 항목 하나가 보고 형식에 맞지 않아 그 항목만 뺐다 (`ERROR`) |

보고 한도 (`common/runboard_common/storage.py` 의 스키마):

- 문자열은 스키마 길이로 자른다: 모델·시리얼 128자, 상태·RAID 수준·진행 작업·파일시스템 종류 32자, 이름 64자, 오류 문구 200자.
- 마운트 위치·장치·디렉터리 경로가 256자를 넘는 항목은 뺀다 (자르면 다른 경로가 된다).
- 목록은 볼륨 512, 디스크 256, 어레이 64, NIC 64, 디렉터리 256, 컨테이너 256, 오류 256개까지, 어레이의 장치 목록은 128개까지, 포트는 합쳐서 2048개까지 보낸다. 넘치면 자르고 `node` `limit` 을 남긴다. 서버는 이 상한을 넘는 보고를 422 로 거절한다.
- 서버는 `NOT_SUPPORTED` 로 노드 건강을 올리지 않는다 (3장 '스토리지 노드').

#### 스토리지 노드의 이름과 식별자

- 보고의 `name` 은 설정의 `node_name`(기본 짧은 호스트명), `node_id` 는 설정했을 때만 들어간다. 서버는 `node_id` 가 있으면 그것을, 없으면 `name` 을 식별자로 쓴다.
- `start-storage-agent.sh` 는 처음 설치할 때 UUID 를 만들어 `/etc/runboard/storage-agent.toml`(root 0600)의 `node_id` 에 적고, 다시 실행해도 파일이 있으면 그대로 둔다. GPU 에이전트의 `agent.toml` 과 따로라 한 머신에 두 에이전트를 깔면 식별자가 다르다.
- 이름과 식별자의 형식은 GPU 와 같다 (영문·숫자·`.`·`_`·`-` 1~64자, 식별자는 `:` 를 더해 64자 이하). GPU 에이전트와 달리 시작할 때 검사하므로 틀리면 `설정 오류` 를 남기고 종료 코드 2 로 끝난다.

#### 스토리지 가짜 수집기

`--fake`(또는 `collector = "fake"`)는 스토리지 서버 없이 서버와 웹을 개발할 때 쓰는 수집기다. 같은 노드 이름·시각이면 같은 보고가 나온다. OS 는 `Ubuntu 22.04.4 LTS`, 커널 `5.15.0-122-generic`, RAM 64 GiB 다. 서버 테스트는 이 수집기를 쓰지 않고 `server/tests/conftest.py` 의 `storage_report` 픽스처로 보고를 만든다.

| 항목 | 내용 |
|---|---|
| 볼륨 | `/` (ext4, `/dev/nvme0n1p2`), `/boot` (ext4), `/srv/archive` (xfs, `/dev/md0`, 약 92% 사용) |
| ZFS | 풀 `tank` (raidz2: sde·sdf·sdg). 데이터셋 `tank`·`tank/data`·`tank/backup` 이 `/tank`·`/tank/data`·`/tank/backup` 에 마운트돼 있다 |
| md | `md0` raid6 (sda1·sdb1·sdc1·sdd1) |
| 디스크 | `nvme0n1` (시스템 SSD) 과 HDD `sda`~`sdg`. 모두 SMART 통과 |
| NIC | `eno1` (1 Gbps), `enp65s0f0` (10 Gbps) |
| 디렉터리 | `/srv/archive/projects`, `/tank/data/datasets`, `/tank/backup/daily` (6시간마다 잰 값) |
| 컨테이너 | `minio`·`nextcloud-app`·`nextcloud-db`(127.0.0.1:5432 에만)·`ftp`(21, 21000-21010 범위)·`node-exporter`(호스트 네트워크)가 돌고, `restic-backup`(매일 03:00 UTC 부터 40분, `runboard.launcher=jihye`)·`syncthing`(멈춤, 포트를 잡아 둔 채, `minsu`)이 멈춰 있다. Docker 27.3.1 |
| 듣는 포트 | sshd·rpcbind·smbd·nfsd(프로세스 없음)·systemd-resolved, 도는 컨테이너의 포트마다 docker-proxy, `node-exporter` 의 9100(그 컨테이너의 프로세스) |

- 서버 판정은 `/srv/archive` 때문에 `용량 주의` 뱃지와 주의다. 사용량은 시간에 따라 천천히 늘었다가 주기마다 되돌아가고, 속도·온도·CPU 는 부드럽게 오르내린다.
- `--fake-degraded`(또는 `[fake]` 의 `degraded = true`)는 md0 의 sdc1 을 고장으로 빼 `degraded` 로 만들고, sdc 의 SMART 를 `failed`(재할당 184·보류 24 섹터)로 한다. 서버 판정은 `어레이 이상`·`디스크 고장`·`디스크 주의` 가 더해지고 위험이다. `nextcloud-app` 은 메모리 부족으로 2분마다 죽고 다시 뜬다 (`restarting`, 종료 코드 137). `재시작 반복`·`메모리 부족 종료` 가 붙고, 감시 대상으로 켜면 `컨테이너 중지` 도 붙는다.
- 노드를 여러 개 띄우려면 `--node` 만 다르게 한다 (`nas01`, `nas02` …). 부팅 ID·IP(`10.0.1.<10 + 이름 끝 숫자>`)·시리얼이 이름에서 정해지고, 이름 끝 숫자에 따라 파형과 사용량이 어긋난다.

## 3. 서버 동작

서버(`runboard-server`)는 프로세스 하나, uvicorn 워커 하나로 돈다. GPU 노드·GPU 의 최신 상태와 열린 작업·세션, 스토리지 노드의 마지막 보고는 메모리에 있고, 보고 처리와 조회는 락 하나로 차례로 처리한다 (GPU 엔진과 스토리지 엔진이 같은 락을 쓴다). 상태를 메모리에 들고 판정하므로 같은 DB 로 서버를 둘 띄우지 않는다. 백그라운드 작업은 10초마다 도는 tick 하나이고 GPU 다음에 스토리지 순으로 돈다. 한쪽이 실패해도(`tick 실패`, `스토리지 tick 실패`) 다른 쪽은 돈다 (1장 그림). 로그인 제한 기록과 열린 터미널 목록도 이 프로세스의 메모리에 있다.

### 보고 수신

GPU 에이전트는 `POST /api/v1/report` 로 노드의 최신 상태 전체를 보낸다 (본문 형식은 6장 '보고'). 서버는 보고 하나를 이 순서로 처리한다. 스토리지 에이전트의 보고는 아래 '스토리지 노드' 에 있다.

1. 본문을 `NodeReport` 스키마로 검증한다. 틀리면 토큰을 보기 전에 422 로 거절한다.
2. `Authorization: Bearer <토큰>` 을 확인한다. 맞지 않으면 401 `invalid node token` 이고 서버 로그에 `인증 실패: node=<호스트명>` 이 남는다.
3. 숫자 값에 NaN·Infinity 가 있으면 422 `숫자 값에 NaN·Infinity 는 쓸 수 없다` 로 거절한다.
4. 시계 오차를 보고 이 보고의 기준 시각을 정한다.
5. 식별자로 노드를 찾는다. 처음 보는 노드면 순번과 화면 이름을 붙인다.
6. 노드·GPU 상태를 바꾸고, 새 프로세스의 유형·소유자를 판정하고, 세션·작업을 전이한다.
7. 바뀐 것을 DB 에 쓰고 204 로 답한다.

보고는 늘 노드 전체 상태다. GPU 상태와 `errors` 는 보고마다 통째로 바뀌고, 보고에서 빠진 GPU 는 화면에서 사라진다 (`gpus` 표와 이력에는 남는다). 보고 본문은 2 MiB 까지다. 넘으면 검증 전에 413 `요청 본문이 너무 크다` 다 (다른 API 는 64 KiB).

#### 토큰

| 토큰 | 설정 | 맞는 조건 |
|---|---|---|
| 노드 토큰 | `auth.node_tokens` 의 키가 보고의 호스트명(`node.name`) 또는 `node.node_id` | 값이 평문이면 받은 토큰과 같을 때. `sha256:<hex>` 면 받은 토큰의 SHA-256 hex 와 같을 때 |
| 등록 토큰 | `auth.shared_token` (`RUNBOARD_SHARED_TOKEN` 이 덮어쓴다) | 받은 토큰과 같을 때. 평문만 된다 |

- 둘 중 하나라도 맞으면 통과한다. 비교는 상수 시간(`hmac.compare_digest`)이다. `Bearer` 는 대소문자를 가리지 않고 토큰 앞뒤 공백은 지운다.
- 등록 토큰은 노드를 가리지 않는다. `node_tokens` 에 없는 노드도 바로 참여한다. GPU 에이전트와 스토리지 에이전트가 같은 규칙으로 토큰을 쓴다.
- 토큰은 ASCII 로 정한다. ASCII 가 아닌 토큰은 설정에 적어도 맞지 않아 401 이고, 에이전트는 그런 토큰을 헤더에 담지 못해 종료 코드 1 로 끝난다.
- 토큰은 서버가 시작할 때 읽는다. 바꾸면 서버를 다시 시작한다 (9장 '등록 토큰 바꾸기'). 해시 값은 `printf '%s' '<토큰>' | sha256sum` 의 hex 다.
- 에이전트 토큰은 보고에만 쓴다. 조회·관리 API 와 웹 화면은 로그인 세션으로 연다 (아래 '로그인과 권한').
- README 와 웹 메뉴얼의 설치 명령에는 `<등록 토큰>` 자리표시만 있다. 관리자가 메뉴얼을 열면 화면이 `GET /api/v1/admin/agent-token` 으로 받은 실제 토큰을 그 자리에 넣는다. 웹 화면 파일(`/assets/*`, 메뉴얼 묶음 포함)은 누구나 로그인 없이 받으므로 README 에 실제 토큰을 적지 않는다.

#### 시계 오차

- 시계 오차 = 수신 시각 − 에이전트의 측정 시각(`measured_ts`). 절댓값이 `thresholds.clock_skew_max_s`(60초)를 넘으면 수신 시각을 기준 시각으로 쓰고, 노드 카드에 `시계 오차` 뱃지를 붙이고, 보고마다 경고 로그(`노드 <화면 이름> 시계 오차 <초>s: 수신 시각으로 대체`)를 남긴다. 넘지 않으면 측정 시각이 기준 시각이다. 노드 상세의 정보 칸은 오차를 늘 보인다.
- 기준 시각은 세션의 시작·마지막 관측 시각, 원본 샘플의 `ts`, 활동 판정에 쓴다. 연결 상태는 늘 수신 시각으로 판정한다. 스토리지 노드도 같은 규칙이고 기준 시각으로 5분 버킷을 고른다.

### 노드 식별과 등록

| 이름 | 정해지는 곳 | 쓰임 |
|---|---|---|
| 식별자 (`key`) | 보고의 `node_id`, 없으면 `name` | 메모리와 DB 의 기본 키(`nodes.name`), API 경로(`/api/v1/nodes/{key}`), 화면 주소(`/nodes/<식별자>`) |
| 호스트명 (`hostname`) | 보고의 `name` | 노드 토큰, CLI 의 노드 지정 |
| 화면 이름 (`display_name`) | 서버가 붙이고 관리 화면·CLI 로 바꾼다 | 모든 화면 |

- 같은 식별자로 보고하면 같은 노드다. `node_id` 를 쓰는 노드는 호스트명이 바뀌어도 같은 노드로 남고, 바뀐 호스트명은 바로 DB 에 쓴다. `node_id` 가 없는 노드는 호스트명이 바뀌면 새 노드다.
- 처음 보는 노드는 순번(`seq` = 지금 있는 GPU 노드 중 가장 큰 순번 + 1)을 받고, 화면 이름은 `server.display_name_prefix`(기본 `Server_`) 뒤에 순번을 붙인 것이다. 그 이름을 다른 노드(스토리지 노드 포함)가 화면 이름·식별자·호스트명으로 쓰고 있으면 비어 있는 다음 번호를 쓴다. 첫 보고는 바로 DB 에 쓰므로 재시작 뒤에도 같다. 로그에 `새 노드 등록: <식별자> (호스트 <호스트명>) → <화면 이름>` 이 남는다.
- 대시보드와 노드 목록은 순번 순, 같으면 식별자 순이다. 관리 목록(`GET /api/v1/admin/nodes`)은 GPU 노드 다음에 스토리지 노드다.

화면 이름 바꾸기 (관리 화면 서버(노드) 탭, `runboard-server nodes rename`, `PATCH /api/v1/admin/nodes/{key}`): 64자 이하, 비울 수 없고 앞뒤 공백은 지운다. 제어 문자는 받지 않는다. 다른 노드(스토리지 노드 포함)의 화면 이름·식별자·호스트명과 같으면 409 `다른 노드(<호스트명>)가 이미 쓰는 이름이다: <이름>` 이다. 메모리와 DB 를 함께 바꾸므로 바로 모든 화면에 보인다.

관리 API 와 `runboard-server nodes` 는 GPU 노드와 스토리지 노드를 함께 다룬다. 식별자는 종류가 다르면 겹칠 수 있어 `?kind=gpu` 또는 `?kind=storage`(명령은 `--kind`)로 가린다. 종류 없이 불렀는데 두 종류에 다 있으면 409 `종류를 지정한다 (?kind=gpu|storage)` 다.

노드 삭제 (서버(노드) 탭, `runboard-server nodes remove`, `DELETE /api/v1/admin/nodes/{key}`):

- 비활성화 노드만 지운다. 정상·지연이면 409 다 (지워도 다음 보고에서 다시 등록되기 때문이다). 에이전트를 먼저 멈춘다.
- 열린 세션은 `node_removed` 로 끝나고, 메모리 상태와 `nodes`·`gpus` 행, 그 노드의 터미널 접속 정보(`ssh_targets` 의 SSH 주소·호스트 키)와 그룹 배정(`group_nodes`)을 지운다. 작업·세션 행, 원본 샘플, 5분 집계는 남고 보존 기간이 지나면 지워진다. `gpus` 행이 없으므로 그 GPU 의 이력 조회는 404 `GPU 가 없다: <UUID>` 다.
- 같은 에이전트가 다시 보고하면 새 노드로 등록된다. 바꿔 두었던 화면 이름, 터미널 접속 정보, 그룹 배정은 돌아오지 않고(미배정으로 시작한다) 세션은 새로 시작한다. GPU UUID 가 같으면 지우기 전의 이력이 다시 보인다.

#### 식별자가 바뀔 때

에이전트의 식별자가 바뀌면(`node_id` 를 새로 주거나, `agent.toml` 을 새로 만들어 UUID 가 바뀌거나, `node_id` 없이 호스트명이 바뀌면) 서버는 새 노드로 등록하고 옛 노드는 비활성화로 남긴다. 같은 프로세스(GPU UUID, 부팅 ID, PID, 시작 시각)에는 노드가 달라도 열린 세션이 하나뿐이므로, 새 노드가 옛 노드의 세션을 이어받는다.

- 옛 노드의 세션이 아직 실행 중이면(옛 노드가 비활성화되기 전) 새 노드는 그 프로세스의 세션을 만들지 않고 로그에 `노드 <새> 가 보고한 프로세스의 세션이 노드 <옛> 에 열려 있다 …` 가 한 번 남는다. 같은 GPU 이므로 새 노드의 GPU 행에도 옛 노드의 작업이 보인다.
- 옛 노드가 비활성화되어(동작 중이던 노드는 마지막 보고 뒤 31초) 다음 tick 에 세션이 미확인이 되면, 새 노드의 다음 보고가 이어받는다. 옛 세션은 `node_replaced` 로 끝나고 새 노드에 새 ID 의 작업·세션이 시작한다. 로그에 `노드 <옛> 의 세션 N개를 노드 <새> 가 이어받는다 …` 가 남는다. GB·시간과 미확인 시간은 0 부터 다시 센다.
- 새 노드가 보고하지 않는 옛 노드의 세션은 옛 노드에 미확인으로 남아 24시간 뒤 `node_offline_timeout` 으로, 옛 노드를 지우면 `node_removed` 로 끝난다.
- 옛 노드를 지울 때까지 같은 GPU 가 두 노드에 보이고 overview 요약의 GPU 수에 두 번 들어간다.

식별자를 바꿀 때는 이렇게 한다.

1. 새 설정으로 에이전트를 다시 시작한다 (`sudo systemctl restart runboard-agent`).
2. 새 노드가 작업을 이어받으면(서버 로그의 `… 가 이어받는다`) 옛 노드를 지운다 (`runboard-server nodes remove <옛 노드의 화면 이름>`). 두 노드는 호스트명이 같을 수 있으므로 화면 이름으로 지정한다.
3. 필요하면 새 노드의 화면 이름을 옛 이름으로 바꾼다. 새 노드에는 터미널 접속 정보와 그룹 배정이 없으므로 SSH 주소(정해 두었다면)와 호스트 키를 다시 정하고 (아래 '터미널') 그룹에 넣는다 (아래 '서버별 권한'). 그때까지 새 노드는 관리자만 본다.

한 머신에서 GPU 에이전트가 둘 돌면 같은 프로세스를 다른 식별자로 보고한다. 먼저 세션을 연 노드가 계속 가지고 다른 노드는 받지 못하며, 두 카드에 같은 GPU 와 작업이 보인다. 에이전트 하나를 멈춘다.

### 연결 상태

![노드 연결 상태의 기준과 세션 상태 전이](docs/img/node-session-states.svg)

| 상태 | 화면 | 조건 (`age` = 서버 시각 − 마지막 수신 시각) |
|---|---|---|
| `online` | 정상 (초록 점) | `age` ≤ 보고 주기 + `delayed_s` |
| `delayed` | 지연 (노랑 점) | 보고 주기 + `delayed_s` < `age` ≤ 보고 주기 + `offline_s` |
| `offline` | 비활성화 (회색 점) | `age` > 보고 주기 + `offline_s` |

| 마지막 보고 | 지연 | 비활성화 |
|---|---|---|
| GPU 동작 중 (주기 1초) | 16초 초과 | 31초 초과 |
| GPU 유휴 (주기 30초) | 45초 초과 | 60초 초과 |
| 스토리지 노드 (주기 10초) | 25초 초과 | 40초 초과 |
| 주기 없음 (재시작 직후의 복원된 GPU 노드) | 15초 초과 | 30초 초과 |

- 조회 API 는 요청 때마다 이 식으로 상태를 다시 계산한다. tick 은 나빠진 노드를 찾아 `nodes.conn_status` 를 고치고 `노드 <식별자> 연결 상태 <전> → <후>` 를 로그에 남기며, 비활성화로 바뀐 tick 에서 그 노드의 실행 중 세션을 미확인으로 바꾼다.
- 다음 보고가 오면 그 보고에서 바로 정상이 된다. 복귀는 로그에 남지 않고, DB 의 `conn_status` 는 다음 샘플 저장 때 바뀐다.
- 스토리지 노드도 같은 식이다 (아래 '스토리지 노드').

### GPU 상태와 뱃지

GPU 마다 세 축을 판정한다. 연결 상태는 노드의 축이다.

| 축 | 값 (노드 상세 표기) | 판정 |
|---|---|---|
| 점유 `occupancy` | `free` 비어 있음, `occupied` 사용 중, `service` 서비스 상주 | 그 GPU 의 열린 세션이 있는 작업의 유형. 개인·컨테이너 작업이 하나라도 있으면 사용 중, 공용 서비스만 있으면 서비스 상주, 없으면 비어 있음 |
| 활동 `activity` | `active` 연산 중, `low` 낮은 활동, `unknown` 수집 불가 | 최근 `activity_window_s`(60초) 안 보고들의 사용률 평균이 `activity_low_pct`(10%) 이상이면 연산 중, 미만이면 낮은 활동, 값이 없으면 수집 불가 |
| 건강 `health` | `ok` 양호, `temp_warn` 온도 경고, `collect_error` 수집 오류 | 마지막 보고의 `errors` 에 `node` 범위나 그 GPU 범위의 항목이 있으면 수집 오류 (`NOT_SUPPORTED` 도 같다). 아니면 온도가 `temp_warn_c`(85°C) 이상일 때 온도 경고 |

GPU 의 열린 세션은 이 노드의 세션(실행 중·미확인)에 더해, 같은 GPU UUID 에 열린 다른 노드의 실행 중 세션까지다. 식별자가 바뀐 노드처럼 같은 GPU 를 두 노드가 보고하면 두 노드의 GPU 행에 같은 작업이 보이는 것은 이 때문이다.

| 뱃지 | 색 | 조건 |
|---|---|---|
| `지연` | 주황 | 노드가 지연이다 |
| `낮은 활동` | 회색 | 노드가 비활성화가 아니고 GPU 가 비어 있지 않으며 활동이 낮은 활동이다 |
| `수집 불가` | 회색 | 위와 같되 활동이 수집 불가다 |
| `온도` | 주황 | 건강이 온도 경고다 |
| `수집 오류` | 주황 | 건강이 수집 오류다. 내용은 노드 상세의 '수집 오류·미지원 항목' 에 있다 |
| `미확인 소유자` | 주황 | 그 GPU 의 작업 중 소유자를 판정하지 못한 것이 있다 |
| `미확인` | 주황 | 그 GPU 에 미확인 세션이 있다 (노드가 비활성화됐거나 서버가 재시작한 직후) |

- `미확인 소유자` 는 누구 작업인지 모르는 것이고, `미확인` 은 작업이 아직 도는지 모르는 것이다.
- 건강은 값이 하나라서 수집 오류가 온도 경고보다 앞선다. 수집 오류가 있는 GPU 는 85°C 를 넘어도 `온도` 뱃지가 나오지 않는다.
- 화면의 `양호` 는 건강이고 `정상` 은 연결 상태다. 스토리지 노드의 건강과 뱃지는 아래 '스토리지 노드' 에 있다.
- API 의 GPU 에는 요약 색 `color`(`gray` 비활성화, `green` 빈 GPU, `blue` 서비스 상주, `red` 메모리 `occupied_mem_pct`(70%) 이상이거나 사용률 `busy_util_pct`(90%) 이상, `yellow` 그 밖의 사용 중)도 있다. 화면은 이 값을 쓰지 않고 행을 소유자 색으로 칠한다 (7장 '행 색과 범례').
- `GET /api/v1/overview` 의 `summary` 는 노드 수(`nodes`), 비활성화 노드 수(`nodes_offline`), GPU 수(`gpus`), 빈 GPU 수(`gpus_free`), 소유자 미확인 작업이 있는 GPU 수(`gpus_unknown_owner`), 열린 작업 수(`workloads`)다.

### 작업 유형과 소유자 판정

![프로세스를 처음 볼 때의 판정 순서. ignore_commands → 유형 → 소유자 규칙 1~5](docs/img/owner-decision.svg)

- 판정 전에 실행 파일명(명령어 첫 토큰의 파일명)이 `owner.ignore_commands`(4장, 기본 `[Xorg]`, 대소문자 구분)에 있는 프로세스를 보고에서 뺀다. 데스크톱이 깔린 노드의 로그인 화면 X 서버(`/usr/lib/xorg/Xorg`, 계정 `gdm`)가 GPU 마다 4 MiB 쯤 잡고 있어서, 빼지 않으면 빈 GPU 가 '사용 중·소유자 미확인'으로 보인다. 목록을 바꾸면 서버를 다시 시작한다.
- 사용자 이름·별칭과 라벨 값·실행 계정명은 대소문자를 구분하지 않고 비교한다.
- 기본 컨테이너명 규칙이 뽑는 `<user>` 는 영문으로 시작하는 영문·숫자뿐이다. 사용자 이름에 `.`·`_`·`-` 가 있거나 숫자로 시작하면 앞부분만 뽑히므로(`lee_th_train` → `lee`), 그런 사용자는 영문·숫자로 된 별칭을 두어야 이 규칙이 맞는다.
- 등록되지 않은 이름이 라벨로 오면 그 이름이 그대로 소유자가 된다. 사용자 목록에 `미등록` 으로 보이고 색은 중립색이다. 그 이름을 어떤 사용자의 별칭으로 등록하면 그 사용자로 묶인다.
- 공용 서비스여도 1·2번 규칙이 맞으면 그 사람이 소유자다. 담당자가 없는 공용 서비스는 4번 규칙으로 넘어간다.
- 판정은 세션을 처음 볼 때 그 프로세스로 한다. 등록 정보가 바뀌면 열린 작업을 다시 판정한다 (아래 '등록 정보가 바뀌면').

자기 작업이 소유자 미확인으로 보이면 다음 중 하나로 알려 준다.

| 경우 | 방법 |
|---|---|
| 중계가 없는 노드의 컨테이너 | `docker run --label runboard.owner=<사용자> ...` 로 만들거나 이름을 `<사용자>_<용도>` 로 짓는다 (`<사용자>` 가 등록된 이름·별칭일 때만) |
| 중계가 있는 노드의 컨테이너 | 만든 계정이 소유자가 된다. 그 계정명을 사용자 이름이나 별칭으로 등록한다. 중계 설치 전에 만든 컨테이너는 다시 만들어야 라벨이 붙는다 |
| 호스트 계정의 프로세스 | 계정명이 사용자 이름·별칭과 같으면 바로 인식한다. 다르면 그 계정명을 별칭에 넣는다. root 프로세스는 사람에게 붙지 않는다 |
| 공용 서비스 (Ollama, vLLM 등) | 공용 서비스에 매칭 규칙(실행 계정, 컨테이너명 패턴, 이미지 패턴)과 담당자를 넣는다 |

#### 등록 정보

사용자·공용 서비스는 DB 에 두고 관리자가 웹 관리 화면(`/admin`)이나 관리 API 로 고친다. 여기의 사용자는 작업 소유자를 정하는 등록 정보이고 로그인 계정(아래 '로그인과 권한')과 이어지지 않는다.

사용자 (`users`):

| 필드 | 규칙 | 뜻 |
|---|---|---|
| `username` | 영문·숫자로 시작, 영문·숫자·`.`·`_`·`-`, 64자 이하 | 대표 이름. 작업 이력에 이 문자열로 남으므로 바꿀 수 없다 |
| `aliases` | 같은 규칙의 목록 | 호스트 계정명이 `username` 과 다를 때 적는 다른 이름 |
| `display_name` | 64자 이하 | 화면에 쓰는 이름. 없으면 `username` |
| `email`, `slack_id` | 128자, 64자 이하 | 저장만 하고 판정이나 화면에는 쓰지 않는다 |

- 사용자 이름과 별칭은 모든 사용자를 통틀어 대소문자 무시로 겹칠 수 없다 (409).
- 사용자 순서(`position`)대로 앞 8명이 대시보드 고유색을 받고, 나머지와 미등록 소유자는 중립색이다. 새 사용자는 맨 뒤에 붙는다.
- 사용자를 지우면 그 사용자가 담당하던 공용 서비스는 담당자가 비워진다. 지난 작업의 소유자 이름은 남는다.

공용 서비스 (`services`):

| 필드 | 규칙 | 뜻 |
|---|---|---|
| `name` | 1~64자, 대소문자 무시로 겹칠 수 없다 | 서비스 이름. 작업 이름이 된다 |
| `match_exec_account` | 64자 이하 | 실행 계정명과 같으면(대소문자 무시) 맞는다. 컨테이너 안팎 모두 |
| `match_container_pattern` | 200자 이하 정규식 | 컨테이너 이름의 일부와 맞으면(`re.search`) 맞는다 |
| `match_image_pattern` | 200자 이하 정규식 | 이미지 이름의 일부와 맞으면 맞는다 |
| `owner` | 등록된 사용자 또는 비움 | 담당자. 비우면 소유자는 실행 계정명(4번 규칙)으로 정한다 |
| `idle_exempt` | 기본 `true` | 저장만 하고 판정에는 쓰지 않는다 |

- 매칭 규칙 셋 중 하나 이상을 적는다. 셋 중 하나라도 맞으면 그 서비스다. 정규식은 Python `re` 문법이고 대소문자를 구분한다 (저장할 때 검사, 422).
- 서비스는 등록 순서(`id` 순)로 보고 처음 맞는 것을 쓴다.

### 작업과 세션

세션은 (노드 식별자, GPU UUID, 부팅 ID, PID, 프로세스 시작 시각) 하나의 관측된 점유 구간이다. 프로세스 하나가 GPU 두 장을 쓰면 세션이 둘이다. 작업은 세션의 묶음이다. 상태 전이는 위 '연결 상태' 의 그림에 있다.

| 경우 | 작업 묶음 키 | 결과 |
|---|---|---|
| 컨테이너 안 | `<식별자>:c:<컨테이너 ID 앞 12자>` | 컨테이너 하나가 작업 하나 (DDP 8프로세스도 하나) |
| 그 밖 | `<식별자>:p:<부팅 ID>:<pgid>` (pgid 가 없으면 PID) | torchrun·multiprocessing 자식처럼 pgid 를 공유하면 작업 하나 |

- 작업 이름은 처음 있는 것을 쓴다: 작업 라벨(`runboard.job`) → 공용 서비스 이름 → 컨테이너 이름 → 명령어에서 `-` 로 시작하지 않고 `.py`·`.sh` 로 끝나는 첫 인자의 파일명 → `-m` 다음 모듈 이름 → 실행 파일명 → `pid <PID>`.
- 작업의 유형·이름·소유자는 작업을 만든 첫 프로세스로 정한다. 소유자가 없는 작업에 소유자가 나오는 새 프로세스가 붙으면 그 소유자를 채운다.
- 작업 상태는 열린 세션에서 정한다: 실행 중(`active`) 세션이 있으면 실행 중, 없고 미확인(`unknown`) 세션이 있으면 미확인, 둘 다 없으면 종료(`ended`). 종료 시각은 세션들의 가장 늦은 종료 시각이다.
- 조회 API 의 작업·사용자 목록은 열린 작업만 다룬다. 끝난 작업·세션은 메모리에서 빠지고 DB 에만 남는다.

| `ended_reason` | 화면 | 언제 |
|---|---|---|
| `exited` | 종료됨 | 연속 `session_miss_reports`(2)번의 보고에서 빠졌다 |
| `lost_while_offline` | 끊김 중 사라짐 | 돌아온 노드의 첫 보고에 그 키가 없다 |
| `node_rebooted` | 노드 재부팅 | 보고의 부팅 ID 가 바뀌었다 (그 노드의 열린 세션 전부) |
| `node_offline_timeout` | 끊김 24시간 초과 | 미확인인 채 마지막 관측 뒤 `offline_close_after_s` 가 지났다 |
| `node_removed` | 노드 삭제 | 노드를 지웠다 |
| `node_replaced` | 식별자 변경 | 식별자가 바뀐 노드가 같은 프로세스를 이어받았다 |

세션이 쌓는 값: `mem_used_mb`·`util_sm`(마지막 보고 값), `mem_max_mb`(최댓값), `mem_gb_hours`(보고마다 메모리 GB × 앞 보고와의 간격. 간격은 60초까지만 세고 미확인 구간은 더하지 않는다), `util_avg`(값이 있던 보고들의 평균), `unknown_seconds`(미확인이었던 시간의 합). 화면의 시작 시각은 프로세스 시작 시각이 있으면 그것, 없으면 처음 본 시각이다.

저장 시점:

- 세션 생성·종료·미확인·복귀와 작업 상태 변화는 그 보고나 tick 에서 바로 쓴다. 누적값과 마지막 관측 시각은 tick(10초)마다 쓴다. 원본 샘플과 노드·GPU 행은 노드마다 `persist_interval_s`(30초)에 한 번 쓴다 (첫 보고는 바로).
- 작업·세션은 작업, 끝난 세션, 나머지 세션 순서로 한 트랜잭션에 쓴다. 같은 프로세스의 옛 세션 종료가 새 세션보다 먼저 쓰여야 `uq_session_open_key`(5장)에 걸리지 않는다.
- DB 에 쓰지 못하면 그 저장은 작업·세션을 하나도 쓰지 않고 보고는 500, tick 은 `tick 실패` 로 끝난다. 메모리와 화면은 이미 바뀌어 있고, 쓰지 못한 변경은 메모리에 두었다가 다음 저장이 함께 쓴다. 이 대기분은 쓰기 전에 서버가 다시 시작하면 사라진다 (11장 '알려진 한계'). DB 가 멈춘 동안 상태 변화·샘플 저장·호스트명 변경이 없는 보고는 DB 에 닿지 않아 204 다.
- DB 가 받지 않는 작업·세션 행(열 길이 초과, NUL 이나 짝 없는 서로게이트, 외래 키·유일 인덱스 위반)은 한 행씩 다시 써 보고 그래도 안 되는 행만 건너뛴다. 건너뛴 행마다 `<표> 행을 쓰지 못해 건너뛴다 (id <ID>): <오류>` 경고가 남고, 열린 작업·세션이면 다음 저장 때 다시 시도한다. 화면에는 보이지만 DB 에는 남지 않는다.

### 등록 정보가 바뀌면

- 관리 화면이나 관리 API 로 사용자·공용 서비스를 고치면 서버는 DB 에 쓰고 등록 정보 전체를 다시 읽어 판정 규칙을 새로 만든다. 서버를 다시 시작하지 않는다. 표시 이름과 색 순서는 바로 모든 화면에 보인다.
- 열린 작업은 전부 다시 판정한다. 그 노드에서 다음 보고가 오면 그 작업의 프로세스로 유형·이름·소유자·근거·서비스·프로젝트·작업 라벨을 다시 정하고 바로 DB 에 쓴다. 끝난 작업은 바꾸지 않는다.
- DB 를 직접 고친 내용은 서버를 다시 시작하거나 관리 API 로 등록 정보를 한 번 고치면 읽힌다. 규칙에 맞지 않는 행은 `<표> 행을 건너뛴다` 경고를 남기고 건너뛴다.

### 공지

모든 화면의 헤더 아래 한 줄씩 보이는 안내·주의다. DB `notices` 표에 두고 관리자가 관리 화면 '공지' 탭이나 `/api/v1/admin/notices` 로 고친다.

| 필드 | 규칙 |
|---|---|
| `text` | 앞뒤 공백을 지운 1~200자의 한 줄. 줄바꿈과 제어 문자는 넣지 않는다 |
| `level` | `info`(안내, 기본) 또는 `warning`(주의) |
| `until` | epoch 초, 0~4102444800(2100-01-01). 이 시각이 지나면 배너에서 내려간다. `null` 이면 지울 때까지 보인다 |
| `id`, `created_ts` | 서버가 붙인다. 고쳐도 `created_ts` 는 그대로다 |

- 배너 순서는 주의가 안내보다 먼저, 같은 수준은 먼저 등록한 것부터다.
- `GET /api/v1/overview` 와 `GET /api/v1/storage/overview` 의 `notices` 에는 기한이 남은 공지만, 관리 목록(`GET /api/v1/admin/notices`)에는 기한이 지난 것까지 나온다. 지난 공지 행은 지울 때까지 남는다.
- 서버는 시작할 때와 공지를 고칠 때마다 DB 에서 공지 전부를 다시 읽어 메모리에 둔다. 공지는 판정과 무관하다.

### 이력 집계

![이력. GPU 노드는 원본 샘플 30초 → 5분 집계 → 이력 API → 차트, 스토리지 노드는 메모리의 5분 버킷 → DB → 이력 API → 차트](docs/img/history-pipeline.svg)

- 원본 샘플(`gpu_samples`)은 노드마다 `persist_interval_s`(30초)에 한 번 GPU 별로 한 행이다. 기준 시각 `ts`, 수신 시각, GPU 사용률, 메모리 사용률·사용량, 온도, 전력, 그 순간 열린 세션이 있었는지(`occupied`)를 담는다.
- 5분 집계(`gpu_samples_5m`)의 구간은 epoch 초가 300 의 배수인 시각에서 시작하는 5분이고, 끝나고 `clock_skew_max_s`(60초)가 더 지나야 닫힌다. tick 마다 마지막으로 집계한 구간 다음부터 닫힌 구간까지를 GPU·구간별로 묶어 쓴다. 같은 구간을 다시 집계하면 덮어쓴다.
- 값은 `util_avg`, `util_max`, `mem_avg_mb`, `mem_max_mb`, `temp_max`, `power_avg`, `occupied_ratio`(0~1), `samples` 다. 지표마다 null 은 빼고 계산한다. 1시간 점은 5분 행을 `samples` 로 가중해 다시 묶는다.
- 서버가 시작하면 꺼져 있던 동안 밀린 집계를 먼저 채운다 (6시간씩 읽음, `agg_days` 보다 오래된 구간은 건너뜀). 로그에 `밀린 5분 집계: 버킷 N개, 행 N개` 가 남는다. 이력 조회 API 는 6장 '이력' 에 있다.
- 스토리지 노드의 이력은 이 집계를 거치지 않는다 (아래 '스토리지 노드' 의 '5분 버킷과 이력').

### 스토리지 노드

스토리지 에이전트의 보고는 GPU 와 따로 처리한다 (`server/runboard_server/storage/`). 서버는 노드마다 마지막 보고를 통째로 메모리에 들고 있다가, 조회할 때 용량 행·건강·뱃지·합계를 붙인다. 판정은 순수 함수(`storage/detector.py`)라 저장하지 않는다. 락과 시계는 GPU 엔진의 것을 같이 쓴다. 조회 API 는 6장 '스토리지', 화면은 7장 '스토리지 대시보드'·'스토리지 상세' 에 있다.

#### 스토리지 보고 수신

`POST /api/v1/storage/report` 는 이 순서로 처리한다 (본문 형식은 6장 '보고').

1. 본문을 `StorageReport` 스키마로 검증한다. 목록 길이 상한(2장 '보고와 실패 처리')을 넘는 보고도 여기서 422 다. 토큰보다 먼저 본다.
2. 토큰을 확인한다. GPU 보고와 같은 규칙이다 (위 '토큰'). 틀리면 401 `invalid node token` 이고 로그에 `인증 실패: storage node=<호스트명>` 이 남는다.
3. 숫자 값에 NaN·Infinity 가 있으면 422 다.
4. 시계 오차를 GPU 와 같이 본다. 60초를 넘으면 수신 시각이 기준 시각이고 보고마다 `스토리지 노드 <화면 이름> 시계 오차 <초>s: 수신 시각으로 대체` 가 남는다.
5. 식별자로 노드를 찾는다. 처음 보면 순번과 화면 이름을 붙인다.
6. 마지막 보고를 바꾸고(수집 오류 문구는 200자로 자른다), 쓸 때가 된 노드 행을 쓰고(아래), 5분 버킷에 더한 뒤 204 로 답한다.

- 노드 행(`storage_nodes`, 마지막 보고 JSON 포함)은 첫 보고, 호스트명·IP·부팅 ID·에이전트 버전이 바뀐 보고, 그리고 `persist_interval_s`(30초)마다 쓴다. DB 에 쓰지 못하면 보고는 500 이고 다음 보고가 다시 쓴다.
- 식별자는 `node_id`, 없으면 호스트명이다. 순번은 스토리지 노드끼리 센다 (`seq` = 스토리지 노드 중 가장 큰 순번 + 1). 화면 이름은 `storage.display_name_prefix`(기본 `Storage_`) 뒤에 순번을 붙인 것이고, 그 이름을 다른 노드(GPU 노드 포함)가 화면 이름·식별자·호스트명으로 쓰고 있으면 비어 있는 다음 번호를 쓴다. 로그에 `새 스토리지 노드 등록: <식별자> (호스트 <호스트명>) → <화면 이름>` 이 남는다.
- 화면 이름 바꾸기는 GPU 노드와 같은 API·명령·규칙이다 (위 '노드 식별과 등록').
- 연결 상태는 GPU 노드와 같은 식이다. 보고 주기가 10초라 25초가 지나면 지연, 40초가 지나면 비활성화다. tick 이 바뀐 상태를 `storage_nodes.conn_status` 에 쓰고 `스토리지 노드 <식별자> 연결 상태 <전> → <후>` 를 남긴다. 다음 보고가 오면 바로 정상이다. 스토리지 노드에는 세션이 없어 연결 상태는 표시와 삭제 가능 여부에만 쓴다.
- 대시보드와 관리 목록은 순번 순, 같으면 식별자 순이다.

#### 용량 행

카드와 이력은 볼륨이 아니라 용량 행 단위다.

| 용량 행 | `id` | 이름 | 사용·남은 바이트 |
|---|---|---|---|
| ZFS 가 아닌 볼륨 하나 | 마운트 위치 | 마운트 위치 | 그 볼륨의 값 |
| ZFS 풀 하나 | `zfs:<풀>` | 풀 이름 | 그 이름의 ZFS 어레이가 크기·사용량을 보냈으면 사용 = 어레이의 사용, 남은 것 = 크기 − 사용. 아니면 데이터셋 사용의 합과 데이터셋 남은 것의 최댓값 |

- ZFS 데이터셋은 저마다 풀 전체의 남은 공간을 보여 더하면 겹치므로 풀로 묶는다. 풀은 데이터셋 장치 이름(`tank/data`)의 첫 마디다.
- 마운트된 데이터셋이 없는 풀(zvol 만 쓰는 풀, 데이터셋을 모두 `exclude_mounts` 로 뺀 풀)도 어레이가 크기·사용량을 보냈으면 행이 생긴다. 풀은 데이터셋이 모두 읽기 전용일 때만 읽기 전용이다. 데이터셋이 없는 풀은 읽기 전용이 아니다.
- 크기 = 사용 + 남은 것이고 사용률 = 사용 / 크기 × 100 이다 (df 의 `Use%` 와 같다. 예약 블록은 빠지고, 크기가 0 이면 0). inode 사용률은 볼륨에만 있고 파일시스템이 알려 줄 때만 있다.
- 순서는 볼륨(보고 순서), 데이터셋이 처음 나온 순서의 풀, 데이터셋이 없는 풀(어레이 순서)이다. 같은 마운트 위치가 둘이면 처음 것만 쓴다. 네트워크 파일시스템(`nfs*`, `fuse.*`, `cifs`, `smb3`, `smbfs`, `ceph`, `glusterfs`, `autofs`)은 에이전트가 보내지 않지만 서버도 한 번 더 뺀다.
- 노드의 크기·사용·남은 바이트는 용량 행의 합이다. 노드의 읽기·쓰기 속도는 디스크들의 합, 수신·송신 속도는 NIC 들의 합이다 (null 은 빼고 더하고, 모두 null 이면 null).
- `GET /api/v1/storage/overview` 의 `summary` 는 노드 수(`nodes`), 비활성화 노드 수(`nodes_offline`), 주의·위험 노드 수(`nodes_warn`, `nodes_crit`), 크기·사용·남은 바이트 합계다. 비활성화 노드도 마지막 값으로 센다.

#### 건강과 뱃지

항목과 노드의 건강은 `ok` 양호, `warn` 주의, `crit` 위험 중 하나다. 임계값은 4장 'runboard.yaml' 의 `storage` 에 있다.

| 대상 | 위험 | 주의 |
|---|---|---|
| 용량 행, 볼륨 | 사용률이나 inode 사용률이 `usage_crit_pct`(95%) 이상 | 둘 중 높은 쪽이 `usage_warn_pct`(85%) 이상, 또는 읽기 전용 |
| 디스크 | SMART `failed` | 재할당 섹터·보류 섹터·NVMe 미디어 오류가 1 이상, 또는 온도가 HDD 는 `disk_temp_warn_c`(55°C), SSD·NVMe 는 `ssd_temp_warn_c`(70°C) 이상 |
| 어레이 (md, ZFS 풀) | 에이전트가 보낸 `healthy` 가 false (2장 'md 와 ZFS') | 없다 |
| 컨테이너 | 감시 대상인데 실행 중이 아니다 | 재시작 반복, 건강 검사 `unhealthy`, 마지막 종료가 메모리 부족 |
| 노드 | 용량 행·디스크·어레이·컨테이너 중 가장 나쁜 것. 목록에 없는 감시 대상이 있으면 위험 | 그에 더해 수집 오류 중 `ERROR`·`NO_PERMISSION` 이 있으면 적어도 주의 |

- 회전 여부를 모르는 디스크는 SSD 기준을 쓴다.
- `NOT_SUPPORTED`(SMART 없는 장치, USB 브리지, 보고 한도)는 늘 그런 것이라 노드 건강을 올리지 않고 상세의 수집 오류 표에만 보인다.
- 노드 건강과 뱃지는 볼륨이 아니라 용량 행으로 본다. ZFS 데이터셋 하나만 읽기 전용이면 상세의 볼륨 표에만 주의로 보인다.
- 비활성화 노드도 마지막 보고로 판정한다.

| 뱃지 | 색 | 조건 |
|---|---|---|
| `용량 부족` | 빨강 | 사용률이나 inode 사용률이 `usage_crit_pct` 이상인 용량 행이 있다 |
| `용량 주의` | 주황 | `usage_warn_pct` 이상인 용량 행이 있다. `용량 부족` 이 붙으면 붙지 않는다 |
| `읽기 전용` | 주황 | 읽기 전용인 용량 행이 있다 |
| `어레이 이상` | 빨강 | `healthy` 가 false 인 어레이가 있다 |
| `동기화 중` | 회색 | 진행 작업(재동기화·복구·검사·수리·재구성·스크럽·리실버)이 있는 어레이가 있다 |
| `디스크 고장` | 빨강 | SMART `failed` 인 디스크가 있다 |
| `디스크 주의` | 주황 | 재할당·보류 섹터나 NVMe 미디어 오류가 있는 디스크가 있다 |
| `디스크 온도` | 주황 | 온도 기준 이상인 디스크가 있다 |
| `컨테이너 중지` | 빨강 | 감시 대상 컨테이너가 실행 중이 아니거나 목록에 없다. Docker 를 읽지 못한 보고(`containers` 가 null 이고 `node` `docker` 오류)에서는 감시 대상 모두다 |
| `재시작 반복` | 주황 | 상태가 `restarting` 이거나, 10분 안에 재시작 횟수가 3 이상 늘었다 |
| `컨테이너 이상` | 주황 | 건강 검사가 `unhealthy` 다 |
| `메모리 부족 종료` | 주황 | 마지막 종료가 메모리 부족(OOM)이다 |
| `수집 오류` | 주황 | 수집 오류 중 `ERROR`·`NO_PERMISSION` 이 있다 |

- 뱃지는 노드마다 같은 것을 한 번, 이 순서로 붙는다 (`badges`). 시계 오차가 60초를 넘으면 GPU 처럼 `시계 오차` 뱃지가 따로 붙는다.
- 감시 대상은 관리자가 스토리지 상세의 컨테이너 표에서 켠다 (DB `storage_watched_containers`, 6장 '관리'). 이름으로 가리키므로 다시 만들어 ID 가 바뀐 컨테이너도 이어서 본다. 멈춘 컨테이너가 일부러 멈춘 것인지는 값만으로 알 수 없어서 감시 대상이 아니면 멈췄다고 뱃지를 붙이지 않는다. 컨테이너를 수집하지 않는 보고(옛 에이전트, `containers = false`, 첫 바퀴 전)로는 감시 대상을 판정하지 않는다.
- 재시작 반복은 서버가 컨테이너 ID 마다 재시작 횟수가 바뀐 때를 메모리에 두고 본다. 10분 구간이 시작할 때의 횟수와 지금의 차이다. 서버를 다시 시작하면 처음부터 센다.
- 컨테이너 줄마다 그 컨테이너의 뱃지(`flags`)와 건강(`level`: `컨테이너 중지` 면 위험, 그 밖의 뱃지면 주의)을 붙인다. 볼륨 표의 `containers` 는 컨테이너 마운트의 호스트 경로가 든 볼륨 중 마운트 위치가 가장 긴 것에 그 컨테이너를 붙인 것이다 (원격 파일시스템과 tmpfs 는 보지 않는다).

#### 5분 버킷과 이력

스토리지 이력에는 원본 표와 집계 단계가 없다. 서버가 노드마다 열린 5분 버킷 하나를 메모리에 모았다가 닫히면 바로 DB 에 쓴다.

- 구간은 GPU 집계와 같은 5분(epoch 초가 300 의 배수인 시각에서 시작)이다. 보고의 기준 시각(측정 시각, 시계 오차가 크면 수신 시각)으로 구간을 고른다.
- 버킷에 담는 것: 용량 행마다 구간 안 마지막 사용·남은 바이트, 노드 속도(디스크 읽기·쓰기, NIC 수신·송신)마다 null 이 아닌 값의 합과 수, 보고 수.
- 쓰는 때: 다음 구간의 보고가 오면 그 보고를 더하기 전에 쓴다. 보고가 끊긴 노드의 버킷은 구간이 끝나고 `clock_skew_max_s`(60초)가 더 지난 뒤 tick 이 쓴다. 서버를 끌 때 열린 버킷을 모두 쓴다. 앞 구간의 보고(에이전트 시계가 뒤로 갔다)는 열린 버킷에 더한다.
- 쓰는 곳: `storage_capacity_samples`(노드, 구간 시작, 용량 행 id, 사용·남은 바이트)와 `storage_io_samples`(노드, 구간 시작, 네 속도의 평균, 보고 수). 같은 구간이 이미 있으면 덮어쓴다.
- 쓰지 못하면 버킷을 그대로 두고 다음 보고나 tick 이 다시 쓴다 (그 보고는 500). 값 때문에 DB 가 받지 않는 버킷(BIGINT 를 넘는 바이트 수, NUL 이 든 마운트 위치 등)은 다시 해도 같으므로 `스토리지 노드 <식별자> 의 5분 버킷(<구간 시작>)을 쓰지 못해 버린다: <오류>` 를 남기고 버린다.
- 이력 조회(`GET /api/v1/storage/nodes/{key}/history`, 6장 '스토리지')는 `24h` 가 5분 점 288개, `7d` 가 1시간 점 168개인 고정 격자다. 끝(`to_ts`)은 닫힌 마지막 구간의 끝, 곧 지금보다 60초 앞 시각이 든 구간의 시작이다. 데이터가 없는 칸은 null 점이다.
- 용량은 그 범위에 샘플이 하나라도 있는 용량 행마다 한 계열(`id` 순)이고, 칸의 값은 칸 안에서 가장 늦은 버킷의 값이다 (7일이면 그 시간의 마지막 5분). 속도는 노드 전체 한 계열이고 칸 안 버킷들을 보고 수로 가중 평균한다.
- 보존 기간은 GPU 5분 집계와 같은 `server.retention.agg_days`(90일)다.

#### 스토리지 복원과 삭제

- 서버가 시작하면 GPU 노드 다음에 `storage_nodes` 의 행 전부를 마지막 보고(`last_report`)로 되살린다. 노드는 비활성화로 시작하고 마지막 값을 그대로 보인다. 열린 버킷은 없다. 로그에 `복원: 스토리지 노드 N (비활성화로 시작)` 이 남는다.
- 마지막 보고를 지금 스키마로 읽을 수 없으면 `storage_nodes 행 <식별자> 의 마지막 보고를 읽을 수 없다: …` 를 남기고 행의 호스트명·IP·부팅 ID·에이전트 버전만으로 빈 보고를 만든다 (화면 이름과 순번은 남는다). 그것도 안 되면 그 행을 건너뛴다.
- 복원된 노드의 연결 상태는 DB 의 마지막 수신 시각과 마지막 보고의 보고 주기로 계산한다.
- 삭제(서버(노드) 탭, `runboard-server nodes remove`, `DELETE /api/v1/admin/nodes/{key}?kind=storage`)는 비활성화 노드만 된다. 보고 중이면 409 `보고 중인 노드는 지울 수 없다. 에이전트를 멈추고 '비활성화' 가 된 뒤에 지운다` 다. 열린 버킷을 먼저 쓰고, 노드 행과 터미널 접속 정보(`ssh_targets`)·그룹 배정(`group_nodes`)·감시 대상 컨테이너(`storage_watched_containers`)를 한 트랜잭션에서 지운다. 5분 버킷은 보존 기간까지 남는다.
- 같은 에이전트가 다시 보고하면 새 `Storage_n` 으로 미배정으로 등록되고 감시 대상도 없다. 식별자가 같으면 지우기 전의 이력이 다시 보인다.
- 감시 대상은 서버가 시작할 때 DB 에서 읽어 메모리에 둔다.

### 포트 현황

노드마다 컨테이너가 연 포트와 호스트가 듣는 포트(2장 '포트 현황')를 표 한 벌로 만든다 (`server/runboard_server/ports.py`). 노드 상세(GPU·스토리지)의 `ports` 와 `GET /api/v1/ports` 가 이 표다 (6장 '포트').

- 보관: GPU 노드는 에이전트가 새로 읽은 보고에만 실으므로 서버가 마지막 스냅숏(컨테이너, 듣는 포트, 포트 오류, 읽은 시각)을 메모리에 둔다. `containers`·`listen_ports` 가 다 null 인 보고는 스냅숏을 바꾸지 않고, 하나라도 있으면 통째로 바꾼다 (`listen_ports` 만 있고 `containers` 가 null 이면 Docker 를 읽지 못한 것이라 컨테이너 줄이 없어진다). DB 에는 쓰지 않으므로 서버를 다시 켜면 다음 스냅숏(30초 안)까지 포트가 없다. 스토리지 노드는 보고마다 실으므로 마지막 보고로 만든다.
- 포트 오류: GPU 보고의 `errors` 중 범위 `node`, 항목 `docker`·`ports` 는 노드의 수집 오류에서 빼서 스냅숏에 둔다. GPU 의 `수집 오류` 뱃지와 건강을 흔들지 않는다. 스토리지 노드는 컨테이너 현황이 건강에 들어가므로 그대로 수집 오류다.
- 줄: 컨테이너가 연 포트 하나가 한 줄이다. 멈춘(`running`·`paused` 가 아닌) 컨테이너가 잡아 둔 포트는 `stopped` 다. 듣는 포트 중 도는 컨테이너가 연 것과 같은 (주소, 포트, 프로토콜)은 뺀다 (`docker-proxy` 가 듣는 것). 이때 `0.0.0.0`·`::` 는 같은 '모든 주소', `127.0.0.1`·`::1` 은 같은 '로컬' 로 본다. 듣는 프로세스가 컨테이너에 든 것(호스트 네트워크 컨테이너. 스토리지 노드만 안다)은 그 컨테이너의 줄(컨테이너 안 포트 = 호스트 포트), 나머지는 호스트 줄이다. 포트·프로토콜·주소 순이다.
- 범위: 묶인 주소가 루프백(127.0.0.0/8, `::1`, IPv4 대응 `::ffff:127.x`)이면 `local`, 아니면 `external` 이다. `external` 은 그 서버가 있는 망에서 닿는다는 뜻이고, 인터넷에서 닿는지(공유기의 포트포워딩·방화벽)는 모른다. Docker 가 연 포트는 `ufw` 규칙을 거치지 않으므로 호스트 방화벽을 켠 서버에서도 대개 열려 있다.
- 소유자: 컨테이너 줄은 소유자 라벨(`owner.label_owner`) → 만든 계정(`runboard.launcher`. root 는 빼고) → 컨테이너명 규칙(중계를 거친 컨테이너는 빼고) → 공용 서비스(컨테이너명·이미지 패턴)의 담당자 순이다. 호스트 줄은 듣는 계정이 공용 서비스의 실행 계정이면 그 담당자, 등록 사용자·별칭이면 그 사용자다 (root 는 빼고). 근거는 `owner_source`(`label`·`launcher`·`container_rule`·`service`·`account`·`none`)다.
- 카드의 `포트 N`(`port_count`)은 지금 열린(멈춘 컨테이너 것은 빼고) `external` 줄의 (포트, 프로토콜) 수다. 포트를 읽지 않는 노드(옛 에이전트, 둘 다 끔)는 null 이다.
- 권한은 3장 '서버별 권한' 을 따른다. `보기` 수준이면 포트도 보이고, 보지 못하는 노드의 포트는 어느 응답에도 없다.
- IPv4·IPv6 와 이어진 번호를 한 줄로 묶는 것은 웹이 한다 (7장 '포트').

### 로그인과 권한

![계정의 흐름. 가입하면 대기자로 로그인되고, 관리자가 이용자나 관리자로 승인하거나 거절한다. 로그인하면 받은 토큰을 요청마다 헤더로 보낸다](docs/img/account-flow.svg)

웹 화면과 조회·관리 API 는 로그인한 계정만 쓴다. 계정은 DB `accounts` 표에, 로그인 세션은 `auth_sessions` 표에 있다 (`server/runboard_server/accounts.py`, `api/accounts.py`). 로그인 없이 되는 것은 가입·로그인·로그아웃(`/api/v1/auth/signup`·`login`·`logout`), `GET /api/v1/healthz`, 에이전트 보고(에이전트 토큰으로 받는다), 웹 화면 파일(`/`, `/assets/*`), FastAPI 의 `/docs`·`/redoc`·`/openapi.json`(API 설명뿐이다)이다. API 는 6장 '인증'·'계정 관리', 화면은 7장 '로그인과 가입'·'내 정보' 에 있다.

| 역할 | 값 | API | 웹 |
|---|---|---|---|
| 대기자 | `pending` | 내 정보 보기·고치기(`GET`·`PUT /api/v1/auth/me`), 비밀번호 변경, 로그아웃. 나머지는 403 `승인 대기 중인 계정이다` | 어느 주소든 `승인 대기 중` 화면(이름·소속, 로그아웃)만 보인다. 15초마다 계정을 다시 읽어 승인되면 원래 화면이 열린다 |
| 이용자 | `user` | 대기자의 것과 조회 API 전부(GPU·스토리지·이력), 터미널. 단, 자기 그룹과 '전체' 그룹에 배정된 노드만 (아래 '서버별 권한') | GPU 서버·스토리지 대시보드와 상세, 메뉴얼, 내 정보, 터미널 창(사용 수준인 노드). `/admin` 은 `권한이 없습니다.` 를 보인다 |
| 관리자 | `admin` | 이용자의 것과 관리 API 전부(`/api/v1/admin/…`): 계정, 사용자, 공용 서비스, 노드, SSH 주소·호스트 키, 그룹, 공지, 등록 토큰. 모든 노드를 사용 수준으로 본다 | 헤더의 `관리` 메뉴(가입 신청과 미배정 노드가 있으면 그 수가 붙는다), 메뉴얼의 설치 명령에 들어간 실제 등록 토큰, 터미널 창의 `호스트 키 등록` |

- 로그인하지 않았거나 세션이 끝났으면 401 `로그인이 필요하다` 다 (로그인 요청의 401 은 아이디·비밀번호가, 에이전트 보고의 401 은 토큰이 틀렸다는 뜻이다). 관리자가 아닌 계정이 관리 API 를 부르면 403 `관리자만 할 수 있다` 다. 웹은 401 을 받으면 저장한 토큰을 지우고 `/login?next=<지금 주소>` 로 보낸다.
- 관리자는 등록 사용자(위 '등록 정보'. Linux 계정)에 로그인 계정을 이을 수 있다 (`users.account_id`, 계정 하나에 사용자 하나). 소유자 판정에는 쓰지 않고, 내 정보에 보이며 GPU 예약(설계 문서)이 쓴다.
- CLI 의 `runboard-server nodes` 는 관리자 아이디로 로그인해 같은 세션 헤더를 쓴다 (8장 'runboard-server nodes'). `runboard-server accounts` 는 서버를 거치지 않고 DB 를 직접 고친다 (8장 'runboard-server accounts').

#### 가입과 승인

가입(`POST /api/v1/auth/signup`)은 아래 값을 받는다. 새 계정은 대기자이고 바로 로그인된다 (응답에 토큰이 있다).

| 필드 | 규칙 |
|---|---|
| 아이디 (`login_id`) | 영문 소문자·숫자로 시작하고 영문 소문자·숫자·`.`·`_`·`-` 로 3~32자. 대문자는 소문자로 바꾼다. 이미 있으면 409 `이미 쓰는 아이디다: <아이디>` |
| 비밀번호 | 8~128자. 아이디와 같으면 안 된다 |
| 이름 | 1~64자 |
| 소속 | 1~100자 |
| 이메일 | 선택. 128자 이하이고 `@` 가 있어야 한다. 비우면 없음 |

- 이름·소속·이메일은 앞뒤 공백을 지우고 제어 문자(탭 등)를 받지 않는다. 규칙에 맞지 않으면 422 다.
- 승인: 관리자가 관리 화면 '계정' 탭(`PATCH /api/v1/admin/accounts/{id}`)에서 대기자를 이용자나 관리자로 바꾼다. 승인 시각과 승인한 관리자의 아이디를 남기고, 대기자로 되돌리면 둘을 지운다. 거절은 계정 삭제다. 목록은 대기자가 먼저, 그다음 가입 순이다.
- 역할을 바꿔도 세션은 그대로라 승인된 대기자는 다시 로그인하지 않는다. 바뀐 역할은 조회 캐시(5초)가 지나면 모든 요청에 적용된다.
- 관리자는 이름·소속·이메일도 고치고, 비밀번호를 재설정한다(`PUT /api/v1/admin/accounts/{id}/password`). 재설정하면 그 계정의 세션을 모두 지운다. `runboard-server accounts reset-password` 도 같다.
- 관리자는 자기 계정을 지울 수 없다 (409 `자기 계정은 지울 수 없다`). 마지막 관리자는 역할을 내리거나 지울 수 없다 (409 `관리자가 한 명은 있어야 한다`). 역할 변경과 삭제는 관리자 행을 먼저 잠그는 트랜잭션이라 동시에 해도 관리자가 없어지지 않는다. CLI 도 같은 규칙이다.
- 처음 관리자는 CLI 로 만든다 (9장 '첫 관리자').

#### 로그인 세션

- 로그인(`POST /api/v1/auth/login`)은 계정과 토큰(`{account, token}`)을 돌려준다. 대기자도 로그인한다. 토큰은 `secrets.token_urlsafe(32)` 이고 DB 에는 SHA-256 hex 만 둔다.
- 웹은 토큰을 브라우저 localStorage(`runboard.session`)에 두고 `/api/v1` 요청마다 `Authorization: Session <토큰>` 헤더로 보낸다. 터미널 WebSocket 은 첫 메시지에 담는다. 쿠키는 포트를 가리지 않아 같은 호스트의 다른 포트에서 도는 서비스와 섞이므로 쓰지 않는다. 브라우저가 이 헤더를 저절로 붙이지 않으므로 다른 사이트의 페이지가 로그인한 사람 대신 요청하지 못한다 (CSRF 토큰이 따로 없다).
- 세션은 마지막으로 쓴 뒤 `auth.session_days`(14일)가 지나거나, 로그인한 뒤 `auth.session_max_days`(30일)가 지나면 끝난다. 마지막 사용 시각은 한 시간에 한 번만 DB 에 쓴다.
- 계정 하나에 세션은 10개까지다. 11번째로 로그인하면 가장 오래된 세션을 지운다.
- 서버는 토큰마다 조회 결과를 5초 캐시한다. 계정·세션을 고치는 일(로그아웃, 역할·정보 변경, 삭제, 비밀번호 변경·재설정)은 캐시를 비운다. CLI 가 DB 를 직접 고친 것은 5초 안에 보인다.
- 로그아웃(`POST /api/v1/auth/logout`)은 보낸 세션을 지운다. 세션이 없어도 204 다.
- 비밀번호 변경(`PUT /api/v1/auth/me/password`)은 현재 비밀번호가 맞아야 한다. 틀리면 422 `현재 비밀번호가 맞지 않다` 이고 로그인 실패로 센다 (아래 '로그인 제한'). 바꾸면 이 계정의 다른 세션을 지우고 지금 세션은 남긴다.
- 만료된 세션은 조회할 때 지우고, 보존 정리(1시간마다)도 지운다.
- 비밀번호는 scrypt(n=2^14, r=8, p=1, 16바이트 salt) 해시만 둔다. 서버 프로세스 전체에서 해시 계산은 동시에 4개까지라 로그인이 몰려도 보고 처리가 밀리지 않는다.

#### 로그인 제한

로그인 실패를 메모리에 세고, 걸리면 비밀번호를 대조하기 전에 429 `로그인 시도가 너무 많다. 잠시 뒤 다시 한다` 로 답한다. 맞는 비밀번호여도 같다.

| 기준 | 한도 | 걸리면 |
|---|---|---|
| (아이디, 접속 주소) | 연속 실패 5번 | 그 쌍을 5분 막는다. 로그인에 성공하면 센 것을 지운다 |
| 접속 주소 | 10분에 실패 100번 | 그 주소의 로그인을 막는다 (지난 10분의 실패가 100번 아래로 내려갈 때까지) |
| 아이디 | 주소와 상관없이 1시간에 실패 100번 | 그 아이디를 15분 막는다 |
| 가입 | 접속 주소마다 1시간에 50번 | 429 `가입 신청이 너무 많다. 잠시 뒤 다시 한다` |
| 대기자 수 | 100명 | 가입을 409 `가입 신청이 너무 많다` 로 받지 않는다 |

- 없는 아이디도 같은 시간이 걸리고(가짜 해시를 대조한다) 같은 401 `아이디 또는 비밀번호가 맞지 않다` 로 답하며 똑같이 센다. 아이디 규칙에 맞지 않는 아이디는 DB 에 묻지 않는다.
- 비밀번호 변경의 현재 비밀번호도 같은 표로 센다. 막혀 있으면 맞는 현재 비밀번호도 429 다.
- 가입은 형식 검사를 지난 요청을 성공 여부와 상관없이 센다.
- 접속 주소는 서버가 본 주소다 (`X-Forwarded-For` 는 보지 않는다). 내부망 사용자가 DDNS 이름으로 들어오면 모두 공유기 주소 하나로 보일 수 있어 주소별 한도를 넉넉히 두었다.
- 제한 기록은 메모리에 있어 서버를 다시 시작하면 지워진다. 표마다 키는 10000개까지이고 넘으면 가장 먼저 들어온 키를 버린다.

### 서버별 권한

계정이 볼 수 있는 노드를 그룹으로 정한다 (`server/runboard_server/access.py`, 관리 API 는 `api/admin.py`). 그룹은 서버를 함께 보유하는 단위(팀, 과제)이고 관리자가 관리 화면 `그룹` 탭에서 만든다. 표는 5장 '서버별 권한' 에 있다.

| 계정 | 보는 노드와 수준 |
|---|---|
| 관리자 | 모든 노드를 사용 수준으로 본다 (미배정 노드 포함) |
| 이용자 | 구성원인 그룹과 '전체' 그룹에 배정된 노드. 여러 그룹에 걸치면 높은 수준(사용 > 보기)을 쓴다 |
| 대기자 | 없다 (조회 API 가 403 이다) |

| 수준 | 되는 것 |
|---|---|
| 보기 (`view`) | 대시보드 카드, 노드 상세·스토리지 상세, 이력, 전체 GPU 표의 GPU, 그 노드의 작업·사용자 집계 |
| 사용 (`use`) | 보기에 더해 터미널 |

- 보지 못하는 노드는 없는 노드와 똑같이 답한다: 노드·이력·작업·GPU 이력·터미널 대상 조회가 404 `노드가 없다: <식별자>`(`작업이 없다`, `GPU 가 없다`) 이고, 목록과 요약(노드·GPU·빈 GPU·작업 수, 스토리지 합계)에서는 빠진다. 사용자 목록에는 등록 사용자가 모두 나오지만 작업·GPU·메모리·노드 수는 보이는 노드의 것만 센다.
- 노드 응답(`NodeOut`, `StorageNodeOut`)의 `access` 가 그 계정의 수준이다. 웹은 `use` 일 때만 터미널 버튼을 보인다. 보기 수준으로 터미널을 열면 `이 서버의 터미널을 열 권한이 없다` 다 (아래 '터미널').
- 처음 보고한 노드는 어느 그룹에도 없다 (미배정). 관리자만 보고, 관리자가 그룹에 넣으면 그 구성원에게 보인다. 노드를 지우면 배정도 지워져, 같은 식별자로 다시 등록되는 노드는 미배정으로 시작한다.
- '전체' 그룹은 처음부터 있고 지우거나 이름을 바꾸지 못한다. 구성원을 따로 두지 않는다 (승인된 계정 모두). 모두에게 보일 서버를 넣는다.
- 그룹은 DB 가 원본이고 서버가 메모리 사본으로 판정한다. 조회는 1초마다 오므로 요청마다 DB 를 읽지 않는다. 관리 API 가 그룹·구성원·그룹의 서버를 고치거나, 계정·노드를 지우면 사본을 다시 읽고 열린 터미널이 바로 권한을 다시 본다.
- 계정의 역할은 계정 조회 캐시(5초)를 따른다. 그룹 변경은 다음 요청부터 바로 적용된다.

#### 처음 뜰 때 ('전체' 그룹)

서버는 시작할 때 '전체' 그룹이 없으면 만든다. 그룹이 하나도 없던 DB(서버별 권한이 생기기 전의 DB)면 그때 `nodes`·`storage_nodes` 에 있던 노드를 모두 사용 수준으로 넣는다. 그래서 올린 직후의 화면은 전과 같고, 그 뒤로 처음 보고하는 노드는 미배정이다. 로그에 `서버 권한: '전체' 그룹을 만들었다 (GPU 노드 N개, 스토리지 노드 M개를 사용 수준으로 넣었다)` 가 남는다.

- 빈 DB 면 노드 없는 '전체' 그룹이 생긴다.
- 그룹이 이미 있는 DB 에서 '전체' 그룹만 없으면(DB 를 손으로 고친 경우) 노드 없이 다시 만든다. 같은 이름의 보통 그룹이 있으면 그 그룹을 '전체' 그룹으로 바꾸고 구성원 행을 지운다.

### 터미널

![터미널. 브라우저와 서버는 WebSocket, 서버와 노드는 SSH 다. 서버는 등록한 호스트 키를 내는 노드에만 접속하고 비밀번호는 저장하지 않는다](docs/img/terminal-flow.svg)

노드 카드와 노드 상세의 터미널 버튼(그 노드에 사용 수준일 때만 보인다)은 터미널 창(`/terminal/<종류>/<식별자>`)을 연다. 창은 서버와 WebSocket(`/api/v1/terminal/<종류>/<식별자>/ws`)을 열고, 서버가 노드에 SSH 로 비밀번호 로그인해 로그인 셸(PTY)을 브라우저와 잇는다 (`server/runboard_server/api/terminal.py`, `terminal/`, asyncssh). 이용자와 관리자만 연다. SSH 계정과 비밀번호는 노드의 Linux 계정이고 RunBoard 계정과 상관없다. 창은 7장 '터미널 창', 운영 주의는 9장 '터미널 운영' 에 있다.

- 비밀번호는 그 접속의 SSH 인증에 한 번 쓰고 저장하지 않는다 (DB·로그에 남지 않는다). 개인 키 인증은 없다. 서버 프로세스의 SSH 키·설정(`~/.ssh`, ssh-agent, Kerberos, X.509 신뢰 목록)은 쓰지 않고, 에이전트·X11 전달도 하지 않는다.
- 서버가 평문 HTTP 라 브라우저와 서버 사이에서는 비밀번호와 입력이 암호화되지 않는다. 그래서 브라우저 주소는 기본으로 내부망만 받는다 (아래 `allowed_clients`). 서버와 노드 사이는 SSH 다.

#### 접속 주소와 브라우저 주소

| 값 | 정하는 법 |
|---|---|
| 노드 주소 | 관리자가 정한 SSH 주소(관리 서버(노드) 탭, `PUT /api/v1/admin/nodes/{key}/ssh`)가 있으면 그것. 호스트명도 되고 망을 보지 않는다. 없으면 노드가 보고한 IP 다. IP 글자여야 하고(이름은 풀지 않는다) `terminal.allowed_networks` 안이어야 한다 |
| 포트 | 관리자가 정한 포트, 없으면 22 |
| 브라우저 주소 | 서버가 본 접속 주소(`X-Forwarded-For` 는 보지 않는다)가 `terminal.allowed_clients` 안이어야 한다 |

- `allowed_networks` 기본은 `10.0.0.0/8`, `192.168.0.0/16`, `allowed_clients` 기본은 `127.0.0.0/8`, `10.0.0.0/8`, `192.168.0.0/16`, `::1/128`, `fc00::/7` 이다. 둘 다 `172.16.0.0/12` 를 뺐다. Docker 브리지 주소와 겹치고, 컨테이너로 도는 서버는 바깥 접속을 브리지 게이트웨이 주소로 볼 수 있기 때문이다. 키는 4장 'runboard.yaml' 의 `terminal` 에 있다.
- 보고된 IP 는 등록 토큰을 가진 쪽이 정하는 값이라 IP 글자만, 정한 망 안에서만 쓴다. 그래도 비밀번호는 등록한 호스트 키를 낸 노드에만 간다 (SSH 는 인증 전에 호스트 키를 확인한다). IPv4-mapped IPv6 주소(`::ffff:10.0.0.5`)는 IPv4 로 본다.
- 창은 먼저 `GET /api/v1/terminal/{kind}/{key}` 로 접속 대상(`host`, `port`, `fingerprint`, `available`, `reason`)을 읽고, 열 수 없으면 까닭만 보인다. 까닭은 아래 표에서 먼저 걸린 하나다.

| 까닭 | 조건 |
|---|---|
| `터미널을 쓰지 않도록 설정돼 있다` | `terminal.enabled: false` |
| `외부망에서는 터미널을 열 수 없다` | 브라우저 주소가 `allowed_clients` 밖이다 |
| `이 서버의 터미널을 열 권한이 없다` | 그 계정이 이 노드에 보기 수준이다 (위 '서버별 권한'). 보지 못하는 노드는 404 다 |
| `노드 주소가 없다` | 관리자 주소가 없고 보고된 IP 도 없다 |
| `보고된 주소를 쓸 수 없다` | 보고된 IP 가 IP 글자가 아니거나 `allowed_networks` 밖이다 |
| `호스트 키가 등록되지 않았다` | 아래 '호스트 키 등록' 을 하지 않았다 |

#### 호스트 키 등록

서버는 관리자가 등록한 호스트 키만 믿는다. 처음 접속할 때 받은 키를 저절로 믿지(TOFU) 않는다.

- 등록하는 곳: 관리 서버(노드) 탭의 `등록`, 키가 없는 노드의 터미널 창에서 관리자에게 보이는 `호스트 키 등록`, `POST /api/v1/admin/nodes/{key}/ssh-key?kind=`. 서버는 터미널과 같은 주소로 노드에 붙어 키 교환까지만 하고 끊는다 (자격 증명을 보내지 않는다). 시간 제한은 `terminal.connect_timeout_s`(10초)다. OpenSSH 공개 키 한 줄과 지문(`SHA256:…`), 등록 시각을 `ssh_targets` 에 두고, 이미 있으면 바꾼다.
- 실패하면 502 `호스트 키를 가져오지 못했다: <까닭>` 이다 (`응답이 없다`, `연결할 수 없다`, `SSH 서버와 키를 주고받지 못했다`, `보고된 주소를 쓸 수 없다` 등).
- 키 종류는 asyncssh 가 고른다. 노드에 RSA 호스트 키가 있으면(Ubuntu 기본 설치) RSA 키가 등록된다. 등록한 지문은 노드에서 호스트 키 파일의 지문과 맞춰 본다 (9장 '터미널 운영').
- 키는 노드(종류, 식별자)에 붙는다. 보고된 IP 나 관리자 주소가 바뀌어도 그대로이고, 다른 키를 내는 서버에는 접속하지 않는다 (4403 `호스트 키가 등록된 키와 다르다. 관리자가 키를 다시 등록해야 한다`). 노드를 다시 설치해 호스트 키가 바뀌었으면 다시 등록한다.
- 초기화(`DELETE /api/v1/admin/nodes/{key}/ssh-key?kind=`)하면 다시 등록할 때까지 그 노드의 터미널은 열리지 않는다. SSH 주소를 바꿔도 등록한 키는 남는다. 노드를 지우면 주소와 키를 함께 지워, 같은 식별자로 다시 등록되는 노드가 이어받지 않는다.

#### 접속 순서

WebSocket 은 바로 받는다 (브라우저가 WebSocket 에 헤더를 붙이지 못한다). 검사는 이 순서이고, 걸리면 `{"type":"error","message":"<까닭>"}` 을 보낸 뒤 닫는 코드와 함께 닫는다.

| 순서 | 검사 | 걸리면 |
|---|---|---|
| 1 | `Origin` 이 있으면 그 호스트[:포트]가 `Host` 와 같다. 다른 사이트의 페이지가 연 소켓을 막는다. `Origin` 이 없으면 넘어간다 | 4403 `다른 사이트에서는 열 수 없다` |
| 2 | `terminal.enabled`, 브라우저 주소 | 4403, 위 표의 까닭 |
| 3 | 첫 메시지를 기다리는 소켓 수: 전체 16개, 브라우저 주소마다 4개 | 4403 `터미널을 더 열 수 없다` |
| 4 | 첫 메시지(`connect`)가 10초 안에 온다. 형식이 맞다 | 4400 `접속 정보가 오지 않았다`, 4400 `잘못된 메시지다` |
| 5 | 메시지의 로그인 세션 | 4401 `로그인이 필요하다`, 대기자면 4403 `승인 대기 중인 계정이다` |
| 6 | 노드. 그 계정이 보지 못하는 노드도 없는 노드와 같다 | 4404 `노드가 없다: <식별자>` |
| 7 | 열 수 있는가 (위 '접속 주소와 브라우저 주소'. 사용 수준인가 포함) | 4403, 그 까닭 |
| 8 | 동시 터미널 수, SSH 인증 실패 수 (아래 '터미널 제한') | 4403 |
| 9 | SSH 접속 | 4403 호스트 키 불일치, 4400 `SSH 계정에 쓸 수 없는 글자가 있다`, 1011 `인증에 실패했다`·`연결할 수 없다`·`셸을 열 수 없다` |

- 1~3번은 로그인 전이라 누구나 닿으므로 첫 메시지를 기다리기 전에 본다. 세션·노드를 조회하다 서버 오류가 나면 1011 `서버 오류로 열 수 없다` 다.
- 첫 메시지는 `{"type":"connect","token","username","password","cols","rows"}` 다. SSH 계정은 1~64자에 공백·제어 문자가 없고 비밀번호는 1~1024자다. 메시지 형식은 6장 '터미널' 에 있다.
- SSH 는 `terminal.connect_timeout_s`(10초) 안에 TCP 연결·키 교환·인증까지 끝나야 한다. 인증은 키보드 대화형, 안 되면 password 이고 비밀번호는 접속마다 한 번만 보낸다. 그래서 실패한 접속 하나는 노드에 실패를 하나만 남긴다. 키보드 대화형은 질문이 하나인 라운드에 질문 글과 상관없이 비밀번호로 답한다 (PAM 질문은 `암호:` 처럼 번역돼 있다). 질문이 여럿이거나 비밀번호 다음에 또 묻는 인증(OTP 등)은 통과하지 못한다.
- 붙으면 `xterm-256color` PTY 로 로그인 셸을 열고 `{"type":"status","state":"connected","host","port","username","fingerprint"}` 를 보낸다. 그 뒤 바이너리 프레임은 입력과 출력이고, 글자 메시지는 창 크기(`resize`. 열 10~500, 행 5~200 으로 맞춘다)다. 형식이 틀린 메시지는 4400 `잘못된 메시지다` 로 닫는다. SSH keepalive 는 30초, WebSocket 메시지는 64 KiB 까지다.
- 셸이 끝나면 `{"type":"exit","status":<종료 코드>}` 를 보내고 1000 으로 닫는다. SSH 가 끊기면 1011 `연결이 끊겼다` 다. 브라우저가 닫으면 SSH 를 닫는다.

#### 터미널 제한

| 제한 | 값 | 걸리면 |
|---|---|---|
| 계정 하나의 동시 터미널 | `terminal.max_per_account` (4) | 4403 `터미널을 더 열 수 없다` |
| 서버 전체의 동시 터미널 | `terminal.max_total` (32) | 4403 `터미널을 더 열 수 없다` |
| (계정, 노드)의 SSH 인증 실패 | 흐르는 10분에 3번 | 4403 `접속 실패가 너무 많다. 잠시 뒤 다시 한다` |
| 노드 하나의 SSH 인증 실패 (모든 계정) | 흐르는 10분에 4번 | 4403 `접속 실패가 너무 많다. 잠시 뒤 다시 한다` |

- 동시 터미널은 인증된 접속 메시지가 제한을 지난 때부터 닫힐 때까지 센다.
- 인증 실패는 비밀번호를 보냈는데 인증되지 않은 접속이다. 노드의 거절뿐 아니라 보낸 뒤 노드가 끊거나(`MaxAuthTries 1`) 시간이 다 된 것도 센다. 노드의 fail2ban 도 세기 때문이다. 보내기 전에 끝난 접속(연결 실패·호스트 키 불일치·인증 전 시간 초과)은 세지 않는다. 인증 결과를 기다리는 접속도 한도에 넣어 세므로 동시에 여럿을 열어도 한도를 넘지 않는다.
- 노드에서 보면 터미널 접속은 모두 서버 호스트의 주소에서 온다. fail2ban 의 기본 sshd 감옥은 10분에 5번 실패한 주소를 막으므로 노드 하나에 10분에 4번까지만 보낸다. 서버 주소를 노드의 fail2ban 예외에 넣는 것은 9장 '터미널 운영' 에 있다.
- 실패 기록은 메모리에 있어 서버를 다시 시작하면 지워진다.

#### 로그인이 끝나면

열린 터미널은 30초마다 로그인 세션과 그 노드의 권한을 다시 보고, 계정 서비스가 알리는 일과 관리 API 의 권한 변경(아래 표)에는 바로 다시 본다. 다시 볼 때 DB 오류가 나면 닫지 않고 다음에 다시 본다.

| 일 | 열린 터미널 |
|---|---|
| 로그아웃 | 그 세션으로 연 터미널을 바로 닫는다 (4401 `로그인이 끝났다`) |
| 세션 만료 | 늦어도 다음 다시 보기(30초)에 닫는다 (4401) |
| 비밀번호 변경 (내 정보) | 다른 세션으로 연 터미널을 닫는다. 바꾼 세션의 터미널은 남는다 |
| 관리자의 비밀번호 재설정, 계정 삭제 | 그 계정의 터미널을 모두 닫는다 (4401) |
| 역할 변경 | 대기자가 되면 닫는다 (4403 `로그인이 끝났다`). 관리자에서 이용자가 되면 아래 권한 규칙을 따른다 |
| 권한 변경 (그룹·구성원·그룹의 서버를 고치거나 그룹·노드를 지움) | 그 노드에 사용 수준이 아니게 된 터미널을 바로 닫는다 (4403 `이 서버의 터미널 권한이 없어졌다`) |
| CLI(`runboard-server accounts`)로 DB 를 고친 것 | 알림이 없어 다음 다시 보기에 닫는다 (조회 캐시를 더해 늦어도 35초) |

#### 터미널 로그

- 접속 메시지와 그 필드(토큰·SSH 계정·비밀번호)는 로그에 남기지 않는다. asyncssh 로그는 경고부터만 받는다 (asyncssh 는 INFO 에 SSH 계정을 적는다). `--log-level DEBUG` 여도 uvicorn 은 info 로 둔다 (websockets 가 DEBUG 에 프레임 내용을 적는다).

| 로그 | 뜻 |
|---|---|
| `터미널 열림: <아이디> → <노드 화면 이름> (<SSH 계정>@<주소>:<포트>, 접속 <브라우저 주소>)` | 셸을 열었다. SSH 계정은 인증에 성공한 것이다 |
| `터미널 닫힘: <아이디> → <노드 화면 이름> (<SSH 계정>@<주소>:<포트>, 접속 <브라우저 주소>, <N>초)` | 닫혔다. 끝에 연 시간을 적는다 |
| `터미널 인증 실패: <아이디> → <노드 화면 이름> (<주소>:<포트>, 접속 <브라우저 주소>)` | 노드가 SSH 인증을 거절했다 |
| `터미널 접속 실패: … : <예외 종류>` | 노드에 연결하지 못했다. 예외 글에는 SSH 계정이 들어 있을 수 있어 종류만 적는다 |
| `터미널 호스트 키 불일치: …` | 노드가 등록한 키와 다른 키를 냈다 |
| `노드 <식별자>(<종류>) 호스트 키 등록 (<주소>:<포트>): <지문>`, `… 호스트 키 초기화`, `… SSH 주소: <주소>:<포트>` | 관리자의 터미널 설정 |

### 보존 정리

`server.retention` 의 기한(일)이 지난 행을 지운다.

| 표 | 지우는 행 | 기한 (기본) |
|---|---|---|
| `gpu_samples` | `ts` 가 기한 전 | `raw_days` (7) |
| `gpu_samples_5m` | `bucket_ts` 가 기한 전 | `agg_days` (90) |
| `storage_capacity_samples`, `storage_io_samples` | `bucket_ts` 가 기한 전 | `agg_days` (90) |
| `gpu_sessions` | 끝났고 `end_ts` 가 기한 전 | `sessions_days` (365) |
| `workloads` | 끝났고 `end_ts` 가 기한 전이며 남은 세션이 없다 | `sessions_days` (365) |
| `auth_sessions` | 만료 시각(`expires_ts`)이 지났다 | 로그인 유지 기간 (`auth.session_days`, `auth.session_max_days`) |

- 서버가 시작할 때 밀린 집계 다음에 한 번, 그 뒤로는 1시간마다 한다. 지운 행이 있으면 `보존 기간 정리: <표> N행, …` 이 로그에 남는다.
- 집계가 먼저이므로 지우기 전의 원본도 5분 행으로 남는다. 노드 상세의 이력(24시간·7일)은 `agg_days` 까지 남고, GPU 이력 API 의 `raw` 조회는 원본이 남은 기간만 된다.
- `nodes`, `gpus`, `storage_nodes`, `ssh_targets`, `users`, `services`, `notices`, `accounts`, `groups`, `group_members`, `group_nodes`, 열린 작업·세션은 지우지 않는다. 디스크 크기는 5장 '쌓이는 양과 디스크' 에 있다.

### 재시작과 복원

| 대상 | 복원된 상태 |
|---|---|
| GPU 노드 (`nodes` 전부) | 식별자·호스트명·화면 이름·순번·IP·부팅 ID·버전·마지막 수신 시각. GPU 는 `gpus` 행에 마지막 원본 샘플의 값을 채운다. 프로세스·오류·보고 주기는 비어 있다 |
| 열린 작업·세션 (`status <> 'ended'`) | 세션은 전부 미확인(마지막 관측 시각부터)이고 작업 상태는 세션에서 다시 정한다 |
| 등록 정보, 공지 | 사용자(색 순서), 공용 서비스(`id` 순), 공지 전부 |
| 스토리지 노드 (`storage_nodes` 전부) | 마지막 보고의 값, 화면 이름·순번·마지막 수신 시각. 비활성화로 시작하고 열린 5분 버킷은 없다 (위 '스토리지 복원과 삭제') |
| 계정, 로그인 세션, 터미널 접속 정보 | 그때그때 DB 에서 읽으므로 복원할 것이 없다. 로그인은 재시작 뒤에도 이어진다 |
| 그룹 (`groups`·`group_members`·`group_nodes`) | 시작할 때 전부 읽어 권한 사본을 만든다. '전체' 그룹이 없으면 먼저 만든다 (위 '서버별 권한') |

- 로그에 `복원: 노드 N (비활성화로 시작), 열린 작업 N, 세션 N (모두 미확인으로 시작), 공지 N` 이 남고, 이어서 밀린 집계와 보존 정리를 한 뒤 스토리지 노드를 복원한다 (`복원: 스토리지 노드 N (비활성화로 시작)`). 밀린 집계·보존 정리가 실패하면 `시작 때 이력 집계·보존 정리 실패. tick 에서 다시 한다` 를 남기고 그대로 뜬다.
- 노드의 다음 보고가 오면 같은 키의 세션은 실행 중으로 돌아오고, 보고에 없는 세션은 `lost_while_offline`, 부팅 ID 가 바뀌었으면 `node_rebooted` 로 끝난다. 돌아오지 않는 노드의 미확인 세션은 24시간 뒤 끝난다.
- 복원된 GPU 노드의 연결 상태는 DB 의 마지막 수신 시각과 보고 주기 0 으로, 스토리지 노드는 마지막 보고의 보고 주기로 계산한다. 마지막 수신 시각은 30초마다만 저장되므로, 재시작 직후 몇 초 동안은 실제와 다를 수 있다.
- 서버를 끌 때 스토리지 노드의 열린 5분 버킷을 쓴다. 같은 5분 안에 다시 켜면 그 뒤의 보고로 모은 버킷이 덮어쓴다. 쓰지 못하면 `종료 때 스토리지 버킷 저장 실패` 를 남기고 그 버킷의 보고는 이력에서 빠진다.
- 메모리에만 있던 로그인·가입 제한 기록과 터미널의 SSH 인증 실패 기록은 지워지고, 열린 터미널은 끊긴다.
- GPU 에이전트는 서버가 멈춘 동안 최대 60초 간격으로 다시 시도하므로 서버가 돌아온 뒤 다시 붙기까지 최대 60초 걸린다. 스토리지 에이전트는 기다림이 끝난 뒤의 다음 주기에 보내므로 최대 70초쯤 걸린다.

## 4. 설정

![설정 파일과 우선순위. 서버는 runboard.yaml 과 settings.ini, GPU 에이전트는 agent.toml, 스토리지 에이전트는 storage-agent.toml](docs/img/config-precedence.svg)

서버는 파일 둘을 읽는다. `runboard.yaml` 에는 실행 설정·토큰·로그인 유지 기간·임계값·소유자 판정 규칙·스토리지 판정 기준·터미널 설정을, `settings.ini` 에는 DB 접속 정보만 둔다. 계정, 사용자·공용 서비스, 공지, 그룹(서버별 권한), 터미널 접속 정보(SSH 주소·호스트 키)는 DB 에 있다. 두 파일은 시작할 때 한 번 읽으므로 바꾸면 서버를 다시 시작한다. `runboard-server accounts`(8장)도 같은 두 파일을 같은 규칙으로 읽는다. 레포 루트의 `settings.ini` 와 `deploy/runboard.yaml` 은 git(`.gitignore`)과 서버 이미지(`.dockerignore`)에서 빠진다.

### runboard.yaml

- 경로는 `--config`, 없으면 `RUNBOARD_CONFIG` 다. 둘 다 없으면 기본값으로 시작하는데, 이때는 `RUNBOARD_SHARED_TOKEN` 이 없으면 맞는 토큰이 없어 아무 노드도 보고할 수 없다.
- 예시는 `deploy/runboard.example.yaml` 이다. 예시의 등록 토큰(`change-me-join-token`)과 fake·dev 노드 토큰은 운영 전에 바꾸거나 지운다.
- 모르는 키는 오류 없이 무시한다. 최상위에 `users`, `services` 가 있으면 시작하지 않는다 (종료 코드 2).

`server`:

| 키 | 형식 | 기본 | 뜻 |
|---|---|---|---|
| `db_url` | 문자열 | 없음 | DB 접속 URL. 보통 비워 두고 `settings.ini` 를 쓴다 |
| `persist_interval_s` | 실수, 0 초과 | `30` | 노드마다 원본 샘플과 노드·GPU 행을 쓰는 간격(초). 스토리지 노드 행(마지막 보고)도 이 간격으로 쓴다 |
| `web_dist` | 경로 | 없음 (예시는 `web/dist`) | 빌드된 웹 디렉터리. 상대 경로는 실행 디렉터리 기준. 없으면 API 만 연다 |
| `host`, `port` | 문자열, 정수 | `0.0.0.0`, `8000` | 듣는 주소·포트. `--host`·`--port` 가 이긴다 |
| `display_name_prefix` | 문자열 | `Server_` | 새 GPU 노드 화면 이름의 접두어. 스토리지 노드는 `storage.display_name_prefix` |
| `retention.raw_days` | 실수, 0 초과 36500 이하 | `7` | 원본 샘플 보존 일수 |
| `retention.agg_days` | 〃 | `90` | 5분 집계 보존 일수. 스토리지 5분 구간(`storage_capacity_samples`, `storage_io_samples`)도 이 기한이다 |
| `retention.sessions_days` | 〃 | `365` | 끝난 세션·작업 보존 일수 (무한 `.inf` 는 받지 않는다) |

`auth`:

| 키 | 형식 | 기본 | 뜻 |
|---|---|---|---|
| `shared_token` | 문자열 | 없음 | 등록 토큰(평문). 이 토큰으로 보고하는 노드는 미리 적지 않아도 참여한다. GPU·스토리지 에이전트가 같이 쓴다 |
| `node_tokens` | 맵 | `{}` | 호스트명 또는 `node_id` → 토큰. 평문 또는 `sha256:<hex>`. 스토리지 노드도 같다 |
| `session_days` | 정수, 1~3650 | `14` | 로그인 유지 기간(일). 마지막으로 쓴 뒤 이만큼 지나면 세션이 끝난다 |
| `session_max_days` | 정수, 1~3650 | `30` | 로그인 절대 기한(일). 로그인한 뒤 이만큼 지나면 끝난다. `session_days` 보다 짧으면 설정 오류다 |

- 관리자는 등록 토큰을 `GET /api/v1/admin/agent-token` 으로 읽는다 (6장 '관리'). 웹 메뉴얼이 설치 명령에 채우는 값이다. 바꾸는 순서는 9장 '등록 토큰 바꾸기'.
- 세션 기한의 동작은 3장 '로그인과 권한' 에 있다.

`thresholds`:

| 키 | 형식 | 기본 | 뜻 |
|---|---|---|---|
| `delayed_s` | 실수 | `15` | 보고 주기 + 이 값을 넘기면 지연 |
| `offline_s` | 실수 | `30` | 보고 주기 + 이 값을 넘기면 비활성화 |
| `offline_close_after_s` | 실수 | `86400` | 미확인 세션을 마지막 관측 뒤 이만큼 지나 끝낸다. 로그와 화면 문구는 이 값과 상관없이 '24시간' 이다 |
| `activity_window_s` | 실수 | `60` | 활동 판정 창(초) |
| `activity_low_pct` | 실수 | `10` | 창 안 평균 사용률이 이보다 낮으면 낮은 활동 |
| `temp_warn_c` | 정수 | `85` | 이 온도 이상이면 온도 경고 |
| `session_miss_reports` | 정수, 1 이상 | `2` | 연속 몇 번의 보고에서 빠지면 세션을 끝내는가 |
| `occupied_mem_pct`, `busy_util_pct` | 실수 | `70`, `90` | API 요약 색 `red` 의 메모리·사용률 기준(%) |
| `clock_skew_max_s` | 실수 | `60` | 이보다 큰 시계 오차는 수신 시각으로 대체한다. 5분 구간을 닫기 전에 기다리는 시간이기도 하다 |
| `util_history_s` | 실수 | `120` | GPU 마다 메모리에 두는 사용률 이력 길이. `activity_window_s` 보다 길게 둔다 |

- `delayed_s`, `offline_s`, `clock_skew_max_s` 는 스토리지 노드에도 쓴다. 스토리지 에이전트의 보고 주기는 `interval`(10초)이라 마지막 보고 뒤 25초를 넘으면 지연, 40초를 넘으면 비활성화다. 나머지 키는 GPU 판정에만 쓴다.

`owner`:

| 키 | 형식 | 기본 | 뜻 |
|---|---|---|---|
| `container_name_rule` | 정규식 또는 `null` | `^(?P<user>[A-Za-z][A-Za-z0-9]*)[_-]` | 컨테이너 이름의 앞부분에 맞춰(`re.match`) `user` 그룹을 사용자 이름으로 본다. `null` 이면 쓰지 않는다 |
| `label_owner` | 문자열 | `runboard.owner` | 소유자 라벨 |
| `label_project`, `label_job` | 문자열 | `runboard.project`, `runboard.job` | 프로젝트·작업 라벨. 작업 라벨은 작업 이름으로도 쓴다 |
| `ignore_commands` | 문자열 목록 | `[Xorg]` | 보고에서 빼는 프로세스의 실행 파일명 (대소문자 구분). 빈 목록이면 모두 센다 (3장 '작업 유형과 소유자 판정') |

`storage`:

| 키 | 형식 | 기본 | 뜻 |
|---|---|---|---|
| `display_name_prefix` | 문자열 | `Storage_` | 새 스토리지 노드 화면 이름의 접두어 |
| `usage_warn_pct` | 실수, 0 초과 100 이하 | `85` | 용량 행·볼륨의 사용률이나 inode 사용률이 이 이상이면 주의(`warn`) |
| `usage_crit_pct` | 〃 | `95` | 이 이상이면 위험(`crit`). `usage_warn_pct` 보다 커야 한다 |
| `disk_temp_warn_c` | 정수 | `55` | HDD 온도가 이 이상이면 디스크 주의 |
| `ssd_temp_warn_c` | 정수 | `70` | SSD·NVMe(회전 여부를 모르는 디스크 포함) 온도가 이 이상이면 디스크 주의 |

- 사용률은 df 처럼 used/(used+free) 다 (예약 블록은 빠진다). 판정과 뱃지는 3장 '스토리지 노드'.

`terminal`:

| 키 | 형식 | 기본 | 뜻 |
|---|---|---|---|
| `enabled` | 참·거짓 | `true` | `false` 면 터미널을 열지 않는다 |
| `connect_timeout_s` | 실수, 0 초과 120 이하 | `10` | SSH 접속(TCP 연결·키 교환·인증)과 호스트 키 가져오기의 시간 제한(초) |
| `max_per_account` | 정수, 1 이상 | `4` | 계정 하나가 동시에 여는 터미널 수 |
| `max_total` | 정수, 1 이상 | `32` | 서버 전체의 동시 터미널 수 |
| `allowed_networks` | 네트워크 목록 | `10.0.0.0/8`, `192.168.0.0/16` | 보고된 노드 IP 가 이 안일 때만 접속한다. 관리자가 SSH 주소를 정한 노드는 보지 않는다 |
| `allowed_clients` | 네트워크 목록 | `127.0.0.0/8`, `10.0.0.0/8`, `192.168.0.0/16`, `::1/128`, `fc00::/7` | 터미널을 여는 브라우저의 접속 주소가 이 안이어야 한다 |

- 네트워크는 `10.0.0.0/8` 꼴로 적는다. 주소 하나만 적으면 그 주소 하나이고, 호스트 비트는 지운다 (`10.0.3.54/16` → `10.0.0.0/16`). 이름이나 틀린 값은 설정 오류다.
- `172.16.0.0/12` 는 Docker 브리지 주소와 겹쳐 두 기본값에서 뺐다. 컨테이너로 도는 서버는 외부 접속을 브리지 게이트웨이 주소로 볼 수 있다. 필요하면 직접 더한다.
- 서버는 HTTP 만 열므로 노드 비밀번호와 터미널 입력이 평문으로 오간다. 그래서 `allowed_clients` 의 기본은 내부망뿐이다. 외부에서도 열려면 `0.0.0.0/0`, `::/0` 을 더한다.
- 보고된 IP·브라우저 주소의 판정과 터미널의 동작은 3장 '터미널', 프로토콜은 6장 '터미널' 에 있다.

### settings.ini

DB 접속 정보는 `settings.ini` 의 `[postgres_db]` 섹션에 둔다. 예시 파일은 없고 키는 다음 다섯 개다. 다섯 키가 모두 값이 있어야 한다.

```ini
[postgres_db]
host = <호스트>        ; compose 배포에서는 같은 Docker 네트워크의 PostgreSQL 컨테이너 이름
port = <포트>          ; 정수. compose 배포에서는 컨테이너 안의 포트
dbname = <DB 이름>
user = <사용자>        ; 표와 인덱스를 만들 수 있어야 한다
password = <비밀번호>
```

- 경로는 `RUNBOARD_SETTINGS`, 없으면 실행 디렉터리의 `settings.ini` 다. 그래서 레포 루트에서 서버를 띄우거나 `RUNBOARD_SETTINGS` 를 준다. `RUNBOARD_SETTINGS` 가 가리키는 파일이 없으면 시작하지 않는다.
- 값은 보간하지 않으므로 `%` 도 그대로 쓴다. 서버는 `postgresql+psycopg://` URL 을 만들고 비밀번호의 특수문자는 이스케이프한다. 비밀번호가 들어 있으므로 `chmod 600` 으로 둔다.
- DB 접속 URL 은 `RUNBOARD_DB_URL` → `settings.ini` → `runboard.yaml` 의 `server.db_url` 순서로 먼저 있는 것을 쓴다. 셋 다 없으면 시작하지 않는다. `settings.ini` 가 있으면 `RUNBOARD_DB_URL` 을 주어도 먼저 읽으므로 그 파일이 잘못돼 있으면 시작하지 못한다.
- PostgreSQL URL 만 받는다. 드라이버는 psycopg 3 이므로 URL 을 직접 줄 때는 `postgresql+psycopg://` 로 적는다.

### 서버 환경변수

| 변수 | 뜻 |
|---|---|
| `RUNBOARD_CONFIG` | `--config` 가 없을 때의 `runboard.yaml` 경로 |
| `RUNBOARD_SETTINGS` | `settings.ini` 경로. 기본은 실행 디렉터리의 `settings.ini` |
| `RUNBOARD_DB_URL` | DB 접속 URL. `settings.ini` 와 `server.db_url` 보다 먼저다 |
| `RUNBOARD_WEB_DIST` | `server.web_dist` 를 덮어쓴다 |
| `RUNBOARD_SHARED_TOKEN` | `auth.shared_token` 을 덮어쓴다 |
| `RUNBOARD_PERSIST_INTERVAL` | `server.persist_interval_s` 를 덮어쓴다 (초, 실수). 0 보다 큰지 검사하지 않는다 |
| `RUNBOARD_RETENTION_RAW_DAYS`, `RUNBOARD_RETENTION_AGG_DAYS`, `RUNBOARD_RETENTION_SESSIONS_DAYS` | `server.retention` 의 세 값을 덮어쓴다 |
| `RUNBOARD_SERVER_URL` | `runboard-server nodes` 가 부를 서버 주소 |
| `RUNBOARD_USER` | `runboard-server nodes` 가 로그인할 관리자 아이디 (`--user` 가 없을 때) |
| `RUNBOARD_PASSWORD` | 그 관리자의 비밀번호. 없으면 묻는다 |
| `RUNBOARD_TEST_DB_URL` | 테스트 전용 (10장 '테스트') |

빈 값은 없는 것으로 본다. 서버 이미지(`server/Dockerfile`)에는 `RUNBOARD_WEB_DIST=/app/web/dist`, `RUNBOARD_CONFIG=/config/runboard.yaml`, `RUNBOARD_SETTINGS=/config/settings.ini` 가 들어 있다.

### 에이전트 설정

GPU 에이전트(`runboard-agent run`)의 설정이다. 우선순위는 기본값 < TOML 파일 < 환경변수 < 명령줄이다. TOML 파일은 `--config` 로 주고, 없으면 `/etc/runboard/agent.toml` 이 있을 때 읽는다.

| TOML 키 | 환경변수 | 명령줄 | 기본값 | 뜻 |
|---|---|---|---|---|
| `server_url` | `RUNBOARD_SERVER` | `--server` | 없음 | 서버 주소. 설치 스크립트와 에이전트 이미지는 `http://keties.iptime.org:55400` 을 기본으로 넣는다 |
| `token` | `RUNBOARD_TOKEN` | `--token` | 없음 | 서버의 등록 토큰 또는 이 노드의 토큰 |
| `node_name` | `RUNBOARD_NODE_NAME` | `--node` | 호스트명 | 노드 이름 (보고의 `name`) |
| `node_id` | `RUNBOARD_NODE_ID` | `--node-id` | 없음 | 고정 식별자 |
| `active_interval` | `RUNBOARD_ACTIVE_INTERVAL` | `--active-interval` | `1.0` | 수집 간격이자 동작 중 보고 간격(초) |
| `idle_interval` | `RUNBOARD_IDLE_INTERVAL` | `--idle-interval` | `30.0` | 유휴 보고 간격(초). `active_interval` 보다 짧을 수 없다 |
| `idle_grace` | `RUNBOARD_IDLE_GRACE` | `--idle-grace` | `5.0` | 동작이 멈춘 뒤 빠른 보고를 유지하는 시간(초) |
| `timeout` | `RUNBOARD_TIMEOUT` | — | `5.0` | 보고 요청의 시간 제한(초) |
| `collector` | `RUNBOARD_COLLECTOR` | `--fake` | `nvml` | `nvml` 또는 `fake` |
| `ports` | — | — | `true` | 포트 현황(Docker 컨테이너가 연 포트, 호스트가 듣는 포트)을 읽는다 (2장 '포트 현황') |
| `ports_interval` | — | — | `30.0` | 그것을 읽는 간격(초). 새로 읽은 것은 다음에 보내는 보고에 한 번 싣는다 |
| `[fake]` `gpu_count`, `churn`, `boot_id` | — | `--fake-gpus`, `--no-churn`, `--fake-boot-id` | `8`, `true`, 이름에서 생성 | 가짜 수집기 설정 |

- TOML 의 `interval` 과 `RUNBOARD_INTERVAL` 은 `active_interval` 의 다른 이름이다. 같은 곳에 두 이름이 다 있으면 `active_interval` 을 쓴다.
- 토큰은 `agent.toml`(root:runboard 0640)에 두어 프로세스 목록에 드러나지 않게 한다.
- `active_interval`·`idle_interval`·`timeout`·`ports_interval` 은 0 보다 큰 유한한 수, `idle_grace` 는 0 이상의 유한한 수다. `nan`·`inf`·터무니없이 큰 값, 숫자 칸의 참·거짓, 표가 아닌 `fake` 는 설정 오류다. 빈 환경변수도 값으로 읽으므로 숫자 칸의 빈 값(`RUNBOARD_ACTIVE_INTERVAL=`)도 설정 오류다.
- `install-agent.sh` 는 `agent.toml` 이 없을 때만 만든다. 다시 실행하며 준 `--server`·`--token`·`--node` 는 있는 파일을 바꾸지 않는다. 바꾸려면 파일을 고치고 `sudo systemctl restart runboard-agent` 한다.

### 스토리지 에이전트 설정

스토리지 에이전트(`runboard-storage-agent run`)의 설정이다. 우선순위는 기본값 < TOML 파일 < 환경변수 < 명령줄이다. TOML 파일은 `--config` 로 주고, 없으면 `/etc/runboard/storage-agent.toml` 이 있을 때 읽는다. 환경변수 이름은 GPU 에이전트와 같고, 빈 값은 없는 것으로 본다.

| TOML 키 | 환경변수 | 명령줄 | 기본값 | 뜻 |
|---|---|---|---|---|
| `server_url` | `RUNBOARD_SERVER` | `--server` | 없음 | 서버 주소. 설치 스크립트는 `http://keties.iptime.org:55400` 을 넣는다 |
| `token` | `RUNBOARD_TOKEN` | `--token` | 없음 | 서버의 등록 토큰 또는 이 노드의 토큰 |
| `node_name` | `RUNBOARD_NODE_NAME` | `--node` | 짧은 호스트명 (첫 `.` 앞) | 노드 이름 (보고의 `name`). 영문·숫자·`.`·`_`·`-` 로 1~64자 |
| `node_id` | `RUNBOARD_NODE_ID` | `--node-id` | 없음 | 고정 식별자. 영문·숫자·`.`·`_`·`:`·`-` 로 64자 이하 |
| `interval` | `RUNBOARD_INTERVAL` | `--interval` | `10.0` | 수집·보고 간격(초). 보고의 `report_interval_s` 이고 zpool 도 이 간격으로 읽는다 |
| `timeout` | — | — | `5.0` | 보고 요청의 시간 제한(초) |
| `collector` | — | `--fake` | `system` | `system` 또는 `fake` |
| `smart` | — | — | `true` | SMART(`smartctl`)로 디스크 상태·온도를 읽는다 |
| `smart_interval` | — | — | `1800.0` | 디스크마다 SMART 를 한 번씩 읽는 간격(초). smartd 와 같은 값이다. 더 자주 읽으면 쉬는 디스크가 잠들지 못한다 |
| `dir_usage_paths` | — | — | `[]` | `du` 로 사용량을 잴 디렉터리. 절대 경로이고 glob 을 쓸 수 있다. 비우면 재지 않는다 |
| `dir_usage_interval` | — | — | `21600.0` | `du` 한 바퀴가 끝난 뒤 다음 바퀴까지의 간격(초) |
| `exclude_mounts` | — | — | `[]` | 보고하지 않을 마운트 위치 (glob) |
| `containers` | — | — | `true` | Docker 컨테이너 현황을 읽는다. 소켓이 없으면 조용히 건너뛴다 (2장 '컨테이너') |
| `docker_socket` | — | — | `/var/run/docker.sock` | Docker 소켓 경로 (절대 경로) |
| `containers_interval` | — | — | `30.0` | 컨테이너 목록·상태를 읽는 간격(초) |
| `docker_df_interval` | — | — | `3600.0` | Docker 디스크 사용량을 잰 뒤 다음까지의 간격(초) |
| `ports` | — | — | `true` | 호스트가 듣는 포트를 읽는다 (2장 '포트 현황') |
| `ports_interval` | — | — | `30.0` | 듣는 포트를 읽는 간격(초) |
| `[fake]` `degraded` | — | `--fake-degraded` | `false` | 가짜 수집기의 md 어레이를 degraded 로, 디스크 하나를 SMART 실패로 만든다 |

- `start-storage-agent.sh` 는 처음 설치할 때만 `/etc/runboard/storage-agent.toml`(root 0600)을 만들고 위 키를 모두 적는다 (`node_id` 는 새 UUID, `--no-smart` 면 `smart = false`). 파일이 있으면 그대로 두므로 다시 실행하며 준 `--token`·`--node`·`--server`·`--no-smart` 는 적용되지 않는다. 바꾸려면 파일을 고치고 `sudo systemctl restart runboard-storage-agent` 한다.
- 에이전트는 `smartctl`·`du` 때문에 root 로 돈다. 그래서 설정 파일은 root 만 읽는다.
- `interval`·`timeout`·`smart_interval`·`dir_usage_interval`·`containers_interval`·`docker_df_interval`·`ports_interval` 은 0 보다 큰 유한한 수다 (터무니없이 큰 값도 설정 오류다).
- 새 키(`containers` 부터 `ports_interval` 까지)가 없는 옛 설정 파일은 기본값으로 돈다 (켬). 노드 이름·식별자는 GPU 에이전트와 달리 시작할 때 검사한다.
- 수집 내용과 SMART·zpool·du 의 동작은 2장 '스토리지 에이전트', 명령줄은 8장 'runboard-storage-agent' 에 있다.

### 설정 오류

설정에 문제가 있으면 서버는 오류를 남기고 종료 코드 2 로 끝난다. compose 는 컨테이너를 계속 다시 띄우므로 `docker compose logs server` 로 사유를 본다.

| 로그 | 원인 |
|---|---|
| `설정 파일이 없다: <경로>` | `--config` 나 `RUNBOARD_CONFIG` 의 파일이 없다 |
| `<경로> 의 users, services 는 이제 DB 에서 관리한다 …` | `runboard.yaml` 에 그 섹션이 있다. 관리 화면에서 등록하고 섹션을 지운다 |
| pydantic 검증 오류 (여러 줄) | YAML 값이 형식에 맞지 않는다. 예: `retention.raw_days: 0`, `auth.session_max_days 는 session_days 이상이어야 한다`, `storage.usage_warn_pct 는 usage_crit_pct 보다 작아야 한다`, `terminal.allowed_clients 의 값이 네트워크 주소가 아니다: <값>` |
| `DB 접속 설정 파일이 없다: <경로>` | `RUNBOARD_SETTINGS` 가 없는 파일을 가리킨다 |
| `<경로> 에 [postgres_db] 섹션이 없다`, `… 에 값이 없다: <키>` | `settings.ini` 의 내용이 모자란다. 그 자리가 폴더여도 섹션이 없다고 나온다 |
| `DB 접속 정보가 없다: <경로> 를 만들고 …` | `settings.ini` 가 없고 다른 DB 설정도 없다 |
| `DB 는 PostgreSQL 만 쓴다: <URL>` | DB URL 이 PostgreSQL 이 아니다 |

- 스택을 남기고 종료 코드 1 로 끝나는 것: `owner.container_name_rule` 이 정규식이 아니다, DB URL 이 `postgresql://` 이다(드라이버 없음), DB 에 붙지 못한다, YAML 문법이 틀렸다, `settings.ini` 가 INI 형식이 아니다.
- 포트를 열지 못하거나 시작 때 DB 에서 복원하다 실패하면 uvicorn 이 오류를 남기고 종료 코드 3 으로 끝낸다.

GPU·스토리지 에이전트는 설정 오류를 `설정 오류: …` 한 줄로 남기고 종료 코드 2 로 끝난다. 서버 주소와 `--print` 가 둘 다 없거나, 서버 주소가 있는데 토큰이 없을 때도 2 다. systemd 가 5초 뒤 다시 띄우므로 `journalctl -u runboard-agent`(스토리지는 `-u runboard-storage-agent`)로 사유를 본다.

| 로그 | 원인 |
|---|---|
| `설정 오류: 설정 파일이 없다: <경로>` | `--config` 의 파일이 없다 |
| `설정 오류: [Errno 13] Permission denied: '<경로>'` | 설정 파일을 읽을 권한이 없다. 일반 계정으로 `/etc/runboard/` 의 파일을 읽었다 |
| `설정 오류: Invalid value (at line 1, column 12)` 처럼 줄·칸이 붙은 것 | TOML 문법이 틀렸다 |
| `설정 오류: <키> 은 0 보다 큰 유한한 수여야 한다: …`, `설정 오류: <키> 는 숫자여야 한다: …` | 간격·시간 값이 틀렸다 |
| `설정 오류: idle_interval(…) 은 active_interval(…) 보다 짧을 수 없다` | GPU 에이전트의 두 간격 |
| `설정 오류: node_name 은 영문·숫자·._- 로 64자까지: …`, `설정 오류: node_id 는 영문·숫자·._:- 로 64자까지: …` | 스토리지 에이전트의 노드 이름·식별자 |
| `설정 오류: dir_usage_paths 는 절대 경로여야 한다: …` | 스토리지 에이전트의 `du` 경로 |
| `--server 또는 --print 중 하나는 필요하다` | 서버 주소도 `--print` 도 없다 |
| `--token (또는 RUNBOARD_TOKEN) 이 필요하다` | 서버 주소는 있는데 토큰이 없다 |

GPU 에이전트는 노드 이름·식별자 형식을 시작할 때 보지 않으므로, 틀리면 에이전트가 떠 있는 채 1초마다 `수집 실패` 를 남긴다 (2장 '노드 이름과 식별자').

## 5. 데이터베이스

PostgreSQL 15 이상, 드라이버는 psycopg 3 이다. 시각은 전부 epoch 초 실수(`DOUBLE PRECISION`)이고 5분 구간 시작(`bucket_ts`)만 정수(`BIGINT`)다. 스토리지의 바이트 수도 `BIGINT` 다.

![표 15개와 관계. 실선은 외래 키, 점선은 외래 키가 아닌 문자열 참조. 서버별 권한의 표 셋(groups·group_members·group_nodes)과 users.account_id, 감시 대상 표(storage_watched_containers)는 그림에 없다 (아래 '서버별 권한'·'스토리지 표')](docs/img/db-schema.svg)

| 표 | 기본 키 | 인덱스·제약 | 비고 |
|---|---|---|---|
| `nodes` | `name` (식별자) | | GPU 노드. 서버가 메모리 상태로 다시 쓴다. 직접 고치지 않는다 |
| `gpus` | `uuid` | `node_name` | `node_name` → `nodes.name` (노드 삭제는 `gpus` 를 먼저 지운다) |
| `gpu_samples` | `id` | `(gpu_uuid, ts)`, `ts` | 원본 샘플 |
| `gpu_samples_5m` | `(gpu_uuid, bucket_ts)` | `bucket_ts` | 5분 집계 |
| `workloads` | `id` (uuid4 hex) | `key`, `node`, `(owner, first_seen)`, `(project, first_seen)`, `status` | 표시용 열은 넘는 부분을 잘라 저장한다 (`name`·`container_name` 200자, `image` 300자, `project`·`job` 100자, `owner` 64자) |
| `gpu_sessions` | `id` (uuid4 hex) | `workload_id`, `node`, `(gpu_uuid, start_ts)`, `status`, 부분 유일 인덱스 `uq_session_open_key` | `workload_id` → `workloads.id` (보존 정리는 세션을 먼저 지운다) |
| `storage_nodes` | `key` (식별자) | | 스토리지 노드와 그 마지막 보고. 서버가 메모리 상태로 다시 쓴다. 직접 고치지 않는다 |
| `storage_capacity_samples` | `(node, bucket_ts, cap_id)` | `bucket_ts` | 용량 행의 5분 구간 |
| `storage_io_samples` | `(node, bucket_ts)` | `bucket_ts` | 스토리지 노드 속도의 5분 구간 |
| `ssh_targets` | `(kind, key)` | | 터미널 접속 정보 |
| `users` | `username` | `account_id` (유일, NULL 은 여럿) | 별칭은 JSON 목록. `account_id` → `accounts.id`, `ON DELETE SET NULL` |
| `services` | `id` | `name` UNIQUE | `owner` → `users.username`, `ON DELETE SET NULL` |
| `notices` | `id` | | |
| `accounts` | `id` | `login_id` UNIQUE | 로그인 계정 |
| `auth_sessions` | `token_hash` | `account_id`, `expires_ts` | `account_id` → `accounts.id`, `ON DELETE CASCADE` |
| `groups` | `id` | `name` UNIQUE | 그룹. `builtin` 은 '전체' 그룹 하나뿐이다 |
| `group_members` | `(group_id, account_id)` | `account_id` | 그룹·계정을 지우면 함께 지워진다 (`ON DELETE CASCADE`) |
| `group_nodes` | `(group_id, kind, node_key)` | `(kind, node_key)` | 그룹을 지우면 함께 지워진다. 노드는 문자열 참조다 |
| `storage_watched_containers` | `(node_key, name)` | | 스토리지 노드의 감시 대상 컨테이너. 노드는 문자열 참조다 |

- `uq_session_open_key` 는 `UNIQUE (gpu_uuid, boot_id, pid, proc_start_ts) WHERE status <> 'ended'` 다. 같은 프로세스에 열린 세션은 하나뿐이고, 끝난 세션은 같은 키가 여럿일 수 있다. 서버는 메모리에서도 같은 규칙을 지키고, 저장은 끝난 세션을 새 세션보다 먼저 쓴다 (3장 '작업과 세션' 의 저장 시점).
- `gpu_samples`·`gpu_samples_5m` 의 `gpu_uuid`, `workloads`·`gpu_sessions` 의 `node`, `workloads.owner`, `storage_capacity_samples`·`storage_io_samples` 의 `node`, `ssh_targets` 의 `(kind, key)`, `group_nodes` 의 `(kind, node_key)`, `storage_watched_containers` 의 `node_key` 는 외래 키가 아닌 문자열이다. 그래서 노드나 사용자를 지워도 이력은 남는다. `ssh_targets`·`group_nodes`·`storage_watched_containers` 행은 서버가 노드를 지울 때 같은 트랜잭션에서 지운다.
- 계정(`accounts`)은 로그인과 권한에, 등록 사용자(`users`)는 작업 소유자 판정과 색에 쓴다. 관리자가 사용자에 계정을 이으면 `users.account_id` 에 둔다 (소유자 판정에는 쓰지 않는다).

### 계정과 세션

`accounts`:

| 열 | 형식 | 뜻 |
|---|---|---|
| `id` | 정수, 자동 증가 | 계정 번호. 관리 API 경로(`/api/v1/admin/accounts/{id}`)에 쓴다 |
| `login_id` | 32자, UNIQUE | 아이디. 소문자로 둔다 |
| `password_hash` | 255자 | scrypt 해시 `scrypt$16384$8$1$<salt>$<hash>` (salt 16바이트, hash 32바이트, base64) |
| `name`, `affiliation`, `email` | 64자, 100자, 128자 | 이름, 소속, 이메일. `email` 만 NULL 이 된다 |
| `role` | 16자 | `pending` 대기자, `user` 이용자, `admin` 관리자 |
| `created_ts`, `last_login_ts` | 실수 | 가입 시각, 마지막 로그인 시각 (가입도 로그인으로 친다) |
| `approved_ts`, `approved_by` | 실수, 32자 | 대기자를 올린 시각과 올린 관리자의 아이디. 대기자로 내리면 비운다. `runboard-server accounts` 로 만들거나 올리면 `approved_by` 는 비어 있다 |

`auth_sessions`:

| 열 | 형식 | 뜻 |
|---|---|---|
| `token_hash` | 64자 | 세션 토큰의 SHA-256 hex. 토큰 원문은 두지 않는다 |
| `account_id` | 정수 | `accounts.id`. 계정을 지우면 세션도 지워진다 |
| `created_ts` | 실수 | 로그인 시각. `auth.session_max_days` 의 기준 |
| `last_seen_ts`, `expires_ts` | 실수 | 마지막 사용 시각과 만료 시각. 세션을 쓰는 동안 1시간에 한 번 고친다 |
| `ip`, `user_agent` | 64자, 200자 | 로그인한 접속 주소와 User-Agent (넘는 부분은 자른다). 저장만 한다 |

- 세션은 계정마다 10개까지다. 넘으면 로그인할 때 오래된 것부터 지운다. 로그아웃, 비밀번호 변경(쓰던 세션만 남긴다)·재설정, 계정 삭제 때도 지운다.
- 만료된 행은 그 세션을 쓰려 할 때와 보존 정리(1시간마다) 때 지운다.

### 서버별 권한

`groups`:

| 열 | 형식 | 뜻 |
|---|---|---|
| `id` | 정수, 자동 증가 | 그룹 번호. 관리 API 경로(`/api/v1/admin/groups/{id}`)에 쓴다 |
| `name` | 64자, UNIQUE | 이름. 관리 API 는 대소문자를 가리지 않고 겹치지 않게 본다 |
| `note` | 200자 | 메모. 없으면 NULL |
| `builtin` | 참·거짓 | '전체' 그룹이면 참. 승인된 계정 모두가 구성원이라 `group_members` 행을 두지 않는다 |
| `created_ts` | 실수 | 만든 시각 |

`group_members`: `group_id`, `account_id`, `added_ts`(넣은 시각), `added_by`(넣은 관리자의 아이디, 32자).

`group_nodes`: `group_id`, `kind`(`gpu`·`storage`), `node_key`(식별자, 64자), `level`(`view`·`use`), `added_ts`, `added_by`. 수준만 바꾸면 `added_ts` 는 그대로다.

- 손으로 고쳐 `kind`·`level` 이 틀린 `group_nodes` 행은 읽을 때 경고(`group_nodes 행을 건너뛴다 …`)를 남기고 건너뛴다.
- 사용자의 로그인 계정 연결은 `users.account_id` 다. 계정을 지우면 NULL 이 된다.

### 스토리지 표

`storage_nodes`:

| 열 | 뜻 |
|---|---|
| `key` | 식별자 (`node_id`, 없으면 호스트명). 64자 |
| `hostname`, `display_name`, `seq` | 호스트명, 화면 이름(처음 보면 `Storage_n`), 처음 본 순서 (스토리지 노드끼리 센다) |
| `ip`, `boot_id`, `agent_version` | 마지막 보고의 값. `ip` 는 IP 로 읽히는 값만 두고 아니면 NULL 이다 |
| `first_seen`, `last_received_ts`, `last_measured_ts`, `clock_skew_s`, `conn_status` | `nodes` 와 같다 |
| `last_report` | 마지막 보고 전체 (`StorageReport` JSON). 재시작하면 이 값으로 노드를 비활성화 상태로 복원한다 |

- 행은 첫 보고, 호스트명·IP·부팅 ID·에이전트 버전이 바뀐 보고, 그 밖에는 `persist_interval_s`(30초)마다 쓴다. `conn_status` 는 tick 이 상태가 바뀐 것을 보면 쓴다.
- `last_report` 를 지금 스키마로 읽을 수 없으면 `storage_nodes 행 <식별자> 의 마지막 보고를 읽을 수 없다` 경고를 남기고 행의 열만으로 화면 이름·순번을 지킨다.

`storage_capacity_samples`:

| 열 | 뜻 |
|---|---|
| `node` | 노드 식별자 |
| `bucket_ts` | 5분 구간 시작 (300 의 배수) |
| `cap_id` | 용량 행. 볼륨은 마운트 위치, ZFS 풀은 `zfs:<풀>`. 260자 |
| `used_bytes`, `free_bytes` | 구간 안 마지막 보고의 값 |

`storage_io_samples`:

| 열 | 뜻 |
|---|---|
| `node`, `bucket_ts` | 위와 같다 |
| `read_bps`, `write_bps`, `rx_bps`, `tx_bps` | 디스크 읽기·쓰기 합, NIC 수신·송신 합의 구간 평균 (바이트/초). 값이 없는 보고는 빼고, 다 없으면 NULL |
| `samples` | 구간의 보고 수. 1시간 점으로 묶을 때의 가중치 |

- 원본 표와 집계 단계가 없다. 서버가 노드마다 열린 5분 구간을 메모리에 모았다가, 다음 구간의 보고가 오거나 tick 이 닫힌 구간(끝나고 `clock_skew_max_s` 가 지남)을 찾으면 쓴다. 서버를 끌 때도 열린 구간을 쓴다. 같은 구간을 다시 쓰면 덮어쓰므로, 같은 5분 안에 서버를 다시 켜면 그 구간은 다시 켠 뒤의 보고로 덮인다.
- DB 에 쓰지 못하면(연결 끊김) 구간을 메모리에 둔 채 다음에 다시 쓰고, 그때의 보고는 500 이다. DB 가 받지 않는 값(BIGINT 를 넘는 바이트 수, NUL 이 든 마운트 위치)이면 그 구간 전체를 버리고 `스토리지 노드 <식별자> 의 5분 버킷(<시각>)을 쓰지 못해 버린다: …` 경고를 남긴다.

`storage_watched_containers`:

| 열 | 뜻 |
|---|---|
| `node_key` | 스토리지 노드 식별자 |
| `name` | 컨테이너 이름. 128자. 다시 만들어 ID 가 바뀌어도 이어서 본다 |
| `added_ts`, `added_by` | 켠 시각과 관리자의 아이디 |

- 관리 API `PUT /api/v1/admin/nodes/{key}/watched-containers` 가 고치고(남는 이름의 켠 시각·사람은 그대로), 서버는 시작할 때 읽어 메모리에 둔다. 노드를 지우면 노드 행과 한 트랜잭션에서 지운다.
- 포트 현황은 표가 없다 (메모리만, 3장 '포트 현황').

### 터미널 접속 정보

`ssh_targets`:

| 열 | 뜻 |
|---|---|
| `kind`, `key` | 노드 종류(`gpu`·`storage`)와 식별자 |
| `host`, `port` | 관리자가 정한 SSH 주소(255자)와 포트. NULL 이면 보고된 IP, 22 |
| `host_key`, `fingerprint` | 관리자가 등록한 호스트 키(OpenSSH 공개 키 한 줄)와 그 지문(`SHA256:…`) |
| `key_seen_ts` | 키를 등록한 시각 |

- 호스트 키는 노드에 붙는다. 보고된 IP 나 관리자 주소가 바뀌어도 그대로이고, 다른 키를 내는 서버에는 접속하지 않는다.
- 주소·포트·키가 다 비면 행을 지운다. 노드를 지우면 함께 지운다.
- 노드 비밀번호는 어느 표에도 두지 않는다.

### 스키마 적용

- Alembic 은 쓰지 않는다. 서버가 시작할 때 `Base.metadata.create_all` 로 없는 표를 만들고, 이어서 `Repository._migrate` 가 빠진 열(`nodes.hostname`, `nodes.display_name`, `nodes.seq`, `gpu_samples.occupied`)과 인덱스를 더하고, 옛 `uq_session_key` 유일 제약과 `account_mappings` 표가 있으면 지운다. 따로 실행할 마이그레이션 명령은 없다. `runboard-server accounts` 도 DB 에 붙을 때 같은 일을 한다.
- 서버별 권한의 표 셋(`groups`, `group_members`, `group_nodes`)도 `create_all` 이 만들고, `users.account_id` 는 `_ADDED_COLUMNS` 가 `ADD COLUMN … REFERENCES accounts(id) ON DELETE SET NULL` 로 더하며 유일 인덱스 `uq_users_account` 는 인덱스 확인 단계가 만든다. 처음 뜰 때의 '전체' 그룹은 3장 '서버별 권한' 에 있다.
- 감시 대상 표(`storage_watched_containers`)도 `create_all` 이 만든다. 옛 DB 로 올리면 빈 표 하나만 생긴다. 보고의 새 필드(`containers`·`docker`·`listen_ports`)는 선택이라 옛 에이전트의 보고와 마지막 보고(`storage_nodes.last_report`)도 그대로 읽는다.
- 로그인·스토리지·터미널의 표 6개(`accounts`, `auth_sessions`, `storage_nodes`, `storage_capacity_samples`, `storage_io_samples`, `ssh_targets`)는 `create_all` 이 인덱스·외래 키와 함께 만든다. 기존 표는 바꾸지 않는다. 이 기능들이 없던 버전의 DB 로 올려 확인했다: 표 6개만 생기고 노드 이름·순번, 열린 작업·세션, 등록 정보·공지, 이력이 그대로 이어진다. 이전 버전으로 되돌려도 새 표는 무시된다.
- 올린 직후에는 계정이 없다. 가입한 계정을 올려 줄 관리자가 없으므로 첫 관리자를 만든다 (9장 '첫 관리자').
- 열 형식을 바꾸거나 열을 지우는 일은 하지 않는다. 그런 변경은 손으로 한다. DB 계정에는 표와 인덱스를 만들 권한이 있어야 한다.
- 등록 정보와 공지를 DB 에서 직접 고쳤다면 서버를 다시 시작한다. 노드 행(스토리지 노드 포함)은 관리 API 로만 고친다. 계정은 웹이나 `runboard-server accounts`(8장)로 고친다. CLI 가 고친 계정은 돌고 있는 서버가 5초 안에(세션 조회 캐시) 따르고, 열린 터미널은 다음 다시 보기(30초마다) 때 따른다.

### 쌓이는 양과 디스크

| 표 | 쌓이는 양 | 보존 (기본) |
|---|---|---|
| `gpu_samples` | GPU 마다 30초에 한 행 (하루 2,880행) | 7일 |
| `gpu_samples_5m` | GPU 마다 5분에 한 행 (하루 288행) | 90일 |
| `gpu_sessions`, `workloads` | 프로세스·GPU 쌍마다, 작업마다 한 행 | 끝난 뒤 365일 |
| `storage_capacity_samples` | 보고가 오는 동안 용량 행(볼륨·ZFS 풀)마다 5분에 한 행 (하루 288행) | 90일 (`agg_days`) |
| `storage_io_samples` | 보고가 오는 동안 스토리지 노드마다 5분에 한 행 (하루 288행) | 90일 (`agg_days`) |
| `auth_sessions` | 로그인마다 한 행. 계정마다 10개까지 | 만료되면 지운다 |
| `nodes`, `gpus`, `storage_nodes`, `ssh_targets`, `users`, `services`, `notices`, `accounts`, `groups`, `group_members`, `group_nodes` | 하나마다 한 행 | 지울 때까지 |

- 용량 행이 4개인 스토리지 노드 하나는 90일 동안 `storage_capacity_samples` 103,680행, `storage_io_samples` 25,920행을 쌓는다. `storage_nodes.last_report` 는 노드마다 마지막 보고 하나를 덮어쓴다 (가짜 수집기의 보고로 6 KB 쯤).

지운 자리는 PostgreSQL 이 다시 쓰지만 파일 크기는 바로 줄지 않는다. 줄이려면 `VACUUM FULL` 을 하는데, 표를 새로 쓰는 동안 그 표를 잠근다. 서버는 보고를 처리하면서 엔진 락을 잡은 채 `gpu_samples`·`gpu_sessions`·`workloads`·`nodes`·`gpus`·`storage_nodes`·`storage_capacity_samples`·`storage_io_samples` 에 쓰므로, 정리하는 동안 보고 처리와 화면 갱신이 멈출 수 있다. 사용이 적은 때 한다.

## 6. API

### 공통

- 경로는 모두 `/api/v1` 아래이고 본문은 JSON 이다. 시각은 epoch 초(실수)다.
- 에이전트 보고 두 경로는 에이전트 토큰(`Authorization: Bearer <토큰>`)으로 받고, 로그인이 필요한 경로는 로그인 세션(`Authorization: Session <세션 토큰>`, 아래 '인증')으로 받는다. 쿠키는 쓰지 않는다. 그래서 CSRF 토큰도 없다.

| 권한 | 경로 |
|---|---|
| 없음 | `POST /report`, `POST /storage/report` (에이전트 토큰), `GET /healthz`, `POST /auth/signup`, `POST /auth/login`, `POST /auth/logout` |
| 로그인 (대기자 포함) | `GET /auth/me`, `PUT /auth/me`, `PUT /auth/me/password` |
| 이용자 이상 | 조회, 이력, 스토리지, `GET /terminal/{kind}/{key}`, 터미널 WebSocket (세션 토큰은 헤더 대신 첫 메시지로 받는다). 그 계정이 볼 수 있는 노드의 것만 담는다 (3장 '서버별 권한') |
| 관리자 | `/admin/` 아래 전부 |

- 웹 파일과 FastAPI 의 `/docs`, `/redoc`, `/openapi.json` 은 로그인 없이 열린다. 역할과 세션은 3장 '로그인과 권한'.
- 속도 제한과 터미널의 브라우저 주소는 서버가 본 접속 주소로 판단한다. `X-Forwarded-For` 는 보지 않는다.
- 요청 본문은 보고 두 경로가 2 MiB, 나머지가 64 KiB 까지다. `Content-Length` 가 넘으면 읽기 전에, 없으면(청크 전송) 받은 양이 넘는 순간 413 이다. WebSocket 메시지는 하나에 64 KiB 까지다 (uvicorn `ws_max_size`).
- 모든 HTTP 응답(웹 파일 포함)에 `X-Frame-Options: DENY` 와 `Content-Security-Policy: frame-ancestors 'none'` 이 붙는다. 다른 사이트가 RunBoard 화면을 frame 에 넣지 못한다.

| 코드 | 뜻 |
|---|---|
| 200, 201, 204 | 성공, 만듦, 본문 없음 |
| 401 | 세션이 없거나 끝났다 (`로그인이 필요하다`). 로그인 요청에서는 아이디·비밀번호가 맞지 않다는 뜻이고, 보고에서는 토큰이 맞지 않다는 뜻이다 (`invalid node token`) |
| 403 | 역할이 모자라다. 대기자 (`승인 대기 중인 계정이다`), 관리자가 아니다 (`관리자만 할 수 있다`) |
| 404 | 대상이 없거나 그 계정이 보지 못하는 노드의 것이다 (`노드가 없다: <식별자>` 꼴. 둘은 같은 답이다) |
| 409 | 지금 상태와 맞지 않는다 (이미 있는 이름·아이디, 보고 중인 노드 삭제, 두 종류에 같은 식별자, 마지막 관리자, 대기자가 너무 많다, 동시에 고쳐 생긴 제약 위반) |
| 413 | 요청 본문이 한도를 넘었다 (`요청 본문이 너무 크다`) |
| 422 | 입력 검증 실패, DB 가 받지 않는 값(NUL 같은 제어 문자), 보고의 NaN·Infinity, 현재 비밀번호가 맞지 않다 |
| 429 | 로그인·가입·비밀번호 변경 시도가 너무 많다 (아래 '인증') |
| 500 | 서버 안에서 처리하지 못한 예외 |
| 502 | 노드의 호스트 키를 가져오지 못했다 (아래 '관리') |
| 503 | DB 없이 만든 앱(테스트용)에서 로그인, 이력 조회, 관리 쓰기 |

오류 본문은 `{"detail": …}` 다. pydantic 검증에 걸리면 `detail` 이 `[{"type", "loc", "msg", "input", "ctx"}]` 목록이고, 그 밖에는 문자열이다.

```json
{"detail": "로그인이 필요하다"}
{"detail": "다른 노드(fake02)가 이미 쓰는 이름이다: Server_1"}
{"detail": [{"type": "value_error", "loc": ["body", "text"], "msg": "Value error, 공지는 한 줄로 적는다. 줄바꿈은 넣지 않는다", "input": "a\nb", "ctx": {"error": {}}}]}
```

### 인증

로그인 세션을 만들고 쓰는 경로다. 역할, 세션 기한, 속도 제한의 동작은 3장 '로그인과 권한' 에 있다.

| 메서드·경로 | 권한 | 요청 본문 | 성공 | 오류 |
|---|---|---|---|---|
| `POST /api/v1/auth/signup` | 없음 | `login_id`, `password`, `name`, `affiliation`, `email`(선택) | 201 `{"account": <계정>, "token": "<세션 토큰>"}`. 대기자로 만들고 바로 로그인한다 | 409 `이미 쓰는 아이디다: <아이디>`, 409 `가입 신청이 너무 많다`, 422, 429 |
| `POST /api/v1/auth/login` | 없음 | `login_id`, `password` | 200 위와 같다. 대기자도 로그인한다 | 401 `아이디 또는 비밀번호가 맞지 않다`, 422, 429 |
| `POST /api/v1/auth/logout` | 없음 | | 204. 헤더의 세션을 지우고 그 세션으로 연 터미널을 닫는다. 세션이 없거나 맞지 않아도 204 | |
| `GET /api/v1/auth/me` | 로그인 | | 200 계정과 `pending_count`·`unassigned_count`(관리자에게만 대기자 수·미배정 노드 수, 아니면 null), `groups`(든 그룹 `id`·`name`, '전체' 는 빼고), `linked_user`(연결된 사용자 `username`·`display_name`, 없으면 null) | 401 |
| `PUT /api/v1/auth/me` | 로그인 | `name`, `affiliation`, `email`(선택) | 200 위와 같다 | 401, 422 |
| `PUT /api/v1/auth/me/password` | 로그인 | `current_password`, `new_password` | 204. 쓰던 세션만 남기고 그 계정의 다른 세션을 지운다 | 401, 422 `현재 비밀번호가 맞지 않다`·새 비밀번호 규칙, 429 |

| 필드 | 규칙 |
|---|---|
| `login_id` | 앞뒤 공백을 지우고 소문자로 바꾼다. 영문 소문자·숫자로 시작하고 영문 소문자·숫자·`.`·`_`·`-` 로 3~32자. 만든 뒤 바꿀 수 없다 |
| `password`, `new_password` | 8~128자. 아이디와 같을 수 없다 |
| `name` | 앞뒤 공백을 지운 1~64자 |
| `affiliation` | 앞뒤 공백을 지운 1~100자 |
| `email` | 선택. 128자 이하이고 `@` 가 있어야 한다. 빈 값은 null |

- 이름·소속·이메일에 제어 문자(탭 포함)를 넣으면 422 다.
- 로그인에서 아이디 규칙에 맞지 않는 아이디는 DB 에 묻지 않고 모르는 아이디처럼 401 이다 (지나치게 긴 값은 422). 모르는 아이디도 있는 아이디와 같은 사유이고 같은 시간이 걸린다.
- 세션 토큰은 가입·로그인 응답에 한 번만 나온다. 요청마다 `Authorization: Session <세션 토큰>` 으로 보낸다. 서버는 토큰의 SHA-256 만 둔다 (5장 '계정과 세션'). 기한, 계정당 세션 수, 조회 캐시는 3장 '로그인과 권한' 에 있다.
- `PUT /auth/me/password` 의 현재 비밀번호가 틀리면 401 이 아니라 422 다. 401 은 세션이 없다는 뜻이기 때문이다.
- 429 는 3장 '로그인과 권한' 의 제한에 걸렸다는 뜻이다. 로그인과 비밀번호 변경은 `로그인 시도가 너무 많다. 잠시 뒤 다시 한다`, 가입은 `가입 신청이 너무 많다. 잠시 뒤 다시 한다`(접속 주소마다 1시간에 50번) 다. 비밀번호 변경의 틀린 현재 비밀번호도 로그인 실패로 센다. 대기자가 100명이면 가입은 409 `가입 신청이 너무 많다` 다.

```json
{"account": {"id": 3, "login_id": "minsu", "name": "김민수", "affiliation": "KETI", "email": null, "role": "pending", "created_ts": 1793752200.0, "approved_ts": null, "approved_by": null, "last_login_ts": 1793752200.0}, "token": "<세션 토큰>"}
```

### 보고

| 메서드·경로 | 요청 | 응답 |
|---|---|---|
| `POST /api/v1/report` | 헤더 `Authorization: Bearer <토큰>`, 본문 `NodeReport` | 204. 401 `invalid node token`, 413 본문 2 MiB 초과, 422 본문 검증 실패 (토큰보다 먼저 본다), 422 NaN·Infinity, 500 DB 에 쓰지 못했다 |
| `POST /api/v1/storage/report` | 헤더 `Authorization: Bearer <토큰>`, 본문 `StorageReport` | 위와 같다 |

- 두 경로의 토큰 규칙은 같다 (3장 '보고 수신'). 토큰이 맞지 않으면 서버 로그에 `인증 실패: node=<호스트명>`(스토리지는 `인증 실패: storage node=<호스트명>`)이 남는다.
- JSON 의 `NaN`·`Infinity` 는 스키마를 지나므로 토큰을 본 뒤 따로 막는다 (422 `숫자 값에 NaN·Infinity 는 쓸 수 없다`).

보고 본문은 `common/runboard_common/schemas.py` 의 모델이다. 수집할 수 없는 값은 null 로 온다. 서버는 평균·최댓값·활동 판정에서 null 을 빼고 계산한다.

`NodeReport`: `schema_version`(정수, 기본 1), `node`(`NodeInfo`), `gpus`(`GpuReport` 목록), `errors`(`ReportError` 목록: `scope`, `item`, `code`, `message`. 2장 '실패 처리'), `containers`(`ContainerBrief` 256개까지, 선택), `listen_ports`(`ListenPort` 2048개까지, 선택). 뒤의 둘은 포트 현황이고 에이전트가 새로 읽은 보고에만 싣는다 (2장 '포트 현황'). null 은 이번 보고에서 읽지 않음, 빈 목록은 없음이다. 포트 합(컨테이너 포트 + 듣는 포트)이 2048 을 넘으면 422 다.

| 모델 | 필드 |
|---|---|
| `NodeInfo` | `name`(1~64자, `^[A-Za-z0-9._-]+$`), `node_id`(64자 이하, `^[A-Za-z0-9._:-]+$`, 선택), `ip`, `boot_id`(필수), `driver_version`, `cuda_version`, `agent_version`(필수), `measured_ts`(필수), `report_interval_s`(0 초과, 선택), `cpu_percent`, `mem_used_mb`, `mem_total_mb` |
| `GpuReport` | `index`(0 이상), `uuid`(필수), `name`, `mem_total_mb`, `mem_used_mb`, `util_gpu`·`util_mem`(0~100), `temp_c`, `power_w`, `power_limit_w`, `mig_enabled`(기본 `false`), `processes` |
| `ProcessReport` | `pid`(1 이상), `ppid`, `pgid`, `type`(`C`·`G`·`C+G`), `mem_used_mb`, `util_sm`(0~100), `exec_username`, `exec_uid`, `cmdline`(200자 이하), `proc_start_ts`, `container`(`id` 12자 이상, `name`, `image`, `labels`) |
| `ContainerBrief` | `id`(12~64자), `name`(1~128자), `image`(256자 이하), `state`(16자 이하), `network_mode`(64자 이하), `compose_project`·`compose_service`(128자 이하), `labels`(16개까지, 키 128자·값 256자 이하), `ports`(`PortBinding` 256개까지) |
| `PortBinding` | `host_ip`(64자 이하), `host_port`·`container_port`(1~65535), `protocol`(`tcp`·`udp`·`sctp`) |
| `ListenPort` | `address`(64자 이하), `port`(1~65535), `protocol`(`tcp`·`udp`), `uid`, `user`(32자 이하), `pid`, `command`(64자 이하), `container_id`(12~64자) |

스토리지 보고 본문은 `common/runboard_common/storage.py` 의 모델이다. 수집할 수 없는 값은 null 이고 사유는 `errors` 에 있다 (2장 '스토리지 에이전트'). 속도(`…_bps`, `…_iops`)는 직전 수집과의 차이로 구하므로 첫 보고에서는 null 이다. 바이트 수·개수·속도는 0 이상이다.

`StorageReport`: `schema_version`(정수, 기본 1), `node`(`StorageNodeInfo`), `volumes`(512개까지), `disks`(256), `arrays`(64), `nets`(64), `dirs`(256), `errors`(`ReportError`, 256), `containers`(`ContainerReport` 256개까지, 선택), `docker`(`DockerInfo`, 선택), `listen_ports`(`ListenPort` 2048개까지, 선택). 뒤의 셋이 null 이면 수집하지 않음, 빈 목록은 없음이다. 포트 합은 2048 까지다. 목록이 상한을 넘으면 422 다. 에이전트는 미리 잘라 내고 `errors` 에 (`node`, `limit`) 를 남긴다. 서버는 `errors` 의 글자를 200자에서 자른다.

| 모델 | 필드 |
|---|---|
| `StorageNodeInfo` | `name`(1~64자, `^[A-Za-z0-9._-]+$`), `node_id`(64자 이하, `^[A-Za-z0-9._:-]+$`, 선택), `ip`(64자 이하), `boot_id`(1~64자, 필수), `agent_version`(1~32자, 필수), `measured_ts`(필수), `report_interval_s`(0 초과, 선택), `os`·`kernel`(128자 이하), `uptime_s`, `cpu_percent`(0~100), `load_1m`, `mem_used_mb`, `mem_total_mb` |
| `VolumeReport` | `mount`(1~256자), `device`(256자 이하. ZFS 는 데이터셋 이름), `fstype`(32자 이하), `total_bytes`, `used_bytes`, `free_bytes`(일반 계정이 쓸 수 있는 남은 용량), `inodes_total`, `inodes_used`, `readonly` |
| `DiskReport` | `name`(1~64자), `model`·`serial`(128자 이하), `size_bytes`, `rotational`(`true` HDD, `false` SSD·NVMe), `read_bps`, `write_bps`, `read_iops`, `write_iops`, `busy_pct`(0~100), `temp_c`, `smart_health`(`passed`·`failed`), `power_on_hours`, `reallocated_sectors`(ATA 5), `pending_sectors`(ATA 197), `media_errors`(NVMe) |
| `ArrayReport` | `name`(1~64자), `kind`(`md`·`zfs`), `level`(32자 이하, RAID 수준), `state`(32자 이하), `healthy`, `size_bytes`, `used_bytes`(zfs), `devices`·`failed_devices`(128개까지, 이름 1~64자), `sync_action`(32자 이하), `sync_pct`(0~100) |
| `NetReport` | `name`(1~64자), `rx_bps`, `tx_bps`, `speed_mbps`, `up` |
| `DirUsage` | `path`(1~256자), `used_bytes`, `measured_ts`, `error`(200자 이하) |
| `ContainerReport` | `ContainerBrief` 에 `health`(`starting`·`healthy`·`unhealthy`), `created_ts`, `started_ts`, `finished_ts`, `exit_code`, `oom_killed`, `restart_count`, `restart_policy`(32자 이하), `mounts`(`ContainerMount` 32개까지), `cpu_pct`(코어 하나 = 100), `mem_used_bytes`, `mem_limit_bytes`, `read_bps`, `write_bps` 를 더한 것 |
| `ContainerMount` | `type`(16자 이하), `source`·`destination`(256자 이하), `name`(128자 이하), `readonly` |
| `DockerInfo` | `version`(32자 이하), `api_version`(16자 이하), `images_bytes`, `containers_bytes`, `volumes_bytes`, `build_cache_bytes`, `df_measured_ts` |

### 조회

전부 읽기 전용이고 메모리만 읽는다. 이용자 이상만 본다 (세션이 없으면 401, 대기자는 403). `GET /api/v1/healthz` 만 로그인 없이 본다. 응답에는 그 계정이 볼 수 있는 노드의 것만 담고, 보지 못하는 노드·작업·GPU 는 없는 것과 같은 404 다 (3장 '서버별 권한').

| 메서드·경로 | 매개변수 | 응답 |
|---|---|---|
| `GET /api/v1/overview` | | `generated_ts`, `summary`, `nodes`(대시보드 순서), `notices`(지금 보이는 공지) |
| `GET /api/v1/nodes` | | GPU 노드 목록 (overview 의 `nodes` 와 같다) |
| `GET /api/v1/nodes/{key}` | `key` 는 식별자 | 노드 하나. 404 `노드가 없다: <key>` |
| `GET /api/v1/workloads` | `owner`(username 또는 `_unknown`), `node`, `type`, `project`, `status`(`active`·`unknown`). 모두 선택 | `generated_ts`, `workloads`(열린 작업) |
| `GET /api/v1/workloads/{id}` | 작업 ID | 작업 하나와 열린 세션들. 끝난 작업도 404 `작업이 없다: <id>` |
| `GET /api/v1/users` | | `generated_ts`, `users` |
| `GET /api/v1/users/{username}` | username, 또는 소유자 미확인 묶음 `_unknown` | `generated_ts`, `user`, `workloads`. 404 `사용자가 없다: <username>` |
| `GET /api/v1/healthz` | | `{"status": "ok", "version": "<버전>", "nodes": <GPU 노드 수>}` |

| 모델 | 필드 |
|---|---|
| 노드 (`NodeOut`) | `key`, `display_name`, `hostname`, `node_id`, `ip`, `conn_status`, `last_received_ts`, `last_measured_ts`, `age_s`, `report_interval_s`, `boot_id`, `driver_version`, `cuda_version`, `agent_version`, `cpu_percent`, `mem_used_mb`, `mem_total_mb`, `clock_skew_s`, `clock_skew_flag`, `errors`, `gpu_count`, `free_gpu_count`, `gpus`, `access`(이 계정의 수준 `view`·`use`) |
| GPU (`GpuOut`) | `index`, `uuid`, `name`, `mem_total_mb`, `mem_used_mb`, `util_gpu`, `util_mem`, `temp_c`, `power_w`, `power_limit_w`, `mig_enabled`, `occupancy`, `activity`, `health`, `color`, `badges`, `workloads` |
| GPU 위 작업 (`WorkloadOnGpu`) | `workload_id`, `name`, `type`, `owner`, `owner_display`, `owner_source`, `owner_slot`(색 번호 0~7 또는 null), `service_name`, `project`, `status`, `started_ts`, `elapsed_s`, `mem_used_mb`, `util_sm`, `gpu_count`, `pids`, `exec_username`, `container_name`, `cmdline` |
| 작업 (`WorkloadOut`) | `id`, `key`, `node`, `node_display`, `type`, `name`, `owner`, `owner_display`, `owner_source`, `service_name`, `project`, `job`, `container_id`, `container_name`, `image`, `status`, `first_seen`, `last_seen`, `started_ts`, `elapsed_s`, `gpu_uuids`, `gpu_indexes`, `sessions` |
| 세션 (`SessionOut`) | `id`, `node`, `gpu_uuid`, `gpu_index`, `pid`, `proc_start_ts`, `exec_username`, `exec_uid`, `cmdline`, `proc_type`, `status`, `start_ts`, `last_seen_ts`, `end_ts`, `ended_reason`, `unknown_seconds`, `mem_used_mb`, `mem_max_mb`, `mem_gb_hours`, `util_sm`, `util_avg` |
| 사용자 (`UserOut`) | `username`(null 이면 소유자 미확인 묶음), `display_name`, `registered`, `color_slot`, `workloads`, `gpus`, `mem_used_mb`, `nodes`, `unknown_sessions` |

사용자 목록에는 열린 작업의 소유자와 작업이 없는 등록 사용자가 모두 나온다. GPU 수가 많은 순, 같으면 메모리가 많은 순, 그다음 이름 순이고, 소유자 미확인 작업이 있으면 미확인 묶음이 맨 뒤에 붙는다.

### 이력

DB 를 읽는다. 이용자 이상만 본다.

| 메서드·경로 | 매개변수 | 응답 |
|---|---|---|
| `GET /api/v1/nodes/{key}/history` | `range` = `24h`(기본) 또는 `7d` | `key`, `display_name`, `range`, `step_s`, `from_ts`, `to_ts`, `gpus`(`uuid`, `index`, `name`, `mem_total_mb`, `points`). 404 `노드가 없다: <key>` |
| `GET /api/v1/gpus/{uuid}/history` | `from`, `to` (epoch 초. 기본은 `to` 가 지금, `from` 이 그 24시간 전), `step` = `raw`·`5m`(기본)·`1h` | `gpu_uuid`, `step`, `points`. 404 `GPU 가 없다: <uuid>` |
| `GET /api/v1/storage/nodes/{key}/history` | `range` = `24h`(기본) 또는 `7d` | `key`, `display_name`, `range`, `step_s`, `from_ts`, `to_ts`, `capacity`, `io` (아래 '스토리지'). 404 `노드가 없다: <key>` |

- GPU 점(`points`)은 `ts`(구간 시작), `util_avg`, `util_max`, `mem_avg_mb`, `mem_max_mb`, `temp_max`, `power_avg`, `occupied_ratio` 다.
- 노드 이력은 `24h` 가 5분 점 288개, `7d` 가 1시간 점 168개다. 끝(`to_ts`)은 집계까지 끝난 마지막 경계이고, 데이터가 없는 칸도 null 점으로 채운 고정 격자다. 지금 보고에서 빠진 GPU 도 `gpus` 표에 있으면 나온다. 스토리지 이력도 같은 격자다.
- GPU 이력은 [`from`, `to`) 구간의 데이터가 있는 점만 돌려준다. `raw` 는 원본 샘플 그대로이고 24시간 이내만 된다 (넘으면 422). `from` 이 `to` 보다 앞이 아니면 422 다. `from`·`to` 는 0~4102444800(2100-01-01)이고 NaN·무한은 422 다.
- `range` 가 `24h`·`7d` 가 아니면 422 다.

### 스토리지

스토리지 노드의 조회 API 다. 이용자 이상만 보고, 그 계정이 볼 수 있는 노드만 담는다 (요약도 그 노드만 센다). 이력만 DB 를 읽고 나머지는 메모리를 읽는다. 보고 수신은 위 '보고', 건강·뱃지·용량 행의 판정은 3장 '스토리지 노드' 에 있다.

| 메서드·경로 | 매개변수 | 응답 |
|---|---|---|
| `GET /api/v1/storage/overview` | | `generated_ts`, `summary`, `nodes`(처음 본 순서), `notices`(GPU overview 의 `notices` 와 같은 목록) |
| `GET /api/v1/storage/nodes/{key}` | `key` 는 식별자 | 노드 하나. 404 `노드가 없다: <key>` |
| `GET /api/v1/storage/nodes/{key}/history` | `range` | 위 '이력' |

| 모델 | 필드 |
|---|---|
| 요약 (`StorageSummary`) | `nodes`, `nodes_offline`, `nodes_warn`, `nodes_crit`, `size_bytes`, `used_bytes`, `free_bytes`. 비활성화 노드도 마지막 값으로 센다 |
| 노드 (`StorageNodeOut`) | `kind`(늘 `storage`), `key`, `display_name`, `hostname`, `node_id`, `ip`, `conn_status`, `last_received_ts`, `last_measured_ts`, `age_s`, `report_interval_s`, `clock_skew_s`, `clock_skew_flag`, `boot_id`, `agent_version`, `os`, `kernel`, `uptime_s`, `cpu_percent`, `load_1m`, `mem_used_mb`, `mem_total_mb`, `size_bytes`·`used_bytes`·`free_bytes`(용량 행 합계), `used_pct`, `read_bps`·`write_bps`(디스크 합), `rx_bps`·`tx_bps`(NIC 합), `health`, `badges`, `errors`, `capacity`, `volumes`, `disks`, `arrays`, `nets`, `dirs`, `container_summary`(컨테이너를 수집하지 않으면 null), `containers`(상세에서만), `watched_missing`(상세에서만), `docker`, `port_count`, `ports_read_ts`, `ports`(상세에서만), `access`(이 계정의 수준) |
| 컨테이너 (`StorageContainerOut`) | `ContainerReport` 에 `launcher`(만든 계정), `watched`(감시 대상), `restarts_recent`(최근 10분에 늘어난 재시작 횟수), `flags`(이 컨테이너의 뱃지), `level`(`flags` 로 정한 건강) 을 더한 것 |
| 컨테이너 요약 (`StorageContainerSummary`) | `total`, `running`, `stopped`(실행 중이 아닌 것 모두), `watched`(감시 대상 수, 목록에 없는 것 포함), `watched_down`(실행 중임을 확인하지 못한 감시 대상 수), `flagged`(뱃지가 붙은 컨테이너 수) |
| 용량 행 (`StorageCapacityOut`) | `id`(볼륨은 마운트 위치, ZFS 풀은 `zfs:<풀>`), `label`(마운트 위치 또는 풀 이름), `kind`(`volume`·`zfs_pool`), `device`, `fstype`, `used_bytes`, `free_bytes`, `size_bytes`(used + free), `used_pct`, `inodes_pct`(볼륨만), `readonly`, `health` |
| 볼륨 (`StorageVolumeOut`) | `VolumeReport` 에 `used_pct`, `inodes_pct`, `health`, `containers`(그 볼륨의 경로를 마운트한 컨테이너 이름. 상세에서만) 를 더한 것 |
| 디스크·어레이 (`StorageDiskOut`, `StorageArrayOut`) | `DiskReport`·`ArrayReport` 에 `health` 를 더한 것. 어레이의 `level` 은 RAID 수준 그대로다 |
| 이력 (`StorageHistoryOut`) | `key`, `display_name`, `range`, `step_s`(300 또는 3600), `from_ts`, `to_ts`, `capacity`(`id`, `label`, `points`), `io`(점 목록) |
| 용량 점 | `ts`(칸 시작, 정수), `used_bytes`, `free_bytes`, `size_bytes`, `used_pct`. 칸의 마지막 값이다 (1시간 칸은 그 안의 가장 늦은 5분 구간) |
| 속도 점 | `ts`, `read_bps`, `write_bps`, `rx_bps`, `tx_bps`. 칸의 평균이다 (1시간 칸은 5분 구간의 보고 수로 가중) |

- 바이트는 정수, 속도는 바이트/초다. 사용률은 df 처럼 used/(used+free)·100 이고 크기가 0 이면 0 이다. 노드 `used_pct` 는 용량 행이 없거나 크기가 0 이면 null, 속도 합은 그 항목이 모두 null 이면 null 이다.
- `health` 는 `ok`·`warn`·`crit` 이다 (화면의 양호·주의·위험). `badges` 는 화면에 그대로 쓰는 한국어 글자다.
- `capacity` 는 볼륨(보고 순서) 다음에 ZFS 풀이고, `volumes` 에는 ZFS 데이터셋까지 보고 순서대로 나온다. `disks`·`arrays`·`nets`·`dirs` 도 보고 순서 그대로다.
- 이력의 `capacity` 에는 범위 안에 샘플이 하나라도 있는 용량 행만 `id` 순으로 나온다. 데이터가 없는 칸은 값이 null 인 점이다. 닫힌 구간은 다음 구간의 보고나 tick 이 쓰므로 그 사이에는 마지막 칸이 비어 있을 수 있다.
- 컨테이너 목록·감시 대상 중 없는 이름·포트 표·볼륨의 `containers` 는 노드 상세(`/nodes/{key}`)에서만 채운다. 개요는 5초마다 모든 노드를 읽으므로 요약(`container_summary`, `port_count`)만 싣는다. `containers` 는 보고 순서 그대로다.

### 포트

볼 수 있는 모든 서버의 포트 현황이다. 이용자 이상만 보고 그 계정이 볼 수 있는 노드만 담는다. 메모리만 읽는다. 줄의 규칙은 3장 '포트 현황' 에 있다.

| 메서드·경로 | 응답 |
|---|---|
| `GET /api/v1/ports` | `generated_ts`, `nodes`: 볼 수 있는 노드 전부. GPU 노드(대시보드 순서) 다음에 스토리지 노드(처음 본 순서) |

| 모델 | 필드 |
|---|---|
| 노드 (`PortNodeOut`) | `kind`(`gpu`·`storage`), `key`, `display_name`, `hostname`, `ip`, `conn_status`, `collected`(포트 스냅숏이 있는가. 옛 에이전트이거나 아직 읽지 않았으면 false), `read_ts`(읽은 시각, 에이전트 시계), `errors`(Docker·듣는 포트를 읽다 난 오류), `port_count`, `ports` |
| 줄 (`PortOut`) | `address`, `port`(호스트 포트), `protocol`, `scope`(`external`·`local`), `source`(`container`·`host`), `stopped`(멈춘 컨테이너가 잡아 둔 포트), `container_id`, `container_name`, `image`, `state`(컨테이너 상태), `container_port`, `network_mode`, `compose_project`, `compose_service`, `launcher`, `owner`, `owner_display`, `owner_source`, `user`(듣는 계정), `pid`, `command`(듣는 프로세스 이름) |

- GPU 노드 상세(`GET /api/v1/nodes/{key}`)에도 `port_count`, `ports_read_ts`, `ports`(포트 표), `ports_errors` 가 있다. 개요(`/overview`)에는 `port_count`·`ports_read_ts` 만 있고 `ports` 는 null, `ports_errors` 는 빈 목록이다.

### 터미널

노드의 로그인 셸을 브라우저에 잇는 API 다. 동작은 3장 '터미널', 설정은 4장 'runboard.yaml' 의 `terminal` 에 있다.

| 메서드·경로 | 응답 |
|---|---|
| `GET /api/v1/terminal/{kind}/{key}` | 200 접속 대상 `kind`, `key`, `display_name`, `host`, `port`, `fingerprint`, `available`, `reason`. 404 `노드가 없다: <key>` (보지 못하는 노드도). 보기 수준이면 `available` false, `reason` `이 서버의 터미널을 열 권한이 없다` |
| `GET /api/v1/terminal/{kind}/{key}/ws` (WebSocket) | 노드의 로그인 셸(PTY)과 잇는다 |

- `kind` 는 `gpu`·`storage` 다. 다른 값은 404 (WebSocket 은 4404)다.
- `host` 는 관리자 주소, 없으면 보고된 IP 다 (IP 가 아니면 null). `port` 는 관리자 포트, 없으면 22 다. `fingerprint` 는 등록한 호스트 키의 지문이다.
- `available` 이 `false` 면 `reason` 에 먼저 걸린 까닭 하나가 있다.

| `reason` | 조건 |
|---|---|
| `터미널을 쓰지 않도록 설정돼 있다` | `terminal.enabled: false` |
| `외부망에서는 터미널을 열 수 없다` | 요청한 브라우저의 접속 주소가 `terminal.allowed_clients` 밖이다 |
| `노드 주소가 없다` | 관리자 주소가 없고 노드가 IP 를 보고하지 않았다 |
| `보고된 주소를 쓸 수 없다` | 관리자 주소가 없고 보고된 주소가 IP 가 아니거나 `terminal.allowed_networks` 밖이다 |
| `호스트 키가 등록되지 않았다` | 관리자가 그 노드의 호스트 키를 등록하지 않았다 |

WebSocket 주소는 `ws://<서버>:55400/api/v1/terminal/<kind>/<key>/ws` 다. 브라우저는 WebSocket 에 헤더를 붙이지 못하므로 서버는 연결을 먼저 받고 첫 메시지의 세션 토큰으로 로그인을 본다.

| 방향 | 메시지 | 내용 |
|---|---|---|
| 브라우저 → 서버 | 글자 `{"type": "connect", "token", "username", "password", "cols", "rows"}` | 첫 메시지. 연결 뒤 10초 안에 한 번 보낸다. `token` 은 세션 토큰, `username`·`password` 는 노드 계정 |
| 브라우저 → 서버 | 바이너리 | 키 입력 그대로 |
| 브라우저 → 서버 | 글자 `{"type": "resize", "cols", "rows"}` | 창 크기 |
| 서버 → 브라우저 | 글자 `{"type": "status", "state": "connecting"}` | 검사를 다 지나 SSH 접속을 시작했다 |
| 서버 → 브라우저 | 글자 `{"type": "status", "state": "connected", "host", "port", "username", "fingerprint"}` | 로그인하고 셸을 열었다 |
| 서버 → 브라우저 | 바이너리 | 터미널 출력 (stderr 포함) |
| 서버 → 브라우저 | 글자 `{"type": "error", "message"}` | 실패 사유. 보낸 뒤 닫는다 |
| 서버 → 브라우저 | 글자 `{"type": "exit", "status"}` | 셸이 끝났다. `status` 는 종료 코드 |

- `username` 은 1~64자이고 공백·제어 문자가 없어야 한다. `password` 는 1~1024자다. `cols`·`rows` 는 정수(참·거짓 아님)이고 서버가 `cols` 10~500, `rows` 5~200 으로 맞춘다. 단말 종류는 `xterm-256color` 다.
- 글자 메시지는 JSON 객체여야 한다. 연결한 뒤 받는 글자 메시지는 `resize` 뿐이다.
- 실패하면 `error` 를 보낸 뒤 아래 코드로 닫는다. 검사 순서는 3장 '접속 순서' 에 있고, 막힌 접속은 노드에 닿지 않는다.

| 닫는 코드 | 언제 | `message` |
|---|---|---|
| 1000 | 셸이 끝났다 (`exit` 를 보낸 뒤) | |
| 4400 | 첫 메시지가 10초 안에 오지 않았다 | `접속 정보가 오지 않았다` |
| 4400 | 첫 메시지 형식이 틀렸다 (JSON 객체가 아니다, `type` 이 `connect` 가 아니다, 필드의 형식·길이가 틀리다), 연결한 뒤의 글자 메시지가 `resize` 가 아니다 | `잘못된 메시지다` |
| 4400 | SSH 계정에 SSH 가 받지 않는 글자(방향 표시 문자 등)가 있다. 노드에 보내기 전에 닫는다 | `SSH 계정에 쓸 수 없는 글자가 있다` |
| 4401 | 토큰이 없거나 맞지 않다 | `로그인이 필요하다` |
| 4401 | 연결한 뒤 세션이 끝났다 (로그아웃, 만료, 비밀번호 변경·재설정, 계정 삭제) | `로그인이 끝났다` |
| 4401 | DB 없이 실행 중이다 | `DB 없이 실행 중이라 로그인할 수 없다` |
| 4403 | 다른 사이트의 페이지가 열었다 (`Origin` 의 호스트[:포트]가 `Host` 와 다르다. `Origin` 이 없으면 보지 않는다) | `다른 사이트에서는 열 수 없다` |
| 4403 | 위 `reason` 의 다섯 경우 | `reason` 그대로 |
| 4403 | 대기자다 | `승인 대기 중인 계정이다` |
| 4403 | 연결한 뒤 대기자로 내려갔다 | `로그인이 끝났다` |
| 4403 | 첫 메시지를 기다리는 소켓이 접속 주소 하나에 4개, 모두 16개다. 계정의 터미널이 `max_per_account` 개, 서버 전체가 `max_total` 개다 | `터미널을 더 열 수 없다` |
| 4403 | 흐르는 10분의 SSH 인증 실패가 (계정, 노드) 하나에 3번, 노드 하나에 4번이다 | `접속 실패가 너무 많다. 잠시 뒤 다시 한다` |
| 4403 | 노드가 등록한 키와 다른 호스트 키를 냈다 (등록한 키를 읽을 수 없을 때도) | `호스트 키가 등록된 키와 다르다. 관리자가 키를 다시 등록해야 한다` |
| 4404 | 노드가 없다 (모르는 `kind` 포함) | `노드가 없다: <key>` |
| 1011 | 노드가 비밀번호를 거절했다 | `인증에 실패했다` |
| 1011 | 연결하지 못했다, `connect_timeout_s` 안에 인증까지 끝나지 않았다 | `연결할 수 없다` |
| 1011 | 셸을 열지 못했다 | `셸을 열 수 없다` |
| 1011 | 연결한 뒤 SSH 가 끊겼다, 셸이 종료 코드 없이 끝났다 | `연결이 끊겼다` |
| 1011 | 서버가 세션·노드를 조회하다 실패했다 | `서버 오류로 열 수 없다` |

- 브라우저가 먼저 닫으면 서버는 SSH 를 닫고 아무것도 보내지 않는다. 셸 출력이 끝나면 종료 코드를 2초까지 기다린다.
- 실패 한도에는 인증 결과를 기다리는 접속도 센다. 실패로 세는 것은 비밀번호를 보냈는데 인증되지 않은 접속이다 (비밀번호를 보낸 뒤의 `인증에 실패했다`, 보낸 뒤 끊기거나 시간이 다 된 `연결할 수 없다`). 비밀번호 처리, 실패 한도의 까닭, 세션이 끝날 때 닫히는 경우는 3장 '터미널' 에 있다.

| 항목 | 값 | 바꾸는 곳 |
|---|---|---|
| 첫 메시지 기다림 | 10초 | 고정 |
| 첫 메시지를 기다리는 소켓 | 접속 주소마다 4개, 모두 16개 | 고정 |
| 동시 터미널 | 계정마다 4개, 서버 전체 32개 | `terminal.max_per_account`, `terminal.max_total` |
| SSH 접속 시간 제한 | 10초 (TCP 연결·키 교환·인증) | `terminal.connect_timeout_s` |
| SSH 인증 실패 | (계정, 노드)마다 3번, 노드마다 4번 (흐르는 10분) | 고정 |
| 세션 다시 보기 | 30초 | 고정 |
| SSH keepalive | 30초 | 고정 |
| 메시지 크기 | 64 KiB | 고정 |
| 창 크기 | `cols` 10~500, `rows` 5~200 | 고정 |

### 관리

전부 `/api/v1/admin` 아래이고 관리자만 쓴다 (아니면 403 `관리자만 할 수 있다`). 등록 정보를 고치면 판정 규칙을 다시 만들고(3장 '등록 정보가 바뀌면'), 공지를 고치면 공지만 다시 읽는다. 계정 경로는 아래 '계정 관리'.

| 메서드·경로 | 요청 본문 | 성공 | 오류 |
|---|---|---|---|
| `GET /users` | | 200 사용자 목록 (색 순서) | |
| `POST /users` | `username`, `display_name`, `email`, `slack_id`, `aliases` | 201 사용자 | 409 이미 있는 이름·별칭, 422 |
| `PUT /users/{username}` | `display_name`, `email`, `slack_id`, `aliases` | 200 사용자 | 404, 409, 422 |
| `PUT /users/{username}/account` | `{"account_id": <계정 번호 또는 null>}` | 200 사용자. null 이면 연결을 끊는다 | 404, 409 `<사용자> 사용자에 이미 연결된 계정이다`, 422 `없는 계정이다: <번호>` |
| `DELETE /users/{username}` | | 204 | 404 |
| `PUT /user-order` | `{"usernames": [<사용자 전체를 새 순서로>]}` | 200 사용자 목록 | 409 목록이 지금 사용자 전체와 다르다 |
| `GET /services` | | 200 서비스 목록 (`id` 순 = 매칭 순서) | |
| `POST /services` | `name`, `match_exec_account`, `match_container_pattern`, `match_image_pattern`, `owner`, `idle_exempt` | 201 서비스 | 409 같은 이름, 422 규칙 없음·정규식 오류·등록되지 않은 담당자 |
| `PUT /services/{id}` | 위와 같다 | 200 서비스 | 404, 409, 422 |
| `DELETE /services/{id}` | | 204 | 404 |
| `GET /notices` | | 200 공지 전부 (기한 지난 것 포함) | |
| `POST /notices` | `text`, `level`, `until` | 201 공지 | 422 |
| `PUT /notices/{id}` | `text`, `level`, `until` | 200 공지 | 404, 422 |
| `DELETE /notices/{id}` | | 204 | 404 |
| `GET /nodes` | | 200 노드 요약 목록. GPU 노드(대시보드 순서) 다음에 스토리지 노드(처음 본 순서) | |
| `PATCH /nodes/{key}` | `{"display_name": "<새 이름>"}` | 200 노드 요약 | 404, 409 겹치는 이름, 422 |
| `DELETE /nodes/{key}` | | 204 | 404, 409 보고 중인 노드 |
| `PUT /nodes/{key}/ssh` | `{"host": <주소 또는 null>, "port": <포트 또는 null>}` | 200 노드 요약 | 404, 422 |
| `POST /nodes/{key}/ssh-key` | | 200 노드 요약 (`ssh_fingerprint` 에 등록한 지문) | 404, 502 `호스트 키를 가져오지 못했다: <사유>` |
| `DELETE /nodes/{key}/ssh-key` | | 204 | 404 |
| `PUT /nodes/{key}/watched-containers` | `{"names": [<컨테이너 이름>, …]}`. 256개까지, 이름 128자 이하, 앞의 `/` 는 떼고 같은 이름은 한 번 | 200 `{"names": [<이름 순>]}`. 감시 대상을 이것으로 바꾼다. 지금 목록에 없는 이름도 받는다 | 404 스토리지 노드가 없다 (GPU 노드도 404), 422 빈 이름·제어 문자 |
| `GET /groups` | | 200 그룹 목록. '전체' 그룹이 먼저, 그다음 이름 순 | |
| `POST /groups` | `name`, `note` | 201 그룹 | 409 같은 이름(대소문자 무시), 422 |
| `PUT /groups/{id}` | `name`, `note` | 200 그룹 | 404, 409 같은 이름·'전체' 그룹의 이름 변경, 422 |
| `DELETE /groups/{id}` | | 204. 구성원과 노드 배정도 지운다 | 404, 409 `'전체' 그룹은 지울 수 없다` |
| `PUT /groups/{id}/members` | `{"account_ids": [<계정 번호>…]}` (구성원 전부) | 200 그룹 | 404, 409 '전체' 그룹, 422 `없는 계정이다: <번호>` |
| `PUT /groups/{id}/nodes` | `{"nodes": [{"kind", "key", "level"}…]}` (노드 전부와 수준) | 200 그룹 | 404, 422 `노드가 없다: <식별자>`·같은 노드 두 번·틀린 수준 |
| `GET /agent-token` | | 200 `{"token": "<등록 토큰>"}`. 등록 토큰이 없으면 `null` | |

- 노드 요약 (`NodeBrief`): `kind`(`gpu`·`storage`), `key`, `display_name`, `hostname`, `node_id`, `seq`, `ip`, `gpu_count`(스토리지 노드는 0), `conn_status`, `last_received_ts`, `age_s`, `ssh_host`, `ssh_port`, `ssh_fingerprint`, `groups`. `ssh_host`·`ssh_port` 는 관리자가 정한 주소·포트(null 이면 보고된 IP·22), `ssh_fingerprint` 는 등록한 호스트 키의 지문(null 이면 등록 전)이다. `groups` 는 그 노드를 배정한 그룹(`id`, `name`, `level`)이고 비면 미배정이다.
- 노드 경로는 `?kind=gpu|storage` 를 받는다. 없으면 두 종류에서 찾고, 같은 식별자가 두 종류에 다 있으면(한 머신의 두 에이전트가 `node_id` 없이 같은 호스트명으로 보고) 409 `종류를 지정한다 (?kind=gpu|storage)` 다. `runboard-server nodes` 는 늘 `kind` 를 붙인다.
- 화면 이름은 종류를 가리지 않고 다른 노드의 화면 이름·식별자·호스트명과 겹칠 수 없다 (409 `다른 노드(<호스트명>)가 이미 쓰는 이름이다: <이름>`). 삭제는 비활성화 노드만 된다 (3장 '노드 식별과 등록').
- `PUT /nodes/{key}/ssh`: `host` 는 호스트명이나 IP 로 255자 이하이고 공백·제어 문자를 넣지 않는다. `:` 가 든 값은 IPv6 주소여야 하므로 `주소:포트` 는 422 다 (포트는 `port` 로). `port` 는 1~65535 의 정수다. 빈 값이나 null 은 보고된 IP·22 로 되돌린다. 등록한 호스트 키는 그대로 둔다.
- `POST /nodes/{key}/ssh-key`: 터미널과 같은 주소(관리자 주소, 없으면 `allowed_networks` 안의 보고된 IP)에 붙어 키 교환까지만 하고 자격 증명은 보내지 않는다. 받은 키와 지문을 등록하고 있던 키는 바꾼다. 실패 사유는 `응답이 없다`(`connect_timeout_s` 초과), `연결할 수 없다`, `SSH 서버와 키를 주고받지 못했다`, `서버가 호스트 키를 보내지 않았다`, `노드 주소가 없다`, `보고된 주소를 쓸 수 없다` 이고, 실패하면 등록한 키는 그대로다.
- `DELETE /nodes/{key}/ssh-key`: 등록한 키를 지운다. 다시 등록할 때까지 그 노드의 터미널은 열리지 않는다. 주소·포트는 남는다.
- 노드를 지우면 그 노드의 터미널 접속 정보(주소·키)와 그룹 배정도 지운다. 같은 식별자로 다시 등록돼도 옛 주소·키·권한을 이어받지 않는다.
- 그룹 (`GroupEntry`): `id`, `name`, `note`, `builtin`, `created_ts`, `member_ids`(구성원 계정 번호. '전체' 그룹은 빈 목록), `nodes`(`kind`, `key`, `level` 목록, 종류·식별자 순). 이름은 앞뒤 공백을 지운 1~64자, 메모는 200자 이하이고 둘 다 제어 문자를 넣지 않는다. `level` 은 `view`·`use` 이고 빠지면 `use` 다.
- `PUT /groups/{id}/members`·`/nodes` 는 목록 전부를 바꾼다 (빈 목록이면 비운다). 노드가 있는지는 노드 삭제와 같은 엔진 락 안에서 보고 쓴다. 고치면 권한 사본을 다시 읽고 열린 터미널이 바로 권한을 다시 본다.
- 사용자 (`UserEntry`) 에는 `account_id`(연결된 로그인 계정 번호, 없으면 null)가 있다. `POST /users`·`PUT /users/{username}` 이 받은 `account_id` 는 쓰지 않는다. 연결은 `PUT /users/{username}/account` 로만 바꾸고, 소유자 판정과 상관없어 열린 작업을 다시 판정하지 않는다.
- `GET /agent-token`: `auth.shared_token`(`RUNBOARD_SHARED_TOKEN` 이 있으면 그 값)이다. 웹 메뉴얼이 관리자에게 설치 명령의 `<등록 토큰>` 자리를 이 값으로 채운다.
- 404 사유는 `사용자가 없다: <이름>`, `서비스가 없다: <id>`, `공지가 없다: <id>`, `노드가 없다: <key>` 꼴이다.
- `PUT` 은 부분 수정이 아니다. 빠진 필드는 기본값이 된다 (공지의 `level`·`until` 은 `info`·기한 없음, 서비스의 `idle_exempt` 는 `true`, SSH 주소의 `host`·`port` 는 보고된 IP·22).
- 선택 문자열 필드는 앞뒤 공백을 지우고 빈 값은 null 로 저장한다. 다른 요청과 동시에 고쳐 DB 제약에 걸리면 409 `다른 요청과 겹쳤다 …` 다.

### 계정 관리

전부 `/api/v1/admin` 아래이고 관리자만 쓴다. 웹 관리 화면의 '계정' 탭이 이 경로를 쓴다. `runboard-server accounts`(8장)는 같은 규칙으로 DB 를 직접 고친다.

| 메서드·경로 | 요청 본문 | 성공 | 오류 |
|---|---|---|---|
| `GET /accounts` | | 200 계정 목록. 대기자가 먼저, 그다음 가입 순 | |
| `PATCH /accounts/{id}` | `role`, `name`, `affiliation`, `email`, `group_ids` 중 바꿀 것 | 200 계정 | 404 `계정이 없다`, 409 `관리자가 한 명은 있어야 한다`, 422 |
| `PUT /accounts/{id}/password` | `{"new_password": "<새 비밀번호>"}` | 204 | 404, 422 |
| `DELETE /accounts/{id}` | | 204 | 404, 409 `자기 계정은 지울 수 없다`, 409 `관리자가 한 명은 있어야 한다` |

- 계정 (`AccountOut`): `id`, `login_id`, `name`, `affiliation`, `email`, `role`(`pending`·`user`·`admin`), `created_ts`, `approved_ts`, `approved_by`, `last_login_ts`. `{id}` 는 이 `id` 다 (1~2147483647, 밖이면 422). 이 절의 응답에는 `group_ids`(든 그룹, '전체' 는 빼고)가 더 붙는다.
- `group_ids` 는 그 계정이 든 그룹 전부다. 역할과 같은 트랜잭션에서 바꾸므로 승인할 때 `{"role": "user", "group_ids": [3]}` 로 한 번에 보낸다. 대기자도 그룹에 넣을 수 있다 (승인 전에는 아무것도 보지 않는다). 없는 그룹이나 '전체' 그룹이면 422, null 도 422 다 (비우려면 빈 목록).
- `PATCH` 는 보낸 필드만 바꾼다. `email` 을 null 이나 빈 값으로 보내면 비운다. `role`·`name`·`affiliation` 의 null 은 422 다. 이름·소속·이메일 규칙은 위 '인증' 과 같다.
- 대기자를 이용자·관리자로 올리면 `approved_ts` 와 `approved_by`(올린 관리자의 아이디)를 채우고, 대기자로 내리면 비운다.
- 관리자는 한 명 이상 남아야 한다. 마지막 관리자를 내리거나 지우면 409 다. 여러 요청이 동시에 관리자를 내려도 관리자 행을 잠그고 세므로 한 명은 남는다.
- 역할을 바꿔도 그 계정의 세션은 그대로이고 다음 요청부터 새 역할로 본다. 대기자로 내리면 열린 터미널이 닫힌다.
- 비밀번호 재설정은 그 계정의 세션을 모두 지운다 (열린 터미널도 닫힌다). 새 비밀번호는 8~128자이고 아이디와 같을 수 없다.
- 계정을 지우면 그 세션과 그룹 구성원 자리도 지워지고, 그 계정에 이어진 사용자의 연결이 끊긴다. 가입 거절은 대기자 계정을 지우는 것이다.
- API 가 막는 자기 계정 일은 삭제뿐이다. 웹 '계정' 탭은 자기 줄의 역할 변경과 비밀번호 재설정도 막는다 (재설정은 자기 세션까지 지운다).

### 웹 파일과 그 밖의 경로

- `server.web_dist` 에 `index.html` 이 있으면 서버가 웹도 연다. `/assets/*` 는 정적 파일이고, 그 밖의 GET 은 `web_dist` 안에 그 파일이 있으면 그 파일을, 없으면 `index.html` 을 준다. 화면 주소는 웹이 해석한다.
- `api/` 로 시작하는 없는 경로는 404 JSON 이다. `web_dist` 밖의 파일은 주지 않는다. `index.html` 이 없으면 경고를 남기고 API 만 연다.
- 웹 파일은 로그인 없이 받는다. 로그인 화면을 그려야 하기 때문이고, 데이터는 API 가 막는다. 메뉴얼 화면이 쓰는 README 본문도 웹 묶음(`Manual-*.js`)에 들어 있어 누구나 받을 수 있다. 그래서 README 에는 실제 등록 토큰 대신 `<등록 토큰>` 을 적고, 관리자에게만 `GET /api/v1/admin/agent-token` 으로 채운다.

## 7. 웹 화면

웹 화면은 서버가 `/` 에서 함께 내보내는 React 단일 페이지 앱이다. 화면마다 주소가 있어 그대로 공유하거나 새로 고칠 수 있다. `/login` 밖의 화면은 로그인해야 보이고, 보이는 화면은 역할(대기자·이용자·관리자)에 따라 다르다. 시각은 브라우저의 시간대로 24시간제로 적고, 수집하지 못한 값은 `—` 로 적는다.

![화면과 주소, 이동 경로. /login 밖의 화면은 로그인과 승인을 거쳐야 보이고 /admin 은 관리자만 연다. 전체 포트(/ports)는 그림에 없다 (아래 표)](docs/img/web-routes.svg)

### 화면과 주소

| 주소 | 화면 | 들어가는 길 |
|---|---|---|
| `/login` | 로그인·회원가입. 헤더가 없다 | 로그인하지 않은 채 다른 주소를 열면 이리로 온다 |
| `/` | GPU 대시보드: 범례, 노드 카드, GPU 행 | 헤더의 로고·제목이나 `GPU 서버` 버튼 |
| `/gpus` | 전체 GPU 표 | 범례 줄의 `표로 보기`, 노드 상세의 `전체 GPU 표` |
| `/nodes/<식별자>` | 노드 상세: 정보, GPU 표, 작업 표, 포트 표, 이력 차트 | GPU 카드·표·작업 상세의 노드 이름, 관리 서버(노드) 탭 |
| `/users` | 사용자 목록 | 화면 안에 링크가 없다. 주소를 직접 연다 |
| `/users/<사용자 이름>` | 사용자 상세. `/users/_unknown` 은 소유자 미확인 작업 묶음 | GPU 행·작업 표의 소유자, 사용자 목록, 관리 사용자 탭 |
| `/workloads/<작업 ID>` | 작업 상세와 세션 표 | GPU 행·작업 표의 작업 이름 |
| `/storage` | 스토리지 대시보드: 요약 줄, 스토리지 노드 카드 | 헤더의 `스토리지` 버튼 |
| `/storage/<식별자>` | 스토리지 상세: 정보, 용량·볼륨·RAID·디스크·네트워크·디렉터리·컨테이너·포트 표, 이력 차트 | 스토리지 카드의 노드 이름과 `외 n개`, 관리 서버(노드) 탭 |
| `/ports` | 전체 포트: 볼 수 있는 모든 서버의 포트 표 | 헤더의 `포트` 버튼 |
| `/terminal/<종류>/<식별자>` | 노드 터미널 창. `<종류>` 는 `gpu` 또는 `storage`. 헤더가 없다 | 카드 머리의 터미널 아이콘, 노드 상세·스토리지 상세의 `터미널` 버튼 (새 창) |
| `/manual` | 메뉴얼: README.md 의 내용 | 헤더의 `메뉴얼` 버튼, `/users/_unknown` 의 안내 |
| `/admin` | 관리 | 헤더의 `관리` 버튼 (관리자에게만 보인다) |
| `/account` | 내 정보: 계정, 비밀번호 변경, 테마, 로그아웃 | 헤더 오른쪽 끝의 내 이름 |

| 역할 | 보이는 화면 |
|---|---|
| 로그인 전 | `/login` 만. 다른 주소를 열면 `/login?next=<그 주소>` 로 간다 (`/` 는 `next` 없이) |
| 대기자 | 어느 주소든 승인 대기 화면 (아래 '로그인과 가입') |
| 이용자 | `/admin` 을 뺀 전부. 헤더에 `관리` 버튼이 없고 `/admin` 을 열면 `권한이 없습니다.` 를 보인다 |
| 관리자 | 전부. 메뉴얼의 설치 명령에 등록 토큰이 채워지고, 터미널 창에서 호스트 키를 등록한다 |

역할과 권한의 규칙은 3장 '로그인과 권한' 에 있다. 이 밖의 주소는 `페이지가 없습니다.` 를 보인다 (`/terminal/` 아래에서 종류가 `gpu`·`storage` 가 아닐 때도 같다). 화면 상태는 주소의 쿼리 매개변수에 둔다 (바꿔도 방문 기록이 쌓이지 않는다).

| 매개변수 | 화면 | 값 |
|---|---|---|
| `q` | `/`, `/gpus`, `/storage`, `/ports` | 헤더 검색어 |
| `sort` | `/gpus`, `/ports` | 정렬 열. 앞에 `-` 를 붙이면 내림차순 (`?sort=-temp`). `/ports` 는 `node`·`port`·`owner` |
| `local` | `/ports` | `1` 이면 로컬 포트도 보인다 |
| `range` | `/nodes/<식별자>`, `/storage/<식별자>` | 이력 기간 `24h`(기본) 또는 `7d` |
| `tab` | `/admin` | `accounts`(기본), `users`, `services`, `nodes`, `notices` |
| `next` | `/login` | 로그인한 뒤 갈 주소. 이 사이트 안의 경로만 받고 아니면 `/` 다 |

### 헤더와 공지 배너

- 헤더: KETI 로고와 제목(누르면 `/`), 메뉴 버튼 `GPU 서버`·`스토리지`·`포트`·`메뉴얼`·`관리`(관리자에게만), 검색창, `연결된 노드 N / M`, 오른쪽 끝에 내 이름(누르면 내 정보). 로그인 화면·승인 대기 화면·터미널 창에는 헤더가 없다.
- 메뉴 버튼은 지금 화면이 속한 것이 accent 색으로 찬다. `/storage` 와 `/storage/<식별자>` 는 `스토리지`, `/ports` 는 `포트`, `/manual` 은 `메뉴얼`, `/admin` 은 `관리` 다. 내 정보에서는 메뉴 대신 내 이름이 굵어지고, 그 밖의 화면(`/`, `/gpus`, 노드·사용자·작업 상세, 없는 주소)은 `GPU 서버` 다.
- 대기 중인 가입 신청이나 미배정 노드가 있으면 `관리` 버튼에 그 둘을 더한 수가 호박색 칩으로 붙는다 (관리 `계정` 탭 이름에는 가입 신청 수, `서버(노드)` 탭 이름에는 미배정 노드 수가 붙는다). 관리자의 계정 정보를 60초마다 다시 읽어 맞춘다.
- `연결된 노드 N / M`: 스토리지 화면에서는 스토리지 노드, 그 밖의 화면에서는 GPU 노드의 수다. N 은 정상·지연, M 은 비활성화까지 센 수다. 헤더는 overview 를 하나만 읽고(스토리지 화면이면 `/api/v1/storage/overview` 5초, 그 밖에는 `/api/v1/overview` 1초) 공지 배너도 같은 응답으로 그린다.
- 검색: 검색어는 주소의 `?q=` 에 둔다. 전체 GPU 표와 전체 포트에서는 그 자리에서 거르고(정렬은 그대로), 스토리지 화면에서 치면 스토리지 대시보드로, 그 밖의 화면(메뉴얼·관리·내 정보 포함)에서 치면 GPU 대시보드로 간다.
  - GPU: GPU 한 장마다 노드의 화면 이름·호스트명·식별자와 그 GPU 의 작업 이름·소유자·실행 계정·컨테이너명·프로젝트·명령어를 대소문자 무시 부분 일치로 본다. 빈 GPU 는 노드 이름으로만 걸린다. 대시보드는 맞는 GPU 행만 남기고 맞는 행이 없는 카드는 숨긴다.
  - 스토리지: 노드의 화면 이름·호스트명·식별자와 볼륨(ZFS 데이터셋 포함)의 마운트 위치·장치를 같은 방식으로 보고, 맞지 않는 카드를 통째로 숨긴다.
  - 맞는 것이 없으면 `검색 결과가 없습니다.` 옆에 같은 검색어로 다른 대시보드를 여는 링크(`스토리지에서 찾기`, `GPU 서버에서 찾기`)가 붙는다.
- 공지 배너: 헤더 바로 아래, 공지마다 한 줄 (3장 '공지'). GPU·스토리지 화면 모두 같은 공지다. 앞에 `안내`(파랑)·`주의`(호박색) 칩, 기한이 있으면 끝에 `~ 11. 7. (토) 18:00 까지`. 기한이 지나면 다음 폴링 때 내려간다.

### 로그인과 가입

![로그인·회원가입 화면. 가운데 카드의 회원가입 탭에 값을 넣은 모습](docs/img/login.png)

`/login` 은 헤더 없이 가운데 카드 하나다. 위에 KETI 로고와 제목, 그 아래 `로그인`·`회원가입` 탭이 있다.

| 탭 | 칸 | 버튼 |
|---|---|---|
| 로그인 | 아이디, 비밀번호 | `로그인` |
| 회원가입 | 아이디(`영문 소문자·숫자 3~32자`), 비밀번호(`8자 이상`), 비밀번호 확인, 이름, 소속, 이메일(선택) | `가입 신청` |

- 칸의 규칙은 3장 '가입과 승인' 과 같고 서버가 다시 본다. 가입 칸에 친 대문자는 소문자로 바뀌고, 로그인할 때 아이디는 대소문자를 가리지 않는다.
- 비밀번호 확인이 다르면 브라우저가 `비밀번호가 서로 다릅니다.` 로 제출을 막는다. 서버가 거절하면 버튼 아래에 빨간 글자로 까닭이 나온다.

| 글 | 까닭 |
|---|---|
| `아이디 또는 비밀번호가 맞지 않다` | 없는 아이디이거나 비밀번호가 틀렸다 |
| `로그인 시도가 너무 많다. 잠시 뒤 다시 한다` | 로그인 실패가 쌓여 잠시 막혔다 (3장 '로그인과 권한') |
| `이미 쓰는 아이디다: <아이디>` | 가입 신청한 아이디가 이미 있다 |
| `가입 신청이 너무 많다` | 대기자가 100명이다. 관리자가 승인하거나 거절해 줄어들 때까지 받지 않는다 |
| `가입 신청이 너무 많다. 잠시 뒤 다시 한다` | 한 접속 주소의 가입 시도가 1시간에 50번을 넘었다 |

- 가입하면 그 자리에서 대기자로 로그인되어 승인 대기 화면을 본다. 로그인·가입에 성공하면 `?next=` 의 주소로 간다. 이미 로그인한 브라우저로 `/login` 을 열면 바로 그 주소로 보낸다.
- 받은 세션 토큰은 이 브라우저의 localStorage(`runboard.session`)에 두고 모든 `/api/v1` 요청에 `Authorization: Session <토큰>` 으로 붙인다 (6장 '인증'). 쿠키는 쓰지 않는다. 같은 브라우저의 탭은 토큰 하나를 같이 쓴다: 한 탭에서 로그아웃하면 다른 탭도 로그인 화면으로 가고, 다른 탭에서 새로 로그인하면 계정을 다시 읽는다. 어느 쪽이든 앞 계정으로 읽어 둔 데이터는 지운다.
- 어느 요청이든 401(세션이 없거나 끝남)을 받으면 토큰을 지우고 로그인 화면으로 간다 (`?next=` 에 보던 주소). 403 을 받으면 계정을 다시 읽어 바뀐 역할을 따라간다 (대기자가 되면 승인 대기 화면, 관리자에서 내려가면 `관리` 버튼이 사라진다).
- 처음 계정을 읽을 때 서버에 닿지 못하면 로그아웃으로 보지 않고 `서버에서 데이터를 가져오지 못했습니다: …` 와 `다시 시도` 버튼을 보인다.

#### 승인 대기 화면

대기자는 어느 주소를 열어도 로그인 화면과 같은 카드에 `승인 대기 중`, `<이름> · <소속>`, `로그아웃` 버튼만 본다. 계정을 15초마다 다시 읽으므로 관리자가 승인하면 다시 로그인하지 않아도 15초 안에 원래 화면이 열린다. 거절되면 계정과 세션이 지워져 다음 조회 때 로그인 화면으로 간다.

### 내 정보

`/account` 는 헤더 오른쪽 끝의 내 이름을 누르면 연다. 제목 줄 오른쪽에 `로그아웃` 버튼이 있고 그 아래 네 칸이 있다.

| 칸 | 내용 |
|---|---|
| 계정 | 아이디와 역할(보기만), 이름, 소속, 이메일(선택). `저장` 하면 버튼 옆에 `저장했습니다.` 가 2초 보이고 헤더의 이름도 바뀐다 |
| 서버 권한 | 보기만: 든 그룹('전체' 는 빼고. 없으면 `없음`, 관리자는 `관리자는 모든 서버를 봅니다`)과 연결된 사용자(`<사용자 이름> (<표시 이름>)`, 없으면 `없음`). 둘 다 관리자가 정한다 |
| 비밀번호 변경 | 현재 비밀번호, 새 비밀번호(`8자 이상`), 새 비밀번호 확인. `변경` 하면 `변경했습니다.` 가 보인다 |
| 테마 | `시스템 설정`(기본)·`라이트`·`다크`. 누르면 바로 바뀌고 이 브라우저에만 저장된다 (아래 '다크 모드와 화면 폭') |

- 아이디는 바꾸지 못한다. 역할은 관리자가 관리 `계정` 탭에서 바꾼다.
- 비밀번호를 바꾸면 이 브라우저의 로그인은 남고 이 계정의 다른 로그인은 모두 끝난다. 현재 비밀번호가 틀리면 `현재 비밀번호가 맞지 않다` 이고 로그인 실패로 센다. 여러 번 틀리면 `로그인 시도가 너무 많다. 잠시 뒤 다시 한다` 로 막힌다.
- `로그아웃` 은 서버의 이 세션을 지우고(요청이 실패해도 이 브라우저의 토큰은 지운다) 로그인 화면으로 간다. 이 세션으로 연 터미널도 닫힌다. 승인 대기 화면의 `로그아웃` 도 같다.

### GPU 대시보드

![GPU 대시보드. 노드 카드마다 GPU 한 장이 한 줄이고 행 색은 작업 소유자의 색이다](docs/img/dashboard.png)

| 자리 | 내용 |
|---|---|
| 범례 줄 | 지금 작업이 있는 사용자를 색 순서대로, 그런 작업이 있으면 `공용 서비스` 와 `소유자 미확인`, 끝에 늘 `빈 GPU`. 오른쪽 끝에 `표로 보기` |
| 카드 머리 | 화면 이름(누르면 노드 상세), 연결 상태, `마지막 보고 N초 전`, 터미널·접기·고정 버튼 |
| 요약 줄 | `<GPU 모델> ×<수> · 빈 GPU <수>`, 호스트명, IP, 드라이버 / CUDA, CPU, RAM, 에이전트 버전. 수집 오류가 있으면 `수집 오류 <개수>`, 시계 오차가 60초를 넘으면 `시계 오차` |
| GPU 행 | GPU 번호 순 (아래 'GPU 행') |

- 카드 최소 폭은 620 px, 본문 최대 폭은 1320 px 이라 넓은 화면에서 두 장까지 나란히 놓인다. 순서는 고정한 카드가 먼저, 나머지는 노드를 처음 본 순서다.
- 비활성화 노드의 카드는 흐리게 그린다. GPU 행에는 마지막 값과 작업이 남고 `미확인` 뱃지가 붙는다.
- 카드 머리의 터미널 아이콘은 그 노드의 터미널 창을 연다 (아래 '터미널 창'). 그 노드에 사용 수준일 때만 보인다 (3장 '서버별 권한').
- 카드는 볼 수 있는 노드만 나온다. 노드가 없으면 관리자에게는 `노드가 없습니다.`, 이용자에게는 `볼 수 있는 서버가 없습니다. 관리자에게 서버 권한을 요청합니다.` 를 보인다 (전체 GPU 표·스토리지 대시보드도 같다). 검색에 맞는 GPU 가 없으면 `검색 결과가 없습니다.` 와 `스토리지에서 찾기` 링크를 보인다.

### GPU 행

GPU 한 장이 한 줄이다: `[번호]`, 사용률 막대와 `%`, 메모리 막대와 `사용 / 전체 GB`(마우스를 올리면 `메모리 12 / 48 GB (25%)`), 온도 `°C`, 작업 칸. 작업이 없으면 초록 `FREE` 다. 사용률을 모르면 막대가 비고 툴팁이 `수집 불가` 다.

- 행은 행 색(아래)으로 왼쪽 테두리, 옅은 바탕, 두 막대를 칠한다. 소유자 미확인 행은 테두리가 점선이고 바탕이 빗금이다. 온도 경고면 온도 숫자가 굵은 주황이 되고 `온도` 뱃지가 붙는다.
- 작업 줄은 `■ [공용 서비스] 소유자 작업 이름 (GPU n장) 경과` 모양이고 전체 GPU 표의 `소유자·작업` 열도 같다. 소유자(표시 이름)를 누르면 사용자 상세, 작업 이름을 누르면 작업 상세로 간다. 소유자 툴팁은 `<사용자 이름> · 근거: <판정 근거>`(`라벨`, `컨테이너명 규칙`, `서비스 담당자`, `계정명`, `미확인`)이고 소유자 미확인이면 `미확인 · <실행 계정> @ <컨테이너명>` 이다. 작업 이름 툴팁은 명령어다.
- 경과는 가장 이른 프로세스 시작 시각부터 `45s`, `12m`, `3h 5m`, `2d 4h` 로 적는다. GPU 한 장에 작업이 여럿이면 먼저 시작한 작업부터 한 줄씩이다.
- 작업 줄은 늘 한 줄이다. 칸이 좁으면 작업 이름부터 `…` 로 줄이고, 그래도 넘칠 때만 소유자를 줄인다. 경과와 뱃지는 줄이지 않는다.

### 행 색과 범례

| 대상 | 색 |
|---|---|
| 관리 사용자 탭 목록의 앞 8명 | 사람마다 다른 범주색 8가지: 1 파랑, 2 주황, 3 청록, 4 노랑, 5 분홍, 6 초록, 7 보라, 8 빨강 |
| 9번째 이후 사용자, 등록되지 않은 소유자, 공용 서비스 | 중립 회색 |
| 소유자 미확인 | 중립 회색 빗금 |
| 빈 GPU | 초록 |

- 색 순서는 관리 사용자 탭의 목록 순서다. ↑/↓ 로 바꾸면 모든 화면의 색이 바로 바뀐다. 같은 사람은 노드가 달라도 같은 색이다.
- GPU 에 작업이 여럿이면 행 색은 소유자를 아는 개인·컨테이너 작업 → 소유자 미확인 작업 → 공용 서비스 순서로 고른 작업 하나의 색이다. 같은 단계에서는 먼저 시작한 작업이다.
- 색은 보조 수단이고 이름은 늘 색 옆에 적는다. API 의 GPU `color` 필드는 화면에서 쓰지 않는다.

### 뱃지

GPU 뱃지(`지연`, `낮은 활동`, `수집 불가`, `온도`, `수집 오류`, `미확인 소유자`, `미확인`)의 조건은 3장 'GPU 상태와 뱃지' 에 있다. 대시보드 GPU 행의 작업 칸 끝, 전체 GPU 표의 `뱃지` 열, 노드 상세 GPU 표의 `작업` 칸에 붙는다. 스토리지 노드의 뱃지는 아래 '스토리지 대시보드' 에 있다.

| 그 밖의 뱃지 | 자리 | 뜻 |
|---|---|---|
| `공용 서비스` (파랑) | 작업 줄, 작업 상세 제목 | 작업 유형. 작업 상세 제목에서는 `개인`·`컨테이너` 도 같은 모양이다 |
| `MIG` | 노드 상세·전체 GPU 표의 모델 옆 | MIG 가 켜진 GPU |
| `수집 오류 N`, `시계 오차` | 카드 요약 줄 | 노드의 수집 오류 항목 수. 노드 시계가 어긋나 서버가 수신 시각을 쓰는 중 (`시계 오차` 는 스토리지 카드와 스토리지 상세 제목 줄에도 붙는다) |
| `미등록` | 사용자 목록 | 관리 화면에 등록되지 않은 소유자 이름 |

### 카드 고정과 접기

- 카드 머리 오른쪽 끝의 접기(꺾쇠)와 고정(압정) 버튼이다 (그 앞이 터미널 아이콘). GPU 카드와 스토리지 카드가 같다. 고정한 카드는 맨 앞에 오고(전체 GPU 표의 순서에는 쓰지 않는다), 접은 카드는 머리와 요약 한 줄만 그린다. GPU 카드의 요약은 `GPU 8장`, `사용 중 6`, `빈 GPU 2`, `평균 사용률 39%`(검색 중이면 `검색 결과 n장` 도), 스토리지 카드의 요약은 `볼륨 N개`(용량 행 수), `<사용> / <크기>`, `디스크 N개`, 노드 뱃지다.
- 설정은 보는 사람의 브라우저 `localStorage` 에만 둔다. GPU 카드는 `runboard.pinned`·`runboard.folded`, 스토리지 카드는 `runboard.storage.pinned`·`runboard.storage.folded`(식별자가 GPU 노드와 겹칠 수 있어 따로 둔다)이고 값은 노드 식별자의 JSON 배열이다. 서버로 보내지 않으므로 다른 브라우저나 다른 사람에게는 영향이 없다. 같은 브라우저의 다른 탭은 바로 따라온다.
- 저장소가 막혔거나 가득 차면 그 탭에서만 기억한다. 노드를 지워도 저장된 식별자는 남아 같은 식별자가 다시 등록되면 그대로 적용된다.

### 노드 상세

![노드 상세. 정보 칸, GPU 표, 작업 표, 포트 표 아래에 GPU 마다 24시간 이력 차트가 있다](docs/img/node-detail.png)

- 제목 줄: 화면 이름, 호스트명, 연결 상태, `마지막 보고 N초 전`, `터미널` 버튼(아래 '터미널 창'). 정보 칸: 호스트명, 식별자, IP, 드라이버 / CUDA, 에이전트 버전, CPU, RAM, 부팅 ID(앞 8자리), 시계 오차, 보고 주기. 수집 오류가 있으면 `수집 오류·미지원 항목` 상자에 `<범위> <항목>: <코드> — <메시지>` 로 한 줄씩 적는다.
- `GPU` 표: 번호, 모델(MIG 면 `MIG`), 사용률, 메모리, 온도, 전력(현재 / 한도 W), 점유(`비어 있음`·`사용 중`·`서비스 상주`), 활동(`연산 중`·`낮은 활동`·`수집 불가`), 건강(`양호`·`온도 경고`·`수집 오류`), 작업(`<소유자> · <작업 이름> <메모리 GB>` 와 뱃지). 제목 옆에 `전체 GPU 표` 링크가 있다.
- `작업` 표: 이 노드의 열린 작업을 먼저 시작한 것부터. 작업(이름, 아래에 프로젝트), 유형, 소유자(이름과 판정 근거), GPU(`[0] [1]`), 상태, 경과, 메모리, 명령어.
- `포트` 표: 이 노드의 포트 현황 (아래 '포트' 의 표와 같고 로컬 포트도 보인다). 제목 아래에 `N초 전 읽음` 과 포트를 읽다 난 오류를 적는다. 포트를 읽지 않는 노드(옛 에이전트)는 이 표가 없다.

#### 이력 차트

`이력` 제목 옆의 `24시간`·`7일` 버튼으로 기간을 고른다 (`?range=`). 그 옆에 `5분 단위 · 11. 1. (일) 22:55 까지` 처럼 점 간격과 마지막 구간이 끝나는 시각을 적는다. GPU 마다 작은 차트가 하나씩 있고 세로축은 0~100% 하나에 세 계열을 그린다.

| 계열 | 모양 | 값 |
|---|---|---|
| 사용률 평균 | 파란 면 | 구간 안 원본 샘플의 GPU 사용률 평균 |
| 사용률 최대 | 파란 얇은 선 | 구간 안 원본 샘플의 GPU 사용률 최대 |
| 메모리 사용 비율 | 회색 선 | 구간 평균 메모리 사용량 / 전체 메모리 |

| 기간 | 점 간격 | 점 수 | 가로축 눈금 |
|---|---|---|---|
| 24시간 | 5분 | 288 | 6시간마다. 자정은 날짜로 |
| 7일 | 1시간 | 168 | 자정마다 날짜. 가로축이 280 px 이하로 좁으면 하루 걸러 적는다 |

- 차트 머리의 `평균 NN%` 는 기간 전체의 사용률 평균이다. 데이터가 없는 구간(노드나 서버가 꺼져 있던 때)은 0 이 아니라 끊긴 자리로 둔다. 기간을 바꾸는 동안은 앞 기간의 차트를 흐리게 둔다.
- 서버는 5분 구간이 끝나고 60초가 더 지나야 집계하므로 24시간 차트의 끝은 지금보다 1~6분 앞이다. 기간 안에 값이 하나도 없으면 `이력이 없습니다.`, GPU 가 없으면 `GPU 가 없습니다.` 를 보인다.
- 조작: 마우스를 올리면 그 구간의 세로선·점·툴팁(`11. 1. (일) 22:55~23:00`, 세 값, 메모리 GB)이 뜬다. 터치는 누른 구간의 툴팁이 뜨고 끌면 따라간다. 키보드는 Tab 으로 차트에 온 뒤 ←/→ 한 칸, Shift+←/→ 12칸, Home/End 처음·끝, Esc 닫기.

### 전체 GPU 표

![전체 GPU 표. 모든 노드의 GPU 를 한 표에 놓고 열 머리로 정렬한다](docs/img/gpus.png)

- 제목 옆에 `노드 N대 · GPU M장 · 빈 GPU K`, 검색 중이면 `검색 결과 n장 / 전체 M장`. 범례 줄은 대시보드와 같고 오른쪽 끝에 `카드로 보기` 가 있다.
- 열은 노드(정상이 아니면 연결 상태를 덧붙인다), `#`, 모델, 사용률, 메모리, 온도, 전력(`150 / 300 W`), 소유자·작업, 뱃지다. 행 색은 대시보드와 같고 비활성화 노드의 행은 흐리다.
- 기본 순서는 노드를 처음 본 순서, 그 안에서 GPU 번호 순이다. 열 머리를 누르면 그 열로 정렬하고(같은 열을 다시 누르면 방향 전환) `기본 순서` 버튼으로 지운다. 값이 없는 행은 늘 맨 뒤다. 글자는 한국어 순서로 비교하되 숫자는 수로 비교한다 (`Server_2` 가 `Server_10` 앞).
- 노드가 없으면 `노드가 없습니다.`, 검색에 맞는 GPU 가 없으면 `검색 결과가 없습니다.` 를 보인다.

| 열 | `sort` 값 | 정렬 기준 |
|---|---|---|
| 노드 | `node` | 화면 이름 |
| `#`, 모델, 사용률, 메모리, 온도, 전력 | `index`, `model`, `util`, `mem`, `temp`, `power` | 그 값 |
| 소유자·작업 | `owner` | 행 색을 정한 작업의 소유자 표시 이름 (판정 못 했으면 `미확인`). 빈 GPU 는 값 없음 |
| 뱃지 | `badges` | 뱃지 글자 |

### 사용자

- 사용자 목록(`/users`)은 열린 작업 기준의 사람별 점유다. 열은 사용자(색 견본, 표시 이름, 미등록이면 `미등록`), 작업 수, GPU 수, 메모리 점유, 노드, 미확인 세션 수다. 등록 사용자는 작업이 없어도 나오고, 소유자 미확인 작업이 있으면 맨 뒤에 `미확인` 줄이 붙는다. 순서는 6장 '조회' 와 같다.
- 사용자 상세(`/users/<사용자 이름>`)는 요약 칸(작업, GPU, 메모리 점유, 미확인 세션) 아래에 그 사람의 열린 작업 표를 둔다. `/users/_unknown` 에는 `소유자 지정 방법은 메뉴얼에 있습니다.` 안내(메뉴얼 링크)가 붙는다.

### 작업 상세

- 제목에 작업 이름, 유형 뱃지(`개인`·`컨테이너`·`공용 서비스`), 상태(`실행 중`·`미확인`). 정보 칸은 소유자(판정 근거), 노드, GPU, 시작(시각과 경과), 프로젝트 / 작업 라벨, 서비스, 컨테이너(이름과 ID 앞 12자), 이미지, 메모리 점유량 합계(열린 세션의 GB·시간 합)다.
- `세션` 표에는 열린 세션만 나온다. 열은 GPU, PID, 실행 계정, 상태, 시작, 메모리와 최대, GB·시간(미확인 구간 제외), 사용률과 평균, 미확인 시간, 명령어다. 먼저 끝난 프로세스의 세션은 화면에서 빠지고 DB 에만 남는다.
- 점유 시간은 연산 시간이 아니다. 세션이 모두 끝나 작업이 닫히면 그 주소는 `서버에서 데이터를 가져오지 못했습니다: 작업이 없다: <작업 ID>` 를 보인다 (11장 '판정과 표시').

### 스토리지 대시보드

![스토리지 대시보드. 노드 카드마다 용량 행, RAID·풀 줄, 디스크·컨테이너·포트·속도 줄이 있다](docs/img/storage.png)

스토리지 노드(2장 '스토리지 에이전트')마다 카드 하나다. 건강과 뱃지의 판정 규칙은 3장 '스토리지 노드' 에 있다.

| 자리 | 내용 |
|---|---|
| 요약 줄 | `스토리지 N대 · 사용 <사용> / <크기>`, 위험 노드가 있으면 `위험 n`(빨강), 주의 노드가 있으면 `주의 n`(주황). 비활성화 노드도 마지막 값으로 센다 |
| 카드 머리 | GPU 카드와 같다: 화면 이름(누르면 스토리지 상세), 연결 상태, `마지막 보고 N초 전`, 터미널·접기·고정 버튼 |
| 카드 첫 줄 | 호스트명, IP, CPU, RAM, 노드 뱃지, 시계 오차가 크면 `시계 오차` |
| 용량 행 | 건강이 나쁜 행부터 6줄까지 (아래) |
| RAID·풀 | 소프트웨어 RAID(md)와 ZFS 풀마다 이름, 수준, 상태, 건강(`양호`·`주의`·`위험`), 고장 장치(`고장 sdc1`, 빨강), 진행 중인 동기화와 진행률(`재동기화 12.3%`. 그 밖에 `복구`·`검사`·`수리`·`재구성`·`스크럽`·`리실버`) |
| 아래 줄 | `디스크 N개`, `최고 온도 NN°C`, `이상 N`(주의 디스크가 있으면 주황, 위험 디스크가 있으면 빨강), `컨테이너 N (중지 M)`(감시 대상이 멈췄으면 빨강, 뱃지가 붙은 컨테이너가 있으면 주황. 컨테이너를 수집하지 않으면 없다), `포트 N`(지금 밖에 연 포트 수), 노드 전체의 디스크 `읽기`·`쓰기`, 네트워크 `수신`·`송신` |

- 용량 행은 ZFS 가 아닌 볼륨마다 한 줄, ZFS 는 풀마다 한 줄이다 (데이터셋은 상세의 볼륨 표에만 있다). 마운트된 데이터셋 없이 zvol 만 쓰는 풀도 한 줄이다. 원격 파일시스템(NFS·SMB 등)은 없다. 칸은 이름(마운트 위치 또는 풀 이름), 장치·형식(`/dev/md0 · xfs`, 풀은 `ZFS 풀`), 막대, `사용 / 크기`, 사용률이다. 잘린 이름·장치는 마우스를 올리면 다 보인다.
- 순서는 위험, 주의, 양호 순이고 같은 건강이면 큰 것부터다. 6줄이 넘으면 `외 n개` 가 붙고 누르면 스토리지 상세로 간다. 용량 행이 없으면 `볼륨 없음` 이다.
- 막대 색은 그 행의 건강이다: 양호 accent(파랑), 주의 주황, 위험 빨강. 주의·위험 행은 사용률 숫자도 그 색으로 굵게 적는다. 읽기 전용이거나 inode 사용률이 용량 사용률보다 높아 색이 바뀐 행은 장치 칸 앞에 `읽기 전용`, `inode NN%` 를 적는다.
- 크기는 사용 + 남은 용량이라 예약 블록이 빠진다 (`df` 와 같다). 용량은 2진 단위(1 KB = 1024 B)이고 100 이상은 정수, 그 아래는 소수 한 자리다. 두 값의 단위가 같으면 앞 단위를 뺀다 (`19.9 / 21.8 TB`, `277 MB / 1.8 GB`). 사용률은 반올림하지 않고 버린다 (94.6% 는 `94%`). 주의·위험 임계값에 닿지 않은 값이 닿은 것처럼 보이지 않게 한다.
- 노드 뱃지는 빨강 `용량 부족`, `어레이 이상`, `디스크 고장`, `컨테이너 중지`, 주황 `용량 주의`, `읽기 전용`, `디스크 주의`, `디스크 온도`, `재시작 반복`, `컨테이너 이상`, `메모리 부족 종료`, `수집 오류`, 중립 `동기화 중` 이다. GPU 카드의 요약 줄에도 `포트 N` 이 있다.
- 비활성화 노드의 카드는 흐리게 그리고 마지막 값을 둔다.
- 검색은 위 '헤더와 공지 배너', 고정·접기는 위 '카드 고정과 접기' 에 있다. 노드가 없으면 `노드가 없습니다.`, 맞는 카드가 없으면 `검색 결과가 없습니다.` 와 `GPU 서버에서 찾기` 링크를 보인다.
- 5초마다 새로 읽는다. 스토리지 에이전트는 기본으로 10초마다 보고한다.

### 스토리지 상세

![스토리지 상세. 정보 칸, 용량·볼륨·RAID·풀·디스크·네트워크·디렉터리·컨테이너·포트 표 아래에 7일 이력 차트가 있다](docs/img/storage-detail.png)

- 제목 줄: 화면 이름, 호스트명, 연결 상태, `마지막 보고 N초 전`, `터미널` 버튼, 노드 뱃지, `시계 오차`. 정보 칸: 호스트명, 식별자, IP, OS, 커널, 가동 시간, 에이전트 버전, CPU, 부하(1분 평균), RAM, 부팅 ID(앞 8자리), 시계 오차, 보고 주기.
- 표는 행이 있을 때만 나온다 (용량 표는 비면 `볼륨이 없습니다.`). 사용률 칸은 건강 색 막대와 소수 한 자리 숫자다. 건강 칸은 `양호`(회색)·`주의`(주황)·`위험`(빨강) 뱃지다. `정상` 은 연결 상태에만 쓴다.

| 표 | 열 |
|---|---|
| 용량 | 카드의 용량 행 전부. 이름(읽기 전용이면 `읽기 전용`), 장치(풀은 `ZFS 풀`), 형식, 사용률, 사용, 남음, 크기(사용 + 남음), inode, 건강 |
| 볼륨 | 마운트된 볼륨 전부 (ZFS 데이터셋 포함). 마운트, 장치(ZFS 는 데이터셋 이름), 형식, 사용률, 사용, 남음(일반 계정이 쓸 수 있는 양, `df` 의 Avail), 전체(예약 블록 포함), inode, 건강, 컨테이너(그 볼륨의 경로를 마운트한 컨테이너. 그런 볼륨이 하나라도 있을 때만) |
| RAID·풀 | 이름, 종류(`md`·`ZFS`), 수준, 상태, 크기, 장치, 고장(빨강), 동기화(작업과 진행률), 건강 |
| 디스크 | 이름, 모델, 시리얼, 크기, 종류(`HDD`·`SSD`), 온도, SMART(`통과`·`실패`. 실패는 빨강), 읽기, 쓰기, 사용률, 사용 시간, 섹터·오류(ATA 는 `재할당`·`보류` 섹터, NVMe 는 `미디어 오류`), 건강 |
| 네트워크 | 이름, 연결(`연결됨`·`끊김`), 속도(`1 Gb/s`), 수신, 송신 |
| 디렉터리 | 에이전트 설정 `dir_usage_paths` 의 디렉터리를 du 로 잰 결과. 경로, 사용량, 잰 시각, 오류 (4장 '스토리지 에이전트 설정') |
| 컨테이너 | Docker 컨테이너 전부. 감시(관리자는 체크 상자, 이용자는 `감시`), 이름(아래에 compose `프로젝트/서비스`), 이미지, 상태(`실행 중`·`중지`·`재시작 중`·`일시 정지`·`만들기만 함`·`죽음`, 건강 검사 `정상`·`이상`·`확인 중`, 멈춘 것은 `(코드 N)`)와 그 아래 컨테이너 뱃지, 가동 시간(멈춘 것은 `N시간 전 종료`), 재시작(최근 10분에 늘었으면 `(10분 +N)`. 마우스를 올리면 재시작 정책), CPU(코어 하나 = 100%), 메모리(사용 / 한도), 디스크 읽기·쓰기, 포트(`8080→80`, 범위 `21000-21010`, 로컬 `127.0.0.1:5432`), 마운트(`호스트 경로 → 컨테이너 경로`, 두 개까지. 마우스를 올리면 전부), 만든 계정. 위험·주의가 먼저, 그다음 실행 중, 그다음 이름 순이다. 멈췄고 뱃지가 없는 줄은 흐리다. 목록에 없는 감시 대상은 맨 아래에 `목록에 없음`(Docker 를 읽지 못했으면 `확인하지 못함`)으로 남는다. 제목 아래에 Docker 버전과 이미지·쓰기 층·볼륨·빌드 캐시 용량, 잰 시각을 적는다 |
| 포트 | 아래 '포트' 의 표와 같다 (로컬 포트도 보인다) |
| 수집 오류 | 범위, 항목, 코드(`오류`·`권한 없음`·`미지원`), 내용. `미지원`(SMART 가 없는 장치 등) 줄은 흐리다 |

이력은 `이력` 제목 옆의 `24시간`·`7일` 버튼(`?range=`)과 점 간격·끝 시각 표시가 노드 상세와 같다. 차트는 용량 행마다 하나(용량 표 순서이고, 지금은 없지만 기간 안에 샘플이 있는 행은 뒤에 붙는다), 그 뒤에 `디스크 I/O` 와 `네트워크` 다.

| 차트 | 세로축 | 계열 | 머리 |
|---|---|---|---|
| 용량 행 | 0~100% | 사용률 (면과 선). 툴팁에 그 구간의 `사용 / 크기` 를 덧붙인다 | 이름, `최근 NN%` (기간 안 마지막 값) |
| `디스크 I/O` | 0 에서 기간 최댓값 이상의 가장 작은 1·2·5×10ⁿ MB/s 까지 (0.1 아래로는 내리지 않는다) | `읽기`(파랑)·`쓰기`(분홍) 선. 노드의 디스크 합 | 범례, `최대 <속도>` |
| `네트워크` | 〃 | `수신`(파랑)·`송신`(분홍) 선. 노드의 NIC 합 | 〃 |

- 용량은 구간의 마지막 값이고 속도는 구간 평균이다. 기간 안에 값이 하나도 없는 속도 차트는 그리지 않고, 그릴 차트가 없으면 `이력이 없습니다.` 를 보인다. 마우스·터치·키보드 조작은 노드 상세의 이력 차트와 같다.
- 노드는 5초, 이력은 60초마다 새로 읽는다.
- 감시 칸을 누르면 바로 `PUT /api/v1/admin/nodes/{key}/watched-containers` 로 저장하고 모든 화면을 다시 읽는다. 실패하면 표 위에 사유를 적는다.

### 포트

![전체 포트. 모든 서버의 포트를 한 표에 놓고 서버·포트·소유자로 정렬한다](docs/img/ports.png)

볼 수 있는 모든 서버(GPU·스토리지)의 포트 현황(`GET /api/v1/ports`)을 한 표에 놓는다. 줄의 규칙은 3장 '포트 현황' 에 있다.

| 칸 | 내용 |
|---|---|
| 서버 | 화면 이름 (누르면 노드 상세·스토리지 상세). 연결 상태가 정상이 아니면 점을 붙인다 |
| 호스트 포트 | 번호나 범위 (`8001-8003`) |
| 프로토콜 | `tcp`·`udp`·`sctp` |
| 범위 | `외부`(파랑)·`로컬` 뱃지와, 모든 주소가 아니면 묶인 주소 (`127.0.0.1`, `10.0.3.54`) |
| 컨테이너·서비스 | 컨테이너 이름과 compose `프로젝트/서비스`, 호스트 네트워크면 `호스트 네트워크`. 호스트 줄은 듣는 프로세스 이름(모르면 `호스트`)과 계정 |
| 이미지 | 컨테이너 줄만 |
| 컨테이너 안 포트 | 번호나 범위 |
| 소유자 | 표시 이름. 마우스를 올리면 근거(소유자 라벨·만든 계정·컨테이너명 규칙·공용 서비스 담당자·실행 계정·판정 못 함) |
| 상태 | 컨테이너 상태, 호스트 줄은 `열림`. 멈춘 컨테이너가 잡아 둔 포트는 흐리게 `중지 · 닫힘` |

- 같은 포트의 IPv4·IPv6(`0.0.0.0` 과 `::`, `127.0.0.1` 과 `::1`)는 한 줄로, 같은 컨테이너·프로세스·프로토콜·주소에서 호스트 포트와 컨테이너 포트가 함께 1씩 느는 줄은 범위 한 줄로 묶는다 (`web/src/ports.ts`).
- 기본은 `외부` 줄만 보이고 제목 옆 `로컬 포함`(`?local=1`)을 켜면 로컬 줄도 보인다. 요약은 `서버 N대 · 밖에 연 포트 M개`(카드의 `포트 N` 의 합)다.
- 헤더 검색(`?q=`): 숫자면 그 번호가 호스트 포트·범위·컨테이너 안 포트에 드는 줄이고, 이때는 로컬 줄도 보인다 (127.0.0.1 에 묶여 있어도 그 서버에서는 같은 번호를 못 쓴다). 숫자가 아니면 서버 이름·호스트명·식별자, 컨테이너 이름, 이미지, 소유자, 프로세스 이름, 계정, compose 이름, 주소에서 대소문자 무시 부분 일치로 찾는다.
- 열 머리 `서버`·`호스트 포트`·`소유자` 를 눌러 정렬한다 (`?sort=`, 다시 누르면 내림차순, `기본 순서` 로 되돌린다). 기본은 서버 순서(GPU 다음 스토리지), 그 안에서 포트 순이다.
- 제목 아래에 알릴 것이 있으면 적는다: 포트를 읽지 않는 서버(옛 에이전트), 5분보다 오래전에 읽은 서버(`오래된 목록`), 포트를 읽다 난 오류.
- 10초마다 새로 읽는다. 에이전트는 30초마다 읽는다.

### 터미널 창

![터미널 창. 위쪽 막대에 노드 이름, 연결 상태, 접속한 계정·주소, 연결 끊기 버튼이 있다](docs/img/terminal.png)

`/terminal/<종류>/<식별자>` 는 헤더 없이 위쪽 막대와 터미널만 그린다. 노드의 SSH 셸을 서버를 거쳐 연다 (3장 '터미널'). 이용자와 관리자가 쓴다. 이 창도 로그인 확인을 거치므로 로그인하지 않았으면 창이 로그인 화면이 되고, 로그인하면 터미널로 돌아온다. 대기자는 승인 대기 화면을 본다.

- 여는 곳: GPU·스토리지 카드 머리의 터미널 아이콘, 노드 상세·스토리지 상세 제목 줄의 `터미널` 버튼. 둘 다 그 노드에 사용 수준일 때만 보인다. 그냥 누르면 노드마다 이름이 정해진 작은 창(`runboard-terminal-<종류>-<식별자>`, 1000×640)을 연다. 그 창이 이미 열려 있으면 다시 읽지 않고 앞으로만 가져오므로 돌고 있는 SSH 가 끊기지 않는다. 팝업이 막혔거나 Ctrl·Shift·Alt·⌘ 를 누른 채 누르거나 가운데 버튼으로 누르면 보통 링크처럼 새 탭(창)으로 연다.
- 창 제목은 `<화면 이름> 터미널` 이다. 터미널 코드(xterm)는 따로 묶여(`Terminal-*.js`) 창을 처음 열 때 받는다.
- 먼저 접속 대상(`GET /api/v1/terminal/<종류>/<식별자>`)을 읽는다. 열 수 없으면 막대에 까닭만 보인다. 까닭은 먼저 걸린 하나다: 설정, 브라우저 주소, 권한, 노드 주소, 호스트 키 순 (3장 '터미널'). 까닭이 `호스트 키가 등록되지 않았다` 이면 관리자에게는 `호스트 키 등록` 버튼이 붙는다. 누르면 서버가 노드에서 키를 받아 등록하고(관리 서버(노드) 탭의 `등록` 과 같다) 막대에 `호스트 키 SHA256:…` 를 보인 뒤 접속 칸을 연다. 실패하면 `호스트 키를 가져오지 못했다: <까닭>` 이 빨갛게 나온다.
- 접속 칸: `SSH 계정`, `비밀번호`, `연결`. 비밀번호는 노드 계정의 것이다 (RunBoard 비밀번호가 아니다). SSH 계정 기본값은 이 RunBoard 계정으로 그 노드에 마지막으로 접속에 성공한 계정이고, 없으면 RunBoard 아이디다.
- `연결` 을 누르면 WebSocket(`/api/v1/terminal/<종류>/<식별자>/ws`, 페이지와 같은 호스트·포트)을 열고 첫 메시지로 세션 토큰·SSH 계정·비밀번호·터미널 크기를 보낸다 (6장 '터미널'). 비밀번호는 보낸 뒤 칸에서 지우고 어디에도 두지 않으며, 연결마다 한 번 노드로 간다. 접속에 성공한 SSH 계정은 RunBoard 계정·노드마다 localStorage(`runboard.terminal.users`)에 기억한다 (한 브라우저를 여럿이 쓸 수 있어 RunBoard 계정별로 둔다).
- 상태: `불러오는 중…` → `연결 중…`(노란 점) → `연결됨`(초록 점)과 `<SSH 계정>@<주소>:<포트>`(마우스를 올리면 호스트 키 지문), `연결 끊기` 버튼. 끝나면 회색 점과 함께 셸이 끝났으면 `종료 코드 N`(시그널이면 `시그널로 종료`), `연결 끊기` 를 눌렀으면 `연결 끊김`, 서버가 보낸 오류면 그 글(빨강)을 적는다. 오류 없이 서버와의 연결이 끊기면 빨간 `연결 끊김`, 소켓이 열리지도 않았으면 빨간 `연결 실패` 다.
- 키: `Ctrl+C` 는 고른 글이 있으면 복사, 없으면 셸로 가는 ^C 다. `Ctrl+V`(`Ctrl+Shift+V` 도)는 붙여 넣기다. 브라우저의 복사·붙여 넣기를 쓰므로 HTTP 에서도 되고, 한글 입력 상태에서도 같다. 그 밖의 키는 셸로 간다. 셸이 열리기 전에 친 글자는 버린다. 입력(붙여 넣기 포함)은 16 KiB 씩 나눠 보낸다.
- 크기: 창 크기를 바꾸면 0.1초 뒤 터미널을 창에 맞추고 행·열이 바뀌었을 때만 서버에 알린다 (서버는 열 10~500, 행 5~200 으로 자른다). 막대 높이는 접속 칸이 있을 때와 같아서 연결해도 행 수가 바뀌지 않는다.
- 화면: 터미널은 테마와 상관없이 늘 어둡고(셸 프로그램의 색이 어두운 바탕에 맞춰져 있다) 위쪽 막대만 테마를 따른다. 글꼴은 D2Coding(없으면 Noto Sans Mono CJK KR, 고정폭) 13 px, 스크롤백 5000줄이다.
- 닫기: 연결된 동안 창을 닫거나 새로 고치려 하면 브라우저가 한 번 묻는다 (셸의 Ctrl+W 를 잘못 누르기 쉽다). 창을 닫거나 다른 주소로 가면 연결을 끊고 서버가 SSH 를 닫는다.
- 다시 연결: 끝난 뒤에도 화면 글은 그대로 남고(복사된다) `다시 연결` 로 다시 연다. 다시 연결하면 앞 세션이 남긴 화면 모드(대체 화면, 마우스 보고 등)를 풀고 새 줄에서 시작한다 (글은 지우지 않는다).

서버가 닫는 코드와 막대의 글은 다음과 같다. 한도와 판정 조건은 3장 '터미널' 에 있다.

| 코드 | 막대의 글 | 창 |
|---|---|---|
| 1000 | `종료 코드 N`, `시그널로 종료` | 셸이 끝났다 |
| 1011 | `인증에 실패했다`, `연결할 수 없다`, `셸을 열 수 없다`, `연결이 끊겼다`, `서버 오류로 열 수 없다` | 그대로 둔다. `다시 연결` 로 다시 한다 |
| 4400 | `잘못된 메시지다`, `접속 정보가 오지 않았다` 등 | 접속 메시지가 형식에 맞지 않거나(SSH 계정에 쓸 수 없는 글자 등) 10초 안에 오지 않았다 |
| 4401 | `로그인이 필요하다`, `로그인이 끝났다` | 세션이 없거나 끝났다 (로그아웃, 만료, 비밀번호 재설정, 계정 삭제). 토큰을 지우고 로그인 화면으로 가며, 로그인하면 이 창으로 돌아온다 |
| 4403 | `외부망에서는 터미널을 열 수 없다`, `이 서버의 터미널을 열 권한이 없다`, `이 서버의 터미널 권한이 없어졌다`, `호스트 키가 등록되지 않았다`, `호스트 키가 등록된 키와 다르다. 관리자가 키를 다시 등록해야 한다`, `보고된 주소를 쓸 수 없다`, `터미널을 더 열 수 없다`, `접속 실패가 너무 많다. 잠시 뒤 다시 한다`, `승인 대기 중인 계정이다`, `다른 사이트에서는 열 수 없다` 등 | 계정을 다시 읽는다. 대기자가 됐으면 승인 대기 화면이 된다 |
| 4404 | `노드가 없다: <식별자>` | 그 노드가 없거나 이 계정이 보지 못한다 |

### 메뉴얼

`/manual` 은 레포 루트의 `README.md` 를 그대로 보여 준다. 빌드 때 Vite 가 README 본문을 문자열로 넣고(`?raw`), 화면은 `marked` 로 HTML 을 만들어 그대로 넣는다 (`web/src/pages/Manual.tsx`). README 를 고치면 웹을 다시 빌드해야 반영된다. 서버 이미지의 웹 빌드 단계는 `README.md` 와 `docs/img/` 를 함께 복사한다.

- README 의 그림 `docs/img/<파일>` 은 Vite 가 해시 이름의 자산(`/assets/`)으로 묶고 화면이 그 주소로 바꿔 넣는다. `docs/img/` 에 없는 그림은 깨진 그림으로 보인다.
- 화면에는 URL 을 적지 않는다. README 에서 `<!-- manual:hide -->` 줄부터 `<!-- /manual:hide -->` 줄까지는 메뉴얼에서 뺀다 (서버 주소 표와 `README_DEV.md` 안내가 그 안에 있다). 레포 안의 `.md` 로 가는 링크는 링크 없이 글자만 남는다.
- 코드 블록마다 오른쪽 위에 `복사` 버튼이 있다. 블록 내용을 끝 줄바꿈 없이 복사하고 1.5초 동안 `복사됨` 을 보인다. HTTP 라 클립보드 API 를 못 쓸 때는 숨긴 입력칸을 선택해 복사하고, 그것도 막히면 `복사 실패` 가 뜬다.
- README 의 설치 명령에는 토큰 자리에 `<등록 토큰>` 만 적는다. README 는 공개 레포에 있고, 서버는 빌드한 웹 파일(`/assets/*`)을 로그인을 보지 않고 내보내기 때문이다. 관리자가 메뉴얼을 열면 서버에서 등록 토큰(`GET /api/v1/admin/agent-token`, 값은 `auth.shared_token`)을 받아 코드 블록 안의 `<등록 토큰>` 을 그 값으로 바꿔 보인다 (`복사` 에도 들어간다). 이용자에게는 `<등록 토큰>` 그대로 보이고, `auth.shared_token` 이 없을 때도 그대로다. 그래서 토큰을 바꿔도 README 를 고치거나 웹을 다시 빌드하지 않는다 (9장 '등록 토큰 바꾸기').
- 변환한 HTML 을 걸러 내지 않으므로 README 에 적은 HTML 태그도 그대로 들어간다. 메뉴얼 묶음(`Manual-*.js`)은 따로 나뉘어 처음 열 때 받는다.

### 관리

![관리 화면. 사용자 탭의 추가 폼과 목록, 색 순서](docs/img/admin.png)

탭은 `계정`, `사용자`, `공용 서비스`, `서버(노드)`, `그룹`, `공지` 이고 주소의 `?tab=` 에 둔다. 관리자만 연다. `계정` 은 로그인 계정이고, `사용자`·`공용 서비스` 는 소유자 판정에 쓰는 등록 정보다 (사용자 이름은 호스트 계정명이고 로그인 아이디와 따로다). `그룹` 은 서버별 권한이다. 추가와 수정은 탭 위쪽 폼에서 하고(`*` 는 필수), 표의 `수정` 을 누르면 그 행의 값이 폼에 들어간다. `삭제` 는 확인 창을 거친다. 서버가 거절하면 빨간 글자로 이유가 나온다. 고친 뒤에는 모든 데이터를 다시 읽으므로 대시보드의 이름과 색도 곧바로 따라오고, 돌고 있는 작업은 다음 보고 때 다시 판정한다.

![관리 계정 탭. 대기자 줄이 맨 위에 있고 승인·거절 버튼이 붙는다](docs/img/admin-accounts.png)

| 탭 | 하는 일 |
|---|---|
| 계정 | 로그인 계정 목록. 아이디, 이름, 소속, 이메일, 역할, 그룹, 가입, 마지막 로그인. 대기자 줄이 맨 위이고 그다음 가입 순이다. 60초마다 새로 읽는다. 대기 중인 신청이 있으면 탭 이름에 수가 붙는다 (`계정 2`) |
| 사용자 | 추가·수정·삭제와 색 순서(↑/↓). 별칭 칸은 쉼표나 공백으로 나눈다. 사용자 이름은 바꾸지 못하므로 새 이름으로 추가하고 원래 사용자를 지운다. 삭제 확인 창은 담당자가 비워질 서비스 수를 알려 준다. `로그인 계정` 칸에서 그 사람의 RunBoard 계정을 고르면 바로 잇는다 (`—` 는 끊는다). 다른 사용자에 이어진 계정은 `— <사용자 이름>` 이 붙고 고르지 못한다 |
| 공용 서비스 | 이름, 실행 계정, 컨테이너명 패턴·이미지 패턴(정규식, 부분 일치), 담당자. 여러 서비스가 맞으면 표에서 위에 있는 서비스가 이긴다. 담당자 `없음` 은 담당자를 두지 않는다는 뜻이고, 그때 소유자는 3장의 규칙대로 찾는다. 유휴 예외(`idle_exempt`)는 화면에 없고 늘 `true` 로 저장한다 |
| 서버(노드) | 미배정 노드가 맨 위, 그다음 GPU 노드와 스토리지 노드. 종류(`GPU`·`스토리지`), 화면 이름(누르면 노드 상세·스토리지 상세), 식별자(에이전트의 `node_id`. 없으면 `—` 이고 그때 식별자는 호스트명이다), 호스트명, IP, SSH 주소, 호스트 키, 그룹(배정한 그룹. 보기 수준이면 `(보기)` 가 붙는다. 없으면 주황 `미배정` 이고 누르면 `그룹` 탭으로 간다), 상태, 마지막 보고. 미배정 노드가 있으면 탭 이름에 수가 붙는다. 10초마다 새로 읽는다. `이름 변경` 은 표 안에서 바로 고치고 `삭제` 는 비활성화 노드에만 켜진다. 같은 일을 `runboard-server nodes` 로도 한다 (8장 'runboard-server nodes') |
| 그룹 | 서버별 권한 (3장 '서버별 권한'). 위쪽 폼에 이름(`*`)·메모, 구성원(관리자를 뺀 계정의 체크 목록. 대기자는 `대기자` 칩), 서버(노드마다 `없음`·`보기`·`사용` 선택. 미배정 노드는 `미배정` 칩)가 있다. 표는 그룹, 메모, 구성원('전체' 그룹은 `승인된 계정 모두`), 서버(보기 수준은 `(보기)`)다. '전체' 그룹은 맨 위에 `기본` 칩이 붙고, 이름·구성원을 고치지 못하며 `삭제` 가 없다 |
| 공지 | 내용, 수준(`안내`·`주의`), 표시 기한(이 브라우저의 시간대, 2099-12-31 23:59 까지. 비우면 지울 때까지). 표의 `상태` 열은 `표시 중` 또는 `만료` 다 |

![관리 그룹 탭. 비전팀을 수정하는 중이라 폼에 구성원과 서버별 수준이 채워져 있다](docs/img/admin-groups.png)

계정 탭:

- 그룹 칸은 든 그룹(없으면 `없음`)이고, 누르면 그룹 체크 목록이 펼쳐져 고를 때마다 바로 저장된다 (목록 밖을 누르면 접힌다). '전체' 그룹은 목록에 없다. 대기자도 고를 수 있으므로 승인하기 전에 그룹을 정한다. 관리자 줄은 `모든 서버` 다.
- 대기자 줄에는 `이용자로 승인`, `관리자로 승인`, `거절` 버튼이 있다. 승인하면 그 사람의 화면이 15초 안에 열린다. `거절` 은 확인 창(`<이름> (<아이디>) 가입 신청을 거절합니다.`) 뒤 그 계정을 지운다.
- 승인한 계정은 역할 칸(`대기자`·`이용자`·`관리자`)에서 역할을 바꾼다. 관리자로 바꾸거나 관리자로 승인할 때는 확인 창(`<이름> (<아이디>) 계정을 관리자로 바꿉니다.`)이 뜬다.
- 역할을 바꿔도 그 사람의 로그인은 남는다. 그 사람의 화면은 승인이면 15초 안에, 권한이 줄면 다음 조회가 받는 403 으로, 관리자로 오르면 계정을 다시 읽을 때(30초가 지난 뒤 탭이 다시 보이거나 새로 고칠 때) 새 역할을 따라간다. 대기자로 내리면 그 사람이 열어 둔 터미널이 닫힌다.
- `비밀번호 재설정` 을 누르면 그 줄에 새 비밀번호 칸(8~128자)과 `저장`·`취소` 가 나온다. 저장하면 `재설정했습니다.` 가 2초 보이고 그 계정의 로그인이 모두 끝난다. `삭제` 는 확인 창 뒤 계정과 그 세션을 지운다.
- 자기 줄은 역할·`비밀번호 재설정`·`삭제` 가 꺼져 있다 (자기 비밀번호는 내 정보에서 바꾼다). 마지막 관리자는 내리거나 지울 수 없다 (`관리자가 한 명은 있어야 한다`). 오류는 탭 위에 한 줄로 나온다.

서버(노드) 탭의 터미널 칸:

- `SSH 주소`: 터미널이 접속할 주소다. 비우면 보고된 IP 의 22번 포트이고 칸의 흐린 글자가 그 값이다. `주소`, `주소:포트`, 포트만 바꿀 때는 `:2222` 로 적는다. IPv6 는 그대로 적거나 `[주소]:포트` 로 적는다. 고치면 칸 옆에 `저장`·`취소` 가 나오고 Enter 로 저장, Esc 로 되돌린다. 포트가 1~65535 의 수가 아니면 `포트는 1~65535 사이의 숫자입니다.` 다. 보고된 IP 를 쓸 수 없는 노드(`보고된 주소를 쓸 수 없다`)는 주소를 적는다 (3장 '터미널').
- `호스트 키`: `등록` 을 누르면 서버가 SSH 주소로 노드에 붙어 지금의 호스트 키를 받아 등록한다. 키 교환까지만 하고 계정·비밀번호는 보내지 않는다. 등록하면 지문 앞 16자와 `…`(마우스를 올리면 전체), `초기화` 버튼이 보인다. 실패하면 `호스트 키를 가져오지 못했다: <까닭>` 이 탭 위에 나온다. `초기화` 는 확인 창 뒤 키를 지우고, 다시 등록할 때까지 그 노드의 터미널은 열리지 않는다. 등록한 지문은 노드에서 맞춰 본다 (9장 '터미널 운영').
- 노드를 지우면 그 노드의 SSH 주소와 호스트 키도 함께 지운다.

### 새로 고침

| 데이터 | 주기 | 쓰는 곳 |
|---|---|---|
| `/api/v1/overview` | 1초 | GPU·메뉴얼·관리·내 정보 화면의 헤더와 공지 배너, GPU 대시보드, 전체 GPU 표, 관리 공지 탭의 상태 열 |
| `/api/v1/storage/overview` | 5초 | 스토리지 화면의 헤더와 공지 배너, 스토리지 대시보드 |
| 노드·사용자·작업 | 1초 | 노드 상세, 사용자 화면, 작업 상세 |
| 스토리지 노드 | 5초 | 스토리지 상세 |
| 노드 이력, 스토리지 이력 | 60초 | 이력 차트 |
| 내 계정 (`/api/v1/auth/me`) | 대기자 15초, 관리자 60초. 이용자는 주기 없이 30초가 지난 뒤 탭이 다시 보일 때와 403 을 받았을 때 | 로그인·승인 확인, 헤더의 이름, `관리` 의 가입 신청 수 |
| 관리 계정 목록 | 60초 | 관리 계정 탭 |
| 관리 노드 목록 | 10초 | 관리 서버(노드) 탭 |
| 관리 목록 (사용자·공용 서비스·공지) | 탭을 열 때, 고친 뒤, 브라우저 탭이 다시 보일 때 | 관리 화면 |
| 터미널 접속 대상 | 창을 열 때, 10초가 지난 뒤 창이 다시 보일 때, 호스트 키를 등록한 뒤 | 터미널 창 |
| 등록 토큰 | 관리자가 메뉴얼을 열 때. 60초 안에는 다시 읽지 않는다 | 메뉴얼의 설치 명령 |

- 유휴 GPU 노드는 30초, 스토리지 노드는 10초마다 보고하므로 그 카드의 값은 그 간격으로 바뀐다. 브라우저 탭이 가려져 있으면 폴링을 멈추고 다시 보이면 바로 읽는다.
- 조회는 연결 실패와 5xx 에만 바로 한 번 더 시도한다. 4xx(없는 대상, 권한 없음 등)는 다음 폴링 때까지 다시 하지 않는다. 내 계정 조회는 연결 실패에만 세 번 더(1·2·4초 뒤) 시도한다. 그래도 실패하면 본문 자리에 `서버에서 데이터를 가져오지 못했습니다: <이유>` 가 뜨고(서버에 닿지 못하면 이유는 `서버에 연결할 수 없습니다.`), 헤더와 공지 배너는 마지막 값을 둔다. 폴링하는 화면은 서버가 돌아오면 저절로 다시 그린다.

### 다크 모드와 화면 폭

테마는 기본으로 OS·브라우저의 밝기 설정(`prefers-color-scheme`)을 따르고, 내 정보의 `테마` 에서 `라이트`·`다크` 로 고정한다. 선택은 localStorage 키 `runboard.theme` 에 저장되고(`시스템 설정` 이면 지운다), CSS 는 `<html data-theme="dark">` 일 때만 다크 색을 쓴다 (`web/src/prefs.ts`). `index.html` 의 인라인 스크립트가 같은 규칙으로 CSS 보다 먼저 적어 첫 화면이 밝게 깜빡이지 않는다. 같은 브라우저의 다른 탭도 바로 따라오고, `시스템 설정` 이면 OS 설정이 바뀔 때 따라간다. 브라우저 창 색(`theme-color`)도 테마에 맞춘다. 다크 모드에서는 어두운 바탕에 맞춘 사용자 색 8가지를 같은 순서로 쓴다. 터미널 창의 터미널은 늘 어둡다.

| 폭 | 바뀌는 것 |
|---|---|
| 창 약 1300 px 이상 | 대시보드 카드(GPU·스토리지)가 두 장씩 나란히 놓인다 |
| 창 700 px 이하 | 카드가 한 줄에 한 장. GPU 행의 온도를 숨기고 작업 줄을 아래로 내린다. 스토리지 용량 행은 이름·장치 줄과 막대·사용량 줄의 두 줄이 된다. 넓은 표는 칸 안에서 줄을 바꾸지 않고 옆으로 스크롤한다 (공지 표의 내용 칸은 줄을 바꾼다) |
| 창 480 px 이하 | 헤더가 로고와 내 이름, 메뉴(폭을 나눠 쓴다), 검색창의 세 줄이 되고 제목 글자와 노드 수를 숨긴다 |
| GPU 행 작업 칸 260 px 이하 | 공용 서비스 줄의 경과를 뺀다 |
| 이력 차트 가로축 280 px 이하 | 7일 차트의 날짜 글자를 하루 걸러 적는다 |

그 사이의 폭에서는 헤더가 넘치는 만큼 줄을 바꾼다.

### 아이콘과 홈 화면

- 파비콘은 파란 바탕에 사용률 막대 세 줄을 그린 `favicon.svg` 다. iOS 홈 화면용 `apple-touch-icon.png`(180 px)가 따로 있다.
- `manifest.webmanifest` 가 이름(`KETI Server RunBoard`, 짧은 이름 `RunBoard`), 설명(`연구실 GPU 서버·스토리지 현황`), 아이콘, 시작 주소 `/`, `display: standalone` 을 알린다. Chrome·Edge 는 HTTPS 나 `localhost` 에서만 앱 설치를 허용하므로 HTTP 로 여는 RunBoard 에는 설치 메뉴가 나오지 않는다. 서비스 워커가 없어 오프라인에서는 열리지 않는다.

### 브라우저에 저장하는 값

웹은 다음 localStorage 키만 쓴다. 쿠키·sessionStorage·IndexedDB 는 쓰지 않는다.

| 키 | 값 | 쓰는 곳 |
|---|---|---|
| `runboard.session` | 세션 토큰 | 모든 `/api/v1` 요청의 `Authorization: Session <토큰>`. 로그아웃하거나 401 을 받으면 지운다 |
| `runboard.pinned`, `runboard.folded` | GPU 노드 식별자의 JSON 배열 | GPU 카드 고정·접기 |
| `runboard.storage.pinned`, `runboard.storage.folded` | 스토리지 노드 식별자의 JSON 배열 | 스토리지 카드 고정·접기 |
| `runboard.terminal.users` | `{"<계정 번호>:<종류>:<식별자>": "<SSH 계정>"}`. 최근 100개까지 | 터미널 창의 SSH 계정 기본값. 비밀번호는 두지 않는다 |
| `runboard.theme` | `light` 또는 `dark`. `시스템 설정` 이면 없다 | 테마. `index.html` 의 인라인 스크립트도 읽는다 |

- 모두 이 브라우저에만 있다. 토큰은 요청 헤더로만 서버에 간다.
- 저장소가 막혔거나 가득 차면 토큰·고정·접기는 그 탭에서만 기억하고(새로 고치면 잊는다), 테마는 그 탭에만 적용하고, SSH 계정은 기억하지 않는다.
- 같은 브라우저의 다른 탭은 토큰·고정·접기·테마가 바뀌면 바로 따라간다.

## 8. 명령줄

### runboard-server

```
runboard-server [--config PATH] [--host HOST] [--port PORT] [--log-level LEVEL]
runboard-server --version
runboard-server nodes …       # 돌고 있는 서버의 관리 API (아래 'runboard-server nodes')
runboard-server accounts …    # DB 의 로그인 계정 (아래 'runboard-server accounts')
```

| 옵션 | 뜻 |
|---|---|
| `--config` | `runboard.yaml` 경로. 없으면 `RUNBOARD_CONFIG`, 그것도 없으면 기본값 |
| `--host`, `--port` | 듣는 주소·포트. 없으면 `server.host`(`0.0.0.0`)·`server.port`(`8000`) |
| `--log-level` | 로그 수준. 기본 `INFO` |
| `--version` | 버전을 찍고 끝낸다 |

- 명령 없이 실행하면 서버를 띄운다. `settings.ini` 는 실행 디렉터리에서 찾으므로 레포 루트에서 실행하거나 `RUNBOARD_SETTINGS` 를 준다.
- `--log-level DEBUG` 여도 uvicorn 로그는 INFO 이고 asyncssh 로그는 WARNING 부터다. websockets 의 DEBUG 로그에는 터미널 프레임(비밀번호·입력)이, asyncssh 의 INFO 로그에는 SSH 계정이 찍히기 때문이다.
- 종료 코드: 설정 오류 2, 앱을 만들다 난 예외(DB 연결 실패 등) 1, 포트를 열지 못하거나 복원 실패 3 (4장 '설정 오류').

```bash
.venv/bin/runboard-server --config deploy/runboard.yaml    # 레포 루트에서
runboard-server --host 0.0.0.0 --port 8000                 # 서버 이미지 (compose 의 server 서비스와 같다)
```

### runboard-server nodes

```
runboard-server nodes [--server URL] [--user 아이디] [--kind gpu|storage] list
runboard-server nodes [--server URL] [--user 아이디] [--kind gpu|storage] rename <노드> <화면 이름>
runboard-server nodes [--server URL] [--user 아이디] [--kind gpu|storage] remove <노드> [-y | --yes]
```

| 옵션 | 뜻 |
|---|---|
| `--server URL` | 서버 주소. 없으면 `RUNBOARD_SERVER_URL`, 그것도 없으면 `http://127.0.0.1:8000`. 스킴이 없으면 `http://` 로 본다 |
| `--user 아이디` | 이 관리자 계정으로 로그인한다. 없으면 `RUNBOARD_USER`. 비밀번호는 `RUNBOARD_PASSWORD`, 없으면 `<아이디> 비밀번호:` 로 묻는다 |
| `--kind gpu\|storage` | 그 종류의 노드만 보이고 그 안에서 `<노드>` 를 찾는다. 식별자가 두 종류에서 겹칠 때 고른다 |

세 옵션은 `nodes` 바로 뒤에 적어도 되고 동작 뒤에 적어도 된다.

| 동작 | 하는 일 | 출력 |
|---|---|---|
| `list` | 노드 목록. GPU 노드(대시보드 순서) 다음에 스토리지 노드 | 종류, 화면 이름, 식별자, 호스트명, 상태, 마지막 보고(`12초 전`), GPU 수(스토리지 노드는 `-`). 노드가 없으면 `아직 보고한 노드가 없다.` |
| `rename <노드> <화면 이름>` | 화면 이름 변경. 64자 이하이고 다른 노드의 화면 이름·식별자·호스트명과 겹치면 안 된다 | `화면 이름을 바꿨다: <전> → <후> (식별자 <key>)` |
| `remove <노드>` | 비활성화 노드 삭제 | `노드를 지웠다: <화면 이름> (<종류>, 식별자 <key>, 호스트명 <호스트명>)` 와 `이 노드의 에이전트가 다시 보고하면 새 이름(Server_n)으로 다시 등록된다.` (스토리지 노드는 `Storage_n`) |

- 돌고 있는 서버의 관리 API(`/api/v1/admin/nodes`)를 부른다. 설정 파일과 DB 접속 정보는 필요 없다. 관리 API 는 관리자만 쓰므로 `--user`(또는 `RUNBOARD_USER`)가 있어야 한다. 없으면 `오류: 관리자 계정으로 로그인해야 한다: --user <아이디>`, 관리자가 아닌 계정이면 `오류: 관리자 계정이 아니다: <아이디>` 로 끝난다. 명령을 마치면 로그아웃한다. 로그인 실패는 웹 로그인과 같이 세어 막힌다 (`로그인 시도가 너무 많다. 잠시 뒤 다시 한다`).
- compose 배포에서는 서버 컨테이너 안에서 기본 주소 그대로 된다 (`deploy/` 에서 `docker compose exec server runboard-server nodes --user <아이디> list`. 비밀번호는 묻는다).
- `<노드>` 는 식별자·화면 이름·호스트명 중 하나가 정확히 같은 노드다. 하나에만 맞아야 하고, 여럿이면 후보를 보이고 아무것도 고치지 않는다. `node_id` 를 붙여 다시 설치한 노드는 옛 노드와 호스트명이 같으므로 옛 노드는 화면 이름으로 지정한다. 한 머신의 GPU·스토리지 에이전트가 `node_id` 없이 같은 호스트명으로 보고하면 식별자가 겹치므로 `--kind` 로 고른다.
- `remove` 는 `-y`/`--yes` 가 없으면 `<화면 이름> (<종류>, 식별자 <key>, 호스트명 <호스트명>) 노드를 지운다 (상태 비활성화, 마지막 보고 3분 전). 열린 작업은 '노드 삭제'로 끝나고 지난 작업·세션 이력은 남는다. 계속할까? [y/N]` 을 묻는다 (스토리지 노드는 작업 문장이 없다). 표준 입력이 터미널이 아니면 묻지 않고 지우지 않는다. 보고 중인 노드는 서버가 거절한다 (`보고 중인 노드는 지울 수 없다. 에이전트를 멈추고 '비활성화' 가 된 뒤에 지운다`). 지우면 그 노드의 SSH 주소와 호스트 키도 함께 지운다.
- 종료 코드: 성공 0, 서버가 거절했거나(401·403·404·409·422) 연결할 수 없거나 로그인하지 못했거나 노드가 없거나 여럿이면 1 (표준 오류에 `오류: <사유>`), 삭제를 묻는 말에 아니라고 하면 1 (`지우지 않았다.`), 사용법 오류 2.

```bash
export RUNBOARD_USER=<아이디>                    # 비밀번호는 실행할 때 묻는다
runboard-server nodes list
runboard-server nodes --server http://<서버>:55400 --user <아이디> list
runboard-server nodes --kind storage list
runboard-server nodes rename fake01 A100-1
runboard-server nodes remove Server_3 --yes
```

같은 일을 관리 API 로 하려면 관리자로 로그인해 받은 세션 토큰을 붙이고 노드 경로에 식별자를 쓴다 (6장 '인증'). `?kind=` 는 식별자가 GPU·스토리지 두 종류에 다 있을 때만 필요하다 (그때 빼면 409 `종류를 지정한다 (?kind=gpu|storage)`). 공지도 같은 방식이다.

```bash
RB=http://<서버>:55400
read -rsp '비밀번호: ' PW; echo
TOKEN=$(PW="$PW" python3 -c 'import json, os; print(json.dumps({"login_id": "<아이디>", "password": os.environ["PW"]}))' \
  | curl -s -H 'Content-Type: application/json' -d @- $RB/api/v1/auth/login \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["token"])')
unset PW
A="Authorization: Session $TOKEN"; J='Content-Type: application/json'

curl -s -H "$A" $RB/api/v1/admin/nodes                                                   # 노드 목록
curl -s -X PATCH -H "$A" -H "$J" -d '{"display_name": "A100-1"}' "$RB/api/v1/admin/nodes/fake01?kind=gpu"
curl -s -X DELETE -H "$A" "$RB/api/v1/admin/nodes/fake01?kind=gpu"                       # 비활성화 노드 지우기 (204)

# 공지 추가 (주의, 11월 7일 18시까지), 고치기 (until 을 지금으로 하면 바로 내려간다), 지우기
curl -s -X POST -H "$A" -H "$J" \
  -d "{\"text\": \"11/7(토) 18시까지 Server_3 점검으로 사용할 수 없습니다\", \"level\": \"warning\", \"until\": $(date -d '2026-11-07 18:00' +%s)}" \
  $RB/api/v1/admin/notices
curl -s -X PUT -H "$A" -H "$J" \
  -d "{\"text\": \"Server_3 점검이 끝났습니다\", \"level\": \"info\", \"until\": $(date +%s)}" $RB/api/v1/admin/notices/1
curl -s -X DELETE -H "$A" $RB/api/v1/admin/notices/1

curl -s -X POST -H "$A" $RB/api/v1/auth/logout                                           # 세션을 끝낸다
```

### runboard-server accounts

```
runboard-server accounts list [--config PATH]
runboard-server accounts create <아이디> --name <이름> --affiliation <소속> [--email <이메일>] [--role pending|user|admin] [--password-stdin] [--config PATH]
runboard-server accounts set-role <아이디> pending|user|admin [--config PATH]
runboard-server accounts reset-password <아이디> [--password-stdin] [--config PATH]
runboard-server accounts delete <아이디> [-y | --yes] [--config PATH]
```

| 동작 | 하는 일 | 출력 |
|---|---|---|
| `list` | 계정 목록. 대기자가 먼저, 그다음 가입 순 | 아이디, 이름, 소속, 역할, 가입, 마지막 로그인(`2026-11-04 06:12`, 없으면 `-`). 계정이 없으면 `등록된 계정이 없다.` |
| `create <아이디>` | 계정을 만든다. `--name`·`--affiliation` 은 필수, `--email` 은 선택, `--role` 기본은 `pending`(대기자). 대기자가 아니면 승인 시각을 지금으로 둔다 | `계정을 만들었다: <아이디> (<역할>)` |
| `set-role <아이디> <역할>` | 역할 변경 | `역할을 바꿨다: <아이디> → <역할>` |
| `reset-password <아이디>` | 비밀번호를 바꾸고 그 계정의 로그인 세션을 모두 지운다 | `비밀번호를 재설정했다: <아이디> (로그인 세션을 모두 끝냈다)` |
| `delete <아이디>` | 계정과 그 세션을 지운다 | `계정을 지웠다: <아이디>` |

- 돌고 있는 서버가 아니라 DB 를 직접 고친다. 서버와 같은 설정을 읽는다: `runboard.yaml` 은 `--config`(동작 뒤에 적는다. `runboard-server --config PATH accounts …` 도 된다), 없으면 `RUNBOARD_CONFIG` 이고, DB 접속 정보는 서버와 같은 순서로 찾는다 (4장 'settings.ini'). compose 배포에서는 서버 컨테이너 안에서 실행한다 (`docker compose exec server runboard-server accounts list`).
- 비밀번호는 `--password-stdin` 이면 표준 입력의 첫 줄, 없으면 `비밀번호:`·`비밀번호 확인:` 으로 두 번 묻는다. compose 로 표준 입력을 넘길 때는 `docker compose exec -T` 를 쓴다.
- 값의 규칙은 웹 가입과 같다 (3장 '가입과 승인'). 아이디는 소문자로 바꿔 본다.
- 마지막 관리자는 `set-role` 로 내리거나 `delete` 로 지울 수 없다 (`관리자가 한 명은 있어야 한다`).
- 서버 밖에서 고치므로 돌고 있는 서버는 알림 없이 다음 조회 때 알아챈다. 서버는 세션 조회 결과를 5초 동안 기억하므로 고친 역할·삭제·재설정은 5초 안에 요청에 걸린다. 열린 터미널은 30초마다 세션을 다시 보므로 대기자로 내리거나 지우거나 비밀번호를 재설정한 계정의 터미널은 35초 안에 닫힌다.
- `delete` 는 `-y`/`--yes` 가 없으면 `<아이디> (<역할>) 계정을 지운다. 계속할까? [y/N]` 을 묻는다. 표준 입력이 터미널이 아니면 묻지 않고 지우지 않는다.
- 종료 코드: 성공 0, 설정 오류·없는 계정·이미 쓰는 아이디·규칙에 맞지 않는 값·마지막 관리자이면 1 (표준 오류에 `오류: <사유>`), 삭제를 묻는 말에 아니라고 하면 1 (`지우지 않았다.`), 사용법 오류 2.

```bash
# deploy/ 에서. 첫 관리자 (9장 '첫 관리자'). 비밀번호를 묻는다
docker compose exec server runboard-server accounts create <아이디> --name <이름> --affiliation <소속> --role admin
# 웹에서 가입한 계정을 관리자로
docker compose exec server runboard-server accounts set-role <아이디> admin
docker compose exec server runboard-server accounts list
# 레포 루트에서 (settings.ini 가 있는 곳)
.venv/bin/runboard-server accounts reset-password <아이디> --config deploy/runboard.yaml
```

### runboard-agent

| 명령 | 하는 일 |
|---|---|
| `runboard-agent run` | 수집·보고 루프 |
| `runboard-agent docker-proxy` | Docker 소켓 중계 (Linux, root) |
| `runboard-agent version` | 버전 출력 |

GPU 에이전트 패키지는 `agent_gpu/` 다 (파이썬 패키지 `runboard_agent`, 명령 `runboard-agent`). 설치한 노드에서는 `/opt/runboard/venv/bin/runboard-agent` 이고, 유닛 `runboard-agent.service`(원본 `agent_gpu/systemd/`)가 `runboard` 계정으로 `run --config /etc/runboard/agent.toml` 을 띄운다.

`run` 은 4장 '에이전트 설정' 표의 명령줄 옵션에 더해 `--config PATH`(TOML 설정 파일), `--once`(한 번 수집·보고하고 끝낸다. 실패하면 종료 코드 1), `--print`(보내는 보고 JSON 을 표준 출력에 쓴다. 서버 주소 없이 쓰면 출력만 한다), `--log-level LEVEL` 을 받는다. `--interval` 은 `--active-interval` 의 옛 이름이다 (도움말에는 없다). `SIGINT`·`SIGTERM` 을 받으면 끝낸다.

`docker-proxy` 옵션:

| 옵션 | 기본값 | 뜻 |
|---|---|---|
| `--upstream PATH` | `/run/runboard-docker/docker.sock` | dockerd 의 진짜 소켓 |
| `--listen PATH` | 없음 | 직접 열 소켓 경로. systemd 소켓 활성화로 뜨면 필요 없다 (둘 다 없으면 종료 코드 2) |
| `--owner-label NAME` | `runboard.owner` | 소유자 라벨 이름. 서버의 `owner.label_owner` 와 같아야 한다 |
| `--log-level LEVEL` | `INFO` | 로그 수준 |

### runboard-storage-agent

| 명령 | 하는 일 |
|---|---|
| `runboard-storage-agent run` | 수집·보고 루프 |
| `runboard-storage-agent version` | 버전 출력 |

`run` 옵션:

| 옵션 | 뜻 |
|---|---|
| `--config PATH` | TOML 설정 파일. 없으면 `/etc/runboard/storage-agent.toml` 이 있을 때 읽는다 |
| `--server URL` | 서버 주소 |
| `--token TOKEN` | 서버의 등록 토큰 또는 이 노드의 토큰 |
| `--node NAME` | 노드 이름. 기본은 짧은 호스트명(첫 `.` 앞) |
| `--node-id ID` | 고정 식별자 |
| `--interval S` | 수집·보고 주기(초). 기본 `10` |
| `--fake` | 가짜 수집기 (2장 '스토리지 에이전트') |
| `--fake-degraded` | 가짜 수집기의 `md0` 을 degraded(`sdc1` 고장)로, 디스크 `sdc` 를 SMART 실패로 만든다 |
| `--once` | 한 번 수집·보고하고 끝낸다. SMART·zpool 을 먼저 읽고 du 는 건너뛴다. 수집이나 전송이 실패하면 종료 코드 1 |
| `--print` | 보내는 보고 JSON 을 표준 출력에 쓴다. 서버 주소 없이 쓰면 출력만 한다 |
| `--log-level LEVEL` | 로그 수준. 기본 `INFO` |

- 설정 키·환경변수와 우선순위는 4장 '스토리지 에이전트 설정' 에 있다. 명령줄이 가장 앞이다.
- 종료 코드: 정상 0, `--once` 의 수집·전송 실패 1, 설정 오류 2 (`설정 오류: …` 한 줄. 서버 주소와 `--print` 가 둘 다 없거나 서버 주소가 있는데 토큰이 없을 때도 2). `SIGINT`·`SIGTERM` 을 받으면 끝낸다.
- 패키지는 `agent_storage/`(파이썬 패키지 `runboard_storage_agent`)다. 설치한 노드에서는 `/opt/runboard-storage/venv/bin/runboard-storage-agent` 이고, 유닛 `runboard-storage-agent.service`(원본 `agent_storage/systemd/`)가 root 로 `run --config /etc/runboard/storage-agent.toml` 을 띄운다 (smartctl·du 에 root 권한이 필요하다). 설치는 9장 '스토리지 노드 설치' 에 있다.
- 설치한 노드에서 손으로 실행하면 `/etc/runboard/storage-agent.toml`(root 만 읽는 600)도 읽으므로 일반 계정으로는 설정 오류로 끝난다. root 가 아니면 SMART 는 `NO_PERMISSION` 수집 오류로 나온다.

```bash
# 레포 루트에서. 가짜 스토리지 노드 둘 (nas02 는 RAID degraded·SMART 실패)
.venv/bin/runboard-storage-agent run --fake --node nas01 --server http://localhost:8000 --token <등록 토큰>
.venv/bin/runboard-storage-agent run --fake --fake-degraded --node nas02 --server http://localhost:8000 --token <등록 토큰>
# 설정 파일이 없는 PC 에서 실제 수집 결과를 출력만 한다
.venv/bin/runboard-storage-agent run --once --print
```

## 9. 배포와 운영

![배포 구성. 서버 호스트의 compose 두 컨테이너, 공유기 포트포워딩, GPU·스토리지 노드의 systemd 유닛, 서버에서 노드로 가는 터미널 SSH](docs/img/deployment.svg)

### 서버 배포

서버는 `deploy/docker-compose.yml` 로 띄운다. DB 는 따로 도는 Postgres compose 스택(프로젝트 `postgres`)의 PostgreSQL(15 이상)이다. 그 스택이 먼저 떠 있어 `postgres_default` 네트워크가 있어야 한다.

```bash
cd deploy
cp -n runboard.example.yaml runboard.yaml   # 처음 한 번만 (-n: 있으면 안 덮어쓴다). auth.shared_token 을 바꾸고 예시의 fake·dev 토큰을 지운다
# 레포 루트에 settings.ini 를 만든다 (4장 'settings.ini')
docker compose up -d --build
curl http://<서버>:55400/api/v1/healthz
```

| 항목 | 값 |
|---|---|
| 서비스 | `server`. 이미지 `runboard-server:local`, `restart: unless-stopped` |
| 빌드 | 레포 루트를 컨텍스트로 `server/Dockerfile` (두 단계: `node:20-alpine` 에서 웹 빌드, `python:3.12-slim` 에 `common`·`server` 설치. 서버 호스트에 Node 는 필요 없다) |
| 포트 | `55400:8000`. 호스트의 모든 인터페이스 55400 → 컨테이너 8000 |
| 마운트 | `deploy/runboard.yaml` → `/config/runboard.yaml`, 레포 루트 `settings.ini` → `/config/settings.ini` (둘 다 읽기 전용) |
| 네트워크 | 외부 네트워크 `postgres_default` |

- `.dockerignore` 가 `settings.ini`, `deploy/runboard.yaml`, `web/node_modules`, `web/dist` 를 빌드 컨텍스트에서 빼므로 접속 정보와 토큰은 이미지에 들어가지 않는다.
- `deploy/runboard.yaml` 이나 `settings.ini` 를 만들기 전에 `docker compose up` 을 하면 Docker 가 그 자리에 빈 폴더를 만들고 서버는 시작하지 못한다. 폴더를 지우고 파일을 만든 뒤 다시 띄운다.
- 이미 돌고 있는 서버를 다시 배포할 때는 `docker compose up -d --build` 만 한다. `runboard.yaml` 을 예시 파일로 다시 덮어쓰면 등록 토큰이 `change-me-join-token` 으로 바뀌어 재시작한 서버가 등록 토큰으로 보고하는 모든 노드를 401 로 거절한다 (에이전트 로그에 `인증 실패 HTTP 401`). 그때는 원래 토큰을 `auth.shared_token` 에 되돌리고 `docker compose restart server` 한다. 원래 토큰은 노드의 `/etc/runboard/agent.toml`(스토리지 노드는 `/etc/runboard/storage-agent.toml`)에 있다.
- 띄운 뒤 첫 관리자를 만들고(아래 '첫 관리자') 관리자로 로그인해 `/admin` 에서 사용자·공용 서비스를 등록하고, `그룹` 탭에서 서버별 권한을 정한다 (3장 '서버별 권한'). 서버 프로세스는 하나여야 한다 (최신 상태, 로그인 시도 제한, 열린 터미널을 메모리에 둔다).
- Docker 없이 띄울 때는 개발 환경(10장)처럼 설치하고 `runboard-server --config <runboard.yaml> --port 55400` 처럼 띄운다. `settings.ini` 는 실행 디렉터리에 두거나 `RUNBOARD_SETTINGS` 로 준다.

### 첫 관리자

가입한 계정은 대기자로 시작하고 승인은 관리자만 한다. 그래서 처음 관리자는 서버 컨테이너 안에서 명령줄로 만든다. 계정 명령은 돌고 있는 서버를 거치지 않고 DB 를 바로 고친다 (8장 'runboard-server accounts').

```bash
cd deploy
docker compose exec server runboard-server accounts create <아이디> --name <이름> --affiliation <소속> --role admin   # 비밀번호를 두 번 묻는다
docker compose exec server runboard-server accounts list
```

- 아이디는 영문 소문자·숫자로 시작하고 `.`·`_`·`-` 를 섞어 3~32자다. 비밀번호는 8~128자이고 아이디와 같으면 안 된다.
- `--password-stdin` 을 붙이면 표준 입력 한 줄을 비밀번호로 읽는다. 이때는 `docker compose exec -T` 로 TTY 를 끈다.
- 웹에서 가입한 계정을 올려도 된다: `docker compose exec server runboard-server accounts set-role <아이디> admin`. 승인 대기 화면은 15초마다 계정을 다시 읽으므로 곧 열린다.
- 그 뒤의 승인·역할 변경·비밀번호 재설정·삭제는 관리 화면의 `계정` 탭에서 한다 (7장 '관리'). 마지막 관리자는 내리거나 지울 수 없다 (`관리자가 한 명은 있어야 한다`).
- 관리자 비밀번호를 잊으면 `docker compose exec server runboard-server accounts reset-password <아이디>` 로 바꾼다. 그 계정의 로그인 세션도 모두 끝난다.

### 접속과 포트

- 서버는 HTTP 만 연다. 대시보드, API, 관리 화면, 에이전트 보고, 터미널 WebSocket 이 모두 `http://<서버>:55400` 하나를 쓴다.
- compose 의 포트는 호스트의 모든 인터페이스에 열린다. 공유기(NAT) 뒤에서 외부 접속을 받으려면 공유기에 외부 55400 → 서버 55400 (TCP) 포트포워딩을 추가한다.
- 로그인 없이 열리는 것은 로그인 화면과 웹 파일, 가입·로그인 API, `/api/v1/healthz`, 에이전트 보고(에이전트 토큰으로 확인)다. 나머지 화면과 API 는 로그인 세션이 있어야 한다 (3장 '로그인과 권한').
- HTTP 라 로그인 비밀번호, 세션 토큰, 에이전트 토큰, 터미널 입출력이 평문으로 오간다. 예시 설정의 `change-me-join-token` 과 dev 토큰은 운영 전에 바꾸거나 지운다. 터미널은 기본으로 내부망 브라우저에서만 열린다 (아래 '터미널 운영').

### GPU 노드 설치

GPU 노드(Ubuntu 22.04 이상. 스크립트는 apt 를 쓰므로 다른 Debian 계열에서도 돌 수 있지만 지원하지 않는다)에서 root 로 실행한다. 레포는 sparse checkout 으로 `agent_gpu/`, `common/`, `deploy/` 만 받는다 (아래 '레포 받기'). `start-agent.sh` 는 에이전트와 Docker 소켓 중계를 함께 설치하고, 에이전트 설치는 `install-agent.sh` 를 불러서 한다. 몇 번을 다시 실행해도 된다.

```bash
git clone --filter=blob:none --sparse https://github.com/TAEHOONLIMKOREA/KETI_ServerRunBoard.git && cd KETI_ServerRunBoard
git sparse-checkout init --cone && git sparse-checkout set agent_gpu common deploy
sudo bash deploy/start-agent.sh --dry-run --token <등록 토큰>   # 할 일만 보여 준다
sudo bash deploy/start-agent.sh --token <등록 토큰> [--node gpu01]
sudo bash deploy/start-agent.sh                          # 설치한 노드: 갱신하고 다시 시작
sudo bash deploy/start-agent.sh --remove-docker-proxy    # 중계를 걷어내고 원래 Docker 소켓으로
journalctl -u runboard-agent -u runboard-docker-proxy -f
```

`<등록 토큰>` 자리에는 서버의 등록 토큰(`auth.shared_token`)이나 그 노드의 노드 토큰(`auth.node_tokens`)을 넣는다. 관리자가 웹 메뉴얼(`/manual`)을 열면 설치 명령에 등록 토큰이 채워져 보인다 (7장 '메뉴얼'). 등록 토큰이면 서버를 다시 시작하지 않고 바로 참여하고, 몇 초 뒤 GPU 서버 대시보드에 새 `Server_n` 카드가 나타난다. 서버 주소는 `install-agent.sh` 의 기본값 `http://keties.iptime.org:55400` 을 쓰므로 `--server URL` 은 다른 서버로 보낼 때만 준다.

`start-agent.sh` 옵션:

| 옵션 | 뜻 |
|---|---|
| `--server URL`, `--token T`, `--node NAME`, `--python PY` | `install-agent.sh` 로 넘긴다 |
| `--source DIR`, `--prefix DIR` | 레포 경로(기본: 스크립트가 있는 레포)와 venv 를 둘 곳(기본 `/opt/runboard`) |
| `--yes` | live-restore 를 켜지 못해 돌던 컨테이너가 멈추더라도 Docker 를 재시작한다 |
| `--dry-run` | 바꾸는 명령을 실행하지 않고 보여 준다. 토큰은 `***` 로 가린다. root 가 아니어도 된다 |
| `--no-docker-proxy` | 중계 없이 에이전트만 설치·갱신한다 |
| `--remove-docker-proxy` | 중계를 걷어내고 Docker 소켓을 원래 자리로 되돌린다 |

설치 순서:

1. `[1/4]` 에이전트 설치·갱신. `install-agent.sh ... --no-start` 를 부른다. `agent.toml` 이 없는 첫 설치에는 `--token` 이 있어야 한다.
2. `[2/4]` 중계 설치. Docker 가 없거나 `--no-docker-proxy` 면 건너뛴다. dockerd 가 `docker.socket` 으로 소켓을 받는 표준 설치(docker-ce)만 자동으로 바꾼다 (`docker.service` 가 `fd://`, `daemon.json` 에 `hosts` 없음. 아니면 `--no-docker-proxy` 를 안내하고 멈춘다). `daemon.json` 에 `"live-restore": true` 를 적고(원본은 `daemon.json.runboard-bak`) `systemctl reload docker` 한다. 진짜 소켓을 아직 옮기지 않았으면 Docker 를 재시작해도 되는지 본다: live-restore 가 켜졌거나 도는 컨테이너가 없으면 진행, 아니면 `--yes` 가 없는 한 멈춘다. 소켓·서비스 유닛과 `docker.socket` drop-in 을 깐다.
3. `[3/4]` Docker 데몬. 진짜 소켓을 옮길 때(처음 한 번)만 `docker.service`·`docker.socket` 을 멈췄다 다시 시작한다. 중계를 켜고 확인한다: 중계를 거친 `docker version`, 두 소켓의 소유자·권한, 로컬 이미지가 있으면 `runboard.owner=spoof-check` 를 붙인 시험 컨테이너로 라벨 값을 보여 준 뒤 지운다.
4. `[4/4]` 에이전트를 켜고 다시 시작한다.

어느 단계든 명령이 실패하면 `실패. 로그: journalctl -u docker -u runboard-docker-proxy -u runboard-agent -n 50 --no-pager / 되돌리기: sudo bash <레포>/deploy/start-agent.sh --remove-docker-proxy` 를 한 번 알려 주고 그 명령의 종료 코드로 끝난다. 스크립트가 직접 검사하는 곳에 걸리면 `중단: <사유>` 를 찍고 종료 코드 1 로 끝난다. 레포가 옛 sparse checkout(`agent common deploy`)이면 `[1/4]` 전에 `중단: sparse checkout 에 agent_gpu 가 없다 (agent 가 agent_gpu 로 바뀌었다). 레포 주인 계정으로 고친 뒤 다시 실행한다: sudo -u <계정> git -C <레포> sparse-checkout set agent_gpu common deploy` 로 멈춘다 (아래 '업그레이드'). `--remove-docker-proxy` 는 같은 기준으로 Docker 재시작 가능 여부를 본 뒤 중계를 끄고 유닛과 drop-in 을 지우고 Docker 를 재시작해 소켓을 `/run/docker.sock` 으로 되돌린다 (live-restore 설정은 되돌리지 않는다).

`install-agent.sh` 만 쓰면 중계 없이 에이전트만 설치한다. 다시 실행하면 패키지를 갱신하고 에이전트를 다시 시작하지만 중계는 다시 시작하지 않는다.

| 옵션 | 기본값 | 뜻 |
|---|---|---|
| `--server URL` | `http://keties.iptime.org:55400` | 서버 주소 |
| `--token T` | — | 등록 토큰 또는 노드 토큰. 첫 설치에 없으면 종료 코드 2 |
| `--node NAME` | `hostname -s` | 노드 이름 |
| `--source DIR`, `--prefix DIR` | 스크립트가 있는 레포, `/opt/runboard` | 레포 경로, venv 를 만들 곳(`<prefix>/venv`) |
| `--python PY` | `python3` | venv 를 만들 Python. 3.10 이상이어야 한다 |
| `--no-start` | — | 설치·갱신과 `enable` 만 하고 시작하지 않는다 (`start-agent.sh` 가 이 옵션으로 부른다) |

1. Python. `--python`(기본 `python3`)이 3.10 이상이고 venv 모듈(`ensurepip`)이 있는지 본다. 모자라면 `apt-get update` 뒤 `apt-get install` 로 채운다. `python3` 가 3.10 보다 낮으면 저장소에서 설치할 수 있는 `python3.12`·`python3.11`·`python3.10` 중 첫 것을 `-venv` 와 함께 설치하고 그것으로 venv 를 만든다. 하나도 없으면(Ubuntu 20.04 등) deadsnakes PPA 안내와 함께 멈춘다. 이 단계는 `deploy/python-env.sh` 에 있고 `start-storage-agent.sh` 도 같이 쓴다.
2. 시스템 계정 `runboard`(홈 없음, 로그인 불가)를 만들고 `docker` 그룹이 있으면 넣는다. 에이전트보다 Docker 를 늦게 설치했다면 `start-agent.sh` 를 다시 실행한다.
3. `<prefix>/venv` 를 만들고 `common`·`agent_gpu` 를 설치·갱신한다. pip 은 레포가 아니라 임시 사본에서 빌드하므로 레포에 `build/`·`*.egg-info` 가 생기지 않는다. 3.10 보다 낮은 Python 으로 만든 venv 가 있으면 지우고 다시 만든다.
4. `/etc/runboard/agent.toml` 이 없을 때만 만든다 (root:runboard 0640). `server_url`, `token`, `node_name`, `node_id`(새 UUID), `active_interval = 1.0`, `idle_interval = 30.0`, `idle_grace = 5.0`, `timeout = 5.0`, `collector = "nvml"` 을 적는다. 파일이 있으면 그대로 두므로 다시 실행하며 준 `--server`·`--token`·`--node` 는 적용되지 않는다. 바꾸려면 파일을 고치고 `sudo systemctl restart runboard-agent` 한다.
5. 유닛을 깔고 `systemctl enable` 한 뒤 `systemctl restart` 로 에이전트를 다시 시작한다.

`nvidia-smi` 가 없으면 경고만 한다. 처음 설치면 끝에 `확인: 대시보드(GPU 서버)에서 <노드> 카드를 본다` 를 찍는다. 중계가 돌고 있으면 `참고: Docker 소켓 중계는 다시 시작하지 않아 갱신 전 코드로 돈다 …` 를 찍는다.

#### systemd 유닛

`agent_gpu/systemd/` 의 파일을 설치 스크립트가 `/etc/systemd/system/` 에 깐다. venv 경로는 `--prefix` 에 맞춰 바꿔 쓴다.

| 파일 | 내용 |
|---|---|
| `runboard-agent.service` | `runboard` 계정으로 `/opt/runboard/venv/bin/runboard-agent run --config /etc/runboard/agent.toml` 을 돌린다. 네트워크와 `docker.service` 뒤에 시작하고 끝나면 5초 뒤 다시 띄운다. `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full`, `ProtectHome=read-only` |
| `runboard-docker-proxy.socket` | `/run/docker.sock` 을 root:docker 0660 으로 연다 |
| `runboard-docker-proxy.service` | root 로 `runboard-agent docker-proxy --upstream /run/runboard-docker/docker.sock` 을 돌린다. 끝나면 1초 뒤 다시 띄우고, 멈출 때 10초 안에 끝나지 않으면 강제로 끝낸다 |
| `docker.socket.d/runboard-proxy.conf` | `docker.socket` 의 drop-in. 리슨 주소를 `/run/runboard-docker/docker.sock` 하나로 바꾼다 |

에이전트는 조회만 하지만 `docker` 그룹 권한 자체는 Docker API 전체(사실상 root)다.

#### 레포 받기

GPU 노드에는 `agent_gpu/`, `common/`, `deploy/` 만 있으면 된다. 레포 전체를 `git clone` 해도 되지만 sparse checkout 으로 받으면 서버·웹·문서가 노드에 생기지 않는다 (git 2.25 이상).

```bash
git clone --filter=blob:none --sparse https://github.com/TAEHOONLIMKOREA/KETI_ServerRunBoard.git
cd KETI_ServerRunBoard
git sparse-checkout init --cone && git sparse-checkout set agent_gpu common deploy
```

- 스토리지 노드는 `agent_storage common deploy`, 한 머신에 두 에이전트를 다 두면 `agent_gpu agent_storage common deploy` 를 받는다. sparse checkout 에 `agent_gpu`(GPU)나 `agent_storage`(스토리지)가 없으면 그 설치 스크립트가 고칠 명령을 알려 주고 멈춘다.
- git 명령은 sudo 없이 레포 주인 계정으로 한다. 설치 스크립트만 root 로 돌린다.
- 같은 `master` 브랜치를 보므로 업그레이드는 `git pull` 이고, 설치 스크립트는 레포 전체를 받았을 때와 똑같이 동작한다.
- 레포는 공개(public)라 HTTPS 주소로 인증 없이 받는다. SSH 주소(`git@github.com:…`)는 GitHub 에 등록한 SSH 키가 있어야 하므로, 이미 SSH 주소로 받은 노드는 `git remote set-url origin https://github.com/TAEHOONLIMKOREA/KETI_ServerRunBoard.git` 으로 바꾼다.

#### 컨테이너로 실행

`agent_gpu/Dockerfile` 로 에이전트 이미지를 만들 수 있다. 빌드 컨텍스트는 레포 루트다.

```bash
docker build -f agent_gpu/Dockerfile -t runboard-agent .
docker run -d --name runboard-agent --restart unless-stopped \
  --gpus all --pid=host \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -e RUNBOARD_TOKEN=<등록 토큰> \
  -e RUNBOARD_NODE_NAME=$(hostname) -e RUNBOARD_NODE_ID=$(cat /etc/machine-id) \
  runboard-agent
```

- 이미지에 `RUNBOARD_SERVER=http://keties.iptime.org:55400` 이 들어 있다. `--pid=host` 가 없으면 다른 컨테이너의 프로세스가 보이지 않는다. 컨테이너의 호스트명은 컨테이너 ID 라서 `RUNBOARD_NODE_NAME` 을 넘기고, `RUNBOARD_NODE_ID` 를 주면 컨테이너를 다시 만들어도 같은 노드로 이어진다.
- 실행 계정 이름은 컨테이너 안의 계정 목록으로 찾으므로 호스트 계정은 uid 숫자 문자열로 보고된다. 계정 이름으로 하는 소유자 인식은 사용자 별칭에 uid 숫자(예: `1001`)를 넣어 대신하고, 공용 서비스는 실행 계정 칸에 uid 숫자를 적거나 컨테이너명·이미지 패턴으로 매칭한다.

### 스토리지 노드 설치

스토리지 서버(Ubuntu 22.04 이상)에서 root 로 실행한다. `deploy/start-storage-agent.sh` 가 Python 확인, smartmontools 설치, 에이전트 설치, 설정 파일, systemd 유닛을 차례로 한다. 몇 번을 다시 실행해도 된다. 무엇을 모으는지는 2장 '스토리지 에이전트', 설정 키는 4장 '스토리지 에이전트 설정' 에 있다.

```bash
git clone --filter=blob:none --sparse https://github.com/TAEHOONLIMKOREA/KETI_ServerRunBoard.git && cd KETI_ServerRunBoard
git sparse-checkout init --cone && git sparse-checkout set agent_storage common deploy
sudo bash deploy/start-storage-agent.sh --dry-run --token <등록 토큰>   # 할 일만 보여 준다
sudo bash deploy/start-storage-agent.sh --token <등록 토큰> [--node nas01]
sudo bash deploy/start-storage-agent.sh                                # 설치한 노드: 갱신하고 다시 시작
journalctl -u runboard-storage-agent -f
```

토큰과 서버 주소는 GPU 노드와 같다. 몇 초 뒤 스토리지 대시보드에 새 `Storage_n` 카드가 나타난다.

| 옵션 | 기본값 | 뜻 |
|---|---|---|
| `--token T` | — | 등록 토큰 또는 노드 토큰. 첫 설치에 없으면 `중단: 처음 설치에는 --token 이 필요하다` |
| `--node NAME` | `hostname -s` | 노드 이름. 영문·숫자·`._-` 로 64자까지 |
| `--server URL` | `http://keties.iptime.org:55400` | 서버 주소 |
| `--prefix DIR` | `/opt/runboard-storage` | venv 를 만들 곳(`<prefix>/venv`). 절대 경로로 준다 |
| `--python PY` | `python3` | venv 를 만들 Python. 3.10 이상이어야 한다 |
| `--no-smart` | — | smartmontools 를 설치하지 않고 설정에 `smart = false` 를 적는다 |
| `--dry-run` | — | 바꾸는 명령을 실행하지 않고 보여 준다. 토큰은 찍지 않는다. root 가 아니어도 된다 |

- `--token`·`--server` 에는 따옴표·역슬래시·제어 문자를 쓸 수 없다 (설정 파일의 문자열에 그대로 적는다).
- 설정 파일이 이미 있으면 `--token`·`--node`·`--server`·`--no-smart` 는 설정을 바꾸지 않는다. 바꾸려면 파일을 고치고 `sudo systemctl restart runboard-storage-agent` 한다.

설치 순서:

1. `[1/5]` Python. `install-agent.sh` 의 1단계와 같다 (`deploy/python-env.sh`).
2. `[2/5]` smartmontools. `smartctl` 이 있으면 버전만 보이고, 7.0 보다 낮으면 `경고: smartctl <버전> 은 7.0 보다 낮아 SMART 를 읽지 못한다` 를 찍는다. 없으면 `apt-get install --no-install-recommends smartmontools` 로 설치한다 (배포판에 따라 권장 패키지로 메일 서버가 따라오므로 받지 않는다). `--no-smart` 면 건너뛴다.
3. `[3/5]` `<prefix>/venv` 를 만들고 `common`·`agent_storage` 를 임시 사본에서 설치·갱신한다. 3.10 보다 낮은 Python 으로 만든 venv 는 지우고 다시 만든다.
4. `[4/5]` `/etc/runboard/storage-agent.toml` 이 없을 때만 만든다. 토큰이 들어 있어 root 만 읽는 0600 이다. 디렉터리는 GPU 에이전트의 `agent.toml` 과 같이 쓴다.
5. `[5/5]` 유닛을 깔고 `systemctl enable` 한 뒤 `systemctl restart` 로 다시 시작한다. 끝에 `완료. 로그: journalctl -u runboard-storage-agent -f` 를, 처음 설치면 `확인: 대시보드(스토리지)에서 <노드> 카드를 본다` 를 찍는다.

처음 설치에 쓰는 설정 파일 (`<…>` 는 옵션 값이다. `--no-smart` 면 `smart = false`):

```toml
# RunBoard 스토리지 에이전트 설정. 우선순위: 이 파일 < 환경변수(RUNBOARD_*) < CLI 인자
server_url = "<서버 주소>"
token = "<등록 토큰>"
node_name = "<노드 이름>"
node_id = "<새 UUID>"   # 재부팅·호스트명 변경 뒤에도 같은 노드로 인식하는 고정 식별자
interval = 10.0             # 수집·보고 주기(초)
timeout = 5.0
collector = "system"
smart = true        # SMART(smartctl) 로 디스크 상태·온도를 읽는다
smart_interval = 1800.0     # 디스크마다 SMART 를 한 번씩 읽는 주기(초)
dir_usage_paths = []        # du 로 사용량을 잴 디렉터리. glob 을 쓸 수 있다. 예: ["/data/*"]
dir_usage_interval = 21600.0   # du 한 바퀴가 끝난 뒤 다음 바퀴까지(초)
exclude_mounts = []         # 보고하지 않을 마운트 위치 (glob)
```

- 디렉터리 사용량은 기본으로 재지 않는다. 잴 디렉터리를 `dir_usage_paths` 에 적고 에이전트를 다시 시작한다.
- ZFS 풀은 `zpool`·`zfs` 명령으로 읽으므로 ZFS 를 쓰는 노드에만 보인다. 명령이 없으면 풀이 없는 것으로 보고 오류를 남기지 않는다. md RAID 는 `/sys` 에서 읽는다.
- 스크립트가 직접 검사하는 곳에 걸리면 `중단: <사유>` 를 찍고 종료 코드 1 로 끝난다: root 가 아니다(`--dry-run` 제외), 레포에 `agent_storage` 가 없다(sparse checkout 이면 `sudo -u <계정> git -C <레포> sparse-checkout set … agent_storage common deploy` 를 함께 보인다), `--prefix` 가 절대 경로가 아니다, 첫 설치인데 `--token` 이 없거나 `--node`·`--token`·`--server` 형식이 틀렸다. 그 밖의 명령이 실패하면 그 명령의 종료 코드로 끝난다.

#### smartmontools 와 smartd

- 에이전트는 `smartctl -j`(JSON 출력, 7.0 이상)로 SMART 를 읽는다. Ubuntu 22.04 의 smartmontools 는 7.2 다.
- smartmontools 를 설치하면 `smartd`(`smartmontools.service`, 별칭 `smartd.service`)도 켜지고 바로 돈다. 기본 설정(`/etc/smartd.conf` 의 `DEVICESCAN -d removable -n standby -m root …`)으로 모든 디스크를 30분마다 검사해 바뀐 값과 문제를 시스템 로그에 남기고, 문제가 생기면 root 에게 메일을 보내려 한다 (메일 프로그램이 없으면 보내지 못한다). 잠든 디스크는 깨우지 않는다. 가상 머신에서는 뜨지 않는다.
- smartd 는 에이전트와 상관없이 돈다. 필요 없으면 `sudo systemctl disable --now smartmontools` 로 끈다. 끄더라도 에이전트의 SMART 읽기는 그대로다.

#### 스토리지 에이전트 유닛

`agent_storage/systemd/runboard-storage-agent.service` 를 `/etc/systemd/system/` 에 깐다. venv 경로는 `--prefix` 에 맞춰 바꿔 쓴다.

- root 로 `/opt/runboard-storage/venv/bin/runboard-storage-agent run --config /etc/runboard/storage-agent.toml` 을 돌린다. smartctl 은 `CAP_SYS_RAWIO`·`CAP_SYS_ADMIN`, du 는 `CAP_DAC_READ_SEARCH` 가 있어야 해서다. 네트워크(`network-online.target`) 뒤에 시작하고 끝나면 5초 뒤 다시 띄운다.
- 보호 설정: `NoNewPrivileges`, `ProtectSystem=strict`(파일시스템 전체를 읽기 전용으로), `ProtectHome=read-only`, `PrivateTmp`, `ProtectKernelTunables`, `ProtectKernelModules`, `ProtectControlGroups`, `RestrictSUIDSGID`, `LockPersonality`.
- `PrivateDevices`(디스크 장치를 가린다), `CapabilityBoundingSet`, `ProtectProc`, `ProcSubset`, `MemoryDenyWriteExecute` 는 smartctl·du 를 막거나 실제 장비에서 시험하지 못해 두지 않았다.

### 업그레이드

```bash
# 서버
cd <레포> && git pull && cd deploy && docker compose up -d --build

# GPU 에이전트 (노드마다. sparse checkout 으로 받은 레포도 같다)
cd <레포> && git pull && sudo bash deploy/start-agent.sh

# 스토리지 에이전트 (노드마다)
cd <레포> && git pull && sudo bash deploy/start-storage-agent.sh
```

- 서버: 이미지를 다시 만들면서 웹도 다시 빌드한다. 새 표(계정·로그인 세션·스토리지·터미널 접속 정보·그룹)와 표에 필요한 열·인덱스는 서버가 시작할 때 만든다. `runboard.yaml` 이나 `settings.ini` 만 고쳤으면 `docker compose restart server` 로 충분하다. 재시작하면 열린 터미널은 끊기고 로그인 세션은 남는다 (DB 에 있다). 재시작 동안의 동작은 3장 '재시작과 복원' 에 있다.
- 서버별 권한이 없던 빌드에서 올리면 그때 있던 노드가 모두 '전체' 그룹(사용 수준)에 들어가 화면은 전과 같다. 그 뒤로 처음 보고하는 노드는 미배정이라 관리자만 본다. 팀 그룹을 만들어 구성원과 서버를 넣고 그 서버를 '전체' 그룹에서 빼면 그 팀만 본다 (3장 '서버별 권한').
- 로그인이 없던 빌드에서 올리면 모든 화면이 로그인을 요구하므로 바로 첫 관리자를 만든다 (위 '첫 관리자'). README 에 진짜 등록 토큰이 적혀 있던 빌드였다면 토큰도 바꾼다 (아래 '등록 토큰 바꾸기').
- GPU 에이전트: 패키지를 다시 설치하고 유닛을 다시 깐 뒤 에이전트와 중계를 다시 시작한다. `agent.toml` 은 그대로다. 중계를 다시 시작하므로 중계를 거쳐 열려 있던 `docker attach`·`exec -it`·`logs -f` 는 2초 뒤 끊긴다 (2장 'Docker 소켓 중계').
- 스토리지 에이전트: 패키지를 다시 설치하고 유닛을 다시 깐 뒤 다시 시작한다. `storage-agent.toml` 은 그대로이고, 파일에 없는 키는 기본값을 쓴다.

옛 `agent/` 로 설치한 GPU 노드: 폴더가 `agent_gpu/` 로 바뀌었다. 옛 sparse checkout(`agent common deploy`)은 `git pull` 을 해도 `agent_gpu/` 를 받지 않으므로 받을 폴더를 바꾼 뒤 설치한다. 바꾸지 않고 `start-agent.sh` 를 돌리면 이 명령을 알려 주고 멈춘다. 옛 에이전트도 지금 서버에 그대로 보고하므로 노드는 서버와 따로 옮겨도 된다.

```bash
cd <레포>
git pull
git sparse-checkout set agent_gpu common deploy
sudo bash deploy/start-agent.sh
sudo rm -rf agent    # 옛 폴더가 남았으면 (레포 루트에서)
```

- 옛 `agent/` 폴더에는 예전 설치 때 root 로 생긴 `build/`·`runboard_agent.egg-info/` 가 남아 git 이 지우지 못한다. 추적하는 파일은 없으므로 `sudo rm -rf agent` 로 지운다. `common/` 안의 같은 찌꺼기는 두어도 된다 (설치는 임시 사본에서 그것을 빼고 빌드한다).

### 등록 토큰 바꾸기

등록 토큰(`auth.shared_token`)은 노드가 보고마다 보내는 공용 비밀값이다. 새었거나 새었을 수 있으면 바꾼다. README 에 진짜 토큰을 적던 때의 빌드는 메뉴얼 화면으로 그 토큰을 서버 주소에 닿는 누구에게나 보였으므로, 그 빌드를 띄운 적이 있으면 한 번 바꾼다. 지금 README 에는 자리표시 `<등록 토큰>` 만 있고 메뉴얼은 관리자에게만 서버에서 받은 토큰을 채워 보인다 (7장 '메뉴얼').

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'   # 새 토큰
```

1. 노드마다 설정 파일의 `token = "…"` 줄을 새 값으로 고친다. 고치기만 하고 아직 다시 시작하지 않는다.
2. 서버: `deploy/runboard.yaml` 의 `auth.shared_token` 을 같은 값으로 바꾸고 `deploy/` 에서 `docker compose restart server` 한다. 메뉴얼의 설치 명령은 웹을 다시 빌드하지 않아도 새 토큰으로 채워진다.
3. 노드마다 에이전트를 다시 시작한다.

| 노드 | 설정 파일 | 다시 시작 |
|---|---|---|
| GPU | `/etc/runboard/agent.toml` (root:runboard 0640) | `sudo systemctl restart runboard-agent` |
| GPU (컨테이너) | `RUNBOARD_TOKEN` | 새 값으로 컨테이너를 다시 만든다 |
| 스토리지 | `/etc/runboard/storage-agent.toml` (root 0600) | `sudo systemctl restart runboard-storage-agent` |

- 시작 스크립트를 `--token` 으로 다시 실행해도 있는 설정 파일은 바뀌지 않는다.
- 서버와 노드의 토큰이 다른 동안 그 노드의 보고는 401 로 거절되고(에이전트 로그 `인증 실패 HTTP 401: 토큰을 확인하라`) 대시보드에서 비활성화로 보인다. 다시 시작한 에이전트는 바로 다시 붙는다.
- 노드 토큰(`auth.node_tokens`)으로 보고하는 노드는 등록 토큰과 상관없다. 노드 토큰도 같은 방법으로 서버의 `node_tokens` 값과 그 노드의 `token` 을 함께 바꾼다.
- 토큰에 따옴표·역슬래시를 넣지 않는다 (설정 파일의 문자열에 그대로 적는다).

### 터미널 운영

대시보드 카드와 노드 상세의 터미널 버튼은 서버가 노드에 SSH 로 접속해 브라우저와 잇는 창을 연다 (흐름은 3장 '터미널', 설정 키는 4장 'runboard.yaml' 의 `terminal`). 이용자와 관리자만 연다. 노드 쪽에는 설치할 것이 없고, sshd 가 비밀번호(또는 키보드 대화형) 로그인을 받으면 된다. 관리자가 할 일은 노드마다 호스트 키를 등록하는 것이다.

#### 호스트 키 등록과 확인

- 호스트 키를 등록하기 전에는 그 노드의 터미널이 열리지 않는다 (`호스트 키가 등록되지 않았다`). 관리 화면 `서버(노드)` 탭의 `호스트 키` 칸에서 `등록` 을 누르거나, 관리자로 터미널 창을 열면 보이는 `호스트 키 등록` 을 누른다.
- 서버는 터미널이 쓸 주소로 노드에 붙어 키 교환까지만 하고 그 키를 저장한다. 자격 증명은 보내지 않는다. 표에는 지문(`SHA256:…`)의 앞 16자가 보이고 마우스를 올리면 전체가 보인다. 서버 로그에도 `노드 <식별자>(<종류>) 호스트 키 등록 (<주소>:<포트>): SHA256:…` 이 남는다.
- 등록은 그 순간 그 주소가 낸 키를 믿는 것이다. 등록한 뒤 노드에서 지문을 맞춰 본다. 노드에 RSA 호스트 키가 있으면 RSA 키가 등록된다.

```bash
# 노드에서. 키 종류마다 한 줄씩 찍는다. 등록한 지문과 같은 줄이 하나 있어야 한다
cat /etc/ssh/ssh_host_*_key.pub | ssh-keygen -lf -
```

- 맞는 줄이 없으면 `초기화` 하고 그 주소가 정말 그 노드인지 본다. 보고된 IP 는 등록 토큰을 가진 누구나 바꿀 수 있으므로(11장 '접근과 보안') 미심쩍으면 SSH 주소를 직접 적는다.
- 노드를 다시 설치해 호스트 키가 바뀌면 터미널은 `호스트 키가 등록된 키와 다르다. 관리자가 키를 다시 등록해야 한다` 로 열리지 않고 서버 로그에 `터미널 호스트 키 불일치: …` 가 남는다. 노드에서 새 지문을 확인하고 `초기화` 한 뒤 `등록` 한다.
- SSH 주소를 바꿔도 등록한 키는 그대로다. 새 주소가 다른 키를 내면 불일치로 거절된다. 노드를 지우면 그 노드의 SSH 주소와 호스트 키도 지워진다.

#### 접속 허용 범위

| 설정 | 기본 | 뜻 |
|---|---|---|
| `SSH 주소` (관리 `서버(노드)` 탭) | 비움: 보고된 IP, 포트 22 | `호스트[:포트]`. `:2222` 처럼 포트만 적으면 보고된 IP 에 그 포트다. IPv6 는 `[주소]:포트`. 주소를 적으면 `allowed_networks` 를 보지 않는다 |
| `terminal.allowed_networks` | `10.0.0.0/8`, `192.168.0.0/16` | SSH 주소를 적지 않은 노드는 보고된 IP 가 이 안이어야 한다. 아니면 `보고된 주소를 쓸 수 없다` |
| `terminal.allowed_clients` | `127.0.0.0/8`, `10.0.0.0/8`, `192.168.0.0/16`, `::1/128`, `fc00::/7` | 서버가 본 브라우저의 접속 주소가 이 안이어야 한다. 아니면 `외부망에서는 터미널을 열 수 없다` |
| `terminal.enabled` | `true` | `false` 면 `터미널을 쓰지 않도록 설정돼 있다` |

- 두 목록 모두 Docker 브리지 대역과 겹치는 `172.16.0.0/12` 를 뺐다 (컨테이너의 서버는 외부 접속을 브리지 게이트웨이 주소로 볼 수 있다). 그 대역의 노드는 SSH 주소를 적는다.
- 보고된 IP 는 `10.255.255.255` 로 가는 경로의 출발 주소다 (2장 '수집하는 것'). NIC 가 여럿인 노드에서는 서버가 닿는 주소가 아닐 수 있으므로 SSH 주소를 적는다.
- 외부에서도 열려면 `allowed_clients` 에 `"0.0.0.0/0"` 과 `"::/0"` 을 더하고 서버를 다시 시작한다. 서버가 HTTP 라 노드 계정의 비밀번호와 입출력이 인터넷을 평문으로 지난다.
- 내부망에서 DDNS 이름(`http://keties.iptime.org:55400`)으로 열면 공유기의 헤어핀 NAT 를 지나 서버에는 공유기 쪽 주소로 보인다. 그 주소가 내부망 주소면 열리고 공인 주소면 `외부망에서는 터미널을 열 수 없다` 다. 그때는 내부망에서 `http://10.0.3.54:55400` 으로 연다. 주소가 다르면 브라우저 저장소도 따로라 그 주소에서 다시 로그인한다.
- 서버가 본 브라우저 주소는 서버 로그의 접근 로그 줄 맨 앞에 있다: `INFO:     <주소>:<포트> - "GET /api/v1/terminal/<종류>/<식별자> HTTP/1.1" 200 OK`. 서버 호스트에서 `localhost:55400` 으로 연 접속은 Docker 의 userland proxy 를 거쳐 브리지 게이트웨이 주소로 보이므로 기본 설정에서는 막힌다.

#### 실패 제한과 fail2ban

- 터미널 로그인은 모두 서버(10.0.3.54)에서 노드로 간다. 노드의 sshd 와 fail2ban 에는 모든 사용자의 실패가 한 주소에서 온 것으로 보인다. fail2ban 기본 sshd 감옥은 10분 안에 5번 실패한 주소를 막고, 그동안 그 노드의 터미널은 모두 `연결할 수 없다` 로 끝난다.
- 그래서 서버가 실패를 묶어 센다. 접속 한 번에 비밀번호는 한 번만 보낸다. 흐르는 10분 동안 (계정, 노드)마다 3번, 노드마다(모든 계정) 4번 인증에 실패하면 `접속 실패가 너무 많다. 잠시 뒤 다시 한다` 로 더 보내지 않는다. 비밀번호를 보내고 인증되지 않은 접속은 노드가 끊거나 시간이 다 돼도 실패로 센다. 인증 결과를 기다리는 접속도 한 번으로 센다 (그 몫 때문에 막히면 `터미널을 더 열 수 없다`). 실패 기록은 서버 메모리에 있어 서버를 다시 시작하면 지워진다.
- 노드의 fail2ban 이 서버를 막지 않게 하려면 노드의 `/etc/fail2ban/jail.local` 에 서버 주소를 예외로 두고 `sudo systemctl restart fail2ban` 한다. 그러면 RunBoard 를 거친 실패는 서버의 위 제한만 받는다.

```ini
[DEFAULT]
ignoreip = 127.0.0.1/8 ::1 10.0.3.54
```

- 동시 터미널은 계정마다 `terminal.max_per_account`(4), 서버 전체 `terminal.max_total`(32) 개다. 열고 첫 메시지를 기다리는 소켓은 브라우저 주소마다 4개, 전체 16개다. 넘으면 `터미널을 더 열 수 없다`.
- 관리 화면에서 계정을 지우거나 대기자로 내리거나 비밀번호를 재설정하면 그 계정의 터미널이 바로 닫힌다 (`로그인이 끝났다`). 명령줄로 하면 열린 터미널은 다음 확인(30초마다)에서 닫힌다.
- 서버는 비밀번호, 세션 토큰, 터미널 입출력을 로그에 남기지 않는다. 열림·닫힘·실패만 남는다 (아래 '로그'). 노드에서는 sshd 로그(`journalctl -u ssh`)에 서버 주소에서 온 로그인으로 남는다.

### 로그

| 대상 | 보는 법 |
|---|---|
| 서버 | `docker compose logs -f server` (`deploy/` 에서). 컨테이너에 시간대 설정이 없어 시각은 UTC 다 |
| GPU 에이전트 | `journalctl -u runboard-agent -f` |
| 중계 | `journalctl -u runboard-docker-proxy -f` |
| 스토리지 에이전트 | `journalctl -u runboard-storage-agent -f` |

로그는 `<시각> <수준> <모듈>: <메시지>` 한 줄씩이고 표준 오류로 나간다. 서버에는 uvicorn 의 접근 로그(`INFO:     <주소>:<포트> - "<요청>" <상태>`. 보고마다 한 줄, 열린 화면마다 1초에 한 줄, 스토리지 화면은 5초에 한 줄)도 섞인다. 로그인·가입·계정 변경은 따로 남기지 않으므로 접근 로그의 `"POST /api/v1/auth/login HTTP/1.1" 401 Unauthorized` 같은 줄로 본다. 에이전트에는 보고마다 httpx 요청 로그 한 줄이 남는다.

| 로그 | 어디 | 뜻 |
|---|---|---|
| `RunBoard server <버전> 시작 (db=…)` | 서버 | 시작. DB 주소의 비밀번호는 가린다 |
| `복원: 노드 N (비활성화로 시작), 열린 작업 N, 세션 N (모두 미확인으로 시작), 공지 N`, `복원: 스토리지 노드 N (비활성화로 시작)` | 서버 | 시작 때 DB 에서 읽은 것 |
| `밀린 5분 집계: 버킷 N개, 행 N개`, `보존 기간 정리: <표> N행, …` | 서버 | 이력 집계와 보존 정리 |
| `새 노드 등록: <식별자> (호스트 <호스트명>) → <화면 이름>`, `새 스토리지 노드 등록: …` | 서버 | 처음 본 노드 |
| `노드 <식별자> 연결 상태 online → delayed`, `스토리지 노드 <식별자> 연결 상태 …` | 서버 | tick 이 본 연결 상태 악화. 복귀는 남지 않는다 |
| `노드 <식별자>: 24시간 넘게 끊겨 세션 N개 종료` | 서버 | 미확인 세션을 `node_offline_timeout` 으로 끝냈다 |
| `노드 <옛 식별자> 의 세션 N개를 노드 <새 식별자> 가 이어받는다 …` | 서버 | 식별자가 바뀐 노드가 세션을 이어받았다 (3장 '식별자가 바뀔 때') |
| `노드 <식별자> 가 보고한 프로세스의 세션이 노드 <다른 식별자> 에 열려 있다 …` | 서버 | 그 프로세스의 실행 중 세션이 다른 노드에 있어 세션을 만들지 않았다. 한 머신에 에이전트가 둘인지 본다 |
| `인증 실패: node=<호스트명>`, `인증 실패: storage node=<호스트명>` | 서버 | 토큰이 맞지 않는 보고 |
| `노드 <화면 이름> 시계 오차 <초>s: 수신 시각으로 대체`, `스토리지 노드 <화면 이름> 시계 오차 …` | 서버 | 시계 오차가 60초를 넘는다. 보고마다 남는다 |
| `노드 <식별자> 이름 변경: <전> → <후>`, `노드 삭제: <화면 이름> (<식별자>)` (스토리지 노드는 앞에 `스토리지` 가 붙는다) | 서버 | 관리 작업 |
| `노드 <식별자>(<종류>) 호스트 키 등록 (<주소>:<포트>): SHA256:…`, `… 호스트 키 초기화`, `… SSH 주소: <주소>:<포트>` | 서버 | 터미널 관리 작업 |
| `노드 <식별자>(<종류>) 호스트 키 가져오기 실패 (<주소>:<포트>): <사유>` | 서버 | 호스트 키를 가져오지 못했다 |
| `터미널 열림: <아이디> → <화면 이름> (<SSH 계정>@<주소>:<포트>, 접속 <브라우저 주소>)` | 서버 | 셸이 열렸다. SSH 계정은 인증에 성공한 것이다 |
| `터미널 닫힘: … , <N>초)` | 서버 | 닫혔다. 열려 있던 시간을 덧붙인다 |
| `터미널 인증 실패: <아이디> → <화면 이름> (<주소>:<포트>, 접속 <브라우저 주소>)` | 서버 | 노드가 계정·비밀번호를 거절했다 |
| `터미널 접속 실패: … : <예외 종류>`, `터미널 셸 열기 실패: … : <예외 종류>` | 서버 | 연결·시간 초과·SSH 오류, 셸(PTY)을 열지 못했다. 예외 글은 SSH 계정이 들어 있을 수 있어 남기지 않는다 |
| `터미널 호스트 키 불일치: …`, `터미널: 등록된 호스트 키를 읽을 수 없다: …` | 서버 | 노드가 등록한 키와 다른 키를 냈다, 저장된 키가 깨졌다 |
| `tick 실패`, `스토리지 tick 실패` | 서버 | tick 중 예외. 남은 일을 건너뛰고 다음 tick 에서 다시 한다 |
| `<표> 행을 쓰지 못해 건너뛴다 (id <ID>): <오류>` | 서버 | DB 가 받지 않는 작업·세션 행을 건너뛰었다 (3장 '작업과 세션' 의 저장 시점) |
| `스토리지 노드 <식별자> 의 5분 버킷(<시각>)을 쓰지 못해 버린다: <오류>`, `종료 때 스토리지 버킷 저장 실패` | 서버 | 스토리지 이력 한 칸을 쓰지 못했다 |
| `세션 조회 실패` (스택) | 서버 | 로그인 세션을 DB 에서 읽지 못했다. 그 요청은 로그인하지 않은 것으로 본다 |
| `web_dist 에 index.html 이 없다: <경로> (API 만 제공)` | 서버 | 웹 빌드가 없다 |
| `<표> 행을 건너뛴다 (값이 올바르지 않다)` | 서버 | DB 의 등록 정보·공지 행이 규칙에 맞지 않는다 |
| `시작: node=<이름> collector=<수집기> server=<주소> 주기=동작 중 1s / 유휴 30s` | GPU 에이전트 | 시작 |
| `시작: node=<이름> collector=<수집기> server=<주소> 주기=10s smart=켬` | 스토리지 에이전트 | 시작 |
| `보고 주기 1s (GPU 동작 중)`, `보고 주기 30s (GPU 유휴)` | GPU 에이전트 | 보고 주기가 바뀌었다 |
| `보고 실패 (N회, 다음 재시도 Ns 후): …` | 두 에이전트 | 첫 실패와 10회마다. 토큰이 틀리면 사유가 `인증 실패 HTTP 401: 토큰을 확인하라` 다 |
| `서버 연결 복구 (실패 N회 후)` | 두 에이전트 | 실패 뒤 첫 성공 |
| `Docker 조회 불가 (60초 후 재시도): …` | GPU 에이전트 | Docker 소켓에 붙지 못한다 |
| `수집 실패` (스택) | 두 에이전트 | 보고를 만들지 못했다. GPU 는 1초, 스토리지는 주기(10초) 뒤 다시 한다 |
| `smart 워커 실패`, `zpool 워커 실패`, `du 워커 실패` (스택) | 스토리지 에이전트 | 워커 한 바퀴가 예외로 끝났다. 다음 바퀴에 다시 한다 |
| `Docker 소켓 중계 시작: …`, `Docker 소켓 중계 종료 …` | 중계 | 시작과 종료. 2초 안에 끝나지 않은 연결 수를 덧붙인다 |
| `컨테이너 생성: <이름> ← <계정> (uid N, pid N)` | 중계 | 라벨을 붙였다. root 면 `, root 라 소유자 라벨 없음` 이 붙는다 |
| `거부: <계정> (uid N, pid N) <사유>` | 중계 | 요청을 거부했다 |

### 문제 해결

#### 소유자가 미확인으로 나올 때

서버는 추정하지 않는다. 사용자가 할 일은 3장 '작업 유형과 소유자 판정' 의 표에 있다.

- 관리 화면에서 등록 정보를 고치면 돌고 있는 작업도 다음 보고 때 다시 판정한다.
- 판정은 프로세스를 처음 볼 때 한다. 그때 에이전트가 Docker 에서 컨테이너 정보를 얻지 못했으면 라벨과 이름 없이 판정된 채 남는다. Docker 접근을 고친 뒤(조회 캐시 60초) 관리 화면에서 등록 정보를 하나 저장하면 열린 작업을 다시 판정한다.
- 라벨 값이 등록된 이름·별칭이 아니면 소유자 미확인이 아니라 그 값이 `미등록` 소유자로 보인다. 소유자 미확인 작업은 `/users/_unknown` 에 모인다.

#### 노드가 비활성화로 보일 때

마지막 보고 뒤 보고 주기 + 30초가 지나면 비활성화다 (GPU 노드는 동작 중 31초·유휴 60초, 스토리지 노드는 40초). 노드는 지울 때까지 목록에 남는다. 노드에서 에이전트를 본다. 스토리지 노드는 유닛 이름이 `runboard-storage-agent` 이고 아래 로그는 두 에이전트가 같다.

```bash
systemctl status runboard-agent
journalctl -u runboard-agent -n 50 --no-pager
```

| 에이전트 로그 | 조치 |
|---|---|
| `인증 실패 HTTP 401: 토큰을 확인하라` | `agent.toml`(스토리지 노드는 `storage-agent.toml`)의 `token` 이 서버의 `auth.shared_token` 이나 이 노드의 `auth.node_tokens` 와 맞는지 본다. 서버를 예시 설정으로 다시 띄웠거나 토큰을 바꾼 뒤라면 서버 쪽 토큰이 바뀐 것이다 (위 '서버 배포', '등록 토큰 바꾸기') |
| `ConnectError`, `ConnectTimeout` | `server_url` 의 주소·포트(55400)와 그 사이 방화벽을 본다 |
| `HTTP 500` | 서버 로그를 본다. 서버가 DB 에 쓰지 못하면 샘플을 쓰거나 상태가 바뀐 보고가 500 으로 실패한다 |
| `수집 실패` 가 주기마다 | 노드 이름·식별자 형식처럼 보고를 만들지 못하는 문제다. 스택에 사유가 있다 |

- 서버가 다시 시작했다면 에이전트가 다시 붙기까지 최대 60초 기다린다.
- 스토리지 에이전트의 로그가 조용한데 보고가 끊겼으면 노드에서 `df -l` 이 멈추는지 본다. 커널 안에서 멈춘 로컬 파일시스템은 보고 루프도 세운다 (11장 '스토리지 에이전트').
- 노드를 없앴다면 그 노드에서 에이전트를 멈추고(`sudo systemctl disable --now runboard-agent`, 스토리지 노드는 `runboard-storage-agent`) 비활성화가 되기를 기다린 뒤 지운다 (8장 'runboard-server nodes').

#### Docker 중계 문제

- `docker` 명령이 실패하면 `journalctl -u runboard-docker-proxy` 와 `systemctl status runboard-docker-proxy.socket runboard-docker-proxy.service docker.socket docker` 를 본다. `runboard: Docker 데몬(/run/runboard-docker/docker.sock)에 연결할 수 없다` 는 dockerd 가 진짜 소켓에서 듣지 않는다는 뜻이다.
- `runboard: Docker 진짜 소켓 폴더(...)는 컨테이너에 마운트할 수 없다` 는 의도한 거부다. Docker 소켓이 필요한 컨테이너에는 `/var/run/docker.sock` 을 마운트한다.
- 중계를 걷어내고 원래 소켓으로 돌아가려면 `sudo bash deploy/start-agent.sh --remove-docker-proxy` 를 한다.

#### 수집 오류 뱃지

GPU 노드는 노드 상세의 '수집 오류·미지원 항목' 에서 범위·항목·코드를 본다 (2장 '실패 처리').

| 항목·코드 | 조치 |
|---|---|
| `nvml_init` | 드라이버를 확인한다 (`nvidia-smi`). 고칠 때까지 GPU 없이 노드 정보만 온다 |
| `process_util` `NOT_SUPPORTED` | GPU·드라이버가 프로세스별 사용률을 주지 않는다. 고칠 것은 없고 그 GPU 에 프로세스가 있는 동안 `수집 오류` 뱃지가 붙는다 |
| `container` `NO_PERMISSION` | 에이전트가 Docker 에 붙지 못한다. `runboard` 계정이 `docker` 그룹에 있는지, 소켓이 있는지 본다 |
| `container` `NOT_FOUND` | Docker 에 없는 컨테이너다 (사라졌거나 Docker 가 아닌 런타임) |
| `cmdline` `NO_PERMISSION` | 명령어를 읽을 권한이 없다 |

#### 스토리지 수집 오류

스토리지 상세의 `수집 오류` 표에서 범위·항목·코드·내용을 본다. 오류·권한 없음은 노드 건강을 적어도 `주의` 로 올리고(대시보드 위의 `주의 N`) 카드에 `수집 오류` 뱃지를 붙인다. 미지원(`NOT_SUPPORTED`)은 흐리게 보이고 건강을 올리지 않는다. `양호`·`주의`·`위험` 은 건강(용량 행·볼륨·디스크·RAID)이고 `정상`·`지연`·`비활성화` 는 노드의 연결 상태다 (3장 '스토리지 노드').

| 범위·항목·코드 | 내용 | 조치 |
|---|---|---|
| `node` `smart` `NOT_SUPPORTED` | `smartctl 이 없다`, `smartctl <버전> 은 JSON 출력이 없다. 7.0 이상이 필요하다` | smartmontools 7.0 이상을 설치한다. SMART 를 읽지 않으려면 `smart = false` |
| `disk:<이름>` `smart` `NOT_SUPPORTED` | smartctl 의 사유 | USB 브리지·하드웨어 RAID 뒤의 디스크처럼 SMART 를 주지 않는 장치다. 고칠 것은 없다 |
| `disk:<이름>` `smart` `NO_PERMISSION` | `… Permission denied` | 에이전트가 root 로 돌지 않는다. `start-storage-agent.sh` 로 유닛을 다시 깐다 |
| `disk:<이름>` `smart` `ERROR` | smartctl 의 첫 메시지, `시간 초과` | `sudo smartctl -a /dev/<이름>` 으로 직접 본다. smartctl 하나의 제한은 30초다 |
| `node` `smart`·`zpool` `ERROR` | `응답 없음` | 명령 하나가 제한 시간의 3배(smartctl 90초, zpool 45초)를 넘게 돌고 있다. 장치나 풀이 멈췄는지 본다. 그동안 지난 값을 보낸다 |
| `node` `zpool` `ERROR` | `zpool list: …`, `zfs list: …`, `zpool status: …` | 그 명령을 직접 돌려 본다. 지난 값을 그대로 둔다 |
| `volume:<마운트>` `statvfs` `ERROR`·`NO_PERMISSION` | `응답 없음` 또는 OS 오류 | `응답 없음` 은 fuseblk(ntfs-3g 등) 마운트가 5초 안에 답하지 않았다는 뜻이다 |
| `node` `diskstats`·`mountinfo` `ERROR` | | `/proc` 을 읽지 못했다 |
| `node` `limit` `NOT_SUPPORTED` | `<목록> N개 중 M개만 보낸다` 등 | 보고 한도를 넘어 잘랐다 (11장 '스토리지 에이전트') |
| `<범위>` `validation` `ERROR` | `보고 형식에 맞지 않아 뺐다: …` | 그 항목만 뺐다 |

- 디렉터리 사용량(`du`)의 문제는 수집 오류가 아니라 `디렉터리` 표의 그 줄에 나온다: `시간 초과`(30분), `응답 없음`(1시간 30분 넘게 도는 중), `없는 경로다`, `디렉터리가 아니다`, `심볼릭 링크라 재지 않는다`, du 의 오류 첫 줄(일부를 읽지 못했다. 값은 읽은 만큼이다), `du 종료 코드 N`.
- 볼륨이 보이지 않으면: 보내는 파일시스템은 ext2~4·xfs·btrfs·zfs·f2fs·jfs·reiserfs·bcachefs·fuseblk·exfat 뿐이다 (NFS·CIFS·`fuse.*` 같은 원격 파일시스템, tmpfs·vfat 등은 빠진다). `/boot/efi`, `/snap/`·`/var/snap/`·`/run/`·`/var/lib/docker/`·`/var/lib/containerd/`·`/var/lib/kubelet/` 아래, `exclude_mounts` 에 맞는 마운트, 같은 장치의 두 번째 마운트도 보내지 않는다 (2장 '스토리지 에이전트').
- 막 시작한 노드에 SMART 값과 ZFS 풀 상태가 비어 있으면 워커가 첫 바퀴를 끝낼 때까지 기다린다.
- `읽기 전용` 뱃지는 파일시스템 자체가 읽기 전용으로 마운트됐다는 뜻이다 (오류로 ext4 가 읽기 전용으로 다시 마운트된 경우 등). 노드에서 `dmesg` 를 본다.

#### 로그인할 수 없을 때

| 화면의 글 | 까닭 | 조치 |
|---|---|---|
| `아이디 또는 비밀번호가 맞지 않다` | 아이디가 없거나 비밀번호가 틀렸다 | 관리자가 `계정` 탭에서 비밀번호를 재설정한다 |
| `로그인 시도가 너무 많다. 잠시 뒤 다시 한다` | 같은 아이디를 같은 주소에서 5번 틀리면 5분 동안 막는다. 주소마다·아이디마다의 제한도 있다 (3장 '로그인과 권한'). 내 정보의 비밀번호 변경에서 현재 비밀번호를 틀려도 센다 | 기다린다. 기록은 서버 메모리에 있어 서버를 다시 시작하면 지워진다 |
| `가입 신청이 너무 많다. 잠시 뒤 다시 한다` | 한 주소에서 1시간에 50번 넘게 가입을 시도했다 | 기다린다. DDNS 이름으로 들어온 내부망 사용자들은 공유기 주소 하나로 보일 수 있으므로 `http://10.0.3.54:55400` 으로 연다 |
| `가입 신청이 너무 많다` | 대기자가 100명이다 | 관리자가 `계정` 탭에서 대기자를 승인하거나 거절한다 |
| `이미 쓰는 아이디다: <아이디>` | | 다른 아이디로 가입한다 |
| `승인 대기 중` 화면 | 대기자다 | 관리자가 `계정` 탭에서 이용자나 관리자로 바꾼다. 화면은 15초 안에 열린다 |
| 다시 로그인 화면이 나온다 | 세션이 끝났다: 14일 동안 쓰지 않았다, 로그인한 지 30일이 지났다, 다른 곳에서 비밀번호를 바꿨다, 관리자가 비밀번호를 재설정하거나 계정을 지웠다, 같은 계정의 로그인이 10개를 넘어 가장 오래된 것이 지워졌다 | 다시 로그인한다. 기간은 `auth.session_days`·`auth.session_max_days` 다 |
| `관리자가 한 명은 있어야 한다` | 마지막 관리자를 내리거나 지우려 했다 | 다른 관리자를 먼저 만든다 |

- DDNS 이름과 `10.0.3.54` 처럼 주소가 다르면 로그인도 따로다 (브라우저 저장소가 주소마다 따로다).
- 관리자 비밀번호를 잊었으면 위 '첫 관리자' 의 `accounts reset-password` 를 쓴다.
- `runboard-server nodes` 가 `오류: 관리자 계정으로 로그인해야 한다: --user <아이디>` 로 끝나면 `--user <아이디>` 를 붙인다 (8장 'runboard-server nodes').

#### 터미널이 열리지 않을 때

터미널 창 위쪽 막대에 서버가 준 까닭이 나온다.

| 창의 글 | 까닭 | 조치 |
|---|---|---|
| `외부망에서는 터미널을 열 수 없다` | 서버가 본 브라우저 주소가 `terminal.allowed_clients` 밖이다 | 내부망에서 연다. DDNS 이름으로 들어와 공인 주소로 보이면 `http://10.0.3.54:55400` 으로 연다 (위 '접속 허용 범위') |
| `터미널을 쓰지 않도록 설정돼 있다` | `terminal.enabled: false` | |
| `노드 주소가 없다`, `보고된 주소를 쓸 수 없다` | 보고된 IP 가 없거나 `allowed_networks` 밖이다 | 관리 `서버(노드)` 탭에서 SSH 주소를 적는다 |
| `호스트 키가 등록되지 않았다` | | 관리자가 호스트 키를 등록한다 (위 '호스트 키 등록과 확인') |
| `호스트 키를 가져오지 못했다: <사유>` | 등록할 때 노드에 붙지 못했다 (`응답이 없다`, `연결할 수 없다`, `SSH 서버와 키를 주고받지 못했다` 등) | 노드의 sshd·주소·포트를 본다 |
| `호스트 키가 등록된 키와 다르다. 관리자가 키를 다시 등록해야 한다` | 그 주소의 SSH 서버가 다른 키를 냈다 (노드 재설치, 주소 변경, 다른 머신) | 노드에서 지문을 확인하고 `초기화` 한 뒤 `등록` 한다 |
| `인증에 실패했다` | 노드가 계정·비밀번호를 거절했다. 비밀번호를 보낸 접속만 실패로 센다 | 계정·비밀번호를 본다. root 는 Ubuntu 기본(`PermitRootLogin prohibit-password`)으로 비밀번호 로그인이 막혀 있다. 노드의 sshd 가 비밀번호·키보드 대화형 로그인을 받지 않으면(비밀번호를 보내지 않아 세지 않는다), PAM 이 비밀번호를 두 번 묻거나 OTP 를 물어도 이렇다 (11장 '터미널') |
| `연결할 수 없다` | TCP 연결 실패, 시간 초과(`terminal.connect_timeout_s`, 10초), SSH 오류, 쓸 수 없는 SSH 주소(`a..b` 등). 비밀번호를 보낸 뒤라면 실패로 센다 | 노드의 sshd·방화벽·포트, 관리 화면의 SSH 주소를 본다. 노드의 fail2ban 이 서버 주소를 막았는지 본다 (`sudo fail2ban-client status sshd`) |
| `셸을 열 수 없다` | SSH 로그인은 됐지만 셸(PTY)을 열지 못했다 | 노드 sshd 의 `PermitTTY` 등 설정을 본다 |
| `SSH 계정에 쓸 수 없는 글자가 있다` | SSH 계정에 SSH 가 받지 않는 글자(방향 표시 문자 등)가 들어 있다 | 다시 적는다 |
| `터미널을 더 열 수 없다` | 동시 터미널 상한, 첫 메시지 대기 상한, 또는 인증 결과를 기다리는 접속이 실패 몫을 다 잡았다 | 다른 터미널을 닫거나 잠시 뒤 다시 한다 |
| `접속 실패가 너무 많다. 잠시 뒤 다시 한다` | 흐르는 10분 동안 (계정, 노드) 3번 또는 노드 4번 인증에 실패했다 | 10분 안에 풀린다 (위 '실패 제한과 fail2ban') |
| `로그인이 필요하다`, `로그인이 끝났다` | RunBoard 세션이 없거나 끝났다 | 창이 로그인 화면으로 가고 로그인하면 돌아온다 |
| `승인 대기 중인 계정이다` | 대기자다 | |
| `노드가 없다: <식별자>` | 노드가 지워졌다 | |
| `다른 사이트에서는 열 수 없다` | 다른 사이트의 페이지가 WebSocket 을 열었다 (`Origin` 이 `Host` 와 다르다) | RunBoard 화면의 버튼으로 연다 |
| `접속 정보가 오지 않았다`, `잘못된 메시지다` | 연결 뒤 10초 안에 접속 메시지가 오지 않았거나 형식이 틀렸다 | 창을 새로 연다 |
| `서버 오류로 열 수 없다` | 세션·노드 조회 중 서버 오류 | 서버 로그를 본다 |
| `연결이 끊겼다`, `연결 끊김`, `연결 실패` | 연 뒤 SSH 나 WebSocket 이 끊겼다 (서버 재시작 등). `연결 실패` 는 접속 메시지를 보내기 전에 끊긴 것이다 | `다시 연결` 을 누른다 |

## 10. 개발

![레포 구성과 패키지 의존](docs/img/repo-layout.svg)

### 레포 구성

| 경로 | 내용 |
|---|---|
| `common/` | `runboard-common`: 보고 스키마. GPU 보고(`runboard_common/schemas.py`)와 스토리지 보고(`storage.py`) |
| `agent_gpu/` | `runboard-agent`(패키지 `runboard_agent`): CLI(`main.py`), 설정(`config.py`), 보고 주기(`cadence.py`), 수집기(`collector/nvml.py`, `collector/fake.py`), `/proc`·Docker 보강(`enrich.py`), 비밀값 가리기(`masking.py`), 전송(`reporter.py`), Docker 소켓 중계(`dockerproxy.py`). `systemd/` 유닛과 `Dockerfile` |
| `agent_storage/` | `runboard-storage-agent`(패키지 `runboard_storage_agent`): CLI(`main.py`), 설정(`config.py`), 전송(`reporter.py`), 외부 명령 실행(`commands.py`)과 워커 스레드(`workers.py`), 보고 한도 맞추기(`limits.py`), 수집기(`collector/system.py` 가 `volumes.py`·`disks.py`·`smart.py`·`md.py`·`zfs.py`·`nets.py`·`dirs.py` 를 묶는다, `collector/fake.py`). `systemd/` 유닛 |
| `server/` | `runboard-server`: 진입점(`main.py`), `nodes`·`accounts` 명령(`cli.py`), 설정(`config.py`), 보안 헤더·본문 크기 제한(`middleware.py`), API(`api/ingest.py`·`query.py`·`storage.py`·`admin.py`·`accounts.py`·`terminal.py`, 에이전트 토큰 `auth.py`), 계정과 로그인 세션(`accounts.py`), 서버별 권한(`access.py`), GPU 판정과 추적(`core/engine.py`·`owner.py`·`sessions.py`·`workloads.py`·`detector.py`·`history.py`·`state.py`), 스토리지(`storage/engine.py`·`detector.py`·`history.py`·`state.py`·`views.py`), 터미널(`terminal/hub.py`·`target.py`·`ssh.py`), DB(`db/models.py`·`repo.py`), 등록 정보(`registry.py`), 공지(`notices.py`), 응답 모델(`views.py`). 웹을 포함하는 `Dockerfile` |
| `web/` | React 18 + Vite + TypeScript + TanStack Query. 화면(`src/pages`), 부품(`src/components`), 로그인 흐름(`src/auth.ts`), 헤더 로고(`src/assets/KETI.png`), 아이콘·manifest(`public`). 메뉴얼 화면은 `marked` 로 README.md 를, 터미널 창은 xterm.js 로 셸을 그린다 |
| `deploy/` | `docker-compose.yml`, `runboard.example.yaml`, GPU 노드의 `install-agent.sh`·`start-agent.sh`, 스토리지 노드의 `start-storage-agent.sh`, 두 쪽이 같이 쓰는 `python-env.sh` |
| `README.md`, `README_DEV.md` | 개요·사용 방법·주의사항(웹의 메뉴얼 화면이 그대로 보여 준다), 그리고 이 문서 |
| `docs/` | 그림(`img/`: 화면 그림 PNG 와 구성도 SVG)과 README 안내 그림의 번호 표시 원본(`annotations/`) |
| `pyproject.toml` | 루트는 패키지가 아니다. ruff·pytest 설정만 둔다 |
| `requirements-dev.txt` | 네 패키지를 개발용으로 설치한다 |

### 개발 환경

Python 3.10 이상이 필요하다. 네 패키지를 editable 로 설치하고 `common` 이 먼저다 (`requirements-dev.txt` 가 순서를 지킨다). 중계와 스토리지 수집기는 Linux 전용이다.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt   # -e ./common, -e ./agent_gpu[dev], -e ./agent_storage[dev], -e ./server[dev]
```

서버를 띄우려면 PostgreSQL 15 이상이 필요하다. 레포 루트에 `settings.ini` 를 두거나 `RUNBOARD_DB_URL` 에 접속 URL(`postgresql+psycopg://...`)을 준다.

### 로컬에서 돌려 보기

GPU·스토리지 서버 없이 가짜 에이전트로 돌린다. 예시 설정에는 `fake01`~`fake03` 의 노드 토큰과 등록 토큰 `change-me-join-token` 이 있다. 화면은 로그인해야 열리므로 관리자 계정을 하나 만든다.

```bash
# 레포 루트에서. 서버는 http://localhost:8000
.venv/bin/runboard-server --config deploy/runboard.example.yaml

# 관리자 계정 (비밀번호를 두 번 묻는다. DB 를 바로 고치므로 서버가 떠 있지 않아도 된다)
.venv/bin/runboard-server accounts create admin --name 관리자 --affiliation KETI --role admin

# 다른 터미널마다 가짜 노드 하나
.venv/bin/runboard-agent run --fake --node fake01 --server http://localhost:8000 --token dev-token-fake01
.venv/bin/runboard-agent run --fake --node fake02 --fake-gpus 4 --server http://localhost:8000 --token dev-token-fake02
.venv/bin/runboard-agent run --fake --node fake03 --no-churn --server http://localhost:8000 --token dev-token-fake03
.venv/bin/runboard-storage-agent run --fake --node nas01 --server http://localhost:8000 --token change-me-join-token
.venv/bin/runboard-storage-agent run --fake --fake-degraded --node nas02 --server http://localhost:8000 --token change-me-join-token
```

- 예시 설정의 `web_dist: web/dist` 는 실행 디렉터리 기준이다. 웹을 빌드해 두면 같은 포트에서 화면이 나오고, 없으면 API 만 낸다.
- 가짜 스토리지 노드에는 노드 토큰이 없어 등록 토큰으로 보고한다. `--fake-degraded` 는 `md0` 을 degraded 로, 디스크 `sdc` 를 SMART 실패로 만든다 (2장 '스토리지 에이전트').
- 가짜 시나리오의 소유자를 보려면 예시 등록 정보를 `/admin` 이나 관리 API 로 넣는다. 관리 API 는 관리자 세션(`Authorization: Session <토큰>`)이 있어야 한다.

```bash
A=http://localhost:8000/api/v1
J='Content-Type: application/json'
T=$(curl -s -X POST $A/auth/login -H "$J" -d '{"login_id":"admin","password":"<비밀번호>"}' | .venv/bin/python -c 'import json, sys; print(json.load(sys.stdin)["token"])')
S="Authorization: Session $T"
curl -X POST $A/admin/users -H "$J" -H "$S" -d '{"username":"taehoon","display_name":"임태훈","aliases":["th"]}'
curl -X POST $A/admin/users -H "$J" -H "$S" -d '{"username":"minsu","display_name":"김민수"}'
curl -X POST $A/admin/users -H "$J" -H "$S" -d '{"username":"jihye"}'
curl -X POST $A/admin/services -H "$J" -H "$S" -d '{"name":"ollama","match_exec_account":"ollama","owner":"taehoon"}'
```

- NVIDIA GPU 가 있는 PC 에서는 `.venv/bin/runboard-agent run --once --print` 로 실제 수집 결과를 본다. 에이전트가 설치된 노드에서는 `/etc/runboard/agent.toml`(root:runboard 0640)도 읽으므로 일반 계정으로는 권한 오류로 끝난다.
- 스토리지 수집은 `sudo .venv/bin/runboard-storage-agent run --once --print` 로 본다 (SMART 는 root 라야 읽는다). `--once` 는 SMART·zpool 을 한 바퀴 먼저 돌고 du 는 건너뛴다. 스토리지 에이전트가 설치된 노드에서는 `/etc/runboard/storage-agent.toml` 도 읽으므로 그 서버로 한 번 보고도 한다.

터미널은 127.0.0.1 의 SSH 서버로 시험한다. 개발 PC 의 sshd 나 asyncssh 로 띄운 시험용 서버를 쓴다 (`server/tests/test_terminal.py` 의 `Sshd` 가 127.0.0.1 의 빈 포트에 비밀번호·키보드 대화형 인증을 받는 서버를 띄운다).

1. 브라우저는 `http://localhost:8000`(또는 `npm run dev` 의 5173)으로 연다. 서버가 본 주소가 127.0.0.1 이라 `allowed_clients` 를 지난다.
2. 관리 `서버(노드)` 탭에서 가짜 노드의 SSH 주소를 `127.0.0.1:<포트>` 로 적고 `호스트 키` 의 `등록` 을 누른다.
3. 카드의 터미널 버튼을 눌러 그 서버의 계정·비밀번호로 연결한다.

- 가짜 에이전트가 보고하는 IP(GPU `10.0.0.x`, 스토리지 `10.0.1.x`)는 실제 내부망에 있는 주소일 수 있다. SSH 주소를 적지 않은 가짜 노드에서 `등록` 을 누르면 서버가 그 주소로 붙으므로, 로컬 설정에는 `terminal.allowed_networks: [127.0.0.0/8]` 을 둔다 (예시 설정을 복사해 고친다).

### 테스트

```bash
RUNBOARD_TEST_DB_URL='postgresql+psycopg://<사용자>:<비밀번호>@<호스트>:<포트>/postgres' .venv/bin/pytest
.venv/bin/pytest                      # DB 없이: DB 를 쓰는 서버 테스트는 건너뛴다
```

- 테스트는 그 서버에 `runboard_test_<pid>` DB 를 만들고 끝나면 지운다. 그 사용자에게 CREATEDB 권한이 있어야 한다. 운영 DB 를 건드리지 않는다.
- 테스트는 패키지마다 `common/tests`, `agent_gpu/tests`, `agent_storage/tests`, `server/tests` 에 있다. pytest 설정(`testpaths`, `--import-mode=importlib -q`)은 루트 `pyproject.toml` 에 있다. 서버 테스트는 GPU 에이전트의 가짜 수집기로 보고를 만들므로 `agent_gpu` 도 설치돼 있어야 한다. 스토리지 보고는 스키마로 바로 만든다. 처음 보고한 노드는 미배정이라 이용자로 로그인한 테스트는 `share` 픽스처로 그 노드를 '전체' 그룹에 넣는다 (`server/tests/conftest.py`). 권한 자체는 `test_access.py` 와 `test_terminal.py` 의 끝에서 본다.
- 터미널 테스트는 asyncssh 로 127.0.0.1 의 빈 포트에 SSH 서버를 띄워 접속·인증·셸·종료 코드까지 실제로 시험한다. 서버 프로세스의 `~/.ssh` 키와 설정을 쓰지 않는지도 본다.
- 스토리지 에이전트 테스트는 가짜 `/proc`·`/sys`·`/etc` 트리와 정해 둔 명령 출력으로 돈다. smartctl·zpool·du 는 실제로 부르지 않는다.
- `agent_gpu/tests/test_dockerproxy.py` 는 Linux 에서만 돈다. 배포 스크립트 테스트(`agent_gpu/tests/test_deploy.py`, `agent_storage/tests/test_deploy.py`)는 bash 가 있는 Linux 에서 root 가 아닐 때만 돈다. PATH 앞에 가짜 명령(python·apt-get·pip·systemctl 등)을 두고, 설치 스크립트는 `--dry-run` 으로만 실행한다.

### 린트

```bash
.venv/bin/ruff check .
.venv/bin/ruff format --check server common agent_gpu agent_storage
.venv/bin/shellcheck -x deploy/*.sh    # requirements-dev.txt 에 없다: .venv/bin/pip install shellcheck-py
```

ruff 설정은 루트 `pyproject.toml` 에 있다. 줄 길이 100, 대상 Python 3.10, 규칙 `E`·`F`·`I`·`UP`·`B`·`SIM`·`RUF`. 한국어 주석의 문장부호 때문에 `RUF001`~`RUF003` 을, 줄 길이는 포매터가 맡으므로 `E501` 을 끈다. `.venv` 와 `web` 은 검사하지 않는다.

### 웹 개발과 빌드

Node 20 이상을 쓴다 (서버 이미지와 같다).

```bash
cd web
npm ci
npm run dev         # http://localhost:5173. /api 는 http://localhost:8000 으로 프록시한다 (터미널 WebSocket 포함)
npm run build       # tsc -b && vite build → web/dist
npm run typecheck   # tsc -b
```

- `npm run dev` 는 로컬 서버가 8000 포트에 떠 있어야 데이터가 나오고, 로그인도 그 서버의 계정으로 한다. 메뉴얼 화면은 레포 루트의 `README.md` 와 `docs/img/*` 를 빌드 입력으로 읽으므로 `web/` 만 따로 떼어 빌드하면 실패한다 (dev 서버는 `server.fs.allow` 로 레포 루트까지 열어 둔다).
- 프록시(`web/vite.config.ts`)는 터미널 WebSocket(`/api/v1/terminal/…/ws`)도 넘기고(`ws: true`) `Host` 를 바꾸지 않는다(`changeOrigin: false`). `Host` 를 바꾸면 서버가 `Origin` 과 다르다고 보고 터미널을 `다른 사이트에서는 열 수 없다` 로 거절한다.
- 터미널 창은 `@xterm/xterm`(6.0)과 `@xterm/addon-fit`(0.11)을 쓴다. 메뉴얼과 터미널은 따로 나뉜 묶음이라 처음 열 때 받는다.

### 아이콘 파일

`web/public/` 의 파일은 Vite 가 빌드 때 `dist` 루트로 그대로 복사한다.

| 파일 | 내용 |
|---|---|
| `favicon.svg` | 원본 아이콘. 16×16 viewBox, accent `#2563eb` 둥근 사각형 위에 흰 사용률 막대 세 줄 |
| `icon-192.png`, `icon-512.png`, `apple-touch-icon.png`(180×180), `icon-maskable-512.png` | `favicon.svg` 를 그 크기로 렌더링한 것. 만드는 스크립트는 레포에 없다. 아이콘을 바꾸면 `favicon.svg` 를 고치고 PNG 네 개를 같은 그림으로 다시 만든다 |
| `manifest.webmanifest` | 이름 `KETI Server RunBoard`, 짧은 이름 `RunBoard`, `display: standalone`, `theme_color`·`background_color` `#f4f5f7`, 아이콘 네 개 |

헤더와 로그인 카드의 KETI 로고는 `web/src/assets/KETI.png`(1163×214, 투명 배경)이다. 테마와 상관없이 흰 바탕 칩에 22 px 높이로 넣는다.

### 그림

`docs/img/` 에는 두 종류가 있다.

| 종류 | 파일 | 만드는 법 |
|---|---|---|
| 구성도 (SVG) | `architecture`, `data-flow`, `agent-cadence`, `docker-proxy`, `node-session-states`, `owner-decision`, `history-pipeline`, `config-precedence`, `db-schema`, `web-routes`, `deployment`, `repo-layout`, `terminal-flow`, `account-flow` | 손으로 쓴 SVG. 상자·글자 좌표를 직접 적고 글꼴은 시스템 글꼴을 쓴다 (`<style>` 은 파일 안에 있다). 고친 뒤 아래 명령으로 PNG 를 만들어 겹침을 확인한다 |
| 화면 그림 (PNG) | `dashboard`, `gpus`, `node-detail`, `storage`, `storage-detail`, `ports`, `terminal`, `login`, `admin`, `admin-accounts`, `admin-groups`, 그리고 README 용 `dashboard-guide`, `admin-guide` | 아래 '스크린샷' |

```bash
# SVG 확인용 렌더링 (창 폭은 svg 루트의 width, 높이는 height + 77. Chrome 120 의 새 headless 모드는 창 높이보다 77 px 작게 찍는다)
google-chrome --headless=new --hide-scrollbars --force-device-scale-factor=1 --window-size=1200,937 --virtual-time-budget=1000 --screenshot=/tmp/architecture.png file://$PWD/docs/img/architecture.svg   # 1200×860
```

GitHub 와 VS Code 미리보기가 SVG 를 그대로 그린다. 글자 너비는 글꼴에 따라 조금 달라지므로 상자 폭에 여유를 둔다.

### 스크린샷

화면 그림은 가짜 에이전트와 예시 데이터로 띄운 개발 서버의 화면이다. 로그인 화면 말고는 로그인해야 보이므로 `google-chrome --screenshot` 한 줄로 찍으면 로그인 화면이 찍힌다. 그래서 Node 20 의 puppeteer-core 22 로 헤드리스 Chrome 을 열고, 세션 토큰을 `localStorage` 의 `runboard.session` 에 넣은 뒤 찍었다. 테마는 `runboard.theme=light` 와 `prefers-color-scheme: light` 로 라이트, 배율은 1 이다. 각 화면은 행·차트가 그려진 뒤 1~2.5초 기다려 찍었다 (그 전에는 `불러오는 중…` 이 찍힌다). 데이터를 넣고 찍는 보조 스크립트는 레포에 없다.

| 데이터 | 내용 |
|---|---|
| GPU 노드 | 가짜 에이전트 세 대: `fake01` 8장, `fake02` 6장, `fake03` 4장. 작업 경과가 몇 시간·며칠로 보이도록 가짜 수집기의 기준 시각(`runboard_agent.collector.fake._EPOCH`)을 찍는 시각의 14시간 전으로 바꾼 에이전트를 썼다 |
| 스토리지 노드 | `runboard-storage-agent run --fake` 세 대: `nas01`, `nas02`(`--fake-degraded`), `nas03` |
| 등록 정보 | 10장 '로컬에서 돌려 보기' 의 예시 (사용자 taehoon·minsu·jihye, 공용 서비스 ollama) |
| 계정 | `runboard-server accounts create` 로 만든 관리자 taehoon(임태훈)·이용자 minsu·jihye·dongha, 웹 가입으로 신청한 대기자 seoyeon. 계정 탭의 가입·마지막 로그인 시각은 DB 에서 그럴듯한 날짜로 옮겼다 |
| 그룹 (2026-11-18) | 관리 API 로 만든 비전팀(minsu·jihye·seoyeon, 메모 `A100 학습`: Server_1 사용, Server_2 보기)과 음성팀(dongha: Server_2·Server_3 사용), '전체' 그룹(Storage_1 사용, Storage_2·Storage_3 보기). 사용자 taehoon·minsu·jihye 에 같은 아이디의 계정을 이었다. 미배정 노드는 없어 헤더는 `관리 1` 이다 |
| 이력 | `fake01` 의 이틀 치 GPU 5분 집계 행을 시나리오에 맞춘 파형으로, 스토리지 노드마다 7일 치 5분 버킷(조금씩 느는 사용량, 낮에 많은 속도)을 DB 에 직접 넣었다. 에이전트가 보고를 시작한 버킷 앞까지만 넣는다 |
| 감시 대상 (2026-11-27) | 관리 API 로 `nas01` 에 minio·nextcloud-app, `nas02` 에 minio·nextcloud-app·nextcloud-db 를 켰다. `nas02` 의 nextcloud-app 이 재시작을 되풀이해 `컨테이너 중지` 가 붙는다 |
| 터미널 | 127.0.0.1 에만 뜬 시험용 SSH 서버(asyncssh, 비밀번호 로그인, 빈 환경과 가짜 홈으로 PTY 안에서 도는 bash). 관리 API 로 `fake01` 의 SSH 주소를 그 서버로 바꾸고 호스트 키를 등록한 뒤 이용자 minsu 로 연결해 명령 셋을 쳤다. 셸에 보이는 파일과 프롬프트는 가짜 홈의 것이다 |

그래서 가짜 에이전트를 그대로 돌려 다시 찍으면 경과가 1년 넘게 나오고(2장 '가짜 수집기'), 이력 차트는 서버를 띄운 뒤 쌓인 만큼만 그려진다. 2026-11-18 에는 서버별 권한이 들어간 관리 화면 그림(`admin.png`, `admin-accounts.png`, `admin-groups.png`, `admin-guide.png`)만 같은 방식의 새 개발 서버로 다시 찍었다. 2026-11-27 에는 컨테이너·포트 현황이 들어간 그림(`dashboard.png`, `node-detail.png`, `storage.png`, `storage-detail.png`, `ports.png`)을 다시 찍었다. 이때는 Node 대신 Python 의 `websocket-client` 로 Chrome DevTools 프로토콜을 써서 같은 일(토큰을 `localStorage` 에 넣고, 화면 높이만큼 창을 늘려 찍기)을 했다. 데이터는 위 표와 같게 새 개발 서버에 넣었다 (계정 날짜는 옮기지 않았다). `dashboard-guide.png` 는 헤더에 `포트` 버튼이 늘어 1번(메뉴)·2번(검색) 상자를 옮겨 다시 그렸다. 관리 화면 그림(`admin*.png`)은 다시 찍지 않아 헤더에 `포트` 버튼이 없다.

| 그림 | 주소 | 창 크기 |
|---|---|---|
| `dashboard.png` | `/` | 1320×851 |
| `gpus.png` | `/gpus` | 1320×832 |
| `node-detail.png` | `/nodes/fake01?range=24h` | 1320×1840 |
| `storage.png` | `/storage` | 1320×674 |
| `storage-detail.png` | `/storage/nas02?range=7d` | 1320×3021 |
| `ports.png` | `/ports` | 1320×900 에서 마지막 온전한 줄까지 잘라 1320×887 |
| `admin.png` | `/admin?tab=users` | 1320×851 |
| `admin-accounts.png` | `/admin?tab=accounts` | 1320×442 |
| `admin-groups.png` | `/admin?tab=groups` (비전팀의 `수정` 을 누른 뒤) | 1320×723 |
| `login.png` | `/login` (로그인 전, 회원가입 탭에 예시 값) | 620×900 에서 카드 아래 여백까지 잘라 620×789 |
| `terminal.png` | `/terminal/gpu/fake01` (연결된 뒤) | 1000×640 (터미널 버튼이 여는 창 크기) |

- `login.png` 는 세션 없이, `terminal.png` 는 이용자 minsu 세션으로, 나머지는 관리자 taehoon 세션으로 찍었다. 헤더의 `관리 1` 과 계정 탭의 `계정 1` 은 대기자 seoyeon 이다.
- `dashboard.png`·`admin.png` 는 안내 그림의 바탕이라 높이를 851 로 둔다. 나머지 1320 폭 그림의 높이는 내용 높이다.
- README 의 `dashboard-guide.png`(번호 상자 8개)와 `admin-guide.png`(3개)는 `dashboard.png`·`admin.png` 위에 번호 상자를 얹은 것이다. `docs/annotations/` 의 HTML 이 바탕 그림을 `<img>` 로 넣고 그 위에 상자와 번호를 절대 좌표로 놓는다. 좌표는 바탕 그림을 찍은 창에서 잰 요소 위치(`getBoundingClientRect`)에 몇 px 여유를 둔 것이고, 번호는 글자를 가리지 않는 쪽에 둔다. 바탕 그림을 다시 찍었으면 좌표를 맞춘 뒤 레포 루트에서 같은 크기로 찍는다. 로컬 파일이라 로그인이 필요 없다. Chrome 120 의 새 headless 모드는 창 높이보다 77 px 작게 찍는다 (1320,928 → 1320×851).

```bash
google-chrome --headless=new --hide-scrollbars --force-device-scale-factor=1 --window-size=1320,928 --virtual-time-budget=2000 --screenshot=docs/img/dashboard-guide.png file://$PWD/docs/annotations/dashboard-guide.html
google-chrome --headless=new --hide-scrollbars --force-device-scale-factor=1 --window-size=1320,928 --virtual-time-budget=2000 --screenshot=docs/img/admin-guide.png file://$PWD/docs/annotations/admin-guide.html
```

## 11. 알려진 한계

접근과 보안:

- HTTP 만 연다. 로그인 비밀번호, 세션 토큰, 에이전트 토큰, 터미널의 SSH 비밀번호와 입출력이 브라우저·노드와 서버 사이를 평문으로 오간다. 같은 망에서 엿보면 세션을 가로챌 수 있다. 서버와 노드 사이의 터미널 구간만 SSH 로 암호화된다.
- 2단계 인증이 없다. 비밀번호를 잊으면 관리자나 명령줄로 재설정한다 (메일로 찾는 기능은 없다).
- 서버별 권한은 노드 단위다 (GPU 한 장, 볼륨 하나 단위는 없다). 그룹을 고치고 관리하는 것은 관리자만 한다 (그룹 관리자가 없다). 터미널은 사용 수준인 노드에서만 열리지만, 노드에 들어가는 것은 결국 노드 계정의 비밀번호가 막는다.
- 공지와 등록 사용자 목록(이름·표시 이름)은 서버 권한과 상관없이 모든 이용자에게 보인다.
- 로그인 시도 제한과 터미널 실패 기록은 서버 메모리에 있어 서버를 다시 시작하면 지워진다. 제한은 서버가 본 주소로 세므로, DDNS 이름으로 들어온 내부망 사용자들이 공유기 주소 하나로 보이면 그 주소의 제한을 같이 쓴다.
- 가입은 서버 주소에 닿는 누구나 한다. 대기자는 대시보드와 조회 API 를 쓰지 못하지만, 대기자가 100명이면 새 가입이 막힌다.
- 세션 토큰은 브라우저의 localStorage 에 둔다. 주소(호스트·포트)마다 따로라 DDNS 이름과 IP 주소에서 각각 로그인한다.
- 등록 토큰을 가진 쪽은 아무 호스트명·`node_id` 로나 보고할 수 있고, 보고한 IP 는 SSH 주소를 정하지 않은 노드의 터미널 접속 주소가 된다. 노드 토큰은 호스트명과 `node_id` 중 하나에만 맞으면 통과한다.
- 웹 파일(화면 코드와 메뉴얼 글)은 로그인 없이 받는다. README 와 메뉴얼에는 자리표시 `<등록 토큰>` 만 있고 메뉴얼은 관리자에게만 진짜 토큰을 채워 보인다. README 에 진짜 토큰을 적던 때의 빌드는 메뉴얼로 그 토큰을 누구에게나 보였으므로, 그 빌드를 띄운 적이 있으면 토큰을 바꾼다 (9장 '등록 토큰 바꾸기').
- 로그인 계정과 관리 화면의 사용자(작업 소유자 판정의 등록 정보)는 관리자가 이어 주지 않으면 따로다. 아이디가 같아도 저절로 이어지지 않는다.
- 계정의 이메일과 사용자의 `email`·`slack_id` 는 저장만 한다. 알림(메일·Slack 등)은 없다.
- 로그인·가입·계정 변경은 서버 로그에 따로 남지 않는다. 접근 로그의 요청 줄, DB 의 계정 행(승인자·승인 시각·마지막 로그인 시각)과 로그인 세션 행(접속 주소·User-Agent)뿐이다.

터미널:

- 내부망에서만 연다는 기본 설정은 서버가 본 접속 주소에 달려 있다. 앞에 역방향 프록시를 두거나 공유기·Docker 가 출발 주소를 바꾸면 모두가 그 주소로 보여, 전부 막히거나(`외부망에서는 터미널을 열 수 없다`) 그 주소를 허용하면 바깥 접속까지 열린다. `X-Forwarded-For` 는 보지 않는다.
- 비밀번호·키보드 대화형 로그인만 한다. 개인 키와 에이전트 전달은 쓰지 않는다. 접속 한 번에 비밀번호를 한 번만 보내므로 PAM 이 비밀번호를 두 번 묻거나 OTP 같은 두 번째 질문을 하는 노드에는 로그인하지 못한다 (`인증에 실패했다`).
- 호스트 키는 관리자가 `등록` 을 누른 순간 그 주소가 낸 키를 믿는다. 노드에서 지문을 맞춰 보지 않으면 그때 그 주소에 있던 다른 서버를 믿게 될 수 있다 (9장 '호스트 키 등록과 확인').
- 노드로 가는 접속은 모두 서버의 주소에서 나간다. 노드의 fail2ban 이나 `AllowUsers 계정@주소` 같은 주소 기반 규칙은 RunBoard 사용자끼리 가리지 못한다.
- 노드 비밀번호는 서버 프로세스를 지나 노드로 간다. 서버는 저장하지 않는다.
- 터미널에서 친 명령과 출력은 기록하지 않는다. 열림·닫힘·실패만 서버 로그에 남는다.
- 명령줄로 계정을 지우거나 비밀번호를 재설정하면 그 계정의 열린 터미널은 다음 확인(30초마다)까지 열려 있다. 관리 화면에서 하면 바로 닫힌다.

서버 구조:

- 서버 프로세스는 하나다. 여러 개로 늘리거나 같은 DB 로 둘을 띄울 수 없다. 재시작하면 열린 세션은 미확인으로 시작했다가 다음 보고에서 맞춰지고, 열린 터미널은 끊긴다.
- 메모리를 먼저 바꾼 뒤 DB 에 쓴다. 쓰지 못한 세션·작업 변경은 메모리에 두었다가 다음 저장 때 쓰는데, 이 대기분은 크기 제한이 없고 쓰기 전에 서버가 다시 시작하면 사라진다. 그때 끝난 세션은 미확인으로 복원됐다가 그 노드의 다음 보고에서 `lost_while_offline` 으로 끝난다.
- GPU 보고 스키마에는 길이 제한이 없지만 DB 열에는 있다. 노드·GPU·샘플 행의 값(`agent_version`·`driver_version`·`cuda_version` 32자, `boot_id`·`ip` 64자, GPU 모델명 128자, UUID 80자)이 넘으면 그 노드의 보고가 500 으로 실패하고, 작업·세션 행의 값(`exec_username`·`boot_id` 64자, 컨테이너 ID 80자)이 넘으면 그 행만 건너뛴다. 짝 없는 서로게이트가 든 문자열도 DB 에 쓰지 못하고 그 값이 든 조회가 500 이다. RunBoard 에이전트가 보내는 값은 이 안이다.
- 식별자가 바뀐 노드는 옛 노드가 비활성화돼 세션이 미확인이 될 때까지(동작 중이면 31~41초) 세션을 이어받지 못하고, 이어받은 작업·세션은 새 ID 로 0 부터 센다. 옛 노드를 지울 때까지 같은 GPU 가 두 노드에 보인다.
- 스토리지 이력의 열린 5분 구간은 서버를 끌 때 쓴다. 서버가 갑자기 죽으면 그 구간이 빠지고, 같은 5분 안에 다시 켜면 다시 켠 뒤의 보고로 모은 값이 덮어쓴다.
- `runboard.yaml` 의 모르는 키는 오류 없이 무시한다. 백업 기능은 없다 (DB 백업은 PostgreSQL 쪽에서 한다).

기능:

- 사용자별·기간별 사용량 통계와 보고서가 없다. 끝난 작업과 세션은 화면과 조회 API 로 볼 수 없고 DB 에만 남는다.
- 유휴 점유(GPU 를 잡고 오래 노는 작업)를 따로 탐지하지 않는다. 공용 서비스의 '유휴 예외'(`idle_exempt`)는 저장만 된다.
- 작업 목록 화면이 없고 사용자 목록(`/users`)으로 가는 링크도 없다. 이력은 GPU 별 노드 차트(24시간·7일)뿐이다.
- 스토리지 이력은 용량 행별 사용률과 노드 전체의 디스크·네트워크 속도뿐이다. 디스크별·디렉터리별 이력은 없다.

판정과 표시:

- 미지원(`NOT_SUPPORTED`) 항목도 수집 오류로 센다. 프로세스별 사용률을 주지 않는 GPU 에는 프로세스가 있는 동안 `수집 오류` 뱃지가 붙고 그동안 온도 경고가 가려진다.
- 소유자는 프로세스를 처음 볼 때 판정한다. 그 순간 Docker 조회가 실패했으면 라벨 없이 판정된 채 남는다 (9장 '소유자가 미확인으로 나올 때').
- `thresholds.offline_close_after_s` 를 바꿔도 로그와 종료 사유 문구는 '24시간' 이다.
- 없는 노드·사용자나 이미 끝난 작업의 주소를 새로 열면 다시 읽을 때마다 `불러오는 중…` 과 404 오류 상자(`서버에서 데이터를 가져오지 못했습니다: 노드가 없다: <식별자>` 등)가 번갈아 보인다. 재시작 직후 몇 초 동안 복원된 노드의 연결 상태가 실제와 다를 수 있다.

에이전트와 중계:

- 설치 스크립트와 Docker 소켓 중계는 Ubuntu 22.04 이상만 지원한다. apt, systemd, `docker.socket` 소켓 활성화를 전제한다.
- GPU 에이전트는 노드 이름·식별자 형식을 시작할 때 검사하지 않는다 (스토리지 에이전트는 검사한다). 두 에이전트 다 실패한 보고는 버리므로 서버가 멈춘 동안의 샘플은 남지 않는다.
- 비밀값 가리기는 키워드가 있는 `이름=값`·`이름:값`·`이름 값` 형태만 가린다 (2장 '명령어의 비밀값 가리기').
- 중계는 Docker API 로 만든 컨테이너에만 라벨을 붙이고, docker 권한으로 하는 작정한 우회는 막지 못한다. 중계를 다시 시작하면 긴 연결이 끊긴다. `install-agent.sh` 는 중계를 다시 시작하지 않으므로 중계가 있는 노드는 `start-agent.sh` 로 갱신한다.

스토리지 에이전트:

- 첫 보고에는 SMART 값과 ZFS 풀 상태가 없다. 워커가 첫 바퀴를 끝내야 채워진다 (SMART 는 디스크를 하나씩 차례로 읽는다).
- 로컬 파일시스템의 `statvfs` 는 보고 루프에서 바로 부른다. 커널 안에서 멈춘 파일시스템(죽어 가는 디스크, 멈춘 ZFS 풀 등)은 루프를 세워 보고가 끊기고 노드가 비활성화로 보인다. 시간 제한은 fuseblk 마운트(5초)에만 있다.
- `du` 는 디렉터리 하나씩 재고 하나에 30분 제한이 있다. 넘으면 그 디렉터리는 `시간 초과` 다. 죽일 수 없는 I/O 에 걸린 du·smartctl·zpool 은 끝날 때까지 그 워커를 세우고, 그동안 지난 값에 `응답 없음` 을 붙인다. du 는 `-x` 라 그 디렉터리 아래의 다른 파일시스템은 세지 않는다.
- SMART 는 `smart_interval`(30분)마다 읽으므로 디스크 고장이 보이기까지 그만큼 걸릴 수 있다. 잠든 디스크는 깨우지 않고 지난 값을 둔다.
- RAID 는 md 와 ZFS 만 본다. 하드웨어 RAID 컨트롤러의 배열 상태는 보지 못하고 그 뒤 디스크의 SMART 도 읽지 못한다 (MegaRAID 는 `NOT_SUPPORTED`).
- 원격·네트워크 파일시스템(NFS·CIFS·`fuse.*`)은 보고하지 않는다.
- 목록 한도(볼륨 512, 디스크 256, 배열 64, NIC 64, 디렉터리 256(du 는 200), 오류 256, 배열의 장치 128)를 넘는 항목은 잘라 내고 `limit` 항목으로 알린다.
- 스토리지 에이전트는 root 로 돈다. systemd 보호 설정으로 줄이지만 디스크 장치와 파일 전체를 읽는다.

컨테이너와 포트:

- Docker 만 본다. podman·containerd·Kubernetes 의 컨테이너는 나오지 않는다. 컨테이너 자원(CPU·메모리·디스크)은 cgroup v2 에서만 읽는다.
- 컨테이너 라벨은 `runboard.` 로 시작하는 것만 보고에 실린다. 소유자 라벨 이름을 그 밖의 것으로 바꾸면 포트 표에서는 라벨로 소유자를 정하지 못한다.
- 감시 대상은 이름으로 가리킨다. 컨테이너 이름을 바꾸면 감시가 끊기고 옛 이름이 `목록에 없음` 으로 남는다. 재시작 반복을 세는 기록은 메모리에만 있어 서버를 다시 시작하면 처음부터 센다.
- 멈춘 컨테이너는 감시 대상이 아니면 뱃지가 없다. 알림(메일·메신저)은 없다 (계획 P2-2).
- 포트의 `외부` 는 그 서버가 있는 망에서 닿는다는 뜻이다. 공유기의 포트포워딩과 방화벽(호스트의 `ufw`·`iptables` 포함)을 읽지 않으므로 인터넷에 열렸는지는 모른다.
- GPU 노드의 듣는 포트는 계정까지만 안다 (에이전트가 비root). 호스트 네트워크 컨테이너의 포트는 GPU 노드에서 컨테이너 이름 대신 계정으로 나온다.
- 포트는 지금 상태만 보인다. 포트가 새로 열리거나 닫힌 기록이 없다. GPU 노드의 포트 스냅숏은 서버 메모리에만 있어 서버를 다시 켜면 다음 스냅숏(30초 안)까지 비어 있다.
- 스토리지 에이전트 유닛의 보호 설정(`ProtectSystem=strict` 등) 아래에서 Docker 소켓·cgroup·`/proc/<pid>/fd` 가 읽히는 것은 개발 PC 에서만 확인했다. 실제 스토리지 서버에서 확인하지 않았다.
