"""Job-Queue (Redis + RQ)."""
from redis import Redis
from rq import Queue

from .config import settings

_queue: Queue | None = None


def media_queue() -> Queue:
    global _queue
    if _queue is None:
        _queue = Queue("media", connection=Redis.from_url(settings.redis_url))
    return _queue


def enqueue_media(media_id: int) -> None:
    media_queue().enqueue("facecore.pipeline.process_media", media_id,
                          job_timeout=900, result_ttl=3600, failure_ttl=7 * 86400)
