import re
import time

import modal

app = modal.App("oak-live-vote")
state = modal.Dict.from_name("oak-live-vote-state", create_if_missing=True)
image = modal.Image.debian_slim(python_version="3.12").pip_install("fastapi[standard]")


def result(votes, version):
    reveal_mode = "Anon" if version == 1 else "De-anon"
    reveal_names = bool(votes) and all(v["mode"] == reveal_mode for v in votes.values())
    if not reveal_names:
        yes = sum(v["vote"] == "Yes" for v in votes.values())
        counts = {"yes": yes, "no": len(votes) - yes}
        if version >= 4:
            breakdown = {f"{vote}-{mode}": 0 for mode in ("Anon", "De-anon") for vote in ("Yes", "No")}
            for ballot in votes.values():
                breakdown[f"{ballot['vote']}-{ballot['mode']}"] += 1
            counts["breakdown"] = breakdown
        return counts
    return {"ballots": [
        {"name": v["name"], "vote": v["vote"]}
        for v in sorted(votes.values(), key=lambda v: v["name"].casefold())
    ]}


@app.function(image=image, max_containers=1)
@modal.asgi_app()
def web():
    import asyncio
    from fastapi import FastAPI, Request
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse

    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(CORSMiddleware, allow_origins=["https://0ak.hu"], allow_methods=["GET","POST"], allow_headers=["Authorization","Content-Type"])
    lock = asyncio.Lock()

    def error(msg, code):
        return JSONResponse({"error": msg}, status_code=code)

    @api.api_route("/", methods=["GET", "POST"])
    async def endpoint(req: Request):
        token = req.headers.get("authorization", "").removeprefix("Bearer ")
        if not re.fullmatch(r"[a-fA-F0-9-]{36}", token):
            token = None
        action = None
        if req.method == "POST":
            if req.headers.get("origin") != "https://0ak.hu" or not token:
                return error("Submit from the voting page.", 403)
            try:
                if len(await req.body()) > 1024:
                    return error("Request too large.", 413)
                action = await req.json()
            except ValueError:
                return error("Invalid ballot.", 400)
            if not isinstance(action, dict) or action.get("type") not in ("vote", "end", "next"):
                return error("Invalid action.", 400)
        async with lock:
            room = await state.get.aio("room", {"round":1,"deadline":0,"votes":{},"previous":None})
            now = int(time.time() * 1000)
            votes = room["votes"]
            version = room.get("version", 1) if votes else 4
            if version == 2:
                version = 3
            closed = room.get("closed", False) or bool(room["deadline"] and now >= room["deadline"])
            if action:
                if action.get("round") != room["round"]:
                    return error("The round has changed.", 409)
                if action["type"] == "next":
                    if not closed:
                        return error("Voting is still open.", 409)
                    room["previous"] = {"round":room["round"],"result":result(votes, version)}
                    room["round"] += 1
                    version = room["version"] = 4
                    room["closed"] = False
                    room["deadline"] = 0
                    votes.clear()
                    closed = False
                elif action["type"] == "end":
                    if token not in votes:
                        return error("Cast a ballot before ending the round.", 403)
                    closed = room["closed"] = True
                else:
                    rule = {3: "unanimous-deanon", 4: "anonymous-breakdown"}.get(version)
                    if action.get("version", 1) != version or (rule and action.get("privacyRule") != rule):
                        return error("The voting rules have changed. Refresh this page before voting.", 409)
                    if closed:
                        return error("Voting has closed.", 409)
                    name = action.get("name")
                    if not isinstance(name,str) or not 0 < len(name.strip()) <= 40 or not name.isprintable() or action.get("vote") not in ("Yes","No") or action.get("mode") not in ("Anon","De-anon"):
                        return error("Enter a name and select both choices.", 400)
                    name = name.strip()
                    if any(v["name"].casefold() == name.casefold() and t != token for t,v in votes.items()):
                        return error("That name is in use. Please use a different name.", 409)
                    votes[token] = {"name":name,"vote":action["vote"],"mode":action["mode"]}
                    room["version"] = version
                await state.put.aio("room", room)
            return JSONResponse({"round":room["round"], "version":version, "now":now, "deadline":room["deadline"], "closed":closed,
                "submitted":len(votes),"previous":room["previous"],"mine":votes.get(token),"result":result(votes, version) if closed else None},
                headers={"Cache-Control":"private, no-store"})

    return api
