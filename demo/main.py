import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="CloudPilot Demo",
    version="1.0.0"
)

name = os.getenv("INSTANCE_NAME", "web-01")


# Static files
app.mount(
    "/static",
    StaticFiles(directory=BASE_DIR / "static"),
    name="static"
)


# Demo page
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(
        BASE_DIR / "templates" / "index.html"
    )


# Health check
@app.get("/health")
def health():
    return {
        "status": "ok",
        "instance": name
    }