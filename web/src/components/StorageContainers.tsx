import { admin, useAdminAction } from "../api";
import { containerHealthLabel, containerStateLabel, fmtAgo, fmtBytes, fmtElapsed, fmtRate } from "../format";
import { fmtPortRange, mergePorts } from "../ports";
import type { DockerInfo, StorageContainer, StorageHealth, StorageNode } from "../types";
import { Badges } from "./Badges";
import { FormError } from "./admin/common";

const RANK: Record<StorageHealth, number> = { crit: 0, warn: 1, ok: 2 };
const MAX_MOUNTS = 2; // 칸에 보이는 마운트. 나머지는 title 로 본다

/** 표 순서: 위험·주의가 먼저, 그다음 실행 중, 그다음 이름. */
function byLevel(a: StorageContainer, b: StorageContainer): number {
  return (
    RANK[a.level] - RANK[b.level] ||
    Number(b.state === "running") - Number(a.state === "running") ||
    a.name.localeCompare(b.name)
  );
}

/** 상태 칸: 상태 · 건강 검사, 멈춘 것은 종료 코드. */
function stateText(c: StorageContainer): string {
  const parts = [containerStateLabel[c.state] ?? c.state];
  if (c.health) parts.push(containerHealthLabel[c.health] ?? c.health);
  const text = parts.join(" · ");
  return c.exit_code !== null && c.state !== "running" ? `${text} (코드 ${c.exit_code})` : text;
}

/** 가동 시간 칸: 도는 것은 시작한 뒤 지난 시간, 멈춘 것은 언제 끝났는지. now 는 에이전트가 잰 시각이다. */
function uptimeText(c: StorageContainer, now: number): string {
  if (c.state === "running" || c.state === "paused") {
    return c.started_ts === null ? "—" : fmtElapsed(now - c.started_ts);
  }
  return c.finished_ts === null ? "—" : `${fmtAgo(now - c.finished_ts)} 종료`;
}

function mountText(c: StorageContainer): { text: string; title: string } {
  const all = c.mounts.map((m) => `${m.source ?? m.type ?? "?"} → ${m.destination}${m.readonly ? " (읽기 전용)" : ""}`);
  if (all.length === 0) return { text: "—", title: "" };
  const shown = all.slice(0, MAX_MOUNTS).join(", ");
  return { text: all.length > MAX_MOUNTS ? `${shown} 외 ${all.length - MAX_MOUNTS}개` : shown, title: all.join("\n") };
}

/** Docker 버전과 디스크 사용량 한 줄. */
function DockerLine({ docker, now }: { docker: DockerInfo; now: number }) {
  const parts = [
    docker.version && `Docker ${docker.version}`,
    docker.images_bytes !== null && `이미지 ${fmtBytes(docker.images_bytes)}`,
    docker.containers_bytes !== null && `쓰기 층 ${fmtBytes(docker.containers_bytes)}`,
    docker.volumes_bytes !== null && `볼륨 ${fmtBytes(docker.volumes_bytes)}`,
    docker.build_cache_bytes !== null && `빌드 캐시 ${fmtBytes(docker.build_cache_bytes)}`,
    docker.df_measured_ts !== null && `${fmtAgo(now - docker.df_measured_ts)} 잼`,
  ].filter(Boolean);
  return parts.length ? <div className="muted st-docker">{parts.join(" · ")}</div> : null;
}

interface Props {
  node: StorageNode;
  isAdmin: boolean;
}

/**
 * 스토리지 상세의 컨테이너 표. 감시 대상(관리자가 켠다)이 실행 중이 아니거나 목록에서 사라지면 '컨테이너 중지' 뱃지가
 * 붙는다. 목록에 없는 감시 대상은 맨 아래에 흐리게 둔다. 관리자는 감시 칸에서 켜고 끈다.
 */
