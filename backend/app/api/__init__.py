from typing import Annotated

from fastapi import HTTPException, Query

Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]


def problem(status, code, message, field=None):
    error = {"code": code, "message": message}
    if field:
        error["field"] = field
    return HTTPException(status, error)


def not_found():
    return problem(404, "NOT_FOUND", "资源不存在")
