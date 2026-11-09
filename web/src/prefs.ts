import { useEffect, useState, useSyncExternalStore } from "react";

// 보는 사람별 화면 설정 (대시보드 카드 고정·접기, 터미널의 SSH 계정, 테마). 이 브라우저의 localStorage 에만 두고 서버로 보내지 않는다.
// 저장소를 막은 브라우저에서는 localStorage 를 읽기만 해도 예외가 나므로 접근을 전부 감싼다.
// 그때는 쓰지 못한 값을 unsaved 에 두어 페이지를 새로 읽기 전까지 이 탭에서 기억한다 (다른 화면에 갔다 와도 남는다).
// 탭을 여러 개 열어도 서로의 설정을 지우지 않게, 바꿀 때는 저장된 목록에서 출발하고 다른 탭이 바꾸면 따라간다.

export const PINNED_KEY = "runboard.pinned";
export const FOLDED_KEY = "runboard.folded";
// 스토리지 대시보드는 따로 둔다 (식별자가 GPU 노드와 겹칠 수 있다)
export const STORAGE_PINNED_KEY = "runboard.storage.pinned";
export const STORAGE_FOLDED_KEY = "runboard.storage.folded";

/** 저장소에 쓰지 못한 값. 저장에 성공하면 지운다 */
const unsaved = new Map<string, string[]>();

function load(storageKey: string): string[] {
  const kept = unsaved.get(storageKey);
  if (kept) return kept;
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(storageKey) ?? "[]");
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === "string") : [];
  } catch {
    return [];
  }
}

function save(storageKey: string, keys: string[]): void {
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(keys));
    unsaved.delete(storageKey);
  } catch {
    unsaved.set(storageKey, keys); // 저장소가 막혔거나 가득 찼다. 이 탭에서만 기억한다
  }
}

/** localStorage 에 배열로 두는 노드 key 집합. toggle 은 없으면 넣고 있으면 뺀다. */
export function useStoredKeys(storageKey: string): [ReadonlySet<string>, (key: string) => void] {
  const [keys, setKeys] = useState<ReadonlySet<string>>(() => new Set(load(storageKey)));

  // 다른 탭이 바꾸면 따라간다. storage 이벤트는 바꾼 탭이 아닌 다른 탭에만 오고, 전부 지우면 key 가 null 이다
  useEffect(() => {
    function onStorage(e: StorageEvent) {
      if (e.key === storageKey || e.key === null) setKeys(new Set(load(storageKey)));
    }
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [storageKey]);

  function toggle(key: string) {
    const next = new Set(load(storageKey)); // 화면에 든 값이 아니라 저장된 목록에서 출발한다
    if (!next.delete(key)) next.add(key);
    setKeys(next);
    save(storageKey, [...next]);
  }

  return [keys, toggle];
}

// ---------- 터미널의 SSH 계정 ----------
// RunBoard 계정·노드("<계정 id>:gpu:<key>")마다 마지막으로 접속에 성공한 SSH 계정. 터미널 창의 계정 칸 기본값이다.
// 비밀번호는 두지 않는다.

export const TERMINAL_USERS_KEY = "runboard.terminal.users";
const MAX_TERMINAL_USERS = 100; // 넘으면 오래된 노드부터 버린다

function loadTerminalUsers(): Record<string, string> {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(TERMINAL_USERS_KEY) ?? "{}");
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Record<string, string>) : {};
  } catch {
    return {};
  }
}

export function rememberedSshUser(node: string): string | null {
  const user = loadTerminalUsers()[node];
  return typeof user === "string" ? user : null;
}

/** 접속에 성공한 계정을 기억한다. 저장소가 막혔으면 기억하지 않는다. */
export function rememberSshUser(node: string, user: string): void {
  const users = loadTerminalUsers();
  delete users[node]; // 넣은 순서가 쓴 순서가 되게 뒤로 보낸다
  users[node] = user;
  for (const old of Object.keys(users).slice(0, -MAX_TERMINAL_USERS)) delete users[old];
  try {
    window.localStorage.setItem(TERMINAL_USERS_KEY, JSON.stringify(users));
  } catch {
    // 저장소가 막혔거나 가득 찼다
  }
}

