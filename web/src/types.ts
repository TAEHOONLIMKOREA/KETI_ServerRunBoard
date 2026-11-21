// server/runboard_server/views.py 와 1:1 로 맞춘다.

export type ConnStatus = "online" | "delayed" | "offline";
export type Occupancy = "free" | "occupied" | "service";
export type Activity = "active" | "low" | "unknown";
export type Health = "ok" | "temp_warn" | "collect_error";
export type Color = "gray" | "green" | "blue" | "yellow" | "red" | "orange";
export type WorkloadType = "personal" | "container" | "shared_service";
export type WorkloadStatus = "active" | "unknown" | "ended";

export interface ReportError {
  scope: string;
  item: string;
  code: string;
  message: string | null;
}

export interface WorkloadOnGpu {
  workload_id: string;
  name: string;
  type: WorkloadType;
  owner: string | null;
  owner_display: string | null;
  owner_source: string;
  owner_slot: number | null;
  service_name: string | null;
  project: string | null;
  status: WorkloadStatus;
  started_ts: number;
  elapsed_s: number;
  mem_used_mb: number | null;
  util_sm: number | null;
  gpu_count: number;
  pids: number[];
  exec_username: string | null;
  container_name: string | null;
  cmdline: string;
}

export interface Gpu {
  index: number;
  uuid: string;
  name: string;
  mem_total_mb: number;
  mem_used_mb: number | null;
  util_gpu: number | null;
  util_mem: number | null;
  temp_c: number | null;
  power_w: number | null;
  power_limit_w: number | null;
  mig_enabled: boolean;
  occupancy: Occupancy;
  activity: Activity;
  health: Health;
  color: Color;
  badges: string[];
  workloads: WorkloadOnGpu[];
}

export interface Node {
  key: string;
  display_name: string;
  hostname: string;
  node_id: string | null;
  ip: string | null;
  conn_status: ConnStatus;
  last_received_ts: number;
  last_measured_ts: number;
  age_s: number;
  report_interval_s: number | null;
  boot_id: string;
  driver_version: string | null;
  cuda_version: string | null;
  agent_version: string;
  cpu_percent: number | null;
  mem_used_mb: number | null;
  mem_total_mb: number | null;
  clock_skew_s: number;
  clock_skew_flag: boolean;
  errors: ReportError[];
  gpu_count: number;
  free_gpu_count: number;
  gpus: Gpu[];
  access: AccessLevel; // 이 노드에 대한 내 수준. 터미널 버튼은 use 일 때만
  port_count: number | null; // 지금 밖에 연 포트 수. null 이면 포트를 읽지 않는 노드
  ports_read_ts: number | null; // 포트를 마지막으로 읽은 시각
  ports: PortRow[] | null; // 노드 상세에서만
  ports_errors: ReportError[]; // Docker·듣는 포트를 읽다 난 오류 (노드 상세에서만)
}

export type NodeKind = "gpu" | "storage";

// 서버별 포트 현황 (/api/v1/ports, 노드 상세의 ports). server/runboard_server/ports.py 와 맞춘다.

/** 포트 표의 한 줄. 같은 포트의 IPv4·IPv6 와 이어진 번호는 화면이 묶는다 (ports.ts). */
export interface PortRow {
  address: string; // 묶인 주소. 0.0.0.0·:: 는 모든 주소
  port: number; // 호스트 포트
  protocol: string;
  scope: "external" | "local"; // external: 그 서버가 있는 망에서 닿는다, local: 그 서버 안에서만
  source: "container" | "host"; // 컨테이너가 연 포트 / 컨테이너가 아닌 프로세스가 듣는 포트
  stopped: boolean; // 멈춘 컨테이너가 잡아 둔 포트 (지금은 닫혀 있다)
  container_id: string | null;
  container_name: string | null;
  image: string | null;
  state: string | null;
  container_port: number | null;
  network_mode: string | null;
  compose_project: string | null;
  compose_service: string | null;
  launcher: string | null;
  owner: string | null;
  owner_display: string | null;
  owner_source: "label" | "launcher" | "container_rule" | "service" | "account" | "none";
  user: string | null; // 듣는 프로세스의 계정
  pid: number | null;
  command: string | null; // 듣는 프로세스의 이름
}

