"""Evidence run for Gohvio MCP online: python scripts/online_evidence.py <base-url> <owner-key> <state/oauth.json> <server.log>. Signs in like an AI app and checks refusals and the three demo answers. Run it only against your own fresh deploy: it registers an app named "ChatGPT" and gets tokens there."""
import asyncio, base64, hashlib, json, secrets, sys
from urllib.parse import urlparse, parse_qs
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
B, KEY = sys.argv[1], sys.argv[2]
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
H = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
c = httpx.Client(follow_redirects=False, timeout=30)
res = []
def check(name, ok, detail=""):
    res.append((name, ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
print("== Refused without the owner key")
check("no token -> 401", c.post(f"{B}/mcp", json=INIT, headers=H).status_code == 401)
check("made-up token -> 401", c.post(f"{B}/mcp", json=INIT, headers={**H, "authorization": "Bearer abc"}).status_code == 401)
check("owner key used as token -> 401", c.post(f"{B}/mcp", json=INIT, headers={**H, "authorization": f"Bearer {KEY}"}).status_code == 401)
for u in ["http://evil.example/cb", "https://chatgpt.com@evil.example/cb", "javascript:alert(1)"]:
    r = c.post(f"{B}/register", json={"redirect_uris": [u], "grant_types": ["authorization_code"], "response_types": ["code"]})
    check(f"app with redirect {u} refused -> 400", r.status_code == 400)
print("== Owner signs in (OAuth, as ChatGPT would)")
reg = c.post(f"{B}/register", json={"redirect_uris": [REDIRECT], "client_name": "ChatGPT", "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "client_secret_post"}).json()
check("app registers itself", "client_id" in reg)
def start():
    v = secrets.token_urlsafe(48); ch = base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
    r = c.get(f"{B}/authorize", params={"response_type": "code", "client_id": reg["client_id"], "redirect_uri": REDIRECT, "code_challenge": ch, "code_challenge_method": "S256", "state": "abc", "scope": "lumi", "resource": f"{B}/mcp"})
    return v, parse_qs(urlparse(r.headers["location"]).query)["request"][0]
v, rid = start()
page = c.get(f"{B}/login", params={"request": rid}).text
check("sign-in page names where you go back to", "chatgpt.com" in page and "If someone sent you this link" in page)
r1 = c.post(f"{B}/login", data={"request": rid, "key": "wrong-wrong-wrong-wrong-wrong-wrong-wrong"})
check("wrong key: no code", "location" not in r1.headers and "not right" in r1.text)
ok = c.post(f"{B}/login", data={"request": rid, "key": KEY}); q = parse_qs(urlparse(ok.headers.get("location", "")).query)
check("right key: back to the app with a code", ok.status_code == 302 and "code" in q and q.get("state") == ["abc"])
check("sign-in link works once", c.post(f"{B}/login", data={"request": rid, "key": KEY}).status_code == 400)
tok = c.post(f"{B}/token", data={"grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIRECT, "client_id": reg["client_id"], "client_secret": reg["client_secret"], "code_verifier": v, "resource": f"{B}/mcp"}).json()
check("app gets a token", "access_token" in tok)
check("valid token but foreign Host header (DNS rebinding) -> 421", c.post(f"{B}/mcp", json=INIT, headers={**H, "authorization": f"Bearer {tok['access_token']}", "host": "evil.example"}).status_code == 421)
check("valid token but foreign Origin -> 403", c.post(f"{B}/mcp", json=INIT, headers={**H, "authorization": f"Bearer {tok['access_token']}", "origin": "https://evil.example"}).status_code == 403)
v2, rid2 = start()
for k in ("w1-wrong-wrong-wrong-wrong-wrong-wrong", "w2-wrong-wrong-wrong-wrong-wrong-wrong", "w3-wrong-wrong-wrong-wrong-wrong-wrong"):
    last = c.post(f"{B}/login", data={"request": rid2, "key": k})
check("3 wrong keys end that sign-in", last.status_code == 400 and "Start again" in last.text)
v3, rid3 = start()
check("...but the owner can still sign in afresh", c.post(f"{B}/login", data={"request": rid3, "key": KEY}).status_code == 302)
print("== Three demo questions, over the signed-in connection")
async def ask():
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=120) as hc:
        async with streamable_http_client(f"{B}/mcp", http_client=hc) as (rd, wr, *_):
            async with ClientSession(rd, wr) as s:
                await s.initialize()
                tools = (await s.list_tools()).tools
                rules = {"add_guardrails", "approve_guardrails", "remove_guardrails"}
                check("12 tools, read-only except the 3 chat-guardrail tools", len(tools) == 12 and
                      {t.name for t in tools if not t.annotations.read_only_hint} == rules)
                f = lambda o, p: {"system": "file", "object": o, "path": p}
                r = await s.call_tool("identify_discrepancies", {"source_a": f("account", "hubspot_companies.csv"), "source_b": f("account", "salesforce_accounts.csv")})
                t = r.content[0].text; print("   Gohvio MCP:", t[:230])
                check("Q1 40 matched / 6 / 4", "40 matched, 6 only in hubspot" in t and "4 only in salesforce" in t)
                r = await s.call_tool("reconcile_metrics", {"term": "ARR", "sources": [f("deal", "hubspot_deals.csv"), f("deal", "salesforce_opportunities.csv")]})
                t = r.content[0].text; print("   Gohvio MCP:", t[:300])
                check("Q2 ARR gap -23,000", "-23,000" in t or "−23,000" in t)
                r = await s.call_tool("reconcile_metrics", {"term": "Qualified pipeline", "sources": [f("deal", "hubspot_deals.csv"), f("deal", "salesforce_opportunities.csv")]})
                t = r.content[0].text; print("   Gohvio MCP:", t[:300])
                check("Q3 asks to approve Qualified pipeline", r.structured_content["status"] == "needs_clarification" and "approve" in t.lower())
asyncio.run(ask())
print("== Saved sign-ins")
st = json.load(open(sys.argv[3]))
raw = open(sys.argv[3]).read()
check("token not stored in plain text", tok["access_token"] not in raw and tok["refresh_token"] not in raw)
log = open(sys.argv[4]).read()
check("no token or key in the server log", tok["access_token"] not in log and KEY not in log)
print(f"\n{sum(o for _, o in res)} of {len(res)} checks passed")
