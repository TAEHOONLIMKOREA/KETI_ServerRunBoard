import type { AccessLevel, ConnStatus, HistoryRange, NodeKind, NoticeLevel, Role, StorageHealth, WorkloadType } from "./types";

export function fmtElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m`;
  return `${s}s`;
}

export function fmtAgo(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}초 전`;
  if (s < 3600) return `${Math.floor(s / 60)}분 전`;
  if (s < 86400) return `${Math.floor(s / 3600)}시간 전`;
  return `${Math.floor(s / 86400)}일 전`;
}

export function fmtGb(mb: number | null | undefined, digits = 1): string {
  if (mb === null || mb === undefined) return "—";
  return `${(mb / 1024).toFixed(digits)} GB`;
}

export function fmtMemPair(used: number | null, total: number): string {
  const u = used === null ? "—" : (used / 1024).toFixed(0);
  return `${u} / ${(total / 1024).toFixed(0)} GB`;
}

/** 메모리 사용 비율(%). 사용량을 모르거나 전체가 0 이면 null */
export function memPct(used: number | null, total: number): number | null {
  return used === null || total <= 0 ? null : Math.round((used / total) * 100);
}

export function fmtPct(v: number | null | undefined): string {
  return v === null || v === undefined ? "—" : `${v}%`;
}

// 스토리지 용량은 fmtGb 처럼 2진 단위다 (df -h 와 같이 1 KB = 1024 B). 100 이상은 정수, 아래는 소수 한 자리.
const BYTE_UNITS = ["B", "KB", "MB", "GB", "TB", "PB"];

/** [값, 단위 번호]. 반올림해 1024 가 되는 값은 다음 단위로 올린다 ("1024 GB" 가 아니라 "1.0 TB") */
function byteScale(bytes: number): [number, number] {
  let v = Math.max(0, bytes);
  let u = 0;
  while (u < BYTE_UNITS.length - 1 && v >= 1023.5) {
    v /= 1024;
    u += 1;
  }
  return [v, u];
}

function byteNumber(v: number, u: number): string {
  return u === 0 || v >= 100 ? v.toFixed(0) : v.toFixed(1);
}

/** "3.2 TB", "512 GB" */
export function fmtBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "—";
  const [v, u] = byteScale(bytes);
  return `${byteNumber(v, u)} ${BYTE_UNITS[u]}`;
}

/** "3.2 / 7.3 TB". 단위가 다르면 "512 GB / 1.8 TB" */
export function fmtBytePair(used: number, size: number): string {
  const [uv, uu] = byteScale(used);
  const [sv, su] = byteScale(size);
  const left = uu === su ? byteNumber(uv, uu) : `${byteNumber(uv, uu)} ${BYTE_UNITS[uu]}`;
  return `${left} / ${byteNumber(sv, su)} ${BYTE_UNITS[su]}`;
}

export const MB = 1024 * 1024;

/** 속도 "12.3 MB/s" (1 MB = 1024² B) */
export function fmtRate(bps: number | null | undefined): string {
  if (bps === null || bps === undefined) return "—";
  const v = bps / MB;
  return `${v >= 100 ? v.toFixed(0) : v >= 1 ? v.toFixed(1) : v.toFixed(2)} MB/s`;
}

/** 용량 사용률. 서버의 주의·위험 판정(이상)과 어긋나지 않게 내린다: 94.6 은 "94%" (95% 부터 위험) */
export function fmtUsage(pct: number | null | undefined, digits = 0): string {
  if (pct === null || pct === undefined) return "—";
  const k = 10 ** digits;
  return `${(Math.floor(pct * k) / k).toFixed(digits)}%`;
}

// 24시간제는 hourCycle "h23" 으로 적는다. hour12: false 는 엔진에 따라 자정을 24시로 적는다.
// 표의 시각 (toLocaleString 기본과 같은 칸들)
const tsFormat = new Intl.DateTimeFormat("ko-KR", {
  year: "numeric",
  month: "numeric",
  day: "numeric",
  hour: "numeric",
  minute: "numeric",
  second: "numeric",
  hourCycle: "h23",
});

/** "2026. 11. 1. 0시 5분 7초" */
export function fmtTs(ts: number | null | undefined): string {
  if (!ts) return "—";
  return tsFormat.format(ts * 1000);
}

export function fmtGbHours(v: number): string {
  return `${v.toFixed(v >= 100 ? 0 : 1)} GB·h`;
}