export interface PortNode {
  kind: NodeKind;
  key: string;
  display_name: string;
  hostname: string;
  ip: string | null;
  conn_status: ConnStatus;
  collected: boolean; // 포트 스냅숏이 있는가. 없으면 옛 에이전트이거나 아직 읽지 않았다
  read_ts: number | null;
  errors: ReportError[];
  port_count: number;
  ports: PortRow[];
}

export interface PortsOut {
  generated_ts: number;
  nodes: PortNode[]; // GPU 노드(대시보드 순서) 다음에 스토리지 노드
}

/** 노드에 대한 내 수준 (server/runboard_server/access.py). view 는 보기만, use 는 터미널도 연다. */
export type AccessLevel = "view" | "use";

/** 노드를 배정한 그룹 하나 (관리용 노드 목록). */
export interface NodeGroup {
  id: number;
  name: string;
  level: AccessLevel;
}

/** 관리용 노드 목록 한 줄 (/api/v1/admin/nodes, runboard-server nodes list). GPU 는 수만. GPU 노드 다음에 스토리지 노드. */
export interface NodeBrief {
  kind: NodeKind; // 식별자는 종류가 다르면 겹칠 수 있다. 관리 API 는 ?kind= 로 가린다
  key: string;
  display_name: string;
  hostname: string;
  node_id: string | null;
  seq: number | null; // 처음 본 순서. 목록은 이 순서
  ip: string | null;
  gpu_count: number;
  conn_status: ConnStatus;
  last_received_ts: number;
  age_s: number;
  // 터미널 접속 정보 (DB 없이 돌면 늘 null)
  ssh_host: string | null; // 관리자가 정한 SSH 주소. null 이면 보고된 IP
  ssh_port: number | null; // 관리자가 정한 포트. null 이면 22
  ssh_fingerprint: string | null; // 등록한 호스트 키 지문 (SHA256:…). null 이면 등록 전
  groups: NodeGroup[]; // 이 노드를 배정한 그룹. 비면 미배정 (관리자만 본다)
}

// 노드 터미널 (/api/v1/terminal). server/runboard_server/terminal/target.py, api/terminal.py 와 맞춘다.

/** 터미널 창이 먼저 읽는 접속 대상. 열 수 없으면 available false 와 그 까닭. */
export interface TerminalTarget {
  kind: NodeKind;
  key: string;
  display_name: string;
  host: string | null; // 관리자 주소, 없으면 보고된 IP. 쓸 수 있는 주소가 없으면 null
  port: number;
  fingerprint: string | null; // 등록한 호스트 키 지문
  available: boolean;
  reason: string | null;
}

/** 터미널 WebSocket 의 서버 → 브라우저 글자 메시지. 바이너리 프레임은 터미널 출력이다. */
export type TerminalMessage =
  | { type: "status"; state: "connecting" }
  | { type: "status"; state: "connected"; host: string; port: number; username: string; fingerprint: string }
  | { type: "error"; message: string }
  | { type: "exit"; status: number | null };

export interface Summary {
  nodes: number;
  nodes_offline: number;
  gpus: number;
  gpus_free: number;
  gpus_unknown_owner: number;
  workloads: number;
}

export type NoticeLevel = "info" | "warning";

/** 헤더 아래 공지 한 줄. */
export interface Notice {
  id: number;
  text: string;
  level: NoticeLevel;
  until: number | null; // epoch 초. 지나면 내려간다. null 이면 지울 때까지
}

export interface Overview {
  generated_ts: number;
  summary: Summary;
  nodes: Node[];
  notices: Notice[]; // 기한 전인 것만. 주의가 먼저, 같은 수준은 먼저 등록한 것부터
}

