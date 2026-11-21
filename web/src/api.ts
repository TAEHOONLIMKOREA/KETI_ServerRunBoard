import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type {
  AccountPatch,
  AdminAccount,
  AdminUser,
  Group,
  GroupFields,
  GroupNode,
  HistoryRange,
  LoginOut,
  Me,
  Node,
  NodeBrief,
  NodeHistory,
  NodeKind,
  NoticeEntry,
  NoticeFields,
  Overview,
  PortsOut,
  ProfileFields,
  ServiceEntry,
  ServiceFields,
  SignupFields,
  StorageHistory,
  StorageNode,
  StorageOverview,
  TerminalTarget,
  UserDetail,
  UserFields,
  UsersOut,
  Workload,
  WorkloadsOut,
} from "./types";

export const REFRESH_MS = 1000;

// ---------------------------------------------------------------- 세션 토큰
// 로그인하면 받는 토큰을 이 브라우저의 localStorage 에 두고 모든 /api/v1 요청에 Authorization: Session <토큰> 으로 붙인다.
// 쿠키는 쓰지 않는다 (같은 호스트의 다른 포트에 뜬 서비스에도 실려 간다). 탭들은 저장된 토큰 하나를 같이 쓴다.
// 저장소를 막은 브라우저에서는 쓰지 못한 토큰을 unsavedToken 에 두어 이 탭에서만 로그인을 유지한다 (prefs.ts 와 같은 방식).

export const SESSION_KEY = "runboard.session";

/** 저장소에 쓰지 못한 토큰 (null 은 로그아웃). undefined 면 저장소를 읽는다 */
let unsavedToken: string | null | undefined;

export function sessionToken(): string | null {
  if (unsavedToken !== undefined) return unsavedToken;
  try {
    return window.localStorage.getItem(SESSION_KEY);
  } catch {
    return null;
  }
}

/** 토큰을 저장한다. null 이면 지운다. */
export function storeSessionToken(token: string | null): void {
  try {
    if (token === null) window.localStorage.removeItem(SESSION_KEY);
    else window.localStorage.setItem(SESSION_KEY, token);
    unsavedToken = undefined;
  } catch {
    unsavedToken = token; // 저장소가 막혔거나 가득 찼다. 이 탭에서만 기억한다
  }
}

// ---------------------------------------------------------------- 요청

/** API 오류. status 로 401(세션 없음·만료)·403(권한 없음) 등을 가른다. message 는 서버가 준 문장이다. */
export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

const FIELD_LABEL: Record<string, string> = {
  username: "사용자 이름",
  display_name: "표시 이름",
  aliases: "별칭",
  email: "이메일",
  slack_id: "Slack ID",
  node: "노드",
  uid: "uid",
  name: "이름",
  match_exec_account: "실행 계정",
  match_container_pattern: "컨테이너명 패턴",
  match_image_pattern: "이미지 패턴",
  owner: "담당자",
  text: "내용",
  level: "수준",
  until: "표시 기한",
  login_id: "아이디",
  password: "비밀번호",
  affiliation: "소속",
  current_password: "현재 비밀번호",
  new_password: "새 비밀번호",
  role: "역할",
  note: "메모",
  group_ids: "그룹",
  account_ids: "구성원",
  nodes: "서버",
};

interface Issue {
  loc?: (string | number)[];
  msg?: string;
}

/** 서버 검증 메시지. 서버가 직접 쓴 문장(Value error)은 그대로, pydantic 기본 문장은 항목 이름을 앞에 붙인다. */
function issueText(issue: Issue): string {
  const msg = issue.msg ?? "";
  if (msg.startsWith("Value error, ")) return msg.slice("Value error, ".length);
  const field = issue.loc && issue.loc.length > 1 ? String(issue.loc[issue.loc.length - 1]) : "";
  return field ? `${FIELD_LABEL[field] ?? field}: ${msg}` : msg;
}

async function errorMessage(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) return (body.detail as Issue[]).map(issueText).join(" / ");
  } catch {
    // 본문이 JSON 이 아니다
  }
  return `${res.status} ${res.statusText}`;
}

/**
 * 요청 하나. 토큰이 있으면 붙이고, 실패하면 서버가 준 문장으로 ApiError 를 던진다.
 * 401 이면 보낸 토큰을 지운다. 그사이 다른 탭이 새로 로그인해 토큰이 바뀌었으면 새 토큰은 그대로 둔다.
 * 서버에 닿지 못하면(컨테이너 재시작 등) 브라우저의 영어 문장("Failed to fetch") 대신 한국어 Error 를 던진다.
 * ApiError 가 아니어서 조회는 연결 실패로 보고 다시 시도한다.
 */
