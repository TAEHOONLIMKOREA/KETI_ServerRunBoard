import { useEffect, useRef } from "react";
import type { Group } from "../../types";

/**
 * 표 칸 안의 그룹 고르기 (계정 탭). 누르면 체크 목록이 펼쳐지고, 고를 때마다 onChange 로 그룹 전부를 넘긴다.
 * '전체' 그룹은 보이지 않는다 (승인된 계정 모두가 든다). 목록 밖을 누르면 접힌다.
 */
export function GroupPicker({
  groups,
  value,
  label,
  disabled,
  onChange,
}: {
  groups: Group[];
  value: number[];
  label: string;
  disabled?: boolean;
  onChange: (ids: number[]) => void;
}) {
  const ref = useRef<HTMLDetailsElement>(null);
  const choices = groups.filter((g) => !g.builtin);
  const chosen = choices.filter((g) => value.includes(g.id));
  const summary = chosen.length > 0 ? chosen.map((g) => g.name).join(", ") : "없음";

  useEffect(() => {
    function close(e: MouseEvent) {
      if (ref.current?.open && !ref.current.contains(e.target as Node)) ref.current.open = false;
    }
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);

  return (
    <details className="picker" ref={ref}>
      <summary title={summary} aria-label={`${label}: ${summary}`}>
        <span className={chosen.length > 0 ? undefined : "muted"}>{summary}</span>
      </summary>
      <div className="picker-menu" role="group" aria-label={label}>
        {choices.length === 0 ? (
          <span className="muted">그룹이 없습니다. 그룹 탭에서 만듭니다.</span>
        ) : (
          choices.map((g) => (
            <label key={g.id}>
              <input
                type="checkbox"
                checked={value.includes(g.id)}
                disabled={disabled}
                onChange={(e) =>
                  onChange(e.target.checked ? [...value, g.id] : value.filter((id) => id !== g.id))
                }
              />
              {g.name}
            </label>
          ))
        )}
      </div>
    </details>
  );
}