export interface Session {
  id: string;
  node: string;
  gpu_uuid: string;
  gpu_index: number | null;
  pid: number;
  proc_start_ts: number | null;
  exec_username: string | null;
  exec_uid: number | null;
  cmdline: string;
  proc_type: string;
  status: WorkloadStatus;
  start_ts: number;
  last_seen_ts: number;
  end_ts: number | null;
  ended_reason: string | null;
  unknown_seconds: number;
  mem_used_mb: number | null;
  mem_max_mb: number;
  mem_gb_hours: number;
  util_sm: number | null;
  util_avg: number | null;
}

export interface Workload {
  id: string;
  key: string;
  node: string;
  node_display: string;
  type: WorkloadType;
  name: string;
  owner: string | null;
  owner_display: string | null;
  owner_source: string;
  service_name: string | null;
  project: string | null;
  job: string | null;
  container_id: string | null;
  container_name: string | null;
  image: string | null;
  status: WorkloadStatus;
  first_seen: number;
  last_seen: number;
  started_ts: number;
  elapsed_s: number;
  gpu_uuids: string[];
  gpu_indexes: number[];
  sessions: Session[];
}

export interface WorkloadsOut {
  generated_ts: number;
  workloads: Workload[];
}

export interface User {
  username: string | null;
  display_name: string;
  registered: boolean;
  color_slot: number | null;
  workloads: number;
  gpus: number;
  mem_used_mb: number;
  nodes: string[];
  unknown_sessions: number;
}

export interface UsersOut {
  generated_ts: number;
  users: User[];
}

export interface UserDetail {
  generated_ts: number;
  user: User;
  workloads: Workload[];
}

export const UNKNOWN_USER = "_unknown";

// 이력 (/api/v1/nodes/{key}/history, /api/v1/gpus/{uuid}/history)

export type HistoryRange = "24h" | "7d";
export type HistoryStep = "raw" | "5m" | "1h";

/** ts 는 구간 시작(원본은 측정 시각). 데이터가 없는 칸은 값이 전부 null 이다. */
export interface HistoryPoint {
  ts: number;
  util_avg: number | null;
  util_max: number | null;
  mem_avg_mb: number | null;
  mem_max_mb: number | null;
  temp_max: number | null;
  power_avg: number | null;
  occupied_ratio: number | null; // 열린 세션이 있던 샘플의 비율 0~1
}

export interface GpuHistory {
  gpu_uuid: string;
  step: HistoryStep;
  points: HistoryPoint[]; // 데이터가 있는 점만, 시각 순
}

export interface GpuSeries {
  uuid: string;
  index: number;
  name: string;
  mem_total_mb: number;
  points: HistoryPoint[];
}

export interface NodeHistory {
  key: string;
  display_name: string;
  range: HistoryRange;
  step_s: number; // 24h 는 300 (288점), 7d 는 3600 (168점)
  from_ts: number; // 첫 점의 구간 시작
  to_ts: number; // 마지막 점의 구간 끝. 집계가 끝난 구간까지만
  gpus: GpuSeries[]; // index 순. 점은 빈 칸 없는 고정 격자
}

// 로그인 계정 (/api/v1/auth, /api/v1/admin/accounts). server/runboard_server/api/accounts.py 와 맞춘다.

export type Role = "pending" | "user" | "admin";

export interface Account {
  id: number;
  login_id: string; // 영문 소문자로 저장된다
  name: string;
  affiliation: string; // 소속
  email: string | null;
  role: Role;
  created_ts: number;
  approved_ts: number | null;
  approved_by: string | null; // 승인한 관리자의 아이디
  last_login_ts: number | null;
}

/** 관리 화면의 계정 한 줄 (/api/v1/admin/accounts). */
export interface AdminAccount extends Account {
  group_ids: number[]; // 든 그룹 ('전체' 는 빼고)
}

/** 지금 로그인한 계정 (/api/v1/auth/me). */
export interface Me extends Account {
  pending_count: number | null; // 가입 신청 대기 수. 관리자에게만 숫자
  unassigned_count: number | null; // 어느 그룹에도 없는 노드 수. 관리자에게만 숫자
  groups: { id: number; name: string }[]; // 내가 든 그룹 ('전체' 는 빼고)
  linked_user: { username: string; display_name: string | null } | null; // 내 계정에 연결된 등록 사용자
}

