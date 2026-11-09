import { CRIT_BADGES, WARN_BADGES, healthLabel } from "../format";
import type { StorageHealth } from "../types";

export function Badge({ text, kind }: { text: string; kind?: "warn" | "crit" | "type" }) {
  const cls = kind ?? (CRIT_BADGES.has(text) ? "crit" : WARN_BADGES.has(text) ? "warn" : "");
  return <span className={`badge ${cls}`}>{text}</span>;
}

export function Badges({ items }: { items: string[] }) {
  if (!items.length) return null;
  return (
    <>
      {items.map((b) => (
        <Badge key={b} text={b} />
      ))}
    </>
  );
}

/** 스토리지 항목(볼륨·디스크·어레이)의 건강: 양호(중립)·주의(주황)·위험(빨강). */
export function HealthBadge({ health }: { health: StorageHealth }) {
  return <span className={health === "ok" ? "badge" : `badge ${health}`}>{healthLabel[health]}</span>;
}
