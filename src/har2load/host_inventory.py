"""Read-only inventory of *captured* HTTP destinations; never rewrite embedded URLs."""

from collections import Counter
from urllib.parse import SplitResult, parse_qsl, urlsplit

from har2load.domain import Capture, Grouping, Har2LoadError, JSONValue
from har2load.jmeter_hosts import HostLayoutRejected, canonical_authority, host_variables

_MAX_FIELD = 65_536
_MAX_REQUESTS, _MAX_HOSTS = 10_000, 1_024
_MAX_FIELDS, _MAX_CHARS = 100_000, 8 * 1024 * 1024


def _limit() -> Har2LoadError:
    return Har2LoadError("HOST_INVENTORY_LIMIT", "Host inventory exceeds its analysis budget.", 3)


def _address(value: JSONValue) -> SplitResult | None:
    if (not isinstance(value, str) or len(value) > _MAX_FIELD or not value.isascii()
            or "\\" in value or "${" in value or any(ord(c) <= 32 or ord(c) == 127 for c in value)):
        return None
    try:
        u = urlsplit(value)
        if u.scheme in ("http", "https") and u.hostname and u.port != 0:
            canonical_authority(u.netloc)
            return u
    except (ValueError, HostLayoutRejected):
        pass
    return None


def inventory(capture: Capture, grouping: Grouping) -> dict[str, JSONValue]:
    if max(len(capture.exchanges), len(grouping.ordered_exchange_ids)) > _MAX_REQUESTS:
        raise _limit()
    by_id = {e.id: e for e in capture.exchanges}
    hosts: list[str] = []
    destinations: list[tuple[dict[str, JSONValue], SplitResult]] = []
    refs: Counter[tuple[str, str]] = Counter()
    skipped = query_limits = chars = fields_seen = 0
    for eid in grouping.ordered_exchange_ids:
        raw = by_id[eid].raw
        req = raw.get("request") if isinstance(raw, dict) else None
        url = req.get("url") if isinstance(req, dict) else None
        chars += len(url) if isinstance(url, str) else 0
        if chars > _MAX_CHARS:
            raise _limit()
        u = _address(url)
        if not isinstance(req, dict) or u is None or u.hostname is None:
            skipped += 1
            continue
        hosts.append(canonical_authority(u.netloc))
        destinations.append((req, u))
    names, counts = host_variables(hosts), Counter(hosts)
    if len(names) > _MAX_HOSTS:
        raise _limit()
    for req, u in destinations:
        headers = req.get("headers")
        if isinstance(headers, list):
            fields_seen += len(headers)
            if fields_seen > _MAX_FIELDS:
                raise _limit()
            for row in headers:
                if not isinstance(row, dict) or not isinstance(key := row.get("name"), str):
                    continue
                chars += len(key)
                if chars > _MAX_CHARS:
                    raise _limit()
                kind = key.lower()
                if kind in ("origin", "referer"):
                    value = row.get("value")
                    chars += len(value) if isinstance(value, str) else 0
                    if chars > _MAX_CHARS:
                        raise _limit()
                    ref = _address(value)
                    if ref and (h := canonical_authority(ref.netloc)) in counts:
                        refs[kind, h] += 1
        fields_seen += u.query.count("&") + bool(u.query)
        if fields_seen > _MAX_FIELDS:
            raise _limit()
        try:
            fields = parse_qsl(u.query, max_num_fields=1024, errors="strict")
        except ValueError:
            query_limits += 1
            continue
        for _, value in fields:
            ref = _address(value)
            if ref and (h := canonical_authority(ref.netloc)) in counts:
                refs["query_url", h] += 1
    rows: list[JSONValue] = [
        {"hostname": h, "name": alias, "requests": counts[h], "reference_counts": {
            k: refs[k, h] for k in ("origin", "referer", "query_url")
        }} for h, alias in names.items()]
    totals: dict[str, JSONValue] = {kind: sum(n for (k, h), n in refs.items()
                                              if k == kind and h in counts)
                                   for kind in ("origin", "referer", "query_url")}
    return {"profile": "captured_hosts_v1", "hosts": rows, "references": totals,
            "references_rewritten": False, "requests_skipped": skipped,
            "query_scans_skipped": query_limits, "basis": "captured_requests_not_generated_plan"}
