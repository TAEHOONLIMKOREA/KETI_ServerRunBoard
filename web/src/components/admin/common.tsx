import { type ReactNode, useEffect, useRef, useState } from "react";

/** 폼의 칸 하나 (관리, 로그인, 내 정보): 라벨, 입력, 도움말. wide 면 폼 한 줄을 다 쓴다. */
export function Field({
  label,
  hint,
  wide,
  children,
}: {
  label: string;
  hint?: string;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <label className={wide ? "field wide" : "field"}>
      <span>{label}</span>
      {children}
      {hint && <small>{hint}</small>}
    </label>
  );
}

export function FormError({ error }: { error: unknown }) {
  if (!error) return null;
  return <div className="form-error">{error instanceof Error ? error.message : String(error)}</div>;
}

/** 폼의 빈 칸은 null 로 보낸다. 서버도 공백을 지우지만 화면에서 먼저 맞춰 둔다. */
export function blank(value: string): string | null {
  const v = value.trim();
  return v ? v : null;
}

/** 비밀번호 확인 칸의 ref. 앞 칸과 다르면 브라우저 검증 문구를 달아 제출을 막는다. */
export function useConfirmCheck(password: string, confirm: string) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    ref.current?.setCustomValidity(confirm && confirm !== password ? "비밀번호가 서로 다릅니다." : "");
  }, [password, confirm]);
  return ref;
}

/** 저장 뒤 잠깐(2초) 보이는 표시. show(값) 으로 켜고 2초 뒤 null 로 돌아간다. */
export function useFlash<T>(ms = 2000): [T | null, (value: T) => void] {
  const [value, setValue] = useState<T | null>(null);
  const timer = useRef<number>();
  useEffect(() => () => window.clearTimeout(timer.current), []);
  function show(next: T) {
    window.clearTimeout(timer.current);
    setValue(next);
    timer.current = window.setTimeout(() => setValue(null), ms);
  }
  return [value, show];
}

/** 성공 문구 ("저장했습니다." 등). 버튼 옆에 둔다. */
export function FormOk({ text }: { text: string | null }) {
  if (!text) return null;
  return (
    <span className="form-ok" role="status">
      {text}
    </span>
  );
}

/** "th, taehoon2" 처럼 쉼표나 공백으로 나눈 목록. */
export function splitList(value: string): string[] {
  return value
    .split(/[,\s]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}
