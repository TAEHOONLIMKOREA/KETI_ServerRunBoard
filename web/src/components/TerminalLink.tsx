import type { MouseEvent } from "react";
import type { NodeKind } from "../types";
import { TerminalIcon } from "./Icons";

export function terminalUrl(kind: NodeKind, key: string): string {
  return `/terminal/${kind}/${encodeURIComponent(key)}`;
}

/** 새로 만든 빈 창인가. 다른 사이트로 간 창은 주소를 읽을 수 없어(예외) 빈 창이 아닌 것으로 본다. */
function isBlank(w: Window): boolean {
  try {
    return w.location.href === "about:blank";
  } catch {
    return false;
  }
}

/**
 * 노드 터미널을 여는 링크 (카드 머리, 상세 제목 줄). 그냥 누르면 노드마다 이름이 정해진 작은 창을 연다.
 * 그 창이 이미 열려 있으면 다시 읽지 않고 앞으로만 가져온다 (돌고 있는 SSH 가 끊기지 않게).
 * 창이 막혔거나 가운데·Ctrl·Shift 클릭이면 보통 링크처럼 새 탭으로 연다. labeled 면 "터미널" 글자가 붙은 버튼이다.
 */
export function TerminalLink({
  kind,
  nodeKey,
  name,
  labeled = false,
}: {
  kind: NodeKind;
  nodeKey: string;
  name: string;
  labeled?: boolean;
}) {
  const url = terminalUrl(kind, nodeKey);

  function onClick(e: MouseEvent<HTMLAnchorElement>) {
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const w = window.open("", `runboard-terminal-${kind}-${nodeKey}`, "popup=yes,width=1000,height=640");
    if (!w) return; // 창이 막혔다. 링크가 새 탭으로 연다
    e.preventDefault();
    if (isBlank(w)) w.location.replace(new URL(url, window.location.href).href);
    w.focus();
  }

  return (
    <a
      href={url}
      target="_blank"
      rel="noopener"
      className={labeled ? "btn small with-icon" : "icon-btn"}
      aria-label={`${name} 터미널`}
      title={labeled ? undefined : "터미널"}
      onClick={onClick}
    >
      <TerminalIcon />
      {labeled && "터미널"}
    </a>
  );
}
