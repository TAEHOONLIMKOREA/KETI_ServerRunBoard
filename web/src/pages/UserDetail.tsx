import { Link, useParams } from "react-router-dom";
import { useUser } from "../api";
import { ErrorBox, Loading } from "../components/Status";
import { WorkloadTable } from "../components/Tables";
import { fmtGb } from "../format";

export default function UserDetail() {
  const { username = "" } = useParams();
  const { data, error, isLoading } = useUser(username);
  if (isLoading) return <Loading />;
  if (error) return <ErrorBox error={error} />;
  if (!data) return null;
  const u = data.user;

  return (
    <>
      <div className="controls">
        <h1 style={{ margin: 0 }}>{u.display_name}</h1>
        {u.username && <span className="muted">{u.username}</span>}
      </div>
      {u.username === null && (
        <p className="note">
          소유자 지정 방법은 <Link to="/manual">메뉴얼</Link>에 있습니다.
        </p>
      )}
      <div className="summary">
        <div className="stat">
          <b>{u.workloads}</b>
          <span>작업</span>
        </div>
        <div className="stat">
          <b>{u.gpus}</b>
          <span>GPU</span>
        </div>
        <div className="stat">
          <b>{fmtGb(u.mem_used_mb)}</b>
          <span>메모리 점유</span>
        </div>
        <div className={`stat ${u.unknown_sessions ? "warn" : ""}`}>
          <b>{u.unknown_sessions}</b>
          <span>미확인 세션</span>
        </div>
      </div>
      <WorkloadTable workloads={data.workloads} />
    </>
  );
}