export function ContainerSection({ node, isAdmin }: Props) {
  const setWatched = useAdminAction((names: string[]) => admin.setWatchedContainers(node.key, names));
  const rows = [...(node.containers ?? [])].sort(byLevel);
  const missing = node.watched_missing;
  const now = node.last_measured_ts;
  const watched = new Set([...rows.filter((c) => c.watched).map((c) => c.name), ...missing]);

  const toggle = (name: string) => {
    const next = new Set(watched);
    if (next.has(name)) next.delete(name);
    else next.add(name);
    setWatched.mutate([...next].sort());
  };
  const watchCell = (name: string, on: boolean) =>
    isAdmin ? (
      <input
        type="checkbox"
        checked={on}
        disabled={setWatched.isPending}
        aria-label={`${name} 감시`}
        title={on ? "감시를 끈다" : "멈추면 '컨테이너 중지' 뱃지를 붙인다"}
        onChange={() => toggle(name)}
      />
    ) : on ? (
      "감시"
    ) : (
      "—"
    );

  return (
    <>
      <h2>컨테이너</h2>
      {node.docker && <DockerLine docker={node.docker} now={now} />}
      <FormError error={setWatched.error} />
      {rows.length === 0 && missing.length === 0 ? (
        <div className="empty">컨테이너가 없습니다.</div>
      ) : (
        <div className="table-wrap one-line">
          <table className="container-table">
            <thead>
              <tr>
                <th>감시</th>
                <th>이름</th>
                <th>이미지</th>
                <th>상태</th>
                <th>가동 시간</th>
                <th className="num">재시작</th>
                <th className="num">CPU</th>
                <th className="num">메모리</th>
                <th className="num">디스크 읽기·쓰기</th>
                <th>포트</th>
                <th>마운트</th>
                <th>만든 계정</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((c) => {
                const ports = mergePorts(c.ports).map(fmtPortRange).join(", ");
                const mounts = mountText(c);
                const compose = c.compose_project && `${c.compose_project}/${c.compose_service ?? "?"}`;
                return (
                  <tr key={c.id} className={c.state === "running" || c.level !== "ok" ? undefined : "muted-row"}>
                    <td>{watchCell(c.name, c.watched)}</td>
                    <td>
                      <div className="mono" title={c.id.slice(0, 12)}>
                        {c.name}
                      </div>
                      {compose && <div className="sub muted">{compose}</div>}
                    </td>
                    <td className="mono truncate" title={c.image}>
                      {c.image || "—"}
                    </td>
                    <td>
                      <div
                        className={c.level === "crit" ? "crit-text" : c.health === "unhealthy" ? "warn-text" : undefined}
                      >
                        {stateText(c)}
                      </div>
                      {c.flags.length > 0 && (
                        <div className="flags">
                          <Badges items={c.flags} />
                        </div>
                      )}
                    </td>
                    <td className="nowrap">{uptimeText(c, now)}</td>
                    <td className="num" title={c.restart_policy ? `재시작 정책 ${c.restart_policy}` : undefined}>
                      {c.restart_count ?? "—"}
                      {c.restarts_recent > 0 && <span className="warn-text"> (10분 +{c.restarts_recent})</span>}
                    </td>
                    <td className="num">{c.cpu_pct === null ? "—" : `${c.cpu_pct.toFixed(1)}%`}</td>
                    <td className="num">
                      {fmtBytes(c.mem_used_bytes)}
                      {c.mem_limit_bytes !== null && <span className="muted"> / {fmtBytes(c.mem_limit_bytes)}</span>}
                    </td>
                    <td className="num">
                      {c.read_bps === null && c.write_bps === null
                        ? "—"
                        : `${fmtRate(c.read_bps)} · ${fmtRate(c.write_bps)}`}
                    </td>
                    <td className="mono truncate" title={ports}>
                      {ports || (c.network_mode === "host" ? "호스트 네트워크" : "—")}
                    </td>
                    <td className="mono truncate" title={mounts.title}>
                      {mounts.text}
                    </td>
                    <td>{c.launcher ?? "—"}</td>
                  </tr>
                );
              })}
              {missing.map((name) => (
                <tr key={`missing:${name}`}>
                  <td>{watchCell(name, true)}</td>
                  <td>
                    <div className="mono">{name}</div>
                  </td>
                  <td>—</td>
                  <td>
                    <div className="crit-text">{node.container_summary ? "목록에 없음" : "확인하지 못함"}</div>
                    <div className="flags">
                      <Badges items={["컨테이너 중지"]} />
                    </div>
                  </td>
                  <td colSpan={8}>—</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
