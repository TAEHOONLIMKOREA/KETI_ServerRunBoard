"""보고 스키마(common/runboard_common/storage.py)의 한도에 맞춘다. 값 하나 때문에 보고 전체를 잃지 않게 한다.

- 문자열은 스키마 길이로 자른다: model·serial 128, state·level·sync_action·fstype 32, 이름 64, 오류 문구 200
- 마운트 위치·장치·디렉터리 경로가 256자를 넘는 항목은 뺀다 (자르면 다른 경로가 된다)
- 항목 하나가 검증에 걸리면 그 항목만 빼고 errors 에 (…, validation, ERROR) 를 남긴다
- 목록은 MAX_ITEMS, 배열의 장치 목록은 MAX_ARRAY_DEVICES 까지 자른다
한도 때문에 빼거나 자른 것은 errors 에 (node, limit, NOT_SUPPORTED) 로 남긴다. 노드 상태를 경고로 올리지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

from runboard_common.schemas import ReportError
from runboard_common.storage import (
    MAX_ARRAY_DEVICES,
    MAX_ITEMS,
    ArrayReport,
    DirUsage,
    DiskReport,
    NetReport,
    StorageNodeInfo,
    StorageReport,
    VolumeReport,
)

MAX_PATH = 256
MESSAGE_LEN = 200
NAME_LEN = 64

_MODELS: dict[str, type[BaseModel]] = {
    "volumes": VolumeReport,
    "disks": DiskReport,
    "arrays": ArrayReport,
    "nets": NetReport,
    "dirs": DirUsage,
}
_CLIP: dict[str, dict[str, int]] = {
    "volumes": {"fstype": 32},
    "disks": {"name": NAME_LEN, "model": 128, "serial": 128},
    "arrays": {"name": NAME_LEN, "level": 32, "state": 32, "sync_action": 32},
    "nets": {"name": NAME_LEN},
    "dirs": {"error": MESSAGE_LEN},
}
_PATHS = {"volumes": ("mount", "device"), "dirs": ("path",)}
_SCOPES = {
    "volumes": ("volume", "mount"),
    "disks": ("disk", "name"),
    "arrays": ("array", "name"),
    "nets": ("net", "name"),
}
_NODE_CLIP = {"os": 128, "kernel": 128, "ip": 64, "boot_id": 64, "agent_version": 32}


def limit_error(message: str) -> ReportError:
    return ReportError(
        scope="node", item="limit", code="NOT_SUPPORTED", message=message[:MESSAGE_LEN]
    )


def _clip(value: Any, limit: int) -> Any:
    return value[:limit] if isinstance(value, str) else value


def _scope(kind: str, item: Mapping[str, Any]) -> str:
    prefix, key = _SCOPES.get(kind, ("", ""))
    name = item.get(key) if key else None
    return f"{prefix}:{name}" if name else "node"


def _prepare(kind: str, raw: Mapping[str, Any], errors: list[ReportError]) -> dict[str, Any] | None:
    item = dict(raw)
    for key, limit in _CLIP[kind].items():
        if key in item:
            item[key] = _clip(item[key], limit)
    for key in _PATHS.get(kind, ()):
        value = item.get(key)
        if isinstance(value, str) and len(value) > MAX_PATH:
            errors.append(limit_error(f"{key} 가 {MAX_PATH}자를 넘어 뺐다: {value[:120]}…"))
            return None
    if kind == "arrays":
        for key in ("devices", "failed_devices"):
            names = [_clip(n, NAME_LEN) for n in item.get(key) or []]
            if len(names) > MAX_ARRAY_DEVICES:
                errors.append(
                    limit_error(
                        f"array:{item.get('name')} 의 {key} {len(names)}개 중 "
                        f"{MAX_ARRAY_DEVICES}개만 보낸다"
                    )
                )
                names = names[:MAX_ARRAY_DEVICES]
            item[key] = names
    return item


def _validate(kind: str, raw: Mapping[str, Any], errors: list[ReportError]) -> BaseModel | None:
    item = _prepare(kind, raw, errors)
    if item is None:
        return None
    try:
        return _MODELS[kind].model_validate(item)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        errors.append(
            ReportError(
                scope=_scope(kind, raw),
                item="validation",
                code="ERROR",
                message=f"보고 형식에 맞지 않아 뺐다: {where} {first.get('msg', '')}"[:MESSAGE_LEN],
            )
        )
        return None


def _clip_error(error: ReportError) -> ReportError:
    if error.message is None or len(error.message) <= MESSAGE_LEN:
        return error
    return error.model_copy(update={"message": error.message[:MESSAGE_LEN]})


def build_report(
    node: Mapping[str, Any],
    *,
    volumes: Iterable[Mapping[str, Any]] = (),
    disks: Iterable[Mapping[str, Any]] = (),
    arrays: Iterable[Mapping[str, Any]] = (),
    nets: Iterable[Mapping[str, Any]] = (),
    dirs: Iterable[Mapping[str, Any]] = (),
    errors: Iterable[ReportError] = (),
) -> StorageReport:
    """dict 로 모은 값을 항목별로 검증해 보고를 만든다. node 가 검증에 걸리면 ValidationError (보낼 수 없다)."""
    out_errors = list(errors)
    lists: dict[str, list[Any]] = {}
    for kind, items in (
        ("volumes", volumes),
        ("disks", disks),
        ("arrays", arrays),
        ("nets", nets),
        ("dirs", dirs),
    ):
        models = [m for m in (_validate(kind, raw, out_errors) for raw in items) if m is not None]
        cap = MAX_ITEMS[kind]
        if len(models) > cap:
            out_errors.append(limit_error(f"{kind} {len(models)}개 중 {cap}개만 보낸다"))
            models = models[:cap]
        lists[kind] = models
    cap = MAX_ITEMS["errors"]
    if len(out_errors) > cap:
        total = len(out_errors)
        out_errors = [
            *out_errors[: cap - 1],
            limit_error(f"errors {total}개 중 {cap - 1}개만 보낸다"),
        ]
    node_values = {k: _clip(v, _NODE_CLIP[k]) if k in _NODE_CLIP else v for k, v in node.items()}
    return StorageReport(
        node=StorageNodeInfo.model_validate(node_values),
        errors=[_clip_error(e) for e in out_errors],
        **lists,
    )
