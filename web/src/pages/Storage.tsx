import { useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useStorageOverview } from "../api";
import { NoNodes } from "../components/NoNodes";
import { ErrorBox, Loading } from "../components/Status";
import { StorageCard } from "../components/StorageCard";
import { fmtBytePair } from "../format";
import { STORAGE_FOLDED_KEY, STORAGE_PINNED_KEY, useStoredKeys } from "../prefs";
import { matchStorage, searchSuffix, useSearchQuery } from "../search";
import type { StorageSummary } from "../types";

/** 대시보드 위 한 줄: 노드 수와 전체 사용량, 위험·주의 노드 수 (끊긴 노드도 마지막 값으로 센다). */
function SummaryLine({ summary: s }: { summary: StorageSummary }) {
  return (
    <div className="storage-sum">
      <span>
        스토리지 <b>{s.nodes}</b>대 · 사용 <b>{fmtBytePair(s.used_bytes, s.size_bytes)}</b>
      </span>
      {s.nodes_crit > 0 && <span className="badge crit">위험 {s.nodes_crit}</span>}
      {s.nodes_warn > 0 && <span className="badge warn">주의 {s.nodes_warn}</span>}
    </div>
  );
}

/**
 * 스토리지 노드 카드 격자. 고정한 카드가 먼저 오고, 두 묶음 안에서는 서버가 준 순서(처음 본 순서)를 지킨다.
 * 검색은 카드를 통째로 거르고, 결과가 없으면 같은 검색어로 GPU 대시보드에서 찾는 링크를 단다.
 * overview 는 헤더와 같은 조회(5초)를 같이 쓴다.
 */
export default function Storage() {
  const { data, error, isLoading } = useStorageOverview();
  const [params] = useSearchParams();
  const q = useSearchQuery();
  const [pinned, togglePin] = useStoredKeys(STORAGE_PINNED_KEY);
  const [folded, toggleFold] = useStoredKeys(STORAGE_FOLDED_KEY);

  const nodes = useMemo(() => {
    const shown = (data?.nodes ?? []).filter((n) => matchStorage(n, q));
    return [...shown.filter((n) => pinned.has(n.key)), ...shown.filter((n) => !pinned.has(n.key))];
  }, [data, q, pinned]);

  if (isLoading) return <Loading />;
  if (error) return <ErrorBox error={error} />;
  if (!data) return null;

  return (
    <>
      {data.nodes.length > 0 && <SummaryLine summary={data.summary} />}
      {nodes.length === 0 ? (
        <div className="empty">
          {data.nodes.length === 0 ? (
            <NoNodes />
          ) : (
            <>
              검색 결과가 없습니다.{" "}
              <Link to={{ pathname: "/", search: searchSuffix(params) }} className="view-link">
                GPU 서버에서 찾기
              </Link>
            </>
          )}
        </div>
      ) : (
        <div className="node-grid">
          {nodes.map((node) => (
            <StorageCard
              key={node.key}
              node={node}
              pinned={pinned.has(node.key)}
              folded={folded.has(node.key)}
              onPin={() => togglePin(node.key)}
              onFold={() => toggleFold(node.key)}
            />
          ))}
        </div>
      )}
    </>
  );
}
