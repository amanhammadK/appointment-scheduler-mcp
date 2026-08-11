# appointment-scheduler-mcp

MCP server for Google Calendar integration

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


## Tools

- **list_events** — List upcoming calendar events
- **create_event** — Create a new calendar event
- **find_free_slots** — Find available time slots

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
