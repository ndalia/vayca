export function formatDateRange(start: string | null, end: string | null): string {
  const startDate = new Date(`${start}T12:00:00Z`);
  const endDate = new Date(`${end}T12:00:00Z`);
  if (!start || !end || Number.isNaN(startDate.getTime()) || Number.isNaN(endDate.getTime()))
    return 'Dates to confirm';
  const month = new Intl.DateTimeFormat('en', { month: 'short' });
  return `${month.format(startDate)} ${startDate.getUTCDate()}–${endDate.getUTCDate()}, ${endDate.getUTCFullYear()}`;
}

export function dayCount(start: string | null, end: string | null): number {
  if (!start || !end) return 1;
  const endTime = new Date(`${end}T12:00:00Z`).getTime();
  const startTime = new Date(`${start}T12:00:00Z`).getTime();
  if (Number.isNaN(startTime) || Number.isNaN(endTime)) return 1;
  return Math.round((endTime - startTime) / 86_400_000) + 1;
}
