import type { ReactNode } from "react";
import logo from "../assets/KETI.png";

/** 로그인·가입·승인 대기 화면의 가운데 카드: 로고와 제목 아래에 내용. 헤더(Layout) 없이 쓴다. */
export function AuthCard({ children }: { children: ReactNode }) {
  return (
    <main className="auth-page">
      <section className="auth-card">
        <div className="auth-brand">
          <span className="logo">
            <img src={logo} alt="한국전자기술연구원" />
          </span>
          KETI Server RunBoard
        </div>
        {children}
      </section>
    </main>
  );
}
