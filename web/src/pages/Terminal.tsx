import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal as XTerm } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { ME_KEY, admin, sessionToken, storeSessionToken, terminalSocketUrl, useMe, useTerminalTarget } from "../api";
import { fmtHostPort } from "../format";
import { rememberSshUser, rememberedSshUser } from "../prefs";
import type { ConnStatus, NodeKind, TerminalMessage } from "../types";

/**
 * 노드 터미널 창 (/terminal/:kind/:key, 헤더 없음). 대시보드 카드의 터미널 버튼이 노드마다 작은 창 하나로 연다.
 *
 * - 먼저 접속 대상(GET /api/v1/terminal/…)을 읽는다. 열 수 없으면 까닭만 보인다. 호스트 키가 등록 전이면 관리자에게는
 *   여기서 바로 등록하는 버튼이 있다.
 * - 연결: SSH 계정·비밀번호로 WebSocket 을 열고 첫 메시지에 세션 토큰과 함께 보낸다 (브라우저는 WebSocket 에 헤더를
 *   못 붙인다). 비밀번호는 보낸 뒤 칸에서 지우고 어디에도 두지 않는다. 계정은 접속에 성공하면 RunBoard 계정·노드별로
 *   기억한다 (한 브라우저를 여럿이 쓸 수 있다).
 * - 출력은 바이너리 프레임 그대로 xterm 에 쓰고, 입력은 16 KiB 이하 프레임으로 나눠 보낸다 (붙여 넣기는 한 덩어리로 온다).
 * - 창 크기는 ResizeObserver → fit() 으로 맞추고 행·열이 바뀔 때만 서버에 알린다. 터미널 칸은 접속 전에도 늘 자리를
 *   잡고 있어(display:none 없음) 첫 메시지에 맞는 크기가 간다.
 * - 끝나면(셸 종료, 오류, 연결 끊기) 화면 글은 그대로 두어 복사할 수 있고 다시 연결할 수 있다. 4401 은 로그인이 끝난
 *   것이라 계정을 비워 문지기가 로그인 화면으로 보낸다 (로그인하면 이 창으로 돌아온다).
 * - StrictMode: xterm 은 마운트 효과에서 만들고 정리에서 없앤다. WebSocket 은 연결 버튼에서만 열고 창을 떠날 때 닫는다.
 */

const CHUNK = 16 * 1024; // 입력 프레임 하나의 최대 바이트. 서버는 64 KiB 를 넘는 프레임에 연결을 끊는다
const FIT_DELAY_MS = 100;
const NO_KEY = "호스트 키가 등록되지 않았다"; // 서버의 까닭 글 (terminal/target.py NO_KEY)

// 터미널은 늘 어둡다. 셸 프로그램의 색(ANSI)이 어두운 바탕에 맞춰져 있다. 위쪽 막대만 앱 테마를 따른다
const OPTIONS = {
  fontSize: 13,
  fontFamily: '"D2Coding", "Noto Sans Mono CJK KR", monospace',
  theme: { background: "#0f1115", foreground: "#e5e7eb" },
  scrollback: 5000,
};

// 입력 칸(textarea)의 접근성 이름. xterm 기본값은 영어 "Terminal input" 이다
XTerm.strings.promptLabel = "터미널 입력";

// 다시 연결할 때 앞 세션이 남긴 화면 모드를 푼다 (화면 글은 둔다): 마우스 보고를 끄고 나머지 모드를 기본으로 (DECSTR).
// 대체 화면(vim 등)에 있었으면 먼저 원래 화면으로 돌아온다
const LEAVE_ALT_SCREEN = "\x1b[?1049l";
const RESET_MODES = "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[!p";

type Phase = "idle" | "connecting" | "connected" | "closed";

/** 막대의 상태 글. */
interface Note {
  text: string;
  dot?: ConnStatus;
  error?: boolean;
  mono?: boolean;
}

