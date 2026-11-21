import type { ReactNode } from "react";
import { containerStateLabel, fmtAgo } from "../format";
import { type MergedPort, addrText, fmtSpan, mergeRows } from "../ports";
import type { PortRow, ReportError } from "../types";

/** 소유자 근거 (server/runboard_server/ports.py 의 owner_source). */
export const ownerSourceLabel: Record<PortRow["owner_source"], string> = {
  label: "소유자 라벨",
  launcher: "만든 계정",
  container_rule: "컨테이너명 규칙",
  service: "공용 서비스 담당자",
  account: "실행 계정",
  none: "판정 못 함",
};

/** 범위 칸: 외부·로컬과 묶인 주소. 모든 주소면 주소를 적지 않는다. */
function Scope({ m }: { m: MergedPort }) {
  const addr = addrText(m);
  return (
    <>
      <span className={m.row.scope === "external" ? "badge port-ext" : "badge"}>
        {m.row.scope === "external" ? "외부" : "로컬"}
      </span>
      {addr && <span className="mono muted"> {addr}</span>}
    </>
  );
}

/** 컨테이너·서비스 칸: 컨테이너 이름(과 compose), 아니면 듣는 프로세스와 계정. */
function Target({ r }: { r: PortRow }) {
  if (r.source === "container") {
    const compose = r.compose_project && `${r.compose_project}/${r.compose_service ?? "?"}`;
    return (
      <>
        <span className="mono" title={r.container_id?.slice(0, 12)}>
          {r.container_name}
        </span>
        {r.network_mode === "host" && <span className="muted"> 호스트 네트워크</span>}
        {compose && <span className="muted"> {compose}</span>}
      </>
    );
  }
  return (
    <>
      <span className="mono">{r.command ?? "호스트"}</span>
      {r.user && <span className="muted"> {r.user}</span>}
    </>
  );
}

/** 상태 칸: 호스트 포트는 열림, 컨테이너는 그 상태. 멈춘 컨테이너가 잡아 둔 포트는 지금 닫혀 있다. */
function stateText(r: PortRow): string {
  if (r.source === "host") return "열림";
  const state = containerStateLabel[r.state ?? ""] ?? r.state ?? "—";
  return r.stopped ? `${state} · 닫힘` : state;
}

interface Props {
  rows: MergedPort[];
  /** 앞에 서버 칸을 붙인다 (전체 포트 화면). 칸의 내용을 그린다 */
  server?: (m: MergedPort) => ReactNode;
  /** 정렬할 수 있는 머리. 없으면 글자만 */
  head?: (key: string, label: string, num?: boolean) => ReactNode;
  /** 줄의 키 앞머리 (여러 서버를 한 표에 놓을 때 서버를 넣는다) */
  keyPrefix?: (m: MergedPort) => string;
}

function rowKey(m: MergedPort): string {
  const r = m.row;
  return `${r.source}:${r.container_id ?? `${r.command}|${r.user}|${r.pid}`}:${r.protocol}:${m.addr}:${m.hostFrom}:${r.stopped}`;
}

/**
 * 포트 표. 줄은 mergeRows 로 묶은 것이다 (같은 포트의 IPv4·IPv6, 이어진 번호는 한 줄). 멈춘 컨테이너가 잡아 둔 포트는
 * 지금 닫혀 있어 흐리게 둔다.
 */
export function PortTable({ rows, server, head, keyPrefix }: Props) {
  const th = (key: string, label: string, num?: boolean) =>
    head ? (
      head(key, label, num)
    ) : (
      <th key={key} className={num ? "num" : undefined}>
        {label}
      </th>
    );
  return (
    <div className="table-wrap one-line">
      <table className="port-table">
        <thead>
          <tr>
            {server && th("node", "서버")}
            {th("port", "호스트 포트", true)}
            <th>프로토콜</th>
            <th>범위</th>
            <th>컨테이너·서비스</th>
            <th>이미지</th>
            <th className="num">컨테이너 안 포트</th>
            {th("owner", "소유자")}
            <th>상태</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((m) => {
            const r = m.row;
            return (
              <tr key={`${keyPrefix ? keyPrefix(m) : ""}${rowKey(m)}`} className={r.stopped ? "muted-row" : undefined}>
                {server && <td>{server(m)}</td>}
                <td className="num mono">{fmtSpan(m.hostFrom, m.hostTo)}</td>
                <td>{r.protocol}</td>
                <td className="nowrap">
                  <Scope m={m} />
                </td>
                <td>
                  <Target r={r} />
                </td>
                <td className="mono truncate" title={r.image ?? undefined}>
                  {r.image ?? "—"}
                </td>
                <td className="num mono">{fmtSpan(m.containerFrom, m.containerTo)}</td>
                <td title={ownerSourceLabel[r.owner_source]}>{r.owner_display ?? r.owner ?? "—"}</td>
                <td className="nowrap">{stateText(r)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** 포트를 읽은 시각과 읽다 난 오류 한 줄. now 는 그 노드의 마지막 측정 시각(에이전트 시계)이다. */
export function PortsMeta({ readTs, now, errors }: { readTs: number | null; now: number; errors: ReportError[] }) {
  return (
    <div className="muted st-docker">
      {readTs !== null && `${fmtAgo(now - readTs)} 읽음`}
      {errors.map((e, i) => (
        <span key={i} className="warn-text">
          {" "}
          · {e.message ?? e.item}
        </span>
      ))}
    </div>
  );
}

/** 노드 상세의 포트 표 (외부와 로컬 모두). 포트를 읽지 않는 노드(ports 가 null)는 그리지 않는다. */
export function PortSection({
  ports,
  readTs,
  now,
  errors = [],
}: {
  ports: PortRow[] | null;
  readTs: number | null;
  now: number;
  errors?: ReportError[];
}) {
  if (ports === null) return null;
  const rows = mergeRows(ports);
  return (
    <>
      <h2>포트</h2>
      <PortsMeta readTs={readTs} now={now} errors={errors} />
      {rows.length === 0 ? <div className="empty">열린 포트가 없습니다.</div> : <PortTable rows={rows} />}
    </>
  );
}
