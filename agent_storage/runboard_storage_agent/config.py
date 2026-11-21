"""스토리지 에이전트 설정. 우선순위: 기본값 < TOML 파일 < 환경변수 < CLI 인자.

- interval:           수집·보고 주기(초). 보고의 report_interval_s 로도 적는다. zpool 도 이 주기로 읽는다
- smart_interval:     SMART(smartctl) 를 디스크마다 한 번씩 도는 주기(초). 기본 1800 은 smartd 와 같다
                      (더 자주 읽으면 쉬는 디스크가 잠들지 못한다)
- dir_usage_paths:    du 로 사용량을 잴 디렉터리. glob 을 쓸 수 있다. 비우면 재지 않는다
- dir_usage_interval: du 한 바퀴가 끝난 뒤 다음 바퀴까지의 간격(초)
- exclude_mounts:     보고하지 않을 마운트 위치 (fnmatch glob)
- containers:         Docker 컨테이너 현황을 읽는다 (기본 켬). 소켓이 없으면 조용히 건너뛴다
- docker_socket:      Docker 소켓 경로
- containers_interval: 컨테이너 목록·상세를 읽는 주기(초)
- docker_df_interval: Docker 디스크 사용량(이미지·볼륨·빌드 캐시)을 잰 뒤 다음까지의 간격(초)
- ports:              호스트가 듣는 포트를 읽는다 (기본 켬. 서버별 포트 현황)
- ports_interval:     듣는 포트를 읽는 주기(초)
node_name 기본값은 짧은 호스트명(첫 점 앞)이다. node_id 는 재부팅·호스트명 변경 뒤에도 같은 노드로 인식되게 하는
고정 식별자다. 설치 스크립트가 UUID 를 써 준다.
"""

from __future__ import annotations

import math
import os
import re
import socket
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

DEFAULT_CONFIG_PATH = Path("/etc/runboard/storage-agent.toml")

ENV_KEYS: dict[str, str] = {
    "RUNBOARD_SERVER": "server_url",
    "RUNBOARD_TOKEN": "token",
    "RUNBOARD_NODE_NAME": "node_name",
    "RUNBOARD_NODE_ID": "node_id",
    "RUNBOARD_INTERVAL": "interval",
}

COLLECTORS = ("system", "fake")
# 0 보다 큰 유한한 초
_INTERVALS = (
    "interval",
    "timeout",
    "smart_interval",
    "dir_usage_interval",
    "containers_interval",
    "docker_df_interval",
    "ports_interval",
)

# 보고 스키마(StorageNodeInfo)와 같은 규칙. 시작할 때 걸러야 보고마다 검증 오류가 나지 않는다
_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_NODE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def short_hostname() -> str:
    return socket.gethostname().split(".")[0] or "localhost"


@dataclass(frozen=True)
class FakeOptions:
    degraded: bool = False