// 이력 차트의 시각
const clockFormat = new Intl.DateTimeFormat("ko-KR", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const dayFormat = new Intl.DateTimeFormat("ko-KR", { month: "numeric", day: "numeric" });
const stampFormat = new Intl.DateTimeFormat("ko-KR", {
  month: "numeric",
  day: "numeric",
  weekday: "short",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

/** "14:05" */
export function fmtClock(ts: number): string {
  return clockFormat.format(ts * 1000);
}

/** "11. 2." */
export function fmtDay(ts: number): string {
  return dayFormat.format(ts * 1000);
}

/** "11. 2. (월) 14:05" */
export function fmtStamp(ts: number): string {
  return stampFormat.format(ts * 1000);
}

export const rangeLabel: Record<HistoryRange, string> = {
  "24h": "24시간",
  "7d": "7일",
};

export const typeLabel: Record<WorkloadType, string> = {
  personal: "개인",
  container: "컨테이너",
  shared_service: "공용 서비스",
};

/** 주소와 포트. IPv6 주소는 [주소]:포트 로 적는다. */
export function fmtHostPort(host: string, port: number): string {
  return `${host.includes(":") ? `[${host}]` : host}:${port}`;
}

export const connLabel: Record<ConnStatus, string> = {
  online: "정상",
  delayed: "지연",
  offline: "비활성화",
};

export const kindLabel: Record<NodeKind, string> = {
  gpu: "GPU",
  storage: "스토리지",
};

export const healthLabel: Record<StorageHealth, string> = {
  ok: "양호",
  warn: "주의",
  crit: "위험",
};

/** RAID·풀의 진행 중인 작업 (md sync_action, ZFS scrub·resilver) */
export const syncLabel: Record<string, string> = {
  resync: "재동기화",
  recovery: "복구",
  check: "검사",
  repair: "수리",
  reshape: "재구성",
  scrub: "스크럽",
  resilver: "리실버",
};

/** 수집 오류 코드. 미지원은 늘 그런 장치라 노드 상태를 올리지 않는다 */
export const errorCodeLabel: Record<string, string> = {
  ERROR: "오류",
  NO_PERMISSION: "권한 없음",
  NOT_SUPPORTED: "미지원",
};

/** 노드에 대한 수준 (서버별 권한). 보기는 대시보드·상세·이력, 사용은 그에 더해 터미널 */
export const accessLabel: Record<AccessLevel, string> = {
  view: "보기",
  use: "사용",
};

export const roleLabel: Record<Role, string> = {
  pending: "대기자",
  user: "이용자",
  admin: "관리자",
};

export const noticeLevelLabel: Record<NoticeLevel, string> = {
  info: "안내",
  warning: "주의",
};

export const sourceLabel: Record<string, string> = {
  label: "라벨",
  container_rule: "컨테이너명 규칙",
  service: "서비스 담당자",
  account_map: "계정명",
  none: "미확인",
};

export const statusLabel: Record<string, string> = {
  active: "실행 중",
  unknown: "미확인",
  ended: "종료",
};

export const endedReasonLabel: Record<string, string> = {
  exited: "종료됨",
  lost_while_offline: "끊김 중 사라짐",
  node_rebooted: "노드 재부팅",
  node_offline_timeout: "끊김 24시간 초과",
  node_removed: "노드 삭제",
  node_replaced: "식별자 변경",
};

// 뱃지 글자로 색을 고른다. GPU 뱃지와 스토리지 뱃지(storage/detector.py)를 같이 둔다. 나머지("동기화 중" 등)는 중립색
export const WARN_BADGES = new Set([
  "유휴 의심",
  "온도",
  "수집 오류",
  "미확인",
  "미확인 소유자",
  "지연",
  "용량 주의",
  "읽기 전용",
  "디스크 주의",
  "디스크 온도",
  "재시작 반복",
  "컨테이너 이상",
  "메모리 부족 종료",
]);
export const CRIT_BADGES = new Set(["용량 부족", "어레이 이상", "디스크 고장", "컨테이너 중지"]);

/** Docker 컨테이너 상태 (State.Status). */
export const containerStateLabel: Record<string, string> = {
  running: "실행 중",
  exited: "중지",
  created: "만들기만 함",
  paused: "일시 정지",
  restarting: "재시작 중",
  removing: "지우는 중",
  dead: "죽음",
};

/** HEALTHCHECK 결과. */
export const containerHealthLabel: Record<string, string> = {
  healthy: "정상",
  unhealthy: "이상",
  starting: "확인 중",
};
