import { google } from "googleapis";

function getAuth() {
  const key = process.env.GOOGLE_API_KEY;
  if (!key) throw new Error("GOOGLE_API_KEY environment variable is required");
  return new google.auth.GoogleAuth({ apiKey: key });
}

const calendar = google.calendar("v3");

const MINUTE = 60 * 1000;

export interface CalendarEvent {
  id: string; summary: string; description?: string;
  start: string; end: string; location?: string; status?: string; timeZone?: string;
}

export interface CreatedEvent {
  id: string; summary: string; start: string; end: string;
  hangoutLink?: string; htmlLink?: string;
}

export interface TimeSlot { start: string; end: string; }

export interface AttendeeAvailability {
  calendarId: string;
  timeZone?: string;
  preferredStartHour?: number;
  preferredEndHour?: number;
}

export interface RankedSlot extends TimeSlot {
  score: number;
  attendees: number;
  attendeeTimes: Record<string, { start: string; end: string; timeZone: string }>;
}

export interface ConflictResolution {
  action: string;
  suggestion: string;
  proposeStart?: string;
  proposeEnd?: string;
  impactMinutes?: number;
}

export interface Conflict {
  event1: CalendarEvent;
  event2: CalendarEvent;
  overlapMinutes: number;
  severity: "minor" | "moderate" | "severe";
  resolutions: ConflictResolution[];
}

function requireParam(name: string, value: unknown) {
  if (value === undefined || value === null || value === "") {
    throw new Error(`${name} is required`);
  }
}

function parseTime(iso: string): number {
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) throw new Error(`Invalid time: ${iso}`);
  return t;
}

function toBusy(events: CalendarEvent[]) {
  return events
    .filter(e => e.start && e.end)
    .map(e => ({ start: parseTime(e.start), end: parseTime(e.end) }))
    .sort((a, b) => a.start - b.start);
}

function tzOffsetMinutes(timeZone: string, date: Date): number {
  const dtf = new Intl.DateTimeFormat("en-US", {
    timeZone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  });
  const parts = dtf.formatToParts(date);
  const map: Record<string, string> = {};
  for (const p of parts) map[p.type] = p.value;
  const asUTC = Date.UTC(
    Number(map.year), Number(map.month) - 1, Number(map.day),
    Number(map.hour), Number(map.minute), Number(map.second)
  );
  return (asUTC - date.getTime()) / MINUTE;
}

function formatInTZ(iso: string, timeZone: string): string {
  const d = new Date(iso);
  const dtf = new Intl.DateTimeFormat("en-US", {
    timeZone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  });
  const parts = dtf.formatToParts(d);
  const map: Record<string, string> = {};
  for (const p of parts) map[p.type] = p.value;
  return `${map.year}-${map.month}-${map.day}T${map.hour}:${map.minute}:${map.second}`;
}

function localHour(iso: string, timeZone: string): number {
  const d = new Date(iso);
  const dtf = new Intl.DateTimeFormat("en-US", { timeZone, hour: "2-digit", hourCycle: "h23" });
  return Number(dtf.formatToParts(d).find(p => p.type === "hour")?.value ?? "0");
}

function addMinutes(iso: string, minutes: number): string {
  return new Date(parseTime(iso) + minutes * MINUTE).toISOString();
}

export async function listEvents(
  calendarId = "primary", maxResults = 10,
  timeMin?: string, timeMax?: string, timeZone = "UTC"
): Promise<CalendarEvent[]> {
  const response = await calendar.events.list({
    auth: getAuth(), calendarId, timeMin, timeMax,
    maxResults, singleEvents: true, orderBy: "startTime",
  });
  return (response.data.items || []).map((e: any) => ({
    id: e.id, summary: e.summary, description: e.description,
    start: e.start?.dateTime || e.start?.date, end: e.end?.dateTime || e.end?.date,
    location: e.location, status: e.status, timeZone: e.start?.timeZone || timeZone,
  }));
}

