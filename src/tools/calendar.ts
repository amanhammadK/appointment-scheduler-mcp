import { google } from "googleapis";

function getAuth() {
  const key = process.env.GOOGLE_API_KEY;
  if (!key) throw new Error("GOOGLE_API_KEY environment variable is required");
  return new google.auth.GoogleAuth({ apiKey: key });
}

const calendar = google.calendar("v3");

export interface CalendarEvent {
  id: string; summary: string; description?: string;
  start: string; end: string; location?: string; status?: string;
}

export async function listEvents(
  calendarId = "primary", maxResults = 10,
  timeMin?: string, timeMax?: string
): Promise<CalendarEvent[]> {
  const response = await calendar.events.list({
    auth: getAuth(), calendarId, timeMin, timeMax,
    maxResults, singleEvents: true, orderBy: "startTime",
  });
  return (response.data.items || []).map((e: any) => ({
    id: e.id, summary: e.summary, description: e.description,
    start: e.start?.dateTime || e.start?.date,
    end: e.end?.dateTime || e.end?.date,
    location: e.location, status: e.status,
  }));
}

export interface CreatedEvent {
  id: string; summary: string;
  start: string; end: string;
  hangoutLink?: string; htmlLink?: string;
}

export async function createEvent(
  calendarId: string, summary: string,
  startTime: string, endTime: string,
  description?: string, location?: string, attendees?: string[]
): Promise<CreatedEvent> {
  const response = await calendar.events.insert({
    auth: getAuth(), calendarId,
    requestBody: {
      summary, description, location,
      start: { dateTime: startTime, timeZone: "UTC" },
      end: { dateTime: endTime, timeZone: "UTC" },
      attendees: (attendees || []).map((email: string) => ({ email })),
    },
  });
  return {
    id: response.data.id!, summary: response.data.summary!,
    start: response.data.start?.dateTime!,
    end: response.data.end?.dateTime!,
    hangoutLink: response.data.hangoutLink || undefined,
    htmlLink: response.data.htmlLink || undefined,
  };
}

export interface TimeSlot {
  start: string; end: string;
}

export async function findFreeSlots(
  calendarId: string, timeMin: string, timeMax: string, durationMin = 30
): Promise<TimeSlot[]> {
  const events = await listEvents(calendarId, 100, timeMin, timeMax);
  const busy = events
    .filter((e) => e.start && e.end)
    .map((e) => ({ start: new Date(e.start).getTime(), end: new Date(e.end).getTime() }))
    .sort((a, b) => a.start - b.start);
  const slots: TimeSlot[] = [];
  let cursor = new Date(timeMin).getTime();
  const end = new Date(timeMax).getTime();
  const dur = durationMin * 60 * 1000;
  for (const b of busy) {
    if (b.start - cursor >= dur) {
      slots.push({ start: new Date(cursor).toISOString(), end: new Date(b.start).toISOString() });
    }
    cursor = Math.max(cursor, b.end);
  }
  if (end - cursor >= dur) {
    slots.push({ start: new Date(cursor).toISOString(), end: new Date(end).toISOString() });
  }
  return slots;
}
