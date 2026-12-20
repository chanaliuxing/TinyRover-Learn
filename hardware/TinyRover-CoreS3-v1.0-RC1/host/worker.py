"""Loopback-only optional training/inference worker. Deploy via SSH port forwarding."""

import asyncio, secrets
from aiohttp import web
from policy import *


async def work(req):
    if not secrets.compare_digest(
        req.headers.get("Authorization", "").encode(), ("Bearer " + token).encode()
    ):
        raise web.HTTPForbidden()
    data = await req.json()
    if req.path == "/fit":
        model = await asyncio.to_thread(fit, data["rows"])
        return web.json_response(model)
    m, rev = active(Path("models"))
    x = data["x"]
    if len(x) != N or not np.isfinite(x).all():
        raise web.HTTPBadRequest()
    a, p = infer(m, x)
    return web.json_response(dict(seq=data["seq"], action=a, p=p, rev=rev))


if __name__ == "__main__":
    token = os.environ["ROVER_CLOUD_TOKEN"]
    if len(token) < 24:
        raise SystemExit("Set a private token of at least 24 characters")
    app = web.Application(client_max_size=16 * 1024 * 1024)
    for path in ("/fit", "/predict"):
        app.router.add_post(path, work)
    web.run_app(app, host="127.0.0.1", port=9088, access_log=None)
