"""Data-only helpers for native JMeter renderers. No script runtime."""

from har2load.runtime_types import RuntimeRequest, RuntimeTemplate


class RuntimeRejected(Exception):
    """Fixed value-free diagnostic, optionally located at a declaration."""

    def __init__(self, code: str, *, entity_id: str | None = None):
        super().__init__(code)
        self.entity_id = entity_id


def templates(request: RuntimeRequest) -> tuple[RuntimeTemplate, ...]:
    return (request.url, *(value for _, value in request.headers), *(
        (request.body,) if request.body is not None else ()))