/** 연결 한 번 (WebSocket 하나). */
interface Conn {
  ws: WebSocket;
  token: string;
  opened: boolean; // 접속 메시지를 보냈다. 크기 변경을 보낸다
  live: boolean; // 셸이 열렸다. 입력을 보낸다
  closing: boolean; // 연결 끊기를 눌렀다
  size: string; // 서버에 알린 크기 "열x행"
  error: string | null; // 서버가 보낸 오류
  exit: number | null | undefined; // 셸 종료 코드. undefined 는 받지 못함
}

/** 입력을 16 KiB 이하 프레임으로 나눠 보낸다. 셸이 열리기 전 입력은 버린다. */
function sendInput(conn: Conn | null, bytes: Uint8Array): void {
  if (!conn?.live || conn.ws.readyState !== WebSocket.OPEN) return;
  for (let i = 0; i < bytes.length; i += CHUNK) conn.ws.send(bytes.subarray(i, i + CHUNK));
}

/** xterm 의 바이너리 입력(마우스 보고 등)은 바이트 하나가 글자 하나인 문자열이다. */
function binaryBytes(data: string): Uint8Array {
  return Uint8Array.from(data, (c) => c.charCodeAt(0));
}

/** 행·열이 서버에 알린 것과 다를 때만 알린다. 셸이 열리기 전이면 서버가 열린 뒤에 읽는다. */
function sendSize(conn: Conn | null, cols: number, rows: number): void {
  if (!conn?.opened || conn.ws.readyState !== WebSocket.OPEN) return;
  const size = `${cols}x${rows}`;
  if (size === conn.size) return;
  conn.size = size;
  conn.ws.send(JSON.stringify({ type: "resize", cols, rows }));
}

/** 연결이 닫힌 뒤 막대에 남길 글: 서버의 오류, 셸 종료 코드, 연결 끊기, 그 밖에 끊긴 것. */
function closedNote(conn: Conn): Note {
  if (conn.error) return { text: conn.error, dot: "offline", error: true };
  if (conn.exit !== undefined) {
    const text = conn.exit === null ? "셸 종료" : conn.exit < 0 ? "시그널로 종료" : `종료 코드 ${conn.exit}`;
    return { text, dot: "offline" };
  }
  if (conn.closing) return { text: "연결 끊김", dot: "offline" };
  return { text: conn.opened ? "연결 끊김" : "연결 실패", dot: "offline", error: true };
}

export default function TerminalPage() {
  const { kind = "", key = "" } = useParams();
  if (kind !== "gpu" && kind !== "storage") return <div className="empty">페이지가 없습니다.</div>;
  return <TerminalView key={`${kind}:${key}`} kind={kind} nodeKey={key} />;
}

