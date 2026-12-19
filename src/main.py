import datetime as dt
import json
import os
import sys
from contextvars import ContextVar
from typing import Any, Optional

from fastmcp import FastMCP, Context
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from toon_mcp import json_to_toon

from .client import UmamiClient

_current_user_token: ContextVar[Optional[str]] = ContextVar("current_user_token", default=None)


class AuthMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        token_handle = None
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            auth_header = headers.get(b"authorization", b"").decode()
            if auth_header.startswith("Bearer "):
                token_handle = _current_user_token.set(auth_header[7:])
        try:
            await self.app(scope, receive, send)
        finally:
            if token_handle is not None:
                _current_user_token.reset(token_handle)


mcp = FastMCP("umami-mcp-server")
_client: Optional[UmamiClient] = None
ALLOW_ALL_AGGREGATE = os.getenv("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")
IS_STATEFUL = os.getenv("IS_STATEFUL", "false").lower() in ("true", "1", "yes")


def get_client() -> UmamiClient:
    global _client
    if _client is None:
        _client = UmamiClient()
    return _client


def get_user_token() -> Optional[str]:
    return _current_user_token.get()


class FunnelFilter(BaseModel):
    property: str = Field(description="Event or session property name.")
    operator: str = Field(description="Comparison operator, for example eq, neq, c, dnc, gt or lt.")
    value: str = Field(description="Value to compare against.")


class FunnelStep(BaseModel):
    type: str = Field(description="Step type: path or event.")
    value: str = Field(description="Path or event name for the step.")
    filters: list[FunnelFilter] = Field(default_factory=list, description="Optional property filters for this step.")


class SegmentFilter(BaseModel):
    name: str = Field(description="Filter dimension name.")
    operator: str = Field(description="Comparison operator.")
    value: str = Field(description="Filter value.")


class SessionPropertyFilter(BaseModel):
    propertyName: str = Field(description="Session property name.")
    dataType: str = Field(description="Data type: string, number, boolean, date or array.")
    operator: str = Field(description="Comparison operator.")
    value: str = Field(description="Filter value.")


def _normalize_datetime(value: str) -> str:
    if not isinstance(value, str) or "T" not in value:
        raise ValueError(f"Invalid datetime: {value}. Use ISO 8601 with an explicit UTC offset.")
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid datetime: {value}. Use format 2026-06-22T15:00:00-04:00.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"Invalid datetime: {value}. Timezone offset is required. Use format 2026-06-22T15:00:00-04:00.")
    return parsed.astimezone(dt.timezone.utc).isoformat()


def _period_delta(period: str) -> dt.timedelta:
    mapping = {"today": dt.timedelta(days=1), "24h": dt.timedelta(hours=24), "7d": dt.timedelta(days=7), "30d": dt.timedelta(days=30), "0day": dt.timedelta(days=1), "24hour": dt.timedelta(hours=24), "0week": dt.timedelta(days=7), "7day": dt.timedelta(days=7), "0month": dt.timedelta(days=30), "30day": dt.timedelta(days=30), "90day": dt.timedelta(days=90), "0year": dt.timedelta(days=365), "6month": dt.timedelta(days=180), "12month": dt.timedelta(days=365)}
    if period not in mapping:
        raise ValueError(f"Unsupported period: {period}. Use a documented Umami period preset or supply startDate and endDate.")
    return mapping[period]


def _date_query(startDate: Optional[str], endDate: Optional[str], period: str, timezone: str) -> dict[str, Any]:
    now = dt.datetime.now(dt.timezone.utc)
    if startDate or endDate:
        if not startDate or not endDate:
            raise ValueError("Both startDate and endDate are required when using an explicit date range.")
        start = dt.datetime.fromisoformat(_normalize_datetime(startDate))
        end = dt.datetime.fromisoformat(_normalize_datetime(endDate))
        if end <= start:
            raise ValueError("endDate must be later than startDate.")
    else:
        end = now
        start = now - _period_delta(period)
    return {"startAt": int(start.timestamp() * 1000), "endAt": int(end.timestamp() * 1000), "timezone": timezone or "UTC"}


def _toon_collection(data: Any) -> Any:
    if isinstance(data, list):
        return {"items": json_to_toon(data)}
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        result = {k: v for k, v in data.items() if k != "data"}
        result["items"] = json_to_toon(data["data"])
        return result
    return data


def _set(body: dict[str, Any], mapping: dict[str, tuple[Optional[str], Optional[str]]], values: dict[str, Any]) -> None:
    for name, value in values.items():
        if value is None or value == "":
            continue
        group, api = mapping[name]
        if isinstance(value, list):
            value = [x.model_dump(exclude_none=True) if hasattr(x, "model_dump") else x for x in value]
        if name == "date":
            value = _normalize_datetime(value)
        if group == "parameters_action":
            body.setdefault("parameters", {}).setdefault("action", {})[api] = value
        elif group:
            body.setdefault(group, {})[api] = value
        else:
            body[api] = value


def _annotate(tags: set[str], title: str, read_only: bool = True, destructive: bool = False, idempotent: bool = True):
    return dict(tags=tags, annotations=ToolAnnotations(title=title, readOnlyHint=read_only, destructiveHint=destructive, idempotentHint=idempotent, openWorldHint=False))