@dataclass(frozen=True)
class AgentConfig:
    server_url: str | None = None
    token: str | None = None
    node_name: str = field(default_factory=short_hostname)
    node_id: str | None = None
    interval: float = 10.0
    timeout: float = 5.0
    collector: str = "system"
    smart: bool = True
    smart_interval: float = 1800.0
    dir_usage_paths: tuple[str, ...] = ()
    dir_usage_interval: float = 21600.0
    exclude_mounts: tuple[str, ...] = ()
    containers: bool = True
    docker_socket: str = "/var/run/docker.sock"
    containers_interval: float = 30.0
    docker_df_interval: float = 3600.0
    ports: bool = True
    ports_interval: float = 30.0
    fake: FakeOptions = field(default_factory=FakeOptions)

    def validate(self) -> None:
        for name in _INTERVALS:
            value = getattr(self, name)
            # nan 은 비교가 모두 거짓이라 기다림 없이 돌고, inf 는 Event.wait 에서 OverflowError 다.
            # 유한해도 TIMEOUT_MAX(Linux 에서 약 292년)를 넘으면 Event.wait·socket 시간 제한에서 같은 오류다
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} 은 0 보다 큰 유한한 수여야 한다: {value}")
            if value > threading.TIMEOUT_MAX:
                raise ValueError(f"{name} 이 너무 크다: {value}")
        if self.collector not in COLLECTORS:
            raise ValueError(f"collector 는 {COLLECTORS} 중 하나: {self.collector}")
        if not _NAME_RE.match(self.node_name):
            raise ValueError(f"node_name 은 영문·숫자·._- 로 64자까지: {self.node_name}")
        if self.node_id is not None and not _NODE_ID_RE.match(self.node_id):
            raise ValueError(f"node_id 는 영문·숫자·._:- 로 64자까지: {self.node_id}")
        for path in self.dir_usage_paths:
            if not path.startswith("/"):
                raise ValueError(f"dir_usage_paths 는 절대 경로여야 한다: {path}")
        if not self.docker_socket.startswith("/"):
            raise ValueError(f"docker_socket 은 절대 경로여야 한다: {self.docker_socket}")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AgentConfig:
        fake_raw = data.get("fake")
        if fake_raw is None:
            fake_raw = {}
        elif not isinstance(fake_raw, Mapping):
            raise ValueError(f"fake 는 [fake] 표여야 한다: {fake_raw!r}")
        fake = FakeOptions(degraded=_as_bool(fake_raw.get("degraded", FakeOptions.degraded)))
        kwargs: dict[str, Any] = {"fake": fake}
        for key in ("server_url", "token", "node_name", "node_id", "collector", "docker_socket"):
            if data.get(key) is not None:
                kwargs[key] = str(data[key])
        for key in _INTERVALS:
            if data.get(key) is not None:
                kwargs[key] = _as_float(key, data[key])
        for key in ("smart", "containers", "ports"):
            if data.get(key) is not None:
                kwargs[key] = _as_bool(data[key])
        for key in ("dir_usage_paths", "exclude_mounts"):
            if data.get(key) is not None:
                kwargs[key] = _as_str_tuple(key, data[key])
        cfg = cls(**kwargs)
        cfg.validate()
        return cfg


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _as_float(key: str, value: Any) -> float:
    """숫자 또는 숫자 문자열(환경변수). 참·거짓은 받지 않는다 (float(True) 는 1.0 이다)."""
    if not isinstance(value, bool):
        try:
            return float(value)
        except (TypeError, ValueError, OverflowError):
            pass
    raise ValueError(f"{key} 는 숫자여야 한다: {value!r}")


def _as_str_tuple(key: str, value: Any) -> tuple[str, ...]:
    """문자열 목록. 문자열 하나만 주면 그것 하나짜리 목록으로 본다."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{key} 는 문자열 목록이어야 한다: {value!r}")
    return tuple(value)


def _deep_merge(base: dict[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in extra.items():
        if value is None:
            continue
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = _deep_merge(dict(out[key]), value)
        else:
            out[key] = value
    return out


def load_config(
    path: Path | None = None,
    env: Mapping[str, str] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> AgentConfig:
    """설정을 합쳐 AgentConfig 를 만든다.

    path 가 None 이면 기본 경로가 존재할 때만 읽는다. 명시된 경로가 없으면 오류다.
    환경변수의 빈 값은 없는 것으로 본다. overrides 는 CLI 인자이고 None 값은 "지정 안 함" 이다.
    """
    env = os.environ if env is None else env
    merged: dict[str, Any] = {}

    if path is None:
        if DEFAULT_CONFIG_PATH.exists():
            path = DEFAULT_CONFIG_PATH
    elif not path.exists():
        raise FileNotFoundError(f"설정 파일이 없다: {path}")
    if path is not None:
        merged = _deep_merge(merged, tomllib.loads(path.read_text(encoding="utf-8")))

    env_values = {ENV_KEYS[k]: v for k, v in env.items() if k in ENV_KEYS and v != ""}
    merged = _deep_merge(merged, env_values)

    if overrides:
        merged = _deep_merge(merged, overrides)

    return AgentConfig.from_dict(merged)
