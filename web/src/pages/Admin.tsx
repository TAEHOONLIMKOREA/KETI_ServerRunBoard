import type { ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { useMe } from "../api";
import { AdminAccounts } from "../components/admin/AdminAccounts";
import { AdminNodes } from "../components/admin/AdminNodes";
import { AdminNotices } from "../components/admin/AdminNotices";
import { AdminServices } from "../components/admin/AdminServices";
import { AdminUsers } from "../components/admin/AdminUsers";

const TABS: { key: string; label: string; render: () => ReactNode }[] = [
  { key: "accounts", label: "계정", render: () => <AdminAccounts /> },
  { key: "users", label: "사용자", render: () => <AdminUsers /> },
  { key: "services", label: "공용 서비스", render: () => <AdminServices /> },
  { key: "nodes", label: "서버(노드)", render: () => <AdminNodes /> },
  { key: "notices", label: "공지", render: () => <AdminNotices /> },
];

/** 관리 (관리자만): 로그인 계정, 사용자·공용 서비스(DB 의 등록 정보), 서버(노드), 공지. 탭은 URL ?tab= 에 둔다. */
export default function Admin() {
  const { data: me } = useMe();
  const [params, setParams] = useSearchParams();
  const tab = TABS.find((t) => t.key === params.get("tab")) ?? TABS[0];

  if (me?.role !== "admin") return <div className="empty">권한이 없습니다.</div>;
  const pending = me.pending_count ?? 0;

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
            {t.key === "accounts" && pending > 0 ? `${t.label} ${pending}` : t.label}
          </button>
        ))}
      </div>
      {tab.render()}
    </>
  );
}
