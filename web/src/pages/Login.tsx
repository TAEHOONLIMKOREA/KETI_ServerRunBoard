import { useMutation } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import { auth, sessionToken, useMe } from "../api";
import { safeNext, useStartSession } from "../auth";
import { AuthCard } from "../components/AuthCard";
import { Loading } from "../components/Status";
import { Field, FormError, blank, useConfirmCheck } from "../components/admin/common";

// 서버 규칙과 같다 (accounts.py 의 ^[a-z0-9][a-z0-9._-]{2,31}$). pattern 은 전체 일치로 본다
const LOGIN_ID_PATTERN = "[a-z0-9][a-z0-9._\\-]{2,31}";

type Tab = "login" | "signup";

/**
 * 로그인·회원가입 (헤더 없음). 가입하면 대기자로 로그인되어 승인 대기 화면을 본다.
 * 성공하면 ?next= 로 돌아간다. 이미 로그인했으면 바로 보낸다.
 */
export default function Login() {
  const [params] = useSearchParams();
  const next = safeNext(params.get("next"));
  const { data: me, isLoading } = useMe();
  const [tab, setTab] = useState<Tab>("login");

  if (me) return <Navigate replace to={next} />;
  if (isLoading && sessionToken()) {
    return (
      <AuthCard>
        <Loading />
      </AuthCard>
    );
  }

  return (
    <AuthCard>
      <div className="tabs" role="tablist">
        <button type="button" role="tab" aria-selected={tab === "login"} onClick={() => setTab("login")}>
          로그인
        </button>
        <button type="button" role="tab" aria-selected={tab === "signup"} onClick={() => setTab("signup")}>
          회원가입
        </button>
      </div>
      {tab === "login" ? <LoginForm next={next} /> : <SignupForm next={next} />}
    </AuthCard>
  );
}

function LoginForm({ next }: { next: string }) {
  const start = useStartSession();
  const [loginId, setLoginId] = useState("");
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: () => auth.login(loginId.trim(), password),
    onSuccess: (out) => start(out, next),
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    login.mutate();
  }

  return (
    <form className="auth-form" onSubmit={submit}>
      <Field label="아이디">
        <input
          name="username"
          autoComplete="username"
          autoCapitalize="none"
          spellCheck={false}
          required
          autoFocus
          value={loginId}
          onChange={(e) => setLoginId(e.target.value)}
        />
      </Field>
      <Field label="비밀번호">
        <input
          type="password"
          name="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </Field>
      <button type="submit" className="btn primary" disabled={login.isPending}>
        로그인
      </button>
      <FormError error={login.error} />
    </form>
  );
}

const EMPTY_SIGNUP = { login_id: "", password: "", confirm: "", name: "", affiliation: "", email: "" };

function SignupForm({ next }: { next: string }) {
  const start = useStartSession();
  const [form, setForm] = useState(EMPTY_SIGNUP);
  const confirmRef = useConfirmCheck(form.password, form.confirm);
  const signup = useMutation({
    mutationFn: () =>
      auth.signup({
        login_id: form.login_id,
        password: form.password,
        name: form.name.trim(),
        affiliation: form.affiliation.trim(),
        email: blank(form.email),
      }),
    onSuccess: (out) => start(out, next),
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    signup.mutate();
  }

  return (
    <form className="auth-form" onSubmit={submit}>
      <Field label="아이디" hint="영문 소문자·숫자 3~32자">
        <input
          name="username"
          autoComplete="username"
          autoCapitalize="none"
          spellCheck={false}
          required
          autoFocus
          minLength={3}
          maxLength={32}
          pattern={LOGIN_ID_PATTERN}
          value={form.login_id}
          onChange={(e) => setForm({ ...form, login_id: e.target.value.toLowerCase() })}
        />
      </Field>
      <Field label="비밀번호" hint="8자 이상">
        <input
          type="password"
          name="new-password"
          autoComplete="new-password"
          required
          minLength={8}
          maxLength={128}
          value={form.password}
          onChange={(e) => setForm({ ...form, password: e.target.value })}
        />
      </Field>
      <Field label="비밀번호 확인">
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
      <Field label="이름">
        <input
          name="name"
          autoComplete="name"
          required
          maxLength={64}
          value={form.name}
          onChange={(e) => setForm({ ...form, name: e.target.value })}
        />
      </Field>
      <Field label="소속">
        <input
          name="organization"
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
          name="email"
          autoComplete="email"
          maxLength={128}
          value={form.email}
          onChange={(e) => setForm({ ...form, email: e.target.value })}
        />
      </Field>
      <button type="submit" className="btn primary" disabled={signup.isPending}>
        가입 신청
      </button>
      <FormError error={signup.error} />
    </form>
  );
}
