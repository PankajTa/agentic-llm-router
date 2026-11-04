from agentic_llm_router.api import create_app


def main() -> None:
    import uvicorn

    uvicorn.run(
        "agentic_llm_router.api:app",
        host="0.0.0.0",
        port=8000,
        factory=False,
    )


__all__ = ["create_app", "main"]