/** 로그인·가입 응답. token 은 Authorization: Session <token> 으로 보낸다. */
export interface LoginOut {
  account: Account;
  token: string;
}

export interface SignupFields {
  login_id: string;
  password: string;
  name: string;
  affiliation: string;
  email: string | null;
}

export interface ProfileFields {
  name: string;
  affiliation: string;
  email: string | null;
}

/** 관리자의 계정 수정. 보낸 필드만 바뀐다. */
export interface AccountPatch {
  role?: Role;
  name?: string;
  affiliation?: string;
  email?: string | null;
  group_ids?: number[]; // 든 그룹 전부 ('전체' 는 빼고)
}

// 스토리지 (/api/v1/storage). server/runboard_server/storage/views.py 와 맞춘다.
// 바이트는 정수, 속도는 바이트/초다. 사용률은 df 처럼 used/(used+free)·100 이다 (예약 블록은 빠진다).

export type StorageHealth = "ok" | "warn" | "crit";

/** 카드의 용량 한 줄: ZFS 가 아닌 볼륨 하나 또는 ZFS 풀 하나. */
export interface StorageCapacity {
  id: string; // 볼륨은 마운트 위치, ZFS 풀은 "zfs:<풀>". 이력의 용량 행 id 와 같다
  label: string; // 마운트 위치 또는 풀 이름
  kind: "volume" | "zfs_pool";
  device: string; // 볼륨은 장치(/dev/md0), ZFS 풀은 풀 이름
  fstype: string;
  used_bytes: number;
  free_bytes: number;
  size_bytes: number; // used + free
  used_pct: number;
  inodes_pct: number | null; // 볼륨만
  readonly: boolean;
  health: StorageHealth;
}

/** 컨테이너가 호스트에 연 포트 하나 (docker run -p). 멈춘 컨테이너는 다시 시작하면 묶을 포트다. */
export interface PortBinding {
  host_ip: string; // 0.0.0.0·:: 는 모든 주소
  host_port: number;
  container_port: number;
  protocol: "tcp" | "udp" | "sctp";
}

export interface ContainerMount {
  type: string | null; // bind·volume·tmpfs
  source: string | null; // 호스트 경로
  destination: string; // 컨테이너 안 경로
  name: string | null; // 볼륨 이름
  readonly: boolean;
}

/** 스토리지 노드의 컨테이너 한 줄. 시각은 에이전트 시계의 epoch 초다. */
export interface StorageContainer {
  id: string;
  name: string;
  image: string;
  state: string; // created·running·paused·restarting·removing·exited·dead
  network_mode: string | null;
  compose_project: string | null;
  compose_service: string | null;
  labels: Record<string, string>; // runboard. 라벨만
  ports: PortBinding[];
  health: "starting" | "healthy" | "unhealthy" | null; // HEALTHCHECK 결과
  created_ts: number | null;
  started_ts: number | null;
  finished_ts: number | null;
  exit_code: number | null;
  oom_killed: boolean | null;
  restart_count: number | null;
  restart_policy: string | null;
  mounts: ContainerMount[];
  cpu_pct: number | null; // 코어 하나 = 100 (docker stats 와 같다)
  mem_used_bytes: number | null;
  mem_limit_bytes: number | null; // null = 한도 없음 또는 모름
  read_bps: number | null;
  write_bps: number | null;
  launcher: string | null; // 만든 계정 (runboard.launcher)
  watched: boolean; // 감시 대상. 멈추면 컨테이너 중지
  restarts_recent: number; // 최근 10분 동안 늘어난 재시작 횟수
  flags: string[]; // 컨테이너 중지·재시작 반복·컨테이너 이상·메모리 부족 종료
  level: StorageHealth;
}

