# GPU 사용 예약 설계

| 항목 | 내용 |
|---|---|
| 문서 상태 | Draft v0.4 (설계만. 코드는 아직 없다) |
| 작성일 | 2026-11-04 |
| 기준 코드 | 2026-11-04 의 작업 트리. `agent/` → `agent_gpu/` 이동, 로그인 계정 체계(`accounts`·`auth_sessions`), 스토리지 에이전트가 커밋 전 상태로 들어 있다. 이 문서는 그 상태를 기준으로 쓴다 |
| 대상 독자 | RunBoard 개발·운영 담당자 |
| 변경 이력 | v0.1 2026-11-04 초안. v0.2 같은 날 — 5가지 관점(우회·코드 적합·일관성·운영·기술 사실) 검토 68건 반영: 계획 서명과 노드 토큰 필수, 서비스 면제 기준, 컨테이너 종료 순서, sudo 재검증, TTL 기준, 긴급 해제, 상태 파일 등. v0.3 같은 날 — 2차 검토 34건 반영: 요청도 HMAC 인증(토큰 비전송), nvidiactl 은 등록 사용자 전원에게 열고 GPU 별 장치만 잠금, 위반 상태 키 `(GPU, 행위자, 종류)`, `ignored` 표시(보고에서 빼지 않음)와 실행 파일 경로 보호, 중계 스탬프로 launcher 검증, Docker 불통 보류, 라벨 원문 재검증, 해제 타이머 조건·StateDirectory, 계정 연결 엔드포인트 분리. v0.4 같은 날 — 3차 검토 20건 반영: `ignore_commands` 는 판정 전용 목록으로, `pending` 정의·시한, 위반 키에 원문 신원, 요청 HMAC 에 본문 해시·401 시각 보정, 재부팅 뒤 TTL 벽시계, `--device-cgroup-rule`·MKNOD 거부, 스탬프 키 분리, 비블로킹 집행기, 서비스 계정 노드 전체, 예고 발행 규칙, 보호 계정 판정 |

연구실 GPU 를 **웹에서 예약한 사람이, 예약한 시간에만** 쓸 수 있게 하는 기능의 설계다. 예약은 웹 화면에서만 하고, 예약이 없는 시간이나 다른 사람의 예약 시간에는 그 GPU 를 쓰지 못하게 노드가 막는다. 지금 RunBoard 가 하는 일(관측·판정·표시)은 그대로 두고 그 위에 얹는다.

## 목차