export async function createEvent(
  calendarId: string, summary: string,
  startTime: string, endTime: string,
  description?: string, location?: string, attendees?: string[],
  timeZone = "UTC", sendInvites = false
): Promise<CreatedEvent> {
  requireParam("startTime", startTime);
  requireParam("endTime", endTime);
  const response = await calendar.events.insert({
    auth: getAuth(), calendarId,
    requestBody: {
      summary, description, location,
      start: { dateTime: startTime, timeZone },
      end: { dateTime: endTime, timeZone },
      attendees: (attendees || []).map(email => ({ email })),
    },
    sendUpdates: sendInvites ? "all" : undefined,
  });
  return {
    id: response.data.id!, summary: response.data.summary!,
    start: response.data.start?.dateTime!, end: response.data.end?.dateTime!,
    hangoutLink: response.data.hangoutLink || undefined,
    htmlLink: response.data.htmlLink || undefined,
  };
}

export async function findFreeSlots(
  calendarId: string, timeMin: string, timeMax: string, durationMin = 30, timeZone = "UTC"
): Promise<TimeSlot[]> {
  requireParam("timeMin", timeMin);
  requireParam("timeMax", timeMax);
  const events = await listEvents(calendarId, 100, timeMin, timeMax, timeZone);
  const busy = toBusy(events);

  const slots: TimeSlot[] = [];
  let cursor = parseTime(timeMin);
  const end = parseTime(timeMax);
  const dur = durationMin * MINUTE;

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

export async function findCommonSlots(
  attendees: AttendeeAvailability[],
  timeMin: string, timeMax: string, durationMin = 30, bufferMinutes = 0
): Promise<RankedSlot[]> {
  requireParam("timeMin", timeMin);
  requireParam("timeMax", timeMax);
  const dur = durationMin * MINUTE;
  const perAttendee: TimeSlot[][] = [];
  for (const a of attendees) {
    const slots = await findFreeSlots(a.calendarId, timeMin, timeMax, durationMin, a.timeZone || "UTC");
    perAttendee.push(slots);
  }

  const ranked: RankedSlot[] = [];
  const base = perAttendee[0] || [];
  for (const slot of base) {
    const s = parseTime(slot.start);
    const e = parseTime(slot.end);
    const valid = [slot];
    let allFree = true;
    for (let i = 1; i < perAttendee.length; i++) {
      const hit = perAttendee[i].find(t => {
        const ts = parseTime(t.start);
        const te = parseTime(t.end);
        return ts <= s + bufferMinutes * MINUTE && te >= e - bufferMinutes * MINUTE;
      });
      if (!hit) { allFree = false; break; }
      valid.push(hit);
    }
    if (!allFree) continue;
    const attendeeTimes: Record<string, { start: string; end: string; timeZone: string }> = {};
    attendees.forEach((a, i) => {
      const t = valid[i];
      attendeeTimes[a.calendarId] = {
        start: formatInTZ(t.start, a.timeZone || "UTC"),
        end: formatInTZ(t.end, a.timeZone || "UTC"),
        timeZone: a.timeZone || "UTC",
      };
    });
    ranked.push({ ...slot, score: 100, attendees: attendees.length, attendeeTimes });
  }
  return ranked.sort((a, b) => parseTime(a.start) - parseTime(b.start));
}

export async function solveScheduleConstraints(
  attendees: AttendeeAvailability[],
  durationMinutes: number,
  daysToSearch = 5,
  bufferMinutes = 0
): Promise<{ rankedSlots: RankedSlot[]; analysis: string }> {
  const now = new Date();
  const all: RankedSlot[] = [];
  for (let d = 0; d < daysToSearch; d++) {
    const day = new Date(now.getTime() + d * 24 * 60 * 60 * 1000);
    if (day.getDay() === 0 || day.getDay() === 6) continue;
    const dayStart = new Date(day);
    dayStart.setHours(0, 0, 0, 0);
    const dayEnd = new Date(day);
    dayEnd.setHours(23, 59, 59, 999);
    const slots = await findCommonSlots(attendees, dayStart.toISOString(), dayEnd.toISOString(), durationMinutes, bufferMinutes);
    for (const s of slots) {
      const hour = localHour(s.start, attendees[0]?.timeZone || "UTC");
      let score = 100;
      for (const a of attendees) {
        const h = localHour(s.start, a.timeZone || "UTC");
        const startH = a.preferredStartHour ?? 9;
        const endH = a.preferredEndHour ?? 17;
        if (h >= startH && h <= endH - durationMinutes / 60) {
          score += 5;
        } else if (h < startH || h > endH) {
          score -= 40;
        } else {
          score -= 10;
        }
      }
      const hourPenalty = Math.abs(hour - 12) * 0.5;
      all.push({ ...s, score: Math.round(score - hourPenalty) });
    }
  }
  all.sort((a, b) => b.score - a.score);

  const analysis = all.length
    ? `Found ${all.length} viable multi-party slots across ${attendees.length} calendars. Best: ${new Date(all[0].start).toLocaleString()} (score ${all[0].score})`
    : `No common slot found for ${attendees.length} attendees in the next ${daysToSearch} business days. Consider widening preferred hours or increasing daysToSearch.`;

  return { rankedSlots: all.slice(0, 10), analysis };
}

export async function detectConflicts(
  calendarId: string, timeMin: string, timeMax: string
): Promise<{ hasConflicts: boolean; conflicts: Conflict[] }> {
  const events = await listEvents(calendarId, 100, timeMin, timeMax);
  const conflicts: Conflict[] = [];

  for (let i = 0; i < events.length; i++) {
    for (let j = i + 1; j < events.length; j++) {
      const a = events[i], b = events[j];
      const aStart = parseTime(a.start), aEnd = parseTime(a.end);
      const bStart = parseTime(b.start), bEnd = parseTime(b.end);

      const overlapStart = Math.max(aStart, bStart);
      const overlapEnd = Math.min(aEnd, bEnd);

      if (overlapStart < overlapEnd) {
        const overlapMinutes = Math.round((overlapEnd - overlapStart) / MINUTE);
        const severity: Conflict["severity"] = overlapMinutes <= 15 ? "minor" : overlapMinutes <= 60 ? "moderate" : "severe";

        const resolutions: ConflictResolution[] = [
          {
            action: "reschedule_later",
            suggestion: `Move "${b.summary}" later to start at ${new Date(aEnd).toLocaleString()} (+${Math.round((aEnd - bStart) / MINUTE)} min shift)`,
            proposeStart: new Date(aEnd).toISOString(),
            proposeEnd: addMinutes(new Date(aEnd).toISOString(), (bEnd - bStart) / MINUTE),
            impactMinutes: Math.round((aEnd - bStart) / MINUTE),
          },
          {
            action: "reschedule_earlier",
            suggestion: `Move "${a.summary}" earlier to end at ${new Date(bStart).toLocaleString()} (-${Math.round((aEnd - bStart) / MINUTE)} min shift)`,
            proposeStart: addMinutes(new Date(bStart).toISOString(), -(aEnd - aStart) / MINUTE),
            proposeEnd: new Date(bStart).toISOString(),
            impactMinutes: Math.round((aEnd - bStart) / MINUTE),
          },
          {
            action: "shorten",
            suggestion: `Shorten "${a.summary}" by ${overlapMinutes} min to eliminate the overlap`,
            proposeEnd: new Date(bStart).toISOString(),
            impactMinutes: overlapMinutes,
          },
          {
            action: "decline",
            suggestion: `Decline "${b.summary}" entirely — it fully conflicts with "${a.summary}"`,
            impactMinutes: overlapMinutes,
          },
        ];

        conflicts.push({ event1: a, event2: b, overlapMinutes, severity, resolutions });
      }
    }
  }

  return { hasConflicts: conflicts.length > 0, conflicts };
}

export async function findOptimalSlot(
  calendarId: string, attendees: string[],
  durationMinutes: number, preferredStartHour: number, preferredEndHour: number,
  daysToSearch: number, timeZone = "UTC"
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

    const slots = await findFreeSlots(calendarId, dayStart.toISOString(), dayEnd.toISOString(), durationMinutes, timeZone);
    allSlots.push(...slots);
  }

  const validSlots = allSlots
    .map(s => {
      const startHour = localHour(s.start, timeZone);
      return { slot: s, hourPenalty: Math.abs(startHour - 12) * 0.5 };
    })
    .filter(({ slot }) => {
      const startHour = localHour(slot.start, timeZone);
      return startHour >= preferredStartHour && startHour <= preferredEndHour - durationMinutes / 60;
    })
    .sort((a, b) => a.hourPenalty - b.hourPenalty)
    .map(({ slot }) => slot);

  const bestSlot = validSlots[0] || null;
  const alternatives = validSlots.slice(1, 4);
  const attendeeNote = attendees.length ? ` considering ${attendees.length} attendees` : "";

  const analysis = bestSlot
    ? `Found ${validSlots.length} available slots${attendeeNote}. Best option: ${new Date(bestSlot.start).toLocaleString()} - ${new Date(bestSlot.end).toLocaleString()} (${timeZone})`
    : `No available slots found in the next ${daysToSearch} days within preferred hours.`;

  return { bestSlot, alternatives, analysis };
}

