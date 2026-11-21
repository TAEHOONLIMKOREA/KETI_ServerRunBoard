import { Link } from "react-router-dom";
import { fmtAgo, fmtBytePair, fmtMemPair, fmtPct, fmtRate, fmtUsage, syncLabel } from "../format";
import type { StorageArray, StorageCapacity, StorageHealth, StorageNode } from "../types";
import { Badges, HealthBadge } from "./Badges";
import { Bar } from "./Bar";
import { FoldIcon, PinIcon } from "./Icons";
import { ConnDot } from "./NodeCard";
import { TerminalLink } from "./TerminalLink";

const MAX_ROWS = 6; // 카드에 보이는 용량 행. 나머지는 상세에서 본다
const RANK: Record<StorageHealth, number> = { crit: 0, warn: 1, ok: 2 };

/** 카드의 용량 행 순서: 위험, 주의, 양호. 같으면 큰 것부터. */
function byHealth(a: StorageCapacity, b: StorageCapacity): number {
  return RANK[a.health] - RANK[b.health] || b.size_bytes - a.size_bytes;
}

/** 장치 칸의 글자. 풀은 장치가 풀 이름이라 "ZFS 풀". 막대 색의 까닭(읽기 전용, inode 사용률)이 있으면 잘리지 않게 앞에 둔다. */
function deviceText(row: StorageCapacity): string {
  const parts: string[] = [];
  if (row.readonly) parts.push("읽기 전용");
  if (row.health !== "ok" && row.inodes_pct !== null && row.inodes_pct > row.used_pct) {
    parts.push(`inode ${fmtUsage(row.inodes_pct)}`);
  }
  parts.push(row.kind === "zfs_pool" ? "ZFS 풀" : `${row.device} · ${row.fstype}`);
  return parts.join(" · ");
}

/** 용량 행 하나: 이름, 장치·형식, 건강 색 막대, 사용/크기, 사용률. 잘린 이름·장치는 title 로 다 보인다. */
function CapacityRow({ row }: { row: StorageCapacity }) {
  const dev = deviceText(row);
  return (
    <div className={`cap-row ${row.health}`}>
      <span className="label" title={row.label}>
        {row.label}
      </span>
      <span className="dev" title={dev}>
        {dev}
      </span>
      <Bar pct={row.used_pct} />
      <span className="pair">{fmtBytePair(row.used_bytes, row.size_bytes)}</span>
      <span className="pct">{fmtUsage(row.used_pct)}</span>
    </div>
  );
}

function CapacityRows({ node, url }: { node: StorageNode; url: string }) {
  if (node.capacity.length === 0) return <div className="node-summary">볼륨 없음</div>;
  const rows = [...node.capacity].sort(byHealth);
  const more = rows.length - MAX_ROWS;
  return (
    <div className="cap-rows">
      {rows.slice(0, MAX_ROWS).map((row) => (
        <CapacityRow key={row.id} row={row} />
      ))}
      {more > 0 && (
        <div className="cap-more">
          <Link to={url}>외 {more}개</Link>
        </div>
      )}
    </div>
  );
}

/** RAID·풀 하나: 이름, 수준, 상태, 건강, 고장 장치, 진행 중인 동기화. */
function ArrayItem({ a }: { a: StorageArray }) {
  return (
    <span className="st-array">
      <b>{a.name}</b>
      {a.level && <span>{a.level}</span>}
      <span>{a.state}</span>
      <HealthBadge health={a.health} />
      {a.failed_devices.length > 0 && <span className="crit-text">고장 {a.failed_devices.join(", ")}</span>}
      {a.sync_action && (
        <span>
          {syncLabel[a.sync_action] ?? a.sync_action}
          {a.sync_pct !== null && ` ${fmtUsage(a.sync_pct, 1)}`}
        </span>
      )}
    </span>
  );
}

/** 컨테이너 수와 멈춘 수. 감시 대상이 멈췄으면 빨강, 뱃지가 붙은 컨테이너가 있으면 주황. 수집하지 않는 노드는 없다. */
function Containers({ node }: { node: StorageNode }) {
  const s = node.container_summary;
  if (s === null) return null;
  const cls = s.watched_down > 0 ? "crit-text" : s.flagged > 0 ? "warn-text" : undefined;
  return (
    <span className={cls} title={s.watched ? `감시 대상 ${s.watched}개 중 멈춤 ${s.watched_down}` : undefined}>
      컨테이너 {s.total}
      {s.stopped > 0 && ` (중지 ${s.stopped})`}
    </span>
  );
}

