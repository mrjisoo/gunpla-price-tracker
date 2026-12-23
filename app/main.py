"""ASGI entry point shared by both deployments."""
import os

from dotenv import load_dotenv

from .db import HOST, PORT, ROOT

load_dotenv(ROOT / ".env", interpolate=False)
role = os.getenv("GUNPLA_ROLE", "collector").strip().lower()
if role == "cloud":
    from .cloud import create_cloud
    app = create_cloud()
elif role == "collector":
    from .collector import app
else:
    raise RuntimeError("GUNPLA_ROLE 必须为 cloud 或 collector")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=HOST, port=PORT)
