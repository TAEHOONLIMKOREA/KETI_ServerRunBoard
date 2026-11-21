import { useParams } from "react-router-dom";
import { useMe, useStorageHistory, useStorageNode } from "../api";
import { Badge, Badges, HealthBadge } from "../components/Badges";
import { Bar } from "../components/Bar";
import { HistoryHead, useHistoryRange } from "../components/HistoryChart";
import { ConnDot } from "../components/NodeCard";
import { ErrorBox, Loading } from "../components/Status";
import { StorageCharts } from "../components/StorageCharts";
import { PortSection } from "../components/PortTable";
import { ContainerSection } from "../components/StorageContainers";
import { TerminalLink } from "../components/TerminalLink";
import {
  errorCodeLabel,
  fmtAgo,
  fmtBytes,
  fmtElapsed,
  fmtMemPair,
  fmtPct,
  fmtRate,
  fmtStamp,
  fmtUsage,
  syncLabel,
} from "../format";
import type {
  ReportError,
  StorageArray,
  StorageCapacity,
  StorageDir,
  StorageDisk,
  StorageHealth,
  StorageNet,
  StorageNode,
  StorageVolume,
} from "../types";

/** 사용률 칸: 건강 색 막대와 소수 한 자리 숫자. */
function Usage({ pct, health }: { pct: number; health: StorageHealth }) {
  return (
    <div className={`cap-meter ${health}`}>
      <Bar pct={pct} />
      <span>{fmtUsage(pct, 1)}</span>
    </div>
  );
}

function ReadOnly({ on }: { on: boolean }) {
  return on ? (
    <>
      {" "}
      <Badge text="읽기 전용" />
    </>
  ) : null;
}