1. [개요](#1-개요)
2. [출발점: 지금 구조에서 쓰는 것](#2-출발점-지금-구조에서-쓰는-것)
3. [사용 시나리오](#3-사용-시나리오)
4. [요구사항](#4-요구사항)
5. [강제 방식](#5-강제-방식)
6. [구성과 데이터 흐름](#6-구성과-데이터-흐름)
7. [예약 모델과 정책](#7-예약-모델과-정책)
8. [신원](#8-신원)
9. [데이터 모델](#9-데이터-모델)
10. [API](#10-api)
11. [서버 통합 지점](#11-서버-통합-지점)
12. [노드 구성 요소](#12-노드-구성-요소)
13. [웹 화면](#13-웹-화면)
14. [설정](#14-설정)
15. [장애·악용 모드와 대응](#15-장애악용-모드와-대응)
16. [구현 단계와 확인 방법](#16-구현-단계와-확인-방법)
17. [알려진 한계와 열린 질문](#17-알려진-한계와-열린-질문)
18. [대안 비교](#18-대안-비교)

## 1. 개요

### 배경

- GPU 는 여럿이 나눠 쓰는데 "쓰기 전에 말하기" 규칙은 메신저로 돈다. 누가 쓰고 있는지는 RunBoard 가 보여 주지만, **누가 써야 하는지**는 어디에도 없다.
- 빈 GPU 를 먼저 잡는 사람이 쓰는 구조라 긴 학습을 계획할 수 없고, 다른 사람이 잡아 둔 GPU 에 끼어 들어 메모리 부족으로 둘 다 죽는 일이 생긴다.
- RunBoard 는 이미 GPU 마다 **누가 어떤 프로세스로 쓰는지**(실행 계정, 컨테이너를 만든 계정, 등록 사용자와의 연결)를 1초마다 안다. 이 사실이 있으면 "예약자가 아닌 사람의 사용" 을 판정할 수 있다.

### 목표

- 웹 화면(`/reservations`)에서 노드·GPU·시간 구간을 예약한다. 예약은 겹치지 않는다.
- 예약이 없는 GPU, 또는 다른 사람이 예약한 GPU 는 **실제로 쓸 수 없다**. 호스트 계정으로 직접 띄운 프로세스와 Docker 컨테이너 모두 막는다.
- 예약 시간이 끝나면 돌고 있던 작업은 유예 뒤 끝낸다. 예약자는 끝나기 전에 연장하거나 일찍 반납할 수 있다.
- 공용 서비스(Ollama, vLLM)와 시스템 프로세스(Xorg 등)는 예약과 무관하게 돈다.
- 노드마다 `off → monitor → warn → enforce` 로 단계적으로 켤 수 있고, 꺼 두면 지금과 완전히 같다.
- 대시보드의 GPU 행에 지금 예약자와 다음 예약, 그리고 예약 위반을 보인다.

### 비목표

- 작업 큐·스케줄링(Slurm 의 역할). 예약은 사람이 시간을 고르는 것이고 서버가 작업을 배치하지 않는다.
- 로그인 자체의 설계. 계정·세션(`accounts`·`auth_sessions`, 역할 `pending`·`user`·`admin`)은 별도 작업으로 서버에 들어오고 있다. 이 설계는 그것을 **쓰기만** 한다 (8장).
- GPU 분할(MIG 인스턴스 단위 예약, 메모리 분할 예약). 예약 단위는 GPU 한 장이다.
- 노드 밖(k8s, podman, 다른 서버의 Docker 데몬)에서 띄운 작업의 강제. 지원 범위는 지금 에이전트와 Docker 소켓 중계가 지원하는 Ubuntu 22.04 이상 + docker-ce 노드다.
- 작정한 우회(host root, docker 그룹의 사실상 root 권한)까지 막는 것. 중계와 같은 원칙이다: 평소 사용을 정확히 막고, 우회는 기록으로 남긴다.
- 스토리지 노드. 예약은 GPU 노드만 대상이다.

### 용어

| 용어 | 뜻 |
|---|---|
| 예약 | 등록 사용자 한 명이 GPU 한 장을 `[시작, 끝)` 동안 쓰기로 잡아 둔 것. GPU 여러 장을 한 번에 잡으면 예약 여러 개가 한 묶음(`group_id`)이 된다 |
| 예약자 | 예약의 `username`. 등록 사용자(관리 화면의 사용자)여야 한다. 예약을 만드는 사람은 그 사용자에 **연결된 로그인 계정**이다 |
| 허용 계정 | 예약자의 `username` 과 `aliases`. 이 Linux 계정으로 실행한(또는 컨테이너를 만든) 프로세스만 예약 시간에 그 GPU 를 쓸 수 있다 |
| 슬롯 | 예약 시작·끝의 최소 단위 시간. 기본 30분이고 시각은 슬롯 경계에 맞춘다 |
| 지금 바로 예약 | 시작을 지금으로 두는 예약(walk-up). 시작만 슬롯 경계가 아닐 수 있다 |
| 강제 | 예약과 맞지 않는 GPU 사용을 막는 것. **예방**(새로 만들지 못하게)과 **종료**(돌고 있는 것을 끝냄)로 나뉜다 |
| 위반 | 지금 GPU 를 쓰는 작업의 강제 신원이 그 시각의 예약자가 아닌 것. 예약이 없을 때의 사용도 위반이다 |
| 강제 신원 | 위반 판정에 쓰는 신원. 호스트 프로세스는 커널이 주는 uid·loginuid, 컨테이너는 중계가 찍은 `runboard.launcher` 라벨. 사용자가 적을 수 있는 값(`runboard.owner` 라벨, 컨테이너 이름)은 쓰지 않는다 |
| 면제 | 강제에서 빼는 것: 검증 가능한 공용 서비스 작업(8장), 보호 계정(`runboard`·`gdm`·`nvidia-persistenced`)과 보호 실행 파일(`protect_exec_paths`, 예: Xorg)의 프로세스, 관리자가 만료 시각을 두고 면제한 작업. 호스트 root 프로세스·그래픽(G) 프로세스·레거시 세션은 기본 경고만. `owner.ignore_commands` 는 화면에서만 숨기고 판정은 받는다 |
| 노드 모드 | 노드마다 정하는 강제 수준: `off`(지금과 같다) → `monitor`(위반을 표시·기록만) → `warn`(새 사용을 막고 경고만) → `enforce`(막고 끝낸다) |
| GPU 정책 | GPU 마다 정하는 역할: `reservable`(기본, 예약 대상) · `service`(공용 서비스 전용, 예약 불가) · `unmanaged`(예약제 밖) |
| 계획 | 서버가 노드 하나에 내려 주는 문서: 모드, 정책, 앞으로 `plan_horizon_h`(기본 24시간)의 예약 창, 허용 계정, 조치. 노드가 폴링으로 가져간다 |
| 조치 | 계획에 실린 명령 하나: `warn`(경고 전달), `kill`(프로세스 종료), `stop_container`(컨테이너 중지), `kill_group`(프로세스 그룹 종료) |
| 집행기 | GPU 노드에서 root 로 도는 새 데몬(`runboard-agent enforcer`, `runboard-enforcer.service`). 계획을 받아 장치 권한을 맞추고 조치를 실행한다 |
| 상태 파일 | 집행기가 노드에 쓰는 `/var/lib/runboard/status.json`(누구나 읽음). 모드, GPU 별 지금 예약자·다음 예약, 예약 화면 주소. `runboard-agent status` 가 보여 준다(`--me` 면 내 계정·내 예약) |
| 유예 | 위반을 발견하거나 예약이 끝난 뒤 실제로 끝내기까지 기다리는 시간 |

### 전제

- 노드는 Ubuntu 22.04 이상, systemd, docker-ce(`docker.socket` 소켓 활성화), NVIDIA 드라이버. 에이전트(`runboard` 계정)와 Docker 소켓 중계(root)가 설치돼 있다 (README_DEV 9장).
- 사용자는 호스트 계정으로 직접 실행하거나 Docker 컨테이너로 실행한다. 컨테이너 안 프로세스는 대개 root 로 돈다.
- 예약자와 Linux 계정은 등록 정보(`users.username`, `aliases`, 대소문자 무시)로만 이어진다. 등록되지 않은 계정은 예약할 수 없고, 그 계정의 프로세스는 강제 노드에서 위반이다.
- 로그인 계정 체계가 서버에 있다: `accounts`(역할 `pending`·`user`·`admin`), `auth_sessions`, 헤더 `Authorization: Session <토큰>`, 문지기 `require_user`·`require_admin`(`server/runboard_server/api/accounts.py`). 조회 API 는 `user` 이상, 관리 API 는 `admin` 만 쓴다. 웹 로그인 화면은 그 작업에서 만든다. 예약 API 도 같은 문지기를 쓴다.
- 서버 프로세스는 하나고 최신 상태는 메모리에, 원본은 PostgreSQL 에 있다. 서버 시각이 시간의 기준이다.
- 서버와 노드 사이는 HTTP 평문이고 노드 토큰(또는 등록 토큰)으로 인증한다. 등록 토큰은 README 에 공개돼 있다(알려진 한계). 노드는 inbound 포트를 열지 않으므로 서버→노드 통신은 노드가 서버를 폴링하는 모양이어야 한다. 강제를 켤 노드는 `auth.node_tokens` 의 노드별 토큰을 가져야 하고, 서버가 내려 주는 계획은 그 토큰으로 서명한다(5장).

## 2. 출발점: 지금 구조에서 쓰는 것

이 설계는 새 판정 체계를 만들지 않는다. 지금 서버가 작업마다 내리는 소유자 판정과 세션 추적, 노드의 Docker 소켓 중계, 새로 들어온 계정 체계를 그대로 재료로 쓴다 (README_DEV 2장 'Docker 소켓 중계', 3장 '작업 유형과 소유자 판정').

| 지금 있는 것 | 위치 | 예약 기능에서 쓰는 방식 |
|---|---|---|
| 1초 보고와 세션·작업 추적 | `server/runboard_server/core/engine.py`, `core/sessions.py` | GPU 마다 지금 열린 세션(`Session`: pid, `proc_start_ts`, `exec_uid`, `exec_username`)과 그 작업(`Workload`)을 안다. 위반 판정의 입력 |
| 소유자 판정 (라벨 → 컨테이너명 규칙 → 서비스 담당자 → 계정명 → 미확인) | `core/owner.py` | 화면의 소유자는 그대로 둔다. 강제 신원은 이 중 **커널·중계가 보증하는 근거만** 골라 쓴다 (8장). `OwnerResolver.canonical()` 로 계정명을 등록 사용자로 푼다 |
| 등록 사용자와 별칭 | `registry.py`, DB `users` | 예약자 후보 목록이자 허용 계정의 출처. 로그인 계정과 잇는 열(`account_id`)을 더한다 |
| 로그인 계정과 세션 | `accounts.py`, `api/accounts.py`, DB `accounts`·`auth_sessions` | 예약 API 의 신원(`current_account`)과 권한(`require_user`·`require_admin`). 감사 기록의 행위자 |
| 공용 서비스 레지스트리 | `registry.py`, DB `services` | `shared_service` 로 판정된 작업은 강제에서 면제. 서비스 전용 GPU 는 GPU 정책 `service` 로 예약 대상에서 뺀다 |
| `owner.ignore_commands` (Xorg) | `config.py`, `engine._drop_ignored` | 지금은 보고에서 빼서 세션·화면·점유 계산에 들어가지 않는다. 그대로 두되, 뺀 프로세스를 **판정 전용 목록**(`NodeState.ignored_procs`)에 따로 들고 강제 판정은 본다(이름을 `Xorg` 로 바꿔 숨는 길을 막는다). 보호는 집행기가 실행 파일 경로로 한다 |
| Docker 소켓 중계 (`POST /containers/create` 에 `runboard.launcher` 라벨) | `agent_gpu/runboard_agent/dockerproxy.py` (`peer_launcher`, `stamp`, `Denied`) | 컨테이너 생성·시작 때 GPU 요청을 보고 예약과 맞지 않으면 거부·축소하는 자리. 만든 계정(loginuid)을 이미 안다 |
| 노드 토큰 인증 | `api/auth.py` (`verify_node_token`), `api/ingest.py` | 노드가 계획을 읽고 결과를 올리는 새 엔드포인트의 인증 |
| 관리 API 와 '다시 읽어 넣기' 패턴 | `api/admin.py`, `engine.set_registry`, `set_notices` | 노드 모드·GPU 정책도 DB 가 원본, 메모리 사본으로 판정·표시 |
| `Repository._migrate` | `db/repo.py` (`_ADDED_COLUMNS`) | 새 표는 `create_all`, 기존 표의 새 열은 `_ADDED_COLUMNS` 로 |
| 응답 모델과 웹 타입 1:1 | `views.py` ↔ `web/src/types.ts` | GPU 행·노드·요약에 예약·강제 필드를 더한다 |
| 10초 tick | `engine.tick` | 예약 종료·노쇼·회수, 위반 승격, 계획 갱신의 박자 |
| 노드 설치 스크립트 | `deploy/start-agent.sh`, `install-agent.sh`, `agent_gpu/systemd/` | 집행기 유닛과 장치 잠금 설치 단계를 더한다 |

지금 구조가 **못 하는 것**이 이 설계가 새로 만드는 것이다.

- 서버가 노드에 무엇을 시키는 길이 없다 (보고 응답은 204 뿐). → 노드의 집행기가 서버를 폴링하는 **계획 엔드포인트**.
- 노드에서 다른 사용자의 프로세스를 끝내거나 장치 접근을 바꿀 root 데몬이 없다 (에이전트는 비root `NoNewPrivileges`, 중계는 요청만 본다). → **집행기**.
- 중계는 GPU 요청(`--gpus`, `--runtime nvidia`, CDI)을 해석하지 않고 `/containers/{id}/start` 는 그대로 통과시킨다. → 중계에 **GPU 요청 파싱과 예약 확인(게이트)**.
- "써야 하는 사람" 을 적어 두는 자료가 없다. → **`reservations` 표와 예약 화면**.
- 로그인 계정과 등록 사용자(Linux 계정)를 잇는 자료가 없다. → **`users.account_id`**.
- 에이전트는 `/proc/<pid>/loginuid` 를 보내지 않는다 (중계만 읽는다). → 보고에 **`login_username`** 을 더해 `sudo` 를 거친 프로세스도 사람으로 잇는다.

## 3. 사용 시나리오

이름은 README_DEV 의 예시 등록 정보(`taehoon`·별칭 `th`, `minsu`, `jihye`, 공용 서비스 `ollama`)를 쓴다. 노드 모드는 `enforce` 다.

| # | 상황 | 일어나는 일 |
|---|---|---|
| S1 | 내일 09:00 부터 24시간 Server_2 의 GPU 2·3 으로 학습 | 로그인한 `taehoon` 이 `/reservations` 타임라인에서 GPU 2·3 행의 09:00~다음날 09:00 을 끌어 선택 → 예약 2건(한 묶음). 08:59 까지 그 GPU 는 잠겨 있고 09:00 에 노드가 `taehoon`·`th` 계정에 열린다. `docker run --gpus '"device=2,3"'` 은 통과하고 `--gpus all` 은 GPU 2·3 으로 줄어든다. 다음날 08:50 에 터미널과 화면에 `10분 뒤 끝남` 경고. 묶음을 한 번에 연장(두 GPU 의 다음 슬롯이 모두 비면)하거나 반납한다. 끝난 뒤 10분 안에 끝내지 않으면 GPU 프로세스가 종료된다 |
| S2 | 지금 비어 있는 GPU 를 바로 쓰고 싶다 | 대시보드의 FREE 행 `지금부터 ▾` → `2시간`. 시작은 지금(서버 시각), 끝은 다음 슬롯 경계로 올린 2시간 뒤. 칩이 `적용 대기` 를 거쳐(노드의 ack 가 창을 반영하면) `예약 임태훈 ~16:00` 으로 바뀐다. 보통 5초 안이다 |
| S3 | 예약 없이 호스트에서 `python train.py` | 등록 사용자면 `/dev/nvidiactl` 은 열리지만 예약 없는 `/dev/nvidia<N>` 은 열 수 없어 그 GPU 가 CUDA·NVML 열거에서 빠진다(예약 GPU 가 하나도 없으면 "no CUDA-capable device", `nvidia-smi` 는 GPU 없음). 등록되지 않은 계정은 nvidiactl 도 막혀 `Failed to initialize NVML: Insufficient Permissions`. `runboard-agent status --me` 를 치면 `이 노드는 enforce. 내 계정 taehoon, th. GPU 2: 예약 없음(예약 가능). 예약: http://…/reservations` 가 보인다. 예약하면 5초 안에 다시 된다 |
| S4 | 예약 없이 `docker run --gpus all …` | 중계가 403 → docker CLI 에 `Error response from daemon: runboard: GPU 를 쓰려면 먼저 예약합니다. 지금 taehoon 의 예약 GPU: 없음. 예약: http://…/reservations` |
| S5 | `jihye` 가 `taehoon` 의 예약 시간에 GPU 2 에서 돌고 있다 (예약 시작 전부터 돌던 것) | 08:50 에 `jihye` 의 터미널에 예고 `[RunBoard] Server_2 GPU 2: 09:00 부터 임태훈 의 예약입니다. 그때까지 끝내지 않으면 09:05 에 종료됩니다.`. 09:00 에 서버가 위반 `other_holder` 판정 → 09:05 에 그 GPU 프로세스에 SIGTERM → 60초 뒤 SIGKILL. 컨테이너 안 프로세스도 같다(컨테이너는 그대로 둔다). 같은 GPU 에서 `jihye` 의 같은 종류 위반이 두 번 종료된 뒤 같은 작업이 세 번째로 위반하면 컨테이너를 멈춘다(호스트는 프로세스 그룹 종료). 화면 뱃지 `예약 위반` → `종료 예정` → 사라짐 |
| S6 | `sudo python train.py` 로 root 로 돌린다 | 장치 잠금은 root 를 못 막지만 보고의 `login_username` 이 `jihye` 라 S5 와 같이 판정된다. 집행기는 `/proc/<pid>/loginuid` 가 `jihye` 인지 확인하고 종료한다. 로그인 세션 없이 뜬 진짜 root 프로세스(systemd 서비스)는 `root` 신원으로 경고만 한다 |
| S7 | 다음 주 화요일 09:00~12:00 Server_1 전체 점검 | 관리자가 관리 화면 `예약·강제` 탭에서 점검 예약을 만든다(한도 없음). 겹치는 예약이 있으면 목록을 보여 주고 회수를 확인받는다. 점검 중에는 서비스·보호 계정 말고는 모두 위반이다 |
| S8 | Ollama 가 상주하는 GPU 7 | 관리자가 GPU 7 정책을 `service` 로 둔다. 예약 불가, 잠금 없음, 서비스 작업 말고는 위반. `reservable` 로 두면 예약은 되지만 타임라인에 `서비스 상주 6 GB` 띠가 보이고 서비스 작업(`ollama` 계정)은 면제다 |
| S9 | 서버가 1시간 죽었다 | 노드는 캐시한 계획(앞으로 24시간의 창)으로 잠금·게이트를 그대로 유지한다. 새 종료 조치는 오지 않고 받아 둔 조치도 5분이면 만료된다. 서버와 6시간 넘게 연락이 끊기면 잠금을 풀고(fail-open) 서버가 돌아오면 계획대로 돌아간다. 운영자가 당장 풀어야 하면 노드에서 `긴급 해제`(12장)를 한다 |
| S10 | 노드에 처음 켠다 | `monitor` 로 2주 돌려 `예약 위반` 뱃지가 등록 정보 오류(별칭 누락, 서비스 미등록, 중계 이전 컨테이너)인지 확인하고 관리 화면의 `미연결 사용자`·`중계 이전 컨테이너` 가 0 이 되면 → `--device-lock` 설치와 재부팅 → `warn`(새 사용이 막히기 시작) → `enforce` |
| S11 | 중계 설치 전에 만든 Jupyter 컨테이너가 예약자 본인 것이다 | launcher 라벨이 없어 `unverified` 위반이 뜬다(`monitor` 에서 미리 보인다). 관리자가 작업 상세에서 `면제(만료 2주, 사유: 재생성 예정)` 를 주거나 사용자가 컨테이너를 다시 만든다 |

## 4. 요구사항

### 기능 요구사항

| # | 요구 | 어디서 |
|---|---|---|
| R1 | 로그인한 이용자(`user` 이상)가 웹에서 노드·GPU·시간 구간을 예약한다. GPU 여러 장은 한 묶음 | 7장, 10장, 13장 |
| R2 | 같은 GPU 의 예약은 겹치지 않는다. 슬롯은 30분, 한 번에 72시간, 14일 앞까지, 동시에 4장 | 7장 |
| R3 | 예약자는 연장·단축·반납(시작 뒤)·취소(시작 전)할 수 있다(묶음은 한 번에). 관리자는 누구의 예약이든 회수한다 | 7장, 10장 |
| R4 | 예약이 없는 시간과 남의 예약 시간에 그 GPU 를 쓰는 새 프로세스·컨테이너는 **시작되지 않는다** (예방) | 5장 L1·L2 |
| R5 | 예방을 지나 실제로 GPU 를 쓰는 위반 작업은 경고 뒤 유예가 지나면 **종료된다** (호스트 프로세스·컨테이너 안 프로세스 모두) | 5장 L3 |
| R6 | 예약이 끝났는데 돌고 있는 예약자의 작업은 미리 경고하고 유예 뒤 종료한다 | 5장, 7장 |
| R7 | 검증 가능한 공용 서비스 작업, 보호 계정, 보호 실행 파일(`protect_exec_paths`), 관리자 면제 작업은 종료 대상이 아니다. 호스트 root·그래픽·레거시는 기본 경고만. `ignore_commands` 프로세스는 화면에서만 빠지고 판정은 받는다 | 5장, 8장 |
| R8 | 노드 모드 `off`·`monitor`·`warn`·`enforce` 와 GPU 정책 `reservable`·`service`·`unmanaged` 를 관리 화면에서 바꾼다. 재시작 없이 바로 적용 | 7장, 13장 |
| R9 | 대시보드 GPU 행에 지금 예약자·다음 예약·적용 상태·위반·종료 예정이 보인다. 전체 GPU 표·노드 상세·사용자 상세·작업 상세에도 | 13장 |
| R10 | 모든 예약 변경·정책 변경·강제 조치는 누가·언제·어디서 했는지 남는다 | 9장 |
| R11 | 관리자는 점검 예약(모두 사용 금지)을 만들고 다른 사용자 이름으로도 예약한다 | 7장, 10장 |
| R12 | 호스트에서 막힌 사용자도 터미널에서 이유와 할 일을 알 수 있다 | 12장 상태 파일 |
| R13 | 운영자는 노드 한 대의 강제를 서버 없이도 즉시 풀 수 있다 | 12장 긴급 해제 |
| R14 | 기능이 꺼져 있으면(`reservations.enabled: false`, 노드 `off`) 지금과 동작이 같다 | 11장, 14장 |

### 비기능 요구사항

| # | 요구 |
|---|---|
| N1 | 판정은 서버만 한다. 노드는 사실을 보내고 명령을 실행한다 (기존 원칙). 노드는 inbound 포트를 열지 않는다 |
| N2 | 종료는 되돌릴 수 없으므로 예방보다 보수적이다: 경고 → 유예 → 종료, 노드에서 대상 재검증, 보호 목록, 모드 단계 도입 |
| N3 | 서버·DB·노드 어느 하나의 장애가 연구실 GPU 전체를 영구히 잠가서는 안 된다 (fail-open 기한, 해제 타이머, 긴급 해제) |
| N4 | 무단 사용이 끝나기까지 `판정·폴링 지연(약 20초) + 유예 + SIGKILL 까지 60초` 를 넘지 않는다 |
| N5 | 노드 20대 × 5초 폴링을 서버가 가볍게 받는다 (304, 내용 해시 캐시) |
| N6 | 기존 테스트가 그대로 통과하고 새 코드는 기존 테스트 방식(fake 수집기, PostgreSQL 테스트 DB, `authorize` 픽스처)으로 검증한다. 바뀌는 fake 시나리오에 걸리는 기존 테스트는 목록으로 적는다(12장) |
| N7 | 노드가 받는 계획은 위조할 수 없어야 한다(노드 토큰으로 서명). 가짜 보고·가짜 ack 로 무고한 프로세스를 죽이게 할 수 없어야 한다(노드 재검증) |
| N8 | 설정 키·화면 문구·로그는 기존 한국어 관례를 따른다. 문서는 README(사용자)·README_DEV(개발·운영)에 반영한다 |

## 5. 강제 방식

### 전제가 되는 사실

| 사실 | 근거 | 상태 |
|---|---|---|
| 에이전트는 비root `runboard` 로 돌고 `NoNewPrivileges` 다. 다른 계정의 프로세스를 끝낼 수 없다 | `agent_gpu/systemd/runboard-agent.service` | 코드 확인 |
| 중계는 root 이고 `POST /containers/create` 본문에 `runboard.launcher`(접속 프로세스의 loginuid 계정)를 찍는다. `/containers/{id}/start`·`exec` 는 그대로 통과하고 **응답은 해석하지 않는다**(응답 파서가 없다). 진짜 소켓 폴더 마운트만 거부한다 | `dockerproxy.py` `peer_launcher`, `_loginuid`, `stamp`, `_forward` | 코드 확인 |
| 서버는 세션을 (노드, GPU UUID, 부팅 ID, PID, 시작 시각)으로 추적하고 `Engine.lock` 하나로 모든 처리를 직렬화한다. 세션에는 `proc_type`(C/G)이 있다 | `core/engine.py`, `core/sessions.py` | 코드 확인 |
| 보고에는 `exec_uid`·`exec_username`·`proc_start_ts`·`pgid`·컨테이너 ID·라벨이 있고 loginuid 는 없다 | `common/runboard_common/schemas.py` `ProcessReport` | 코드 확인 |
| 서버→노드 통신은 없다. 보고 응답은 204 고정 | `api/ingest.py`, `agent_gpu/runboard_agent/reporter.py` | 코드 확인 |
| 노드 토큰 검증은 노드 토큰·등록 토큰 어느 쪽이 맞았는지 구분하지 않는 bool 을 돌려주고, 토큰은 요청마다 `Authorization: Bearer` 로 평문 전송된다 | `api/auth.py` `verify_node_token`, `bearer_token` | 코드 확인 → `token_kind()` 와 HMAC 요청 인증 추가 필요(아래 '계획의 무결성') |
| `docker run --gpus` 는 `HostConfig.DeviceRequests` 로 온다. dockerd 의 nvidia 드라이버는 nvidia-ctk 가 있으면 CDI 로 장치를 주입하고, 없으면 `NVIDIA_VISIBLE_DEVICES`(`Count<0` → `all`, `Count=N` → `0..N-1`, `DeviceIDs` → 그 목록) + prestart hook 으로 바꾼다 | moby `daemon/nvidia_linux.go` | 웹 확인 |
| `NVIDIA_VISIBLE_DEVICES` 가 `void`·빈 값이면 nvidia 런타임은 runc 와 같다(GPU 없음). CUDA 기본 이미지는 ENV 로 `all` 을 갖고 있어 `--runtime nvidia` 만으로 GPU 전부를 받는다 | NVIDIA Container Toolkit 문서 | 웹 확인 |
| CDI 는 Docker Engine 28.2.0 부터 기본 활성화. CLI 는 `--device nvidia.com/gpu=0` 을 `HostConfig.DeviceRequests[{Driver:"cdi", DeviceIDs:["nvidia.com/gpu=0"]}]` 로 보낸다(compose·API 직접 호출은 `Devices` 에 넣을 수도 있다) | Docker 문서·CLI 소스 | 웹 확인 |
| `--restart always` 컨테이너는 `docker stop` 뒤에는 다시 뜨지 않지만 데몬이 재시작하면 다시 뜬다. `docker update` 에 장치 옵션은 없다 | Docker 문서 | 웹 확인 |
| `/dev/nvidiaN`·`/dev/nvidiactl`·`/dev/nvidia-modeset` 의 기본은 `root:root 0666`. 모듈 매개변수 `NVreg_DeviceFileMode`·`NVreg_DeviceFileGID` 는 **nvidiactl 에도** 적용된다. setuid `nvidia-modprobe` 는 기존 파일의 mode·uid·gid 가 매개변수와 다르면 chmod·chown 하고, major/minor 가 틀릴 때만 다시 만든다 → POSIX ACL 항목은 남는다(chmod 는 mask 만 바꾼다) | NVIDIA 드라이버 README, nvidia-modprobe 소스 | 웹 확인. **M0**: 파일이 이미 있을 때도 사용자 공간(libcuda·NVML)이 nvidia-modprobe 를 부르는지, `nvidia-uvm*` 에는 매개변수가 적용되지 않는지 |
| `/dev/nvidiactl` 을 열 수 없으면 `nvidia-smi` 는 `Failed to initialize NVML: Insufficient Permissions`. nvidiactl 은 열리고 `/dev/nvidiaN` 만 막히면 NVML·CUDA 는 접근 가능한 GPU 만 열거하고 **0 부터 다시 번호를 매긴다**(Slurm `ConstrainDevices` 와 같은 동작) | NVIDIA 포럼, Slurm 문서 | 웹 확인(NVML). **M0**: CUDA 쪽 동작·오류 문구 |
| 컨테이너는 런타임이 컨테이너 안에 장치 노드를 따로 만들고 devices cgroup 이 허용한다. 호스트 ACL 과 무관하다. cgroup v2 의 장치 접근은 BPF 프로그램이라 cgroup 파일로도 못 고친다 | nvidia-container-toolkit 동작, 커널 문서 | **M0**: 호스트 ACL 무관 확인 |
| compute mode `PROHIBITED` 는 새 CUDA 컨텍스트를 신원 무관으로 막는다. 현행 nvidia-smi·NVML 문서는 '전 제품' 지원이라 적고 옛 NVML(R470) 문서는 데이터센터 한정이라 적는다. root 필요, 즉시 적용, 재부팅 뒤 DEFAULT | nvidia-smi man, NVML 문서 | 웹 확인(출처 엇갈림). **M0**: 모델별 probe, 기존 컨텍스트·그래픽 영향 |
| `/proc/<pid>/loginuid` 는 로그인 세션의 uid 이고 `sudo`·`su` 를 거쳐도 남는다. 로그인 세션 없이(systemd 서비스, 컨테이너 안) 뜬 프로세스는 `4294967295` | 커널 audit 문서 | 웹 확인. **M0**: tmux·nohup·cron 에서의 값 |

### 후보 평가

| 후보 | 막는 것 | 못 막는 것 | 부작용 | 결정 |
|---|---|---|---|---|
| (a) 중계가 create·start·exec 의 GPU 요청을 검사 | `--gpus`(Count·DeviceIDs·CDI), `-e NVIDIA_VISIBLE_DEVICES`, `--runtime nvidia`+이미지 ENV, `--device /dev/nvidiaN`·`--privileged`(위험 옵션), `docker start/restart`(inspect 로), 남의 GPU 컨테이너에 `exec` | 중계 밖의 재시작(데몬 재시작 때 `--restart always`), 진짜 소켓 직접 접근(root·docker 그룹 탈출), k8s·podman | 거부 문구가 docker CLI 에 그대로 보인다(좋다). 게이트 버그가 docker 명령 전체를 멈출 수 있다(기존 중계 위험과 같다) → 순수 함수 + 해석 불가는 안전측 규칙. upstream 조회(inspect)용 응답 파서가 새로 필요하다 | **채택 (L1, 예방-컨테이너)** |
| (b) 서버 판정 + 노드 root 데몬 종료 | 실제로 GPU 컨텍스트를 만든 모든 프로세스(호스트·컨테이너·root·우회 경로). NVML 은 호스트 PID 로 전부 본다 | 판정 지연(보고 1초 + tick 10초 + 폴링 5초 + 유예), 에이전트·서버가 죽은 동안 | 잘못 죽이면 피해가 크다 → 재검증·보호 목록·유예·모드 단계 | **채택 (L3, 최종 보장)** |
| (c) `/dev/nvidiaN` ACL (+ `nvidiactl` 은 등록 사용자 전원에게 열어 둠) | 호스트 비root 프로세스의 **새** CUDA·NVML 접근 | 이미 열린 fd, root(`CAP_DAC_OVERRIDE`), 컨테이너(호스트 ACL 무관), MIG(`/dev/nvidia-caps/*`) | 드라이버가 mode 를 되돌릴 수 있다, 재부팅으로 사라진다, gdm·persistenced·에이전트도 장치를 연다 → 그룹 `runboard-gpu`(시스템 계정만), 모듈 매개변수, 집행기 재적용. nvidiactl 도 같은 매개변수를 받으므로 nvidiactl 에는 **모든 등록 사용자** 계정의 ACL 을 걸어 열어 둔다(격리는 GPU 별 장치 파일로만). 등록되지 않은 계정은 그 노드에서 NVML·CUDA 를 쓸 수 없게 된다(예약도 할 수 없는 계정이라 받아들인다) | **채택 (L2, 예방-호스트)**. M0 결과에 따라 범위 조정 |
| (d) compute mode `PROHIBITED` | 예약 없는 시간의 모든 새 CUDA 컨텍스트(컨테이너·root 포함, 신원 무관) | 기존 컨텍스트, 그래픽, 사람을 가리지 못한다(예약 시간엔 `DEFAULT` 라 그때는 L2·L3 가 맡는다), 미지원 GPU, MIG | 데몬이 죽은 채 남으면 GPU 가 고장처럼 보인다 → 복구·fail-open 필수 | **선택 채택 (L2 보조, 기본 끔)** |
| (e) devices cgroup / systemd `DeviceAllow` | 사용자 슬라이스의 장치 open | allowlist 방식이라 `DevicePolicy=closed` 가 필요하고 세션의 다른 장치(`/dev/pts`, `/dev/dri`, `/dev/fuse`)까지 막힌다. 컨테이너는 `docker update` 에 장치 옵션이 없고 cgroup v2 에서는 BPF 라 cgroup 파일로도 못 고친다. 이미 열린 fd 는 못 막는다 | 깨지기 쉽다 | **기각** |
| (f) 노드가 직접 판정 | — | 소유자·등록 정보·예약이 서버에만 있다. 판정 로직이 둘로 갈라진다 | — | **기각** (서버 판정, 노드는 재검증만) |

### 층 구성

```
 서버: 예약(ReservationBook) + 등록 정보 + 세션(NVML 사실) ──판정──▶ 계획(plan: 모드·창·허용 계정·조치, 노드 토큰으로 서명)
   ▲ 보고 1s/30s (에이전트, 비root)                                │ 폴링 5s (집행기, root, 노드 토큰) / ack
   │                                                               ▼
 노드:  에이전트(사실만)  │  중계(L1 게이트)  │  집행기(L2 장치 잠금 · L3 경고·종료 · 상태 파일)  │  캐시 /var/lib/runboard/plan.json (중계와 공유)
```

| 층 | 역할 | 실행 주체 | 신원 근거 | 막는 것 | 못 막는 것 | 실패하면 |
|---|---|---|---|---|---|---|
| L1 중계 게이트 | 예방(컨테이너) | `runboard-agent docker-proxy` (root, 기존) + 새 순수 모듈 `gpugate.py` + upstream 조회 부품 | `runboard.launcher`(loginuid) | 중계를 거친 GPU 컨테이너의 생성·시작, 남의 GPU 컨테이너에 exec. compose 도 같은 API | 진짜 소켓 직접 접근, 데몬 재시작 때의 restart 정책 | 계획 없음·오래됨 → 통과. GPU 관련 필드가 있는데 해석 불가·조회 실패 → 거부(안전측). 그 밖의 내부 오류 → 통과하고 로그 |
| L2 장치 잠금 | 예방(호스트) | `runboard-agent enforcer` (root, 신규) | uid (커널) | 비root 호스트 프로세스의 새 CUDA·NVML 접근 | root, 컨테이너 root, 이미 열린 fd, MIG | 데몬 죽음·crash loop → 해제 타이머가 10분 뒤 푼다. 서버와 6시간 넘게 연락 끊김 → 푼다 |
| L2 보조 compute mode | 예방(모든 경로, 신원 무관) | 집행기 | — | 예약 없는 시간의 새 컨텍스트 전부 | 기존 컨텍스트, 그래픽, 미지원 GPU | 같다 (`DEFAULT` 로 복구) |
| L3 판정·종료 | 탐지·종료 | 서버 판정, 집행기 실행 | `login_username`/`exec_uid`, `runboard.launcher` | L1·L2 가 놓친 것 전부: fd 유지, root 컨테이너, restart, 우회 | 서버·에이전트가 죽은 동안, 면제 대상 | 서버 불통 → 새 종료 없음. 받아 둔 조치는 5분 안에 만료 |
| L4 표시·기록 | 사람 | 서버·웹·상태 파일 | — | 실수 | 고의 | — |

보장: **"예약 없는 시간에는 못 쓴다 / 예약 시간에는 예약자만 쓴다"** 를 L1·L2 가 대부분 시작 단계에서 막고, 뚫린 것은 L3 가 `보고 1초 + tick 10초 + 폴링 5초 + 유예` 안에 끝낸다. 예방은 되돌릴 수 있으므로 예약을 지키는 쪽으로, 종료는 되돌릴 수 없으므로 사람을 지키는 쪽으로 기본값을 둔다.

### 노드 모드

| 모드 | 서버 판정·화면 | L1 게이트 | L2 장치 잠금 | L3 경고 | L3 종료 | 쓰임 |
|---|---|---|---|---|---|---|
| `off` | 없음. 예약은 받지만 칩에 `(강제 없음)` | 통과 | 장치 0666, ACL 없음 | 없음 | 없음 | 기본값. 지금과 같다 |
| `monitor` | 위반 판정·뱃지·기록 | 판단은 하되 적용하지 않고 `relay_would_deny`·`relay_would_shrink` 사건만 남긴다 | 없음 | 없음 | 없음 | 2주 관찰. 거짓 위반을 등록 정보로 고친다 |
| `warn` | 같음 | 거부·축소 | 잠금 | 터미널·화면 경고 | 없음 | 새 사용이 막히기 시작. 종료는 없다 |
| `enforce` | 같음 | 거부·축소 | 잠금 | 경고 | 유예 뒤 종료 | 최종 |

모드는 노드마다 DB `node_policies` 에 두고 관리 화면에서 바꾼다. 바꾸면 계획이 다시 만들어져 5초 안에 노드에 닿는다. `mode_since` 는 노드가 `off`·`monitor` 에서 `warn`·`enforce` 로 **처음 올라간 시각**이고 `warn`↔`enforce` 전환에는 바뀌지 않는다. 그보다 먼저 시작한 세션은 **레거시**로 경고만 한다(`enforcement.legacy_sessions: warn`). `off`·`monitor` 로 내리면 지워진다. 모드 변경 확인 창은 '레거시로 분류될 세션 N개' 를 보인다.

### 서버 판정 (세션 하나, `core/enforcement.judge`)

입력: GPU `g`, 열린 세션 `s` 와 그 작업 `w`(또는 `ignored_procs` 의 항목), 예약 책, GPU 정책, 노드 모드와 `mode_since`, 면제 목록, 정책 값, `now`. 보고마다(그 노드) 와 tick(10초, 전체) 에 돈다. `owner.ignore_commands` 에 걸린 프로세스는 지금처럼 세션을 만들지 않지만 노드의 `ignored_procs`(pid·uid·loginuid·GPU·시작 시각) 에 남겨 같은 규칙으로 판정한다(11장).

```
1. 노드 모드 off, 또는 g 의 정책 unmanaged  → 끝 (위반 없음)
2. s.status == unknown (노드 끊김)             → 끝 (모르는 상태에 손대지 않는다)
3. actor = 강제 신원(s, w)                      # 8장. service | user:<username> | root | unverified | pending | unknown
   actor 의 uid·launcher 가 protect_accounts   → 끝 (보호 계정)
   actor == pending                            → 끝 (Docker 가 아직 응답하지 않았다. 응답하면 다시 판정. 처음 본 뒤 unverified_grace_min 이 지나면 unverified 로 본다)
   actor == service                            → 끝 (검증 가능한 공용 서비스 작업만. 8장)
   w.id 가 면제 목록(enforcement_exemptions, expires_ts > now) → 끝
   g 의 정책 service 이고 actor != service      → 위반 service_gpu, 마감 = since + no_reservation_grace_min
4. actor == unverified | unknown                → 위반 unverified (예약 유무와 무관), 마감 = since + unverified_grace_min
                                                  (등록 정보·중계 라벨로 풀 시간)
   r = book.current(g.uuid, now)                # 지금 유효한 예약 (점검 예약 포함)
   r 있음, r.kind == maintenance                → 위반 maintenance, 마감 = max(r.start_ts, since) + handover_grace_min
   r 있음, actor == user:r.username             → 정상. r.first_used_ts 가 비었으면 now 로 채우고 사건 first_used
   r 있음, 그 외                                → 위반 other_holder, 마감 = max(r.start_ts, since) + handover_grace_min
   r 없음, p = book.previous(g.uuid, now) 가 있고 actor == user:p.username 이고 now < p.end_ts + overrun_grace_min
                                                → 위반 overrun, 마감 = p.end_ts + overrun_grace_min
   r 없음, 그 외                                → 위반 no_reservation, 마감 = since + no_reservation_grace_min
   다음 예약 n 이 마감보다 먼저 시작하면          → 마감 = n.start_ts + handover_grace_min
5. 조치 상한 (경고만):
   actor == root (호스트, loginuid 없음)          → root_processes: warn
   s.proc_type == "G" (그래픽 컨텍스트)            → graphics_processes: warn
   s.start_ts < 노드 mode_since (레거시)          → legacy_sessions: warn
6. 노드 모드 monitor → 조치 없음(표시·기록만), warn → warn 만, enforce → warn 뒤 마감에 kill
7. 같은 위반 키에서 같은 작업(w.id)의 kill 이 repeat_kills_before_stop(2) 번 실행된 뒤 그 작업이 또 위반이면(세 번째) 컨테이너는 stop_container, 호스트는 kill_group(pgid)
```

위반 종류(`ViolationKind`)는 여섯 가지다: `other_holder`, `no_reservation`, `overrun`, `unverified`, `service_gpu`, `maintenance`.

위반 상태의 **키는 세션이 아니라 `(gpu_uuid, actor_id, kind)`** 다. `actor_id` 는 사람을 가르는 원문 신원이다: `user:<username>`, `root`, 미등록 호스트 계정은 `uid:<exec_uid>`, launcher 없는(또는 검증 안 된) 컨테이너는 `ctr:<container_id>`. 그래서 서로 다른 사람·컨테이너의 `unverified` 위반이 한 키에 섞이지 않는다. `since` 는 그 키의 위반을 처음 본 시각이고, 같은 키의 세션이 바뀌어도(프로세스를 끝내고 다시 띄워도) 이어진다. 그 키에 세션이 하나도 없는 시간이 그 종류의 유예 길이를 넘으면 지운다. 새 세션이 이미 있는 키에 붙으면 그 세션에 위반 경고를 한 번 보낸 뒤 마감 규칙을 그대로 적용한다(마감이 이미 지났으면 바로 kill). 그래서 유예보다 짧은 주기로 프로세스를 다시 띄우는 것은 마감을 미루지 못한다. 종료 횟수(`kills`)는 `(키, workload_id)` 로 세어 반복 종료의 승격(컨테이너 중지·프로세스 그룹 종료)은 같은 작업에 한정한다. 상태는 메모리에 둔다. 서버가 재시작하면 `since` 가 다시 시작해 유예가 길어진다(안전한 쪽). 예약자 본인이 예약을 반납하면 남은 프로세스는 `no_reservation` 이 된다(반납 확인 창에 미리 알린다).

예고(창 경계 `pre_warn_min` 전 경고)는 위반과 별개로 tick 이 만든다: 다음 `pre_warn_min` 안에 **남의 예약이 시작**하는 GPU 의 세션(그 예약자가 아닌 것)마다, 그리고 **자기 예약이 끝나는** GPU 의 예약자 세션마다 `warn` 조치를 한 번 발행한다(`pre_warned: set[(session_id, 창 경계 시각)]` 로 중복 방지).

자동 연장(`reservations.auto_extend_when_free`, 기본 **끔**)을 켜면 4번의 `overrun` 자리에서 다음 예약이 없고 예약자 세션이 돌고 있을 때 서버가 `end_ts` 를 슬롯 단위로 늘린다. 사용자의 요구("예약한 시간이 아니면 쓰지 못한다")를 그대로 따르는 기본값은 끔이고, 연구실이 정하면 켠다 (17장).

### 조치와 종료 절차 (집행기)

| 조치 | 하는 일 |
|---|---|
| `warn` | 대상 계정의 로그인 세션 tty(`loginctl list-sessions`, 없으면 그 uid 가 가진 `/dev/pts/*`)에 메시지를 쓴다. 컨테이너는 만든 계정(launcher)의 tty. tty 가 없으면 로그만. 전체 `wall` 은 쓰지 않는다. 두 종류가 있다: **위반 경고**(위반 키에 붙은 세션마다 처음 볼 때 한 번(`warned_sessions`), 마감 시각 포함)와 **예고**(창 경계 `pre_warn_min` 전에 한 번: 남의 예약이 시작되기 전, 자기 예약이 끝나기 전) |
| `kill` | **재검증** 뒤 그 GPU 프로세스(호스트 pid. 컨테이너 안 프로세스도 호스트 pid 로 보인다)에 SIGTERM → `kill_term_wait_s`(60) 뒤 살아 있으면 SIGKILL. 컨테이너는 그대로 둔다(Jupyter·VS Code 서버 같은 장기 컨테이너를 보호) |
| `kill_group` | 호스트 작업이 반복 위반할 때(세 번째). 계획에 실린 `group_pids`(발행 때의 그룹 멤버) 와 지금 `pgid` 멤버의 교집합을 각각 재검증한 뒤 SIGTERM → SIGKILL |
| `stop_container` | 컨테이너 작업이 반복 위반할 때(세 번째). 진짜 소켓(`/run/runboard-docker/docker.sock`)으로 `POST /containers/{id}/update {"RestartPolicy":{"Name":"no"}}` → `POST /containers/{id}/stop?t=60`. 재시작 정책을 바꿨다는 사실은 사건 detail·작업 툴팁에 남기고 되돌리는 법(`docker update --restart=always <id>`)을 메뉴얼에 적는다 |

재검증(어긋나면 실행하지 않고 ack 에 `skipped:<항목>` 으로 어느 항목이 어긋났는지 적는다):

- (가) `/proc/<pid>` 가 있고 시작 시각이 `proc_start_ts` 와 2초 안에 맞고 부팅 ID 가 같다.
- (나) 호스트 프로세스는 `/proc/<pid>/loginuid`(없으면 uid) 가 조치의 `login_uid`(없으면 `exec_uid`) 와 같다. 컨테이너 프로세스는 `/proc/<pid>/cgroup` 의 컨테이너 ID 가 조치의 `container_id` 와 같고, 그 컨테이너의 `runboard.launcher` 라벨 **원문**이 조치의 `launcher`(서버가 본 원문. 라벨이 없으면 둘 다 null) 와 같다. 별칭을 정규화한 `account` 와 비교하지 않는다.
- (다) 그 pid 가 조치의 GPU(`gpu_minor`)의 장치 파일 `/dev/nvidia<minor>` 를 열어 두었거나(`/proc/<pid>/fd`·`maps`) 로컬 NVML 의 그 GPU 프로세스 목록에 있다. 다른 GPU 를 쓰는 프로세스를 잘못 가리킨 조치는 여기서 걸린다.
- (라) 보호 대상이 아니다: uid 가 `protect_accounts`, pid 1, 커널 스레드, `/proc/<pid>/exe` 의 실제 경로가 `protect_exec_paths`(기본 `/usr/lib/xorg/Xorg`, `/usr/bin/Xorg`), 에이전트·중계·집행기 자신. 명령줄의 이름(`Xorg` 라고 이름 붙인 바이너리)은 보지 않는다.

등록 토큰이 README 에 공개돼 있어 가짜 보고로 '위반' 을 만들 수 있으므로, 노드는 서버 명령을 그대로 믿지 않는다(강제 엔드포인트는 노드 토큰으로만, 그것도 평문으로 보내지 않고 인증한다. 아래).

최악의 무단 사용 시간(enforce, `no_reservation`): 보고 1초 + tick 10초 + 폴링 5초 + 유예 10분 + SIGKILL 까지 60초 ≈ 11분 30초. 남의 예약 시작 때(`other_holder`): 5분 + 60초.

### 계획의 무결성

노드가 서버에서 받는 계획은 ACL 을 열고 게이트를 결정하는 자료라 위조되면 L1·L2 가 통째로 무력화된다(LAN 에서 집행기의 HTTP 응답을 가로채 `mode: off` 나 공격자 계정이 든 창을 먹이는 것). 서버와 노드 사이가 HTTP 평문이므로 토큰을 보내지 않는 인증과 응답 서명으로 막는다.

- 계획·ack 엔드포인트는 **노드별 토큰만** 받는다(`enforcement.accept_shared_token: false`, 기본). 강제를 켤 노드는 `auth.node_tokens` 에 노드 이름 또는 `node_id` → 토큰을 **평문**으로 적는다(`sha256:` 꼴이면 서버가 HMAC 을 계산할 수 없다. 14장). 등록 토큰(공개)으로는 계획을 읽을 수 없다.
- 집행기는 토큰을 평문으로 보내지 않는다. 요청 헤더 `Authorization: RunBoard-HMAC <node> <ts> <nonce> <hex>` 로, `hex = HMAC-SHA256(토큰, method + "\n" + path + "\n" + ts + "\n" + nonce + "\n" + sha256(본문))` 다(GET 은 빈 본문의 해시). 본문을 묶으므로 중간자가 ack·보고 본문을 바꿀 수 없다. 서버는 ts 가 5분 안이고 nonce 가 최근 10분 안에 쓰이지 않았으면 받는다(`api/auth.py` 의 새 `verify_hmac_request()`). ts 가 밖이면 401 에도 `X-Server-Time` 을 실어 노드가 보정한 ts 로 바로 다시 보낸다(노드는 요청 ts 를 '마지막으로 받은 서버 시각 + 단조 경과' 로 만든다. 노드 시계가 틀려도 보고가 끊기지 않는다).
- 계획 응답에는 `X-Runboard-Signature: sha256=<HMAC-SHA256(토큰, nonce + 응답 본문)>` 헤더가 붙는다(304 는 본문이 없으므로 `nonce` 만 서명). 집행기는 검증에 실패한 응답을 버리고 마지막 정상 계획을 유지하며 사건 `plan_rejected` 를 남긴다.
- 남는 구멍은 에이전트의 보고(`POST /api/v1/report`)가 같은 노드 토큰을 `Bearer` 로 평문 전송하는 것이다. 그 트래픽을 도청한 공격자는 토큰을 얻어 계획을 위조할 수 있다. 그래서 보고도 같은 `RunBoard-HMAC` 인증을 쓰도록 에이전트·서버를 바꾸고(서버는 두 방식을 모두 받아 옛 에이전트와 호환), 강제를 켤 노드는 새 에이전트여야 한다(서버가 보고 헤더로 `NodeState.agent_auth` 를 적고, `bearer` 인 노드의 `warn`·`enforce` 를 거절한다). HTTPS 가 없는 한 능동 MITM 을 완전히 막지는 못한다(17장).
- 중계가 컨테이너에 찍는 스탬프(`runboard.stamp`)는 서버 토큰이 아니라 **노드 로컬 키** `/etc/runboard/stamp.key`(root:runboard 0640, `start-agent.sh` 가 만든다)로 만든다. 토큰을 바꿔도 기존 컨테이너의 검증이 깨지지 않고, 키를 바꿀 때는 `previous` 키를 한 줄 더 두어 둘 다로 검증한다(라벨 `runboard.stamp_key` 에 키 ID).

### 메시지 문구

| 자리 | 문구 |
|---|---|
| 중계 403 (예약 없음) | `runboard: GPU 를 쓰려면 먼저 예약합니다. 지금 taehoon 의 예약 GPU: 없음. 예약: http://keties.iptime.org:55400/reservations` |
| 중계 403 (남의 예약) | `runboard: GPU 2 는 18:00 까지 김민수(minsu) 의 예약 시간입니다. 지금 내가 쓸 수 있는 GPU: 0, 1` |
| 중계 403 (위험 옵션) | `runboard: --privileged, SYS_ADMIN·MKNOD, --device-cgroup-rule, /dev·/sys·/ 마운트, /dev/nvidia*·/dev/dri 직접 장치는 이 노드에서 쓸 수 없습니다. GPU 는 --gpus 로 요청합니다` |
| 중계 403 (남의 컨테이너 exec) | `runboard: 컨테이너 minsu_train 은 minsu 가 만든 GPU 컨테이너입니다. 내 컨테이너에서 실행합니다` |
| 중계 403 (해석 불가) | `runboard: GPU 요청을 해석할 수 없어 거부합니다 (…). --gpus device=<번호> 로 다시 시도합니다` |
| 중계 로그 (축소) | `게이트: taehoon --gpus all → GPU 2,3 으로 축소` / `게이트: taehoon --gpus 1 → GPU 2 로` |
| 터미널 경고 | `[RunBoard] Server_2 GPU 2 를 예약 없이 쓰고 있습니다 (PID 12345 python train.py). 10분 뒤(14:22) SIGTERM 으로 종료됩니다. 지금 예약하면 이어서 쓸 수 있습니다: http://…/reservations · 상태: runboard-agent status` |
| 터미널 예고 | `[RunBoard] Server_2 GPU 2: 18:00 부터 김민수 의 예약입니다. 그때까지 끝내지 않으면 18:05 에 종료됩니다.` |
| 터미널 종료 예고 (예약자) | `[RunBoard] Server_2 GPU 2 예약이 10분 뒤(18:00) 끝납니다. 연장: http://…/reservations` |
| 상태 명령 | `runboard-agent status` → `Server_2 · enforce · 계획 12초 전` / `GPU 2 A100: 예약 임태훈 ~18:00 (계정 taehoon, th) · 다음 20:00 김민수` / `GPU 3: 예약 없음(예약 가능)` / `예약: http://…/reservations` |
| 데몬 로그 | `잠금: GPU 2 (예약 없음)` / `열림: GPU 2 → taehoon (계정 taehoon, th) ~18:00` / `경고 전달: jihye pts/3 (GPU 2, other_holder, 마감 18:05)` / `종료: pid 12345 (python train.py, jihye, GPU 2) SIGTERM` / `건너뜀: pid 12345 (나) loginuid 불일치` / `컨테이너 중지: 3f9a… (jihye_train, launcher jihye, 3회째 위반)` / `계획 거부: 서명 불일치` |
| 화면 | 칩 `예약 임태훈 ~18:00`, `적용 대기 · 예약 임태훈 ~18:00`, `예약 가능 · 다음 18:00 김민수`, `점검 ~12:00`, 모드 `off`·`monitor` 노드는 칩 뒤에 `(강제 없음)`·`(기록만)`; 뱃지 `예약 위반`, `종료 예정`; 위반 작업 줄 뒤에 `· 4분 뒤 종료`(`deadline_ts` 카운트다운) |

### 우회 분석

| 우회 | 결과 |
|---|---|
| `docker run --gpus all` (예약 없음) | L1 거부. 예약 GPU 가 있으면 그 GPU 로 축소. `--gpus 2` 는 내 GPU 중 앞 2장으로, 모자라면 거부 |
| `--runtime nvidia` + CUDA 이미지(ENV `all`), 데몬 기본 런타임이 nvidia | L1 이 `HostConfig.Runtime` 또는 `GET /info` 의 기본 런타임을 보고 이미지의 `Config.Env` 를 upstream 에서 읽어 판단. 요청에 GPU 가 없으면 `NVIDIA_VISIBLE_DEVICES=void` 를 넣는다 |
| CDI `--device nvidia.com/gpu=0` | L1 이 `DeviceRequests{Driver:"cdi"}` 의 ID(번호·UUID·all)를 해석해 같은 규칙 |
| `--device /dev/nvidia0`, `--privileged`, `--cap-add SYS_ADMIN`/`MKNOD`, `--device-cgroup-rule 'c 195:* rwm'`, `/dev`·`/sys`·`/` 마운트 | L1 거부. `enforcement.privileged_accounts`(기본 빈 목록) 의 계정만 통과. `DeviceCgroupRules` 와 `MKNOD` 는 컨테이너 안에서 장치 노드를 만들어 GPU 전부를 쓰는 길이라 함께 막는다. 진짜 소켓 폴더 마운트 거부는 기존 그대로 |
| 기존 컨테이너 `docker start`/`restart` | L1 이 가로채 upstream inspect 로 같은 판단. launcher 는 라벨 값, 없으면 지금 접속자 |
| `--restart always` 로 데몬 재시작 때 되살아남 | L3 가 반복 위반(세 번째)에서 컨테이너를 멈추며 `restart=no` 로 바꾼다 |
| 남의 GPU 컨테이너에 `docker exec` 로 새 프로세스 | L1 이 exec 접속자(loginuid)가 컨테이너 launcher 와 다르고 컨테이너에 GPU 가 있으면 거부(`relay_gate_exec: true`). 본인·`privileged_accounts` 는 통과. GPU 없는 컨테이너는 검사하지 않는다 |
| 자기 컨테이너에 `docker exec` 로 예약 밖에 GPU 사용 | L1 통과 → L3 가 세션(launcher = 본인)으로 보고 그 프로세스를 종료. 반복이면 컨테이너 중지 |
| 호스트에서 직접 `python train.py` | L2 가 새 컨텍스트를 막는다. 이미 돌던 것은 L3 |
| `sudo python …`, `su` | L2 는 root 라 통과하지만 보고의 `login_username` 으로 사람이 드러나 L3 가 끝낸다(집행기도 loginuid 로 재검증) |
| 유예보다 짧은 주기로 프로세스를 다시 띄움 | 위반 상태의 키가 `(GPU, 행위자, 종류)` 라 `since` 가 이어진다. 마감은 미뤄지지 않고 재시작은 반복 위반으로 세어 프로세스 그룹 종료·컨테이너 중지로 올라간다 |
| 바이너리 이름을 `Xorg` 로 바꿔 띄움(`ignore_commands` 위장) | 보고(세션·화면·점유·DB)에서는 빠지지만 `NodeState.ignored_procs` 로 같은 판정을 받는다. 보호 여부는 집행기가 `/proc/<pid>/exe` 실제 경로로 본다 |
| cgroup 이름을 컨테이너처럼 꾸밈(`systemd-run --user --unit docker-<64hex> …`) | 에이전트가 Docker 에 물으면 '그런 컨테이너 없음' → `inspected: true`, 라벨 없음 → `unverified` 위반. Docker 가 응답하지 않을 때만 `pending` 이고 그것도 `unverified_grace_min` 뒤에는 `unverified` 로 본다 |
| `runboard.owner` 라벨·컨테이너명에 예약자 이름 | 표시 소유자만 바뀐다. 강제 신원은 `runboard.launcher` 만 믿는다 |
| 중계 없이 만든 컨테이너에 `runboard.launcher=<예약자>` 라벨을 직접 적음 | 중계가 찍는 `runboard.stamp`(노드 로컬 키 HMAC) 가 없거나 맞지 않으면 에이전트가 `launcher_verified: false` 로 보고 → `unverified` 위반. 라벨만으로는 신뢰하지 않는다 |
| 등록된 공용 서비스의 이미지·컨테이너명을 흉내 | 표시는 서비스로 보여도 강제 신원은 launcher·실행 계정이라 면제되지 않는다(8장). 서비스 면제는 서비스 실행 계정의 호스트 프로세스와 root·`privileged_accounts` 가 띄운 컨테이너만. 서비스 전용 GPU 에서도 같다(`service_gpu` 위반) |
| 진짜 소켓 직접 사용(docker 그룹 = root), `-v /:/host` 로 root 획득 | 막지 못한다. L1 이 뻔한 길을 막고 **모든 거부를 launcher 와 함께 기록**한다. 실제로 GPU 를 쓰면 L3 가 끝낸다. 운영 권고: 사용자를 docker 그룹에서 빼고 `sudo docker`(loginuid 가 남는다) |
| 등록 토큰(공개)으로 가짜 보고 | 가짜 보고로 만든 위반은 집행기의 재검증(pid·시작 시각·부팅 ID·그 GPU 의 fd·loginuid/launcher)에서 걸러진다. 권고: 보고도 노드별 토큰·HMAC 인증으로 |
| 등록 토큰으로 가짜 ack·계획 읽기 | 거절된다(노드 토큰 HMAC 만). 가짜 ack 로 데몬·중계가 있는 척하는 길이 막힌다 |
| 위조 계획(LAN 가로채기) | 토큰을 모르면 서명을 못 만든다. 토큰은 HMAC 인증으로 평문 전송되지 않는다. 옛 에이전트의 `Bearer` 보고를 도청해 토큰을 얻는 길이 남으므로 강제 노드는 새 에이전트여야 한다 |
| 집행기를 끄는 수준(호스트 root) | 범위 밖. ack 공백으로 화면에 `강제 데몬 끊김` 이 뜬다 |

## 6. 구성과 데이터 흐름

### 구성 요소

| 요소 | 어디 | 권한 | 새로움 | 하는 일 |
|---|---|---|---|---|
| 예약 책 `ReservationBook` | 서버 `core/book.py` | — | 신규 | 살아 있는 예약을 GPU 별·사용자별로 들고 겹침·한도·현재·직전·다음을 답한다 |
| 판정·계획 `core/enforcement.py` | 서버 | — | 신규 | `actor()`, `judge()`, `build_plan()`, `plan_version()`, `sign_plan()`, `windows()`. 순수 함수 |
| 계획·ack 모델 `common/runboard_common/enforcement.py` | 공용 | — | 신규 | `Plan`, `Ack` pydantic 모델. 서버·집행기·중계가 같은 모델로 검증(보고 스키마와 같은 원칙) |
| 예약 API `api/reservations.py` | 서버 | 로그인 `user` 이상 | 신규 | 예약 CRUD·연장·반납·취소(묶음 포함) |
| 노드 API `api/enforcement.py` | 서버 | 노드 토큰 | 신규 | 계획 GET(ETag·서명), ack POST |
| 관리 API 확장 `api/admin.py` | 서버 | `admin` | 확장 | 노드 모드, GPU 정책, 점검·대리 예약, 회수, 면제, 기록, 사용자↔계정 연결 |
| 집행기 `runboard-agent enforcer` | 노드 `agent_gpu/runboard_agent/enforcer.py` | root | 신규 | 계획 폴링·검증·캐시, 장치 잠금, compute mode, 경고·종료, ack, 상태 파일 |
| 게이트 `gpugate.py` | 노드 (중계가 import) | root (중계 안) | 신규 | GPU 요청 파싱, 계획과 대조, 거부·축소 결정. 순수 함수 |
| 중계 upstream 조회 | 노드 `dockerproxy.py` | root | 확장 | 별도 연결로 `GET /containers/{id}/json`·`/images/{name}/json`·`/info` 를 보내 응답을 읽는 작은 HTTP 클라이언트(2초 타임아웃) |
| 에이전트 변경 | 노드 `enrich.py`, `collector/nvml.py`, `collector/fake.py`, `reporter.py` | `runboard` | 확장 | `/proc/<pid>/loginuid` → 보고 `login_uid`·`login_username`; 컨테이너 조회 응답 여부 `inspected` 와 중계 스탬프 검증 `launcher_verified`(노드 로컬 키); 보고 인증을 `RunBoard-HMAC` 으로 |
| 상태 명령 `runboard-agent status` | 노드 | 누구나 | 신규 | 상태 파일을 읽어 보여 준다 |
| 웹 `/reservations`, 관리 탭 `예약·강제` | `web/src/` | 로그인 | 신규·확장 | 타임라인·예약·내 예약, 모드·정책·면제·기록 |

### 흐름 1 — 예약 만들기

```
브라우저 ── POST /api/v1/reservations {gpu_uuids, start_ts|null, end_ts, note} ──▶ 서버
  current_account(Session 토큰) → require_user → account.id → users.account_id 로 등록 사용자(username) 찾기 (없으면 422)
  Engine.lock 안: 슬롯·길이·한도 검증(422) → GPU 정책·기능 꺼짐(409) → 겹침 검사(409) → repo.add_reservations(한 트랜잭션, 이벤트 포함)
                → book.add → 그 GPU 들의 노드 plan_dirty → 201
```

사용자·관리자의 요청으로 생기는 변경(생성·연장·취소·반납·회수·정책)은 **DB 먼저, 메모리 나중**이다. 예약은 사람에게 한 약속이라 재시작으로 사라지면 안 되기 때문이다. DB 쓰기가 실패하면 500 이고 메모리는 바뀌지 않는다. tick 이 만드는 자동 전이(`done`·`no_show`·`gpu_missing`·자동 연장)는 텔레메트리와 같이 메모리에서 바꾸고 `take_dirty` 로 쓴다(실패하면 다음 tick).

### 흐름 2 — 계획 폴링과 적용

```
집행기(5초) ── GET /api/v1/nodes/{key}/enforcement  (Authorization: RunBoard-HMAC <node> <ts> <nonce> <hex>, If-None-Match: "<version>") ──▶ 서버
  서버: key 로 NodeState → verify_hmac_request(auth, node.info.name, node.info.node_id, method, path, 본문, 헤더) == "node" (등록 토큰·Bearer 는 403, 서명·ts·nonce 오류는 401 + X-Server-Time)
        → 계획(노드별 캐시, version = generated_ts 를 뺀 본문의 SHA-256 앞 16자)
        → 304 (같다) | 200 JSON + ETag. 둘 다 X-Runboard-Signature(nonce [+ 본문] 서명) 와 X-Server-Time 헤더
집행기: 서명 검증(실패 → 버리고 사건 plan_rejected) → 마지막 통신 시각 갱신(메모리는 단조 시계, 파일에는 벽시계 fetched_wall_ts 와 boot_id)
        → server_offset = X-Server-Time - 수신 시각
        → /var/lib/runboard/plan.json 에 {plan, fetched_wall_ts, boot_id, server_offset} 를 원자적으로(임시 파일 → rename, 0600) 저장
        → 장치 잠금 계산·적용 → compute mode → 조치 실행 → /var/lib/runboard/applied touch → 상태 파일 갱신
        → POST …/enforcement/ack {version, applied_ts, daemon_version, relay, device_lock, modprobe, clock_skew_s, gpus[], results[], events[]}
중계(root): 요청마다 plan.json 의 mtime 을 보고 바뀌었으면 다시 읽는다 (네트워크를 쓰지 않는다)
```

TTL 의 기준은 **노드가 마지막으로 서버와 통한 시각**(200 과 304 모두)이다. 집행기 안에서는 단조 시계로 재고, 파일에는 벽시계 값과 부팅 ID 를 적어 재부팅 뒤 캐시를 읽을 때는 벽시계 차이로 나이를 본다(부팅 ID 가 다르면 단조 시계 값은 쓸 수 없다). 계획의 `generated_ts` 는 표시용이고 버전 해시에서 뺀다. 그래서 조용한 노드가 304 만 받아도 fail-open 되지 않고, 서버가 재시작해도 같은 내용이면 같은 버전이다.

### 흐름 3 — 위반에서 종료까지 (enforce)

```
t+0    에이전트 보고 → Engine.ingest → apply_report → _judge_node: 세션 s 위반 no_reservation (since = t), 조치 warn 발행, 노드 plan_dirty
t+5    집행기 폴링 → warn 전달 (tty) → ack {warned}
t+600  tick: now ≥ 마감 → 조치 kill 발행 (pid, pgid, group_pids, proc_start_ts, boot_id, container_id, launcher, account, login_uid, exec_uid, gpu_minor, expires_ts = +300)
t+605  집행기: 재검증 (가)~(라) → SIGTERM → ack {killed} ; 60초 뒤 살아 있으면 SIGKILL → ack
t+606  다음 보고에 세션이 없다 → 세션 ended, 위반 해소, 사건 resolved
```

조치는 `expires_ts`(발행 + `action_ttl_s` 300초) 가 지나면 노드가 버리고 서버가 위반이 남아 있으면 다시 낸다. 서버가 죽은 동안 오래된 조치가 실행되는 일이 없다. 집행기는 실행한 조치 ID 를 `/var/lib/runboard/actions-done`(최근 1000개) 에 적어 재시작 뒤에도 같은 조치를 두 번 실행하지 않는다.

### 흐름 4 — 중계 게이트 (`POST /containers/create`, `/containers/{id}/start|restart`, `/containers/{id}/exec`)

```
요청 → 기존 stamp(launcher 라벨) → 계획 읽기 (없음·마지막 통신(fetched_wall_ts) 뒤 ttl 초과·모드 off → 통과, 라벨 runboard.gate=off)
     → 위험 옵션 검사(Privileged, CapAdd SYS_ADMIN/MKNOD/ALL, DeviceCgroupRules, /dev·/sys·/·/run·/var/lib/docker 바인드,
       Devices 의 /dev/nvidia*·/dev/nvidia-caps·/dev/dri 와 major 195 장치) → launcher 가 privileged_accounts 가 아니면 403
     → GPU 요청 집합 뽑기: DeviceRequests(Count -1 = 전부, Count N = N장, DeviceIDs 번호·UUID·MIG UUID, Driver cdi 의 nvidia.com/gpu=…),
       Env NVIDIA_VISIBLE_DEVICES, Runtime == nvidia 또는 기본 런타임 nvidia → 이미지 Config.Env (upstream GET /images/{name}/json)
       번호·minor·MIG UUID 는 계획의 gpus[].index·minor·mig_uuids 로 물리 UUID 에 맞춘다
     → 요청 없음: Env 에 NVIDIA_VISIBLE_DEVICES=void 추가(기본 런타임이 nvidia 인 노드의 구멍) → 통과
     → 해석 불가(모르는 표기, 조회 실패·타임아웃, 게이트 예외) 이고 본문에 GPU 관련 필드가 있으면 → 403 (안전측). 없으면 void 주입 후 통과
     → mine = 계획에서 launcher 가 지금 쥔 GPU UUID 집합 (service 정책 GPU 는 계획의 service_accounts(노드 전체 목록)에 든 계정만)
     → 전부 요청: mine 으로 축소(relay_shrink_all). N장 요청: mine 의 앞 N장. mine 이 모자라면 403. 명시 요청이 mine 밖이면 403
     → monitor 모드: 결정만 하고 적용하지 않는다. 거부·축소였으면 사건 relay_would_deny / relay_would_shrink
     → 통과: DeviceRequests 를 UUID 로 다시 쓰고 Env NVIDIA_VISIBLE_DEVICES 를 같은 UUID 목록으로 덮어씀, 라벨 runboard.gate=ok|shrunk, runboard.reservation=<id>
     → start/restart: upstream GET /containers/{id}/json 으로 HostConfig·Config.Env·Labels 를 읽어 같은 판단 (축소는 못 하므로 통과·거부만)
     → exec: 컨테이너에 GPU 가 있고(inspect) 접속자 loginuid ≠ 라벨 launcher 이고 privileged_accounts 가 아니면 403
```

게이트 자체의 코드 예외는 '해석 불가' 와 같은 규칙을 따른다: GPU 관련 필드가 보이면 거부, 아니면 통과하고 `강제 검사 실패` 로그. 중계를 더 자주 죽이지 않는 것과 우회를 열지 않는 것 사이의 자리다.

### 흐름 5 — 장치 잠금 (집행기, 1초 루프)

```
시작 직후 계획도 캐시도 없다 → 60초 동안 장치를 건드리지 않고 기다린다(그 사이 폴링 성공이면 즉시 적용)
그 뒤에도 계획이 없거나, 마지막 통신 뒤 plan_ttl_s(6h) 가 지남(재부팅 뒤에는 벽시계 fetched_wall_ts 기준) → 연락 끊김: 관리 GPU·nvidiactl 0666 + ACL 비움 + compute mode DEFAULT, 사건 fail_open
노드 모드 off|monitor → 같다 (잠금 없음. 모듈 매개변수가 0660 으로 만들어 둔 파일도 0666 으로 되돌린다)
warn|enforce: GPU 마다 (uuid → 계획의 minor → /dev/nvidia<minor>)
  정책 reservable: 지금 창의 허용 계정 ∪ 노드의 서비스 계정 ∪ 보호 계정 → 원하는 ACL. 창이 없으면 서비스·보호 계정만 (= 잠금). 다르면 setfacl 로 맞춤
  정책 service|unmanaged, MIG 켜짐: 0666, ACL 없음 (잠금 없음. L3 만)
  /dev/nvidiactl, /dev/nvidia-modeset: 0660 root:runboard-gpu + 계획 accounts 의 모든 등록 사용자 계정 ∪ 노드의 서비스 계정 ∪ 보호 계정의 ACL
      (예약이 없어도 등록 사용자는 NVML·CUDA 를 초기화할 수 있고 잠긴 GPU 만 열거에서 빠진다. 등록되지 않은 계정은 nvidiactl 도 막힌다)
  /dev/nvidia-uvm*: 0666 (매개변수가 적용되지 않는다. M0)
  compute_mode_lock 이고 지원 GPU: 창 없음 → PROHIBITED, 창 시작 시각부터 → DEFAULT (미리 풀지 않는다)
루프마다(바꿀 것이 없어도) /var/lib/runboard/applied 를 touch 한다 (해제 타이머의 생존 표식)
창 경계 직전에는 다음 경계 시각에 맞춰 한 번 더 깬다 (예약 시작 1초 안에 열림)
```

장치 파일 기본을 `0660 root:runboard-gpu` 로 두는 모듈 매개변수(`/etc/modprobe.d/runboard-nvidia.conf`)는 `start-agent.sh --device-lock` 이 `warn` 전환 직전에 설치하고 재부팅 뒤 유효하다. 그룹 `runboard-gpu` 에는 시스템 계정(`runboard`·`gdm`·`nvidia-persistenced`·서비스 계정)만 넣고, 사람 계정은 그룹이 아니라 named-user ACL 로 허용한다(즉시 반영, 재로그인 불필요). 매개변수 없이 ACL 만 걸면 드라이버·`nvidia-modprobe` 가 mode 를 0666 으로 되돌릴 수 있어 집행기의 1초 재적용만 남는다(M0). ACL 자체는 chmod 로 지워지지 않는다(mask 만 바뀐다).

### 시간 상수

| 값 | 기본 | 뜻 |
|---|---|---|
| 보고 주기 | 1초(활성)/30초(유휴) | 기존 |
| tick | 10초 | 기존. 위반 승격·예약 종료·계획 갱신 |
| 폴링 | 5초 | 집행기. 노드 20대면 초당 4요청, 304 는 본문 없음 |
| 계획 지평 | 24시간 | 계획에 싣는 예약 창 범위(TTL 보다 길어야 한다) |
| 계획 TTL | 6시간 | 마지막 통신(메모리는 단조 시계, 파일은 `fetched_wall_ts`) 뒤 이만큼 지나면 노드가 잠금을 푼다 (fail-open) |
| 조치 TTL | 5분 | 발행 뒤 이만큼 지난 조치는 노드가 버린다. 서버가 다시 낸다 |
| 데몬 끊김 | 15초(3×폴링) | ack 가 이만큼 없으면 화면 `강제 데몬 끊김` |
| 해제 타이머 | 10분 | `/var/lib/runboard/applied` 가 없거나 이만큼 오래되면(집행기 죽음·crash loop·멈춤) 타이머가 집행기를 멈추고 잠금을 푼다 |

## 7. 예약 모델과 정책

### 단위·슬롯·한도

| 항목 | 규칙 | 오류 |
|---|---|---|
| 단위 | 예약 한 행 = `gpu_uuid` 한 장 × `[start_ts, end_ts)`. 노드가 아니라 GPU 가 키다(노드 식별자가 바뀌거나 재등록돼도 예약이 따라간다). `node_key`·`gpu_index` 는 표시용 스냅샷이고 tick 이 최신으로 고친다 | — |
| 묶음 | 한 요청의 `gpu_uuids`(1~16) → 같은 시간의 행 여러 개, 같은 `group_id`. 생성·연장·단축·취소·반납은 묶음 단위로도 할 수 있고 하나라도 거절되면 전부 실패 | 409/422 전체 실패 |
| 슬롯 | `slot_minutes`(30). `start_ts`·`end_ts` 는 `slot_minutes×60` 의 배수(epoch 기준이라 KST 의 정시·30분과 맞다). 예외는 지금 바로 예약의 시작과 반납의 끝 | 422 `시작·끝은 30분 단위다` |
| 지금 바로 | `start_ts: null` → 서버가 `start_ts = now`(서버 시각). `allow_walkup: false` 면 다음 슬롯부터 | — |
| 길이 | `min_minutes`(30) ≤ 길이 ≤ `max_duration_h`(72) | 422 `한 번에 30분 이상 72시간까지 예약한다` |
| 선예약 | `start_ts ≤ now + max_advance_days(14)` | 422 `14일 뒤까지만 예약할 수 있다` |
| 동시 GPU | 새 구간의 모든 경계 시각에서 그 사용자의 살아 있는 예약 GPU 수 ≤ `max_concurrent_gpus_per_user`(4) | 422 `동시에 GPU 4장까지 예약한다 (14:00 에 5장)` |
| 살아 있는 예약 수 | ≤ `max_live_per_user`(8) | 422 |
| 겹침 | 같은 `gpu_uuid` 의 살아 있는 예약과 `start < other.end and end > other.start` 면 거절. 엔진 락 안의 메모리 검사가 권위 | 409 `GPU 2 는 11. 4. (화) 14:00~16:00 에 김민수 의 예약이 있다` |
| 대상 | GPU 정책 `service`·`unmanaged` 는 예약 불가. 노드 모드 `off` 는 예약은 되지만 칩에 `(강제 없음)` | 409 `이 GPU 는 예약 대상이 아니다 (공용 서비스 전용)` |
| 예약자 | 로그인 계정에 연결된 등록 사용자. 관리자는 `username` 을 적어 대리 예약, `kind: maintenance` 로 점검 예약(한도 무시, 겹침은 검사하되 `revoke_overlapping` 으로 회수 가능) | 422 `로그인 계정에 연결된 사용자가 없다. 관리자에게 연결을 요청한다` |
| 메모 | `note` 200자 이하(공지와 같은 `check_chars`) | 422 |
| 기능 꺼짐 | `reservations.enabled: false` 면 쓰기 전부 409 | 409 `예약 기능이 꺼져 있다 (runboard.yaml reservations.enabled)` |

### 상태

저장하는 `status` 는 살아 있음 `booked` 하나와 끝난 상태 `done`·`released`·`cancelled`·`revoked`·`no_show` 다. 화면의 `예정`·`사용 중` 은 `booked` 를 `now` 로 나눈 **단계**(`phase`: `scheduled`·`active`·`ended`)이고 조회 때 계산한다(공지의 `shown(now)` 패턴). 그래서 시작 전이는 tick 지연이 없다.

| 전이 | 누가 | 조건 | 결과 |
|---|---|---|---|
| → `booked` | 이용자·관리자 | 검증·겹침 통과, DB 쓰기 성공 | 사건 `created` |
| `booked`(예정) → `cancelled` | 예약자·관리자 | `now < start_ts` | 사건 `cancelled` |
| `booked`(사용 중) → `released` | 예약자·관리자 | `start_ts ≤ now` | `end_ts = now`, GPU 즉시 잠금. 확인 창 `실행 중인 작업 N개가 10분 뒤 종료됩니다` |
| `booked` → `booked` (연장·단축) | 예약자·관리자 | 새 `end_ts` 가 슬롯 경계, 겹침 없음, 길이 한도 안, 단축은 `now` 이후. 묶음은 전부 성공해야 한다 | 사건 `extended`/`shortened` |
| `booked` → `done` | tick | `end_ts ≤ now` | 사건 없음 |
| `booked` → `no_show` | tick | `no_show_release_min` 이 설정돼 있고 시작 뒤 그동안 예약자 세션이 없었다(`first_used_ts` 비어 있음). 그 GPU 에 `unverified`·`unknown` 세션이 있으면 보류(별칭 누락일 수 있다) | `end_ts = now`, 사건 `no_show`. 기본 꺼짐 |
| `booked` → `revoked` | 관리자 | 사유 필수(자유 문장은 사건 detail 에) | `end_reason = admin`, 사건 `revoked`. 그 뒤 남은 프로세스는 `no_reservation` |
| `booked` → `revoked(maintenance)` | 관리자의 점검 예약 | `revoke_overlapping` | 겹친 예약. 사건 detail 에 점검 예약 ID |
| `booked` → `revoked(user_deleted)` | 사용자 삭제 | — | 살아 있는 예약 전부. 허용 계정을 더 풀 수 없기 때문 |
| `booked` → `revoked(gpu_missing)` | tick | 그 UUID 가 어느 노드의 보고에도 24시간 넘게 없다 | 예정 예약만. 사용 중이던 것은 `done` |
| `booked` → `revoked(node_removed)` | 노드 삭제 | `Engine.delete_node`. **다른 노드가 보고 중인 UUID 는 건드리지 않는다**(식별자 변경 절차에서 옛 카드를 지울 때 새 노드의 예약이 사라지지 않게). 어느 노드도 보고하지 않는 UUID 만 | 그 GPU 의 예약 |
| `booked` → `revoked(policy)` | GPU 정책을 `service`·`unmanaged` 로 바꿈 | 관리 화면이 살아 있는 예약 수를 확인받는다(`revoke_live`) | — |

### 특수 상황

| 상황 | 처리 |
|---|---|
| 이어지는 두 예약(A 14:00~16:00, B 16:00~18:00) | 15:50 에 A 에게 종료 예고. 16:00 에 노드가 B 의 계정으로 열린다. A 의 프로세스는 `other_holder` 로 16:05 종료. B 의 컨테이너는 16:00 부터 만들 수 있다 |
| 예약자가 쓰는 중 다른 사람 프로세스가 같이 돈다 | 그 프로세스만 위반 → 경고 → 종료. 예약자 프로세스는 그대로 |
| 예약 끝났는데 다음 예약 없음 | `overrun` 10분 유예 뒤 종료. 10분 전 예고가 가므로 그 사이 연장하면 정상. `auto_extend_when_free` 를 켜면 슬롯 단위 자동 연장(다음 예약이 생기면 그 시작에서 멈춘다) |
| 멀티 GPU(DDP) 작업이 일부만 예약 | L2 로 시작부터 실패(명확). 컨테이너는 `--gpus all` 이 예약 GPU 로 줄어 장치 수가 다르면 바로 실패. 호스트는 잠긴 GPU 가 열거에서 빠져 번호가 0 부터 다시 매겨지므로 `CUDA_VISIBLE_DEVICES` 는 번호가 아니라 `GPU-<uuid>` 로 적으라고 안내한다(M0) |
| 공용 서비스가 상주하는 GPU | 정책 `service`: 예약 불가·잠금 없음·검증된 서비스 외 위반(`service_gpu`). 정책 `reservable`: 예약 가능, 검증된 서비스 작업 면제, 타임라인에 `서비스 상주 N GB`. 서비스에 실행 계정(`match_exec_account`)이 없으면 호스트 서비스는 ACL 을 유지할 계정을 모르므로 관리 화면이 실행 계정 등록 또는 `service` 정책을 권고한다 |
| 데스크톱 표시용 GPU, GeForce 실험 PC | 정책 `unmanaged`. 예약·잠금·판정 없음. 그래픽(G) 프로세스는 어디서든 기본 경고만 |
| MIG 가 켜진 GPU | 예약은 물리 GPU 단위. L2 는 건너뛴다(`/dev/nvidia-caps/*` 미지원). 게이트는 MIG 인스턴스 UUID 요청을 부모 GPU 로 해석한다. 화면 `MIG: 장치 잠금 없음` |
| 중계 설치 전 컨테이너, 중계 없는 런타임 | `unverified`. `monitor` 에서 미리 보이고 관리 화면 `중계 이전 컨테이너` 목록에 오른다. 소유자가 다시 만들거나 관리자가 만료 시각을 둔 **면제**를 준다 |
| 노드 식별자 변경·재등록 | 예약은 UUID 로 따라간다. `node_key` 는 tick 이 고친다. 노드 모드는 새 key 에 다시 설정해야 하며, 같은 호스트명의 옛 key 가 `warn`·`enforce` 였으면 관리 화면과 로그가 `이전 모드 enforce 였던 호스트가 off 로 나타났다` 고 경고한다(`node_policies` 행은 노드 삭제 때 지우지 않는다) |
| 서버 재시작 | `booked` 를 DB 에서 복원. 위반 `since` 는 복원 시각부터(유예가 길어진다) |
| 같은 슬롯 동시 예약 | 엔진 락이 직렬화. 늦은 쪽 409 |
| 시계 | 예약 시각은 서버 epoch. 노드는 `X-Server-Time` 으로 잰 오프셋으로 보정. 브라우저는 자기 시간대로 표시하되 `generated_ts` 와 `Date.now()` 가 2분 넘게 다르면 `브라우저 시계가 서버와 N분 다르다` |

### 정책 기본값의 자리

- **새 사용은 예약을 지키는 쪽**: 예약 없는 GPU 는 잠긴다. 막힌 사람은 1분 안에 예약하고 다시 시작할 수 있어 피해가 복구된다.
- **종료는 사람을 지키는 쪽**: 경고 → 유예 → 종료. 유예는 `other_holder`·`maintenance` 5분(다른 사람이 기다린다), `no_reservation`·`overrun`·`service_gpu` 10분, `unverified` 15분(등록 정보로 풀 시간). 호스트 root·그래픽·레거시·검증된 서비스·관리자 면제는 경고만 또는 면제. 컨테이너도 GPU 프로세스만 먼저 끝내고 컨테이너는 반복 위반 때만 멈춘다.
- **엄격함은 사용자의 요구대로**: 끝난 예약은 연장하지 않으면 종료된다(자동 연장 기본 끔). 노쇼 자동 해제는 기본 끔(긴 예약의 준비 시간을 침범하지 않게).
- **단계 도입**: 노드마다 `off → monitor(2주) → warn → enforce`. 각 단계의 통과 조건은 16장에 있다.

## 8. 신원

신원은 둘이다. **웹 신원**(누가 예약했나)은 로그인 계정이고, **강제 신원**(누가 GPU 를 쓰나)은 커널·중계가 보증하는 Linux 쪽 사실이다. 둘은 등록 사용자(`users`)를 가운데 두고 이어진다.

```
로그인 계정 (accounts.id) ──users.account_id──▶ 등록 사용자 (users.username, aliases) ◀──canonical()── Linux 계정 (uid·loginuid·launcher)
```

### 웹 신원: 로그인 계정 → 등록 사용자

| 항목 | 설계 |
|---|---|
| 요청의 신원 | `current_account`(`api/accounts.py`). 예약 라우터 전체에 `require_user`(대기자 `pending` 은 403). 관리 조작은 `require_admin`. 웹은 `Gate` 가 로그인·승인을 먼저 확인하므로 화면에는 `user`·`admin` 만 들어온다 |
| 계정 ↔ 등록 사용자 | `users.account_id`(nullable, 유일, FK `accounts.id ON DELETE SET NULL`). 관리 화면 사용자 탭에서 관리자가 연결한다(드롭다운: 계정 목록). 한 계정에 사용자 하나, 사용자 하나에 계정 하나 |
| 예약자 결정 | 요청 계정의 `id` 로 `users.account_id` 를 찾는다. 없으면 422 `로그인 계정에 연결된 사용자가 없다`. 관리자는 본문 `username` 으로 대리 예약 |
| 내 예약 | 서버가 계정으로 판단한다(`GET /api/v1/reservations?mine=1`). 취소·연장·반납은 예약의 `username` 이 내 사용자이거나 관리자일 때만(403) |
| 감사 | 모든 변경에 `actor_login`(`accounts.login_id`), `actor_username`, `request.client.host`, `User-Agent` 를 남긴다 |
| 계정 삭제 | `users.account_id` 가 NULL 이 된다(SET NULL). 예약은 `username` 으로 남아 유효하다(강제는 Linux 계정 기준). 다시 연결하면 이어 쓴다 |
| 사용자 삭제 | 살아 있는 예약 `revoked(user_deleted)`. 지난 행의 `username` 문자열은 남는다(`workloads.owner` 와 같다) |

로그인이 없던 설계안들의 "내 이름 선택 + PIN" 은 쓰지 않는다. 계정 체계가 들어왔으므로 웹 신원은 세션 토큰이다.

### 강제 신원: 세션 → 행위자(actor)

`core/enforcement.actor(session, workload, resolver, registry)`:

| 대상 | 근거 | 결과 | 믿는 이유 |
|---|---|---|---|
| 컨테이너 프로세스 | `workload.launcher`(컨테이너 라벨 `runboard.launcher`) **이고** `workload.launcher_verified`(에이전트가 중계 스탬프 `runboard.stamp` 를 노드 로컬 스탬프 키 `/etc/runboard/stamp.key`(현재·이전 키)로 검증한 결과) → `resolver.canonical()` | `user:<username>`, 등록되지 않으면 `unknown` | 중계가 `SO_PEERCRED` 로 적고 사용자가 적은 값을 덮어쓴다(`dockerproxy.stamp`). 스탬프가 없거나 맞지 않으면 라벨을 믿지 않는다(중계 없이 만든 컨테이너에 라벨만 적은 경우) |
| 컨테이너인데 Docker 가 응답하지 않아 라벨을 못 읽었다(`ContainerInfo.inspected == false`: 불통·시간 초과. '그런 컨테이너 없음' 은 응답이므로 `inspected == true`) | — | `pending` (판정 보류. 처음 본 뒤 `unverified_grace_min` 이 지나도 그대로면 `unverified`) | 노드의 Docker 가 느리거나 불통이면 라벨이 늦게 온다. 그때 종료 대상이 되면 예약자 본인 컨테이너를 죽인다. cgroup 이름만 컨테이너처럼 꾸민 프로세스는 Docker 가 '없음' 이라 답하므로 보류되지 않는다 |
| 컨테이너인데 launcher 라벨이 없거나 스탬프 검증 실패 | — | `unverified` | 중계 설치 전 컨테이너, 중계 없는 노드, 다른 런타임, 라벨 위조. 안의 uid 는 이미지가 정하는 값이라 호스트 계정과 무관 |
| 호스트 프로세스 | `session.login_username`(`/proc/<pid>/loginuid`; `4294967295` 면 없음) → 없으면 `exec_username` → `canonical()` | `user:<username>` / 등록되지 않으면 `unknown` | uid·loginuid 는 커널 값. `sudo`·`su` 를 거쳐도 로그인 계정이 남는다(중계와 같은 규칙) |
| 호스트 프로세스, loginuid 없음, uid 0 | — | `root` | 로그인 세션 없이 뜬 시스템 프로세스. 기본 경고만(`root_processes: warn`) |
| 공용 서비스 | `workload.type == shared_service` **이고** 다음 중 하나: (1) 호스트 프로세스의 계정(loginuid, 없으면 uid)이 그 서비스의 `match_exec_account`, (2) 컨테이너의 검증된 launcher 가 `root`(로그인 세션 없이 systemd 가 띄운 것) 또는 `privileged_accounts` | `service` | 컨테이너명·이미지 패턴은 사용자가 흉내 낼 수 있어 **강제 면제의 근거로 쓰지 않는다**. GPU 정책 `service` 도 면제 근거가 아니다(그 GPU 의 비서비스 사용은 `service_gpu` 위반). 표시(`core/owner.py`)는 그대로 |
| `ignored_procs` 항목(`owner.ignore_commands` 에 걸려 세션을 만들지 않은 프로세스) | 보고의 `login_username`·`exec_uid`·컨테이너 정보 | 위와 같은 규칙으로 판정한다 | 명령줄 이름은 사용자가 정한다. 보호는 집행기가 `/proc/<pid>/exe` 경로로 한다 |
| `runboard.owner` 라벨, 컨테이너 이름 `<user>_…` 규칙 | **쓰지 않는다** | — | 아무나 적을 수 있다. 표시 소유자에는 그대로 쓴다 |

- 허용 계정 = 예약자의 `username` + `aliases`(대소문자 무시, `Registry.name_owner` 와 같은 규칙). 서버가 계획의 `accounts` 에 `{"taehoon": ["taehoon", "th"]}` 로 **모든 등록 사용자**를 풀어 보내고(nvidiactl ACL 과 게이트가 쓴다), 노드는 `getpwnam` 으로 uid 만 바꾼다(판정 아님). 없는 계정은 한 번만 로그에 남기고 건너뛴다. 숫자만인 별칭(컨테이너 에이전트 노드용)은 uid 로 그대로 쓴다.
- 서비스 계정(`service_accounts`)은 **등록된 모든 공용 서비스**의 `match_exec_account` 중 그 노드에서 `getpwnam` 되는 계정이다(작업이 보이는지와 무관하다. 서비스가 재시작·재부팅으로 잠시 사라져도 장치를 열 수 있어야 한다). 실행 계정이 없는 서비스는 계획에 넣을 계정이 없으므로 관리 화면이 실행 계정 등록 또는 `service` 정책을 권고한다.
- 별칭이 바뀌면 `set_registry` 가 모든 노드의 계획을 다시 만든다(`plan_dirty`). 열린 작업은 다음 보고에서 재판정되므로 위반도 같이 풀린다.
- 표시 소유자와 강제 신원이 다를 수 있다. 예: `--label runboard.owner=taehoon` 을 적은 중계 없는 컨테이너는 화면 소유자 `taehoon`, 강제 신원 `unverified`. 작업 줄 툴팁에 `강제 신원: 중계 라벨 없음 (컨테이너를 다시 만들거나 관리자 면제)` 을 보인다.
- 에이전트 변경: `enrich.py` 가 `/proc/<pid>/loginuid` 를 읽어 `ProcessReport.login_uid`·`login_username`(선택 필드, 옛 에이전트는 None) 을 채운다. `ContainerInfo` 에 `inspected`(Docker 가 응답했는지. '없음' 응답도 참)와 `launcher_verified`(라벨 `runboard.stamp` 가 `HMAC-SHA256(스탬프 키, launcher + runboard.nonce)` 와 같은지. 키는 `/etc/runboard/stamp.key`, 현재·이전 키 둘 다로 검증)를 더한다. `Session` 에 `login_uid`·`login_username` 을, `Workload` 에 `launcher`·`launcher_verified` 를 더한다. 컨테이너 안 프로세스의 loginuid 는 '없음' 이라 컨테이너에는 launcher 만 쓴다. `owner.ignore_commands` 처리는 서버 몫이라 에이전트는 바뀌지 않는다.

## 9. 데이터 모델

시각은 기존대로 epoch 초(`Float`), ID 는 작업·세션처럼 uuid4 hex `String(32)`. 새 표는 `Base.metadata.create_all` 이 만들고 기존 표의 새 열은 `Repository._ADDED_COLUMNS` 로 더한다(전부 NULL 허용이라 `ADD COLUMN` 만으로 된다. Alembic 없음, README_DEV 5장). 모델은 `server/runboard_server/db/models.py`.

### 새 표

`reservations` — 예약 한 행 = GPU 한 장 × 시간 구간.

| 열 | 형식 | 뜻 |
|---|---|---|
| `id` | `String(32)` PK | uuid4 hex |
| `group_id` | `String(32)`, 인덱스 | 한 요청으로 만든 묶음. 단일 예약은 자기 `id` |
| `gpu_uuid` | `String(80)` | 예약 단위. 외래 키 아님(`gpus` 행이 지워져도 이력 유지) |
| `node_key` | `String(64)` | 표시용. tick 이 최신 노드로 고친다 |
| `gpu_index` | `Integer` | 만들 때의 번호 스냅샷(표시용) |
| `kind` | `String(16)` | `user` / `maintenance` |
| `username` | `String(64)`, nullable | 예약자. 점검은 NULL. 외래 키 아님 |
| `account_id` | `Integer`, nullable, FK `accounts.id ON DELETE SET NULL` | 만든 로그인 계정(감사용) |
| `start_ts`, `end_ts` | `Float` | `[start, end)`. 지금 바로 예약의 `start_ts` 와 반납의 `end_ts` 는 슬롯 경계가 아닐 수 있다 |
| `status` | `String(16)` | `booked` / `done` / `released` / `cancelled` / `revoked` / `no_show` |
| `end_reason` | `String(32)`, nullable | `revoked` 의 사유: `admin`, `maintenance`, `user_deleted`, `gpu_missing`, `node_removed`, `policy` |
| `note` | `Clipped(200)`, nullable | 메모(화면에 보인다) |
| `first_used_ts` | `Float`, nullable | 예약자 세션을 처음 본 시각(노쇼 판정) |
| `created_ts` | `Float` | |
| `created_ip` | `String(64)`, nullable | |

인덱스: `ix_reservations_gpu_start (gpu_uuid, start_ts)`, `ix_reservations_user_start (username, start_ts)`, `ix_reservations_status_end (status, end_ts)`, `ix_reservations_group (group_id)`. 겹침은 엔진 락 안의 메모리 검사가 권위다(서버 프로세스 하나). PostgreSQL `EXCLUDE USING gist` 제약은 `btree_gist` 확장 권한이 있을 때만 `_migrate` 가 덤으로 건다(없으면 경고 한 줄, 17장).

`reservation_events` — 예약 변경 감사 로그.

| 열 | 형식 | 뜻 |
|---|---|---|
| `id` | `Integer` PK autoincrement | |
| `reservation_id` | `String(32)`, 인덱스 | 외래 키 아님(보존 정리로 예약이 지워져도 남긴다) |
| `ts` | `Float` | |
| `kind` | `String(32)` | `created`, `cancelled`, `released`, `extended`, `shortened`, `auto_extended`, `revoked`, `no_show`, `first_used` |
| `actor_login` | `String(32)`, nullable | `accounts.login_id`. 서버 자동 전이는 NULL |
| `actor_username` | `String(64)`, nullable | 행위자의 등록 사용자 |
| `ip` | `String(64)`, nullable | |
| `user_agent` | `Clipped(200)`, nullable | |
| `detail` | `JSON`, nullable | 바뀐 값, 자유 문장 사유, 점검 예약 ID |

`enforcement_events` — 서버 판정, 정책 변경, 노드 ack.

| 열 | 형식 | 뜻 |
|---|---|---|
| `id` | `Integer` PK | |
| `ts` | `Float` | 노드가 적은 시각(서버 시각으로 보정) 또는 서버 시각 |
| `received_ts` | `Float` | |
| `node_key` | `String(64)`, 인덱스 | |
| `gpu_uuid` | `String(80)`, nullable | |
| `kind` | `String(32)` | 서버: `violation`, `resolved`, `mode_changed`, `gpu_policy_changed`, `exempted`, `action_expired`. 노드: `warned`, `killed`, `kill_skipped`, `group_killed`, `container_stopped`, `relay_denied`, `relay_shrunk`, `relay_would_deny`, `relay_would_shrink`, `locked`, `opened`, `fail_open`, `unlocked`, `plan_rejected`, `compute_mode_unsupported`, `acl_error`, `modprobe_pending` |
| `reason` | `String(32)`, nullable | 위반 종류(`ViolationKind`): `other_holder`·`no_reservation`·`overrun`·`unverified`·`service_gpu`·`maintenance` |
| `session_id`, `workload_id`, `reservation_id` | `String(32)`, nullable | 있으면 |
| `pid` | `Integer`, nullable | |
| `account` | `String(64)`, nullable | 대상 계정(launcher 또는 uid 이름). 정책 변경은 관리자 `login_id` |
| `detail` | `Clipped(300)`, nullable | 메시지·오류·어느 재검증 항목이 어긋났는지 |

인덱스: `ix_enforcement_node_ts (node_key, ts)`, `ix_enforcement_ts (ts)`.

`node_policies` — 노드 모드.

| 열 | 형식 | 뜻 |
|---|---|---|
| `node_key` | `String(64)` PK | 행이 없으면 `off`. 노드를 지워도 행은 남긴다(같은 호스트명의 새 노드가 `off` 로 나타나면 경고하는 근거) |
| `hostname` | `String(64)` | 설정 당시 호스트명(경고용) |
| `mode` | `String(16)` | `off` / `monitor` / `warn` / `enforce` |
| `mode_since` | `Float`, nullable | `off`·`monitor` → `warn`·`enforce` 로 처음 올라간 시각. `warn`↔`enforce` 에는 유지, 내려가면 NULL. 레거시 판정에 쓴다 |
| `note` | `Clipped(200)`, nullable | |
| `updated_ts` | `Float` | |
| `updated_by` | `String(32)`, nullable | 관리자 `login_id` |

`gpu_policies` — GPU 정책.

| 열 | 형식 | 뜻 |
|---|---|---|
| `gpu_uuid` | `String(80)` PK | 행이 없으면 `reservable` |
| `mode` | `String(16)` | `reservable` / `service` / `unmanaged` |
| `note` | `Clipped(200)`, nullable | 예: `Ollama 전용` |
| `updated_ts` | `Float` | |
| `updated_by` | `String(32)`, nullable | |

`enforcement_exemptions` — 관리자가 작업 하나를 잠시 면제.

| 열 | 형식 | 뜻 |
|---|---|---|
| `id` | `Integer` PK | |
| `workload_id` | `String(32)`, 인덱스 | 면제할 작업(서버의 작업 ID). 외래 키 아님 |
| `node_key` | `String(64)` | |
| `container_id` | `String(64)`, nullable | 노드가 재검증에 쓸 값 |
| `expires_ts` | `Float` | 만료 시각(필수. 영구 면제는 없다. 지금 뒤 30일 안) |
| `reason` | `Clipped(200)` | |
| `created_ts` | `Float` | |
| `created_by` | `String(32)` | 관리자 `login_id` |

노드 모드·GPU 정책을 `nodes`·`gpus` 의 열이 아니라 별도 표에 두는 이유: `Repository.upsert_node` 가 30초마다(또는 노드 정보가 바뀔 때) 노드·GPU 행을 통째로 다시 쓰는 경로를 건드리지 않고, 등록 정보처럼 "바뀌면 전부 다시 읽어 엔진에 넣는" 패턴을 그대로 쓰기 위해서다.

### 기존 표의 새 열 (`_ADDED_COLUMNS`)

| 표.열 | DDL | 뜻 |
|---|---|---|
| `users.account_id` | `INTEGER REFERENCES accounts(id) ON DELETE SET NULL` | 연결된 로그인 계정. 유일 인덱스 `uq_users_account (account_id) WHERE account_id IS NOT NULL` 은 `_migrate` 의 인덱스 단계에서 만든다 |
| `workloads.launcher` | `VARCHAR(64)` | 컨테이너의 `runboard.launcher` 라벨 값. 강제 신원 |
| `workloads.launcher_verified` | `BOOLEAN` | 중계 스탬프를 에이전트가 검증했는지. NULL·false 면 라벨을 믿지 않는다 |
| `gpu_sessions.login_uid`, `gpu_sessions.login_username` | `INTEGER`, `VARCHAR(64)` | `/proc/<pid>/loginuid` 와 그 계정명. 강제 신원·재검증 |

`Workload` dataclass(`core/sessions.py`)에 `launcher: str | None = None`·`launcher_verified: bool | None = None`, `Session` 에 `login_uid: int | None = None`·`login_username: str | None = None` 을 더하면 `repo.py` 의 필드 목록(`dataclasses.fields`)이 자동으로 포함한다(열 이름 = 필드 이름). `SessionTracker` 가 작업을 만들 때 `proc.container.labels.get(LAUNCHER_LABEL)` 과 `proc.container.launcher_verified` 로 채운다. 기존 세션의 보고는 지금 `_touch` 만 하므로, **보고마다** 컨테이너 작업의 `launcher` 가 None 이고 `inspected` 인 보고에 라벨이 보이면 채워 `_wl_transitions` 에 넣는 검사를 `apply_report` 의 기존 세션 분기에 새로 더한다(에이전트의 Docker 조회가 처음에 실패하면 라벨이 60초 캐시 뒤에 온다. README_DEV 11장). `UserEntry`(`registry.py`) 응답에 `account_id` 를 더하되 `UserFields`(PUT 전체 교체 본문)에는 넣지 않는다 — 별칭만 고친 저장이 계정 연결을 끊지 않게 하기 위해서다. 연결은 별도 엔드포인트로 한다(10장).

### 메모리

- `ReservationBook`(`core/book.py`): `by_gpu: dict[uuid, list[Reservation]]`(시작 순), `by_id`, `by_user`. `add(reservations)`, `current(uuid, now)`, `previous(uuid, now)`, `next_after(uuid, now)`, `overlaps(uuid, start, end)`, `window(uuid, from, to)`, `concurrent_gpus(username, start, end)`, `live_count(username)`, `expire(now)`, `revoke_user(username)`, `revoke_gpus(uuids, reason)`, `take_dirty()`. 복원은 `repo.load_reservations(status="booked")`. `Reservation` dataclass 는 DB 행과 1:1 이고 `dirty` 를 갖는다(`Workload` 와 같은 방식).
- 정책·면제: `engine.node_policies: dict[key, NodePolicy]`, `engine.gpu_policies: dict[uuid, GpuPolicy]`, `engine.exemptions: dict[workload_id, Exemption]`. DB 가 원본, 바뀌면 전부 다시 읽는다(`set_policies`).
- 위반: `dict[(gpu_uuid, actor_id, kind), Violation(since, deadline, warned_sessions, kills_by_workload, sessions)]`(5장) 와 예고 중복 방지 `pre_warned: set[(session_id, boundary_ts)]`. 메모리만. 그 키에 세션이 없는 시간이 유예를 넘으면 지운다.
- 노드별 강제 상태: `NodeState` 에 `plan: (version, body) | None`, `plan_dirty: bool`, `agent_auth: hmac | bearer`(보고 헤더에서), `docker_unavailable: bool`(보고의 컨테이너 중 `inspected == false` 가 있으면), `ignored_procs: list[IgnoredProc(pid, exec_uid, login_uid, login_username, gpu_uuid, proc_start_ts, container)]`(판정 전용), `ack: AckState(version, ts, daemon_version, relay, device_lock, modprobe, clock_skew_s, gpus: {uuid: GpuAck(accounts, acl, compute_mode)})`. DB 에 두지 않는다(연결 상태와 같은 휘발 정보).

### 보존 정리

`Repository.purge` 에 네 줄을 더한다: `reservations` 는 끝난 상태이고 `end_ts < now - retention.sessions_days`, `reservation_events`·`enforcement_events` 는 `ts < now - retention.events_days`(새 키 `events_days: Days`, 기본 90, 환경변수 `RUNBOARD_RETENTION_EVENTS_DAYS`), `enforcement_exemptions` 는 `expires_ts < now - 7일`. 쌓이는 양은 예약 하루 수십 행, 강제 사건 위반당 2~4행이라 걱정할 양이 아니다.

## 10. API

관례는 기존과 같다: `/api/v1` 아래 JSON, epoch 초, 오류 본문 `{"detail": …}`, 404 대상 없음, 409 지금 상태와 맞지 않음, 422 검증 실패(README_DEV 6장), 401 로그인 없음·403 권한 없음·503 DB 없음(`api/accounts.py` 의 문지기). 입력 모델은 `server/runboard_server/reservations.py`(공지 `NoticeFields` 와 같은 자리), 응답 모델은 `views.py`. 예외는 노드와 공유하는 계획·ack 모델로, `common/runboard_common/enforcement.py` 한 곳에 두고 서버는 import 한다.

### 예약 (`api/reservations.py`, `require_user`)

| 메서드·경로 | 요청 | 성공 | 오류 |
|---|---|---|---|
| `GET /reservations/policy` | | 200 `ReservationPolicyOut {enabled, slot_minutes, min_minutes, max_duration_h, max_advance_days, max_concurrent_gpus_per_user, max_live_per_user, allow_walkup, auto_extend_when_free, no_show_release_min, message_url, my_username, my_accounts: [..]}` | |
| `GET /reservations/schedule` | `from`, `to`(기본 지금~48시간, 최대 14일) | 200 `ScheduleOut {generated_ts, nodes: [{key, display_name, conn_status, mode, gpus: [{uuid, index, name, mem_total_mb, mig_enabled, policy_mode, service_name, locked, applied, reservations: [ReservationOut]}]}], orphans: [ReservationOut]}` — 타임라인 한 번에 그릴 자료. 살아 있는 예약은 메모리, 끝난 예약은 DB | 422 범위 |
| `GET /reservations` | `mine=1`, `username`, `gpu`, `node`, `status=live\|all`(기본 live), `from`, `to` | 200 `{generated_ts, reservations: [ReservationOut]}` | |
| `GET /reservations/{id}` | | 200 `ReservationOut` | 404 `예약이 없다: <id>` |
| `POST /reservations` | `{gpu_uuids: [..], start_ts: float\|null, end_ts, note?}` | 201 `ReservationGroupOut {group_id, reservations: [ReservationOut]}` | 404 `GPU 가 없다: <uuid>`, 409 겹침·정책·기능 꺼짐, 422 슬롯·길이·한도·연결된 사용자 없음 |
| `PATCH /reservations/{id}` | `{end_ts?, note?}` | 200 `ReservationOut` | 403 내 예약 아님, 404, 409 겹침·끝난 예약, 422 |
| `POST /reservations/{id}/cancel` | | 200 `ReservationOut`(`cancelled`) | 403, 404, 409 `이미 시작한 예약은 취소가 아니라 반납한다` |
| `POST /reservations/{id}/release` | | 200 `ReservationReleaseOut`(`ReservationOut` + `running_workloads: n`) | 403, 404, 409 `아직 시작하지 않은 예약이다` |
| `PATCH /reservations/groups/{group_id}` | `{end_ts?, note?}` | 200 `ReservationGroupOut` | 묶음 전체에 같은 규칙. 하나라도 겹치면 409 전체 실패 |
| `POST /reservations/groups/{group_id}/cancel`, `…/release` | | 200 `ReservationGroupOut` | 묶음 전체에 같은 규칙 |

`ReservationOut`: `id, group_id, kind, gpu_uuid, gpu_index, node_key, node_display, username, display_name, owner_slot, start_ts, end_ts, status, phase, end_reason, note, first_used_ts, created_ts, created_by_login, mine: bool`. `node_display`·`display_name`·`owner_slot` 은 엔진이 `resolver` 로 채운다(작업 응답과 같은 방식). 오류 변환은 기존 관례 그대로다: 엔진은 대상이 없으면 `None` 을 돌려주고 라우터가 `HTTPException(404)` 를 내며, 소유권(403)은 라우터가 계정의 사용자와 예약의 `username` 을 비교해 `HTTPException(403)` 을 낸다. `Conflict`→409, `Invalid`→422 는 그대로.

### 관리 (`api/admin.py` 확장, `require_admin`)

| 메서드·경로 | 요청 | 성공 | 오류 |
|---|---|---|---|
| `GET /admin/node-policies` | | 200 `[NodePolicyOut {node_key, hostname, display_name, mode, mode_since, note, daemon, agent_auth, last_ack_ts, relay, device_lock, modprobe, clock_skew_s, unlinked_users, legacy_containers, docker_unavailable, previous_mode_warning}]`(보고한 노드 전부. 행이 없으면 `off`) | |
| `PUT /admin/node-policies/{key}` | `{mode, note?}` | 200 | 404, 409 `Docker 가 있는데 중계가 없는 노드에는 warn·enforce 를 켤 수 없다 (ack relay=absent)` / `강제 데몬이 아직 보고하지 않았다` / `에이전트가 Bearer 인증을 쓰는 노드에는 warn·enforce 를 켤 수 없다 (토큰 노출)`, 422. 미연결 사용자·중계 이전 컨테이너 수는 막지 않고 응답과 확인 창에 보인다(운영 권고) |
| `GET /admin/gpu-policies` | | 200 `[GpuPolicyOut {gpu_uuid, node_key, node_display, index, name, mode, note, service_names, service_without_account, live_reservations}]` | |
| `PUT /admin/gpu-policies/{uuid}` | `{mode, note?, revoke_live: bool}` | 200 | 404, 409 `살아 있는 예약이 N건 있다. revoke_live 로 회수한다`, 422 |
| `POST /admin/reservations` | `{username?, kind: user\|maintenance, gpu_uuids, start_ts\|null, end_ts, note?, revoke_overlapping: bool}` | 201 `ReservationGroupOut` | 409 겹침(`revoke_overlapping` 이 아니면), 422 미등록 사용자 |
| `POST /admin/reservations/{id}/revoke` | `{reason}` | 200 `ReservationOut` | 404, 409 이미 끝남 |
| `GET /admin/exemptions`, `POST /admin/exemptions` `{workload_id, expires_ts, reason}`, `DELETE /admin/exemptions/{id}`(`RowId`) | | 200 `[ExemptionOut]` / 201 / 204 | 404 작업 없음, 422 `expires_ts 는 지금 뒤 30일 안이어야 한다` |
| `GET /admin/reservation-events` | `reservation_id`, `username`, `limit`(`Query(ge=1, le=1000)`, 기본 200) | 200 `[ReservationEventOut]`(DB) | 503 DB 없음 |
| `GET /admin/enforcement-events` | `node`, `gpu`, `kind`, `from`, `to`, `limit`(같은 범위) | 200 `[EnforcementEventOut]`(DB) | 503 |
| `PUT /admin/users/{username}/account` | `{account_id: int\|null}` | 200 `UserEntry` | 404, 409 `다른 사용자에 이미 연결된 계정이다`, 422 `없는 계정이다`. 기존 `PUT /admin/users/{username}`(전체 교체)은 바꾸지 않는다 |

### 노드 (`api/enforcement.py`, `Authorization: RunBoard-HMAC <node> <ts> <nonce> <hex>`)

| 메서드·경로 | 요청 | 응답 |
|---|---|---|
| `GET /nodes/{key}/enforcement` | 헤더 `If-None-Match: "<version>"` | 200 계획 + `ETag` + `X-Runboard-Signature` + `X-Server-Time` / 304 + `X-Runboard-Signature`(nonce 서명) + `X-Server-Time` / 401 `invalid signature`(서명 불일치, ts 5분 밖, nonce 재사용) / 403 `node token required`(등록 토큰 또는 `Bearer`. `accept_shared_token: true` 면 등록 토큰의 HMAC 은 받는다) / 404 `node not found`(아직 보고하지 않은 노드. 집행기는 60초 뒤 재시도) |
| `POST /nodes/{key}/enforcement/ack` | `Ack {version, applied_ts, daemon_version, relay: active\|absent\|not_applicable\|unknown, device_lock: on\|off\|error, modprobe: active\|pending_reboot\|none, clock_skew_s, gpus: [{uuid, minor, acl: ok\|skipped\|error, accounts: [..], compute_mode: prohibited\|default\|unsupported\|off\|error, error?}], results: [{action_id, outcome: warned\|killed\|group_killed\|stopped\|skipped\|not_found\|expired\|failed, detail?}], events: [{ts, kind, gpu_uuid?, pid?, account?, reason?, detail?}]}` — 상태 먼저, 사건은 한 번에 100건·`detail` 300자까지(남은 것은 다음 ack). 미들웨어의 본문 한도는 이 경로를 256 KiB 로 둔다 | 204 / 401 / 403 / 404 / 422 |

인증은 `api/auth.py` 에 더하는 두 함수로 한다: `token_kind(auth, name, token, node_id) -> "node" | "shared" | None`(평문 토큰 비교. 보고의 `Bearer` 도 이것으로 바꾸고 결과를 로그에 남긴다)과 `verify_hmac_request(auth, name, node_id, method, path, body, header) -> "node" | "shared" | None`(헤더의 ts·nonce·hex 를 그 노드의 평문 토큰과 `method\npath\nts\nnonce\nsha256(body)` 로 다시 계산해 검증. nonce 는 서버 메모리에 10분 보관. ts 가 5분 밖이면 401 에 `X-Server-Time` 을 실어 돌려준다). 계획·ack 는 기본(`accept_shared_token: false`)에서 `"node"` 만 받고, 켜면 `"shared"` 도 받는다. 보고(`/api/v1/report`)는 `Bearer` 와 `RunBoard-HMAC` 둘 다 받고, 어느 쪽인지 `NodeState.agent_auth` 에 적어 관리 화면에 보인다(`bearer` 면 `warn`·`enforce` 거절). ack 의 `results` 는 그 노드에 발행된 조치 ID 만 받는다. 응답 서명은 `HMAC-SHA256(노드 토큰, 요청 nonce + 응답 본문)`(304 는 본문 없음)을 `sha256=<hex>` 로 싣는다.

계획 본문 (`common/runboard_common/enforcement.py` 의 `Plan`):

```json
{
  "version": "3f9c0a1b2c3d4e5f", "generated_ts": 1793869520.0, "ttl_s": 21600, "action_ttl_s": 300, "poll_interval_s": 5,
  "node": {"key": "4c1e…", "mode": "enforce", "mode_since": 1793000000.0},
  "policy": {"handover_grace_min": 5, "no_reservation_grace_min": 10, "overrun_grace_min": 10, "unverified_grace_min": 15,
             "pre_warn_min": 10, "kill_term_wait_s": 60, "repeat_kills_before_stop": 2,
             "device_lock": true, "compute_mode_lock": false, "relay_gate": true, "relay_shrink_all": true, "relay_gate_exec": true,
             "message_url": "http://keties.iptime.org:55400/reservations"},
  "accounts": {"taehoon": ["taehoon", "th"], "minsu": ["minsu"], "jihye": ["jihye"]},
  "service_accounts": ["ollama"],
  "privileged_accounts": [],
  "protect": {"accounts": ["runboard", "gdm", "nvidia-persistenced"], "exec_paths": ["/usr/lib/xorg/Xorg", "/usr/bin/Xorg"],
              "workloads": [{"workload_id": "…", "container_id": "3f9a…", "expires_ts": 1794500000.0}]},
  "gpus": [{"uuid": "GPU-…", "index": 2, "minor": 2, "policy": "reservable", "mig_enabled": false, "mig_uuids": [],
            "windows": [{"reservation_id": "…", "kind": "user", "username": "taehoon", "start_ts": 1793869200.0, "end_ts": 1793883600.0}]}],
  "actions": [
    {"id": "…a", "kind": "warn", "issued_ts": 1793868600.0, "expires_ts": 1793868900.0,
     "gpu_uuid": "GPU-…", "gpu_minor": 2, "session_id": "…", "workload_id": "…",
     "pid": 1234, "pgid": 1230, "group_pids": [1230, 1234, 1235], "proc_start_ts": 1793850000.5, "boot_id": "…",
     "container_id": null, "launcher": null, "account": "jihye", "login_uid": 1002, "exec_uid": 0,
     "reason": "other_holder", "holder": "taehoon", "deadline_ts": 1793869500.0,
     "message": "[RunBoard] Server_2 GPU 2: 18:00 부터 임태훈 의 예약입니다. 그때까지 끝내지 않으면 18:05 에 종료됩니다."},
    {"id": "…b", "kind": "kill", "issued_ts": 1793869500.0, "expires_ts": 1793869800.0,
     "gpu_uuid": "GPU-…", "gpu_minor": 2, "session_id": "…", "workload_id": "…",
     "pid": 1234, "pgid": 1230, "group_pids": [1230, 1234, 1235], "proc_start_ts": 1793850000.5, "boot_id": "…",
     "container_id": null, "launcher": null, "account": "jihye", "login_uid": 1002, "exec_uid": 0,
     "reason": "other_holder", "holder": "taehoon", "deadline_ts": 1793869500.0, "message": null}
  ]
}
```

예시는 2026-11-05 18:00 KST(1793869200) 에 시작하는 `taehoon` 의 창과, 그 전부터 돌던 `jihye` 의 프로세스에 대한 두 조치다: 17:50 에 발행된 예고(`warn`)와 마감 18:05 에 발행된 `kill`(5분 뒤 만료). `version` 은 `version`·`generated_ts` 를 뺀 본문을 정렬 JSON 으로 만든 SHA-256 앞 16자다. 같은 내용이면 서버를 재시작해도 같다. `account` 는 행위자 계정(`user:<u>` 의 u, `root`, `unknown` 이면 보고된 계정명, `unverified` 면 null)이고, 노드는 `login_uid`·`exec_uid`·`container_id`·`launcher`(라벨 원문) 로 비교한다.

### 조회 응답 확장 (`views.py` ↔ `web/src/types.ts`)

| 모델 | 추가 필드 |
|---|---|
| `GpuOut` | `policy_mode`, `locked: bool`(warn·enforce 노드에서 지금 창이 없다), `reservation: ReservationBrief\|null`(지금 유효), `next_reservation: ReservationBrief\|null`(24시간 안), `enforcement: {state: none\|ok\|violation\|killing, applied: bool\|null(ack 의 허용 계정이 지금 창과 같다. 모드 off·monitor 는 null), violations: [{workload_id, kind, action, since_ts, deadline_ts}]}`. 뱃지 `예약 위반`, `종료 예정`(고정 문구. 남은 시간은 `deadline_ts` 로 칩이 그린다) |
| `ReservationBrief` | `id, kind, username, display_name, owner_slot, start_ts, end_ts, phase` |
| `WorkloadOnGpu`, `WorkloadOut` | `launcher`, `launcher_verified`, `actor: service\|user\|root\|unverified\|pending\|unknown`, `violation: {kind, action, deadline_ts}\|null`, `exempt_until: float\|null` |
| `SessionOut` | `login_username` |
| `UserEntry`(관리 응답) | `account_id`, `account_login_id` (읽기 전용. 바꾸는 곳은 `/account` 엔드포인트) |
| `NodeOut` | `enforcement: {mode, mode_since, daemon: ok\|stale\|none, last_ack_ts, relay, device_lock, modprobe, plan_version, clock_skew_s}` |
| `Summary` | `gpus_reserved_now`, `gpus_locked`, `violations` |
| 새 모델 | `ReservationOut`, `ReservationBrief`, `ReservationGroupOut`, `ReservationReleaseOut`, `ReservationPolicyOut`, `ScheduleOut`, `NodePolicyOut`, `GpuPolicyOut`, `ExemptionOut`, `ReservationEventOut`, `EnforcementEventOut` |

기능이 꺼져 있으면(`enabled: false`) 새 필드는 `null`/`none`/`false`/0 이고 뱃지 변화가 없다. 기존 테스트의 응답 비교는 새 필드만 늘어난다.

### CLI (선택)

`runboard-server reservations list [--user U] [--node N]`, `runboard-server reservations revoke <id> --reason "…"`, `runboard-server enforcement status`, `runboard-server enforcement off --all`(모든 노드를 `off` 로. 긴급용) — `nodes` 명령과 같이 관리 API 를 부른다(`--user` 로 관리자 로그인).

## 11. 서버 통합 지점

| 파일 | 무엇을 |
|---|---|
| `config.py` | `ReservationsSection`, `EnforcementSection` 을 `ServerConfig` 에 더한다. `RetentionSection.events_days: Days`. 상호 검증: `min_minutes ≥ slot_minutes`, 유예는 1분 이상, `plan_horizon_h×3600 ≥ plan_ttl_s ≥ 600`, `enabled` 면 `message_url` 필수, `auth.node_tokens` 값이 `sha256:` 꼴인 노드는 계획을 받을 수 없다는 경고. `_RETENTION_ENV` 에 `RUNBOARD_RETENTION_EVENTS_DAYS` |
| `reservations.py` (새) | 입력 모델 `ReservationCreate(gpu_uuids 1~16·중복 제거, start_ts\|None, end_ts, note)`, `ReservationPatch`, `AdminReservationCreate(username, kind, revoke_overlapping)`, `RevokeBody(reason)`, `NodePolicyFields`, `GpuPolicyFields(mode, note, revoke_live)`, `ExemptionCreate(workload_id, expires_ts, reason)`, `UserAccountLink(account_id)`. 슬롯 정렬·범위 검증(`ge=0, le=4102444800`, 공지 `until` 과 같은 범위) |
| `core/book.py` (새) | `Reservation` dataclass, `ReservationBook`. 시계 없이 순수 로직 |
| `core/enforcement.py` (새) | `actor()`, `judge()`, `build_plan()`, `plan_version()`, `sign_plan()`, `windows()`. 순수 함수 |
| `common/runboard_common/enforcement.py` (새) | `Plan`, `Ack` pydantic 모델(서버 응답·요청 모델이자 집행기·중계의 검증 모델) |
| `common/runboard_common/schemas.py` | `ProcessReport.login_uid`·`login_username`(선택), `ContainerInfo.inspected`·`launcher_verified`(선택, 옛 에이전트는 None → 서버는 `inspected=True`·`launcher_verified=False` 로 본다) |
| `core/sessions.py` | `Workload.launcher`·`launcher_verified`, `Session.login_uid`·`login_username`. `SessionTracker` 가 작업 생성 때 채우고, `apply_report` 의 기존 세션 분기에 '라벨이 늦게 온 컨테이너 작업의 launcher 백필' 검사를 더한다 |
| `core/engine.py` `_drop_ignored` | 지금처럼 보고에서 빼서 세션·작업·화면·점유·DB 에 들어가지 않게 두고(기존 동작·테스트 유지), 뺀 프로세스를 `node.ignored_procs` 에 그 보고 동안만 들고 있어 `_judge_node` 가 같은 규칙으로 판정한다. 세션·작업 ID 자리에는 `ignored:<pid>` 를 써서 위반 키·`kills`·`pre_warned`·화면 위반 목록에 같은 방식으로 들어간다(조치의 `session_id`·`workload_id` 도 그 값). `core/state.py` 의 `NodeState` 에 `ignored_procs`·`agent_auth`·`docker_unavailable` 을 더한다 |
| `core/engine.py` `__init__` | `self.book`, `self.node_policies`, `self.gpu_policies`, `self.exemptions`, `self.violations`, 노드별 계획 캐시 |
| `engine.restore()` | `repo.load_reservations("booked")` → `book`, `repo.load_node_policies()`, `repo.load_gpu_policies()`, `repo.load_exemptions()`. 로그 `복원: … 예약 N, 노드 모드 N, 면제 N` |
| `engine.ingest()` | `tracker.apply_report()` 뒤, `_persist()` 앞에 `self._judge_node(node, ts)`: 그 노드 GPU 의 열린 세션으로 위반을 다시 계산, 바뀌면 `node.plan_dirty = True`, `first_used_ts` 채움, `node.docker_unavailable` 갱신. 기능 꺼짐·모드 `off` 면 즉시 return |
| `engine.tick()` | 락 안에서 (1) `book.expire(now)` → `done`, (2) 자동 연장(켠 경우), (3) 노쇼, (4) `gpu_missing` 회수, (5) 모든 노드 `_judge_node` 와 마감 지난 위반에 `kill` 발행, 만료 조치 정리(`action_expired`), 세션 없는 위반 키 정리, (6) ack 가 3×폴링 넘게 없으면 `daemon: stale`, (7) `node_key`·`gpu_index` 갱신, (8) `repo.save_reservations(book.take_dirty())`. 락 밖에서 사건 큐를 DB 에 쓴다(실패하면 큐에 남겨 다음 tick) |
| `engine.set_registry()` | 기존 `mark_reclassify()` 뒤 모든 노드 `plan_dirty = True`(허용 계정이 바뀌었다). 사용자 삭제는 `admin.delete_user` 가 `_reload` 전에 `engine.revoke_user_reservations(username)` 을 부른다 |
| `engine.set_policies()` (새) | 관리 API 가 DB 에 쓰고 다시 읽어 넣는다(`set_registry` 패턴). `off`·`monitor` → `warn`·`enforce` 로 올라간 노드는 `mode_since = now`, 사건 `mode_changed`(account = 관리자), `plan_dirty`. GPU 정책 변경은 `gpu_policy_changed` |
| `engine.delete_node()` | `tracker.end_node` 뒤 그 노드 GPU 중 **다른 노드 상태에 없는 UUID 만** `book.revoke_gpus(uuids, "node_removed")`. 나머지는 그대로 |
| `engine._gpu_out()` | `book.current/next_after` → `reservation`·`next_reservation`, 정책 → `policy_mode`·`locked`, `self.violations` → `enforcement.violations`, ack 와 지금 창 비교 → `enforcement.applied`. `detector.badges()` 에 `reservation_violation: bool`, `kill_pending: bool` 매개변수 추가 |
| `engine._workload_on_gpu()`, `_workload_out()`, `_session_out()` | `launcher`, `launcher_verified`, `actor`, `violation`, `exempt_until`, `login_username` |
| `engine._node_out()`, `overview()` | `enforcement` 블록, `Summary` 세 값 |
| 새 메서드 | `create_reservations(account, req, ip, ua)`, `patch/cancel/release_reservation(id)`, `patch/cancel/release_group(group_id)`, `revoke_reservation`, `schedule_view(from, to)`, `reservations_view(filters)`, `enforcement_plan(key, etag, nonce) -> (version, body, signature) \| 304`, `ack_enforcement(key, body)`, `set_policies()`, `add/remove_exemption`, `link_user_account(username, account_id)`, `admin_*_view` |
| `api/auth.py` | `token_kind()`, `verify_hmac_request()`(본문 해시 포함, ts 5분·nonce 10분 기억, ts 밖은 401 + `X-Server-Time`). `verify_node_token` 은 `token_kind` 위의 얇은 포장으로 남긴다. `api/ingest.py` 는 두 인증을 모두 받고 `agent_auth` 를 적는다 |
| `middleware.py` | 본문 한도에 접미 규칙 추가: `…/enforcement/ack` 256 KiB |
| `db/models.py` | `ReservationRow`, `ReservationEventRow`, `EnforcementEventRow`, `NodePolicyRow`, `GpuPolicyRow`, `ExemptionRow`; `UserRow.account_id`, `WorkloadRow.launcher`·`launcher_verified`, `SessionRow.login_uid`·`login_username` |
| `db/repo.py` | `_ADDED_COLUMNS` 다섯 열, 인덱스, `btree_gist` 시도; `add_reservations(rows, events)`(한 트랜잭션), `save_reservations`, `load_reservations`, `reservations_between`, `add_reservation_events`, `add_enforcement_events`, `list_*_events`, `load/set_node_policy`, `load/set_gpu_policy`, `load/add/delete_exemption`, `set_user_account`; `purge` 네 줄 |
| `api/reservations.py`, `api/enforcement.py` (새) | 위 API. `main.create_app` 에 `include_router` 두 줄 |
| `api/admin.py` | node-policies, gpu-policies, 점검·대리 예약, revoke, exemptions, 기록, `PUT /users/{username}/account`(없는 계정 422, 겹침 409) |
| `views.py` | 10장의 새 모델과 `GpuOut`·`NodeOut`·`Summary`·`WorkloadOnGpu`·`SessionOut`·`UserEntry` 확장. 계획·ack 는 common 의 것을 쓴다 |
| `core/detector.py` | `badges()` 매개변수 추가 |
| `registry.py` | `UserEntry.account_id`·`account_login_id`(응답 전용. `UserFields` 는 그대로) |
| `server/tests/` | `test_book.py`(겹침·한도·슬롯·전이·경계·묶음 연장), `test_enforcement.py`(판정 표의 모든 행을 케이스로: fake 보고 + 예약 + 면제 + 서비스 흉내 + `ignored_procs` + `pending`(inspected false → 유예 뒤 unverified) + 존재하지 않는 컨테이너 ID → unverified + 보호 계정 + 위반 키 연속성(재시작 반복, 다른 사람의 새 세션은 새 키·새 경고) + 예고 1회), `test_plan.py`(버전 안정성·generated_ts 무관·304·서명·창·minor), `test_reservations_api.py`(테스트 DB: 201/409/403/422, `authorize` 로 user·admin·pending, 연결 없는 계정 422, 복원), `test_enforcement_api.py`(HMAC 인증 200·서명 불일치 401·본문 변조 401·ts 밖 401(+`X-Server-Time`)·nonce 재사용 401·등록 토큰 403·Bearer 403, `accept_shared_token: true`, ack 반영, 다른 노드 조치 ID 거절, 사건 100건 상한, 256 KiB), `test_policies.py`(mode_since 규칙, delete_node 회수 범위, 계정 연결 엔드포인트), `test_ingest.py`(Bearer 와 HMAC 둘 다, `agent_auth`, 시계 5분 밖 노드의 재시도) |

쓰기 순서는 `rename_node` 와 같다: 락 안에서 검사 → DB → 메모리 → 응답. 예약·정책·면제는 엔진이 원본 사본을 직접 들고 있으므로 관리 API 도 엔진 메서드를 부른다. DB 를 직접 고쳤다면 서버를 다시 시작한다(5장 안내와 같다).

호환성: `reservations.enabled: false`(기본)면 `_judge_node` 즉시 return, GPU 행 새 필드는 null, 쓰기 API 409, 계획은 `mode: off`. 옛 에이전트(`Bearer`, `login_*`·`inspected` 없음)는 그대로 보고할 수 있지만 그 노드는 `agent_auth: bearer` 라 `warn`·`enforce` 를 켤 수 없다. 집행기 미설치 노드: 서버는 조치를 쌓고 `action_ttl_s`(300) 뒤 만료시키며(`action_expired`) `daemon: none` 으로 보인다. Docker 가 없는 노드는 ack 의 `relay: not_applicable` 로 중계 없이도 켤 수 있다(L2·L3 만). `_drop_ignored` 는 기존 동작(화면·점유 계산에서 Xorg 제외)을 바꾸지 않고 `ignored_procs` 만 더 남긴다.

## 12. 노드 구성 요소

### 집행기 `runboard-agent enforcer` (`agent_gpu/runboard_agent/enforcer.py`, root)

```
runboard-agent enforcer [--config /etc/runboard/agent.toml] [--once] [--dry-run] [--restore] [--probe-compute-mode] [--log-level L]
runboard-agent status [--me]          # 누구나. 상태 파일을 읽어 보여 준다. /usr/local/bin/runboard-agent 심볼릭 링크로 PATH 에 둔다
```

집행기는 `agent.toml` 의 `server_url`·`token`·`node_name`·`node_id` 를 그대로 쓴다(root 라 0640 파일을 읽는다). 자기 키는 `node_id`, 없으면 `node_name` 이고 계획의 `node.key` 가 다르면 계획 전체를 무시한다.

| 부품 | 하는 일 |
|---|---|
| `Poller` | 5초마다 계획 GET(`RunBoard-HMAC` 인증, `If-None-Match`). 요청 ts 는 '마지막으로 받은 서버 시각 + 단조 경과' 로 만들고 401 의 `X-Server-Time` 으로 보정해 다시 보낸다. 응답의 `X-Runboard-Signature` 를 노드 토큰과 자기 nonce 로 검증(실패 → 버리고 사건 `plan_rejected`), 200·304 모두 마지막 통신 시각 갱신, `X-Server-Time` 으로 오프셋 계산(60초 넘으면 경고). `/var/lib/runboard/plan.json`(0600) 에 `{plan, fetched_wall_ts, boot_id, server_offset}` 원자적 쓰기. 실패는 `Reporter` 와 같은 백오프 로그. 404 면 60초 뒤 |
| `DeviceLock` | 원하는 상태 계산은 순수 함수 `desired_acl(plan, now, pwd) -> {path: (mode, gid, {uid: rw})}`(nvidiaN 마다 + nvidiactl·modeset), 적용은 `chmod/chown` + `setfacl`. 1초 루프. 계획의 `minor` 로 `/dev/nvidia<minor>` 대응(계획에 없으면 NVML `nvmlDeviceGetMinorNumber`). 루프마다 `/var/lib/runboard/applied` 를 touch |
| `ComputeMode` | `nvidia-smi -i N -c PROHIBITED\|DEFAULT`. 시작 때 `--probe-compute-mode` 로 GPU 마다 지원 여부를 시험해 미지원이면 끄고 ack 에 `unsupported` |
| `Executor` | 조치 재검증 → 경고(tty 쓰기)/종료(`os.kill`)/그룹 종료(멤버별 재검증 뒤 `kill`)/컨테이너 중지(진짜 소켓에 HTTP). 조치마다 스레드로 돌려 1초 루프를 막지 않는다: tty 쓰기는 `O_NONBLOCK` + 1초 타임아웃(실패는 로그), SIGKILL 대기 60초와 `docker stop` 응답 대기는 루프 밖. 같은 조치 ID 는 한 번만 — 실행한 ID 를 `/var/lib/runboard/actions-done` 에 적어 재시작 뒤에도 지킨다. `expires_ts` 가 지난 조치는 `expired` 로 ack |
| `Status` | `/var/lib/runboard/status.json`(0644) 을 갱신: 모드, 계획 나이, GPU 별 지금 예약자(표시 이름)·끝 시각·다음 예약·허용 uid 목록, 예약 화면 주소. `runboard-agent status` 는 그것만 읽고(`plan.json` 은 root 전용이라 읽지 않는다) `--me` 는 호출한 사용자의 uid 로 걸러 `내 계정 taehoon, th`(uid → 이름은 `pwd`) 와 내 GPU 만 보인다 |
| `Ack` | 5초마다 상태(버전·데몬·중계·장치·modprobe·GPU 별 적용 결과) + 결과 + 사건 POST. 사건은 중계의 `relay-events.jsonl` 을 **rename**(→ `relay-events.sending`) 한 뒤 그 파일에서 100건씩 보내고 다 보내면 지운다(중계는 쓸 때마다 `O_APPEND` 로 열어 rename 뒤에는 새 파일에 쓴다. 경쟁 없음) |
| `Watchdog` | 루프마다 `NOTIFY_SOCKET` 에 `WATCHDOG=1`(시작 때 `READY=1`). 표준 라이브러리 소켓으로 충분 |

`--once` 는 한 바퀴(설치 확인), `--dry-run` 은 할 일만 로그(기본 하루 관찰용), `--restore` 는 장치 0666·ACL 제거·compute mode DEFAULT 로 되돌리고 **plan.json 을 지우고**(중계 게이트가 통과로 돌아간다) 상태 파일에 `해제됨` 을 적고 끝낸다. SIGTERM 에는 상태를 바꾸지 않는다(재시작 때마다 풀고 잠그는 틈을 만들지 않는다). 영구 잠김은 해제 타이머가 막는다.

안전장치: pid 1, 커널 스레드, 자기 자신, 에이전트·중계 프로세스는 절대 죽이지 않는다. 계획 파일 손상(JSON 오류)은 무시하고 메모리 사본을 쓴다. 계획도 캐시도 없이 시작했으면 60초 동안 장치를 건드리지 않고 기다리고, 그 뒤에도 없으면 연락 끊김으로 본다(흐름 5). 캐시가 있으면 즉시 적용한다 — 재부팅 직후 서버 없이도 잠금·해제를 복원한다.

### 긴급 해제 (운영자, 노드에서)

```
sudo systemctl stop runboard-enforcer-unlock.timer runboard-enforcer
sudo runboard-agent enforcer --restore          # ACL·compute mode·plan.json 해제. docker run --gpus 가 바로 통한다
runboard-agent status                            # '해제됨' 확인
# 복구: sudo systemctl start runboard-enforcer runboard-enforcer-unlock.timer
# 영구 제거: sudo bash deploy/start-agent.sh --remove-enforcer
```

서버 쪽에서는 관리 화면에서 노드 모드를 `off` 로 내리거나 `runboard-server enforcement off --all` 을 쓴다(노드가 5초 안에 푼다). 서버가 죽어 있으면 위 노드 절차만 된다.

### systemd 유닛 (`agent_gpu/systemd/`)

| 유닛 | 내용 |
|---|---|
| `runboard-enforcer.service` | root. `After=network-online.target nvidia-persistenced.service`(docker·에이전트를 기다리지 않는다: 캐시 계획으로 부팅 직후 바로 장치 상태를 맞춘다). `Type=notify`, `WatchdogSec=60`, `ExecStart=/opt/runboard/venv/bin/runboard-agent enforcer --config /etc/runboard/agent.toml`. `Restart=always`, `RestartSec=5`, `StartLimitIntervalSec=300`, `StartLimitBurst=5`(crash loop 이면 멈춘다), `OnFailure=runboard-enforcer-unlock.service`, `StateDirectory=runboard`(→ `/var/lib/runboard`, 기본 0755. 계획 0600, 상태 파일 0644, `applied`, 중계 사건 파일 0600 이 모두 여기. `RuntimeDirectory` 는 쓰지 않는다 — 멈출 때 지워져 상태 파일·생존 표식이 사라진다), `NoNewPrivileges=true`, `PrivateTmp=true`, `ProtectSystem=full`, `ProtectHome=read-only`. `PrivateDevices` 는 켜지 않는다(장치 파일을 바꿔야 한다) |
| `runboard-enforcer-unlock.timer` + `.service` | 1분마다: `/var/lib/runboard/applied` 가 없거나 10분 넘게 오래됐으면(집행기 죽음·crash loop·멈춤 모두 잡힌다) `systemctl stop runboard-enforcer` 뒤 `runboard-agent enforcer --restore`. 집행기는 멈춘 채 두어(살아 있는 잠금 루프와 경쟁하지 않게) 화면에 `강제 데몬 끊김` 이 뜨고 운영자가 원인을 보고 다시 시작한다. 정상 동작 중에는 `applied` 가 1초마다 새로워져 아무것도 하지 않는다 |

### 게이트 (`agent_gpu/runboard_agent/gpugate.py`, 중계가 import)

| 함수 | 하는 일 |
|---|---|
| `PlanCache(path)` | mtime 재로드, `fetched_wall_ts`·`boot_id`·`ttl_s`·오프셋·창·`minor`·`mig_uuids`·`privileged_accounts` |
| `dangerous(body) -> Denied \| None` | `Privileged`, `CapAdd` 의 `SYS_ADMIN`/`MKNOD`/`ALL`, `DeviceCgroupRules`(비어 있지 않으면), `/dev`·`/sys`·`/`·`/run`·`/var/lib/docker` 바인드, `Devices` 의 `/dev/nvidia*`·`/dev/nvidia-caps/*`·`/dev/dri/*` 와 major 195 장치. launcher 가 `privileged_accounts` 면 통과(로그) |
| `requested_gpus(body, image_env, default_runtime, plan) -> set[str] \| "all" \| ("count", n) \| None \| Unparseable` | `DeviceRequests`(Count -1·N, DeviceIDs 번호·UUID·MIG UUID, Driver `cdi`), `Env`, `Runtime`. 번호·minor·MIG UUID 는 계획의 `index`·`minor`·`mig_uuids` 로 물리 UUID 에 맞춘다. 모르는 표기는 `Unparseable` |
| `decide(launcher, requested, plan, now) -> Allow(uuids) \| Rewrite(uuids) \| Denied(msg) \| Void` | 계획의 지금 창과 대조. `Unparseable` 이면 GPU 관련 필드가 있을 때 `Denied` |
| `apply(body, decision)` | `DeviceRequests`·`Env` 다시 쓰기, 라벨 |
| `exec_allowed(launcher, container_inspect, plan) -> bool` | 컨테이너에 GPU 가 있고 접속자 ≠ 라벨 launcher 이고 `privileged_accounts` 가 아니면 거부 |

`DockerProxy` 는 `_forward` 의 `POST /containers/create` 분기에서 `stamp` 뒤 게이트를 부르고, `POST /containers/{id}/start|restart|exec` 를 새로 가로챈다. `stamp` 는 `runboard.launcher` 와 함께 `runboard.nonce`(무작위), `runboard.stamp = HMAC-SHA256(스탬프 키, launcher + nonce)`, `runboard.stamp_key`(키 ID) 를 찍는다. 스탬프 키는 `/etc/runboard/stamp.key`(root:runboard 0640, `start-agent.sh [2/5]` 가 만든다. 현재 키와 `previous` 키 한 줄) 로 서버 토큰과 무관하다. 에이전트가 이를 검증해 `launcher_verified` 로 보고하므로, 중계를 거치지 않고 라벨만 적은 컨테이너는 신원을 얻지 못한다. 기존 `test_dockerproxy.py` 의 라벨 동등 비교(`test_stamp_*`, `test_create_is_stamped_*`)는 새 라벨 세 개(nonce·stamp·stamp_key)를 반영해 고친다. 그러려면 지금 없는 부품이 하나 필요하다: upstream 소켓에 별도 연결로 `GET /containers/{id}/json`·`GET /images/{name}/json`·`GET /info`(60초 캐시) 를 보내고 응답(상태줄·헤더·chunked 본문)을 읽는 작은 HTTP 클라이언트 `_upstream_get(path, timeout=2.0) -> dict | None`. 실패·타임아웃은 '해석 불가' 로 다뤄 GPU 관련 필드가 있으면 거부한다. 거부는 기존 `Denied`(403 JSON) 그대로. 옵션 `--plan-file`(기본 `/var/lib/runboard/plan.json`), `--no-gate`. 파일이 없으면 늘 허용이라 집행기를 깔지 않은 노드는 지금과 같다. 모든 거부·축소·would 사건은 `/var/lib/runboard/relay-events.jsonl`(0600, `O_APPEND`) 에 남겨 집행기가 ack 로 올린다. 디렉터리가 없으면(집행기 미설치) 기록을 건너뛴다. 게이트 코드는 순수 함수이고 임의 JSON fuzz 로 예외가 없음과 '해석 불가 → 안전측' 을 테스트한다.

### 에이전트 변경

- `enrich.py`: `/proc/<pid>/loginuid` 를 읽어 `login_uid`·`login_username`(pwd) 을 채운다. Docker 가 응답하지 않으면(불통·시간 초과) `ContainerInfo.inspected = false` 로, '그런 컨테이너 없음' 응답은 `inspected = true`·라벨 없음으로 보낸다(지금은 둘을 구분하지 않고 60초 캐시한다 — 구분이 새 변경). 라벨이 있으면 `runboard.stamp` 를 `/etc/runboard/stamp.key`(현재·이전 키)로 검증해 `launcher_verified` 를 채운다. `owner.ignore_commands` 는 서버가 적용하므로 에이전트는 바뀌지 않는다.
- `reporter.py`: 보고 인증을 `Authorization: RunBoard-HMAC`(본문 해시 포함) 으로 바꾼다(서버는 `Bearer` 도 받아 옛 에이전트와 호환). 요청 ts 는 '마지막으로 받은 서버 시각 + 단조 경과' 이고 401 의 `X-Server-Time` 으로 보정해 다시 보낸다. 로그는 토큰 오류(`invalid token`)와 시각 오류(`clock`)를 구분한다. `collector/nvml.py` 가 `ProcessReport` 에 새 필드를 넣는다.
- `collector/fake.py`: GPU 0·1 컨테이너(`taehoon_torch`)에 `runboard.launcher: taehoon` 과 검증된 스탬프 꼴을 더하고(지금은 `runboard.owner` 만 있어 설계의 `actor()` 로는 `unverified` 가 된다), GPU 5 워커 하나를 `sudo` 로 띄운 꼴(uid 0, `login_username: jihye`)로 바꾼다. GPU 2 `minsu` 호스트 프로세스와 GPU 6 라벨 없는 컨테이너는 이미 있어 그대로 쓴다. 표시 소유자는 바뀌지 않는다(`runboard.owner` 라벨이 남고, root 워커는 `owner.py` 규칙 4 가 uid 0 을 제외한다). 기존 테스트가 깨지지는 않는 것으로 보이며(구현 때 확인) fake.py 의 시나리오 표와 새 단언만 바뀐다.

### `/etc/runboard/agent.toml` `[enforcer]`

```toml
[enforcer]
poll_interval = 5.0            # 계획 폴링 주기(초). 계획의 poll_interval_s 가 있으면 그것
plan_path = "/var/lib/runboard/plan.json"
device_lock = true             # /dev/nvidiaN·nvidiactl 권한·ACL 관리 (서버 enforcement.device_lock 과 둘 다 참일 때)
compute_mode_lock = false      # 예약 없는 시간 PROHIBITED (서버 compute_mode_lock 과 둘 다 참일 때). --probe-compute-mode 로 시험한 뒤 켠다
gpu_group = "runboard-gpu"
dry_run = false
```

정책 값(유예·한도)은 노드에 두지 않는다. 계획에 실려 온다. 토큰은 맨 위의 `token` 을 그대로 쓴다. `install-agent.sh` 는 새 `agent.toml` 에 이 블록을 쓰고, **기존 파일에 `[enforcer]` 가 없으면 주석 달린 블록을 덧붙인다**(기본값과 같음을 주석에 적는다).

### `deploy/start-agent.sh` 변경

단계가 `[1/5]`~`[5/5]` 가 된다(`install-agent.sh` 가 1단계 안에서 찍는 자기 `[n/5]` 는 지금과 같이 들여쓴다).

| 단계 | 내용 |
|---|---|
| `[1/5]` 에이전트 설치·갱신 | 그대로 + `acl` 패키지(`setfacl`)가 없으면 설치, `agent.toml` 에 `[enforcer]` 블록 보장 |
| `[2/5]` Docker 소켓 중계 | 그대로(유닛 `ExecStart` 는 바꾸지 않는다. `--plan-file` 기본값이 같은 경로다. 재시작은 기존 동작) + `/etc/runboard/stamp.key`(root:runboard 0640) 가 없으면 만든다 |
| `[3/5]` Docker 데몬 | 그대로 |
| `[4/5]` 강제 데몬 | `install_enforcer`: 그룹 `runboard-gpu` 생성(`runboard`, `gdm`·`nvidia-persistenced` 가 있으면, `--gpu-group-members a,b`), 유닛·해제 타이머 설치, `enable --now`, `/usr/local/bin/runboard-agent` → venv 심볼릭 링크(`runboard-agent status` 용), `--login-notice` 면 `/etc/profile.d/runboard.sh`(로그인 때 한 줄 요약). Docker 가 없는 노드도 설치한다(중계 없이 L2·L3). `--no-enforcer` 면 건너뜀 |
| `[5/5]` 시작·확인 | 에이전트 재시작 → 첫 보고가 서버에 닿기를 최대 60초 기다린 뒤 `runboard-agent enforcer --once --dry-run`(5초 간격 3회). 성공: `확인: 계획 v3f9c… (모드 off, GPU 8장)`. 404·연결 실패면 `경고: 계획을 아직 받지 못했다 (서버 연결·노드 토큰 확인). 데몬이 계속 재시도한다` 로 끝내고 종료 코드 0 |
| `--device-lock` | `warn` 전환 직전에 따로 실행하는 단계. `/etc/modprobe.d/runboard-nvidia.conf` 에 `options nvidia NVreg_DeviceFileMode=432 NVreg_DeviceFileGID=<gid>`(432 = 8진 0660) 를 쓰고 `update-initramfs -u`, 재부팅이 필요하다고 출력(그때까지 ack `modprobe: pending_reboot`). 모듈 매개변수는 모드와 무관하게 부팅 때 적용되므로, `off`·`monitor` 노드에 미리 깔면 재부팅 뒤 집행기가 0666 으로 되돌릴 때까지(수 초) 잠긴다 |
| `--remove-enforcer` | `runboard-agent enforcer --restore`(plan.json 포함) → 유닛·타이머 비활성화·삭제 → modprobe 설정 삭제 → `update-initramfs -u` → 심볼릭 링크·profile.d 삭제. 그룹은 남긴다 |

`--remove-docker-proxy` 는 중계만 걷어낸다. 서버는 그 노드의 ack `relay: absent` 를 보고(Docker 가 있는 노드) `warn`·`enforce` 설정을 거절하며, 이미 그 모드였던 노드는 관리 화면에 `중계 없음` 경고가 뜬다(L1 없이 L3 만 남는다). 실패 안내의 `journalctl -u …` 목록에 `-u runboard-enforcer` 를 더한다. 옛 sparse checkout(`agent common deploy`) 노드는 `git sparse-checkout set agent_gpu common deploy` 뒤 `git pull` 이 먼저다(README 안내 갱신. 16장 M3).

## 13. 웹 화면

로그인 화면(`/login`)과 문지기(`Gate`: 로그인·승인 확인), `useMe()`, 모든 요청에 세션 토큰을 붙이는 `api.ts` 는 계정 작업이 만든다. `Gate` 를 지난 사람은 `user`·`admin` 뿐이므로 예약 화면에 '로그인 전'·'대기자' 경우는 없다. 쓰기 버튼이 꺼지는 경우는 '연결된 사용자가 없는 계정' 하나다(안내: `관리자에게 사용자 연결을 요청합니다`).

### 메뉴와 주소

`web/src/components/Layout.tsx` 의 `MENU` 에 `{ to: "/reservations", label: "예약", section: "reservations" }` 를 `메뉴얼` 앞에 넣고 `sectionOf` 에 분기를 더한다. `App.tsx` 에 `/reservations` 라우트(일반 import, `Gate`·`Layout` 아래). 관리 탭은 `Admin.tsx` 의 `TABS` 에 `{ key: "enforcement", label: "예약·강제" }`.

| 주소 | 화면 | 쿼리 |
|---|---|---|
| `/reservations` | 타임라인 + 새 예약 패널 + 내 예약 | `node`(기본 전체), `day`(YYYY-MM-DD, 브라우저 시간대, 기본 오늘), `days`(1·3·7) |
| `/admin?tab=enforcement` | 노드 모드, GPU 정책, 점검 예약, 살아 있는 예약, 면제, 기록 | |

기능이 꺼져 있으면(`policy.enabled == false`) `/reservations` 는 `예약 기능이 꺼져 있습니다. 서버 설정 runboard.yaml 의 reservations.enabled 를 켭니다.` 만 보인다.

### `/reservations` (`web/src/pages/Reservations.tsx`, `components/reservations/`)

| 자리 | 구성요소 | 내용 |
|---|---|---|
| 조작 줄 | `controls` | 노드 칩(전체·노드별, 비활성화 노드는 흐리게), 날짜 `◀ 11. 4. (화) ▶ 오늘`, 보기 `1일·3일·7일`, `지금` 버튼(가로 스크롤), `내 예약만` 토글, 정책 요약 `30분 단위 · 한 번에 72시간 · 14일 앞까지 · 동시 4장`, 내 허용 계정 `내 계정: taehoon, th` |
| 타임라인 | `Timeline.tsx` | 왼쪽 고정 열: 노드 머리 행(`Server_2 · enforce`), GPU 행 `[2] A100 80GB`. `service`·`unmanaged` GPU 는 회색 바탕 `예약 제외 · Ollama 전용`, `reservable` 에 서비스가 상주하면 행 아래 `서비스 상주 ollama 6 GB` 띠. 열: 30분 = 한 칸(최소 22px, 하루 48칸), 3일·7일은 1시간 칸. 지금 선은 accent 세로선(서버 시각 보정, 1분 갱신), 지난 칸은 흐리다. 예약 블록: 색 = `slotColor(owner_slot)`(없으면 중립), 점검은 빗금, `active` 는 테두리 2px, 내 예약은 왼쪽 굵은 띠, 글자 `임태훈 · llama ft`. 블록 아래 3px 띠로 지금 열린 세션(overview)을 그리고 위반 세션은 주황 빗금 → 누가 예약 없이 쓰는지 한눈에 |
| 끌어 선택 | `Timeline.tsx` | 한 행에서 드래그 → 30분 격자에 맞춰 구간 선택. Shift+클릭으로 같은 노드의 다른 GPU 행 추가(다중 GPU). 터치는 길게 눌러 시작 |
| 새 예약 패널 | `ReservationPanel.tsx` | `AdminNotices` 폼 패턴(`Field`, `FormError`, `useAdminAction`). 노드·GPU 칩(제거 가능), 시작(`지금` 토글 / `datetime-local`, `step` 30분), 끝(길이 버튼 `1h 2h 4h 8h 24h` + 직접 입력), 메모(200자), 관리자에게만 `사용자` 선택과 `점검 예약`·`겹치는 예약 회수` 체크. 서버 409·422 는 패널 안 빨간 글자 + 겹친 칸 빨갛게 |
| 블록 팝오버 | `ReservationPopover.tsx` | 예약자(링크 `/users/<u>`), 시각 `11. 4. (화) 14:00 ~ 16:00`, 단계(`예정`·`사용 중`·`끝남`·`반납`·`취소`·`회수`·`노쇼`), 메모, 묶음이면 `GPU 2장 묶음`(연장·반납·취소는 묶음 전체에 간다), 만든 계정(관리자용). 버튼: `취소`(예정), `반납`(사용 중, 확인 창 `실행 중인 작업 N개가 10분 뒤 종료됩니다`), `연장 +30분·+1시간·+2시간`(묶음의 어느 GPU 라도 다음 예약과 겹치면 회색 + `18:00 부터 김민수 예약 (GPU 3)`), 관리자 `회수`(사유). 내 예약이 아니면 비활성 + 툴팁 |
| 내 예약 | `MyReservations.tsx` | 내 살아 있는 예약과 지난 7일: 노드·GPU, 시각, 단계(`진행 중 · 2시간 남음`, `회수: 점검`), 메모, 버튼. 없으면 `예약이 없습니다. 타임라인의 빈 칸을 끌어 예약합니다.` |
| 모바일(≤700px) | | 목록 보기: GPU 마다 카드 `[4] 임태훈 ~18:00 · 다음 20:00 김민수` + `지금부터 ▾`. `시간표` 토글로 6시간 창 격자 |

데이터: `useSchedule({from, to})` 는 5초 폴링(타임라인은 1초가 필요 없다), `usePolicy()` 는 폴링 없음, 세션 띠는 헤더가 이미 읽는 overview(1초). 변경은 `useAdminAction`(성공 시 모든 조회 무효화 → 대시보드 칩도 따라온다). 시각은 브라우저 시간대(`fmtStamp` 재사용), 서버에는 epoch 초.

### 대시보드·표·상세

GPU 행의 예약 칩(`ReservationChip.tsx`) 상태:

| 칩 | 조건 |
|---|---|
| `예약 임태훈 ~18:00` | 지금 유효한 예약. 예약자 색 테두리. `enforce`·`warn` 노드에서 ack 가 아직 그 창을 반영하지 않았으면 앞에 `적용 대기 ·`(`enforcement.applied == false`) |
| `점검 ~12:00` | 점검 예약 |
| `예약 가능 · 다음 18:00 김민수` | 예약 없음. 다음 예약이 24시간 안이면 뒤에 붙인다. 옆에 `지금부터 ▾`(1·2·4·8시간, 자정까지) |
| `(강제 없음)`·`(기록만)` 접미 | 노드 모드 `off`·`monitor`. 칩과 `지금부터` 는 모든 모드에서 보여 예약 습관을 들인다 |
| 칩 없음 | 정책 `service`·`unmanaged`, 또는 기능 꺼짐 |

| 화면 | 변경 |
|---|---|
| GPU 행 `GpuRow.tsx` | 작업 칸 끝(뱃지 앞)에 칩. 누르면 `/reservations?node=…&day=…`. `FREE` 알약(초록 = 비어 있음)은 그대로 두고 칩만 덧붙인다. 행 색(작업 소유자)의 의미도 바꾸지 않는다 |
| 뱃지 | `예약 위반`, `종료 예정` 을 `WARN_BADGES`(`format.ts`)에 더한다(고정 문구라 Set 일치로 주황이 된다). 위반 작업 줄 뒤에 `· 4분 뒤 종료`(`violation.deadline_ts` 카운트다운), monitor 노드는 `· 예약 없음 (기록만)` |
| 노드 카드 `NodeCard.tsx` | 요약 줄에 `예약 중 N`, 모드 칩 `enforce`/`warn`/`monitor`(off 는 없음), 데몬이 15초 넘게 안 오면 `강제 데몬 끊김` 주황, `재부팅 필요`(modprobe pending) |
| 전체 GPU 표 `Gpus.tsx` | `예약` 열(`임태훈 ~18:00`, 정렬 키) |
| 노드 상세 `NodeDetail.tsx` | GPU 표 `예약` 열, 작업 표 소유자 옆 위반 뱃지, 이력 차트 위 `오늘 예약` 미니 타임라인(`Timeline` 읽기 전용, 1일) → 클릭 `/reservations?node=<key>`, 강제 상태 줄(모드, 데몬, 중계, 장치 잠금, modprobe, 시계 오차) |
| 사용자 상세 `UserDetail.tsx` | `예약` 표(예정·진행 중) |
| 작업 상세 `WorkloadDetail.tsx` | 정보 칸 `예약 판정: 예약 없음 (4분 뒤 종료)` / `예약 #… 임태훈` / `강제 신원: 중계 라벨 없음 (unverified)` / `면제: ~11. 18. (사유)`, 관리자에게 `면제` 버튼(만료 `expires_ts`·사유), 세션 표에 `로그인 계정` 열 |
| 검색 | 예약자 표시 이름·사용자 이름도 검색 대상 |

### 관리 (`components/admin/AdminEnforcement.tsx`, 탭 `예약·강제`)

| 구역 | 내용 |
|---|---|
| 노드 | 표: 화면 이름, 모드 세그먼트 `off · monitor · warn · enforce`(바꾸면 확인 창: 설명 `monitor 위반을 표시·기록만 / warn 새 사용을 막고 경고만 / enforce 유예 뒤 종료` 와 `레거시로 분류될 세션 N개`), 데몬 `정상 · 5초 전`/`끊김`/`없음`, 에이전트 인증 `HMAC`/`Bearer`(경고: 토큰 노출), 중계 `있음`/`없음`/`해당 없음(Docker 없음)`, Docker `정상`/`불통`, 장치 잠금, modprobe `적용`/`재부팅 필요`/`없음`, 시계 오차, **`미연결 사용자 N명`**(최근 2주 이 노드에 세션이 있던 등록 사용자 중 `account_id` 없음), **`중계 이전 컨테이너 N개`**(launcher 없는 GPU 컨테이너), `이전 모드 enforce 였던 호스트` 경고. `warn`·`enforce` 버튼은 중계(Docker 있는 노드)·데몬이 없거나 에이전트가 `Bearer` 인증이면 비활성 + 이유 |
| GPU 정책 | 노드별 GPU 표: 번호·모델·지금 맞는 서비스·세그먼트 `reservable · service · unmanaged`·메모. 실행 계정 없는 서비스가 상주하면 `service 권고` 표시. 살아 있는 예약이 있으면 확인 창 `예약 N건을 회수합니다` |
| 점검 예약 | 폼: 노드, GPU 체크(전체 버튼), 시작·끝, 사유, `겹치는 예약 N건 회수` 체크(목록 미리보기), `공지 만들기` 링크(공지 탭에 문구 미리 채움) |
| 살아 있는 예약 | 전체 `booked` 표: 예약자, 노드·GPU, 시각, 단계, 사용 시작(`first_used_ts`), 메모, 만든 계정, `회수`(사유) |
| 면제 | 표: 작업(노드·GPU·이름·강제 신원), 만료, 사유, 만든 관리자, `해제`. 추가는 작업 상세의 `면제` 버튼 |
| 기록 | 두 표(강제 사건·예약 사건) 최근 200건, 노드·종류 필터, `더 보기` |
| 정책 | 읽기 전용(`/reservations/policy` + 강제 값): `runboard.yaml 의 reservations·enforcement 에서 바꾸고 서버를 다시 시작합니다.` |

사용자 탭(`AdminUsers.tsx`): 표에 `계정` 열과 행 버튼 `계정 연결`(드롭다운: `GET /admin/accounts` 의 비연결 계정 + 지금 값, 저장은 `PUT /admin/users/{username}/account`). 기존 사용자 폼(PUT 전체 교체)은 그대로 둔다. 계정 탭(계정 작업이 만든 것)에는 `연결된 사용자` 열만 더한다.

### `api.ts`·`types.ts`

- `types.ts`: `ReservationKind`, `ReservationStatus`, `ReservationPhase`, `NodeMode`, `GpuPolicyMode`, `Actor`, `ViolationKind`(= 5장의 여섯 값), `ReservationBrief`, `Reservation`(=`ReservationOut`), `ReservationCreate`, `ReservationGroup`, `ReservationPolicy`, `Schedule`, `NodePolicy`, `GpuPolicy`, `Exemption`, `EnforcementEvent`, `ReservationEvent`; `Gpu`·`WorkloadOnGpu`·`Workload`·`Session`·`Node`·`Summary`·`AdminUser` 확장. `views.py` 와 1:1.
- `api.ts`: `useSchedule`, `useReservations`, `usePolicy`, `useNodePolicies`, `useGpuPolicies`, `useExemptions`, `useEnforcementEvents`, `useReservationEvents`; `reservations = { create, patch, cancel, release, patchGroup, cancelGroup, releaseGroup }`; `admin` 에 `setNodePolicy, setGpuPolicy, createReservation, revokeReservation, addExemption, removeExemption, linkUserAccount`. `FIELD_LABEL` 에 `start_ts: "시작"`, `end_ts: "끝"`, `gpu_uuids: "GPU"`, `note: "메모"`, `mode: "모드"`, `account_id: "로그인 계정"`, `expires_ts: "만료"`, `reason: "사유"`(`until`·`node` 는 공지·사용자 폼이 이미 쓰므로 그대로).

## 14. 설정

### `runboard.yaml` (`server/runboard_server/config.py`, `deploy/runboard.example.yaml` 에 주석과 함께)

`reservations:`

| 키 | 형식 | 기본 | 뜻 |
|---|---|---|---|
| `enabled` | bool | `false` | 예약·강제 전체 스위치. 꺼져 있으면 쓰기 API 409, GPU 행 새 필드 null, 계획 `mode: off` — 지금과 같다 |
| `slot_minutes` | 정수 5~240, 60 의 약수 또는 배수 | `30` | 슬롯 |
| `min_minutes` | 정수 ≥ `slot_minutes` | `30` | 최소 길이 |
| `max_duration_h` | 실수 > 0 | `72` | 예약 하나의 최대 길이 |
| `max_advance_days` | 실수 > 0 | `14` | 선예약 한도 |
| `max_concurrent_gpus_per_user` | 정수 ≥ 1 | `4` | 한 시각에 한 사람이 가진 예약 GPU 수 |
| `max_live_per_user` | 정수 ≥ 1 | `8` | 살아 있는 예약 수 |
| `allow_walkup` | bool | `true` | 지금 바로 예약 허용 |
| `auto_extend_when_free` | bool | `false` | 끝났을 때 예약자 세션이 돌고 다음 예약이 없으면 슬롯 단위 자동 연장 |
| `no_show_release_min` | 정수 또는 `null` | `null` | 시작 뒤 이 시간 동안 예약자 세션이 없으면 노쇼 해제 |
| `message_url` | 문자열 | 없음 (`enabled` 면 **필수**) | 거부·경고·상태 문구에 넣는 예약 화면 주소(예 `http://keties.iptime.org:55400/reservations`) |

`enforcement:`

| 키 | 형식 | 기본 | 뜻 |
|---|---|---|---|
| `plan_horizon_h` | 실수 | `24` | 계획에 싣는 예약 창 범위. `plan_ttl_s` 보다 길어야 한다 |
| `plan_ttl_s` | 실수 600~ | `21600` (6시간) | 노드가 마지막 통신 뒤 이만큼 서버와 연락이 없으면 잠금 해제(fail-open) |
| `poll_interval_s` | 실수 ≥ 1 | `5` | 계획에 적어 노드에 권하는 폴링 간격. ack 가 3배 없으면 `daemon: stale` |
| `action_ttl_s` | 실수 60~ | `300` | 조치의 유효 기간. 노드는 지난 조치를 버리고 서버는 위반이 남아 있으면 다시 낸다 |
| `handover_grace_min` | 정수 ≥ 1 | `5` | 남의 예약 시작·점검 시작 뒤 종료까지 |
| `no_reservation_grace_min` | 정수 ≥ 1 | `10` | 예약 없는 사용(우회·반납 뒤), 서비스 전용 GPU 의 비서비스 사용 |
| `overrun_grace_min` | 정수 ≥ 1 | `10` | 자기 예약이 끝난 뒤 종료까지 |
| `unverified_grace_min` | 정수 ≥ 1 | `15` | launcher 없는 컨테이너·미등록 계정 |
| `pre_warn_min` | 정수 | `10` | 창 경계 예고: 남의 예약 시작 전·자기 예약 끝 전에 한 번 |
| `kill_term_wait_s` | 정수 ≥ 10 | `60` | SIGTERM 뒤 SIGKILL 까지 (`docker stop -t` 에도). 체크포인트 저장 시간 |
| `repeat_kills_before_stop` | 정수 | `2` | 같은 작업에서 이 횟수 넘게 종료하면 컨테이너 중지·프로세스 그룹 종료 |
| `legacy_sessions` | `warn`/`kill` | `warn` | 노드 `mode_since` 전에 시작한 세션 |
| `root_processes` | `warn`/`kill` | `warn` | 호스트 root 프로세스(loginuid 없음) |
| `graphics_processes` | `warn`/`kill` | `warn` | NVML 유형 G(그래픽) 프로세스 |
| `protect_accounts` | 목록 | `[runboard, gdm, nvidia-persistenced]` | 늘 ACL 을 주고 절대 종료하지 않는 계정 |
| `protect_exec_paths` | 목록 | `[/usr/lib/xorg/Xorg, /usr/bin/Xorg]` | 절대 종료하지 않는 실행 파일의 **실제 경로**(`/proc/<pid>/exe`). 명령줄 이름이 아니다. 디스플레이 서버·컴포지터 경로는 M0 에서 보강 |
| `privileged_accounts` | 목록 | `[]` | 중계의 위험 옵션(`--privileged`, `/dev` 마운트, `/dev/nvidia*` 직접 장치)과 남의 컨테이너 exec 를 허용하는 계정(관리자) |
| `device_lock` | bool | `true` | L2 (노드 설정과 둘 다 참일 때) |
| `compute_mode_lock` | bool | `false` | 지원 GPU 에 PROHIBITED (노드 설정과 둘 다 참일 때) |
| `relay_gate` | bool | `true` | L1 |
| `relay_shrink_all` | bool | `true` | `--gpus all`·`--gpus N` 을 내 GPU 로 줄인다(false 면 전부 쥐지 않으면 거부) |
| `relay_gate_exec` | bool | `true` | 남의 GPU 컨테이너에 `docker exec` 를 막는다. 본인·`privileged_accounts` 는 늘 통과 |
| `accept_shared_token` | bool | `false` | 계획·ack 엔드포인트에 등록 토큰(의 HMAC) 허용. 기본은 노드별 토큰(`auth.node_tokens`, 평문)만 |

`server.retention.events_days`: `Days`(실수), 기본 `90`, 환경변수 `RUNBOARD_RETENTION_EVENTS_DAYS`.

검증: 유예는 1분 이상(폴링·판정 지연보다 길어야 연장 직후 종료가 없다), `min_minutes ≥ slot_minutes`, `max_duration_h×60 ≥ min_minutes`, `plan_horizon_h×3600 ≥ plan_ttl_s`, `enabled` 면 `message_url` 필수, 강제를 켤 노드의 `auth.node_tokens` 값은 평문(HMAC 요청 인증과 응답 서명의 키다. `sha256:` 꼴이면 그 노드는 계획을 받을 수 없다는 경고). 모르는 키는 지금처럼 무시. 환경변수 덮어쓰기는 `RUNBOARD_RESERVATIONS_ENABLED` 와 보존 기간 키만.

```yaml
auth:
  shared_token: change-me-join-token
  node_tokens:                      # 강제를 켤 노드는 노드별 토큰이 있어야 한다 (계획 서명에 쓴다)
    gpu01: 7c1f…                    # 노드 이름 또는 node_id → 평문 토큰
reservations:
  enabled: true
  slot_minutes: 30
  max_duration_h: 72
  max_advance_days: 14
  max_concurrent_gpus_per_user: 4
  message_url: http://keties.iptime.org:55400/reservations
enforcement:
  handover_grace_min: 5
  no_reservation_grace_min: 10
  overrun_grace_min: 10
  kill_term_wait_s: 60
  privileged_accounts: [keti_root]
```

### DB (관리 화면)

노드 모드(`node_policies`), GPU 정책(`gpu_policies`), 면제(`enforcement_exemptions`), 사용자↔계정 연결(`users.account_id`). 재시작 없이 바로 적용. 정책 숫자는 yaml, 대상 선택은 DB — 기존 원칙(임계값은 yaml, 등록 정보는 DB)과 같다.

### `agent.toml` `[enforcer]`

12장 표 참조. 정책 값은 노드에 두지 않는다.

## 15. 장애·악용 모드와 대응

| # | 상황 | 영향 | 대응 | 잔여 위험 |
|---|---|---|---|---|
| 1 | 서버 다운·재시작 | 예약 불가, 계획 갱신 중단, 위반 `since` 소실 | 노드는 캐시 계획(24시간 창)으로 잠금·게이트 유지. 받아 둔 조치는 5분(`action_ttl_s`) 안에 만료. 재시작 때 `booked` 복원, 계획 버전은 내용 해시(`generated_ts` 제외)라 변화 없으면 304. 6시간 넘으면 fail-open. 운영자는 노드에서 긴급 해제(12장) | 유예가 다시 시작해 종료가 늦어진다(안전한 쪽). 서버가 오래 죽으면 기존 예약자 외에는 6시간 동안 새 작업을 못 한다 → TTL 은 열린 질문 |
| 2 | DB 다운 | 예약 생성·취소 500, 사건 쓰기 실패 | 예약은 DB 먼저라 메모리와 어긋나지 않는다. 판정·계획·강제는 메모리로 계속. 사건은 큐에 쌓아 다음 tick | 큐 크기 제한 없음(기존 한계와 같다) |
| 3 | 노드 오프라인·지연 | 세션 `unknown` | 판정 2단계가 명령을 내지 않는다. 노드는 자기 계획으로 잠금만 유지. 복귀 뒤 첫 판정은 `since = now` 로 다시 센다 | — |
| 4 | 시계 오차(서버·노드) | 창 경계가 어긋남 | 계획은 서버 시각, 노드는 `X-Server-Time` 으로 오프셋 보정(200·304 모두). 60초 넘으면 ack 에 적고 화면 `시계 오차` | 네트워크 지연 수십 ms |
| 5 | 브라우저 시간대·시계 | 잘못된 시각에 예약 | 서버는 epoch 만 받고 슬롯 정렬을 검증. 화면은 시간대 이름을 적고 2분 넘게 다르면 경고 | 해외에서 보면 현지 시각(의도) |
| 6 | GPU 교체(UUID 변경) | 옛 UUID 예약이 없는 GPU 를 가리킴 | tick 이 24시간 뒤 예정 예약을 `gpu_missing` 으로 회수, 화면 `알 수 없는 노드` 묶음, 관리 화면 안내 | 교체 뒤 하루는 그 GPU 가 예약 없음으로 보인다 |
| 7 | 노드 식별자 변경·삭제·재등록 | 노드 모드가 새 key 에 없다 | 예약 키가 UUID 라 그대로. `delete_node` 는 다른 노드가 보고 중인 UUID 의 예약을 건드리지 않는다. `node_policies` 행은 남겨 두고, 같은 호스트명의 새 노드가 `off` 로 나타나면 관리 화면·로그가 `이전 모드 enforce 였던 호스트` 를 경고한다 | 경고를 보고 다시 설정하기까지 그 노드는 `off` |
| 8 | 사용자 삭제 | 허용 계정을 풀 수 없음 | 살아 있는 예약 `revoked(user_deleted)`. 그 사람의 세션은 `unknown` 행위자 → `unverified` 15분 유예 뒤 종료(확인 창에 알린다) | 의도된 결과 |
| 9 | 별칭 누락으로 예약자 본인이 `unknown` | 본인 작업 종료 위험 | 등록 사용자면 nvidiactl 은 열리지만 별칭 계정은 등록 정보에 없어 nvidiactl 도 막힌다 → `Insufficient Permissions` 로 바로 알아챈다. 예약 화면에 허용 계정 목록, `runboard-agent status --me` 에 내 계정. 별칭을 넣으면 계획·재판정이 5초 안에 따라온다. unknown 유예 15분 + 터미널 경고. 노쇼 판정은 unknown 세션이 있으면 보류 | root 컨테이너처럼 L2 를 지난 경우 15분 안에 별칭을 넣어야 한다 |
| 10 | 멀티 GPU 작업이 일부만 예약 | 예약 밖 GPU 프로세스 종료 → 전체 붕괴 | L2 로 시작 자체가 실패. 컨테이너는 `--gpus all`·`--gpus N` 축소로 장치 수가 달라 바로 실패. 호스트는 번호가 다시 매겨지므로 UUID 로 지정하라고 안내 | 메뉴얼을 안 읽은 사람의 첫 실패 |
| 11 | `docker start`·`--restart` 정책 | 중계 없이 dockerd 가 되살림 | `start` 는 L1. restart 로 올라온 것은 L3 가 프로세스를 종료, 반복이면 중지(`restart=no`) | 유예만큼 점유 |
| 12 | 남의 GPU 컨테이너에 `docker exec` | 남의 신원으로 GPU 사용, 책임 전가 | L1 이 exec 접속자 ≠ launcher 면 거부(`relay_gate_exec`). 본인 exec 는 통과하고 L3 가 세션(launcher = 본인)으로 판정 | 같은 팀의 공동 사용은 막힌다(`co_users` 는 열린 질문) |
| 13 | compose | — | 같은 API 라 L1 적용 | `restart: always` 는 11 과 같다 |
| 14 | k8s·podman·containerd | 중계·launcher 없음 | 명시 미지원. 에이전트의 Docker 조회가 '없음' 을 답하므로 `inspected: true`·라벨 없음 → `unverified` 위반 → 경고·종료 | 그런 노드는 `warn`·`enforce` 를 켜지 않는다 |
| 15 | MIG | `/dev/nvidia-caps/*` | L2 건너뜀, 예약은 물리 GPU 단위, 게이트는 MIG UUID 를 부모로 해석 | L1·L3 만 |
| 16 | 공용 서비스와 담당자 | 서비스 계정이 잠금에 걸림, 서비스 흉내 | 서비스 전용 GPU 는 정책 `service`. 계획의 `service_accounts` 는 등록 서비스 전체의 실행 계정(작업이 보이는지와 무관)이라 재시작·재부팅 뒤에도 장치를 열 수 있다. 실행 계정 없는 서비스는 관리 화면이 등록 또는 `service` 정책 권고. 강제 면제는 검증 가능한 서비스만(8장) | 컨테이너 서비스(root)는 compute mode PROHIBITED 에 걸릴 수 있다 → 그 GPU 는 `service` |
| 17 | 호스트 root 프로세스 | 모든 층 우회 | `root_processes: warn`, 화면 위반 표시 | 관리자 책임 |
| 18 | Xorg/gdm·데스크톱 세션 | 잠금·종료 대상이면 화면이 깨짐 | Xorg 는 `ignore_commands` 로 세션·화면·점유에서 빠지되 `ignored_procs` 로 판정은 받고, `root`·그래픽(G) 상한으로 경고만이며, 집행기는 `/proc/<pid>/exe` 가 `protect_exec_paths` 면 절대 죽이지 않는다. 보호 계정 `gdm` 은 판정에서 끝나고 그룹 멤버라 장치를 연다. 표시용 GPU 는 `unmanaged` 권고. 디스플레이 서버·컴포지터 경로는 M0 에서 보강 | 데스크톱 세션의 GPU 가속은 잠금에 걸린다 → `unmanaged` |
| 19 | `nvidia-smi`·CUDA 열거 | 등록 사용자는 잠긴 GPU 가 목록에서 사라지고 번호가 0 부터 다시 매겨진다. 등록되지 않은 계정은 `Insufficient Permissions` | 메뉴얼·상태 명령에 두 경우를 적는다. `CUDA_VISIBLE_DEVICES` 는 `GPU-<uuid>` 로 | 번호 재매핑에 익숙해져야 한다. 등록되지 않은 계정은 `warn`·`enforce` 노드에서 GPU 를 전혀 못 쓴다(의도) |
| 20 | 드라이버·`nvidia-modprobe` 가 mode 를 0666 으로 되돌림 | 잠금 무력화 | 모듈 매개변수 `NVreg_DeviceFileMode=432`(0660), 집행기 1초 보정. ACL 항목은 chmod 로 지워지지 않는다 | 매개변수 미반영(재부팅 전) 노드는 1초 틈(M0) |
| 21 | 중계가 죽음·dockerd 응답 지연 | docker 명령 전부 멈춤(기존) / upstream 조회 타임아웃 | 게이트는 순수 함수, 조회 2초 타임아웃·실패는 '해석 불가'(GPU 필드가 있으면 거부). systemd 1초 재시작 | 재시작 때 긴 연결 끊김(기존). 느린 dockerd 에서 GPU 컨테이너 거부 |
| 22 | 집행기가 죽음·crash loop·멈춤 | 장치가 0660 잠금에 머묾 | `WatchdogSec`, 재시작, `StartLimitBurst` 로 루프 중단, `OnFailure`·해제 타이머가 `applied` 가 없거나 10분 넘게 오래되면 집행기를 멈추고 `--restore`. ack 중단으로 화면 `강제 데몬 끊김` | 최대 10분 잠김. 해제 뒤에는 운영자가 다시 시작해야 강제가 돌아온다 |
| 23 | 노드 재부팅 | devtmpfs 재생성으로 ACL 소실, compute mode DEFAULT | 집행기가 부팅 초기에(docker·에이전트를 기다리지 않고) 캐시 계획으로 수 초 안에 맞춘다. 모듈 매개변수가 있으면 그 전에도 0660(잠금 쪽) | 매개변수 없으면 집행기 전까지 0666 틈. `off`·`monitor` 노드에 매개변수를 미리 깔면 반대로 수 초 잠김 → `--device-lock` 은 `warn` 직전에 |
| 24 | 계획 파일 손상·오래됨 | 중계·집행기 오판 | 임시 파일 + rename, 파싱 실패는 무시·메모리 사본. 마지막 통신(`fetched_wall_ts`) 뒤 TTL 을 넘으면 중계 통과·집행기 해제 | — |
| 25 | 경쟁: 같은 슬롯 동시 예약 | 이중 예약 | 엔진 락 + 선택적 `EXCLUDE` | — |
| 26 | 경쟁: 연장 직후 종료 | 17:59:50 연장, 18:00:00 잠금 | 마감은 최소 유예 1분 이상, 계획 갱신 5초 안. 경고는 한 번 나갈 수 있다 | 경고 오탐 |
| 27 | 폴링 부하 | 노드 수 × 1/5초 | 304·노드별 캐시·내용 해시. 20대면 초당 4요청 | 수백 대는 설계 밖 |
| 28 | 악용: 남의 이름으로 예약·취소 | 피해자 예약 소실 | 로그인 계정 + `users.account_id` 연결. 남의 예약은 403. 감사 로그 | 비밀번호 공유·계정 도용은 계정 체계의 한계 |
| 29 | 악용: 한도 우회(여러 계정) | 독점 | 계정 승인은 관리자(대기자 → 이용자), 사용자당 한도, 감사 로그 | 관리자가 두 계정을 승인하면 가능 |
| 30 | 악용: 중계 우회(진짜 소켓, docker 그룹) | L1·L2 우회 | L3 가 결과를 본다. `unverified` 는 15분 뒤 종료. 운영 권고: docker 그룹 비우고 `sudo docker` | root 급은 못 막는다 |
| 31 | 악용: 라벨·컨테이너명·이미지 조작(예약자·서비스 사칭) | 강제 면제·사칭 | 강제 신원은 launcher·실행 계정만. 서비스 면제는 검증 가능한 경우만 | 표시 소유자는 여전히 라벨을 믿는다(기존) |
| 32 | 악용: 등록 토큰(README 공개)으로 가짜 보고 | 가짜 위반으로 종료 유도 | 집행기 재검증(pid·시작 시각·부팅 ID·**그 GPU** 의 fd·loginuid/launcher)에서 걸러진다. 권고: 보고도 노드별 토큰 | 공개 API 가 pid·시작 시각을 노출하지만 GPU 결속 검사로 막는다 |
| 33 | 악용: 등록 토큰으로 계획 읽기·가짜 ack | 데몬·중계가 있는 척, 강제 상태 위조 | 계획·ack 는 기본적으로 노드 토큰만 받는다(403) | `accept_shared_token: true` 로 바꾸면 돌아온다 |
| 34 | 악용: 위조 계획(LAN 가로채기, 평문 HTTP) | ACL 개방·강제 off | 요청은 토큰을 보내지 않는 `RunBoard-HMAC` 인증, 응답은 노드 토큰 HMAC 서명. 토큰을 모르면 위조할 수 없다. 실패하면 마지막 정상 계획 유지, 사건 `plan_rejected` | 옛 에이전트의 `Bearer` 보고를 도청하면 토큰이 새므로 강제 노드는 새 에이전트여야 한다(서버가 `agent_auth: bearer` 노드의 `warn`·`enforce` 를 거절). 계획 내용 노출(예약표)은 막지 않는다. HTTPS 가 없는 기존 한계 |
| 35 | 악용·사고: `kill_group` 의 pgid 재사용 | 무고한 그룹 종료 | 발행 때의 `group_pids` 와 지금 멤버의 교집합만, 멤버마다 재검증 | — |
| 36 | 집행기의 오판 종료 | 무고한 프로세스 종료 | 재검증 4항목(어느 항목이 어긋났는지 ack 에), 보호 목록, root·그래픽·레거시 경고만, 면제, `dry_run`, `monitor`·`warn` 단계 | 재검증을 통과한 진짜 위반자만 |
| 37 | 서버 복구 직후 일괄 종료 | fail-open 동안 시작한 작업이 복구 뒤 모두 위반 | 위반 `since` 는 복구 시각부터라 유예가 보장된다. 터미널·화면 경고가 먼저 간다 | 유예 뒤에는 종료된다(의도) |
| 38 | `warn` 전환 첫날 대량 차단 | 계정 미연결·미등록 계정 사용자가 한꺼번에 막힘 | 관리 화면 `미연결 사용자 N명`·`중계 이전 컨테이너 N개` 를 노드 표와 모드 변경 확인 창에 보이고, 운영 순서(16장)는 0 이 될 때까지 `warn` 을 미루라고 권고한다(서버가 막지는 않는다). monitor 기간에 칩·`지금부터` 로 예약 습관 | 신규 구성원은 가입 → 승인 → 연결 3단계가 필요하다(관리자 안내) |
| 39 | 악용: 바이너리 이름을 `Xorg` 로 바꿔 `ignore_commands` 위장 | 보고에서 빠져 보이지 않는 GPU 사용 | 보고에서는 빠지지만 `NodeState.ignored_procs` 로 같은 판정을 받는다. 보호는 집행기가 `/proc/<pid>/exe` 실제 경로(`protect_exec_paths`)로 본다 | 화면에서는 지금처럼 숨긴다(점유 계산 제외) |
| 40 | 악용: 유예보다 짧은 주기로 프로세스 재시작 | 마감이 매번 리셋돼 종료 회피 | 위반 상태 키가 `(GPU, 행위자, 종류)` 라 `since` 가 이어지고 재시작은 반복 위반으로 세어 프로세스 그룹 종료·컨테이너 중지로 올라간다 | — |
| 41 | 악용: 중계 없이 만든 컨테이너에 `runboard.launcher=<예약자>` 라벨 | 예약자 사칭, 책임 전가 | 중계 스탬프(`runboard.stamp`, 노드 로컬 키 HMAC)를 에이전트가 검증한 `launcher_verified` 만 믿는다. 없으면 `unverified`. 키는 서버 토큰과 무관해 토큰을 바꿔도 기존 컨테이너가 깨지지 않는다 | 노드 root 가 키를 읽으면 위조할 수 있다(범위 밖) |
| 42 | 노드 Docker 불통·느림 | 컨테이너 라벨을 못 읽어 예약자 본인 컨테이너가 `unverified` 로 종료 | Docker 가 응답하지 않은(`inspected == false`) 컨테이너는 `pending` 으로 보류하고, 그런 보고가 있는 노드는 `docker_unavailable` 로 관리 화면에 보인다. 보류는 `unverified_grace_min` 까지만 | Docker 가 오래 불통이면 그 컨테이너는 `unverified` 로 종료된다(운영자가 본다) |
| 43 | 서비스 전용 GPU 에서 서비스 이름 흉내 | 면제 + 잠금 없음으로 자유 점유 | 면제 근거에서 GPU 정책을 뺐다. 검증된 서비스(실행 계정, root·`privileged_accounts` 가 띄운 컨테이너)만 면제, 나머지는 `service_gpu` 위반으로 종료 | 장치 잠금은 없으므로 L3 만 |
| 44 | 악용: `--device-cgroup-rule 'c 195:* rwm'` + 컨테이너 안 `mknod` | GPU 요청 없이 장치 전부 사용 | `dangerous()` 가 `DeviceCgroupRules`·`CapAdd MKNOD`·`/dev/dri`·major 195 장치를 거부(`privileged_accounts` 예외) | L3 는 그대로 본다 |
| 45 | 악용: cgroup 이름을 `docker-<hex>.scope` 로 꾸며 '조회 못 한 컨테이너' 로 위장 | 판정 보류(`pending`)로 L3 회피 | '없음' 응답은 `inspected: true` 라 `unverified` 위반. `pending` 도 `unverified_grace_min` 뒤에는 `unverified` | — |
| 46 | 토큰 교체 | 기존 컨테이너의 스탬프 무효 | 스탬프 키를 서버 토큰과 분리(`/etc/runboard/stamp.key`, 이전 키 보관) | — |
| 47 | 집행기 루프가 tty 쓰기·`docker stop` 에 막힘 | watchdog 재시작 반복 → StartLimit 정지 → 해제 타이머 fail-open(위반자가 유발) | 조치는 스레드로 실행, tty 는 비블로킹·타임아웃, 실행한 조치 ID 는 파일에 남겨 재시작 뒤 중복 실행 없음. 해제 사건에 StartLimit 사유를 적는다 | — |

## 16. 구현 단계와 확인 방법

| 단계 | 내용 | 확인 |
|---|---|---|
| **M0 실험** (코드 없음, GPU 노드 한 대, 관리자 수동) | '확인 필요' 항목 재현: (1) `chmod 0660` + `setfacl -m u:A:rw /dev/nvidia1`(nvidiactl 은 열어 둔 채) 뒤 사용자 A·B 로 `nvidia-smi`·`python -c "import torch; print(torch.cuda.device_count())"` — 잠긴 GPU 가 목록에서 빠지고 번호가 0 부터 다시 매겨지는지, `CUDA_VISIBLE_DEVICES=GPU-<uuid>` 가 통하는지, 오류 문구, (2) nvidiactl 까지 0660 으로 두고 그룹 밖 사용자의 동작, (3) 사용자의 `nvidia-smi`·CUDA 실행이 기존 장치 파일의 mode 를 되돌리는지(`strace -f -e trace=chmod,chown,mknod,execve` 로 nvidia-modprobe 호출 확인), `/etc/modprobe.d/runboard-nvidia.conf` + `update-initramfs` + 재부팅 뒤 반복, `nvidia-uvm*` 의 mode, (4) `nvidia-smi -c 2` 지원 여부(연구실 GPU 모델별), 기존 프로세스·Xorg 영향, (5) root 컨테이너가 호스트 ACL 을 무시하는지와 PROHIBITED 에 막히는지, (6) `nvmlDeviceGetMinorNumber` 와 `/dev/nvidiaN` 대응, MIG UUID→부모 매핑, (7) `docker run --device nvidia.com/gpu=0`·`--gpus 1`·`--gpus device=…`·`-e NVIDIA_VISIBLE_DEVICES` 의 create 본문(`socat` 으로 소켓 덤프), `DeviceRequests` 와 Env 가 다를 때 우선순위, (8) `/proc/<pid>/loginuid` 가 `sudo`·`su`·`nohup`·tmux·cron·컨테이너 안에서 어떤 값인지, (9) 디스플레이 서버·컴포지터(gdm·Xorg·gnome-shell)의 실행명·계정과 NVML 유형(G), (10) `systemctl kill -s KILL`·설정 오류 crash loop 뒤 해제 타이머가 10분 안에 푸는지 | 결과를 README_DEV 새 장의 '검증한 사실' 표로 적는다. L2 의 채택 범위, nvidiactl 처리, 메뉴얼 문구를 정한다 |
| **M1 예약 모델·API·웹** (강제 없음) | 표 6개·열 1개(`users.account_id`), `ReservationBook`, 예약·관리 API(묶음 포함), `/reservations` 화면, GPU 행 칩, 관리 탭(노드 모드·GPU 정책·점검·면제·기록), 사용자↔계정 연결. 노드 모드는 `off` 만(판정은 M2 부터) | `test_book.py`(겹침·한도·슬롯·전이·시간 경계·묶음 연장), `test_reservations_api.py`(테스트 DB: 201/409/403/422, `authorize` 로 user·admin·pending, 연결 없는 계정 422, 복원 뒤 동일), `test_policies.py`, 웹 `npm run typecheck`·빌드, headless Chrome 으로 `/reservations` 스크린샷(가짜 노드 3대 + 예약 몇 건), 수동: 두 브라우저 같은 슬롯 → 한쪽 409 |
| **M2 판정·계획·monitor** | `core/enforcement.py`, `common/enforcement.py`, 나머지 네 열(`workloads.launcher`·`launcher_verified`, `gpu_sessions.login_uid`·`login_username`), launcher 백필, `login_uid`·`login_username`·`inspected`·`launcher_verified`(에이전트·스키마·fake), `NodeState.ignored_procs`·`agent_auth`·`docker_unavailable`, 위반 뱃지·노드 강제 상태, `GET …/enforcement`(HMAC 인증·304·서명·`X-Server-Time`), `ack`, 사건 표, `token_kind()`·`verify_hmac_request()`, 보고의 HMAC 인증(reporter.py, 서버는 둘 다), 모드 `monitor` | `test_enforcement.py`: 판정 표의 모든 행(fake 보고: GPU 0·1 검증된 launcher 컨테이너 정상, GPU 2 `minsu` 호스트 `no_reservation`, GPU 3 ollama 서비스 면제(실행 계정), GPU 5 sudo root → loginuid `jihye`, GPU 6 라벨 없는 컨테이너 → `unverified`, `inspected=false` → `pending` → 유예 뒤 `unverified`, 없는 컨테이너 ID → `unverified`, 보호 계정 → 끝, 서비스 이미지 흉내 → 면제 아님, 면제 작업 → 끝, 재시작 반복 → `since` 유지, 다른 사람의 새 세션 → 새 키, 예고 1회, `ignored_procs` 판정). `test_plan.py`: 같은 입력 → 같은 version, `generated_ts` 만 다르면 304, 예약·별칭 변경 → 변경, 24시간 창, 서명 검증. `test_enforcement_api.py`: HMAC 200, 서명·본문 변조·ts·nonce 오류 401, 등록 토큰·Bearer 403, `accept_shared_token: true`, ack 반영, 다른 노드 조치 ID 거절, 사건 100건 상한. `test_ingest.py`: Bearer·HMAC 둘 다, `agent_auth`, 시계 5분 밖 재시도. 운영: 실제 노드로 2주 `monitor` → 거짓 위반을 등록 정보·면제로 0 으로 |
| **M3 집행기 (dry-run)·게이트·warn** | `enforcer.py`(HMAC 인증·ts 보정, 서명 검증, 캐시(`fetched_wall_ts`·`boot_id`), 상태 파일, `applied`, `actions-done`, 스레드 실행, ack 사건 rename 큐, watchdog), 유닛·해제 타이머, `start-agent.sh [2/5]` 스탬프 키·`[4/5]`·`[5/5]`·심볼릭 링크, `gpugate.py` + 중계 `_upstream_get` + 스탬프 라벨(키 ID) + `create/start/exec` 가로채기, 모드 `warn`(게이트·경고. L2 잠금은 M4 의 `--device-lock` 뒤부터) | `agent_gpu/tests/test_enforcer.py`: 가짜 `/dev`·NVML·`/proc` 으로 (1) 계획 → 원하는 ACL(nvidiactl 은 등록 사용자 전원·서비스 계정), (2) 창 경계 전이, (3) 재검증 4항목 각각 실패 → `skipped:<항목>`(sudo 프로세스는 loginuid 로 통과, unverified 컨테이너는 launcher null 로 통과), (4) TTL 초과 → fail-open, 304 만 받아도 유지, 재부팅 뒤 캐시 나이는 벽시계로, (5) 파일 손상, (6) 서명 불일치 → 거부, (7) 오프셋·401 ts 보정, (8) 사건 파일 rename 큐, (9) 블로킹 tty 에도 루프 1초 유지, 재시작 뒤 중복 실행 없음. `test_gpugate.py`: 파싱 표(DeviceRequests Count -1·1·2·DeviceIDs·CDI·MIG UUID·Env·Runtime·Devices·Privileged·DeviceCgroupRules·MKNOD), 결정 표(축소·거부·void·해석 불가 → 거부), exec 규칙, 임의 JSON fuzz 로 예외 없음. `test_dockerproxy.py`: start·exec 분기, 스탬프 라벨(키 ID·이전 키), 가짜 dockerd 의 inspect 응답, 조회 타임아웃 → 거부, 거부 시 403 과 upstream 미도달, 허용 시 라벨, 기존 라벨 동등 테스트 갱신. 노드 업그레이드 순서 확인: sparse-checkout 수정 → `git pull` → `start-agent.sh` → `enforcer --once`. 노드 한 대 dry-run 하루 관찰 |
| **M4 장치 잠금·compute mode** | `--device-lock`(모듈 매개변수·그룹·재부팅 창), ACL 적용(nvidiaN·nvidiactl·modeset), `--probe-compute-mode`, `--restore`, 해제 타이머, ack `modprobe` | 노드 통합(레포 밖 수동): 예약 없는 GPU 에서 CUDA 시작 → 그 GPU 가 보이지 않음, 예약 뒤 5초 안 열림(칩 `적용 대기` → 사라짐), `docker run --gpus all` 축소 라벨, `--gpus 1` 축소, 남의 GPU `--gpus device=…` 403 문구, 남의 컨테이너 exec 403, 재부팅 뒤 10초 안 잠금 복원, `systemctl stop runboard-enforcer` 10분 뒤 해제, 설정을 일부러 깨뜨린 crash loop 10분 뒤 해제, `nvidia-smi` 가 `runboard`·gdm·허용 계정으로 정상, 긴급 해제 절차 |
| **M5 종료·enforce** | `kill`(컨테이너 안 프로세스 포함)·`kill_group`(멤버 재검증)·`stop_container`, 터미널 경고, 반복 → 컨테이너 중지, 모드 `enforce` | `test_enforcer.py` 종료 순서(SIGTERM→60초→SIGKILL, 반복 → restart=no → stop, 그룹 교집합). 노드 통합: 실제 CUDA 프로세스를 예약 밖에서 띄워 경고 문구·마감·종료 확인, `sudo` 로 띄운 프로세스가 loginuid 로 종료되는지, 남의 예약 시작 → 예고 → 5분 뒤 종료, 컨테이너 안 프로세스만 죽고 컨테이너는 남는지, 가짜 보고(curl, 등록 토큰)로 만든 가짜 pid 위반이 `kill_skipped` 로 끝나는지 |
| **M6 마무리** | 노쇼·자동 연장 옵션, CLI(`enforcement off --all` 포함), README `## 예약하기`(그림 `docs/img/reservations-guide.png`, SIGTERM 핸들러로 체크포인트 저장하는 예시, dev 컨테이너 사용법: 예약 뒤 exec·예약 없이 쓰면 그 프로세스만 종료, `CUDA_VISIBLE_DEVICES` 는 UUID 로, `runboard-agent status`, sparse checkout `agent_gpu`), README_DEV 새 장 '예약과 강제' + 4·5·6(401/403 관례)·7·9·11장 보강, 그림 `docs/img/enforcement-layers.svg`·`reservation-states.svg`, 예시 yaml, 로그 표, 운영 순서, 단계별 공지 템플릿 | `test_cli.py` 확장, 문서 링크·그림 확인, `ruff check`·`ruff format --check`, 전체 `pytest`(DB 포함), 웹 빌드, 스크린샷 재촬영 |

각 단계는 `enabled: false` 로 배포해도 기존 동작이 같아야 한다는 회귀(기존 테스트 전부 통과 + 새 필드가 null/`none`/0)를 포함한다.

운영 전환 순서(노드마다):

1. M2 로 `monitor` 2주. 통과 조건: 관리 화면의 `미연결 사용자 0`, `중계 이전 컨테이너 0`(재생성 또는 면제), 거짓 `예약 위반` 0, `pending` 계정 0. 구성원 공지(예약 방법, 계정 연결 요청).
2. `auth.node_tokens` 에 그 노드의 토큰을 평문으로 적고 서버 재시작. 노드의 `agent.toml` 토큰도 같은 값으로, 에이전트는 HMAC 인증을 쓰는 새 버전으로(관리 화면 `에이전트 인증 HMAC` 확인). `start-agent.sh --device-lock` 과 재부팅(점검 예약으로 창을 잡는다).
3. `warn` 1주. 통과 조건: `enforcement_events` 의 `kill_skipped`·`acl_error`·`plan_rejected` 0, 상태 명령·403 문구에 대한 질문이 잦아들 것.
4. `enforce`. 첫 주는 관리자가 `종료` 사건을 매일 본다.

## 17. 알려진 한계와 열린 질문

### 한계

- `docker` 그룹은 사실상 root 라 작정한 우회(진짜 소켓, `-v /:/host`)는 막지 못한다. L1 이 뻔한 길을 막고 기록하며, L3 가 결과(GPU 프로세스)를 본다. 운영 권고는 사용자를 docker 그룹에서 빼고 `sudo docker` 를 쓰게 하는 것이다.
- 호스트 root(로그인 세션 없는 시스템 프로세스)와 그래픽 프로세스는 경고만 한다. 관리자의 일이다.
- 무단 사용은 최악 `보고 1초 + tick 10초 + 폴링 5초 + 유예 + 60초` 동안 이어진다. 유예를 줄이면 오탐 종료 위험이 늘어난다.
- 위반 상태는 메모리뿐이라 서버가 재시작하면 유예가 처음부터 다시 센다(사용자에게 유리한 쪽).
- L2 는 컨테이너 root·이미 열린 fd·MIG 를 막지 못한다. compute mode 는 모델별 지원이 다르다. M0 결과에 따라 L2 의 범위가 정해진다.
- 알림은 터미널 메시지·상태 명령·화면 뱃지뿐이다. `nohup`·tmux 로 띄우고 자리를 비운 사람, Jupyter 커널(터미널 없음)에는 닿지 않는다. `users.email`·`slack_id` 가 저장만 되는 기존 한계와 같다.
- HTTP 평문이라는 기존 한계를 공유한다. 강제 경로는 토큰을 보내지 않는 HMAC 인증과 응답 서명으로 위조를 막지만, 예약표·허용 계정이 보이는 것은 막지 않는다. 옛 에이전트의 `Bearer` 보고를 도청하면 토큰이 새므로 강제 노드는 새 에이전트여야 한다. 완전한 해결은 HTTPS 다.
- `warn`·`enforce` 노드에서는 등록되지 않은 Linux 계정이 NVML·CUDA 를 전혀 쓸 수 없다(nvidiactl 이 등록 사용자에게만 열린다). 등록되지 않은 계정은 예약도 할 수 없으므로 받아들인다.
- 남의 컨테이너에 exec 를 막으므로 한 컨테이너를 여럿이 쓰는 협업은 되지 않는다(`co_users` 가 생기면 그 계정들을 launcher 와 같이 본다).
- 표시 소유자(`core/owner.py`)와 강제 신원이 다를 수 있다. 화면은 둘을 함께 보여 주고 문서에 적는다.
- 서버가 오래 죽으면 기존 예약자 외에는 TTL(6시간) 동안 새 작업을 못 한다. 긴급 해제는 노드마다 손으로 한다.
- 노드가 수백 대면 5초 폴링·내용 해시 캐시로는 부족하다(설계 밖).

### 열린 질문 (연구실이 정할 것)

| 질문 | 기본값 | 대안 |
|---|---|---|
| 끝난 예약을 자동 연장할지 | 끔(10분 유예 뒤 종료) | `auto_extend_when_free: true` — 비어 있는 GPU 의 작업은 다음 사람이 예약할 때까지 살린다. 밤새 한 사람이 이어 쓰는 공정성 문제 |
| 서버 불통 때 fail-open 까지의 시간 | 6시간 | 24시간(예약 보호 우선) 또는 1시간(가용성 우선). 긴급 해제 절차가 있으므로 짧아도 된다는 쪽과, 주말 장애 때 예약을 지켜야 한다는 쪽 |
| 노쇼 자동 해제 | 끔 | `no_show_release_min: 60` — 긴 예약의 준비 시간을 침범할 수 있다 |
| 유예 길이 | 5·10·10·15분, SIGTERM 뒤 60초 | 더 짧게(엄격) 또는 더 길게(체크포인트 저장 시간). SIGTERM 대기는 모델 크기에 따라 120초 |
| 호스트 root·그래픽 프로세스 | 경고만 | `kill` |
| `--gpus all`·`--gpus N` 축소 | 켬 | 거부하고 `--gpus device=…` 를 요구(조용한 축소가 DDP 를 혼란스럽게 할 수 있다) |
| 남의 컨테이너 exec | 거부 | 허용하고 책임을 launcher 에 둔다(사칭 위험), 또는 `co_users` |
| 보고(`/api/v1/report`)도 노드 토큰·HMAC 인증만 받을지 | 등록 토큰·`Bearer` 허용(기존 호환) | `auth.shared_token` 을 비우고 노드마다 토큰 + 새 에이전트만. README 의 설치 안내가 바뀐다 |
| 주간 GPU 시간 할당량·요일 규칙 | 없음(개수 한도만) | 사용자별 주간 상한, 주말 장시간 허용 |
| 함께 쓰는 사람(`co_users`), 반복 예약, 우선순위(선점) | 없음 | 행에 열을 더하는 정도로 확장 가능 |
| 멀티노드 예약을 한 요청으로 | 노드 하나 | — |
| 알림(메일·Slack) | 없음 | `enforcement_events` 의 `warned` 를 훅으로 쓸 수 있다 |
| 지난 예약·사용 통계 화면 | 없음(DB 에만) | 예약 데이터가 생기면 쉽다 |
| `EXCLUDE` 제약 | 메모리 검사만 | DB 계정에 `CREATE EXTENSION btree_gist` 권한이 있으면 덤으로 |

### M0 에서 확정할 기술 주장

| 주장 | 쓰인 곳 | 틀리면 |
|---|---|---|
| 사용자 공간(libcuda·NVML·X)이 장치 파일이 이미 있을 때도 `nvidia-modprobe` 를 불러 mode 를 되돌리는지, 그 시점 | L2 | 되돌리지 않으면 모듈 매개변수 없이 ACL 만으로 충분. 되돌리면 매개변수 + 1초 보정 |
| `NVreg_DeviceFileMode`·`GID` 가 `nvidia-uvm*` 에는 적용되지 않는다 | L2 흐름 5 | 적용되면 uvm 에도 허용 계정 ACL |
| `/dev/nvidiaN` 만 막히면 CUDA 도 NVML 처럼 접근 가능한 GPU 만 열거하고 0 부터 번호를 매긴다. `CUDA_VISIBLE_DEVICES=GPU-<uuid>` 가 통한다 | L2 UX, 메뉴얼 | 전체 실패면 메뉴얼·경고 문구 수정, 심하면 `device_lock: false` 로 L1·L3 운영 |
| compute mode PROHIBITED 지원(모델별), 기존 컨텍스트·그래픽 무관 | L2 보조 | 미지원 GPU 자동 건너뜀. 그래픽 영향이면 끔 |
| 컨테이너는 호스트 장치 ACL 과 무관하고 PROHIBITED 에는 막힌다 | L1·L2 보조 | 무관하지 않으면 L2 가 컨테이너까지 막는다(더 좋다) |
| `DeviceRequests` 와 `NVIDIA_VISIBLE_DEVICES` 가 다를 때 우선순위, CDI 모드에서 Env 의 의미 | L1 | 게이트가 둘을 모두 덮어쓰므로 영향 작음 |
| `/proc/<pid>/loginuid` 가 tmux·nohup·cron·컨테이너 안에서 갖는 값 | 강제 신원 | 없으면 `exec_username` 으로 떨어진다 |
| 디스플레이 서버·컴포지터의 실행 파일 경로·계정·NVML 유형 | `protect_exec_paths`, G 처리 | 목록 보강 |
| `EXCLUDE … numrange(start_ts::numeric, …)` DDL 과 확장 권한 | 데이터 모델 | 메모리 검사만 |
| 해제 타이머가 SIGKILL·OOM·crash loop 뒤에도 동작 | 집행기 안전장치 | `applied` 표식 조건을 조정 |

## 18. 대안 비교

| 대안 | 장점 | 단점 | 결정 |
|---|---|---|---|
| Slurm 등 작업 스케줄러 도입 | 검증된 할당·강제 | 사용 방식이 바뀐다(`srun`), 대화형·컨테이너 작업과 맞지 않다, RunBoard 가 보는 사실과 별개 체계 | 기각. 예약은 사람이 시간을 고르는 것 |
| 종료만(L3 만) | 단순 | 시작한 뒤에야 알게 되어 몇 분간 남의 GPU 를 쓰고 경험이 나쁘다 | 기각. 예방 층을 겹친다 |
| 예방만(L1+L2) | 종료라는 되돌릴 수 없는 행동이 없다 | restart·`sudo`·fd 유지·진짜 소켓을 못 막는다 | 기각. L3 가 최종 보장 |
| compute mode 중심 | 신원 무관으로 모든 경로를 막는다 | 예약 시간엔 풀어야 해서 사람을 못 가린다, 모델별 지원 차이 | 보조 층(옵션) |
| systemd `DeviceAllow`/cgroup | 커널 수준 | allowlist 라 세션의 다른 장치까지 막힌다, 컨테이너는 못 고친다 | 기각 |
| 보고 응답(204 → 200)에 계획 싣기 | 엔드포인트가 늘지 않는다 | 비root 에이전트가 집행할 수 없어 root 데몬에 넘기는 통로가 또 필요하고, 유휴 보고는 30초라 늦다 | 기각. 집행기가 따로 폴링 |
| 서버→노드 push(SSH·HTTP) | 즉시 | 노드가 포트를 열거나 서버가 노드 자격 증명을 가져야 한다 | 기각. 노드는 inbound 없음 |
| 노드가 직접 판정 | 서버 장애에 강하다 | 소유자·등록 정보·예약이 서버에만 있다. 로직이 둘로 갈라진다 | 기각. 노드는 재검증만 |
| 중계가 서버를 직접 폴링 | 데몬 하나 | root 중계의 네트워크 노출, 두 데몬이 각자 폴링 | 기각. 집행기가 쓴 파일을 중계가 읽는다 |
| 계획을 서명 없이 평문으로 | 단순 | LAN 가로채기로 강제를 끄거나 ACL 을 열 수 있다 | 기각. 노드 토큰 HMAC 서명 |
| 토큰을 `Bearer` 로 보내면서 응답만 서명 | 바꿀 코드가 적다 | 같은 채널에서 키가 새므로 능동 MITM 에 서명이 무력하다 | 기각. 요청도 HMAC 인증(토큰 비전송) |
| 계획 TTL 을 계획 생성 시각 기준으로 | 단순 | 304 만 받는 조용한 노드가 서버가 멀쩡한데 fail-open 된다 | 기각. 마지막 통신 시각 기준 |
| 로그인 없이 '내 이름 선택 + PIN' | 계정 체계 없이도 된다 | 자기 선언이라 남의 이름으로 예약·취소 가능 | 기각. 계정 체계가 들어왔다 |
| 컨테이너 위반은 바로 `docker stop` | 단순, 작업 단위와 일치 | 몇 달 쓰는 dev 컨테이너(Jupyter·VS Code 서버)가 통째로 멈추고 restart 정책이 바뀐다 | 기각. GPU 프로세스 먼저, 반복이면 중지 |
| 서비스 면제를 표시 분류(`shared_service`) 그대로 | 단순 | 컨테이너명·이미지 패턴은 사용자가 흉내 낼 수 있어 L3 최종 보장이 깨진다 | 기각. 검증 가능한 서비스만 |
| 남의 컨테이너 exec 허용 | 협업 편의 | 남의 신원으로 GPU 를 쓰고 책임이 전가된다 | 기각(기본). `co_users` 로 다시 본다 |
| 노드 단위 예약 | 단순 | GPU 가 남는다 | 기각. GPU 한 장 단위 + 묶음 |
| 예약 한 행에 `gpu_uuids` JSON | 행이 적다 | 겹침 검사·일부 취소·GPU 교체가 복잡 | 기각. GPU 마다 행 + `group_id` |
| 슬롯마다 한 행(`reservation_slots` PK 로 겹침 방지) | 확장 없이 DB 가 겹침을 막는다 | 쓰기가 늘고 길이 변경이 번거롭다 | 기각. 엔진 락 + 선택적 `EXCLUDE` |
| 노드 모드를 `runboard.yaml` 에 | 설정이 한곳 | 바꿀 때마다 재시작, 관리 화면에서 못 바꾼다 | 기각. DB `node_policies` |
| 위반 상태 영속화 | 재시작 뒤에도 유예가 이어진다 | 복잡. 사용자에게 불리한 쪽으로 틀릴 수 있다 | 기각. 메모리만 |
| 에이전트를 root 로 올려 집행도 맡기기 | 프로세스 하나 | 수집기의 공격 면이 커진다. '사실만 보낸다' 역할이 섞인다 | 기각. 집행기 분리 |
