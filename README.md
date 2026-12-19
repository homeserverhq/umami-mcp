# Umami MCP Multitenant Proxy Server

This repository contains a Model Context Protocol (MCP) server that acts
as a secure, multi-tenant proxy between an AI Assistant and the
Umami backend API. It exposes **104 MCP tools** covering **15 resource domains** with full CRUD, analytics, reporting, and relationship management.

## ✨ Features

- **🔑 Identity Passthrough** — Extracts the `Authorization: Bearer <token>`
  header from incoming HTTP requests and forwards it to the Umami
  API without server-side authentication.
- **👥 Multi-Tenancy** — Uses Python `contextvars` to maintain thread-safe
  user identity isolation, ensuring all AI-driven actions are scoped to
  the authenticated user's permissions.
- **📊 Full Umami Coverage** — 104 tools mapped to Umami
  API endpoints across 15 resource domains.
- **⚡ TOON Optimization** — Bulk list responses are automatically compressed
  using TOON (Token-Optimized Object Notation) to reduce token consumption
  and maximize context window efficiency.
- **🚀 Efficient Gets** — GET responses return only commonly used fields by
  default. Full objects are available via an `include_all_fields` flag.
- **🧪 Comprehensive Testing** — 116 automated tests covering all tool domains,
  run via the test runner pipeline.
- **🏷️ Tool Annotations** — All tools expose standard MCP ToolAnnotations hints
  (readOnlyHint, destructiveHint, idempotentHint, openWorldHint). The tags field carries
  grouping metadata (basic/primary/advanced + umami).

## 🔧 Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `UMAMI_BASE_URL` | Yes | Docker-internal URL of the Umami API (e.g. `http://umami-app:3000`) |
| `MCP_SERVER_PORT` | Yes | Port number the MCP server listens on |
| `ALLOW_ALL_AGGREGATE` | No | When `true`, aggregate listing tools honor the `include_all_fields` parameter. When `false` (default), the parameter is silently forced to `False` for aggregate list operations. |
| `IS_STATEFUL` | No | When `true`, uses stateful Streamable HTTP with session tracking. When `false` (default), uses stateless mode. |

## 📦 Installation & Local Development

1. Ensure you have Python 3.12+ installed.
2. Install dependencies:
   ```bash
   pip install fastmcp httpx pydantic uvicorn toon-mcp-server
   ```
3. Run the server:
   ```bash
   export UMAMI_BASE_URL=http://umami-app:3000
   export MCP_SERVER_PORT=80
   python -m src.main
   ```

## 🐳 Docker Deployment

Build and run the server using Docker:

```bash
docker build -t umami-mcp:latest .
docker run -d --name umami-mcp \
    -e UMAMI_BASE_URL="http://umami-app:3000" \
    -e MCP_SERVER_PORT=80 \
    umami-mcp:latest
```

The MCP server serves at `http://umami-mcp:80/mcp` (Streamable HTTP).

## ⚠️ Important Notes

- **📋 `include_all_fields`** — The `include_all_fields` parameter (available on record `get_*` and `list_*` tools) controls whether all available fields are included in responses. Defaults to `False` for performance; set to `True` only when additional fields are needed.
- **🔒 `ALLOW_ALL_AGGREGATE`** — Controls whether aggregate listing tools respect the `include_all_fields` parameter. When set to `false` (default), all aggregate list operations silently return only default fields regardless of the caller's request.
- **⚡ TOON Compression** — All bulk list responses are automatically compressed using TOON (Token-Optimized Object Notation) to reduce token consumption by 30-60%.
- **📝 Required Fields & Defaults** — Each `create_*` tool requires specific key fields (e.g. `name` for resources). All other fields default to empty strings or reasonable values.

## 🛠️ API Tool Mapping

The server implements 104 MCP tools organized into the following categories:

### 🛠️ Errors and System (5 tools)
- `check_server_status` — Check application availability
- `get_me` — Get my authentication details
- `get_website_error_stats` — Get error stats
- `get_website_error_values` — Get error filter values
- `get_website_errors` — List error issues

### 🌐 Websites (7 tools)
- `create_website` — Create a website
- `delete_website` — Delete a website
- `get_website` — Get a website
- `get_my_websites` — List my websites
- `get_websites_charts` — Get visitor charts for websites
- `list_websites` — List websites
- `update_website` — Update a website

### 📊 Core Analytics (14 tools)
- `get_realtime` — Get real-time website activity
- `get_website_active` — Get active website visitors
- `get_website_attribution` — Get website attribution
- `get_website_breakdown` — Get website breakdown
- `get_website_date_range` — Get the website's available date range
- `get_website_expanded_metrics` — Get detailed website metrics
- `get_website_heatmaps` — Get website heatmaps
- `get_website_journeys` — Get website journeys
- `get_website_metrics` — Get ranked website metrics
- `get_website_pageviews` — Get pageviews and sessions over time
- `get_website_retention` — Get website retention
- `get_website_stats` — Get website summary statistics
- `get_website_utm_metrics` — Get website UTM metrics
- `get_website_values` — List website filter values

