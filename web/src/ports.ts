import type { PortBinding, PortRow } from "./types";

// 포트 묶기: 같은 포트의 IPv4·IPv6 를 한 줄로, 이어진 번호(-p 8000-8100:8000-8100)를 범위 한 줄로.

/** 묶인 주소가 그 서버 밖에서 닿는가. 127.0.0.0/8 과 ::1 은 그 서버 안에서만 닿는다. */
export type PortScope = "external" | "local";

export function portScope(ip: string): PortScope {
  const v = ip.toLowerCase();
  return v.startsWith("127.") || v === "::1" || v === "localhost" ? "local" : "external";
}

/** 같은 뜻의 주소를 하나로: 모든 주소(0.0.0.0·::)는 "*", 루프백(127.0.0.1·::1)은 "local". 나머지는 그대로. */
function addrKey(ip: string): string {
  const v = ip.toLowerCase();
  if (v === "" || v === "0.0.0.0" || v === "::") return "*";
  if (v === "127.0.0.1" || v === "::1") return "local";
  return v;
}

export interface PortRange {
  addr: string; // "*" 모든 주소, "local" 루프백, 아니면 묶인 주소
  scope: PortScope;
  protocol: string;
  hostFrom: number;
  hostTo: number;
  containerFrom: number;
  containerTo: number;
}

/** 포트를 묶는다. 주소·프로토콜이 같고 호스트·컨테이너 번호가 함께 1씩 느는 것을 범위로. 호스트 포트 순. */
export function mergePorts(ports: PortBinding[]): PortRange[] {
  const seen = new Set<string>();
  const items = ports
    .map((p) => ({ addr: addrKey(p.host_ip), scope: portScope(p.host_ip), p }))
    .filter(({ addr, p }) => {
      const key = `${addr}|${p.protocol}|${p.host_port}|${p.container_port}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    })
    .sort(
      (a, b) =>
        a.p.host_port - b.p.host_port ||
        a.p.protocol.localeCompare(b.p.protocol) ||
        a.addr.localeCompare(b.addr) ||
        a.p.container_port - b.p.container_port,
    );
  const out: PortRange[] = [];
  const open = new Map<string, PortRange>(); // 주소·프로토콜마다 늘려 가는 범위
  for (const { addr, scope, p } of items) {
    const key = `${addr}|${p.protocol}`;
    const last = open.get(key);
    if (last && p.host_port === last.hostTo + 1 && p.container_port === last.containerTo + 1) {
      last.hostTo = p.host_port;
      last.containerTo = p.container_port;
      continue;
    }
    const range: PortRange = {
      addr,
      scope,
      protocol: p.protocol,
      hostFrom: p.host_port,
      hostTo: p.host_port,
      containerFrom: p.container_port,
      containerTo: p.container_port,
    };
    open.set(key, range);
    out.push(range);
  }
  return out;
}

function span(from: number, to: number): string {
  return from === to ? `${from}` : `${from}-${to}`;
}

/** 호스트 포트(범위). */
export function fmtHostPorts(r: PortRange): string {
  return span(r.hostFrom, r.hostTo);
}

/** 컨테이너 안 포트(범위). */
export function fmtContainerPorts(r: PortRange): string {
  return span(r.containerFrom, r.containerTo);
}

/** 묶인 주소의 글자. 모든 주소는 비운다. */
export function fmtAddr(r: PortRange): string {
  if (r.addr === "*") return "";
  if (r.addr === "local") return "127.0.0.1";
  return r.addr;
}

/** 한 줄 요약: "8080→80", "127.0.0.1:5432", "21000-21010", "22000/udp". 안팎이 같으면 하나만. */
export function fmtPortRange(r: PortRange): string {
  const host = fmtHostPorts(r);
  const inner = fmtContainerPorts(r);
  const addr = fmtAddr(r);
  const head = addr ? `${addr.includes(":") ? `[${addr}]` : addr}:${host}` : host;
  const body = host === inner ? head : `${head}→${inner}`;
  return r.protocol === "tcp" ? body : `${body}/${r.protocol}`;
}

// ---------------------------------------------------------------------- 포트 표 (서버별 포트 현황)

/** 포트 표의 묶은 한 줄: 같은 대상(컨테이너·프로세스)·프로토콜·주소의 이어진 번호, IPv4·IPv6 를 하나로. */
export interface MergedPort {
  row: PortRow; // 대표 줄 (가장 낮은 포트)
  addr: string; // "*" 모든 주소, "local" 루프백, 아니면 묶인 주소
  hostFrom: number;
  hostTo: number;
  containerFrom: number | null;
  containerTo: number | null;
}

function owner(r: PortRow): string {
  return r.source === "container" ? `c:${r.container_id ?? r.container_name}` : `h:${r.command}|${r.user}|${r.pid}`;
}

/** 포트 표 줄을 묶는다. 순서는 받은 순서(포트 순)를 따른다. */
export function mergeRows(rows: PortRow[]): MergedPort[] {
  const seen = new Set<string>();
  const out: MergedPort[] = [];
  const open = new Map<string, MergedPort>();
  const items = rows
    .map((row) => ({ row, addr: addrKey(row.address) }))
    .filter(({ row, addr }) => {
      const key = `${owner(row)}|${row.protocol}|${addr}|${row.port}|${row.container_port}|${row.stopped}`;
      if (seen.has(key)) return false; // 같은 포트의 IPv4·IPv6
      seen.add(key);
      return true;
    })
    .sort((a, b) => a.row.port - b.row.port);
  for (const { row, addr } of items) {
    const key = `${owner(row)}|${row.protocol}|${addr}|${row.stopped}`;
    const last = open.get(key);
    const next = row.container_port;
    if (
      last &&
      row.port === last.hostTo + 1 &&
      (next === null ? last.containerTo === null : last.containerTo !== null && next === last.containerTo + 1)
    ) {
      last.hostTo = row.port;
      last.containerTo = next;
      continue;
    }
    const merged: MergedPort = {
      row,
      addr,
      hostFrom: row.port,
      hostTo: row.port,
      containerFrom: next,
      containerTo: next,
    };
    open.set(key, merged);
    out.push(merged);
  }
  return out;
}

export function fmtSpan(from: number | null, to: number | null): string {
  if (from === null || to === null) return "—";
  return span(from, to);
}

/** 묶인 주소 칸: 모든 주소는 비우고, 루프백은 127.0.0.1, 나머지는 그 주소. */
export function addrText(m: MergedPort): string {
  if (m.addr === "*") return "";
  if (m.addr === "local") return m.row.address === "::1" ? "127.0.0.1" : m.row.address;
  return m.addr;
}

/** 검색: 숫자면 그 번호가 호스트·컨테이너 포트 범위에 드는 줄, 아니면 이름들에서 찾는다. q 는 소문자. */
export function matchPort(m: MergedPort, q: string, extra: (string | null)[] = []): boolean {
  if (!q) return true;
  if (/^\d+$/.test(q)) {
    const n = Number(q);
    const inner = m.containerFrom !== null && m.containerTo !== null && n >= m.containerFrom && n <= m.containerTo;
    return (n >= m.hostFrom && n <= m.hostTo) || inner;
  }
  const r = m.row;
  return [
    ...extra,
    r.container_name,
    r.image,
    r.owner,
    r.owner_display,
    r.command,
    r.user,
    r.compose_project,
    r.compose_service,
    r.address,
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase()
    .includes(q);
}
