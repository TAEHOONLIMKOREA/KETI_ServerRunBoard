import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "./App";
import { ApiError, ME_KEY, SESSION_KEY, sessionToken } from "./api";
import { dropOtherQueries } from "./auth";
import { installThemeSync } from "./prefs";
import "./styles.css";

installThemeSync();

/**
 * 모든 조회·쓰기의 오류를 여기서 한 번 더 본다.
 * 401 은 세션이 끝난 것이다. 요청 함수가 그 토큰을 이미 지웠으므로 계정을 null 로 두어 문지기가 로그인 화면으로 보낸다
 * (그사이 다른 탭이 새로 로그인해 토큰이 남아 있으면 그 탭의 storage 이벤트가 계정을 다시 읽는다).
 * 403 은 역할이 바뀌었을 수 있어 계정을 다시 읽는다 (대기자가 됨, 관리자에서 내려감).
 * ["me"] 를 여기서 reset·refetch 하지 않는다. me 는 401 을 null 로 받아 오류를 내지 않으므로 되먹임이 생기지 않는다.
 */
function onApiError(error: unknown): void {
  if (!(error instanceof ApiError)) return;
  if (error.status === 401) {
    if (sessionToken() === null) queryClient.setQueryData(ME_KEY, null);
  } else if (error.status === 403) {
    void queryClient.invalidateQueries({ queryKey: ME_KEY });
  }
}

const queryClient = new QueryClient({
  queryCache: new QueryCache({ onError: onApiError }),
  mutationCache: new MutationCache({ onError: onApiError }),
  defaultOptions: {
    queries: {
      // 서버가 4xx 로 답한 것은 다시 해도 같다. 연결 실패와 5xx 만 한 번 더 한다
      retry: (n, e) => !(e instanceof ApiError && e.status < 500) && n < 1,
      refetchOnWindowFocus: true,
    },
  },
});

// 다른 탭에서 로그아웃하면(토큰이 지워지면) 이 탭도 로그인 화면으로 가고, 다른 탭이 새로 로그인하면 계정을 다시 읽는다.
// 어느 쪽이든 앞 계정으로 읽어 둔 조회는 지운다 (관리자만 받는 등록 토큰 같은 것이 다음 계정의 화면에 남지 않게).
// storage 이벤트는 바꾼 탭이 아닌 다른 탭에만 오고, 저장소를 전부 지우면 key 가 null 이다
window.addEventListener("storage", (e) => {
  if (e.key !== SESSION_KEY && e.key !== null) return;
  dropOtherQueries(queryClient);
  if (sessionToken() === null) queryClient.setQueryData(ME_KEY, null);
  else void queryClient.invalidateQueries({ queryKey: ME_KEY });
});

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
);
