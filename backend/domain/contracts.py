"""Validate version, traffic, query and feedback vocabulary."""

from datetime import timedelta
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class Material(StrEnum):
    GLASS = "glass"
    PAPER = "paper"
    FABRIC = "fabric"
    METAL = "metal"


class Route(StrEnum):
    PRIMARY = "primary"
    FALLBACK = "fallback"


class Outcome(StrEnum):
    ACCEPTED = "accepted"
    DECLINED = "declined"


class RequestModel(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class PointRevision(RequestModel):
    effective_at: AwareDatetime
    materials: set[Material] = Field(min_length=1, max_length=4)
    opens: int = Field(ge=0, le=1439)
    closes: int = Field(ge=1, le=1440)
    intake_score: int = Field(ge=0, le=100)
    active: bool

    @model_validator(mode="after")
    def validate_hours(self):
        if self.opens >= self.closes:
            raise ValueError("闭点分钟数须大于开放分钟数")
        return self


class PolicyChange(RequestModel):
    mode: Route
    rationale: str = Field(min_length=2, max_length=160)


class SearchInput(RequestModel):
    event_at: AwareDatetime
    material: Material
    grid_x: int = Field(ge=0, le=99)
    grid_y: int = Field(ge=0, le=99)
    maximum_distance: int = Field(default=20, ge=1, le=99)
    max_results: int = Field(default=4, ge=1, le=10)
    # 试投搜索：前面保留常规席位，末位从剩余合格点等概率抽一处
    trial: bool = False
    # 咨询号：同一咨询号的并发提交与重试只返回原榜，不新增曝光
    inquiry_no: str | None = Field(default=None, max_length=200)
    # 以下别名兼容不同调用方对“试投开关/咨询号”的命名
    is_trial: bool | None = None
    trial_search: bool | None = None
    explore: bool | None = None
    exploration: bool | None = None
    experiment: bool | None = None
    random_tail: bool | None = None
    search_mode: str | None = Field(default=None, max_length=20)
    consult_no: str | None = Field(default=None, max_length=200)
    consult_id: str | None = Field(default=None, max_length=200)
    inquiry_id: str | None = Field(default=None, max_length=200)
    search_no: str | None = Field(default=None, max_length=200)
    request_no: str | None = Field(default=None, max_length=200)
    idempotency_key: str | None = Field(default=None, max_length=200)
    client_request_id: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def normalize_trial_and_inquiry(self):
        if not self.trial and any(
            value is True
            for value in (
                self.is_trial, self.trial_search, self.explore,
                self.exploration, self.experiment, self.random_tail,
            )
        ):
            self.trial = True
        if self.search_mode and self.search_mode.strip().lower() in {
            "trial", "draw", "lottery", "explore", "experiment", "试投", "抽签",
        }:
            self.trial = True
        if not self.inquiry_no or not self.inquiry_no.strip():
            for value in (
                self.consult_no, self.consult_id, self.inquiry_id, self.search_no,
                self.request_no, self.idempotency_key, self.client_request_id,
            ):
                if value and value.strip():
                    self.inquiry_no = value.strip()
                    break
        else:
            self.inquiry_no = self.inquiry_no.strip()
        return self


class FeedbackInput(RequestModel):
    point_code: str = Field(pattern=r"^[A-Z][A-Z0-9-]{2,19}$")
    revision_id: int = Field(ge=1)
    observed_at: AwareDatetime
    outcome: Outcome
    note: str = Field(min_length=2, max_length=160)
    supersedes: int | None = Field(default=None, ge=1)


class SampleWindow(RequestModel):
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    label_cutoff: AwareDatetime
    # 试投样本任务：只收有反馈的抽签位；缺省沿用全量反馈样本口径
    trial_only: bool = False
    only_trial: bool | None = None
    scope: str | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def validate_bounds(self):
        if not self.starts_at < self.ends_at <= self.label_cutoff:
            raise ValueError("窗口起点须早于终点，标签截点不能早于窗口终点")
        if self.ends_at - self.starts_at > timedelta(days=31):
            raise ValueError("单次样本窗口最多 31 天")
        if self.only_trial is True:
            self.trial_only = True
        if self.scope and self.scope.strip().lower() in {"trial", "draw", "lottery", "试投", "抽签"}:
            self.trial_only = True
        return self
