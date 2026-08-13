import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import { listEvents, createEvent, findFreeSlots, detectConflicts, findOptimalSlot, addBufferTime, analyzeMeetings } from "./tools/calendar.js";

export const server = new Server(
  { name: "appointment-scheduler-mcp", version: "1.0.0" },
  { capabilities: { tools: {} } }
);

server.setRequestHandler(ListToolsRequestSchema, async () => ({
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
    {
      name: "detect_conflicts",
      description: "Find overlapping events in a calendar with overlap duration",
      inputSchema: {
        type: "object",
        properties: {
          calendarId: { type: "string" },
          timeMin: { type: "string" },
          timeMax: { type: "string" },
        },
        required: ["calendarId", "timeMin", "timeMax"],
      },
    },
    {
      name: "find_optimal_slot",
      description: "Find the best meeting time considering attendees' availability and preferences",
      inputSchema: {
        type: "object",
        properties: {
          calendarId: { type: "string" },
          attendees: { type: "array", items: { type: "string" } },
          durationMinutes: { type: "number" },
          preferredStartHour: { type: "number", default: 9 },
          preferredEndHour: { type: "number", default: 17 },
          daysToSearch: { type: "number", default: 5 },
        },
        required: ["calendarId", "durationMinutes"],
      },
    },
    {
      name: "add_buffer_time",
      description: "Suggest buffer time between meetings to prevent back-to-back scheduling",
      inputSchema: {
        type: "object",
        properties: {
          calendarId: { type: "string" },
          timeMin: { type: "string" },
          timeMax: { type: "string" },
          bufferMinutes: { type: "number", default: 15 },
        },
        required: ["calendarId", "timeMin", "timeMax"],
      },
    },
    {
      name: "analyze_meetings",
      description: "Analyze meeting frequency, duration patterns, and attendee load over a period",
      inputSchema: {
        type: "object",
        properties: {
          calendarId: { type: "string" },
          days: { type: "number", default: 30 },
        },
        required: ["calendarId"],
      },
    },
  ],
}));

server.setRequestHandler(CallToolRequestSchema, async (request) => {
  const { name, arguments: args } = request.params;
  switch (name) {
    case "list_events":
      return { content: [{ type: "text", text: JSON.stringify(await listEvents(args.calendarId, args.maxResults, args.timeMin, args.timeMax), null, 2) }] };
    case "create_event":
      return { content: [{ type: "text", text: JSON.stringify(await createEvent(args.calendarId, args.summary, args.startTime, args.endTime, args.description, args.location, args.attendees), null, 2) }] };
    case "find_free_slots":
      return { content: [{ type: "text", text: JSON.stringify(await findFreeSlots(args.calendarId, args.timeMin, args.timeMax, args.durationMin), null, 2) }] };
    case "detect_conflicts":
      return { content: [{ type: "text", text: JSON.stringify(await detectConflicts(args.calendarId, args.timeMin, args.timeMax), null, 2) }] };
    case "find_optimal_slot":
      return { content: [{ type: "text", text: JSON.stringify(await findOptimalSlot(args.calendarId, args.attendees || [], args.durationMinutes, args.preferredStartHour || 9, args.preferredEndHour || 17, args.daysToSearch || 5), null, 2) }] };
    case "add_buffer_time":
      return { content: [{ type: "text", text: JSON.stringify(await addBufferTime(args.calendarId, args.timeMin, args.timeMax, args.bufferMinutes || 15), null, 2) }] };
    case "analyze_meetings":
      return { content: [{ type: "text", text: JSON.stringify(await analyzeMeetings(args.calendarId, args.days || 30), null, 2) }] };
    default:
      throw new Error("Unknown tool");
  }
});