async function request(method: string, url: string, body?: unknown): Promise<Response> {
  const token = sessionToken();
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Session ${token}`;
  let res: Response;
  try {
    res = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new Error("서버에 연결할 수 없습니다.");
  }
  if (!res.ok) {
    if (res.status === 401 && token !== null && sessionToken() === token) storeSessionToken(null);
    throw new ApiError(res.status, await errorMessage(res));
  }
  return res;
}

async function getJson<T>(url: string): Promise<T> {
  const res = await request("GET", url);
  return (await res.json()) as T;
}

async function send<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await request(method, url, body);
  return (res.status === 204 ? undefined : await res.json()) as T;
}

// ---------------------------------------------------------------- 로그인 (/api/v1/auth)

export const ME_KEY = ["me"] as const;

/** 지금 계정. 토큰이 없거나 세션이 끝났으면(401) null. 다른 오류는 던진다 (서버가 멈춘 것을 로그아웃으로 보지 않는다). */
export async function fetchMe(): Promise<Me | null> {
  if (!sessionToken()) return null;
  try {
    return await getJson<Me>("/api/v1/auth/me");
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) return null;
    throw e;
  }
}

/**
 * 지금 계정. 대기자는 15초마다 다시 읽어 승인되면 바로 화면이 열리고, 관리자는 1분마다 다시 읽어 헤더의 가입 신청 수
 * ("관리 2")가 새 가입을 따라간다. 서버가 답한 오류(ApiError)는 다시 시도하지 않는다.
 */
export function useMe() {
  return useQuery({
    queryKey: ME_KEY,
    queryFn: fetchMe,
    staleTime: 30_000,
    refetchOnWindowFocus: true,
    retry: (n, e) => !(e instanceof ApiError) && n < 3,
    refetchInterval: (q) =>
      q.state.data?.role === "pending" ? 15_000 : q.state.data?.role === "admin" ? 60_000 : false,
  });
}

export const auth = {
  login: (loginId: string, password: string) =>
    send<LoginOut>("POST", "/api/v1/auth/login", { login_id: loginId, password }),
  signup: (fields: SignupFields) => send<LoginOut>("POST", "/api/v1/auth/signup", fields),
  logout: () => send<void>("POST", "/api/v1/auth/logout"),
  updateMe: (fields: ProfileFields) => send<Me>("PUT", "/api/v1/auth/me", fields),
  changePassword: (current: string, next: string) =>
    send<void>("PUT", "/api/v1/auth/me/password", { current_password: current, new_password: next }),
};

// ---------------------------------------------------------------- 조회

const live = { refetchInterval: REFRESH_MS, staleTime: 500 } as const;

/** GPU 대시보드. 스토리지 화면에서는 헤더가 끈다 (enabled=false) */
export function useOverview(enabled = true) {
  return useQuery({ queryKey: ["overview"], queryFn: () => getJson<Overview>("/api/v1/overview"), ...live, enabled });
}

export function useNode(name: string) {
  return useQuery({
    queryKey: ["node", name],
    queryFn: () => getJson<Node>(`/api/v1/nodes/${encodeURIComponent(name)}`),
    ...live,
  });
}

export function useUsers() {
  return useQuery({ queryKey: ["users"], queryFn: () => getJson<UsersOut>("/api/v1/users"), ...live });
}

export function useUser(username: string) {
  return useQuery({
    queryKey: ["user", username],
    queryFn: () => getJson<UserDetail>(`/api/v1/users/${encodeURIComponent(username)}`),
    ...live,
  });
}

export function useWorkload(id: string) {
  return useQuery({
    queryKey: ["workload", id],
    queryFn: () => getJson<Workload>(`/api/v1/workloads/${encodeURIComponent(id)}`),
    ...live,
  });
}

export function useWorkloads(params: Record<string, string | undefined>) {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v) qs.set(k, v);
  }
  const suffix = qs.toString() ? `?${qs}` : "";
  return useQuery({
    queryKey: ["workloads", suffix],
    queryFn: () => getJson<WorkloadsOut>(`/api/v1/workloads${suffix}`),
    ...live,
  });
}

// 이력은 5분(7일은 1시간)마다 한 칸 늘어나므로 1분마다만 다시 읽는다.
export const HISTORY_REFRESH_MS = 60_000;

/** 노드의 GPU 별 이력. 기간을 바꾸는 동안은 앞 기간의 차트를 그대로 둔다 (isPlaceholderData). */
export function useNodeHistory(key: string, range: HistoryRange) {
  return useQuery({
    queryKey: ["node-history", key, range],
    queryFn: () => getJson<NodeHistory>(`/api/v1/nodes/${encodeURIComponent(key)}/history?range=${range}`),
    refetchInterval: HISTORY_REFRESH_MS,
    staleTime: HISTORY_REFRESH_MS / 2,
    placeholderData: keepPreviousData,
  });
}

// 스토리지 에이전트는 10초마다 보고하므로 5초마다 읽는다. 스토리지 화면의 헤더(노드 수·공지)와 대시보드가 같이 쓴다.
export const STORAGE_REFRESH_MS = 5000;

export function useStorageOverview(enabled = true) {
  return useQuery({
    queryKey: ["storage", "overview"],
    queryFn: () => getJson<StorageOverview>("/api/v1/storage/overview"),
    refetchInterval: STORAGE_REFRESH_MS,
    staleTime: STORAGE_REFRESH_MS / 2,
    enabled,
  });
}

export function useStorageNode(key: string) {
  return useQuery({
    queryKey: ["storage", "node", key],
    queryFn: () => getJson<StorageNode>(`/api/v1/storage/nodes/${encodeURIComponent(key)}`),
    refetchInterval: STORAGE_REFRESH_MS,
    staleTime: STORAGE_REFRESH_MS / 2,
  });
}

/** 스토리지 노드의 용량·속도 이력. GPU 이력처럼 기간을 바꾸는 동안은 앞 기간의 차트를 그대로 둔다. */
export function useStorageHistory(key: string, range: HistoryRange) {
  return useQuery({
    queryKey: ["storage", "history", key, range],
    queryFn: () => getJson<StorageHistory>(`/api/v1/storage/nodes/${encodeURIComponent(key)}/history?range=${range}`),
    refetchInterval: HISTORY_REFRESH_MS,
    staleTime: HISTORY_REFRESH_MS / 2,
    placeholderData: keepPreviousData,
  });
}

// ---------------------------------------------------------------- 터미널 (/api/v1/terminal)

/** 터미널 창의 접속 대상. 열 수 있는지와 그 까닭은 서버가 정한다 (브라우저 주소, 노드 주소, 호스트 키). */
/** 포트 현황. 에이전트가 30초마다 읽으므로 10초마다 다시 읽는다. */
export const PORTS_REFRESH_MS = 10_000;

export function usePorts() {
  return useQuery({
    queryKey: ["ports"],
    queryFn: () => getJson<PortsOut>("/api/v1/ports"),
    refetchInterval: PORTS_REFRESH_MS,
  });
}

export function useTerminalTarget(kind: NodeKind, key: string) {
  return useQuery({
    queryKey: ["terminal", kind, key],
    queryFn: () => getJson<TerminalTarget>(`/api/v1/terminal/${kind}/${encodeURIComponent(key)}`),
    staleTime: 10_000,
  });
}

/** 터미널 WebSocket 주소. 페이지와 같은 호스트·포트다. */
export function terminalSocketUrl(kind: NodeKind, key: string): string {
  const scheme = window.location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${window.location.host}/api/v1/terminal/${kind}/${encodeURIComponent(key)}/ws`;
}

