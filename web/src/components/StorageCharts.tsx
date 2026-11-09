import { useMemo } from "react";
import { MB, fmtBytePair, fmtRate, fmtUsage, rangeLabel } from "../format";
import type { StorageCapacity, StorageCapacitySeries, StorageHistory, StorageIoPoint } from "../types";
import { type ChartSeries, HistoryPlot, SeriesKeys, percentAxis } from "./HistoryChart";

// 스토리지 노드 상세의 이력 차트: 용량 행마다 사용률(0~100%) 하나, 디스크 I/O(읽기·쓰기)와 네트워크(수신·송신).
// 속도 차트의 세로축은 기간 최댓값을 1·2·5×10ⁿ MB/s 로 올린 값이다.

type RateField = keyof Omit<StorageIoPoint, "ts">;
interface RateLine {
  key: "in" | "out";
  label: string;
  field: RateField;
}

const DISK: RateLine[] = [
  { key: "in", label: "읽기", field: "read_bps" },
  { key: "out", label: "쓰기", field: "write_bps" },
];
const NET: RateLine[] = [
  { key: "in", label: "수신", field: "rx_bps" },
  { key: "out", label: "송신", field: "tx_bps" },
];

/** 속도 축 꼭대기 (MB/s): 1·2·5×10ⁿ 중 v 이상인 가장 작은 값. 0.1 아래로는 내리지 않는다 (쉬는 노드의 작은 값이 축을 다 채우지 않게). */
export function niceMax(v: number): number {
  const top = Math.max(v, 0.1);
  const p = 10 ** Math.floor(Math.log10(top));
  return [1, 2, 5].map((m) => m * p).find((m) => m >= top * (1 - 1e-9)) ?? 10 * p;
}

const rateAxis = (v: number) => String(Number(v.toPrecision(3)));
const rateValue = (v: number | null) => (v === null ? "—" : fmtRate(v * MB));
const usageValue = (v: number | null) => fmtUsage(v, 1);

/** 용량 행 하나의 사용률. 툴팁에 그 칸의 사용/크기를 덧붙인다. */
function CapacityChart({ row, history }: { row: StorageCapacitySeries; history: StorageHistory }) {
  const drawn = useMemo(() => {
    const detail = (i: number) => {
      const p = row.points[i];
      if (p.used_bytes === null || p.size_bytes === null) return null;
      return <span className="muted"> {fmtBytePair(p.used_bytes, p.size_bytes)}</span>;
    };
    const values = row.points.map((p) => p.used_pct);
    const series: ChartSeries[] = [{ key: "used", label: "사용률", tip: "사용률", values, draw: "both", detail }];
    const last = values.reduce<number | null>((acc, v) => (v === null ? acc : v), null);
    return { series, last, times: row.points.map((p) => p.ts) };
  }, [row]);

  return (
    <HistoryPlot
      grid={history}
      times={drawn.times}
      series={drawn.series}
      yMax={100}
      axis={percentAxis}
      value={usageValue}
      label={`${row.label} ${rangeLabel[history.range]} 용량 이력, 최근 사용률 ${fmtUsage(drawn.last)}`}
      head={
        <>
          <span className="name" title={row.label}>
            {row.label}
          </span>
          <span className="sum">최근 {fmtUsage(drawn.last)}</span>
        </>
      }
    />
  );
}

/** 노드 전체 속도 두 선 (MB/s). 제목 옆에 범례, 오른쪽에 기간 최댓값. */
function RateChart({ title, lines, history }: { title: string; lines: RateLine[]; history: StorageHistory }) {
  const drawn = useMemo(() => {
    const series: ChartSeries[] = lines.map((l) => ({
      key: l.key,
      label: l.label,
      tip: l.label,
      draw: "line",
      values: history.io.map((p) => {
        const v = p[l.field];
        return v === null ? null : v / MB;
      }),
    }));
    const max = series.reduce((m, s) => s.values.reduce<number>((a, v) => (v === null ? a : Math.max(a, v)), m), 0);
    return { series, max, times: history.io.map((p) => p.ts) };
  }, [lines, history]);

  return (
    <HistoryPlot
      grid={history}
      times={drawn.times}
      series={drawn.series}
      yMax={niceMax(drawn.max)}
      axis={rateAxis}
      value={rateValue}
      label={`${title} ${rangeLabel[history.range]} 이력, 최대 ${fmtRate(drawn.max * MB)}`}
      head={
        <>
          <span className="name">{title}</span>
          <span className="keys">
            <SeriesKeys items={lines} />
          </span>
          <span className="sum">최대 {fmtRate(drawn.max * MB)}</span>
        </>
      }
    />
  );
}

/**
 * 차트 묶음. 용량 차트는 상세의 용량 표 순서이고 지금은 없는 행(기간 안에 샘플만 남은 것)은 뒤에 붙는다.
 * 기간 안에 값이 하나도 없는 속도 차트는 그리지 않는다 (디스크·NIC 가 없는 노드). 기간을 바꾸는 동안은 흐리게 둔다.
 */
export function StorageCharts({
  history,
  capacity,
  stale,
}: {
  history: StorageHistory;
  capacity: StorageCapacity[];
  stale: boolean;
}) {
  const order = new Map(capacity.map((c, i) => [c.id, i]));
  const rows = [...history.capacity].sort((a, b) => (order.get(a.id) ?? order.size) - (order.get(b.id) ?? order.size));
  const has = (lines: RateLine[]) => history.io.some((p) => lines.some((l) => p[l.field] !== null));
  const disk = has(DISK);
  const net = has(NET);
  if (rows.length === 0 && !disk && !net) return <div className="empty">이력이 없습니다.</div>;

  return (
    <div className={`hist-grid${stale ? " stale" : ""}`}>
      {rows.map((row) => (
        <CapacityChart key={`${history.range}:${row.id}`} row={row} history={history} />
      ))}
      {disk && <RateChart key={`${history.range}:disk`} title="디스크 I/O" lines={DISK} history={history} />}
      {net && <RateChart key={`${history.range}:net`} title="네트워크" lines={NET} history={history} />}
    </div>
  );
}
