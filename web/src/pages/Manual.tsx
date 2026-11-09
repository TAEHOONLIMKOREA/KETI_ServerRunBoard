import { Marked, Renderer } from "marked";
import { type MouseEvent, useMemo } from "react";
import readme from "../../../README.md?raw";
import { useAgentToken, useMe } from "../api";

/**
 * 메뉴얼: 레포 루트의 README.md 를 빌드 때 그대로 넣어 HTML 로 보인다. README 를 고치면 웹을 다시 빌드해야 화면에 반영된다.
 *
 * - 화면에는 URL 을 적지 않는다. README 의 `<!-- manual:hide -->` 부터 `<!-- /manual:hide -->` 까지(서버 주소 표,
 *   개발 문서 안내)는 빼고, 레포 안의 .md 로 가는 링크(`README_DEV.md` 등)는 링크 없이 글자만 남긴다.
 * - README 의 그림 `docs/img/<파일>` 은 Vite 가 자산으로 묶으므로(아래 glob) 주소를 그 자산 주소로 바꾼다.
 * - 코드 블록마다 오른쪽 위에 `복사` 버튼을 단다 (에이전트 설치 명령 등).
 * - 관리자에게는 코드 블록의 `<등록 토큰>` 을 서버에서 받은 진짜 토큰으로 바꿔 보인다 (복사에도 들어간다).
 *   README 와 빌드한 파일은 누구나 받을 수 있으므로 토큰은 화면에서만 채운다.
 * - README 는 레포에 든 글이라(사용자 입력이 아니다) 변환한 HTML 을 그대로 넣는다.
 */
const HIDDEN = /<!-- manual:hide -->[\s\S]*?<!-- \/manual:hide -->\n?/g;
const REPO_DOC = /^(?![a-z]+:)[^#?]+\.md(#.*)?$/i;
const IMAGES = import.meta.glob("../../../docs/img/*", { eager: true, query: "?url", import: "default" }) as Record<
  string,
  string
>;

function imageUrl(href: string): string {
  return IMAGES[`../../../${href}`] ?? href;
}

const md = new Marked({
  walkTokens(token) {
    if (token.type === "image") token.href = imageUrl(token.href);
  },
  renderer: {
    link(token) {
      return REPO_DOC.test(token.href) ? this.parser.parseInline(token.tokens) : false;
    },
    code(token) {
      const pre = Renderer.prototype.code.call(this, token);
      return `<div class="code-block"><button type="button" class="btn small copy">복사</button>${pre}</div>`;
    },
  },
});
const HTML = md.parse(readme.replace(HIDDEN, ""), { async: false });

// README 의 <등록 토큰> 이 코드 블록 HTML 에 들어간 꼴 (marked 가 < > 를 이스케이프한다)
const TOKEN_SLOT = "&lt;등록 토큰&gt;";
const CODE_BLOCK = /<pre><code[^>]*>[\s\S]*?<\/code><\/pre>/g;

function escapeHtml(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

/** 코드 블록 안의 <등록 토큰> 만 token 으로 바꾼다. */
function withAgentToken(html: string, token: string): string {
  const safe = escapeHtml(token);
  return html.replace(CODE_BLOCK, (block) => block.split(TOKEN_SLOT).join(safe));
}

/** 클립보드에 쓴다. 사이트가 HTTP 라 navigator.clipboard 가 없을 때가 많아 숨긴 textarea 를 선택해 복사한다. */
async function copyText(text: string): Promise<boolean> {
  if (window.isSecureContext && navigator.clipboard) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // 권한이 없으면 아래 방법으로 한다
    }
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  try {
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    area.remove();
  }
}

export default function Manual() {
  const { data: me } = useMe();
  const { data: agent } = useAgentToken(me?.role === "admin");
  // 조회를 꺼도 앞서 받아 둔 토큰은 남는다 (다른 탭에서 계정이 바뀐 경우). 지금 계정이 관리자일 때만 쓴다
  const token = me?.role === "admin" ? (agent?.token ?? null) : null;
  const html = useMemo(() => (token ? withAgentToken(HTML, token) : HTML), [token]);

  // 버튼은 README 를 바꾼 HTML 안에 있으므로 글 전체에서 클릭을 받는다. 끝 줄바꿈은 빼서 붙여넣자마자 실행되지 않게 한다
  async function onClick(e: MouseEvent<HTMLElement>) {
    const button = (e.target as HTMLElement).closest<HTMLButtonElement>("button.copy");
    const code = button?.parentElement?.querySelector("pre code");
    if (!button || !code) return;
    const ok = await copyText((code.textContent ?? "").trimEnd());
    button.textContent = ok ? "복사됨" : "복사 실패";
    window.setTimeout(() => (button.textContent = "복사"), 1500);
  }

  return <article className="manual" onClick={onClick} dangerouslySetInnerHTML={{ __html: html }} />;
}
