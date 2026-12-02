from fastapi import FastAPI

from app.api.planning import router as planningRouter
from app.core.logger import configure_logging
from app.core.middleware import PlanningRequestMiddleware, internal_server_error

configure_logging()

app = FastAPI(title="WayWise API")
app.add_middleware(PlanningRequestMiddleware)
app.add_exception_handler(Exception, internal_server_error)

app.include_router(planningRouter)


@app.get("/health")
def health():
    return {"status": "ok"}
