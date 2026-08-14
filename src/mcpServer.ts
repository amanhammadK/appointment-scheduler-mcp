import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import {
  listEvents, createEvent, findFreeSlots, detectConflicts, findOptimalSlot,
  addBufferTime, analyzeMeetings, solveScheduleConstraints, optimizeTimeZone, schedulingAnalytics,
} from "./tools/calendar.js";

export const server = new Server(
  { name: "appointment-scheduler-mcp", version: "2.0.0" },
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
      description: "Find overlapping events with overlap duration, severity, and resolution suggestions",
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
      description: "Find the best meeting time considering attendees' availability, preferences, and time zones",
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
      name: "solve_schedule_constraints",
      description: "Multi-party constraint solving: intersect free slots across attendee calendars with working hours, time zones, and buffers",
      inputSchema: {
        type: "object",
        properties: {
          attendees: {
            type: "array",
            items: {
              type: "object",
              properties: {
                calendarId: { type: "string" },
                timeZone: { type: "string", default: "UTC" },
                preferredStartHour: { type: "number", default: 9 },
                preferredEndHour: { type: "number", default: 17 },
              },
              required: ["calendarId"],
            },
          },
          durationMinutes: { type: "number" },
          daysToSearch: { type: "number", default: 5 },
          bufferMinutes: { type: "number", default: 0 },
        },
        required: ["attendees", "durationMinutes"],
      },
    },
    {
      name: "optimize_time_zone",
      description: "Find slots optimized for participants spread across time zones, returning local times for each attendee",
      inputSchema: {
        type: "object",
        properties: {
          attendees: {
            type: "array",
            items: {
              type: "object",
              properties: {
                calendarId: { type: "string" },
                timeZone: { type: "string", default: "UTC" },
                preferredStartHour: { type: "number", default: 9 },
                preferredEndHour: { type: "number", default: 17 },
              },
              required: ["calendarId"],
            },
          },
          durationMinutes: { type: "number" },
          daysToSearch: { type: "number", default: 5 },
        },
        required: ["attendees", "durationMinutes"],
      },
    },
    {
      name: "add_buffer_time",
      description: "Suggest buffer time between meetings, detect back-to-back density, and report load analysis",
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
      description: "Meeting hygiene: analyze frequency, duration, load, busiest hours, back-to-back density, and focus-time ratio",
      inputSchema: {
        type: "object",
        properties: {
          calendarId: { type: "string" },
          days: { type: "number", default: 30 },
        },
        required: ["calendarId"],
      },
    },
    {
      name: "scheduling_analytics",
      description: "Scheduling analytics: meeting frequency and trend, duration distribution, and attendance analytics",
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
  const { name } = request.params;
  const args: any = request.params.arguments ?? {};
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
    case "solve_schedule_constraints":
      return { content: [{ type: "text", text: JSON.stringify(await solveScheduleConstraints(args.attendees || [], args.durationMinutes, args.daysToSearch || 5, args.bufferMinutes || 0), null, 2) }] };
    case "optimize_time_zone":
      return { content: [{ type: "text", text: JSON.stringify(await optimizeTimeZone(args.attendees || [], args.durationMinutes, args.daysToSearch || 5), null, 2) }] };
    case "scheduling_analytics":
      return { content: [{ type: "text", text: JSON.stringify(await schedulingAnalytics(args.calendarId, args.days || 30), null, 2) }] };
    default:
      throw new Error("Unknown tool");
  }
});