// ---------- 테마 (라이트·다크) ----------
// 내 정보 에서 고르고 이 브라우저에만 저장한다. 기본 "system" 은 OS·브라우저의 밝기 설정을 따른다.
// CSS 는 <html data-theme="dark"> 로만 다크 색을 켜므로(styles.css), 여기서 설정을 light·dark 로 풀어 html 에 적는다.
// index.html 의 인라인 스크립트가 같은 규칙으로 CSS 가 그려지기 전에 먼저 적어 첫 화면이 밝게 깜빡이지 않게 한다.

export const THEME_KEY = "runboard.theme";
export type ThemePref = "system" | "light" | "dark";
export type Theme = "light" | "dark";
export const THEME_OPTIONS: { key: ThemePref; label: string }[] = [
  { key: "system", label: "시스템 설정" },
  { key: "light", label: "라이트" },
  { key: "dark", label: "다크" },
];

const DARK_QUERY = "(prefers-color-scheme: dark)";
/** 브라우저 창 색 (index.html 의 theme-color 와 같다) */
const THEME_COLOR: Record<Theme, string> = { light: "#f4f5f7", dark: "#0f1115" };

function loadThemePref(): ThemePref {
  try {
    const value = window.localStorage.getItem(THEME_KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
}

/** 설정을 실제 테마로 푼다. system 은 지금 OS 설정이다. */
export function resolveTheme(pref: ThemePref): Theme {
  if (pref !== "system") return pref;
  return window.matchMedia(DARK_QUERY).matches ? "dark" : "light";
}

function applyTheme(pref: ThemePref): void {
  const theme = resolveTheme(pref);
  document.documentElement.dataset.theme = theme;
  // 고정 테마면 두 theme-color 모두 그 색, 시스템이면 각자 제 색 (media 로 브라우저가 고른다)
  document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]').forEach((meta) => {
    const own: Theme = meta.media.includes("dark") ? "dark" : "light";
    meta.content = THEME_COLOR[pref === "system" ? own : theme];
  });
}

let themePref: ThemePref = loadThemePref();
const themeListeners = new Set<() => void>();

function notifyTheme(): void {
  themeListeners.forEach((listener) => listener());
}

function subscribeTheme(listener: () => void): () => void {
  themeListeners.add(listener);
  return () => themeListeners.delete(listener);
}

export function getThemePref(): ThemePref {
  return themePref;
}

export function setThemePref(next: ThemePref): void {
  themePref = next;
  try {
    if (next === "system") window.localStorage.removeItem(THEME_KEY);
    else window.localStorage.setItem(THEME_KEY, next);
  } catch {
    // 저장소가 막혔다. 이 탭에서만 적용된다
  }
  applyTheme(next);
  notifyTheme();
}

/** 테마 설정과 바꾸는 함수. 어느 화면에서 바꿔도 모든 구독자가 따라간다. */
export function useThemePref(): [ThemePref, (pref: ThemePref) => void] {
  const pref = useSyncExternalStore(subscribeTheme, getThemePref);
  return [pref, setThemePref];
}

/** 앱이 뜰 때 한 번: 저장된 테마를 적용하고, 시스템 설정일 때의 OS 변화와 다른 탭의 변경을 따라간다. */
export function installThemeSync(): void {
  applyTheme(themePref);
  window.matchMedia(DARK_QUERY).addEventListener("change", () => {
    if (themePref === "system") applyTheme(themePref);
  });
  window.addEventListener("storage", (e) => {
    if (e.key === THEME_KEY || e.key === null) {
      themePref = loadThemePref();
      applyTheme(themePref);
      notifyTheme();
    }
  });
}