@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='Check Server Status', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def check_server_status(
    ctx: Context = None
) -> dict[str, Any]:
    """Check application availability."""
    path_params: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    data = await get_client().call('check_server_status', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Clone Board', readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def clone_board(
    boardId: str,
    description: str,
    name: str = None,
    websiteId: str = None,
    pixelId: str = None,
    linkId: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Clone a board.

    Args:
        boardId: ID of the board.
        description: Detailed description; required to keep resource metadata populated.
        name: Human-readable name for the resource.
        websiteId: Optional website ID to scope the board to.
        pixelId: Optional pixel ID to scope the board to.
        linkId: Optional link ID to scope the board to."""
    path_params: dict[str, str] = {}
    path_params['boardId'] = boardId
    body: dict[str, Any] = {}
    _set(body, {'description': (None, 'description'), 'name': (None, 'name'), 'websiteId': ('parameters', 'websiteId'), 'pixelId': ('parameters', 'pixelId'), 'linkId': ('parameters', 'linkId')}, {'description': description, 'name': name, 'websiteId': websiteId, 'pixelId': pixelId, 'linkId': linkId})
    return await get_client().call("clone_board", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Create Board', readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_board(
    type: str,
    name: str,
    description: str,
    websiteId: str = None,
    pixelId: str = None,
    linkId: str = None,
    teamId: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Create a board.

    Args:
        type: Resource or report type accepted by Umami.
        name: Human-readable name for the resource.
        description: Detailed description; required to keep resource metadata populated.
        websiteId: Optional website ID to scope the board to.
        pixelId: Optional pixel ID to scope the board to.
        linkId: Optional link ID to scope the board to.
        teamId: Optional team ID that owns the resource."""
    path_params: dict[str, str] = {}
    body: dict[str, Any] = {}
    _set(body, {'type': (None, 'type'), 'name': (None, 'name'), 'description': (None, 'description'), 'websiteId': ('parameters', 'websiteId'), 'pixelId': ('parameters', 'pixelId'), 'linkId': ('parameters', 'linkId'), 'teamId': (None, 'teamId')}, {'type': type, 'name': name, 'description': description, 'websiteId': websiteId, 'pixelId': pixelId, 'linkId': linkId, 'teamId': teamId})
    return await get_client().call("create_board", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Create Link', readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_link(
    name: str,
    url: str,
    slug: str,
    id: str = None,
    teamId: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Create a tracked link.

    Args:
        name: Human-readable name for the resource.
        url: Destination URL for the tracked link.
        slug: Unique URL slug for the resource.
        id: Optional caller-supplied UUID for the resource.
        teamId: Optional team ID that owns the resource."""
    path_params: dict[str, str] = {}
    body: dict[str, Any] = {}
    _set(body, {'name': (None, 'name'), 'url': (None, 'url'), 'slug': (None, 'slug'), 'id': (None, 'id'), 'teamId': (None, 'teamId')}, {'name': name, 'url': url, 'slug': slug, 'id': id, 'teamId': teamId})
    return await get_client().call("create_link", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Create Pixel', readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_pixel(
    name: str,
    slug: str,
    id: str = None,
    teamId: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Create a tracking pixel.

    Args:
        name: Human-readable name for the resource.
        slug: Unique URL slug for the resource.
        id: Optional caller-supplied UUID for the resource.
        teamId: Optional team ID that owns the resource."""
    path_params: dict[str, str] = {}
    body: dict[str, Any] = {}
    _set(body, {'name': (None, 'name'), 'slug': (None, 'slug'), 'id': (None, 'id'), 'teamId': (None, 'teamId')}, {'name': name, 'slug': slug, 'id': id, 'teamId': teamId})
    return await get_client().call("create_pixel", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Create Website', readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_website(
    name: str,
    domain: str,
    id: str = None,
    shareId: str = None,
    teamId: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Create a website.

    Args:
        name: Human-readable name for the resource.
        domain: Domain name or hostname for the website.
        id: Optional caller-supplied UUID for the resource.
        shareId: Optional public share slug created with the website.
        teamId: Optional team ID that owns the resource."""
    path_params: dict[str, str] = {}
    body: dict[str, Any] = {}
    _set(body, {'name': (None, 'name'), 'domain': (None, 'domain'), 'id': (None, 'id'), 'shareId': (None, 'shareId'), 'teamId': (None, 'teamId')}, {'name': name, 'domain': domain, 'id': id, 'shareId': shareId, 'teamId': teamId})
    return await get_client().call("create_website", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Create Website Annotation', readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_website_annotation(
    websiteId: str,
    date: str,
    note: str,
    allDay: bool = True,
    ctx: Context = None
) -> dict[str, Any]:
    """Create a website annotation.

    Args:
        websiteId: ID of the website.
        date: ISO 8601 format with an explicit UTC offset.
        note: Text of the website annotation.
        allDay: Whether the annotation applies to the entire day."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    body: dict[str, Any] = {}
    _set(body, {'date': (None, 'date'), 'note': (None, 'note'), 'allDay': (None, 'allDay')}, {'date': date, 'note': note, 'allDay': allDay})
    return await get_client().call("create_website_annotation", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Create Website Funnel', readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_website_funnel(
    websiteId: str,
    name: str,
    description: str,
    window: int,
    steps: list[FunnelStep],
    strict: bool = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Create a website funnel.

    Args:
        websiteId: ID of the website.
        name: Human-readable name for the resource.
        description: Detailed description; required to keep resource metadata populated.
        window: Conversion window in seconds.
        steps: Funnel steps. Example: [{type:path,value:/,filters:[{property:browser,operator:eq,value:Chrome}]}].
        strict: Whether funnel steps must occur in strict order."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    body: dict[str, Any] = {}
    _set(body, {'name': (None, 'name'), 'description': (None, 'description'), 'window': ('parameters', 'window'), 'steps': ('parameters', 'steps'), 'strict': ('parameters', 'strict')}, {'name': name, 'description': description, 'window': window, 'steps': steps, 'strict': strict})
    return await get_client().call("create_website_funnel", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Create Website Goal', readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_website_goal(
    websiteId: str,
    name: str,
    description: str,
    type: str,
    value: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Create a website goal.

    Args:
        websiteId: ID of the website.
        name: Human-readable name for the resource.
        description: Detailed description; required to keep resource metadata populated.
        type: Resource or report type accepted by Umami.
        value: Value matched by the goal, such as a path or event name."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    body: dict[str, Any] = {}
    _set(body, {'name': (None, 'name'), 'description': (None, 'description'), 'type': ('parameters', 'type'), 'value': ('parameters', 'value')}, {'name': name, 'description': description, 'type': type, 'value': value})
    return await get_client().call("create_website_goal", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Create Website Segment', readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_website_segment(
    websiteId: str,
    type: str,
    name: str,
    filters: list[SegmentFilter] = None,
    sessionPropertyFilters: list[SessionPropertyFilter] = None,
    match: str = None,
    dateRange: str = None,
    action_type: str = None,
    action_value: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Create a website segment or cohort.

    Args:
        websiteId: ID of the website.
        type: Resource or report type accepted by Umami.
        name: Human-readable name for the resource.
        filters: Segment filters. Example: [{name:browser,operator:eq,value:Chrome}].
        sessionPropertyFilters: Session property filters. Example: [{propertyName:plan,dataType:string,operator:eq,value:pro}].
        match: Whether records must match all or any filters.
        dateRange: Date range expression for a cohort or segment.
        action_type: Cohort action type: path or event.
        action_value: Cohort action value, such as a path or event name."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    body: dict[str, Any] = {}
    _set(body, {'type': (None, 'type'), 'name': (None, 'name'), 'filters': ('parameters', 'filters'), 'sessionPropertyFilters': ('parameters', 'sessionPropertyFilters'), 'match': ('parameters', 'match'), 'dateRange': ('parameters', 'dateRange'), 'action_type': ('parameters_action', 'type'), 'action_value': ('parameters_action', 'value')}, {'type': type, 'name': name, 'filters': filters, 'sessionPropertyFilters': sessionPropertyFilters, 'match': match, 'dateRange': dateRange, 'action_type': action_type, 'action_value': action_value})
    body.setdefault("parameters", {})
    return await get_client().call("create_website_segment", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Delete Board', readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_board(
    boardId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Delete a board.

    Args:
        boardId: ID of the board to delete."""
    path_params: dict[str, str] = {}
    path_params['boardId'] = boardId
    await get_client().call('delete_board', path_params, None, None, get_user_token())
    return {"deleted": True, 'boardId': boardId}


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Delete Link', readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_link(
    linkId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Delete a tracked link.

    Args:
        linkId: ID of the link to delete."""
    path_params: dict[str, str] = {}
    path_params['linkId'] = linkId
    await get_client().call('delete_link', path_params, None, None, get_user_token())
    return {"deleted": True, 'linkId': linkId}


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Delete Pixel', readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_pixel(
    pixelId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Delete a tracking pixel.

    Args:
        pixelId: ID of the pixel to delete."""
    path_params: dict[str, str] = {}
    path_params['pixelId'] = pixelId
    await get_client().call('delete_pixel', path_params, None, None, get_user_token())
    return {"deleted": True, 'pixelId': pixelId}


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Delete Website', readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_website(
    websiteId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Delete a website.

    Args:
        websiteId: ID of the website to delete."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    await get_client().call('delete_website', path_params, None, None, get_user_token())
    return {"deleted": True, 'websiteId': websiteId}


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Delete Website Annotation', readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_website_annotation(
    websiteId: str,
    annotationId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Delete a website annotation.

    Args:
        websiteId: ID of the website to delete.
        annotationId: ID of the annotation to delete."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['annotationId'] = annotationId
    await get_client().call('delete_website_annotation', path_params, None, None, get_user_token())
    return {"deleted": True, 'annotationId': annotationId}


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Delete Website Funnel', readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_website_funnel(
    websiteId: str,
    funnelId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Delete a website funnel.

    Args:
        websiteId: ID of the website to delete.
        funnelId: ID of the funnel to delete."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['funnelId'] = funnelId
    await get_client().call('delete_website_funnel', path_params, None, None, get_user_token())
    return {"deleted": True, 'funnelId': funnelId}


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Delete Website Goal', readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_website_goal(
    websiteId: str,
    goalId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Delete a website goal.

    Args:
        websiteId: ID of the website to delete.
        goalId: ID of the goal to delete."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['goalId'] = goalId
    await get_client().call('delete_website_goal', path_params, None, None, get_user_token())
    return {"deleted": True, 'goalId': goalId}


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Delete Website Segment', readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_website_segment(
    websiteId: str,
    segmentId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Delete a website segment or cohort.

    Args:
        websiteId: ID of the website to delete.
        segmentId: ID of the segment to delete."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['segmentId'] = segmentId
    await get_client().call('delete_website_segment', path_params, None, None, get_user_token())
    return {"deleted": True, 'segmentId': segmentId}


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Board', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_board(
    boardId: str,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a board.

    Args:
        boardId: ID of the board.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['boardId'] = boardId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_board', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Boards', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_boards(
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    search: str = None,
    orderBy: str = None,
    sortDescending: str = False,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List my boards.

    Args:
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        orderBy: Field to sort the results by.
        sortDescending: Whether to sort results in descending order.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    if orderBy is not None and orderBy != '': query_params['orderBy'] = orderBy
    if sortDescending: query_params['sortDescending'] = 'true'
    data = await get_client().call('get_boards', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Event Data', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_event_data(
    websiteId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    page: int = None,
    pageSize: int = None,
    maxResults: int = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """List events with custom properties.

    Args:
        websiteId: ID of the website.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_event_data', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Event Data Events', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_event_data_events(
    websiteId: str,
    event: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Summarize properties by event.

    Args:
        websiteId: ID of the website.
        event: Filter by custom event name.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if event is not None and event != '': query_params['event'] = event
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_event_data_events', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Event Data Fields', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_event_data_fields(
    websiteId: str,
    eventName: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """List event property fields.

    Args:
        websiteId: ID of the website.
        eventName: Name of the custom event.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if eventName is not None and eventName != '': query_params['eventName'] = eventName
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_event_data_fields', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Event Data Properties', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_event_data_properties(
    websiteId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """List event property usage.

    Args:
        websiteId: ID of the website.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_event_data_properties', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Event Data Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_event_data_stats(
    websiteId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get event property totals.

    Args:
        websiteId: ID of the website.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_event_data_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Event Data Values', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_event_data_values(
    websiteId: str,
    propertyName: str,
    eventName: str = None,
    dataType: int = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """List event property values.

    Args:
        websiteId: ID of the website.
        propertyName: Name of the custom event or session property.
        eventName: Name of the custom event.
        dataType: Data type of the custom property.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if propertyName is not None and propertyName != '': query_params['propertyName'] = propertyName
    if eventName is not None and eventName != '': query_params['eventName'] = eventName
    if dataType is not None and dataType != '': query_params['dataType'] = dataType
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_event_data_values', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Link', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_link(
    linkId: str,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a tracked link.

    Args:
        linkId: ID of the link.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['linkId'] = linkId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_link', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Links', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_links(
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    search: str = None,
    orderBy: str = None,
    sortDescending: str = False,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List my links.

    Args:
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        orderBy: Field to sort the results by.
        sortDescending: Whether to sort results in descending order.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    if orderBy is not None and orderBy != '': query_params['orderBy'] = orderBy
    if sortDescending: query_params['sortDescending'] = 'true'
    data = await get_client().call('get_links', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Links Charts', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_links_charts(
    ids: str,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get visitor charts for links.

    Args:
        ids: Comma-separated resource IDs. Provide between 1 and 20 IDs.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    if ids is not None and ids != '': query_params['ids'] = ids
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_links_charts', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='Get Me', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_me(
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get my authentication details.

    Args:
        include_all_fields: Default False (common fields only). Set True for all non-secret identity fields."""
    path_params: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_me', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields)
    return data


@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='Get My Websites', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_my_websites(
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    orderBy: str = None,
    sortDescending: str = False,
    includeTeams: bool = False,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List my websites.

    Args:
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        orderBy: Field to sort the results by.
        sortDescending: Whether to sort results in descending order.
        includeTeams: Set a non-empty value to include websites accessible through team membership.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if orderBy is not None and orderBy != '': query_params['orderBy'] = orderBy
    if sortDescending: query_params['sortDescending'] = 'true'
    if includeTeams: query_params['includeTeams'] = 'true'
    data = await get_client().call('get_my_websites', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Pixel', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_pixel(
    pixelId: str,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a tracking pixel.

    Args:
        pixelId: ID of the pixel.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['pixelId'] = pixelId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_pixel', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Pixels', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_pixels(
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    search: str = None,
    orderBy: str = None,
    sortDescending: str = False,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List my tracking pixels.

    Args:
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        orderBy: Field to sort the results by.
        sortDescending: Whether to sort results in descending order.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    if orderBy is not None and orderBy != '': query_params['orderBy'] = orderBy
    if sortDescending: query_params['sortDescending'] = 'true'
    data = await get_client().call('get_pixels', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Pixels Charts', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_pixels_charts(
    ids: str,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get visitor charts for tracking pixels.

    Args:
        ids: Comma-separated resource IDs. Provide between 1 and 20 IDs.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    if ids is not None and ids != '': query_params['ids'] = ids
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_pixels_charts', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Realtime', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_realtime(
    websiteId: str,
    unit: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Get real-time website activity.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    data = await get_client().call('get_realtime', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Session Data Array Series', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_session_data_array_series(
    websiteId: str,
    propertyName: str,
    unit: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get session array values over time.

    Args:
        websiteId: ID of the website.
        propertyName: Name of the custom event or session property.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if propertyName is not None and propertyName != '': query_params['propertyName'] = propertyName
    if unit is not None and unit != '': query_params['unit'] = unit
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_session_data_array_series', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Session Data Date Series', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_session_data_date_series(
    websiteId: str,
    propertyName: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get the distribution of session date values.

    Args:
        websiteId: ID of the website.
        propertyName: Name of the custom event or session property.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if propertyName is not None and propertyName != '': query_params['propertyName'] = propertyName
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_session_data_date_series', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Session Data Numeric Series', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_session_data_numeric_series(
    websiteId: str,
    propertyName: str,
    metric: str = None,
    unit: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get numeric session properties over time.

    Args:
        websiteId: ID of the website.
        propertyName: Name of the custom event or session property.
        metric: Numeric aggregation to calculate for the selected property.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if propertyName is not None and propertyName != '': query_params['propertyName'] = propertyName
    if metric is not None and metric != '': query_params['metric'] = metric
    if unit is not None and unit != '': query_params['unit'] = unit
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_session_data_numeric_series', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Session Data Numeric Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_session_data_numeric_stats(
    websiteId: str,
    propertyName: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get numeric session property statistics.

    Args:
        websiteId: ID of the website.
        propertyName: Name of the custom event or session property.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if propertyName is not None and propertyName != '': query_params['propertyName'] = propertyName
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_session_data_numeric_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Session Data Properties', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_session_data_properties(
    websiteId: str,
    propertyName: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """List session property usage.

    Args:
        websiteId: ID of the website.
        propertyName: Name of the custom event or session property.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if propertyName is not None and propertyName != '': query_params['propertyName'] = propertyName
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_session_data_properties', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Session Data Property Series', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_session_data_property_series(
    websiteId: str,
    propertyName: str,
    unit: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get session property values over time.

    Args:
        websiteId: ID of the website.
        propertyName: Name of the custom event or session property.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if propertyName is not None and propertyName != '': query_params['propertyName'] = propertyName
    if unit is not None and unit != '': query_params['unit'] = unit
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_session_data_property_series', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Session Data Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_session_data_stats(
    websiteId: str,
    propertyName: str,
    unit: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get activity by session property.

    Args:
        websiteId: ID of the website.
        propertyName: Name of the custom event or session property.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if propertyName is not None and propertyName != '': query_params['propertyName'] = propertyName
    if unit is not None and unit != '': query_params['unit'] = unit
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_session_data_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Session Data Values', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_session_data_values(
    websiteId: str,
    propertyName: str = None,
    dataType: int = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """List session property values.

    Args:
        websiteId: ID of the website.
        propertyName: Name of the custom event or session property.
        dataType: Data type of the custom property.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if propertyName is not None and propertyName != '': query_params['propertyName'] = propertyName
    if dataType is not None and dataType != '': query_params['dataType'] = dataType
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_session_data_values', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='Get Website', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website(
    websiteId: str,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a website.

    Args:
        websiteId: ID of the website.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_website', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='Get Website Active', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_active(
    websiteId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Get active website visitors.

    Args:
        websiteId: ID of the website."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_website_active', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Annotation', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_annotation(
    websiteId: str,
    annotationId: str,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a website annotation.

    Args:
        websiteId: ID of the website.
        annotationId: ID of the annotation.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['annotationId'] = annotationId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_website_annotation', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Annotations', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_annotations(
    websiteId: str,
    search: str = None,
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List website annotations.

    Args:
        websiteId: ID of the website.
        search: Search text used to filter results.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if search is not None and search != '': query_params['search'] = search
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_annotations', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Attribution', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_attribution(
    websiteId: str,
    type: str,
    step: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    model: str = 'first-click',
    currency: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website attribution.

    Args:
        websiteId: ID of the website.
        type: Type of resource or analytics dimension to return.
        step: Filter by step.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        model: Filter by model.
        currency: Currency code used for revenue values.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if type is not None and type != '': query_params['type'] = type
    if step is not None and step != '': query_params['step'] = step
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    if model is not None and model != '': query_params['model'] = model
    if currency is not None and currency != '': query_params['currency'] = currency
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_attribution', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Breakdown', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_breakdown(
    websiteId: str,
    fields: list[str],
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website breakdown.

    Args:
        websiteId: ID of the website.
        fields: Breakdown fields. Example: [browser, device].
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if fields is not None and fields != '': query_params['fields'] = json.dumps(fields)
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_breakdown', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Date Range', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_date_range(
    websiteId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Get the website's available date range.

    Args:
        websiteId: ID of the website."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_website_date_range', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Error Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_error_stats(
    websiteId: str,
    status: str = None,
    search: str = None,
    release: str = None,
    environment: str = None,
    browser: str = None,
    urlPath: str = None,
    page: int = None,
    pageSize: int = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get error stats.

    Args:
        websiteId: ID of the website.
        status: Filter by issue status: `unresolved`, `resolved`, or `ignored`.
        search: Search text used to filter results.
        release: Filter by release, as set with `data-release` or `captureException`.
        environment: Filter by environment, as set with `data-environment` or `captureException`.
        browser: Browser used by the visitor.
        urlPath: Filter by the page path on which the error occurred.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if status is not None and status != '': query_params['status'] = status
    if search is not None and search != '': query_params['search'] = search
    if release is not None and release != '': query_params['release'] = release
    if environment is not None and environment != '': query_params['environment'] = environment
    if browser is not None and browser != '': query_params['browser'] = browser
    if urlPath is not None and urlPath != '': query_params['urlPath'] = urlPath
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_error_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Error Values', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_error_values(
    websiteId: str,
    type: str,
    status: str = None,
    search: str = None,
    release: str = None,
    environment: str = None,
    browser: str = None,
    urlPath: str = None,
    value: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get error filter values.

    Args:
        websiteId: ID of the website.
        type: Error field to return values for: `release`, `environment`, `browser`, or `urlPath`.
        status: Filter by issue status: `unresolved`, `resolved`, or `ignored`.
        search: Search text used to filter results.
        release: Filter by release, as set with `data-release` or `captureException`.
        environment: Filter by environment, as set with `data-environment` or `captureException`.
        browser: Browser used by the visitor.
        urlPath: Filter by the page path on which the error occurred.
        value: Search text used to filter the returned values.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if type is not None and type != '': query_params['type'] = type
    if status is not None and status != '': query_params['status'] = status
    if search is not None and search != '': query_params['search'] = search
    if release is not None and release != '': query_params['release'] = release
    if environment is not None and environment != '': query_params['environment'] = environment
    if browser is not None and browser != '': query_params['browser'] = browser
    if urlPath is not None and urlPath != '': query_params['urlPath'] = urlPath
    if value is not None and value != '': query_params['value'] = value
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_error_values', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Errors', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_errors(
    websiteId: str,
    status: str = None,
    search: str = None,
    release: str = None,
    environment: str = None,
    browser: str = None,
    urlPath: str = None,
    page: int = 1,
    pageSize: int = 20,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List error issues.

    Args:
        websiteId: ID of the website.
        status: Filter by issue status: `unresolved`, `resolved`, or `ignored`.
        search: Search text used to filter results.
        release: Filter by release, as set with `data-release` or `captureException`.
        environment: Filter by environment, as set with `data-environment` or `captureException`.
        browser: Browser used by the visitor.
        urlPath: Filter by the page path on which the error occurred.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if status is not None and status != '': query_params['status'] = status
    if search is not None and search != '': query_params['search'] = search
    if release is not None and release != '': query_params['release'] = release
    if environment is not None and environment != '': query_params['environment'] = environment
    if browser is not None and browser != '': query_params['browser'] = browser
    if urlPath is not None and urlPath != '': query_params['urlPath'] = urlPath
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_errors', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Event Series', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_event_series(
    websiteId: str,
    unit: str = None,
    limit: int = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get custom event counts over time.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        limit: Maximum number of rows to return.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if limit is not None and limit != '': query_params['limit'] = limit
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_event_series', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Event Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_event_stats(
    websiteId: str,
    unit: str = None,
    compare: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website event statistics.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_event_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='Get Website Events', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_events(
    websiteId: str,
    unit: str = None,
    compare: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    search: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List tracked events.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_events', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Expanded Metrics', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_expanded_metrics(
    websiteId: str,
    type: str,
    unit: str = None,
    compare: str = None,
    limit: int = None,
    offset: int = None,
    search: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get detailed website metrics.

    Args:
        websiteId: ID of the website.
        type: Type of resource or analytics dimension to return.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        limit: Maximum number of rows to return.
        offset: Number of rows to skip before returning results.
        search: Search text used to filter results.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if type is not None and type != '': query_params['type'] = type
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if limit is not None and limit != '': query_params['limit'] = limit
    if offset is not None and offset != '': query_params['offset'] = offset
    if search is not None and search != '': query_params['search'] = search
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_expanded_metrics', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Funnel', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_funnel(
    websiteId: str,
    funnelId: str,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a website funnel.

    Args:
        websiteId: ID of the website.
        funnelId: ID of the funnel.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['funnelId'] = funnelId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_website_funnel', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Funnel Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_funnel_stats(
    websiteId: str,
    window: int,
    steps: list[FunnelStep],
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    strict: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website funnel stats.

    Args:
        websiteId: ID of the website.
        window: Filter by window.
        steps: Funnel steps. Example: [{type:path,value:/,filters:[{property:browser,operator:eq,value:Chrome}]}].
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        strict: Filter by strict.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if window is not None and window != '': query_params['window'] = window
    if steps is not None and steps != '': query_params['steps'] = json.dumps([x.model_dump(exclude_none=True) for x in steps])
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    if strict is not None and strict != '': query_params['strict'] = strict
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_funnel_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Funnels', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_funnels(
    websiteId: str,
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    search: str = None,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get website funnels.

    Args:
        websiteId: ID of the website.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    data = await get_client().call('get_website_funnels', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Goal', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_goal(
    websiteId: str,
    goalId: str,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a website goal.

    Args:
        websiteId: ID of the website.
        goalId: ID of the goal.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['goalId'] = goalId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_website_goal', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Goal Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_goal_stats(
    websiteId: str,
    type: str,
    value: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website goal stats.

    Args:
        websiteId: ID of the website.
        type: Type of resource or analytics dimension to return.
        value: Filter by value.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if type is not None and type != '': query_params['type'] = type
    if value is not None and value != '': query_params['value'] = value
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_goal_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Goals', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_goals(
    websiteId: str,
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    search: str = None,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get website goals.

    Args:
        websiteId: ID of the website.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    data = await get_client().call('get_website_goals', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Heatmaps', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_heatmaps(
    websiteId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    urlPath: str = None,
    mode: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website heatmaps.

    Args:
        websiteId: ID of the website.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        urlPath: Path portion of the page URL.
        mode: Filter by mode.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    if urlPath is not None and urlPath != '': query_params['urlPath'] = urlPath
    if mode is not None and mode != '': query_params['mode'] = mode
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_heatmaps', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Journeys', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_journeys(
    websiteId: str,
    steps: int,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startStep: str = None,
    endStep: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website journeys.

    Args:
        websiteId: ID of the website.
        steps: Filter by steps.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startStep: Filter by startStep.
        endStep: Filter by endStep.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if steps is not None and steps != '': query_params['steps'] = steps
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    if startStep is not None and startStep != '': query_params['startStep'] = startStep
    if endStep is not None and endStep != '': query_params['endStep'] = endStep
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_journeys', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='Get Website Metrics', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_metrics(
    websiteId: str,
    type: str,
    unit: str = None,
    compare: str = None,
    limit: int = None,
    offset: int = None,
    search: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get ranked website metrics.

    Args:
        websiteId: ID of the website.
        type: Dimension to rank: path, entry, exit, title, query, hostname, referrer, domain, channel, event, tag, browser, os, device, screen, language, country, region, city, distinctId, utmSource, utmMedium, utmCampaign, utmContent, utmTerm.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        limit: Maximum number of rows to return.
        offset: Number of rows to skip before returning results.
        search: Search text used to filter results.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if type is not None and type != '': query_params['type'] = type
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if limit is not None and limit != '': query_params['limit'] = limit
    if offset is not None and offset != '': query_params['offset'] = offset
    if search is not None and search != '': query_params['search'] = search
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_metrics', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='Get Website Pageviews', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_pageviews(
    websiteId: str,
    unit: str = None,
    compare: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get pageviews and sessions over time.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_pageviews', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Performance Chart', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_performance_chart(
    websiteId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    metric: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website performance chart.

    Args:
        websiteId: ID of the website.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        metric: Numeric aggregation to calculate for the selected property.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    if metric is not None and metric != '': query_params['metric'] = metric
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_performance_chart', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Performance Metrics', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_performance_metrics(
    websiteId: str,
    type: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    metric: str = None,
    limit: int = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website performance metrics.

    Args:
        websiteId: ID of the website.
        type: Type of resource or analytics dimension to return.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        metric: Numeric aggregation to calculate for the selected property.
        limit: Maximum number of rows to return.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if type is not None and type != '': query_params['type'] = type
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    if metric is not None and metric != '': query_params['metric'] = metric
    if limit is not None and limit != '': query_params['limit'] = limit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_performance_metrics', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Performance Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_performance_stats(
    websiteId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website performance stats.

    Args:
        websiteId: ID of the website.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_performance_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Recorder Config', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_recorder_config(
    websiteId: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Get website recording settings.

    Args:
        websiteId: ID of the website."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_website_recorder_config', path_params, query_params, None, get_user_token())
    return data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Replays', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_replays(
    websiteId: str,
    unit: str = None,
    compare: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    minDuration: int = None,
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    search: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List website session replays.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        minDuration: Minimum replay duration in seconds.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    if minDuration is not None and minDuration != '': query_params['minDuration'] = minDuration
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_replays', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Retention', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_retention(
    websiteId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website retention.

    Args:
        websiteId: ID of the website.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_retention', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Revenue Chart', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_revenue_chart(
    websiteId: str,
    unit: str = None,
    compare: str = None,
    currency: str = 'USD',
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website revenue over time.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        currency: Currency code used for revenue values.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if currency is not None and currency != '': query_params['currency'] = currency
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_revenue_chart', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Revenue Metrics', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_revenue_metrics(
    websiteId: str,
    type: str,
    unit: str = None,
    compare: str = None,
    currency: str = 'USD',
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website revenue by dimension.

    Args:
        websiteId: ID of the website.
        type: Type of resource or analytics dimension to return.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        currency: Currency code used for revenue values.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if type is not None and type != '': query_params['type'] = type
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if currency is not None and currency != '': query_params['currency'] = currency
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_revenue_metrics', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Revenue Sessions', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_revenue_sessions(
    websiteId: str,
    unit: str = None,
    compare: str = None,
    currency: str = 'USD',
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    page: int = None,
    pageSize: int = None,
    maxResults: int = None,
    search: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """List sessions with revenue.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        currency: Currency code used for revenue values.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if currency is not None and currency != '': query_params['currency'] = currency
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_revenue_sessions', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Revenue Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_revenue_stats(
    websiteId: str,
    unit: str = None,
    compare: str = None,
    currency: str = 'USD',
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website revenue totals.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        currency: Currency code used for revenue values.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if currency is not None and currency != '': query_params['currency'] = currency
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_revenue_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Saved Funnel Breakdown', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_saved_funnel_breakdown(
    websiteId: str,
    funnelId: str,
    field: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website saved funnel breakdown.

    Args:
        websiteId: ID of the website.
        funnelId: ID of the funnel.
        field: Filter by field.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['funnelId'] = funnelId
    query_params: dict[str, Any] = {}
    if field is not None and field != '': query_params['field'] = field
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_saved_funnel_breakdown', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Saved Funnel Chart', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_saved_funnel_chart(
    websiteId: str,
    funnelId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website saved funnel chart.

    Args:
        websiteId: ID of the website.
        funnelId: ID of the funnel.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['funnelId'] = funnelId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_saved_funnel_chart', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Saved Funnel Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_saved_funnel_stats(
    websiteId: str,
    funnelId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website saved funnel stats.

    Args:
        websiteId: ID of the website.
        funnelId: ID of the funnel.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['funnelId'] = funnelId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_saved_funnel_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Saved Funnel Times', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_saved_funnel_times(
    websiteId: str,
    funnelId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website saved funnel times.

    Args:
        websiteId: ID of the website.
        funnelId: ID of the funnel.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['funnelId'] = funnelId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_saved_funnel_times', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Saved Goal Breakdown', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_saved_goal_breakdown(
    websiteId: str,
    goalId: str,
    field: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website saved goal breakdown.

    Args:
        websiteId: ID of the website.
        goalId: ID of the goal.
        field: Filter by field.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['goalId'] = goalId
    query_params: dict[str, Any] = {}
    if field is not None and field != '': query_params['field'] = field
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_saved_goal_breakdown', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Saved Goal Chart', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_saved_goal_chart(
    websiteId: str,
    goalId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website saved goal chart.

    Args:
        websiteId: ID of the website.
        goalId: ID of the goal.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['goalId'] = goalId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_saved_goal_chart', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Saved Goal Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_saved_goal_stats(
    websiteId: str,
    goalId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website saved goal stats.

    Args:
        websiteId: ID of the website.
        goalId: ID of the goal.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['goalId'] = goalId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_saved_goal_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Saved Goal Summary', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_saved_goal_summary(
    websiteId: str,
    goalId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website saved goal summary.

    Args:
        websiteId: ID of the website.
        goalId: ID of the goal.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['goalId'] = goalId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_saved_goal_summary', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'advanced', 'umami'}, annotations=ToolAnnotations(title='Get Website Saved Replays', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_saved_replays(
    websiteId: str,
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    search: str = None,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List saved session replays.

    Args:
        websiteId: ID of the website.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    data = await get_client().call('get_website_saved_replays', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Segment', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_segment(
    websiteId: str,
    segmentId: str,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a website segment or cohort.

    Args:
        websiteId: ID of the website.
        segmentId: ID of the segment.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['segmentId'] = segmentId
    query_params: dict[str, Any] = {}
    data = await get_client().call('get_website_segment', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Segments', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_segments(
    websiteId: str,
    type: str,
    search: str = None,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List website segments and cohorts.

    Args:
        websiteId: ID of the website.
        type: Type of resource or analytics dimension to return.
        search: Search text used to filter results.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if type is not None and type != '': query_params['type'] = type
    if search is not None and search != '': query_params['search'] = search
    data = await get_client().call('get_website_segments', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Session Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_session_stats(
    websiteId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get visitor session statistics.

    Args:
        websiteId: ID of the website.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_session_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='Get Website Sessions', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_sessions(
    websiteId: str,
    unit: str = None,
    compare: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    search: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List visitor sessions.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_sessions', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Sessions Weekly', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_sessions_weekly(
    websiteId: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    excludeBounce: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get traffic by weekday and hour.

    Args:
        websiteId: ID of the website.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_sessions_weekly', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='Get Website Stats', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_stats(
    websiteId: str,
    unit: str = None,
    compare: str = None,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website summary statistics.

    Args:
        websiteId: ID of the website.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_stats', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Utm Metrics', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_utm_metrics(
    websiteId: str,
    type: str,
    path: str = None,
    referrer: str = None,
    title: str = None,
    query: str = None,
    os: str = None,
    browser: str = None,
    device: str = None,
    country: str = None,
    region: str = None,
    city: str = None,
    tag: str = None,
    hostname: str = None,
    distinctId: str = None,
    language: str = None,
    event: str = None,
    utmSource: str = None,
    utmMedium: str = None,
    utmCampaign: str = None,
    utmContent: str = None,
    utmTerm: str = None,
    segment: str = None,
    cohort: str = None,
    eventType: int = None,
    excludeBounce: str = None,
    match: str = None,
    unit: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get website UTM metrics.

    Args:
        websiteId: ID of the website.
        type: Type of resource or analytics dimension to return.
        path: Filter by page URL path.
        referrer: Filter by referring URL.
        title: Filter by page title.
        query: Filter by page URL query string.
        os: Operating system used by the visitor.
        browser: Browser used by the visitor.
        device: Device category used by the visitor.
        country: Country code of the visitor.
        region: Region or subdivision of the visitor.
        city: City of the visitor.
        tag: Tag attached to the tracked activity.
        hostname: Hostname on which the activity occurred.
        distinctId: Custom identifier assigned to the visitor.
        language: Preferred language reported by the visitor browser.
        event: Filter by custom event name.
        utmSource: UTM campaign source.
        utmMedium: UTM campaign medium.
        utmCampaign: UTM campaign name.
        utmContent: UTM campaign content.
        utmTerm: UTM campaign search term.
        segment: ID of a saved segment used to filter results.
        cohort: ID of a saved cohort used to filter visitors.
        eventType: Event type: 1 for a pageview or 2 for a custom event.
        excludeBounce: Set a non-empty value to exclude visits with only one pageview.
        match: Whether records must match all filters or any filter.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if type is not None and type != '': query_params['type'] = type
    if path is not None and path != '': query_params['path'] = path
    if referrer is not None and referrer != '': query_params['referrer'] = referrer
    if title is not None and title != '': query_params['title'] = title
    if query is not None and query != '': query_params['query'] = query
    if os is not None and os != '': query_params['os'] = os
    if browser is not None and browser != '': query_params['browser'] = browser
    if device is not None and device != '': query_params['device'] = device
    if country is not None and country != '': query_params['country'] = country
    if region is not None and region != '': query_params['region'] = region
    if city is not None and city != '': query_params['city'] = city
    if tag is not None and tag != '': query_params['tag'] = tag
    if hostname is not None and hostname != '': query_params['hostname'] = hostname
    if distinctId is not None and distinctId != '': query_params['distinctId'] = distinctId
    if language is not None and language != '': query_params['language'] = language
    if event is not None and event != '': query_params['event'] = event
    if utmSource is not None and utmSource != '': query_params['utmSource'] = utmSource
    if utmMedium is not None and utmMedium != '': query_params['utmMedium'] = utmMedium
    if utmCampaign is not None and utmCampaign != '': query_params['utmCampaign'] = utmCampaign
    if utmContent is not None and utmContent != '': query_params['utmContent'] = utmContent
    if utmTerm is not None and utmTerm != '': query_params['utmTerm'] = utmTerm
    if segment is not None and segment != '': query_params['segment'] = segment
    if cohort is not None and cohort != '': query_params['cohort'] = cohort
    if eventType is not None and eventType != '': query_params['eventType'] = eventType
    if excludeBounce is not None and excludeBounce != '': query_params['excludeBounce'] = excludeBounce
    if match is not None and match != '': query_params['match'] = match
    if unit is not None and unit != '': query_params['unit'] = unit
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_utm_metrics', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Website Values', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_website_values(
    websiteId: str,
    type: str,
    unit: str = None,
    compare: str = None,
    search: str = None,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """List website filter values.

    Args:
        websiteId: ID of the website.
        type: Type of resource or analytics dimension to return.
        unit: Time interval used to group results: minute, hour, day, month, or year.
        compare: Comparison period: prev for the previous period or yoy for the same period last year.
        search: Search text used to filter results.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    query_params: dict[str, Any] = {}
    if type is not None and type != '': query_params['type'] = type
    if unit is not None and unit != '': query_params['unit'] = unit
    if compare is not None and compare != '': query_params['compare'] = compare
    if search is not None and search != '': query_params['search'] = search
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_website_values', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Get Websites Charts', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_websites_charts(
    ids: str,
    startDate: str = None,
    endDate: str = None,
    period: str = '7d',
    timezone: str = 'UTC',
    ctx: Context = None
) -> dict[str, Any]:
    """Get visitor charts for websites.

    Args:
        ids: Comma-separated resource IDs. Provide between 1 and 20 IDs.
        startDate: Start date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        endDate: End date in ISO 8601 format (2026-06-22T15:00:00-04:00).
        period: Period preset used when startDate and endDate are omitted. Defaults to 7d.
        timezone: Timezone for period calculations. Defaults to UTC."""
    path_params: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    if ids is not None and ids != '': query_params['ids'] = ids
    query_params.update(_date_query(startDate, endDate, period, timezone))
    data = await get_client().call('get_websites_charts', path_params, query_params, None, get_user_token())
    return _toon_collection(data)


@mcp.tool(tags={'basic', 'umami'}, annotations=ToolAnnotations(title='List Websites', readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_websites(
    page: int = 1,
    pageSize: int = 20,
    maxResults: int = None,
    search: str = None,
    orderBy: str = None,
    sortDescending: str = False,
    includeTeams: bool = False,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """List websites.

    Args:
        page: Page number, starting at 1.
        pageSize: Number of results per page.
        maxResults: Maximum number of results to include.
        search: Search text used to filter results.
        orderBy: Field to sort the results by.
        sortDescending: Whether to sort results in descending order.
        includeTeams: When present, include websites accessible through team membership.
        include_all_fields: Default False (common fields only). Set True for all fields."""
    path_params: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    if page is not None and page != '': query_params['page'] = page
    if pageSize is not None and pageSize != '': query_params['pageSize'] = pageSize
    if maxResults is not None and maxResults != '': query_params['maxResults'] = maxResults
    if search is not None and search != '': query_params['search'] = search
    if orderBy is not None and orderBy != '': query_params['orderBy'] = orderBy
    if sortDescending: query_params['sortDescending'] = 'true'
    if includeTeams: query_params['includeTeams'] = 'true'
    data = await get_client().call('list_websites', path_params, query_params, None, get_user_token(), include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False)
    return _toon_collection(data) if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get('data'), list)) else data


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Update Board', readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_board(
    boardId: str,
    description: str,
    name: str = None,
    type: str = None,
    websiteId: str = None,
    pixelId: str = None,
    linkId: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update a board.

    Args:
        boardId: ID of the board.
        description: Detailed description; required to keep resource metadata populated.
        name: Human-readable name for the resource.
        type: Resource or report type accepted by Umami.
        websiteId: Optional website ID to scope the board to.
        pixelId: Optional pixel ID to scope the board to.
        linkId: Optional link ID to scope the board to."""
    path_params: dict[str, str] = {}
    path_params['boardId'] = boardId
    body: dict[str, Any] = {}
    _set(body, {'description': (None, 'description'), 'name': (None, 'name'), 'type': (None, 'type'), 'websiteId': ('parameters', 'websiteId'), 'pixelId': ('parameters', 'pixelId'), 'linkId': ('parameters', 'linkId')}, {'description': description, 'name': name, 'type': type, 'websiteId': websiteId, 'pixelId': pixelId, 'linkId': linkId})
    return await get_client().call("update_board", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Update Link', readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_link(
    linkId: str,
    name: str = None,
    slug: str = None,
    url: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update a tracked link.

    Args:
        linkId: ID of the link.
        name: Human-readable name for the resource.
        slug: Unique URL slug for the resource.
        url: Destination URL for the tracked link."""
    path_params: dict[str, str] = {}
    path_params['linkId'] = linkId
    body: dict[str, Any] = {}
    _set(body, {'name': (None, 'name'), 'slug': (None, 'slug'), 'url': (None, 'url')}, {'name': name, 'slug': slug, 'url': url})
    return await get_client().call("update_link", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Update Pixel', readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_pixel(
    pixelId: str,
    name: str = None,
    slug: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update a tracking pixel.

    Args:
        pixelId: ID of the pixel.
        name: Human-readable name for the resource.
        slug: Unique URL slug for the resource."""
    path_params: dict[str, str] = {}
    path_params['pixelId'] = pixelId
    body: dict[str, Any] = {}
    _set(body, {'name': (None, 'name'), 'slug': (None, 'slug')}, {'name': name, 'slug': slug})
    return await get_client().call("update_pixel", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Update Website', readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_website(
    websiteId: str,
    name: str = None,
    domain: str = None,
    shareId: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update a website.

    Args:
        websiteId: ID of the website.
        name: Human-readable name for the resource.
        domain: Domain name or hostname for the website.
        shareId: Optional public share slug created with the website."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    body: dict[str, Any] = {}
    _set(body, {'name': (None, 'name'), 'domain': (None, 'domain'), 'shareId': (None, 'shareId')}, {'name': name, 'domain': domain, 'shareId': shareId})
    return await get_client().call("update_website", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Update Website Annotation', readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_website_annotation(
    websiteId: str,
    annotationId: str,
    date: str,
    note: str,
    allDay: bool = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update a website annotation.

    Args:
        websiteId: ID of the website.
        annotationId: ID of the annotation.
        date: ISO 8601 format with an explicit UTC offset.
        note: Text of the website annotation.
        allDay: Whether the annotation applies to the entire day."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['annotationId'] = annotationId
    body: dict[str, Any] = {}
    _set(body, {'date': (None, 'date'), 'note': (None, 'note'), 'allDay': (None, 'allDay')}, {'date': date, 'note': note, 'allDay': allDay})
    return await get_client().call("update_website_annotation", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Update Website Funnel', readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_website_funnel(
    websiteId: str,
    funnelId: str,
    name: str,
    description: str,
    window: int,
    steps: list[FunnelStep],
    strict: bool = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update a website funnel.

    Args:
        websiteId: ID of the website.
        funnelId: ID of the funnel.
        name: Human-readable name for the resource.
        description: Detailed description; required to keep resource metadata populated.
        window: Conversion window in seconds.
        steps: Funnel steps. Example: [{type:path,value:/,filters:[{property:browser,operator:eq,value:Chrome}]}].
        strict: Whether funnel steps must occur in strict order."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['funnelId'] = funnelId
    body: dict[str, Any] = {}
    _set(body, {'name': (None, 'name'), 'description': (None, 'description'), 'window': ('parameters', 'window'), 'steps': ('parameters', 'steps'), 'strict': ('parameters', 'strict')}, {'name': name, 'description': description, 'window': window, 'steps': steps, 'strict': strict})
    return await get_client().call("update_website_funnel", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Update Website Goal', readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_website_goal(
    websiteId: str,
    goalId: str,
    name: str,
    description: str,
    type: str,
    value: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Update a website goal.

    Args:
        websiteId: ID of the website.
        goalId: ID of the goal.
        name: Human-readable name for the resource.
        description: Detailed description; required to keep resource metadata populated.
        type: Resource or report type accepted by Umami.
        value: Value matched by the goal, such as a path or event name."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['goalId'] = goalId
    body: dict[str, Any] = {}
    _set(body, {'name': (None, 'name'), 'description': (None, 'description'), 'type': ('parameters', 'type'), 'value': ('parameters', 'value')}, {'name': name, 'description': description, 'type': type, 'value': value})
    return await get_client().call("update_website_goal", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(tags={'primary', 'umami'}, annotations=ToolAnnotations(title='Update Website Segment', readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def update_website_segment(
    websiteId: str,
    segmentId: str,
    type: str,
    name: str,
    filters: list[SegmentFilter] = None,
    sessionPropertyFilters: list[SessionPropertyFilter] = None,
    match: str = None,
    dateRange: str = None,
    action_type: str = None,
    action_value: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update a website segment or cohort.

    Args:
        websiteId: ID of the website.
        segmentId: ID of the segment.
        type: Resource or report type accepted by Umami.
        name: Human-readable name for the resource.
        filters: Segment filters. Example: [{name:browser,operator:eq,value:Chrome}].
        sessionPropertyFilters: Session property filters. Example: [{propertyName:plan,dataType:string,operator:eq,value:pro}].
        match: Whether records must match all or any filters.
        dateRange: Date range expression for a cohort or segment.
        action_type: Cohort action type: path or event.
        action_value: Cohort action value, such as a path or event name."""
    path_params: dict[str, str] = {}
    path_params['websiteId'] = websiteId
    path_params['segmentId'] = segmentId
    body: dict[str, Any] = {}
    _set(body, {'type': (None, 'type'), 'name': (None, 'name'), 'filters': ('parameters', 'filters'), 'sessionPropertyFilters': ('parameters', 'sessionPropertyFilters'), 'match': ('parameters', 'match'), 'dateRange': ('parameters', 'dateRange'), 'action_type': ('parameters_action', 'type'), 'action_value': ('parameters_action', 'value')}, {'type': type, 'name': name, 'filters': filters, 'sessionPropertyFilters': sessionPropertyFilters, 'match': match, 'dateRange': dateRange, 'action_type': action_type, 'action_value': action_value})
    body.setdefault("parameters", {})
    return await get_client().call("update_website_segment", path_params, None, body, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


def main():
    if not os.getenv("UMAMI_BASE_URL"):
        print("ERROR: UMAMI_BASE_URL environment variable is required", file=sys.stderr)
        print("Example: export UMAMI_BASE_URL=http://umami-app:3000", file=sys.stderr)
        sys.exit(1)
    port_env = os.getenv("MCP_SERVER_PORT")
    if not port_env:
        print("ERROR: MCP_SERVER_PORT environment variable is required", file=sys.stderr)
        print("Example: export MCP_SERVER_PORT=9538", file=sys.stderr)
        sys.exit(1)
    host = "0.0.0.0"
    port = int(port_env)
    app = mcp.http_app(path="/mcp") if IS_STATEFUL else mcp.http_app(path="/mcp", stateless_http=True)
    app = AuthMiddleware(app)
    print(f"Starting Umami MCP server on http://{host}:{port}/mcp")
    import uvicorn
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