export async function optimizeTimeZone(
  attendees: AttendeeAvailability[],
  durationMinutes: number,
  daysToSearch = 5
): Promise<{ rankedSlots: RankedSlot[]; timeZoneAnalysis: string }> {
  const { rankedSlots } = await solveScheduleConstraints(attendees, durationMinutes, daysToSearch, 15);
  const sample = rankedSlots[0];
  const timeZoneAnalysis = sample
    ? `Best slot keeps the majority inside preferred hours. Local times:\n` +
      Object.entries(sample.attendeeTimes).map(([id, t]) => `  ${id}: ${t.start} (${t.timeZone})`).join("\n")
    : "No common slot found across the requested time zones.";
  return { rankedSlots, timeZoneAnalysis };
}

export async function addBufferTime(
  calendarId: string, timeMin: string, timeMax: string, bufferMinutes = 15
): Promise<{
  bufferedEvents: (CalendarEvent & { bufferBefore?: string; bufferAfter?: string })[];
  suggestions: string[];
  backToBackCount: number;
  loadAnalysis: { totalEvents: number; avgGapMinutes: number; tightestGapMinutes: number | null };
}> {
  const events = await listEvents(calendarId, 100, timeMin, timeMax);
  const sorted = [...events].sort((a, b) => parseTime(a.start) - parseTime(b.start));
  const buffered = sorted.map((e, i) => {
    const start = parseTime(e.start);
    const end = parseTime(e.end);
    const bufferBefore = i > 0 ? new Date(start - bufferMinutes * MINUTE).toISOString() : undefined;
    const bufferAfter = new Date(end + bufferMinutes * MINUTE).toISOString();
    return { ...e, bufferBefore, bufferAfter };
  });

  const suggestions: string[] = [];
  let backToBackCount = 0;
  const gaps: number[] = [];
  for (let i = 0; i < sorted.length - 1; i++) {
    const gap = (parseTime(sorted[i + 1].start) - parseTime(sorted[i].end)) / MINUTE;
    gaps.push(gap);
    if (gap < bufferMinutes) {
      if (gap <= 0) {
        suggestions.push(`Overlap between "${sorted[i].summary}" and "${sorted[i + 1].summary}" — add a ${bufferMinutes} min buffer`);
      } else {
        suggestions.push(`Gap between "${sorted[i].summary}" and "${sorted[i + 1].summary}" is only ${Math.round(gap)} minutes (recommended: ${bufferMinutes})`);
      }
    }
    if (gap <= 5) backToBackCount++;
  }

  const avgGap = gaps.length ? Math.round(gaps.reduce((s, g) => s + g, 0) / gaps.length) : 0;
  const tightest = gaps.length ? Math.round(Math.min(...gaps)) : null;

  return {
    bufferedEvents: buffered, suggestions,
    backToBackCount,
    loadAnalysis: { totalEvents: sorted.length, avgGapMinutes: avgGap, tightestGapMinutes: tightest },
  };
}