// ---------------------------------------------------------------- 관리 (/admin)

// 등록 정보는 관리 화면에서만 바뀌므로 1초 폴링하지 않는다. 고친 뒤에는 useAdminAction 이 전부 다시 읽는다.
export function useAdminUsers() {
  return useQuery({ queryKey: ["admin", "users"], queryFn: () => getJson<AdminUser[]>("/api/v1/admin/users") });
}

export function useServices() {
  return useQuery({ queryKey: ["admin", "services"], queryFn: () => getJson<ServiceEntry[]>("/api/v1/admin/services") });
}

/** 기한이 지난 것까지 전부. 배너에 보이는 것은 overview 의 notices 다. */
export function useNotices() {
  return useQuery({ queryKey: ["admin", "notices"], queryFn: () => getJson<NoticeEntry[]>("/api/v1/admin/notices") });
}

/** 관리할 노드: GPU 노드 다음에 스토리지 노드. 상태와 삭제 버튼이 맞게 10초마다 다시 읽는다. */
export function useAdminNodes() {
  return useQuery({
    queryKey: ["admin", "nodes"],
    queryFn: () => getJson<NodeBrief[]>("/api/v1/admin/nodes"),
    refetchInterval: 10_000,
  });
}

/** 로그인 계정. 대기자가 먼저, 그다음 가입 순 (서버 순서). 새 가입 신청이 보이게 1분마다 다시 읽는다. */
export function useAccounts() {
  return useQuery({
    queryKey: ["admin", "accounts"],
    queryFn: () => getJson<AdminAccount[]>("/api/v1/admin/accounts"),
    refetchInterval: 60_000,
  });
}

/** 그룹 ('전체' 가 먼저, 그다음 이름 순). 관리 화면에서만 바뀐다. */
export function useGroups() {
  return useQuery({ queryKey: ["admin", "groups"], queryFn: () => getJson<Group[]>("/api/v1/admin/groups") });
}

/** 에이전트 등록 토큰. 메뉴얼의 설치 명령에 채운다 (관리자만 받는다). */
export function useAgentToken(enabled: boolean) {
  return useQuery({
    queryKey: ["admin", "agent-token"],
    queryFn: () => getJson<{ token: string | null }>("/api/v1/admin/agent-token"),
    enabled,
    staleTime: 60_000,
  });
}