/** 카드의 용량 행 전부: ZFS 가 아닌 볼륨과 ZFS 풀. 크기는 used+free 라 예약 블록이 빠진다. */
function CapacityTable({ rows }: { rows: StorageCapacity[] }) {
  if (rows.length === 0) return <div className="empty">볼륨이 없습니다.</div>;
  return (
    <div className="table-wrap one-line">
      <table>
        <thead>
          <tr>
            <th>이름</th>
            <th>장치</th>
            <th>형식</th>
            <th className="num">사용률</th>
            <th className="num">사용</th>
            <th className="num">남음</th>
            <th className="num">크기</th>
            <th className="num">inode</th>
            <th>건강</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((c) => (
            <tr key={c.id}>
              <td>
                {c.label}
                <ReadOnly on={c.readonly} />
              </td>
              <td className="mono">{c.kind === "zfs_pool" ? "ZFS 풀" : c.device}</td>
              <td>{c.fstype}</td>
              <td className="num">
                <Usage pct={c.used_pct} health={c.health} />
              </td>
              <td className="num">{fmtBytes(c.used_bytes)}</td>
              <td className="num">{fmtBytes(c.free_bytes)}</td>
              <td className="num">{fmtBytes(c.size_bytes)}</td>
              <td className="num">{fmtUsage(c.inodes_pct, 1)}</td>
              <td>
                <HealthBadge health={c.health} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 마운트된 볼륨 전부 (ZFS 데이터셋 포함). 전체는 예약 블록까지 든 크기다. 컨테이너는 그 볼륨의 경로를 마운트한 것. */
function VolumeTable({ volumes }: { volumes: StorageVolume[] }) {
  const withContainers = volumes.some((v) => v.containers.length > 0);
  return (
    <div className="table-wrap one-line">
      <table>
        <thead>
          <tr>
            <th>마운트</th>
            <th>장치</th>
            <th>형식</th>
            <th className="num">사용률</th>
            <th className="num">사용</th>
            <th className="num">남음</th>
            <th className="num">전체</th>
            <th className="num">inode</th>
            <th>건강</th>
            {withContainers && <th>컨테이너</th>}
          </tr>
        </thead>
        <tbody>
          {volumes.map((v, i) => (
            <tr key={`${i}:${v.mount}`}>
              <td>
                {v.mount}
                <ReadOnly on={v.readonly} />
              </td>
              <td className="mono">{v.device}</td>
              <td>{v.fstype}</td>
              <td className="num">
                <Usage pct={v.used_pct} health={v.health} />
              </td>
              <td className="num">{fmtBytes(v.used_bytes)}</td>
              <td className="num">{fmtBytes(v.free_bytes)}</td>
              <td className="num">{fmtBytes(v.total_bytes)}</td>
              <td className="num">{fmtUsage(v.inodes_pct, 1)}</td>
              <td>
                <HealthBadge health={v.health} />
              </td>
              {withContainers && (
                <td className="mono truncate" title={v.containers.join(", ")}>
                  {v.containers.join(", ") || "—"}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ArrayTable({ arrays }: { arrays: StorageArray[] }) {
  return (
    <div className="table-wrap one-line">
      <table>
        <thead>
          <tr>
            <th>이름</th>
            <th>종류</th>
            <th>수준</th>
            <th>상태</th>
            <th className="num">크기</th>
            <th>장치</th>
            <th>고장</th>
            <th>동기화</th>
            <th>건강</th>
          </tr>
        </thead>
        <tbody>
          {arrays.map((a) => (
            <tr key={`${a.kind}:${a.name}`}>
              <td>{a.name}</td>
              <td>{a.kind === "zfs" ? "ZFS" : "md"}</td>
              <td>{a.level ?? "—"}</td>
              <td>{a.state}</td>
              <td className="num">{fmtBytes(a.size_bytes)}</td>
              <td className="mono truncate" title={a.devices.join(" ")}>
                {a.devices.join(" ") || "—"}
              </td>
              <td className={a.failed_devices.length ? "mono crit-text" : "mono"}>
                {a.failed_devices.join(" ") || "—"}
              </td>
              <td>
                {a.sync_action ? (
                  <>
                    {syncLabel[a.sync_action] ?? a.sync_action}
                    {a.sync_pct !== null && ` ${fmtUsage(a.sync_pct, 1)}`}
                  </>
                ) : (
                  "—"
                )}
              </td>
              <td>
                <HealthBadge health={a.health} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const SMART: Record<string, string> = { passed: "통과", failed: "실패" };

/** 재할당·보류 섹터(ATA)와 미디어 오류(NVMe). 받은 것만 적는다. */
function counters(d: StorageDisk): string {
  const parts = [
    d.reallocated_sectors !== null && `재할당 ${d.reallocated_sectors}`,
    d.pending_sectors !== null && `보류 ${d.pending_sectors}`,
    d.media_errors !== null && `미디어 오류 ${d.media_errors}`,
  ].filter(Boolean);
  return parts.length ? parts.join(" · ") : "—";
}

function DiskTable({ disks }: { disks: StorageDisk[] }) {
  return (
    <div className="table-wrap one-line">
      <table>
        <thead>
          <tr>
            <th>이름</th>
            <th>모델</th>
            <th>시리얼</th>
            <th className="num">크기</th>
            <th>종류</th>
            <th className="num">온도</th>
            <th>SMART</th>
            <th className="num">읽기</th>
            <th className="num">쓰기</th>
            <th className="num">사용률</th>
            <th className="num">사용 시간</th>
            <th>섹터·오류</th>
            <th>건강</th>
          </tr>
        </thead>
        <tbody>
          {disks.map((d) => (
            <tr key={d.name}>
              <td className="mono">{d.name}</td>
              <td>{d.model ?? "—"}</td>
              <td className="mono">{d.serial ?? "—"}</td>
              <td className="num">{fmtBytes(d.size_bytes)}</td>
              <td>{d.rotational === null ? "—" : d.rotational ? "HDD" : "SSD"}</td>
              <td className="num">{d.temp_c === null ? "—" : `${d.temp_c}°C`}</td>
              <td className={d.smart_health === "failed" ? "crit-text" : undefined}>
                {d.smart_health ? SMART[d.smart_health] : "—"}
              </td>
              <td className="num">{fmtRate(d.read_bps)}</td>
              <td className="num">{fmtRate(d.write_bps)}</td>
              <td className="num">{fmtPct(d.busy_pct === null ? null : Math.round(d.busy_pct))}</td>
              <td className="num">
                {d.power_on_hours === null ? "—" : `${d.power_on_hours.toLocaleString("ko-KR")}시간`}
              </td>
              <td>{counters(d)}</td>
              <td>
                <HealthBadge health={d.health} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 링크 속도. 1000 Mb/s 부터 Gb/s */
function fmtLink(mbps: number | null): string {
  if (mbps === null) return "—";
  return mbps >= 1000 ? `${mbps / 1000} Gb/s` : `${mbps} Mb/s`;
}

function NetTable({ nets }: { nets: StorageNet[] }) {
  return (
    <div className="table-wrap one-line">
      <table>
        <thead>
          <tr>
            <th>이름</th>
            <th>연결</th>
            <th className="num">속도</th>
            <th className="num">수신</th>
            <th className="num">송신</th>
          </tr>
        </thead>
        <tbody>
          {nets.map((n) => (
            <tr key={n.name}>
              <td className="mono">{n.name}</td>
              <td>{n.up === null ? "—" : n.up ? "연결됨" : "끊김"}</td>
              <td className="num">{fmtLink(n.speed_mbps)}</td>
              <td className="num">{fmtRate(n.rx_bps)}</td>
              <td className="num">{fmtRate(n.tx_bps)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 설정한 디렉터리의 du 결과. 오래 걸려 따로 재므로 잰 시각을 같이 적는다. */
function DirTable({ dirs }: { dirs: StorageDir[] }) {
  return (
    <div className="table-wrap one-line">
      <table>
        <thead>
          <tr>
            <th>경로</th>
            <th className="num">사용량</th>
            <th>잰 시각</th>
            <th>오류</th>
          </tr>
        </thead>
        <tbody>
          {dirs.map((d) => (
            <tr key={d.path}>
              <td className="mono">{d.path}</td>
              <td className="num">{fmtBytes(d.used_bytes)}</td>
              <td className="nowrap">{d.measured_ts === null ? "—" : fmtStamp(d.measured_ts)}</td>
              <td>{d.error ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 수집 오류. 미지원(SMART 없는 장치 등)은 늘 그런 것이라 흐리게 둔다. */
function ErrorTable({ errors }: { errors: ReportError[] }) {
  return (
    <div className="table-wrap one-line">
      <table>
        <thead>
          <tr>
            <th>범위</th>
            <th>항목</th>
            <th>코드</th>
            <th>내용</th>
          </tr>
        </thead>
        <tbody>
          {errors.map((e, i) => (
            <tr key={i} className={e.code === "NOT_SUPPORTED" ? "muted-row" : undefined}>
              <td className="mono">{e.scope}</td>
              <td className="mono">{e.item}</td>
              <td>{errorCodeLabel[e.code] ?? e.code}</td>
              <td>{e.message ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 용량 행마다 사용률, 디스크 I/O·네트워크 속도. 기간은 URL ?range= 에 둔다 (GPU 노드 상세와 같다). */
function HistorySection({ node }: { node: StorageNode }) {
  const [range, select] = useHistoryRange();
  const { data, error, isPlaceholderData } = useStorageHistory(node.key, range);

  return (
    <>
      <HistoryHead range={range} onSelect={select} grid={data} />
      {error ? (
        <ErrorBox error={error} />
      ) : data ? (
        <StorageCharts history={data} capacity={node.capacity} stale={isPlaceholderData} />
      ) : (
        <Loading />
      )}
    </>
  );
}

export default function StorageDetail() {
  const { key = "" } = useParams();
  const node = useStorageNode(key);
  const { data: me } = useMe();

  if (node.isLoading) return <Loading />;
  if (node.error) return <ErrorBox error={node.error} />;
  const n = node.data;
  if (!n) return null;
  const cpu = n.cpu_percent === null ? null : Math.round(n.cpu_percent);

  return (
    <>
      <div className="controls">
        <h1 style={{ margin: 0 }}>{n.display_name}</h1>
        <span className="muted">{n.hostname}</span>
        <span className="meta">
          <ConnDot status={n.conn_status} />
        </span>
        <span className="muted">마지막 보고 {fmtAgo(n.age_s)}</span>
        {n.access === "use" && <TerminalLink kind="storage" nodeKey={n.key} name={n.display_name} labeled />}
        <Badges items={n.badges} />
        {n.clock_skew_flag && <span className="badge warn">시계 오차</span>}
      </div>

      <section className="card">
        <div className="kv">
          <div>
            <span>호스트명</span> {n.hostname}
          </div>
          <div>
            <span>식별자</span> <span className="mono">{n.key}</span>
          </div>
          <div>
            <span>IP</span> {n.ip ?? "—"}
          </div>
          <div>
            <span>OS</span> {n.os ?? "—"}
          </div>
          <div>
            <span>커널</span> {n.kernel ?? "—"}
          </div>
          <div>
            <span>가동 시간</span> {n.uptime_s === null ? "—" : fmtElapsed(n.uptime_s)}
          </div>
          <div>
            <span>에이전트</span> {n.agent_version}
          </div>
          <div>
            <span>CPU</span> {fmtPct(cpu)}
          </div>
          <div>
            <span>부하</span> {n.load_1m === null ? "—" : n.load_1m.toFixed(2)}
          </div>
          <div>
            <span>RAM</span> {n.mem_total_mb ? fmtMemPair(n.mem_used_mb, n.mem_total_mb) : "—"}
          </div>
          <div>
            <span>부팅 ID</span> <span className="mono">{n.boot_id.slice(0, 8)}</span>
          </div>
          <div>
            <span>시계 오차</span> {n.clock_skew_s.toFixed(1)}s
          </div>
          <div>
            <span>보고 주기</span> {n.report_interval_s === null ? "—" : `${n.report_interval_s}초`}
          </div>
        </div>
      </section>

      <h2>용량</h2>
      <CapacityTable rows={n.capacity} />

      {n.volumes.length > 0 && (
        <>
          <h2>볼륨</h2>
          <VolumeTable volumes={n.volumes} />
        </>
      )}
      {n.arrays.length > 0 && (
        <>
          <h2>RAID·풀</h2>
          <ArrayTable arrays={n.arrays} />
        </>
      )}
      {n.disks.length > 0 && (
        <>
          <h2>디스크</h2>
          <DiskTable disks={n.disks} />
        </>
      )}
      {n.nets.length > 0 && (
        <>
          <h2>네트워크</h2>
          <NetTable nets={n.nets} />
        </>
      )}
      {n.dirs.length > 0 && (
        <>
          <h2>디렉터리</h2>
          <DirTable dirs={n.dirs} />
        </>
      )}
      {(n.container_summary !== null || n.watched_missing.length > 0) && (
        <ContainerSection node={n} isAdmin={me?.role === "admin"} />
      )}
      <PortSection ports={n.ports} readTs={n.ports_read_ts} now={n.last_measured_ts} />
      {n.errors.length > 0 && (
        <>
          <h2>수집 오류</h2>
          <ErrorTable errors={n.errors} />
        </>
      )}

      <HistorySection key={n.key} node={n} />
    </>
  );
}
