"""Serve searches and expose their immutable exposure records."""

from fastapi import APIRouter, Depends, Request

from core.access import allow
from core.db import transaction
from core.errors import DomainError
from domain.contracts import SearchInput
from domain.serving import get_search_payload, search

router = APIRouter(prefix="/searches", tags=["Live search"])

INQUIRY_HEADERS = (
    "idempotency-key", "x-idempotency-key", "x-inquiry-no",
    "x-inquiry-number", "x-consult-no", "x-request-no",
)
TRIAL_HEADER_VALUES = {"1", "true", "yes", "on", "trial", "draw", "explore", "试投", "抽签"}


def apply_header_aliases(data: SearchInput, request: Request) -> None:
    """请求体未带咨询号/试投开关时，兼容常见幂等头与试投头。"""
    if not data.inquiry_no:
        for header in INQUIRY_HEADERS:
            value = request.headers.get(header)
            if value and value.strip():
                data.inquiry_no = value.strip()
                break
    trial_header = request.headers.get("x-trial") or request.headers.get("x-search-mode")
    if trial_header and trial_header.strip().lower() in TRIAL_HEADER_VALUES:
        data.trial = True


def create_search(data: SearchInput, request: Request, user) -> dict:
    apply_header_aliases(data, request)
    with transaction() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        return search(conn, data, user["id"])


@router.post("", status_code=201)
def find(data: SearchInput, request: Request, user=Depends(allow("operator", "admin"))):
    return create_search(data, request, user)


@router.post("/trial", status_code=201)
@router.post("/trial-search", status_code=201)
def find_trial(data: SearchInput, request: Request, user=Depends(allow("operator", "admin"))):
    data.trial = True
    return create_search(data, request, user)


@router.get("/{search_id}")
def exposure_log(search_id: int, _user=Depends(allow())):
    with transaction() as conn:
        payload = get_search_payload(conn, search_id)
    if payload is None:
        raise DomainError(404, "未找到曝光批次")
    return payload
