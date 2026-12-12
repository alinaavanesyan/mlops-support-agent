from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from nimbusdesk.answers.client import ProviderError
from nimbusdesk.answers.contracts import AnswerRequest
from nimbusdesk.rag.api import authenticate
from nimbusdesk.rag.embeddings import InputTooLong
from nimbusdesk.rag.search import Principal, SearchRequest, search

router = APIRouter()


@router.post("/v1/answers")
async def answer(
    body: AnswerRequest, request: Request, principal: Annotated[Principal, Depends(authenticate)]
):
    if request.query_params:
        raise HTTPException(422, "query_parameters_not_supported")
    state = request.app.state

    def retrieve():
        return search(
            state.engine,
            state.embedder,
            state.config["retrieval"],
            principal,
            SearchRequest(query=body.query),
            state.tracer,
        )

    try:
        result = await state.answers.run(body.query, principal, retrieve)
        return {
            **result,
            "request_id": request.state.request_id,
            "config_version": state.config["version"],
            "config_sha256": state.config["sha256"],
        }
    except ProviderError as error:
        raise HTTPException(error.status, error.code) from None
    except InputTooLong:
        raise HTTPException(422, "query_exceeds_embedding_token_budget") from None
    except Exception:
        raise HTTPException(503, "answer_unavailable") from None
