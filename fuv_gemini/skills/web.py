"""web_search: only in web=true jobs (never together with write)."""
from ..parse import _red
from ..transport import _resolve
from .. import transport
from . import skill


@skill("web_search", when=lambda job: job.web)
def web_search(job, a):
    q = str(a.get("query", "")).strip()[:500]
    if not q:
        return {"error": "give a query"}
    with transport.request_context(caller="web_search"):
        text, _s, memory, srcs, segs = transport._assist_raw(
            "Search the web and answer factually in at most 250 words. Say when sources disagree "
            "or when you found nothing reliable. Question: " + q, job.model, web=True)
    if memory:
        return {"error": "a saved memory was attached; turn off Reference saved memories"}
    for s in srcs:
        s["url"] = _resolve(s["url"])
        if s not in job.sources:
            job.sources.append(s)
    claims, sourced = [], set()
    for sg in segs[:20]:
        urls = list(dict.fromkeys(_resolve(u) for u in sg["urls"]))
        sourced.update(urls)
        claims.append({"claim": _red(sg["text"])[:400], "sources": urls})
    job.claim_urls.update(sourced)
    return {"claims": claims, "summary": _red(text)[:1500] if not claims else "(see claims)",
            "sources": srcs,
            "note": "each claim lists the pages Google matched to it; cite ONLY those urls for that claim"}
