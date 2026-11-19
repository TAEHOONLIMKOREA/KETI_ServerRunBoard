import { type FormEvent, useState } from "react";
import { admin, useAccounts, useAdminAction, useGroups, useMe } from "../../api";
import { fmtStamp, roleLabel } from "../../format";
import type { AdminAccount, Role } from "../../types";
import { ErrorBox, Loading } from "../Status";
import { FormError, FormOk, useFlash } from "./common";
import { GroupPicker } from "./GroupPicker";

const ROLES: Role[] = ["pending", "user", "admin"];

/** 계정 하나에 하는 일. 한 mutation 으로 받아 오류(마지막 관리자 409 등)를 탭 위 한 줄에 보인다. */
type Change =
  | { kind: "role"; account: AdminAccount; role: Role }
  | { kind: "groups"; account: AdminAccount; groupIds: number[] }
  | { kind: "password"; account: AdminAccount; password: string }
  | { kind: "delete"; account: AdminAccount };

function who(a: AdminAccount): string {
  return `${a.name} (${a.login_id})`;
}

/**
 * 로그인 계정. 가입하면 대기자이고 관리자가 이용자나 관리자로 승인한다. 대기자 줄이 맨 위다.
 * 그룹 칸에서 든 그룹을 고르면 바로 저장된다. 대기자도 고를 수 있어 승인하기 전에 그룹을 정해 둔다 (이용자는 자기 그룹과
 * '전체' 그룹의 서버만 본다).
 * 자기 줄은 역할과 삭제를 막는다 (관리 화면을 쓰는 중에 권한을 잃지 않게). 비밀번호 재설정도 막는다:
 * 재설정은 그 계정의 세션을 모두 끝내 자기 로그인까지 끊는다. 자기 비밀번호는 내 정보에서 바꾼다.
 */
