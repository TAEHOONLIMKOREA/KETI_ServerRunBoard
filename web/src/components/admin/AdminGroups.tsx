import { type FormEvent, useRef, useState } from "react";
import { admin, useAccounts, useAdminAction, useAdminNodes, useGroups } from "../../api";
import { accessLabel, kindLabel } from "../../format";
import type { AccessLevel, Group, GroupNode, NodeBrief, NodeKind } from "../../types";
import { ErrorBox, Loading } from "../Status";
import { Field, FormError, blank } from "./common";

/** 폼에서 고치는 그룹. nodes 는 "종류:식별자" → 수준이고 없는 노드는 그룹에 없는 것이다. */
interface Draft {
  name: string;
  note: string;
  members: number[];
  nodes: Record<string, AccessLevel>;
}

const EMPTY: Draft = { name: "", note: "", members: [], nodes: {} };

function nodeId(kind: NodeKind, key: string): string {
  return `${kind}:${key}`;
}

function toDraft(g: Group): Draft {
  return {
    name: g.name,
    note: g.note ?? "",
    members: [...g.member_ids],
    nodes: Object.fromEntries(g.nodes.map((n) => [nodeId(n.kind, n.key), n.level])),
  };
}

function sameSet(a: number[], b: number[]): boolean {
  return a.length === b.length && a.every((x) => b.includes(x));
}

function sameNodes(a: GroupNode[], b: GroupNode[]): boolean {
  const key = (n: GroupNode) => `${nodeId(n.kind, n.key)}=${n.level}`;
  const left = a.map(key).sort();
  const right = b.map(key).sort();
  return left.length === right.length && left.every((x, i) => x === right[i]);
}

/**
 * "Server_1, Storage_2 (보기)" 처럼 그룹의 서버를 화면 이름으로. 순서는 서버(노드) 탭과 같고(GPU 노드 다음 스토리지 노드,
 * 처음 본 순서), 목록에 없는 노드는 식별자로 맨 뒤에 붙는다.
 */
function nodeNames(group: Group, nodes: NodeBrief[]): string {
  const label = (name: string, level: AccessLevel) => (level === "use" ? name : `${name} (${accessLabel.view})`);
  const level = (b: NodeBrief) => group.nodes.find((n) => n.kind === b.kind && n.key === b.key)?.level;
  const known = nodes.flatMap((b) => {
    const lv = level(b);
    return lv ? [label(b.display_name, lv)] : [];
  });
  const missing = group.nodes
    .filter((n) => !nodes.some((b) => b.kind === n.kind && b.key === n.key))
    .map((n) => label(n.key, n.level));
  return [...known, ...missing].join(", ");
}

/**
 * 서버별 권한. 그룹마다 구성원(로그인 계정)과 서버(노드)·수준을 정한다. 이용자는 자기 그룹과 '전체' 그룹의 서버만 본다.
 * 수준은 보기(대시보드·상세·이력)와 사용(보기 + 터미널)이다. 어느 그룹에도 없는 서버(미배정)는 관리자만 본다.
 * '전체' 그룹은 승인된 계정 모두가 구성원이라 구성원을 고르지 않고, 지우거나 이름을 바꾸지 못한다.
 */
