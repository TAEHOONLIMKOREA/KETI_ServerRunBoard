import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { ME_KEY, auth, useMe } from "../api";
import { useLogout } from "../auth";
import { ThemeSelect } from "../components/ThemeSelect";
import { Field, FormError, FormOk, blank, useConfirmCheck, useFlash } from "../components/admin/common";
import { roleLabel } from "../format";
import type { Me } from "../types";

/** 내 정보: 이름·소속·이메일, 서버 권한, 비밀번호 변경, 테마, 로그아웃. 아이디·역할·그룹은 관리자만 바꾼다. */
export default function Account() {
  const { data: me } = useMe();
  const logout = useLogout();
  if (!me) return null; // 문지기(Gate)가 로그인을 이미 확인했다

  return (
    <>
      <div className="controls">
        <h1 style={{ margin: 0 }}>내 정보</h1>
        <button type="button" className="btn controls-end" disabled={logout.isPending} onClick={() => logout.mutate()}>
          로그아웃
        </button>
      </div>
      <ProfileForm me={me} />
      <AccessInfo me={me} />
      <PasswordForm me={me} />
      <ThemeSelect />
    </>
  );
}

function ProfileForm({ me }: { me: Me }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState({ name: me.name, affiliation: me.affiliation, email: me.email ?? "" });
  const [saved, flash] = useFlash<string>();
  const save = useMutation({
    mutationFn: () =>
      auth.updateMe({ name: form.name.trim(), affiliation: form.affiliation.trim(), email: blank(form.email) }),
    onSuccess: (updated) => {
      queryClient.setQueryData<Me | null>(ME_KEY, updated);
      setForm({ name: updated.name, affiliation: updated.affiliation, email: updated.email ?? "" });
      flash("저장했습니다.");
    },
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    save.mutate();
  }

  return (
    <form className="form" onSubmit={submit}>
      <div className="form-title">계정</div>
      <div className="form-grid">
        <Field label="아이디">
          <input value={me.login_id} disabled />
        </Field>
        <Field label="역할">
          <input value={roleLabel[me.role]} disabled />
        </Field>
        <Field label="이름">
          <input
            autoComplete="name"
            required
            maxLength={64}
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
          />
        </Field>
        <Field label="소속">
          <input
            autoComplete="organization"
            required
            maxLength={100}
            value={form.affiliation}
            onChange={(e) => setForm({ ...form, affiliation: e.target.value })}
          />
        </Field>
        <Field label="이메일(선택)">
          <input
            type="email"
            autoComplete="email"
            maxLength={128}
            value={form.email}
            onChange={(e) => setForm({ ...form, email: e.target.value })}
          />
        </Field>
      </div>
      <div className="form-actions">
        <button type="submit" className="btn primary" disabled={save.isPending}>
          저장
        </button>
        <FormOk text={saved} />
        <FormError error={save.error} />
      </div>
    </form>
  );
}

/**
 * 서버 권한 (보기만): 내가 든 그룹과 내 계정에 연결된 등록 사용자. 이용자는 자기 그룹과 '전체' 그룹에 배정된 서버만 본다.
 * 둘 다 관리자가 관리 화면에서 정한다.
 */
function AccessInfo({ me }: { me: Me }) {
  const admin = me.role === "admin";
  const groups = me.groups.map((g) => g.name).join(", ");
  const user = me.linked_user;
  return (
    <div className="form">
      <div className="form-title">서버 권한</div>
      <div className="form-grid">
        <Field label="그룹" hint={admin ? undefined : "'전체' 그룹의 서버도 봅니다"}>
          <input value={admin ? "관리자는 모든 서버를 봅니다" : groups || "없음"} disabled />
        </Field>
        <Field label="연결된 사용자" hint="작업 소유자로 등록된 Linux 계정">
          <input
            value={user ? `${user.username}${user.display_name ? ` (${user.display_name})` : ""}` : "없음"}
            disabled
          />
        </Field>
      </div>
      {!admin && <div className="muted form-note">그룹과 연결된 사용자는 관리자에게 요청합니다.</div>}
    </div>
  );
}

const EMPTY_PASSWORD = { current: "", next: "", confirm: "" };

/** 비밀번호 변경. 바꾸면 서버가 이 브라우저 말고 다른 곳의 로그인을 모두 끊는다. */
function PasswordForm({ me }: { me: Me }) {
  const [form, setForm] = useState(EMPTY_PASSWORD);
  const confirmRef = useConfirmCheck(form.next, form.confirm);
  const [changed, flash] = useFlash<string>();
  const change = useMutation({
    mutationFn: () => auth.changePassword(form.current, form.next),
    onSuccess: () => {
      setForm(EMPTY_PASSWORD);
      flash("변경했습니다.");
    },
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    change.mutate();
  }

  return (
    <form className="form" onSubmit={submit}>
      <div className="form-title">비밀번호 변경</div>
      {/* 비밀번호 관리자가 어느 계정의 비밀번호인지 알게 아이디를 숨겨 둔다 */}
      <input type="text" name="username" autoComplete="username" value={me.login_id} readOnly hidden />
      <div className="form-grid">
        <Field label="현재 비밀번호">
          <input
            type="password"
            name="current-password"
            autoComplete="current-password"
            required
            value={form.current}
            onChange={(e) => setForm({ ...form, current: e.target.value })}
          />
        </Field>
        <Field label="새 비밀번호" hint="8자 이상">
          <input
            type="password"
            name="new-password"
            autoComplete="new-password"
            required
            minLength={8}
            maxLength={128}
            value={form.next}
            onChange={(e) => setForm({ ...form, next: e.target.value })}
          />
        </Field>
        <Field label="새 비밀번호 확인">
          <input
            ref={confirmRef}
            type="password"
            name="confirm-password"
            autoComplete="new-password"
            required
            maxLength={128}
            value={form.confirm}
            onChange={(e) => setForm({ ...form, confirm: e.target.value })}
          />
        </Field>
      </div>
      <div className="form-actions">
        <button type="submit" className="btn primary" disabled={change.isPending}>
          변경
        </button>
        <FormOk text={changed} />
        <FormError error={change.error} />
      </div>
    </form>
  );
}
