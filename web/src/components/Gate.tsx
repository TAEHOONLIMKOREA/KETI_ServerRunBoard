import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useMe } from "../api";
import { useLogout } from "../auth";
import type { Me } from "../types";
import { AuthCard } from "./AuthCard";
import { ErrorBox, Loading } from "./Status";

/**
 * 로그인 문지기 (레이아웃 경로). 헤더가 있는 화면 전체와 터미널 창을 감싼다.
 * 계정을 읽는 중이면 불러오는 중, 읽지 못했으면 오류와 다시 시도 (서버가 멈춘 것을 로그아웃으로 보지 않는다),
 * 로그인하지 않았으면 /login?next=<지금 주소>, 대기자면 대기 화면만 보인다.
 */
export default function Gate() {
  const { data: me, error, refetch, isFetching } = useMe();
  const { pathname, search } = useLocation();

  if (me === undefined) {
    return (
      <div className="container">
        {error ? (
          <>
            <ErrorBox error={error} />
            <button type="button" className="btn" disabled={isFetching} onClick={() => void refetch()}>
              다시 시도
            </button>
          </>
        ) : (
          <Loading />
        )}
      </div>
    );
  }
  if (me === null) {
    const here = pathname + search;
    return <Navigate replace to={here === "/" ? "/login" : `/login?next=${encodeURIComponent(here)}`} />;
  }
  if (me.role === "pending") return <Pending me={me} />;
  return <Outlet />;
}

/** 승인 대기 화면. 관리자가 승인하면 useMe 가 15초 안에 다시 읽어 원래 화면이 열린다. */
function Pending({ me }: { me: Me }) {
  const logout = useLogout();
  return (
    <AuthCard>
      <div className="auth-pending">
        <h1>승인 대기 중</h1>
        <p>
          {me.name} · {me.affiliation}
        </p>
        <button type="button" className="btn" disabled={logout.isPending} onClick={() => logout.mutate()}>
          로그아웃
        </button>
      </div>
    </AuthCard>
  );
}
