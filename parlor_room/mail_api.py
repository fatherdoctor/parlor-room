"""The routes of the mail room: `GET /api/mail`, `/api/mail/list` and `/api/mail/item` (design card-172.md,
section 7.3). Mail is only read, so there is no route here with another method.
"""

from collections import OrderedDict
from dataclasses import dataclass
import secrets
import threading
from weakref import WeakKeyDictionary

from .audit import audit
from .routes import Response, Route


STATUSES = ("all", "new", "completed")
MAX_SEARCH = 128
MAX_CURSORS = 512
ROW_KEYS = ("id", "title", "time", "status")
ITEM_KEYS = ("title", "body", "time", "status")
# One shared 404 answer so a pair outside grants, an unknown pair, an unknown item and a site without mail
# match byte for byte.
NOT_FOUND = Response(404, {"error": "not_found"})
REFRESH = Response(409, {"error": "refresh"})
UNAVAILABLE = Response(503, {"error": "mail_unavailable"})


@dataclass(frozen=True)
class _Cursor:
    reader: object
    account_id: str | None
    revision: int | None
    pair: str
    status: str
    search: str
    refreshed: object
    inner: str


_STATE_LOCK = threading.Lock()
_CURSORS: OrderedDict[str, _Cursor] = OrderedDict()
_REFRESHED: WeakKeyDictionary[object, dict[str, object]] = WeakKeyDictionary()


def _has_repeated(query):
    return any(len(values) > 1 for values in query.values())


def _single(query, name, default=None):
    values = query.get(name)
    return values[0] if values else default


def _remember_refreshed(reader, pair_id, value):
    with _STATE_LOCK:
        try:
            known = _REFRESHED.setdefault(reader, {})
        except TypeError:
            return
        known[pair_id] = value


def _last_refreshed(reader, pair_id):
    with _STATE_LOCK:
        try:
            known = _REFRESHED.get(reader)
        except TypeError:
            return None
        return None if known is None else known.get(pair_id)


def _store_cursor(entry):
    word = secrets.token_urlsafe(16)
    with _STATE_LOCK:
        _CURSORS[word] = entry
        while len(_CURSORS) > MAX_CURSORS:
            _CURSORS.popitem(last=False)
    return word


def _lookup_cursor(word):
    with _STATE_LOCK:
        entry = _CURSORS.get(word)
        if entry is not None:
            _CURSORS.move_to_end(word)
        return entry


def _pair_label(settings, reader, pair_id):
    labels = getattr(reader, "labels", None)
    if isinstance(labels, dict) and isinstance(labels.get(pair_id), str):
        return labels[pair_id]
    configured_pairs = getattr(reader, "pairs", None)
    if isinstance(configured_pairs, dict) and pair_id in configured_pairs:
        entry = configured_pairs[pair_id]
        if isinstance(entry, dict) and isinstance(entry.get("label"), str):
            return entry["label"]
        if isinstance(getattr(entry, "label", None), str):
            return entry.label
    site_pairs = getattr(settings, "mail_pairs", None)
    if isinstance(site_pairs, dict) and pair_id in site_pairs:
        entry = site_pairs[pair_id]
        if isinstance(getattr(entry, "label", None), str):
            return entry.label
    elif isinstance(site_pairs, (list, tuple)):
        for entry in site_pairs:
            if getattr(entry, "id", None) == pair_id and isinstance(getattr(entry, "label", None), str):
                return entry.label
    return pair_id


def _granted_reader(request, pair_id):
    """Return the reader when mail is configured and `pair_id` is in the caller's grants, else None."""
    reader = getattr(request.settings, "mail", None)
    granted = request.device.mail or ()
    if reader is None or not isinstance(pair_id, str) or pair_id not in granted:
        return None
    return reader


