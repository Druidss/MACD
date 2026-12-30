export const DAY = 86_400_000;

export function chartClock(timeZone: string) {
  const formatter = new Intl.DateTimeFormat('en-GB', { timeZone, timeZoneName: 'longOffset' });

  function offset(time: number): number {
    const match = /GMT([+-])(\d{2}):(\d{2})/.exec(formatter.format(time));
    if (!match) return 0; // GMT
    return (match[1] === '-' ? -1 : 1) * (Number(match[2]) * 60 + Number(match[3])) * 60_000;
  }

  function format(time: number): string {
    return new Date(time + offset(time)).toISOString().slice(0, 19);
  }

  function parse(date: string, time: string): number | null {
    const local = Date.parse(`${date}T${time}Z`);
    if (!Number.isFinite(local)) return null;
    // Try both sides of a DST change: prefer the first occurrence and reject skipped times.
    for (const sample of [local - DAY, local + DAY]) {
      const instant = local - offset(sample);
      if (instant + offset(instant) === local) return instant;
    }
    return null;
  }

  return { offset, format, parse };
}

export const berlin=chartClock('Europe/Berlin');
export function germanTime(time:number){
  const suffix=berlin.offset(time)===7200000?'CEST':'CET';
  return berlin.format(time).slice(5,16).replace('T',' ')+' '+suffix;
}
