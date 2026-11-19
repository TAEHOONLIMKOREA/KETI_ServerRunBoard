import { type QueryClient, useMutation, useQueryClient } from "@tanstack/react-query";
import { flushSync } from "react-dom";
import { useNavigate } from "react-router-dom";
import { ME_KEY, auth, storeSessionToken } from "./api";
import type { LoginOut, Me } from "./types";

// 로그인·로그아웃 흐름. 세션 토큰과 ["me"] 를 같이 바꾸고, 앞 계정으로 읽어 둔 조회는 지운다.

/**
 * 로그인 뒤 갈 곳 (?next=). 이 사이트 안의 경로만 받고 아니면 "/".
 * "//다른곳", "/\다른곳" 은 다른 사이트 주소이고, 브라우저는 주소의 탭·줄바꿈을 지우고 읽으므로("/\t/다른곳")
 * 브라우저가 읽는 대로 한 번 더 풀어 본다. /login 으로는 돌려보내지 않는다.
 */
export function safeNext(raw: string | null): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.startsWith("/\\") || raw.startsWith("/login")) {
    return "/";
  }
  try {
    const url = new URL(raw, window.location.origin);
    const path = url.pathname + url.search + url.hash;
    if (url.origin !== window.location.origin || path.startsWith("//") || path.startsWith("/login")) return "/";
  } catch {
    return "/";
  }
  return raw;
}

/**
 * ["me"] 밖의 조회를 모두 지운다. 앞 계정이 보던 화면이 다음 계정에게 잠깐이라도 보이지 않게 한다.
 * 다른 탭이 로그인·로그아웃했을 때도 부른다 (main.tsx 의 storage 이벤트).
 */
export function dropOtherQueries(queryClient: QueryClient): void {
  queryClient.removeQueries({ predicate: (q) => q.queryKey[0] !== ME_KEY[0] });
}

/** 로그인·가입 성공: 토큰을 저장하고 계정을 넣은 뒤(관리자의 대기·미배정 수, 그룹, 연결된 사용자는 다시 읽어 채운다) next 로 간다. */
export function useStartSession(): (out: LoginOut, next: string) => void {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  return (out, next) => {
    storeSessionToken(out.token);
    queryClient.setQueryData<Me | null>(ME_KEY, {
      ...out.account,
      pending_count: null,
      unassigned_count: null,
      groups: [],
      linked_user: null,
    });
    void queryClient.invalidateQueries({ queryKey: ME_KEY });
    navigate(next, { replace: true });
    dropOtherQueries(queryClient);
  };
}

/**
 * 로그아웃: 서버 세션을 지우고 (요청이 실패해도) 이 브라우저의 토큰을 지운 뒤 로그인 화면으로 간다.
 * 이동은 flushSync 로 바로 그린다. 계정이 null 이 된 알림이 먼저 그려지면 문지기가 지금 주소를 next 로 달아 보낸다.
 */
export function useLogout() {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  return useMutation({
    mutationFn: () => auth.logout(),
    onSettled: () => {
      storeSessionToken(null);
      queryClient.setQueryData<Me | null>(ME_KEY, null);
      flushSync(() => navigate("/login", { replace: true }));
      dropOtherQueries(queryClient);
    },
  });
}