const ADMIN = "/api/v1/admin";
const enc = encodeURIComponent;

export const admin = {
  createUser: (user: AdminUser) => send<AdminUser>("POST", `${ADMIN}/users`, user),
  updateUser: (username: string, fields: UserFields) => send<AdminUser>("PUT", `${ADMIN}/users/${enc(username)}`, fields),
  deleteUser: (username: string) => send<void>("DELETE", `${ADMIN}/users/${enc(username)}`),
  reorderUsers: (usernames: string[]) => send<AdminUser[]>("PUT", `${ADMIN}/user-order`, { usernames }),
  createService: (fields: ServiceFields) => send<ServiceEntry>("POST", `${ADMIN}/services`, fields),
  updateService: (id: number, fields: ServiceFields) => send<ServiceEntry>("PUT", `${ADMIN}/services/${id}`, fields),
  deleteService: (id: number) => send<void>("DELETE", `${ADMIN}/services/${id}`),
  createNotice: (fields: NoticeFields) => send<NoticeEntry>("POST", `${ADMIN}/notices`, fields),
  updateNotice: (id: number, fields: NoticeFields) => send<NoticeEntry>("PUT", `${ADMIN}/notices/${id}`, fields),
  deleteNotice: (id: number) => send<void>("DELETE", `${ADMIN}/notices/${id}`),
  // 식별자는 GPU·스토리지에서 겹칠 수 있어 종류를 늘 같이 보낸다
  renameNode: (kind: NodeKind, key: string, displayName: string) =>
    send<NodeBrief>("PATCH", `${ADMIN}/nodes/${enc(key)}?kind=${kind}`, { display_name: displayName }),
  deleteNode: (kind: NodeKind, key: string) => send<void>("DELETE", `${ADMIN}/nodes/${enc(key)}?kind=${kind}`),
  // 터미널: SSH 주소·포트 (null 이면 보고된 IP·22), 호스트 키 등록(서버가 노드에서 가져온다)·초기화
  setNodeSsh: (kind: NodeKind, key: string, host: string | null, port: number | null) =>
    send<NodeBrief>("PUT", `${ADMIN}/nodes/${enc(key)}/ssh?kind=${kind}`, { host, port }),
  pinHostKey: (kind: NodeKind, key: string) =>
    send<NodeBrief>("POST", `${ADMIN}/nodes/${enc(key)}/ssh-key?kind=${kind}`),
  unpinHostKey: (kind: NodeKind, key: string) =>
    send<void>("DELETE", `${ADMIN}/nodes/${enc(key)}/ssh-key?kind=${kind}`),
  // 스토리지 노드의 감시 대상 컨테이너 (이름 전부를 보낸다)
  setWatchedContainers: (key: string, names: string[]) =>
    send<{ names: string[] }>("PUT", `${ADMIN}/nodes/${enc(key)}/watched-containers`, { names }),
  patchAccount: (id: number, fields: AccountPatch) => send<AdminAccount>("PATCH", `${ADMIN}/accounts/${id}`, fields),
  resetPassword: (id: number, newPassword: string) =>
    send<void>("PUT", `${ADMIN}/accounts/${id}/password`, { new_password: newPassword }),
  deleteAccount: (id: number) => send<void>("DELETE", `${ADMIN}/accounts/${id}`),
  // 사용자(Linux 계정) ↔ 로그인 계정. null 이면 끊는다
  linkUserAccount: (username: string, accountId: number | null) =>
    send<AdminUser>("PUT", `${ADMIN}/users/${enc(username)}/account`, { account_id: accountId }),
  // 서버별 권한
  createGroup: (fields: GroupFields) => send<Group>("POST", `${ADMIN}/groups`, fields),
  updateGroup: (id: number, fields: GroupFields) => send<Group>("PUT", `${ADMIN}/groups/${id}`, fields),
  deleteGroup: (id: number) => send<void>("DELETE", `${ADMIN}/groups/${id}`),
  setGroupMembers: (id: number, accountIds: number[]) =>
    send<Group>("PUT", `${ADMIN}/groups/${id}/members`, { account_ids: accountIds }),
  setGroupNodes: (id: number, nodes: GroupNode[]) => send<Group>("PUT", `${ADMIN}/groups/${id}/nodes`, { nodes }),
};

/** 관리 쓰기. 성공하면 대시보드까지 모든 조회를 다시 읽는다 (이름·색·소유자가 바뀐다). */
export function useAdminAction<V = void>(action: (vars: V) => Promise<unknown>) {
  const queryClient = useQueryClient();
  return useMutation({ mutationFn: action, onSuccess: () => queryClient.invalidateQueries() });
}
