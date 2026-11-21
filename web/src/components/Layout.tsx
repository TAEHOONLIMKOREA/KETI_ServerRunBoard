import { Link, Outlet, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useMe, useOverview, useStorageOverview } from "../api";
import logo from "../assets/KETI.png";
import { NoticeBanner } from "./Notices";

/** 헤더 메뉴 버튼. 지금 화면이 속한 메뉴가 켜진다. 관리는 관리자에게만 보인다. */
const MENU = [
  { to: "/", label: "GPU 서버", section: "gpu" },
  { to: "/storage", label: "스토리지", section: "storage" },
  { to: "/ports", label: "포트", section: "ports" },
  { to: "/manual", label: "메뉴얼", section: "manual" },
  { to: "/admin", label: "관리", section: "admin" },
] as const;

type Section = (typeof MENU)[number]["section"] | "account";

function under(pathname: string, base: string): boolean {
  return pathname === base || pathname.startsWith(`${base}/`);
}

/** 스토리지·포트·메뉴얼·관리·내 정보가 아닌 화면(GPU 대시보드, 전체 GPU 표, 노드·사용자·작업 상세, 없는 주소)은 모두 GPU 서버 메뉴다. */
function sectionOf(pathname: string): Section {
  if (under(pathname, "/storage")) return "storage";
  if (under(pathname, "/ports")) return "ports";
  if (under(pathname, "/manual")) return "manual";
  if (under(pathname, "/admin")) return "admin";
  if (under(pathname, "/account")) return "account";
  return "gpu";
}

/**
 * 상단 헤더: KETI 로고와 제목, 메뉴 버튼(GPU 서버·스토리지·포트·메뉴얼·관리), 검색창, 지금 메뉴의 연결된 노드 수, 내 이름(내 정보로 간다).
 * 검색어는 URL ?q= 로 그 메뉴의 대시보드에 전달한다 (스토리지 화면이면 /storage, 나머지는 GPU 대시보드).
 * 전체 GPU 표(/gpus)와 전체 포트(/ports)에서는 그 표를 그 자리에서 거른다 (정렬·로컬 포함은 그대로).
 * overview 는 하나만 읽는다: 스토리지 화면이면 스토리지 overview(5초), 나머지는 GPU overview(1초).
 * 그 아래 공지 배너도 그 overview 로 그린다 (요청을 더 하지 않는다).
 */
export default function Layout() {
  const [params, setParams] = useSearchParams();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const { data: me } = useMe();
  const section = sectionOf(pathname);
  const storage = section === "storage";
  const gpu = useOverview(!storage);
  const sto = useStorageOverview(storage);
  const data = storage ? sto.data : gpu.data;
  const q = params.get("q") ?? "";
  const connected = data ? data.summary.nodes - data.summary.nodes_offline : null;
  const isAdmin = me?.role === "admin";
  // 관리 메뉴의 수: 가입 신청과 어느 그룹에도 없는(미배정) 노드. 둘 다 관리자가 할 일이다
  const pending = isAdmin ? (me.pending_count ?? 0) + (me.unassigned_count ?? 0) : 0;

  function onSearch(value: string) {
    if (pathname === "/gpus" || pathname === "/ports") {
      setParams(
        (prev) => {
          if (value.trim()) prev.set("q", value);
          else prev.delete("q");
          return prev;
        },
        { replace: true },
      );
      return;
    }
    const search = value.trim() ? `?q=${encodeURIComponent(value)}` : "";
    navigate({ pathname: storage ? "/storage" : "/", search }, { replace: true });
  }

  return (
    <div className="container">
      <header className="topbar">
        <Link to="/" className="brand">
          <span className="logo">
            <img src={logo} alt="한국전자기술연구원" />
          </span>
          <span className="brand-title">KETI Server RunBoard</span>
        </Link>
        <nav className="topnav" aria-label="메뉴">
          {MENU.filter((m) => m.section !== "admin" || isAdmin).map((m) => (
            <Link key={m.to} to={m.to} aria-current={m.section === section ? "page" : undefined}>
              {m.label}
              {m.section === "admin" && pending > 0 && (
                <>
                  {" "}
                  <span className="menu-count">{pending}</span>
                </>
              )}
            </Link>
          ))}
        </nav>
        <input className="search" placeholder="검색" value={q} onChange={(e) => onSearch(e.target.value)} />
        <span className="nodecount">
          연결된 노드 <b>{connected ?? "—"}</b>
          {data && <span className="muted"> / {data.summary.nodes}</span>}
        </span>
        {me && (
          <Link to="/account" className="account" aria-current={section === "account" ? "page" : undefined}>
            {me.name}
          </Link>
        )}
      </header>
      <NoticeBanner notices={data?.notices ?? []} />
      <Outlet />
    </div>
  );
}