export async function analyzeMeetings(
  calendarId: string, days: number
): Promise<{
  totalMeetings: number; totalHours: number; avgMeetingLength: number;
  meetingsByDay: Record<string, number>; longestMeeting: CalendarEvent | null;
  busiestDay: string; meetingLoad: string; recommendations: string[];
  meetingsByHour: Record<string, number>;
  backToBackCount: number;
  focusTimeRatio: number;
}> {
  const now = new Date();
  const timeMin = new Date(now.getTime() - days * 24 * 60 * 60 * 1000).toISOString();
  const timeMax = now.toISOString();
  const events = await listEvents(calendarId, 250, timeMin, timeMax);

  let totalMinutes = 0;
  const byDay: Record<string, number> = {};
  const byHour: Record<string, number> = {};
  let longestEvent: CalendarEvent | null = null;
  let longestDuration = 0;

  for (const e of events) {
    const duration = (parseTime(e.end) - parseTime(e.start)) / MINUTE;
    totalMinutes += duration;
    const day = new Date(e.start).toLocaleDateString("en-US", { weekday: "long" });
    byDay[day] = (byDay[day] || 0) + duration;
    const hour = new Date(e.start).getHours();
    byHour[`${hour}:00`] = (byHour[`${hour}:00`] || 0) + duration;
    if (duration > longestDuration) { longestDuration = duration; longestEvent = e; }
  }

  let backToBackCount = 0;
  const sorted = [...events].sort((a, b) => parseTime(a.start) - parseTime(b.start));
  for (let i = 0; i < sorted.length - 1; i++) {
    const gap = (parseTime(sorted[i + 1].start) - parseTime(sorted[i].end)) / MINUTE;
    if (gap <= 5) backToBackCount++;
  }

  const busiestDay = Object.entries(byDay).sort(([, a], [, b]) => b - a)[0]?.[0] || "N/A";
  const avgLength = events.length > 0 ? totalMinutes / events.length : 0;
  const load = totalMinutes / (days * 8 * 60) * 100;
  const focusTimeRatio = Math.max(0, Math.min(1, (days * 8 * 60 - totalMinutes) / (days * 8 * 60)));

  const recommendations: string[] = [];
  if (avgLength > 60) recommendations.push("Consider shorter meetings (average > 60 min)");
  if (events.length / days > 5) recommendations.push("High meeting frequency - consider reducing recurring meetings");
  if (load > 50) recommendations.push("Over 50% of working hours spent in meetings - prioritize focus time");
  if (backToBackCount > events.length / 4) recommendations.push(`High back-to-back density (${backToBackCount}) - add 15 min buffers between meetings`);
  if (byHour["17:00"] || byHour["18:00"]) recommendations.push("Meetings extending into late afternoon - protect end-of-day focus time");

  return {
    totalMeetings: events.length, totalHours: Math.round(totalMinutes / 60 * 10) / 10,
    avgMeetingLength: Math.round(avgLength), meetingsByDay: byDay,
    longestMeeting: longestEvent, busiestDay,
    meetingLoad: `${Math.round(load)}%`, recommendations,
    meetingsByHour: byHour, backToBackCount,
    focusTimeRatio: Math.round(focusTimeRatio * 100) / 100,
  };
}

