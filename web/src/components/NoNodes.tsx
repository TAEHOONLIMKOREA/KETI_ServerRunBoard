import { useMe } from "../api";

/**
 * 대시보드에 노드가 하나도 없을 때의 문구. 이용자는 자기 그룹과 '전체' 그룹의 서버만 보므로, 서버 권한이 없어서일 수 있다.
 * 관리자는 모든 노드를 보므로 정말로 보고한 노드가 없다.
 */
export function NoNodes() {
  const { data: me } = useMe();
  if (me?.role === "admin") return <>노드가 없습니다.</>;
  return <>볼 수 있는 서버가 없습니다. 관리자에게 서버 권한을 요청합니다.</>;
}