/** 카드의 컨테이너 한 줄. 실행 중이 아닌 것은 모두 중지로 센다. */
export interface StorageContainerSummary {
  total: number;
  running: number;
  stopped: number;
  watched: number;
  watched_down: number; // 감시 대상 중 실행 중임을 확인하지 못한 수
  flagged: number;
}

export interface DockerInfo {
  version: string | null;
  api_version: string | null;
  images_bytes: number | null;
  containers_bytes: number | null; // 컨테이너의 쓰기 층
  volumes_bytes: number | null;
  build_cache_bytes: number | null;
  df_measured_ts: number | null; // 디스크 사용량을 잰 시각
}

/** 볼륨 표의 한 줄 (ZFS 데이터셋 포함). */
export interface StorageVolume {
  mount: string;
  device: string; // ZFS 는 데이터셋 이름 (tank/data)
  fstype: string;
  total_bytes: number; // 예약 블록까지 든 전체
  used_bytes: number;
  free_bytes: number; // 일반 계정이 쓸 수 있는 남은 용량 (df 의 Avail)
  inodes_total: number | null;
  inodes_used: number | null;
  readonly: boolean;
  used_pct: number;
  inodes_pct: number | null;
  health: StorageHealth;
  containers: string[]; // 이 볼륨의 경로를 마운트한 컨테이너 (노드 상세에서만)
}

export interface StorageDisk {
  name: string;
  model: string | null;
  serial: string | null;
  size_bytes: number | null;
  rotational: boolean | null; // true = HDD, false = SSD·NVMe
  read_bps: number | null;
  write_bps: number | null;
  read_iops: number | null;
  write_iops: number | null;
  busy_pct: number | null;
  temp_c: number | null;
  smart_health: "passed" | "failed" | null;
  power_on_hours: number | null;
  reallocated_sectors: number | null; // ATA 5
  pending_sectors: number | null; // ATA 197
  media_errors: number | null; // NVMe
  health: StorageHealth;
}

/** 소프트웨어 RAID(md) 하나나 ZFS 풀 하나. */
export interface StorageArray {
  name: string;
  kind: "md" | "zfs";
  level: string | null; // RAID 수준 (raid6, raidz2, mirror…)
  state: string; // md: degraded·clean…, zfs: ONLINE·DEGRADED…
  healthy: boolean;
  size_bytes: number | null;
  used_bytes: number | null;
  devices: string[];
  failed_devices: string[];
  sync_action: string | null; // resync·recovery·check·repair·reshape·scrub·resilver
  sync_pct: number | null;
  health: StorageHealth;
}

export interface StorageNet {
  name: string;
  rx_bps: number | null;
  tx_bps: number | null;
  speed_mbps: number | null;
  up: boolean | null;
}

/** 설정한 디렉터리의 사용량 (du). 오래 걸려 따로 재므로 잰 시각이 있다. */
export interface StorageDir {
  path: string;
  used_bytes: number | null;
  measured_ts: number | null;
  error: string | null;
}

export interface StorageNode {
  kind: "storage";
  key: string;
  display_name: string;
  hostname: string;
  node_id: string | null;
  ip: string | null;
  conn_status: ConnStatus;
  last_received_ts: number;
  last_measured_ts: number;
  age_s: number;
  report_interval_s: number | null;
  clock_skew_s: number;
  clock_skew_flag: boolean;
  boot_id: string;
  agent_version: string;
  os: string | null;
  kernel: string | null;
  uptime_s: number | null;
  cpu_percent: number | null;
  load_1m: number | null;
  mem_used_mb: number | null;
  mem_total_mb: number | null;
  size_bytes: number; // 용량 행 합계
  used_bytes: number;
  free_bytes: number;
  used_pct: number | null;
  read_bps: number | null; // 디스크 합
  write_bps: number | null;
  rx_bps: number | null; // NIC 합
  tx_bps: number | null;
  health: StorageHealth;
  badges: string[];
  errors: ReportError[];
  capacity: StorageCapacity[]; // 볼륨(보고 순서) 다음에 ZFS 풀
  volumes: StorageVolume[];
  disks: StorageDisk[];
  arrays: StorageArray[];
  nets: StorageNet[];
  dirs: StorageDir[];
  container_summary: StorageContainerSummary | null; // null = 컨테이너를 수집하지 않는 노드
  containers: StorageContainer[] | null; // 노드 상세에서만. 개요에서는 null
  watched_missing: string[]; // 감시 대상인데 목록에 없는 이름 (노드 상세에서만)
  docker: DockerInfo | null;
  port_count: number | null; // 지금 밖에 연 포트 수. null 이면 포트를 읽지 않는 노드
  ports_read_ts: number | null;
  ports: PortRow[] | null; // 노드 상세에서만
  access: AccessLevel; // 이 노드에 대한 내 수준. 터미널 버튼은 use 일 때만
}

