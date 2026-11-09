import type { ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { AdminNodes } from "../components/admin/AdminNodes";
import { AdminNotices } from "../components/admin/AdminNotices";
import { AdminServices } from "../components/admin/AdminServices";
import { AdminUsers } from "../components/admin/AdminUsers";

const TABS: { key: string; label: string; render: () => ReactNode }[] = [
  { key: "users", label: "사용자", render: () => <AdminUsers /> },
  { key: "services", label: "공용 서비스", render: () => <AdminServices /> },
  { key: "nodes", label: "서버(노드)", render: () => <AdminNodes /> },
  { key: "notices", label: "공지", render: () => <AdminNotices /> },
];

/** 관리: 사용자·공용 서비스(DB 의 등록 정보), 서버(노드), 공지. 탭은 URL ?tab= 에 둔다. */
export default function Admin() {
  const [params, setParams] = useSearchParams();
  const tab = TABS.find((t) => t.key === params.get("tab")) ?? TABS[0];

  return (
    <>
      <div className="controls">
        <h1 style={{ margin: 0 }}>관리</h1>
      </div>
      <div className="tabs" role="tablist">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={t.key === tab.key}
            onClick={() => setParams({ tab: t.key }, { replace: true })}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab.render()}
    </>
  );
}
