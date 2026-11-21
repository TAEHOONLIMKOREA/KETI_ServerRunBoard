"""보고 스키마(common/runboard_common/storage.py)의 한도에 맞춘다. 값 하나 때문에 보고 전체를 잃지 않게 한다.

- 문자열은 스키마 길이로 자른다: model·serial 128, state·level·sync_action·fstype 32, 이름 64, 오류 문구 200
- 마운트 위치·장치·디렉터리 경로가 256자를 넘는 항목은 뺀다 (자르면 다른 경로가 된다)
- 항목 하나가 검증에 걸리면 그 항목만 빼고 errors 에 (…, validation, ERROR) 를 남긴다
- 목록은 MAX_ITEMS, 배열의 장치 목록은 MAX_ARRAY_DEVICES 까지 자른다
- 컨테이너는 MAX_CONTAINERS 개, 컨테이너마다 마운트 MAX_CONTAINER_MOUNTS·포트 MAX_CONTAINER_PORTS·라벨
  MAX_CONTAINER_LABELS 개까지, 포트는 보고 전체에서 MAX_PORTS 개까지다. 컨테이너 목록의 JSON 이 CONTAINER_BUDGET
  을 넘으면 그 뒤 컨테이너는 마운트·라벨을 빼고, CONTAINER_HARD_BUDGET 을 넘으면 그 뒤 컨테이너를 뺀다 (보고 본문
  상한 2 MiB 안에 들게)
- 듣는 포트는 컨테이너 포트를 뺀 나머지 MAX_PORTS 안에서 보낸다 (컨테이너 포트가 먼저다)
한도 때문에 빼거나 자른 것은 errors 에 (node, limit, NOT_SUPPORTED) 로 남긴다. 노드 상태를 경고로 올리지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

from runboard_common.schemas import (
    MAX_CONTAINER_LABELS,
    MAX_CONTAINER_PORTS,
    MAX_CONTAINERS,
    MAX_PORTS,
    ListenPort,
    ReportError,
)
from runboard_common.storage import (
    MAX_ARRAY_DEVICES,
    MAX_CONTAINER_MOUNTS,
    MAX_ITEMS,
    ArrayReport,
    ContainerReport,
    DirUsage,
    DiskReport,
    DockerInfo,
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
_CONTAINER_CLIP = {
    "name": 128,
    "image": 256,
    "state": 16,
    "network_mode": 64,
    "compose_project": 128,
    "compose_service": 128,
    "restart_policy": 32,
}
_MOUNT_CLIP = {"type": 16, "name": 128}
_DOCKER_CLIP = {"version": 32, "api_version": 16}
_LISTEN_CLIP = {"address": 64, "user": 32, "command": 64}
LABEL_KEY_LEN = 128
LABEL_VALUE_LEN = 256
CONTAINER_BUDGET = 1024 * 1024
CONTAINER_HARD_BUDGET = 1280 * 1024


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


def _prepare_container(raw: Mapping[str, Any], errors: list[ReportError]) -> dict[str, Any]:
    item = dict(raw)
    name = item.get("name")
    for key, limit in _CONTAINER_CLIP.items():
        if key in item:
            item[key] = _clip(item[key], limit)
    labels = {
        k: _clip(v, LABEL_VALUE_LEN)
        for k, v in (item.get("labels") or {}).items()
        if isinstance(k, str) and 0 < len(k) <= LABEL_KEY_LEN
    }
    if len(labels) > MAX_CONTAINER_LABELS:
        errors.append(
            limit_error(
                f"container:{name} 의 라벨 {len(labels)}개 중 {MAX_CONTAINER_LABELS}개만 보낸다"
            )
        )
        labels = dict(list(labels.items())[:MAX_CONTAINER_LABELS])
    item["labels"] = labels
    mounts = []
    for mount in item.get("mounts") or []:
        mount = dict(mount)
        long = [k for k in ("source", "destination") if len(mount.get(k) or "") > MAX_PATH]
        if long:
            errors.append(
                limit_error(f"container:{name} 의 마운트 경로가 {MAX_PATH}자를 넘어 뺐다")
            )
            continue
        for key, limit in _MOUNT_CLIP.items():
            if key in mount:
                mount[key] = _clip(mount[key], limit)
        mounts.append(mount)
    if len(mounts) > MAX_CONTAINER_MOUNTS:
        errors.append(
            limit_error(
                f"container:{name} 의 마운트 {len(mounts)}개 중 {MAX_CONTAINER_MOUNTS}개만 보낸다"
            )
        )
        mounts = mounts[:MAX_CONTAINER_MOUNTS]
    item["mounts"] = mounts
    ports = list(item.get("ports") or [])
    if len(ports) > MAX_CONTAINER_PORTS:
        errors.append(
            limit_error(
                f"container:{name} 의 포트 {len(ports)}개 중 {MAX_CONTAINER_PORTS}개만 보낸다"
            )
        )
        ports = ports[:MAX_CONTAINER_PORTS]
    item["ports"] = ports
    return item


def _containers(
    items: Iterable[Mapping[str, Any]], errors: list[ReportError], ports_left: int
) -> list[ContainerReport]:
    """컨테이너를 하나씩 검증하고 수·포트·크기 한도에 맞춘다. ports_left 는 컨테이너에 쓸 수 있는 포트 수."""
    models: list[ContainerReport] = []
    for raw in items:
        item = _prepare_container(raw, errors)
        try:
            models.append(ContainerReport.model_validate(item))
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first.get("loc", ()))
            errors.append(
                ReportError(
                    scope=f"container:{raw.get('name')}"[:MESSAGE_LEN],
                    item="validation",
                    code="ERROR",
                    message=f"보고 형식에 맞지 않아 뺐다: {where} {first.get('msg', '')}"[
                        :MESSAGE_LEN
                    ],
                )
            )
    if len(models) > MAX_CONTAINERS:
        errors.append(limit_error(f"containers {len(models)}개 중 {MAX_CONTAINERS}개만 보낸다"))
        models = models[:MAX_CONTAINERS]
    out: list[ContainerReport] = []
    size = 0
    cut_ports = slimmed = 0
    for model in models:
        if len(model.ports) > ports_left:
            cut_ports += len(model.ports) - ports_left
            model = model.model_copy(update={"ports": model.ports[: max(0, ports_left)]})
        ports_left -= len(model.ports)
        length = len(model.model_dump_json())
        if size + length > CONTAINER_BUDGET:
            model = model.model_copy(update={"mounts": [], "labels": {}})
            length = len(model.model_dump_json())
            slimmed += 1
        if size + length > CONTAINER_HARD_BUDGET:
            errors.append(
                limit_error(f"containers 가 너무 커서 {len(models)}개 중 {len(out)}개만 보낸다")
            )
            break
        size += length
        out.append(model)
    if cut_ports:
        errors.append(limit_error(f"포트가 {MAX_PORTS}개를 넘어 {cut_ports}개를 뺐다"))
    if slimmed:
        errors.append(limit_error(f"containers 가 커서 {slimmed}개의 마운트·라벨을 뺐다"))
    return out


def _docker(raw: Mapping[str, Any], errors: list[ReportError]) -> DockerInfo | None:
    item = {k: _clip(v, _DOCKER_CLIP[k]) if k in _DOCKER_CLIP else v for k, v in raw.items()}
    try:
        return DockerInfo.model_validate(item)
    except ValidationError as exc:
        errors.append(
            ReportError(
                scope="node",
                item="validation",
                code="ERROR",
                message=f"Docker 정보가 보고 형식에 맞지 않아 뺐다: {exc.errors()[0].get('msg', '')}"[
                    :MESSAGE_LEN
                ],
            )
        )
        return None


def _listen(
    items: Iterable[Mapping[str, Any]], errors: list[ReportError], ports_left: int
) -> list[ListenPort]:
    out: list[ListenPort] = []
    bad = 0
    for raw in items:
        item = {k: _clip(v, _LISTEN_CLIP[k]) if k in _LISTEN_CLIP else v for k, v in raw.items()}
        try:
            out.append(ListenPort.model_validate(item))
        except ValidationError:
            bad += 1
    if bad:
        errors.append(
            ReportError(
                scope="node",
                item="validation",
                code="ERROR",
                message=f"듣는 포트 {bad}개가 보고 형식에 맞지 않아 뺐다",
            )
        )
    if len(out) > ports_left:
        errors.append(
            limit_error(f"포트가 {MAX_PORTS}개를 넘어 듣는 포트 {len(out) - ports_left}개를 뺐다")
        )
        out = out[: max(0, ports_left)]
    return out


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
    containers: Iterable[Mapping[str, Any]] | None = None,
    docker: Mapping[str, Any] | None = None,
    listen_ports: Iterable[Mapping[str, Any]] | None = None,
) -> StorageReport:
    """dict 로 모은 값을 항목별로 검증해 보고를 만든다. node 가 검증에 걸리면 ValidationError (보낼 수 없다).

    containers·docker·listen_ports 가 None 이면 보고에서도 None (수집하지 않음)이다.
    """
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
    extra: dict[str, Any] = {}
    ports_left = MAX_PORTS
    if containers is not None:
        extra["containers"] = _containers(containers, out_errors, ports_left)
        ports_left -= sum(len(c.ports) for c in extra["containers"])
    if docker is not None:
        extra["docker"] = _docker(docker, out_errors)
    if listen_ports is not None:
        extra["listen_ports"] = _listen(listen_ports, out_errors, ports_left)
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
        **extra,
    )
