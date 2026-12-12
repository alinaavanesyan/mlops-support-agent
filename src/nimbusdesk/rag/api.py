from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from opentelemetry import propagate
from pydantic import ValidationError

from nimbusdesk.rag.embeddings import InputTooLong
from nimbusdesk.rag.search import Principal, SearchRequest, search

router = APIRouter()
bearer = HTTPBearer(auto_error=False)


def authenticate(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Principal:
    if not credentials:
        raise HTTPException(401, "authentication_required", headers={"WWW-Authenticate": "Bearer"})
    try:
        with httpx.Client(
            timeout=request.app.state.config["http"]["timeout_seconds"],
            follow_redirects=False,
            trust_env=False,
        ) as client:
            headers = {"Authorization": f"Bearer {credentials.credentials}"}
            propagate.inject(headers)
            response = client.get(
                f"{request.app.state.settings.domain_url}/v1/me",
                headers=headers,
            )
        if response.status_code == 401:
            raise HTTPException(
                401, "authentication_required", headers={"WWW-Authenticate": "Bearer"}
            )
        response.raise_for_status()
        return Principal.model_validate(response.json())
    except (httpx.HTTPError, ValidationError, ValueError):
        raise HTTPException(503, "identity_service_unavailable") from None


@router.post("/v1/knowledge/search")
def search_knowledge(
    body: SearchRequest,
    request: Request,
    principal: Annotated[Principal, Depends(authenticate)],
):
    if request.query_params:
        raise HTTPException(422, "query_parameters_not_supported")
    try:
        return search(
            request.app.state.engine,
            request.app.state.embedder,
            request.app.state.config["retrieval"],
            principal,
            body,
            request.app.state.tracer,
        )
    except InputTooLong:
        raise HTTPException(422, "query_exceeds_embedding_token_budget") from None
    except Exception:
        # Storage/model exceptions can include vectors, SQL parameters and source text.
        raise HTTPException(503, "knowledge_search_unavailable") from None
