from fastapi import FastAPI

from app.api import router

app = FastAPI(
    title="Schema Registry Service",
    description=(
        "Versioned event schemas with backward/forward/full compatibility "
        "checks, payload validation and an audit trail."
    ),
    version="0.1.0",
)
app.include_router(router)