function TerminalView({ kind, nodeKey }: { kind: NodeKind; nodeKey: string }) {
  const queryClient = useQueryClient();
  const { data: me } = useMe();
  const target = useTerminalTarget(kind, nodeKey);
  // 기억한 SSH 계정은 RunBoard 계정마다 따로 둔다. 문지기(Gate) 안이라 me 가 있다
  const userKey = `${me?.id}:${kind}:${nodeKey}`;

  const hostRef = useRef<HTMLDivElement>(null);
  const termRef = useRef<XTerm | null>(null);
  const fitRef = useRef<FitAddon | null>(null);
  const connRef = useRef<Conn | null>(null);
  const usedRef = useRef(false); // 이 창에서 연결한 적이 있다

  const [phase, setPhase] = useState<Phase>("idle");
  const [note, setNote] = useState<Note | null>(null);
  const [where, setWhere] = useState<{ text: string; fingerprint: string } | null>(null);
  const [username, setUsername] = useState(() => rememberedSshUser(userKey) ?? me?.login_id ?? "");
  const [password, setPassword] = useState("");
  const [pinned, setPinned] = useState<string | null>(null); // 이 창에서 관리자가 등록한 호스트 키

  const pin = useMutation({
    mutationFn: () => admin.pinHostKey(kind, nodeKey),
    onSuccess: (brief) => {
      setPinned(brief.ssh_fingerprint);
      void queryClient.invalidateQueries({ queryKey: ["terminal", kind, nodeKey] });
    },
  });

  // xterm: 마운트에서 만들고 정리에서 없앤다 (StrictMode 가 두 번 마운트해도 하나만 남는다)
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const term = new XTerm(OPTIONS);
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(host);
    fit.fit();
    // Ctrl+C 는 고른 글이 있으면 복사, Ctrl+V 는 붙여 넣기. false 를 돌려 브라우저의 복사·붙여 넣기에 맡긴다
    // (HTTP 라 navigator.clipboard 는 없다). 고른 글이 없으면 Ctrl+C 는 그대로 ^C 다.
    // 키는 xterm 처럼 keyCode 로 본다 (한글 입력 상태에서도 C·V 자리다)
    term.attachCustomKeyEventHandler((e) => {
      if (e.type !== "keydown" || !e.ctrlKey || e.altKey || e.metaKey) return true;
      if (e.keyCode === 67 && !e.shiftKey) return !term.hasSelection();
      return e.keyCode !== 86;
    });
    const encoder = new TextEncoder();
    const subs = [
      term.onData((d) => sendInput(connRef.current, encoder.encode(d))),
      term.onBinary((d) => sendInput(connRef.current, binaryBytes(d))),
      term.onResize(({ cols, rows }) => sendSize(connRef.current, cols, rows)),
    ];
    let timer = 0;
    const observer = new ResizeObserver(() => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => fit.fit(), FIT_DELAY_MS);
    });
    observer.observe(host);
    termRef.current = term;
    fitRef.current = fit;
    return () => {
      observer.disconnect();
      window.clearTimeout(timer);
      subs.forEach((s) => s.dispose());
      term.dispose();
      termRef.current = null;
      fitRef.current = null;
    };
  }, []);

  // 창을 닫거나 다른 화면으로 가면 연결을 끊는다 (서버가 SSH 를 닫는다)
  useEffect(
    () => () => {
      const conn = connRef.current;
      connRef.current = null;
      if (!conn) return;
      conn.ws.onopen = null;
      conn.ws.onmessage = null;
      conn.ws.onclose = null;
      conn.ws.close();
    },
    [],
  );

  const name = target.data?.display_name;
  useEffect(() => {
    if (!name) return;
    const prev = document.title;
    document.title = `${name} 터미널`;
    return () => {
      document.title = prev;
    };
  }, [name]);

  // 연결된 동안 창을 닫으려 하면 브라우저가 한 번 묻는다 (Ctrl+W 는 셸의 단어 지우기라 잘못 누르기 쉽다)
  useEffect(() => {
    if (phase !== "connected") return;
    function onBeforeUnload(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = "";
    }
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [phase]);

  /** 로그인이 끝났다 (4401). 보낸 토큰을 지우고 계정을 비우면 문지기가 로그인 화면으로 보낸다 (next 는 이 창). */
  function sessionEnded(token: string) {
    if (token && sessionToken() === token) storeSessionToken(null);
    if (sessionToken() === null) queryClient.setQueryData(ME_KEY, null);
    else void queryClient.invalidateQueries({ queryKey: ME_KEY }); // 그사이 다른 탭이 새로 로그인했다
  }

  function connect(e: FormEvent) {
    e.preventDefault();
    const term = termRef.current;
    if (!term || connRef.current) return;
    fitRef.current?.fit();
    if (usedRef.current) {
      const alt = term.buffer.active.type === "alternate" ? LEAVE_ALT_SCREEN : "";
      term.write(alt + RESET_MODES, () => {
        if (term.buffer.active.cursorX > 0) term.write("\r\n"); // 새 셸은 새 줄에서 시작한다
      });
    }
    usedRef.current = true;

    const token = sessionToken() ?? "";
    const login = { username, password };
    const ws = new WebSocket(terminalSocketUrl(kind, nodeKey));
    ws.binaryType = "arraybuffer";
    const conn: Conn = {
      ws,
      token,
      opened: false,
      live: false,
      closing: false,
      size: "",
      error: null,
      exit: undefined,
    };
    connRef.current = conn;

    ws.onopen = () => {
      const { cols, rows } = term;
      ws.send(JSON.stringify({ type: "connect", token, ...login, cols, rows }));
      ws.onopen = null; // 비밀번호를 든 이 함수를 놓는다
      conn.opened = true;
      conn.size = `${cols}x${rows}`;
      setPassword("");
    };
    ws.onmessage = (ev: MessageEvent<ArrayBuffer | string>) => {
      if (typeof ev.data !== "string") {
        term.write(new Uint8Array(ev.data));
        return;
      }
      let msg: TerminalMessage;
      try {
        msg = JSON.parse(ev.data) as TerminalMessage;
      } catch {
        return;
      }
      if (msg.type === "status" && msg.state === "connected") {
        conn.live = true;
        setPhase("connected");
        setWhere({ text: `${msg.username}@${fmtHostPort(msg.host, msg.port)}`, fingerprint: msg.fingerprint });
        rememberSshUser(userKey, msg.username);
        term.focus();
      } else if (msg.type === "error") {
        conn.error = msg.message;
      } else if (msg.type === "exit") {
        conn.exit = msg.status;
      }
    };
    ws.onclose = (ev) => {
      if (connRef.current === conn) connRef.current = null;
      setPhase("closed");
      setWhere(null);
      setNote(closedNote(conn));
      if (ev.code === 4401) sessionEnded(token);
      else if (ev.code === 4403) void queryClient.invalidateQueries({ queryKey: ME_KEY }); // 대기자가 됐을 수 있다
    };
    setPhase("connecting");
    setNote(null);
    setPinned(null);
  }

  function disconnect() {
    const conn = connRef.current;
    if (!conn) return;
    conn.closing = true;
    conn.ws.close(1000);
  }

  const t = target.data;
  const busy = phase === "connecting" || phase === "connected";
  const canPin = me?.role === "admin" && t?.reason === NO_KEY;

  let state: Note | null = null;
  if (phase === "connecting") state = { text: "연결 중…", dot: "delayed" };
  else if (phase === "connected") state = { text: "연결됨", dot: "online" };
  else if (target.isLoading) state = { text: "불러오는 중…" };
  else if (target.error) state = { text: target.error.message, error: true };
  else if (pin.error) state = { text: pin.error.message, error: true };
  else if (t && !t.available) state = { text: t.reason ?? "" };
  else if (phase === "closed") state = note;
  else if (pinned) state = { text: `호스트 키 ${pinned}`, mono: true };
  const stateClass = ["term-state", state?.error && "error", state?.mono && "mono"].filter(Boolean).join(" ");

  return (
    <div className="term-page">
      <header className="term-bar">
        <span className="term-name">{t?.display_name ?? nodeKey}</span>
        <span className={stateClass} role="status">
          {state?.dot && <span className={`dot ${state.dot}`} />}
          {state?.text}
        </span>
        {phase === "connected" && where && (
          <span className="term-where" title={where.fingerprint}>
            {where.text}
          </span>
        )}
        {!busy && t?.available && (
          <form className="term-form" onSubmit={connect}>
            <label>
              SSH 계정
              <input
                name="ssh-user"
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
                required
                maxLength={64}
                pattern="\S+"
                autoFocus={phase === "idle" && !username}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </label>
            <label>
              비밀번호
              <input
                type="password"
                name="ssh-password"
                autoComplete="new-password"
                required
                maxLength={1024}
                autoFocus={phase === "idle" && !!username}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </label>
            <button type="submit" className="btn small primary">
              {phase === "closed" ? "다시 연결" : "연결"}
            </button>
          </form>
        )}
        {canPin && !busy && (
          <button type="button" className="btn small" disabled={pin.isPending} onClick={() => pin.mutate()}>
            {pin.isPending ? "등록 중…" : "호스트 키 등록"}
          </button>
        )}
        {busy && (
          <button type="button" className="btn small term-end" onClick={disconnect}>
            연결 끊기
          </button>
        )}
      </header>
      <div className="term-area">
        <div className="term-host" ref={hostRef} />
      </div>
    </div>
  );
}
