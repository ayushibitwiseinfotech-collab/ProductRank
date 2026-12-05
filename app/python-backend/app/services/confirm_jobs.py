import asyncio, time, uuid, logging

logger = logging.getLogger(__name__)
_JOBS: dict[str, dict] = {}
_TTL = 60 * 60

def _cleanup():
    now = time.time()
    for k in [k for k, v in _JOBS.items() if now - v["created"] > _TTL]:
        _JOBS.pop(k, None)

def start_job(coro_factory) -> str:
    """coro_factory: async callable that runs the EXISTING confirm logic and returns its result."""
    _cleanup()
    job_id = uuid.uuid4().hex
    _JOBS[job_id] = {"status": "running", "result": None, "error": None, "created": time.time()}

    async def runner():
        try:
            _JOBS[job_id]["result"] = await coro_factory()
            _JOBS[job_id]["status"] = "done"
        except Exception as exc:
            logger.exception("confirm job %s failed", job_id)
            _JOBS[job_id]["error"] = str(exc)[:500]
            _JOBS[job_id]["status"] = "failed"

    asyncio.create_task(runner())
    return job_id

def get_job(job_id: str):
    return _JOBS.get(job_id)