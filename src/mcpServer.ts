import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { z } from "zod";
import { listEvents, createEvent, findFreeSlots } from "./tools/calendar.js";

export const server = new Server(
  { name: "appointment-scheduler-mcp", version: "1.0.0" },
  { capabilities: { tools: {} } }
);

server.setRequestHandler("list_tools", async () => ({
  tools: [
    {
      name: "list_events",
      description: "List upcoming calendar events",
      inputSchema: {
        type: "object",
        properties: {
          calendarId: { type: "string", default: "primary" },
          maxResults: { type: "number", default: 10 },
          timeMin: { type: "string" },
          timeMax: { type: "string" },
        },
      },
    },
    {
      name: "create_event",
      description: "Create a new calendar event",
      inputSchema: {
        type: "object",
        properties: {
          calendarId: { type: "string" },
          summary: { type: "string" },
          startTime: { type: "string", description: "ISO 8601" },
          endTime: { type: "string", description: "ISO 8601" },
          description: { type: "string" },
          location: { type: "string" },
          attendees: { type: "array", items: { type: "string" } },
        },
        required: ["calendarId", "summary", "startTime", "endTime"],
      },
    },
    {
      name: "find_free_slots",
      description: "Find free time slots in a calendar",
      inputSchema: {
        type: "object",
        properties: {
          calendarId: { type: "string" },
          timeMin: { type: "string" },
          timeMax: { type: "string" },
          durationMin: { type: "number", default: 30 },
        },
        required: ["calendarId", "timeMin", "timeMax"],
      },
    },
  ],
}));

server.setRequestHandler("call_tool", async (request) => {
  const { name, arguments: args } = request.params;
  switch (name) {
    case "list_events":
      return { content: [{ type: "text", text: JSON.stringify(await listEvents(args.calendarId, args.maxResults, args.timeMin, args.timeMax), null, 2) }] };
    case "create_event":
      return { content: [{ type: "text", text: JSON.stringify(await createEvent(args.calendarId, args.summary, args.startTime, args.endTime, args.description, args.location, args.attendees), null, 2) }] };
    case "find_free_slots":
      return { content: [{ type: "text", text: JSON.stringify(await findFreeSlots(args.calendarId, args.timeMin, args.timeMax, args.durationMin), null, 2) }] };
    default:
      throw new Error("Unknown tool");
  }
});
