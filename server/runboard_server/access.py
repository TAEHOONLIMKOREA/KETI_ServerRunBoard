"""서버별 권한: 그룹(groups)·구성원(group_members)·그룹의 서버(group_nodes)의 메모리 사본과 요청 하나의 범위.

계정이 볼 수 있는 노드와 수준(view 보기, use 사용 = 보기 + 터미널)은 이렇게 정한다.

- 관리자는 모든 노드를 use 로 본다.
- 이용자는 구성원인 그룹과 '전체' 그룹(builtin. 승인된 계정 모두가 구성원이다)에 배정된 노드만 본다. 여러 그룹에
  걸치면 높은 수준을 쓴다.
- 어느 그룹에도 없는 노드(미배정)는 관리자만 본다. 처음 보고한 노드는 미배정이다.
- 대기자는 아무것도 보지 않는다 (조회 API 가 먼저 막는다).

DB 가 원본이다. 서버가 시작할 때와 관리 API 가 고칠 때마다 전부 다시 읽어 set_groups 로 바꾼다 (등록 정보와 같은
방식). 조회는 1초마다 오므로 요청마다 DB 를 읽지 않는다. 사본은 통째로 바꾸는 스냅숏이라 읽을 때 락이 없다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from pydantic import BaseModel, Field

from runboard_server.views import NodeGroup

Kind = Literal["gpu", "storage"]
Level = Literal["view", "use"]

BUILTIN_NAME = "전체"
BUILTIN_NOTE = "승인된 계정 모두가 구성원이다. 모두에게 보일 서버를 넣는다"
_RANK = {"view": 1, "use": 2}


class GroupNode(BaseModel):
    """그룹에 배정한 노드 하나."""

    kind: Kind
    key: str = Field(min_length=1, max_length=64, description="노드 식별자")
    level: Level = Field(default="use", description="view 보기, use 사용 (보기 + 터미널)")


class GroupEntry(BaseModel):
    """그룹 하나 (GET /api/v1/admin/groups). 노드는 (종류, 식별자) 순."""

    id: int
    name: str
    note: str | None = None
    builtin: bool = Field(default=False, description="'전체' 그룹. 승인된 계정 모두가 구성원이다")
    created_ts: float
    member_ids: list[int] = Field(
        default_factory=list,
        description="구성원 계정 id. '전체' 그룹은 비어 있다 (승인된 계정 모두)",
    )
    nodes: list[GroupNode] = Field(default_factory=list)


def _raise(levels: dict[tuple[str, str], str], node: tuple[str, str], level: str) -> None:
    """levels[node] 를 level 로 올린다 (낮추지 않는다)."""
    if _RANK[level] > _RANK.get(levels.get(node, ""), 0):
        levels[node] = level


@dataclass(frozen=True)
class Scope:
    """요청 하나가 볼 수 있는 노드와 수준. admin 이면 모든 노드가 use 다 (아직 보고하지 않은 식별자도)."""

    admin: bool = False
    levels: Mapping[tuple[str, str], str] = field(default_factory=dict)

    def level(self, kind: str, key: str) -> Level | None:
        if self.admin:
            return "use"
        return self.levels.get((kind, key))  # type: ignore[return-value]

    def sees(self, kind: str, key: str) -> bool:
        return self.level(kind, key) is not None

    def uses(self, kind: str, key: str) -> bool:
        return self.level(kind, key) == "use"


EVERYTHING = Scope(admin=True)
NOTHING = Scope()


@dataclass(frozen=True)
class _Snapshot:
    groups: tuple[GroupEntry, ...] = ()
    common: Mapping[tuple[str, str], str] = field(default_factory=dict)  # '전체' 그룹의 노드
    by_account: Mapping[int, Mapping[tuple[str, str], str]] = field(default_factory=dict)
    by_node: Mapping[tuple[str, str], tuple[NodeGroup, ...]] = field(default_factory=dict)


def group_order(group: GroupEntry) -> tuple:
    """화면 순서: '전체' 그룹이 먼저, 그다음 이름 순 (대소문자 무시)."""
    return (not group.builtin, group.name.lower(), group.id)


class AccessControl:
    """그룹의 메모리 사본 (app.state.access). set_groups 가 통째로 바꾼다."""

    def __init__(self, groups: Iterable[GroupEntry] = ()) -> None:
        self._snap = _Snapshot()
        self.set_groups(groups)

    def set_groups(self, groups: Iterable[GroupEntry]) -> None:
        ordered = tuple(sorted(groups, key=group_order))
        common: dict[tuple[str, str], str] = {}
        by_account: dict[int, dict[tuple[str, str], str]] = {}
        by_node: dict[tuple[str, str], list[NodeGroup]] = {}
        for group in ordered:
            for n in group.nodes:
                by_node.setdefault((n.kind, n.key), []).append(
                    NodeGroup(id=group.id, name=group.name, level=n.level)
                )
            targets = (
                [common]
                if group.builtin
                else [by_account.setdefault(a, {}) for a in group.member_ids]
            )
            for levels in targets:
                for n in group.nodes:
                    _raise(levels, (n.kind, n.key), n.level)
        self._snap = _Snapshot(
            groups=ordered,
            common=MappingProxyType(common),
            by_account=MappingProxyType(
                {a: MappingProxyType(levels) for a, levels in by_account.items()}
            ),
            by_node=MappingProxyType({k: tuple(v) for k, v in by_node.items()}),
        )

    @property
    def groups(self) -> tuple[GroupEntry, ...]:
        return self._snap.groups

    def group(self, group_id: int) -> GroupEntry | None:
        return next((g for g in self._snap.groups if g.id == group_id), None)

    def scope(self, account) -> Scope:
        """계정(accounts.Account) 하나의 범위. 역할은 계정 스냅숏의 것이다 (조회 캐시 5초)."""
        if account.role == "admin":
            return EVERYTHING
        if account.role != "user":
            return NOTHING
        snap = self._snap
        mine = snap.by_account.get(account.id)
        if not mine:
            return Scope(levels=snap.common)
        levels = dict(snap.common)
        for node, level in mine.items():
            _raise(levels, node, level)
        return Scope(levels=MappingProxyType(levels))

    def groups_of(self, account_id: int) -> list[GroupEntry]:
        """그 계정이 구성원인 그룹 ('전체' 는 빼고), 화면 순서."""
        return [g for g in self._snap.groups if not g.builtin and account_id in g.member_ids]

    def node_groups(self, kind: str, key: str) -> list[NodeGroup]:
        """그 노드를 배정한 그룹과 수준, 화면 순서. 비면 미배정이다."""
        return list(self._snap.by_node.get((kind, key), ()))

    def unassigned(self, nodes: Iterable[tuple[str, str]]) -> int:
        """nodes(종류, 식별자) 중 어느 그룹에도 없는 노드 수."""
        by_node = self._snap.by_node
        return sum(1 for node in nodes if node not in by_node)
