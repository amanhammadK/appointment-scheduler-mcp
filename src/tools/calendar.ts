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

export interface CreatedEvent {
  id: string; summary: string; start: string; end: string;
  hangoutLink?: string; htmlLink?: string;
}

export interface TimeSlot { start: string; end: string; }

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
    start: e.start?.dateTime || e.start?.date, end: e.end?.dateTime || e.end?.date,
    location: e.location, status: e.status,
  }));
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
      attendees: (attendees || []).map(email => ({ email })),
    },
  });
  return {
    id: response.data.id!, summary: response.data.summary!,
    start: response.data.start?.dateTime!, end: response.data.end?.dateTime!,
    hangoutLink: response.data.hangoutLink || undefined,
    htmlLink: response.data.htmlLink || undefined,
  };
}

export async function findFreeSlots(
  calendarId: string, timeMin: string, timeMax: string, durationMin = 30
): Promise<TimeSlot[]> {
  const events = await listEvents(calendarId, 100, timeMin, timeMax);
  const busy = events
    .filter(e => e.start && e.end)
    .map(e => ({ start: new Date(e.start).getTime(), end: new Date(e.end).getTime() }))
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

export async function detectConflicts(
  calendarId: string, timeMin: string, timeMax: string
): Promise<{ hasConflicts: boolean; conflicts: { event1: CalendarEvent; event2: CalendarEvent; overlapMinutes: number }[] }> {
  const events = await listEvents(calendarId, 100, timeMin, timeMax);
  const conflicts: { event1: CalendarEvent; event2: CalendarEvent; overlapMinutes: number }[] = [];

  for (let i = 0; i < events.length; i++) {
    for (let j = i + 1; j < events.length; j++) {
      const a = events[i], b = events[j];
      const aStart = new Date(a.start).getTime(), aEnd = new Date(a.end).getTime();
      const bStart = new Date(b.start).getTime(), bEnd = new Date(b.end).getTime();

      const overlapStart = Math.max(aStart, bStart);
      const overlapEnd = Math.min(aEnd, bEnd);

      if (overlapStart < overlapEnd) {
        conflicts.push({
          event1: a, event2: b,
          overlapMinutes: Math.round((overlapEnd - overlapStart) / (1000 * 60)),
        });
      }
    }
  }

  return { hasConflicts: conflicts.length > 0, conflicts };
}

export async function findOptimalSlot(
  calendarId: string, attendees: string[],
  durationMinutes: number, preferredStartHour: number, preferredEndHour: number,
  daysToSearch: number
): Promise<{ bestSlot: TimeSlot | null; alternatives: TimeSlot[]; analysis: string }> {
  const now = new Date();
  const searchEnd = new Date(now.getTime() + daysToSearch * 24 * 60 * 60 * 1000);

  const allSlots: TimeSlot[] = [];
  for (let d = 0; d < daysToSearch; d++) {
    const day = new Date(now.getTime() + d * 24 * 60 * 60 * 1000);
    if (day.getDay() === 0 || day.getDay() === 6) continue;

    const dayStart = new Date(day);
    dayStart.setHours(preferredStartHour, 0, 0, 0);
    const dayEnd = new Date(day);
    dayEnd.setHours(preferredEndHour, 0, 0, 0);

    const slots = await findFreeSlots(calendarId, dayStart.toISOString(), dayEnd.toISOString(), durationMinutes);
    allSlots.push(...slots);
  }

  const validSlots = allSlots.filter(s => {
    const startHour = new Date(s.start).getHours();
    return startHour >= preferredStartHour && startHour <= preferredEndHour - durationMinutes / 60;
  });

  const bestSlot = validSlots[0] || null;
  const alternatives = validSlots.slice(1, 4);

  const analysis = bestSlot
    ? `Found ${validSlots.length} available slots. Best option: ${new Date(bestSlot.start).toLocaleString()} - ${new Date(bestSlot.end).toLocaleString()}`
    : `No available slots found in the next ${daysToSearch} days within preferred hours.`;

  return { bestSlot, alternatives, analysis };
}

export async function addBufferTime(
  calendarId: string, timeMin: string, timeMax: string, bufferMinutes: number
): Promise<{ bufferedEvents: (CalendarEvent & { bufferBefore?: string; bufferAfter?: string })[]; suggestions: string[] }> {
  const events = await listEvents(calendarId, 100, timeMin, timeMax);
  const buffered = events.map((e, i) => {
    const start = new Date(e.start);
    const end = new Date(e.end);
    const bufferBefore = i > 0 ? new Date(start.getTime() - bufferMinutes * 60 * 1000).toISOString() : undefined;
    const bufferAfter = new Date(end.getTime() + bufferMinutes * 60 * 1000).toISOString();
    return { ...e, bufferBefore, bufferAfter };
  });

  const suggestions: string[] = [];
  for (let i = 0; i < events.length - 1; i++) {
    const gap = (new Date(events[i + 1].start).getTime() - new Date(events[i].end).getTime()) / (1000 * 60);
    if (gap < bufferMinutes) {
      suggestions.push(`Gap between "${events[i].summary}" and "${events[i + 1].summary}" is only ${Math.round(gap)} minutes (recommended: ${bufferMinutes})`);
    }
  }

  return { bufferedEvents: buffered, suggestions };
}

export async function analyzeMeetings(
  calendarId: string, days: number
): Promise<{
  totalMeetings: number; totalHours: number; avgMeetingLength: number;
  meetingsByDay: Record<string, number>; longestMeeting: CalendarEvent | null;
  busiestDay: string; meetingLoad: string; recommendations: string[];
}> {
  const now = new Date();
  const timeMin = new Date(now.getTime() - days * 24 * 60 * 60 * 1000).toISOString();
  const timeMax = now.toISOString();
  const events = await listEvents(calendarId, 250, timeMin, timeMax);

  let totalMinutes = 0;
  const byDay: Record<string, number> = {};
  let longestEvent: CalendarEvent | null = null;
  let longestDuration = 0;

  for (const e of events) {
    const duration = (new Date(e.end).getTime() - new Date(e.start).getTime()) / (1000 * 60);
    totalMinutes += duration;
    const day = new Date(e.start).toLocaleDateString("en-US", { weekday: "long" });
    byDay[day] = (byDay[day] || 0) + duration;
    if (duration > longestDuration) { longestDuration = duration; longestEvent = e; }
  }

  const busiestDay = Object.entries(byDay).sort(([, a], [, b]) => b - a)[0]?.[0] || "N/A";
  const avgLength = events.length > 0 ? totalMinutes / events.length : 0;
  const load = totalMinutes / (days * 8 * 60) * 100;

  const recommendations: string[] = [];
  if (avgLength > 60) recommendations.push("Consider shorter meetings (average > 60 min)");
  if (events.length / days > 5) recommendations.push("High meeting frequency â€” consider reducing recurring meetings");
  if (load > 50) recommendations.push("Over 50% of working hours spent in meetings â€” prioritize focus time");

  return {
    totalMeetings: events.length, totalHours: Math.round(totalMinutes / 60 * 10) / 10,
    avgMeetingLength: Math.round(avgLength), meetingsByDay: byDay,
    longestMeeting: longestEvent, busiestDay,
    meetingLoad: `${Math.round(load)}%`, recommendations,
  };
}
