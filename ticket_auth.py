import os
import re
from secrets import compare_digest
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, StringConstraints, TypeAdapter, ValidationError


TicketId = Annotated[str, StringConstraints(pattern=r"^T-[0-9]{4}$")]
EmployeeId = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
TOKEN_PATTERN = r"^[a-zA-Z0-9_-]{32,128}$"
TicketToken = Annotated[str, StringConstraints(pattern=TOKEN_PATTERN)]


class TicketOperator(BaseModel):
    employee_id: EmployeeId
    read: frozenset[TicketId] = frozenset()
    close: frozenset[TicketId] = frozenset()

    def can_read(self, ticket_id: str) -> bool:
        return ticket_id in self.read or ticket_id in self.close


class TicketGrant(BaseModel):
    token: TicketToken
    read: frozenset[TicketId] = frozenset()
    close: frozenset[TicketId] = frozenset()


grants_adapter = TypeAdapter(dict[EmployeeId, TicketGrant])
bearer = HTTPBearer(auto_error=False)


def authentication_required() -> HTTPException:
    return HTTPException(401, "请输入有效的工单访问令牌", headers={"WWW-Authenticate": "Bearer"})


def authenticate_ticket_operator(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> TicketOperator | None:
    if credentials is None:
        return None
    token = credentials.credentials
    if not re.fullmatch(TOKEN_PATTERN, token):
        raise authentication_required()

    try:
        grants = grants_adapter.validate_json(os.getenv("BANK_COPILOT_TICKET_GRANTS", "{}"))
    except ValidationError:
        raise HTTPException(503, "工单访问配置不可用") from None
    if len({grant.token for grant in grants.values()}) != len(grants):
        raise HTTPException(503, "工单访问配置不可用")

    operator = None
    for employee_id, grant in grants.items():
        if compare_digest(token, grant.token):
            operator = TicketOperator(employee_id=employee_id, read=grant.read, close=grant.close)
    if operator is None:
        raise authentication_required()
    return operator


OptionalTicketOperator = Annotated[TicketOperator | None, Depends(authenticate_ticket_operator)]


def require_ticket_operator(operator: OptionalTicketOperator) -> TicketOperator:
    if operator is None:
        raise authentication_required()
    return operator


RequiredTicketOperator = Annotated[TicketOperator, Depends(require_ticket_operator)]
