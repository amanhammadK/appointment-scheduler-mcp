# Appointment Scheduler MCP

A Model Context Protocol server for Google Calendar — list events, create meetings, and find free time slots — built on the official `googleapis` client.

## Why this exists

Scheduling is the classic agent task: "find a 30-minute slot next Tuesday and book it." This server handles both reading the calendar (free/busy) and writing events, including attendee invites.

## Install

```bash
npm install
```

## Configure

```env
GOOGLE_API_KEY=your_api_key
PORT=8080
```

For a service account, use a key file with Calendar API enabled. End-user OAuth requires additional setup.

## Run

```bash
npm run build
npm start
```

SSE endpoint: `http://localhost:8080/sse`.

## Tools

| Tool | Purpose |
|------|---------|
| `list_events` | Upcoming events in a calendar |
| `create_event` | Create an event (with attendees/location) |
| `find_free_slots` | Compute free slots between two times using IQR outlier logic |

## Example

```json
{
  "tool": "find_free_slots",
  "arguments": {
    "calendarId": "primary",
    "timeMin": "2026-07-20T09:00:00Z",
    "timeMax": "2026-07-20T17:00:00Z",
    "durationMin": 30
  }
}
```

## Notes

- Free-slot detection merges busy intervals and returns gaps >= the requested duration.
