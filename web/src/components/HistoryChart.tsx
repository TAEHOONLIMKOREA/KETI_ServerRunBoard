import { type KeyboardEvent, type PointerEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { fmtClock, fmtDay, fmtMemPair, fmtPct, fmtStamp, rangeLabel } from "../format";
import type { GpuSeries, HistoryPoint, HistoryRange, NodeHistory } from "../types";

// 이력 차트 (인라인 SVG). 고정 격자의 칸마다 값이 하나인 series 몇 개를 0~yMax 세로축 하나에 그린다.
// GPU 는 0~100% 에 사용률 평균(면), 사용률 최대(얇은 선), 메모리 사용 비율(선)이고, 스토리지 상세는 용량 행마다
// 사용률(면과 선) 하나, 디스크 I/O·네트워크는 속도 선 둘이다. null 칸은 0 이 아니라 끊긴 자리로 둔다.
// SVG 는 가로·세로 모두 0~100 백분율 좌표로 그려 상자에 맞춰 늘린다 (선 굵기는 non-scaling-stroke 로 고정).
// 글자·십자선·툴팁은 HTML 로 같은 백분율 위치에 얹어 늘어나지 않게 한다. 색은 styles.css 의 --hist-* 이고
// series 의 key 가 선·점·견본의 class 다.

/** 차트의 값 한 줄. values 는 격자 칸마다 하나 (null 은 빈 칸). */
export interface ChartSeries {
  key: string; // 선·점·견본의 class
  label: string; // 범례
  tip: string; // 툴팁의 이름
  values: (number | null)[];
  draw: "area" | "line" | "both"; // 면(바닥까지 닫는다), 선, 면 위에 선
  detail?: (i: number) => ReactNode; // 툴팁에서 값 뒤에 붙는 흐린 글자
}

/** 격자: 기간, 칸 간격, 첫 칸의 시작과 마지막 칸의 끝 (GPU·스토리지 이력이 같은 필드를 준다). */
export interface ChartGrid {
  range: HistoryRange;
  step_s: number;
  from_ts: number;
  to_ts: number;
}

const SERIES = [
  { key: "avg", label: "사용률 평균", tip: "사용률 평균", draw: "area" },
  { key: "max", label: "사용률 최대", tip: "사용률 최대", draw: "line" },
  { key: "memory", label: "메모리 사용 비율", tip: "메모리", draw: "line" },
] as const;
type SeriesKey = (typeof SERIES)[number]["key"];
type Values = Record<SeriesKey, number | null>;

const RANGES: HistoryRange[] = ["24h", "7d"];
const EDGE_PCT = 4; // 양 끝에서 이만큼 안쪽의 눈금은 글자가 상자 밖으로 나가므로 선만 긋는다
const TIP_PX = 200; // 툴팁이 십자선 옆에 차지하는 폭 어림값 (띄우는 간격 10px 포함)
const clamp = (v: number) => Math.max(0, Math.min(100, v));
const pct = (v: number | null) => fmtPct(v === null ? null : Math.round(v));

function valuesOf(p: HistoryPoint, memTotal: number): Values {
  const memory = p.mem_avg_mb === null || memTotal <= 0 ? null : (p.mem_avg_mb / memTotal) * 100;
  return { avg: p.util_avg, max: p.util_max, memory };
}

/** null 로 끊긴 구간마다 선 하나. 값은 세로 백분율(0~100)이다. 칸 i 는 가로 [i, i+1] / n 이고 값은 칸 가운데에 찍는다.
 *  구간 양 끝은 칸 가장자리까지 늘려 점 하나짜리 구간도 보이게 한다. area 는 같은 선을 바닥까지 닫은 면이다. */
function paths(vals: (number | null)[]): { line: string; area: string } {
  const x = (i: number) => ((i / vals.length) * 100).toFixed(2);
  let line = "";
  let area = "";
  let start = -1;
  let run = "";
  vals.forEach((v, i) => {
    if (v === null) return;
    const y = (100 - clamp(v)).toFixed(1);
    if (start < 0) {
      start = i;
      run = `${x(i)} ${y}`;
    }
    run += `L${x(i + 0.5)} ${y}`;
    if (i + 1 === vals.length || vals[i + 1] === null) {
      run += `L${x(i + 1)} ${y}`;
      line += `M${run}`;
      area += `M${x(start)} 100L${run}L${x(i + 1)} 100Z`;
      start = -1;
    }
  });
  return { line, area };
}

interface Tick {
  at: number; // 가로 위치 %
  label: string | null;
}

/** x 축 눈금 (현지 시각). 24시간은 6시간마다, 7일은 자정마다이고 자정은 날짜로 적는다. */
function ticks(h: ChartGrid): Tick[] {
  const daily = h.range === "7d";
  const out: Tick[] = [];
  const d = new Date(h.from_ts * 1000);
  d.setHours(daily ? 0 : d.getHours(), 0, 0, 0);
  while (d.getTime() < h.to_ts * 1000) {
    const ts = d.getTime() / 1000;
    if (ts > h.from_ts && (daily || d.getHours() % 6 === 0)) {
      const at = ((ts - h.from_ts) / (h.to_ts - h.from_ts)) * 100;
      const label = d.getHours() === 0 ? fmtDay(ts) : fmtClock(ts);
      out.push({ at, label: at < EDGE_PCT || at > 100 - EDGE_PCT ? null : label });
    }
    if (daily) d.setDate(d.getDate() + 1);
    else d.setHours(d.getHours() + 1);
  }
  return out;
}

/** 범례 견본과 이름. 견본 모양(면은 상자, 선은 짧은 선)은 key 의 class 가 정한다. */
export function SeriesKeys({ items }: { items: readonly { key: string; label: string }[] }) {
  return (
    <>
      {items.map((s) => (
        <span key={s.key} className="legend-item">
          <i className={`hkey ${s.key}`} />
          {s.label}
        </span>
      ))}
    </>
  );
}

/** GPU 차트 묶음 위에 한 번 두는 범례. */
export function HistoryLegend() {
  return (
    <div className="legend" aria-label="이력 차트 범례">
      <SeriesKeys items={SERIES} />
    </div>
  );
}

/** 이력 기간. URL ?range= 에 두어 주소로 공유한다. */
export function useHistoryRange(): [HistoryRange, (next: HistoryRange) => void] {
  const [params, setParams] = useSearchParams();
  const range = RANGES.find((r) => r === params.get("range")) ?? RANGES[0];

  function select(next: HistoryRange) {
    setParams(
      (prev) => {
        prev.set("range", next);
        return prev;
      },
      { replace: true },
    );
  }

  return [range, select];
}

/** 이력 제목 줄: 기간 선택, 받은 이력의 칸 간격과 끝 시각. */
export function HistoryHead({
  range,
  onSelect,
  grid,
}: {
  range: HistoryRange;
  onSelect: (next: HistoryRange) => void;
  grid?: ChartGrid;
}) {
  const step = grid && (grid.step_s >= 3600 ? `${grid.step_s / 3600}시간` : `${grid.step_s / 60}분`);
  return (
    <div className="hist-head">
      <h2>이력</h2>
      <div className="seg" role="group" aria-label="이력 기간">
        {RANGES.map((r) => (
          <button key={r} type="button" aria-pressed={r === range} onClick={() => onSelect(r)}>
            {rangeLabel[r]}
          </button>
        ))}
      </div>
      {grid && (
        <span className="muted">
          {step} 단위 · {fmtStamp(grid.to_ts)} 까지
        </span>
      )}
    </div>
  );
}

interface PlotProps {
  grid: ChartGrid;
  times: number[]; // 칸 시작 시각. series 의 values 와 길이가 같다
  series: ChartSeries[]; // 앞의 것이 위에 그려진다. 바뀔 때만 새 배열을 준다 (useMemo)
  yMax: number; // 세로축 꼭대기. 바닥은 0
  axis: (v: number) => string; // 세로축 글자 (꼭대기, 가운데, 0)
  value: (v: number | null) => string; // 툴팁의 값
  head: ReactNode; // 차트 위 한 줄
  label: string; // 읽어 주는 이름
}

/** 차트 한 장. 마우스·터치로 가리키거나 포커스한 뒤 화살표 키로 칸을 옮기면 그 시각의 값이 툴팁에 뜬다. */
export function HistoryPlot({ grid, times, series, yMax, axis, value, head, label }: PlotProps) {
  const plot = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<{ i: number; flip: boolean } | null>(null);
  const n = times.length;
  const scale = 100 / yMax; // 값 → 세로 백분율
  const drawn = useMemo(
    () => series.map((s) => paths(s.values.map((v) => (v === null ? null : v * scale)))),
    [series, scale],
  );
  const marks = useMemo(() => ticks(grid), [grid]);
  // 터치로 띄운 툴팁은 손을 떼도 남는다. 가로로 끈 뒤에는 포커스가 없어 blur 가 오지 않으므로
  // 다른 곳을 누르면 닫는다. 세로 스크롤·두 손가락 확대처럼 브라우저가 가져간 터치는 pointercancel 로 닫는다.
  const open = hover !== null;
  useEffect(() => {
    if (!open) return;
    const away = (e: Event) => {
      if (!plot.current?.contains(e.target as Node)) setHover(null);
    };
    document.addEventListener("pointerdown", away, true);
    return () => document.removeEventListener("pointerdown", away, true);
  }, [open]);
  const gridLines = `M0 0H100M0 50H100M0 100H100${marks.map((t) => `M${t.at.toFixed(2)} 0V100`).join("")}`;

  /** 칸 i 를 가리킨다. 툴팁은 차트 왼쪽 절반이면 십자선 오른쪽, 오른쪽 절반이면 왼쪽에 띄우되
   *  그쪽 화면에 자리가 없으면 반대쪽으로 옮긴다 (맨 왼쪽·오른쪽 차트에서 화면 밖으로 나가지 않게). */
  function place(i: number) {
    const at = Math.max(0, Math.min(n - 1, i));
    const r = plot.current?.getBoundingClientRect();
    const x = r ? r.left + ((at + 0.5) / n) * r.width : 0; // 십자선의 화면 x
    const room = document.documentElement.clientWidth - x; // 십자선 오른쪽 자리
    const flip = (at + 0.5) / n > 0.5 ? x >= TIP_PX || x > room : room < TIP_PX && x > room;
    return { i: at, flip };
  }

  function pick(e: PointerEvent<HTMLDivElement>) {
    const r = e.currentTarget.getBoundingClientRect();
    setHover(place(Math.floor(((e.clientX - r.left) / r.width) * n)));
  }

  function onKey(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key === "Escape") return setHover(null);
    const at = hover?.i ?? n - 1;
    const step = e.shiftKey ? 12 : 1; // Shift 는 12칸씩 (24시간은 1시간, 7일은 12시간)
    const moves: Record<string, number> = { ArrowLeft: at - step, ArrowRight: at + step, Home: 0, End: n - 1 };
    if (!(e.key in moves)) return;
    e.preventDefault();
    setHover(place(moves[e.key]));
  }

  if (n === 0) return null;
  const at = hover !== null && hover.i < n ? hover : null; // 다시 읽은 격자가 짧아졌으면 툴팁을 닫는다
  const left = at === null ? 0 : ((at.i + 0.5) / n) * 100;

  return (
    <div className="hchart">
      <div className="hchart-head">{head}</div>
      <div className="hchart-body">
        <div className="hchart-y" aria-hidden="true">
          <span style={{ top: "0%" }}>{axis(yMax)}</span>
          <span style={{ top: "50%" }}>{axis(yMax / 2)}</span>
          <span style={{ top: "100%" }}>{axis(0)}</span>
        </div>
        <div
          ref={plot}
          className="hchart-plot"
          role="img"
          aria-label={`${label}. 화살표 키로 시각을 옮깁니다`}
          tabIndex={0}
          onPointerDown={pick}
          onPointerMove={pick}
          onPointerLeave={(e) => e.pointerType !== "touch" && setHover(null)}
          onPointerCancel={() => setHover(null)}
          onFocus={() => setHover((h) => h ?? place(n - 1))}
          onBlur={() => setHover(null)}
          onKeyDown={onKey}
        >
          {/* 면을 먼저, 선은 뒤 series 부터 그려 앞 series 의 선이 위에 온다 */}
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
            <path className="grid" d={gridLines} />
            {series.map(
              (s, k) => s.draw !== "line" && <path key={`area:${s.key}`} className="area" d={drawn[k].area} />,
            )}
            {series
              .map((s, k) => s.draw !== "area" && <path key={`line:${s.key}`} className={s.key} d={drawn[k].line} />)
              .reverse()}
          </svg>
          {at !== null && (
            <>
              <i className="hchart-cross" style={{ left: `${left}%` }} />
              {series.map(({ key, values }) => {
                const v = values[at.i];
                if (v === null) return null;
                const style = { left: `${left}%`, top: `${100 - clamp(v * scale)}%` };
                return <i key={key} className={`hchart-dot ${key}`} style={style} />;
              })}
              <div className={`hchart-tip${at.flip ? " flip" : ""}`} style={{ left: `${left}%` }}>
                <div className="when">
                  {fmtStamp(times[at.i])}~{fmtClock(times[at.i] + grid.step_s)}
                </div>
                {series.map(({ key, tip, values, detail }) => (
                  <div key={key}>
                    <i className={`hkey ${key}`} />
                    <b>{value(values[at.i])}</b> {tip}
                    {detail?.(at.i)}
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
        <div className={`hchart-x${grid.range === "7d" ? " daily" : ""}`} aria-hidden="true">
          {marks.map(
            (t) =>
              t.label && (
                <span key={t.at} style={{ left: `${t.at}%` }}>
                  {t.label}
                </span>
              ),
          )}
        </div>
      </div>
    </div>
  );
}

/** 0~100% 차트의 세로축 글자 */
export const percentAxis = (v: number) => `${v}%`;

/** GPU 한 장의 차트: 0~100% 에 사용률 평균·최대와 메모리 사용 비율. */
export function HistoryChart({ gpu, history }: { gpu: GpuSeries; history: NodeHistory }) {
  const drawn = useMemo(() => {
    const vals = gpu.points.map((p) => valuesOf(p, gpu.mem_total_mb));
    const utils = vals.flatMap((v) => (v.avg === null ? [] : [v.avg]));
    const mean = utils.length ? utils.reduce((a, b) => a + b, 0) / utils.length : null;
    const memory = (i: number) => {
      const used = gpu.points[i].mem_avg_mb;
      return used === null ? null : <span className="muted"> {fmtMemPair(Math.round(used), gpu.mem_total_mb)}</span>;
    };
    const series: ChartSeries[] = SERIES.map((s) => ({
      ...s,
      values: vals.map((v) => v[s.key]),
      detail: s.key === "memory" ? memory : undefined,
    }));
    return { series, mean, times: gpu.points.map((p) => p.ts) };
  }, [gpu]);
  const label = `[${gpu.index}] ${gpu.name} ${rangeLabel[history.range]} 이력, 평균 사용률 ${pct(drawn.mean)}`;

  return (
    <HistoryPlot
      grid={history}
      times={drawn.times}
      series={drawn.series}
      yMax={100}
      axis={percentAxis}
      value={pct}
      label={label}
      head={
        <>
          <span className="idx">[{gpu.index}]</span>
          <span className="name" title={gpu.name}>
            {gpu.name}
          </span>
          <span className="sum">평균 {pct(drawn.mean)}</span>
        </>
      }
    />
  );
}

/** 차트 묶음: 범례 한 번, GPU 마다 차트 하나. 기간을 바꾸는 동안(stale)은 앞 기간의 차트를 흐리게 둔다.
 *  차트는 기간마다 새로 만든다. 가리키던 칸 번호는 앞 기간 격자의 것이라 새 격자에서는 다른 시각이 된다. */
export function HistoryCharts({ history, stale }: { history: NodeHistory; stale: boolean }) {
  if (history.gpus.length === 0) return <div className="empty">GPU 가 없습니다.</div>;
  const empty = history.gpus.every((g) => g.points.every((p) => p.util_avg === null && p.mem_avg_mb === null));
  if (empty) return <div className="empty">이력이 없습니다.</div>;
  return (
    <>
      <HistoryLegend />
      <div className={`hist-grid${stale ? " stale" : ""}`}>
        {history.gpus.map((g) => (
          <HistoryChart key={`${history.range}:${g.uuid}`} gpu={g} history={history} />
        ))}
      </div>
    </>
  );
}
