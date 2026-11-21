import { useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { usePorts } from "../api";
import { SortIcon } from "../components/Icons";
import { ConnDot } from "../components/NodeCard";
import { NoNodes } from "../components/NoNodes";
import { PortTable } from "../components/PortTable";
import { ErrorBox, Loading } from "../components/Status";
import { fmtAgo } from "../format";
import { type MergedPort, matchPort, mergeRows } from "../ports";
import { useSearchQuery } from "../search";
import type { PortNode } from "../types";

// 전체 포트 (/ports): 볼 수 있는 모든 서버의 포트를 한 표에. 헤더 검색(?q=)은 이 표를 그 자리에서 거른다.
// 숫자면 그 번호를 쓰는 줄(호스트 포트, 범위 안, 컨테이너 안 포트), 아니면 서버·컨테이너·이미지·소유자·프로세스 이름.
// 기본은 외부(그 서버가 있는 망에서 닿는) 포트만 보이고 ?local=1 이면 로컬(127.0.0.1)도 보인다. 번호로 찾을 때는
// 그 번호를 이미 쓰는지 보려는 것이므로 로컬 포트도 보인다 (127.0.0.1 에 묶여 있어도 그 서버에서는 같은 번호를 못 쓴다).
// 정렬은 서버(기본 순서)·포트·소유자이고 URL ?sort=<열> / ?sort=-<열> 에 둔다.

const STALE_S = 300; // 이보다 오래전에 읽은 서버는 '오래된 목록'으로 적는다

interface Row {
  node: PortNode;
  m: MergedPort;
  order: number;
}

const collator = new Intl.Collator("ko", { numeric: true });
const VALUES: Record<string, (r: Row) => number | string | null> = {
  node: (r) => r.order,
  port: (r) => r.m.hostFrom,
  owner: (r) => r.m.row.owner_display ?? r.m.row.owner,
};

function sortRows(rows: Row[], raw: string | null): Row[] {
  if (!raw) return rows;
  const desc = raw.startsWith("-");
  const value = VALUES[desc ? raw.slice(1) : raw];
  if (!value) return rows;
  return [...rows].sort((x, y) => {
    const a = value(x);
    const b = value(y);
    if (a === null || b === null) {
      if (a !== b) return a === null ? 1 : -1;
    } else {
      const c = typeof a === "number" && typeof b === "number" ? a - b : collator.compare(String(a), String(b));
      if (c !== 0) return desc ? -c : c;
    }
    return x.order - y.order;
  });
}

function nodeUrl(n: PortNode): string {
  return n.kind === "gpu" ? `/nodes/${encodeURIComponent(n.key)}` : `/storage/${encodeURIComponent(n.key)}`;
}

export default function Ports() {
  const { data, error, isLoading } = usePorts();
  const [params, setParams] = useSearchParams();
  const q = useSearchQuery();
  const local = params.get("local") === "1";
  const sort = params.get("sort");

  const all = useMemo(() => {
    const out: Row[] = [];
    for (const node of data?.nodes ?? []) {
      for (const m of mergeRows(node.ports)) out.push({ node, m, order: out.length });
    }
    return out;
  }, [data]);
  const numeric = /^\d+$/.test(q);
  const rows = useMemo(
    () =>
      sortRows(
        all.filter(
          (r) =>
            (local || numeric || r.m.row.scope === "external") &&
            matchPort(r.m, q, [r.node.display_name, r.node.hostname, r.node.key]),
        ),
        sort,
      ),
    [all, q, local, numeric, sort],
  );

  function setParam(key: string, value: string | null) {
    setParams(
      (prev) => {
        if (value) prev.set(key, value);
        else prev.delete(key);
        return prev;
      },
      { replace: true },
    );
  }

  function head(key: string, label: string, num?: boolean) {
    const active = sort === key || sort === `-${key}`;
    const desc = sort === `-${key}`;
    const cls = [num && "num", "sortable"].filter(Boolean).join(" ");
    return (
      <th key={key} className={cls} aria-sort={active ? (desc ? "descending" : "ascending") : undefined}>
        <button
          type="button"
          className={active ? "active" : undefined}
          onClick={() => setParam("sort", active && !desc ? `-${key}` : key)}
        >
          {label}
          <SortIcon desc={desc} />
        </button>
      </th>
    );
  }

  if (isLoading) return <Loading />;
  if (error) return <ErrorBox error={error} />;
  if (!data) return null;

  const nodes = data.nodes;
  const nodeOf = new Map(rows.map((r) => [r.m, r.node]));
  const open = nodes.reduce((sum, n) => sum + n.port_count, 0);
  const missing = nodes.filter((n) => !n.collected);
  const stale = nodes.filter((n) => n.read_ts !== null && data.generated_ts - n.read_ts > STALE_S);
  const failed = nodes.filter((n) => n.errors.length > 0);

  return (
    <>
      <div className="controls">
        <h1 style={{ margin: 0 }}>전체 포트</h1>
        <span className="muted">
          {q
            ? `검색 결과 ${rows.length}줄${numeric && !local ? " (번호로 찾을 때는 로컬 포트도 보입니다)" : ""}`
            : `서버 ${nodes.length}대 · 밖에 연 포트 ${open}개`}
        </span>
        <label className="check">
          <input type="checkbox" checked={local} onChange={(e) => setParam("local", e.target.checked ? "1" : null)} />
          로컬 포함
        </label>
        {sort && (
          <button type="button" className="btn small" onClick={() => setParam("sort", null)}>
            기본 순서
          </button>
        )}
      </div>
      <p className="muted port-note">
        외부는 그 서버가 있는 망에서 닿는다는 뜻입니다. 인터넷에서 닿는지는 공유기의 포트포워딩과 방화벽에 달려 있습니다.
      </p>
      {(missing.length > 0 || stale.length > 0 || failed.length > 0) && (
        <ul className="port-warn">
          {missing.length > 0 && (
            <li>포트를 읽지 않는 서버: {missing.map((n) => n.display_name).join(", ")} (에이전트를 새로 올리면 보입니다)</li>
          )}
          {stale.map((n) => (
            <li key={`stale:${n.kind}:${n.key}`}>
              {n.display_name}: 오래된 목록 ({fmtAgo(data.generated_ts - (n.read_ts ?? 0))} 읽음)
            </li>
          ))}
          {failed.map((n) => (
            <li key={`err:${n.kind}:${n.key}`} className="warn-text">
              {n.display_name}: {n.errors.map((e) => e.message ?? e.item).join(" · ")}
            </li>
          ))}
        </ul>
      )}
      {rows.length === 0 ? (
        <div className="empty">
          {nodes.length === 0 ? <NoNodes /> : q ? "검색 결과가 없습니다." : "밖에 연 포트가 없습니다."}
        </div>
      ) : (
        <PortTable
          rows={rows.map((r) => r.m)}
          head={head}
          keyPrefix={(m) => {
            const node = nodeOf.get(m);
            return node ? `${node.kind}:${node.key}:` : "";
          }}
          server={(m) => {
            const node = nodeOf.get(m);
            if (!node) return null;
            return (
              <>
                <Link to={nodeUrl(node)}>{node.display_name}</Link>
                {node.conn_status !== "online" && (
                  <span className="meta">
                    <ConnDot status={node.conn_status} />
                  </span>
                )}
              </>
            );
          }}
        />
      )}
    </>
  );
}