def pairs(request):
    """The caller's granted mailbox pairs, with per-folder counts and the last good refresh time."""
    if _has_repeated(request.query):
        return Response(422, {"error": "invalid_query"})
    reader = getattr(request.settings, "mail", None)
    if reader is None:
        return Response(200, {"pairs": []})
    rows = []
    for pair_id in dict.fromkeys(request.device.mail or ()):
        if not isinstance(pair_id, str):
            continue
        label = _pair_label(request.settings, reader, pair_id)
        try:
            counts = reader.counts(pair_id)
        except KeyError:
            continue
        except OSError:
            rows.append({
                "id": pair_id,
                "label": label,
                "counts": {"new": None, "completed": None},
                "refreshed_at": _last_refreshed(reader, pair_id),
                "incomplete": False,
                "failed": True,
            })
            continue
        incomplete = bool(counts.get("incomplete", False))
        failed = bool(counts.get("failed"))
        refreshed = counts.get("refreshed")
        if refreshed is not None and not failed:
            _remember_refreshed(reader, pair_id, refreshed)
        else:
            saved = _last_refreshed(reader, pair_id)
            if saved is not None:
                refreshed = saved
        rows.append({
            "id": pair_id,
            "label": label,
            "counts": {
                "new": None if incomplete else counts.get("new"),
                "completed": None if incomplete else counts.get("completed"),
            },
            "refreshed_at": refreshed,
            "incomplete": incomplete,
            "failed": failed,
        })
    return Response(200, {"pairs": rows})


def listing(request):
    """One page of rows for a granted pair, bound by cursor to account revision, pair, status, search and listing."""
    if _has_repeated(request.query):
        return Response(422, {"error": "invalid_query"})
    pair_id = _single(request.query, "pair")
    reader = _granted_reader(request, pair_id)
    if reader is None:
        return NOT_FOUND
    status = _single(request.query, "status", "all")
    if status not in STATUSES:
        return Response(422, {"error": "invalid_status"})
    search = _single(request.query, "search", "")
    if len(search) > MAX_SEARCH:
        return Response(422, {"error": "search_too_long"})
    cursor = _single(request.query, "cursor")
    inner_cursor = None
    if cursor is not None:
        entry = _lookup_cursor(cursor)
        if (entry is None
                or entry.reader is not reader
                or entry.account_id != request.device.account_id
                or entry.revision != request.device.revision
                or entry.pair != pair_id
                or entry.status != status
                or entry.search != search
                or entry.refreshed != getattr(reader, "refreshed", None)):
            return REFRESH
        inner_cursor = entry.inner
    # Read before the page: a refresh during the read must end the cursor of the rows from before it.
    refreshed = getattr(reader, "refreshed", None)
    try:
        result = reader.page(pair_id, status, search, inner_cursor)
    except KeyError:
        return NOT_FOUND
    except ValueError:
        return REFRESH
    except OSError:
        return UNAVAILABLE
    next_inner = result.get("cursor")
    next_cursor = None
    if next_inner is not None:
        next_cursor = _store_cursor(_Cursor(
            reader=reader,
            account_id=request.device.account_id,
            revision=request.device.revision,
            pair=pair_id,
            status=status,
            search=search,
            refreshed=refreshed,
            inner=next_inner,
        ))
    rows = [{key: row[key] for key in ROW_KEYS} for row in result.get("items", ())]
    # Only the two folder words go out, so nothing else that a reader names can carry a path.
    failed = result.get("failed") or ()
    return Response(200, {
        "rows": rows,
        "cursor": next_cursor,
        "incomplete": bool(result.get("incomplete", False)),
        "failed": [name for name in ("new", "completed") if name in failed],
        "left_out": result.get("left_out", 0),
    })


def item(request):
    """Read one mail item of a granted pair and record the access in the audit log."""
    if _has_repeated(request.query):
        return Response(422, {"error": "invalid_query"})
    pair_id = _single(request.query, "pair")
    reader = _granted_reader(request, pair_id)
    item_id = _single(request.query, "item")
    if reader is None or not isinstance(item_id, str) or not item_id:
        return NOT_FOUND
    try:
        found = reader.item(pair_id, item_id)
    except (KeyError, LookupError):
        return NOT_FOUND
    except ValueError:
        return REFRESH
    except OSError:
        return UNAVAILABLE
    audit("mail_open", "accepted", pair_id=pair_id, actor_id=request.device.account_id,
          device_id=request.device.device_id)
    return Response(200, {key: found[key] for key in ITEM_KEYS})


ROUTES = {
    ("GET", "/api/mail"): Route(handler=pairs),
    ("GET", "/api/mail/list"): Route(handler=listing),
    ("GET", "/api/mail/item"): Route(handler=item),
}