export function AdminAccounts() {
  const { data: accounts, error, isLoading } = useAccounts();
  const { data: groups } = useGroups();
  const { data: me } = useMe();
  const [resetting, setResetting] = useState<number | null>(null);
  const [password, setPassword] = useState("");
  const [done, flash] = useFlash<number>();

  const change = useAdminAction((c: Change) => {
    if (c.kind === "role") return admin.patchAccount(c.account.id, { role: c.role });
    if (c.kind === "groups") return admin.patchAccount(c.account.id, { group_ids: c.groupIds });
    if (c.kind === "password") return admin.resetPassword(c.account.id, c.password);
    return admin.deleteAccount(c.account.id);
  });

  function setRole(a: AdminAccount, role: Role) {
    if (role === a.role) return;
    if (role === "admin" && !window.confirm(`${who(a)} 계정을 관리자로 바꿉니다.`)) return;
    change.mutate({ kind: "role", account: a, role });
  }

  function confirmDelete(a: AdminAccount) {
    const text = a.role === "pending" ? `${who(a)} 가입 신청을 거절합니다.` : `${who(a)} 계정을 삭제합니다.`;
    if (window.confirm(text)) {
      if (resetting === a.id) setResetting(null);
      change.mutate({ kind: "delete", account: a });
    }
  }

  function startReset(a: AdminAccount) {
    setResetting(a.id);
    setPassword("");
    change.reset();
  }

  function submitReset(e: FormEvent, a: AdminAccount) {
    e.preventDefault();
    change.mutate(
      { kind: "password", account: a, password },
      {
        onSuccess: () => {
          setResetting(null);
          setPassword("");
          flash(a.id);
        },
      },
    );
  }

  if (isLoading) return <Loading />;
  if (error) return <ErrorBox error={error} />;
  if (!accounts) return null;

  // 역할·그룹을 바꾸는 동안은 고른 값을 보인다 (다시 읽을 때까지 앞 값으로 튀지 않게)
  const asked = change.isPending && change.variables?.kind === "role" ? change.variables : null;
  const picking = change.isPending && change.variables?.kind === "groups" ? change.variables : null;

  return (
    <>
      <FormError error={change.error} />
      {accounts.length === 0 ? (
        <div className="empty">계정이 없습니다.</div>
      ) : (
        <div className="table-wrap one-line">
          <table>
            <thead>
              <tr>
                <th>아이디</th>
                <th>이름</th>
                <th>소속</th>
                <th>이메일</th>
                <th>역할</th>
                <th>그룹</th>
                <th>가입</th>
                <th>마지막 로그인</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {accounts.map((a) => {
                const own = a.id === me?.id;
                const pending = a.role === "pending";
                return (
                  <tr key={a.id} className={resetting === a.id ? "editing" : ""}>
                    <td className="mono">{a.login_id}</td>
                    <td>{a.name}</td>
                    <td>{a.affiliation}</td>
                    <td>{a.email ?? <span className="muted">—</span>}</td>
                    <td className="nowrap">
                      {pending ? (
                        <span className="badge warn">{roleLabel.pending}</span>
                      ) : (
                        <select
                          className="cell-select"
                          aria-label={`${a.login_id} 역할`}
                          title={own ? "자기 역할은 바꿀 수 없습니다" : undefined}
                          value={asked?.account.id === a.id ? asked.role : a.role}
                          disabled={own || change.isPending}
                          onChange={(e) => setRole(a, e.target.value as Role)}
                        >
                          {ROLES.map((r) => (
                            <option key={r} value={r}>
                              {roleLabel[r]}
                            </option>
                          ))}
                        </select>
                      )}
                    </td>
                    <td className="nowrap">
                      {a.role === "admin" ? (
                        <span className="muted" title="관리자는 모든 서버를 봅니다">
                          모든 서버
                        </span>
                      ) : (
                        <GroupPicker
                          groups={groups ?? []}
                          value={picking?.account.id === a.id ? picking.groupIds : a.group_ids}
                          label={`${a.login_id} 그룹`}
                          disabled={change.isPending}
                          onChange={(ids) => change.mutate({ kind: "groups", account: a, groupIds: ids })}
                        />
                      )}
                    </td>
                    <td className="nowrap">{fmtStamp(a.created_ts)}</td>
                    <td className="nowrap">
                      {a.last_login_ts === null ? <span className="muted">—</span> : fmtStamp(a.last_login_ts)}
                    </td>
                    <td>
                      {resetting === a.id ? (
                        <form className="inline-form" onSubmit={(e) => submitReset(e, a)}>
                          <input
                            type="password"
                            name="new-password"
                            autoComplete="new-password"
                            required
                            minLength={8}
                            maxLength={128}
                            autoFocus
                            placeholder="새 비밀번호"
                            aria-label={`${a.login_id} 새 비밀번호`}
                            value={password}
                            onChange={(e) => setPassword(e.target.value)}
                          />
                          <button type="submit" className="btn small primary" disabled={change.isPending}>
                            저장
                          </button>
                          <button type="button" className="btn small" onClick={() => setResetting(null)}>
                            취소
                          </button>
                        </form>
                      ) : (
                        <div className="row-actions">
                          <FormOk text={done === a.id ? "재설정했습니다." : null} />
                          {pending ? (
                            <>
                              <button
                                type="button"
                                className="btn small primary"
                                disabled={change.isPending}
                                onClick={() => setRole(a, "user")}
                              >
                                이용자로 승인
                              </button>
                              <button
                                type="button"
                                className="btn small"
                                disabled={change.isPending}
                                onClick={() => setRole(a, "admin")}
                              >
                                관리자로 승인
                              </button>
                              <button
                                type="button"
                                className="btn small danger"
                                disabled={change.isPending}
                                onClick={() => confirmDelete(a)}
                              >
                                거절
                              </button>
                            </>
                          ) : (
                            <>
                              <button
                                type="button"
                                className="btn small"
                                disabled={own || change.isPending}
                                title={own ? "내 정보에서 바꿉니다" : undefined}
                                onClick={() => startReset(a)}
                              >
                                비밀번호 재설정
                              </button>
                              <button
                                type="button"
                                className="btn small danger"
                                disabled={own || change.isPending}
                                title={own ? "자기 계정은 삭제할 수 없습니다" : undefined}
                                onClick={() => confirmDelete(a)}
                              >
                                삭제
                              </button>
                            </>
                          )}
                        </div>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