/** 끊긴 노드도 마지막 값으로 센다. */
export interface StorageSummary {
  nodes: number;
  nodes_offline: number;
  nodes_warn: number;
  nodes_crit: number;
  size_bytes: number;
  used_bytes: number;
  free_bytes: number;
}

export interface StorageOverview {
  generated_ts: number;
  summary: StorageSummary;
  nodes: StorageNode[]; // 처음 본 순서
  notices: Notice[]; // GPU overview 의 notices 와 같은 목록
}

/** 이력 칸 하나. 칸의 마지막 값이고 데이터가 없는 칸은 값이 전부 null 이다. */
export interface StorageCapacityPoint {
  ts: number;
  used_bytes: number | null;
  free_bytes: number | null;
  size_bytes: number | null;
  used_pct: number | null;
}

export interface StorageCapacitySeries {
  id: string; // StorageCapacity.id
  label: string;
  points: StorageCapacityPoint[];
}

/** 칸의 평균 속도 (바이트/초). */
export interface StorageIoPoint {
  ts: number;
  read_bps: number | null;
  write_bps: number | null;
  rx_bps: number | null;
  tx_bps: number | null;
}

export interface StorageHistory {
  key: string;
  display_name: string;
  range: HistoryRange;
  step_s: number; // 24h 는 300 (288점), 7d 는 3600 (168점)
  from_ts: number;
  to_ts: number;
  capacity: StorageCapacitySeries[]; // 기간 안에 샘플이 있는 용량 행만, id 순. 점은 빈 칸 없는 고정 격자
  io: StorageIoPoint[]; // 노드 전체. 고정 격자
}

// 관리 API (/api/v1/admin). server/runboard_server/registry.py 와 맞춘다.

export interface UserFields {
  display_name: string | null;
  email: string | null;
  slack_id: string | null;
  aliases: string[];
}

export interface AdminUser extends UserFields {
  username: string;
  account_id?: number | null; // 연결된 로그인 계정. 만들거나 고칠 때 보낸 값은 쓰지 않는다 (linkUserAccount 로만)
}

// 서버별 권한 (/api/v1/admin/groups). server/runboard_server/access.py 와 맞춘다.

export interface GroupNode {
  kind: NodeKind;
  key: string;
  level: AccessLevel;
}

export interface GroupFields {
  name: string;
  note: string | null;
}

export interface Group extends GroupFields {
  id: number;
  builtin: boolean; // '전체' 그룹. 승인된 계정 모두가 구성원이다
  created_ts: number;
  member_ids: number[]; // '전체' 그룹은 비어 있다
  nodes: GroupNode[];
}

export interface ServiceFields {
  name: string;
  match_exec_account: string | null;
  match_container_pattern: string | null;
  match_image_pattern: string | null;
  owner: string | null;
  idle_exempt: boolean;
}

export interface ServiceEntry extends ServiceFields {
  id: number;
}

// 공지 (/api/v1/admin/notices). server/runboard_server/notices.py 와 맞춘다.

export interface NoticeFields {
  text: string; // 한 줄, 200자 이하
  level: NoticeLevel;
  until: number | null; // epoch 초. 지난 시각이면 바로 내려간다
}

export interface NoticeEntry extends NoticeFields {
  id: number;
  created_ts: number; // 등록 시각. 고쳐도 바뀌지 않는다
}
