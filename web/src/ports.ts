import type { PortBinding } from "./types";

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