### 🧩 Boards (6 tools)
- `clone_board` — Clone a board
- `create_board` — Create a board
- `delete_board` — Delete a board
- `get_board` — Get a board
- `get_boards` — List my boards
- `update_board` — Update a board

### 🔗 Links (6 tools)
- `create_link` — Create a tracked link
- `delete_link` — Delete a tracked link
- `get_link` — Get a tracked link
- `get_links` — List my links
- `get_links_charts` — Get visitor charts for links
- `update_link` — Update a tracked link

### 📡 Pixels (6 tools)
- `create_pixel` — Create a tracking pixel
- `delete_pixel` — Delete a tracking pixel
- `get_pixel` — Get a tracking pixel
- `get_pixels` — List my tracking pixels
- `get_pixels_charts` — Get visitor charts for tracking pixels
- `update_pixel` — Update a tracking pixel

### 📝 Annotations (5 tools)
- `create_website_annotation` — Create a website annotation
- `delete_website_annotation` — Delete a website annotation
- `get_website_annotation` — Get a website annotation
- `get_website_annotations` — List website annotations
- `update_website_annotation` — Update a website annotation

### 🎯 Goals (10 tools)
- `create_website_goal` — Create a website goal
- `delete_website_goal` — Delete a website goal
- `get_website_goal` — Get a website goal
- `get_website_goal_stats` — Get website goal stats
- `get_website_goals` — Get website goals
- `get_website_saved_goal_breakdown` — Get website saved goal breakdown
- `get_website_saved_goal_chart` — Get website saved goal chart
- `get_website_saved_goal_stats` — Get website saved goal stats
- `get_website_saved_goal_summary` — Get website saved goal summary
- `update_website_goal` — Update a website goal

### 🧪 Funnels (10 tools)
- `create_website_funnel` — Create a website funnel
- `delete_website_funnel` — Delete a website funnel
- `get_website_funnel` — Get a website funnel
- `get_website_funnel_stats` — Get website funnel stats
- `get_website_funnels` — Get website funnels
- `get_website_saved_funnel_breakdown` — Get website saved funnel breakdown
- `get_website_saved_funnel_chart` — Get website saved funnel chart
- `get_website_saved_funnel_stats` — Get website saved funnel stats
- `get_website_saved_funnel_times` — Get website saved funnel times
- `update_website_funnel` — Update a website funnel

### 👥 Segments (5 tools)
- `create_website_segment` — Create a website segment or cohort
- `delete_website_segment` — Delete a website segment or cohort
- `get_website_segment` — Get a website segment or cohort
- `get_website_segments` — List website segments and cohorts
- `update_website_segment` — Update a website segment or cohort

### ⚡ Events (9 tools)
- `get_event_data` — List events with custom properties
- `get_event_data_events` — Summarize properties by event
- `get_event_data_fields` — List event property fields
- `get_event_data_properties` — List event property usage
- `get_event_data_stats` — Get event property totals
- `get_event_data_values` — List event property values
- `get_website_event_series` — Get custom event counts over time
- `get_website_event_stats` — Get website event statistics
- `get_website_events` — List tracked events

### 🧭 Sessions (11 tools)
- `get_session_data_array_series` — Get session array values over time
- `get_session_data_date_series` — Get the distribution of session date values
- `get_session_data_numeric_series` — Get numeric session properties over time
- `get_session_data_numeric_stats` — Get numeric session property statistics
- `get_session_data_properties` — List session property usage
- `get_session_data_property_series` — Get session property values over time
- `get_session_data_stats` — Get activity by session property
- `get_session_data_values` — List session property values
- `get_website_session_stats` — Get visitor session statistics
- `get_website_sessions` — List visitor sessions
- `get_website_sessions_weekly` — Get traffic by weekday and hour

### 🚀 Performance (3 tools)
- `get_website_performance_chart` — Get website performance chart
- `get_website_performance_metrics` — Get website performance metrics
- `get_website_performance_stats` — Get website performance stats

### 💵 Revenue (4 tools)
- `get_website_revenue_chart` — Get website revenue over time
- `get_website_revenue_metrics` — Get website revenue by dimension
- `get_website_revenue_sessions` — List sessions with revenue
- `get_website_revenue_stats` — Get website revenue totals

### 🎬 Replays and Recorder (3 tools)
- `get_website_recorder_config` — Get website recording settings
- `get_website_replays` — List website session replays
- `get_website_saved_replays` — List saved session replays