/** 디스크 수·최고 온도·이상 디스크 수, 컨테이너 수와 노드 전체 속도. */
function Footer({ node }: { node: StorageNode }) {
  const temps = node.disks.flatMap((d) => (d.temp_c === null ? [] : [d.temp_c]));
  const bad = node.disks.filter((d) => d.health !== "ok");
  const badCls = bad.length === 0 ? undefined : bad.some((d) => d.health === "crit") ? "crit-text" : "warn-text";
  return (
    <div className="node-summary st-foot">
      <span>디스크 {node.disks.length}개</span>
      {temps.length > 0 && <span>최고 온도 {Math.max(...temps)}°C</span>}
      <span className={badCls}>이상 {bad.length}</span>
      <Containers node={node} />
      {node.port_count !== null && <span title="지금 밖에 연 포트 수 (포트 메뉴에서 본다)">포트 {node.port_count}</span>}
      <span>읽기 {fmtRate(node.read_bps)}</span>
      <span>쓰기 {fmtRate(node.write_bps)}</span>
      <span>수신 {fmtRate(node.rx_bps)}</span>
      <span>송신 {fmtRate(node.tx_bps)}</span>
    </div>
  );
}

interface CardProps {
  node: StorageNode;
  pinned: boolean;
  folded: boolean;
  onPin: () => void;
  onFold: () => void;
}

/**
 * 스토리지 노드 패널: 머리와 요약 한 줄은 GPU 카드와 같고, 그 아래 용량 행(위험·주의가 먼저, 6개까지), RAID·풀,
 * 디스크·속도 한 줄. ZFS 는 풀 하나가 한 행이고 데이터셋은 상세의 볼륨 표에만 있다. 끊긴 노드는 흐리게 둔다.
 * 접힌 카드는 머리와 요약 한 줄(볼륨 수, 사용량, 디스크 수, 뱃지)만 그린다.
 */
export function StorageCard({ node, pinned, folded, onPin, onFold }: CardProps) {
  const offline = node.conn_status === "offline";
  const cpu = node.cpu_percent === null ? null : Math.round(node.cpu_percent);
  const cls = ["card", offline && "offline", folded && "folded"].filter(Boolean).join(" ");
  const url = `/storage/${encodeURIComponent(node.key)}`;
  return (
    <section className={cls}>
      <div className="node-head">
        <Link to={url} className="name">
          {node.display_name}
        </Link>
        <span className="meta">
          <ConnDot status={node.conn_status} />
        </span>
        <span className="right">
          마지막 보고 {fmtAgo(node.age_s)}
          <span className="card-tools">
            {node.access === "use" && (
              <TerminalLink kind="storage" nodeKey={node.key} name={node.display_name} />
            )}
            <button
              type="button"
              className="icon-btn"
              aria-pressed={folded}
              aria-label={`${node.display_name} 접기`}
              title={folded ? "펼치기" : "접기"}
              onClick={onFold}
            >
              <FoldIcon folded={folded} />
            </button>
            <button
              type="button"
              className="icon-btn pin"
              aria-pressed={pinned}
              aria-label={`${node.display_name} 고정`}
              title={pinned ? "고정 풀기" : "맨 앞에 고정"}
              onClick={onPin}
            >
              <PinIcon filled={pinned} />
            </button>
          </span>
        </span>
      </div>
      {folded ? (
        <div className="node-summary">
          <span>볼륨 {node.capacity.length}개</span>
          <span>{fmtBytePair(node.used_bytes, node.size_bytes)}</span>
          <span>디스크 {node.disks.length}개</span>
          <Badges items={node.badges} />
        </div>
      ) : (
        <>
          <div className="node-summary">
            <span>호스트명 {node.hostname}</span>
            <span>IP {node.ip ?? "—"}</span>
            <span>CPU {fmtPct(cpu)}</span>
            <span>RAM {node.mem_total_mb ? fmtMemPair(node.mem_used_mb, node.mem_total_mb) : "—"}</span>
            <Badges items={node.badges} />
            {node.clock_skew_flag && <span className="badge warn">시계 오차</span>}
          </div>
          <CapacityRows node={node} url={url} />
          {node.arrays.length > 0 && (
            <div className="st-arrays">
              {node.arrays.map((a) => (
                <ArrayItem key={`${a.kind}:${a.name}`} a={a} />
              ))}
            </div>
          )}
          <Footer node={node} />
        </>
      )}
    </section>
  );
}