export function AdminGroups() {
  const { data: groups, error, isLoading } = useGroups();
  const { data: accounts } = useAccounts();
  const { data: nodes } = useAdminNodes();
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [editing, setEditing] = useState<number | null>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const current = groups?.find((g) => g.id === editing) ?? null;
  const builtin = current?.builtin ?? false;
  const known = nodes ?? [];

  const save = useAdminAction(async () => {
    const fields = { name: draft.name.trim(), note: blank(draft.note) };
    let group: Group;
    if (current === null) {
      group = await admin.createGroup(fields);
    } else {
      group = current;
      if (fields.name !== current.name || fields.note !== current.note) {
        group = await admin.updateGroup(current.id, fields);
      }
    }
    if (!group.builtin && !sameSet(draft.members, group.member_ids)) {
      await admin.setGroupMembers(group.id, draft.members);
    }
    const chosen = known
      .filter((n) => draft.nodes[nodeId(n.kind, n.key)])
      .map((n) => ({ kind: n.kind, key: n.key, level: draft.nodes[nodeId(n.kind, n.key)] }));
    if (!sameNodes(chosen, group.nodes)) await admin.setGroupNodes(group.id, chosen);
  });
  const remove = useAdminAction((id: number) => admin.deleteGroup(id));

  function reset() {
    setDraft(EMPTY);
    setEditing(null);
    save.reset();
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    save.mutate(undefined, { onSuccess: reset });
  }

  function startEdit(g: Group) {
    setEditing(g.id);
    setDraft(toDraft(g));
    save.reset();
    formRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function toggleMember(id: number, on: boolean) {
    setDraft((d) => ({ ...d, members: on ? [...d.members, id] : d.members.filter((m) => m !== id) }));
  }

  function setLevel(id: string, level: AccessLevel | "") {
    setDraft((d) => {
      const next = { ...d.nodes };
      if (level) next[id] = level;
      else delete next[id];
      return { ...d, nodes: next };
    });
  }

  function confirmDelete(g: Group) {
    const count = g.member_ids.length;
    const effect = count > 0 ? ` 구성원 ${count}명은 이 그룹으로만 보던 서버를 더 보지 못합니다.` : "";
    if (window.confirm(`${g.name} 그룹을 삭제합니다.${effect}`)) {
      if (editing === g.id) reset();
      remove.mutate(g.id);
    }
  }

  if (isLoading) return <Loading />;
  if (error) return <ErrorBox error={error} />;
  if (!groups) return null;

  // 관리자는 그룹과 상관없이 모든 서버를 보므로 구성원 목록에서 뺀다
  const people = (accounts ?? []).filter((a) => a.role !== "admin");

  return (
    <>
      <form className="form" onSubmit={submit} ref={formRef}>
        <div className="form-title">{current ? `그룹 수정: ${current.name}` : "그룹 추가"}</div>
        <div className="form-grid">
          <Field label="이름 *" hint={builtin ? "'전체' 그룹의 이름은 바꾸지 않습니다" : "팀, 과제"}>
            <input
              value={draft.name}
              onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              disabled={builtin}
              required
              maxLength={64}
              placeholder="비전팀"
            />
          </Field>
          <Field label="메모">
            <input value={draft.note} onChange={(e) => setDraft({ ...draft, note: e.target.value })} maxLength={200} />
          </Field>
        </div>

        <div className="form-subtitle">구성원</div>
        {builtin ? (
          <div className="muted form-note">승인된 계정 모두가 구성원입니다.</div>
        ) : people.length === 0 ? (
          <div className="muted form-note">계정이 없습니다.</div>
        ) : (
          <div className="check-grid" role="group" aria-label="구성원">
            {people.map((a) => (
              <label key={a.id}>
                <input
                  type="checkbox"
                  checked={draft.members.includes(a.id)}
                  onChange={(e) => toggleMember(a.id, e.target.checked)}
                />
                <span className="check-text">
                  {a.name} <span className="muted mono">{a.login_id}</span>
                </span>
                {a.role === "pending" && <span className="badge warn">대기자</span>}
              </label>
            ))}
          </div>
        )}
        <div className="muted form-note">관리자는 그룹과 상관없이 모든 서버를 봅니다.</div>

        <div className="form-subtitle">서버</div>
        {known.length === 0 ? (
          <div className="muted form-note">노드가 없습니다.</div>
        ) : (
          <div className="check-grid" role="group" aria-label="서버">
            {known.map((n) => {
              const id = nodeId(n.kind, n.key);
              return (
                <label key={id} className="node-level">
                  <select
                    className="cell-select"
                    value={draft.nodes[id] ?? ""}
                    aria-label={`${n.display_name} 수준`}
                    onChange={(e) => setLevel(id, e.target.value as AccessLevel | "")}
                  >
                    <option value="">없음</option>
                    <option value="view">{accessLabel.view}</option>
                    <option value="use">{accessLabel.use}</option>
                  </select>
                  <span className="check-text" title={`${n.hostname} · ${n.key}`}>
                    {n.display_name} <span className="muted">{kindLabel[n.kind]}</span>
                  </span>
                  {n.groups.length === 0 && <span className="badge warn">미배정</span>}
                </label>
              );
            })}
          </div>
        )}
        <div className="muted form-note">보기: 대시보드·상세·이력. 사용: 보기에 더해 터미널.</div>

        <div className="form-actions">
          <button type="submit" className="btn primary" disabled={save.isPending}>
            {current ? "저장" : "추가"}
          </button>
          {current && (
            <button type="button" className="btn" onClick={reset}>
              취소
            </button>
          )}
          <FormError error={save.error} />
        </div>
      </form>

      <FormError error={remove.error} />
      <div className="table-wrap one-line">
        <table>
          <thead>
            <tr>
              <th>그룹</th>
              <th>메모</th>
              <th>구성원</th>
              <th>서버</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {groups.map((g) => {
              const members = g.member_ids
                .map((id) => accounts?.find((a) => a.id === id))
                .filter((a) => a !== undefined)
                .map((a) => a.name);
              const servers = nodeNames(g, known);
              return (
                <tr key={g.id} className={editing === g.id ? "editing" : ""}>
                  <td className="nowrap">
                    {g.name} {g.builtin && <span className="badge">기본</span>}
                  </td>
                  <td>{g.note ?? <span className="muted">—</span>}</td>
                  <td>
                    {g.builtin ? (
                      <span className="muted">승인된 계정 모두</span>
                    ) : (
                      members.join(", ") || <span className="muted">—</span>
                    )}
                  </td>
                  <td>{servers || <span className="muted">—</span>}</td>
                  <td>
                    <div className="row-actions">
                      <button type="button" className="btn small" onClick={() => startEdit(g)}>
                        수정
                      </button>
                      {!g.builtin && (
                        <button
                          type="button"
                          className="btn small danger"
                          disabled={remove.isPending}
                          onClick={() => confirmDelete(g)}
                        >
                          삭제
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}
