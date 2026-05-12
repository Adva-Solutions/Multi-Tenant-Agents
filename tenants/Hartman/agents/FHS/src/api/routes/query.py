"""RAG query endpoint."""

from fastapi import APIRouter

from src.common.models import QueryRequest, QueryResponse
from src.retrieval.response_generator import generate_response

router = APIRouter()


@router.post("/query", response_model=QueryResponse)
async def query(req: QueryRequest) -> QueryResponse:
    """Answer a question using the FHS podcast knowledge base."""
    return await generate_response(question=req.message, conversation_history=req.conversation_history)