export async function schedulingAnalytics(
  calendarId: string, days: number
): Promise<{
  periodDays: number;
  frequency: { totalMeetings: number; perWeek: number; perDay: number; trend: "increasing" | "decreasing" | "steady" | "insufficient_data" };
  duration: { averageMinutes: number; medianMinutes: number; distribution: Record<string, number> };
  attendance: { averageAttendees: number; uniqueAttendees: number; topAttendees: Record<string, number>; soloMeetings: number; attendanceRate: number };
  insights: string[];
}> {
  const now = new Date();
  const timeMin = new Date(now.getTime() - days * 24 * 60 * 60 * 1000).toISOString();
  const timeMax = now.toISOString();
  const events = await listEvents(calendarId, 500, timeMin, timeMax);

  const durations: number[] = [];
  const distribution: Record<string, number> = { "<30m": 0, "30-60m": 0, "60-90m": 0, ">90m": 0 };
  const attendees: Record<string, number> = {};
  let totalAttendees = 0;
  let soloMeetings = 0;

  for (const e of events) {
    const dur = (parseTime(e.end) - parseTime(e.start)) / MINUTE;
    durations.push(dur);
    if (dur < 30) distribution["<30m"]++;
    else if (dur < 60) distribution["30-60m"]++;
    else if (dur < 90) distribution["60-90m"]++;
    else distribution[">90m"]++;
  }

  const weeks = Math.max(1, days / 7);
  const perWeek = events.length / weeks;
  const perDay = events.length / days;

  let trend: "increasing" | "decreasing" | "steady" | "insufficient_data";
  if (events.length < 10) {
    trend = "insufficient_data";
  } else {
    const half = Math.floor(events.length / 2);
    const firstHalf = events.slice(0, half);
    const secondHalf = events.slice(half);
    const c1 = firstHalf.length, c2 = secondHalf.length;
    if (c2 > c1 * 1.2) trend = "increasing";
    else if (c1 > c2 * 1.2) trend = "decreasing";
    else trend = "steady";
  }

  const sortedDurations = [...durations].sort((a, b) => a - b);
  const median = sortedDurations.length
    ? sortedDurations.length % 2
      ? sortedDurations[Math.floor(sortedDurations.length / 2)]
      : (sortedDurations[sortedDurations.length / 2 - 1] + sortedDurations[sortedDurations.length / 2]) / 2
    : 0;
  const average = durations.length ? durations.reduce((s, d) => s + d, 0) / durations.length : 0;

  const insights: string[] = [];
  if (events.length) insights.push(`${events.length} meetings analyzed over ${days} days (${perWeek.toFixed(1)}/week, ${perDay.toFixed(1)}/day)`);
  if (average > 60) insights.push("Meetings skew long - review whether 60+ minute blocks are necessary");
  if (distribution["<30m"] > 0 && distribution["<30m"] / events.length > 0.3) insights.push("High share of short check-ins - consider batching them into fewer syncs");
  if (perWeek > 15) insights.push("Meeting load is very high - consider asynchronous-first collaboration");

  return {
    periodDays: days,
    frequency: { totalMeetings: events.length, perWeek: Math.round(perWeek * 10) / 10, perDay: Math.round(perDay * 100) / 100, trend },
    duration: { averageMinutes: Math.round(average), medianMinutes: Math.round(median), distribution },
    attendance: {
      averageAttendees: events.length ? Math.round(totalAttendees / events.length * 100) / 100 : 0,
      uniqueAttendees: Object.keys(attendees).length,
      topAttendees: Object.fromEntries(Object.entries(attendees).sort(([, a], [, b]) => b - a).slice(0, 5)),
      soloMeetings,
      attendanceRate: events.length ? Math.round((1 - soloMeetings / events.length) * 100) : 100,
    },
    insights,
  };
}
