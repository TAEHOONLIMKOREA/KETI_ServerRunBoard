import { type UseMutationResult, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import { admin, useAdminAction, useAdminNodes } from "../../api";
import { accessLabel, fmtAgo, fmtHostPort, kindLabel } from "../../format";
import type { NodeBrief } from "../../types";
import { ConnDot } from "../NodeCard";
import { ErrorBox, Loading } from "../Status";
import { FormError } from "./common";

/** 표의 행 이름. 식별자는 GPU·스토리지에서 겹칠 수 있어 종류를 붙인다. */
function rowId(n: NodeBrief): string {
  return `${n.kind}:${n.key}`;
}

function detailUrl(n: NodeBrief): string {
  return `${n.kind === "storage" ? "/storage" : "/nodes"}/${encodeURIComponent(n.key)}`;
}

/** SSH 주소 칸의 값: 관리자가 정한 주소·포트. 포트만 정했으면 ":2222", 둘 다 없으면 빈 칸(보고된 IP·22). */
function sshText(n: NodeBrief): string {
  return n.ssh_port === null ? (n.ssh_host ?? "") : fmtHostPort(n.ssh_host ?? "", n.ssh_port);
}

/**
 * SSH 주소 칸의 "host[:port]" 를 나눈다. 빈 칸은 둘 다 null(보고된 IP·22), ":2222" 는 보고된 IP 에 포트만 정한다.
 * IPv6 는 포트 없이 그대로 적거나 [주소]:포트. 포트가 1~65535 정수가 아니면 null.
 */
function parseSsh(text: string): { host: string | null; port: number | null } | null {
  const value = text.trim();
  let host = value;
  let port: string | undefined;
  const v6 = /^\[([^\]]*)\](?::(.*))?$/.exec(value);
  if (v6) [, host, port] = v6;
  else if (value.split(":").length === 2) [host, port] = value.split(":");
  if (port === undefined) return { host: host || null, port: null };
  const num = Number(port);
  if (!/^\d+$/.test(port) || num < 1 || num > 65535) return null;
  return { host: host || null, port: num };
}

const BAD_PORT = "포트는 1~65535 사이의 숫자입니다.";

/** 그룹 칸: 그 노드를 배정한 그룹 (보기 수준이면 표시). 없으면 미배정이고 관리자만 본다. 그룹은 그룹 탭에서 고친다. */
function GroupsCell({ node }: { node: NodeBrief }) {
  if (node.groups.length === 0) {
    return (
      <Link to="/admin?tab=groups" className="badge warn" title="관리자만 봅니다. 그룹 탭에서 배정합니다">
        미배정
      </Link>
    );
  }
  const text = node.groups.map((g) => (g.level === "use" ? g.name : `${g.name} (${accessLabel.view})`)).join(", ");
  return <span title={text}>{text}</span>;
}

/**
 * 노드는 처음 보고할 때 자동 등록된다. 여기서는 화면 이름을 바꾸거나 끊긴 노드를 지운다. 미배정 노드가 먼저, 그다음
 * GPU 노드와 스토리지 노드 (서버 순서).
 * 터미널의 SSH 주소(비우면 보고된 IP·22)와 호스트 키도 여기서 정한다. 호스트 키는 서버가 노드에서 가져와 등록한다.
 */
