# appointment-scheduler-mcp

Intelligent scheduling MCP server for Google Calendar with smart scheduling, multi-party constraint solving, conflict resolution, time-zone optimization, meeting hygiene, and scheduling analytics.

## Quick Start

```bash
npm install
cp .env.example .env
# Edit .env with your credentials
npm run dev
```

## Environment Variables

| Variable | Required |
|----------|----------|
| `GOOGLE_API_KEY` | Required |

Copy `.env.example` to `.env` and fill in values.

## Capabilities

- **Smart scheduling** — Multi-party constraint solving that intersects free/busy across attendee calendars, applying working hours, time zones, and buffers
- **Conflict detection & resolution** — Overlap detection with severity scoring and actionable resolution suggestions (reschedule earlier/later, shorten, decline)
- **Time-zone optimization** — Ranked slots with per-attendee local times, minimizing disruption for distributed teams
- **Meeting hygiene** — Buffer enforcement, back-to-back density tracking, load analysis, busiest hours, and focus-time ratio
- **Scheduling analytics** — Frequency and trend, duration distribution, and attendance analytics (top attendees, attendance rate, solo-meeting share)

## Tools

- **list_events** — List upcoming calendar events
- **create_event** — Create a new calendar event
- **find_free_slots** — Find available time slots
- **detect_conflicts** — Detect overlaps with severity and resolution suggestions
- **find_optimal_slot** — Best meeting time across attendee preferences
- **solve_schedule_constraints** — Multi-party constraint solving across attendee calendars
- **optimize_time_zone** — Time-zone-aware slot ranking with local times
- **add_buffer_time** — Buffer suggestions and back-to-back density analysis
- **analyze_meetings** — Meeting load, busiest hours, and focus-time hygiene
- **scheduling_analytics** — Frequency, duration, and attendance analytics

## Docker

```bash
docker build -t appointment-scheduler-mcp .
docker run -p 8080:8080 --env-file .env appointment-scheduler-mcp
```

## Health Check

```bash
curl http://localhost:8080/health
```

## API

Connect via MCP protocol:
- **SSE endpoint:** `http://localhost:8080/sse`
- **Message endpoint:** `http://localhost:8080/message`

## License

MIT
