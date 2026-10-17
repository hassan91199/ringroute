"""RingRoute FastAPI skeleton.

This is an early, platform-agnostic scaffold. It does not assume Retell, Vapi,
or any specific CRM — it only proves the service boots and can receive a
generic voice-platform webhook. Real qualification/booking logic, CRM sync,
and SMS follow-up are not implemented yet.
"""

import logging

from fastapi import FastAPI, Request

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ringroute")

app = FastAPI(title="RingRoute")


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.post("/webhook/voice-event")
async def voice_event(request: Request) -> dict:
    """Generic placeholder webhook for a voice-platform event.

    This is intentionally not wired to any specific provider (Retell, Vapi,
    etc.) — it just accepts whatever JSON payload is sent, logs it, and
    echoes it back so the endpoint shape can be exercised end to end before a
    platform is chosen.
    """
    payload = await request.json()
    logger.info("Received voice event: %s", payload)
    return {"received": True, "payload": payload}