export function AdminNodes() {
  const queryClient = useQueryClient();
  const { data, error: loadError, isLoading } = useAdminNodes();
  const [editing, setEditing] = useState<string | null>(null); // rowId
  const [name, setName] = useState("");
  const [drafts, setDrafts] = useState<Record<string, string>>({}); // rowId → 고치는 중인 SSH 주소
  const [error, setError] = useState<unknown>(null);

  /** 고친 행을 응답으로 바로 바꾼다. 목록을 다시 읽기 전에 옛 값이 잠깐 보이지 않게 한다. */
  function putRow(brief: NodeBrief) {
    queryClient.setQueryData<NodeBrief[]>(["admin", "nodes"], (rows) =>
      rows?.map((r) => (rowId(r) === rowId(brief) ? brief : r)),
    );
  }

  const rename = useAdminAction(({ node, displayName }: { node: NodeBrief; displayName: string }) =>
    admin.renameNode(node.kind, node.key, displayName),
  );
  const remove = useAdminAction((n: NodeBrief) => admin.deleteNode(n.kind, n.key));
  const ssh = useAdminAction(
    async ({ node, host, port }: { node: NodeBrief; host: string | null; port: number | null }) =>
      putRow(await admin.setNodeSsh(node.kind, node.key, host, port)),
  );
  const pin = useAdminAction(async (n: NodeBrief) => putRow(await admin.pinHostKey(n.kind, n.key)));
  const unpin = useAdminAction(async (n: NodeBrief) => {
    await admin.unpinHostKey(n.kind, n.key);
    putRow({ ...n, ssh_fingerprint: null });
  });
  const keyBusy = pin.isPending || unpin.isPending;

  /** 쓰기 하나. 앞의 오류를 지우고, 실패하면 탭 위에 보인다. */
  function run<V>(action: UseMutationResult<unknown, Error, V>, vars: V, onSuccess?: () => void) {
    setError(null);
    action.mutate(vars, { onSuccess, onError: setError });
  }

  /** 고치는 중인 SSH 주소. null 이면 지운다. saved 를 주면 그 값일 때만 지운다 (저장하는 사이에 더 고친 것은 둔다). */
  function setDraft(id: string, value: string | null, saved?: string) {
    setDrafts((prev) => {
      if (saved !== undefined && prev[id] !== saved) return prev;
      const next = { ...prev };
      if (value === null) delete next[id];
      else next[id] = value;
      return next;
    });
  }

  function startEdit(n: NodeBrief) {
    setEditing(rowId(n));
    setName(n.display_name);
    setError(null);
  }

  function submit(e: FormEvent, n: NodeBrief) {
    e.preventDefault();
    run(rename, { node: n, displayName: name.trim() }, () => setEditing(null));
  }

  function confirmDelete(n: NodeBrief) {
    if (window.confirm(`${n.display_name} (${n.hostname}) 노드를 삭제합니다.`)) run(remove, n);
  }

  function dirty(n: NodeBrief): boolean {
    const draft = drafts[rowId(n)];
    return draft !== undefined && draft.trim() !== sshText(n);
  }

  function saveSsh(e: FormEvent, n: NodeBrief) {
    e.preventDefault();
    if (!dirty(n)) return;
    const id = rowId(n);
    const text = drafts[id];
    const address = parseSsh(text);
    if (address === null) {
      setError(new Error(BAD_PORT));
      return;
    }
    run(ssh, { node: n, ...address }, () => setDraft(id, null, text));
  }

  function confirmUnpin(n: NodeBrief) {
    const text = `${n.display_name} 호스트 키를 초기화합니다. 다시 등록할 때까지 터미널을 열 수 없습니다.`;
    if (window.confirm(text)) run(unpin, n);
  }

  if (isLoading) return <Loading />;
  if (loadError) return <ErrorBox error={loadError} />;
  if (!data) return null;
  // 미배정 노드(관리자만 본다)를 맨 위에 둔다. 두 묶음 안은 서버 순서다
  const rows = [...data.filter((n) => n.groups.length === 0), ...data.filter((n) => n.groups.length > 0)];

  return (
    <>
      <FormError error={error} />
      {data.length === 0 ? (
        <div className="empty">노드가 없습니다.</div>
      ) : (
        <div className="table-wrap one-line">
          <table>
            <thead>
              <tr>
                <th>종류</th>
                <th>화면 이름</th>
                <th>식별자</th>
                <th>호스트명</th>
                <th>IP</th>
                <th>SSH 주소</th>
                <th>호스트 키</th>
                <th>그룹</th>
                <th>상태</th>
                <th>마지막 보고</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {rows.map((n) => {
                const id = rowId(n);
                const offline = n.conn_status === "offline";
                const pinning = pin.isPending && pin.variables !== undefined && rowId(pin.variables) === id;
                return (
                  <tr key={id} className={editing === id ? "editing" : ""}>
                    <td className="nowrap">{kindLabel[n.kind]}</td>
                    <td>
                      {editing === id ? (
                        <form className="inline-form" onSubmit={(e) => submit(e, n)}>
                          <input
                            value={name}
                            onChange={(e) => setName(e.target.value)}
                            required
                            maxLength={64}
                            autoFocus
                            aria-label="화면 이름"
                          />
                          <button type="submit" className="btn small primary" disabled={rename.isPending}>
                            저장
                          </button>
                          <button type="button" className="btn small" onClick={() => setEditing(null)}>
                            취소
                          </button>
                        </form>
                      ) : (
                        <Link to={detailUrl(n)}>{n.display_name}</Link>
                      )}
                    </td>
                    <td className="mono">{n.node_id ?? <span className="muted">—</span>}</td>
                    <td>{n.hostname}</td>
                    <td>{n.ip ?? "—"}</td>
                    <td>
                      <form className="inline-form" onSubmit={(e) => saveSsh(e, n)}>
                        <input
                          className="ssh-input"
                          value={drafts[id] ?? sshText(n)}
                          placeholder={fmtHostPort(n.ip ?? "주소", 22)}
                          onChange={(e) => setDraft(id, e.target.value)}
                          onKeyDown={(e) => e.key === "Escape" && setDraft(id, null)}
                          maxLength={263}
                          spellCheck={false}
                          autoCapitalize="none"
                          autoComplete="off"
                          aria-label={`${n.display_name} SSH 주소`}
                        />
                        {dirty(n) && (
                          <>
                            <button type="submit" className="btn small primary" disabled={ssh.isPending}>
                              저장
                            </button>
                            <button type="button" className="btn small" onClick={() => setDraft(id, null)}>
                              취소
                            </button>
                          </>
                        )}
                      </form>
                    </td>
                    <td className="nowrap">
                      {n.ssh_fingerprint ? (
                        <span className="hostkey">
                          <span className="mono" title={n.ssh_fingerprint}>
                            {n.ssh_fingerprint.slice(0, 16)}…
                          </span>
                          <button
                            type="button"
                            className="btn small"
                            disabled={keyBusy}
                            onClick={() => confirmUnpin(n)}
                          >
                            초기화
                          </button>
                        </span>
                      ) : (
                        <button type="button" className="btn small" disabled={keyBusy} onClick={() => run(pin, n)}>
                          {pinning ? "등록 중…" : "등록"}
                        </button>
                      )}
                    </td>
                    <td className="truncate">
                      <GroupsCell node={n} />
                    </td>
                    <td className="nowrap">
                      <ConnDot status={n.conn_status} />
                    </td>
                    <td className="nowrap">{fmtAgo(n.age_s)}</td>
                    <td>
                      <div className="row-actions">
                        <button type="button" className="btn small" onClick={() => startEdit(n)}>
                          이름 변경
                        </button>
                        <button
                          type="button"
                          className="btn small danger"
                          disabled={!offline || remove.isPending}
                          title={offline ? undefined : "비활성화된 노드만 삭제할 수 있습니다"}
                          onClick={() => confirmDelete(n)}
                        >
                          삭제
                        </button>
                      </div>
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
