"""Per-application fixed windows for legacy routes. A zero limit disables a rule."""

import os
import time

from fastapi.responses import JSONResponse


class RateLimiter:
    def __init__(self):
        self.rules = {
            "/api/objects": (int(os.getenv("ASTROVERSE_RATE_OBJECTS", "600") or 0), 60.0),
            "/api/search": (int(os.getenv("ASTROVERSE_RATE_SEARCH", "600") or 0), 60.0),
            "/api/live-ephemeris": (int(os.getenv("ASTROVERSE_RATE_EPHEMERIS", "20") or 0), 60.0),
        }
        self.windows = {}

    async def __call__(self, request, call_next):
        rule = self.rules.get(request.url.path)
        if rule and rule[0] > 0:
            limit, duration = rule
            key = (request.client.host if request.client else "unknown", request.url.path)
            now = time.monotonic()
            start, count = self.windows.get(key, (now, 0))
            if now - start >= duration:
                start, count = now, 0
            if count >= limit:
                return JSONResponse({"detail": "Too Many Requests"}, status_code=429,
                                    headers={"Retry-After": str(int(duration))})
            self.windows[key] = start, count + 1
            if len(self.windows) > 4096:
                self.windows = {k: v for k, v in self.windows.items() if now - v[0] < duration}
        return await call_next(request)
