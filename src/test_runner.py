"""End-to-end test harness for the Umami MCP server.

Uses Streamable HTTP JSON-RPC only. Tests run unconditionally and produce
a Markdown report on stdout.
"""

import asyncio
import json
import os
import sys
import time
import uuid
from typing import Any, Optional

import httpx
from toon_mcp import toon_to_json

MCP_SERVER_PORT = os.environ.get("MCP_SERVER_PORT", "9538")
API_KEY = os.environ.get("API_KEY", "")
MCP_URL = os.environ.get("MCP_URL", f"http://127.0.0.1:{MCP_SERVER_PORT}/mcp")
MCP_HEADERS = {"Authorization": f"Bearer {API_KEY}"}

rid = uuid.uuid4().hex[:8]
results: list[dict[str, Any]] = []
store: dict[str, Any] = {}
invoked: set[str] = set()


class MCPSession:
    def __init__(self, url: str, headers: dict[str, str]):
        self.url = url
        self.base_headers = {**headers, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        self.session_headers = dict(self.base_headers)
        self.client = httpx.AsyncClient(timeout=120.0)
        self._request_id = 0

    async def __aenter__(self):
        await self._initialize()
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    @staticmethod
    def _parse_sse(body: str) -> list[dict]:
        messages: list[dict] = []
        buf: list[str] = []
        for line in body.splitlines():
            if line.startswith("data: "):
                buf.append(line[6:])
            elif line == "" and buf:
                messages.append(json.loads("".join(buf)))
                buf = []
        if buf:
            messages.append(json.loads("".join(buf)))
        return messages

    async def _send_notification(self, method: str) -> None:
        response = await self.client.post(self.url, headers=self.session_headers, json={"jsonrpc": "2.0", "method": method})
        if response.status_code not in (200, 202):
            response.raise_for_status()

    async def _send(self, method: str, params: Optional[dict] = None) -> dict:
        self._request_id += 1
        payload = {"jsonrpc": "2.0", "id": self._request_id, "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(self.url, headers=self.session_headers, json=payload)
        if response.status_code == 202:
            return {}
        response.raise_for_status()
        sid = response.headers.get("mcp-session-id")
        if sid:
            self.session_headers = {**self.base_headers, "mcp-session-id": sid}
        if "text/event-stream" in response.headers.get("content-type", ""):
            messages = self._parse_sse(response.text)
            data = messages[0] if messages else {}
        else:
            data = response.json()
        if isinstance(data, list):
            data = data[0]
        if isinstance(data, dict) and "error" in data:
            raise Exception(f"JSON-RPC error: {data['error']}")
        return data.get("result", {})

    async def _initialize(self) -> dict:
        result = await self._send("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "umami-test-runner", "version": "1.0"},
        })
        await self._send_notification("notifications/initialized")
        return result

    async def list_tools(self) -> list[dict]:
        result = await self._send("tools/list")
        return result.get("tools", result)

    async def call_tool(self, name: str, arguments: Optional[dict] = None) -> dict:
        params: dict[str, Any] = {"name": name}
        if arguments:
            params["arguments"] = arguments
        return await self._send("tools/call", params)


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def is_error(result: dict[str, Any]) -> Optional[str]:
    if "error" in result:
        err = result["error"]
        return err.get("message", str(err)) if isinstance(err, dict) else str(err)
    if result.get("isError"):
        for c in result.get("content", []):
            if c.get("type") == "text":
                return c["text"]
    return None


def extract_content(result: dict[str, Any]) -> Any:
    if result.get("isError"):
        return {}
    for c in result.get("content", []):
        if c.get("type") == "text":
            try:
                return json.loads(c["text"])
            except json.JSONDecodeError:
                return c["text"]
    return {}


def decode_list(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("items"), str):
        parsed = toon_to_json(data["items"])
        return parsed if isinstance(parsed, list) else []
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data["data"]
    return []


async def run_test(session: MCPSession, label: str, tool: str, params: Optional[dict] = None) -> Any:
    params = params or {}
    invoked.add(tool)
    result = await session.call_tool(tool, params)
    err = is_error(result)
    if err:
        results.append({"label": label, "tool": tool, "status": "FAILED", "reason": err})
        log(f"  FAIL {label}: {err[:160]}")
        return None
    data = extract_content(result)
    results.append({"label": label, "tool": tool, "status": "PASSED", "data": data})
    log(f"  PASS {label}")
    return data


async def verify_deleted(session: MCPSession, label: str, tool: str, params: dict) -> None:
    invoked.add(tool)
    result = await session.call_tool(tool, params)
    err = is_error(result)
    if err and "not found" in err.lower():
        results.append({"label": label, "tool": tool, "status": "PASSED", "data": {"verified": "deleted"}})
        log(f"  PASS {label}")
        return
    reason = err or f"{tool} still returned an object after delete"
    results.append({"label": label, "tool": tool, "status": "FAILED", "reason": reason})
    log(f"  FAIL {label}: {reason[:160]}")


def make_name(base: str) -> str:
    return f"t{rid}-{base}"


def pick_id(data: Any) -> Optional[str]:
    if isinstance(data, dict):
        return data.get("id")
    return None


def is_artifact(name: str) -> bool:
    if not name or not isinstance(name, str):
        return False
    name = name.strip()
    if not name.startswith("t"):
        return False
    dash = name.find("-", 1)
    if dash < 2 or dash > 9:
        return False
    return all(c in "0123456789abcdef" for c in name[1:dash])


async def main() -> None:
    print("# Test Report - Umami MCP Server")
    print(f"\n**Date**: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}")
    print(f"**Server**: {MCP_URL}")
    print(f"**Run ID**: {rid}\n")

    async with MCPSession(MCP_URL, MCP_HEADERS) as session:
        log("=== Phase 0: Session Init & Tool Discovery ===")
        tools = await session.list_tools()
        discovered = {t["name"] for t in tools}
        print(f"**Discovered**: {len(discovered)} tools\n")
        if len(discovered) == 104:
            results.append({"label": "A0 tool_count", "tool": "tools/list", "status": "PASSED", "data": {"tools": 104}})
        else:
            results.append({"label": "A0 tool_count", "tool": "tools/list", "status": "FAILED", "reason": f"Expected 104 tools, found {len(discovered)}"})

        log("=== Phase 1: Status and Identity ===")
        await run_test(session, "A1 check_server_status", "check_server_status")
        await run_test(session, "A2 get_me", "get_me")
        await run_test(session, "A3 get_my_websites", "get_my_websites")

        log("=== Phase 2: Create Base Resources ===")
        board = await run_test(session, "B1 create_board", "create_board", {"type": "mixed", "name": make_name("board"), "description": "Board created by the MCP test suite."})
        link = await run_test(session, "B2 create_link", "create_link", {"name": make_name("link"), "url": "https://example.com", "slug": make_name("link")})
        pixel = await run_test(session, "B3 create_pixel", "create_pixel", {"name": make_name("pixel"), "slug": make_name("pixel")})
        website = await run_test(session, "B4 create_website", "create_website", {"name": make_name("website"), "domain": f"{rid}.example.com"})

        bid, lid, pid, wid = pick_id(board), pick_id(link), pick_id(pixel), pick_id(website)
        store.update(boardId=bid, linkId=lid, pixelId=pid, websiteId=wid)

        annotation = await run_test(session, "B5 create_website_annotation", "create_website_annotation", {"websiteId": wid, "date": "2026-06-22T15:00:00-04:00", "note": make_name("annotation")})
        goal = await run_test(session, "B6 create_website_goal", "create_website_goal", {"websiteId": wid, "name": make_name("goal"), "description": "Goal created by the MCP test suite.", "type": "path", "value": "/"})
        funnel = await run_test(session, "B7 create_website_funnel", "create_website_funnel", {"websiteId": wid, "name": make_name("funnel"), "description": "Funnel created by the MCP test suite.", "window": 60, "steps": [{"type": "path", "value": "/"}, {"type": "path", "value": "/pricing"}]})
        segment = await run_test(session, "B8 create_website_segment", "create_website_segment", {"websiteId": wid, "type": "segment", "name": make_name("segment"), "filters": [{"name": "browser", "operator": "eq", "value": "Chrome"}]})

        gid, fid, sid = pick_id(goal), pick_id(funnel), pick_id(segment)
        store.update(goalId=gid, funnelId=fid, segmentId=sid)

        annotations = await run_test(session, "B9 get_website_annotations", "get_website_annotations", {"websiteId": wid})
        anns = decode_list(annotations)
        aid = anns[0]["id"] if anns else pick_id(annotation)
        store["annotationId"] = aid

        clone = await run_test(session, "B10 clone_board", "clone_board", {"boardId": bid, "description": "Cloned board from the MCP test suite.", "name": make_name("board-clone")})
        clone_id = pick_id(clone)
        store["cloneBoardId"] = clone_id

        log("=== Phase 3: List, Get, and Update ===")
        await run_test(session, "C1 get_boards", "get_boards")
        await run_test(session, "C2 get_links", "get_links")
        await run_test(session, "C3 get_pixels", "get_pixels")
        await run_test(session, "C4 list_websites", "list_websites")
        await run_test(session, "C5 get_website_goals", "get_website_goals", {"websiteId": wid})
        await run_test(session, "C6 get_website_funnels", "get_website_funnels", {"websiteId": wid})
        await run_test(session, "C7 get_website_segments", "get_website_segments", {"websiteId": wid, "type": "segment"})

        await run_test(session, "C8 get_board", "get_board", {"boardId": bid})
        await run_test(session, "C9 get_link", "get_link", {"linkId": lid})
        await run_test(session, "C10 get_pixel", "get_pixel", {"pixelId": pid})
        await run_test(session, "C11 get_website", "get_website", {"websiteId": wid})
        await run_test(session, "C12 get_website_annotation", "get_website_annotation", {"websiteId": wid, "annotationId": aid})
        await run_test(session, "C13 get_website_goal", "get_website_goal", {"websiteId": wid, "goalId": gid})
        await run_test(session, "C14 get_website_funnel", "get_website_funnel", {"websiteId": wid, "funnelId": fid})
        await run_test(session, "C15 get_website_segment", "get_website_segment", {"websiteId": wid, "segmentId": sid})

        await run_test(session, "D1 update_board", "update_board", {"boardId": bid, "description": "Updated board description."})
        await run_test(session, "D2 update_link", "update_link", {"linkId": lid, "name": make_name("link-updated")})
        await run_test(session, "D3 update_pixel", "update_pixel", {"pixelId": pid, "name": make_name("pixel-updated")})
        await run_test(session, "D4 update_website", "update_website", {"websiteId": wid, "name": make_name("website-updated")})
        await run_test(session, "D5 update_website_annotation", "update_website_annotation", {"websiteId": wid, "annotationId": aid, "date": "2026-06-22T16:00:00-04:00", "note": "Updated annotation note."})
        await run_test(session, "D6 update_website_goal", "update_website_goal", {"websiteId": wid, "goalId": gid, "name": make_name("goal-updated"), "description": "Updated goal description.", "type": "path", "value": "/pricing"})
        await run_test(session, "D7 update_website_funnel", "update_website_funnel", {"websiteId": wid, "funnelId": fid, "name": make_name("funnel-updated"), "description": "Updated funnel description.", "window": 120, "steps": [{"type": "path", "value": "/"}, {"type": "path", "value": "/checkout"}]})
        await run_test(session, "D8 update_website_segment", "update_website_segment", {"websiteId": wid, "segmentId": sid, "type": "segment", "name": make_name("segment-updated"), "filters": [{"name": "browser", "operator": "eq", "value": "Chrome"}]})

        log("=== Phase 4: Website Analytics ===")
        base = {"websiteId": wid}
        analytics = [
            ("E1 get_website_stats", "get_website_stats", {}),
            ("E2 get_website_active", "get_website_active", {}),
            ("E3 get_website_date_range", "get_website_date_range", {}),
            ("E4 get_website_pageviews", "get_website_pageviews", {}),
            ("E5 get_website_metrics", "get_website_metrics", {"type": "path"}),
            ("E6 get_website_expanded_metrics", "get_website_expanded_metrics", {"type": "path"}),
            ("E7 get_website_breakdown", "get_website_breakdown", {"fields": ["browser"]}),
            ("E8 get_website_attribution", "get_website_attribution", {"type": "path", "step": "/"}),
            ("E9 get_website_journeys", "get_website_journeys", {"steps": 5}),
            ("E10 get_website_retention", "get_website_retention", {}),
            ("E11 get_website_heatmaps", "get_website_heatmaps", {}),
            ("E12 get_website_values", "get_website_values", {"type": "browser"}),
            ("E13 get_website_utm_metrics", "get_website_utm_metrics", {"type": "utm_source"}),
            ("E14 get_realtime", "get_realtime", {}),
            ("E15 get_websites_charts", "get_websites_charts", {"ids": wid}),
            ("E16 get_links_charts", "get_links_charts", {"ids": lid}),
            ("E17 get_pixels_charts", "get_pixels_charts", {"ids": pid}),
            ("E18 get_website_events", "get_website_events", {}),
            ("E19 get_website_event_stats", "get_website_event_stats", {}),
            ("E20 get_website_event_series", "get_website_event_series", {}),
            ("E21 get_event_data", "get_event_data", {}),
            ("E22 get_event_data_events", "get_event_data_events", {}),
            ("E23 get_event_data_fields", "get_event_data_fields", {}),
            ("E24 get_event_data_properties", "get_event_data_properties", {}),
            ("E25 get_event_data_stats", "get_event_data_stats", {}),
            ("E26 get_event_data_values", "get_event_data_values", {"propertyName": "test"}),
            ("E27 get_website_sessions", "get_website_sessions", {}),
            ("E28 get_website_session_stats", "get_website_session_stats", {}),
            ("E29 get_website_sessions_weekly", "get_website_sessions_weekly", {}),
            ("E30 get_session_data_properties", "get_session_data_properties", {}),
            ("E31 get_session_data_values", "get_session_data_values", {}),
            ("E32 get_session_data_stats", "get_session_data_stats", {"propertyName": "test"}),
            ("E33 get_session_data_array_series", "get_session_data_array_series", {"propertyName": "test"}),
            ("E34 get_session_data_date_series", "get_session_data_date_series", {"propertyName": "test"}),
            ("E35 get_session_data_numeric_series", "get_session_data_numeric_series", {"propertyName": "test"}),
            ("E36 get_session_data_numeric_stats", "get_session_data_numeric_stats", {"propertyName": "test"}),
            ("E37 get_session_data_property_series", "get_session_data_property_series", {"propertyName": "test"}),
            ("E38 get_website_errors", "get_website_errors", {}),
            ("E39 get_website_error_stats", "get_website_error_stats", {}),
            ("E40 get_website_error_values", "get_website_error_values", {"type": "browser"}),
            ("E41 get_website_performance_stats", "get_website_performance_stats", {}),
            ("E42 get_website_performance_chart", "get_website_performance_chart", {}),
            ("E43 get_website_performance_metrics", "get_website_performance_metrics", {"type": "path"}),
            ("E44 get_website_revenue_stats", "get_website_revenue_stats", {}),
            ("E45 get_website_revenue_chart", "get_website_revenue_chart", {}),
            ("E46 get_website_revenue_metrics", "get_website_revenue_metrics", {"type": "country"}),
            ("E47 get_website_revenue_sessions", "get_website_revenue_sessions", {}),
            ("E48 get_website_recorder_config", "get_website_recorder_config", {}),
            ("E49 get_website_replays", "get_website_replays", {}),
            ("E50 get_website_saved_replays", "get_website_saved_replays", {}),
            ("E51 get_website_goal_stats", "get_website_goal_stats", {"type": "path", "value": "/"}),
            ("E52 get_website_funnel_stats", "get_website_funnel_stats", {"window": 60, "steps": [{"type": "path", "value": "/"}, {"type": "path", "value": "/pricing"}]}),
        ]
        for label, tool, extra in analytics:
            params = dict(base)
            if tool in ("get_websites_charts", "get_links_charts", "get_pixels_charts"):
                params = {}
            params.update(extra)
            await run_test(session, label, tool, params)

        log("=== Phase 5: Saved Goal and Funnel Reports ===")
        goals = [
            ("F1 get_website_saved_goal_stats", "get_website_saved_goal_stats", {}),
            ("F2 get_website_saved_goal_chart", "get_website_saved_goal_chart", {}),
            ("F3 get_website_saved_goal_breakdown", "get_website_saved_goal_breakdown", {"field": "browser"}),
            ("F4 get_website_saved_goal_summary", "get_website_saved_goal_summary", {}),
        ]
        for label, tool, extra in goals:
            params = {"websiteId": wid, "goalId": gid}
            params.update(extra)
            await run_test(session, label, tool, params)
        funnels = [
            ("G1 get_website_saved_funnel_stats", "get_website_saved_funnel_stats", {}),
            ("G2 get_website_saved_funnel_chart", "get_website_saved_funnel_chart", {}),
            ("G3 get_website_saved_funnel_breakdown", "get_website_saved_funnel_breakdown", {"field": "browser"}),
            ("G4 get_website_saved_funnel_times", "get_website_saved_funnel_times", {}),
        ]
        for label, tool, extra in funnels:
            params = {"websiteId": wid, "funnelId": fid}
            params.update(extra)
            await run_test(session, label, tool, params)

        log("=== Phase 6: Delete and Verify ===")
        await run_test(session, "H1 delete_website_annotation", "delete_website_annotation", {"websiteId": wid, "annotationId": aid})
        await verify_deleted(session, "H1V verify_annotation_deleted", "get_website_annotation", {"websiteId": wid, "annotationId": aid})
        await run_test(session, "H2 delete_website_goal", "delete_website_goal", {"websiteId": wid, "goalId": gid})
        await verify_deleted(session, "H2V verify_goal_deleted", "get_website_goal", {"websiteId": wid, "goalId": gid})
        await run_test(session, "H3 delete_website_funnel", "delete_website_funnel", {"websiteId": wid, "funnelId": fid})
        await verify_deleted(session, "H3V verify_funnel_deleted", "get_website_funnel", {"websiteId": wid, "funnelId": fid})
        await run_test(session, "H4 delete_website_segment", "delete_website_segment", {"websiteId": wid, "segmentId": sid})
        await verify_deleted(session, "H4V verify_segment_deleted", "get_website_segment", {"websiteId": wid, "segmentId": sid})
        await run_test(session, "H5 delete_board", "delete_board", {"boardId": bid})
        await verify_deleted(session, "H5V verify_board_deleted", "get_board", {"boardId": bid})
        await run_test(session, "H6 delete_cloned_board", "delete_board", {"boardId": clone_id})
        await run_test(session, "H7 delete_link", "delete_link", {"linkId": lid})
        await verify_deleted(session, "H7V verify_link_deleted", "get_link", {"linkId": lid})
        await run_test(session, "H8 delete_pixel", "delete_pixel", {"pixelId": pid})
        await verify_deleted(session, "H8V verify_pixel_deleted", "get_pixel", {"pixelId": pid})
        nested_scans = [
            ("annotation", "get_website_annotations", {}, "delete_website_annotation", "annotationId"),
            ("goal", "get_website_goals", {}, "delete_website_goal", "goalId"),
            ("funnel", "get_website_funnels", {}, "delete_website_funnel", "funnelId"),
            ("segment", "get_website_segments", {"type": "segment"}, "delete_website_segment", "segmentId"),
        ]
        nested_leaks = 0
        for entity, list_tool, list_params, delete_tool, delete_key in nested_scans:
            data = await session.call_tool(list_tool, {"websiteId": wid, **list_params})
            for item in decode_list(extract_content(data)):
                if is_artifact(str(item.get("name", ""))):
                    nested_leaks += 1
                    results.append({"label": f"LEAK {entity} {item.get('id')}", "tool": delete_tool, "status": "FAILED", "reason": "Nested test artifact remained after delete"})
                    await session.call_tool(delete_tool, {"websiteId": wid, delete_key: item["id"]})
        if nested_leaks == 0:
            results.append({"label": "LEAK no_nested_leaks", "tool": "leak_detection", "status": "PASSED", "data": {"leaks": 0}})
            log("  PASS LEAK no nested test artifacts found")
        await run_test(session, "H9 delete_website", "delete_website", {"websiteId": wid})
        await verify_deleted(session, "H9V verify_website_deleted", "get_website", {"websiteId": wid})

        log("=== Phase 7: Leak Detection ===")
        scans = [
            ("board", "get_boards", {}, "delete_board", "boardId", "id"),
            ("link", "get_links", {}, "delete_link", "linkId", "id"),
            ("pixel", "get_pixels", {}, "delete_pixel", "pixelId", "id"),
            ("website", "list_websites", {}, "delete_website", "websiteId", "id"),
        ]
        leaks = 0
        for entity, list_tool, list_params, delete_tool, delete_key, id_key in scans:
            data = await session.call_tool(list_tool, list_params)
            for item in decode_list(extract_content(data)):
                if is_artifact(str(item.get("name", ""))):
                    leaks += 1
                    results.append({"label": f"LEAK {entity} {item.get('id')}", "tool": delete_tool, "status": "FAILED", "reason": "Test artifact remained after delete"})
                    await session.call_tool(delete_tool, {delete_key: item[id_key]})
        if leaks == 0:
            results.append({"label": "LEAK no_leaks", "tool": "leak_detection", "status": "PASSED", "data": {"leaks": 0}})
            log("  PASS LEAK no test artifacts found")

        missing = discovered - invoked
        for tool in sorted(missing):
            results.append({"label": f"MISSING coverage for {tool}", "tool": tool, "status": "FAILED", "reason": "Tool was never exercised by the test harness"})

        passed = sum(1 for r in results if r["status"] == "PASSED")
        failed = sum(1 for r in results if r["status"] == "FAILED")
        print("## Summary\n")
        print("| Status | Count |")
        print("|--------|-------|")
        print(f"| PASSED | {passed} |")
        print(f"| FAILED | {failed} |")
        if passed:
            print(f"\n## PASSED ({passed})\n")
            for r in results:
                if r["status"] == "PASSED":
                    print(f"- `{r['tool']}` - {r['label']}")
        if failed:
            print(f"\n## FAILED ({failed})\n")
            for r in results:
                if r["status"] == "FAILED":
                    print(f"### {r['label']}")
                    print(f"- **Error**: {r['reason']}\n")
        print("## Iteration History\n")
        print("| Iteration | Passed | Failed | Fixes Applied |")
        print("|-----------|--------|--------|---------------|")
        print(f"| 1 | {passed} | {failed} | Current run |")
        print(f"\n---\n**Total tests:** {len(results)} | **PASSED:** {passed} | **FAILED:** {failed}")
        if failed == 0:
            print("\n**ALL TESTS PASS**")
        else:
            print("\n**TESTS FAILING**")


if __name__ == "__main__":
    asyncio.run(main())
